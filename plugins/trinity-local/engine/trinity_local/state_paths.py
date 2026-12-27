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


def state_dir() -> Path:
    home = trinity_home()
    # Lazily anchor the schema version. Written once; future bumps go through
    # an explicit migration script that updates this file under a transaction.
    _ensure_schema_version(home)
    return home


def _ensure_schema_version(home: Path) -> None:
    schema_path = home / "SCHEMA_VERSION"
    if os.path.exists(schema_path):
        return
    try:
        home.mkdir(parents=True, exist_ok=True)
        schema_path.write_text(SCHEMA_VERSION + "\n", encoding="utf-8")
    except OSError:
        pass


def prompt_bundles_dir() -> Path:
    path = state_dir() / "prompt_bundles"
    path.mkdir(parents=True, exist_ok=True)
    return path


def council_outcomes_dir() -> Path:
    path = state_dir() / "council_outcomes"
    path.mkdir(parents=True, exist_ok=True)
    return path


def review_pages_dir() -> Path:
    path = state_dir() / "review_pages"
    path.mkdir(parents=True, exist_ok=True)
    return path


def portal_pages_dir() -> Path:
    # The run-state JSON lives in portal_pages/status/. The name is from the launchpad
    # (removed 2026-12-22) and stays so a council running across an upgrade is still found.
    path = state_dir() / "portal_pages"
    path.mkdir(parents=True, exist_ok=True)
    return path


def council_status_dir() -> Path:
    path = portal_pages_dir() / "status"
    path.mkdir(parents=True, exist_ok=True)
    return path


def council_status_json_path(status_token: str) -> Path:
    return council_status_dir() / f"council_status_{status_token}.json"


def _rename_legacy_dir(legacy: Path, new: Path) -> None:
    """Best-effort one-time rename of a legacy state dir to its new name.
    Idempotent (no-op when `new` already exists or `legacy` is absent) and NEVER
    mkdir (callers create the dir themselves), so it is safe to run eagerly at
    startup without surfacing empty ghost dirs."""
    if new.exists() or not legacy.exists():
        return
    try:
        legacy.rename(new)
    except OSError:
        # Cross-device / permission edge — leave legacy in place; the accessor
        # will create the new dir empty so forward writes still land.
        pass


def telemetry_settings_dir() -> Path:
    path = state_dir() / "settings"
    path.mkdir(parents=True, exist_ok=True)
    return path


def analytics_dir() -> Path:
    path = state_dir() / "analytics"
    path.mkdir(parents=True, exist_ok=True)
    return path


def concerns_path() -> Path:
    """verify's local ledger of reader concerns (council_4d1588a7251a43c5). It holds diff text and the readers'
    own words, so it sits beside council_outcomes/, never in analytics/ (counts only), and is never uploaded."""
    return state_dir() / "verify_concerns.jsonl"


def conversations_dir() -> Path:
    """Web chats the browser extension saved under ``~/.trinity/conversations/<provider>/``
    before it was removed (2026-12-22). Ingest still reads them (``watch_runtime``); nothing
    writes here, and the directory is not created: absence means there are none."""
    return state_dir() / "conversations"


def conversations_provider_dir(provider: str) -> Path:
    """One provider's saved web chats, e.g. ``~/.trinity/conversations/claude/``."""
    return conversations_dir() / provider


def _made(path: Path) -> Path:
    """`path`, made when it can be. In a folder that cannot be written to a reader finds no file, and `status` can say
    why; whoever writes there gets the error."""
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:             # not allowed, or the disk is read-only
        pass
    return path


def prompts_dir() -> Path:
    """The prompts the user typed and the cursors of what has been read (prompt_store.py). It was
    called memory/ before launch, and is renamed on first use."""
    path = state_dir() / "prompts"
    _rename_legacy_dir(state_dir() / "memory", path)
    return _made(path)


def memories_dir() -> Path:
    return _made(state_dir() / "memories")


def lens_path() -> Path:
    path = memories_dir() / "lens.md"
    _rename_legacy_dir(state_dir() / "me.md", path)      # where it was before launch
    return path


def core_path() -> Path:
    """The lens in one paragraph. A council's chairman reads it first."""
    return state_dir() / "core.md"


def prompt_nodes_path() -> Path:
    return prompts_dir() / "prompt_nodes.jsonl"


def ingest_cursors_path() -> Path:
    return prompts_dir() / "cursors.json"


def neutral_dispatch_dir():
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
    d = trinity_home() / "dispatch_neutral"
    d.mkdir(parents=True, exist_ok=True)
    return d
