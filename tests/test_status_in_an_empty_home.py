"""`trinity-local status` runs as a real process in an empty home, the first thing a new user sees."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    return tmp_path


def _trinity_local(*args, isolated_home: Path, **extra_env):
    """Run `trinity-local ...` with the test-isolated TRINITY_HOME."""
    env = {
        **os.environ,
        "TRINITY_HOME": str(isolated_home),
        "PYTHONPATH": f"{REPO_ROOT}:{REPO_ROOT / 'src'}",
        **extra_env,
    }
    return subprocess.run(
        [sys.executable, "-m", "trinity_local.main", *args],
        capture_output=True, text=True, env=env, timeout=60,
    )


def test_status_runs_on_fresh_home(isolated_home):
    """A fresh TRINITY_HOME should not crash status (which absorbed the
    former doctor command's pre-flight checks). The command might return
    non-zero if optional providers are missing but must NOT crash or
    produce malformed output."""
    result = _trinity_local("status", isolated_home=isolated_home)
    assert result.returncode in (0, 1, 2), (
        f"status crashed with unexpected exit code {result.returncode}: "
        f"{result.stderr!r}"
    )
    # Status' output should include the health header + at least one
    # adapter/memory row — proves the harness ran.
    assert "trinity" in result.stdout.lower() or "trinity" in result.stderr.lower()
    assert "health" in result.stdout.lower(), (
        "status output should carry the doctor-collapsed health header"
    )
