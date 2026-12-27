from __future__ import annotations

from trinity_local.council_runtime import parse_synthesis_sections


def test_parse_synthesis_sections_accepts_markdown_heading_variants():
    text = """## What Each Response Does Best
Response A is strongest on specificity.

## Key Tradeoffs
Response B is simpler but less complete.

## What Reviewers Found
Reviewers agreed that both answers were accurate.

## Decision Framework
Choose Response A if you value depth.
"""

    sections = parse_synthesis_sections(text)

    assert sections["best_answer"] == "Response A is strongest on specificity."
    assert sections["differences"] == "Response B is simpler but less complete."
    assert sections["agreement"] == "Reviewers agreed that both answers were accurate."
    assert sections["winner"] == "Choose Response A if you value depth."


class TestResolveWinner:
    """Pin down the winner-resolution priority. The bug we're fixing: chairman
    narrative often mentions losing providers in passing ("claude argued for X
    even though codex won") and the old text-scan grabbed the first match.

    Routing JSON is structured and explicit — trust it first."""

    def test_routing_json_wins_over_narrative_substring(self):
        """The reproducer: chairman picked Codex while the Winner prose named
        claude first; the old text scan returned 'claude'. The resolver now
        takes only the structured Routing JSON (it has no prose parameter), so
        it returns the canonical 'codex'."""
        from types import SimpleNamespace
        from trinity_local.council_runner import _resolve_winner

        result = _resolve_winner(
            routing_label=SimpleNamespace(winner="Codex"),
            sequence=["claude", "antigravity", "codex"],
        )
        assert result == "codex"

    def test_no_winner_when_routing_label_missing(self):
        # The prose-section + A/B/C label fallbacks were removed. With Routing
        # JSON parse-success ≥85%, the fallbacks were silently masking parse
        # failures rather than fixing them — `winner_provider=None` is the
        # honest absence, never a guess.
        from trinity_local.council_runner import _resolve_winner

        assert _resolve_winner(
            routing_label=None,
            sequence=["claude", "antigravity", "codex"],
        ) is None


class TestChairmanPromptOrdering:
    """Pin down /me → task → members ordering in the chairman prompt.

    The council ran the meta-question 'should persona come BEFORE or AFTER
    member responses?' and converged unanimously on BEFORE: 'persona should
    function as the evaluation rubric, not a post-hoc adjustment. AFTER
    ordering causes the chairman to anchor on a generic best answer first.'
    Lock that ordering in so a future refactor doesn't accidentally invert.
    """

    def test_me_comes_before_task_and_members(self, tmp_path, monkeypatch):
        from trinity_local.council_runtime import render_primary_council_prompt
        from trinity_local.council_schema import CouncilMemberResult, PromptBundle

        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        (tmp_path / "core.md").write_text("Prefers terse answers.\n", encoding="utf-8")

        bundle = PromptBundle(bundle_id="b", task_cluster_id="c", task_text="Pick a cache.")
        members = [CouncilMemberResult(provider="claude", model="opus", output_text="Redis.")]
        prompt = render_primary_council_prompt(bundle, members)

        me_pos = prompt.find("Prefers terse answers.")
        task_pos = prompt.find("Original task:")
        member_pos = prompt.find("Council member outputs:")

        assert me_pos > 0, "User profile section missing"
        assert task_pos > me_pos, "task must come AFTER /me"
        assert member_pos > task_pos, "members must come AFTER task"

    def test_chairman_prefers_core_md_over_lens_md(self, tmp_path, monkeypatch):
        """When ~/.trinity/core.md exists, the chairman context loader must
        use the distilled paragraph and NOT the full lens. core is the
        identity memory — one paragraph subsuming the five plural memories.
        Loading both wastes context; loading only lens defeats Phase 5."""
        from trinity_local.council_runtime import render_primary_council_prompt
        from trinity_local.council_schema import CouncilMemberResult, PromptBundle

        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        # Both files present — core.md should win.
        (tmp_path / "core.md").write_text(
            "You ship leverage over structural ownership.", encoding="utf-8",
        )
        (tmp_path / "memories").mkdir()
        (tmp_path / "memories" / "lens.md").write_text(
            "# Lens\nSHOULD NOT APPEAR — core.md takes precedence.\n",
            encoding="utf-8",
        )

        bundle = PromptBundle(bundle_id="b", task_cluster_id="c", task_text="Pick a cache.")
        members = [CouncilMemberResult(provider="claude", model="opus", output_text="Redis.")]
        prompt = render_primary_council_prompt(bundle, members)

        assert "You ship leverage over structural ownership." in prompt
        assert "SHOULD NOT APPEAR" not in prompt, (
            "When core.md exists, the full lens MUST NOT also be loaded — "
            "it duplicates context and defeats the distillation."
        )

    def test_without_core_the_chairman_gets_the_tensions_and_no_more(self, tmp_path, monkeypatch):
        """lens.md holds the user's own words as evidence. While core.md was missing the whole of it went to the
        chairman's lab, though the README, `lens --help` and the MCP resource all say "a short part"."""
        from trinity_local.council_runtime import render_primary_council_prompt
        from trinity_local.council_schema import CouncilMemberResult, PromptBundle

        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        (tmp_path / "memories").mkdir()
        (tmp_path / "memories" / "lens.md").write_text(
            "# Lens\n\n### 1. speed ↔ certainty\n\nMARKER a sentence the user typed\n", encoding="utf-8")
        from trinity_local.lens import council_tensions
        assert council_tensions() == [("speed", "certainty")], "the fixture must be a lens the reader can read"

        bundle = PromptBundle(bundle_id="b", task_cluster_id="c", task_text="Pick a cache.")
        prompt = render_primary_council_prompt(
            bundle, [CouncilMemberResult(provider="claude", model="opus", output_text="Redis.")])
        assert "speed" in prompt and "certainty" in prompt and "MARKER" not in prompt


