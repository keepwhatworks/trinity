"""EGM step 1's registered rules (council_5a03790032db4ea5): selection blind to credit, blind labels, planted
adjudicator controls, strict-majority raises, anchors averaged, missing answers excluded, disjoint verdicts."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "internal" / "experiments" / "egm_step1.py"
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="internal/ absent from the public export")


@pytest.fixture(scope="module")
def eg():
    spec = importlib.util.spec_from_file_location("egm_step1", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _outcome(model="claude-opus-5-5", labs=("claude", "codex", "antigravity")):
    return {"bundle_id": "b", "member_results": [{"provider": p, "model": model if p == "claude" else "x",
                                                  "output_text": "answer"} for p in labs]}


def test_selection_ignores_credit_and_keeps_only_held_current_model_full_councils(eg):
    rows = [{"id": "a1", "council_id": "c1", "resolution": "held", "proposed_by": ["codex"], "amendment": "t"},
            {"id": "a2", "council_id": "c1", "resolution": "failed", "proposed_by": ["claude"], "amendment": "t"},
            {"id": "a3", "council_id": "c1", "resolution": "pending", "proposed_by": ["claude"], "amendment": "t"},
            {"id": "a3", "resolution_of": "a3", "council_id": "c1", "resolution": "held", "amendment": "t"},
            {"id": "a4", "council_id": "c2", "resolution": "held", "proposed_by": ["claude"], "amendment": "t"},
            {"id": "a5", "council_id": "c3", "resolution": "held", "proposed_by": ["claude"], "amendment": "t"}]
    outcomes = {"c1": _outcome(), "c2": _outcome(model="claude-opus-5"), "c3": _outcome(labs=("claude", "codex"))}
    got = eg.select_items(rows, outcomes)
    assert [i["id"] for i in got] == ["a1", "a3"]
    assert {i["id"]: i["stratum"] for i in got} == {"a1": "codex/gemini-only", "a3": "claude-only"}


def test_labels_are_shuffled_and_carry_no_lab(eg):
    items = [{"id": "a1", "council": "c1", "amendment": "fix X"}, {"id": "a2", "council": "c1", "amendment": "fix Y"}]
    answers = {s: f"text of {s}" for s in (*eg.SLOTS, "P")}
    prompt, labels = eg.adjudication_prompt(items, answers)
    assert sorted(labels) == list("ABCDEF") and set(labels.values()) == set(answers)
    assert labels == eg.adjudication_prompt(items, answers)[1]
    assert "[C1]" not in prompt and "[X1]" not in prompt and "1. fix X" in prompt


def test_parse_marks_refuses_a_malformed_reply_and_drops_out_of_range(eg):
    labels = {"A": "C1", "B": "X1"}
    assert eg.parse_marks("nonsense", labels, 2) is None
    assert eg.parse_marks('{"A": [1], "B": "2"}', labels, 2) is None
    assert eg.parse_marks('{"A": [1, 3], "B": []}', labels, 2) == {"C1": {0}, "X1": set()}


def test_planted_controls_score_each_adjudicator(eg):
    items = [{"id": f"a{k}", "council": "c1", "amendment": "t"} for k in range(3)]
    rows = [{"council": "c1", "adjudicator": "good", "planted": "a1", "marks": {"P": [1]}},
            {"council": "c1", "adjudicator": "blind", "planted": "a1", "marks": {"P": []}},
            {"council": "c1", "adjudicator": "topical", "planted": "a1", "marks": {"P": [0, 1, 2]}}]
    s = eg.control_scores(rows, items)
    assert s["good"] == {"sensitivity": 1.0, "specificity": 1.0, "councils": 1}
    assert s["blind"]["sensitivity"] == 0.0 and s["topical"]["specificity"] == 0.0
    # a reader that answers 1 of 10 councils cannot pass on that one: the silent nine count as misses
    more = [{"id": f"b{k}", "council": f"d{c}", "amendment": "t"} for c in range(9) for k in range(2)]
    rows = [{"council": "c1", "adjudicator": "sparse", "planted": "a1", "marks": {"P": [1]}}]
    rows += [{"council": f"d{c}", "adjudicator": "sparse", "planted": "b0", "marks": None} for c in range(9)]
    s = eg.control_scores(rows, items + more)
    assert s["sparse"]["sensitivity"] == pytest.approx(0.1) and s["sparse"]["councils"] == 10


def test_a_raise_needs_a_strict_majority_of_valid_readers(eg):
    rows = [{"council": "c1", "adjudicator": a, "marks": {"C1": [0] if a != "z" else [], "X1": [0] if a == "a" else []}}
            for a in ("a", "b", "z")]
    r = eg.raised(rows, {"a", "b", "z"})
    assert r[("c1", "C1")] == {0} and r[("c1", "X1")] == set()  # 2 of 3 vs 1 of 3
    r2 = eg.raised(rows[:1] + rows[2:], {"a", "z"})  # 1 of 2 is a tie: not raised
    assert r2.get(("c1", "C1"), set()) == set()


def test_every_claude_sample_is_an_anchor(eg):
    r = {"C1": {0}, "C2": set(), "C3": set(), "X1": set(), "X2": set()}
    assert eg.item_delta(r, 0) == pytest.approx(1 / 3 - 1)  # SAME catches it; CROSS only when C1 anchors
    r = {"C1": set(), "C2": set(), "C3": set(), "X1": {0}, "X2": set()}
    assert eg.item_delta(r, 0) == pytest.approx(1.0)


def test_verdicts_are_disjoint_and_ancestry_blocks_a_pass(eg):
    for m, lo, hi in [(0.2, 0.05, 0.3), (0.05, -0.02, 0.09), (0.12, -0.01, 0.25), (0.08, 0.01, 0.2)]:
        for anc in (-0.01, 0.01):
            v = eg.decide((m, lo, hi), anc)
            kill, passed = hi < 0.10, lo > 0 and m >= 0.10 and anc > 0
            assert not (kill and passed)
            assert v == ("KILL" if kill else "PASS" if passed else "INCONCLUSIVE")
    assert eg.decide((0.2, 0.05, 0.3), -0.01) == "INCONCLUSIVE"


def test_signflip_interval_is_seeded_and_contains_the_mean(eg):
    x = [0.1, 0.2, 0.0, 0.15, 0.3, 0.05, 0.1, 0.2]
    m, lo, hi = eg.signflip_ci(x, draws=5000)
    assert lo < m < hi and (m, lo, hi) == eg.signflip_ci(x, draws=5000)


def _write(w, members, marks, items):
    (w / "items.json").write_text(json.dumps(items))
    (w / "members.jsonl").write_text("".join(json.dumps(r) + "\n" for r in members))
    (w / "marks.jsonl").write_text("".join(json.dumps(r) + "\n" for r in marks))


def test_a_council_missing_an_answer_is_excluded_and_a_failing_lab_voids(eg, patch_trinity_home, tmp_path, monkeypatch):
    monkeypatch.setattr(eg, "RESULTS", tmp_path / "results.json")
    items = [{"id": f"a{c}", "council": f"c{c:02d}", "amendment": "t", "stratum": "claude-only"} for c in range(31)]
    members = [{"council": f"c{c:02d}", "slot": s, "answer": None if (c == 0 and s == "X2") else "ans"}
               for c in range(31) for s in eg.SLOTS]
    marks = [{"council": f"c{c:02d}", "adjudicator": a, "planted": f"a{c}",
              "marks": {"P": [0], "C1": [0], "C2": [], "C3": [], "X1": [0], "X2": []}}
             for c in range(31) for a in ("claude", "codex")]  # c00 was read too: only its missing answer drops it
    marks += [{"council": f"c{c:02d}", "adjudicator": "antigravity", "planted": f"a{c}",
               "marks": {"P": [], "C1": [], "C2": [], "C3": [], "X1": [], "X2": []}} for c in range(31)]
    _write(eg._work(), members, marks, items)
    res = eg.stage_verdict()
    assert res["councils"] == 30 and all(u["council"] != "c00" for u in res["units"])
    assert res["valid_adjudicators"] == ["claude", "codex"]  # the reader that missed every planted claim is out
    assert res["verdict"] == "VOID" and any("C1 alone" in v for v in res["void_reasons"])
    members = [{**m, "answer": None} if m["slot"] == "X1" and m["council"] < "c05" else m for m in members]
    _write(eg._work(), members, marks, items)
    assert any("member failures" in v for v in eg.stage_verdict()["void_reasons"])


def test_concurrent_members_resume_without_redoing_a_finished_member(eg, patch_trinity_home, monkeypatch):
    w = eg._work()
    (w / "canary.json").write_text('{"ok": true}')
    (w / "items.json").write_text(json.dumps([{"id": "a1", "council": "c1", "bundle": "b1", "amendment": "t",
                                               "stratum": "claude-only"}]))
    (w / "members.jsonl").write_text(json.dumps({"council": "c1", "slot": "C1", "answer": "kept"}) + "\n")
    import trinity_local.council_runtime as cr
    monkeypatch.setattr(cr, "load_prompt_bundle", lambda b: b)
    monkeypatch.setattr(cr, "render_member_prompt", lambda b: "prompt")
    calls = []
    monkeypatch.setattr(eg, "_call", lambda slug, prompt: calls.append(slug) or f"from {slug}")
    eg.stage_members()
    rows = [json.loads(x) for x in (w / "members.jsonl").read_text().splitlines()]
    assert sorted(r["slot"] for r in rows) == sorted(eg.SLOTS) and rows[0]["answer"] == "kept"
    assert sorted(calls) == ["antigravity", "claude", "claude", "codex"]  # C1 was not called again
    monkeypatch.setattr(eg, "_call", lambda slug, prompt: (_ for _ in ()).throw(SystemExit("STOPPED: wall")))
    eg.stage_members()  # nothing left to do, so the wall is never touched


def test_the_repair_pass_reruns_only_failures_and_never_a_third_time(eg, patch_trinity_home, monkeypatch):
    w = eg._work()
    (w / "canary.json").write_text('{"ok": true}')
    (w / "items.json").write_text(json.dumps([{"id": f"a{c}", "council": f"c{c}", "bundle": "b", "amendment": "t",
                                               "stratum": "claude-only"} for c in (1, 2)]))
    first = [("c1", "C1", "kept"), ("c1", "C2", None), ("c1", "C3", None), ("c1", "C3", None), ("c1", "X1", "x"),
             ("c1", "X2", None)]  # c1's C3 was already retried
    first += [("c2", s, "ok") for s in eg.SLOTS]  # c2 answered everywhere
    (w / "members.jsonl").write_text("".join(json.dumps({"council": c, "slot": s, "answer": a}) + "\n"
                                             for c, s, a in first))
    import trinity_local.council_runtime as cr
    monkeypatch.setattr(cr, "load_prompt_bundle", lambda b: b)
    monkeypatch.setattr(cr, "render_member_prompt", lambda b: "prompt")
    calls = []
    monkeypatch.setattr(eg, "_call", lambda slug, prompt: calls.append(slug) or f"from {slug}")
    eg.stage_members()  # the first pass never retries a failure
    assert calls == []
    eg.stage_members(retry_failed=True)
    # c1: C2 and X2 (C3 already had its second try); c2: only X2, which reruns everywhere under the deny rule
    assert sorted(calls) == ["antigravity", "antigravity", "claude"]
    eg.stage_members(retry_failed=True)
    assert len(calls) == 3  # one repair pass: a retried member is final


def test_a_stop_in_one_call_still_records_every_other_finished_call(eg):
    import time

    def call(k):
        if k == "wall":
            raise SystemExit("STOPPED: wall")
        time.sleep(0.05)  # finishes after the stop has been seen
        return f"ans {k}"
    got = []
    with pytest.raises(SystemExit, match="wall"):
        eg._gather(["wall", "a", "b"], call, lambda k, ans: got.append((k, ans)))
    assert sorted(got) == [("a", "ans a"), ("b", "ans b")]


def test_agy_gets_the_deny_rule_after_its_binary_and_every_call_the_long_cap(eg, monkeypatch):
    import dataclasses as dc
    import trinity_local.config as cfg
    import trinity_local.providers as prov

    @dc.dataclass
    class Conf:
        name: str

    class Fake:
        def __init__(self, conf):
            self.conf, self.seen = conf, []

        def _run_command(self, command, cwd, timeout=480.0):
            self.seen.append((command, timeout))

        def run(self, prompt, cwd):
            return self._run_command([self.conf.name, "--model", "m", "-p", prompt], cwd)

    monkeypatch.setattr(cfg, "load_config", lambda: type("C", (), {"providers": {s: Conf(s) for s in eg.ADJ}})())
    monkeypatch.setattr(prov, "make_provider", Fake)
    agy, claude = eg._member_provider("antigravity"), eg._member_provider("claude")
    agy.run("q", None)
    claude.run("q", None)
    assert agy.seen == [(["antigravity", *eg.AGY_DENY, "--model", "m", "-p", "q"], eg.CALL_TIMEOUT)]
    assert claude.seen == [(["claude", "--model", "m", "-p", "q"], eg.CALL_TIMEOUT)]
    assert json.loads(eg.AGY_DENY[1]) == {"permissions": {"deny": ["command(*)"]}}  # a restriction, never a grant


def test_the_failure_gate_reads_final_answers_and_reports_the_first_pass(eg, patch_trinity_home, tmp_path,
                                                                          monkeypatch):
    monkeypatch.setattr(eg, "RESULTS", tmp_path / "results.json")
    items = [{"id": f"a{c}", "council": f"c{c:02d}", "amendment": "t", "stratum": "claude-only"} for c in range(31)]
    members = [{"council": f"c{c:02d}", "slot": s, "answer": None if (c < 5 and s == "X2") else "ans"}
               for c in range(31) for s in eg.SLOTS]
    members += [{"council": f"c{c:02d}", "slot": "X2", "answer": "retried"} for c in range(5)]
    marks = [{"council": f"c{c:02d}", "adjudicator": a, "planted": f"a{c}",
              "marks": {"P": [0], "C1": [0], "C2": [], "C3": [], "X1": [0], "X2": []}}
             for c in range(31) for a in ("claude", "codex")]
    _write(eg._work(), members, marks, items)
    res = eg.stage_verdict()
    assert res["councils"] == 31 and res["member_fail_rate"]["antigravity"] == 0.0
    assert res["member_fail_rate_first_pass"]["antigravity"] == pytest.approx(5 / 31)
    assert res["first_pass_would_void"] and not any("member failures" in v for v in res["void_reasons"])


def test_refusals_before_any_call(eg, patch_trinity_home, monkeypatch):
    monkeypatch.setattr(eg, "_member_provider", lambda *a, **k: pytest.fail("a model call was made"))
    with pytest.raises(SystemExit, match="REFUSED"):
        eg.stage_items()
    with pytest.raises(SystemExit, match="canary"):
        eg.stage_members()
    with pytest.raises(SystemExit, match="canary"):
        eg.stage_adjudicate()
