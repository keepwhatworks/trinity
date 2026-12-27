"""Old virtual councils are left out of the council count (council_6a9187cd799419e7).

`lens --deep`, removed 2026-10-15, spent one chairman call per cluster of past prompts and saved
each as a council: 1,048 of one install's 1,564. On disk they look like a live
run_council(responses=...), so live ones carry a stamp and an unstamped one is not counted.
"""
from __future__ import annotations

import asyncio
import json

import pytest


def test_the_predicate():
    from trinity_local.council_schema import RESPONSES_FROM_CALLER, is_hindsight_synthesis
    assert is_hindsight_synthesis({"mode": "synthesis_only"}) is True
    assert is_hindsight_synthesis({"mode": "synthesis_only", "responses_from": RESPONSES_FROM_CALLER}) is False
    assert is_hindsight_synthesis({"mode": "parallel"}) is False
    assert is_hindsight_synthesis(None) is False


@pytest.fixture
def live_and_legacy(monkeypatch, patch_trinity_home):
    """One live run_council(responses=...) through the real MCP path, and a copy of it with
    the stamp removed: what a legacy `lens --deep` virtual council looks like on disk."""
    __import__("importlib").import_module("trinity_local.council_runner")  # bind before patching
    import trinity_local.providers as P
    from trinity_local.mcp_server import handle_call_tool
    from trinity_local.providers import ProviderResult
    from trinity_local.state_paths import council_outcomes_dir

    class Chair:
        def run(self, prompt, cwd=None):
            return ProviderResult(provider="claude", stdout=(
                'Agreed claims\n- one\n\n```json\n{"winner": "codex", "confidence": "high", '
                '"task_type": "coding", "agreed_claims": [], "disagreed_claims": []}\n```\n'),
                stderr="", returncode=0)
    monkeypatch.setattr(P, "make_provider", lambda cfg: Chair())
    asyncio.run(handle_call_tool("run_council", {
        "task": "pick", "primary_provider": "claude",
        "responses": [{"provider": "codex", "content": "A long enough answer " * 20},
                      {"provider": "antigravity", "content": "Another long answer " * 20}]}))
    files = list(council_outcomes_dir().glob("council_*.json"))
    assert len(files) == 1, files
    live = json.loads(files[0].read_text(encoding="utf-8"))
    assert live["metadata"]["responses_from"] == "caller", "a live responses= council must be stamped"
    legacy = json.loads(json.dumps(live))
    legacy["council_run_id"] = "council_legacyvirtual0"
    legacy["metadata"].pop("responses_from")
    (council_outcomes_dir() / "council_legacyvirtual0.json").write_text(json.dumps(legacy), encoding="utf-8")
    return live["council_run_id"], "council_legacyvirtual0"


def test_the_council_count_keeps_the_live_council_and_drops_the_legacy_one(live_and_legacy):
    from trinity_local.council_runtime import council_count
    from trinity_local.state_paths import council_outcomes_dir
    assert len(list(council_outcomes_dir().glob("*.json"))) == 2
    assert council_count() == 1
