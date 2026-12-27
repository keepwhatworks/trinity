"""A member that silently becomes a different model is dropped, not counted.

On 2026-09-11 Trinity pinned `claude-fable-5-1`, the CLI was out of usage
credits for it, and the row came back echoing `claude-haiku-4-5`. The stamp was
correct — echo outranks the config label — but the COUNCIL still counted a
member. That is the dangerous shape: three answers, one of them from a model
nobody chose, a council that looks complete, and a disagreement-ledger cell
keyed to whatever happened to answer.

A degraded council that says so is strictly better than a complete-looking one
that lies about its membership.

The guard must not fire on ALIASING. `gpt-6-astra` legitimately echoes as
`GPT-6`; `gemini-3.8-flash-high` as `Gemini 3.8 Flash`; `claude-opus-5` as a
dated build. A guard that tripped on those would fail every healthy council,
which is a worse failure than the one it prevents.
"""
from __future__ import annotations

import pytest

from trinity_local.providers import is_model_substitution


class TestARealSwapIsCaught:
    @pytest.mark.parametrize("requested,answered", [
        ("claude-fable-5-1", "claude-haiku-4-5"),     # the incident
        ("claude-opus-5", "claude-fable-5-1"),
        ("gpt-6-astra", "gpt-5.6-sol"),
        ("gemini-3.8-flash-high", "gemini-3.1-pro"),
        ("codex-mini-latest", "gpt-5"),               # no version, and no family the old rule knew
        ("gpt-5-mini", "gpt-5"),                      # another size, though one name begins with the other
        ("gpt-5.1", "gpt-5.10"),                      # versions are numbers, not the start of a text
        ("claude-opus-5-5", "claude-opus-5"),
    ])
    def test_a_different_model_is_a_substitution(self, requested, answered):
        assert is_model_substitution(requested, answered) is True


class TestAliasingIsNotASwap:
    @pytest.mark.parametrize("requested,answered", [
        ("gpt-6-astra", "GPT-6"),                       # coarser family name
        ("claude-opus-5", "claude-opus-5-20260101"),    # dated build
        ("gemini-3.8-flash-high", "Gemini 3.8 Flash"),  # spacing and case
        ("claude-opus-5", "claude-opus-5"),             # identical
        ("CLAUDE-OPUS-5", "claude-opus-5"),             # case only
        ("opus", "claude-opus-5-5"),                    # an alias the CLI resolves
        ("sonnet[1m]", "claude-sonnet-5-6"),
        ("default", "claude-opus-5-5"),
    ])
    def test_the_same_model_in_another_string_is_not(self, requested, answered):
        assert is_model_substitution(requested, answered) is False, (
            "a guard that fires on aliasing fails every healthy council")


class TestNothingToCompareIsNotEvidence:
    @pytest.mark.parametrize("requested,answered", [
        ("claude-fable-5-1", None), (None, "claude-haiku-4-5"),
        ("claude-fable-5-1", ""), ("", "claude-haiku-4-5"), (None, None),
    ])
    def test_a_missing_side_never_claims_substitution(self, requested, answered):
        """No echo is a provider that did not report, not a provider that
        swapped. Treating silence as a swap would drop healthy members."""
        assert is_model_substitution(requested, answered) is False
