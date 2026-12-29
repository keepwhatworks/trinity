from __future__ import annotations

import re
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path
from typing import Any, Iterator

from .dispatch_errors import quota_banner_kind
from .session_schema import PromptTurn, SessionMessage, SessionRecord, is_known_effort
from .utils import parsed_json


def _as_dict(value: Any) -> dict[str, Any]:
    """Coerce a value to a dict, or {} if it's any other type.

    The per-line parsers guard the TOP-LEVEL JSON entry with `isinstance(entry,
    dict)`, but a NESTED field (`message`, `payload`) can independently be a
    list/str/number in a malformed or interrupted-write transcript line. The
    `x = entry.get("message") or {}` idiom only catches FALSY values — a non-empty
    list slips through and crashes the next `.get` (`'list' object has no attribute
    'get'`, the guard_shape_not_just_parse class). That crash propagates out of the
    per-line loop to the caller, which then drops the WHOLE file — so a single
    odd line silently discards every good turn in that transcript. Coerce instead,
    so the bad line degrades to empty and the rest of the file still ingests."""
    return value if isinstance(value, dict) else {}


def _message_text(payload: Any) -> str:
    if isinstance(payload, str):
        return payload
    if isinstance(payload, list):
        parts: list[str] = []
        for block in payload:
            if isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text)
        return "\n".join(parts).strip()
    return ""


def _rows(value: Any) -> list[dict[str, Any]]:
    """The dicts of a list; none of anything else."""
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _json(path: Path) -> Any:
    """A file that holds one JSON value, or None. A stray byte that is not UTF-8 costs one letter, not the file."""
    try:
        return parsed_json(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None


def _json_lines(path: Path) -> Iterator[dict[str, Any]] | None:
    """The lines that hold a JSON object, one at a time: a transcript can be larger than the memory. A line that is cut
    off or holds something else is left out. None: the file cannot be opened."""
    try:
        fh = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return None

    def rows() -> Iterator[dict[str, Any]]:
        with fh:
            for line in fh:
                if isinstance(row := parsed_json(line), dict):
                    yield row
    return rows()


def parse_gemini_cli_session(path: Path) -> SessionRecord | None:
    raw = _as_dict(_json(path))
    session_id = raw.get("sessionId")
    if not isinstance(session_id, str) or not session_id:
        return None

    messages: list[SessionMessage] = []
    model = None
    for item in _rows(raw.get("messages")):
        kind = item.get("type")
        content = item.get("content")
        if kind == "user":
            messages.append(SessionMessage(role="user", text=_message_text(content), timestamp=item.get("timestamp")))
        elif kind == "gemini":
            model = item.get("model") or model
            messages.append(SessionMessage(role="assistant", text=content if isinstance(content, str) else "", timestamp=item.get("timestamp"),
                                           model=item.get("model")))
    return SessionRecord(provider="gemini", session_id=session_id, source_path=str(path), model=model, messages=messages)


def _claude_message(entry: dict[str, Any]) -> SessionMessage | None:
    """One entry of a transcript of Claude Code, or of Cowork, which runs it and spells some marks its own way. What a
    subagent was told, what the program itself put in the user's place, and an error in the answer's place are marked, so
    that iter_prompt_turns leaves them out: Cowork's were not, and stood in the store as the user's words."""
    kind, message = entry.get("type"), _as_dict(entry.get("message"))
    if kind not in ("user", "assistant"):
        return None
    extra: dict[str, Any] = {"is_sidechain": True} if entry.get("isSidechain") or entry.get("parent_tool_use_id") else {}
    said_by = effort = None
    if kind == "assistant":
        # `effort` is a TOP-LEVEL key on the assistant entry (sibling of
        # `message`), NOT inside message. Re-counted over the whole live
        # corpus 2026-07-31 (5,360 files under ~/.claude/projects):
        # 17,282 top-level `effort` values (xhigh 13,858 / high 2,269 /
        # low 1,155), every single one on type="assistant" — and ZERO
        # `message.effort` on the 258,975 entries that carry
        # `message.model`. Reading it inside `message` returns None
        # always, which reads as "this surface has no effort".
        said_by, effort = message.get("model"), entry.get("effort") or None
        if entry.get("isApiErrorMessage") or entry.get("is_api_error_message"):
            extra["is_api_error"] = True
    if said_by == "<synthetic>" or entry.get("isSynthetic"):
        # Written by the harness, not by a model: neither its model nor its effort means anything.
        extra["is_synthetic"] = True
        said_by = effort = None
    return SessionMessage(role=kind, text=_message_text(message.get("content")), timestamp=entry.get("timestamp") or entry.get("_audit_timestamp"),
                          model=said_by, effort=effort, extra=extra)


def parse_claude_code_session(path: Path) -> SessionRecord | None:
    rows = _json_lines(path)
    if rows is None:
        return None

    model = effort = entrypoint = None
    messages: list[SessionMessage] = []
    for entry in rows:
        entrypoint = entrypoint or entry.get("entrypoint")
        if (message := _claude_message(entry)) is None:
            continue
        messages.append(message)
        if message.model and not message.extra.get("is_api_error"):
            # Kept as a pair, so that iter_prompt_turns can never mix model-from-here with effort-from-there.
            model, effort = message.model, message.effort

    return SessionRecord(
        provider="claude", session_id=path.stem, source_path=str(path), model=model, effort=effort, messages=messages,
        # sdk-cli is `claude -p`, sdk-py/sdk-ts the Agent SDK; cli is a person in the TUI
        origin=(None if not entrypoint else "headless" if str(entrypoint).startswith("sdk") else "interactive"),
    )


# ---------------------------------------------------------------------------
# Codex IMPORTS Claude Code transcripts ("external agent sessions") into its own
# thread store, as ordinary rollout files that look exactly like native Codex
# sessions. Measured 2026-09-26: 8,428 of 10,164 prompt nodes filed under
# `codex` (82%) came from those mirrors -- the founder's CLAUDE conversations,
# ingested a second time and labelled as a different lab. The deep build mines
# cross-provider pairs (one question put to two labs), and a mirrored session
# is exactly that shape, so the duplication manufactures cross-provider
# evidence out of a single conversation.
#
# Provenance, not heuristic: Codex keeps a manifest of every imported thread.
# A thread in it is a re-synced mirror in its entirety (verified on the largest
# one: its latest "Codex" prompts are present verbatim in the Claude source), so
# the whole rollout is skipped. The in-file `<EXTERNAL SESSION IMPORTED>` marker
# is the fallback for a Codex home that has no manifest.
_IMPORT_MARKER = "<EXTERNAL SESSION IMPORTED>"
_IMPORT_MANIFEST = "external_agent_session_imports.json"
_imported_cache: dict[str, tuple[bytes, frozenset[str]]] = {}
_ROLLOUT_THREAD_RE = re.compile(
    r"-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")


def _codex_imported_thread_ids(rollout: Path) -> frozenset[str]:
    """Thread ids Codex imported from another agent, for the Codex home that
    owns `rollout`. Empty when there is no manifest or it cannot be read."""
    home = next((p.parent for p in rollout.parents if p.name == "sessions"), None)
    if home is None:
        return frozenset()
    manifest = home / _IMPORT_MANIFEST
    try:
        raw = manifest.read_bytes()
    except OSError:
        return frozenset()
    # KEYED ON CONTENT. Two stat-based keys were each broken by verify's codex
    # reader on 2026-09-27: mtime alone missed a rewrite inside one timestamp
    # tick, and (mtime_ns, size) still missed a SAME-SIZE rewrite in that tick.
    # Any stat key has that hole, because "stat unchanged" is exactly the case
    # that fails. Hashing costs 0.15 ms per call on the real 125 KB manifest,
    # ~2.3 s across a full 15.6k-rollout ingest that already reads gigabytes.
    import hashlib
    stamp = hashlib.blake2b(raw, digest_size=16).digest()
    key = str(manifest)
    hit = _imported_cache.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    # Wrong SHAPE is not wrong SYNTAX: `{"records": 1}` parses fine and then
    # crashed iteration with a TypeError (verify, codex reader, third pass).
    # Anything that is not a list of dicts contributes nothing.
    try:
        doc = parsed_json(raw.decode("utf-8"))
    except UnicodeDecodeError:
        doc = None
    records = doc.get("records") if isinstance(doc, dict) else None
    ids = frozenset(
        r["imported_thread_id"] for r in (records if isinstance(records, list) else [])
        if isinstance(r, dict) and isinstance(r.get("imported_thread_id"), str)
        and r["imported_thread_id"])
    _imported_cache[key] = (stamp, ids)
    return ids


def parse_codex_session(path: Path) -> SessionRecord | None:
    rows = _json_lines(path)
    if rows is None:
        return None

    session_id = path.stem
    model = effort = originator = None
    messages: list[SessionMessage] = []
    imported_marker_seen = False
    agent_authored = False

    for entry in rows:
        entry_type = entry.get("type")
        payload = _as_dict(entry.get("payload"))
        if payload.get("type") == "agent_message" and \
                str(payload.get("message") or "").strip() == _IMPORT_MARKER:
            imported_marker_seen = True
        if entry_type == "session_meta":
            # AN AGENT IN THE USER SEAT. Codex records subagent and
            # approval-reviewer sessions with the PARENT AGENT's instruction
            # as the "user" turn. Measured 2026-09-28: 45 such sessions
            # (41 thread_spawn, 3 guardian approval reviews, 1 review) had
            # put 257 agent-written prompts into the founder's prompt index.
            # Reported by a peer session; provenance, not phrasing.
            if _as_dict(payload.get("source")).get("subagent") or \
                    payload.get("thread_source") in ("subagent", "guardian_review"):
                agent_authored = True
            named = payload.get("id")
            session_id = named if named and isinstance(named, str) else session_id
            originator = payload.get("originator") or originator
        elif entry_type == "turn_context":
            # `turn_context` is running state: it announces the model AND
            # the reasoning effort in force from here on. Counted over the
            # live corpus 2026-07-31 (1,656 rollouts): 3,856 turn_context
            # payloads, every `effort` in the corpus on one of them, and
            # payload.effort present, non-empty and EQUAL to
            # payload.collaboration_mode.settings.reasoning_effort on all
            # 3,856 (xhigh 2,288 / high 1,104 / medium 463 / max 1). The
            # nested copy is read too so a rollout that carries only it
            # still lands — no such rollout exists today, so that branch is
            # covered by a fixture, not by the corpus.
            if (named := payload.get("model")) and named != model:
                model, effort = named, None         # another model does not think as hard as the one before it did
            settings = _as_dict(_as_dict(payload.get("collaboration_mode")).get("settings"))
            candidate_effort = payload.get("effort") or settings.get("reasoning_effort")
            if isinstance(candidate_effort, str) and candidate_effort:
                effort = candidate_effort
        # Its "reasoning" items are not read: they come before the answer and would be taken for it.
        elif entry_type == "response_item" and payload.get("type") == "message" and payload.get("role") in ("user", "assistant"):
            answered = payload["role"] == "assistant"
            messages.append(SessionMessage(role=payload["role"], text=_message_text(payload.get("content")), timestamp=entry.get("timestamp"),
                                           model=model if answered else None, effort=effort if answered else None,
                                           extra={"is_commentary": True} if payload.get("phase") == "commentary" else {}))

    # A mirrored Claude session is not Codex usage (see _codex_imported_thread_ids).
    # EXACT match only. The first version also accepted
    # `path.stem.endswith(any id)`, a SUFFIX match: a short or malformed
    # manifest entry would have skipped any native rollout whose filename
    # happened to end with it. Caught by `verify` on its first real use
    # (codex reader, 2026-09-27); the tests had only ever used full UUIDs.
    _mirrors = _codex_imported_thread_ids(path)
    _m = _ROLLOUT_THREAD_RE.search(path.stem)
    if agent_authored or imported_marker_seen or session_id in _mirrors or (_m and _m.group(1) in _mirrors):
        return None

    return SessionRecord(
        provider="codex", session_id=session_id, source_path=str(path), model=model, effort=effort, messages=messages,
        # codex_exec is a headless run; subagent sessions never reach here (skipped above)
        origin=(None if originator is None else "headless" if originator == "codex_exec" else "interactive"),
    )


# To the last closing tag: the user can write one too, and a question about it was cut there.
_AGY_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*)\s*</USER_REQUEST>", re.DOTALL)

