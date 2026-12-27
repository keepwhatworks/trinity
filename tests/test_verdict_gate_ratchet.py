"""An instrument that prints a verdict routes it through verdict_gate.gated_verdict, with no exceptions.

The gate makes an instrument hand over its units, so the composition behind a PASS is computed rather than
asserted. The 142 instruments that predated it are archived, so there is no list of exempt files any more.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

EXPERIMENTS = pathlib.Path(__file__).resolve().parent.parent / "internal" / "experiments"
pytestmark = pytest.mark.skipif(not EXPERIMENTS.is_dir(), reason="internal/ is not present in the public export")


@pytest.fixture(scope="module")
def gate():
    if "verdict_gate" not in sys.modules:                 # by spec: a module-level sys.path change outlives the file
        spec = importlib.util.spec_from_file_location("verdict_gate", EXPERIMENTS / "verdict_gate.py")
        assert spec and spec.loader
        sys.modules["verdict_gate"] = importlib.util.module_from_spec(spec)      # @dataclass needs this first
        spec.loader.exec_module(sys.modules["verdict_gate"])
    return sys.modules["verdict_gate"]


def test_no_instrument_emits_a_verdict_outside_the_gate(gate):
    emitters = {f.relative_to(EXPERIMENTS).as_posix(): f.read_text(encoding="utf-8", errors="replace")
                for f in EXPERIMENTS.rglob("*.py") if f.name != "verdict_gate.py"}
    emitters = {name: text for name, text in emitters.items() if gate.emits_verdict(text)}
    assert emitters, "no instrument emits a verdict: the detector or the scan has rotted"
    skipping = sorted(name for name, text in emitters.items() if not gate.routes_through_gate(text))
    assert not skipping, f"route these through verdict_gate.gated_verdict(units, ..., provenance=...): {skipping}"


def test_the_detector_recognises_a_printed_verdict(gate):
    assert gate.emits_verdict('print(f"VERDICT: PASS ({rate:.0%})")')
    assert gate.emits_verdict('json.dump({"verdict": "KILL"}, fh)')
    assert not gate.emits_verdict("rate = hits / total\nprint(rate)")
