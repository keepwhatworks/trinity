"""verify's own reader models, and one retry on a cheaper model after a usage limit.

Budget, measured 2026-11-03..17: verify ran 35-189 times a day with two readers against 1-6
councils, so the top Gemini ran out of quota twice in a week and every verify lost its second reader
for days. `verify_model`/`verify_effort` let a lab read verify on a sustainable model while councils
keep the top one; `fallback_model` retries a walled read once. All three default to None: unset,
verify behaves exactly as before.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from trinity_local import verify as V
from trinity_local.config import ProviderConfig

WALL = ("error: Individual quota reached. Please upgrade your subscription to increase your limits. "
        "Resets in 45h2m39s.\n")


def _pc(name="codex", model="gpt-6.2-astra", effort="xhigh", **extra):
    return ProviderConfig(name=name, type="cli", enabled=True, label=name, command=[name], args=[],
                          task_types=set(), model=model, effort=effort, **extra)


def _vote(ids=("j",), verdict="PASS"):
    return json.dumps({"votes": {i: verdict for i in ids}, "where": {}, "why": ""})


@pytest.fixture
def captured(monkeypatch):
    """Stub the provider classes _dispatch builds, so no CLI runs; record the config each one got."""
    import trinity_local.providers as P
    seen = []

    class Fake:
        clean_completion = False

        def __init__(self, pconf):
            self.pconf = pconf

        def run(self, prompt, cwd):
            seen.append(self.pconf)
            return SimpleNamespace(stdout=_vote(), stderr="", returncode=0, usage={})
    monkeypatch.setattr(P, "CLIProvider", Fake)
    monkeypatch.setattr(P, "CodexProvider", Fake)
    return seen


def test_verify_model_and_effort_replace_the_members_for_the_read(captured, tmp_path):
    """MUTATION: drop the verify_model application and the read runs the council's model."""
    cfg = SimpleNamespace(providers={"codex": _pc(verify_model="gpt-5.6-sol", verify_effort="high")})
    V._dispatch("codex", "prompt", tmp_path, cfg)
    assert (captured[0].model, captured[0].effort) == ("gpt-5.6-sol", "high")


def test_unset_verify_fields_leave_the_member_as_is(captured, tmp_path):
    cfg = SimpleNamespace(providers={"codex": _pc()})
    V._dispatch("codex", "prompt", tmp_path, cfg)
    assert (captured[0].model, captured[0].effort) == ("gpt-6.2-astra", "xhigh")


def _panel(monkeypatch, tmp_path, first_stderr, fallback=None, verify_model=None):
    calls = []

    def fake(name, prompt, cwd, config, effort, model_override=None):
        model = model_override or verify_model or "gemini-4-neon-xhigh"
        calls.append(model)
        if model_override is None:
            return (SimpleNamespace(stdout="", stderr=first_stderr, returncode=3, usage={}),
                    SimpleNamespace(model=model, effort="xhigh"))
        return (SimpleNamespace(stdout=_vote(), stderr="", returncode=0, usage={}),
                SimpleNamespace(model=model, effort="medium"))
    monkeypatch.setattr(V, "_dispatch", fake)
    crit = [V.Criterion.from_dict({"id": "j", "kind": "judgment", "statement": "s", "blocking": True})]
    cfg = SimpleNamespace(providers={"antigravity": _pc("antigravity", "gemini-4-neon-xhigh", "xhigh",
                                                        fallback_model=fallback)})
    panel, (read,) = V.read_panel(crit, "diff", "ctx", tmp_path, providers=("antigravity",), config=cfg)
    return panel, read, calls


def test_a_walled_read_retries_once_on_the_fallback(monkeypatch, tmp_path):
    """MUTATION: drop the retry and the read is lost; drop fallback_from and the stamp lies about
    which model answered."""
    panel, read, calls = _panel(monkeypatch, tmp_path, WALL, fallback="gemini-3.8-flash-medium")
    assert calls == ["gemini-4-neon-xhigh", "gemini-3.8-flash-medium"]
    assert read.error is None and read.votes == {"j": True}
    assert read.model == "gemini-3.8-flash-medium" and read.fallback_from == "gemini-4-neon-xhigh"
    assert panel.votes == {"antigravity": True}


def test_without_a_fallback_the_walled_read_is_lost_as_before(monkeypatch, tmp_path):
    panel, read, calls = _panel(monkeypatch, tmp_path, WALL)
    assert calls == ["gemini-4-neon-xhigh"]
    assert "usage limit reached" in read.error and read.fallback_from is None
    assert panel.votes == {}


