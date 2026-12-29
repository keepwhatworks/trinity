"""Every kind of transcript, whole and then with each of its parts replaced by something else.

Whole, everything it says is read: who spoke, when, with which model and effort. With one part of the wrong type, gone,
or not UTF-8, the parser does not raise (the caller would drop the file), hands on only the types session_schema.py
declares, and keeps every prompt that part does not belong to. A new kind of transcript is one more row in KINDS."""
from __future__ import annotations

import copy
import json
import typing
from collections.abc import Callable, Iterator
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

import pytest

from trinity_local.ingest import iter_prompt_turns, parse_chatgpt_export, parse_claude_ai_export
from trinity_local.session_schema import PromptTurn, SessionMessage, SessionRecord
from trinity_local.watch_runtime import _parse_source_path_classified

ASKED = [f"Please ship number {i} to the garden first, because Ana waits for it." for i in range(3)]
SAID = [f"Number {i} is on its way to the garden now." for i in range(3)]
DAY = "2026-06-01T10:0%d:00Z"
WRONG: list[Any] = [None, 7, 1e300, True, "x", [], {}, [1], [[None]], {"a": 1}]


@dataclass
class Kind:
    file: str                                       # where the app keeps it, below the folder a test gets
    source: str                                     # its name in watch_runtime, or "export"
    made: Callable[[], list[Any]]                   # one JSON value per line, or one for the file
    lines: bool
    model: str | None = "MODEL"
    effort: str | None = "high"
    beside: tuple[str, dict[str, Any]] | None = None


def _claude() -> list[Any]:
    base = {"sessionId": "s1", "cwd": "/work", "version": "2.1", "gitBranch": "main", "permissionMode": "default", "entrypoint": "cli"}
    out: list[Any] = []
    for i in range(3):
        out += [{**base, "type": "user", "timestamp": DAY % (2 * i), "message": {"role": "user", "content": ASKED[i] if i % 2 else [{"type": "text", "text": ASKED[i]}]}},
                {**base, "type": "assistant", "timestamp": DAY % (2 * i + 1), "effort": "high", "message": {
                    "role": "assistant", "model": "MODEL", "content": [{"type": "text", "text": SAID[i]}, {"type": "tool_use", "id": "t", "name": "Read", "input": {"a": 1}}],
                    "usage": {"input_tokens": 3, "output_tokens": 4, "cache_read_input_tokens": 5, "cache_creation_input_tokens": 6}}}]
    return out


def _codex() -> list[Any]:
    out: list[Any] = [
        {"type": "session_meta", "timestamp": DAY % 0, "payload": {"id": "s1", "cwd": "/work", "cli_version": "2.1", "model_provider": "openai", "originator": "codex_cli_rs", "source": "cli"}},
        {"type": "turn_context", "timestamp": DAY % 0, "payload": {"model": "MODEL", "effort": "high", "collaboration_mode": {"settings": {"reasoning_effort": "high"}}}}]
    for i in range(3):
        out += [{"type": "response_item", "timestamp": DAY % (2 * i), "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": ASKED[i]}]}},
                {"type": "response_item", "timestamp": DAY % (2 * i), "payload": {"type": "reasoning", "summary": [{"type": "summary_text", "text": "thinking"}]}},
                {"type": "response_item", "timestamp": DAY % (2 * i), "payload": {"type": "function_call", "call_id": "c", "name": "shell", "arguments": '{"a": 1}'}},
                {"type": "response_item", "timestamp": DAY % (2 * i), "payload": {"type": "function_call_output", "call_id": "c", "output": "ok"}},
                {"type": "response_item", "timestamp": DAY % (2 * i + 1), "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": SAID[i]}]}}]
    return out


def _agy() -> list[Any]:
    notice = "\n<USER_SETTINGS_CHANGE>\nThe user changed setting `Model Selection` from None to MODEL. No need to comment on it.\n</USER_SETTINGS_CHANGE>"
    return [row for i in range(3) for row in (
        {"type": "USER_INPUT", "created_at": DAY % (2 * i), "content": f"<USER_REQUEST>\n{ASKED[i]}\n</USER_REQUEST>{'' if i else notice}"},
        {"type": "PLANNER_RESPONSE", "created_at": DAY % (2 * i + 1), "content": SAID[i]})]


def _cowork() -> list[Any]:
    return [{k: v for k, v in row.items() if k in ("type", "timestamp", "message")} for row in _claude()]


def _gemini() -> list[Any]:
    return [{"sessionId": "s1", "projectHash": "h", "kind": "main", "startTime": DAY % 0, "lastUpdated": DAY % 5, "messages": [row for i in range(3) for row in (
        {"type": "user", "timestamp": DAY % (2 * i), "content": [{"text": ASKED[i]}]},
        {"type": "gemini", "timestamp": DAY % (2 * i + 1), "content": SAID[i], "model": "MODEL", "tokens": {"input": 3},
         "toolCalls": [{"id": "t", "name": "read", "args": {"a": 1}, "result": [{"b": 2}]}]})]}]


