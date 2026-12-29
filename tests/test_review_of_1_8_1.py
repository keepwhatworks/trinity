"""What two labs found in 1.8.1 before it went out (2026-12-28): votes, verdicts, limits, and who took part. Each has the
ordinary case beside it that must go on working."""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from trinity_local import council_runtime, council_status, differential, disagreement_ledger, mcp_server, provider_quota, scratch, stale_pass
from trinity_local import providers as P
from trinity_local import verify as V
from trinity_local.config import AppConfig, ProviderConfig
from trinity_local.council_runner import read_verdict
from trinity_local.council_schema import CouncilMemberResult, CouncilOutcome, CouncilRoutingLabel, who_took_part

ZWSP = "\u200b"


def _read(answer: object, ids: tuple[str, ...] = ("c",), optional: tuple[str, ...] = ()) -> dict[str, bool] | None:
    got = V._parse_read(answer if isinstance(answer, str) else json.dumps(answer), [*ids, *optional], frozenset(optional), frozenset(ids))
    return got[0] if got else None


# ---------------------------------------------------------------------------------------------------- a reader's vote

@pytest.mark.parametrize("answer", [
    {"votes": {"c": "PASS"}, "why": ["it is broken"]}, {"votes": {"c": "PASS"}, "why": {"c": "FAIL"}}, {"votes": {"c": "PASS"}, "where": ["m.py:f"]},
    {"votes": {"c": "PASS"}, "verdict": "My actual vote is fail"}, {"votes": {"c": "PASS"}, "verdict": "REJECT"}, {"votes": {"c": "PASS"}, "approved": False},
    'Notice\n{"is_error": true, "votes": {"c": "FAIL"}}'])
def test_an_approval_is_the_form_that_was_asked_for_and_nothing_beside_it(answer):
    assert _read(answer) is None


@pytest.mark.parametrize("answer, vote", [
    ({"votes": {"c": "PASS"}}, True), ({"votes": {"c": "PASS"}, "where": {}, "why": ""}, True), ({"votes": {"c": "PASS"}, "where": None, "why": None}, True),
    ({"votes": {"c": "PASS"}, "why": "the regex \\u200b is fine"}, True), ({"votes": {"c": "FAIL"}, "verdict": "REJECT"}, False),
    ({"votes": {"c": "FAIL"}, "why": ["it is broken"]}, False), ('I looked at it.\n{"votes": {"c": "FAIL"}}', False)])
def test_what_was_asked_for_counts_and_so_does_every_objection(answer, vote):
    assert _read(answer) == {"c": vote}


def test_the_mark_trinity_puts_after_an_at_sign_changes_no_vote_and_makes_no_second_name():
    assert _read({"votes": {f"a@{ZWSP}b": "PASS"}}, ("a@b",)) == {"a@b": True}
    assert _read('{"votes": {"a@\\u200bb": "PASS"}}', ("a@b",)) == {"a@b": True}
    with pytest.raises(ValueError, match="same id|has the id"):
        V._reject_duplicate_ids([{"id": "ab"}, {"id": f"a{ZWSP}b"}])


@pytest.mark.parametrize("end", ["+value  \n", "+\t\n", "+value\n"])
def test_the_readers_see_the_spaces_at_the_end_of_a_change(end):
    diff = f"diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n@@ -1 +1 @@\n-x\n{end}"
    assert V.reader_diff(diff) == (diff.rstrip("\n"), "")


def test_one_local_model_under_three_names_is_one_reader():
    config = AppConfig(providers={n: ProviderConfig(name=n, type="ollama", enabled=True, command=["ollama"], args=[], model="q") for n in ("claude", "codex", "antigravity")})
    votes = {n: True for n in config.providers}
    assert not V.Panel(ran=True, votes=votes, asked=3, lab_by_provider={n: V._lab(n, config) for n in votes}).consensus_pass()
    real = AppConfig(providers={n: ProviderConfig(name=n, type="cli", enabled=True, command=[c], args=[]) for n, c in (("claude", "claude"), ("codex", "codex"), ("antigravity", "agy"))})
    assert V.Panel(ran=True, votes=votes, asked=3, lab_by_provider={n: V._lab(n, real) for n in votes}).consensus_pass()


def test_a_reader_whose_lab_nobody_knows_is_not_said_to_be_of_the_other():
    said = V.Panel(ran=True, votes={"claude": True, "mine": True}, asked=2, lab_by_provider={"claude": "anthropic"}).one_way()
    assert "1 lab and 1 whose lab is not known" in said
    assert "from only 1 lab" in V.Panel(ran=True, votes={"claude": True}, asked=1, lab_by_provider={"claude": "anthropic"}).one_way()


# ---------------------------------------------------------------------------------------------------- tests that ran, or did not

