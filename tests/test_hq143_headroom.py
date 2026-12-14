"""hq_143's headroom gate (council_bb7dccd090dcebce): a general oracle that can carry no item, the product's own
served slice, disjoint branches, drop-one robustness, and refusals before any call."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

EXP = Path(__file__).resolve().parent.parent / "internal" / "experiments"
SCRIPT = EXP / "hq143_headroom.py"
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="internal/ absent from the public export")


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, EXP / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def g():
    return _load("hq143_headroom")


def _item(i: str, cluster: str, real: str, decoys: list[str], assistant: str = "Here is the report.") -> dict:
    return {"id": i, "cluster": cluster, "assistant": assistant, "cands": [real, *decoys], "real": 0}


def test_eight_per_session_seeded_and_the_oracles_four_come_first(g):
    items = [{"id": f"{c}{k:02d}", "cluster": c} for c in "abc" for k in range(12)]
    got = g.pick(items)
    assert got == g.pick(list(reversed(items)))
    assert all(sum(i["cluster"] == c for i in got) == 8 for c in "abc")
    oracle = _load("hq143_oracle").pick(items)
    for c in "abc":
        assert [i["id"] for i in got if i["cluster"] == c][:4] == [i["id"] for i in oracle if i["cluster"] == c]


def test_a_word_enters_go_only_from_five_sessions(g):
    items = []
    for s in range(6):  # "zebra" leads the real reply in 6 sessions, "yonder" in only 4
        items.append(_item(f"z{s}", f"s{s}", "zebra crossing plan", ["older message text", "another earlier note",
                                                                      "third earlier draft"]))
        if s < 4:
            items.append(_item(f"y{s}", f"s{s}", "yonder hills plan", ["older message text", "another earlier note",
                                                                        "third earlier draft"]))
    st = g.go_statements(items)
    more = next(s["data"] for s in st if s["kind"] == "more")
    assert "zebra" in more and "crossing" in more
    assert "yonder" not in more and "hills" not in more


def test_the_audit_refuses_a_scored_reply_span_and_a_rare_word(g):
    scored = [_item("x", "s0", "please ship the patch now", ["a", "b", "c"])]
    support = {"ship": set("abcde"), "patch": set("abcde"), "now": set("abcde"), "rare": {"a"}}
    tmpl = {"words", "here"}
    assert any(p.startswith("3-word") for p in g.audit("words ship the patch here", scored, support, tmpl | {"the"}))
    assert any("rare" in p for p in g.audit("words rare here", scored, support, tmpl))
    assert g.audit("words ship here patch", scored, support, tmpl) == []


def test_build_go_drops_a_data_word_that_forms_a_scored_span(g):
    items = []
    for s in range(6):
        items.append(_item(f"a{s}", f"s{s}", "alpha bravo charlie", ["older message text", "another earlier note",
                                                                      "third earlier draft"]))
    text, st, problems = g.build_go(items, items[:1], cap=4000)
    assert problems == []
    seq = g.words(text)
    assert ("alpha", "bravo", "charlie") not in {tuple(seq[k:k + 3]) for k in range(len(seq) - 2)}


def test_a_go_without_founder_specific_content_is_degenerate(g):
    same = ["same words here", "same words here too", "same words here again", "same words here more"]
    items = [{"id": f"i{s}", "cluster": f"s{s}", "assistant": "ok", "cands": same, "real": 0} for s in range(6)]
    assert g.degenerate(g.go_statements(items))


def test_the_served_slice_is_council_tensions_output(g, monkeypatch):
    import trinity_local.lens_routing as lr
    monkeypatch.delenv("TRINITY_DAG_SCOPED_LENS", raising=False)
    monkeypatch.setattr(lr, "council_tensions", lambda q, md, k=6: [("speed", "care"), ("one", "many")])
    out = g.served_slice("unused", "core paragraph")
    assert out.startswith("User profile (core.md):\ncore paragraph")
    assert "  1. speed ↔ care\n  2. one ↔ many" in out
    monkeypatch.setenv("TRINITY_DAG_SCOPED_LENS", "1")
    with pytest.raises(SystemExit, match="REFUSED"):
        g.served_slice("unused", "core paragraph")


def test_branches_are_disjoint(g):
    pts = [-0.1, -0.01, 0.0, 0.03, 0.056, 0.06, 0.2]
    for mean in pts:
        for lo in pts:
            for hi in pts:
                if not lo <= mean <= hi:
                    continue
                for tlo in (-0.05, 0.0, 0.05):
                    v = g.decide((mean, lo, hi), (0.0, tlo, 0.1), 0.056)
                    admit = lo > 0 and mean >= 0.056 and tlo > 0
                    retire = hi < 0.056
                    assert not (admit and retire)
                    assert v == ("ADMIT" if admit else "RETIRE" if retire else "INCONCLUSIVE")


def test_a_verdict_one_session_carries_is_inconclusive(g):
    flat = [0.0] * 15
    v, flips = g.robust(flat + [0.0], flat + [0.0])
    assert v == "RETIRE" and flips == []
    v, flips = g.robust([0.08] * 15 + [0.08], [0.1] * 16)
    assert v == "ADMIT" and flips == []
    fragile = [0.05] * 15 + [0.15]  # an ADMIT on all 16 (mean 0.05625 >= 0.056) that the last session carries
    assert g.decide(g.hq.signflip_ci(fragile), g.hq.signflip_ci([0.1] * 16)) == "ADMIT"
    v, flips = g.robust(fragile, [0.1] * 16)
    assert v == "INCONCLUSIVE" and flips == ["15"]


def test_build_refuses_a_degenerate_home(g):
    with pytest.raises(SystemExit, match="REFUSED"):
        g.stage_build()


def test_run_refuses_a_failed_audit_before_any_call(g, monkeypatch, tmp_path):
    def sha(t: str) -> str:
        return hashlib.sha256(t.encode("utf-8")).hexdigest()
    frozen = tmp_path / "frozen.json"
    frozen.write_text(json.dumps({"go": {"sha256": sha("go"), "audit_problems": 1, "degenerate": False},
                                  "c_generic_user_sha256": sha("gu")}))
    monkeypatch.setattr(g, "FROZEN", frozen)
    (g.hq._work() / "headroom_controls.json").write_text(json.dumps({"GO": "go", "C_generic_user": "gu", "L_in": ""}))
    monkeypatch.setattr(g.hq, "stage_canary", lambda m: pytest.fail("a call was made"))
    with pytest.raises(SystemExit, match="REFUSED: GO failed"):
        g.stage_run()
    frozen.write_text(json.dumps({"go": {"sha256": sha("changed"), "audit_problems": 0, "degenerate": False},
                                  "c_generic_user_sha256": sha("gu")}))
    with pytest.raises(SystemExit, match="do not match"):
        g.stage_run()
    frozen.write_text(json.dumps({"go": {"sha256": sha("go"), "audit_problems": 0, "degenerate": False},
                                  "c_generic_user_sha256": sha("gu")}))
    monkeypatch.setattr(g, "committed", lambda paths: False)
    with pytest.raises(SystemExit, match="commit the registration"):
        g.stage_run()


def test_only_a_tracked_unmodified_file_counts_as_committed(g, tmp_path):
    import subprocess

    def git(*a: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.email=t@example.com", "-c", "user.name=t", *a],
                       check=True, capture_output=True)
    git("init", "-q")
    f = tmp_path / "frozen.json"
    f.write_text("{}")
    assert not g.committed([f])  # untracked
    git("add", "frozen.json")
    git("commit", "-q", "-m", "register")
    assert g.committed([f])
    f.write_text('{"changed": 1}')
    assert not g.committed([f])  # modified after the commit
    (tmp_path / ".gitignore").write_text("ignored.json\n")
    ignored = tmp_path / "ignored.json"
    ignored.write_text("{}")
    assert not g.committed([ignored])  # git status is silent on an ignored file; it was never registered
