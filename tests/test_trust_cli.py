"""`trust` answers the same thing on the command line and over MCP."""
from __future__ import annotations

import asyncio
import json

import pytest

from trinity_local import mcp_server
from trinity_local.main import build_parser


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    d = tmp_path / "council_outcomes"
    d.mkdir()
    (d / "council_1.json").write_text(json.dumps({
        "council_run_id": "council_1", "created_at": "2026-05-01T12:00:00+00:00",
        "routing_label": {"winner": "claude", "disagreed_claims": [{
            "claim": "the queue should retry forever", "why_matters": "a lost job is silent",
            "providers_for": ["claude"], "providers_against": ["gemini"]}]}}))
    return tmp_path


def _cli(capsys, *argv):
    args = build_parser().parse_args(["trust", *argv])
    assert args.handler(args) == 0
    return capsys.readouterr().out


def _mcp(**arguments):
    (block,) = asyncio.run(mcp_server.handle_call_tool("trust", arguments))
    return json.loads(block["text"] if isinstance(block, dict) else block.text)


def test_a_topic_finds_the_claim_on_both_surfaces(home, capsys):
    found = json.loads(_cli(capsys, "retry queue", "--json"))["disagreements"]
    assert found == _mcp(query="retry queue")["disagreements"]
    assert found[0]["providers_against"] == ["google"] and found[0]["matched"] == ["queue", "retry"]


def test_the_text_names_the_sides_the_pick_and_the_council(home, capsys):
    out = _cli(capsys, "retry")
    assert "for: anthropic   against: google   strongest answer of that council: anthropic" in out and "council_1" in out
    assert "No past disagreement" in _cli(capsys, "zebra")


def test_without_a_topic_only_the_count_is_shown(home, capsys):
    assert "split on 1 claim in" in _cli(capsys)
    assert json.loads(_cli(capsys, "--json")) == _mcp() == {"cross_provider_disagreements": 1}
