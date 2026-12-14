"""Canonical model identity — the #239 triple as a first-class primitive
(2026-07-14). The founder's fidelity requirement: model x size(tier) x effort.
Values are hand-derived from real slugs across the three families; the dash-
form version parse is the bug an earlier probe hit (opus-4-8 -> 4.8)."""
from __future__ import annotations

import pytest

from trinity_local.model_identity import UNKNOWN, parse_identity


class TestParseIdentity:
    @pytest.mark.parametrize("model,effort,expected", [
        ("claude-opus-4-8", "xhigh", ("claude", "opus", "4.8", "xhigh")),
        ("claude-opus-4-7", None, ("claude", "opus", "4.7", UNKNOWN)),
        ("claude-sonnet-4-6", "medium", ("claude", "sonnet", "4.6", "medium")),
        ("claude-fable-5", "max", ("claude", "fable", "5", "max")),   # single-int version
        # res_037, 2026-08-16: sol and luna share version 5.6 and are NOT the
        # same model — luna is this repo's resolver/extraction seat, sol the
        # general flagship. Pooled under a bare "flagship" tier their win rates
        # would average into a number describing neither. This assertion used to
        # encode that pooling; it now encodes the split.
        ("gpt-5.6-sol", "xhigh", ("openai", "flagship-sol", "5.6", "xhigh")),
        ("gpt-5.6-luna", "medium", ("openai", "flagship-luna", "5.6", "medium")),
        ("gpt-5.5", "xhigh", ("openai", "flagship", "5.5", "xhigh")),   # unnamed stays put
        ("gpt-5.3-codex", None, ("openai", "codex", "5.3", UNKNOWN)),
        ("gpt-5.4-mini", "low", ("openai", "mini", "5.4", "low")),
        ("Gemini 3.1 Pro (high)", None, ("google", "pro", "3.1", "high")),  # effort baked in
        ("Gemini 3.1 Pro", "high", ("google", "pro", "3.1", "high")),        # effort explicit
        # 2026-11-17: astra is a named variant like sol and luna, and Gemini 4's named lanes
        # (argon, hydrogen) are distinct models with a single-int version and the effort as
        # the SKU's last segment. Before this all Gemini 4 rows read google · pro · ? · ?.
        ("gpt-6.2-astra", "xhigh", ("openai", "flagship-astra", "6.2", "xhigh")),
        ("gpt-6-astra", None, ("openai", "flagship-astra", "6", UNKNOWN)),
        ("gemini-4-argon-high", None, ("google", "argon", "4", "high")),
        ("gemini-4-hydrogen-xhigh", None, ("google", "hydrogen", "4", "xhigh")),
        ("gemini-3.8-flash-high", None, ("google", "flash", "3.8", "high")),
        ("gemini-3.1-pro-preview", None, ("google", "pro", "3.1", UNKNOWN)),
        ("gemini-4-argon-high", "medium", ("google", "argon", "4", "medium")),   # explicit wins
        # An explicit value that is not an effort level counts as absent, as the baked "(high)"
        # form always has: for agy the SKU suffix IS the level that ran (Codex's verify read,
        # 2026-11-17, asked which way this goes).
        ("gemini-3.8-flash-high", "auto", ("google", "flash", "3.8", "high")),
        # The new rules give nothing to an id outside a known family: the laned single-int version
        # is for Gemini and GPT ids, the effort suffix for Gemini ids (Codex's verify reads).
        ("garbage-4-weird", None, (UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN)),
        ("garbage-4-high", None, (UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN)),
        ("widget-pro-xhigh", None, (UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN)),
        ("gpt-5.6-sol-high", None, ("openai", "flagship-sol", "5.6", UNKNOWN)),   # not an agy SKU
        # The new lane, version and effort rules are anchored at the start of the id, so a
        # look-alike with a prefix keeps the old flash/pro fallback, no version and no effort.
        # astra follows the existing sol/luna variant rule, which matches anywhere.
        # agy's display form (stored verbatim by ingest) and its slug are one model, one cell.
        ("Gemini 4 Argon (High)", None, ("google", "argon", "4", "high")),
        ("Gemini 4 Hydrogen (XHigh)", None, ("google", "hydrogen", "4", "xhigh")),
        ("Gemini 4", None, ("google", "pro", UNKNOWN, UNKNOWN)),
        ("widget-gemini-4-weird", None, ("google", "pro", UNKNOWN, UNKNOWN)),
        ("x-gemini-4-argon-high", None, ("google", "pro", UNKNOWN, UNKNOWN)),
        ("x-gpt-6-astra", None, ("openai", "flagship-astra", UNKNOWN, UNKNOWN)),
        ("qwen3.6:35b-a3b", None, ("local", "qwen3.6", "3.6", UNKNOWN)),
        ("something-weird", None, (UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN)),
    ])
    def test_decomposes_the_triple(self, model, effort, expected):
        i = parse_identity(model, effort)
        assert (i.family, i.tier, i.version, i.effort) == expected

    def test_dash_version_form_is_parsed(self):
        # the exact bug: 4-8 must become 4.8, not stay unknown
        assert parse_identity("claude-opus-4-8").version == "4.8"

    def test_explicit_effort_beats_baked(self):
        # an explicit arg wins over a string-baked level
        assert parse_identity("Gemini 3.1 Pro (high)", "xhigh").effort == "xhigh"

    def test_projection_at_requested_fidelity(self):
        i = parse_identity("claude-opus-4-8", "xhigh")
        assert i.project("family") == ("claude",)
        assert i.project("family", "tier") == ("claude", "opus")
        assert i.project("family", "tier", "effort") == ("claude", "opus", "xhigh")

    def test_is_full_requires_every_leg(self):
        assert parse_identity("claude-opus-4-8", "xhigh").is_full
        assert not parse_identity("claude-opus-4-8").is_full  # effort unknown
        assert not parse_identity("claude-opus").is_full       # version unknown

    def test_never_raises_on_garbage(self):
        for bad in (None, "", "   ", 12345 and "12345", "()"):
            i = parse_identity(bad)
            assert i.effort == UNKNOWN
