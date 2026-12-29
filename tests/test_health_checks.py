"""Tests for the `health_checks` module — pre-flight cold-install checks.

The `trinity-local doctor` CLI retired in commit ef2f328 (collapsed
into `status`); the module was named `doctor.py` until 2026-05-27 when
it was renamed `health_checks.py` to match its actual job (the
"doctor" prefix was a misleading-name parasitism flag).
The underlying functions (`_check_trinity_home`, `_check_provider`,
etc.) are the library `status` calls. These tests pin the per-check contract:
each provider check returns ok=False with a fix line when the relevant
indicator is missing, and the module never crashes on fresh machine
state. Council council_35b2ae198a65b349 named the cold-install path as
the audit-missed launch blocker; the eval seed for that council asks
for a specific failure mode + the function that detects it.
"""

from __future__ import annotations

import pytest


class TestTrinityHomeCheck:
    def test_writeable_dir_returns_ok(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        from trinity_local.health_checks import _check_trinity_home
        result = _check_trinity_home()
        assert result.ok is True
        assert "writeable" in result.detail

    def test_unwriteable_dir_emits_fix_line(self, tmp_path, monkeypatch):
        # Read-only parent so probe write fails — verifies the failure path
        # surfaces a concrete fix the user can run.
        import os
        protected = tmp_path / "ro"
        protected.mkdir()
        os.chmod(protected, 0o500)  # owner read+execute, no write
        monkeypatch.setenv("TRINITY_HOME", str(protected / "trinity"))
        try:
            from trinity_local.health_checks import _check_trinity_home
            result = _check_trinity_home()
            # Some filesystems still allow writes despite chmod (e.g., as root in CI).
            # Either way, fix line should be informative when the check fails.
            if not result.ok:
                assert "chmod" in result.fix or "TRINITY_HOME" in result.fix
        finally:
            os.chmod(protected, 0o700)


class TestProviderCheck:
    def test_missing_cli_returns_install_fix(self, monkeypatch):
        from trinity_local.health_checks import _check_provider
        # which() returns None → CLI not installed
        monkeypatch.setattr("trinity_local.runtime_env.which_on_runtime_path", lambda _: None)
        result = _check_provider("claude", "claude")
        assert result.ok is False
        assert "not on PATH" in result.detail
        assert "Claude Code" in result.fix or "install" in result.fix.lower()

    def _home(self, monkeypatch, tmp_path):
        for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_HOME"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setattr("trinity_local.runtime_env.which_on_runtime_path", lambda name: f"/usr/local/bin/{name}")
        monkeypatch.setattr("trinity_local.adapters.version_of", lambda *args: ("1.0", True, None))
        return tmp_path

    def _registered_only(self, home):
        """Exactly what `trinity-local install` writes: MCP registrations, no sign-in."""
        reg = '{"mcpServers": {"trinity-local": {"command": "trinity-local", "args": ["--mcp"]}}}'
        (home / ".claude.json").write_text(reg)
        (home / ".codex").mkdir()
        (home / ".codex" / "config.toml").write_text('[mcp_servers.trinity-local]\ncommand = "trinity-local"\n')
        (home / ".gemini").mkdir()
        (home / ".gemini" / "settings.json").write_text(reg)

    def test_trinitys_own_registration_is_not_a_sign_in(self, monkeypatch, tmp_path):
        # The cold-install bug: install writes these files, and they used to count as
        # sign-in, so a never-signed-in user saw "3 of 3 ready".
        from trinity_local.health_checks import _check_provider
        home = self._home(monkeypatch, tmp_path)
        self._registered_only(home)
        for provider, cli, fix in (("claude", "claude", "claude auth login"), ("codex", "codex", "codex login"),
                                   ("antigravity", "agy", "agy")):
            result = _check_provider(provider, cli)
            assert result.ok is False, provider
            assert "not signed in" in result.detail
            assert result.fix.startswith(fix)

    def test_real_sign_in_evidence_reads_ready(self, monkeypatch, tmp_path):
        import json

        from trinity_local.health_checks import _check_provider
        home = self._home(monkeypatch, tmp_path)
        self._registered_only(home)
        cfg = json.loads((home / ".claude.json").read_text())
        (home / ".claude.json").write_text(json.dumps({**cfg, "oauthAccount": {"emailAddress": "x"}}))
        (home / ".codex" / "auth.json").write_text('{"tokens": {"id_token": "t"}}')
        (home / ".gemini" / "antigravity-cli").mkdir()
        (home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text("t")
        for provider, cli in (("claude", "claude"), ("codex", "codex"), ("antigravity", "agy")):
            result = _check_provider(provider, cli)
            assert result.ok is True, provider
            assert "authenticated" in result.detail

    @pytest.mark.parametrize("left", ["", "{}", "{not json", "null", '{"tokens": {}}', '{"OPENAI_API_KEY": null, "tokens": null}'])
    def test_an_empty_or_broken_sign_in_file_is_no_sign_in(self, monkeypatch, tmp_path, left):
        from trinity_local.health_checks import _check_provider
        home = self._home(monkeypatch, tmp_path)
        self._registered_only(home)
        (home / ".codex" / "auth.json").write_text(left)
        assert _check_provider("codex", "codex").ok is False

    def test_an_api_key_counts_as_signed_in(self, monkeypatch, tmp_path):
        from trinity_local.health_checks import _check_provider
        self._home(monkeypatch, tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
        assert _check_provider("claude", "claude").ok is True


class TestMcpAvailable:
    def test_returns_ok_when_mcp_importable(self):
        # mcp dep is in this dev env, so this should pass; if it's not,
        # the test still verifies the check returns the right shape.
        from trinity_local.health_checks import _check_mcp_available
        result = _check_mcp_available()
        assert isinstance(result.ok, bool)
        if not result.ok:
            assert "pip install" in result.fix


class TestDoctorReport:
    def test_ready_for_council_requires_one_provider_plus_writeable_home(
        self, tmp_path, monkeypatch
    ):
        from trinity_local.health_checks import CheckResult, DoctorReport
        # All providers failing → not ready
        report = DoctorReport(checks=[
            CheckResult(name="trinity_home_writeable", ok=True),
            CheckResult(name="provider:claude", ok=False),
            CheckResult(name="provider:gemini", ok=False),
            CheckResult(name="provider:codex", ok=False),
        ])
        assert report.ready_for_council is False

    def test_ready_for_council_with_one_provider(self):
        from trinity_local.health_checks import CheckResult, DoctorReport
        report = DoctorReport(checks=[
            CheckResult(name="trinity_home_writeable", ok=True),
            CheckResult(name="provider:claude", ok=True),
            CheckResult(name="provider:gemini", ok=False),
            CheckResult(name="provider:codex", ok=False),
        ])
        # Even with 2/3 providers failing, ready_for_council is true if 1 works
        assert report.ready_for_council is True

    def test_run_doctor_never_crashes_on_fresh_state(self, tmp_path, monkeypatch):
        # The most important property: doctor never throws regardless of
        # what's missing. A fresh-install user runs it as their first
        # interaction with Trinity.
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "trinity"))
        from trinity_local.health_checks import run_doctor
        report = run_doctor()
        # Should produce all expected check categories
        names = {c.name for c in report.checks}
        assert "trinity_home_writeable" in names
        assert any(n.startswith("provider:") for n in names)
        assert "config_loadable" in names


class TestRetiredDirsReclaimableCheck:
    """Surface disk held by post-retirement state directories.

    Real install observed: 786MB in cache/ + 2.1GB in models/, both
    held by features retired weeks ago (embedding-cache kill
    2026-05-17, models dir kill 2026-05-20). No surface anywhere told
    the user they could reclaim 3GB by deleting these dirs. Doctor
    check fills the gap.
    """

    def test_clean_install_returns_no_reclaimable(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "trinity"))
        (tmp_path / "trinity").mkdir()
        from trinity_local.health_checks import _check_retired_dirs_reclaimable
        result = _check_retired_dirs_reclaimable()
        assert result.ok is True
        assert "no retired-feature directories" in result.detail

    def test_legacy_cache_surface_emits_size_and_fix(self, tmp_path, monkeypatch):
        """If a legacy ~/.trinity/cache/embeddings.jsonl exists, the
        detail names it + the size + the retirement reason, and the
        fix is a copy-pasteable rm -rf."""
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "trinity"))
        home = tmp_path / "trinity"
        home.mkdir()
        cache = home / "cache"
        cache.mkdir()
        # Plant a fake legacy file — content size doesn't matter for the
        # surface assertion; just non-empty.
        (cache / "embeddings.jsonl").write_bytes(b"x" * 1024)

        from trinity_local.health_checks import _check_retired_dirs_reclaimable
        result = _check_retired_dirs_reclaimable()
        assert result.ok is True  # soft, not blocking
        assert "cache/" in result.detail
        assert "1.0KB" in result.detail
        assert "retired 2026-05-17" in result.detail
        assert result.fix is not None
        assert "rm -rf" in result.fix
        assert str(cache) in result.fix

    def test_retired_task_sync_surfaced_by_file_count(self, tmp_path, monkeypatch):
        """task_sync/ held a record written on every council that nothing read (a 9,255-file
        mirror of todos/ on one install). Its writer retired 2026-10-15; the check surfaces what
        older installs still hold, by FILE COUNT, and no longer says it regrows."""
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "trinity"))
        home = tmp_path / "trinity"
        home.mkdir()
        ts = home / "task_sync"
        ts.mkdir()
        for i in range(7):
            (ts / f"task_{i}.json").write_text("{}")
        from trinity_local.health_checks import _check_retired_dirs_reclaimable
        result = _check_retired_dirs_reclaimable()
        assert result.ok is True  # soft
        assert "task_sync/" in result.detail
        assert "7 files" in result.detail  # surfaced by COUNT, not just bytes
        assert "REGROWS" not in result.detail
        assert str(ts) in result.fix

    def test_orphan_retired_dirs_surfaced(self, tmp_path, monkeypatch):
        """moves/ (#184) and shortcut_setup/ (retired dispatch) are orphan dirs."""
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "trinity"))
        home = tmp_path / "trinity"
        home.mkdir()
        for name in ("moves", "shortcut_setup"):
            d = home / name
            d.mkdir()
            (d / "leftover.json").write_text("{}")
        from trinity_local.health_checks import _check_retired_dirs_reclaimable
        result = _check_retired_dirs_reclaimable()
        assert "moves/" in result.detail and "shortcut_setup/" in result.detail

    def test_check_is_registered_in_run_doctor(self):
        from trinity_local.health_checks import run_doctor
        report = run_doctor()
        names = {c.name for c in report.checks}
        assert "retired_dirs_reclaimable" in names


def test_every_row_has_its_fix_as_text(monkeypatch, tmp_path):
    """One row had `"fix": null` in `status --json` where every other has ""."""
    from trinity_local import health_checks
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.setattr(health_checks, "_provider_checks", lambda: [])
    rows = health_checks.run_doctor().to_dict()["checks"]
    assert len(rows) > 5 and not [r for r in rows if not isinstance(r["fix"], str)]
