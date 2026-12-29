"""`lens` builds your lens; `lens-show` prints it. What a lens is, and how it is built: ../lens.py."""
from __future__ import annotations

import argparse
import json
import sys

from ..config import trinity_command
from ..lens import PROMPTS, REPLIES, LensError, build_lens, held, rewrite_core_advice
from ..state_paths import lens_path


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    build = subparsers.add_parser(
        "lens", aliases=["lens-build", "lens-setup"],
        help="Build your lens (~/.trinity/memories/lens.md): the trade-offs you keep making, "
             "read from your own prompts.")
    build.add_argument("--sample-size", type=_at_least_one, default=PROMPTS, metavar="N",
                       help=f"How many of your prompts to read for decisions (default {PROMPTS}). Up to {REPLIES} of your "
                            "replies to models are read for corrections, each with the start of the answer before it; "
                            "one prompt can be in both.")
    build.set_defaults(handler=handle_lens)
    subparsers.add_parser("lens-show", help="Print your lens.").set_defaults(handler=handle_lens_show)


def _at_least_one(text: str) -> int:
    n = int(text)
    if n < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return n


def handle_lens(args: argparse.Namespace) -> int:
    from ..stale_pass import run_stale_pass
    from ..utils import autoscan_disabled
    if not autoscan_disabled():
        print("[lens] reading new transcripts", file=sys.stderr, flush=True)
        done = run_stale_pass(wait_s=120)
        if done is None:
            print("[lens] another Trinity is still reading them; building from what is stored so far",
                  file=sys.stderr)
        elif done.deadline_hit:
            print("[lens] there were too many to read in five minutes, so this lens comes from part of your history. "
                  "The rest is read next time: run this again for a lens from more of it.", file=sys.stderr)
    try:
        built = build_lens(prompts=args.sample_size)
    except LensError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        print(f"\n→ Your lens was not built: {exc}.", file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, **built}, indent=2))
    print("\n→ Your lens is built. Read it with `trinity-local lens-show`"
          + ("; every council's chairman reads a short part of it." if built["tensions"] else "."), file=sys.stderr)
    if built["core"] == "kept":
        print(f"  Its one-paragraph summary was kept as it is; {rewrite_core_advice()}.", file=sys.stderr)
    if built["core"] == "failed":
        print("  Its one-paragraph summary (core.md) was not written: no model gave one that could be used. "
              f"Run `{trinity_command()} lens` again to retry.", file=sys.stderr)
    if built["core"] == "waiting":
        print("  It holds no trade-off seen from both sides yet, so councils get nothing from it and its one-paragraph "
              "summary waits. Build it again when you have more history.", file=sys.stderr)
    return 0


def handle_lens_show(_args: argparse.Namespace) -> int:
    try:
        text = held(lens_path())
    except LensError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(text or f"There is no lens yet. Build it with `{trinity_command()} lens`.", file=None if text else sys.stderr)
    return 0 if text else 1