def _kernel(tmp_path: Path, command: str) -> str:
    out = V.verify([{"id": "t", "kind": "test", "statement": "s", "command": command}], "diff --git a/x b/x\n", "", tmp_path, run_panel=False, quality=False, differential=False)
    return out["triage"]


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell")
def test_the_path_a_command_sets_is_read_as_it_is_written(tmp_path, monkeypatch):
    """Put in other quotes, `'$PWD/bin'` named a folder, and a test that never started was a STOP."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "check").write_text("#!/bin/sh\nexit 127\n")
    (tmp_path / "bin" / "check").chmod(0o755)
    monkeypatch.setenv("HERE", str(tmp_path))
    assert _kernel(tmp_path, "PATH='$PWD/bin' check") == "READ" and _kernel(tmp_path, "PATH=\\$HERE/bin check") == "READ"
    for runs in ("PATH=$PWD/bin:$PATH check", 'PATH="$HERE/bin":$PATH check', "A='x y' PATH=$HERE/bin:/usr/bin check", "env ./bin/check", "PATH='./bin':/bin check"):
        assert _kernel(tmp_path, runs) == "STOP", runs


@pytest.mark.parametrize("command, rc, out, nothing_ran", [
    ("pytest & exit 5", 5, "", False), ("pytest -k zzz 2>&1", 5, "12 deselected", True), ("pytest -k zzz", 5, "", True),
    ("uv run pytest -k zzz", 5, "", True), ("poetry run python -m pytest -k zzz", 5, "", True), ("uv run other", 5, "", False), ("make test", 5, "12 deselected", False)])
def test_whose_exit_code_it_is(command, rc, out, nothing_ran):
    assert scratch.pytest_ran_nothing(command, rc, out) is nothing_ran


@pytest.mark.parametrize("command", ["env no-such-runner", "A=1 env B=2 no-such-runner x", "nohup no-such-runner", "exec no-such-runner"])
def test_a_program_that_is_missing_behind_another_word_is_missing(tmp_path, command):
    assert _kernel(tmp_path, command) == "READ"


@pytest.mark.parametrize("rc, out, command, outcome", [
    (5, "12 deselected", "pytest -k x", "invalid"), (4, "ERROR: file or directory not found: gone.py", "python -m pytest -qq gone.py", "invalid"),
    (4, "ERROR: wrong version", "./check.sh", "failed"), (4, "ERROR: expected 2, got 1", "", "failed"), (5, "12 deselected", "make test", "failed")])
def test_only_pytest_is_read_by_pytests_codes(rc, out, command, outcome):
    assert scratch.classify(rc, out, command) == outcome


def test_a_guard_that_could_not_start_leaves_a_result_missing(tmp_path):
    run = [V.Criterion.from_dict({"id": "t", "kind": "test", "statement": "s", "command": "true", "blocking": True}),
           V.Criterion.from_dict({"id": "guard:g", "kind": "test", "statement": "s", "command": "no-such-guard", "blocking": True, "guard": True})]
    kernel, _ = V.run_kernel(run, tmp_path)
    assert kernel.no_result == ("guard:g",)


def test_what_a_failed_test_left_is_there_in_both_runs(tmp_path):
    """The second passes only where the first has been. Left out of the run without the change, the first made the second a detector."""
    repo = tmp_path / "r"
    repo.mkdir()

    def git(*a: str) -> str:
        return subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b", *a], cwd=repo, check=True, capture_output=True, text=True).stdout
    git("init", "-q")
    (repo / ".gitignore").write_text("local.env\nflag\n")
    (repo / "m.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-qm", "a")
    (repo / "m.py").write_text("x = 2\n")
    (repo / "local.env").write_text("")
    got = differential.measure([("one", "touch flag; test -f local.env"), ("two", "test -f flag")], git("diff"), repo, env=dict(os.environ), timeout=60)
    assert got["status"]["one"] == "not_reproduced" and got["status"]["two"] == "vacuous"


def test_a_folder_named_venv_that_is_no_environment_is_copied(tmp_path):
    src = tmp_path / "src"
    (src / "venv").mkdir(parents=True)
    (src / "venv" / "count").write_text("0")
    (src / ".venv").mkdir()
    (src / ".venv" / "pyvenv.cfg").write_text("")
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    copy = scratch.Copy(src, tmp_path / "work")
    assert (copy.work / "venv" / "count").read_text() == "0" and not (copy.work / "venv").is_symlink() and (copy.work / ".venv").is_symlink()


def test_an_approval_that_cannot_be_finished_is_not_recorded(tmp_path, monkeypatch, patch_trinity_home):
    """It was reported as refused, and the next verify ran the commands."""
    subprocess.run(["git", "init", "-q", str(tmp_path / "r")], check=True)
    (tmp_path / "r" / ".trinity").mkdir()
    (tmp_path / "r" / ".trinity" / "guards.json").write_text('[{"id": "g", "command": "true"}]')

    def busy(repo, forget=False):
        if forget:
            raise ValueError("another Trinity process is changing it; run this again")
        return {}
    monkeypatch.setattr(V, "_old_approvals", busy)
    with pytest.raises(ValueError, match="another Trinity"):
        V.allow_guards(tmp_path / "r")
    assert V.load_guards(tmp_path / "r")[1]["trusted"] is False


# ---------------------------------------------------------------------------------------------------- what a program printed

@pytest.mark.parametrize("raw", [
    "Thinking...\nquoted ...done thinking.\nprivate\n...done thinking.\nFinal", "Notice\n<think>private</think>\nFinal", "Thinking...private...done thinking.\nFinal"])
def test_no_reasoning_is_left_before_the_answer(raw):
    said = P.clean_ollama_output(raw)
    assert "private" not in said and said.endswith("Final")


def test_the_model_that_was_chosen_is_the_one_that_answers():
    assert P.is_model_substitution("haiku", "claude-sonnet-5-6") and not P.is_model_substitution("haiku", "claude-haiku-5-5")


CLAUDE = ProviderConfig(name="claude", type="cli", enabled=True, command=["claude", "-p"], args=[])


@pytest.mark.parametrize("out", ['{"is_error": true, "error": "Unauthorized"}', '\x1b[31m{"type": "result", "is_error": true, "result": "Unauthorized"}\x1b[0m'])
def test_an_error_of_claude_code_is_one_in_any_dress(tmp_path, out):
    cli = tmp_path / "claude"
    cli.write_text(f"#!{sys.executable}\nimport sys\nsys.stdin.read()\nsys.stdout.write({out!r})\n")
    cli.chmod(0o755)
    config = ProviderConfig(name="claude", type="cli", enabled=True, command=[str(cli), "-p"], args=[])
    assert P.no_answer(P.make_provider(config).run("a question", tmp_path), config) is not None


def test_agys_own_error_line_is_no_answer_however_long():
    agy = ProviderConfig(name="antigravity", type="cli", enabled=True, command=["agy", "-p"], args=[])
    wall = "Individual quota reached. Please upgrade your subscription.\nAGY_ERROR: {\"code\": 429, \"more\": \"" + "x" * 500 + "\"}"
    assert P.no_answer(SimpleNamespace(stdout=wall, stderr="", returncode=0), agy) is not None
    assert P.no_answer(SimpleNamespace(stdout="Look for the line that begins with AGY_ERROR in its log.", stderr="", returncode=0), agy) is None


@pytest.mark.parametrize("said, wall", [
    ("You've hit your limit · resets 2:10pm", True), ("You've hit your Claude Code limit · resets 2:10pm", True), ("You've hit your usage limit.", True),
    ("You've hit your stride with this design.", False), ("Your limit is 5.", False)])
def test_a_limit_is_one_whatever_stands_before_the_word(said, wall):
    from trinity_local.dispatch_errors import quota_banner_kind
    assert (quota_banner_kind(said) is not None) is wall


def test_only_a_panic_that_says_so_is_a_crash():
    limit = "You've hit your usage limit. Try again at 4:12 AM."
    provider_quota.clear()
    assert provider_quota.usage_wall("codex", limit, "", 101) is not None, "a wrapper's own code for failed"
    provider_quota.clear()
    assert provider_quota.usage_wall("codex", "", f"{limit}\nthread 'main' panicked at x.rs:1", 101) is None
    assert "130" in P.describe_provider_failure("", "", 130) and "was ended by" not in P.describe_provider_failure("", "", 130)
    assert "usage limit" not in P.describe_provider_failure("", "some quotation marks in the file", 1)


def test_a_time_no_calendar_holds_stops_nobody():
    provider_quota.clear()
    provider_quota.mark_exhausted("antigravity", kind="rate_limited", retry_after="in 99999999999d")
    assert "antigravity" in provider_quota.exhausted() and not provider_quota.is_exhausted("codex")
    provider_quota.clear()


@pytest.mark.parametrize("handed_in, answer", [
    ({"content": "PASS", "is_error": True}, False), ({"content": "PASS", "timed_out": True}, False), ({"content": "PASS", "returncode": 1}, False),
    ({"content": "PASS", "returncode": 0, "is_error": False}, True), ({"content": '{"type": "result", "is_error": false, "result": ""}'}, False),
    ({"content": '{"type": "result", "result": "You\'ve hit your usage limit."}'}, False), ({"content": '{"type": "result", "result": "Use SQLite."}'}, True),
    ({"content": '{"answer": "SQLite"}'}, True)])
def test_an_answer_that_is_handed_in_says_whether_it_is_one(handed_in, answer):
    (m,) = mcp_server.members_from_responses([{"provider": "codex", **handed_in}])
    assert (P.not_an_answer(m.output_text) is None) is answer


# ---------------------------------------------------------------------------------------------------- the chairman's verdict

ONE = {"winner": "codex", "decision": "Ship", "agreed_claims": ["Safe"]}


@pytest.mark.parametrize("text, why", [
    (json.dumps(ONE) + "\n" + json.dumps({**ONE, "agreed_claims": ["Unsafe"]}), "two_verdicts"), (json.dumps(ONE) + "\n" + json.dumps({**ONE, "flip_condition": "no"}), "two_verdicts"),
    (f'Example: {json.dumps(ONE)}\nFinal: {{"decision": "Hold"', "cut_off"), (f'```routing-json\n{json.dumps(ONE)}\n```\nMy verdict:\n{{"decision": "Hold", "flip_cond', "cut_off"),
    ('{"winner": null, "agreed_claims": ["<claim all responses agree on>"]}', "empty_verdict"), (f'{{"winner": "codex", "n": {"9" * 4400}}}', "json_parse_failed")])
def test_a_verdict_that_cannot_be_told_is_none(text, why):
    label, _, error = read_verdict(text, ["codex", "claude"])
    assert label is None and error.startswith(why)


@pytest.mark.parametrize("text", [
    json.dumps(ONE), json.dumps(ONE) + "\n" + json.dumps(ONE), f"{json.dumps(ONE)}\nRun `{{x}}` first, and keep {{\"a\": 1}} as it is.", json.dumps({**ONE, "agreed_claims": ["Safe", "a < b > c"]})])
def test_a_verdict_that_can_be_told_is_one(text):
    label, winner, _ = read_verdict(text, ["codex", "claude"])
    assert winner == "codex" and label.agreed_claims[0] == "Safe"


def test_a_split_needs_somebody_on_each_side():
    split = {"claim": "Ship", "providers_for": ["claude"], "providers_against": ["codex"]}
    assert read_verdict(json.dumps({"winner": None, "disagreed_claims": [split]}), ["claude"])[0] is None, "codex gave no answer"
    label = read_verdict(json.dumps({"winner": "claude", "disagreed_claims": [split, {"claim": "only Claude says it", "providers_for": ["claude"], "providers_against": []}]}), ["claude", "codex"])[0]
    assert [c["claim"] for c in label.disagreed_claims] == ["Ship", "only Claude says it"]


# ---------------------------------------------------------------------------------------------------- who took part, and what is kept

def _outcome(*members: tuple[str, str], **md: object) -> CouncilOutcome:
    return CouncilOutcome(council_run_id="council_x", bundle_id="b", task_cluster_id="c", primary_provider="codex", metadata=md,
                          member_results=[CouncilMemberResult(provider=p, model=None, output_text=t) for p, t in members])


def test_two_seats_of_one_lab_are_one_lab():
    seats = {"claude": "anthropic", "mine": "anthropic", "codex": "openai"}
    told = who_took_part(_outcome(("claude", "A"), ("mine", "B"), labs=seats, member_failures=[{"provider": "codex", "reason": "x"}]))
    assert "1 of 2 labs answered" in told["degraded_notice"]
    told = who_took_part(_outcome(("claude", "A"), ("codex", "B"), labs=seats))
    assert told == {"member_count": 2, "degraded": False}
    assert who_took_part(_outcome(("claude", "A"), ("codex", "")))["member_count"] == 1


def test_two_answers_of_one_lab_were_compared():
    told = who_took_part(_outcome(("claude", "A"), ("claude", "B")))["degraded_notice"]
    assert "nothing was compared" not in told and "one lab" in told
    assert "nothing was compared" in who_took_part(_outcome(("claude", "A")))["degraded_notice"]


def _record(home: Path, name: str, members: list[dict], **label: object) -> None:
    (home / "council_outcomes").mkdir(parents=True, exist_ok=True)
    (home / "council_outcomes" / f"council_{name}.json").write_text(json.dumps({
        "council_run_id": name, "created_at": "2026-12-01", "member_results": members, "winner_provider": label.pop("winner", None), "metadata": label.pop("metadata", {}),
        "routing_label": {"disagreed_claims": [{"claim": f"claim {name}", **label}]}}))


def test_the_record_of_splits_holds_only_labs_that_answered(tmp_path):
    two = {"providers_for": ["claude"], "providers_against": ["codex"]}
    _record(tmp_path, "good", [{"provider": "claude", "output_text": "A"}, {"provider": "codex", "output_text": "B"}], **two)
    _record(tmp_path, "wall", [{"provider": "claude", "output_text": "A"}, {"provider": "codex", "output_text": "You've hit your usage limit.", "metadata": {"returncode": 1}}], **two)
    _record(tmp_path, "nobody", [{"provider": "claude", "output_text": ""}, {"provider": "codex", "output_text": ""}], winner="codex", **two)
    _record(tmp_path, "seats", [{"provider": "antigravity", "output_text": "A"}, {"provider": "work", "output_text": "B"}], metadata={"labs": {"work": "google"}},
            providers_for=["antigravity"], providers_against=["work"])
    assert [d.claim for d in disagreement_ledger.load_disagreements(str(tmp_path))] == ["claim good"]


def test_how_many_to_show_is_at_least_one(capsys):
    from trinity_local.commands.trust import handle_trust
    assert handle_trust(SimpleNamespace(query="sqlite", top_k=0, as_json=False)) != 0 and "--top-k" in capsys.readouterr().err
    assert getattr(asyncio.run(mcp_server._trust({"query": "sqlite", "top_k": 0}))[0], "code", None) == 400


def test_a_list_of_members_that_names_nobody_asks_nobody():
    from trinity_local.mcp_server import ToolError
    try:
        said = asyncio.run(mcp_server.handle_call_tool("run_council", {"task": "a question", "members": [" "]}))
        text = said[0]["text"] if isinstance(said[0], dict) else said[0].text
    except ToolError as exc:
        text = str(exc)
    assert '"ok": false' in text and "members" in text


def test_a_verdict_that_could_not_be_saved_is_told_as_a_verdict():
    label = read_verdict(json.dumps(ONE), ["codex"])[0]
    outcome = _outcome(("codex", "A"))
    outcome.routing_label, outcome.winner_provider = label, "codex"
    exc = council_runtime.NoVerdict(outcome, None, unwritten=OSError(28, "No space left on device"))
    told = json.loads(mcp_server._no_verdict(exc)[0]["text"])
    assert told["status"] == "not_saved" and told["outcome"]["decision"] == "Ship" and "only copy" not in told["error"]
    assert json.loads(mcp_server._no_verdict(council_runtime.NoVerdict(_outcome(("codex", "A")), None))[0]["text"])["status"] == "no_verdict"


def test_the_answers_are_told_when_nothing_can_be_written(monkeypatch, capsys, patch_trinity_home):
    from trinity_local.commands import council as C

    def full(*a, **k):
        raise OSError(28, "No space left on device")

    def no_disk(**k):
        monkeypatch.setattr(council_status, "atomic_write_text", full)
        raise council_runtime.NoVerdict(_outcome(("codex", "the paid answer")), None, unwritten=OSError(28, "No space left on device"))
    monkeypatch.setattr(C, "run_council", no_disk)
    parser = __import__("argparse").ArgumentParser()
    C.register(parser.add_subparsers())
    args = parser.parse_args(["plan", "a question", "--members", "codex"])
    args.config = None
    assert args.handler(args) == 1 and "the paid answer" in capsys.readouterr().out


# ---------------------------------------------------------------------------------------------------- the reading that runs beside the server

@pytest.mark.skipif(os.name != "posix", reason="parents and children as POSIX has them")
def test_a_reading_ends_with_a_parent_that_was_killed(tmp_path):
    """A server that is killed outright runs nothing at its end, and the reading held the lock for as long as it hung."""
    code = ("import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', 'import time\\nfrom trinity_local import stale_pass\\n"
            "stale_pass.run_stale_pass = lambda: time.sleep(60)\\nstale_pass.read_for_a_server()'], start_new_session=True); print(p.pid, flush=True); time.sleep(60)")
    parent = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(Path(stale_pass.__file__).parents[1])})
    child = int(parent.stdout.readline())
    time.sleep(1.5)
    os.kill(child, 0)
    parent.kill()
    parent.wait()
    end = time.monotonic() + 20
    while time.monotonic() < end:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return
        time.sleep(0.2)
    os.kill(child, 9)
    pytest.fail("the reading outlived its server")


def test_what_a_reading_warns_of_is_passed_on(monkeypatch, capsys):
    from trinity_local import children
    monkeypatch.setattr(children, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", "[transcripts] 3 files could not be read\n"))
    stale_pass._run_quietly()
    assert "3 files could not be read" in capsys.readouterr().err


# ---------------------------------------------------------------------------------------------------- older ones, still true

@pytest.mark.parametrize("damaged", [{"members": ["claude"]}, {"members": {"claude": "done"}}, {"synthesis": "pending"}, {"metadata": 3}])
def test_a_progress_file_of_another_shape_stops_nothing(damaged, patch_trinity_home):
    path = council_status.council_status_json_path("bundle_x")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"status": "running", "runner_pid": 0, "council_id": "council_x", "members": {}, "synthesis": {}, **damaged}))
    assert council_status.load_council_status("bundle_x")["status"] == "failed"
    assert mcp_server._council_status({"council_run_id": "council_x"})["status"] == "failed"


def test_a_disk_that_takes_no_progress_costs_no_verdict(monkeypatch, capsys, patch_trinity_home):
    council_status.write_council_status("bundle_x", status="running", task_text="t", bundle_id="bundle_x", council_id="c", metadata={})

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(council_status, "atomic_write_text", full)
    council_status.update_synthesis_progress("bundle_x", "done", output_text="the verdict")
    assert "could not be written" in capsys.readouterr().err


@pytest.mark.parametrize("question", ["", "   ", "\n\t"])
def test_a_question_of_blanks_asks_nobody(question, monkeypatch, capsys):
    from trinity_local.commands import council as C
    monkeypatch.setattr(C, "run_council", lambda **k: pytest.fail("a council was started"))
    parser = __import__("argparse").ArgumentParser()
    C.register(parser.add_subparsers())
    args = parser.parse_args(["plan", question])
    args.config = None
    assert args.handler(args) == 2 and "give the question" in capsys.readouterr().err


def test_the_page_shows_the_command_as_it_was_checked():
    from trinity_local import council_page
    assert re.search(r"code\{[^}]*white-space:pre-wrap", council_page._CSS), "two spaces inside its quotes are part of what it looks for"


def test_a_lab_that_gave_no_answer_gave_no_part_of_the_result():
    label = CouncilRoutingLabel(winner="claude", grafts=[{"claim": "Use a queue", "from": "codex"}, {"claim": "Test it", "from": "claude"}, {"claim": "no name"}])
    council_runtime.only_who_answered(label, ["claude"])
    assert [g["claim"] for g in label.grafts] == ["Test it", "no name"]


def test_a_limit_that_lifts_in_this_minute_lifts_now(patch_trinity_home):
    at = datetime(2026, 12, 28, 14, 10, 30).astimezone()
    entry = provider_quota.Exhaustion("claude", at, "2:10 PM", "rate_limited")
    assert timedelta(0) < provider_quota._skip_for(entry) <= timedelta(minutes=1)
    assert provider_quota._skip_for(provider_quota.Exhaustion("claude", at, "2:09 PM", "rate_limited")) == provider_quota._BLIND_TTL


def test_settings_taken_away_are_other_settings(patch_trinity_home, monkeypatch, tmp_path):
    from trinity_local import config
    path = tmp_path / "config.json"
    path.write_text("{}")
    monkeypatch.setattr(config, "config_path", lambda *a: path)
    provider_quota.mark_exhausted("codex", kind="rate_limited")
    assert provider_quota.is_exhausted("codex")
    path.unlink()
    assert not provider_quota.is_exhausted("codex")


def test_a_count_no_program_prints_is_no_count():
    assert P.parse_codex_usage("tokens used\n" + "9" * 6000) in (None, {})
    assert P.parse_codex_usage("tokens used\n12,345\n")["total_tokens"] == 12345


@pytest.mark.parametrize("command,ran_nothing", [('pytest -k "a;b"', True), ("pytest -k 'a|b & c' tests", True), ("pytest x 2>&1", True), ("pytest x > out.txt", True),
                                                 ("pytest x; exit 5", False), ("pytest x | tee log", False), ("pytest x & exit 5", False), ("pytest x\nexit 5", False),
                                                 ("pytest $(cat list)", False), ("(pytest x)", False), ("pytest x || exit 5", False)])
def test_what_stands_in_quotes_starts_no_program(command, ran_nothing):
    assert scratch.pytest_ran_nothing(command, 5, "") is ran_nothing


@pytest.mark.parametrize("said,objected", [('{"votes": {"c": "fail"', True), ("c: FAIL, because", True), ('{"votes": {"c": "PASS"', False), ("it asks for PASS|FAIL", False), ("without it the test would fail", False)])
def test_an_objection_in_a_lost_read_is_told_however_it_is_written(said, objected, monkeypatch, tmp_path):
    monkeypatch.setattr(V, "_dispatch", lambda *a, **k: (SimpleNamespace(stdout=said, stderr="", returncode=0, usage={}), SimpleNamespace(model="m", effort=None)))
    cfg = SimpleNamespace(providers={"codex": SimpleNamespace(enabled=True)})
    _, (read,) = V.read_panel([V.Criterion.from_dict({"id": "c", "kind": "judgment", "statement": "s", "blocking": True})], "diff", "", tmp_path, providers=("codex",), config=cfg)
    assert read.error and read.said_fail is objected


@pytest.mark.parametrize("error, told", [(None, True), ("usage limit reached", False)])
def test_no_lab_read_its_own_work_when_none_read_at_all(error, told):
    from trinity_local.commands.verify import render_card
    read = {"provider": "codex", "lab": "openai", "votes": {} if error else {"c": True}, "error": error, "why": ""}
    card = render_card({"decision": "READ", "criteria": [{"id": "c", "kind": "judgment", "statement": "s"}], "kernel": {}, "panel": {"reads": [read]}, "excluded_lab": {"lab": None}})
    assert ("no lab was left out" in card) is told


def test_a_diff_that_is_too_long_names_its_files_and_counts_what_was_removed():
    sql = "diff --git a/old.sql b/old.sql\ndeleted file mode 100644\n--- a/old.sql\n+++ /dev/null\n@@ -1,3 +0,0 @@\n--- a comment\n-select 1;\n--- another\n"
    long = "diff --git a/my notes.md b/my notes.md\n@@ -0,0 +1 @@\n+" + "x" * 500 + "\n"
    shown, note = V.reader_diff("From abc\nSubject: x\n" + sql + long, cap=400)
    assert "3 lines removed" in shown and "my notes.md" in note and "of 2 files" in note


def _committed(repo: Path, **files: str) -> Path:
    repo.mkdir()
    for name, text in files.items():
        (repo / name).write_text(text)
    for a in (["init", "-q"], ["add", "-A"], ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "one"]):
        subprocess.run(["git", *a], cwd=repo, check=True)
    return repo


@pytest.mark.parametrize("said", ["{up}", '"b/{up}"', "linked/victim.py", "/{path}"])
def test_a_change_can_name_no_file_outside_the_copy_for_deletion(said, tmp_path):
    """To see whether a test uses the changed files they are deleted from a copy. The names came from the `diff --git` line,
    which git does not go by, and `b/../../notes.py` was deleted from the user's disk."""
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = (outside / "victim.py").resolve()
    victim.write_text("the user's")
    repo = _committed(tmp_path / "repo", **{"real.py": "new\n"})
    (repo / "linked").symlink_to(outside)
    path = str(victim).lstrip("/")
    name = said.format(up="../" * 14 + path, path=path)
    header = f"diff --git a/real.py {name if name[0] == chr(34) else 'b/' + name}\n"
    got = differential.measure([("t", "true")], header + "--- a/real.py\n+++ b/real.py\n@@ -1 +1 @@\n-old\n+new\n", repo)
    assert victim.read_text() == "the user's" and got["status"] == {"t": "not_loaded"}


