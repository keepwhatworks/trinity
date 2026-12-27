"""Ctrl-C, a closed terminal and a cancelled MCP call end the programs a run started, and start no more.

Each runs in its own session, so no signal of the terminal reaches it: up to three paid CLIs ran on after the
council said it had stopped (sweep of 2026-12-26)."""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from trinity_local import children
from trinity_local.runtime_env import run_with_runtime_env

PY = sys.executable
SRC = str(Path(__file__).resolve().parents[1] / "src")


def _wait(what, seconds=15.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.05)
    return False


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def _sleeper(folder: Path) -> str:
    """A program that leaves its pid behind, with a child of its own that holds the pipe."""
    return (f"import os, subprocess, sys, time; subprocess.Popen(['sleep', '60']); "
            f"open(os.path.join({str(folder)!r}, str(os.getpid()) + '.pid'), 'w').close(); time.sleep(60)")


def _pids(folder: Path) -> list[int]:
    return [int(p.stem) for p in folder.glob("*.pid")]


# A command line that starts three programs on worker threads, as a council does.
_CLI = """
import sys
from concurrent.futures import ThreadPoolExecutor
from trinity_local import children
from trinity_local.runtime_env import run_with_runtime_env
children.stop_on_signals(die={die})
with ThreadPoolExecutor(3) as pool:
    list(pool.map(lambda _: run_with_runtime_env([sys.executable, "-c", {code!r}], timeout=60), range(3)))
"""


