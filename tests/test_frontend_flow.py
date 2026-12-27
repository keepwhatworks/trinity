"""`plan` from the command line: the council it starts, the state it keeps, and what it records when labs fail."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from trinity_local.commands.council import handle_council_launch
from trinity_local.config import AppConfig, ProviderConfig
from trinity_local.council_runner import run_council
from trinity_local.council_runtime import create_prompt_bundle, save_prompt_bundle
from trinity_local.council_status import load_council_status, write_council_status
from trinity_local.providers import ProviderError, ProviderResult


class TestDeadRunner:
    def test_dead_runner_running_status_is_coerced_to_failed(self, patch_trinity_home: Path, monkeypatch):
        write_council_status(
            "launch_stale_123",
            status="running",
            task_text="Stale council",
            bundle_id="bundle_stale",
            council_id="bundle_stale",
            members={
                "claude": {"status": "done", "reasoning_summary": "Done."},
                "antigravity": {"status": "running", "started_at": "2026-04-30T12:00:00+00:00"},
            },
            active_provider="antigravity",
            active_providers=["antigravity"],
            metadata={"kind": "council"},
        )

        status_path = patch_trinity_home / "portal_pages" / "status" / "council_status_launch_stale_123.json"
        raw = json.loads(status_path.read_text(encoding="utf-8"))
        raw["runner_pid"] = 424242
        status_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

        def fake_kill(pid, sig):
            raise OSError("No such process")

        monkeypatch.setattr("trinity_local.council_status.os.kill", fake_kill)
        monkeypatch.setattr("trinity_local.council_status.os.killpg", fake_kill)

        updated = load_council_status("launch_stale_123")

        assert updated is not None
        assert updated["status"] == "failed"
        assert updated["error"] == "Council runner exited before completion."
        assert updated["active_provider"] is None
        assert updated["members"]["antigravity"]["status"] == "failed"

        # Alive and silent for longer than its limit: asleep, or its pid now another program's. Not "exited".
        monkeypatch.setattr("trinity_local.council_status.os.kill", lambda pid, sig: None)
        monkeypatch.setattr("trinity_local.council_status.os.killpg", lambda pid, sig: None)
        raw["updated_at"], raw["status"] = "2026-01-01T00:00:00+00:00", "running"
        status_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
        assert load_council_status("launch_stale_123")["error"].startswith("The council wrote nothing for longer")



def _args(**over):
    return SimpleNamespace(**{**dict(
        task="Compare launch announcement drafts", task_positional=None, goal="Pick the strongest launch copy.",
        instructions="Prefer the clearest draft.", context_file=None, project_hint="marketing",
        members=["claude", "antigravity"], primary_provider="claude", cwd=".", open_browser=False, config=None), **over})


class TestPlanCommand:
    @pytest.fixture(autouse=True)
    def _config(self, monkeypatch, patch_trinity_home):
        monkeypatch.setattr("trinity_local.commands.council.load_config", lambda config: None)

    def test_it_saves_the_question_and_runs_it(self, patch_trinity_home, monkeypatch, capsys):
        seen = {}
        page = patch_trinity_home / "review_pages" / "council_x.html"
        opened = []
        monkeypatch.setattr("trinity_local.commands.council.open_path", lambda p: opened.append(p) or True)
        monkeypatch.setattr("trinity_local.commands.council.run_council", lambda **k: seen.update(k) or SimpleNamespace(
            review_path=page, outcome_path=patch_trinity_home / "o.json", outcome=SimpleNamespace(council_run_id="council_x")))
        handle_council_launch(_args(open_browser=True))
        raw = json.loads((patch_trinity_home / "prompt_bundles" / f"{seen['bundle'].bundle_id}.json").read_text())
        assert raw["task_text"] == "Compare launch announcement drafts"
        assert raw["goal"] == "Pick the strongest launch copy."
        assert raw["comparison_instructions"] == "Prefer the clearest draft."
        assert raw["origin_provider"] == "plan"
        assert raw["metadata"] == {"members": ["claude", "antigravity"], "project_hint": "marketing"}
        assert seen["member_providers"] == ["claude", "antigravity"] and seen["primary_provider"] == "claude"
        payload = json.loads(capsys.readouterr().out)
        assert payload["review_path"] == str(page) and opened == [page]

    def test_a_crash_is_recorded_where_the_run_state_is_read(self, monkeypatch, capsys):
        """A failure was once written under another key, so the run kept saying "running" for 30 minutes. A person
        gets one line and exit 1; the MCP server gets the exception, which it reports itself."""
        bundles = []

        def boom(**k):
            bundles.append(k["bundle"].bundle_id)
            raise RuntimeError("no labs left")
        monkeypatch.setattr("trinity_local.commands.council.run_council", boom)
        assert handle_council_launch(_args()) == 1 and "no labs left" in capsys.readouterr().err
        args = _args()
        args.quiet = True
        with pytest.raises(RuntimeError):
            handle_council_launch(args)
        for bundle in bundles:
            status = load_council_status(bundle)
            assert status["status"] == "failed" and status["error"] == "no labs left"

    def test_ctrl_c_is_recorded_as_canceled(self, monkeypatch):
        import os
        import signal
        bundles = []

        def interrupted(**k):
            bundles.append(k["bundle"].bundle_id)
            os.kill(os.getpid(), signal.SIGINT)
        before = signal.getsignal(signal.SIGINT)
        monkeypatch.setattr("trinity_local.commands.council.run_council", interrupted)
        with pytest.raises(SystemExit):
            handle_council_launch(_args())
        assert load_council_status(bundles[0])["status"] == "canceled"
        assert signal.getsignal(signal.SIGINT) is before


class TestCouncilFailureMetadata:
    def test_run_council_records_member_and_synthesis_failures(
        self,
        patch_trinity_home: Path,
        monkeypatch,
    ):
        # The chairman succeeds, so the outcome can be saved; this pins the members' failures.
        config = AppConfig(
            max_turns=4,
            notifications=False,
            providers={
                "claude": ProviderConfig(
                    name="claude",
                    type="cli",
                    enabled=True,
                    label="Claude",
                    command=["claude"],
                    args=[],
                    task_types=set(),
                ),
                "antigravity": ProviderConfig(
                    name="antigravity",
                    type="cli",
                    enabled=True,
                    label="Gemini",
                    command=["antigravity"],
                    args=[],
                    task_types=set(),
                ),
                "codex": ProviderConfig(
                    name="codex",
                    type="codex",
                    enabled=True,
                    label="Codex",
                    command=["codex"],
                    args=[],
                    task_types=set(),
                ),
            },
            task_preferences={},
        )
        bundle = create_prompt_bundle(
            task_cluster_id="cluster_failure_case",
            task_text="Compare answers for this market question.",
            goal="Find the strongest answer.",
            comparison_instructions="Prefer the clearest answer.",
        )
        save_prompt_bundle(bundle)

        chairman_synthesis = """## Winner