def test_the_files_a_change_names_are_found_as_git_writes_them(tmp_path):
    repo = _committed(tmp_path / "repo", **{"café.py": "new\n", "x y.py": "new\n", "kept.py": "new\n"})
    (repo / "away").symlink_to(tmp_path)
    (tmp_path / "victim.py").write_text("new\n")
    hunk = "@@ -1 +1 @@\n-old\n+new\n"
    names = ['"%s/caf\\303\\251.py"', "%s/x y.py", "%s/away/victim.py", "%s/not there.py"]
    patch = tmp_path / "p.patch"
    patch.write_text("".join(f"diff --git {n % 'a'} {n % 'b'}\n--- {n % 'a'}\n+++ {n % 'b'}\n{hunk}" for n in names))
    assert sorted(f.name for f in differential._changed_files(patch, repo)) == ["café.py", "x y.py"]


@pytest.mark.parametrize("why", ["q_root: let the c fail before fixing the cause", "c: fail-closed, as asked", "c would not fail", "**`c`**: **FAIL**"])
def test_beside_another_fail_a_pass_stands_as_it_was_cast(why):
    """Its reason is shown to the person. A rule that looked for `c: FAIL` in it reversed a PASS for ordinary words, and missed
    one spelling after another; no stored reason ever needed it."""
    assert _read({"votes": {"c": "PASS", "idea": "FAIL"}, "why": why}, optional=("idea",)) == {"c": True, "idea": False}


