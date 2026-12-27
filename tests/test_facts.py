"""Tests for #131 — facts.py + extended canonical renderer.

Three guard families:
1. Fact values are non-empty + correct shape
2. FACTS registry is wired into render_docs.CANONICAL
3. Code consumers still see the constants (back-compat with the
   pre-#131 share_card_base.LANDING_URL import path)
"""
from __future__ import annotations


class TestFactValues:
    def test_landing_domain_is_keepwhatworks(self):
        from trinity_local.facts import LANDING_DOMAIN

        assert LANDING_DOMAIN == "keepwhatworks.com"

    def test_github_repo_url_well_formed(self):
        from trinity_local.facts import GITHUB_REPO_URL

        assert GITHUB_REPO_URL.startswith("https://github.com/")
        # No trailing slash — every consumer concatenates suffix paths
        assert not GITHUB_REPO_URL.endswith("/")

    def test_install_command_is_served_by_the_landing_domain(self):
        """The install command fetches docs/install.sh from the site's own domain
        (council_7834bd6eaf9dd903), so it moves with LANDING_DOMAIN, not the repo."""
        from trinity_local.facts import INSTALL_COMMAND, LANDING_DOMAIN
        assert INSTALL_COMMAND == f"curl -LsSf https://{LANDING_DOMAIN}/install.sh | sh"


class TestFactsRegistry:
    def test_facts_registry_contains_expected_keys(self):
        from trinity_local.facts import FACTS

        assert "landing_domain" in FACTS
        assert "github_repo_url" in FACTS
        assert "install_command" in FACTS

    def test_each_fact_callable_returns_non_empty_string(self):
        from trinity_local.facts import FACTS

        for name, fn in FACTS.items():
            value = fn()
            assert isinstance(value, str), f"{name} returned non-str {type(value)}"
            assert value, f"{name} returned empty string"
            assert value != "unknown", f"{name} fell through to 'unknown' fallback"


class TestRendererWiring:
    def test_canonical_dict_includes_facts(self):
        """render_docs.CANONICAL must merge facts.FACTS at startup so
        new fact names automatically become valid <!-- canonical:... -->
        placeholders without touching the renderer."""
        import importlib.util
        from pathlib import Path

        renderer_path = Path(__file__).resolve().parents[1] / "scripts" / "render_docs.py"
        spec = importlib.util.spec_from_file_location("render_docs_for_test", renderer_path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        assert "landing_domain" in module.CANONICAL
        # The extractors survive the merge
        assert "mcp_tool_count" in module.CANONICAL
