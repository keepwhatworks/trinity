"""Tests for transcript ingestion parsers.

These are the highest-ROI tests in the project — the parsers are pure functions
that transform provider-specific JSON/JSONL into SessionRecord, and bugs here
propagate through the entire pipeline.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from trinity_local.ingest import (
    _message_text,
    parse_claude_code_session,
    parse_codex_session,
    parse_cowork_session,
    parse_gemini_cli_session,
)


# ---------------------------------------------------------------------------
# _message_text helper
# ---------------------------------------------------------------------------

class TestMessageText:
    def test_plain_string(self):
        assert _message_text("hello") == "hello"

    def test_content_blocks(self):
        blocks = [
            {"type": "text", "text": "First part."},
            {"type": "text", "text": "Second part."},
        ]
        assert _message_text(blocks) == "First part.\nSecond part."

    def test_empty_blocks_skipped(self):
        blocks = [
            {"type": "text", "text": "Keep this"},
            {"type": "text", "text": ""},
            {"type": "image", "source": {}},
        ]
        assert _message_text(blocks) == "Keep this"

    def test_none_returns_empty(self):
        assert _message_text(None) == ""

    def test_int_returns_empty(self):
        assert _message_text(42) == ""


# ---------------------------------------------------------------------------
# Gemini CLI parser
# ---------------------------------------------------------------------------

class TestParseGeminiCLI:
    def test_minimal_session(self, gemini_session_file: Path):
        session = parse_gemini_cli_session(gemini_session_file)
        assert session is not None
        assert session.provider == "gemini"
        assert session.session_id == "gemini-test-001"
        assert session.model == "gemini-2.5-pro"
        assert len(session.messages) == 2
        assert session.messages[0].role == "user"
        assert session.messages[1].role == "assistant"
        assert session.messages[1].model == "gemini-2.5-pro"

    def test_invalid_json_returns_none(self, tmp_path: Path):
        path = tmp_path / "bad.json"
        path.write_text("not json", encoding="utf-8")
        assert parse_gemini_cli_session(path) is None

    def test_missing_session_id_returns_none(self, tmp_path: Path):
        path = tmp_path / "no-id.json"
        path.write_text(json.dumps({"messages": []}), encoding="utf-8")
        assert parse_gemini_cli_session(path) is None


# ---------------------------------------------------------------------------
# Claude Code parser
# ---------------------------------------------------------------------------

class TestParseClaudeCode:
    def test_basic_session(self, claude_session_file: Path):
        session = parse_claude_code_session(claude_session_file)
        assert session is not None
        assert session.provider == "claude"
        assert session.session_id == "test-session-123"
        assert session.model == "claude-sonnet-4-20250514"

    def test_messages_parsed(self, claude_session_file: Path):
        session = parse_claude_code_session(claude_session_file)
        assert session is not None
        assert len(session.messages) == 3
        user_msg = session.messages[0]
        assert user_msg.role == "user"
        assert user_msg.text == "Fix the authentication bug"

    def test_missing_file_returns_none(self):
        assert parse_claude_code_session(Path("/nonexistent/file.jsonl")) is None


# ---------------------------------------------------------------------------
# Codex parser
# ---------------------------------------------------------------------------

class TestParseCodex:
    def test_basic_session(self, codex_session_file: Path):
        session = parse_codex_session(codex_session_file)
        assert session is not None
        assert session.provider == "codex"
        assert session.session_id == "codex-session-001"
        assert session.model == "o3"

    def test_messages_parsed(self, codex_session_file: Path):
        session = parse_codex_session(codex_session_file)
        assert session is not None
        # session_meta + turn_context don't produce messages, then user + assistant + function_call = 3
        roles = [m.role for m in session.messages]
        assert "user" in roles
        assert "assistant" in roles



# ---------------------------------------------------------------------------
# Cowork parser
# ---------------------------------------------------------------------------

class TestParseCowork:
    def test_basic_session(self, cowork_session_dir: Path):
        session = parse_cowork_session(cowork_session_dir)
        assert session is not None
        assert session.provider == "cowork"
        assert session.session_id == "cowork-session-001"
        assert session.model == "claude-sonnet-4-20250514"

    def test_messages_parsed(self, cowork_session_dir: Path):
        session = parse_cowork_session(cowork_session_dir)
        assert session is not None
        assert len(session.messages) == 2
        assert session.messages[0].role == "user"
        assert session.messages[1].role == "assistant"

    def test_missing_audit_returns_none(self, tmp_path: Path):
        """If audit.jsonl doesn't exist, return None."""
        meta_path = tmp_path / "local_no-audit.json"
        meta_path.write_text(json.dumps({"sessionId": "no-audit"}), encoding="utf-8")
        session_dir = tmp_path / "local_no-audit"
        session_dir.mkdir()
        # No audit.jsonl created
        assert parse_cowork_session(meta_path) is None



