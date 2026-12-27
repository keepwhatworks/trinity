"""The catch audit on a made-up repository: what it may count, what it may show, and when it must give no verdict."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import threading
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "internal" / "experiments" / "catch_audit.py"
if not SCRIPT.exists():
    pytest.skip("internal/ is not in the public export", allow_module_level=True)

BASE = "import os\n\n\ndef load(path):\n    return open(path)\n\n\nFIRST = 1\nSECOND = 2\n\n\nSECRET_NAME = 'only in the file'\n"
REVIEWED = BASE.replace("    return open(path)\n", "    handle = open(path)\n    return handle.read_all()\n")
LANDED = REVIEWED.replace("handle.read_all()", "handle.read()  # read_all does not exist")


@pytest.fixture
def A(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("catch_audit", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "OUT", tmp_path / "out")
    monkeypatch.setattr(mod.F, "repository", lambda path: Path(path))
    return mod


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()

    def git(*a, at="2026-12-01T00:00:00Z"):
        return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a], check=True,
                              capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "GIT_COMMITTER_DATE": at, "GIT_AUTHOR_DATE": at}).stdout

    def commit(text, at):
        (root / "app.py").write_text(text)
        git("add", ".", at=at), git("commit", "-qm", "x", at=at)
        return git("rev-parse", "HEAD").strip()
    git("init", "-q", "-b", "main")
    base = commit(BASE, "2026-12-01T00:00:00Z")
    (root / "app.py").write_text(REVIEWED)
    diff = git("diff")
    git("checkout", "-q", "app.py")
    commit(LANDED, "2026-12-03T00:00:00Z")
    return {"repo": str(root), "base": base, "diff": diff, "at": "2026-12-02T00:00:00Z", "patch_id": "x", "exclude_lab": "claude",
            "readers": [{"lab": "openai", "provider": "codex"}], "concerns": [{"lab": "openai", "why": "read_all?", "where": "app.py:load"}]}


def lines(diff):
    return {x[1:].strip() for x in diff.split("\n")}


def test_a_changed_place_shows_the_edit_that_landed(A, repo):
    had = lines(repo["diff"]) | {"return handle.read()  # read_all does not exist"}
    found, count = A.look([repo], {("x", "2026-12-02T00:00"): True}, True, {Path(repo["repo"]): had})
    assert dict(count) == {"usable": 1} and found[0]["tested"] and found[0]["flagged"]
    assert "-    return handle.read_all()" in found[0]["edit"] and "+    return handle.read()  # read_all does not exist" in found[0]["edit"]
    assert "only in the file" not in json.dumps(found) and A.MASK in found[0]["edit"], "a line no reader was shown is masked"
    assert A.look([repo], {}, False, {Path(repo["repo"]): had}) == ([], {}), "its one place is flagged, so there is no unflagged one"


def test_a_line_a_lab_has_not_had_keeps_the_place_out_unless_allowed(A, repo):
    root = Path(repo["repo"])
    assert A.look([repo], {}, True, {root: lines(repo["diff"])}) == ([], {"its edit is new to a lab": 1})
    assert len(A.look([repo], {}, True, {root: None})[0]) == 1


def test_the_reviewed_file_is_rebuilt_or_refused(A, repo):
    root = Path(repo["repo"])
    assert A.reviewed_file(root, repo["base"], "app.py", repo["diff"]) == REVIEWED
    def head():
        return subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    assert A.reviewed_file(root, head(), "app.py", repo["diff"]) is None, "the diff does not fit this version"
    assert A.reviewed_file(root, "0" * 40, "app.py", repo["diff"]) is None
    (root / "app.py").write_text(REVIEWED)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qam", "x"], check=True)
    assert A.reviewed_file(root, head(), "app.py", repo["diff"]) == REVIEWED, "the change was already committed when it was read"


def test_what_verify_cut_from_a_long_diff_was_not_shown(A, repo):
    filler = "diff --git a/big.py b/big.py\n--- a/big.py\n+++ b/big.py\n@@ -0,0 +1,1 @@\n+" + "x" * 59_990 + "\n"
    row = {**repo, "diff": filler + repo["diff"].replace("app.py", "notes.md")}
    assert "read_all" not in A.seen(row["diff"]) and A.seen(repo["diff"]) == repo["diff"].strip()
    for want in (True, False):
        found, count = A.look([row], {}, want, {Path(repo["repo"]): None})
        assert not found and sum(count.values()) == (0 if want else 1), "only big.py was shown, and it never landed"


@pytest.mark.parametrize("line", ["# None when absent (codex verify read, 2026-10-26)", "Gemini found that the date was wrong", "the reviewer said so"])
def test_a_line_that_names_a_review_is_masked_on_every_side(A, line):
    assert A.masked(f"+{line}\n-{line}\n {line}", None) == f"+{A.MASK}\n-{A.MASK}\n {A.MASK}"
    assert A.masked("+the reader reads a file", None) == "+the reader reads a file"


def test_the_edit_sees_what_stands_beside_the_place(A):
    old = "".join(f"line number {n}\n" for n in range(1, 60))
    assert "+put in" in A.edit(old, old.replace("line number 20\n", "line number 20\nput in\n"), 18, 20)
    assert "+put in" in A.edit(old, old.replace("line number 18\n", "put in\nline number 18\n"), 18, 20)
    assert A.edit(old, old.replace("line number 21\n", "line number 21\nput in\n"), 18, 20) == ""
    assert A.edit(old, old.replace("line number 21\n", "changed\n"), 18, 20) == ""
    assert A.edit(old, old.rstrip("\n"), 50, 59) == "" == A.edit(old.rstrip("\n"), old, 50, 59), "a missing last newline is not an edit"


def test_a_patch_fits_exactly_or_gives_nothing(A):
    old = "a\nb\nc\nd\ne\n"
    assert A.patched(old, [(2, 1, ["-b", "+B"]), (4, 2, [" d", "+new"])]) == "a\nB\nc\nd\nnew\ne\n"
    assert A.patched(old, [(1, 0, ["-b"])]) == "a\nc\nd\ne\n", "a pure deletion names the line before it"
    assert A.patched(None, [(1, 2, ["+x", "+y"])]) == "x\ny\n"
    for wrong in ([(2, 1, ["-c", "+B"])], [(9, 1, ["+x"])], [(3, 1, ["+x"]), (1, 1, ["+y"])], [(6, 1, [" ", " "])]):
        assert A.patched(old, wrong) is None, wrong


def test_nothing_a_record_names_reaches_a_command_line_or_the_disk(A, repo, tmp_path):
    asked = []
    A.git = lambda root, *a: asked.append(a)
    for base in (f"--output={tmp_path / 'out'}", "HEAD", "", None):
        assert A.reviewed_file(tmp_path, base, "app.py", repo["diff"]) is None
    assert not asked
    before = sorted(tmp_path.rglob("*"))
    A.reviewed_file(tmp_path, repo["base"], "../out.py", repo["diff"].replace("app.py", "../out.py"))
    assert sorted(tmp_path.rglob("*")) == before


def test_a_file_that_did_not_land_in_time_is_not_used(A, repo):
    late = {**repo, "at": "2026-11-01T00:00:00Z"}
    assert A.look([late], {}, True, {Path(repo["repo"]): None}) == ([], {"its file never landed": 1})


def test_a_later_commit_to_a_file_that_already_held_the_lines_is_not_the_landing(A, repo):
    root, new = Path(repo["repo"]), {"handle = open(path)"}
    (root / "app.py").write_text(LANDED + "LATER = 1\n")
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qam", "x"], check=True,
                   env={"PATH": "/usr/bin:/bin", "GIT_COMMITTER_DATE": "2026-12-05T00:00:00Z", "GIT_AUTHOR_DATE": "2026-12-05T00:00:00Z"})
    assert A.landed_file(root, "app.py", A.F.when("2026-12-02T00:00:00Z"), new) == LANDED
    assert A.landed_file(root, "app.py", A.F.when("2026-12-04T00:00:00Z"), new) is None


def test_both_labs_must_have_had_the_diff(A, repo):
    assert A.held(repo)
    assert not A.held({**repo, "readers": [{"lab": "google", "provider": "antigravity"}]})
    assert not A.held({**repo, "exclude_lab": "antigravity"}) and not A.held({**repo, "exclude_lab": None})


def place(n, tree="t", run="r", flagged=True, tested=False):
    return {"key": f"k{n}", "tree": f"{tree}{n // 3}", "run": run, "flagged": flagged, "tested": tested}


def test_a_half_is_capped_and_its_controls_were_never_flagged(A):
    flagged = [place(n) for n in range(120)]
    got = A.choose(flagged + [place(n, flagged=False) for n in range(5)] + [place(n, tree="c", flagged=False) for n in range(200, 290)]
                   + [place(500, run="another run", flagged=False)], False)
    assert len(got["flagged"]) == 30 and len(got["control"]) == 15
    assert not {p["key"] for p in got["control"]} & {f"k{n}" for n in range(5)}, "flagged in one read, so not a control in another"
    assert "k500" not in {p["key"] for p in got["control"]}
    assert len(A.choose([{**p, "tree": "one"} for p in flagged], False)["flagged"]) == 3
    assert A.choose(flagged, True) == {"flagged": [], "control": []}


def frozen(A, half="untested"):
    where = A.OUT / half
    where.mkdir(parents=True)
    ids = [f"p{n:02d}" for n in range(1, 46)]
    (where / "blind.jsonl").write_text("".join(json.dumps({"id": i, "file": "a.py", "reviewed": "x", "edit": "y"}) + "\n" for i in ids))
    (where / "key.jsonl").write_text("".join(json.dumps({
        "id": i, "group": "flagged" if n < 30 else "control", "repository": "r", "concerns": [{"lab": "openai", "why": "REMARK"}] if n < 30 else []}) + "\n"
        for n, i in enumerate(ids)))
    return where


def labeller(A, yes, disagree=(), log=None):
    def call(lab, prompt):
        ids = A.re.findall(r"<<<item (p\d+)>>>", prompt)
        if log is not None:
            log.append((lab, ids, prompt))
        if "REMARKS" in prompt:
            return json.dumps([{"id": i, "named": True} for i in ids]), "m"
        return "Here it is:\n```json\n" + json.dumps([{"id": i, "real_fix": (i in yes) != (lab == "codex" and i in disagree),
                                                       "defect": "D", "test": True} for i in ids]) + "\n```", "m"
    return call


def test_the_first_question_does_not_say_what_was_flagged(A):
    where, log = frozen(A), []
    assert A.label("untested", labeller(A, {"p01", "p40"}, log=log)) == 0
    asked = [p for _, _, p in log if "REMARKS" not in p]
    assert asked and not any("REMARK" in p or "flagged" in p or "control" in p for p in asked)
    named = [ids for _, ids, p in log if "REMARKS" in p]
    assert named == [["p01"], ["p01"]], "only a flagged place with a real fix is asked about its remark"
    log.clear()
    assert A.label("untested", labeller(A, set(), log=log)) == 0 and not log, "a second run pays for nothing"
    assert len(A.read(where / "first.jsonl")) == 90


def test_labellers_who_split_early_end_the_half(A, capsys):
    where = frozen(A)
    assert A.label("untested", labeller(A, set(), {f"p{n:02d}" for n in range(1, 6)})) == 1
    assert len(A.read(where / "first.jsonl")) == 40 and not (where / "second.jsonl").exists()
    A.score()
    assert "ended with no verdict" in capsys.readouterr().out


def test_a_failure_buys_nothing_more_and_a_torn_line_is_asked_again(A, monkeypatch):
    where, asked, started, stops, event = frozen(A), [], threading.Event(), [], threading.Event
    monkeypatch.setattr(A.threading, "Event", lambda: stops.append(event()) or stops[-1])

    def fails(lab, prompt):
        asked.append(lab)
        if lab == "codex":
            started.wait(10)
            raise KeyboardInterrupt
        started.set()
        stops[0].wait(10)
        return "[]", "m"
    with pytest.raises(KeyboardInterrupt):
        A.label("untested", fails)
    assert asked.count("claude") == 1 and asked.count("codex") == 1
    (where / "first.jsonl").write_text('{"id": "p01", "lab": "claude", "real_fix": false}\n{"id": "p02", "lab": "cla')
    log = []
    assert A.label("untested", labeller(A, set(), log=log)) == 0
    assert len(log) == 18, "nine batches for each lab: no answer was lost to the torn line and bought again"
    rows = A.read(where / "first.jsonl")
    assert len(rows) == 90 == len({(x["id"], x["lab"]) for x in rows})


def test_places_both_labs_skipped_are_splits_too(A):
    where = frozen(A)
    skipped = {f"p{n:02d}" for n in range(1, 6)}

    def call(lab, prompt):
        return json.dumps([{"id": i, "real_fix": False} for i in A.re.findall(r"<<<item (p\d+)>>>", prompt) if i not in skipped]), "m"
    assert A.label("untested", call) == 1 and len(A.read(where / "first.jsonl")) == 30


def test_an_answer_that_is_not_yes_or_no_is_missing(A):
    for text in ("", "I cannot", '[{"id": "p01"}]', '[{"id": "p01", "real_fix": "yes"}]', '[{"id": "p99", "real_fix": true}]', '[{"id": "p01", '):
        assert A.answers(text, ["p01"], "real_fix") == {}, text
    echoed = '[{"id": "p01", "real_fix": true}] and my answer: [{"id": "p01", "real_fix": false}]'
    assert A.answers(echoed, ["p01"], "real_fix")["p01"]["real_fix"] is False, "the prompt's example, repeated, is not an answer"
    assert '"p00"' in A.ASK and '"p01"' not in A.ASK + A.ASK_NAMED
    assert A.answers('[{"id": "p01", "real_fix": false}]', ["p01"], "real_fix") == {"p01": {"id": "p01", "real_fix": False}}


@pytest.mark.parametrize("both, one, verdict", [
    (1, 0, "not worth"), (0, 1, "not worth"), (1, 1, "no verdict"), (5, 0, "are real"), (5, 9, "are real"), (4, 1, "no verdict"),
    (2, 2, "add 30"), (4, 0, "add 30")])
def test_a_bar_counts_only_when_it_holds_both_ways(A, both, one, verdict):
    key = [{"id": f"p{n}", "group": "flagged" if n < 30 else "control", "repository": "r", "concerns": [{"lab": "openai"}]} for n in range(31)]
    first = [{"id": f"p{n}", "lab": lab, "real_fix": n in (*range(both), 30) or (n < both + one and lab == "claude"), "test": False} for n in range(31) for lab in A.LABS]
    second = [{"id": x["id"], "lab": x["lab"], "named": True} for x in first if x["real_fix"]]
    got = A.tally(key, first, second)
    assert got["catches"] == [both, both + one] and verdict in got["verdict"]


def test_labellers_who_never_say_yes_prove_nothing(A):
    key = [{"id": f"p{n}", "group": "flagged", "repository": "r", "concerns": []} for n in range(30)]
    assert A.tally(key, [{"id": f"p{n}", "lab": lab, "real_fix": False} for n in range(30) for lab in A.LABS], [])["verdict"] == "VOID"
    assert A.tally(key[:12], [{"id": f"p{n}", "lab": lab, "real_fix": True} for n in range(12) for lab in A.LABS], [])["verdict"] == "VOID"


def test_a_missing_answer_is_a_split_and_a_remark_about_something_else_is_no_catch(A):
    key = [{"id": f"p{n}", "group": "flagged", "repository": "r", "concerns": [{"lab": "openai"}]} for n in range(30)]
    first = [{"id": f"p{n}", "lab": lab, "real_fix": n < 3, "test": True} for n in range(30) for lab in A.LABS if (n, lab) != (9, "codex")]
    second = [{"id": f"p{n}", "lab": lab, "named": n == 0} for n in range(2) for lab in A.LABS]
    got = A.tally(key, first, second)
    assert got["catches"] == [1, 3], "p0 is a catch, p1 is not; p2 was never asked and p9 lacks an answer, so they count only one way"
    assert got["real fixes, flagged"] == [3, 4] and got["missing answers"] == 1 and got["catches a test could have made"] == 1
