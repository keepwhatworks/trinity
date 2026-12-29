"""The daily transcript pass: keeps the prompt store current without a timer.

A council, a tool call or a new MCP server starts it when the last pass is a day old, so nothing
runs on a machine where Trinity is not being used. It has to run even for someone who never
builds a lens: CLIs delete old transcripts, and a prompt nobody read in time is gone.
"""
from __future__ import annotations

import atexit
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import children
from .incremental_ingest import IngestResult, ingest_recent, last_full_read
from .state_paths import prompts_dir
from .utils import autoscan_disabled, file_lock

DEFAULT_STALE_HOURS = 24.0
_RETRY_S = 1800.0      # how soon this process may start another pass while one is still due
_DEADLINE_S = 300.0    # a first pass over years of history; a daily one takes about a minute


def pass_is_due() -> bool:
    try:
        limit = float(os.environ.get("TRINITY_STALE_PASS_HOURS", DEFAULT_STALE_HOURS))
    except ValueError:
        limit = DEFAULT_STALE_HOURS
    read_at = last_full_read()
    return read_at is None or time.time() - read_at >= limit * 3600


def run_stale_pass(*, wait_s: float = 0.0, sources: list[str] | None = None,
                   deadline_s: float = _DEADLINE_S) -> IngestResult | None:
    """Read new transcripts now. None when another process is still reading them after `wait_s`. Two passes at once
    (native Windows has no lock) store some prompts twice, and an id written twice is read once."""
    with file_lock(prompts_dir() / "stale_pass.lock", wait_s) as mine:
        return ingest_recent(sources=sources, deadline_s=deadline_s) if mine else None


# Like the server itself (install._SAFE_START), it takes no module from the folder it runs in.
_PASS = ("-E", "-c", "import sys; sys.path[:] = [sys.argv[1], *(p for p in sys.path if p)]; "
                     "from trinity_local.stale_pass import read_for_a_server; read_for_a_server()")
_reader = children.Children()
atexit.register(_reader.stop)


def read_for_a_server() -> None:
    """What the process of `_PASS` does. It ends with the server also when that is killed outright, which runs nothing at its
    end: a reading that hung then kept the lock, and no other could start."""
    server = os.getppid()

    def watch() -> None:
        while os.getppid() == server:
            time.sleep(1)
        os._exit(1)
    threading.Thread(target=watch, daemon=True).start()
    run_stale_pass()


def _run_quietly() -> None:
    """In a process of its own, and all it loaded is given back when it ends. A server lives for days, and there is one for
    each session: what a pass over a long history had needed stayed in every one of them (17 GB in five, 2026-12-28)."""
    children.CURRENT.set(_reader)
    try:
        done = children.run([sys.executable, *_PASS, str(Path(__file__).resolve().parents[1])], stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, errors="replace", timeout=_DEADLINE_S + 120)
        failed = f"exit {done.returncode}" if done.returncode else ""
        if done.stderr and not failed:          # its own warnings: files it could not read
            print(done.stderr, end="", file=sys.stderr)
    except children.Stopped:
        return
    except Exception as exc:      # a background thread has nobody to raise to
        failed = type(exc).__name__
    if failed:
        print(f"[transcripts] pass failed: {failed}", file=sys.stderr)       # without its words, which can hold a path


_last_kick: float | None = None


def maybe_kick_stale_pass() -> bool:
    """Start a pass in the background when one is due. Never blocks the caller or raises. Safe to
    call on every tool call: a server that runs for weeks has no other moment to notice."""
    global _last_kick
    now = time.monotonic()
    if autoscan_disabled() or (_last_kick is not None and now - _last_kick < _RETRY_S) or not pass_is_due():
        return False
    _last_kick = now
    threading.Thread(target=_run_quietly, name="trinity-transcripts", daemon=True).start()
    return True
