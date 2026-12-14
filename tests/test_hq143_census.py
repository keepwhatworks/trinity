"""hq_143's census rules: the acknowledgement rule, tie-fair lexical credit, distinct decoys, refusal."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "internal" / "experiments" / "hq143_label_free_census.py"
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="internal/ absent from the public export")


@pytest.fixture(scope="module")
def hq():
    spec = importlib.util.spec_from_file_location("hq143_label_free_census", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_acknowledgement_is_short_and_from_the_fixed_set(hq):
    assert hq.is_ack("Continue.") and hq.is_ack("ok, go ahead") and hq.is_ack("yes please")
    assert not hq.is_ack("continue with the census")  # four words
    assert not hq.is_ack("no") and not hq.is_ack("") and not hq.is_ack("123")


def test_a_tie_that_includes_the_real_reply_earns_a_fraction(hq):
    asst = "the census measures overlap between replies"
    assert hq.lexical_credit(asst, "census overlap", ["unrelated words here"]) == 1.0
    assert hq.lexical_credit(asst, "census overlap", ["census overlap!"]) == pytest.approx(0.5)
    assert hq.lexical_credit(asst, "nothing shared", ["census overlap"]) == 0.0


def test_decoys_are_the_nearest_distinct_replies_in_the_session(hq):
    rows = [{"id": f"r{i}", "ts": f"2026-09-01T00:0{i}:00+00:00", "user": u}
            for i, u in enumerate(["real reply", "Real reply!", "second", "second", "third", "fourth"])]
    got = hq.nearest_decoys(rows[0], rows, 4)
    assert got == ["second", "third", "fourth"]  # the restatement and the duplicate are skipped
    assert hq.nearest_decoys(rows[0], rows[:3], 4) is None
    rows.append({"id": "r6", "ts": "2026-09-01T00:07:00+00:00", "user": "fifth"})
    shown = {**rows[0], "prev": "Second."}  # the arms see the previous turn, so it is never a decoy
    assert hq.nearest_decoys(shown, rows, 4) == ["third", "fourth", "fifth"]


def test_a_pool_with_nothing_unseen_refuses(hq):
    with pytest.raises(SystemExit, match="REFUSED"):
        hq.census([{"id": "x", "user": "u", "assistant": "a", "cluster": "c", "ts": ""}] * hq.LABELLED,
                  provenance="synthetic")


def test_a_degenerate_home_refuses(hq, patch_trinity_home):
    with pytest.raises(SystemExit, match="REFUSED"):
        hq.main()


def test_stop_needs_both_targets_to_fail(hq):
    sess = [{"id": f"s{i}", "ts": f"2026-09-01T00:{i % 60:02d}:00+00:00", "cluster": "c",
             "assistant": "alpha bravo charlie delta", "user": f"reply{i} " + ("alpha" if i % 2 else "zulu")}
            for i in range(hq.LABELLED + hq.MIN_ITEMS + 50)]
    out = hq.census(sess, provenance="synthetic")
    assert out["b_acknowledgement"]["ack_rate"] == 0.0 and not out["b_acknowledgement"]["clears"]
    assert out["verdict"] == ("STOP" if not out["a_real_reply"]["clears"] else "GO: (a)")
