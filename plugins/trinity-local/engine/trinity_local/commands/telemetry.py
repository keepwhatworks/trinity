"""Handlers for telemetry settings and inspection."""
from __future__ import annotations

import argparse
import json

from ..telemetry import (
    disable_telemetry,
    enable_telemetry,
    TelemetrySettings,
    load_telemetry_settings,
    reset_share_install_id,
    sends_events,
    telemetry_destination,
)


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    show = subparsers.add_parser("telemetry-show", help="Show telemetry settings and where events go")
    show.add_argument("--wire", action="store_true",
                      help="Show the exact bytes of each event, with example values, and what stays local")
    show.set_defaults(handler=handle_telemetry_show)

    enable = subparsers.add_parser("telemetry-enable", help="Enable anonymous telemetry sharing")
    enable.add_argument("--without-usage-events", action="store_true")
    enable.set_defaults(handler=handle_telemetry_enable)

    disable = subparsers.add_parser("telemetry-disable", help="Disable anonymous telemetry sharing")
    disable.set_defaults(handler=handle_telemetry_disable)

    reset = subparsers.add_parser("telemetry-reset-id", help="Reset the anonymous share install id")
    reset.set_defaults(handler=handle_telemetry_reset_id)


def handle_telemetry_show(args: argparse.Namespace) -> None:
    settings = load_telemetry_settings()
    if getattr(args, "wire", False):
        _print_wire(settings)
        return
    print(json.dumps({"settings": settings.to_dict(), "destination": telemetry_destination()}, indent=2))


def _print_wire(settings: TelemetrySettings) -> None:
    """The literal outbound payload, beside the things that never leave.

    A privacy guarantee nobody can inspect is a promise, not a property. This
    prints the exact JSON a council_complete would put on the wire — and, just
    as importantly, names what is NOT in it, because the reassuring half of the
    contract is the absence.
    """
    from ..telemetry import DISCLOSED_EVENT_PARAMS, GA4_ENDPOINT, wire_body

    install_id = settings.share_install_id or "share_example"
    council = {"task_type": "coding", "winner": "claude", "member_count": 3, "mode": "parallel"}
    first_use = {"activation_source": settings.activation_source or "none", "surface": "council"}
    print(f"Trinity sends two events, each a POST to {GA4_ENDPOINT} with this body, byte for byte.")
    print("The values are examples" + ("; the client_id is the one this install sends this month.\n" if settings.share_install_id else
                                      ", the client_id too: this install makes its id with its first event.\n"))
    print("After each council:")
    print(wire_body(install_id, "council_complete", {**council, "prompt": "STRIPPED", "lens_tension": "STRIPPED"}).decode())
    print("\nOnce per install, at the first council or verify:")
    print(wire_body(install_id, "activation", first_use).decode())
    print(f"\nThe allowlist, the only params any event may carry:\n  {', '.join(sorted(DISCLOSED_EVENT_PARAMS))}")
    print("\nThe council example was given a `prompt` and a `lens_tension` too. They are not in the body: anything")
    print("the allowlist does not name is dropped at the one place events are built.\n")
    print("What is in neither event (Trinity has no server; a council, a verify and `trinity-local lens` send what they")
    print("need to the labs you signed in to, and to nobody else):")
    for line in ("your prompts and every word of your transcripts",
                 "your lens and core.md",
                 "council answers, chairman synthesis, and disagreement text",
                 "file paths, project names, host names",
                 "the local install id itself — only a hash of it and the current month ships"):
        print(f"  · {line}")
    print("\nThe outbound id changes every month, and two months' ids have nothing in common. Google's server")
    print("sees the network address a request comes from, as any website does; Trinity puts none in the event.")
    state = "OFF" if not sends_events(settings) else "ON" if telemetry_destination() else \
        "ON, but this build has no analytics key, so it sends nothing"
    print(f"\nSharing is currently: {state}"
          "   (trinity-local telemetry-disable turns it off; "
          "telemetry-reset-id starts a new anonymous id)")


def handle_telemetry_enable(args: argparse.Namespace) -> None:
    settings = enable_telemetry(share_usage_events=not args.without_usage_events)
    print(json.dumps({"settings": settings.to_dict()}, indent=2))


def handle_telemetry_disable(_args: argparse.Namespace) -> None:
    settings = disable_telemetry()
    print(json.dumps({"settings": settings.to_dict()}, indent=2))


def handle_telemetry_reset_id(_args: argparse.Namespace) -> None:
    settings = reset_share_install_id()
    print(json.dumps({"settings": settings.to_dict()}, indent=2))
