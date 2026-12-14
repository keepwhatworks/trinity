"""hq_142's gate: one delta gives exactly one verdict, failures fail closed, a degenerate home refuses.

The registration's v1 bars overlapped (an interval inside (0, 0.05) was both PASS and KILL;
council_1cd6f410edb2e9d7, amd_0665). These pin the v2 rule.
"""
from __future__ import annotations

import importlib.util
import itertools
import json
import math
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "internal" / "experiments" / "hq142_calendar_seal.py"
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="internal/ absent from the public export")


@pytest.fixture(scope="module")
def hq():
    spec = importlib.util.spec_from_file_location("hq142_calendar_seal", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_every_interval_gets_exactly_one_verdict(hq):
    delta = 0.16
    points = [-0.3, -0.01, 0.0, 0.01, 0.1, 0.16, 0.2, 0.5]
    for lo, hi in itertools.product(points, points):
        if lo > hi:
            continue
        v = hq.decide({"C": (lo, hi)}, delta, [])
        kill, passed = hi < delta, lo > 0 and hi >= delta
        assert not (kill and passed)
        assert v == ("KILL" if kill else "PASS" if passed else "INCONCLUSIVE"), (lo, hi, v)


def test_a_real_but_sub_delta_effect_is_a_kill(hq):
    assert hq.decide({"C": (0.01, 0.04)}, 0.05, []) == "KILL"


def test_pass_needs_every_control(hq):
    good, weak = (0.2, 0.6), (-0.05, 0.6)
    assert hq.decide({"a": good, "b": good}, 0.16, []) == "PASS"
    assert hq.decide({"a": good, "b": weak}, 0.16, []) == "INCONCLUSIVE"
    assert hq.decide({"a": good, "b": (0.0, 0.1)}, 0.16, []) == "KILL"


def test_void_overrides_everything(hq):
    assert hq.decide({"C": (0.5, 0.9)}, 0.16, ["labels invalid"]) == "VOID"


def test_an_unusable_answer_scores_at_the_clip(hq):
    assert hq.item_bits(None, "REFRAME") == pytest.approx(-math.log2(hq.CLIP))
    assert hq.parse_probs({"REFRAME": "x"}) is None
    assert hq.parse_probs({"REFRAME": -1, "REDIRECT": 2}) is None
    assert hq.parse_probs({}) is None
    p = hq.parse_probs({"REFRAME": 2, "REDIRECT": 2})
    assert p["REFRAME"] == pytest.approx(0.5) and p["COMPRESSION"] == 0


def test_delta_follows_measured_variance(hq):
    assert hq.delta_from_sd(1.0) == pytest.approx(2.8 / math.sqrt(300))
    assert hq.delta_from_sd(0.01) == hq.DELTA_FLOOR


def test_cluster_bootstrap_is_seeded_and_resamples_clusters(hq):
    vals = {f"i{k}": float(k % 3) for k in range(30)}
    clusters = {f"i{k}": f"t{k // 10}" for k in range(30)}
    assert hq.cluster_bootstrap(vals, clusters) == hq.cluster_bootstrap(vals, clusters)
    m, lo, hi = hq.cluster_bootstrap(vals, clusters)
    assert lo <= m <= hi


def test_kappa_and_class_agreement(hq):
    a = ["REFRAME", "REDIRECT", "REFRAME", "NONE"]
    assert hq.cohen_kappa(a, a) == pytest.approx(1.0)
    assert hq.class_agreement(a, ["REFRAME", "REFRAME", "REFRAME", "NONE"], "REFRAME") == pytest.approx(0.8)


def test_only_the_memory_arms_carry_memory(hq):
    controls = {k: f"<{k} text>" for k in hq.ARMS if k != "A"}
    batch = [{"id": "p1", "prev": "q", "assistant": "a"}]
    assert "<memory>" not in hq.arm_prompt("A", controls, batch)
    for arm in hq.ARMS[1:]:
        assert f"<{arm} text>" in hq.arm_prompt(arm, controls, batch)


def test_a_resumed_batch_never_rescores_a_finished_item(hq, tmp_path, monkeypatch):
    out = tmp_path / "arms.jsonl"
    first = {k: 0.25 for k in hq.KINDS}
    out.write_text('{"arm": "A", "id": "p1", "probs": %s}\n' % __import__("json").dumps(first))
    reply = "\n".join('{"id": "%s", "REFRAME": 1, "REDIRECT": 0, "SHARPENING": 0, "COMPRESSION": 0}' % i
                      for i in ("p1", "p2"))
    prompts = []
    monkeypatch.setattr(hq, "_provider", lambda *a, **k: None)
    monkeypatch.setattr(hq, "_run", lambda p, prompt: prompts.append(prompt) or reply)
    items = [{"id": "p1", "prev": "", "assistant": "a"}, {"id": "p2", "prev": "", "assistant": "b"}]
    got = hq.run_arm("A", {}, items, batch=2, out=out, model=None, effort="low")
    assert got["p1"] == first and got["p2"]["REFRAME"] == 1
    assert "[p1]" in prompts[0] and "[p2]" in prompts[0]  # membership kept
    assert len(out.read_text().splitlines()) == 2


def test_nothing_sends_text_before_the_canary_passes(hq, patch_trinity_home):
    with pytest.raises(SystemExit, match="canary"):
        hq._require_canary()


def test_a_degenerate_home_refuses(hq, patch_trinity_home):
    with pytest.raises(SystemExit, match="REFUSED"):
        hq.stage_pool()


def _write_labels(hq, l1, l2):
    w = hq._work()
    for name, labels in (("label1.jsonl", l1), ("label2.jsonl", l2)):
        (w / name).write_text("".join(json.dumps({"id": i, "label": k}) + "\n" for i, k in labels.items()))


def test_invalid_labels_refuse_every_arm_call_and_record_a_void(hq, patch_trinity_home, tmp_path, monkeypatch):
    monkeypatch.setattr(hq, "FROZEN", tmp_path / "frozen.json")
    monkeypatch.setattr(hq, "RESULTS", tmp_path / "results.json")
    monkeypatch.setattr(hq, "_provider", lambda *a, **k: pytest.fail("an arm call was made on invalid labels"))
    l1 = {f"p{n}": hq.KINDS[n % 4] for n in range(80)}
    l2 = {i: (hq.KINDS[(n + 1) % 4] if n % 2 else k) for n, (i, k) in enumerate(l1.items())}
    _write_labels(hq, l1, l2)
    with pytest.raises(SystemExit, match="validity"):
        hq.stage_pilot(None, "low")
    (hq._work() / "canary.json").write_text('{"ok": true}')
    hq.FROZEN.write_text('{"underpowered": false}')
    with pytest.raises(SystemExit, match="validity"):
        hq.stage_arms(None)
    res = hq.stage_validity()
    saved = json.loads(hq.RESULTS.read_text())["labels"]
    assert res["verdict"] == saved["verdict"] == "VOID" and saved["arms_run"] is False
    assert saved["label_validity"]["kappa_ci95"][1] < hq.KAPPA_FLOOR
    assert hq.main(["--stage", "validity"]) == 1


def test_valid_labels_record_nothing(hq, patch_trinity_home, tmp_path, monkeypatch):
    monkeypatch.setattr(hq, "RESULTS", tmp_path / "results.json")
    l1 = {f"p{n}": hq.KINDS[n % 4] for n in range(80)}
    _write_labels(hq, l1, l1)
    assert hq.stage_validity()["verdict"] is None and not hq.RESULTS.exists()
