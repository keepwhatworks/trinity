"""Handler for the status command — one-shot system summary + health check.

`status` absorbed the role of the (former) `doctor` command pre-launch: it
runs the same provider / MCP-dep / dir-writable pre-flight checks via
`trinity_local.health_checks.run_doctor()` and prints a one-line health verdict
at the top of the human-readable output. JSON callers get the full report
under `"health"`. The standalone `doctor` CLI was retired in favor of this
single "tell me about Trinity" surface.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any, TYPE_CHECKING

from ..adapters import check_all_adapters
from ..config import trinity_command, trinity_home
from ..health_checks import ABSENT_BUT_READY, READY_BUT_OFF, format_one_line, has_history, home_is_readable, run_doctor
from ..utils import counted

if TYPE_CHECKING:
    from ..health_checks import DoctorReport


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser("status", help="What is set up, what is missing, and the next command to run")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output as JSON")
    parser.set_defaults(handler=handle_status)


# The soft checks a first-run rung subsumes. Each of these is CORRECT on its
# own; together on an empty home they are five answers to "what do I do first".
_COLD_START_CHECKS = frozenset({"prompts_seeded", "lens_built", "core_distilled"})


def _verify_stats() -> dict[str, Any] | None:
    """The verify run log's summary (verify.run_stats), or None when nothing was measured yet
    (the human line and the JSON stay silent alike, verify codex). Never raises."""
    try:
        from ..verify import run_stats
        vs = run_stats()
        return vs if vs and vs["measured_tests"] else None
    except Exception:
        return None


def verify_line(vs: dict[str, Any]) -> str:
    return (f"  Verify:    {vs['vacuous']} of {counted(vs['measured_tests'], 'green test')} across {counted(vs['runs'], 'logged run')} still passed with "
            "the change reverted" + (", so they do not show what it changed (they check what was true before it too, do not use the changed code, or "
                                     "load an installed copy)" if vs["vacuous"] else ""))


def _first_run_rung(health: DoctorReport, council_count: int, total_transcripts: int) -> dict[str, Any] | None:
    """One next command for a fresh install, or None once the install has history.

    Fresh = no council has ever run AND the lens has never been built. The rung
    depends on whether the harness dirs already hold transcripts: with history,
    the deep build is the whole cold start in one command; with none, there is
    nothing to mine yet and the honest first step is a council, which needs
    nothing. Returns None (no rung, no suppression) the moment either signal
    shows the install is no longer fresh, so a used install never sees this.
    """
    try:
        lens_missing = any(c.name == "lens_built" and c.ok and "not built" in c.detail for c in health.checks)
    except Exception:
        return None
    if council_count > 0 or not lens_missing or any(c.name == "config_loadable" and not c.ok for c in health.checks):
        return None
    ready = [c.name.partition(":")[2] for c in health.checks if c.name.startswith("provider:") and c.ok]
    if len(ready) < 2:   # one runs, and compares nothing
        off = [c.name.partition(":")[2] for c in health.checks
               if c.name.startswith("provider_off:") and c.detail.endswith(READY_BUT_OFF)]
        if off:
            return {"detail": f"First run. A council needs two labs to see where they split, and config.json leaves out {' and '.join(off)}.",
                    "fix": f"{trinity_command()} config " + " ".join(f"--set providers.{p}.enabled=true" for p in off)}
        gone = next((c for c in health.checks if c.name.startswith("provider:") and "no longer serves" in c.detail), None)
        if gone:
            return {"detail": f"First run. {gone.detail}, so that lab answers nothing yet.", "fix": gone.fix}
        absent = [c.name.partition(":")[2] for c in health.checks if c.detail.endswith(ABSENT_BUT_READY)]
        if absent:
            return {"detail": f"First run. A council needs two labs to see where they split, and config.json has no entry for {' or '.join(absent)}, "
                              "installed and signed in here.",
                    "fix": f"{trinity_command()} install --check   # says where such an entry is, to copy"}
        return {
            "detail": ("First run. " + ("One CLI is ready, so a council would be one voice; sign in to a second to see where"
                       " they split." if ready else "None of Claude Code, Codex and agy is signed in yet; a council needs one,"
                       " and two to see where they split.")),
            "fix": f"{trinity_command()} install --check   # the install or sign-in command for each",
        }
    # One rung, and it is a council: it needs no history and is what Trinity leads with. The
    # transcripts branch used to send a first-time user to `lens --deep`, 10 to 100 chairman
    # calls, before they had seen a single council.
    later = (f" Afterwards, `{trinity_command()} lens` builds your lens from the prompts in your {counted(total_transcripts, 'transcript file')}."
             if total_transcripts > 0 and has_history() else
             f" Once you have some history, `{trinity_command()} lens` builds your lens from it.")
    return {
        "detail": "First run. Start with a council; it needs no history." + later,
        "fix": ("type /trinity in Claude Code   # or: " if "claude" in ready and _has_skill() else "")
               + f'{trinity_command()} plan "<a question you would ask three models>"',
    }


def _has_skill() -> bool:
    return (Path.home() / ".claude" / "skills" / "trinity" / "SKILL.md").exists()


def _lens_lines() -> list[str]:
    from ..incremental_ingest import last_full_read
    from ..lens import core_text, council_tensions, lens_built, rewrite_core_advice
    from ..stale_pass import pass_is_due
    from ..state_paths import lens_path
    from ..utils import autoscan_disabled
    lens, built = lens_path(), lens_built()

    def day(seconds: float) -> str:
        return datetime.fromtimestamp(seconds).astimezone().strftime("%Y-%m-%d")

    lines = [f"  Lens:      built {day(lens.stat().st_mtime)} · read it: trinity-local lens-show" if built
             else f"  Lens:      not built (`{trinity_command()} lens`)" if has_history()
             else "  Lens:      not built; there is no history to build it from yet"]
    if core_text():
        lines.append("             its one-paragraph summary, core.md, is what the chairman reads first. It is kept as"
                     f" first written; {rewrite_core_advice()}")
    elif built and not council_tensions():
        lines.append("             it holds no trade-off seen from both sides yet, so councils get nothing from it; "
                     "build it again when you have more history")
    elif built:
        lines.append(f"             core.md, its one-paragraph summary, is missing: `{trinity_command()} lens` writes it")
    read_at = last_full_read()
    if read_at is not None:
        lines.append(f"  History:   last read {day(read_at)}" + (
            "" if not pass_is_due() else "; reading by itself is switched off (TRINITY_AUTOSCAN_DISABLED)" if autoscan_disabled()
            else "; the next council or tool call reads what is new"))
    return lines


def handle_status(args: argparse.Namespace) -> None:
    # Health (absorbed from former `doctor` command).
    health = run_doctor()
    if not home_is_readable():          # nothing else can be told before that is put right
        folder = health.checks[0]
        print(json.dumps({"health": health.to_dict()}, indent=2) if args.as_json else
              f"Trinity Local: {format_one_line(health)}\n  ✗ {folder.detail}" + (f"\n    └─ run: {folder.fix}" if folder.fix else ""))
        return

    # Adapters
    adapters = check_all_adapters()
    total_transcripts = sum(a.transcript_count for a in adapters)

    # State dir
    home = trinity_home()

    # Council outcomes
    from ..council_runtime import council_count as councils_run
    council_count = councils_run() if (home / "council_outcomes").exists() else 0

    if args.as_json:
        payload: dict[str, Any] = {
            "trinity_home": str(home),
            "health": health.to_dict(),
            "adapters": {
                # signed in, not only installed, and it prints its version
                "ready": sum(c.ok for c in health.checks if c.name.startswith("provider:")),
                "installed": sum(a.installed for a in adapters),
                "total": len(adapters),
                "total_transcripts": total_transcripts,
                "details": [a.to_dict() for a in adapters],
            },
            "councils": council_count,
            "first_run": _first_run_rung(health, council_count, total_transcripts),
            "verify_runs": _verify_stats(),
        }
        print(json.dumps(payload, indent=2))
        return

    # Human-readable output
    print("┌─────────────────────────────────────────┐")
    print("│         Trinity Local — Status           │")
    print("└─────────────────────────────────────────┘")
    print()

    # Health (one-line verdict from doctor checks). Full per-check
    # detail surfaces on health failure via `--json` or by calling
    # run_doctor() / format_human() directly.
    first_run = _first_run_rung(health, council_count, total_transcripts)
    # The header must count the ⚠ lines actually printed beneath it (test_status
    # pins that invariant). When the first-run rung subsumes the cold-start checks,
    # the header is computed over the checks that stay visible, and says so.
    if first_run:
        from ..health_checks import DoctorReport
        shown = DoctorReport(checks=[c for c in health.checks if not c.ok or c.name not in _COLD_START_CHECKS])
        print(f"  Health:    {format_one_line(shown)} · first run")
    else:
        print(f"  Health:    {format_one_line(health)}")
    # A soft check passes but carries a fix, so the one-line verdict above says "all green"; each is
    # printed here, or nobody would learn of it.
    # FIRST RUN COLLAPSE. On an empty home every soft check fires at once and a
    # brand-new user sees five ⚠ lines pointing at five different commands, with
    # the one meant to be "the one-command cold start" listed last (verified on
    # a real curl|bash install into a throwaway HOME, 2026-08-31). A ladder has
    # exactly one next rung. While the install is fresh, print that rung and
    # suppress the cold-start checks it subsumes; everything unrelated (telemetry
    # destination, reclaimable dirs, skill freshness) still prints.
    if first_run:
        print(f"             ▶ {first_run['detail']}")
        print(f"               └─ run: {first_run['fix']}")
    for c in health.checks:
        if first_run and c.name in _COLD_START_CHECKS and c.ok:
            continue
        # A FAILED check is the one thing this screen exists to show, and it printed none:
        # "red, 6 checks failing" with nothing named (coherence review 2026-10-15).
        if not c.ok:
            print(f"             ✗ {c.detail}")
            if c.fix:
                print(f"               └─ run: {c.fix}")
        elif c.fix:
            print(f"             ⚠ {c.detail}")
            print(f"               └─ run: {c.fix}")
    print()

    # Adapters
    # A provider skipped for quota must SAY so here; a council that quietly
    # consulted two of three models is the silent-degradation shape (2026-09-02).
    try:
        from ..provider_quota import exhausted as _walls
        for _w in _walls().values():
            print(f"  Quota:     ⚠ {_w.describe()} — skipped until then; other providers unaffected")
    except Exception:
        pass
    # Cowork (Claude Desktop) is optional: listed only once it is there, so a CLI-only
    # user is not shown a red mark for an app they never meant to install.
    adapters = [a for a in adapters if a.provider != "cowork" or a.installed or a.transcript_count]
    print(f"  Adapters:  {sum(a.installed for a in adapters)}/{len(adapters)} installed, {counted(total_transcripts, 'transcript')} in total")
    for a in adapters:
        icon = "❌" if not a.installed else "⚠️ " if a.error else "✅"
        ver = f" ({a.version})" if a.version else f" ({a.error})" if a.installed and a.error else ""
        count = f" · {counted(a.transcript_count, 'file')}" if a.transcript_root else ""
        print(f"    {icon} {a.provider}{ver}{count}")
    print()

    print(f"  Councils:  {council_count}")
    print()

    for line in _lens_lines():
        print(line)
    print()
    vs = _verify_stats()
    if vs:
        print(verify_line(vs))
    print()

    # State location
    print(f"  State:     {home}")
    print()


