"""Which prompts did the user write? The lens is built only from those.

Founder, 2026-10-07: "I want the compression to be solely of me, the directions i push, so you
could launch multiple versions of me to explore the world and share the residuals with me."

The prompt store holds everything that reached a model as role=user, and much of that is not the
person: runs a machine started (`claude -p`, the Agent SDK, `codex exec`), messages between
agents, a loop sending one directive again and again, later copies of a text (Trinity's own
dispatches of a question to three labs among them), and model output pasted back in. On the
founder's store that was about 39% of the prompts (res_160).

`own_prompts()` keeps the rest. The first rule that matches a prompt decides:
  headless    a machine started the session: `origin`, stored when the prompt was read, or for
              older rows the transcript's own metadata while the file is still on disk
  machine     it is harness text, or carries an agent or harness marker
  repeat      the same text (40+ characters) came earlier in the same transcript
  copy        a later copy of a text; the earliest one has to pass every other rule by itself
  template    a later instance of a form: its first 8 words, with numbers and quoted spans as
              slots, open prompts in 5 or more sessions. On the founder's store 862 prompts in 31
              forms went this way, about 5% of them the founder reusing an opener of their own
              (council_186be390a7ba1788, amd_0326)
  paste       40% or more of its 8-word runs were in an assistant turn BEFORE the prompt
              (assistants quote the user back afterwards, so only earlier text counts). The lines
              in it that are the user's own are kept as its text.
A prompt whose session origin is unknown is kept. The rules come from council_c2c21ef89b71c9c0
and passed gate hq_130 (res_162): a lens on only the user's prompts was no worse than one on
everything. That makes this a cleanup, not a claim that the lens describes anyone better.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

from .ingest import is_user_facing_text
from .prompt_store import PromptNode

if TYPE_CHECKING:
    from collections.abc import Callable

REPEAT_MIN_CHARS = 40
TEMPLATE_WORDS, TEMPLATE_MIN_SESSIONS = 8, 5
_SLOT_QUOTED = re.compile(r'"[^"\n]{1,120}"|\'[^\'\n]{1,120}\'|`[^`\n]{1,120}`')
_SLOT_NUMBER = re.compile(r"\d+(?:[.,/:-]\d+)*")
_SKELETON_WORD = re.compile(r"\w+|#")
PASTE_MIN_CHARS, PASTE_SHARE, SHINGLE = 200, 0.40, 8
OWN_MIN_CHARS = 3     # a one-word framing ("Thoughts?") is the user's direction too
_W = re.compile(r"\w+")
MARKERS = re.compile(r"<teammate-message|Another Claude session sent a message|<cross-session-message"
                     r"|<task-notification>|\[SYSTEM NOTIFICATION|<system-reminder>|^# Make the failing tests pass"
                     r"|Base directory for this skill|<recommended_plugins>|<command-(?:name|message)>"
                     r"|This session is being continued from a previous conversation", re.M)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().lower()


def _epoch(ts: object) -> float | None:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _session_origin_from_file(path: str | None, provider: str | None, memo: dict[str, str | None]) -> str | None:
    """For nodes ingested before `origin` existed: read it off the transcript, if still on disk."""
    if not path:
        return None
    if path in memo:
        return memo[path]
    origin: str | None = None
    try:
        with open(path, errors="replace") as fh:
            if provider == "claude":
                for line in fh:
                    if '"entrypoint"' in line:
                        row = json.loads(line)
                        if not isinstance(row, dict):
                            continue
                        e = row.get("entrypoint")
                        origin = "headless" if str(e).startswith("sdk") else "interactive"
                        break
            elif provider == "codex":
                for i, line in enumerate(fh):
                    if i > 5:
                        break
                    d = json.loads(line)
                    if not isinstance(d, dict):
                        continue
                    if d.get("type") == "session_meta":
                        meta = d.get("payload")
                        p = meta if isinstance(meta, dict) else {}
                        src = p.get("source")
                        origin = ("headless" if p.get("originator") == "codex_exec"
                                  or (isinstance(src, dict) and "subagent" in src) else "interactive")
                        break
    except (OSError, ValueError):
        origin = None
    memo[path] = origin
    return origin


def _shingles(text: str) -> list[int]:
    w = _W.findall(text.lower())
    return [hash(" ".join(w[i:i + SHINGLE])) for i in range(len(w) - SHINGLE + 1)]


def _first_said(nodes: list[PromptNode], runs: set[int]) -> dict[int, float]:
    """When each of `runs` first appeared in an assistant turn. The assistant's other words are not
    kept: they are most of the store."""
    first: dict[int, float] = {}
    for n in nodes:
        t = _epoch(n.timestamp)
        if t is None:
            continue
        for text, dt in ((n.preceding_assistant_text, -1.0), (n.following_assistant_text, 1.0)):
            for run in runs.intersection(_shingles(text)):
                first[run] = min(first.get(run, t + dt), t + dt)
    return first


def _paste_share(text: str, t: float | None, said: dict[int, float]) -> float:
    """How much of `text` an assistant had already said before time `t`."""
    runs = _shingles(text)
    if not runs or t is None:
        return 0.0
    return sum(said.get(run, t) < t - 0.5 for run in runs) / len(runs)


def _own_text(text: str, t: float | None, said: dict[int, float]) -> str:
    keep = []
    for line in re.split(r"(?<=[.?!:])\s+|\n+", text):
        line = line.strip()
        if len(line) >= OWN_MIN_CHARS and (len(_W.findall(line)) < SHINGLE or _paste_share(line, t, said) < 0.5):
            keep.append(line)
    return " ".join(keep)


def _skeleton(text: str) -> str | None:
    """The first TEMPLATE_WORDS words with quoted spans and numbers as slots, or None if shorter."""
    if len(text or "") < REPEAT_MIN_CHARS:
        return None
    words = _SKELETON_WORD.findall(_SLOT_NUMBER.sub(" # ", _SLOT_QUOTED.sub(" q ", text.lower())))
    return " ".join(words[:TEMPLATE_WORDS]) if len(words) >= TEMPLATE_WORDS else None


def _earliest(nodes: list[PromptNode], key: Callable[[PromptNode], str | None]) -> dict[str, str]:
    """key(node) -> the id of the first node that has it, by the time it was typed."""
    first: dict[str, tuple[float, str]] = {}
    for n in nodes:
        k = key(n)
        if k is not None:
            stamp = (_epoch(n.timestamp) or float("inf"), n.id)
            first[k] = min(first.get(k, stamp), stamp)
    return {k: node_id for k, (_, node_id) in first.items()}


def classify(nodes: list[PromptNode]) -> tuple[dict[str, str], dict[str, str]]:
    """(id -> the rule that dropped it, id -> the user's own lines inside a paste)."""
    origins: dict[str, str | None] = {}

    def long_text(n: PromptNode) -> str | None:
        key = _norm(n.text)
        return key if len(key) >= REPEAT_MIN_CHARS else None

    first_copy = _earliest(nodes, long_text)
    first_of_form = _earliest(nodes, lambda n: _skeleton(n.text))
    sessions_of_form: dict[str, set[str]] = defaultdict(set)
    for n in nodes:
        if form := _skeleton(n.text):
            sessions_of_form[form].add(n.transcript_id)

    dropped: dict[str, str] = {}
    maybe_pasted: list[PromptNode] = []
    seen: dict[str, set[str | None]] = defaultdict(set)
    for n in sorted(nodes, key=lambda n: (n.transcript_id, n.turn_index)):
        key, form = long_text(n), _skeleton(n.text)
        repeat = key in seen[n.transcript_id]
        if key:
            seen[n.transcript_id].add(key)
        if (n.origin or _session_origin_from_file(n.source_path, n.provider, origins)) == "headless":
            dropped[n.id] = "headless"
        elif not is_user_facing_text(n.text) or MARKERS.search(n.text):
            dropped[n.id] = "machine"
        elif repeat:
            dropped[n.id] = "repeat"
        elif key and first_copy[key] != n.id:
            dropped[n.id] = "copy"
        elif form and len(sessions_of_form[form]) >= TEMPLATE_MIN_SESSIONS and first_of_form[form] != n.id:
            dropped[n.id] = "template"
        elif len(n.text) >= PASTE_MIN_CHARS:
            maybe_pasted.append(n)

    own: dict[str, str] = {}
    said = _first_said(nodes, {run for n in maybe_pasted for run in _shingles(n.text)})
    for n in maybe_pasted:
        t = _epoch(n.timestamp)
        if _paste_share(n.text, t, said) >= PASTE_SHARE:
            dropped[n.id] = "paste"
            lines = _own_text(n.text, t, said)
            if len(lines) >= OWN_MIN_CHARS:
                own[n.id] = lines
    return dropped, own


def own_prompts(nodes: list[PromptNode]) -> list[PromptNode]:
    """The prompts the user wrote, in the order given; a paste keeps only the user's own lines."""
    dropped, own = classify(nodes)
    return [replace(n, text=own[n.id]) if n.id in own else n
            for n in nodes if n.id not in dropped or n.id in own]
