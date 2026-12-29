"""`import-export PATH` reads a downloaded ChatGPT, Claude.ai or Gemini export into the prompt
store; `export` zips the lens for backup.

The kind of export is read off its content: a `conversations.json` whose entries hold `mapping`
is ChatGPT's, one with `chat_messages` is Claude.ai's, and a `MyActivity.html` is Gemini's from
Google Takeout. A folder is searched for all three. Re-importing adds only what is new.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterator
from itertools import islice
from pathlib import Path
from typing import Any, TYPE_CHECKING

from ..config import trinity_command
from ..utils import counted, in_words

if TYPE_CHECKING:
    from ..session_schema import SessionRecord


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "import-export",
        help="Bulk-import a Takeout / web-export at any path. Auto-detects ChatGPT / Claude.ai / Gemini-Takeout (#148).",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=None,
        help="File OR directory containing the export. For a directory, recursively probes for known export files. Same as --path.",
    )
    parser.add_argument(
        "--path",
        dest="path_flag",
        default=None,
        help="Alias for the positional path arg.",
    )
    parser.add_argument(
        "--source", default=None,
        choices=["claude_ai", "chatgpt", "gemini_takeout"],
        help="Force a specific parser instead of auto-detecting. Useful when probe heuristics get it wrong.",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Probe + print detection result without ingesting. Useful for debugging which parser would run.",
    )
    parser.add_argument(
        "--limit", type=int, default=None,
        help="Max sessions per detected source (default: all).",
    )
    parser.add_argument(
        "--progress", action="store_true",
        help=(
            "Print a line to stderr after every 100 sessions "
            "(default off; the JSON result is on stdout)."
        ),
    )
    parser.set_defaults(handler=handle_import_export)

    ex = subparsers.add_parser(
        "export",
        help="Zip your lens (memories/, me/, core.md) for backup. Your prompts are left out because they are large, and "
             "its answer says which folders they are in. Copy those yourself: a CLI deletes its old transcripts, so for many "
             "prompts Trinity holds the only copy. Restore by unzipping into Trinity's folder.",
    )
    ex.add_argument(
        "--out", default=None,
        help="Output zip path (default: ./trinity-lens-export-<UTC timestamp>.zip).",
    )
    ex.set_defaults(handler=handle_export)


def detect_exports(root: Path) -> list[dict[str, Any]]:
    """Probe ``root`` for known export shapes.

    Returns a list of ``{source, path, hint}`` dicts describing each
    detected export. Multiple may be returned when a directory contains
    several Takeout extracts (e.g., zip1 + zip2). Empty list when
    nothing matches — caller surfaces a "no exports found" hint.

    Detection precedence (when ambiguous, both are returned):
    1. Claude.ai: ``conversations.json`` whose first element has
       ``chat_messages`` key
    2. ChatGPT: ``conversations.json`` whose first element has
       ``mapping`` key
    3. Gemini: ``MyActivity.html`` under ``My Activity/Gemini Apps/``
       (full Takeout layout) or directly at root
    """
    detected: list[dict[str, Any]] = []

    if root.is_file():
        kind = _detect_single_file(root)
        if kind:
            detected.append({"source": kind, "path": str(root), "hint": "explicit file"})
        return detected

    # Directory walk — bounded depth so we don't traverse the user's
    # whole home dir if they pass /. Cap at 6 levels (enough for
    # nested Takeout zips: Takeout/My Activity/Gemini Apps/MyActivity.html)
    for path in _bounded_walk(root, max_depth=6):
        if path.is_file():
            kind = _detect_single_file(path)
            if kind:
                detected.append({"source": kind, "path": str(path), "hint": str(path.relative_to(root))})

    return detected


def _detect_single_file(path: Path) -> str | None:
    """Return the export kind for a single file, or None if unknown."""
    name = path.name.lower()
    if name == "conversations.json":
        return _detect_conversations_json(path)
    if name == "myactivity.html" or "myactivity" in name and name.endswith(".html"):
        return "gemini_takeout"
    return None


def _detect_conversations_json(path: Path) -> str | None:
    """conversations.json is used by both ChatGPT and Claude.ai exports
    — distinguish by inspecting first element's keys."""
    try:
        with path.open("r", encoding="utf-8") as fh:
            head = fh.read(8192)  # enough to see first conversation's keys
    except (OSError, UnicodeDecodeError):
        # A non-UTF8 file named conversations.json (a coincidental name, a
        # corrupt export) is not a valid export — skip it, don't crash the whole
        # auto-detect walk on it (UnicodeDecodeError is a ValueError, NOT an
        # OSError — guard_shape_not_just_parse).
        return None
    # Cheap structural check: look for distinguishing keys in the
    # first ~8KB. Both exports start with `[{...`; we just need to see
    # which key shows up first.
    chatgpt_pos = head.find('"mapping"')
    claude_pos = head.find('"chat_messages"')
    if chatgpt_pos >= 0 and (claude_pos < 0 or chatgpt_pos < claude_pos):
        return "chatgpt"
    if claude_pos >= 0:
        return "claude_ai"
    return None