# agy records no model field anywhere in the transcript — the ONLY place the
# model appears is a `<USER_SETTINGS_CHANGE>` notice the harness injects into
# the user turn: "The user changed setting `Model Selection` from None to
# Gemini 3.1 Pro (High)." Measured on the live corpus 2026-07-31: present in
# 500/500 transcripts, exactly once each, always on user turn 0, values
# "Gemini 3.1 Pro (High)" (499) and "Gemini 3.6 Flash (Low)" (1). The trailing
# "(High)" is the effort; the notice string is stored VERBATIM as the model.
#
# This is running state, matching codex's turn_context: the notice announces
# the model in force from that turn onward, so it is applied forward and never
# backward. A transcript without the notice keeps model=None — the settings
# notice fires on CHANGE, so its absence means "unknown", not "the default".
_AGY_MODEL_CHANGE_RE = re.compile(
    r"changed setting `Model Selection` from .+? to (.+?)\.(?:\s|$)"
)


def _antigravity_model_notice(content: str) -> str | None:
    """Model string from an agy `<USER_SETTINGS_CHANGE>` notice, or None. It stands beside the request; the same words
    inside it are the user's, who quoted a notice."""
    m = _AGY_MODEL_CHANGE_RE.search(_AGY_USER_REQUEST_RE.sub("", content))
    if not m:
        return None
    value = m.group(1).strip()
    # Guard the degenerate captures: "None" is what the notice writes for the
    # *previous* setting, and a runaway match would swallow the rest of the
    # sentence. Anything that doesn't look like a short model name is refused
    # rather than stored as a model.
    if not value or value.lower() == "none" or len(value) > 60:
        return None
    return value


def _antigravity_user_text(content: str) -> str:
    """Extract the user's actual request from an antigravity USER_INPUT line.

    The `content` wraps the prompt in `<USER_REQUEST>…</USER_REQUEST>` followed
    by harness-injected `<ADDITIONAL_METADATA>` / `<USER_SETTINGS_CHANGE>` tags
    (local time, model-selection notices). Only the USER_REQUEST body is the
    user's voice — the rest is scaffolding the lens must not learn from. When
    no wrapper is present (older format), fall back to the raw content with any
    angle-bracket tag blocks stripped."""
    m = _AGY_USER_REQUEST_RE.search(content)
    if m:
        return m.group(1).strip()
    # Fallback: strip any <TAG>…</TAG> blocks, keep the remainder.
    return re.sub(r"<[A-Z_]+>.*?</[A-Z_]+>", "", content, flags=re.DOTALL).strip()


