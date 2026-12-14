"""hq_143's planted-oracle calibration (council_c0e3349b32b5631f): a position-blind oracle and disjoint branches."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "internal" / "experiments" / "hq143_oracle.py"
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="internal/ absent from the public export")


@pytest.fixture(scope="module")
def orc():
    spec = importlib.util.spec_from_file_location("hq143_oracle", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_oracle_names_only_words_the_decoys_lack_and_no_position(orc):
    item = {"cands": ["shared word alpha", "shared bravo charlie delta", "shared word echo", "shared word"], "real": 1}
    text = orc.oracle_text(item)
    assert "bravo" in text and "charlie" in text and "delta" in text
    assert "shared" not in text and "alpha" not in text
    assert not any(ch.isdigit() for ch in text)
    assert "lack" in orc.oracle_text({"cands": ["same words", "same words here", "here same"], "real": 0})


def test_four_per_session_seeded(orc):
    items = [{"id": f"{c}{k}", "cluster": c} for c in "abc" for k in range(7)]
    got = orc.pick(items)
    assert got == orc.pick(list(reversed(items)))
    assert all(sum(i["cluster"] == c for i in got) == 4 for c in "abc")


def test_branches_are_disjoint_and_pass_needs_both_bars(orc):
    pts = [-0.1, 0.0, 0.05, 0.1, 0.21, 0.5]
    for blo in pts:
        for bhi in pts:
            for tlo in (-0.05, 0.05, 0.11):
                for thi in (0.0, 0.2):
                    if blo > bhi or tlo > thi:
                        continue
                    v = orc.decide((0, blo, bhi), (0, tlo, thi))
                    kill = bhi <= 0.05 or thi <= 0
                    passed = blo > 0.20 and tlo > 0.10
                    assert not (kill and passed)
                    assert v == ("KILL" if kill else "PASS" if passed else "INCONCLUSIVE")
