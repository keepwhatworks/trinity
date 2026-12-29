#!/usr/bin/env python3
"""The ready-made checks, with one command here and in CI: types (mypy --strict), common faults (ruff), shell (shellcheck).

    python scripts/lint.py

The versions are pinned in pyproject.toml ([lint]), so a new release of a checker turns nothing red by itself. A checker that
is not installed beside this Python is fetched for the run with uv; when that fails too, this fails: it never skips."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SHELL = ["docs/install.sh", "plugins/trinity-local/bin/trinity-mcp"]


def _pins() -> dict[str, str]:
    extra = re.search(r"^lint = \[(.*?)\]", (REPO / "pyproject.toml").read_text(encoding="utf-8"), re.S | re.M)
    return dict(re.findall(r'"([\w-]+)==([\w.]+)"', extra[1])) if extra else {}


def _command(tool: str, package: str, pins: dict[str, str]) -> list[str]:
    beside = Path(sys.executable).parent / tool
    if beside.exists():
        return [str(beside)]
    if uv := shutil.which("uv"):
        return [uv, "tool", "run", "--quiet", "--from", f"{package}=={pins[package]}", tool]
    raise SystemExit(f"scripts/lint.py: {tool} is not installed: python -m pip install -e '.[lint]'")


def main() -> int:
    pins = _pins()
    jobs = {
        "types": [*_command("mypy", "mypy", pins), "--python-executable", sys.executable],
        "common faults": [*_command("ruff", "ruff", pins), "check"],
        "shell": [*_command("shellcheck", "shellcheck-py", pins), "--shell=sh", "--severity=warning", *SHELL],
    }
    running = {name: subprocess.Popen(cmd, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for name, cmd in jobs.items()}
    failed = []
    for name, p in running.items():
        said = p.communicate()[0].strip()
        print(f"{'ok ' if p.returncode == 0 else 'RED'} {name}: {said.splitlines()[-1] if said else 'nothing to say'}")
        if p.returncode:
            failed.append(name)
            print(said)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
