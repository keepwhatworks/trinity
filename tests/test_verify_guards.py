"""verify runs the repository's own guard tests on every call, once the user trusts them
(council_37bf5aba6a201a3f, amd_0578).

8 repo-guard breaks landed red on main in 110 audited commits, three of them shipping the plugin with a
stale bundled engine, each caught by a test that already existed but was not among the tests the
agent chose. A guard checks an invariant, not the change: a red guard STOPs; a green guard never
vouches for the change and is never rerun by the differential.

A guard file is shell commands the repository chose, so it runs only after the user has trusted
that exact content (`trinity-local verify --allow-guards`, direnv's model): any edit revokes it.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from trinity_local import verify as trinity_verify
from trinity_local.verify import GUARDS_FILE, GUARDS_TOKEN, allow_guards, guards_fix, load_guards, verify

PY = sys.executable


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """Trust lives in TRINITY_HOME: each test starts with none."""
    h = tmp_path / "home"
    monkeypatch.setenv("TRINITY_HOME", str(h))
    return h


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                           *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    """add() learns to treat None as 0. test_none pins the new behaviour; test_old never touches it."""
    r = tmp_path / "proj"
    (r / "tests").mkdir(parents=True)
    (r / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (r / "tests" / "test_old.py").write_text("from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    _git(r, "init", "-q")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "before")
    (r / "calc.py").write_text("def add(a, b):\n    return (a or 0) + (b or 0)\n")
    (r / "tests" / "test_none.py").write_text("from calc import add\n\ndef test_none():\n    assert add(None, 3) == 3\n")
    _git(r, "add", "-A")
    return r, _git(r, "diff", "--cached")


def _crit(cid: str, test: str) -> dict:
    return {"id": cid, "kind": "test", "statement": cid,
            "command": f"PYTHONPATH=. {PY} -m pytest -q -p no:cacheprovider tests/{test}"}


def _cli(*argv: str) -> int:
    """The command a user types, parsed by the real CLI parser and run by its handler."""
    from trinity_local.main import build_parser
    args = build_parser().parse_args(list(argv))
    return args.handler(args)


def _guard(r: Path, ok: bool, trust: bool = True) -> None:
    (r / "tests" / "test_invariant.py").write_text(f"def test_invariant():\n    assert {ok}\n")
    (r / ".trinity").mkdir(exist_ok=True)
    (r / GUARDS_FILE).write_text(json.dumps([
        {"id": "invariant", "statement": "the invariant holds",
         "command": f"PYTHONPATH=. {PY} -m pytest -q -p no:cacheprovider tests/test_invariant.py"}]))
    if trust:
        allow_guards(r)


def test_a_red_guard_stops_and_names_itself(repo):
    cwd, diff = repo
    _guard(cwd, ok=False)
    out = verify([_crit("t_none", "test_none.py")], diff, "", cwd, run_panel=False)
    assert out["triage"] == "STOP"
    assert (out["guards"]["ids"], out["guards"]["red"], out["guards"]["trusted"]) == (
        ["guard:invariant"], ["guard:invariant"], True)
    assert "repository guard red: guard:invariant" in out["reason"]


def test_a_red_guard_stops_even_when_the_caller_passed_no_test(repo):
    cwd, diff = repo
    _guard(cwd, ok=False)
    out = verify([], diff, "", cwd, run_panel=False)
    assert out["triage"] == "STOP" and out["kernel"]["relevant"] is True


def test_a_green_guard_never_vouches_for_the_change(repo):
    cwd, diff = repo
    _guard(cwd, ok=True)
    only_guards = verify([], diff, "", cwd, run_panel=False)
    assert only_guards["kernel"]["relevant"] is False and only_guards["triage"] == "READ"
    vacuous = verify([_crit("t_old", "test_old.py")], diff, "", cwd, run_panel=False)
    assert vacuous["kernel"]["relevant"] is False                 # the guard does not rescue a vacuous kernel
    assert "guard:invariant" not in vacuous["differential"]["status"]     # never rerun as a detector
    assert vacuous["unverified"] == ["t_old"]                     # and never listed as unverified


def test_a_detecting_test_beside_a_green_guard_reads_as_before(repo):
    cwd, diff = repo
    _guard(cwd, ok=True)
    out = verify([_crit("t_none", "test_none.py")], diff, "", cwd, run_panel=False)
    assert out["kernel"]["relevant"] is True and out["kernel"]["green"] is True
    assert out["differential"]["status"] == {"t_none": "detects"}
    assert out["guards"]["red"] == []


def test_an_untrusted_guard_file_never_runs_and_says_how_to_trust_it(repo):
    """The repository chose these commands; until the user trusts them, verify only hashes the file."""
    cwd, diff = repo
    _guard(cwd, ok=False, trust=False)
    out = verify([_crit("t_none", "test_none.py")], diff, "", cwd, run_panel=False)
    assert out["triage"] != "STOP" and out["guards"]["ids"] == []
    fix = guards_fix(str(cwd.resolve()))
    assert (out["guards"]["declared"], out["guards"]["trusted"], out["guards"]["fix"]) == (True, False, fix)
    assert "not trusted" in out["reason"] and fix in out["reason"]
    # A file --allow-guards would refuse is not answered with "run --allow-guards".
    for damaged in ("{not json", "[{}]"):
        (cwd / GUARDS_FILE).write_text(damaged)
        guards, info = load_guards(cwd)
        assert guards == [] and "fix" not in info and GUARDS_FILE in info["unreadable"]


def test_the_advice_clears_the_warning(repo):
    """Advice closure: the command verify names, run as printed from any folder, makes the guards run.
    It once left the folder out, so it trusted whatever repository the user happened to stand in."""
    import shlex
    cwd, diff = repo
    _guard(cwd, ok=False, trust=False)
    fix = verify([_crit("t_none", "test_none.py")], diff, "", cwd / "tests", run_panel=False)["guards"]["fix"]
    assert _cli(*shlex.split(fix)[1:]) == 0
    out = verify([_crit("t_none", "test_none.py")], diff, "", cwd, run_panel=False)
    assert out["guards"]["trusted"] is True and "fix" not in out["guards"] and out["triage"] == "STOP"


def test_trusting_says_the_test_code_itself_is_not_pinned(repo, capsys):
    """Trust pins the commands, not the test files they run, which change with the repository
    (security review of the guard commit, 2026-10-25): the user reads that at trust time."""
    cwd, _ = repo
    _guard(cwd, ok=True, trust=False)
    assert _cli("verify", "--allow-guards", "--cwd", str(cwd)) == 0
    assert "Trust covers these commands, not the code they run" in capsys.readouterr().out


def test_any_edit_to_the_guard_file_revokes_trust(repo):
    cwd, diff = repo
    _guard(cwd, ok=False)
    path = cwd / GUARDS_FILE
    path.write_text(path.read_text().replace("the invariant holds", "the invariant still holds"))
    out = verify([_crit("t_none", "test_none.py")], diff, "", cwd, run_panel=False)
    assert out["guards"]["trusted"] is False and out["triage"] != "STOP"


def test_trust_belongs_to_one_repository_and_its_worktrees(repo, tmp_path):
    """Trust is filed under the repository: a worktree of it shares the trust, and another clone
    holding byte-identical guards does not, since there the same commands run that clone's tests."""
    cwd, _ = repo
    _guard(cwd, ok=True)
    _git(cwd, "add", "-A")
    _git(cwd, "commit", "-q", "-m", "guards")
    _git(cwd, "worktree", "add", "-q", str(tmp_path / "wt"))
    assert load_guards(tmp_path / "wt")[1] == {"declared": True, "trusted": True, "root": str((tmp_path / "wt").resolve())}
    other = tmp_path / "other"
    (other / ".trinity").mkdir(parents=True)
    (other / GUARDS_FILE).write_bytes((cwd / GUARDS_FILE).read_bytes())
    _git(other, "init", "-q")
    assert load_guards(other) == ([], {"declared": True, "trusted": False, "fix": guards_fix(str(other.resolve())), "why": "is not trusted"})


