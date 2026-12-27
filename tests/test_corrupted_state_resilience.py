"""A state file that parses but has the wrong shape (a list where a dict belongs, a string score) must not crash the
readers. Realistic causes: an interrupted write, a clobber that writes [] instead of {}, disk corruption.
"""
from __future__ import annotations

import json

import pytest


def _valid_outcome_dict():
    return {
        "council_run_id": "council_xyz",
        "bundle_id": "bun_xyz",
        "task_cluster_id": "tc1",
        "primary_provider": "claude",
        "primary_model": "opus",
        "winner_provider": "claude",
        "synthesis_output": "Use Postgres.",
        "agreement_score": 0.8,
        "member_results": [
            {"provider": "claude", "model": "opus", "output_text": "Postgres"},
            {"provider": "codex", "model": "gpt", "output_text": "MySQL"},
        ],
        "routing_label": {
            "winner": "claude", "confidence": "high",
            "agreed_claims": ["use sql"],
            "disagreed_claims": [
                {"claim": "which sql", "providers_for": ["claude"],
                 "why_matters": "perf"}
            ],
            "provider_scores": {"claude": {"overall": 0.9}, "codex": {"overall": 0.7}},
        },
        "chain_steps": [{"step_index": 0, "model_provider": "claude", "output_text": "s"}],
        "metadata": {"round_number": 1, "chain_root_id": "council_xyz",
                     "failed_members": []},
    }


def _seed_outcome(home, outcome_obj):
    """Write the outcome into an isolated home."""
    (home / "council_outcomes").mkdir(parents=True, exist_ok=True)
    (home / "council_outcomes" / "council_xyz.json").write_text(
        outcome_obj if isinstance(outcome_obj, str) else json.dumps(outcome_obj),
        encoding="utf-8")


def _mutate(field_path, value):
    """Deep-copy the valid outcome and set one nested field to a wrong type."""
    import copy
    o = copy.deepcopy(_valid_outcome_dict())
    cur = o
    *parents, last = field_path
    for p in parents:
        cur = cur[p]
    cur[last] = value
    return o


# (label, field_path, wrong-type value, symptom the un-fixed code raised)
_COUNCIL_WRONGTYPE_CASES = [
    ("routing_label=str", ["routing_label"], "oops",
     "AttributeError: 'str' object has no attribute 'winner'"),
    ("routing_label=int", ["routing_label"], 3,
     "AttributeError: 'int' object has no attribute 'winner'"),
    ("routing_label=list", ["routing_label"], [1, 2],
     "AttributeError: 'list' object has no attribute 'winner'"),
    ("provider_scores=str", ["routing_label", "provider_scores"], "x",
     "AttributeError: 'str' object has no attribute 'items'"),
    ("provider_scores=list", ["routing_label", "provider_scores"], [1],
     "AttributeError: 'list' object has no attribute 'items'"),
    # INNER per-provider corruption: provider_scores IS a dict (passes the items()
    # guard) but ONE provider's `overall` is a wrong type. The unified review render
    # did `f"{overall:.1f}"` on it — a string overall raised "Unknown format code
    # 'f' for object of type 'str'", a NaN/bool painted "nan"/"1.0". The sibling
    # reader of provider_scores the earlier shape-sweep (which only coerced the
    # WHOLE provider_scores to {}) left raw. (#304 inner-value class.)
    ("overall=str", ["routing_label", "provider_scores", "codex", "overall"], "abc",
     "ValueError: Unknown format code 'f' for object of type 'str' (f-string overall:.1f)"),
    ("overall=nan", ["routing_label", "provider_scores", "codex", "overall"], float("nan"),
     "router/review paints literal 'nan' as a provider's Overall score"),
    ("provider_scores_sub=str", ["routing_label", "provider_scores", "codex"], "notadict",
     "AttributeError: 'str' object has no attribute 'get' (scores.get('overall'))"),
    ("agreed_claims=str", ["routing_label", "agreed_claims"], "notalist",
     "share card iterates agreed_claims chars / render mis-renders"),
    ("agreed_claims=int", ["routing_label", "agreed_claims"], 9,
     "TypeError: 'int' object is not iterable"),
    ("disagreed_claims=int", ["routing_label", "disagreed_claims"], 3,
     "TypeError: 'int' object is not subscriptable (share card disagreed_claims[0])"),
    ("disagreed_claims=str", ["routing_label", "disagreed_claims"], "x",
     "share card subscripts disagreed_claims[0]"),
    ("metadata=str", ["metadata"], "oops",
     "AttributeError: 'str' object has no attribute 'get'"),
    ("metadata=int", ["metadata"], 3,
     "AttributeError: 'int' object has no attribute 'get'"),
    ("metadata=list", ["metadata"], [1, 2],
     "AttributeError: 'list' object has no attribute 'get'"),
    ("round_number=str", ["metadata", "round_number"], "abc",
     "ValueError: invalid literal for int() with base 10: 'abc'"),
    ("synthesis_output=int", ["synthesis_output"], 5,
     "TypeError: expected string or bytes-like object, got 'int'"),
    ("synthesis_output=list", ["synthesis_output"], [1, 2],
     "TypeError: re.sub on a non-str synthesis_output"),
    ("member_results=str", ["member_results"], "oops",
     "TypeError: CouncilMemberResult(** 'o') — iterating a str member_results"),
    ("member_results=int", ["member_results"], 7,
     "TypeError: 'int' object is not iterable"),
    ("member_results=[nondict]", ["member_results"], ["x", 5],
     "TypeError: CouncilMemberResult(** 'x')"),
    ("chain_steps=[wrongkeys]", ["chain_steps"], [{"bogus": 1}],
     "TypeError: CouncilChainStep missing required step_index/model_provider"),
]


@pytest.mark.parametrize("label,field_path,value,symptom", _COUNCIL_WRONGTYPE_CASES)
def test_load_council_outcome_coerces_wrong_type(
    tmp_path, monkeypatch, label, field_path, value, symptom
):
    """A corrupt council_outcomes/*.json with a NESTED wrong-type field must not
    crash the council-review pipeline. `load_council_outcome` coerces wrong-type
    nested fields (routing_label / metadata / provider_scores / claims /
    member_results / chain_steps) to safe shapes at the load boundary — the real
    invariant. The page a completed council writes must also survive the coerced outcome.
    Symptom on the un-fixed code: {symptom}."""
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    _seed_outcome(tmp_path, _mutate(field_path, value))

    from trinity_local.council_runtime import load_council_outcome
    from trinity_local.council_page import render_council_page
    outcome = load_council_outcome("council_xyz")  # must not raise on wrong-type nesting
    # render, not write: write_council_page swallows the error this test looks for
    assert "</html>" in render_council_page("Best DB?", outcome), symptom

