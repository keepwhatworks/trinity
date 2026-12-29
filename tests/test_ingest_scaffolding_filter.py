"""#248: _is_user_facing_prompt catches the scaffolding classes that slipped
the corpus-purity floor and concentrated into near-pure junk basins —
AGENTS.md / <environment_context> dumps, Trinity's own third-person extraction
prompts, and slash-command skill bodies. Plus: basin clustering dedups exact
texts so a prompt repeated 100s of times isn't a pseudo-cluster.
"""
from __future__ import annotations

import pytest

from trinity_local.ingest import _is_user_facing_prompt
from trinity_local.session_schema import SessionMessage


def _filtered(text: str) -> bool:
    """True when the text is REJECTED as non-user (scaffolding)."""
    return not _is_user_facing_prompt(SessionMessage(role="user", text=text))


SCAFFOLDING = [
    "# AGENTS.md instructions for /Users/example/projects/trinity-local\n\n<INSTRUCTIONS>",
    "<environment_context>\n  <cwd>/Users/example</cwd>\n  <shell>zsh</shell>",
    "Find the idiosyncratic words and frames this human introduces.\n\nDO NOT include",
    "Find structural analogies the human draws BETWEEN UNRELATED DOMAINS.",
    "Find places where the human was WRONG, accepted the correction, and updated.",
    "Find OPEN LOOPS in this session — explicit forward-looking commitments the user made",
    "Compose a 4–6 paragraph TASTE PROFILE about this person, in third person.",
    "# /loop — schedule a recurring or self-paced prompt\n\nParse the input",
    "# /council — launch a council\n\nDispatch members",
    # Agent-ops / dispatch-test / automation control (#252) — not human taste.
    "respond with the word HELLO and nothing else",
    "respond with the single word OK and nothing else",
    "output only the word DONE",
    "continue with the plan if currently paused. do actual work",
    "continue from where you left off.",
    "proceed with the plan",
    # The autonomous-loop DRIVER prompt — a `/loop` cron fires this verbatim every
    # interval; it's harness automation, never the human's taste, yet lands
    # role=user once per firing (measured 2026-06-02: 14 corpus copies + 150
    # prompt turns across 15 recent loop sessions, growing each firing).
    "start new end to end flow to test the prod setup in various environments if "
    "currently paused. do actual work per what needs to be tested without skipping "
    "or doing trivial tasks and actually test all functionality in the browser. "
    "Improve usefulness.",
    # A harness echoing the user's lens back into its prompt preamble — the
    # "generator over generated" recursion. 40 such nodes were a live basin's
    # representative threads (2026-06-01 topology audit). Never human-authored.
    "The user has the following lens (cross-domain constraints they live by):\n\n  - infrastructure over features",
    # `you are …` / `you will …` system prompts — the highest-VOLUME scaffolding
    # on the antigravity source: `agy`'s transcript captures every council
    # member/chairman prompt Trinity dispatches to Gemini, and 93 of 238 sessions
    # (39%, measured 2026-06-01) are exactly these. If the `you are ` gate
    # regressed, Trinity's OWN council scaffolding would flood the founder's lens
    # as if they'd typed it (#268 self-pollution). The binding pattern was
    # untested until now.
    "You are one member of a multi-model council.\n\nTask:\nExplain the difference between a list and a tuple in Python.",
    "You are the primary council synthesizer for a SPECIFIC user. Your job is to pick the answer that best fits THIS user.",
    "You will act as a strict code reviewer. Flag every bug.",
    # Claude Code injects its own tool-use / session machinery as role=user —
    # these arrive in EVERY agent session (incl. the autonomous loop's own) and
    # would poison rejections.jsonl / vocabulary if indexed as the user's voice.
    "<task-notification>\n<task-id>abc123</task-id>\n<status>completed</status>\n</task-notification>",
    "<system-reminder>The task tools haven't been used recently.</system-reminder>",
    # Trinity's own dispatch/E2E sentinels reaching a provider CLI as role=user.
    "reply with exactly: TRINITY_AGY_E2E_OK",
    # gemini.google.com's adapter over-captures Gemini's internal batchexecute
    # config/telemetry RPCs as if they were chat. For some, the extracted
    # user_text is a `c_<hex>` conversation id; 10 reached the corpus as role=user
    # prompts (measured 2026-06-01). A hex conversation id is never a human
    # prompt — if this gate regressed, every config-RPC capture that slips the
    # empty-assistant-text skip would index its conversation hash as the founder's
    # voice. Untested until now.
    "c_087a73a78d0e878f",
    "c_cfa4ab2955280534",
    "C_FFC5FA2446DA491C",  # case-insensitive: capture casing varies
    # Claude Code's "[Request interrupted by user]" session marker AND its
    # "… for tool use]" variant — the closing-bracket-anchored form missed the
    # longer one, which leaked 94 corpus copies (2026-06-02).
    "[Request interrupted by user]",
    "[Request interrupted by user for tool use]",
    # Gemini's web adapter captures the page's ACTION-BUTTON labels as prompts
    # (same over-capture family as the c_<hex> ids). Top kept gemini-source
    # texts 2026-06-02: a human never types these exact UI strings standalone.
    "Used an Assistant feature",
    "Start research",
    "Generate Audio Overview",
    "Edit the research plan",
    # Per-SOURCE harness blocks the aggregate audit missed (2026-06-02): each
    # source has its own dialect, all captured role=user as pure blocks.
    "<image name=[Image #1]>\n</image>\n<image name=[Image #2]>\n</image>",  # Codex
    "<turn_aborted>\nThe user interrupted the previous turn on purpose.\n</turn_aborted>",  # Codex
    "<goal_context>\nContinue working toward the active thread goal.\n</goal_context>",  # Codex/loop
    '<scheduled-task name="morning-status" file="/x/SKILL.md">\ndo the thing\n</scheduled-task>',  # Cowork
    "<uploaded_files>\n<file><file_path>/Users/x/legal_doc.pdf</file_path></file>\n</uploaded_files>",  # Cowork (PII paths)
    "[Image: source: /var/folders/2j/0h80kj8566n993ygnbzq8gn00000/T/x.png]",  # Claude Code "[image:" form
    "continue until the goal is done",  # Codex goal-loop driver
    # One text for each remaining phrase of the filter (tests/test_every_pattern_has_its_text.py asks for them).
    "<task-id>abc123</task-id>", "<tool-use-id>toolu_01</tool-use-id>",
    "<command-name>/clear</command-name>", "<command-message>loop is running\u2026</command-message>",
    "<local-command-stdout>Set model to opus</local-command-stdout>", "<local-command-stderr>no such file</local-command-stderr>",
    '<subagent_notification>{"agent_id":"1","status":"done"}</subagent_notification>',
    "<local-command-caveat>The messages below were generated by the user while running local commands.</local-command-caveat>",
    "<recommended_plugins>\nThese plugins are not installed.\n</recommended_plugins>",
    "<bash-input>git status</bash-input>", "<bash-stdout>On branch main</bash-stdout>",
    "<<autonomous-loop-dynamic>>", "<user_shell_command>\n<command>ls</command>\n</user_shell_command>",
    "<user_action>\n<context>The user started a review.</context>\n</user_action>",
    "[Image #1]", "Stop hook feedback:\nthe tests are red", "This session is being continued from a previous conversation that ran out of context.",
    "Caveat: The messages below were generated by the user while running local commands.",
    "Look at these recurring topics and name each one.", "Read the image at /tmp/a.png and say what it shows.",
    "For each durable fact below, say whether it still holds.",
    "Answer from the text of this prompt only. Do not run commands.\n\nShould orders live in SQLite?",
    "<INSTRUCTIONS>\nBe brief.\n</INSTRUCTIONS>", "<cwd>/Users/example</cwd>", "<env>\nPlatform: darwin\n</env>",
    "continue the plan", "Reply with exactly: pong", "Respond with exactly: pong",
    "Identify the frames this human returns to.", "Extract what this person refuses.", "List the decisions of this session.",
    "Summarize this session in one line.", "Reply with your vote and nothing else.", "Output the word DONE.",
    "Respond with a single word: yes or no.", "Reply with only the number.",
]