def test_only_the_last_approved_content_is_trusted(repo):
    """An older approved file put back once counted as trusted, so a revert could bring dropped commands back."""
    cwd, _ = repo
    _guard(cwd, ok=True)
    old = (cwd / GUARDS_FILE).read_text()
    (cwd / GUARDS_FILE).write_text(old.replace("the invariant holds", "a newer wording"))
    allow_guards(cwd)
    assert load_guards(cwd)[1]["trusted"] is True
    (cwd / GUARDS_FILE).write_text(old)
    assert load_guards(cwd)[1]["trusted"] is False


def test_another_repository_at_the_same_path_is_not_trusted(repo):
    cwd, _ = repo
    _guard(cwd, ok=True)
    shutil.rmtree(cwd / ".git")
    _git(cwd, "init", "-q")
    assert load_guards(cwd)[1]["trusted"] is False
    (cwd / ".git" / GUARDS_TOKEN).write_text("")      # an empty token matches nothing
    assert load_guards(cwd)[1]["trusted"] is False
    allow_guards(cwd)                                 # and the next approval replaces it
    assert load_guards(cwd)[1]["trusted"] is True


def test_two_approvals_at_once_both_count(repo, tmp_path, monkeypatch):
    """They shared one file, read and written whole, so one of two was lost."""
    cwd, _ = repo
    _guard(cwd, ok=True, trust=False)
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    _guard_in = other / ".trinity"
    _guard_in.mkdir()
    (other / GUARDS_FILE).write_bytes((cwd / GUARDS_FILE).read_bytes())
    import trinity_local.utils as U
    real, nested = U.atomic_write_text, []

    def second_approval_in_the_middle(path, content, **k):
        if path.name != GUARDS_TOKEN and not nested:
            nested.append(1)
            allow_guards(other)
        real(path, content, **k)
    monkeypatch.setattr(U, "atomic_write_text", second_approval_in_the_middle)
    allow_guards(cwd)
    assert load_guards(cwd)[1]["trusted"] and load_guards(other)[1]["trusted"]


