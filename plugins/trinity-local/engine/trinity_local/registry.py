"""Single-source-of-truth registry for provider slugs + MCP tool names.

The motivation (council_76e5aef79bb9f241 #1): names that recur across
modules drifted multiple times during development — provider slug
sets were inlined as tuples in 4+ places, MCP tool names lived only
inside ``mcp_server.py`` string literals, and the canonical counts in
``claude.md`` drifted from the source of truth more than once. This
module consolidates the canonical groupings as importable symbols so
new call sites adopt them by reference rather than by copy-paste.

Distinct groupings — they share members but serve different
purposes, and conflating them is a real drift source. Each name below
is the set used by a specific Trinity subsystem:

- ``CANONICAL_COUNCIL_PROVIDERS`` — the 3 frontier-lab CLIs that play
  council member roles. Re-exported from ``config`` for back-compat.
- ``MCP_TOOL_NAMES`` — the tools registered in ``mcp_server.py``.
  Tested for drift against the actual ``handle_list_tools()`` output.
"""
from __future__ import annotations

from .config import CANONICAL_COUNCIL_PROVIDERS

__all__ = [
    "CANONICAL_COUNCIL_PROVIDERS",
    "MCP_TOOL_NAMES",
    "INGEST_SOURCES",
    "CLI_INGEST_SOURCES",
]


# Every transcript source incremental ingest reads, in the order it reads them: the local
# CLIs first, the web chats the retired browser extension saved last (incremental_ingest explains why the order
# matters under a shared deadline).
INGEST_SOURCES: tuple[str, ...] = (
    "claude", "codex", "gemini", "antigravity", "cowork",
    "browser_claude", "browser_chatgpt", "browser_gemini",
)

# The sources a first-run scan reads: every ingest source except those saved web chats,
# which no new install has. Derived rather than listed: a hand-kept copy left out
# antigravity from its ingest support (2026-05-30) until 2026-10-27, so an agy-only user got no
# first-run scan.
CLI_INGEST_SOURCES: tuple[str, ...] = tuple(s for s in INGEST_SOURCES if not s.startswith("browser_"))


# The MCP tools registered in mcp_server.py's handle_list_tools().
# Order matches the registration order. Tested for drift against the
# live tool list in tests/test_registry.py — adding/removing/renaming
# a tool MUST keep both surfaces in sync.
MCP_TOOL_NAMES: tuple[str, ...] = (
    "run_council",
    "trust",
    "verify",
    "get_council_status",
)
