"""The verify catch meter (council_8629a7e841d977a4): a catch is counted by exact name, followed to the agent's next
diff and to what landed, beside controls; absence is never a zero."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "internal" / "experiments" / "verify_catch_meter.py"
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="internal/ absent from the public export")


@pytest.fixture(scope="module")
def m():
    spec = importlib.util.spec_from_file_location("verify_catch_meter", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _diff(path: str, added: list[str], removed: tuple[str, ...] = ()) -> str:
    body = "".join(f"-{x}\n" for x in removed) + "".join(f"+{x}\n" for x in added)
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n{body}"


def test_only_an_exact_name_counts(m):
    lines = m.file_lines(_diff("src/app/rows.py", ["def parse_rows(text):", "    return text.split()"]))
    assert ("symbol", "parse_rows") in m.named("parse_rows drops the last row", lines)
    assert ("file", "src/app/rows.py") in m.named("rows.py has an off-by-one", lines)
    assert m.named("the parsing logic drops the last row", lines) == set()  # same subject, other words
    assert m.named("PARSE_ROWS drops a row", lines) == set()  # case differs: not the same name


def test_the_shuffled_control_cannot_match_names_a_diff_lacks(m):
    other = m.file_lines(_diff("web/view.js", ["const total = sumAll(items);"]))
    assert m.named("parse_rows drops the last row in rows.py", other) == set()


def test_changed_and_landed_are_exact(m):
    before = m.file_lines(_diff("a.py", ["x = parse_rows(t)"]))
    after = m.file_lines(_diff("a.py", ["x = parse_rows(t, keep_last=True)"]))
    same = m.file_lines(_diff("a.py", ["x = parse_rows(t)"]))
    e = ("symbol", "parse_rows")
    assert m.changed(e, before, after) and not m.changed(e, before, same)
    assert m.landed(e, after, {"x = parse_rows(t, keep_last=True)"})
    assert not m.landed(e, after, {"x = parse_rows(t)"})
    short = m.file_lines(_diff("a.py", ["y = 1"]))
    assert not m.landed(("file", "a.py"), short, {"y = 1"})  # under 12 characters proves nothing


def test_worktrees_map_to_their_main_checkout(m):
    assert m.main_repo_path("/u/projects/app/.claude/worktrees/fix-1/src") == Path("/u/projects/app")
    assert m.main_repo_path("/u/projects/app.worktrees/fix-1") == Path("/u/projects/app")
    assert m.main_repo_path("/u/projects/app/src") == Path("/u/projects/app/src")


def test_the_funnel_counts_a_catch_and_its_controls(m, monkeypatch):
    monkeypatch.setattr(m, "repo_root", lambda cwd: Path("/repo"))
    monkeypatch.setattr(m, "landed_lines", lambda root, files, at: {"x = parse_rows(t, keep_last=True)"})
    why = "parse_rows drops the last row"
    rows = [
        {"session": "s1", "at": "2026-11-02T10:00:00Z", "cwd": "/repo", "triage": "READ",
         "diff": _diff("a.py", ["x = parse_rows(t)"]) + _diff("b.py", ["unrelated_helper = 1"]),
         "concerns": [{"lab": "openai", "why": why}]},
        {"session": "s1", "at": "2026-11-02T10:05:00Z", "cwd": "/repo", "triage": "READ",
         "diff": _diff("a.py", ["x = parse_rows(t, keep_last=True)"]), "concerns": []},
        {"session": "s2", "at": "2026-11-02T11:00:00Z", "cwd": "/repo", "triage": "READ",
         "diff": _diff("c.py", ["value = compute_total(items)"]),
         "concerns": [{"lab": "google", "why": "compute_total ignores refunds"}]},  # no later call: absence
    ]
    w = m.measure(rows)["weeks"][m.week("2026-11-02T10:00:00Z")]
    assert w["named_catch"] == 1 and w["named_absent"] == 1
    assert w["catch_rate_named"] == 1.0  # the absent concern is not a zero
    assert w["clean_runs"] == 1 and w["unnamed_files"] == 1
    assert w["sessions_with_concern"] == 2 and w["sessions_with_catch"] == 1


def test_a_next_call_must_touch_the_named_file(m, monkeypatch):
    monkeypatch.setattr(m, "repo_root", lambda cwd: Path("/repo"))
    monkeypatch.setattr(m, "landed_lines", lambda root, files, at: set())
    rows = [
        {"session": "s1", "at": "2026-11-02T10:00:00Z", "cwd": "/repo", "triage": "READ",
         "diff": _diff("a.py", ["x = parse_rows(t)"]), "concerns": [{"lab": "openai", "why": "parse_rows is wrong"}]},
        {"session": "s1", "at": "2026-11-02T10:05:00Z", "cwd": "/repo", "triage": "READ",
         "diff": _diff("z.py", ["other_thing = parse_rows"]), "concerns": []},
    ]
    w = m.measure(rows)["weeks"][m.week("2026-11-02T10:00:00Z")]
    assert w.get("named_absent") == 1 and not w.get("named_catch")


def test_an_empty_or_missing_ledger_is_refused(m, monkeypatch, tmp_path):
    monkeypatch.setattr(m, "LEDGER", tmp_path / "missing.jsonl")
    with pytest.raises(SystemExit, match="REFUSED"):
        m.main()
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    monkeypatch.setattr(m, "LEDGER", empty)
    with pytest.raises(SystemExit, match="REFUSED"):
        m.main()