def test_no_tests_still_runs_the_trusted_guards(repo):
    """run_tests=False skipped them and said the repository declared none, so a red guard read READ."""
    cwd, diff = repo
    _guard(cwd, ok=False)
    out = verify([_crit("t_none", "test_none.py")], diff, "", cwd, run_panel=False, run_tests=False)
    assert out["triage"] == "STOP" and out["guards"]["declared"] is True
    assert [r["id"] for r in out["kernel"]["runs"]] == ["guard:invariant"] and "t_none" in out["unverified"]
    _guard(cwd, ok=True)
    out = verify([_crit("t_none", "test_none.py")], diff, "", cwd, run_panel=False, run_tests=False)
    assert out["triage"] == "READ" and out["kernel"]["relevant"] is False      # a green guard vouches for nothing


def test_each_call_reads_the_guard_file_once(repo, monkeypatch):
    """A second read could see an edit made between the hash and the parse, and so run, or show the
    user, content nobody trusted (codex verify read, 2026-10-25)."""
    cwd, _ = repo
    _guard(cwd, ok=True, trust=False)
    reads = []
    for name in ("read_bytes", "read_text"):
        real = getattr(Path, name)

        def spy(self, *a, _real=real, **k):
            if self.name == "guards.json":
                reads.append(self)
            return _real(self, *a, **k)
        monkeypatch.setattr(Path, name, spy)
    allow_guards(cwd)
    assert len(reads) == 1
    reads.clear()
    assert load_guards(cwd)[1]["trusted"] is True and len(reads) == 1


def test_guards_switch_off_only_on_purpose(repo, monkeypatch):
    cwd, diff = repo
    _guard(cwd, ok=False)
    out = verify([_crit("t_none", "test_none.py")], diff, "", cwd, run_panel=False, guards=False)
    assert out["triage"] != "STOP" and "switched off for this call" in out["reason"] and out["guards"]["declared"]
    monkeypatch.setenv("TRINITY_VERIFY_GUARDS", "0")
    assert verify([_crit("t_none", "test_none.py")], diff, "", cwd, run_panel=False)["triage"] != "STOP"


def test_a_missing_file_is_no_guards_and_a_malformed_one_is_refused_at_trust(repo, tmp_path):
    cwd, _ = repo
    assert load_guards(cwd) == ([], {"declared": False, "trusted": False})
    outside = tmp_path / "not-a-repo"
    outside.mkdir()
    assert load_guards(outside)[0] == []
    (cwd / ".trinity").mkdir()
    for bad in ("{not json", json.dumps({"id": "x"}), json.dumps([{"id": "x"}]), json.dumps([{"command": "true"}])):
        (cwd / GUARDS_FILE).write_text(bad)
        with pytest.raises(ValueError, match=r"\.trinity/guards\.json"):
            allow_guards(cwd)
        assert _cli("verify", "--allow-guards", "--cwd", str(cwd)) == 1


