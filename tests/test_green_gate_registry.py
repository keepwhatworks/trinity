"""A new check that tells someone what to do is listed in docs/green-gate-checklist.md before it ships.

Listing it makes the author say what it tests and what refuses it. The scan finds health checks, and booleans named
`*_recommended` or `should_auto_*`.
"""
from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_SRC = _ROOT / "src" / "trinity_local"
_CHECKLIST = _ROOT / "docs" / "green-gate-checklist.md"

# The decision-directive green name shapes (a consumer acts on these).
_PATTERNS = (
    re.compile(r"\b([a-z_]+_recommended)\b"),
    re.compile(r"\b(should_auto_\w+)\b"),
)


# Health checks are the LARGEST class of green in the repo and were invisible to
# the name patterns above: `CheckResult(ok=True, …)` carries no `_recommended`
# suffix. That blind spot is how the telemetry no-op sat under a green for
# months with this ratchet passing (res_112 era, fixed 2026-08-30). Every
# `_check_*` in health_checks.py is now a registered green or a red test.
_HEALTH_CHECK = re.compile(r"^def (_check_[a-z_]+)\(", re.M)


def _decision_greens_in_src() -> set[str]:
    names: set[str] = set()
    for py in _SRC.rglob("*.py"):
        text = py.read_text(encoding="utf-8", errors="replace")
        for pat in _PATTERNS:
            names.update(pat.findall(text))
    hc = (_SRC / "health_checks.py").read_text(encoding="utf-8", errors="replace")
    names.update(_HEALTH_CHECK.findall(hc))
    return names


def test_every_decision_directive_green_is_registered():
    registry = _CHECKLIST.read_text(encoding="utf-8")
    found = _decision_greens_in_src()
    assert {"_check_config", "_check_lens_built"} <= found, "the scan no longer finds the health checks"
    assert [m for p in _PATTERNS for m in p.findall("flip_recommended should_auto_merge")] == [
        "flip_recommended", "should_auto_merge"]
    missing = sorted(n for n in found if n not in registry)
    assert not missing, (
        "These decision-directive greens are not registered in "
        "docs/green-gate-checklist.md. A green that tells a consumer to act on "
        "data must be classified there before it ships — what it tests and what "
        "refuses it. Missing:\n"
        + "\n".join(f"  - {n}" for n in missing)
    )