# ---------------------------------------------------------------------------
# Parsing-fix regressions (§8.3): sidechain, API-error, polymorphic content
# ---------------------------------------------------------------------------

class TestClaudeCodeParsingFixes:
    def test_sidechain_user_turn_tagged(self, tmp_path: Path):
        path = tmp_path / "sc-session.jsonl"
        with path.open("w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "user", "timestamp": "2026-05-01T00:00:00Z",
                "isSidechain": True,
                "message": {"role": "user", "content": "subagent prompt"},
            }) + "\n")
            f.write(json.dumps({
                "type": "user", "timestamp": "2026-05-01T00:00:01Z",
                "message": {"role": "user", "content": "real user prompt"},
            }) + "\n")
        session = parse_claude_code_session(path)
        assert session is not None
        assert len(session.messages) == 2
        assert session.messages[0].extra.get("is_sidechain") is True
        assert session.messages[1].extra.get("is_sidechain") is None

    def test_api_error_assistant_tagged(self, tmp_path: Path):
        path = tmp_path / "api-err-session.jsonl"
        with path.open("w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "assistant", "timestamp": "2026-05-01T00:00:00Z",
                "isApiErrorMessage": True,
                "message": {
                    "model": "<synthetic>",
                    "content": [{"type": "text", "text": "API Error: 404 not found"}],
                },
            }) + "\n")
        session = parse_claude_code_session(path)
        assert session is not None
        assert len(session.messages) == 1
        msg = session.messages[0]
        assert msg.extra.get("is_api_error") is True
        assert msg.extra.get("is_synthetic") is True
        assert msg.model is None  # synthetic model not propagated

    def test_polymorphic_content_text_blocks_only(self, tmp_path: Path):
        path = tmp_path / "poly-session.jsonl"
        with path.open("w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "assistant", "timestamp": "2026-05-01T00:00:00Z",
                "message": {
                    "model": "claude-sonnet-4-20250514",
                    "content": [
                        {"type": "text", "text": "Reading file..."},
                        {"type": "tool_use", "id": "t1", "name": "read", "input": {"path": "x"}},
                        {"type": "text", "text": "Done."},
                    ],
                },
            }) + "\n")
        session = parse_claude_code_session(path)
        assert session is not None
        msg = session.messages[0]
        # text blocks concatenated, tool_use blocks excluded from text
        assert msg.text == "Reading file...\nDone."


