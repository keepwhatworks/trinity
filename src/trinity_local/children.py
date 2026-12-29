"""The programs a run started, so that stopping the run stops them.

Every provider CLI and every test command runs in its own session (runtime_env.py says why), so the terminal's
Ctrl-C, a closed terminal and a cancelled MCP call never reached them: the council stopped and up to three paid
CLIs ran on to their end (sweep of 2026-12-26). `run` is the one way to start such a program. It belongs to the
group in CURRENT, and `stop` ends a group: what runs is killed, and nothing new starts in it.

One MCP server runs several calls at once, so each call gets a group of its own; a command line has one.
"""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_LOOK_EVERY = 0.5    # seconds between looks at `stopped`: a program that kept our pipe must not hold a stopped run
_GRACE = 2.0         # after SIGTERM, so a CLI can end the tools it started, before SIGKILL
_GROUPS: "weakref.WeakSet[Children]" = weakref.WeakSet()


class Stopped(RuntimeError):
    """The run was stopped, by Ctrl-C or by the host."""

    def __init__(self) -> None:
        super().__init__("the run was stopped")


class _Held:
    depth = 0
    late: "Callable[[], None] | None" = None


@contextmanager
def _held_signals() -> Iterator[None]:
    """A signal handler runs on the main thread, between any two steps of it. One that ran after a program had started
    and before it was on the list would stop everything but that program, so it waits until the list is right."""
    if threading.current_thread() is not threading.main_thread():
        yield           # stop() then waits for the lock
        return
    _Held.depth += 1
    try:
        yield
    finally:
        _Held.depth -= 1
        if _Held.late and not _Held.depth:
            late, _Held.late = _Held.late, None
            late()


def on_signal(signum: int, handler: "Callable[[int, Any], None]") -> Any:
    """`signal.signal` for a handler that stops programs; returns the handler it replaces."""
    def when_safe(number: int, frame: Any) -> None:
        if _Held.depth:
            _Held.late = lambda: handler(number, frame)
        else:
            handler(number, frame)
    return signal.signal(signum, when_safe)


class Children:
    def __init__(self) -> None:
        # Reentrant: a signal handler runs on the main thread, which may be inside start().
        self._lock = threading.RLock()
        self._live: set[subprocess.Popen[Any]] = set()
        self.stopped = False
        _GROUPS.add(self)

    def start(self, args: Any, **popen: Any) -> subprocess.Popen[Any]:
        with self._lock, _held_signals():
            if self.stopped:
                raise Stopped()
            proc = subprocess.Popen(args, start_new_session=True, **popen)
            self._live.add(proc)
            return proc

    def forget(self, proc: subprocess.Popen[Any]) -> None:
        with self._lock:
            self._live.discard(proc)

    def stop(self) -> None:
        with self._lock:
            self.stopped = True
            live = list(self._live)
        for proc in live:
            _signal(proc)
        deadline = time.monotonic() + _GRACE
        while time.monotonic() < deadline and any(proc.poll() is None for proc in live):
            time.sleep(0.05)
        for proc in live:
            _signal(proc, hard=True)


_DEFAULT = Children()
CURRENT: ContextVar[Children] = ContextVar("trinity_children", default=_DEFAULT)


def raise_if_stopped() -> None:
    if CURRENT.get().stopped:
        raise Stopped()


def stop_all() -> None:
    for group in list(_GROUPS):
        group.stop()


def stop_on_signals(*, die: bool) -> None:
    """Ctrl-C, a kill and a closed terminal stop every program first. Then the process ends as it would have:
    by the signal itself when `die` (the MCP server, whose stdin reader would hold up a normal exit), or for
    Ctrl-C by KeyboardInterrupt. Main thread only."""
    def handler(signum: int, _frame: Any) -> None:
        stop_all()
        if signum == signal.SIGINT and not die:
            raise KeyboardInterrupt
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    for signum in stop_signals():
        on_signal(signum, handler)


def stop_signals() -> list[int]:
    """The signals that end a run here. One this process was started to ignore stays ignored: `nohup` is that."""
    known = [getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, name)]
    return [s for s in known if signal.getsignal(s) is not signal.SIG_IGN]


def _signal(proc: subprocess.Popen[Any], hard: bool = False) -> None:
    """To the whole group: the program leads its own session, and what it started may outlive it."""
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL if hard else signal.SIGTERM)
        else:                       # Windows has no groups to signal
            proc.kill()
    except (ProcessLookupError, PermissionError):
        pass


def _feed(pipe: Any, text: Any) -> None:
    try:
        with pipe:
            pipe.write(text)
    except (OSError, ValueError):
        pass            # it ended without reading everything, which is its own business


def run(args: Any, *, input: Any = None, timeout: float | None = None, **popen: Any) -> subprocess.CompletedProcess[Any]:
    """`subprocess.run` for a program that belongs to the current group.

    The same contract: a timeout or any other exception kills the program and is raised, and nothing is read
    after the kill, because a process that left the group can hold the pipe open for as long as it lives."""
    group = CURRENT.get()
    if input is not None:
        popen["stdin"] = subprocess.PIPE
    else:
        popen.setdefault("stdin", subprocess.DEVNULL)
    end = None if timeout is None else time.monotonic() + timeout
    proc = group.start(args, **popen)
    try:
        with proc:
            try:
                if input is not None:
                    # On a thread of its own: `communicate` forgets what it has not sent yet when a look interrupts
                    # it, so a program that began to read after the first look waited for the rest until its timeout.
                    pipe, proc.stdin = proc.stdin, None
                    threading.Thread(target=_feed, args=(pipe, input), daemon=True).start()
                while True:
                    left = _LOOK_EVERY if end is None else min(_LOOK_EVERY, max(0.0, end - time.monotonic()))
                    try:
                        out, err = proc.communicate(timeout=left)
                        break
                    except subprocess.TimeoutExpired as exc:
                        if group.stopped:
                            raise Stopped() from None
                        if proc.poll() is not None:
                            _signal(proc, hard=True)    # it ended, and a program it left behind holds its output open
                        if end is not None and time.monotonic() >= end:
                            raise subprocess.TimeoutExpired(args, timeout or 0, exc.output, exc.stderr) from None
            except Stopped:
                raise       # stop() is ending it: the two seconds it gives a CLI are to end its own tools
            except BaseException:
                _signal(proc, hard=True)
                raise
        _signal(proc, hard=True)        # what it started and did not end, such as a test's own server
    finally:
        group.forget(proc)
    if group.stopped:
        raise Stopped()
    return subprocess.CompletedProcess(args, proc.returncode, out, err)
