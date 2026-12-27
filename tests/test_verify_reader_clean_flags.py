"""A `verify` reader runs as a clean completion: no MCP servers, no tools, no user settings.

Without the flags, `claude -p` inherits the user's servers and tools, and a reader could act on
the diff it was asked to read.
"""
from __future__ import annotations

from pathlib import Path

from trinity_local.config import ProviderConfig
from trinity_local.providers import CLIProvider


def _claude_config():
    return ProviderConfig(
        name="claude", type="cli", enabled=True, label="Claude",
        command=["claude", "-p"], args=[], task_types=set(), model="claude-opus-4-8",
    )


class TestCleanCompletionFlags:
    def _captured_command(self, monkeypatch, clean):
        captured = {}

        def _fake_run(self, command, cwd, prompt=""):
            captured["command"] = [*command, prompt]
            from trinity_local.providers import ProviderResult
            return ProviderResult(provider="claude", stdout="ok", stderr="", returncode=0)

        monkeypatch.setattr(CLIProvider, "_run_command", _fake_run)
        p = CLIProvider(_claude_config())
        p.clean_completion = clean
        p.run("look at the live app and trace the wall panel generation", Path("."))
        return captured["command"]

    def test_clean_completion_strips_mcp_and_tools(self, monkeypatch):
        cmd = self._captured_command(monkeypatch, clean=True)
        assert "--strict-mcp-config" in cmd
        assert '{"mcpServers":{}}' in cmd
        assert "--disallowedTools" in cmd
        # The prompt still lands after -p.
        assert cmd[-1].startswith("look at the live app")

    def test_clean_completion_loads_no_settings_sources(self, monkeypatch):
        """Without this the user's global CLAUDE.md reaches every verify reader
        (measured 2026-10-31), and a time-sealed replay would see text written after its freeze."""
        cmd = self._captured_command(monkeypatch, clean=True)
        assert cmd.count("--setting-sources") == 1
        assert cmd[cmd.index("--setting-sources") + 1] == ""

    def test_default_run_reads_but_cannot_act(self, monkeypatch):
        """A council dispatch is read-only too (tests/test_council_dispatch_read_only.py),
        but it keeps the read tools a clean completion strips."""
        cmd = self._captured_command(monkeypatch, clean=False)
        assert "--strict-mcp-config" in cmd
        assert cmd[cmd.index("--disallowedTools") + 1] != "*"

    def test_flags_land_before_the_prompt_tail(self, monkeypatch):
        cmd = self._captured_command(monkeypatch, clean=True)
        # -p must come after the clean flags and immediately before the prompt.
        assert cmd.index("-p") < cmd.index(cmd[-1])
        assert cmd.index("--strict-mcp-config") < cmd.index("-p")