class TestIterPromptTurns:
    def test_excludes_sidechain_and_api_errors(self, tmp_path: Path):
        from trinity_local.ingest import iter_prompt_turns
        path = tmp_path / "mixed-session.jsonl"
        entries = [
            {"type": "user", "timestamp": "t0", "isSidechain": True,
             "message": {"role": "user", "content": "subagent prompt"}},
            {"type": "user", "timestamp": "t1",
             "message": {"role": "user", "content": "real prompt one"}},
            {"type": "assistant", "timestamp": "t2",
             "message": {"model": "claude-x", "content": [{"type": "text", "text": "First answer."}]}},
            {"type": "user", "timestamp": "t3",
             "message": {"role": "user", "content": "real prompt two"}},
            {"type": "assistant", "timestamp": "t4", "isApiErrorMessage": True,
             "message": {"model": "<synthetic>", "content": [{"type": "text", "text": "API Error"}]}},
            {"type": "assistant", "timestamp": "t5",
             "message": {"model": "claude-x", "content": [{"type": "text", "text": "Second answer."}]}},
        ]
        with path.open("w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")
        session = parse_claude_code_session(path)
        assert session is not None
        turns = list(iter_prompt_turns(session))
        assert len(turns) == 2
        assert turns[0].text == "real prompt one"
        assert turns[0].turn_index == 0
        assert turns[0].following_assistant_text == "First answer."
        assert turns[1].text == "real prompt two"
        assert turns[1].turn_index == 1
        assert turns[1].preceding_assistant_text == "First answer."
        # API-error skipped, so the next substantive assistant is "Second answer."
        assert turns[1].following_assistant_text == "Second answer."

    def test_empty_user_messages_excluded(self, tmp_path: Path):
        from trinity_local.ingest import iter_prompt_turns
        path = tmp_path / "empty-session.jsonl"
        entries = [
            {"type": "user", "timestamp": "t0", "message": {"role": "user", "content": "   "}},
            {"type": "user", "timestamp": "t1", "message": {"role": "user", "content": "real"}},
        ]
        with path.open("w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")
        session = parse_claude_code_session(path)
        assert session is not None
        turns = list(iter_prompt_turns(session))
        assert len(turns) == 1
        assert turns[0].text == "real"

    def test_works_across_providers(self, codex_session_file: Path):
        """iter_prompt_turns is provider-agnostic — works on any SessionRecord."""
        from trinity_local.ingest import iter_prompt_turns
        session = parse_codex_session(codex_session_file)
        assert session is not None
        turns = list(iter_prompt_turns(session))
        # codex fixture has one user message
        assert len(turns) == 1
        assert turns[0].provider == "codex"
        assert turns[0].text == "Write a test for the auth module"


# ---- what each program marks in its own way (release sweep of 1.8.1, 2026-12-28) ----------------

