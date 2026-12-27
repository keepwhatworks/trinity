"""`trinity-local update`: re-run the one-line installer, which installs the newest release
and registers it again. A developer checkout is left to git."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "update", help="Install the newest release by re-running the one-line installer.")
    parser.add_argument("--check", action="store_true",
                        help="Print the command instead of running it.")
    parser.set_defaults(handler=handle_update)


def _uv_managed() -> bool:
    """True when this interpreter is a `uv tool install` environment (uv writes
    a receipt into the tool's environment, wherever UV_TOOL_DIR put it)."""
    return (Path(sys.prefix) / "uv-receipt.toml").exists()


def _download_then_run(command: str) -> str:
    """`curl … | sh` ends with the status of `sh`, which is 0 when curl sent it nothing: an update that never
    happened reported success. The same two halves, one after the other."""
    fetch, _, shell = command.rpartition(" | ")
    return f'script="$({fetch})" && [ -n "$script" ] && printf \'%s\\n\' "$script" | {shell}'


def handle_update(args: SimpleNamespace) -> int:
    from ..facts import INSTALL_COMMAND
    if _uv_managed():
        if getattr(args, "check", False):
            print(f"This install is managed by uv. Update by re-running: {INSTALL_COMMAND}")
            return 0
        code = subprocess.run(["sh", "-c", _download_then_run(INSTALL_COMMAND)], check=False).returncode
        if code:
            print("The update did not finish. `trinity-local --version` says which version is installed now.", file=sys.stderr)
        return code
    # Installs made by the old git-clone installer (~/.trinity/code) end up here too.
    print("This copy of Trinity was not installed by the one-line installer, so `update` cannot "
          f"change it.\n  Installed from a git clone? Install once more: {INSTALL_COMMAND}\n"
          "  Working in a checkout? Update it with git.", file=sys.stderr)
    return 1