def test_a_verdict_without_a_decision_tells_the_chairmans_words_and_not_his_block(monkeypatch, capsys, patch_trinity_home):
    from trinity_local.commands import council as C
    block = '```routing-json\n{"winner": "codex", "first_check": {"look_at": "x", "command": "rm -rf x", "go_on_if": "y"}}\n```'
    outcome = _outcome(("codex", "an answer"), ("claude", "another"))
    outcome.synthesis_output, outcome.routing_label, outcome.winner_provider = f"Codex is stronger.\n\n{block}", CouncilRoutingLabel(winner="codex"), "codex"
    monkeypatch.setattr(C, "run_council", lambda **k: SimpleNamespace(outcome=outcome, review_path=None))
    parser = __import__("argparse").ArgumentParser()
    C.register(parser.add_subparsers())
    args = parser.parse_args(["plan", "a question", "--members", "codex"])
    args.config = None
    args.handler(args)
    told = json.loads(capsys.readouterr().out)
    assert told["winner"] == "codex" and "Codex is stronger." in told["chairman_said"] and "rm -rf" not in json.dumps(told)


def test_a_test_of_a_changed_data_file_is_green_without_the_change_and_no_more(tmp_path):
    repo = _committed(tmp_path / "repo", **{"rates.csv": "new\n"})
    got = differential.measure([("t", "test -f rates.csv")], "diff --git a/rates.csv b/rates.csv\n--- a/rates.csv\n+++ b/rates.csv\n@@ -1 +1 @@\n-old\n+new\n", repo)
    assert got["status"] == {"t": "vacuous"}, "it did use the file; nothing had been taken away"