def _cowork(tmp_path: Path, **parts: list[dict]) -> list:
    from trinity_local.ingest import iter_prompt_turns
    (tmp_path / "local_c").mkdir()
    (tmp_path / "local_c.json").write_text(json.dumps({"sessionId": "c"}))
    for name, rows in parts.items():
        (tmp_path / "local_c" / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    session = parse_cowork_session(tmp_path / "local_c.json")
    return list(iter_prompt_turns(session)) if session else []


def _said(role: str, text: str, **marks) -> dict:
    return {"type": role, "message": {"role": role, "content": text, "model": "claude-x"}, "_audit_timestamp": "2026-03-07T10:00:00Z", **marks}


@pytest.mark.parametrize("mark", [{"isSidechain": True}, {"parent_tool_use_id": "toolu_1"}, {"isSynthetic": True}])
def test_what_cowork_puts_in_the_users_place_is_not_the_users(tmp_path, mark):
    turns = _cowork(tmp_path, audit=[_said("user", "written for a subagent, or by the program", **mark), _said("user", "typed by a person", parent_tool_use_id=None)])
    assert [t.text for t in turns] == ["typed by a person"] and turns[0].timestamp == "2026-03-07T10:00:00Z"


@pytest.mark.parametrize("mark", [{"is_api_error_message": True}, {"isApiErrorMessage": True}, {"message": {"model": "<synthetic>", "content": "API Error: 529"}}])
def test_an_error_in_cowork_is_no_answer(tmp_path, mark):
    turns = _cowork(tmp_path, audit=[_said("user", "a question"), {**_said("assistant", "API Error: 529"), **mark}, _said("assistant", "the answer")])
    assert [t.following_assistant_text for t in turns] == ["the answer"]


def test_a_prompt_that_cowork_writes_down_twice_is_one_prompt(tmp_path):
    turns = _cowork(tmp_path, audit=[_said("user", "go on", uuid="1"), _said("user", "go on", uuid="1", isReplay=True), _said("assistant", "done"),
                                     _said("user", "go on", uuid="2"), _said("user", "only its copy is here", uuid="3", isReplay=True)])
    assert [(t.text, t.following_assistant_text) for t in turns] == [("go on", "done"), ("go on", ""), ("only its copy is here", "")]


def test_a_long_cowork_session_is_read_from_its_first_file(tmp_path):
    """Only the later one was, and the place in both was written down as read."""
    turns = _cowork(tmp_path, audit1=[_said("user", "first"), _said("assistant", "one")], audit=[_said("user", "second"), _said("assistant", "two")])
    assert [(t.turn_index, t.text, t.preceding_assistant_text, t.following_assistant_text) for t in turns] == [(0, "first", "", "one"), (1, "second", "one", "two")]


def _codex(tmp_path: Path, *rows: tuple[str, dict]) -> list:
    from trinity_local.ingest import iter_prompt_turns
    path = tmp_path / "rollout-x.jsonl"
    path.write_text("".join(json.dumps({"type": kind, "payload": payload}) + "\n" for kind, payload in rows))
    session = parse_codex_session(path)
    assert session is not None
    return list(iter_prompt_turns(session))


def _item(role: str, text: str, **more) -> tuple[str, dict]:
    return "response_item", {"type": "message", "role": role, "content": [{"type": "text", "text": text}], **more}


def test_what_codex_says_on_the_way_is_not_its_answer(tmp_path):
    turns = _codex(tmp_path, _item("user", "why is it red"), _item("assistant", "I will look at the log", phase="commentary"),
                   _item("assistant", "A test fails", phase="final_answer"), _item("user", "then fix it"), _item("assistant", "I will fix it", phase="commentary"),
                   _item("user", "stop"))
    assert [t.following_assistant_text for t in turns] == ["A test fails", "I will fix it", ""]
    assert [t.preceding_assistant_text for t in turns] == ["", "A test fails", "I will fix it"]


def test_another_codex_model_does_not_get_the_effort_of_the_one_before(tmp_path):
    turns = _codex(tmp_path, ("turn_context", {"model": "a", "effort": "high"}), _item("user", "one"), _item("assistant", "1"),
                   ("turn_context", {"model": "a"}), _item("user", "two"), _item("assistant", "2"),
                   ("turn_context", {"model": "b"}), _item("user", "three"), _item("assistant", "3"))
    assert [(t.model, t.effort) for t in turns] == [("a", "high"), ("a", "high"), ("b", None)]


def test_a_quoted_notice_and_a_quoted_tag_are_the_users_words(tmp_path):
    from trinity_local.ingest import iter_prompt_turns, parse_antigravity_session
    notice = "The user changed setting `Model Selection` from None to {}. Thanks"
    path = tmp_path / "s1" / ".system_generated" / "logs" / "transcript.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in (
        {"type": "USER_INPUT", "content": f"<USER_REQUEST>\nWhat does </USER_REQUEST> mean, and this: {notice.format('Fake')}?\n</USER_REQUEST>\n"
                                          f"<USER_SETTINGS_CHANGE>\n{notice.format('Real (High)')}\n</USER_SETTINGS_CHANGE>"},
        {"type": "PLANNER_RESPONSE", "content": "it closes the request"},
        {"type": "USER_INPUT", "content": f"<USER_REQUEST>\nExplain: {notice.format('Fake')}\n</USER_REQUEST>"},
        {"type": "PLANNER_RESPONSE", "content": "a notice"})))
    first, second = iter_prompt_turns(parse_antigravity_session(path))
    assert first.text == f"What does </USER_REQUEST> mean, and this: {notice.format('Fake')}?"
    assert (first.model, second.model) == ("Real (High)", "Real (High)")


@pytest.mark.parametrize("number, day", [(1700000000, "2023-11-14"), (1609459200000, "2021-01-01"), (1609459200000000, "2021-01-01"),
                                         (1700000000000000000, "2023-11-14"), (1700000000.5, "2023-11-14"), (1e300, None), (True, None), (float("nan"), None), ([1], None)])
def test_a_time_written_as_a_number_is_a_time(number, day):
    """It was dropped, and a prompt of years ago was dated the day it was read."""
    from trinity_local.session_schema import SessionMessage
    at = SessionMessage(role="user", timestamp=number).timestamp
    assert at is None if day is None else at.startswith(day)


def test_one_line_python_refuses_to_read_costs_that_line(tmp_path):
    from trinity_local.ingest import iter_prompt_turns
    path = tmp_path / "s.jsonl"
    rows = [json.dumps({"type": "user", "message": {"content": t}}) for t in ("before", "after")]
    path.write_text("\n".join([rows[0], '{"n": 1' + "0" * 5000 + "}", "[" * 200_000, rows[1]]))
    assert [t.text for t in iter_prompt_turns(parse_claude_code_session(path))] == ["before", "after"]
