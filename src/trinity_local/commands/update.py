"""`trinity-local update`: re-run the one-line installer, which installs the newest release
and registers it again. A developer checkout is left to git."""
from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "update", help="Install the newest release by re-running the one-line installer.")
    parser.add_argument("--check", action="store_true",
                        help="Print the command instead of running it.")
    parser.set_defaults(handler=handle_update)


def _uv_managed() -> bool:
    """True when this interpreter is a `uv tool install` environment (uv writes
    a receipt into the tool's environment, wherever UV_TOOL_DIR put it)."""
    return (Path(sys.prefix) / "uv-receipt.toml").exists()


def uv_places() -> dict[str, str]:
    """Where uv put this program and its command, when that is not the usual place, or not where uv would look for them
    now. A terminal opened later may not say so, and one that names another place is no better: uv then finds no such
    program, or installs a second one beside it."""
    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    commands = os.environ.get("UV_TOOL_BIN_DIR") or os.environ.get("XDG_BIN_HOME") or (data.parent / "bin" if os.environ.get("XDG_DATA_HOME") else home / ".local" / "bin")
    places = {"UV_TOOL_DIR": (Path(sys.prefix).parent, home / ".local" / "share" / "uv" / "tools", os.environ.get("UV_TOOL_DIR") or data / "uv" / "tools"),
              "UV_TOOL_BIN_DIR": (_command_folder(), home / ".local" / "bin", commands)}
    return {name: str(here) for name, (here, usual, now) in places.items()
            if here and not here.resolve() == usual.resolve() == Path(now).expanduser().resolve()}


def _command_folder() -> Path | None:
    """The folder of `trinity-local`, from uv's own receipt."""
    try:
        listed = tomllib.loads((Path(sys.prefix) / "uv-receipt.toml").read_text(encoding="utf-8"))["tool"]["entrypoints"]
        return next(Path(entry["install-path"]).parent for entry in listed if entry["name"] == "trinity-local")
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None


def in_its_place(command: str) -> str:
    """A command of uv's, or the installer, told where this program is."""
    before, bar, last = command.rpartition(" | ")
    return f"{before}{bar}{''.join(f'{name}={shlex.quote(place)} ' for name, place in uv_places().items())}{last}"


def _download_then_run(command: str) -> str:
    """`curl … | sh` ends with the status of `sh`, which is 0 when curl sent it nothing: an update that never
    happened reported success. The same two halves, one after the other."""
    fetch, _, shell = command.rpartition(" | ")
    return f'script="$({fetch})" && [ -n "$script" ] && printf \'%s\\n\' "$script" | {shell}'


def handle_update(args: argparse.Namespace) -> int:
    from ..facts import INSTALL_COMMAND
    if _uv_managed():
        if getattr(args, "check", False):
            print(f"This install is managed by uv. Update by re-running: {in_its_place(INSTALL_COMMAND)}")
            return 0
        code = subprocess.run(["sh", "-c", _download_then_run(INSTALL_COMMAND)], check=False,  # noqa: TID251 -- the installer asks at the terminal
                              env={**os.environ, **uv_places()}).returncode
        if code:
            print("The update did not finish. `trinity-local --version` says which version is installed now.", file=sys.stderr)
        return code
    # Installs made by the old git-clone installer (~/.trinity/code) end up here too.
    print("This copy of Trinity was not installed by the one-line installer, so `update` cannot "
          f"change it.\n  Installed from a git clone? Install once more: {INSTALL_COMMAND}\n"
          "  Working in a checkout? Update it with git.", file=sys.stderr)
    return 1