def _bounded_walk(root: Path, *, max_depth: int) -> Iterator[Path]:
    """rglob with depth cap. Skips common noise dirs."""
    skip_names = {".git", "node_modules", "__pycache__", ".venv", "dist", "build"}
    base_depth = len(root.parts)
    try:
        for item in root.rglob("*"):
            try:
                depth = len(item.parts) - base_depth
            except ValueError:
                continue
            if depth > max_depth:
                continue
            if any(part in skip_names for part in item.parts):
                continue
            yield item
    except (OSError, PermissionError):
        return


def _parse_for_source(source: str, path: Path) -> Iterator[SessionRecord]:
    """Dispatch to the right parser from ingest.py based on detected source."""
    from ..ingest import parse_chatgpt_export, parse_claude_ai_export, parse_gemini_takeout_html

    if source == "claude_ai":
        return parse_claude_ai_export(path)
    if source == "chatgpt":
        return parse_chatgpt_export(path)
    if source == "gemini_takeout":
        return parse_gemini_takeout_html(path)
    raise ValueError(f"unknown source: {source}")


def _zero_yield_warnings(
    detected: list[dict[str, Any]],
    per_source_counts: dict[str, int],
    limit: int | None,
    prompts_indexed: int = 0,
) -> list[dict[str, Any]]:
    """Honest-degradation (#238) warnings for zero-yield imports.

    Two shapes produce the "green while degenerate" trap where ``ok: true`` +
    all-zero totals reads as a successful import when nothing actually landed:

    1. DETECTED-but-empty — the filename / structure signature matched yet the
       source parsed to 0 sessions (an empty-activity export, or vendor HTML
       drift the parser doesn't recognize). One warning per 0-seen source.
    2. PARSED-but-nothing-staged — sessions parse fine (seen > 0) but 0 prompts
       index: every thread is already in the index (a re-import), or the
       threads carry no user turns to stage. Found by the 360-loop live probe
       2026-07-02: this shape previously returned bare zeros with NO warning,
       the exact silent dead-end shape 1 was built to prevent.

    Suppressed entirely when ``limit <= 0`` (a 0/negative ``--limit``
    legitimately yields nothing, so a 0-count there is expected, not a
    degradation).
    """
    if limit is not None and limit <= 0:
        return []
    warnings: list[dict[str, Any]] = []
    for source, seen in per_source_counts.items():
        if seen:
            continue
        warnings.append({
            "source": source,
            "paths": [e["path"] for e in detected if e["source"] == source],
            "message": (
                f"Detected a {source} export but extracted 0 sessions — the "
                "file may have no activity, or its structure isn't one this "
                "parser recognizes. Nothing was imported for this source. Try "
                "--source to force a parser, or confirm the export isn't empty."
            ),
        })
    total_seen = sum(per_source_counts.values())
    if total_seen > 0 and prompts_indexed == 0:
        warnings.append({
            "source": "all",
            "message": (
                f"Parsed {counted(total_seen, 'session')} but indexed 0 prompts — "
                "either everything here is already in the index (a re-import "
                "adds nothing new), or there are no prompts of yours in it that "
                "Trinity keeps: it leaves out what a program or a test sends, such "
                "as \"Reply with exactly: ...\". Nothing new was imported."
            ),
        })
    return warnings


def handle_import_export(args: argparse.Namespace) -> None:
    path_arg = args.path or getattr(args, "path_flag", None)
    if not path_arg:
        print(json.dumps({"ok": False, "error": "path is required (pass as positional or --path)"}, indent=2))
        raise SystemExit(2)
    root = Path(path_arg).expanduser().resolve()
    if not root.exists():
        print(json.dumps({"ok": False, "error": f"path not found: {root}"}, indent=2))
        raise SystemExit(1)

    # Detection phase
    if args.source:
        # User forced a parser — skip auto-detect, treat path as
        # explicit input to that parser
        detected = [{"source": args.source, "path": str(root), "hint": "forced via --source"}]
    else:
        detected = detect_exports(root)

    if not detected:
        print(json.dumps({
            "ok": False,
            "error": "no exports detected",
            "hint": (
                "Expected: a file conversations.json (ChatGPT or Claude.ai), "
                "or a Gemini Takeout extract containing My Activity/Gemini "
                "Apps/MyActivity.html. Pass --source to force a parser if "
                "auto-detect gets it wrong."
            ),
            "path": str(root),
        }, indent=2))
        raise SystemExit(1)

    if args.dry_run:
        print(json.dumps({
            "ok": True,
            "mode": "dry-run",
            "detected": detected,
        }, indent=2))
        return

    from ..incremental_ingest import store_turns
    from ..ingest import iter_prompt_turns
    from ..prompt_store import stored_prompts

    known = stored_prompts()
    seen: dict[str, int] = {}
    prompts_indexed = sessions_indexed = 0
    for entry in detected:
        source = entry["source"]
        seen.setdefault(source, 0)
        sessions = _parse_for_source(source, Path(entry["path"]))
        for session in sessions if args.limit is None else islice(sessions, max(args.limit - seen[source], 0)):
            seen[source] += 1
            added, _ = store_turns(iter_prompt_turns(session), known)
            prompts_indexed += added
            sessions_indexed += bool(added)
            if args.progress and sum(seen.values()) % 100 == 0:
                print(f"  read {counted(sum(seen.values()), 'session')}, {counted(prompts_indexed, 'new prompt')}", file=sys.stderr, flush=True)

    result: dict[str, Any] = {
        "ok": True,
        "detected": detected,
        "per_source_sessions_seen": seen,
        "totals": {
            "sessions_seen": sum(seen.values()),
            "sessions_indexed": sessions_indexed,
            "prompts_indexed": prompts_indexed,
        },
    }
    if prompts_indexed > 0:
        result["next_steps"] = [
            f"{trinity_command()} lens         — build your lens from your history",
            f"{trinity_command()} lens-show    — read it",
        ]
    warnings = _zero_yield_warnings(detected, seen, args.limit, prompts_indexed)
    if warnings:
        result["warnings"] = warnings
    print(json.dumps(result, indent=2))


