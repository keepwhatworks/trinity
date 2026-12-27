"""conftest.py refuses to start an installed provider from a test (why: see the comment there)."""
from __future__ import annotations

import subprocess
import tempfile

import pytest

from tests import conftest

PROG = "claude"


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """A `claude` on PATH that does not look like a test's fake: the temporary directory is made to be elsewhere."""
    prog = tmp_path / "bin" / "claude"
    prog.parent.mkdir()
    prog.write_text("#!/bin/sh\necho ran\n")
    prog.chmod(0o755)
    monkeypatch.setenv("PATH", str(prog.parent))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "elsewhere"))
    return prog


def test_an_installed_provider_is_refused_and_recorded(installed):
    with pytest.raises(RuntimeError, match="real"):
        subprocess.run([PROG, "-p", "hello"], capture_output=True)
    assert conftest._refused == [str(installed)]
    conftest._refused.clear()          # or this test would fail itself, which is the point


def test_a_subcommand_that_only_reports_may_run(installed):
    assert subprocess.run([PROG, "--version"], capture_output=True, text=True).stdout == "ran\n"


def test_a_fake_in_a_temporary_directory_may_run(installed, monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    assert subprocess.run([PROG, "-p", "hello"], capture_output=True, text=True).stdout == "ran\n"


def test_a_temporary_link_to_an_installed_provider_is_refused(installed, monkeypatch, tmp_path):
    link = tmp_path / "elsewhere" / "claude"
    link.parent.mkdir()
    link.symlink_to(installed)
    monkeypatch.setenv("PATH", str(link.parent))
    assert conftest.real_provider([PROG, "-p", "hello"]) == str(link)