def parse_antigravity_session(path: Path) -> SessionRecord | None:
    """Parse an antigravity (agy) CLI transcript.

    Each conversation lives at
    `~/.gemini/antigravity-cli/brain/<conv_id>/.system_generated/logs/transcript.jsonl`
    — one JSON object per line with a `type`: `USER_INPUT` (the user's turn,
    content wrapped in `<USER_REQUEST>`), `PLANNER_RESPONSE` (the agent's
    reply), plus CONVERSATION_HISTORY / ERROR_MESSAGE / tool steps we skip.
    """
    rows = _json_lines(path)
    if rows is None:
        return None

    messages: list[SessionMessage] = []
    model: str | None = None
    for o in rows:
        kind = o.get("type")
        content = o.get("content")
        if kind == "USER_INPUT" and isinstance(content, str):
            # Read the settings notice BEFORE _antigravity_user_text strips the
            # metadata tags off — that strip is what has been discarding the
            # only model signal agy emits.
            model = _antigravity_model_notice(content) or model
            text = _antigravity_user_text(content)
            if text:
                messages.append(SessionMessage(role="user", text=text, timestamp=o.get("created_at")))
        elif kind == "PLANNER_RESPONSE" and isinstance(content, str) and content.strip():
            # The effort rides inside the model string ("... (High)").
            messages.append(SessionMessage(role="assistant", text=content.strip(), timestamp=o.get("created_at"), model=model))
    if not messages:
        return None

    # the brain/<id>/ dir (path = …/<id>/.system_generated/logs/transcript.jsonl)
    conv_id = path.parents[2].name if len(path.parents) > 2 else path.stem
    return SessionRecord(provider="antigravity", session_id=conv_id, source_path=str(path), model=model, messages=messages)


# Where agy keeps one transcript per conversation. Owned here and read by
# adapters.py too, so `status` counts exactly what ingest parses: the status
# adapter once kept its own path (conversations/*.pb), and after agy moved to
# .db files there it reported 0 agy transcripts while ingest read all 500.
ANTIGRAVITY_TRANSCRIPT_GLOB = "*/.system_generated/logs/transcript.jsonl"


def antigravity_brain_root() -> Path:
    return Path.home() / ".gemini" / "antigravity-cli" / "brain"


def parse_cowork_session(meta_path: Path) -> SessionRecord | None:
    meta = _as_dict(_json(meta_path))
    session_id = meta.get("sessionId")
    if not isinstance(session_id, str) or not session_id:
        return None
    # A long session goes on in a new audit.jsonl, and what came before it is moved to audit1.jsonl.
    parts = [p for p in (meta_path.with_suffix("") / n for n in ("audit1.jsonl", "audit.jsonl")) if p.exists()]
    read = [rows for p in parts if (rows := _json_lines(p)) is not None]
    if not read or len(read) < len(parts):
        return None

    messages: list[SessionMessage] = []
    model = meta.get("model")
    seen: set[str] = set()
    for entry in chain(*read):
        # Cowork writes a prompt down when it is typed, and again when the model takes it: with the same id.
        uuid = entry.get("uuid")
        if entry.get("isReplay") and isinstance(uuid, str) and uuid in seen:
            continue
        seen.add(str(uuid))
        if message := _claude_message(entry):
            messages.append(message)
            model = message.model or model
    return SessionRecord(provider="cowork", session_id=session_id, source_path=str(parts[-1]), model=model, messages=messages)


# Provider names appearing as a SPEAKER label — the tell that the founder pasted one
# model's answer in to compare across providers / get feedback (the cross-provider
# workflow). Distinguished from a genuine QUESTION about a model by the speaker-form
# (not "Model's keynote") plus a paste-sized body.
_PROVIDER_NAME = r"(claude|chat ?gpt|gpt-?\d[\w.]*|gpt|gemini|grok|deepseek|sonnet|opus|llama|mistral|qwen|perplexity)"
_CROSS_PROVIDER_PASTE_RE = re.compile(
    rf"(?:^|\n)[^\S\n]*{_PROVIDER_NAME}\s*:"                                              # "Gemini:" speaker label
    rf"|{_PROVIDER_NAME}\s+(?:says?|said|responded|replied|wrote)(?:\s+th(?:is|at))?\s*:"  # "Gemini says this:"
    rf"|\bfeedback\s+(?:for|on|to|from)\s+{_PROVIDER_NAME}\b"                              # "feedback for Gemini"
    rf"|\b(?:what|here'?s\s+what)\s+{_PROVIDER_NAME}\s+(?:said|says|thinks?|responded|wrote)\b"  # "what Gemini said"
    rf"|{_PROVIDER_NAME}'s\s+(?:response|answer|reply|take|verdict|critique|analysis|feedback|rebuttal)\b",  # "ChatGPT's response"
    re.IGNORECASE,
)


# Video/audio transcript outros captured as user turns ("Thank you for watching", "Please
# subscribe", …). Measured 2026-06-03: 30 such turns, all chatgpt-source — captured A/V
# content, NOT the founder's authored voice; the same artifact family as the gemini
# UI-button labels (#246). Anchored at the start + length-gated so a genuine "thanks for
# watching the demo, now do X" survives.
_VIDEO_OUTRO_RE = re.compile(
    r"^\s*(thank you for watching|thanks for watching|thank you so much for watching|"
    r"please (like and |like, comment and )?subscribe|don'?t forget to (like and )?subscribe|"
    r"see you (in the )?next (video|time|one)|thanks for listening|thank you for listening|"
    r"if you enjoyed this video)\b",
    re.IGNORECASE,
)


def is_cross_provider_paste(text: str) -> bool:
    """True when a role=user turn is a PASTED agent response the founder dropped in to
    compare across providers — labeled with a model as SPEAKER ("Gemini:", "Gemini says
    this:", "feedback for ChatGPT:", "Claude's response"). Another model's voice, NOT the
    founder's authored taste, so the lens must not learn from it (the #296 provenance
    finding 2026-06-03: the founder's real pasted-agent content is self-tagged
    cross-provider comparisons). PRECISE by design: requires the speaker-form AND a
    paste-sized body, so a genuine QUESTION about a model ("new releases from ChatGPT's
    keynote?", "what does Gemini think?") survives. Low-recall (caught ~0.10% of turns
    in the corpus check) with no measured false positives — a precise complement to the
    learned classifier, not the whole filter."""
    if not text or len(text) < 60:  # a bare question/mention is not a paste
        return False
    return bool(_CROSS_PROVIDER_PASTE_RE.search(text[:400]))


