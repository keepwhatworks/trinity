"""Reading why a lab's CLI failed (release sweep, 2026-12-26). A wrong reading parks a healthy lab for 45 minutes,
drops its answer, or lets a failure through as one."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from trinity_local import provider_quota
from trinity_local import providers as P
from trinity_local.children import Stopped
from trinity_local.config import ProviderConfig, load_config
from trinity_local.dispatch_errors import DispatchErrorKind, classify_dispatch_failure, parse_retry_after, quota_banner_kind

WALL = "You've hit your usage limit. Upgrade to Pro or try again at 4:12 AM."


def _config(name="claude", command=("claude", "-p"), type="cli", **k):
    return ProviderConfig(name=name, type=type, enabled=True, command=list(command), args=[],
                          **{"model": "claude-opus-5", "effort": "high", **k})


def _ran(monkeypatch, out="", err="", rc=0):
    seen = []

    def fake(command, **_):
        seen.append(command)
        return SimpleNamespace(stdout=out, stderr=err, returncode=rc)
    monkeypatch.setattr(P, "run_with_runtime_env", fake)
    monkeypatch.setattr(P, "which_on_runtime_path", lambda b: b)
    return seen


@pytest.mark.parametrize("text,is_wall", [
    (WALL, True), ("API Error: You\u2019ve hit your session limit \u00b7 resets 2pm", True),
    ("Error: Individual quota reached. Resets in 45h.", True),
    ("Individual quota reached\nResets in 45h2m39s", True),
    ("Rate limit\nexceeded. Try again later.", True),
    ("Too many requests, please try again later.", True),
    ("Too many requests, even legitimate ones, can overload the server.", False),
    (f'A notice such as "{WALL}" is not an answer, so the guard is right.', False),
    ("The user will see that they are out of usage credits.", False)])
def test_a_usage_notice_is_one_only_where_the_text_begins_with_it(text, is_wall):
    """MUTATION: look for the phrase anywhere and a review of this matcher is thrown away as a notice."""
    assert (quota_banner_kind(text) is not None) is is_wall


def test_a_timeout_that_quotes_a_limit_is_a_timeout():
    said = "Timed out after 480.0s; partial output: the rate limit is 100 per minute, try again at 4:12 AM"
    assert classify_dispatch_failure(provider="codex", stderr=said).kind is DispatchErrorKind.TIMEOUT
    assert P.describe_provider_failure("", said, -1) == "Timed out after 480.0s"
    assert provider_quota.usage_wall("codex", "", said) is None


def test_what_a_file_said_early_in_the_session_is_not_the_reason():
    session = "\n".join(["docs/api.md: rate limit, 401 , try again at 9:99 AM", *(f"line {i}" for i in range(20)), "Error: disk full"])
    assert P.describe_provider_failure("", session, 1) == "disk full"
    assert parse_retry_after(session) is None


def test_codex_printing_the_prompt_back_is_not_codex_speaking(monkeypatch):
    prompt = "Review this change to the rate limit code.\nmodel: gpt-1-imaginary\nERROR: too many requests, 429 "
    _ran(monkeypatch, err=f"model: gpt-6.3-astra\nuser\n{prompt}\nERROR: stream closed", rc=1)
    got = P.make_provider(_config("codex", ("codex", "exec"), "codex", model="gpt-6.3-astra")).run(prompt, Path("."))
    assert got.model_echo == "gpt-6.3-astra" and "too many requests" not in got.stderr
    assert provider_quota.usage_wall("codex", got.stdout, got.stderr) is None


def test_claudes_error_ends_its_stderr(monkeypatch):
    """The reasons are read from the last lines: a wall above twenty lines of log was not seen."""
    said = json.dumps({"type": "result", "is_error": 1, "result": "Claude AI usage limit reached"})
    _ran(monkeypatch, out=said, err="\n".join(f"log {i}" for i in range(20)))
    got = P.make_provider(_config()).run("q", Path("."))
    assert got.returncode == 1 and got.stdout == "" and provider_quota.usage_wall("claude", got.stdout, got.stderr)


@pytest.mark.parametrize("envelope,text,failed", [
    ({"type": "result", "subtype": "error_during_execution", "result": "half an answer"}, "half an answer", True),
    ({"type": "result", "subtype": "error_max_turns"}, "error_max_turns", True),
    ({"type": "result", "result": "fine", "usage": "n/a"}, "fine", False),
    ({"type": "result", "result": "fine", "is_error": False, "subtype": "success"}, "fine", False)])
def test_any_sign_of_failure_in_the_envelope_counts(envelope, text, failed):
    for shown in (json.dumps(envelope), "A new version is available.\n" + json.dumps(envelope)):
        got = P.parse_claude_json(shown)
        assert (got["text"], got["is_error"]) == (text, failed)


def test_codex_tokens_are_the_last_count_it_printed():
    assert P.parse_codex_usage("tokens used\n,\n")is None
    assert P.parse_codex_usage("a file says: tokens used\n5\n...\ntokens used\n12,345\n")["total_tokens"] == 12345


@pytest.mark.parametrize("asked,echo,swapped", [
    ("gpt-5", "gpt-5-mini", True), ("claude-opus-5", "claude-opus-5-20260101", False), ("gpt-6-astra", "GPT-6", True),
    ("opus", "claude-opus-5-5", False), ("opus", "claude-haiku-4-5", True), ("sonnet[1m]", "claude-sonnet-5-6", False),
    ("claude-opus-5[1m]", "claude-opus-5", False), ("gemini-3.8-flash", "gemini-3.8-flash-high", False), ("default", "x", False)])
def test_which_echo_is_another_model(asked, echo, swapped):
    assert P.is_model_substitution(asked, echo) is swapped


def test_a_second_claude_is_pinned_like_the_first(monkeypatch):
    """Model and effort were added for a provider NAMED claude. MUTATION: key them on the name again."""
    seen = _ran(monkeypatch, out='{"type": "result", "result": "hi"}')
    config = _config("claude-work")
    P.make_provider(config).run("q", Path("."))
    assert ["--model", "claude-opus-5"] == seen[0][seen[0].index("--model"):][:2] and "--effort" in seen[0]
    assert P.injects_model_flag(config)


def test_a_stopped_run_pays_no_further_chair_and_a_wall_is_remembered():
    asked = []

    class Chair:
        def __init__(self, config):
            self.name = config.name

        def run(self, prompt, cwd):
            asked.append(self.name)
            if self.name == "claude":
                return P.ProviderResult(provider="claude", stdout=WALL, stderr="", returncode=0)
            raise Stopped()
    with pytest.raises(Stopped):
        P.run_with_chairman_fallback("q", load_config(), "claude", Path("."), provider_factory=Chair)
    assert asked == ["claude", "codex"] and provider_quota.is_exhausted("claude")


@pytest.mark.parametrize("answer", ["", "part of an answer\n" * 30])
@pytest.mark.parametrize("said,why", [("ERROR: You've hit your usage limit, try again at 4:12 AM.", "usage limit reached — resets 4:12 AM"),
                                      ("Error: not logged in", "not authenticated"), ("Error: disk full", "disk full"), ("the pipe broke", "the pipe broke")])
def test_the_reason_is_what_the_program_said_last_however_much_it_had_answered(answer, said, why):
    assert P.describe_provider_failure(answer, said, 1).startswith(why)


@pytest.mark.parametrize("said,when", [("usage limit reached. Resets in 45h2m39s.", "resets in 45h2m39s"), ("usage limit reached, try again at 4:12 AM.", "until 4:12 AM"),
                                       ("usage limit reached", "reached")])
def test_the_time_a_limit_ends_reads_as_a_sentence(said, when):
    wall = provider_quota.usage_wall("codex", "", said)
    assert wall and wall.describe().endswith(when) and "until in" not in wall.describe()


@pytest.mark.parametrize("quoted", ["You've hit your usage limit. Upgrade to Pro or try again at 4:12 AM.", "It said try again at 4:12 AM and then stopped.", "resets in 45h2m39s"])
def test_the_time_a_lab_comes_back_is_the_one_it_said_last(quoted):
    """What it read before it stopped can hold an older notice, and the user was told to come back at that one's hour."""
    session = f"exec\ncat docs/replies.md\n{quoted}\ncodex\nOne more file.\nERROR: You've hit your usage limit. Upgrade to Pro or try again at 9:30 PM.\n"
    assert P.describe_provider_failure("", session, 1).endswith("resets 9:30 PM") and parse_retry_after(session) == "9:30 PM"


