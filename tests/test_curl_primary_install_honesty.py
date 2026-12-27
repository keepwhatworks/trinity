"""The README and `install` show the one-line installer and the MCP config that `install-mcp` really writes (#226)."""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
README = REPO_ROOT / "README.md"
INSTALL_PY = REPO_ROOT / "src" / "trinity_local" / "commands" / "install.py"


class TestUvxRemoved:
    def test_readme_has_no_naked_uvx(self):
        assert "uvx" not in README.read_text(encoding="utf-8"), (
            "README must not reference uvx (curl-primary, #226)."
        )

    def test_install_py_has_no_uvx_upsell(self):
        text = INSTALL_PY.read_text(encoding="utf-8")
        assert "uvx" not in text, (
            "install.py must not print the retired uvx upsell block (#226)."
        )

    def test_readme_codex_uses_correct_toml_header(self):
        text = README.read_text(encoding="utf-8")
        # The correct Codex MCP table header is `[mcp_servers.trinity-local]`,
        # NOT the old broken `[mcp.trinity-local]`.
        assert "[mcp_servers.trinity-local]" in text
        assert "[mcp.trinity-local]" not in text

    def test_readme_shows_real_install_mcp_config_shape(self):
        text = README.read_text(encoding="utf-8")
        # What install.py writes where the program is installed: its path and `--mcp`. The page showed `python3 -m
        # trinity_local.main`, and no python3 on PATH can import a uv-installed Trinity (sweep of 2026-12-26).
        assert '"args": ["--mcp"]' in text and 'args = ["--mcp"]' in text
        assert "command -v trinity-local" in text and "trinity_local.main" not in text

    def test_readme_install_command_canonical_block_intact(self):
        text = README.read_text(encoding="utf-8")
        # The doc-consistency canary block must survive the rewrite.
        assert "<!-- canonical:install_command -->" in text
        assert "<!-- /canonical -->" in text
        from trinity_local.facts import INSTALL_COMMAND
        assert INSTALL_COMMAND in text

    def test_a_code_block_holds_only_what_the_user_should_paste(self):
        """The markers sat inside the block, so copying the install command copied them too and the shell
        refused it (release sweep, 2026-12-26)."""
        import re
        blocks = re.findall(r"```.*?```", README.read_text(encoding="utf-8"), re.S)
        assert blocks and not [b for b in blocks if "<!--" in b]
