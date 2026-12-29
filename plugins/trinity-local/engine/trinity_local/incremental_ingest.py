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
from .prompt_store import PromptNode, Stored, append_prompts, start_of, stored_prompts
from .registry import INGEST_SOURCES
from .session_schema import PromptTurn
from .state_paths import ingest_cursors_path
from .utils import atomic_write_text, codex_home, counted, now_iso, parsed_json, stable_id

DEFAULT_DEADLINE_S = 2.0
# Tried again on every pass, so a home full of files that never parse must not grow this for ever.
_MAX_UNREAD = 500
_SAVE_EVERY_S = 2.0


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


def _load_cursors() -> dict[str, dict[str, Any]]:
    """Every source's entry, with fields of the wrong type left out."""
    try:
        raw = parsed_json(ingest_cursors_path().read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    kinds: dict[str, type | tuple[type, ...]] = {"last_mtime": (int, float), "scanned_at": (int, float), "drained": dict, "unread": list}
    cursors = {}
    for source, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        if "drained" not in entry:
            entry["drained"] = {str(entry.get("drained_path")): entry.get("drained_size")}
        good = {k: entry[k] for k, kind in kinds.items() if isinstance(entry.get(k), kind)
                and (kind != (int, float) or 0 <= entry[k] <= time.time() + 60)}     # a time to come would hide all that is new
        good["drained"] = {p: n for p, n in good.get("drained", {}).items() if isinstance(n, int)}
        good["unread"] = [p for p in good.get("unread", []) if isinstance(p, str)]
        cursors[source] = good
    return cursors


def _cursor_of(source: str) -> str:
    """Another Codex home holds other files: read under the cursor of ~/.codex, its older ones were passed over."""
    own = source == "codex" and codex_home() != Path.home() / ".codex"
    return f"codex {codex_home()}" if own else source


def _looked_at(entry: dict[str, Any]) -> float:
    at: float = entry.get("scanned_at", entry.get("last_mtime", 0.0))
    return at


def last_full_read() -> float | None:
    """When the stalest source was last read to its end; None if one never was. A pass that ran
    out of time leaves the sources it did not finish where they were, so it does not count."""
    cursors = _load_cursors()
    seen = [cursors.get(_cursor_of(source), {}).get("scanned_at") for source in INGEST_SOURCES]
    return None if None in seen else min(t for t in seen if t is not None)


def _done_with(entry: dict[str, Any], mtime: float, size: int, path: Path) -> bool:
    """Was this file read to its end, as it is now? Files written in one batch share a time, so the newest time read is
    not enough to tell."""
    return mtime == entry.get("last_mtime") and entry.get("drained", {}).get(str(path)) == size


def anything_unread() -> bool:
    """Is there a transcript that the next pass would read, and that no pass has tried yet?"""
    from .watch_runtime import recent_files
    cursors = _load_cursors()
    for source in INGEST_SOURCES:
        entry = cursors.get(_cursor_of(source), {})
        if not all(_done_with(entry, *file) for file in recent_files(source, entry.get("last_mtime", 0.0))):
            return True
    return False


def _ids_of(turns: list[PromptTurn], known: Stored) -> list[str]:
    """The id each prompt of a transcript is stored under, or gets. An id counts the prompts before it, and which of a
    transcript's messages are prompts changes: with a rule about them, and with the week a council's question is
    remembered. Every later prompt then had a new number, and was stored a second time. So one that is stored with the
    same words keeps the id it has there. Another that only starts alike never gets that id: the later row wins, and the
    prompt that was there could no longer be read."""
    ids = [stable_id("pnode", t.transcript_id, str(t.turn_index), start_of(t.text)) for t in turns]
    moved = [n for n, turn in enumerate(turns) if not known.has(ids[n], turn.text, "")]
    taken = set(ids) - {ids[n] for n in moved}
    changed = []
    for n in moved:         # first each that is stored, then the new and the changed ones, or one of those took its id
        there = known.alike.get((turns[n].transcript_id, hash(start_of(turns[n].text))), [])
        if here := next((i for i in there if i not in taken and known.has(i, turns[n].text, "")), None):
            ids[n] = here
            taken.add(here)
        else:
            changed.append(n)
    for n in changed:
        mark = "+"
        while ids[n] in taken:          # nor one that a prompt has which is not in the transcript now
            other = stable_id("pnode", turns[n].transcript_id, f"{turns[n].turn_index}{mark}", start_of(turns[n].text))
            ids[n], mark = ids[n] if other in known.versions else other, mark + "+"
        taken.add(ids[n])
    return ids


def store_turns(turns: Iterable[PromptTurn], known: Stored) -> tuple[int, int]:
    """Append the prompts of one transcript that are not in `known`, and add them to it. Returns (stored now, already there).

    One whose text changed after the start that its id is made from, or whose answer came or changed since it was stored, is
    written again under the same id: the later row wins (prompt_store.read_prompts). A version stored once is not stored
    again: two copies of one conversation took turns, two more rows with every pass."""
    new, already, turns = [], 0, list(turns)
    for node_id, turn in zip(_ids_of(turns, known), turns, strict=True):
        if known.has(node_id, turn.text, turn.following_assistant_text):
            already += 1
            continue
        known.add(node_id, turn.transcript_id, turn.text, turn.following_assistant_text)
        new.append(PromptNode(id=node_id, created_at=now_iso(), **vars(turn)))
    append_prompts(new)
    return len(new), already


def _read_file(source: str, path: Path, known: Stored, result: IngestResult) -> bool:
    """Whether it was read. A file that holds no conversation was; one that could not be opened, or made the parser
    fail, was not."""
    from .watch_runtime import _parse_source_path_classified, files_of
    read = True
    try:
        for part in files_of(source, path):
            part.open("rb").close()     # the parsers answer None for a file they may not open and for one with nothing in it
        session, why = _parse_source_path_classified(source, path)
        turns = list(iter_prompt_turns(session)) if session is not None else []
    except Exception:      # one bad transcript must not stop the walk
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


def _save(cursors: dict[str, dict[str, Any]], source: str, now: dict[str, Any], unread: Iterable[str]) -> None:
    cursors[_cursor_of(source)] = {**now, "unread": list(unread)[-_MAX_UNREAD:]}
    atomic_write_text(ingest_cursors_path(), json.dumps(cursors, indent=2))


def ingest_recent(*, sources: list[str] | None = None, deadline_s: float = DEFAULT_DEADLINE_S) -> IngestResult:
    """Read what is newer than each source's cursor, for at most `deadline_s` seconds. Loading what is stored already
    comes on top: counted in, a large store used up a short deadline on every pass.

    The source we looked at longest ago goes first. In a fixed order the large CLI sources used up
    the deadline on every pass, and the ones behind them were never read."""
    from .watch_runtime import recent_files

    cursors, known = _load_cursors(), stored_prompts()
    started = time.monotonic()

    def late() -> bool:
        return time.monotonic() - started >= deadline_s

    order = sorted(sources or INGEST_SOURCES, key=lambda s: (_looked_at(cursors.get(_cursor_of(s), {})), s))
    result = IngestResult(sources=order)

    for source in order:
        if late():
            result.deadline_hit = True
            break
        entry = cursors.get(_cursor_of(source), {})
        try:
            files = recent_files(source, entry.get("last_mtime", 0.0), entry.get("unread", []))   # oldest first
        except (OSError, ValueError):
            continue
        listed = {str(path) for _, _, path in files}
        unread = dict.fromkeys(p for p in entry.get("unread", []) if p in listed)   # one since deleted is let go
        now = {**entry, "last_mtime": entry.get("last_mtime", 0.0), "drained": dict(entry.get("drained", {}))}
        tried, saved, cut_short = 0, time.monotonic(), False
        for mtime, size, path in files:
            # One file at least, or a source that takes the whole time to list is never read.
            if tried and late():
                result.deadline_hit = cut_short = True
                break
            result.scanned += 1
            name = str(path)
            if name not in unread and _done_with(entry, mtime, size, path):
                result.skipped_unchanged += 1
            else:
                tried += 1
                if _read_file(source, path, known, result):
                    unread.pop(name, None)
                else:
                    unread[name] = None
            if now["last_mtime"] < mtime <= time.time():      # a file dated in the future must not hide what is written until then
                now.update(last_mtime=mtime, drained={})
            if mtime == now["last_mtime"]:
                now["drained"][name] = size
            # A pass can be stopped at any moment, with the command that started it. What it has read stays read: saved
            # at the end only, a long history was begun again from its oldest file each time.
            if time.monotonic() - saved >= _SAVE_EVERY_S:
                _save(cursors, source, now, unread)
                saved = time.monotonic()
        if len(unread) > _MAX_UNREAD:
            print(f"trinity-local: {counted(len(unread) - _MAX_UNREAD, source + ' transcript')} could not be read, and will not be tried again "
                  f"until changed: {', '.join(list(unread)[:-_MAX_UNREAD][:3])}", file=sys.stderr)
        # A source the deadline cut short keeps its old scanned_at, and so its place in the queue.
        if not cut_short:
            now["scanned_at"] = time.time()
        _save(cursors, source, now, unread)

    result.took_ms = int((time.monotonic() - started) * 1000)
    return result