@pytest.mark.parametrize("signum,die", [(signal.SIGINT, False), (signal.SIGTERM, False), (signal.SIGHUP, False), (signal.SIGTERM, True)])
def test_a_signal_ends_every_program(tmp_path, signum, die):
    """MUTATION: drop stop_all() from the handler and the three programs outlive the command."""
    p = subprocess.Popen([PY, "-c", textwrap.dedent(_CLI.format(die=die, code=_sleeper(tmp_path)))],
                         env={**os.environ, "PYTHONPATH": SRC}, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        assert _wait(lambda: len(_pids(tmp_path)) == 3)
        p.send_signal(signum)
        assert p.wait(timeout=15) != 0
        assert _wait(lambda: not any(map(_alive, _pids(tmp_path))), 5), "a program outlived the run"
    finally:
        for pid in [p.pid, *_pids(tmp_path)]:
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


def test_a_cancelled_call_ends_its_own_programs_and_no_others(tmp_path):
    """The MCP server runs calls side by side. MUTATION: await asyncio.to_thread directly and the program lives."""
    pytest.importorskip("mcp")
    from trinity_local.mcp_server import _off_loop
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()

    def call(folder):
        return run_with_runtime_env([PY, "-c", _sleeper(folder)], timeout=60)

    async def go():
        a = asyncio.ensure_future(_off_loop(call, tmp_path / "a"))
        b = asyncio.ensure_future(_off_loop(call, tmp_path / "b"))
        while not (_pids(tmp_path / "a") and _pids(tmp_path / "b")):
            await asyncio.sleep(0.05)
        a.cancel()
        with pytest.raises(asyncio.CancelledError):
            await a
        ended = await asyncio.to_thread(_wait, lambda: not _alive(_pids(tmp_path / "a")[0]), 5)
        other = _alive(_pids(tmp_path / "b")[0])
        b.cancel()
        with pytest.raises(asyncio.CancelledError):
            await b
        return ended, other
    ended, other = asyncio.run(go())
    assert ended, "the cancelled call's program ran on"
    assert other, "another call's program was stopped too"


def test_a_stopped_run_starts_nothing_more():
    """Otherwise a killed member's retry, the fallback chairman or the next test would start after the stop."""
    group = children.Children()
    token = children.CURRENT.set(group)
    try:
        group.stop()
        with pytest.raises(children.Stopped):
            run_with_runtime_env([PY, "-c", "print(1)"])
        with pytest.raises(children.Stopped):
            children.raise_if_stopped()
    finally:
        children.CURRENT.reset(token)


@pytest.mark.parametrize("when", ["as it starts", "while the list is locked"])
def test_a_signal_while_a_program_starts_ends_that_one_too(monkeypatch, when):
    """The handler ran between the start and the list, found an empty list, and the program ran on."""
    started, real = [], subprocess.Popen

    def popen(*a, **k):
        if when == "while the list is locked":
            signal.raise_signal(signal.SIGTERM)
        started.append(real(*a, **k))
        if when == "as it starts":
            signal.raise_signal(signal.SIGTERM)
        return started[-1]
    monkeypatch.setattr(subprocess, "Popen", popen)
    group = children.Children()
    token = children.CURRENT.set(group)

    def handler(*_):
        group.stop()
        raise KeyboardInterrupt
    before = children.on_signal(signal.SIGTERM, handler)
    try:
        with pytest.raises(KeyboardInterrupt):
            children.run([PY, "-c", "import time; time.sleep(60)"])
        assert _wait(lambda: started[0].poll() is not None, 5)
    finally:
        signal.signal(signal.SIGTERM, before)
        children.CURRENT.reset(token)
        for p in started:
            p.kill()


def test_long_output_and_input_survive_the_repeated_looks(monkeypatch):
    """The wait looks up every half second; what was read before a look must not be lost."""
    monkeypatch.setattr(children, "_LOOK_EVERY", 0.05)
    code = "import sys, time; d = sys.stdin.read(); [(print(i, 'x' * 5000, flush=True), time.sleep(0.02)) for i in range(20)]; print(len(d))"
    r = run_with_runtime_env([PY, "-c", code], input="y" * 200_000, timeout=30)
    lines = r.stdout.splitlines()
    assert len(lines) == 21 and lines[-1] == "200000" and lines[19].startswith("19 ")


@pytest.mark.parametrize("size", [0, 1_000, 300_000])
def test_a_program_that_is_slow_to_read_gets_its_whole_input(monkeypatch, size):
    """A CLI that needs a second to start is normal, and a pipe holds 16 to 64 KB."""
    monkeypatch.setattr(children, "_LOOK_EVERY", 0.05)
    code = "import sys, time; time.sleep(0.6); print(len(sys.stdin.read()))"
    assert run_with_runtime_env([PY, "-c", code], input="y" * size, timeout=10).stdout.strip() == str(size)


def test_a_program_that_never_reads_can_still_end(monkeypatch):
    assert run_with_runtime_env([PY, "-c", "print('done')"], input="y" * 300_000, timeout=10).stdout.strip() == "done"
    with pytest.raises(subprocess.TimeoutExpired):
        run_with_runtime_env([PY, "-c", "import time; time.sleep(60)"], input="y" * 300_000, timeout=1)


def test_a_program_whose_input_cannot_be_sent_is_ended(monkeypatch):
    started, real = [], subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(real(*a, **k)) or started[-1])

    def no_thread(*_, **__):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(children.threading, "Thread", no_thread)
    with pytest.raises(RuntimeError):
        children.run([PY, "-c", "import time; time.sleep(60)"], input="x")
    assert started[0].poll() is not None


def test_every_outside_program_starts_here():
    """A Popen elsewhere in its own session would be out of reach again."""
    src = Path(SRC) / "trinity_local"
    found = [p.name for p in src.rglob("*.py") if "start_new_session" in p.read_text() and p.name != "children.py"]
    assert found == ["stale_pass.py"] or found == [], found      # stale_pass outlives its command on purpose


def test_a_stopped_program_gets_its_two_seconds(tmp_path):
    """A CLI ends its own tools when it is asked to. The worker killed it at its next look, half a second later.
    MUTATION: let run() kill on Stopped too."""
    import threading
    done = tmp_path / "tidied"
    script = f"trap 'sleep 1; touch {done}; exit 7' TERM; touch {tmp_path}/up; while :; do sleep 0.1; done"
    group = children.Children()

    def work():
        children.CURRENT.set(group)
        with pytest.raises(children.Stopped):
            run_with_runtime_env(["sh", "-c", script], timeout=30)
    worker = threading.Thread(target=work)
    worker.start()
    assert _wait((tmp_path / "up").exists)
    group.stop()
    worker.join(10)
    assert done.exists() and not worker.is_alive()
