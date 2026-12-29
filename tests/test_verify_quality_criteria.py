"""verify's advisory quality angles (founder 2026-10-09: one review pass). The panel also answers
reuse / root-cause / dead-code questions, but only when it runs anyway, never as a blocking vote,
and never as an 'unverified' acceptance criterion."""
from __future__ import annotations

import json

import pytest

from trinity_local import verify as V

J = {"id": "j", "kind": "judgment", "statement": "the change addresses the context", "blocking": True}
T = {"id": "t", "kind": "test", "statement": "tests pass", "command": "true", "blocking": True}


def test_added_only_when_a_panel_would_run():
    assert [d["id"] for d in V.with_quality([T, J], quality=True)] == ["t", "j", "q_reuse", "q_root", "q_dead"]
    assert V.with_quality([T], quality=True) == [T], "a test-only block must not start a panel (extra dispatch)"
    assert V.with_quality([T, J], quality=False) == [T, J]


def test_off_by_default_and_on_by_env(monkeypatch):
    """council_0d0d398d463f5f7b: the advisory angles default OFF until they earn an exclusive catch."""
    monkeypatch.delenv(V.QUALITY_FLAG, raising=False)
    assert V.with_quality([T, J]) == [T, J], "advisory criteria must be opt-in"
    monkeypatch.setenv(V.QUALITY_FLAG, "1")
    assert [d["id"] for d in V.with_quality([J])] == ["j", "q_reuse", "q_root", "q_dead"]


def test_env_switch_and_caller_ids_win(monkeypatch):
    monkeypatch.setenv(V.QUALITY_FLAG, "0")
    assert V.with_quality([J]) == [J]
    monkeypatch.setenv(V.QUALITY_FLAG, "1")
    own = {"id": "q_root", "kind": "judgment", "statement": "mine", "blocking": True}
    block = V.with_quality([J, own])
    assert [d["id"] for d in block] == ["j", "q_root", "q_reuse", "q_dead"]
    mine = V.Criterion.from_dict(block[1])
    assert mine.blocking and not mine.advisory, "a caller's own q_root stays an acceptance criterion"
    assert V.with_quality([J], run_panel=False) == [J], "--no-panel adds nothing"


@pytest.fixture
def panel(monkeypatch, tmp_path):
    """Two readers that pass the acceptance criterion and fail every quality angle."""
    def fake(name, prompt, cwd, config, effort):
        votes = {"j": "PASS", "q_reuse": "FAIL", "q_root": "FAIL", "q_dead": "FAIL"}
        out = json.dumps({"votes": votes, "why": "duplicated helper"})
        return type("R", (), {"stdout": out, "stderr": "", "returncode": 0, "usage": {}})(), \
            type("P", (), {"model": "m", "effort": None})()
    monkeypatch.setattr(V, "_dispatch", fake)
    cfg = type("C", (), {"providers": {n: type("P", (), {"enabled": True})() for n in V.DEFAULT_PANEL}})()
    return tmp_path, cfg


def test_a_quality_fail_never_changes_the_vote_or_the_unverified_list(panel):
    """MUTATION: make QUALITY_CRITERIA blocking and the readers' `passed` turns False."""
    cwd, cfg = panel
    out = V.verify([J], "diff", "ctx", cwd, run_tests=False, config=cfg, exclude_lab="anthropic", quality=True)
    reads = out["panel"]["reads"]
    assert reads and all(r["passed"] for r in reads)
    assert all(r["votes"]["q_reuse"] is False for r in reads)
    assert out["unverified"] == ["j"]


def test_the_card_marks_quality_concerns_advisory(panel):
    from trinity_local.commands.verify import render_card
    cwd, cfg = panel
    card = render_card(V.verify([J], "diff", "ctx", cwd, run_tests=False, config=cfg, exclude_lab="anthropic", quality=True))
    assert "[q_reuse]" in card and "(advisory: does not change the verdict)" in card
    assert "[j]" not in card.split("drew a concern")[-1]


def test_a_reader_that_skips_the_advisory_votes_still_counts():
    """MUTATION: drop `optional` from _parse_read and a reader answering only the acceptance
    criterion is thrown away as unparseable."""
    adv = frozenset({"q_reuse", "q_root", "q_dead"})
    out = V._parse_read('{"votes": {"j": "FAIL"}, "why": "w"}', ["j", "q_reuse", "q_root", "q_dead"], optional=adv)
    assert out == ({"j": False}, "w", {})
    assert V._parse_read('{"votes": {"q_reuse": "PASS"}}', ["j", "q_reuse"], optional=adv) is None


@pytest.mark.parametrize("odd", [None, "x", 3, [], {}], ids=str)
def test_the_quality_switch_changes_nothing_in_what_is_refused(tmp_path, odd):
    """An entry that is no criterion gets the same words with the switch on; it was a crash."""
    said = []
    for quality in (False, True):
        with pytest.raises(ValueError) as e:
            V.verify([J, odd], "+x\n", "", tmp_path, run_panel=True, quality=quality)
        said.append(str(e.value))
    assert said[0] == said[1] and "criterion" in said[0]
