"""The filter for harness text learns new shapes, and the prompt store keeps rows from before it
did. authorship.py therefore applies it again when the lens reads the store."""
from __future__ import annotations

from trinity_local.ingest import is_user_facing_text


# Real user prompt (must SURVIVE both read paths) + scaffolding shapes that the
# ingest filter learned AFTER these nodes were already indexed (must be DROPPED
# on read). Texts mirror the real-corpus top-excluded shapes.
_REAL = "find the bug in this function that crashes on empty input"
_SCAFFOLDING = [
    "You are one member of a multi-model council.\n\nTask:\nDo the thing.",
    "<goal_context>\nContinue working toward the active thread goal.\n</goal_context>",
    "Used an Assistant feature",
    "[Request interrupted by user for tool use]",
    "start new end to end flow to test the prod setup in various environments if "
    "currently paused. do actual work per what needs to be tested.",
]


def test_helper_matches_canonical_filter():
    """is_user_facing_text is the text-only projection of _is_user_facing_prompt."""
    from trinity_local.ingest import _is_user_facing_prompt
    from trinity_local.session_schema import SessionMessage

    for t in [_REAL, *_SCAFFOLDING, "", "  ", "ok"]:
        assert is_user_facing_text(t) == _is_user_facing_prompt(
            SessionMessage(role="user", text=t)
        ), f"wrapper diverged from canonical filter for {t[:40]!r}"
    # And the specific contract: real survives, every scaffolding shape drops.
    assert is_user_facing_text(_REAL) is True
    for s in _SCAFFOLDING:
        assert is_user_facing_text(s) is False, f"should drop {s[:40]!r}"