def _is_user_facing_prompt(message: SessionMessage, *, apply_dispatch_ledger: bool = True) -> bool:
    # `apply_dispatch_ledger` is True at INGEST (drop Trinity's replay before it
    # adds a duplicate node) and False on the RE-READ path (`is_user_facing_text`),
    # where the ledger would eat the user's ORIGINAL — see the clause at the end.
    # #260 do-operator invariant (LOAD-BEARING): only the user's OWN turns become
    # PromptNodes. Assistant/tool/system text is a model ACTION, never the user's
    # authored evidence — indexing it would train the lens on self-authored
    # tokens as if they were external observation ("taste echo chamber"). This
    # role gate is the single barrier; every ingest source routes through it.
    if message.role != "user":
        return False
    text = (message.text or "").strip()
    if not text:
        return False
    if message.extra.get("is_sidechain") or message.extra.get("is_synthetic"):
        return False
    # Drop tool-scaffolding prompts that Trinity (or another agent harness)
    # fired through the user's CLI: extractor calls, "You are ..." system
    # prompts, etc. Captured transcripts label them role=user because the CLI
    # sees them as the input, but they are not authored by the human and
    # would reach the lens as the user's words.
    lowered = text.lstrip().lower()
    if lowered.startswith(("you are ", "you will ")):
        return False
    # Structured-block markers a harness injects as role=user when its own
    # tool-use / automation machinery turns, not the user's voice. Per-source audit 2026-06-02 found each
    # source has its OWN block dialect the aggregate top-N missed: Codex emits
    # `<image …>` (43), `<turn_aborted>` (24), `<goal_context>` (21); Cowork emits
    # `<scheduled-task …>` (19) and `<uploaded_files>` (11). Verified pure blocks —
    # each turn's text IS the block (ends at the close tag), no user question
    # follows. `<uploaded_files>` additionally carries PII file paths (a legal-doc
    # filename) that must never reach the lens, so dropping it is privacy + purity.
    if lowered.startswith(("<task-notification>", "<task-id>", "<tool-use-id>",
                            "<command-name>", "<command-message>", "<local-command-stdout>",
                            "<local-command-stderr>", "<system-reminder>",
                            "<image", "<turn_aborted", "<goal_context",
                            "<scheduled-task", "<uploaded_files",
                            # Same harness-envelope family, found 2026-07-26 by the
                            # workstream-clustering probe: `<subagent_notification>`
                            # (88 nodes) was the SECOND-largest "workstream" in the
                            # last 90 days, and `<local-command-caveat>` (148) rode
                            # in with it. Neither is human-authored.
                            "<subagent_notification", "<local-command-caveat",
                            # Found 2026-08-01 by scripts/find_generator_families.py,
                            # which exists BECAUSE the two additions above were found
                            # by luck, months apart. 409 accepted nodes across six
                            # tags, every one verified by reading a real sample:
                            #   <recommended_plugins>  (338) harness block telling the
                            #       MODEL which plugins to suggest installing
                            #   <bash-input>/<bash-stdout> (46) bash-mode shell I/O —
                            #       same class as <local-command-stdout>, already here
                            #   <<autonomous-loop-dynamic>> (16) the /loop scheduler
                            #       sentinel; a human never types it
                            #   <user_shell_command> (5) command+result envelope
                            #   <user_action> (4) harness review wrapper carrying
                            #       another model's output
                            # `<role>` (1 node) was deliberately NOT added: it opens a
                            # role-play prompt template a user could plausibly paste.
                            "<recommended_plugins", "<bash-input", "<bash-stdout",
                            "<<autonomous-loop", "<user_shell_command", "<user_action")):
        return False
    # Meta-narrative + session-frame markers — synthesized by the harness,
    # not the user.
    # "[Request interrupted by user]" AND its "[Request interrupted by user for
    # tool use]" variant (94 corpus copies measured 2026-06-02 — the closing-
    # bracket-anchored form missed the longer one). Drop the bracket so both
    # land; a human never opens a prompt with this Claude Code session marker.
    # "[image #" AND "[image: source: /var/folders/…]" — Claude Code image
    # attachment markers (the colon form leaked 166 corpus copies, 2026-06-02).
    if lowered.startswith(("[request interrupted by user", "[image #", "[image:",
                            "stop hook feedback:", "this session is being continued",
                            "caveat:")):
        return False
    # Trinity dispatch verbs that escape the "you are / you will " filter —
    # patterns observed in the audit (Subagent V tick).
    if lowered.startswith(("look at these recurring", "read the image at", "for each durable fact",
                            # council_runner._NO_TOOLS_PREAMBLE: agy marks no session as headless, and the
                            # dispatch ledger forgets after a week
                            "answer from the text of this prompt only. do not run commands")):
        return False
    # Trinity's OWN test/dispatch sentinels that reach a provider CLI as
    # role=user (e.g. the antigravity E2E probe and council-readiness checks).
    # `agy`'s transcript captures every prompt Trinity sends it, so these would
    # otherwise land in the user's lens as if the user typed them (#268).
    if "trinity_agy_e2e" in lowered or lowered.startswith(
        ("reply with exactly:", "respond with exactly:")
    ):
        return False
    # Agent-harness instruction files + environment-context blocks captured as
    # role=user (Codex injects `# AGENTS.md instructions for <path>`; Claude
    # Code / Codex inject `<environment_context><cwd>…`).
    if lowered.startswith(("# agents.md", "<environment_context>", "<instructions>",
                            "<cwd>", "<env>")):
        return False
    # Slash-command skill bodies captured as role=user: when a user types
    # `/loop …`, the harness injects the expanded skill definition
    # (`# /loop — schedule a recurring or self-paced prompt\n\nParse …`) as the
    # turn text. That's the command DEFINITION, not the user's words — and it
    # repeats verbatim every invocation (the /loop body alone was stored 283 times). Match a markdown heading whose first token is a slash
    # command.
    if re.match(r"#\s*/[a-z][\w-]*\b", lowered):
        return False
    # Trinity's OWN lens-extraction prompts refer to the user in the third
    # person ("Find the idiosyncratic words this human introduces", "Compose a
    # TASTE PROFILE about this person", "Find OPEN LOOPS in this session"). A
    # real prompt doesn't call its author "the human"/"this person" or talk
    # about "this session" in the third person; an imperative that does is the
    # extractor talking, not the user.
    if lowered.startswith(
        ("find ", "identify ", "extract ", "list ", "compose ", "summarize ")
    ) and any(
        marker in lowered[:280]
        for marker in ("the human", "this human", "this person", "this session")
    ):
        return False
    # A harness echoing the user's lens back into its OWN prompt preamble:
    # Trinity's councils historically opened with — and the founder's autonomous
    # loop tooling still opens with — "The user has the following lens
    # (cross-domain constraints they live by): …". That's a GENERATED prompt
    # template (the lens piped back into a dispatch), captured role=user but
    # never human-authored. No human opens a prompt by narrating their own lens in 3rd person.
    if lowered.startswith("the user has the following lens"):
        return False
    # Agent-ops / dispatch-test / automation prompts — harness or loop control,
    # not human taste (#252 last-month sample: 16% of recent turns). Two shapes:
    # (a) output-format probes a human never types ("respond with the word HELLO
    # and nothing else", "output only OK") — used to test provider dispatch;
    # (b) automation continuations from a /loop-style driver ("continue with the
    # plan if currently paused", "continue from where you left off"). Bare
    # "continue"/"ok" are left alone (a human might type them) — dedup + the
    # cohesion guard handle those; here we match the distinctive control SHAPE.
    if (lowered.startswith(("respond with ", "reply with ", "output only", "output the word"))
            and any(s in lowered[:120] for s in ("nothing else", "single word", "the word", "only the"))):
        return False
    if lowered.startswith(("continue with the plan", "continue from where you left off",
                            "proceed with the plan", "continue the plan",
                            "continue until the goal is done")):  # Codex goal-loop driver (12)
        return False
    # The autonomous-loop DRIVER prompt: a `/loop` cron fires the SAME directive
    # verbatim every interval ("start new end to end flow to test the prod setup
    # in various environments … Improve usefulness."). It's harness automation,
    # never the human's authored taste, yet it lands role=user once per firing —
    # measured 2026-06-02 at 14 copies in the corpus + 150 prompt turns across 15
    # recent loop sessions, growing every firing (the "generator over generated"
    # recursion, same class as "the user has the following lens" above). The
    # opener is distinctive automation phrasing no human types to start a genuine
    # prompt; require the "test the prod setup" co-occurrence so a real prompt
    # that merely begins "start …" can't be eaten.
    if lowered.startswith("start new end to end flow") and "test the prod setup" in lowered[:160]:
        return False
    # TRINITY'S OWN LEDGER RESOLVER, read back as the user's behaviour. This is the
    # worst instance of the generator-over-generated recursion found so far, because
    # it contaminated the ONE behaviour-validated layer: `trust --build` (removed
    # 2026-12-22; its prompts are still in old transcripts) dispatched `_EXTRACT_PROMPT` ("A technical decision was contested. The contested claim: …")
    # via `claude -p`, the transcript is ingested as role=user, and the NEXT build's
    # `assemble_evidence` retrieves those prompts as "what the person did next".
    # Measured 2026-07-26: 118 such nodes, 37.1% of all evidence rows fed to the
    # resolver were machine-generated, 185 of 294 claims carried at least one, and 37
    # claims were resolved on machine-only evidence. Every build deepened it.
    if lowered.startswith("a technical decision was contested"):
        return False
    # The `ux-designer` /loop driver: a cron fires the same directive verbatim, 607
    # copies in the corpus and the single largest repeated CLI text. Same shape as the
    # "start new end to end flow" driver above.
    if lowered.startswith("ux-designer loop"):
        return False
    # A replay task's instruction (`eval-replay`, removed 2026-12-22), run headless through
    # the user's own CLIs: hq_126 sent ~190 of them in one run, each landing role=user. Requires the template's restore sentence so a human who types "make the
    # failing tests pass" is kept.
    if (lowered.startswith("# make the failing tests pass")
            and "do not edit the test files: they are restored" in lowered[:400]):
        return False
    # A code-review hook firing on every change: 1,748 nodes, the LARGEST cluster in
    # the last 90 days of "work". Requires the co-occurring machine preamble so a human
    # who genuinely types "review this change for security vulnerabilities" is kept —
    # the hook always emits its file manifest, a person never does.
    if (lowered.startswith("review this change for security vulnerabilities")
            and "changed files" in lowered[:400]):
        return False
    # A bare conversation-id hash captured as a prompt. gemini.google.com's
    # adapter over-captures Gemini's internal batchexecute RPCs (feature flags,
    # settings sync, telemetry) alongside real chat; for some of those the
    # extracted `user_text` is a `c_<hex>` conversation id, and 10 of them
    # reached the corpus as role=user prompts (measured 2026-06-01: gemini raw
    # captures are ~98% config RPCs; dedup + the empty-assistant-text skip catch
    # the rest, leaving these hashes as the one filterable residual). A 16-hex
    # conversation id is never something a human types — the purity barrier is
    # exactly where it gets dropped. Verified zero real prompts start with
    # `c_`+hex, so this can't eat a genuine prompt.
    if re.fullmatch(r"c_[0-9a-f]{6,}", lowered.strip()):
        return False
    # Gemini's web adapter over-captures the page's ACTION-BUTTON labels as if
    # they were typed prompts (same over-capture family as the `c_<hex>` ids and
    # the config RPCs). These are exact UI strings a human never types as a
    # standalone prompt — measured 2026-06-02 as the top kept gemini-source
    # texts: "Used an Assistant feature" ×414, "Start research" ×116, "Generate
    # Audio Overview" ×21, "Edit the research plan" ×14. Exact-match only, so a
    # genuine "start research on X" / "edit the research plan to add Y" survives
    # (the button label carries no object). The root fix is the adapter capturing
    # only chat RPCs (founder-gated); this is the same ingest-layer stopgap as
    # the c_<hex> drop above.
    _GEMINI_UI_ARTIFACTS = frozenset({
        "used an assistant feature",
        "start research",
        "generate audio overview",
        "edit the research plan",
    })
    if lowered.strip() in _GEMINI_UI_ARTIFACTS:
        return False
    # Video/audio transcript outros captured as user turns (not the founder's voice). The
    # captured ones are SHORT standalone outros; a genuine "thanks for watching the demo,
    # now do X" continues with a task and runs longer, so the length gate spares it.
    if len(text) < 60 and _VIDEO_OUTRO_RE.match(text):
        return False
    # A pasted cross-provider response (another model's voice the founder dropped in for
    # comparison/feedback) is not the founder's authored taste — drop it from the lens.
    if is_cross_provider_paste(text):
        return False
    # Trinity's OWN dispatches echoing back (2026-06-09). Every council member /
    # chairman prompt Trinity fires lands in that CLI's transcript as role=user — and
    # the worst case defeats every shape heuristic above: a task that quotes the
    # founder's ORIGINAL prompt verbatim (one 42-item run measured 40 replica nodes). No filter
    # can tell the founder's voice from its replay — but Trinity KNOWS what it
    # dispatched: providers record a normalized hash at dispatch time
    # (dispatch_ledger), and this gate drops matching turns within the TTL
    # window. Last check on purpose — it's the only one that stats a file.
    # READ-PATH GUARD (2026-06-15): the ledger is an INGEST-time dedup — it stops
    # Trinity's replay of a prompt from ADDING a duplicate node. At READ time it
    # CANNOT tell the user's ORIGINAL from Trinity's replay (both are the same
    # text → same hash), so re-applying it here DELETES the user's original from
    # the lens. The user's own cross-provider workflow (ask one model, run a
    # council) dispatches their question, which lands in the ledger, which then
    # eats their authored prompt — measured at 383 legit cross-domain prompts.
    # The original is already indexed + legitimate, and exact-text replicas are
    # collapsed by the clustering-input dedup, so the ledger is both redundant
    # AND harmful on re-read. Apply it only at ingest.
    if apply_dispatch_ledger:
        from .dispatch_ledger import is_trinity_dispatched

        if is_trinity_dispatched(text):
            return False
    return True