REAL_USER = [
    "find the bug in this function that crashes on empty input",
    "find me a good standing desk under $400",
    "compose a birthday poem for my daughter about ice princesses",
    "list the steps to deploy a Next.js app to Vercel",
    "why is my smart bulb not responding to the switch?",
    "identify the load-bearing wall in this floor plan",
    "summarize this article about ocean warming in 3 bullets",
    # Real prompts that superficially resemble agent-ops but are genuine taste —
    # must survive (the filter matches the control SHAPE, not the lead word).
    "continue this story about the dragon",
    "respond to John about the meeting time",
    "continue",
    "ok",
    "output the json schema for the user model",
    "reply with your honest assessment of this plan",
    # "you are" must be START-anchored, not a substring — a genuine question that
    # merely mentions the phrase mid-sentence must survive (else the council-
    # dispatch guard above starts eating real prompts).
    "explain why you are seeing a 500 error on this endpoint",
    "the docs say you are supposed to call init() first — is that right?",
    # Precision for the autonomous-loop-driver filter: it requires BOTH the
    # "start new end to end flow" opener AND a "test the prod setup" co-occurrence,
    # so a genuine prompt that has only one must survive.
    "start a new end-to-end test flow for the checkout funnel",
    "can you test the prod setup for the new payments endpoint?",
    # Gemini UI-button filter is EXACT-match: a genuine prompt that begins with
    # the same words but carries an object must survive (the button label doesn't).
    "start research on quantum error correction",
    "edit the research plan to add a competitor analysis",
    "generate an audio overview of this paper for my commute",
    # startswith-precision for the per-source block filters: a genuine prompt that
    # merely MENTIONS the tag name mid-sentence must survive (only the literal
    # opening block is dropped).
    "what does the goal_context variable do in my codebase",
    "how do I handle uploaded_files in my flask route",
    "show me the image at line 50 of the render",
    "continue the migration until all tables are moved",
]


@pytest.mark.parametrize("text", SCAFFOLDING)
def test_scaffolding_is_rejected(text):
    assert _filtered(text), f"should reject scaffolding: {text[:60]!r}"


@pytest.mark.parametrize("text", REAL_USER)
def test_real_user_prompts_survive(text):
    # The imperative+third-person heuristic must not eat genuine "find/compose/
    # list/identify/summarize" user prompts that don't refer to the user in the
    # third person.
    assert not _filtered(text), f"should keep real user prompt: {text[:60]!r}"
