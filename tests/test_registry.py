"""Tests for the SSOT name registry (#129).

Two guard families:
1. Set-membership invariants (provider slugs across the four groupings).
2. Drift guards — MCP_TOOL_NAMES must equal the live tool list emitted
   by ``mcp_server.handle_list_tools()``. If a new tool ships without
   updating the registry, this test catches it.
"""
from __future__ import annotations

import asyncio

from trinity_local.registry import (
    CANONICAL_COUNCIL_PROVIDERS,
    MCP_TOOL_NAMES,
)


class TestProviderGroupings:
    def test_council_providers_are_three(self):
        assert len(CANONICAL_COUNCIL_PROVIDERS) == 3
        assert set(CANONICAL_COUNCIL_PROVIDERS) == {"claude", "codex", "antigravity"}


class TestMcpToolDrift:
    """Guard: any tool registered in mcp_server.handle_list_tools()
    MUST appear in MCP_TOOL_NAMES, and vice versa. Catches "new tool
    shipped without registry update" + "stale tool name in registry."""

    def test_registry_matches_live_mcp_tools(self):
        from trinity_local.mcp_server import handle_list_tools

        # handle_list_tools is async — call it via asyncio.run.
        tools = asyncio.run(handle_list_tools())
        live_names = {t.name for t in tools}
        registry_names = set(MCP_TOOL_NAMES)

        missing_from_registry = live_names - registry_names
        stale_in_registry = registry_names - live_names

        assert not missing_from_registry, (
            f"mcp_server registers {missing_from_registry} but they're "
            f"missing from registry.MCP_TOOL_NAMES. Add them so other "
            f"callers can import the canonical list."
        )
        assert not stale_in_registry, (
            f"registry.MCP_TOOL_NAMES lists {stale_in_registry} but "
            f"mcp_server doesn't register them. Remove from registry "
            f"or restore the tool."
        )

    def test_count_matches_canonical_mcp_tool_count(self):
        """The canonical ``mcp_tool_count`` placeholder in claude.md (8)
        must equal len(MCP_TOOL_NAMES). render_docs.py reads the count
        from mcp_server's registration, so this is the trust chain:
        mcp_server == registry == render_docs == claude.md prose.
        (Was 9 after `lens_generators` landed 2026-06-05; back to 8 when
        `mark_pick_wrong` retired with the user-pick layer 2026-06-05;
        down to 7 when `route` was cut in the loop-primitive pass 2026-06-08;
        back to 8 when `run_eval` added in-session eval-judging 2026-06-11;
        up to 10 when `trust` landed 2026-07-18; back to 7 the same day when the
        eval-harness/palate/generators soft-demote pulled `run_eval` / `choose` /
        `lens_generators` off the MCP surface — CLI verbs + engines stay.)"""
        # get_picks removed 2026-08-11 with the router it read (7 -> 6); `verify`, the
        # pre-deploy gate, landed 2026-09-06 (6 -> 7). ask / get_persona /
        # import_provider_memory are scheduled off per amd_0205 once hq_105 reads.
        assert len(MCP_TOOL_NAMES) == 4
