"""Reading transcripts into the prompt store (incremental_ingest.py), on real files.

The store is the only copy of many prompts, and this runs unattended, so what matters is: nothing
is stored twice, nothing is passed over for good, and one bad file or a short deadline costs only
that file or that pass.
"""
from __future__ import annotations

import json
import os
import time

import pytest

from trinity_local import incremental_ingest as II
from trinity_local import watch_runtime
from trinity_local.incremental_ingest import ingest_recent, last_full_read
from trinity_local.prompt_store import Stored, read_prompts, stored_prompts
from trinity_local.registry import INGEST_SOURCES
from trinity_local.state_paths import ingest_cursors_path


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / ".trinity"))
    (tmp_path / ".claude" / "projects" / "proj").mkdir(parents=True)
    return tmp_path


def _line(role: str, text: str, session: str, second: int) -> str:
    content = text if role == "user" else [{"type": "text", "text": text}]
    return json.dumps({"type": role, "sessionId": session, "timestamp": f"2026-06-01T10:00:{second:02d}Z",
                       "message": {"role": role, "content": content, "model": "claude-opus-4"}}) + "\n"


def _session(home, name: str, *prompts: str, mtime: float | None = None):
    path = home / ".claude" / "projects" / "proj" / f"{name}.jsonl"
    path.write_text("".join(_line("user", p, name, 2 * i) + _line("assistant", f"answer {i}", name, 2 * i + 1)
                            for i, p in enumerate(prompts)), encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _texts() -> list[str]:
    return sorted(n.text for n in read_prompts())


def _entry(source: str) -> dict:
    return json.loads(ingest_cursors_path().read_text(encoding="utf-8"))[source]


def _seed_cursors(entries) -> None:
    ingest_cursors_path().parent.mkdir(parents=True, exist_ok=True)
    ingest_cursors_path().write_text(entries if isinstance(entries, str) else json.dumps(entries), encoding="utf-8")


def test_a_session_is_read_once_and_a_grown_one_adds_only_what_is_new(home):
    path = _session(home, "s1", "structure a floor-plan engine")
    first = ingest_recent(sources=["claude"])
    assert (first.scanned, first.added) == (1, 1) and _texts() == ["structure a floor-plan engine"]
    node = read_prompts()[0]
    assert node.following_assistant_text == "answer 0" and node.model == "claude-opus-4"
    assert not hasattr(node, "embedding") and '"embedding"' not in json.dumps(node.to_dict())

    again = ingest_recent(sources=["claude"])
    assert (again.added, again.skipped_unchanged) == (0, 1), "an unchanged file is not opened again"

    _session(home, "s1", "structure a floor-plan engine", "now add the second storey", mtime=path.stat().st_mtime + 5)
    grown = ingest_recent(sources=["claude"])
    assert (grown.added, grown.skipped_existing) == (1, 1)
    assert _texts() == ["now add the second storey", "structure a floor-plan engine"]


def test_files_written_in_the_same_second_as_the_cursor_are_still_read(home):
    """An export or a sync writes many files with one mtime. A strict `>` boundary would lose
    every one that a deadline left behind."""
    _session(home, "a", "the first of the batch", mtime=1000.0)
    ingest_recent(sources=["claude"])
    _session(home, "b", "its sibling, same mtime", mtime=1000.0)
    assert ingest_recent(sources=["claude"]).added == 1


def test_one_bad_file_costs_only_itself(home, monkeypatch):
    _session(home, "good", "a prompt worth keeping")
    bad = _session(home, "bad", "never reached")
    real = watch_runtime._parse_source_path
    monkeypatch.setattr(watch_runtime, "_parse_source_path",
                        lambda source, path: 1 / 0 if path == bad else real(source, path))
    result = ingest_recent(sources=["claude"])
    assert (result.added, result.skipped_parse) == (1, 1)


def test_a_prompt_that_cannot_be_written_is_not_passed_over(home, monkeypatch):
    """The cursor moves past a file only once its prompts are on disk: a full disk must not turn
    into prompts nobody ever reads again."""
    _session(home, "s1", "do not lose this one")

    def full_disk(nodes):
        raise OSError("no space left on device")
    monkeypatch.setattr(II, "append_prompts", full_disk)
    with pytest.raises(OSError):
        ingest_recent(sources=["claude"])
    monkeypatch.undo()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TRINITY_HOME", str(home / ".trinity"))
    assert ingest_recent(sources=["claude"]).added == 1


def test_a_deadline_keeps_what_was_read_and_leaves_the_rest_for_next_time(home, monkeypatch):
    for i in range(6):
        _session(home, f"s{i}", f"prompt number {i} of the backlog", mtime=1000.0 + i)
    real, clock = watch_runtime._parse_source_path, [0.0]

    def slow(source, path):
        clock[0] += 1.0
        return real(source, path)
    monkeypatch.setattr(watch_runtime, "_parse_source_path", slow)
    monkeypatch.setattr(II.time, "monotonic", lambda: clock[0])
    short = ingest_recent(sources=["claude"], deadline_s=2.5)
    assert short.deadline_hit and short.added == 3
    assert "scanned_at" not in _entry("claude"), "a source cut short has not been read to its end"
    rest = ingest_recent(sources=["claude"], deadline_s=30)
    assert short.added + rest.added == 6 and "scanned_at" in _entry("claude")


# ---- a prompt that is never read again (release sweep of 1.8.0, 2026-12-26) --------------------

def test_a_prompt_whose_end_was_edited_or_whose_answer_came_later_is_stored_again(home):
    long = "the plan for the floor engine, step by step, " * 6
    path = _session(home, "s1", long + "and keep walls")
    path.write_text(_line("user", long + "and keep walls", "s1", 0), encoding="utf-8")      # no answer yet
    assert ingest_recent(sources=["claude"]).added == 1 and read_prompts()[0].following_assistant_text == ""
    _session(home, "s1", long + "and keep walls", mtime=time.time() + 5)
    assert ingest_recent(sources=["claude"]).added == 1
    node, = read_prompts()
    assert (node.following_assistant_text, node.model) == ("answer 0", "claude-opus-4")
    _session(home, "s1", long + "and drop walls", mtime=time.time() + 9)
    assert ingest_recent(sources=["claude"]).added == 1 and _texts() == [long + "and drop walls"]
    # A copy that still ends the old way is read after it: known, so no new row, and the newer words stay.
    _session(home, "s1", long + "and keep walls", mtime=time.time() + 12)
    assert ingest_recent(sources=["claude"]).added == 0 and _texts() == [long + "and drop walls"]
    path.write_text(_line("user", long + "and drop walls", "s1", 0), encoding="utf-8")      # the answer is gone again
    os.utime(path, (time.time() + 20,) * 2)
    assert ingest_recent(sources=["claude"]).added == 0, "what is stored has more"


def test_a_rewrite_of_the_same_length_is_read(home):
    _session(home, "s1", "keep the walls", mtime=1000.0)
    ingest_recent(sources=["claude"])
    _session(home, "s1", "drop the walls", mtime=1001.0)
    assert ingest_recent(sources=["claude"]).added == 1


def test_a_file_that_could_not_be_opened_is_read_once_it_can(home):
    bad = _session(home, "a", "typed behind a closed door", mtime=1000.0)
    _session(home, "b", "typed later", mtime=2000.0)
    bad.chmod(0)
    if os.access(bad, os.R_OK):
        pytest.skip("this user may read everything")
    first = ingest_recent(sources=["claude"])
    assert (first.added, first.skipped_parse) == (1, 1)
    bad.chmod(0o600)
    os.utime(bad, (1000.0, 1000.0))
    assert ingest_recent(sources=["claude"]).added == 1 and len(_texts()) == 2
    assert _entry("claude")["unread"] == [] and ingest_recent(sources=["claude"]).added == 0


def test_a_file_that_was_closed_even_to_a_look_is_read_later(home, monkeypatch):
    """MUTATION: skip it when stat() fails and the cursor passes it by for good."""
    from pathlib import Path
    shut = _session(home, "a", "typed behind a closed door", mtime=1000.0)
    _session(home, "b", "typed later", mtime=2000.0)
    closed = [True]

    def guard(real):
        def ask(*args, **kw):
            if closed[0] and any(isinstance(a, Path) and a.name == shut.name for a in args):
                raise PermissionError(13, "closed")
            return real(*args, **kw)
        return ask
    monkeypatch.setattr(Path, "stat", guard(Path.stat))
    monkeypatch.setattr(watch_runtime, "_parse_source_path", guard(watch_runtime._parse_source_path))
    ingest_recent(sources=["claude"])
    assert _entry("claude")["unread"] == [str(shut)]
    ingest_recent(sources=["claude"])
    assert _entry("claude")["unread"] == [str(shut)]
    closed[0] = False
    ingest_recent(sources=["claude"])
    assert _entry("claude")["unread"] == [] and "typed behind a closed door" in " ".join(_texts())


def test_a_file_that_was_deleted_unread_is_let_go(home, monkeypatch):
    path = _session(home, "a", "gone tomorrow", mtime=1000.0)
    monkeypatch.setattr(watch_runtime, "_parse_source_path", lambda *a: 1 / 0)
    ingest_recent(sources=["claude"])
    assert _entry("claude")["unread"] == [str(path)]
    path.unlink()
    ingest_recent(sources=["claude"])
    assert _entry("claude")["unread"] == []


def test_giving_up_on_unreadable_files_is_said(home, monkeypatch, capsys):
    """MUTATION: drop the message and the oldest of too many is forgotten without a word."""
    paths = [_session(home, name, "x", mtime=1000.0 + n) for n, name in enumerate("abc")]
    monkeypatch.setattr(watch_runtime, "_parse_source_path", lambda *a: 1 / 0)
    monkeypatch.setattr(II, "_MAX_UNREAD", 2)
    ingest_recent(sources=["claude"])
    said = capsys.readouterr().err
    assert len(_entry("claude")["unread"]) == 2 and "1 claude transcript could not be read" in said and str(paths[0]) in said


def test_a_file_that_changes_during_the_pass_does_not_carry_the_cursor_past_the_rest(home, monkeypatch):
    first = _session(home, "a", "read in time", mtime=1000.0)
    _session(home, "b", "left for the next pass", mtime=2000.0)
    real, clock = watch_runtime._parse_source_path, [0.0]

    def slow(source, path):
        clock[0] += 5.0
        os.utime(first, (3000.0, 3000.0))
        return real(source, path)
    monkeypatch.setattr(watch_runtime, "_parse_source_path", slow)
    monkeypatch.setattr(II.time, "monotonic", lambda: clock[0])
    assert ingest_recent(sources=["claude"], deadline_s=1).added == 1
    assert ingest_recent(sources=["claude"], deadline_s=60).added == 1


def test_a_large_batch_with_one_time_is_read_a_part_at_a_time(home, monkeypatch):
    """Only one file at the boundary was remembered, so each short pass read the same first ones."""
    for i in range(7):
        _session(home, f"s{i}", f"number {i} of the batch", mtime=1000.0)
    real, clock = watch_runtime._parse_source_path, [0.0]

    def slow(source, path):
        clock[0] += 1.0
        return real(source, path)
    monkeypatch.setattr(watch_runtime, "_parse_source_path", slow)
    monkeypatch.setattr(II.time, "monotonic", lambda: clock[0])
    assert [ingest_recent(sources=["claude"], deadline_s=1.5).added for _ in range(4)] == [2, 2, 2, 1]


def test_loading_the_store_does_not_use_up_the_deadline(home, monkeypatch):
    _session(home, "s1", "read all the same")
    clock = [0.0]
    monkeypatch.setattr(II, "stored_prompts", lambda: clock.__setitem__(0, 99.0) or Stored())
    monkeypatch.setattr(II.time, "monotonic", lambda: clock[0])
    assert ingest_recent(sources=["claude"], deadline_s=5).added == 1


def test_another_codex_home_is_read_from_its_start(home, monkeypatch):
    def rollout(root, name, text, mtime):
        path = root / "sessions" / f"rollout-{name}.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("\n".join(json.dumps({"type": k, "timestamp": "2026-06-01T10:00:00Z", "payload": p}) for k, p in (
            ("session_meta", {"id": name}),
            ("response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}))))
        os.utime(path, (mtime, mtime))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    rollout(home / ".codex", "a", "typed at home", 5000.0)
    assert ingest_recent(sources=["codex"]).added == 1
    rollout(home / "work", "b", "typed at work, earlier", 1000.0)
    monkeypatch.setenv("CODEX_HOME", str(home / "work"))
    assert ingest_recent(sources=["codex"]).added == 1
    monkeypatch.delenv("CODEX_HOME")
    assert ingest_recent(sources=["codex"]).skipped_unchanged == 1, "and each keeps its own place"


def test_a_cowork_audit_file_closed_to_us_is_not_an_absent_one(home, monkeypatch):
    """From Python 3.14 on Path.exists answers False for both, and the session counted as read."""
    from pathlib import Path

    from trinity_local.watch_runtime import files_of
    folder = home / "local_1"
    folder.mkdir()
    assert files_of("cowork", home / "local_1.json") == [home / "local_1.json"]
    monkeypatch.setattr(Path, "exists", lambda p, **k: False)
    folder.chmod(0)
    try:
        with pytest.raises(PermissionError):
            files_of("cowork", home / "local_1.json")
    finally:
        folder.chmod(0o700)


def test_a_cowork_session_is_read_when_its_audit_file_grows(home):
    root = home / "Library" / "Application Support" / "Claude" / "local-agent-mode-sessions" / "x"
    (root / "local_1").mkdir(parents=True)
    (root / "local_1.json").write_text(json.dumps({"sessionId": "c1"}))
    os.utime(root / "local_1.json", (1000.0, 1000.0))
    audit = root / "local_1" / "audit.jsonl"
    for n, mtime in ((1, 2000.0), (2, 3000.0)):
        audit.write_text("".join(_line("user", f"cowork prompt {i}", "c1", i) for i in range(n)))
        os.utime(audit, (mtime, mtime))
        assert ingest_recent(sources=["cowork"]).added == 1
    assert _texts() == ["cowork prompt 0", "cowork prompt 1"]


def test_the_cursor_file_of_1_7_408_is_carried_on(home):
    path = _session(home, "s1", "read by the old version", mtime=1000.0)
    _seed_cursors({"claude": {"last_mtime": 1000.0, "drained_path": str(path), "drained_size": path.stat().st_size}})
    assert ingest_recent(sources=["claude"]).skipped_unchanged == 1


def _order(monkeypatch, cursors: dict, sources=None) -> list[str]:
    _seed_cursors(cursors)
    seen: list[str] = []
    monkeypatch.setattr(watch_runtime, "recent_files", lambda source, since, also: seen.append(source) or [])
    ingest_recent(sources=sources, deadline_s=30)
    return seen


def test_the_source_looked_at_longest_ago_goes_first(home, monkeypatch):
    """In a fixed order the large CLI sources used up the deadline and the browser sources were
    not read for thirteen days (2026-07-26). A drained source whose newest file is old has an old
    last_mtime for ever, so the order goes by scanned_at."""
    now = time.time()
    fresh = {s: {"last_mtime": now - 5, "scanned_at": now - 5} for s in INGEST_SOURCES}
    stalest = INGEST_SOURCES[-1]
    assert _order(monkeypatch, {**fresh, stalest: {"last_mtime": now, "scanned_at": now - 9e5}})[0] == stalest
    assert _order(monkeypatch, {"codex": {"last_mtime": now - 9e6, "scanned_at": now - 1},
                                "claude": {"last_mtime": now - 60, "scanned_at": now - 9e5}},
                  ["codex", "claude"]) == ["claude", "codex"]
    assert _order(monkeypatch, {"claude": {"last_mtime": now}}, ["claude", "codex"])[0] == "codex", "never read"
    assert set(_order(monkeypatch, {})) == set(INGEST_SOURCES), "no list means every source"


def test_last_full_read_is_the_stalest_source(home):
    """The daily pass goes by this. A pass that ran out of time must not count as today's."""
    assert last_full_read() is None
    now = time.time()
    _seed_cursors({s: {"last_mtime": 1.0, "scanned_at": now} for s in INGEST_SOURCES[1:]})
    assert last_full_read() is None, "one source was never read to its end"
    _seed_cursors({s: {"last_mtime": 1.0, "scanned_at": now - i} for i, s in enumerate(INGEST_SOURCES)})
    assert last_full_read() == now - len(INGEST_SOURCES) + 1


@pytest.mark.parametrize("bad", ["[1, 2]", "null", "{oops", '{"claude": 1500.0}', "[" * 200_000, '{"claude": {"last_mtime": 1' + "0" * 5000 + "}}",
                                 '{"claude": {"last_mtime": "x", "scanned_at": [], "drained_size": "y"}}'],
                         ids=["a list", "null", "broken", "a number for a source", "deep nesting", "long number", "wrong types"])
def test_a_damaged_cursor_file_means_reading_again_from_the_start(home, bad):
    _session(home, "s1", "still read after the damage")
    _seed_cursors(bad)
    assert last_full_read() is None
    assert ingest_recent(sources=["claude"]).added == 1


def test_the_command_reads_the_named_sources_or_all_of_them(home, capsys):
    from trinity_local.main import build_parser
    _session(home, "s1", "typed at the terminal")
    for argv, sources in ((["--source", "claude"], {"claude"}), ([], set(INGEST_SOURCES))):
        args = build_parser().parse_args(["ingest-recent", *argv])
        args.handler(args)
        assert set(json.loads(capsys.readouterr().out)["sources"]) == sources
    assert _texts() == ["typed at the terminal"]
    argv = ["ingest-recent"] + [a for s in INGEST_SOURCES for a in ("--source", s)]
    assert build_parser().parse_args(argv).sources == list(INGEST_SOURCES)


# ---- a pass that is stopped, and a store from before an update (release sweep of 1.8.1, 2026-12-28) ----

class _Stopped(BaseException):
    """As a signal would: nothing after it runs."""


def _stop_at(monkeypatch, n: int, seconds_each: float) -> list[str]:
    """Each file takes that long to read, and the pass is stopped at the n-th. Returns what is read, as it is read."""
    real, clock, read = watch_runtime._parse_source_path, [0.0], []

    def slow(source, path):
        if len(read) == n:
            raise _Stopped
        read.append(path.stem)
        clock[0] += seconds_each
        return real(source, path)
    monkeypatch.setattr(watch_runtime, "_parse_source_path", slow)
    monkeypatch.setattr(II.time, "monotonic", lambda: clock[0])
    return read


def test_a_pass_that_is_stopped_goes_on_where_it_was(home, monkeypatch):
    """The place was written down only at the end of all sources: a `plan` that ended first began again at the oldest file."""
    for i in range(6):
        _session(home, f"s{i}", f"prompt number {i} of the backlog", mtime=1000.0 + i)
    first = _stop_at(monkeypatch, 4, seconds_each=3.0)
    with pytest.raises(_Stopped):
        ingest_recent(sources=["claude"], deadline_s=300)
    assert first == ["s0", "s1", "s2", "s3"] and "scanned_at" not in _entry("claude")
    monkeypatch.undo()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TRINITY_HOME", str(home / ".trinity"))
    again = ingest_recent(sources=["claude"])
    assert (again.added, again.skipped_existing) == (2, 0) and len(_texts()) == 6


def test_a_source_that_is_done_stays_done_when_the_next_one_is_stopped(home, monkeypatch):
    _session(home, "s1", "read in a moment")
    codex = home / ".codex" / "sessions" / "rollout-a.jsonl"
    codex.parent.mkdir(parents=True)
    codex.write_text("{}")
    _stop_at(monkeypatch, 1, seconds_each=0.0)
    with pytest.raises(_Stopped):
        ingest_recent(sources=["claude", "codex"], deadline_s=300)
    assert "scanned_at" in _entry("claude")


def test_a_source_that_is_slow_to_list_is_read_one_file_at_a_time(home, monkeypatch):
    for i in range(3):
        _session(home, f"s{i}", f"number {i} of a long list", mtime=1000.0 + i)
    real, clock = watch_runtime.recent_files, [0.0]

    def slow(*args):
        clock[0] += 10.0
        return real(*args)
    monkeypatch.setattr(watch_runtime, "recent_files", slow)
    monkeypatch.setattr(II.time, "monotonic", lambda: clock[0])
    assert [ingest_recent(sources=["claude"], deadline_s=5).added for _ in range(4)] == [1, 1, 1, 0]


def test_an_unread_file_with_the_time_of_a_read_one_is_seen(home):
    """`status` said there was no history beside a transcript that the next pass read."""
    assert not II.anything_unread()
    path = _session(home, "a", mtime=1000.0)
    ingest_recent(sources=["claude"])
    assert not II.anything_unread()
    _session(home, "b", "its sibling, same mtime", mtime=1000.0)
    assert II.anything_unread()
    ingest_recent(sources=["claude"])
    assert not II.anything_unread()
    path.write_text(_line("user", "typed in the same second", "a", 0))
    os.utime(path, (1000.0, 1000.0))
    assert II.anything_unread() and ingest_recent(sources=["claude"]).added == 1


@pytest.mark.parametrize("at", ["-1e99", "NaN", "1e99"])
def test_a_time_that_is_none_is_no_time_of_a_reading(home, at):
    _seed_cursors("{" + ", ".join(f'"{s}": {{"scanned_at": {at}}}' for s in INGEST_SOURCES) + "}")
    assert last_full_read() is None


@pytest.mark.parametrize("last", ["Working on it. Done: the walls stay.", "Done."])
def test_the_last_answer_is_stored_and_an_earlier_one_does_not_come_back(home, last):
    """A pass that came while the model was at work kept its first words for good, also when the answer was a shorter one."""
    now = time.time()
    for n, answer in enumerate(("Working on it", last, "Working on it")):
        path = home / ".claude" / "projects" / "proj" / "s1.jsonl"
        path.write_text(_line("user", "keep the walls", "s1", 0) + _line("assistant", answer, "s1", 1))
        os.utime(path, (now + n, now + n))
        assert ingest_recent(sources=["claude"]).added == (n < 2)
    assert [node.following_assistant_text for node in read_prompts()] == [last]


def test_a_prompt_that_gets_another_number_is_not_stored_again(home, monkeypatch):
    """An id holds the number of the prompt. A message before it that counted as no prompt then (a council's question, which
    is remembered for a week), and does now, gave every later prompt of the conversation a second row."""
    from trinity_local import ingest
    real, dropped = ingest._is_user_facing_prompt, ["the question a council was asked"]
    monkeypatch.setattr(ingest, "_is_user_facing_prompt", lambda m, **k: m.text not in dropped and real(m, **k))
    prompts = ("the question a council was asked", "keep the walls", "yes", "drop the walls", "yes")
    now = time.time()
    _session(home, "s1", *prompts, mtime=now - 9)
    assert ingest_recent(sources=["claude"]).added == 4
    before = {n.id: n.text for n in read_prompts()}
    dropped.clear()
    _session(home, "s1", *prompts, mtime=now - 5)
    assert ingest_recent(sources=["claude"]).added == 1
    after = {n.id: n.text for n in read_prompts()}
    assert before.items() <= after.items() and sorted(after.values()) == sorted(prompts)
    _session(home, "s1", *prompts, "yes", mtime=now)
    assert ingest_recent(sources=["claude"]).added == 1, "typed once more, it is one more prompt"
    assert len(stored_prompts().versions) == 6
