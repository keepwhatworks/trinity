"""The prompt store: every prompt the user typed, one JSON line each, in ~/.trinity/prompts/.

Append-only. CLIs delete old transcripts, so for many prompts this file is the only copy left;
nothing here rewrites or removes a line. The store holds what the transcripts say and nothing
else: councils never write to it (founder lock 1).

Rows written before 2026-12-22 also carry a vector from the embedding model Trinity used then.
Readers cut it out of the line before parsing, and no new row has one.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any

from .state_paths import prompt_nodes_path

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
    if lines:
        with prompt_nodes_path().open("ab+") as f:
            size = f.seek(0, os.SEEK_END)
            if size and (f.seek(size - 1), f.read(1))[1] != b"\n":
                lines.insert(0, "\n")    # a crash cut the last row short; do not join this one to it
            # One write: the daily pass and an import can append at the same moment, and the OS keeps
            # two single appends apart.
            f.write("".join(lines).encode("utf-8"))
    return len(lines)


def _rows() -> Iterable[dict]:
    try:
        with prompt_nodes_path().open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    row = json.loads(_VECTOR.sub('"embedding":0', line, count=1))
                except json.JSONDecodeError:   # blank, or cut short by a crash mid-write
                    continue
                if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]:
                    yield row
    except FileNotFoundError:
        return


def read_prompts() -> list[PromptNode]:
    """Every prompt. An id written twice counts once, and its later row wins."""
    latest = {row["id"]: row for row in _rows()}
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


def stored_prompts() -> dict[str, set[tuple[int, bool]]]:
    """Each id on disk with every version of it: a hash of its text, and whether an answer is stored with it
    (incremental_ingest.store_turns)."""
    known: dict[str, set[tuple[int, bool]]] = {}
    for row in _rows():
        known.setdefault(row["id"], set()).add((hash(row.get("text")), bool(row.get("following_assistant_text"))))
    return known
