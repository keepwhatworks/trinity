"""Read new transcripts into the prompt store.

One walk (`ingest_recent`) and one writer (`store_turns`). Three callers share them: the daily
background pass (stale_pass.py), `trinity-local lens`, and `trinity-local ingest-recent`;
`import-export` uses the writer on official exports.

`~/.trinity/prompts/cursors.json` keeps, per source:
  last_mtime   how far into the files we have read. The boundary is inclusive, because files
               written in one batch share an mtime.
  drained      {path: size} of the files with that mtime already read to their end, so they are
               skipped until they change. (Up to 1.7.408 one file: drained_path, drained_size.)
  unread       files that could not be opened or parsed. The cursor has passed them, so each pass
               tries them again.
  scanned_at   when the source was last walked to its end. A source with no new files leaves
               last_mtime where it is, so only this one says how recently we looked.
A Codex home other than ~/.codex has an entry of its own.
"""
from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .ingest import PARSE_EMPTY, iter_prompt_turns
from .prompt_store import PromptNode, append_prompts, stored_prompts
from .registry import INGEST_SOURCES
from .session_schema import PromptTurn
from .state_paths import ingest_cursors_path
from .utils import atomic_write_text, codex_home, now_iso, stable_id

DEFAULT_DEADLINE_S = 2.0
# Tried again on every pass, so a home full of files that never parse must not grow this for ever.
_MAX_UNREAD = 500


