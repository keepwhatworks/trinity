"""The prompt store: every prompt the user typed, one JSON line each, in ~/.trinity/prompts/.

Append-only. CLIs delete old transcripts, so for many prompts this file is the only copy left;
nothing here rewrites or removes a line. The store holds what the transcripts say and nothing
else: councils never write to it (founder lock 1).

Rows written before 2026-12-22 also carry a vector from the embedding model Trinity used then.
Readers cut it out of the line before parsing, and no new row has one.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

from .state_paths import prompt_nodes_path
from .utils import after_a_cut_line, file_lock, parsed_json

_VECTOR = re.compile(r'"embedding":\s*\[[^\]]*\]')


@dataclass
class PromptNode:
    """One prompt, with the assistant text on either side of it."""
    id: str
    transcript_id: str
    provider: str
    source_path: str
    turn_index: int
    text: str
    created_at: str
    timestamp: str | None = None
    preceding_assistant_text: str = ""
    following_assistant_text: str = ""
    # The model and effort that answered, as the transcript spells them; None where it does not say.
    model: str | None = None
    effort: str | None = None
    # "interactive" (a person at the CLI), "headless" (`claude -p`, `codex exec`) or None. Stored
    # here because authorship.py still needs it after the CLI has deleted the transcript.
    origin: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PromptNode:
        """Keys this class does not declare are dropped, so rows from older versions still load."""
        return cls(**{k: v for k, v in raw.items() if k in cls.__dataclass_fields__})


def append_prompts(nodes: Iterable[PromptNode]) -> int:
    # Versions up to 1.7.407 skip a row that has no "embedding". One may still be running beside this
    # one, or be put back, so the field is written empty.
    lines = [json.dumps({**n.to_dict(), "embedding": []}, separators=(",", ":")) + "\n" for n in nodes]
    written = None
    while lines and written != (path := prompt_nodes_path()):       # again when 1.8.0, still running, moved the folder meanwhile
        # The daily pass and an import can append at the same moment. Looking at the last byte and writing are one step:
        # on Linux the look came in the middle of the other's write, and left a blank line. A lock that is not to be had
        # in ten seconds is not worth a lost prompt, and one write is kept apart from another by the system.
        with file_lock(path, wait_s=10), path.open("ab+") as f:
            f.write((after_a_cut_line(f) + "".join(lines)).encode("utf-8"))
        written = path
    return len(lines)


def _rows() -> Iterable[dict[str, Any]]:
    try:
        with prompt_nodes_path().open(encoding="utf-8", errors="replace") as f:
            for line in f:
                row = parsed_json(_VECTOR.sub('"embedding":0', line, count=1))       # None: blank, or cut short by a crash mid-write
                if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] and isinstance(row.get("text"), str):
                    yield row
    except FileNotFoundError:
        return


def _answer(row: dict[str, Any]) -> str:
    said = row.get("following_assistant_text")
    return said if isinstance(said, str) else ""


def read_prompts() -> list[PromptNode]:
    """Every prompt. An id written twice counts once, and its later row wins, unless that only lost the answer: two imports
    at once could write the unanswered one last, and the answer was never seen again."""
    latest: dict[str, dict[str, Any]] = {}
    for row in _rows():
        before = latest.get(row["id"])
        if not before or before["text"] != row["text"] or _answer(row) or not _answer(before):
            latest[row["id"]] = row
    nodes = []
    for row in latest.values():
        try:
            nodes.append(PromptNode.from_dict(row))
        except TypeError:   # a row missing a required field
            continue
    return nodes


def typed_any() -> bool:
    """Is a prompt stored that no program is known to have sent."""
    return any(row.get("origin") != "headless" for row in _rows())


def start_of(text: str) -> str:
    """As much of a prompt as its id is made from."""
    return text[:200]


@dataclass
class Stored:
    """What the store holds, as far as a pass has to know it so that nothing is stored twice (incremental_ingest.store_turns)."""
    # Of each id every version, as the hashes of its text and of the answer beside it; None for no answer.
    versions: dict[str, set[tuple[int, int | None]]] = field(default_factory=dict)
    # The ids of a transcript whose prompts start alike, in the order they were stored.
    alike: dict[tuple[str, int], list[str]] = field(default_factory=dict)

    def has(self, node_id: str, text: str, answer: str) -> bool:
        """This version, or the same words with an answer when it has none."""
        seen = self.versions.get(node_id, set())
        return (hash(text), hash(answer) if answer else None) in seen or not answer and any(words == hash(text) for words, _ in seen)

    def add(self, node_id: str, transcript: str, text: str, answer: str) -> None:
        if node_id not in self.versions:
            self.versions[node_id] = set()
            self.alike.setdefault((transcript, hash(start_of(text))), []).append(node_id)
        self.versions[node_id].add((hash(text), hash(answer) if answer else None))


def stored_prompts() -> Stored:
    stored = Stored()
    for row in _rows():
        stored.add(row["id"], str(row.get("transcript_id")), row["text"], _answer(row))
    return stored
