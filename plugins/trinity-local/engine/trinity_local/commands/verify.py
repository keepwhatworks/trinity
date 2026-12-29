"""Handler for the `verify` command — the pre-deploy gate.

    trinity-local verify --diff change.patch --criteria acceptance.json [--context symptom.txt]

Runs the acceptance block's tests in --cwd, gets three blinded reads on its
judgment criteria, applies the rule (STOP / SKIP / READ), prints JSON. The
engine is `trinity_local.verify`; the rule is `trinity_local.verify_rule`.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from ..utils import counted, in_words
from ..verify import DEFAULT_PANEL, FIX_NEEDS_TEST, GUARDS_FILE, allow_guards, verify


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser("verify", help="Before you call a change done: runs your tests while the other labs read the diff blind. STOP (a test is red) or READ (a person still reads)")
    p.add_argument("--diff", help="unified diff of the change (required unless --allow-guards)")
    p.add_argument("--criteria",
                   help="JSON file: a list of {id, kind: test|judgment, statement, command?, blocking}")
    p.add_argument("--context", help="file with the symptom / task the change addresses")
    p.add_argument("--cwd", default=".", help="workdir where test commands run (default: .)")
    p.add_argument("--members", default=",".join(DEFAULT_PANEL), help="comma-separated panel")
    p.add_argument("--exclude-lab", help="the lab that wrote the change (claude, codex or antigravity): it does not read its own "
                        "work. Trinity cannot see who wrote a diff, so without this every lab reads it")
    p.add_argument("--no-panel", action="store_true", help="kernel only")
    p.add_argument("--no-tests", action="store_true",
                   help="skip your test criteria; the repository's trusted guard tests still run "
                        "(TRINITY_VERIFY_GUARDS=0 switches those off)")
    p.add_argument("--quality", action="store_true",
                   help="add the advisory reuse / root-cause / dead-code questions (off by default "
                        "since 2026-10-18; TRINITY_VERIFY_QUALITY=1 does the same)")
    p.add_argument("--no-quality", action="store_true",
                   help="skip those questions, also when TRINITY_VERIFY_QUALITY=1 turned them on")
    p.add_argument("--no-differential", action="store_true",
                   help="skip rerunning green tests with the change reverted (relevance stays declared)")
    p.add_argument("--effort", help="raise the claude/codex readers' effort (low|medium|high|xhigh); never lowers each provider's configured level")
    p.add_argument("--allow-guards", action="store_true",
                   help="trust this repository's .trinity/guards.json as it is now: verify runs those "
                        "guard tests on every call once trusted, unless TRINITY_VERIFY_GUARDS=0 is set; "
                        "other content needs a new --allow-guards. "
                        "Trust covers the commands, not the code they run")
    p.add_argument("--json", action="store_true",
                   help="raw result object instead of the review card (for scripts)")
    p.set_defaults(handler=handle_verify)


def handle_verify(args: argparse.Namespace) -> int:
    if getattr(args, "allow_guards", False):
        if args.diff or args.criteria:      # it would approve the file and never look at the change
            print("refused: --allow-guards stands alone; run verify on the change afterwards", file=sys.stderr)
            return 2
        return _allow_guards(Path(getattr(args, "cwd", ".") or "."))
    if not args.diff or not args.criteria:
        print("refused: --diff and --criteria are required (or --allow-guards alone)", file=sys.stderr)
        return 2
    # As bytes: read as text, a change to a file with CR LF line ends loses them and no longer fits the file.
    diff = Path(args.diff).read_bytes().decode("utf-8", errors="replace")
    try:
        raw = json.loads(Path(args.criteria).read_text(encoding="utf-8"))
    except ValueError as exc:    # not JSON, or not text at all
        print(f"refused: {args.criteria} is not valid JSON: {exc}", file=sys.stderr)
        return 1
    if isinstance(raw, dict):
        raw = raw.get("acceptance", raw.get("criteria"))
    if not isinstance(raw, list) or not raw:
        print("refused: --criteria must be a JSON list with at least one criterion, or an object with an "
              "'acceptance' list", file=sys.stderr)
        return 1
    if not diff.strip():
        print(f"refused: {args.diff} is empty, so there is no change to verify", file=sys.stderr)
        return 1
    context = Path(args.context).read_text(encoding="utf-8", errors="replace") if args.context else ""
    try:
        from ..config import load_config
        # The global --config: a provider switched off there must not get the diff.
        config = load_config(args.config) if getattr(args, "config", None) else None
        out = verify(raw, diff, context, Path(args.cwd),
                     providers=args.members,
                     exclude_lab=args.exclude_lab, run_panel=not args.no_panel,
                     run_tests=not args.no_tests, effort=args.effort, config=config,
                     differential=False if getattr(args, "no_differential", False) else None,
                     quality=False if getattr(args, "no_quality", False) else True if getattr(args, "quality", False) else None)
    except ValueError as exc:
        print(f"refused: {in_words(exc)}", file=sys.stderr)
        return 1
    # getattr, not args.json: argparse always sets this, but programmatic
    # callers build a Namespace by hand and a new flag must not break them.
    # Six tests broke on `args.json` the moment the flag was added, and each
    # one was a caller that never asked for the card.
    if getattr(args, "json", False):
        print(json.dumps(out, indent=2))
    else:
        print(render_card(out))
    return 0 if out["triage"] != "STOP" else 2


def _allow_guards(cwd: Path) -> int:
    """Show the guard commands, then trust exactly this content of the guard file."""
    try:
        guards, sha = allow_guards(cwd)
    except ValueError as exc:
        print(f"refused: {in_words(exc)}", file=sys.stderr)
        return 1
    off = os.environ.get("TRINITY_VERIFY_GUARDS") == "0"
    print(f"Trusted {GUARDS_FILE} (sha256 {sha[:12]}). " + (
        "TRINITY_VERIFY_GUARDS=0 is set here, so verify runs none of them until you unset it:" if off else
        "verify now runs these on every call (TRINITY_VERIFY_GUARDS=0 switches them off):"))
    for g in guards:
        print(f"  {g['id']}: {g['command']}")
    print(f"Any other content of {GUARDS_FILE} needs a new --allow-guards before it runs.")
    # Security review of the guard commit, 2026-10-25: trust pins these commands, never the test
    # files they name, so the user reads that here rather than assuming more.
    print("Trust covers these commands, not the code they run: the test files they name change "
          "with the repository, as any test you run does.")
    return 0


def render_card(out: dict[str, Any]) -> str:
    """What a human reads. The JSON stays behind --json for scripts.

    Council 595c6e34, all three members: "Generic READ output does not justify
    the review burden" and "READ should surface concrete concerns tied to
    code." Until now this command printed the whole result object and the
    reviewers' reasoning was not in it at all -- it survived only as a
    truncated `raw_tail`, so a user was told "a human must read this" and given
    nothing to read.

    NO MANUFACTURED CONCERNS. When nobody doubted anything, this says so
    plainly rather than inventing something to justify the step. An empty card
    is a real answer and the honest one.
    """
    triage = out.get("triage", "?")
    lines = [f"{triage}  —  {out.get('reason', '')}"]

    kernel: dict[str, Any] = out.get("kernel") or {}
    if kernel.get("ran"):
        # None is "no blocking test ran to a result", which printed as green (2026-10-15).
        states: dict[bool | None, str] = {False: "red", True: "green"}
        state = states.get(kernel.get("green"), "no blocking result")
        rel = "" if kernel.get("relevant") else "  (not seen to depend on this change)"
        lines.append(f"  tests: {state}{rel}")
        # Evidence first (arXiv 2610.00972): what was run and what came back, before opinions.
        meas = out.get("differential") or {}
        status = meas.get("status") or {} if meas.get("ran") else {}
        _said = {"detects": "red without the change: it tests it",
                 "no_load": "does not load without the change",
                 "vacuous": "VACUOUS: green without the change too",
                 "not_reproduced": "not checked: the scratch copy did not reproduce its green",
                 "timeout": "not checked: timed out",
                 "not_loaded": "green without the changed files too: it does not use them, or it loads an "
                               "installed copy of the code"}
        for run in kernel.get("runs") or []:
            mark = {True: "ok ", False: "RED"}.get(run.get("green"), "n/a")
            cmd = (run.get("command") or "")
            cmd = cmd if len(cmd) <= 90 else cmd[:87] + "..."
            lines.append(f"    {mark} [{run.get('id')}] {cmd}  ({run.get('seconds', '?')}s)")
            if run.get("could_not_run"):
                lines.append(f"        no result ({run.get('why') or 'it could not run'}), so it vouches for nothing")
            elif run.get("id") in status:
                lines.append(f"        {_said.get(status[run['id']], status[run['id']])}")
        if meas and not meas.get("ran"):
            lines.append(f"  relevance: declared (not measured: {meas.get('reason', '')})")
    else:
        lines.append("  tests: none ran")
    # Unverified: criteria no test runs. They were only read, so a person reads them.
    crit = {c.get("id"): c for c in (out.get("criteria") or [])}
    unverified = out.get("unverified")
    if unverified is None:
        unverified = [cid for cid, c in crit.items() if c.get("kind") == "judgment"]
    # A red test is told above. "Without a test" would say that nothing had looked at it.
    red = {r.get("id") for r in kernel.get("runs") or [] if r.get("green") is False and not r.get("could_not_run")}
    unverified = [cid for cid in unverified if cid not in red]
    if unverified:
        lines.append(f"  unverified: {counted(len(unverified), 'criterion', 'criteria')} without a test seen to depend on this change (read {'this' if len(unverified) == 1 else 'these'}):")
        for cid in unverified:
            lines.append(f"    - [{cid}] {(crit.get(cid) or {}).get('statement', '')}")

    panel = out.get("panel") or {}
    reads = panel.get("reads") or []
    if not reads:
        lines.append("  panel: did not run")
        return "\n".join(lines)

    voted = [r for r in reads if not r.get("error")]
    lost = [r for r in reads if r.get("error")]
    lines.append(f"  panel: {len(voted)} of {counted(len(reads), 'reviewer')} voted"
                 + (f"  ({len(lost)} lost: " + ", ".join(
                     f"{r.get('provider')} {r.get('error')}" for r in lost) + ")" if lost else ""))
    for r in reads:
        if r.get("fallback_from") and not r.get("error"):      # a lost one says so in its own error
            lines.append(f"  {r.get('provider')} read on {r.get('model')} after a usage limit on "
                         f"{r.get('fallback_from')}")
    if panel.get("partial"):
        lines.append(f"  the readers saw only part of the diff: {panel['partial']}")
    if voted and "excluded_lab" in out and not (out["excluded_lab"] or {}).get("lab"):
        lines.append("  no lab was left out. If one of these wrote the change it read its own work: name it with "
                     "--exclude-lab")
    # An objection in a read that does not count (the CLI failed, the vote was cut off) is still worth a look.
    objected = [r for r in lost if r.get("said_fail")]
    for r in objected if voted else []:
        lines.append(f"  {r.get('provider')} said FAIL in a read that does not count. What came back: "
                     f"{(r.get('raw_tail') or '').strip()[-200:]}")
    for r in voted:
        # The prompt asks a reader to say here that the diff talks to reviewers, and it may still vote PASS.
        if all((r.get("votes") or {}).values()) and (r.get("why") or "").strip():
            lines.append(f"  {r.get('lab') or r.get('provider')} passed it and adds: {r['why'].strip()}")

    # concerns, grouped by the criterion they are about
    by_crit: dict[str, Any] = {}
    for r in voted:
        for cid, ok in (r.get("votes") or {}).items():
            if not ok:
                by_crit.setdefault(cid, []).append(r)
    if not voted:
        lines.append("")
        lines.append("  No vote: every read failed, so nothing was approved, and an objection may be lost. What came back:")
        lines += [f"    - {r.get('provider')}: {(r.get('raw_tail') or '').strip()[-200:] or '(nothing)'}" for r in reads]
        return "\n".join(lines)
    if not by_crit:
        lines.append("")
        lines.append("  No counted read raised a concern; the objection above is not counted." if objected else
                     "  No reviewer raised a concern. Nothing here is a substitute for reading "
                     "the change, but nothing was flagged.")
        return "\n".join(lines)

    statements = {c.get("id"): c.get("statement", "") for c in (out.get("criteria") or [])}
    advisory_ids = {c.get("id") for c in (out.get("criteria") or []) if c.get("advisory")}
    lines.append("")
    lines.append(f"  {counted(len(by_crit), 'criterion', 'criteria')} drew a concern. {FIX_NEEDS_TEST}")
    for cid, doubters in by_crit.items():
        lines.append("")
        advisory = "  (advisory: does not change the verdict)" if cid in advisory_ids else ""
        lines.append(f"  [{cid}] {statements.get(cid, '')}{advisory}")
        for r in doubters:
            why = (r.get("why") or "").strip()
            lab = r.get("lab") or r.get("provider")
            loc = (r.get("where") or {}).get(cid)
            if loc:
                lab = f"{lab} at {loc}"
            if why:
                lines.append(f"    - {lab}: {why}")
            else:
                tail = (r.get("raw_tail") or "").strip()
                lines.append(f"    - {lab}: (no reason given)"
                             + (f"  raw: {tail[-120:]}" if tail else ""))
    return "\n".join(lines)
