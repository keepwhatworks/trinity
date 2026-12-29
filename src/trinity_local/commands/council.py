"""`trinity-local plan`: run a council and print its verdict."""
from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from pathlib import Path
from types import FrameType
from typing import Any

from .. import children
from ..config import default_council_members, default_primary_provider, load_config, trinity_command
from ..council_runner import run_council
from ..council_runtime import NoVerdict, create_prompt_bundle, save_prompt_bundle, without_verdict
from ..council_schema import CouncilOutcome, normalize_provider_slug, who_took_part
from ..council_status import load_council_status, write_council_status
from ..notifications import open_path
from ..providers import chair_order
from ..utils import in_words, stable_id
from .helpers import read_text_file


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    # The verb is the PRE-DECISION gate (`verify` is the pre-deploy one). `council` and
    # `council-launch` are its old names and stay as aliases: they are in scripts.
    parser = subparsers.add_parser(
        "plan",
        aliases=["council", "council-launch"],
        help="Before you commit to a plan: Claude, Codex and Gemini answer on their own; you get the decision, what would change it, and where they split.",
    )
    # The question goes positionally, as `status` and the README write it; --task stays for
    # scripts. `status` printed `council "<question>"` while --task was required, so the one
    # command a fresh user was shown exited 2 (coherence review 2026-10-15).
    parser.add_argument("task_positional", nargs="?", metavar="QUESTION",
                        help="The question, plan or design to put to the council")
    parser.add_argument("--task", default=None, help="Same as QUESTION")
    parser.add_argument("--goal", default="Find the strongest answer.")
    parser.add_argument("--instructions", default="Prefer the strongest answer for the user's current task.")
    parser.add_argument("--context-file", default=None)
    parser.add_argument("--project-hint", default="")
    # Default = the enabled subset of the canonical providers, so a one-CLI user does not fire
    # a broken three-way council.
    parser.add_argument("--members", nargs="+", default=None,
                        help="Labs to ask. One you leave out gets nothing, as chairman neither, unless --primary-provider "
                             "or your settings name it.")
    parser.add_argument(
        "--primary-provider",
        default=None,
        help="Chairman/synthesizer provider. If omitted: config.json's default_primary_provider, else the first member of Claude, Codex, the rest.",
    )
    parser.add_argument("--cwd", default=".")
    parser.add_argument("--open-browser", action="store_true", help="Open the council's page when it is done")
    parser.set_defaults(handler=handle_council_launch)


