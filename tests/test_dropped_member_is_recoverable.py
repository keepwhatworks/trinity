"""A dropped member keeps its answer, so a wrong drop is repairable.

The substitution guard drops a member whose echoed model disagrees with the one
argv pinned. The first version set `output_text=""` and kept only the reason —
so the answer, which had been dispatched, generated and paid for, was gone.

Then the echo itself turned out to be wrong: claude's `modelUsage` lists every
model that ran in a turn, including a small background helper, and the
derivation took whichever appeared first. Twenty-one councils between
2026-09-12 19:48 and 2026-09-16 08:08 dropped a HEALTHY Fable member, and there
was nothing left to re-synthesize from. The only repair available was
re-dispatching every member of every council.

Keeping the text costs nothing and converts that class of incident from lost to
repairable.

The second class here is the one that must not regress: the preserved answer
may NOT reach the chairman or the vote count. A dropped member is dropped. The
text is for a human, or for a later re-synthesis that has decided the drop was
wrong — never for the council that dropped it.
"""
from __future__ import annotations

import pytest


@pytest.fixture
def council(patch_trinity_home, monkeypatch):
    """A real run whose Claude is pinned to one model and answers with another."""
    from pathlib import Path

    from trinity_local.config import load_config
    from trinity_local.council_runner import run_council
    from trinity_local.council_runtime import create_prompt_bundle
    from trinity_local.providers import ProviderResult
    read = []

    class Lab:
        def __init__(self, cfg): self.name = cfg.name

        def run(self, prompt, cwd):
            if "synthesizer" in prompt.lower():
                read.append(prompt)
                return ProviderResult(provider=self.name, stderr="", returncode=0,
                                      stdout='```routing-json\n{"winner":"codex","decision":"B"}\n```')
            return ProviderResult(provider=self.name, stdout=f"PAID-FOR {self.name}", stderr="", returncode=0,
                                  model_echo="claude-haiku-4-5" if self.name == "claude" else None)
    monkeypatch.setattr("trinity_local.council_runner.make_provider", Lab)
    out = run_council(config=load_config(), bundle=create_prompt_bundle(task_cluster_id="c", task_text="q", goal="g"),
                      member_providers=["claude", "codex"], primary_provider="codex", cwd=Path(patch_trinity_home))
    return out.outcome, read[0]


def test_the_failure_says_what_was_asked_what_answered_and_keeps_the_answer(council):
    outcome, _ = council
    (lost,) = outcome.metadata["member_failures"]
    assert lost["reason"] == "model_substitution" and outcome.metadata["failed_members"] == ["claude"]
    assert lost["answered"] == "claude-haiku-4-5" and lost["requested"].startswith("claude-")
    assert lost["answer_text"] == "PAID-FOR claude" and lost["answer_chars"] == len("PAID-FOR claude")


def test_the_dropped_answer_stays_out_of_the_council(council):
    """Preservation must not become participation."""
    outcome, chairman_read = council
    assert "PAID-FOR codex" in chairman_read and "PAID-FOR claude" not in chairman_read
    assert [m.provider for m in outcome.member_results] == ["codex"]


class TestTheGuardStillFiresOnlyWhenItShould:
    def test_a_real_substitution_is_caught(self):
        from trinity_local.providers import is_model_substitution
        assert is_model_substitution("claude-fable-5-1", "claude-haiku-4-5") is True

    def test_a_background_helper_no_longer_trips_it(self):
        """The 2026-09-16 incident: the echo is now the model that produced the
        output tokens, so a helper listed first cannot masquerade as the
        answering model."""
        import json
        from trinity_local.providers import is_model_substitution, parse_claude_json
        payload = json.dumps({"result": "ok", "usage": {}, "modelUsage": {
            "claude-haiku-4-5": {"outputTokens": 0, "canonicalModel": "claude-haiku-4-5"},
            "claude-fable-5-1": {"outputTokens": 120, "canonicalModel": "claude-fable-5-1"}}})
        echo = parse_claude_json(payload)["model"]
        assert is_model_substitution("claude-fable-5-1", echo) is False
