"""Large models are called by councils, `verify` and the lens build, and by nothing else (AGENTS.md, architectural
commitment 1). This lists every module that builds a provider, so a new one fails here until the founder allows it."""
from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "trinity_local"
_DISPATCH = {"make_provider", "CLIProvider", "CodexProvider", "create_message"}
INVENTORY = {
    "providers.py": "defines the providers",
    "council_runner.py": "council members and the chairman",
    "verify.py": "verify's reader panel",
    "lens.py": "the lens build, through its one function _ask",
}


def _dispatch_refs(source: str) -> set[str]:
    """Any reference counts, not only a direct call: a module can bind make_provider to a local name first."""
    found = set()
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Name):
            names = [n.id]
        elif isinstance(n, ast.Attribute):
            names = [n.attr]
        elif isinstance(n, ast.ImportFrom):
            names = [a.name for a in n.names]
        else:
            continue
        found |= {m for m in names if m in _DISPATCH}
    return found


def test_the_detector_sees_a_dispatch():
    assert _dispatch_refs("from .providers import make_provider\n") == {"make_provider"}
    assert _dispatch_refs("factory = provider_factory or P.make_provider\n") == {"make_provider"}
    assert _dispatch_refs("await session.create_message(messages=m)\n") == {"create_message"}
    assert _dispatch_refs("import json\nprovider = config.providers['claude']\n") == set()


def test_no_new_llm_call_site():
    scanned, found = 0, set()
    for p in sorted(SRC.rglob("*.py")):
        scanned += 1
        if _dispatch_refs(p.read_text(encoding="utf-8")):
            found.add(p.relative_to(SRC).as_posix())
    assert scanned > 40, scanned
    assert not found - set(INVENTORY), (f"a new LLM call site: {sorted(found - set(INVENTORY))}. Only councils, "
                                        "verify and the lens build may call a large model (AGENTS.md, commitment 1).")
    assert set(INVENTORY) <= found, f"listed but no longer calling a model, drop them: {set(INVENTORY) - found}"
