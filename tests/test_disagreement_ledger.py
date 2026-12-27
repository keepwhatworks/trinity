"""Past disagreements between the labs: what is loaded, and how a topic finds them.

Synthetic text only, never the user's corpus."""
from __future__ import annotations

import json

import pytest

from trinity_local.disagreement_ledger import find_disagreements, lab_of, load_disagreements


def _council(home, cid, claims, winner="claude", mode=None, at="2026-05-01T12:00:00+00:00", **meta):
    d = home / "council_outcomes"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{cid}.json").write_text(json.dumps({
        "council_run_id": cid, "created_at": at, "metadata": {"mode": mode, **meta} if mode else {},
        "routing_label": {"winner": winner, "disagreed_claims": claims}}))


def _claim(text, why="", f=("claude",), a=("gemini",)):
    return {"claim": text, "why_matters": why, "providers_for": list(f), "providers_against": list(a)}


def test_every_recorded_name_of_a_lab_is_one_lab():
    assert {lab_of(s) for s in ("claude", "Claude_AI", "anthropic", "cowork")} == {"anthropic"}
    assert {lab_of(s) for s in ("codex", "chatgpt", "openai", "gpt")} == {"openai"}
    assert {lab_of(s) for s in ("antigravity", "gemini", "google")} == {"google"}
    assert lab_of("local-seat") == "local-seat" and lab_of("") == ""


def test_load_keeps_only_real_splits_between_labs(tmp_path):
    _council(tmp_path, "council_a", [_claim("event-driven invalidation guarantees freshness",
                                            a=("gemini", "codex"))])
    _council(tmp_path, "council_synth", [_claim("x")], mode="synthesis_only")
    _council(tmp_path, "council_same_lab", [_claim("y", f=("claude",), a=("claude_ai",))])
    _council(tmp_path, "council_nobody_against", [_claim("z", f=("claude", "codex"), a=())])
    (d,) = load_disagreements(home=str(tmp_path))
    assert d.council_id == "council_a" and d.providers_for == ["anthropic"]
    assert set(d.providers_against) == {"google", "openai"} and d.chairman_winner == "anthropic"


def test_a_council_on_answers_the_user_brought_is_a_real_one(tmp_path):
    _council(tmp_path, "council_brought", [_claim("queues should retry")], mode="synthesis_only", responses_from="caller")
    assert [d.council_id for d in load_disagreements(home=str(tmp_path))] == ["council_brought"]


@pytest.mark.parametrize("topic, claim", [("AI", "use AI for the first draft"), ("UI", "the UI comes first"),
                                          ("кэш", "кэш нужно сбрасывать по событию"), ("設計", "設計 を先に")])
def test_a_short_or_foreign_word_is_found(tmp_path, topic, claim):
    _council(tmp_path, "council_a", [_claim(claim)])
    assert [d["council_id"] for d in find_disagreements(topic, home=str(tmp_path))] == ["council_a"]
    assert find_disagreements("is it the", home=str(tmp_path)) == [], "words every claim has are not a match"


@pytest.mark.parametrize("junk", [
    "[]", "5", "{", '{"routing_label": "claude"}', '{"metadata": 3, "routing_label": {"disagreed_claims": 7}}',
    '{"routing_label": {"disagreed_claims": [3, {"claim": ""}]}}',
    '{"routing_label": {"disagreed_claims": [{"claim": "x", "providers_for": "claude", "providers_against": "codex"}]}}'])
def test_a_damaged_record_is_skipped(tmp_path, junk):
    _council(tmp_path, "council_ok", [_claim("queues should retry")])
    (tmp_path / "council_outcomes" / "council_bad.json").write_text(junk)
    assert [d.council_id for d in load_disagreements(home=str(tmp_path))] == ["council_ok"]


def test_a_rare_word_outranks_a_common_one(tmp_path):
    for i in range(6):
        _council(tmp_path, f"council_c{i}", [_claim(f"the cache design number {i} is right")])
    _council(tmp_path, "council_hit", [_claim("invalidation must be driven by events")])
    out = find_disagreements("cache invalidation", home=str(tmp_path))
    assert out[0]["council_id"] == "council_hit" and out[0]["matched"] == ["invalidation"]
    assert 0 < out[1]["relevance"] < out[0]["relevance"] < 1, "each covers part of the question"


def test_the_words_that_explain_a_claim_count_and_newer_wins_a_tie(tmp_path):
    """The newest is neither the first nor the last id, so sorting by id cannot pass."""
    for cid, month in (("council_a", "03"), ("council_b", "06"), ("council_c", "01")):
        _council(tmp_path, cid, [_claim("x", "routing by basin")], at=f"2026-{month}-01T00:00:00+00:00")
    out = find_disagreements("basin routing", home=str(tmp_path))
    assert [d["council_id"] for d in out] == ["council_b", "council_a", "council_c"]
    assert out[0]["relevance"] == 1.0 and len(find_disagreements("basin", home=str(tmp_path), top_k=1)) == 1


@pytest.mark.parametrize("query", ["the and what", "zebra", "?!"])
def test_a_query_that_shares_no_word_finds_nothing(tmp_path, query):
    _council(tmp_path, "council_a", [_claim("the queue and what it retries")])
    assert find_disagreements(query, home=str(tmp_path)) == []


def test_an_empty_home_finds_nothing(tmp_path):
    assert load_disagreements(home=str(tmp_path)) == [] == find_disagreements("anything", home=str(tmp_path))