def test_a_guard_file_that_cannot_be_read_is_said_not_hidden(repo, tmp_path):
    """It read as "none declared", so nobody learned that no guard ran. MUTATION: return None for a link."""
    cwd, diff = repo
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(json.dumps([{"id": "x", "command": "true"}]))
    (cwd / ".trinity").mkdir()
    (cwd / GUARDS_FILE).symlink_to(elsewhere)
    guards, info = load_guards(cwd)
    assert guards == [] and info["declared"] and not info["trusted"] and "regular file" in info["unreadable"]
    assert "its guards did not run" in verify([_crit("t", "test_none.py")], diff, "", cwd, run_panel=False)["reason"]
    assert _cli("verify", "--allow-guards", "--cwd", str(cwd)) == 1


def test_guards_run_from_the_top_of_the_work_tree(repo):
    """Verify started in a sub-folder ran `tests/test_invariant.py` there and called the guard red."""
    cwd, diff = repo
    _guard(cwd, ok=True)
    (cwd / "sub").mkdir()
    crit = [{"id": "t", "kind": "test", "statement": "s", "command": "true"}]
    out = verify(crit, diff, "", cwd / "sub", run_panel=False, differential=False)
    assert out["guards"]["red"] == [] and out["triage"] == "READ", out["reason"]


def test_a_callers_guard_flag_does_not_outlive_no_tests(repo):
    """`guard: true` in the caller's own criteria ran their test although they had switched tests off."""
    cwd, diff = repo
    mine = [{"id": "mine", "kind": "test", "statement": "s", "command": "touch ran-anyway", "guard": True}]
    out = verify(mine, diff, "", cwd, run_panel=False, run_tests=False)
    assert not (cwd / "ran-anyway").exists() and out["kernel"]["ran"] is False


def test_a_guard_that_could_not_run_is_named(repo):
    cwd, diff = repo
    (cwd / ".trinity").mkdir()
    (cwd / GUARDS_FILE).write_text(json.dumps([{"id": "gone", "command": "trinity-no-such-command-xyz"}]))
    allow_guards(cwd)
    out = verify([_crit("t", "test_none.py")], diff, "", cwd, run_panel=False, differential=False)
    assert "guard could not run: guard:gone" in out["reason"] and out["guards"]["could_not_run"] == ["guard:gone"]


def test_two_guards_with_one_id_are_refused_at_approval(repo):
    cwd, _ = repo
    (cwd / ".trinity").mkdir()
    (cwd / GUARDS_FILE).write_text(json.dumps([{"id": "a", "command": "true"}, {"id": "a", "command": "false"}]))
    with pytest.raises(ValueError, match="more than one criterion has the id 'guard:a'"):
        allow_guards(cwd)


def test_a_second_approval_keeps_the_first_token(repo, monkeypatch):
    """Two approvals at the same moment: the second looked before the first had written, wrote a new token, and the
    first then trusted nothing."""
    cwd, _ = repo
    _guard(cwd, ok=True)
    token, real, too_early = (cwd / ".git" / GUARDS_TOKEN).read_text(), trinity_verify._repo_token, iter([""])

    def looks(where, create=False):
        return real(where, create) if (seen := next(too_early, None)) is None else seen
    monkeypatch.setattr(trinity_verify, "_repo_token", looks)
    assert real(str(cwd / ".git"), create=True) == token.strip() and next(too_early, None) is None
    assert (cwd / ".git" / GUARDS_TOKEN).read_text() == token and load_guards(cwd)[1]["trusted"]
    assert [p.name for p in (cwd / ".git").glob(GUARDS_TOKEN + "*")] == [GUARDS_TOKEN]


def test_approving_and_reviewing_are_two_calls(repo, tmp_path):
    cwd, _ = repo
    _guard(cwd, ok=True, trust=False)
    assert _cli("verify", "--allow-guards", "--diff", "x.patch", "--cwd", str(cwd)) == 2
    assert not load_guards(cwd)[1]["trusted"]


