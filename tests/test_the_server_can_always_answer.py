"""One slow call must not keep the server from answering the others: a health check, a cancel, a second question.
The server has one thread that reads messages; what grows with the user's data is read on another."""
from __future__ import annotations

import asyncio
import json
import sys
import threading

import pytest

from trinity_local import mcp_server
from trinity_local.state_paths import council_outcomes_dir, council_status_dir

READ: list[str] = []
WATCHED: list[str] = []


def _hook(event: str, args: tuple) -> None:
    if WATCHED and event == "open" and threading.current_thread() is threading.main_thread() and str(args[0]).startswith(WATCHED[0]):
        READ.append(str(args[0]))


sys.addaudithook(_hook)      # it cannot be taken out again; WATCHED switches it on

CALLS = {
    "a topic": ("trust", {"query": "orders in SQLite"}),
    "how many": ("trust", {}),
    "a council that is not there": ("get_council_status", {"council_run_id": "council_nowhere"}),
    "a council that is": ("get_council_status", {"council_run_id": "council_0003"}),
}


def _store(n: int) -> None:
    for folder in (council_outcomes_dir(), council_status_dir()):
        folder.mkdir(parents=True)
    for i in range(n):
        claim = {"claim": f"orders {i} belong in SQLite", "providers_for": ["claude"], "providers_against": ["codex"]}
        (council_outcomes_dir() / f"council_{i:04}.json").write_text(json.dumps(
            {"council_run_id": f"council_{i:04}", "bundle_id": f"b{i}", "created_at": "2026-12-01T00:00:00+00:00", "member_results": [],
             "routing_label": {"winner": "claude", "disagreed_claims": [claim]}, "metadata": {}}))
        (council_status_dir() / f"council_status_b{i}.json").write_text(json.dumps({"status": "completed", "council_id": f"council_{i:04}"}))


@pytest.mark.parametrize("name", CALLS)
def test_what_the_reading_thread_opens_does_not_grow_with_what_is_stored(tmp_path, monkeypatch, name):
    monkeypatch.setenv("TRINITY_AUTOSCAN_DISABLED", "1")
    counts = {}
    for n in (4, 40):
        home = tmp_path / str(n)
        monkeypatch.setenv("TRINITY_HOME", str(home))
        _store(n)
        READ.clear()
        WATCHED[:] = [str(home)]
        try:
            asyncio.run(mcp_server.handle_call_tool(*CALLS[name]))
        except mcp_server.ToolError:
            pass
        finally:
            WATCHED.clear()
        counts[n] = len(READ)
    assert counts[4] == counts[40] <= 3, counts


def test_the_watch_sees_a_read_on_this_thread(tmp_path):
    WATCHED[:] = [str(tmp_path)]
    READ.clear()
    (tmp_path / "x").write_text("x")
    WATCHED.clear()
    assert READ == [str(tmp_path / "x")]


@pytest.mark.parametrize("labs", [0, 1])
def test_labs_are_asked_for_their_versions_on_another_thread(tmp_path, monkeypatch, labs):
    """After a council of one lab the reply says how to get a second, and looking for that starts each lab's program."""
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.setenv("TRINITY_AUTOSCAN_DISABLED", "1")
    if labs:
        _store(1)
    asked = []
    monkeypatch.setattr("trinity_local.commands.council.handle_council_launch", lambda _args: {"council_run_id": "council_0000"})
    monkeypatch.setattr("trinity_local.health_checks.council_reduced_mode_guidance", lambda: asked.append(threading.current_thread()))
    asyncio.run(mcp_server.handle_call_tool("run_council", {"task": "SQLite or a file?"}))
    assert asked and threading.main_thread() not in asked


def test_the_end_of_a_council_is_told_on_a_thread_no_council_can_take(tmp_path, monkeypatch):
    """On the threads councils run on, a verdict that was there waited for another call's council."""
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.setenv("TRINITY_AUTOSCAN_DISABLED", "1")
    _store(1)
    told = []
    monkeypatch.setattr("trinity_local.commands.council.handle_council_launch", lambda _args: {"council_run_id": "council_0000"})
    monkeypatch.setattr("trinity_local.health_checks.council_reduced_mode_guidance", lambda: None)
    monkeypatch.setattr("trinity_local.mcp_features.mcp_progress", lambda *a, message="", **k: told.append((message, threading.current_thread())))
    asyncio.run(mcp_server.handle_call_tool("run_council", {"task": "SQLite or a file?"}))
    assert [t for m, t in told if m == "council complete" and t in mcp_server._LOOKUPS._threads], told
