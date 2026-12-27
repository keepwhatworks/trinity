"""`trinity-local plan`: run a council and print its verdict."""
from __future__ import annotations

import json
import signal
import sys
import threading
from pathlib import Path

from .. import children
from ..config import default_council_members, default_primary_provider, load_config
from ..council_runner import run_council
from ..council_runtime import NoVerdict, create_prompt_bundle, save_prompt_bundle
from ..council_schema import normalize_provider_slug
from ..council_status import write_council_status
from ..notifications import open_path
from ..providers import chair_order
from ..utils import for_terminal, stable_id
from .helpers import read_text_file


def register(subparsers):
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


def handle_council_launch(args):
    task_text = getattr(args, "task", None) or getattr(args, "task_positional", None)
    if not task_text:
        print('trinity-local plan: give the question, e.g. trinity-local plan "Should we ship '
              'the cache now or after the migration?"', file=sys.stderr)
        return 2
    try:
        config = load_config(args.config)
    except ValueError as exc:       # not JSON, or not an object: the message names the file
        if getattr(args, "quiet", False):
            raise
        print(f"trinity-local plan: {exc}", file=sys.stderr)
        return 2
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
    cwd = Path(args.cwd).expanduser().resolve()
    primary_provider = (normalize_provider_slug(args.primary_provider) or default_primary_provider(config, args.members and members)
                        or next(iter(chair_order([m for m in members if config and (c := config.providers.get(m)) and c.enabled] or members)), ""))

    def _record_end(status: str, error: str, council_id: str = bundle.bundle_id) -> None:
        # Under the key the run state uses. A failure was once not written here, so an MCP council's record kept saying "running" for up to 30 minutes.
        write_council_status(
            bundle.bundle_id, status=status, task_text=bundle.task_text, bundle_id=bundle.bundle_id,
            council_id=council_id, error=error,
            metadata={"kind": "council", "members": members, "cwd": str(cwd)},
        )

    def _on_signal(signum, _frame):  # type: ignore[no-untyped-def]
        # The record first: ending the members takes up to two seconds, and a second signal may come. A record that
        # cannot be written must not leave three paid CLIs running.
        try:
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
        no_verdict = isinstance(exc, NoVerdict)
        _record_end("canceled" if children.CURRENT.get().stopped else "failed", str(exc),
                    **({"council_id": exc.outcome.council_run_id} if no_verdict else {}))
        if getattr(args, "quiet", False):    # the MCP server reports it
            raise
        print(f"trinity-local plan: the council failed. {type(exc).__name__}: {exc}", file=sys.stderr)
        if no_verdict:              # what the labs said was paid for; without a page this is where to read it
            for m in exc.outcome.member_results:
                print(for_terminal(f"\n== {m.provider} ==\n{m.output_text}"))
            if exc.outcome.synthesis_output:
                print(for_terminal(f"\n== the chairman ==\n{exc.outcome.synthesis_output}"))
        return 1
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)

    page = result.review_path
    opened = bool(page and args.open_browser and open_path(page))
    # A person at a terminal gets the verdict here, then is offered the page; a program reading
    # the JSON below is never blocked on input.
    if sys.stdout.isatty():
        print(for_terminal(format_verdict(result.outcome)))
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
                                                         "disagreed_claims")}
    if not getattr(args, "quiet", False):
        print(json.dumps(payload, indent=2))
    return payload


def format_verdict(outcome) -> str:
    """The council's answer as a terminal reader wants it: the decision, what would change
    it, and where the labs split. `plan`'s help promised exactly this and printed only file
    paths (coherence review 2026-10-15)."""
    label = getattr(outcome, "routing_label", None)
    get = (lambda k, d=None: getattr(label, k, d) if label else d)
    lines = ["", "Decision: " + (get("decision") or "(the chairman gave none; see the council's page)")]
    if get("flip_condition"):
        lines.append("What would change it: " + get("flip_condition"))
    from ..council_page import first_check_lines
    if first := first_check_lines(get("first_check")):
        lines += ["Look at this first:", *("  " + x for x in first)]
    splits = list(get("disagreed_claims") or [])
    if splits:
        lines.append("Where they split:")
        for d in splits[:5]:
            lines.append("  - " + (d.get("claim", "") if isinstance(d, dict) else str(d)))
    lost = [f for f in ((getattr(outcome, "metadata", None) or {}).get("member_failures") or [])
            if isinstance(f, dict)]
    if lost:
        lines.append("Lost: " + ", ".join(f"{f.get('provider')} ({f.get('reason')})" for f in lost))
    return "\n".join(lines)
