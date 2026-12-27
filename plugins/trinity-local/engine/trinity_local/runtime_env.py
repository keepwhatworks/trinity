from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import children


def project_venv_root(python_executable: str | None = None) -> Path:
    executable = Path(python_executable or sys.executable)
    return executable.expanduser().parent.parent.resolve()


def project_venv_bin(python_executable: str | None = None) -> Path:
    return project_venv_root(python_executable) / "bin"


def runtime_bin_paths(python_executable: str | None = None) -> list[str]:
    candidates = [
        str(project_venv_bin(python_executable)),
        str((Path.home() / ".local" / "bin").expanduser()),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    unique: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate and candidate not in seen:
            seen.add(candidate)
            unique.append(candidate)
    return unique


def build_runtime_env(
    env: dict[str, str] | None = None,
    *,
    python_executable: str | None = None,
) -> dict[str, str]:
    merged = dict(os.environ if env is None else env)
    current_path = merged.get("PATH", "")
    parts = runtime_bin_paths(python_executable)
    if current_path:
        parts.append(current_path)
    merged["PATH"] = ":".join(part for part in parts if part)
    # Some entry points (a launchd job, some editors) are
    # spawned with a minimal env that omits TERM. Provider CLIs like
    # Gemini sniff TERM to decide color support and print
    # "Warning: 256-color support not detected" when it's missing. Use
    # setdefault so anything the caller already set wins.
    merged.setdefault("TERM", "xterm-256color")
    return merged


def which_on_runtime_path(
    binary: str, *, python_executable: str | None = None
) -> str | None:
    """Resolve ``binary`` against the SAME enriched PATH ``run_with_runtime_env``
    executes with (the venv bin, ``~/.local/bin``, ``/opt/homebrew/bin``,
    ``/usr/local/bin``, then the inherited PATH).

    Use this — NOT a bare ``shutil.which`` — for any "is this provider
    dispatchable?" check, so the gate matches the execution. A bare
    ``shutil.which`` rejects a provider that IS installed and runnable: e.g. a
    Homebrew CLI under a GUI-launched IDE (Cursor/VS Code desktop) whose MCP
    server inherits a stripped PATH lacking ``/opt/homebrew/bin``. The injection
    that lets the execution find it is then defeated by the stricter gate, so the
    council can't dispatch to a provider the user actually has.
    """
    import shutil

    return shutil.which(
        binary, path=build_runtime_env(python_executable=python_executable).get("PATH")
    )


def run_with_runtime_env(
    args: list[str],
    *,
    cwd: Path | str | None = None,
    timeout: float | None = None,
    capture_output: bool = True,
    text: bool = True,
    check: bool = False,
    input: str | None = None,
    env: dict[str, str] | None = None,
    python_executable: str | None = None,
) -> subprocess.CompletedProcess[Any]:
    """Run a provider CLI non-interactively, in its own session, with stdin closed.

    In its own session (setsid) so it has NO controlling terminal. On 2026-11-15 a signed-out
    agy found the MCP server's terminal, opened /dev/tty for an interactive login, and being in
    a background process group got SIGTTIN, which stopped the whole group: the server and every
    member, so run_council sat silent until its 1800 s timeout. With no terminal the same agy
    fails at once ("not logged in and no controlling terminal"). stdin is closed unless `input`
    is given: an inherited stdin is the MCP server's protocol stream.

    Its own session also means no signal of ours reaches it, so it starts through `children.run`, which
    kills it on a timeout, on any other exception and when the run is stopped. council_16373a1d8ada7d0d chose
    plain subprocess.run after three custom versions each had an escape; it could not stop a member on Ctrl-C,
    because members run on worker threads and only the main thread gets KeyboardInterrupt. Codex runs its tools
    in process groups of their own: it is asked to end first (SIGTERM), and one it leaves behind is not
    reached. Invalid UTF-8 in a CLI's output is replaced rather than raised."""
    resolved_cwd = str(cwd) if isinstance(cwd, Path) else cwd
    pipe = subprocess.PIPE if capture_output else None
    done = children.run(
        args,
        input=input,
        timeout=timeout,
        cwd=resolved_cwd,
        stdout=pipe,
        stderr=pipe,
        text=text,
        errors="replace" if text else None,
        env=build_runtime_env(env, python_executable=python_executable),
    )
    if check:
        done.check_returncode()
    return done