def is_user_facing_text(text: str) -> bool:
    """Re-apply the role=user scaffolding filter to a bare PromptNode text.

    `_is_user_facing_prompt` is the ingest-time gate, but the index it feeds is
    append-only: nodes captured under an OLDER, weaker filter persist until a
    full re-seed (cursor reset). The LENS-bearing read paths — agent search
    (`search_prompt_nodes`) and lens-build Stage 0 (`iter_turn_pairs`) — call
    this to drop already-poisoned scaffolding at *read* time, so every
    ingest-filter improvement becomes retroactively effective WITHOUT a forbidden
    re-ingest. This completes the partial `you are`/`you will` guard the search
    path opened ("guards already-poisoned PromptNodes until the user re-seeds").

    Text-only: a PromptNode is, by construction, a captured role=user turn, so we
    run the text-shape checks via a synthetic user message — the role /
    `is_sidechain` gates are already resolved at ingest and irrelevant on re-read.

    Skips the dispatch-ledger gate (`apply_dispatch_ledger=False`): that gate is
    ingest-only dedup and at read time it can't distinguish the user's original
    from Trinity's replay — applying it here eats the user's own prompts (see
    `_is_user_facing_prompt`).
    """
    return _is_user_facing_prompt(
        SessionMessage(role="user", text=text or ""), apply_dispatch_ledger=False
    )


def _is_substantive_assistant(message: SessionMessage) -> bool:
    if message.role != "assistant":
        return False
    if message.extra.get("is_sidechain") or message.extra.get("is_api_error") or message.extra.get("is_synthetic"):
        return False
    return bool(message.text and message.text.strip()) and quota_banner_kind(message.text) is None


def _attributed_identity(
    session: SessionRecord,
    messages: list[SessionMessage],
    msg_idx: int,
    until: int,
) -> tuple[str | None, str | None]:
    """The (model, effort) that answered the user turn at ``msg_idx``.

    Attribution order, and why:

      1. the next substantive assistant message before the user's next prompt
         (``until``) — that IS the answer to this prompt, so its model is the
         one that ran;
      2. the previous substantive assistant message — for a trailing prompt
         the user sent with no reply captured, the model in force is the one
         that just spoke;
      3. the session-level pair — the only signal claude.ai captures record,
         where model + effort live once per conversation.

    The pair is always taken from ONE source. Filling model from the next
    message and effort from the previous would mint a (model, effort) combo
    that never ran, and the disagreement ledger keys on exactly that pair.
    A source that has a model but no effort yields (model, None): effort
    unknown, not effort defaulted.
    """
    for j in range(msg_idx + 1, until):
        if _is_substantive_assistant(messages[j]) and messages[j].model:
            return messages[j].model, messages[j].effort
    for j in range(msg_idx - 1, -1, -1):
        if _is_substantive_assistant(messages[j]) and messages[j].model:
            return messages[j].model, messages[j].effort
    if session.model:
        return session.model, session.effort
    return None, None


