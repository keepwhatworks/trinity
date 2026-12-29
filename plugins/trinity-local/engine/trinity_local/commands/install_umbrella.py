"""`trinity-local install`: sets Trinity up in every CLI it finds, then prints the check.

The pieces keep their own names (`install-mcp`, `uninstall`); this verb is the entry point.
"""
from __future__ import annotations

import argparse
import json

from ..config import trinity_command



_INSTALL_VERBS: list[tuple[str, str]] = [
    # `install` itself does the setup; these are the pieces it is made of, plus
    # the optional extras. One plain line each.
    ("install-mcp", "Register Trinity's MCP server in Claude Code, Codex, agy and Cursor (install runs this)."),
    ("uninstall", "Lists what Trinity added to your agents; `uninstall --yes` takes it out. The program and your data stay."),
]


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "install",
        help="Set Trinity up for Claude Code, Codex and agy (registers it in each, then "
             "checks). --check only reports. To remove it again: uninstall.",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="Read-only: for Claude Code, Codex and agy, show whether each is installed, "
             "signed in and registered, how many transcript files it has, and which "
             "model each council seat runs. Changes nothing.",
    )
    parser.add_argument("--json", dest="as_json", action="store_true",
                        help="With --check: print the report as JSON.")
    parser.set_defaults(handler=handle_install_umbrella)


def handle_install_umbrella(args: argparse.Namespace) -> int:
    """`install` sets Trinity up for Claude Code, Codex and agy: registers the MCP
    server in each, seeds a config for a new user, and prints the check.
    `--check` only reports (setup_check.py). The optional verbs are listed last."""
    if getattr(args, "check", False):
        from ..setup_check import format_check, run_check
        report = run_check()
        print(json.dumps(report, indent=2) if getattr(args, "as_json", False) else format_check(report))
        return 0
    # No flag: do the setup. Register Trinity in every CLI's MCP config (the same
    # writer as install-mcp, idempotent, backs up before writing), seed a config
    # for a brand-new user, then show the read-only check of what is now true.
    from ..setup_check import ensure_new_user_config, format_check, replace_gone_gemini, run_check
    from .install import handle_install_mcp, missing_chosen_config
    refused = handle_install_mcp(argparse.Namespace(scope="user"))
    if missing_chosen_config():
        return refused
    # The site's install command may carry TRINITY_CHANNEL; stored locally, nothing is sent here.
    try:
        import os as _os

        from ..telemetry import remember_channel
        remember_channel(_os.environ.get("TRINITY_CHANNEL"))
    except Exception:
        pass
    note = ensure_new_user_config() or replace_gone_gemini()
    if note:
        print(note)
    print()
    print(format_check({**run_check(), "after_install": True}))
    print()
    print("Optional (run by name):")
    for name, summary in _INSTALL_VERBS[1:]:
        print(f"  trinity-local {name:<18} {summary}")
    print()
    print(("Setup is not finished: see \"NOT registered\" above. " if refused else "")
          + f"Check again any time (it changes nothing): `{trinity_command()} install --check`.")
    # The founder lock is "on by default, off with one command"; the one command has to be
    # visible at the moment the default takes effect, not only on the privacy page.
    from ..telemetry import sends_events, telemetry_destination
    if not sends_events():
        print("Anonymous telemetry is off; it stays off.")
    elif not telemetry_destination():
        print("Anonymous telemetry is on, but this build has no telemetry key, so it sends nothing.")
    else:
        print(
            "Anonymous telemetry is on: a few categorical labels per council and one first-use "
            "event, never prompt content. See the bytes: `trinity-local telemetry-show --wire`. "
            "Turn it off: `trinity-local telemetry-disable`."
        )
    return 1 if refused else 0        # a CLI that got nothing is a failed install, for a script too