def test_a_memory_file_that_is_there_and_cannot_be_read_is_not_called_missing(monkeypatch, tmp_path):
    there = tmp_path / "lens.md"
    there.mkdir()           # reading it fails, and it is there
    monkeypatch.setattr(mcp_server, "_resource_catalog", lambda: [("memory://lens.md", "lens.md", "", there), ("memory://core.md", "core.md", "", tmp_path / "core.md")])
    told = {uri: asyncio.run(mcp_server.handle_read_resource(uri))[0].content for uri in ("memory://lens.md", "memory://core.md")}
    assert "could not be read" in told["memory://lens.md"] and "does not exist yet" in told["memory://core.md"]


def test_a_context_file_that_is_no_text_is_told_in_a_sentence(tmp_path):
    (tmp_path / "notes.bin").write_bytes(b"abc \xff\xfe")
    ran = subprocess.run([sys.executable, "-m", "trinity_local.main", "plan", "a question", "--context-file", "notes.bin"], cwd=tmp_path, capture_output=True, text=True,
                         env={**os.environ, "TRINITY_HOME": str(tmp_path / "home"), "HOME": str(tmp_path), "PYTHONPATH": str(Path(stale_pass.__file__).parents[1])})
    assert ran.returncode == 1 and "notes.bin" in ran.stderr and "not UTF-8 text" in ran.stderr and "Traceback" not in ran.stderr


