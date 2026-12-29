"""Each phrase the program sorts texts by is there because of a text somebody saw, and that text is a row here.

A phrase without its text can be taken out, or reworded until it matches nothing, and every test stays green. Here each
phrase is taken out in turn, and one of the texts must then be sorted wrongly. So a new phrase needs the text it was
added for, and a phrase that another one already covers has to go."""
from __future__ import annotations

import ast
import inspect
import textwrap
from collections.abc import Iterator

import pytest

from tests.test_ingest_scaffolding_filter import REAL_USER, SCAFFOLDING
from trinity_local import dispatch_errors, ingest
from trinity_local.session_schema import SessionMessage

# What a program printed when it gave no answer, and what that is.
FAILURES = {
    "rate_limited": (
        "Error: rate limit reached for this organization",
        "rate-limited, slow down",
        "RateLimitError: slow down",
        "HTTP 503: too many requests",
        "API Error: 429 {\"type\":\"error\"}",
        "status=429, body=busy",
        "you have exceeded your request limit for today",
        "the server asked us to throttle",
        "You've hit your usage limit. Upgrade to Pro (https://openai.com/chatgpt/pricing) or try again at 4:12 AM.",
        "To continue, purchase more credits.",
        "quota exceeded for this project",
        "Daily usage limit reached for your plan",
        "You've hit your weekly limit \u00b7 resets 2:10pm",
        "You've hit your session limit \u00b7 resets 2:10pm (America/New_York)",
        "error: Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 45h2m39s.",
    ),
    "billing_exceeded": (
        "there is a problem with your billing details",
        "Out of credits",
        "You're out of usage credits. Switch to another model, or manage usage credits at claude.ai/settings.",
        "Your credit balance is too low to access this feature.",
        "code: insufficient_quota",
        "payment required",
        "HTTP 402 from the gateway",
        "status=402, body=pay",
        "your subscription expired on Friday",
    ),
    "auth_failed": (
        "HTTP 401 from the gateway", "status=401, body=no", "request was unauthorized", "invalid api key provided", "code: invalid_api_key",
        "invalid token", "authentication failed", "auth failed", "you are not authenticated",
        "error: not logged in and no controlling terminal", "please log in with `codex login`", "your session expired",
    ),
    "model_not_found": (
        "model not found: gpt-9", "code: model_not_found", "unknown model gpt-9", "the model does not exist", "no such model",
        "this model has been deprecated", "The 'gpt-6-astra' model is not supported when using Codex with a ChatGPT account.",
        "gpt-9 is not supported when using this plan",
        "that model is not supported",
    ),
    "timeout": ("the call timed out after 300s", "network timeout", "context deadline exceeded", "request canceled by the server"),
    "unknown": ("Error: connection reset by peer", "", "see line 4290 of the log", "panicked at src/main.rs:402"),
}
TABLES = [n for n in vars(dispatch_errors) if n.startswith("_PATTERNS_")]


def _kinds() -> list[str]:
    return [dispatch_errors.classify_dispatch_failure(provider="x", stderr=t).kind.value for texts in FAILURES.values() for t in texts]


def test_each_failure_is_what_it_is():
    want = [kind for kind, texts in FAILURES.items() for _ in texts]
    texts = [t for ts in FAILURES.values() for t in ts]
    assert not [(t, got, right) for t, got, right in zip(texts, _kinds(), want, strict=True) if got != right]


@pytest.mark.parametrize("table", TABLES)
def test_each_phrase_of_a_failure_has_its_text(table, monkeypatch):
    before, phrases, idle = _kinds(), getattr(dispatch_errors, table), []
    for phrase in phrases:
        monkeypatch.setattr(dispatch_errors, table, tuple(p for p in phrases if p != phrase))
        if _kinds() == before:
            idle.append(phrase)
    assert not idle, f"{table}: no text here needs {idle}"


def _without_each_phrase(function: object) -> Iterator[tuple[str, object]]:
    """The function, once without each phrase in its lists of phrases."""
    source = textwrap.dedent(inspect.getsource(function))       # type: ignore[arg-type]
    n = sum(isinstance(x, ast.Constant) and isinstance(x.value, str) for t in ast.walk(ast.parse(source)) if isinstance(t, (ast.Tuple, ast.Set)) for x in t.elts)
    for i in range(n):
        tree = ast.parse(source)
        held = [(t, j) for t in ast.walk(tree) if isinstance(t, (ast.Tuple, ast.Set)) for j, x in enumerate(t.elts)
                if isinstance(x, ast.Constant) and isinstance(x.value, str)]
        where, j = held[i]
        phrase = where.elts[j].value         # type: ignore[attr-defined]
        where.elts[j].value = "\0"           # type: ignore[attr-defined]
        space = dict(vars(ingest))
        exec(compile(tree, "<without a phrase>", "exec"), space)
        yield phrase, space[function.__name__]      # type: ignore[attr-defined]


def test_each_phrase_of_a_program_in_the_users_seat_has_its_text():
    texts = [SessionMessage(role="user", text=t) for t in [*SCAFFOLDING, *REAL_USER]]
    before = [ingest._is_user_facing_prompt(m, apply_dispatch_ledger=False) for m in texts]
    idle, n = [], 0
    for phrase, without in _without_each_phrase(ingest._is_user_facing_prompt):
        n += 1
        if [without(m, apply_dispatch_ledger=False) for m in texts] == before:       # type: ignore[operator]
            idle.append(phrase)
    assert n > 50
    assert not idle, f"no text in tests/test_ingest_scaffolding_filter.py needs {idle}"
