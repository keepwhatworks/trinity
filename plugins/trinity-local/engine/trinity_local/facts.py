"""Multi-surface canonical facts (#131).

The canonical-placeholder system in ``scripts/render_docs.py`` handles
COUNTS (test count, MCP tool count, py file count, etc.) — values
computed by introspecting the codebase. This module is the sibling
surface for CANONICAL STRINGS that recur across ≥2 user-facing
surfaces: brand-domain URLs, install commands, versioned manifests,
schema banners, etc.

Per council_76e5aef79bb9f241 #3. The motivation is the same as #129's
provider/tool SSOT registry: strings that recur across docs drift
multiple times during development (e.g., an early brand-domain change
hit 5 surfaces by hand; each new launch-day artifact adds another).
Defining facts in one Python
module and consuming them via the existing canonical-placeholder
syntax means new surfaces automatically stay current after a re-render.

Usage in docs:
    <!-- canonical:landing_domain -->keepwhatworks.com<!-- /canonical -->

Usage in code:
    from trinity_local.facts import LANDING_DOMAIN
    footer = f"⠕ Trinity · {LANDING_DOMAIN}"

The renderer in ``scripts/render_docs.py`` imports ``FACTS`` and merges
it into its CANONICAL dict, so a new fact added here is automatically
available as a `<!-- canonical:NAME -->` placeholder everywhere.
"""
from __future__ import annotations

from typing import Callable


# ───────────────────────────────────────────────────────────────────────
# Fact values — direct constants
# ───────────────────────────────────────────────────────────────────────

# The brand-shared landing domain for the footer tagline + docs/CNAME. Defined once here as the SSOT so the next
# domain change is a 1-line edit (an earlier by-hand domain change
# touched 5 surfaces — the motivation for centralizing it).
LANDING_DOMAIN: str = "keepwhatworks.com"

# The GitHub repo URL, for every page that links to it.
GITHUB_REPO_URL: str = "https://github.com/keepwhatworks/trinity"

# The one install command every surface leads with (council_7834bd6eaf9dd903):
# docs/install.sh, served by the site. It installs uv if missing, `uv tool
# install`s the newest public release tag, then runs `trinity-local install`.
INSTALL_COMMAND: str = f"curl -LsSf https://{LANDING_DOMAIN}/install.sh | sh"


# ───────────────────────────────────────────────────────────────────────
# Registry — consumed by scripts/render_docs.py
# ───────────────────────────────────────────────────────────────────────

# Each entry is (name → callable returning the rendered string), the shape
# render_docs.py merges into its CANONICAL dict at startup.
FACTS: dict[str, Callable[[], str]] = {
    "landing_domain": lambda: LANDING_DOMAIN,
    "github_repo_url": lambda: GITHUB_REPO_URL,
    # The whole code block: markers inside one are copied with the command and break it in a shell.
    "install_command": lambda: f"\n```bash\n{INSTALL_COMMAND}\n```\n",
}
