"""The oldest Python this runs on is said in one place, `requires-python`, and everything that acts on it agrees.

With it as their target, the type check finds a library call that is newer and the lint a syntax that is: eight of eight were
found when they were tried (2026-12-28), one of them missing from the list of names a test had kept by hand. So nothing here
looks at the code itself."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
OLDEST = re.fullmatch(r">=(3\.\d+)", PROJECT["project"]["requires-python"])[1]


def test_the_checkers_look_for_what_is_newer():
    assert PROJECT["tool"]["mypy"]["python_version"] == OLDEST and PROJECT["tool"]["ruff"]["target-version"] == "py" + OLDEST.replace(".", "")
    named = [c.rsplit(" ", 1)[1] for c in PROJECT["project"]["classifiers"] if re.search(r":: 3\.\d+$", c)]
    assert min(named, key=lambda v: int(v[2:])) == OLDEST


@pytest.mark.parametrize("file, says", [
    ("docs/install.sh", r'--python ">=(3\.\d+)"'), ("README.md", r"python-(3\.\d+)%2B"), ("CONTRIBUTING.md", r"Python (3\.\d+)\+"), ("AGENTS.md", r"Python (3\.\d+)\+"),
    ("plugins/trinity-local/README.md", r"needs Python (3\.\d+)"), ("plugins/trinity-local/bin/trinity-mcp", r"(?:Python |down to python)(3\.\d+)(?:\+| or newer)"),
    ("internal/sync_public.sh", r"command -v python(3\.\d+)"), (".github/workflows/checks.yml", r"uv venv --clear --python (3\.\d+)"),
    (".github/workflows/test.yml", r'python-version: \["(3\.\d+)"'), (".github/workflows/test.yml", r"requires-python >=(3\.\d+)")])
def test_every_file_that_names_it_agrees(file, says):
    path = REPO / file
    if not path.exists():
        pytest.skip("not part of the public copy")
    found = re.findall(says, path.read_text(encoding="utf-8"))
    assert found and set(found) == {OLDEST}, f"{file} says {found}, and requires-python {OLDEST}"


def test_the_plugins_launcher_takes_no_older_one():
    text = (REPO / "plugins/trinity-local/bin/trinity-mcp").read_text(encoding="utf-8")
    assert set(re.findall(r"version_info (?:>=|<) \(3, (\d+)\)", text)) == {OLDEST[2:]}
    named = re.search(r"for c in ([^;]+) python3;", text)[1].split()
    assert min(named, key=lambda name: tuple(map(int, name.removeprefix("python").split(".")))) == f"python{OLDEST}"


def test_every_situation_is_played_on_it():
    jobs = (REPO / ".github/workflows/test.yml").read_text(encoding="utf-8")
    assert re.search(r'every-run:.*?python-version: "(3\.\d+)"', jobs, re.S)[1] == OLDEST
