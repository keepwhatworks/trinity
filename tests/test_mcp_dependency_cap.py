"""mcp 2.0 (2026-07-28) removed the low-level Server decorators Trinity's MCP
server uses; every install path that resolved `mcp>=1.0` after that date got a
server that crashed on start. Every path must carry pyproject's capped spec,
and status must refuse an installed 2.x even though it imports."""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _spec() -> str:
    # tomllib is 3.11+; at module level it failed collection on CI's 3.10 job, which stopped the whole run
    # (public CI, 2026-10-16). The 3.11 and 3.12 jobs read the spec.
    tomllib = pytest.importorskip("tomllib")
    deps = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["dependencies"]
    return next(d.split("#")[0].strip() for d in deps if re.match(r"mcp\b", d))


def test_pyproject_caps_mcp_below_2():
    assert re.search(r"<\s*2\b", _spec()), f"mcp must be capped below 2; got {_spec()!r}"


def test_every_install_path_uses_the_same_spec():
    spec = _spec()
    for rel in ("plugins/trinity-local/bin/trinity-mcp", "src/trinity_local/health_checks.py"):
        text = (REPO / rel).read_text()
        found = set(re.findall(r"mcp>=[0-9.]+(?:,<[0-9.]+)?", text))
        assert found == {spec}, f"{rel} installs {sorted(found)}; pyproject says {spec!r}"


def test_the_package_imports_nothing_else_from_outside():
    """`mcp` (and pydantic, which it brings) is all an install needs. An embedding library would bring back a
    600 MB download and a warning to go with it (removed 2026-12-22)."""
    outside = {}
    for path in sorted((REPO / "src").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module] if isinstance(node, ast.ImportFrom) and not node.level else [])
            for name in {n.split(".")[0] for n in names} - (sys.stdlib_module_names | {"tomllib"}) - {"trinity_local"}:
                outside.setdefault(name, path.name)
    assert set(outside) == {"mcp", "pydantic"}, outside


@pytest.mark.parametrize("uv", [True, False])
def test_status_refuses_mcp_2_even_though_it_imports(monkeypatch, uv):
    """The fix reinstalls the release on a uv install; elsewhere it asks this interpreter's pip for the
    capped version, which downgrades an installed 2.x."""
    import shlex

    from trinity_local import health_checks as hc
    from trinity_local.commands import update
    monkeypatch.setattr(update, "_uv_managed", lambda: uv)
    monkeypatch.setattr(hc, "_mcp_version", lambda: "2.3.0")
    r = hc._check_mcp_available()
    assert not r.ok and "2.3.0" in r.detail
    assert shlex.split(r.fix) == (["trinity-local", "update"] if uv
                                  else [sys.executable, "-m", "pip", "install", _spec()])
    monkeypatch.setattr(hc, "_mcp_version", lambda: "1.27.1")
    assert hc._check_mcp_available().ok