- Provider: antigravity
- Confidence: medium

```routing-json
{"winner":"antigravity","confidence":"medium","task_type":"comparison"}
```
"""

        class FakeProvider:
            def __init__(self, name: str) -> None:
                self.name = name

            def run(self, prompt: str, cwd: Path) -> ProviderResult:
                if self.name == "antigravity":
                    return ProviderResult(
                        provider="antigravity",
                        stdout="Gemini answer",
                        stderr="",
                        returncode=0,
                    )
                # Chairman synthesizer call on claude — return a stub with
                # routing-json so save_council_outcome accepts the outcome.
                if self.name == "claude" and "synthesizer" in prompt.lower():
                    return ProviderResult(
                        provider="claude",
                        stdout=chairman_synthesis,
                        stderr="",
                        returncode=0,
                    )
                raise ProviderError(f"Provider binary not found: {self.name}")

        monkeypatch.setattr(
            "trinity_local.council_runner.make_provider",
            lambda provider_config: FakeProvider(provider_config.name),
        )

        result = run_council(
            config=config,
            bundle=bundle,
            member_providers=["claude", "antigravity", "codex"],
            primary_provider="claude",
            cwd=patch_trinity_home,
        )

        metadata = result.outcome.metadata
        # Member failures still bubble through to metadata; the synthesis
        # path now succeeds (via the chairman stub) so synthesis_failure /
        # synthesis_error are no longer populated on this path.
        assert metadata["failed_members"] == ["claude", "codex"]
        # Every failure carries its attempt timings (amd_0267); compared apart
        # because they hold wall-clock values.
        assert all([t["ended"] for t in f["timings"]] == ["exception"]
                   for f in metadata["member_failures"])
        assert [{k: v for k, v in f.items() if k != "timings"}
                for f in metadata["member_failures"]] == [
            {
                "provider": "claude",
                "stage": "member",
                "reason": "exception",
                "error": "Provider binary not found: claude",
            },
            {
                "provider": "codex",
                "stage": "member",
                "reason": "exception",
                "error": "Provider binary not found: codex",
            },
        ]
        assert "synthesis_error" not in metadata
        assert "synthesis_failure" not in metadata
