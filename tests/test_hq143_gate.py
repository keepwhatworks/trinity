"""hq_143's registered rules: earlier-only filtered decoys, session-safe batches, session-level inference, one verdict.

council_f5fa84d634a2f26d (amd_0677-0690) amended the draft; these pin the amendments that change a verdict.
"""
from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "internal" / "experiments" / "hq143_real_reply.py"
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="internal/ absent from the public export")


@pytest.fixture(scope="module")
def hq():
    spec = importlib.util.spec_from_file_location("hq143_real_reply", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _row(i, minute, user, cluster="s1", prev=""):
    return {"id": f"r{i}", "ts": f"2026-09-01T{minute // 60:02d}:{minute % 60:02d}:00+00:00", "cluster": cluster,
            "prev": prev, "assistant": f"assistant turn {i} about the census", "user": user, "next_user": ""}


def _tag(k):  # the word tokenizer drops digits, so spell the index in letters
    return "".join(chr(97 + int(d)) for d in str(k))


def _session(n, cluster="s1", start=0):
    return [_row(start + k, start + k, " ".join(f"{w}{_tag(start + k)}" for w in ("say", "go", "run", "fix")), cluster)
            for k in range(n)]


def test_decoys_are_earlier_filtered_and_never_the_shown_turn(hq):
    rows = _session(8)
    rows[5]["prev"] = rows[4]["user"]  # the arm sees r4, so it may not be a decoy
    rows[3]["user"] = "ok"  # too short to be any candidate
    item = hq.build_items([rows[6]], rows, cap=5)[0]
    real = item["cands"][item["real"]]
    decoys = [c for k, c in enumerate(item["cands"]) if k != item["real"]]
    assert real == rows[6]["user"]
    assert rows[7]["user"] not in decoys  # later in time
    assert rows[3]["user"] not in decoys
    assert sorted(decoys) == sorted([rows[5]["user"], rows[4]["user"], rows[2]["user"]])
    shown = dict(rows[6], prev=rows[5]["user"])
    item2 = hq.build_items([shown], rows, cap=5)[0]
    assert rows[5]["user"] not in item2["cands"]


def test_near_duplicates_and_repeated_templates_are_filtered_for_every_candidate(hq):
    rows = _session(8)
    rows[5]["user"] = rows[6]["user"] + " again"  # near-duplicate of the real reply
    tpl = "please run the full suite now"
    rows[1]["user"] = rows[2]["user"] = rows[3]["user"] = tpl  # repeated 3 times in the pool
    item = hq.build_items([rows[6]], rows, cap=5)
    assert item == []  # only r4 and r0 survive as decoys: too few


def test_the_session_cap_and_small_session_drop(hq):
    rows = _session(40, "big") + _session(9, "small", start=100)
    items = hq.build_items(rows[::-1], rows, cap=25)
    by = {c: sum(i["cluster"] == c for i in items) for c in ("big", "small")}
    assert by["big"] == 25 and by["small"] == 6
    assert all(i["cluster"] == "big" for i in hq.drop_small_sessions(
        [i for i in items if i["cluster"] == "big"] + [i for i in items if i["cluster"] == "small"][:4]))


def test_batches_never_hold_two_items_from_one_session(hq):
    items = [{"id": f"{c}{k}", "cluster": c} for c in "abc" for k in range(4 if c == "a" else 2)]
    batches = hq.make_batches(items, 10)
    assert batches == hq.make_batches(items, 10)
    cl = {i["id"]: i["cluster"] for i in items}
    assert all(len({cl[x] for x in b}) == len(b) for b in batches)
    assert sorted(x for b in batches for x in b) == sorted(cl)


def test_a_candidate_shown_in_a_batch_mates_context_is_dropped(hq):
    a = {"id": "a", "cluster": "s1", "prev": "", "assistant": "context", "cands": ["the hidden reply text here", "w x y z"]}
    b = {"id": "b", "cluster": "s2", "prev": "it said the hidden reply text here today", "assistant": "", "cands": ["q"]}
    kept, dropped = hq.drop_batch_leaks([a, b], [["a", "b"]])
    assert dropped == ["a"] and kept == [["b"]]


def test_scoring_clips_and_splits_ties(hq):
    assert hq.item_bits(None, 0) == pytest.approx(-math.log2(hq.CLIP))
    assert hq.item_bits([0.0, 1.0, 0.0, 0.0], 0) == pytest.approx(-math.log2(hq.CLIP))
    assert hq.item_top1([0.4, 0.4, 0.1, 0.1], 0) == pytest.approx(0.5)
    assert hq.parse_probs({"1": 2, "2": 2, "3": 0, "4": 0}) == [0.5, 0.5, 0.0, 0.0]
    assert hq.parse_probs({"1": "x"}) is None and hq.parse_probs({"1": -1, "2": 1, "3": 0, "4": 0}) is None


def test_signflip_interval_is_exact_and_contains_the_mean(hq):
    x = [0.3, 0.1, 0.4, 0.2, 0.25, 0.35, 0.15, 0.3]
    m, lo, hi = hq.signflip_ci(x)
    assert lo < m < hi and lo > 0  # all positive: 0 is rejected at 2/256
    assert hq.signflip_p(x) == pytest.approx(2 / 256)
    assert hq.signflip_ci(x) == (m, lo, hi)


def test_every_unit_set_gets_exactly_one_verdict_and_pass_needs_the_point_and_top1(hq):
    delta = 0.1
    for mean, lo, hi, tlo in [(0.03, 0.001, 0.06, 0.1), (0.2, 0.05, 0.3, 0.1), (0.2, 0.05, 0.3, -0.01),
                              (0.05, 0.01, 0.09, 0.1), (0.15, -0.02, 0.4, 0.1),
                              (0.05, 0.001, 0.2, 0.1)]:  # real, consistent with delta, but its estimate is below it
        v = hq.decide({"C": {"mean": mean, "lo": lo, "hi": hi, "top1_lo": tlo}}, delta)
        kill = hi < delta
        passed = lo > 0 and mean >= delta and tlo > 0
        assert not (kill and passed)
        assert v == ("KILL" if kill else "PASS" if passed else "INCONCLUSIVE"), (mean, lo, hi, tlo, v)


def test_a_verdict_carried_by_one_session_is_inconclusive(hq):
    ids = [f"i{s}_{k}" for s in range(8) for k in range(3)]
    cluster = {i: i.split("_")[0] for i in ids}
    bits = {a: {i: 2.0 for i in ids} for a in hq.ARMS}
    top1 = {a: {i: 0.25 for i in ids} for a in hq.ARMS}
    for i in ids:  # B helps a little everywhere, and a lot in session i0
        bits["B"][i] = 0.5 if cluster[i] == "i0" else 1.6
        top1["B"][i] = 1.0 if cluster[i] == "i0" else 0.6
    verdict, units, flips = hq.robust_verdict(bits, top1, cluster, ids, 0.3)
    assert verdict == "PASS" and flips == []  # every session clears 0.3 on its own
    verdict, units, flips = hq.robust_verdict(bits, top1, cluster, ids, 0.5)
    assert hq.decide(units, 0.5) == "PASS"  # the pooled mean (0.54) clears 0.5 ...
    assert verdict == "INCONCLUSIVE" and flips == ["i0"]  # ... only because of session i0


def test_a_resumed_batch_never_rescores_a_finished_item(hq, tmp_path, monkeypatch):
    out = tmp_path / "arms.jsonl"
    out.write_text(json.dumps({"arm": "A", "id": "p1", "probs": [0.25] * 4}) + "\n")
    reply = "\n".join(json.dumps({"id": i, "1": 1, "2": 0, "3": 0, "4": 0}) for i in ("p1", "p2"))
    monkeypatch.setattr(hq.h142, "_provider", lambda *a, **k: None)
    monkeypatch.setattr(hq.h142, "_run", lambda p, prompt: reply)
    items = [{"id": x, "prev": "", "assistant": "a", "cands": ["1", "2", "3", "4"], "real": 0} for x in ("p1", "p2")]
    got = hq.run_arm("A", {}, items, [["p1", "p2"]], out=out, model=None, effort="low")
    assert got["p1"] == [0.25] * 4 and got["p2"] == [1.0, 0.0, 0.0, 0.0]
    assert len(out.read_text().splitlines()) == 2


def test_a_silent_provider_stops_the_run_instead_of_recording_undecided(hq, tmp_path, monkeypatch):
    out = tmp_path / "arms.jsonl"
    monkeypatch.setattr(hq.h142, "_provider", lambda *a, **k: None)
    monkeypatch.setattr(hq.h142, "_run", lambda p, prompt: "")  # what a usage wall looks like from here
    items = [{"id": "p1", "prev": "", "assistant": "a", "cands": ["1", "2", "3", "4"], "real": 0}]
    with pytest.raises(SystemExit, match="resume"):
        hq.run_arm("A", {}, items, [["p1"]], out=out, model=None, effort="low")
    assert not out.exists() or out.read_text() == ""
    monkeypatch.setattr(hq.h142, "_run", lambda p, prompt: "I cannot answer that.")  # replied, unparseable
    assert hq.run_arm("A", {}, items, [["p1"]], out=out, model=None, effort="low") == {"p1": None}


def test_only_memory_arms_carry_memory(hq):
    controls = {k: f"<{k} text>" for k in hq.ARMS[1:] + hq.PROBES}
    batch = [{"id": "p1", "prev": "q", "assistant": "a", "cands": ["1", "2", "3", "4"]}]
    assert "<memory>" not in hq.arm_prompt("A", controls, batch)
    for arm in hq.ARMS[1:]:
        assert f"<{arm} text>" in hq.arm_prompt(arm, controls, batch)


def test_refusals_before_any_call(hq, patch_trinity_home, tmp_path, monkeypatch):
    monkeypatch.setattr(hq, "FROZEN", tmp_path / "frozen.json")
    monkeypatch.setattr(hq.h142, "_provider", lambda *a, **k: pytest.fail("a model call was made"))
    with pytest.raises(SystemExit, match="REFUSED"):
        hq.stage_items()
    with pytest.raises(SystemExit, match="canary"):
        hq.stage_pilot(None, "low")
    with pytest.raises(SystemExit, match="pilot must close"):
        hq.stage_arms(None, False)
    hq.FROZEN.write_text(json.dumps({"underpowered": False, "batching": False}))
    (hq._work() / "canary.json").write_text('{"ok": true}')
    with pytest.raises(SystemExit, match="founder"):
        hq.stage_arms(None, False)