def iter_prompt_turns(session: SessionRecord) -> Iterator[PromptTurn]:
    """Yield the user-facing prompts of a session.

    Excludes sidechain (subagent) turns, API-error responses, and empty messages.
    Each yielded turn includes the substantive assistant text immediately before
    and after, plus the
    (model, effort) pair that answered it when the transcript records one
    (see ``_attributed_identity``). Surfaces that record neither — every
    gemini.google.com capture — yield None for both.
    """
    messages = session.messages
    user_indices = [i for i, m in enumerate(messages) if _is_user_facing_prompt(m)]

    def said(places: range) -> str:
        """The first answer there. Codex also says what it is about to do: that is the answer only when no other came."""
        answers = [messages[j] for j in places if _is_substantive_assistant(messages[j])]
        return next((m for m in answers if not m.extra.get("is_commentary")), answers[0]).text if answers else ""
    for turn_index, (msg_idx, until) in enumerate(zip(user_indices, [*user_indices[1:], len(messages)], strict=False)):
        msg = messages[msg_idx]
        since = user_indices[turn_index - 1] if turn_index else -1
        # Between this prompt and the ones beside it: an answer further back is not what the user replied to.
        preceding = said(range(msg_idx - 1, since, -1))
        following = said(range(msg_idx + 1, until))
        model, effort = _attributed_identity(session, messages, msg_idx, until)
        yield PromptTurn(
            transcript_id=session.session_id,
            provider=session.provider,
            source_path=session.source_path,
            turn_index=turn_index,
            text=msg.text.strip(),
            timestamp=msg.timestamp,
            preceding_assistant_text=preceding,
            following_assistant_text=following,
            model=model,
            effort=effort,
            origin=getattr(session, "origin", None),
        )


# ---------------------------------------------------------------------------
# Claude.ai webapp export
# ---------------------------------------------------------------------------
# Format: single JSON array of conversations.
# Each conversation: {uuid, name, summary, created_at, updated_at, account, chat_messages[]}
# Each chat_message: {uuid, text, content[], sender ("human" or null), created_at, updated_at}
# Each content block: {type:"text", text, start_timestamp, ...}


def _claude_ai_effort(conv: dict[str, Any]) -> str | None:
    """Reasoning effort for a claude.ai conversation, or None.

    Counted on the live capture corpus 2026-07-31 (152 conversations in
    ~/.trinity/conversations/claude/, `_`-prefixed sentinels excluded):

      settings.effort_level        109  high 81 / max 22 / xhigh 5 / medium 1
                                        -> all five words parse
      settings.thinking_mode       145  auto 108 / extended 37  -> parse to "?"
      effective_thinking_mode       67  auto 66 / extended 1    -> parse to "?"

    So ``effort_level`` is the real effort field and ``thinking_mode`` is a
    DIFFERENT axis (whether extended thinking is engaged at all) whose
    vocabulary does not overlap low/medium/high/xhigh/max at any point. The
    thinking_mode fields are read as a fallback but gated on
    ``is_known_effort``, so today they contribute exactly zero values — the
    43 conversations with no effort_level keep effort=None ("not recorded")
    instead of being handed a word that only looks like coverage. The gate
    is what makes this safe to leave wired if Anthropic later moves the
    effort words into that field.
    """
    settings = _as_dict(conv.get("settings"))
    level = settings.get("effort_level")
    if isinstance(level, str) and is_known_effort(level):
        return level
    for candidate in (conv.get("effective_thinking_mode"), settings.get("thinking_mode")):
        if isinstance(candidate, str) and is_known_effort(candidate):
            return candidate
    return None


def _claude_conversation_dict_to_session(conv: dict[str, Any], path: Path) -> SessionRecord | None:
    """One claude.ai conversation: an element of the bulk export, or a file the old browser extension saved from
    ``GET /api/organizations/<org>/chat_conversations/<conv_id>``. The shape is the same."""
    session_id = conv.get("uuid")
    if not isinstance(session_id, str) or not session_id:
        return None
    # claude.ai records model + effort ONCE per conversation, not per message (verified 2026-07-31: no chat_message
    # carries a model key on any of 152 live captures), so the pair is stamped onto each assistant turn.
    model, effort = conv.get("model"), _claude_ai_effort(conv)
    messages: list[SessionMessage] = []
    for msg in _rows(conv.get("chat_messages")):
        asked = msg.get("sender") == "human"
        typed = msg.get("text")
        messages.append(SessionMessage(
            role="user" if asked else "assistant",
            text=_message_text(msg.get("content")) or (typed if isinstance(typed, str) else ""),
            timestamp=msg.get("created_at"),
            model=None if asked else model,
            effort=None if asked else effort,
        ))
    return SessionRecord(provider="claude_ai", session_id=session_id, source_path=str(path), model=model, effort=effort, messages=messages)


def parse_claude_ai_export(path: Path) -> Iterator[SessionRecord]:
    """Parse a Claude.ai webapp export (conversations.json): one record per conversation."""
    for conv in _rows(_json(path)):
        if rec := _claude_conversation_dict_to_session(conv, path):
            yield rec


def parse_captured_claude_conversation(path: Path) -> SessionRecord | None:
    """Parse a claude.ai conversation the old browser extension saved. None for its ``.stream.json`` files: they
    hold no ``chat_messages``."""
    raw = _as_dict(_json(path))
    return _claude_conversation_dict_to_session(raw, path) if "chat_messages" in raw else None


# ---------------------------------------------------------------------------
# ChatGPT webapp export
# ---------------------------------------------------------------------------
# Format: single JSON array of conversations.
# Each conversation has `mapping` (node graph) + `current_node`.
# To get linear order: walk parent links from current_node back to root, then reverse.


def _chatgpt_extract_text(content: Any) -> str:
    """Extract user-facing text from a ChatGPT message.content payload.

    content is typically: {content_type, parts: [str|dict]} OR a multimodal list.
    """
    if not isinstance(content, dict):
        return ""
    parts = content.get("parts")
    if not isinstance(parts, list):
        return ""
    chunks: list[str] = []
    for part in parts:
        if isinstance(part, str):
            stripped = part.strip()
            if stripped:
                chunks.append(stripped)
        elif isinstance(part, dict):
            text = part.get("text") or part.get("content") or ""
            if isinstance(text, str) and text.strip():
                chunks.append(text)
    return "\n".join(chunks).strip()


def _chatgpt_conversation_dict_to_session(conv: dict[str, Any], path: Path) -> SessionRecord | None:
    """One ChatGPT conversation: an element of the bulk export, or a file the old browser extension saved from
    ``GET /backend-api/conversation/<id>``. The shape is the same."""
    conv_id = conv.get("conversation_id") or conv.get("id")
    if not isinstance(conv_id, str) or not conv_id:
        return None
    mapping = conv.get("mapping")
    if not isinstance(mapping, dict):
        return None
    current_id = conv.get("current_node")
    if not isinstance(current_id, str) or current_id not in mapping:
        # Fall back: iterate mapping in insertion order
        ordered_ids = list(mapping.keys())
    else:
        ordered_ids = []
        seen: set[str] = set()
        cursor: Any = current_id
        while isinstance(cursor, str) and cursor in mapping and cursor not in seen:
            seen.add(cursor)
            ordered_ids.append(cursor)
            node = mapping[cursor]
            cursor = node.get("parent") if isinstance(node, dict) else None
        ordered_ids.reverse()

    messages: list[SessionMessage] = []
    model: str | None = None
    effort: str | None = None
    for node_id in ordered_ids:
        node = mapping.get(node_id)
        if not isinstance(node, dict):
            continue
        msg = node.get("message")
        if not isinstance(msg, dict):
            continue
        role = _as_dict(msg.get("author")).get("role")
        if role not in ("user", "assistant"):
            continue
        metadata = _as_dict(msg.get("metadata"))
        # Skip context the user never typed. ChatGPT injects custom instructions,
        # memory, and system setup as mapping nodes its OWN UI hides
        # (`is_visually_hidden_from_conversation`) — and crucially many carry
        # role="user" (the `is_user_system_message` custom-instruction node), so
        # the downstream role gate doesn't stop them. That text is not the user's
        # authored prompt and routinely holds PII (their name, profession,
        # preferences), so indexing it both poisons the lens with non-authored
        # tokens AND leaks personal data into everything built from it.
        # Found 2026-06-09 dogfooding the chatgpt.com export parser. None of these
        # hidden nodes is part of the visible conversation, so dropping them
        # matches what the user actually saw + typed.
        if metadata.get("is_visually_hidden_from_conversation") or metadata.get("is_user_system_message"):
            continue
        text = _chatgpt_extract_text(msg.get("content"))
        if not text and role != "user":
            continue
        model_slug = metadata.get("model_slug") or metadata.get("default_model_slug")
        if isinstance(model_slug, str) and not model:
            model = model_slug
        # chatgpt's effort field is per-message `metadata.thinking_effort`.
        # Measured 2026-07-31 across 96 live captures / 5,765 mapping nodes:
        # extended (4,803), standard (13), xhigh (3). Only "xhigh" is an
        # effort in the canonical vocabulary — "extended"/"standard" are
        # OpenAI's product-tier words on a different axis. Gate on
        # is_known_effort so the 4,816 non-effort rows stay None rather than
        # inflating an effort-coverage count with a word nothing can read.
        raw_effort = metadata.get("thinking_effort") or metadata.get("reasoning_effort")
        msg_effort = raw_effort if isinstance(raw_effort, str) and is_known_effort(raw_effort) else None
        if msg_effort and not effort:
            effort = msg_effort
        messages.append(SessionMessage(
            role=role,
            text=text,
            timestamp=msg.get("create_time"),
            model=model_slug,
            effort=msg_effort,
        ))
    return SessionRecord(provider="chatgpt", session_id=conv_id, source_path=str(path), model=model or conv.get("default_model_slug"),
                         effort=effort, messages=messages)