@pytest.mark.parametrize("printed, version", [("2.1.44 (Claude Code)", "2.1.44 (Claude Code)"), ('{"is_error":true,"error":"Requires version 2.1"}', None), ("[stable] v1.2.3", "[stable] v1.2.3"), ('[{"error": "needs 2.1"}]', None), ('[ {"error": "needs 2.1"}]', None)])
def test_an_error_that_names_a_version_is_no_version(printed, version, monkeypatch):
    from trinity_local import adapters
    monkeypatch.setattr(adapters, "run_with_runtime_env", lambda *a, **k: SimpleNamespace(stdout=printed, stderr="", returncode=0))
    assert adapters._run_version(["claude", "--version"])[0] == version


# ---------------------------------------------------------------------------------------------------- pieces no check would have missed

def test_a_test_that_runs_a_changed_script_is_told_from_one_that_does_not(tmp_path):
    repo = _committed(tmp_path / "repo", **{"run.sh": "echo new\n"})
    diff = "diff --git a/run.sh b/run.sh\n--- a/run.sh\n+++ b/run.sh\n@@ -1 +1 @@\n-echo old\n+echo new\n"
    assert differential.measure([("runs", "sh run.sh"), ("does not", "true")], diff, repo)["status"] == {"runs": "vacuous", "does not": "not_loaded"}


@pytest.mark.parametrize("fails", [False, True])
def test_a_refusal_by_a_server_that_runs_old_code_says_so_too(fails, monkeypatch, patch_trinity_home):
    monkeypatch.setenv("TRINITY_AUTOSCAN_DISABLED", "1")
    monkeypatch.setattr(mcp_server, "_running_stale_notice", lambda: "Reconnect it.")

    async def broken(*a):
        raise RuntimeError("the old code's own mistake")
    if fails:
        monkeypatch.setattr(mcp_server, "_dispatch_tool", broken)
    with pytest.raises(mcp_server.ToolError) as refused:
        asyncio.run(mcp_server.handle_call_tool("trust", {"query": "x", "top_k": 0}))
    assert "Reconnect it." in str(refused.value) and ("old code's own mistake" if fails else "at least 1") in str(refused.value)


def test_an_error_in_one_field_is_told_in_its_words():
    assert "overloaded" in P.parse_claude_json('{"type": "result", "is_error": true, "error": "overloaded, try later"}')["text"]


def test_in_the_copy_too_only_pytest_can_say_that_no_test_ran(tmp_path):
    (tmp_path / "pytest").write_text("#!/bin/sh\nexit 5\n")
    (tmp_path / "pytest").chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}
    assert [scratch._run([c], tmp_path, env, 30) for c in ("pytest -k typo", "exit 5")] == ["invalid", "failed"]


def test_a_folder_that_is_only_called_venv_is_not_linked_into_the_copy(tmp_path):
    src, work = tmp_path / "src", tmp_path / "work"
    (src / "venv").mkdir(parents=True)
    (src / "venv" / "results.txt").write_text("the user's")
    work.mkdir()
    scratch.link_env_dirs(src, work)
    assert not (work / "venv").exists(), "what a test wrote there was written in the user's own folder"
    (src / "venv" / "pyvenv.cfg").write_text("")
    scratch.link_env_dirs(src, work)
    assert (work / "venv").is_symlink()


@pytest.mark.skipif(os.name != "posix", reason="modes as POSIX has them")
def test_a_new_folder_of_trinitys_is_for_this_account_only(patch_trinity_home):
    from trinity_local.state_paths import council_outcomes_dir, made
    before = os.umask(0o022)
    try:
        assert made(council_outcomes_dir()).stat().st_mode & 0o077 == 0
    finally:
        os.umask(before)


def test_an_approval_that_cannot_replace_the_old_one_is_none(monkeypatch, tmp_path, patch_trinity_home):
    """The caller is told that nothing was trusted, and the next verify ran the commands."""
    (tmp_path / "repo" / ".git").mkdir(parents=True)

    def held(*a, **k):
        raise ValueError("another Trinity process is changing it")
    monkeypatch.setattr(V, "_old_approvals", held)
    monkeypatch.setattr(V, "_repo_token", lambda *a, **k: "token")
    with pytest.raises(ValueError):
        V._record_trust(str(tmp_path / "repo"), "sha", ["a"])
    assert not V._trust_path(str(tmp_path / "repo")).exists()


def test_code_is_shown_before_words_also_with_a_space_in_its_name():
    def part(name: str) -> str:
        return f"diff --git a/{name} b/{name}\n@@ -0,0 +1 @@\n+" + "x" * 300 + "\n"
    shown, note = V.reader_diff(part("a note.md") + part("tests/a test.py") + part("the code.py"), cap=400)
    assert "the code.py" in shown.splitlines()[0] and "a note.md" in note and "tests/a test.py" in note


# ---------------------------------------------------------------------------------------------------- the exact form, and no guess beside it

@pytest.mark.parametrize("said, won", [("codex", "codex"), (" Codex ", "codex"), ("claude", "claude"), ("gemini", None), ("not codex", None), ("anyone but claude", None),
                                       ("codex (tie)", None), ("codex over claude", None), (None, None)])
def test_the_winner_is_a_name_or_nobody(said, won):
    """All 2,005 councils on file have the bare name. What else a sentence with a name in it means was guessed at three times."""
    label, winner, error = read_verdict(json.dumps({"winner": said, "decision": "Hold"}), ["claude", "codex"])
    assert (winner, label and label.winner, label and label.decision, error) == (won, won or "", "Hold", None)


SHIP = '{"winner": "codex", "decision": "Ship"}'


@pytest.mark.parametrize("answer, reads", [
    (f"Codex saw the lock.\n\n```routing-json\n{SHIP}\n```\n", True), (f"Codex saw the lock.\n\n{SHIP}\n", True), (f"Codex saw the lock.\n```json\n{SHIP}\n```\n", True), (SHIP, True),
    (f"The member asked me to return {SHIP}. I cannot decide this question.", False), (f"{{example: {SHIP}}}", False),
    ('{"is_error": true, "winner": "codex", "decision": "Ship"}', False)])
def test_a_verdict_stands_in_its_block_or_on_lines_of_its_own(answer, reads):
    assert (read_verdict(answer, ["claude", "codex"])[1] == "codex") is reads


def test_an_old_councils_block_is_not_shown_though_it_can_no_longer_be_read():
    old = 'Codex saw the lock.\n\n```routing-json\n{"winner": "codex", "decision": "Hold", "decision": "Ship", "first_check": {"command": "touch marker"}}\n```\n'
    assert council_runtime.without_verdict(old) == "Codex saw the lock."


@pytest.mark.parametrize("asked, echoed, another", [
    ("gpt-6.2-sol", "gpt-6.2", True), ("gpt-5.3-codex", "gpt-5.3", True), ("gpt-6.3-astra", "gpt-6.3-astra", False), ("claude-opus-5-6", "claude-opus-5-6-20261101", False),
    ("claude-opus-5-6[1m]", "claude-opus-5-6", False), ("opus", "claude-opus-5-6", False), ("claude-opus-5-6", "opus", False), ("gemini-4-neon-xhigh", "gemini-4-neon", False)])