def test_only_a_usage_limit_triggers_the_retry(monkeypatch, tmp_path):
    """A sign-in failure or a crash is not something a cheaper model fixes. MUTATION: retry on any
    empty answer and this reds."""
    _, read, calls = _panel(monkeypatch, tmp_path, "error: not logged in and no controlling terminal",
                            fallback="gemini-3.8-flash-medium")
    assert calls == ["gemini-4-neon-xhigh"] and read.error and read.fallback_from is None


def test_a_fallback_that_becomes_the_walled_model_is_not_retried(monkeypatch, tmp_path):
    """Codex's verify read, 2026-11-23: verify reads a Flash SKU at its own level, and a fallback of
    gemini-3.8-flash-high draws on the quota gemini-3.8-flash-medium just spent. MUTATION: compare the names
    with their levels and this retries the walled model."""
    calls = []

    def fake(name, prompt, cwd, config, effort, model_override=None):
        pconf = V._reader_conf(name, config, effort, model_override)     # the real transforms
        calls.append(pconf.model)
        return (SimpleNamespace(stdout="", stderr=WALL, returncode=3, usage={}), pconf)
    monkeypatch.setattr(V, "_dispatch", fake)
    monkeypatch.delenv(V.GEMINI_LEVEL_ENV, raising=False)
    crit = [V.Criterion.from_dict({"id": "j", "kind": "judgment", "statement": "s", "blocking": True})]
    cfg = SimpleNamespace(providers={"antigravity": _pc("antigravity", "gemini-3.8-flash-high", None,
                                                        fallback_model="gemini-3.8-flash-high")})
    _, (read,) = V.read_panel(crit, "diff", "ctx", tmp_path, providers=("antigravity",), config=cfg)
    assert len(calls) == 1 and read.fallback_from is None and "usage limit reached" in read.error


def test_the_card_says_which_model_answered(monkeypatch, tmp_path):
    from trinity_local.commands.verify import render_card
    reads = [V.Read(provider="antigravity", lab="google", model="gemini-3.8-flash-medium",
                    votes={"j": True}, passed=True, seconds=1.0, fallback_from="gemini-4-neon-xhigh")]
    panel = V.Panel(ran=True, votes={"antigravity": True})
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(V, "read_panel", lambda *a, **k: (panel, reads))
    out = V.verify([{"id": "j", "kind": "judgment", "statement": "s"}], "diff", "ctx", tmp_path)
    assert ("antigravity read on gemini-3.8-flash-medium after a usage limit on gemini-4-neon-xhigh"
            in render_card(out))


def test_config_sets_loads_and_clears_the_new_keys(tmp_path):
    """MUTATION: leave a key out of the settable list, or out of the loader, and this reds."""
    from trinity_local.commands.config_cmd import _apply
    from trinity_local.config import load_config
    raw = {"providers": {"codex": {"type": "cli", "command": ["codex", "exec"], "args": [],
                                   "model": "gpt-6.2-astra", "effort": "xhigh"}}}
    for a in ("providers.codex.verify_model=gpt-5.6-sol", "providers.codex.verify_effort=high",
              "providers.codex.fallback_model=gpt-5.6-sol"):
        _apply(raw, a)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(raw))
    pc = load_config(str(path)).providers["codex"]
    assert (pc.verify_model, pc.verify_effort, pc.fallback_model) == ("gpt-5.6-sol", "high", "gpt-5.6-sol")
    _apply(raw, "providers.codex.verify_model=")
    path.write_text(json.dumps(raw))
    assert load_config(str(path)).providers["codex"].verify_model is None


def test_a_configured_fallback_runs_as_configured(monkeypatch):
    """The default level swap is for the member's own model; `fallback_model` names one exactly."""
    monkeypatch.delenv(V.GEMINI_LEVEL_ENV, raising=False)
    cfg = SimpleNamespace(providers={"antigravity": _pc("antigravity", "gemini-4-neon-xhigh", "xhigh",
                                                        fallback_model="gemini-3.8-flash-high")})
    got = V._reader_conf("antigravity", cfg, None, "gemini-3.8-flash-high")
    assert (got.model, got.effort) == ("gemini-3.8-flash-high", "high")


def test_a_gemini_level_that_cannot_be_applied_is_not_recorded():
    """agy takes its level from the SKU: a `verify_effort` on a model without one changed only the record."""
    cfg = SimpleNamespace(providers={"antigravity": _pc("antigravity", "gemini-9-plain", None, verify_effort="high")})
    got = V._reader_conf("antigravity", cfg)
    assert (got.model, got.effort) == ("gemini-9-plain", None)