def parse_chatgpt_export(path: Path) -> Iterator[SessionRecord]:
    """Parse a ChatGPT webapp export (conversations*.json): one record per conversation."""
    for conv in _rows(_json(path)):
        if rec := _chatgpt_conversation_dict_to_session(conv, path):
            yield rec


def parse_captured_chatgpt_conversation(path: Path) -> SessionRecord | None:
    """Parse a ChatGPT conversation the old browser extension saved. None for its ``.stream.json`` files: they hold no
    ``mapping``."""
    return _chatgpt_conversation_dict_to_session(_as_dict(_json(path)), path)


# ---------------------------------------------------------------------------
# Gemini Takeout HTML (Google "My Activity" Material Design Lite export)
# ---------------------------------------------------------------------------
# Each `outer-cell` is one prompt + response activity entry.
# Google flattens multi-turn conversations into independent entries — each
# one becomes a 2-message session (user prompt + assistant response).




_GEMINI_OUTER_RE = re.compile(
    r'<div class="outer-cell mdl-cell mdl-cell--12-col mdl-shadow--2dp">(.*?)</div></div></div>',
    re.DOTALL,
)
_GEMINI_CONTENT_CELL_RE = re.compile(
    r'<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">(.*?)</div>',
    re.DOTALL,
)
# To the next `>`, or to the end when there is none: looking for one again from each `<` took time by the square.
_GEMINI_TAG_RE = re.compile(r"<[^>]+>?")
_GEMINI_WS_RE = re.compile(r"\s+")
_GEMINI_TS_RE = re.compile(
    r"([A-Z][a-z]{2}\s+\d{1,2},\s+\d{4},\s+\d{1,2}:\d{2}(?::\d{2})?\s*[AP]M(?:\s+[A-Z]{2,4})?)"
)
_GEMINI_TZ_OFFSETS = {
    "UTC": 0, "GMT": 0,
    "EDT": -4, "EST": -5,
    "CDT": -5, "CST": -6,
    "MDT": -6, "MST": -7,
    "PDT": -7, "PST": -8,
}


def _gemini_parse_takeout_timestamp(s: str) -> str | None:
    """Parse 'Apr 12, 2026, 3:34:31 PM EDT' → ISO8601 UTC."""
    import html as _html_mod
    from datetime import datetime, timedelta, timezone

    s = _html_mod.unescape(s).strip()
    tz_offset = 0
    for code, offset in _GEMINI_TZ_OFFSETS.items():
        if s.endswith(code):
            s = s[: -len(code)].strip()
            tz_offset = offset
            break
    for fmt in ("%b %d, %Y, %I:%M:%S %p", "%b %d, %Y, %I:%M %p"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=timezone.utc) - timedelta(hours=tz_offset)
            return dt.isoformat().replace("+00:00", "Z")
        except ValueError:
            continue
    return None


def _gemini_strip_html(s: str) -> str:
    import html as _html_mod

    s = _GEMINI_TAG_RE.sub(lambda tag: " " if tag[0].endswith(">") else tag[0], s)
    s = _html_mod.unescape(s)
    s = _GEMINI_WS_RE.sub(" ", s).strip()
    return s


# Group consecutive Gemini Takeout cells into one SessionRecord when they
# occur within this many seconds of each other. Google flattens multi-turn
# conversations into independent cells, but the timestamps on consecutive
# cells reveal the original threading: turns within a single conversation
# typically land seconds-to-minutes apart, while a new conversation usually
# starts hours later.
GEMINI_TAKEOUT_SESSION_GAP_SECONDS = 30 * 60  # 30 minutes


def _parse_gemini_takeout_cells(raw: str) -> list[dict[str, Any]]:
    """Extract every outer-cell as a dict: {prompt, response, ts_iso, native_id}."""
    cells: list[dict[str, Any]] = []
    for match in _GEMINI_OUTER_RE.finditer(raw):
        cell_html = match.group(1)
        content_cells = _GEMINI_CONTENT_CELL_RE.findall(cell_html)
        if not content_cells:
            continue
        main = content_cells[0]
        # Split prompt+timestamp (the head) from the response at the activity
        # TIMESTAMP, not at a <p> tag. The response is whatever the model
        # rendered — multi-paragraph <p>, attributed <p class="…">, <ol>/<ul>
        # lists, or a mix — and a <p>-tag boundary both TRUNCATED multi-part
        # responses AND (worse) spilled <p class>/list responses INTO the prompt
        # the lens learns from, because no bare <p> matched so the whole cell
        # became "head" (verified 2026-06-06: <p class>, <ol>, and <p>+<ol> all
        # corrupted the prompt or dropped the list). Everything after the
        # timestamp is the response, tag-stripped — uniform across all forms.
        # Anchor the timestamp search PAST the prompt link's </a> so a date
        # inside the prompt text isn't mistaken for the activity timestamp.
        a_end = main.find("</a>")
        ts_search_from = a_end + len("</a>") if a_end >= 0 else 0
        ts_match = _GEMINI_TS_RE.search(main, ts_search_from)
        if ts_match:
            head = main[: ts_match.end()]
            response_text = _gemini_strip_html(main[ts_match.end():])
        else:
            # No timestamp — fall back to the <p>-based split (legacy shape).
            p_matches = list(re.finditer(r"<p>(.*?)</p>", main, re.DOTALL))
            response_text = (
                _gemini_strip_html(" ".join(m.group(1) for m in p_matches))
                if p_matches else ""
            )
            head = main[: p_matches[0].start()] if p_matches else main

        ts_iso = _gemini_parse_takeout_timestamp(ts_match.group(1)) if ts_match else None

        prompt_html = head
        if ts_match:
            prompt_html = prompt_html.replace(ts_match.group(1), "")
        prompt_text = _gemini_strip_html(prompt_html)
        if prompt_text.startswith("Prompted "):
            prompt_text = prompt_text[len("Prompted "):]
        prompt_text = prompt_text.replace("Audio included.", "").strip()

        if not prompt_text and not response_text:
            continue

        native_id_match = re.search(r'href="https?://[^"]+/([^/"]+)"', head)
        native_id = native_id_match.group(1) if native_id_match else (ts_iso or "")
        if not native_id:
            continue

        cells.append({
            "prompt": prompt_text,
            "response": response_text,
            "ts_iso": ts_iso,
            "native_id": native_id,
        })
    return cells


