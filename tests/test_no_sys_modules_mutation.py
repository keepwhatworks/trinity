"""No test replaces a module other tests already imported.

`importlib.reload(m)`, `del sys.modules[m]` and `sys.modules.pop(m)` leave every test file that imported a class from `m`
holding the old one. Its patches then land on a class nothing uses. On 2026-12-22 a reload of `trinity_local.providers`
ran before a test that fakes `BaseProvider._run_command`: the fake did nothing, and the test sent real councils to
claude, codex and agy for six minutes. To read an import-time setting, start a fresh interpreter instead
(tests/test_provider_timeout_override.py). conftest.py also refuses a real provider from any test.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

TESTS = Path(__file__).parent
# Each reloads one embedding module that no other test patches; both leave with the embedding code.

def _is_sys_modules(node: ast.AST) -> bool:
    return ast.unparse(node) == "sys.modules"


def replaced_modules(source: str) -> list[int]:
    """Line numbers where `source` reloads a module or takes one out of sys.modules."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Delete):
            if any(isinstance(t, ast.Subscript) and _is_sys_modules(t.value) for t in node.targets):
                lines.append(node.lineno)
        elif isinstance(node, ast.Call):
            f = node.func
            if ast.unparse(f) in ("importlib.reload", "reload"):
                lines.append(node.lineno)
            elif isinstance(f, ast.Attribute) and f.attr in ("pop", "clear", "popitem") and _is_sys_modules(f.value):
                lines.append(node.lineno)
    return lines


def test_no_test_replaces_a_shared_module():
    found = {p.name: replaced_modules(p.read_text(encoding="utf-8")) for p in sorted(TESTS.glob("test_*.py"))}
    found = {name: lines for name, lines in found.items() if lines}
    assert not found, found


@pytest.mark.parametrize("line", ["importlib.reload(m)", "del sys.modules['m']", "sys.modules.pop('m', None)",
                                  "sys.modules.clear()"])
def test_the_scan_finds_each_way_to_replace_one(line):
    assert replaced_modules(f"import importlib, sys\ndef f(m):\n    {line}\n") == [3]


def test_a_scoped_stand_in_is_allowed():
    assert replaced_modules("import sys\ndef f(monkeypatch):\n    monkeypatch.setitem(sys.modules, 'm', object())\n") == []
