"""The daily transcript pass: keeps the prompt store current without a timer.

A council, a tool call or a new MCP server starts it when the last pass is a day old, so nothing
runs on a machine where Trinity is not being used. It has to run even for someone who never
builds a lens: CLIs delete old transcripts, and a prompt nobody read in time is gone.
"""
from __future__ import annotations

import os
import sys
import threading
import time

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


def _run_quietly() -> None:
    try:
        run_stale_pass()
    except Exception as exc:  # noqa: BLE001 — a background thread has nobody to raise to
        print(f"[transcripts] pass failed: {type(exc).__name__}", file=sys.stderr)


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