def _claude_web() -> list[Any]:
    return [{"uuid": "s1", "name": "A garden", "summary": "", "model": "MODEL", "created_at": DAY % 0, "updated_at": DAY % 5,
             "settings": {"effort_level": "high", "thinking_mode": "auto"}, "chat_messages": [row for i in range(3) for row in (
                 {"uuid": f"q{i}", "sender": "human", "created_at": DAY % (2 * i), "text": "", "content": [{"type": "text", "text": ASKED[i]}]},
                 {"uuid": f"a{i}", "sender": "assistant", "created_at": DAY % (2 * i + 1), "text": SAID[i], "content": []})]}]


def _chatgpt() -> list[Any]:
    nodes: dict[str, Any] = {"root": {"id": "root", "parent": None, "message": None}}
    before = "root"
    for i in range(3):
        for role, text in (("user", ASKED[i]), ("assistant", SAID[i])):
            meta = {"model_slug": "MODEL", "thinking_effort": "high"} if role == "assistant" else {}
            nodes[f"{role}{i}"] = {"id": f"{role}{i}", "parent": before, "message": {"author": {"role": role}, "create_time": 1780308000.0 + i,
                                   "content": {"content_type": "text", "parts": [text]}, "metadata": meta}}
            before = f"{role}{i}"
    return [{"conversation_id": "s1", "title": "A garden", "create_time": 1780308000.0, "update_time": 1780308005.0,
             "default_model_slug": "MODEL", "current_node": before, "mapping": nodes}]


KINDS = {
    "Claude Code": Kind(".claude/projects/-work/s1.jsonl", "claude", _claude, True),
    "Codex": Kind(".codex/sessions/rollout-2026-06-01T10-00-00-s1.jsonl", "codex", _codex, True),
    "agy": Kind("brain/s1/.system_generated/logs/transcript.jsonl", "antigravity", _agy, True, effort=None),
    "Cowork": Kind("local_s1/audit.jsonl", "cowork", _cowork, True, effort=None, beside=(
        "local_s1.json", {"sessionId": "s1", "cwd": "/work", "title": "A garden", "model": "MODEL", "initialMessage": ASKED[0]})),
    "Gemini CLI": Kind("p/chats/session-1.json", "gemini", _gemini, False, effort=None),
    "claude.ai, captured": Kind("s1.json", "browser_claude", _claude_web, False),
    "ChatGPT, captured": Kind("s1.json", "browser_chatgpt", _chatgpt, False),
    "claude.ai, exported": Kind("conversations.json", "export claude", _claude_web, False),
    "ChatGPT, exported": Kind("conversations.json", "export chatgpt", _chatgpt, False),
}


def _read(kind: Kind, folder: Path, values: list[Any], beside: dict[str, Any] | None, raw: Callable[[bytes], bytes] = lambda b: b) -> SessionRecord | None:
    path = folder / kind.file
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(v) for v in values) + "\n" if kind.lines else json.dumps(values if kind.source.startswith("export") else (values or [None])[0])
    path.write_bytes(raw(text.encode()))
    if kind.beside:
        path = folder / kind.beside[0]
        path.write_text(json.dumps(beside))
    if kind.source.startswith("export"):
        return next(iter({"export claude": parse_claude_ai_export, "export chatgpt": parse_chatgpt_export}[kind.source](path)), None)
    return _parse_source_path_classified(kind.source, path)[0]