def _write_zip(files: list[tuple[Path, str]], out: Path | None) -> tuple[Path, int]:
    """Write the archive beside its place and move it there whole: a run that fails leaves an earlier backup as it
    was. Only the user may read it. Without `out` it gets a name nobody has yet, also when two runs start at once.
    Returns where it is and how much it holds."""
    import os
    import tempfile
    import zipfile
    from ..utils import now_iso

    fd, tmp = tempfile.mkstemp(dir=out.parent if out else Path.cwd(), prefix=".trinity-export-")      # 0600
    try:
        with os.fdopen(fd, "wb") as f, zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
            for path, name in files:        # a file from before 1980 gets the first date a zip can hold
                z.write(path, name)
            held = sum(info.file_size for info in z.infolist())
        name, n = f"trinity-lens-export-{now_iso().replace(':', '').replace('+0000', 'Z')}", 1
        while out is None:
            place = Path.cwd() / (f"{name}.zip" if n == 1 else f"{name}-{n}.zip")
            try:
                os.close(os.open(place, os.O_CREAT | os.O_EXCL, 0o600))
                out = place
            except FileExistsError:
                n += 1
        os.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return out, held


def _no_place_for_a_zip(out: Path) -> str | None:
    """A file that is there and no archive was not made by an earlier export. `backup.zip` was a link to core.md, and the
    user's portrait became the archive of itself."""
    import zipfile
    if not out.exists() or out.is_file() and (out.stat().st_size == 0 or zipfile.is_zipfile(out)):
        return None
    return f"{out} is there and is no zip archive, so it was left as it is; give --out another name"


def handle_export(args: argparse.Namespace) -> int:
    """Zip what is made from the prompts, not the prompts themselves (`help` above says why)."""
    from ..config import trinity_home
    from ..state_paths import prompts_dir

    home = trinity_home()
    folders, single_files = ["memories", "me"], ["core.md", *(["me.md"] if (home / "me.md").is_file() else [])]      # the lens, before launch
    real = home.resolve()
    found = [(f, real / folder) for folder in folders for f in sorted((home / folder).rglob("*"))]
    found += [(home / name, real / name) for name in single_files]
    # A link can lead to the prompts, or to any other file: what is behind it is not the lens.
    links = [f for f, base in found if f.is_file() and not f.resolve().is_relative_to(base)]
    # What a lens that is being written now has not put in its place yet is no part of it.
    files = [(f, f.relative_to(home).as_posix()) for f, _ in found if f.is_file() and f not in links and not re.search(r"\.tmp\.\d+\.\d+$", f.name)]
    out_path, held = None, 0
    if files:
        out = Path(args.out).expanduser().resolve() if args.out else None
        try:
            if out and (wrong := _no_place_for_a_zip(out)):
                print(f"trinity-local export: {wrong}", file=sys.stderr)
                return 1
            out_path, held = _write_zip(files, out)
        except OSError as exc:
            print(f"trinity-local export: could not write the archive ({in_words(exc)})", file=sys.stderr)
            return 1
    prompts = [str(p) for p in (prompts_dir(), home / "conversations") if p.is_dir()]
    print(json.dumps({
        "ok": bool(files),
        "path": str(out_path) if out_path else None,
        "files": len(files),
        "bytes_uncompressed": held,
        "included": sorted({name.partition("/")[0] for _, name in files}),
        "excluded": [f"{prompts_dir().name}/", "conversations/", "council_outcomes/"],
        "copy_these_yourself": prompts,
        "links_left_out": [f.relative_to(home).as_posix() for f in links],
        "restore": f"unzip into {home} (files land under the same relative paths)",
    }, indent=2))
    if not files:
        print(f"  Nothing to export yet, so no file was written. Build the lens first (`{trinity_command()} lens`).", file=sys.stderr)
        return 1
    return 0
