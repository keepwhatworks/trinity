"""flag_followup counts places in a diff; these are the parts a wrong count would come from."""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "internal" / "experiments" / "flag_followup.py"
if not SCRIPT.exists():
    pytest.skip("internal/ is not in the public export", allow_module_level=True)


@pytest.fixture
def F(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("flag_followup", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

DIFF = """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -1,1 +1,4 @@ def load():
     x = 1
+    value = read_the_file(x)
+++ this line only looks like a file name
+    check_the_value(value)
@@ -40,1 +43,2 @@ def save():
     y = 2
+    write_the_file(y, value)
@@ -90,0 +95,1 @@ def tiny():
+    pass
diff --git a/rows.jsonl b/rows.jsonl
--- a/rows.jsonl
+++ b/rows.jsonl
@@ -1,0 +1,1 @@
+{"a": "a data row, not code"}
"""


def test_a_place_is_a_hunk_with_a_line_worth_following(F):
    assert [(h["file"], h["start"]) for h in F.places(DIFF)] == [("src/app.py", 1), ("src/app.py", 43)]


def test_a_concern_marks_only_the_place_it_names(F):
    hunks = F.places(DIFF)
    assert F.flagged("src/app.py:save", hunks) == {1}
    assert F.flagged("app.py:44", hunks) == {1} and F.flagged("src/app.py:L2", hunks) == {0}
    for nowhere in (None, "", "src/app.py", "other.py:save", "src/app.py:45", "src/app.py:500", "src/app.py:sav", "src/app.py:."):
        assert F.flagged(nowhere, hunks) == set(), nowhere


def test_a_place_is_unchanged_only_when_every_line_landed_in_time(F):
    hunk, at = F.places(DIFF)[0], F.when("2026-12-01T00:00:00Z")
    lines = ["value = read_the_file(x)", "++ this line only looks like a file name", "check_the_value(value)"]
    assert hunk["added"] == lines
    day = {n: [F.when(f"2026-{n}T00:00:00Z")] for n in ("11-20", "12-03", "12-30")}
    assert not F.changed(hunk, at, {"src/app.py": {x: day["12-03"] for x in lines}})
    for landed in ({}, {"src/app.py": {x: day["12-03"] for x in lines[:2]}},
                   {"src/app.py": {x: day["12-30"] for x in lines}}, {"src/app.py": {x: day["11-20"] for x in lines}},
                   {"b.py": {x: day["12-03"] for x in lines}}):
        assert F.changed(hunk, at, landed)


def test_what_landed_is_read_from_the_log_with_its_own_time(F, monkeypatch, tmp_path):
    shown = "\n".join(["@@LANDED@@ 2026-12-03T00:00:00Z", "", DIFF, "@@LANDED@@ 2026-12-01T00:00:00Z", "", DIFF])
    monkeypatch.setattr(F, "main_ref", lambda root: "main")
    monkeypatch.setattr(F.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0, "stdout": shown})())
    got = F.landed(tmp_path, "2026-11-01")
    assert got["src/app.py"]["check_the_value(value)"] == [F.when("2026-12-03T00:00:00Z"), F.when("2026-12-01T00:00:00Z")]


def test_reading_the_log_runs_no_program_the_repository_names(F, monkeypatch, tmp_path):
    def git(*a, text=None):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
                              check=True, capture_output=True, text=True, input=text).stdout.strip()
    git("init", "-q", "-b", "main")
    (tmp_path / ".gitattributes").write_text("*.py diff=own\n")
    program = tmp_path / "program"
    program.write_text('#!/bin/sh\ntouch "$(dirname "$0")/ran"\ncat "$1"\n'), program.chmod(0o755)
    git("config", "diff.own.textconv", str(program)), git("config", "gpg.program", str(program)), git("config", "log.showSignature", "true")
    (tmp_path / "app.py").write_text("value = read_the_file(x)\n")
    git("add", "."), git("commit", "-qm", "x")
    head, message = git("cat-file", "commit", "HEAD").split("\n\n", 1)    # signed, so that showing it asks gpg.program
    signed = head + "\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n x\n -----END PGP SIGNATURE-----\n\n" + message + "\n"
    git("update-ref", "HEAD", git("hash-object", "-t", "commit", "-w", "--stdin", text=signed))
    monkeypatch.setattr(F, "main_ref", lambda root: "main")
    assert "value = read_the_file(x)" in F.landed(tmp_path, "2020-01-01")["app.py"]
    assert not (tmp_path / "ran").exists()


def test_the_gap_compares_inside_one_run_and_refuses_a_handful(F):
    # In every run flagged and unflagged code change equally often. The busy run holds most flags, the quiet run most of
    # the rest, so putting the runs together would show a gap that is in neither.
    units = [(f"w{w}", run, 0, flag, run == "busy") for w in range(8)
             for run, many in (("busy", True), ("quiet", False)) for flag in (True, False) for _ in range(5 if flag is many else 1)]
    assert F.gap(units)["gap"] == 0.0
    assert F.gap([u for u in units if u[0] in ("w0", "w1")])["gap"] is None