def _parts(value: Any, at: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    if at:
        yield at
    for key, inner in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
        yield from _parts(inner, (*at, key))


def _with(value: Any, at: tuple[Any, ...], new: Any) -> Any:
    value = copy.deepcopy(value)
    inner = value
    for key in at[:-1]:
        inner = inner[key]
    if new is GONE:
        del inner[at[-1]]
    else:
        inner[at[-1]] = new
    return value


GONE = object()


def _is(value: Any, kind: Any) -> bool:
    if kind is Any:
        return True
    if args := typing.get_args(kind):
        if typing.get_origin(kind) is dict:
            return isinstance(value, dict)
        if typing.get_origin(kind) is list:
            return isinstance(value, list) and all(_is(v, args[0]) for v in value)
        return any(_is(value, a) for a in args)
    return isinstance(value, kind) and not (kind is int and isinstance(value, bool))


def _wrong_types(thing: Any) -> list[str]:
    kinds = typing.get_type_hints(type(thing))
    return [f"{type(thing).__name__}.{f.name} is {getattr(thing, f.name)!r}, not {kinds[f.name]}" for f in fields(thing) if not _is(getattr(thing, f.name), kinds[f.name])]


@pytest.mark.parametrize("name", KINDS)
def test_all_it_says_is_read(name, tmp_path):
    kind = KINDS[name]
    session = _read(kind, tmp_path, kind.made(), kind.beside and kind.beside[1])
    assert session is not None
    assert (session.session_id, session.model, session.effort) == ("s1", kind.model, kind.effort)
    turns = list(iter_prompt_turns(session))
    assert [t.text for t in turns] == ASKED
    assert [t.following_assistant_text for t in turns] == SAID
    assert [t.preceding_assistant_text for t in turns] == ["", *SAID[:2]]
    assert all(t.timestamp and t.timestamp.startswith("2026-06-01T1") for t in turns)
    assert {(t.model, t.effort) for t in turns} == {(kind.model, kind.effort)}
    for m in session.messages:
        if m.role == "assistant":
            assert (m.model, m.effort) == (kind.model, kind.effort), m


@pytest.mark.parametrize("name", KINDS)
def test_one_wrong_part_costs_that_part(name, tmp_path):
    kind, wrong = KINDS[name], []
    values, extra = kind.made(), kind.beside[1] if kind.beside else None
    cases = [(at, new) for at in _parts(values) for new in [*WRONG, GONE]]
    cases += [(("beside", *at), new) for at in _parts(extra or {}) for new in [*WRONG, GONE]]
    for at, new in cases:
        changed, beside = (values, _with(extra, at[1:], new)) if at[0] == "beside" else (_with(values, at, new), extra)
        what = f"{'.'.join(map(str, at))} = {'gone' if new is GONE else json.dumps(new)}"
        try:
            session = _read(kind, tmp_path, changed, beside)
            turns = list(iter_prompt_turns(session)) if session else []
        except Exception as e:
            wrong.append(f"{what}: {type(e).__name__}: {e}")
            continue
        things: list[SessionRecord | SessionMessage | PromptTurn] = [*turns, *([session, *session.messages] if session else [])]
        wrong += [f"{what}: {w}" for thing in things for w in _wrong_types(thing)[:1]][:1]
        got = [t.text for t in turns]
        for i, asked in enumerate(ASKED):       # a prompt is lost only with its own line or message, or with what holds them all
            still = asked in json.dumps(changed)
            own = asked in json.dumps(_at(values, at)) if at[0] != "beside" else False
            alone = at[0] != "beside" and _belongs(kind, at) not in (None, i)
            if still and not own and alone and asked not in got:
                wrong.append(f"{what}: prompt {i} is gone too")
    assert not wrong, f"{len(wrong)} of {len(cases)}:\n  " + "\n  ".join(wrong[:40])


def _at(value: Any, at: tuple[Any, ...]) -> Any:
    for key in at:
        value = value[key]
    return value


def _belongs(kind: Kind, at: tuple[Any, ...]) -> int | None:
    """Which of the prompts a part is about; None for what the whole conversation hangs on."""
    values = kind.made()
    if kind.lines:
        rows, k = values, at[0]
    else:
        held = values[0]
        key = next((key for key in ("messages", "chat_messages", "mapping") if key in held), "")
        if len(at) < 4 or at[1] != key or key == "mapping" and at[3] != "message":
            return None
        rows, k = held[key], at[2]
    order = list(rows) if isinstance(rows, dict) else list(range(len(rows)))
    before = [json.dumps(rows[o]) for o in order[:order.index(k) + 1]]
    n = sum(any(a in row for row in before) for a in ASKED)
    return n - 1 if n else None


@pytest.mark.parametrize("name", KINDS)
def test_bytes_that_are_no_text(name, tmp_path):
    kind = KINDS[name]
    session = _read(kind, tmp_path, kind.made(), kind.beside and kind.beside[1], raw=lambda b: b.replace(b"Number 1 is", b"Number \xff\xfe\x80 is", 1))
    assert session is not None and [t.text for t in iter_prompt_turns(session)] == ASKED


@pytest.mark.parametrize("name", [n for n, k in KINDS.items() if k.lines])
def test_a_file_that_is_cut_off_keeps_what_came_before(name, tmp_path):
    kind = KINDS[name]
    whole = "\n".join(json.dumps(v) for v in kind.made()).encode()
    for cut in range(0, len(whole), 37):
        session = _read(kind, tmp_path, kind.made(), kind.beside and kind.beside[1], raw=lambda b, cut=cut: b[:cut])
        got = [t.text for t in iter_prompt_turns(session)] if session else []
        want = [a for a in ASKED if any(a.encode() in line for line in whole[:cut].split(b"\n")[:-1])]
        assert got[:len(want)] == want, f"cut after {cut} bytes"
