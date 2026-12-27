"""Reading why a lab's CLI failed (release sweep, 2026-12-26). A wrong reading parks a healthy lab for 45 minutes,
drops its answer, or lets a failure through as one."""
from __future__ import annotations

import json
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
    return ProviderConfig(name=name, type=type, enabled=True, label=name, command=list(command), args=[],
                          task_types=set(), **{"model": "claude-opus-5", "effort": "high", **k})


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
    assert classify_dispatch_failure(provider="codex", returncode=-1, stderr=said).kind is DispatchErrorKind.TIMEOUT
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
    ("gpt-5", "gpt-5-mini", True), ("claude-opus-5", "claude-opus-5-20260101", False), ("gpt-6-astra", "GPT-6", False),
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
    assert P.injects_model_flag(config) and P.effort_provenance(config) == "pinned"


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