class TestLoadCouncilOutcomeNormalizesProviderSlugs:
    """`load_council_outcome` normalizes legacy "gemini" → "antigravity"
    across every provider-keyed field, so downstream consumers
    (personal_routing aggregator, chairman picker, launchpad
    rendering, audit dashboards) see canonical slugs end-to-end.

    Tick 96 covered routing_label.{winner, runner_up, provider_scores};
    tick 97 extends to primary_provider, winner_provider, and each
    member's provider. Together the two ticks cover every Python-side
    consumer of historical outcome JSON files."""

    def test_normalizes_primary_and_winner_provider(self, tmp_path, monkeypatch):
        import json
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        from trinity_local.council_runtime import load_council_outcome
        from trinity_local.state_paths import council_outcomes_dir

        outcomes_dir = council_outcomes_dir()
        outcomes_dir.mkdir(parents=True, exist_ok=True)
        path = outcomes_dir / "council_test_legacy.json"
        path.write_text(json.dumps({
            "council_run_id": "council_test_legacy",
            "bundle_id": "b1",
            "task_cluster_id": "c1",
            "primary_provider": "gemini",
            "winner_provider": "gemini",
            "member_results": [
                {"provider": "claude", "output_text": "..."},
                {"provider": "gemini", "output_text": "..."},
            ],
        }))

        outcome = load_council_outcome("council_test_legacy")
        assert outcome.primary_provider == "antigravity"
        assert outcome.winner_provider == "antigravity"
        member_providers = [m.provider for m in outcome.member_results]
        assert member_providers == ["claude", "antigravity"]

    def test_canonical_slug_passes_through_unchanged(self, tmp_path, monkeypatch):
        import json
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        from trinity_local.council_runtime import load_council_outcome
        from trinity_local.state_paths import council_outcomes_dir

        outcomes_dir = council_outcomes_dir()
        outcomes_dir.mkdir(parents=True, exist_ok=True)
        path = outcomes_dir / "council_test_canonical.json"
        path.write_text(json.dumps({
            "council_run_id": "council_test_canonical",
            "bundle_id": "b1",
            "task_cluster_id": "c1",
            "primary_provider": "antigravity",
            "winner_provider": "claude",
            "member_results": [
                {"provider": "antigravity", "output_text": "..."},
            ],
        }))

        outcome = load_council_outcome("council_test_canonical")
        assert outcome.primary_provider == "antigravity"
        assert outcome.winner_provider == "claude"
        assert outcome.member_results[0].provider == "antigravity"


class TestChainStepNormalizesModelProvider:
    """`CouncilChainStep.from_dict` normalizes legacy "gemini" →
    "antigravity" in `model_provider`, so historical chain-mode
    councils render canonical slugs through the same downstream
    path that load_council_outcome already normalizes for the
    outcome- and member-level provider fields (tick 97)."""

    def test_gemini_model_provider_normalized(self):
        from trinity_local.council_schema import CouncilChainStep
        step = CouncilChainStep.from_dict({
            "step_index": 0,
            "model_provider": "gemini",
            "input_text": "x",
            "output_text": "y",
        })
        assert step.model_provider == "antigravity"

    def test_canonical_model_provider_unchanged(self):
        from trinity_local.council_schema import CouncilChainStep
        step = CouncilChainStep.from_dict({
            "step_index": 1,
            "model_provider": "claude",
            "input_text": "x",
            "output_text": "y",
        })
        assert step.model_provider == "claude"