_TAKEOUT_LAST = datetime.max.replace(tzinfo=timezone.utc)   # a cell with no time sorts after every dated one


def _parse_cell_ts(value: str | None) -> datetime | None:
    """A Takeout cell's time as an aware UTC datetime, or None when it has none.

    An aware time sorted against the naive datetime.max an undated cell stood in for raised TypeError, so one
    undated cell crashed the grouping (reproduced 2026-10-26). A naive value is read as UTC so every time compares."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _group_cells_into_sessions(cells: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group time-adjacent cells into sessions.

    Cells in the Takeout HTML are in reverse-chronological order. Sort
    ascending by timestamp, then start a new group whenever the gap to the
    previous cell exceeds GEMINI_TAKEOUT_SESSION_GAP_SECONDS or whenever
    a timestamp is missing.
    """
    timed = [(_parse_cell_ts(c["ts_iso"]), c) for c in cells]
    timed.sort(key=lambda pair: pair[0] or _TAKEOUT_LAST)

    groups: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    last_ts: datetime | None = None
    for ts, cell in timed:
        if not current:
            current = [cell]
            last_ts = ts
            continue
        gap = None
        if ts is not None and last_ts is not None:
            gap = (ts - last_ts).total_seconds()
        if gap is None or gap > GEMINI_TAKEOUT_SESSION_GAP_SECONDS:
            groups.append(current)
            current = [cell]
        else:
            current.append(cell)
        last_ts = ts
    if current:
        groups.append(current)
    return groups


def parse_gemini_takeout_html(path: Path) -> Iterator[SessionRecord]:
    """Parse a Gemini Takeout MyActivity.html file.

    Google flattens each conversation into separate prompt-and-response cells and drops the
    threading, so a gap of more than 30 minutes, or a cell without a time, starts a new session."""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    source_path = str(path)
    cells = _parse_gemini_takeout_cells(raw)
    if not cells:
        return

    groups = _group_cells_into_sessions(cells)

    for group in groups:
        if not group:
            continue
        first_native_id = group[0]["native_id"]
        session_id = f"gemini_takeout_{first_native_id}"

        messages: list[SessionMessage] = []
        for cell in group:
            if cell["prompt"]:
                messages.append(SessionMessage(
                    role="user",
                    text=cell["prompt"],
                    timestamp=cell["ts_iso"],
                ))
            if cell["response"]:
                messages.append(SessionMessage(
                    role="assistant",
                    text=cell["response"],
                    timestamp=cell["ts_iso"],
                ))
        if not messages:
            continue

        yield SessionRecord(provider="gemini", session_id=session_id, source_path=source_path, messages=messages)


# ---------------------------------------------------------------------------
# Gemini browser-capture parser (v1.8, task #135)
# ---------------------------------------------------------------------------
# Captures from gemini.google.com were saved by the browser extension
# removed on 2026-12-22 (its adapters/gemini.js). Unlike claude.ai / chatgpt.com (whose canonical
# state endpoints return the full message tree), Google's `batchexecute`
# RPC is reply-only on the response side — the user's prompt only lives
# in the outbound REQUEST body. The adapter best-effort extracts both:
#   * `user_text` from the form-encoded `f.req` body (request_body in
#     page-hook.js)
#   * `assistant_text` from the chunked length-prefixed JSON frames
#     (wrb.fr rows in the response body)
#
# Raw bodies are preserved in `_raw_body` + `_raw_request_body` so a
# future ingest run with an updated adapter can re-parse without
# re-capturing. Gemini's frame shape rotates across Google's frontend
# releases — keeping the raw decouples ingest from adapter shape.


# Why a parse produced no SessionRecord. A parser that answers only
# `None` conflates "this file is broken" with "this file is fine and
# simply carries nothing yet", and the caller then reports the second as
# the first. Measured 2026-07-31 over the live browser_gemini corpus
# (4,322 files): 1,582 parsed, 2,739 well-formed with no completed
# assistant turn, and 1 genuinely unreadable — the `_sidebar.json`
# sentinel, which is provider metadata rather than a conversation and is
# no longer walked at all (see watch_runtime._is_conversation_capture).
# So 2,740 files were reported as parse failures and at most one of them
# ever was. Parsers that can tell the two apart expose a `*_classified`
# variant returning one of these; `incremental_ingest` counts them in
# different buckets.
PARSE_OK = "ok"
PARSE_EMPTY = "empty"            # well-formed, carries no completed turn
PARSE_UNREADABLE = "unreadable"  # unreadable / not a recognizable capture


def parse_captured_gemini_conversation(path: Path) -> SessionRecord | None:
    """Parse a v1.8 browser-captured gemini.google.com conversation file.

    Wire shape is the adapter_stream payload written by
    the old extension's ``adapters/gemini.js`` — see module docstring above.
    Returns None if the file isn't a recognizable Gemini capture (no
    provider field, wrong provider, no conv_id, no assistant_text).
    Callers that need to know WHICH of those it was should use
    ``parse_captured_gemini_conversation_classified``.

    Each captured file is ONE turn (one batchexecute RPC = one user
    prompt + one assistant reply). Multi-turn conversations land as
    multiple files, each keyed by conv_id — overwrite-by-conv-id keeps
    only the latest turn on disk by design, mirroring the claude.ai /
    chatgpt.com canonical-write semantics.
    """
    return parse_captured_gemini_conversation_classified(path)[0]


def parse_captured_gemini_conversation_classified(
    path: Path,
) -> tuple[SessionRecord | None, str]:
    """``parse_captured_gemini_conversation`` + WHY it returned nothing.

    Gemini writes one capture file per batchexecute network frame and only
    some frames close out an assistant turn, so a well-formed capture with
    no ``assistant_text`` is the NORMAL majority case, not breakage —
    hence PARSE_EMPTY rather than PARSE_UNREADABLE for that branch.
    """
    raw = _as_dict(_json(path))
    if raw.get("provider") != "gemini":
        return None, PARSE_UNREADABLE
    conv_id = raw.get("conv_id")
    if not isinstance(conv_id, str) or not conv_id:
        return None, PARSE_UNREADABLE
    assistant_text = raw.get("assistant_text")
    if not isinstance(assistant_text, str) or not assistant_text.strip():
        # No prose extracted. Gemini has no canonical full-conversation
        # fetch, so the adapter writes a file per RPC frame and only about
        # half of them carry a finished assistant turn — this branch is the
        # ordinary shape of the source, NOT a parse failure. The raw capture
        # stays on disk so a future run with an updated extractor can pick
        # it up.
        return None, PARSE_EMPTY
    captured_at = raw.get("captured_at")
    user_text = raw.get("user_text")

    messages: list[SessionMessage] = []
    # User turn — only present when the adapter could extract it from the
    # batchexecute REQUEST body (page-hook.js snapshots init.body for
    # gemini.google.com fetches). Without this, the capture contributes
    # zero PromptTurn entries because iter_prompt_turns only yields
    # user-facing turns. Older captures (pre-v1.8 page-hook) won't have
    # this field; the assistant turn alone is still recorded as context
    # but yields no PromptTurn — that's the documented gemini reply-only
    # limitation.
    if isinstance(user_text, str) and user_text.strip():
        messages.append(SessionMessage(
            role="user",
            text=user_text.strip(),
            timestamp=captured_at,
        ))
    messages.append(SessionMessage(
        role="assistant",
        text=assistant_text.strip(),
        timestamp=captured_at,
    ))

    return SessionRecord(provider="gemini", session_id=conv_id, source_path=str(path), messages=messages), PARSE_OK
