from __future__ import annotations

import os
from pathlib import Path

from .config import trinity_home


def _store_cap() -> int | None:
    """Optional per-store retention cap — the newest-N `*.json` to keep in the
    prompt_bundles store. DEFAULT OFF:
    `TRINITY_STORE_CAP` unset (or non-positive/non-int) → None → no pruning, so
    the write path is byte-identical to today. Set it to a positive int to keep
    only the newest N records per capped store. The canonical
    `council_outcomes/` ledger is NEVER capped (routing/consolidate read all of
    it); nor is anything else — only the callers that opt in via
    `prune_store_to_cap` are affected."""
    raw = os.environ.get("TRINITY_STORE_CAP", "").strip()
    if not raw:
        return None
    try:
        cap = int(raw)
    except ValueError:
        return None
    return cap if cap > 0 else None


def prune_store_to_cap(directory: Path) -> int:
    """Keep only the newest `TRINITY_STORE_CAP` `*.json` files in `directory`
    (by mtime), deleting the rest. No-op — and zero filesystem reads — when the
    cap is unset (the default), so armed-off is byte-identical. Never raises:
    retention is a maintenance side effect and must never crash the write it
    piggybacks on. Returns the count pruned."""
    cap = _store_cap()
    if cap is None:
        return 0
    entries: list[tuple[float, Path]] = []
    try:
        for path in directory.glob("*.json"):
            try:
                entries.append((path.stat().st_mtime, path))
            except OSError:
                continue
    except OSError:
        return 0
    if len(entries) <= cap:
        return 0
    entries.sort(reverse=True)  # newest first — the just-written record is kept
    pruned = 0
    for _, path in entries[cap:]:
        try:
            path.unlink()
            pruned += 1
        except OSError:
            pass
    return pruned


# v1 schema lock. Bump only when the on-disk layout changes in a way that
# requires a migration; adding a folder does not.
SCHEMA_VERSION = "1"


def made(folder: Path) -> Path:
    """`folder`, made when it is not there. Everything that writes a file asks for its folder here, and the functions
    below only say where a thing is: looking makes nothing.

    The state folder itself is made for this account only: it holds prompts, diffs and council texts. One an earlier
    version made readable for others is closed; a TRINITY_HOME the user set up is theirs."""
    home = trinity_home()
    if folder == home or home in folder.parents:
        if not os.path.isdir(home):     # `Path.is_dir` raises under a folder that may not be searched, up to Python 3.13
            home.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            if not os.environ.get("TRINITY_HOME") and os.name == "posix" and not home.is_symlink() and home.stat().st_mode & 0o077:
                home.chmod(0o700)
            if not os.path.exists(home / "SCHEMA_VERSION"):
                (home / "SCHEMA_VERSION").write_text(SCHEMA_VERSION + "\n", encoding="utf-8")
        except OSError:
            pass
    # Also in a TRINITY_HOME others may look into: what is in here is what the user typed.
    folder.mkdir(parents=True, exist_ok=True, mode=0o700 if home in folder.parents else 0o777)
    return folder


def _here_or(path: Path, before: Path) -> Path:
    """`path`, or where it was before launch when only that is there."""
    return before if not os.path.exists(path) and os.path.exists(before) else path


def prompt_bundles_dir() -> Path:
    return trinity_home() / "prompt_bundles"


def council_outcomes_dir() -> Path:
    return trinity_home() / "council_outcomes"


def review_pages_dir() -> Path:
    return trinity_home() / "review_pages"


def council_status_dir() -> Path:
    # The run-state JSON. The name is from the launchpad (removed 2026-12-22) and stays so a council running across an
    # upgrade is still found.
    return trinity_home() / "portal_pages" / "status"


def council_status_json_path(status_token: str) -> Path:
    return council_status_dir() / f"council_status_{status_token}.json"


def telemetry_settings_dir() -> Path:
    return trinity_home() / "settings"


def analytics_dir() -> Path:
    return trinity_home() / "analytics"


def concerns_path() -> Path:
    """verify's local ledger of reader concerns (council_4d1588a7251a43c5). It holds diff text and the readers'
    own words, so it sits beside council_outcomes/, never in analytics/ (counts only), and is never uploaded."""
    return trinity_home() / "verify_concerns.jsonl"


def conversations_provider_dir(provider: str) -> Path:
    """Web chats the browser extension saved under ``~/.trinity/conversations/<provider>/``
    before it was removed (2026-12-22). Ingest still reads them (``watch_runtime``); nothing
    writes here: absence means there are none."""
    return trinity_home() / "conversations" / provider


def prompts_dir() -> Path:
    """The prompts the user typed and the cursors of what has been read (prompt_store.py)."""
    return _here_or(trinity_home() / "prompts", trinity_home() / "memory")


def memories_dir() -> Path:
    return trinity_home() / "memories"


def lens_path() -> Path:
    return _here_or(memories_dir() / "lens.md", trinity_home() / "me.md")


def core_path() -> Path:
    """The lens in one paragraph. A council's chairman reads it first."""
    return trinity_home() / "core.md"


def prompt_nodes_path() -> Path:
    return prompts_dir() / "prompt_nodes.jsonl"


def ingest_cursors_path() -> Path:
    return prompts_dir() / "cursors.json"


def neutral_dispatch_dir() -> Path:
    """An empty directory for DATA-PRODUCING provider dispatches (res_090).

    A `claude -p` spawned with cwd inside the project inherits that project's
    Claude Code context: its CLAUDE.md, its memory files, and its git history.
    Measured 2026-08-24 on an open-ended prompt — the same shape distill sends —
    the subprocess opened its answer with a model-disclosure header taken from a
    founder instruction meant for interactive REPLIES, and recited recent commit
    messages as if they were its own knowledge. From a neutral cwd it did
    neither.

    That is fine for a council answering a question about the repo and wrong for
    a stage whose output becomes a stored artifact: `core.md` is supposed to
    distil the FOUNDER, not the working notes of whoever last committed.

    An earlier probe concluded the opposite and was invalid: it used a prompt
    that dictated the exact output ("reply with exactly this"), which suppresses
    the formatting behaviour under test. Open-ended prompts are the control.
    """
    return made(trinity_home() / "dispatch_neutral")
