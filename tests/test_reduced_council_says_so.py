"""A council of one says so: `status` reports fewer than two signed-in labs as a reduced council."""
from __future__ import annotations


class TestCouncilBreadthHonesty:
    def _stub_providers(self, monkeypatch, ready: set[str]):
        import trinity_local.health_checks as hc

        def _fake_check_provider(provider, cli):
            return hc.CheckResult(name=f"provider:{provider}", ok=provider in ready)

        monkeypatch.setattr(hc, "_check_provider", _fake_check_provider)

    def test_two_providers_is_full_council(self, monkeypatch):
        import trinity_local.health_checks as hc

        self._stub_providers(monkeypatch, {"claude", "codex"})
        result = hc._check_council_breadth()
        assert result.ok is True
        assert "full" in result.detail.lower()

    def test_one_provider_is_honest_reduced_signal(self, monkeypatch):
        import trinity_local.health_checks as hc

        self._stub_providers(monkeypatch, {"claude"})
        result = hc._check_council_breadth()
        # Soft gap (councils still run) but the truth is told.
        assert result.ok is False
        assert "REDUCED" in result.detail or "reduced" in result.detail
        assert result.fix

    def test_zero_providers_says_cannot_run(self, monkeypatch):
        import trinity_local.health_checks as hc

        self._stub_providers(monkeypatch, set())
        result = hc._check_council_breadth()
        assert result.ok is False
        assert "cannot run" in result.detail

    def test_reduced_council_still_ready_for_council(self, monkeypatch):
        """The honesty signal must NOT flip `ready_for_council` to False —
        one authed provider is still a runnable (reduced) council."""
        import trinity_local.health_checks as hc

        # writable home + exactly one provider authed; everything else stubbed
        # to a passing soft check so we isolate ready_for_council semantics.
        self._stub_providers(monkeypatch, {"claude"})
        report = hc.DoctorReport()
        report.checks.append(
            hc.CheckResult(name="trinity_home_writeable", ok=True)
        )
        report.checks.append(hc._check_provider("claude", "claude"))
        report.checks.append(hc._check_provider("codex", "codex"))
        report.checks.append(hc._check_council_breadth())
        assert report.ready_for_council is True