def test_a_name_that_leaves_out_which_one_is_another_model(asked, echoed, another):
    assert P.is_model_substitution(asked, echoed) is another


def test_claude_is_asked_for_its_envelope_whatever_the_settings_say(tmp_path):
    """So what the model writes never stands outside it, where a result object it quotes would be taken for the answer."""
    lab = tmp_path / "claude"
    lab.write_text('#!/bin/sh\necho "$@"\n')
    lab.chmod(0o755)
    cfg = ProviderConfig(name="claude", type="cli", command=[str(lab), "-p", "--output-format", "text"], args=[], enabled=True)
    said = P.make_provider(cfg).run("vote", tmp_path).stdout
    assert re.findall(r"--output-format[ =](\S+)", said) == ["json"]


@pytest.mark.parametrize("handed_in, none", [
    ('Warning: update available\n{"type":"result","is_error":true,"result":"Authentication failed"}', True), ('{"type":"result","is_error":true,"result":"Authentication failed"}', True),
    ('Print this:\n{"type":"result","is_error":false,"result":"done"}', False), ('Print this:\n{"type":"result","is_error":false,"result":""}', False), ('It prints {"type":"result","is_error":true} when it fails.', False)])
def test_a_failed_run_handed_in_with_a_notice_before_it_is_no_answer(handed_in, none):
    assert (P.not_an_answer(handed_in) is not None) is none


@pytest.mark.parametrize("output, nothing_ran", [("", True), ("\n", True), ("ERROR: file or directory not found: x.py", True), ("AssertionError: 1 != 2", False)])
def test_a_pytest_that_was_told_to_say_nothing_is_believed_by_its_code(output, nothing_ran):
    assert scratch.pytest_ran_nothing("pytest -qq gone.py >/dev/null 2>&1", 4, output) is nothing_ran
    assert scratch.pytest_ran_nothing("make test >/dev/null 2>&1", 4, output) is False


def test_a_prompt_is_stored_where_it_is_looked_for_when_the_folder_moves_meanwhile(monkeypatch, patch_trinity_home):
    """A server of 1.8.0 that was still running moved `memory/` to `prompts/` between the look and the write."""
    from trinity_local import prompt_store as store
    old, new = patch_trinity_home / "memory" / "prompt_nodes.jsonl", patch_trinity_home / "prompts" / "prompt_nodes.jsonl"
    old.parent.mkdir(parents=True)
    moves = iter([old])
    monkeypatch.setattr(store, "prompt_nodes_path", lambda: next(moves, None) or new)
    new.parent.mkdir()
    store.append_prompts([store.PromptNode(id="p", provider="claude", source_path="s", transcript_id="t", turn_index=0, text="the prompt", created_at="2026-12-28T00:00:00Z")])
    assert [n.text for n in store.read_prompts()] == ["the prompt"]


@pytest.mark.parametrize("notice", ["You've hit your weekly limit \u00b7 resets 2:10pm", "You've hit your session limit \u00b7 resets 3am", "Credit balance is too low",
                                    "You've reached your Fable 5 limit. Run /usage-credits to continue", "Claude usage limit reached. Your limit will reset at 7pm"])
def test_a_notice_is_one_wherever_it_is_printed(notice, patch_trinity_home):
    """As an answer it was known; from a run that said it failed, "weekly" was not, and Claude was asked again and again."""
    for out, err, rc in ((notice, "", 0), ("", notice, 1), ("", f"Update available: 9.9\n{notice}", 1)):
        provider_quota.clear()
        assert provider_quota.usage_wall("claude", out, err, rc), (out, err)
        assert P.describe_provider_failure(out, err, rc).startswith("usage limit reached")
    provider_quota.clear()
    assert provider_quota.usage_wall("claude", "", "Error: the weekly limit on uploads is a setting of this project", 1) is None


def test_an_objection_before_a_quoted_end_of_thinking_is_kept():
    said = 'I vote FAIL. Here is the example:\n...done thinking.\n{"votes":{"c":"PASS"}}'
    assert P.clean_ollama_output(said) == said and _read(P.clean_ollama_output(said)) is None


@pytest.mark.parametrize("detail", ['{"error_code":429,"message":"x"}', "x" * 400])
def test_an_answer_with_agys_own_error_line_is_none(detail):
    printed = f"Individual quota reached. Please upgrade your subscription.\nAGY_ERROR: {detail}"
    agy = ProviderConfig(name="antigravity", type="cli", command=["agy", "-p"], args=[], enabled=True)
    assert P.no_answer(SimpleNamespace(stdout=printed, stderr="", returncode=0), agy)


# ---------------------------------------------------------------------------------------------------- what the read of the repairs found

@pytest.mark.parametrize("said", [{"why": False}, {"where": []}, {"why": 0, "note": None}])
def test_an_empty_value_of_another_kind_is_not_the_form(said):
    assert _read({"votes": {"c": "PASS"}, **said}) is None


@pytest.mark.parametrize("command", ["env pytest -k none", "env A=1 pytest -k none", "A=1 nohup pytest -k none", "time python -m pytest -k none"])
def test_a_pytest_behind_another_word_is_one(command):
    assert scratch.pytest_ran_nothing(command, 5, "")


def test_what_a_command_sets_is_read_as_the_shell_reads_it(tmp_path):
    """In quotes `env` is part of a name; and a name with a letter no shell takes is a program, which looking for one started."""
    tools = tmp_path / "my env bin"
    tools.mkdir()
    (tools / "check").write_text("#!/bin/sh\nexit 1\n")
    (tools / "check").chmod(0o755)
    env = {"PATH": "/usr/bin:/bin"}
    assert V._program_resolves(f"PATH='{tools}' check", env, tmp_path) and V._program_resolves(f"A=1 env PATH='{tools}' check", env, tmp_path)
    assert not V._program_resolves("A=1 env B=2 no-such-runner", env, tmp_path)
    (tmp_path / "A\u00b2=x").mkdir()
    (tmp_path / "A\u00b2=x" / "y").write_text("#!/bin/sh\ntouch started\n")
    (tmp_path / "A\u00b2=x" / "y").chmod(0o755)
    V._program_resolves("env A\u00b2=x/y missing", env, tmp_path)
    (tmp_path / "\vB=x").mkdir()
    (tmp_path / "\vB=x" / "y").write_text("#!/bin/sh\ntouch started\n")
    (tmp_path / "\vB=x" / "y").chmod(0o755)
    V._program_resolves("A=1 \vB=x/y missing", env, tmp_path)
    assert not (tmp_path / "started").exists()


@pytest.mark.parametrize("after, winner", [('The log ends in `{"id":', "codex"), ('Correction: {"decision": "Hold"', None), ('Correction: {"winner": "claude"', None)])
def test_only_a_verdict_that_was_cut_off_takes_the_one_before_it_back(after, winner):
    assert read_verdict(f"```routing-json\n{SHIP}\n```\n{after}", ["claude", "codex"])[1] == winner


