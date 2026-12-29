"""verify measures kernel relevance: each green test reruns with the change's source
reverted (differential.py). A test still green without the change is vacuous and
does not make the kernel relevant; red tests keep STOP.

Built on a real throwaway git repo so the scratch copy, the reverse-apply and the
reruns are the production path, not mocks.
"""
from __future__ import annotations

import itertools
import subprocess
import sys
from pathlib import Path

import pytest

from trinity_local import differential
from trinity_local.verify import verify

PY = sys.executable


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                           *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path):
    """calc.py before the change: add() only. The change: add() handles None, and a new
    double(). Tests: one pins the new behaviour, one never touches the change, one imports
    the new symbol."""
    r = tmp_path / "proj"
    (r / "tests").mkdir(parents=True)
    (r / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (r / "tests" / "test_old.py").write_text("from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    _git(r, "init", "-q")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "before")
    (r / "calc.py").write_text("def add(a, b):\n    return (a or 0) + (b or 0)\n\n\ndef double(x):\n    return 2 * x\n")
    (r / "tests" / "test_none.py").write_text("from calc import add\n\ndef test_none():\n    assert add(None, 3) == 3\n")
    (r / "tests" / "test_double.py").write_text("from calc import double\n\ndef test_double():\n    assert double(4) == 8\n")
    _git(r, "add", "-A")
    return r, _git(r, "diff", "--cached")


def _crit(cid: str, test: str) -> dict:
    return {"id": cid, "kind": "test", "statement": cid,
            "command": f"PYTHONPATH=. {PY} -m pytest -q -p no:cacheprovider tests/{test}"}


def test_each_test_is_classified_against_the_reverted_change(repo):
    cwd, diff = repo
    out = verify([_crit("t_none", "test_none.py"), _crit("t_old", "test_old.py"),
                  _crit("t_double", "test_double.py")], diff, "", cwd, run_panel=False)
    m = out["differential"]
    assert m["ran"] and m["basis"] == "measured" and m["source_files"] == 1
    assert m["status"] == {"t_none": "detects", "t_old": "vacuous", "t_double": "no_load"}
    assert out["kernel"]["relevant"] is True and out["kernel"]["relevance_basis"] == "measured"
    assert out["unverified"] == ["t_old"]


def test_a_kernel_of_only_vacuous_tests_is_not_relevant(repo):
    """MUTATION: let relevance() count a vacuous test and the kernel turns relevant here."""
    cwd, diff = repo
    out = verify([_crit("t_old", "test_old.py")], diff, "", cwd, run_panel=False)
    assert out["kernel"]["green"] is True and out["kernel"]["relevant"] is False
    assert out["triage"] == "READ" and "no blocking test was seen to depend on this change" in out["reason"]


def test_a_red_test_still_stops_whatever_the_measurement(repo):
    cwd, diff = repo
    (cwd / "tests" / "test_red.py").write_text("def test_red():\n    assert False\n")
    out = verify([_crit("t_old", "test_old.py"), _crit("t_red", "test_red.py")], diff, "", cwd,
                 run_panel=False)
    assert out["triage"] == "STOP" and out["kernel"]["relevant"] is True


def test_relevance_stays_declared_when_nothing_can_be_measured(repo, monkeypatch):
    cwd, diff = repo
    tests_only = "".join("diff --git " + s for s in diff.split("diff --git ")[1:] if s.startswith("a/tests/"))
    out = verify([_crit("t_old", "test_old.py")], tests_only, "", cwd, run_panel=False)
    assert out["differential"]["ran"] is False and "only test files" in out["differential"]["reason"]
    assert out["kernel"]["relevant"] is True and out["kernel"]["relevance_basis"] == "declared"
    assert out["unverified"] == ["t_old"]           # nothing showed that it depends on the change
    stale = diff.replace("return (a or 0) + (b or 0)", "return (a or 0) + (b or 9)")
    out = verify([_crit("t_none", "test_none.py")], stale, "", cwd, run_panel=False)
    assert out["differential"]["ran"] is False and "reverse-apply" in out["differential"]["reason"]
    assert out["kernel"]["relevance_basis"] == "declared" and out["unverified"] == ["t_none"]
    bare = "".join(ln for ln in diff.splitlines(keepends=True) if not ln.startswith("diff --git "))
    assert verify([_crit("t_none", "test_none.py")], bare, "", cwd, run_panel=False)["unverified"] == ["t_none"]
    monkeypatch.setattr("trinity_local.differential.which_on_runtime_path", lambda name: None)
    assert "git" in verify([_crit("t_none", "test_none.py")], stale, "", cwd, run_panel=False)["differential"]["reason"]


def test_switched_off_it_does_not_run(repo):
    cwd, diff = repo
    out = verify([_crit("t_old", "test_old.py")], diff, "", cwd, run_panel=False, differential=False)
    assert out["differential"] is None and out["kernel"]["relevant"] is True


def test_the_original_tree_is_never_touched(repo):
    cwd, diff = repo
    before = (cwd / "calc.py").read_text()
    verify([_crit("t_none", "test_none.py")], diff, "", cwd, run_panel=False)
    assert (cwd / "calc.py").read_text() == before
    changed = [ln for ln in _git(cwd, "status", "--porcelain").splitlines() if "__pycache__" not in ln]
    assert changed == ["M  calc.py", "A  tests/test_double.py", "A  tests/test_none.py"]   # nothing reverted here


def test_source_patch_drops_test_sections_and_keeps_new_and_deleted_files():
    diff = ("diff --git a/src/x.py b/src/x.py\n--- a/src/x.py\n+++ b/src/x.py\n@@ -1 +1 @@\n-a\n+b\n"
            "diff --git a/tests/test_x.py b/tests/test_x.py\n--- a/tests/test_x.py\n+++ b/tests/test_x.py\n@@ -1 +1 @@\n-a\n+b\n"
            "diff --git a/new.py b/new.py\nnew file mode 100644\n--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+n\n"
            "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-g\n")
    text, n = differential.source_patch(diff)
    assert n == 3 and "tests/test_x.py" not in text and "new.py" in text and "gone.py" in text


def test_card_says_which_tests_test_the_change(repo):
    from trinity_local.commands.verify import render_card

    cwd, diff = repo
    out = verify([_crit("t_none", "test_none.py"), _crit("t_old", "test_old.py")], diff, "", cwd,
                 run_panel=False)
    card = render_card(out)
    assert "red without the change: it tests it" in card
    assert "VACUOUS: green without the change too" in card
    assert "[t_old]" in card.split("unverified:")[1]


def test_a_test_the_copy_cannot_reproduce_is_not_read_as_detecting(repo):
    """A test that is green only in the real tree (here: it needs a cache file the scratch
    copy leaves out) would read red after the revert for reasons that have nothing to do
    with the change. The control run marks it not_reproduced instead. MUTATION: drop the control
    run and it is reported as detecting the change."""
    cwd, diff = repo
    # The copy carries what git carries (2026-10-15), so the file the test needs is one git ignores.
    (cwd / ".gitignore").write_text("local_only/\n")
    (cwd / "local_only").mkdir()
    (cwd / "local_only" / "marker").write_text("x")
    (cwd / "tests" / "test_env.py").write_text(
        "from pathlib import Path\n\ndef test_env():\n    assert Path('local_only/marker').exists()\n")
    out = verify([_crit("t_env", "test_env.py")], diff, "", cwd, run_panel=False)
    assert out["differential"]["status"] == {"t_env": "not_reproduced"}
    assert "1 not reproduced" in out["differential"]["reason"]
    assert out["differential"]["ran"] is False and out["kernel"]["relevance_basis"] == "declared"


def test_a_relative_cwd_measures_like_an_absolute_one(repo, monkeypatch):
    """verify's CLI passes --cwd ".". Rewriting "." onto the scratch copy replaced every dot
    in the command, so nothing reproduced and relevance silently stayed declared (found
    dogfooding this check). MUTATION: put the relative spelling back in tree_spellings."""
    cwd, diff = repo
    monkeypatch.chdir(cwd)
    out = verify([_crit("t_none", "test_none.py"), _crit("t_old", "test_old.py")], diff, "", Path("."),
                 run_panel=False)
    assert out["differential"]["ran"] is True
    assert out["differential"]["status"] == {"t_none": "detects", "t_old": "vacuous"}


def test_a_test_that_never_uses_the_changed_code_does_not_count(repo):
    """`true` stayed green without the change and with its files gone, and kept the relevance its caller declared:
    with three approving labs the reason said would_skip (sweep of 1.8.0). MUTATION: take not_loaded out of
    differential._MEASURED."""
    cwd, diff = repo
    out = verify([{"id": "t", "kind": "test", "statement": "s", "command": "true"}], diff, "", cwd, run_panel=False)
    assert out["differential"]["status"] == {"t": "not_loaded"} and out["kernel"]["relevant"] is False
    assert out["unverified"] == ["t"] and "no blocking test was seen to depend" in out["reason"]


@pytest.mark.parametrize("ignored", [True, False])
def test_what_one_run_leaves_behind_does_not_decide_the_next(repo, ignored):
    """The control run made the file, the run without the change found it and failed, so any change at all was
    'detected'. MUTATION: take a copy.restore() out of differential.measure."""
    cwd, diff = repo
    if ignored:
        (cwd / ".gitignore").write_text("flag\n")
    made = differential.measure([("t", "test ! -e flag && touch flag")], diff, cwd)
    assert made["status"] == {"t": "not_loaded"}, made


def test_a_clean_tree_check_does_not_detect_the_revert(repo):
    """Taking the change out made the copy dirty, and that was read as the test noticing the change."""
    cwd, diff = repo
    _git(cwd, "commit", "-qm", "after")
    assert differential.measure([("t", "git diff --quiet HEAD")], diff, cwd)["status"] == {"t": "vacuous"}


def test_a_later_test_may_need_what_an_earlier_one_built(repo):
    cwd, diff = repo
    (cwd / ".gitignore").write_text("built.py\n")
    m = differential.measure([("build", "cp calc.py built.py"),
                              ("t", f"{PY} -c 'import built; assert built.add(None, 3) == 3'")], diff, cwd)
    assert m["status"]["t"] == "detects", m


def test_outside_git_the_copy_is_made_again(tmp_path):
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return (a or 0) + b\n")
    diff = ("diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n"
            "-    return a + b\n+    return (a or 0) + b\n")
    m = differential.measure([("made", "test ! -e flag && touch flag"),
                              ("t", f"{PY} -c 'import calc; assert calc.add(None, 3) == 3'")], diff, tmp_path)
    assert m["status"] == {"made": "not_loaded", "t": "detects"}, m
    assert not (tmp_path / "flag").exists()


@pytest.mark.parametrize("ends", itertools.product(("green", "failed", "timeout"), repeat=2))
def test_a_run_that_was_cut_off_settles_nothing(repo, monkeypatch, ends):
    """The test runs with the change, without it, and without the changed file. What is said of it rests only on runs
    that came to an end: a cut-off one says "timeout", whichever it was."""
    runs = iter(("green", *ends))
    monkeypatch.setattr(differential, "_run", lambda *a, **k: next(runs))
    cwd, diff = repo
    said = differential.measure([("t", "true")], diff, cwd)["status"]["t"]
    rests_on = ends[:1] if ends[0] != "green" else ends         # green without the change: is the file read at all?
    assert (said == "timeout") == ("timeout" in rests_on), (ends, said)
    if "timeout" not in rests_on:
        assert said == {("failed",): "detects", ("green", "failed"): "vacuous", ("green", "green"): "not_loaded"}[rests_on]


@pytest.mark.parametrize("statuses", [c for n in (1, 2, 3) for c in itertools.combinations(("detects", "no_load", "vacuous", "not_loaded", "timeout", "not_reproduced"), n)],
                         ids="+".join)
def test_what_the_undone_runs_say_about_relevance(statuses):
    """One test that depends on the change is enough. Without one, a test seen not to depend on it says no; a run that
    settled nothing leaves what the caller declared."""
    ids = [str(i) for i in range(len(statuses))]
    got = differential.relevance([{"id": i, "green": True} for i in ids], set(ids), {"ran": True, "status": dict(zip(ids, statuses, strict=True))})
    assert got is (True if {"detects", "no_load"} & {*statuses} else False if {"vacuous", "not_loaded"} & {*statuses} else None)
