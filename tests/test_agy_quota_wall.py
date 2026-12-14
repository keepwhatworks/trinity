"""agy's quota wall is named, not shown as an empty answer.

From 2026-11-10 00:11 UTC every verify ran with one reader: agy's Gemini 4 Argon High quota
was spent, agy exited 3 with an empty stdout, and the reason sat on stderr. The read said
"empty stdout (rc=3)", and an agent reading the result reported that agy "is responding with
null". The stderr below is the captured text (2026-11-11), with the error id replaced.
"""
from __future__ import annotations

from types import SimpleNamespace

from trinity_local import verify as V
from trinity_local.dispatch_errors import DispatchErrorKind, classify_dispatch_failure
from trinity_local.providers import describe_provider_failure

AGY_QUOTA = (
    "error: Individual quota reached. Please upgrade your subscription to increase your limits. "
    "Resets in 45h2m39s.\n"
)
AGY_ERROR_JSON = (
    'AGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): Individual quota reached. Please '
    'upgrade your subscription to increase your limits. Resets in 45h2m39s.","status":'
    '"RESOURCE_EXHAUSTED","error_code":429,"code_kind":"http","retryable":true,"error_id":"x"}\n'
)


def test_the_reason_names_the_wall_and_when_it_lifts():
    """MUTATION: drop the `resets in` pattern and the reset time disappears."""
    msg = describe_provider_failure("", AGY_QUOTA + AGY_ERROR_JSON, 3)
    assert msg == "usage limit reached — resets in 45h2m39s"


def test_the_wall_classifies_without_the_json_line():
    """agy's first line alone is a usage wall. Before 2026-11-11 only the `"error_code":429,` inside
    the JSON line matched. MUTATION: remove "quota reached" from the patterns and this reds."""
    failure = classify_dispatch_failure(provider="antigravity", returncode=3, stderr=AGY_QUOTA)
    assert failure.kind is DispatchErrorKind.RATE_LIMITED
    assert failure.retry_with_other_provider is True


def test_a_walled_reader_says_why_it_did_not_vote(monkeypatch, tmp_path):
    """MUTATION: stop describing the stderr in verify's read and the error is a bare
    "empty stdout (rc=3)" again."""
    def fake(name, prompt, cwd, config, effort):
        return (SimpleNamespace(stdout="", stderr=AGY_QUOTA + AGY_ERROR_JSON, returncode=3, usage={}),
                SimpleNamespace(model="gemini-4-argon-high", effort=None))
    monkeypatch.setattr(V, "_dispatch", fake)
    crit = [V.Criterion.from_dict({"id": "j", "kind": "judgment", "statement": "s", "blocking": True})]
    cfg = SimpleNamespace(providers={"antigravity": SimpleNamespace(enabled=True)})
    panel, (read,) = V.read_panel(crit, "diff", "ctx", tmp_path, providers=("antigravity",), config=cfg)
    assert read.error == "empty stdout (rc=3): usage limit reached — resets in 45h2m39s"
    assert read.votes == {} and panel.votes == {}     # still a lost read, never a vote


def test_an_empty_answer_with_no_stderr_keeps_the_old_message(monkeypatch, tmp_path):
    def fake(name, prompt, cwd, config, effort):
        return (SimpleNamespace(stdout="", stderr="", returncode=0, usage={}),
                SimpleNamespace(model="m", effort=None))
    monkeypatch.setattr(V, "_dispatch", fake)
    crit = [V.Criterion.from_dict({"id": "j", "kind": "judgment", "statement": "s", "blocking": True})]
    cfg = SimpleNamespace(providers={"codex": SimpleNamespace(enabled=True)})
    _, (read,) = V.read_panel(crit, "diff", "ctx", tmp_path, providers=("codex",), config=cfg)
    assert read.error == "empty stdout (rc=0)"
