"""Tests for provider adapter discovery."""
from __future__ import annotations

from pathlib import Path

import pytest

from trinity_local.adapters import AdapterStatus, check_adapter, _count_transcripts


class TestAdapterStatus:
    def test_to_dict_strips_none(self):
        status = AdapterStatus(
            provider="claude",
            cli_name="claude",
            installed=True,
            version="1.0.0",
        )
        d = status.to_dict()
        assert d["provider"] == "claude"
        assert d["installed"] is True
        assert "error" not in d  # None values stripped

    def test_to_dict_keeps_false(self):
        status = AdapterStatus(
            provider="codex",
            cli_name="codex",
            installed=False,
            error="not found",
        )
        d = status.to_dict()
        assert d["installed"] is False
        assert d["error"] == "not found"


class TestCountTranscripts:
    def test_empty_dir(self, tmp_path):
        assert _count_transcripts(tmp_path, "*.json") == 0

    def test_nonexistent_dir(self, tmp_path):
        assert _count_transcripts(tmp_path / "nope", "*.json") == 0

    def test_counts_matching(self, tmp_path):
        (tmp_path / "session-001.json").write_text("{}")
        (tmp_path / "session-002.json").write_text("{}")
        (tmp_path / "other.txt").write_text("nope")
        assert _count_transcripts(tmp_path, "session-*.json") == 2

    def test_glob_recursive(self, tmp_path):
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "session-deep.json").write_text("{}")
        assert _count_transcripts(tmp_path, "**/session-*.json") == 1


class TestCheckAdapter:
    def test_missing_cli(self):
        spec = {
            "provider": "testprov",
            "cli_name": "nonexistent-cli-12345",
            "version_args": ["nonexistent-cli-12345", "--version"],
            "transcript_root": lambda: Path("/tmp/nonexistent-trinity-test"),
            "glob": "*.json",
        }
        status = check_adapter(spec)
        assert status.provider == "testprov"
        assert status.installed is False
        assert status.error is not None

    @pytest.mark.parametrize("script, says", [
        ("echo \"You've hit your usage limit\"", "failed (exit 0): You've hit"), ("echo boom >&2; exit 3", "failed (exit 3): boom"),
        ("exit 0", "no output"), ("echo 2.1.9", None)])
    def test_a_cli_that_is_there_and_fails_is_not_called_missing(self, tmp_path, monkeypatch, script, says):
        """It said "not found in PATH" beside a line that counted the same CLI as ready; and a notice printed with
        exit 0 passed for its version."""
        cli = tmp_path / "somecli"
        cli.write_text(f"#!/bin/sh\n{script}\n")
        cli.chmod(0o755)
        status = check_adapter({"provider": "p", "cli_name": "somecli", "version_args": [str(cli), "--version"],
                                "transcript_root": lambda: tmp_path, "glob": "*.none"})
        assert status.installed is True and (status.version == "2.1.9" if says is None else says in status.error)
        assert "not found" not in (status.error or "")

    def test_desktop_app_missing(self, tmp_path):
        spec = {
            "provider": "cowork",
            "cli_name": "claude-desktop",
            "version_args": None,
            "transcript_root": lambda: tmp_path / "nonexistent",
            "glob": "local_*.json",
        }
        status = check_adapter(spec)
        assert status.installed is False

    def test_desktop_app_present(self, tmp_path):
        transcript_dir = tmp_path / "sessions"
        transcript_dir.mkdir()
        (transcript_dir / "local_001.json").write_text("{}")
        spec = {
            "provider": "cowork",
            "cli_name": "claude-desktop",
            "version_args": None,
            "transcript_root": lambda: transcript_dir,
            "glob": "local_*.json",
        }
        status = check_adapter(spec)
        assert status.installed is True
        assert status.transcript_count == 1
        (transcript_dir / "local_001.json").unlink()
        left = check_adapter(spec)      # what an app that was removed leaves behind was counted as an app that is there
        assert left.installed is False and str(transcript_dir) in (left.error or "")


class TestAntigravityCountMatchesIngest:
    """status's agy count must be the set ingest parses, not a path of its own."""

    def test_counts_what_ingest_parses(self, tmp_path, monkeypatch):
        from trinity_local import adapters
        from trinity_local.ingest import antigravity_brain_root

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        brain = antigravity_brain_root()
        for cid in ("a1", "b2"):
            logs = brain / cid / ".system_generated" / "logs"
            logs.mkdir(parents=True)
            (logs / "transcript.jsonl").write_text("{}\n")
            (logs / "transcript_full.jsonl").write_text("{}\n")   # not a second conversation
        legacy = tmp_path / ".gemini" / "antigravity-cli" / "conversations"
        legacy.mkdir(parents=True)
        (legacy / "a1.db").write_text("")
        (legacy / "old.pb").write_text("")
        spec = next(s for s in adapters._PROVIDER_SPECS if s["provider"] == "antigravity")
        assert _count_transcripts(spec["transcript_root"](), spec["glob"]) == 2


def test_status_counts_where_ingest_reads(tmp_path, monkeypatch):
    """`status` had its own path to Codex's transcripts and said 0 for a user who keeps Codex in another folder."""
    from trinity_local import adapters, watch_runtime

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "work"))
    roots = {s["provider"]: s["transcript_root"]() for s in adapters._PROVIDER_SPECS}
    assert roots["codex"] == tmp_path / "work" / "sessions"
    assert roots == {name: watch_runtime._source_root(name) for name in roots}