def test_the_run_log_counts_guards_and_red_guards(repo, home):
    cwd, diff = repo
    _guard(cwd, ok=False)
    verify([_crit("t_none", "test_none.py")], diff, "", cwd, run_panel=False)
    (row,) = [json.loads(l) for l in (home / "analytics" / "verify_runs.jsonl").read_text().splitlines()]
    assert (row["guards"], row["guards_red"]) == (1, 1)
    assert "invariant" not in json.dumps(row)                     # counts only, never ids


def _as_1_7_408_kept_it(home: Path, repository: Path, content: bytes, *superseded: bytes) -> Path:
    import hashlib
    store = home / "settings" / "trusted_guards.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    shas = {hashlib.sha256(c).hexdigest(): ["guard:invariant"] for c in (*superseded, content)}
    store.write_text(json.dumps({str(repository.resolve() / ".git"): shas, "/another/.git": {"0" * 64: []}}))
    return store


def test_an_approval_given_to_the_version_before_is_asked_for_once_more(repo, home):
    """1.7.408 knew a repository by its path, so another one put there would inherit the yes. MUTATION: trust what is
    in its file, or say only "not trusted" to a user who did approve it."""
    cwd, diff = repo
    _guard(cwd, ok=False, trust=False)
    store = _as_1_7_408_kept_it(home, cwd, (cwd / GUARDS_FILE).read_bytes())
    out = verify([], diff, "", cwd, run_panel=False)
    assert out["triage"] == "READ" and "approved under an older version" in out["reason"] and "--allow-guards" in out["reason"]
    assert str(cwd.resolve() / ".git") in store.read_text(), "looking changes nothing"
    allow_guards(cwd)
    assert verify([], diff, "", cwd, run_panel=False)["triage"] == "STOP"


def test_a_new_approval_ends_the_old_ones(repo, home):
    cwd, _ = repo
    _guard(cwd, ok=True, trust=False)
    store = _as_1_7_408_kept_it(home, cwd, b"[]")
    allow_guards(cwd)
    assert json.loads(store.read_text()) == {"/another/.git": {"0" * 64: []}}
    (cwd / GUARDS_FILE).write_bytes(b"[]")
    assert load_guards(cwd)[1]["trusted"] is False


def test_a_guard_file_above_the_folder_is_seen_when_git_fails(repo, monkeypatch):
    from trinity_local import verify as V
    cwd, _ = repo
    _guard(cwd, ok=True)
    monkeypatch.setattr(V, "git", lambda args, cwd, **k: subprocess.CompletedProcess(args, 1, "", "timed out"))
    assert "git could not say" in load_guards(cwd / "tests")[1]["unreadable"]


def test_a_guard_that_hangs_is_red(repo, monkeypatch):
    """A test cut off by the clock has no result; a guard cut off by it does not hold. MUTATION: treat it as no result
    and a change that makes the guard hang is a READ that names no guard."""
    from trinity_local import verify as V
    cwd, diff = repo
    (cwd / ".trinity").mkdir(exist_ok=True)
    (cwd / GUARDS_FILE).write_text(json.dumps([{"id": "slow", "statement": "s", "command": "sleep 20"}]))
    allow_guards(cwd)
    monkeypatch.setenv(V.TEST_TIMEOUT_ENV, "1")
    out = verify([], diff, "", cwd, run_panel=False)
    assert out["triage"] == "STOP" and "did not finish in 1 s" in json.dumps(out["kernel"])


def test_guards_alone_say_that_they_vouch_for_nothing(repo):
    cwd, diff = repo
    _guard(cwd, ok=True)
    reason = verify([], diff, "", cwd, run_panel=False)["reason"]
    assert "guard tests ran, and they vouch for no change" in reason and "non-blocking" not in reason


def test_a_callers_test_is_never_reported_as_a_repository_guard(repo):
    cwd, diff = repo
    out = verify([{"id": "mine", "kind": "test", "statement": "s", "command": "false", "guard": True}], diff, "", cwd,
                 run_panel=False)
    assert out["triage"] == "STOP" and "guard" not in out["reason"] and out["guards"]["ids"] == []


def test_approving_says_when_the_guards_are_switched_off(repo, monkeypatch, capsys):
    cwd, _ = repo
    _guard(cwd, ok=True, trust=False)
    monkeypatch.setenv("TRINITY_VERIFY_GUARDS", "0")
    assert _cli("verify", "--allow-guards", "--cwd", str(cwd)) == 0
    assert "runs none of them until you unset it" in capsys.readouterr().out