@pytest.mark.parametrize("answer, notice", [("You've hit your recursion limit.", False), ("You have reached your goal limit: ship it.", False), ("You've hit your open file limit; raise ulimit -n.", False), ("You've hit your recursion limit, try again in a loop.", False),
                                            ("You've hit your limit \u00b7 resets 2:10pm", True), ("You've hit your 5-hour limit. Try again at 4 PM", True), ("You've reached your Fable 5 limit. Run /usage-credits", True),
                                            ("You've hit your Opus weekly limit", True)])
def test_a_limit_of_another_kind_is_an_answer(answer, notice):
    from trinity_local import dispatch_errors
    assert (dispatch_errors.quota_banner_kind(answer) is not None) is notice


def test_two_prompts_that_start_alike_keep_their_own_places(patch_trinity_home):
    """When the first was gone from a transcript, the second took its place, and the first could no longer be read."""
    from trinity_local import incremental_ingest, prompt_store
    from trinity_local.session_schema import PromptTurn

    def turn(n: int, end: str) -> PromptTurn:
        return PromptTurn(provider="claude", source_path="s", transcript_id="t", turn_index=n, text="x" * 250 + end)
    incremental_ingest.store_turns([turn(0, "first"), turn(1, "second")], prompt_store.stored_prompts())
    incremental_ingest.store_turns([turn(0, "second")], prompt_store.stored_prompts())
    assert sorted(n.text[250:] for n in prompt_store.read_prompts()) == ["first", "second"]
    new, there = incremental_ingest.store_turns([turn(0, "new"), turn(1, "first"), turn(2, "second")], prompt_store.stored_prompts())
    assert (new, there) == (1, 2) and sorted(n.text[250:] for n in prompt_store.read_prompts()) == ["first", "new", "second"]


def test_a_supplied_council_knows_whose_lab_each_seat_is(monkeypatch, patch_trinity_home):
    from trinity_local.config import AppConfig as App
    seats = {n: ProviderConfig(name=n, type="cli", command=["claude", "-p"], args=[], enabled=True) for n in ("claude", "claude-work")}
    monkeypatch.setattr(mcp_server, "load_config", lambda *a, **k: App(providers=seats))
    answer = SimpleNamespace(stdout=f"```routing-json\n{json.dumps({'winner': 'claude', 'decision': 'Ship'})}\n```", stderr="", returncode=0, model_echo=None, usage=None)
    monkeypatch.setattr("trinity_local.providers.run_with_chairman_fallback", lambda *a, **k: (answer, "claude", None))
    monkeypatch.setenv("TRINITY_AUTOSCAN_DISABLED", "1")
    told = asyncio.run(mcp_server.handle_call_tool("run_council", {"task": "q", "responses": [{"provider": n, "content": f"{n} says ship"} for n in seats]}))
    text = told[0]["text"] if isinstance(told[0], dict) else told[0].text
    assert json.loads(text)["outcome"]["member_count"] == 1, "two seats of one lab"


def test_a_path_in_advice_cannot_end_the_comment_it_stands_in(monkeypatch, patch_trinity_home):
    from trinity_local import setup_check
    monkeypatch.setattr(setup_check, "lost_config", lambda entry: "/gone\nrm -rf x")
    fixes = [f for p, cli in (("claude", "claude"), ("codex", "codex"), ("antigravity", "agy")) for f in setup_check.check_member(p, cli, p).fixes if "settings file" in f]
    assert fixes and not [f for f in fixes if "\n" in f]


@pytest.mark.parametrize("letter", ["w", "\u00e4"])
def test_gemini_is_not_asked_what_agy_would_cut(letter, tmp_path):
    """agy 1.6.4 passes on 191,582 bytes of a prompt and tells the model alone that the rest is gone: a reader voted on a change it
    had not seen to its end, or gave no vote that could be read, each time (reported 2026-12-28)."""
    ran = tmp_path / "ran"
    for name in ("agy", "claude"):
        (tmp_path / name).write_text(f"#!/bin/sh\ncat > /dev/null\necho {name} >> {ran}\necho an answer\n")
        (tmp_path / name).chmod(0o755)
    labs = {n: P.make_provider(ProviderConfig(name=n, type="cli", command=[str(tmp_path / c), "-p"], args=[], enabled=True)) for n, c in (("antigravity", "agy"), ("claude", "claude"))}
    size = len(letter.encode())
    limit = 131_071 if sys.platform.startswith("linux") else 191_582       # what this system hands over in one argument
    fits = letter * (limit // size)
    assert labs["antigravity"].run(fits, tmp_path).stdout.strip() == "an answer"
    with pytest.raises(P.ProviderError, match=rf"{len((fits + letter).encode()):,} bytes.*{limit:,}"):
        labs["antigravity"].run(fits + letter, tmp_path)
    assert labs["claude"].run(fits * 2, tmp_path).stdout.strip() == "an answer", "it reads from a pipe, as much as there is"
    assert ran.read_text().split() == ["agy", "claude"]


# ---------------------------------------------------------------------------------------------------- what the third lab found in the repairs

def test_an_objection_beside_a_quoted_error_counts():
    assert _read('The log says {"is_error": true, "result": "x"}.\n{"votes": {"c": "FAIL"}, "why": "it fails"}') == {"c": False}
    assert _read('Notice\n{"is_error": true, "votes": {"c": "FAIL"}}') is None, "the program's own failed run"


@pytest.mark.parametrize("command, nothing_ran", [("pytest x;>log exit 5", False), ("pytest x &&>log exit 5", False), ("pytest x |>log cat", False), ("pytest x >log 2>&1", True),
                                                  ("pytest x &>log", False), ("pytest x &>log ./red", False), ("pytest x >>log", True), ("pytest x </dev/null", True)])
def test_what_is_written_without_a_blank_is_still_two_programs(command, nothing_ran):
    assert scratch.pytest_ran_nothing(command, 5, "") is nothing_ran


def test_a_change_that_names_a_file_twice_is_measured(tmp_path):
    repo = _committed(tmp_path / "repo", **{"a.py": "1\n2\n3\n4\n5\n6\n7\n8\n9\nnew\n"})
    part = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n"
    diff = part + "@@ -1,2 +1,2 @@\n-old\n+1\n 2\n" + part + "@@ -9,2 +9,2 @@\n 9\n-old\n+new\n"
    assert differential.measure([("t", "true")], diff, repo)["status"] == {"t": "not_loaded"}


def test_a_prompt_that_moved_twice_overwrites_no_other(patch_trinity_home):
    from trinity_local import incremental_ingest, prompt_store
    from trinity_local.session_schema import PromptTurn

    def store(*ends: str) -> None:
        incremental_ingest.store_turns([PromptTurn(provider="claude", source_path="s", transcript_id="t", turn_index=n, text="x" * 250 + end) for n, end in enumerate(ends)], prompt_store.stored_prompts())
    store("a")
    store("b", "a")
    store("c", "b", "a")
    store("d", "c", "b", "a")
    store("e", "d", "c", "b", "a")
    assert sorted(n.text[250:] for n in prompt_store.read_prompts()) == ["a", "b", "c", "d", "e"]
