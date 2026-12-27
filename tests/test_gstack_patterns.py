"""Tests that start a real browser, a real provider CLI or a real model carry the `slow` marker, so the default suite
stays fast. The missing-verb checks that lived here are in test_cli_cta_strings_resolve.py: a verb that is gone does not
parse, whatever the reason it went."""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


class TestSlowMarkerDiscipline:
    """The slow/fast test split needs a discipline guard: tests that
    perform real subprocess calls, hit real Chrome, or load MLX weights
    should carry the `@pytest.mark.slow` marker so default `pytest -q`
    skips them. Tests without the marker should never block on external
    resources.

    Mirrors gstack's `EVALS=1` env gate. Without this guard, a single
    slow test silently joins the fast suite and the gate stops being
    fast. Run all tests with `TRINITY_SLOW=1 pytest -q`.
    """

    # Substrings whose presence in a test file argues for `slow` marker.
    SLOW_SIGNALS = (
        # Real provider CLI subprocess calls — would actually hit Claude/
        # Codex/Antigravity and consume credits.
        'subprocess.run(["claude"',
        'subprocess.run(["codex"',
        'subprocess.run(["agy"',
        # Real Chrome / Playwright — needs a browser binary present.
        "from playwright",
        "playwright.async_api",
        "playwright.sync_api",
        # Real MLX weights — multi-GB load.
        "from mlx_lm",
        "import mlx_lm",
        # Real network calls.
        "urllib.request.urlopen",
        "requests.get(",
        "requests.post(",
    )

    # Tests that legitimately exercise these signals INSIDE a mock /
    # patch / monkeypatch context — exempt because the signal isn't
    # the actual behavior, just the test stub.
    MOCK_EXEMPT_MARKERS = (
        "monkeypatch.setattr",
        "with patch(",
        "@patch(",
        "mock_subprocess",
        "mock_chrome",
        "Mock(",
        "MagicMock(",
    )

    def test_slow_signals_carry_slow_marker_or_mock_context(self):
        """Each test file containing a SLOW_SIGNAL must either:
          (a) carry `@pytest.mark.slow` on the test/class, or
          (b) wrap the signal in a mock context.

        Catches the "test hits real Chrome without the marker, blocks
        CI for 60s" pattern from gstack's flaky-suite audit.
        """
        test_dir = REPO / "tests"
        violations: list[tuple[str, str, int]] = []
        for f in test_dir.rglob("test_*.py"):
            try:
                text = f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for signal in self.SLOW_SIGNALS:
                if signal not in text:
                    continue
                # Find the line(s) where the signal appears.
                for line_no, line in enumerate(text.splitlines(), 1):
                    if signal not in line:
                        continue
                    # Check ±5 lines for mock-context markers OR an
                    # @pytest.mark.slow on the enclosing test.
                    start = max(0, line_no - 6)
                    end = min(len(text.splitlines()), line_no + 5)
                    window = "\n".join(text.splitlines()[start:end])
                    if any(m in window for m in self.MOCK_EXEMPT_MARKERS):
                        continue
                    # Check the whole file for the slow marker — if
                    # any test in the file has it, allow. Accept BOTH the bare
                    # `pytestmark = pytest.mark.slow` and the list form
                    # `pytestmark = [pytest.mark.slow, pytest.mark.browser]`
                    # (any order) — a slow test can also carry other markers.
                    if "@pytest.mark.slow" in text or re.search(
                        r"pytestmark\s*=.*pytest\.mark\.slow", text
                    ):
                        continue
                    violations.append((
                        f.relative_to(REPO).as_posix(),
                        signal,
                        line_no,
                    ))

        assert not violations, (
            "Tests perform expensive external operations without the "
            "@pytest.mark.slow marker AND without a mock context.\n\n"
            "Either:\n"
            "  (a) Add `@pytest.mark.slow` to the test/class so the default "
            "pytest run skips it (CI runs it via `TRINITY_SLOW=1 pytest -m slow`).\n"
            "  (b) Wrap the expensive call in monkeypatch/Mock so the test "
            "doesn't actually hit the external resource.\n\n"
            "Violations:\n  "
            + "\n  ".join(
                f"{path}:{line} contains '{signal}'"
                for path, signal, line in violations[:20]
            )
            + (f"\n  ... and {len(violations) - 20} more" if len(violations) > 20 else "")
        )

    def test_slow_marker_is_registered_in_pyproject(self):
        """The `slow` marker must be registered in pyproject.toml so
        pytest doesn't warn about unknown markers. Catches the case
        where someone adds @pytest.mark.slow but forgets to declare
        it — pytest emits a noisy warning and CI logs fill up."""
        pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
        assert "slow:" in pyproject or '"slow' in pyproject, (
            "@pytest.mark.slow isn't registered in pyproject.toml [tool.pytest.ini_options] "
            "markers. Add: `slow: marks tests as slow (deselect with "
            "'-m \"not slow\"')` to keep pytest's marker registry happy."
        )
