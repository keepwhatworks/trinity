"""The chair is Claude, then Codex; a quota banner is never a synthesis.

Coherence review 2026-10-15 (council_34633698184fa40b put this batch third):

- Installed builds chaired coding councils with Gemini. The pick blended global
  benchmarks read from `data/reference_evals.json`, which ships only in a source
  checkout; the wheel fell back to a table ranking Gemini first, and the repo's
  own test asserted Codex because it ran from a checkout.
- The fallback chain followed config insertion order, so Gemini came second, and
  a provider that had just hit its usage wall as a member was tried first.
- `claude -p` reports a credit wall as `is_error` with exit 0; the flag was
  discarded, and the synthesis-only path saved such banners as completed councils.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
import pytest

from trinity_local import provider_quota
from trinity_local.providers import (
    CLIProvider, ProviderResult, chair_order, chairman_fallback_order, no_answer,
)

TRIO = ["antigravity", "codex", "claude"]
BANNER = "You've hit your usage limit. Your limit resets at 4:12 AM."


@pytest.fixture(autouse=True)
def _clean():
    provider_quota.clear()
    yield
    provider_quota.clear()


class TestThePick:
    def test_claude_then_codex_and_gemini_only_when_alone(self):
        assert chair_order(TRIO)[:2] == ["claude", "codex"]
        assert chair_order(["antigravity", "codex"])[0] == "codex"
        assert chair_order(["antigravity"]) == ["antigravity"] and chair_order([]) == []

    def test_the_council_command_picks_the_same_chair(self, monkeypatch, patch_trinity_home):
        """No --primary-provider: the members named, in the fixed order."""
        from trinity_local.commands import council
        from trinity_local.main import build_parser
        picked = []

        class Stop(Exception):
            pass

        def run(**kw):
            picked.append(kw["primary_provider"])
            raise Stop
        monkeypatch.setattr(council, "run_council", run)
        args = build_parser().parse_args(["council", "--task", "fix it", "--members", "antigravity", "codex"])
        assert args.handler(args) == 1 and picked == ["codex"]


def _config(order):
    from trinity_local.config import load_config
    cfg = load_config()
    providers = {n: cfg.providers[n] for n in order}
    providers.update({n: p for n, p in cfg.providers.items() if n not in providers})
    cfg.providers.clear()
    cfg.providers.update(providers)
    return cfg


class TestTheFallbackChain:
    def test_config_order_no_longer_puts_gemini_second(self, patch_trinity_home):
        order = chairman_fallback_order(_config(["claude", "antigravity", "codex"]), "claude")
        assert order[:2] == ["claude", "codex"], order

    def test_a_walled_provider_is_tried_last_even_as_primary(self, patch_trinity_home):
        provider_quota.mark_exhausted("claude", kind="usage_limit")
        order = chairman_fallback_order(_config(["claude", "codex", "antigravity"]), "claude")
        assert order == ["codex", "antigravity", "claude"], order


class TestBannersAreNotSyntheses:
    def test_an_exit_zero_banner_is_unusable(self):
        assert no_answer(ProviderResult(provider="claude", stdout=BANNER,
                                                    stderr="", returncode=0))

    def test_a_real_answer_is_usable(self):
        assert None is no_answer(ProviderResult(provider="claude", stdout="Pick B: it is reversible.",
                                                stderr="", returncode=0))

    def _claude_run(self, monkeypatch, envelope):
        from trinity_local import providers as P
        monkeypatch.setattr(P, "run_with_runtime_env", lambda *a, **k: subprocess.CompletedProcess(
            a, 0, stdout=json.dumps(envelope), stderr=""))
        monkeypatch.setattr(CLIProvider, "_ensure_binary", lambda self: None)
        from trinity_local.config import ProviderConfig
        cfg = ProviderConfig(name="claude", type="cli", enabled=True, label="Claude",
                             command=["claude", "-p"], args=[], task_types=set())
        return CLIProvider(cfg)._run_command(["claude", "-p", "x"], Path("."))

    def test_claude_is_error_is_a_failed_run(self, monkeypatch):
        res = self._claude_run(monkeypatch, {"type": "result", "is_error": True,
                                             "result": "Credit balance is too low"})
        assert res.returncode != 0 and res.stdout == ""
        assert "Credit balance is too low" in res.stderr

    def test_an_empty_result_is_not_the_raw_envelope(self, monkeypatch):
        res = self._claude_run(monkeypatch, {"type": "result", "is_error": False, "result": ""})
        assert res.stdout == "", "the raw JSON envelope must never stand in for an answer"


CHAIR_OK = ('{"winner": "codex", "runner_up": "claude", "confidence": "high", '
            '"agreed_claims": [], "disagreed_claims": []}')


def _synthesize(monkeypatch, behaviors):
    """run_council(responses=...) through the real MCP handler; each chair's
    reply comes from `behaviors`, keyed by provider."""
    import asyncio

    # council_runner binds `make_provider` at import; importing it inside the patch window
    # (the synthesis path imports it for telemetry) froze the fake into it for every later
    # test in the process (found when verify ran this file beside the read-only tests).
    __import__("importlib").import_module("trinity_local.council_runner")  # bind before patching
    import trinity_local.providers as providers_mod
    from trinity_local.mcp_server import handle_call_tool
    called = []

    class Fake:
        def __init__(self, name):
            self.name = name

        def run(self, prompt, cwd=None):
            called.append(self.name)
            out, rc = behaviors[self.name]
            return ProviderResult(provider=self.name, stdout=out, stderr="", returncode=rc)
    monkeypatch.setattr(providers_mod, "make_provider", lambda cfg: Fake(cfg.name))
    res = asyncio.run(handle_call_tool("run_council", {
        "task": "pick one", "primary_provider": "claude",
        "responses": [{"provider": "codex", "content": "A"}, {"provider": "gemini", "content": "B"}]}))
    first = res[0]
    return json.loads(first["text"] if isinstance(first, dict) else first.text), called


class TestSynthesisOnlyFallsBack:
    def test_a_banner_chair_falls_back_to_the_next(self, patch_trinity_home, monkeypatch):
        out, called = _synthesize(monkeypatch, {"claude": (BANNER, 0), "codex": (CHAIR_OK, 0),
                                                "antigravity": (CHAIR_OK, 0)})
        assert out.get("ok") is True, out
        assert called[:2] == ["claude", "codex"]
        assert out["outcome"]["primary_provider"] == "codex"

    def test_no_usable_chair_saves_nothing(self, patch_trinity_home, monkeypatch):
        from trinity_local.state_paths import council_outcomes_dir
        before = set(council_outcomes_dir().glob("*.json")) if council_outcomes_dir().exists() else set()
        out, _ = _synthesize(monkeypatch, {"claude": (BANNER, 0), "codex": ("", 1),
                                           "antigravity": ("", -1)})
        assert out.get("ok") is False and "No chairman" in out.get("error", "")
        after = set(council_outcomes_dir().glob("*.json")) if council_outcomes_dir().exists() else set()
        assert after == before, "a failed synthesis must not be saved as a council"
