"""The recorded reasoning effort is the one the program was started with.

Claude and Codex take it as a flag; agy's level is the end of the model's name. A council once recorded "high" and ran
at xhigh, and until 2026-12-27 every council recorded none for Gemini. Whole runs: `the_record_is_what_happened` in
tests/every_state.py."""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from trinity_local import providers as P
from trinity_local.config import ProviderConfig

_TYPE = {"claude": "cli", "codex": "codex", "antigravity": "cli"}
_MODEL = {"claude": "claude-opus-5", "codex": "gpt-6-astra",
          "antigravity": "gemini-3.8-flash-high"}
_EFFORT = {"claude": "xhigh", "codex": "medium", "antigravity": "high"}


def _cfg(name: str, **over) -> ProviderConfig:
    base = dict(
        name=name, type=_TYPE[name], enabled=True,
        command={"claude": ["claude", "-p"], "codex": ["codex", "exec"],
                 "antigravity": ["agy", "-p"]}[name],
        args=[], model=_MODEL[name], effort=_EFFORT[name])
    base.update(over)
    return ProviderConfig(**base)


def _argv(cfg, monkeypatch) -> list[str]:
    prov = P.make_provider(cfg)
    seen: list[list[str]] = []

    def _cap(self, command, cwd, **kw):
        seen.append(list(command))
        raise RuntimeError("captured")

    monkeypatch.setattr(type(prov), "_run_command", _cap, raising=True)
    try:
        prov.run("hello", Path(tempfile.mkdtemp()))
    except Exception:
        pass
    assert seen, "the provider never reached _run_command; the seam moved"
    return seen[0]


class TestTheLevelIsOnTheWire:
    @pytest.mark.parametrize("name", ["claude", "codex"])
    def test_a_flag_seat_puts_its_effort_on_the_command_line(self, name, monkeypatch):
        argv = " ".join(str(a) for a in _argv(_cfg(name), monkeypatch))
        assert _EFFORT[name] in argv, f"{name}: effort not on argv: {argv}"

    def test_antigravity_carries_its_level_in_the_model_sku(self, monkeypatch):
        """No flag, and that is correct — the level is the model."""
        argv = [str(a) for a in _argv(_cfg("antigravity"), monkeypatch)]
        assert not any("effort" in a.lower() for a in argv), (
            f"agy has no effort flag; something added one: {argv}")
        assert "gemini-3.8-flash-high" in argv


class TestTheStampMatchesIt:
    @pytest.mark.parametrize("name", ["claude", "codex", "antigravity"])
    def test_every_seat_records_its_level(self, name):
        assert P.run_effort(_cfg(name)) == _EFFORT[name]

    def test_the_models_name_decides_for_gemini(self):
        assert P.run_effort(_cfg("antigravity", effort="low")) == "high"
        assert P.run_effort(_cfg("antigravity", model="gemini-3.8-flash")) is None

    def test_no_effort_is_none(self):
        assert P.run_effort(_cfg("claude", effort=None)) is None


class TestTheSkuParserDoesNotGuess:
    @pytest.mark.parametrize("model,level", [
        ("gemini-3.8-flash-high", "high"),
        ("gemini-3.8-flash-low", "low"),
        ("gemini-3.8-flash-xhigh", "xhigh"),
        ("gemini-3.8-flash", None),
        ("gemini-3.1-pro", None),
        ("claude-opus-5", None),
        ("", None),
        (None, None),
    ])
    def test_only_a_real_trailing_level_counts(self, model, level):
        assert P.sku_effort(model) == level

    def test_a_strange_suffix_is_not_invented_into_a_level(self):
        """`flash` is not an effort. Guessing here would stamp a level nobody set."""
        assert P.sku_effort("gemini-3.8-turbo") is None
