"""Where each app keeps its transcripts, and which parser reads them. incremental_ingest.py walks them."""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from .ingest import (
    parse_claude_code_session,
    parse_codex_session,
    parse_cowork_session,
    parse_gemini_cli_session,
)
from .utils import codex_home


def _source_root(source: str) -> Path:
    home = Path.home()
    if source == "claude":
        return home / ".claude" / "projects"
    if source == "codex":
        return codex_home() / "sessions"
    if source == "gemini":
        return home / ".gemini" / "tmp"
    if source == "antigravity":
        # agy CLI writes per-conversation transcripts under
        # brain/<conv_id>/.system_generated/logs/transcript.jsonl
        return home / ".gemini" / "antigravity-cli" / "brain"
    if source == "cowork":
        return home / "Library" / "Application Support" / "Claude" / "local-agent-mode-sessions"
    if source == "browser_claude":
        # Web chats the old browser extension saved. The directory exists only where it ran.
        from .state_paths import conversations_provider_dir
        return conversations_provider_dir("claude")
    if source == "browser_chatgpt":
        from .state_paths import conversations_provider_dir
        return conversations_provider_dir("chatgpt")
    if source == "browser_gemini":
        from .state_paths import conversations_provider_dir
        return conversations_provider_dir("gemini")
    raise ValueError(f"Unknown source: {source}")


def _is_conversation_capture(path: Path) -> bool:
    """A saved web chat, not one of the two other files the old browser extension wrote beside them:
    `_sidebar.json` (its list of recent chats) and `stream-<hash>.json` (a capture with no chat id). A
    conversation parser given either would book a parse failure that nothing could ever clear.
    """
    return not (path.name.startswith("_") or path.name.startswith("stream-"))


def files_of(source: str, path: Path) -> list[Path]:
    """The files one transcript is made of. Cowork appends the prompts to a second file and leaves the one that
    names it as it was, so its changes were never seen."""
    if source != "cowork":
        return [path]
    def there(p: Path) -> bool:
        try:
            return bool(p.stat())
        except (FileNotFoundError, NotADirectoryError):
            return False            # any other error goes up: what is closed to us is not absent (Path.exists says so from 3.14 on)
    return [path, *filter(there, (path.with_suffix("") / n for n in ("audit.jsonl", "audit1.jsonl")))]


def recent_files(source: str, since_mtime: float, also: Iterable[str] = ()) -> list[tuple[float, int, Path]]:
    """(changed at, size, path) of what changed since then and of the files named in `also`, oldest first. The times
    are taken here, once: a file that changes while the ones before it are read must not move the cursor past them."""
    recent = []
    for path in {*_transcripts(source), *map(Path, also)}:
        try:
            stats = [p.stat() for p in files_of(source, path)]
        except FileNotFoundError:
            continue
        except OSError:         # there, and closed to us for now: listed, so that it is tried again
            recent.append((0.0, 0, path))
            continue
        mtime = max(s.st_mtime for s in stats)
        # Inclusive boundary (>=, not >). Batch-written files (a Takeout
        # import, a sync that touches many files in one second) share an
        # mtime. If a deadline-bounded ingest commits the cursor at that
        # mtime mid-batch, a strict `>` on the next run would skip every
        # remaining sibling at that exact mtime — permanent silent loss.
        # `>=` re-includes the boundary, and ingest_recent knows which files
        # at that mtime it has read.
        if mtime >= since_mtime or str(path) in also:
            recent.append((mtime, sum(s.st_size for s in stats), path))
    return sorted(recent)


def _transcripts(source: str) -> Iterable[Path]:
    root = _source_root(source)
    if not root.exists():
        return ()
    if source == "claude":
        paths = root.rglob("*.jsonl")
    elif source == "codex":
        paths = root.rglob("rollout-*.jsonl")
    elif source == "gemini":
        paths = root.rglob("session-*.json")
    elif source == "antigravity":
        paths = root.glob("*/.system_generated/logs/transcript.jsonl")
    elif source in ("browser_claude", "browser_chatgpt"):
        # Exclude .stream.json sidecars — they're adapter outputs without
        # the canonical structure (chat_messages for claude, mapping for
        # chatgpt) and the captured parsers return None for them.
        # Saves the parse attempt + skipped_parse increment.
        paths = (p for p in root.glob("*.json")
                 if not p.name.endswith(".stream.json") and _is_conversation_capture(p))
    elif source == "browser_gemini":
        # Gemini has NO canonical full-conversation fetch — the
        # batchexecute RPC is reply-only — so the .stream.json files
        # ARE the data. Include them (opposite of the claude/chatgpt
        # filter above). All *.json files under conversations/gemini/
        # are adapter outputs from adapters/gemini.js.
        paths = (p for p in root.glob("*.json") if _is_conversation_capture(p))
    else:
        paths = root.rglob("local_*.json")
    return paths


def _parse_source_path(source: str, path: Path):
    if source == "claude":
        return parse_claude_code_session(path)
    if source == "codex":
        return parse_codex_session(path)
    if source == "gemini":
        project_name = path.parent.parent.name if path.parent.name == "chats" else None
        return parse_gemini_cli_session(path, project_name=project_name)
    if source == "antigravity":
        from .ingest import parse_antigravity_session
        return parse_antigravity_session(path)
    if source == "cowork":
        return parse_cowork_session(path)
    if source == "browser_claude":
        from .ingest import parse_captured_claude_conversation
        return parse_captured_claude_conversation(path)
    if source == "browser_chatgpt":
        from .ingest import parse_captured_chatgpt_conversation
        return parse_captured_chatgpt_conversation(path)
    if source == "browser_gemini":
        from .ingest import parse_captured_gemini_conversation
        return parse_captured_gemini_conversation(path)
    raise ValueError(f"Unknown source: {source}")


def _parse_source_path_classified(source: str, path: Path):
    """``_parse_source_path`` + WHY nothing came back — ``(session, reason)``
    with reason in ``ingest.PARSE_OK`` / ``PARSE_EMPTY`` / ``PARSE_UNREADABLE``.

    A bare `None` cannot distinguish "this file is broken" from "this file is
    fine and carries nothing yet", so the caller that counts skips has to pick
    one and be wrong about the other. Sources whose parser can tell the
    difference answer here; the rest fall back to UNREADABLE, which is what
    the counter meant before this split (no source silently becomes 'empty'
    without a parser that actually checked)."""
    from .ingest import PARSE_OK, PARSE_UNREADABLE

    if source == "browser_gemini":
        from .ingest import parse_captured_gemini_conversation_classified
        return parse_captured_gemini_conversation_classified(path)
    session = _parse_source_path(source, path)
    return session, (PARSE_OK if session is not None else PARSE_UNREADABLE)
