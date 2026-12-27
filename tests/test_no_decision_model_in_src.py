"""A local decision model answers closed questions only for uses listed by name (AGENTS.md, architectural commitment 1).

USES is that list: the module that may call one, and what for. One use is one module. It is empty: the founder allowed such uses on 2026-12-22
and none is built yet. The rest of the rule (no prose, on this machine, the plain rule when unsure, nothing from a
council into the lens) is for the tests of the module that gets listed."""
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "trinity_local"    # the plugin's engine is a link to it
# The decision API and its models only. Chat through Ollama or MLX is a council member the user set up.
DECISION_MODEL = re.compile(r"systemone|\bnimble\b", re.I)
USES: dict[str, str] = {}


def callers() -> dict[str, str]:
    found, files = {}, list(SRC.rglob("*.py"))
    assert len(files) > 40, f"scanned only {len(files)} files"
    for f in files:
        for i, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
            if DECISION_MODEL.search(line):
                found.setdefault(f.relative_to(SRC).as_posix(), f"line {i}: {line.strip()[:90]}")
    return found


def test_only_a_listed_use_calls_a_decision_model():
    found = callers()
    assert not set(found) - set(USES), f"not listed in USES, which needs the founder's yes: {found}"
    assert set(USES) <= set(found), f"listed but no longer calling one, drop them: {set(USES) - set(found)}"


def test_the_pattern_would_catch_a_real_call():
    # The first sample is split so the slow-marker scanner does not read it as a real call.
    for line in ('requests' '.post("http://localhost:11434/v1/systemone", json=q)',
                 'MODEL = "nimble"', "url = f'{host}/v1/systemone'"):
        assert DECISION_MODEL.search(line), line
