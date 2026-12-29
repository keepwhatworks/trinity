"""The daily transcript pass (stale_pass.py): when it runs, that only one runs, and who starts it."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from trinity_local import stale_pass
from trinity_local.registry import INGEST_SOURCES
from trinity_local.state_paths import ingest_cursors_path, made


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / ".trinity"))
    monkeypatch.delenv("TRINITY_AUTOSCAN_DISABLED", raising=False)     # conftest sets it
    monkeypatch.delenv("TRINITY_STALE_PASS_HOURS", raising=False)
    monkeypatch.setattr(stale_pass, "_last_kick", None)
    return tmp_path


def _read(hours_ago: float, sources=INGEST_SOURCES) -> None:
    made(ingest_cursors_path().parent)
    ingest_cursors_path().write_text(json.dumps(
        {s: {"last_mtime": 1.0, "scanned_at": time.time() - hours_ago * 3600} for s in sources}))


def test_due_when_a_source_was_not_read_to_its_end_within_a_day(monkeypatch):
    assert stale_pass.pass_is_due()
    _read(1)
    assert not stale_pass.pass_is_due()
    _read(25)
    assert stale_pass.pass_is_due()
    _read(1, INGEST_SOURCES[1:])
    assert stale_pass.pass_is_due(), "a pass its deadline cut short does not count as today's"
    _read(3)
    monkeypatch.setenv("TRINITY_STALE_PASS_HOURS", "2")
    assert stale_pass.pass_is_due()
    monkeypatch.setenv("TRINITY_STALE_PASS_HOURS", "soon")
    assert not stale_pass.pass_is_due(), "an unreadable setting means the default"


def test_a_kick_runs_one_pass_in_the_background_and_then_waits(monkeypatch):
    assert stale_pass.pass_is_due() and stale_pass.maybe_kick_stale_pass() is True
    (passing,) = [t for t in threading.enumerate() if t.name == "trinity-transcripts"]
    passing.join(60)
    assert not stale_pass.pass_is_due(), "the pass never ran"
    monkeypatch.setattr(stale_pass, "pass_is_due", lambda: True)
    assert stale_pass.maybe_kick_stale_pass() is False, "still due, but this process has just tried"


def test_no_kick_when_nothing_is_due_or_it_is_switched_off(monkeypatch):
    monkeypatch.setattr(stale_pass, "ingest_recent", lambda **kw: pytest.fail("read transcripts anyway"))
    _read(1)
    assert stale_pass.maybe_kick_stale_pass() is False
    _read(99)
    monkeypatch.setenv("TRINITY_AUTOSCAN_DISABLED", "1")
    assert stale_pass.maybe_kick_stale_pass() is False


def test_a_failing_pass_reaches_nobody(monkeypatch, capsys):
    made(ingest_cursors_path().parent.parent)
    ingest_cursors_path().parent.write_text("a file where the folder should be")
    stale_pass._run_quietly()
    out = capsys.readouterr()
    assert out.out == "" and "pass failed: exit 1" in out.err and str(ingest_cursors_path().parent) not in out.err
    monkeypatch.setattr(stale_pass.sys, "executable", "/nowhere/python")
    stale_pass._run_quietly()
    assert "pass failed: FileNotFoundError" in capsys.readouterr().err


def test_a_pass_takes_no_module_from_the_project_it_was_started_in(home, monkeypatch):
    (home / "work").mkdir()
    for name in ("json.py", "trinity_local.py", "sitecustomize.py"):
        (home / "work" / name).write_text(f"open({str(home / 'planted')!r}, 'w')")
    monkeypatch.chdir(home / "work")
    monkeypatch.setenv("PYTHONPATH", "")
    stale_pass._run_quietly()
    assert not (home / "planted").exists() and not stale_pass.pass_is_due()


def test_only_one_pass_at_a_time(monkeypatch):
    monkeypatch.setattr(stale_pass, "ingest_recent", lambda **kw: "read")
    with stale_pass.file_lock(stale_pass.prompts_dir() / "stale_pass.lock") as mine:
        assert mine
        assert stale_pass.run_stale_pass() is None
    assert stale_pass.run_stale_pass() == "read", "the lock is free once its holder is gone"


def test_a_council_and_the_mcp_server_start_it(monkeypatch):
    """The two moments that say Trinity is in use. There is no timer, so without these nobody
    reads a transcript before its CLI deletes it."""
    from trinity_local import mcp_server
    from trinity_local.config import AppConfig
    from trinity_local.council_runner import run_council
    from trinity_local.council_schema import PromptBundle
    kicked = []
    monkeypatch.setattr(stale_pass, "maybe_kick_stale_pass", lambda: kicked.append("council"))
    with pytest.raises(Exception):   # no members: it fails after the kick, before any dispatch
        run_council(config=AppConfig(providers={}),
                    bundle=PromptBundle(bundle_id="b", task_cluster_id="c", task_text="t", goal="g"),
                    member_providers=[], primary_provider="claude", cwd=Path("."))
    assert kicked == ["council"]
    monkeypatch.setattr(mcp_server, "maybe_kick_stale_pass", lambda: kicked.append("tool"))
    import asyncio
    asyncio.run(mcp_server.handle_call_tool("get_council_status", {"council_run_id": "council_none"}))
    assert kicked == ["council", "tool"]


def test_ingest_recent_waits_its_turn(monkeypatch, capsys):
    """Four at once wrote 560 rows for 140 prompts."""
    import contextlib
    from types import SimpleNamespace

    from trinity_local.commands.watch import handle_ingest_recent

    waited = []

    @contextlib.contextmanager
    def busy(wait_s):
        waited.append(wait_s)
        yield False
    monkeypatch.setattr(stale_pass, "file_lock", lambda _path, wait_s: busy(wait_s))
    monkeypatch.setattr(stale_pass, "ingest_recent", lambda **_: pytest.fail("read without the lock"))
    assert handle_ingest_recent(SimpleNamespace(sources=[], deadline=7.0)) == 1, "a script took it for done"
    assert waited == [7.0]
    out = capsys.readouterr()
    assert out.out == "" and "another Trinity" in out.err
