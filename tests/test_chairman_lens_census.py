"""The chairman lens census (council_f2e24027169ca258): no lens from after a council, untestable verdicts excluded,
and a registered verdict that refuses a mismatched store."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "internal" / "experiments" / "chairman_lens_census.py"
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="internal/ absent from the public export")


@pytest.fixture(scope="module")
def c():
    spec = importlib.util.spec_from_file_location("chairman_lens_census", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_as_of_lens_is_the_last_snapshot_strictly_before_the_council(c):
    snaps = [("2026-10-09T17:45:48", Path("a")), ("2026-10-11T04:07:13", Path("b")), ("2026-10-12T11:02:33", Path("c"))]
    assert c.snapshot_before(snaps, "2026-10-11T12:00:00") == Path("b")
    assert c.snapshot_before(snaps, "2026-10-11T04:07:13") == Path("a")  # built at the same second: not before
    assert c.snapshot_before(snaps, "2026-10-01T00:00:00") is None


def test_only_a_verdict_that_names_nothing_but_a_model_is_untestable(c):
    assert c.model_only("Choose Claude.")
    assert c.model_only("Use Codex. Prefer Gemini for retrieval.")
    assert not c.model_only("Use Codex. Add a retry with backoff before the third call.")
    assert not c.model_only("Ship the gate behind a flag and measure the swap rate first.")
    assert not c.model_only("")


def test_the_decision_section_is_what_gets_judged(c):
    s = "## Decision\n- Change the design.\n\n## What would change it\n- More data."
    assert c.decision_text(s) == "- Change the design."
    assert c.decision_text("no sections here") == "no sections here"


def test_power_grows_with_noise_and_a_tighter_threshold(c):
    assert c.n_required(0.05) < c.n_required(0.11) < c.n_required(0.20) < c.n_required(0.30)
    assert c.n_required(0.11, 0.05) > c.n_required(0.11, 0.10)
    assert c.n_required(0.11) == 76
    assert c.stage1_calls(10) == 50 + 2 * c.POSITIVE_CONTROL + c.KAPPA_PAIRS


def test_the_registered_verdict_and_its_refusal(c):
    need_hi, need_lo = c.n_required(0.20), c.n_required(0.11)
    assert c.verdict(need_hi, 0.0) == "FEASIBLE"
    assert c.verdict(need_lo, 0.0) == "MARGINAL"
    assert c.verdict(need_lo - 1, 0.0) == "NOT FEASIBLE"
    assert c.verdict(10_000, 0.06) == "VOID"  # the stored blocks are not what the snapshots say
    assert c.verdict(10_000, 0.05) == "FEASIBLE"


def test_a_degenerate_home_is_refused(c):
    with pytest.raises(SystemExit, match="REFUSED"):
        c.run()