@dataclass
class IngestResult:
    """`scanned` files, each counted once more below or read for its prompts."""
    scanned: int = 0
    added: int = 0
    skipped_existing: int = 0    # prompts already stored
    skipped_parse: int = 0       # files that could not be read
    skipped_empty: int = 0       # files that read fine and hold no prompt
    skipped_unchanged: int = 0   # the drained boundary file, not reopened
    sources: list[str] = field(default_factory=list)
    took_ms: int = 0
    deadline_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _load_cursors() -> dict[str, dict]:
    """Every source's entry, with fields of the wrong type left out."""
    try:
        raw = json.loads(ingest_cursors_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    kinds = {"last_mtime": (int, float), "scanned_at": (int, float), "drained": dict, "unread": list}
    cursors = {}
    for source, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        if "drained" not in entry:
            entry["drained"] = {str(entry.get("drained_path")): entry.get("drained_size")}
        good = {k: entry[k] for k, kind in kinds.items() if isinstance(entry.get(k), kind)
                and (kind != (int, float) or entry[k] <= time.time() + 60)}      # a time to come would hide all that is new
        good["drained"] = {p: n for p, n in good.get("drained", {}).items() if isinstance(n, int)}
        good["unread"] = [p for p in good.get("unread", []) if isinstance(p, str)]
        cursors[source] = good
    return cursors


def _cursor_of(source: str) -> str:
    """Another Codex home holds other files: read under the cursor of ~/.codex, its older ones were passed over."""
    own = source == "codex" and codex_home() != Path.home() / ".codex"
    return f"codex {codex_home()}" if own else source


def _looked_at(entry: dict) -> float:
    return entry.get("scanned_at", entry.get("last_mtime", 0.0))


def last_full_read() -> float | None:
    """When the stalest source was last read to its end; None if one never was. A pass that ran
    out of time leaves the sources it did not finish where they were, so it does not count."""
    cursors = _load_cursors()
    seen = [cursors.get(_cursor_of(source), {}).get("scanned_at") for source in INGEST_SOURCES]
    return None if None in seen else min(seen)


def anything_unread() -> bool:
    """Has a transcript changed after the newest one read of its kind: what the next pass would read."""
    from .watch_runtime import recent_files
    cursors = _load_cursors()
    for source in INGEST_SOURCES:
        since = cursors.get(_cursor_of(source), {}).get("last_mtime", 0.0)
        if any(mtime > since for mtime, _, _ in recent_files(source, since)):
            return True
    return False


def store_turns(turns: Iterable[PromptTurn], known: dict[str, set[tuple[int, bool]]]) -> tuple[int, int]:
    """Append the prompts that are not in `known`, and add them to it. Returns (stored now, already there).

    The id holds a prompt's first 200 characters. One whose text changed after those, or whose answer came after it
    was stored, is written again under the same id: the later row wins (prompt_store.read_prompts). A version stored
    once is not stored again: two copies of one conversation took turns, two more rows with every pass."""
    new, already = [], 0
    for turn in turns:
        node_id = stable_id("pnode", turn.transcript_id, str(turn.turn_index), turn.text[:200])
        text, answered = hash(turn.text), bool(turn.following_assistant_text)
        versions = known.setdefault(node_id, set())
        if versions & {(text, answered), (text, True)}:
            already += 1
            continue
        versions.add((text, answered))
        new.append(PromptNode(id=node_id, created_at=now_iso(), **vars(turn)))
    append_prompts(new)
    return len(new), already


def _read_file(source: str, path: Path, known: dict[str, set[tuple[int, bool]]], result: IngestResult) -> bool:
    """Whether it was read. A file that holds no conversation was; one that could not be opened, or made the parser
    fail, was not."""
    from .watch_runtime import _parse_source_path_classified, files_of
    read = True
    try:
        for part in files_of(source, path):
            part.open("rb").close()     # the parsers answer None for a file they may not open and for one with nothing in it
        session, why = _parse_source_path_classified(source, path)
        turns = list(iter_prompt_turns(session)) if session is not None else []
    except Exception:  # noqa: BLE001 — one bad transcript must not stop the walk
        session, why, turns, read = None, None, [], False
    if turns:
        # Outside the try: a prompt that could not be written must stop the pass before the
        # cursor moves past its file.
        added, already = store_turns(turns, known)
        result.added += added
        result.skipped_existing += already
    elif session is not None or why == PARSE_EMPTY:
        result.skipped_empty += 1
    else:
        result.skipped_parse += 1
    return read


def ingest_recent(*, sources: list[str] | None = None, deadline_s: float = DEFAULT_DEADLINE_S) -> IngestResult:
    """Read what is newer than each source's cursor, for at most `deadline_s` seconds. Loading what is stored already
    comes on top: counted in, a large store used up a short deadline on every pass.

    The source we looked at longest ago goes first. In a fixed order the large CLI sources used up
    the deadline on every pass, and the ones behind them were never read."""
    from .watch_runtime import recent_files

    cursors, known = _load_cursors(), stored_prompts()
    started = time.monotonic()
    late = lambda: time.monotonic() - started >= deadline_s  # noqa: E731
    order = sorted(sources or INGEST_SOURCES, key=lambda s: (_looked_at(cursors.get(_cursor_of(s), {})), s))
    result = IngestResult(sources=order)

    for source in order:
        if late():
            result.deadline_hit = True
            break
        entry = cursors.get(_cursor_of(source), {})
        since, before = entry.get("last_mtime", 0.0), entry.get("drained", {})
        try:
            files = recent_files(source, since, entry.get("unread", []))   # oldest first
        except (OSError, ValueError):
            continue
        listed = {str(path) for _, _, path in files}
        unread = dict.fromkeys(p for p in entry.get("unread", []) if p in listed)   # one since deleted is let go
        newest, drained, cut_short = since, dict(before), False
        for mtime, size, path in files:
            if late():
                result.deadline_hit = cut_short = True
                break
            result.scanned += 1
            name = str(path)
            if mtime == since and before.get(name) == size and name not in unread:
                result.skipped_unchanged += 1
            elif _read_file(source, path, known, result):
                unread.pop(name, None)
            else:
                unread[name] = None
            if newest < mtime <= time.time():      # a file dated in the future must not hide what is written until then
                newest, drained = mtime, {}
            if mtime == newest:
                drained[name] = size
        if len(unread) > _MAX_UNREAD:
            print(f"trinity-local: {len(unread) - _MAX_UNREAD} {source} transcripts could not be read and are not tried again "
                  f"until they change: {', '.join(list(unread)[:-_MAX_UNREAD][:3])}", file=sys.stderr)
        # A source the deadline cut short keeps its old scanned_at, and so its place in the queue.
        cursors[_cursor_of(source)] = {**entry, "last_mtime": newest, "drained": drained, "unread": list(unread)[-_MAX_UNREAD:],
                                       **({} if cut_short else {"scanned_at": time.time()})}

    atomic_write_text(ingest_cursors_path(), json.dumps(cursors, indent=2))
    result.took_ms = int((time.monotonic() - started) * 1000)
    return result
