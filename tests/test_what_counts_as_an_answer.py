"""One rule for what a lab's run answered (`providers.no_answer`), and what it stands on: Claude's result object,
usage-limit notices, model names, and how the prompt gets there.

Council members, chairs, verify's readers and the lens build each had a rule of their own, and each missed something
another caught (full sweep of 1.8.0, 2026-12-26). Every case here was reproduced on the code it replaced."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from trinity_local import provider_quota
from trinity_local import providers as P
from trinity_local.config import ProviderConfig
from trinity_local.dispatch_errors import DispatchErrorKind as K
from trinity_local.dispatch_errors import classify_dispatch_failure, quota_banner_kind


@pytest.fixture(autouse=True)
def _home(patch_trinity_home):
    provider_quota.clear()
    yield
    provider_quota.clear()


def _cfg(name="codex", type="codex", command=("codex", "exec"), model="gpt-6-astra", **k):
    return ProviderConfig(**{**dict(name=name, type=type, enabled=True, command=list(command), args=[],
                                    model=model), **k})


def _res(out="I pick B.", err="", rc=0, echo=None, provider="codex"):
    return P.ProviderResult(provider=provider, stdout=out, stderr=err, returncode=rc, model_echo=echo)


def _reason(res, cfg=None):
    bad = P.no_answer(res, cfg)
    return bad and bad[0]


@pytest.mark.parametrize("res,reason", [
    (_res(), None),
    (_res("You're out of usage credits. Switch to another model."), "quota_banner"),
    # With exit 0 what it printed is its answer, whatever stands on stderr: a page it read, its own words again, a wait it came
    # back from. A rule for "it had only begun" threw such answers away and left the lab out for 45 minutes (2026-12-28).
    (_res("Yes. Use SQLite.", "ERROR: You've hit your usage limit. Try again in 2 hours."), None),
    (_res('{"votes": {"a": "PASS"}}', "ERROR: You've hit your usage limit. Try again in 2 hours."), None),
    (_res("I pick B.", "I read limits.md: it says how a usage limit is told."), None),
    # What it printed before it failed is a fragment, or the failure itself.
    (_res("I recommend shipping", "ERROR: You've hit your usage limit", rc=1), "nonzero_exit"),
    (_res("Please log in to continue", rc=1), "nonzero_exit"),
    (_res("", "Timed out after 480.0s", rc=-1), "timeout"),
    (_res("   "), "empty_answer"),
    (_res("", "no output produced: headless mode cannot prompt for permission"), "headless_tool_denied"),
    (_res(echo="gpt-5.6-sol"), "model_substitution"),
    (_res(echo="GPT-6"), "model_substitution"),        # no program shortens the name it was given
])
def test_what_is_no_answer(res, reason):
    assert _reason(res, _cfg()) == reason


def test_a_model_the_cli_chose_itself_is_no_substitution():
    assert _reason(_res(echo="gpt-5.6-sol"), _cfg(model=None)) is None


def test_an_answer_agy_cut_off_is_none_but_the_words_alone_are():
    """agy exits 0 with what it had. The same words from another CLI are a warning about something else."""
    cut = _res("Ship", "Print timeout reached, returning partial output")
    agy = _cfg("antigravity", "cli", ("agy", "-p"), None)
    assert _reason(cut, agy) == "timeout" and _reason(cut, _cfg()) is None


# ---- Claude's result object

FAILED = {"type": "result", "is_error": True, "result": "Request failed"}


@pytest.mark.parametrize("out", [
    json.dumps(FAILED), json.dumps({**FAILED, "is_error": "true"}), json.dumps({**FAILED, "is_error": 1}),
    json.dumps(FAILED) + "\nSession ended", "Update available\n" + json.dumps(FAILED),
    json.dumps({"is_error": True, "errors": ["Authentication failed"]}),
    json.dumps({**FAILED, "modelUsage": {"x": {"outputTokens": "12"}}}),
    json.dumps({"type": "result", "subtype": "error_max_turns", "result": "half of it"}),
])
def test_every_spelling_of_a_failed_run_is_one(out):
    assert P.parse_claude_json(out)["is_error"] is True


def test_the_errors_beside_a_partial_result_are_kept():
    text = P.parse_claude_json(json.dumps({**FAILED, "result": "Partial analysis",
                                           "errors": ["You've hit your usage limit"]}))["text"]
    assert text.startswith("Partial analysis") and "usage limit" in text
    assert classify_dispatch_failure(provider="claude", stderr=text).kind is K.RATE_LIMITED


def test_an_example_an_answer_quotes_is_not_the_answer():
    quoted = 'I vote FAIL. The requested example was\n{"result":"{\\"votes\\":{\\"c\\":\\"PASS\\"}}"}'
    assert P.parse_claude_json(quoted) is None


def test_a_notice_after_a_good_answer_is_dropped():
    assert P.parse_claude_json('{"type":"result","result":"B"}\nUpdate available: run claude update')["text"] == "B"


def test_a_model_name_that_is_no_text_is_ignored():
    run = P.parse_claude_json('{"type":"result","result":"B","modelUsage":{"claude-opus-5-5":{"outputTokens":1,"canonicalModel":42}}}')
    assert run["text"] == "B" and run["model"] == "claude-opus-5-5"


# ---- usage limits

@pytest.mark.parametrize("text", [
    "ERROR: 429 You've hit your usage limit. Try again at 4:12 AM.", "You have hit your session limit",
    "You've hit your usage limit. " + "x" * 400, "API Error: Credit balance is too low", "Rate limit exceeded",
    "error: Individual quota reached. Please upgrade your subscription. Resets in 45h2m39s.",
    "Individual quota reached for this model.",
])
def test_a_usage_limit_printed_as_the_answer_is_one(text):
    assert quota_banner_kind(text) is not None


@pytest.mark.parametrize("text", [
    '"Individual quota reached" is the exact message the parser should recognize.',
    "Rate limit exceeded is the right error here: return 429 and a Retry-After header.",
    "Rate limit exceeded for this endpoint should map to 429.",
    "A banner such as You've hit your usage limit is not an answer.",
])
def test_an_answer_about_limits_is_an_answer(text):
    assert quota_banner_kind(text) is None


@pytest.mark.parametrize("stderr,kind", [
    ("ERROR: You've hit your usage limit\n" + "cleanup\n" * 12, K.RATE_LIMITED),
    ("You've hit your usage limit.\nERROR: the turn failed", K.RATE_LIMITED),
    ("workdir: /project/billing\nERROR: invalid API key", K.AUTH_FAILED),
    ("I read middleware.py: the rate limit is applied per IP\nERROR: stream disconnected before completion", K.UNKNOWN),
])
def test_only_what_stopped_the_run_is_a_limit(stderr, kind):
    assert classify_dispatch_failure(provider="codex", stderr=stderr).kind is kind


NOON = datetime(2026, 12, 26, 12, 0)


@pytest.mark.parametrize("said,minutes", [("12:05 PM", 6), ("in 10m", 10), ("4:12 AM", 45), ("in 45h2m39s", 45), (None, 45)])
def test_a_lab_is_asked_again_when_its_limit_lifts(said, minutes):
    provider_quota.mark_exhausted("codex", kind="rate_limited", retry_after=said, now=NOON)
    assert provider_quota.is_exhausted("codex", now=NOON + timedelta(minutes=minutes - 1))
    assert not provider_quota.is_exhausted("codex", now=NOON + timedelta(minutes=minutes))


def test_new_settings_are_worth_asking_again(patch_trinity_home):
    provider_quota.mark_exhausted("codex", kind="rate_limited", now=datetime.now().astimezone() - timedelta(minutes=1))
    assert provider_quota.is_exhausted("codex")
    (Path(patch_trinity_home) / "config.json").write_text("{}")
    assert not provider_quota.is_exhausted("codex")


# ---- supplied answers

@pytest.mark.parametrize("text,reason", [
    ("", "empty_answer"), ("Rate limit exceeded", "quota_banner"), (json.dumps(FAILED), "failed_run"),
    ("I pick B.", None), ('{"answer": 1, "is_error": true}', None),
    ("On failure Claude Code prints:\n" + json.dumps(FAILED) + "\nSo read is_error first.", None),
])
def test_what_a_caller_hands_in_is_judged_by_its_words(text, reason):
    bad = P.not_an_answer(text)
    assert (bad and bad[0]) == reason


# ---- the prompt goes in on stdin

SECRET = "the question, and a line of the lens"


@pytest.mark.parametrize("cls,cfg", [
    (P.CLIProvider, _cfg("claude", "cli", ("claude", "-p"), "claude-opus-5-5")), (P.CodexProvider, _cfg()),
    (P.MLXProvider, _cfg("mlx", "mlx", ("mlx_lm.generate",), "m")),
    (P.OllamaProvider, _cfg("ollama", "ollama", ("ollama",), "m")),
], ids=["claude", "codex", "mlx", "ollama"])
def test_no_process_list_shows_the_prompt(monkeypatch, tmp_path, cls, cfg):
    """Every user of a machine can read the arguments of a running program."""
    ran = {}

    def fake(command, **k):
        ran.update(argv=command, **k)
        return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")
    monkeypatch.setattr(P, "run_with_runtime_env", fake)
    monkeypatch.setattr(P, "which_on_runtime_path", lambda *_: "/bin/x")
    cls(cfg).run(SECRET, tmp_path)
    assert SECRET in ran["input"] and not any(SECRET in str(a) for a in ran["argv"])


# ---- who chairs

def _config(*names, local=()):
    from types import SimpleNamespace
    return SimpleNamespace(providers={
        **{n: _cfg(n, "cli" if n != "codex" else "codex", (n,), None) for n in names},
        **{n: _cfg(n, n, (n,), "m") for n in local}})


def test_a_lineup_of_local_models_is_chaired_by_one_of_them():
    """Asked for `--members mlx`, the whole question went to Claude to be summed up."""
    config = _config("claude", "codex", local=("mlx", "ollama"))
    assert P.chairman_fallback_order(config, "mlx", among=["mlx", "ollama"]) == ["mlx", "ollama"]
    assert P.chairman_fallback_order(config, "mlx", among=["mlx", "codex"])[0] == "codex"


def _chairs(answers, **k):
    asked = []

    def factory(cfg):
        class Chair:
            def run(self, prompt, cwd):
                asked.append(cfg.name)
                return answers[cfg.name]
        return Chair()
    got = P.run_with_chairman_fallback("q", _config(*answers), next(iter(answers)), Path("."), provider_factory=factory, **k)
    return got, asked


def test_a_chair_without_a_verdict_is_followed_by_the_next():
    unreadable = lambda text: None if "verdict" in text else "none found"
    (res, used, error), asked = _chairs({"claude": _res("well,"), "codex": _res("the verdict")}, unreadable=unreadable)
    assert (res.stdout, used, error, asked) == ("the verdict", "codex", None, ["claude", "codex"])


def test_when_no_chair_gives_one_the_first_answer_comes_back_with_the_reason():
    (res, used, error), asked = _chairs({"claude": _res("well,"), "codex": _res("hm")}, unreadable=lambda t: "none found")
    assert (res.stdout, used) == ("well,", "claude") and "none found" in error and len(asked) == 2


def test_a_chair_that_is_another_model_does_not_decide():
    config = _config("codex")
    config.providers["claude"] = _cfg("claude", "cli", ("claude", "-p"), "claude-opus-5-5")
    answers = {"claude": _res(echo="claude-haiku-4-5", provider="claude"), "codex": _res("B")}

    class Chair:
        def __init__(self, cfg): self.name = cfg.name
        def run(self, prompt, cwd): return answers[self.name]
    res, used, _ = P.run_with_chairman_fallback("q", config, "claude", Path("."), provider_factory=Chair)
    assert used == "codex"
