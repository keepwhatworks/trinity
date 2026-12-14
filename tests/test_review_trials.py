"""The two review trials from council_6ce799e5f67578ef: blind paraphrase marking (amd_0699) and EGM step 0 (amd_0700)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

EXP = Path(__file__).resolve().parent.parent / "internal" / "experiments"
pytestmark = pytest.mark.skipif(not (EXP / "paraphrase_marks.py").exists(),
                                reason="internal/ absent from the public export")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, EXP / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def pm():
    return _load("paraphrase_marks")


@pytest.fixture(scope="module")
def g0():
    return _load("goldfish_step0")


def _store(council, members):
    from trinity_local.config import trinity_home
    d = trinity_home() / "council_outcomes"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{council}.json").write_text(json.dumps({"member_results": members}))


def test_the_paraphrase_is_the_opening_section(pm):
    text = "## What this proposes\nA thing.\n## How it works\nLike so.\n### (a) Ranked holes\n1. bad"
    assert pm.paraphrase(text).endswith("Like so.")
    assert "Ranked" not in pm.paraphrase(text)


def test_marks_are_blind_and_map_back_to_labs(pm, patch_trinity_home, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pm, "MARKS", tmp_path / "marks.jsonl")
    members = [{"provider": p, "output_text": f"## What this proposes\nby {p}"} for p in ("claude", "codex", "antigravity")]
    _store("council_x", members)
    labels = pm.show("council_x")
    shown = capsys.readouterr().out
    assert set(labels) == {"P1", "P2", "P3"} and not any(p in shown.split("by")[0] for p in ("claude", "codex"))
    assert labels == pm.blind("council_x", members)  # the shuffle is seeded by the council id
    row = pm.mark("council_x", ["P1=match", "P2=diverge", "P3=match"], False, ["P2"])
    assert row["marks"][labels["P2"]] == "diverge" and row["traced"] == [labels["P2"]]
    with pytest.raises(SystemExit, match="every label"):
        pm.mark("council_x", ["P1=match"], False, [])


def test_marking_refuses_without_a_blind_show(pm, patch_trinity_home, tmp_path, monkeypatch):
    monkeypatch.setattr(pm, "MARKS", tmp_path / "marks.jsonl")  # never the tracked file, even under a mutant
    with pytest.raises(SystemExit, match="--show first"):
        pm.mark("council_never_shown", ["P1=match"], False, [])


def test_step_0_is_deleted_only_after_20_councils_with_nothing_traced(pm, tmp_path, monkeypatch):
    monkeypatch.setattr(pm, "MARKS", tmp_path / "marks.jsonl")
    row = {"council": "c", "marks": {"claude": "diverge"}, "brief_edit": False, "traced": []}
    pm.MARKS.write_text("\n".join(json.dumps(row) for _ in range(19)) + "\n")
    assert pm.report()["delete_step_0"] is False
    with pm.MARKS.open("a") as f:
        f.write(json.dumps(row) + "\n")
    assert pm.report()["delete_step_0"] is True
    with pm.MARKS.open("a") as f:
        f.write(json.dumps({**row, "brief_edit": True}) + "\n")
    assert pm.report()["delete_step_0"] is False


def test_step_0_bands_and_void(g0):
    ok = {"claude": 0, "codex": 0, "antigravity": 0}
    assert g0.decide(7, 12, ok) == "KILL" and g0.decide(2, 12, ok) == "GO"
    assert all(g0.decide(r, 12, ok) == "INCONCLUSIVE" for r in range(3, 7))
    assert g0.decide(3, 12, {**ok, "antigravity": 3}) == "VOID"
    assert g0.decide(0, 9, ok) == "VOID"