def handle_council_launch(args: argparse.Namespace) -> int | dict[str, Any]:
    task_text = getattr(args, "task", None) or getattr(args, "task_positional", None) or ""
    if not task_text.strip():
        print(f'trinity-local plan: give the question, e.g. {trinity_command()} plan "Should we ship '
              'the cache now or after the migration?"', file=sys.stderr)
        return 2
    cwd = Path(args.cwd).expanduser().resolve()
    if not cwd.is_dir():        # said once, here: every lab would fail to start in it, each in its own words
        print(f"trinity-local plan: --cwd {args.cwd} is not a folder", file=sys.stderr)
        return 2
    config = load_config(args.config)
    # One seat each, by its slug: `gemini` twice, or beside `antigravity`, paid for the same answer twice.
    members = list(dict.fromkeys(normalize_provider_slug(m) for m in args.members or default_council_members(args.config)))
    metadata = {"members": members}
    if args.project_hint:
        metadata["project_hint"] = args.project_hint
    bundle = create_prompt_bundle(
        task_cluster_id=stable_id("cluster", args.project_hint, task_text[:400]),
        task_text=task_text,
        context_excerpt=read_text_file(args.context_file),
        goal=args.goal,
        comparison_instructions=args.instructions,
        origin_provider="plan",
        metadata=metadata,
    )
    save_prompt_bundle(bundle)
    if on_start := getattr(args, "on_start", None):
        on_start(bundle.bundle_id)
    primary_provider = (normalize_provider_slug(args.primary_provider) or default_primary_provider(config, args.members and members)
                        or next(iter(chair_order([m for m in members if config and (c := config.providers.get(m)) and c.enabled] or members)), ""))

    def _record_end(status: str, error: str, council_id: str = bundle.bundle_id) -> None:
        # Under the key the run state uses. A failure was once not written here, so an MCP council's record kept saying "running" for up to 30 minutes.
        write_council_status(
            bundle.bundle_id, status=status, task_text=bundle.task_text, bundle_id=bundle.bundle_id,
            council_id=council_id, error=error,
            metadata={"kind": "council", "members": members, "cwd": str(cwd)},
        )

    def _on_signal(signum: int, _frame: FrameType | None) -> None:
        # The record first: ending the members takes up to two seconds, and a second signal may come. A record that
        # cannot be written must not leave three paid CLIs running.
        try:
            if (load_council_status(bundle.bundle_id) or {}).get("status") != "completed":      # its verdict is saved
                _record_end("canceled", f"Council stopped ({signal.Signals(signum).name}).")
        finally:
            children.stop_all()
        raise SystemExit(128 + signum)

    # Signal handlers can only be installed from the main thread; the MCP server runs the
    # council on a worker thread and stops that call's programs when the host cancels it.
    on_main = threading.current_thread() is threading.main_thread()
    previous = {}
    if on_main:
        previous = {s: children.on_signal(s, _on_signal) for s in children.stop_signals()}
    try:
        result = run_council(
            config=config,
            bundle=bundle,
            member_providers=members,
            primary_provider=primary_provider,
            cwd=cwd,
        )
    except Exception as exc:
        # A council without a verdict is found by its own id too: that is the one its result carries.
        no_verdict = exc.outcome if isinstance(exc, NoVerdict) else None
        _record_end("canceled" if children.CURRENT.get().stopped else "failed", str(exc),
                    **({"council_id": no_verdict.council_run_id} if no_verdict is not None else {}))
        if getattr(args, "quiet", False):    # the MCP server reports it
            raise
        print(f"trinity-local plan: the council failed: {in_words(exc)}", file=sys.stderr)
        if no_verdict is not None:  # what the labs said was paid for; without a page this is where to read it
            for m in no_verdict.member_results:
                print(f"\n== {m.provider} ==\n{m.output_text}")
            if no_verdict.synthesis_output:
                print(f"\n== the chairman ==\n{no_verdict.synthesis_output}")
        return 1
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)

    page = result.review_path
    opened = bool(page and args.open_browser and open_path(page))
    # A person at a terminal gets the verdict here, then is offered the page; a program reading
    # the JSON below is never blocked on input.
    if sys.stdout.isatty():
        print(format_verdict(result.outcome))
        if page and not opened and sys.stdin.isatty():
            try:
                answer = input("\nOpen the result in your browser? [Y/n] ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                answer = "n"
            if answer in ("", "y", "yes"):
                opened = open_path(page)
    payload = {
        "review_path": str(page) if page else None,
        "opened": opened,
        "council_run_id": result.outcome.council_run_id,
    }
    if not sys.stdout.isatty():     # a pipe or an agent's shell gets the verdict here; a terminal has it above
        label = getattr(result.outcome, "routing_label", None)
        payload |= {k: getattr(label, k, None) for k in ("decision", "flip_condition", "first_check", "agreed_claims",
                                                         "disagreed_claims")} | who_took_part(result.outcome)
        payload["winner"] = getattr(result.outcome, "winner_provider", None)
        if not payload["decision"]:         # then his own words are the verdict
            payload["chairman_said"] = without_verdict(getattr(result.outcome, "synthesis_output", None) or "")      # his block holds a command that was refused, too
    if not getattr(args, "quiet", False):
        print(json.dumps(payload, indent=2))
    return payload


def format_verdict(outcome: CouncilOutcome) -> str:
    """The council's answer as a terminal reader wants it: the decision, what would change
    it, where the labs split, and which of them gave no answer. `plan`'s help promised the first
    three and printed only file paths (coherence review 2026-10-15)."""
    label = getattr(outcome, "routing_label", None)

    def get(k: str, d: object = None) -> Any:
        return getattr(label, k, d) if label else d

    lines = ["", "Decision: " + (get("decision") or "(the chairman gave none; see the council's page)")]
    if notice := who_took_part(outcome).get("degraded_notice"):
        lines.append(notice)
    if flip := get("flip_condition"):
        lines.append("What would change it: " + flip)
    from ..council_page import first_check_lines
    if first := first_check_lines(get("first_check")):
        lines += ["Look at this first:", *("  " + x for x in first)]
    splits = list(get("disagreed_claims") or [])
    if splits:
        lines.append("Where they split:")
        for d in splits[:5]:
            lines.append("  - " + (d.get("claim", "") if isinstance(d, dict) else str(d)))
    return "\n".join(lines)
