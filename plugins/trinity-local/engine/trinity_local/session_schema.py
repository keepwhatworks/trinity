from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def as_time(value: Any) -> str | None:
    """A time as ISO text. Some programs write a number of seconds, and others count in thousandths, millionths or
    billionths; None for what is no time."""
    if isinstance(value, str) or isinstance(value, bool) or not isinstance(value, (int, float)):
        return value if isinstance(value, str) else None
    try:
        for _ in range(3):
            if value > 1e11:        # in seconds, more than three thousand years from now
                value /= 1000
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def _drop_what_is_no_text(thing: SessionMessage | SessionRecord) -> None:
    """A transcript may hold anything where a time or a model belongs. What is neither text nor a time was not said."""
    if isinstance(thing, SessionMessage):
        thing.timestamp = as_time(thing.timestamp)
    for name in ("model", "effort"):
        if not isinstance(getattr(thing, name, ""), str):
            setattr(thing, name, None)


@dataclass
class SessionMessage:
    role: str
    text: str = ""
    timestamp: str | None = None
    model: str | None = None
    effort: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _drop_what_is_no_text(self)


@dataclass
class SessionRecord:
    provider: str
    session_id: str
    source_path: str
    model: str | None = None
    effort: str | None = None
    messages: list[SessionMessage] = field(default_factory=list)
    # How the session was started, from the transcript's own metadata: "interactive" (a person
    # at the CLI), "headless" (`claude -p` / `codex exec`), or None when the transcript does not
    # say. Stored at ingest because CLIs delete old transcripts, and the "only the founder" lens
    # filter (authorship.py, amd_0310) still needs it after they are gone.
    origin: str | None = None

    def __post_init__(self) -> None:
        _drop_what_is_no_text(self)


_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def is_known_effort(value: str | None) -> bool:
    """True for a reasoning level. Ingest asks before storing a provider's field as an effort:
    claude.ai's `thinking_mode` (auto, extended) and chatgpt's `thinking_effort` (extended,
    standard) are other axes, and copying them would only look like coverage."""
    return (value or "").strip().lower() in _EFFORTS


@dataclass
class PromptTurn:
    """A single user-facing prompt extracted from a transcript.

    Sidechain (subagent) turns and API-error responses are excluded by iter_prompt_turns.

    ``model`` / ``effort`` are the RAW provider strings for the model that answered this prompt,
    never normalised here. Both are OPTIONAL and are None on every
    surface that doesn't record them — notably gemini.google.com captures,
    which carry no model or effort field anywhere in the payload. A None here
    means "not recorded", never "default model".

    They are attributed as a PAIR from a single source message (see
    ``iter_prompt_turns``): taking the model from one message and the effort
    from another would synthesise an identity that never ran.
    """
    transcript_id: str
    provider: str
    source_path: str
    turn_index: int
    text: str
    timestamp: str | None = None
    preceding_assistant_text: str = ""
    following_assistant_text: str = ""
    model: str | None = None
    effort: str | None = None
    # How the session was started, from the transcript's own metadata: "interactive" (a person
    # at the CLI), "headless" (`claude -p` / `codex exec`), or None when the transcript does not
    # say. Stored at ingest because CLIs delete old transcripts, and the "only the founder" lens
    # filter (authorship.py, amd_0310) still needs it after they are gone.
    origin: str | None = None