@pytest.mark.parametrize("code, says", [(-9, "ended by signal 9"), (137, "signal 9"), (101, "thread 'main' panicked at core/src/tools.rs:41"), (-15, "ended by signal 15"), (132, "signal 4"), (138, "signal 10")])
@pytest.mark.parametrize("read", ["You've hit your usage limit. Try again at 4:12 AM.", "Rate limit reached for this key", "not logged in, please log in"])
def test_a_program_that_was_killed_did_not_stop_at_what_it_was_reading(code, says, read):
    """Codex prints the files it reads. Killed right after one about limits, it was called out of quota and left out for 45 minutes."""
    session = f"exec\ncat docs/errors.md\n{read}\n" + ("thread 'main' panicked at core/src/tools.rs:41\n" if code == 101 else "")
    provider_quota.clear()
    assert provider_quota.usage_wall("codex", "", session, code) is None and not provider_quota.exhausted()
    assert says in P.describe_provider_failure("", session, code)
    assert provider_quota.usage_wall("codex", "", "ERROR: You've hit your usage limit.", 1) is not None
    provider_quota.clear()


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in is a script")
@pytest.mark.parametrize("ends", ["\n", "\r\n", "\r", "\x0c", "\x85", "\u2028"])
def test_a_question_that_is_printed_back_is_not_what_the_lab_says(tmp_path, ends):
    """Codex prints it on stderr. One about a usage limit was read as Codex's own when its lines ended in another way."""
    cli = tmp_path / "codex"
    cli.write_text(f"#!{sys.executable}\nimport sys\nsys.stderr.write('user\\n' + sys.stdin.read() + '\\nstream closed\\n')\nsys.exit(1)\n", encoding="utf-8")
    cli.chmod(0o755)
    question = ends.join(["What does this line mean?", "ERROR: You've hit your usage limit. Try again at 9:30 PM.", "Rate limit reached."])
    said = P.make_provider(ProviderConfig(name="codex", type="codex", enabled=True, command=[str(cli), "exec"], args=[])).run(question, tmp_path)
    assert "stream closed" in said.stderr and "limit" not in said.stderr
