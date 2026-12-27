"""The config surface: a pip user must be able to change providers.

`project_root()` is `Path(__file__).parents[2]`, which for a wheel install is
the Python lib directory. Before this surface existed, config.json resolved
somewhere unwritable and `default_primary_provider` — the whole "send every
council to one subscription" story — was unreachable for anyone who installed
from PyPI rather than cloning.
"""
from __future__ import annotations

import argparse
import json

import pytest

from trinity_local.commands import config_cmd
from trinity_local.config import config_path, load_config


def _args(**kw):
    ns = argparse.Namespace(config=None, init=False, path=False,
                            assignments=[], as_json=False)
    for k, v in kw.items():
        setattr(ns, k, v)
    return ns


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    return tmp_path


def _init(home):
    assert config_cmd.handle_config(_args(init=True)) == 0
    return home / "config.json"


class TestResolution:
    def test_state_dir_config_wins(self, home):
        cfg = home / "config.json"
        cfg.write_text(json.dumps({"providers": {}}))
        assert config_path(None) == cfg

    def test_state_dir_beats_repo_root_without_trinity_home_set(self, tmp_path, monkeypatch):
        """The pip-install case: no TRINITY_HOME, a repo checkout present.

        Without the state-dir preference the user's own ~/.trinity/config.json
        is ignored in favour of a checkout they may not even own, which is the
        unreachable-config bug this surface exists to fix.
        """
        from trinity_local import config as config_mod
        monkeypatch.delenv("TRINITY_HOME", raising=False)
        state, repo = tmp_path / "state", tmp_path / "repo"
        state.mkdir(); repo.mkdir()
        (state / "config.json").write_text(json.dumps({"providers": {}}))
        (repo / "config.json").write_text(json.dumps({"providers": {}}))
        monkeypatch.setattr(config_mod, "_home_path", lambda: state)
        monkeypatch.setattr(config_mod, "project_root", lambda: repo)
        assert config_path(None) == state / "config.json"

    def test_explicit_home_never_reaches_repo_root(self, home):
        """An explicit TRINITY_HOME is an isolation contract.

        Regression: `config --set` wrote the developer's checked-out
        config.json while running under an isolated home.
        """
        from trinity_local import config as config_mod
        repo = home / "fake_repo"
        repo.mkdir()
        (repo / "config.json").write_text(json.dumps({"providers": {}}))
        monkey = repo
        orig = config_mod.project_root
        config_mod.project_root = lambda: monkey
        try:
            resolved = config_path(None)
        finally:
            config_mod.project_root = orig
        assert resolved == home / "config.json"
        assert resolved != repo / "config.json"

    @staticmethod
    def _worktree(tmp_path, monkeypatch, *, main_cfg=True):
        """A main checkout with a linked worktree, laid out the way `git worktree add` does it."""
        from trinity_local import config as config_mod
        monkeypatch.delenv("TRINITY_HOME", raising=False)
        main, wt, state = tmp_path / "main", tmp_path / "main" / ".claude" / "worktrees" / "wt", tmp_path / "state"
        (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
        (main / ".git" / "worktrees" / "wt" / "commondir").write_text("../..\n")
        wt.mkdir(parents=True)
        state.mkdir()
        (wt / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n")
        if main_cfg:
            (main / "config.json").write_text(json.dumps({"providers": {}}))
        monkeypatch.setattr(config_mod, "_home_path", lambda: state)
        monkeypatch.setattr(config_mod, "project_root", lambda: wt)
        return main, wt, state

    def test_a_worktree_reads_its_main_checkouts_config(self, tmp_path, monkeypatch):
        """Nov 2026: scripts run from a worktree dispatched the bundled Gemini Flash while the user's own
        config (gitignored, in the main checkout) named Gemini 4 Argon High.
        MUTATION: drop the main-checkout step from config_path and this reds."""
        main, wt, state = self._worktree(tmp_path, monkeypatch)
        assert config_path(None) == main / "config.json"
        (wt / "config.json").write_text(json.dumps({"providers": {}}))
        assert config_path(None) == wt / "config.json"          # the worktree's own still wins
        (state / "config.json").write_text(json.dumps({"providers": {}}))
        assert config_path(None) == state / "config.json"       # and the state dir above both

    def test_an_isolated_home_never_reaches_the_main_checkout(self, tmp_path, monkeypatch):
        main, wt, state = self._worktree(tmp_path, monkeypatch)
        monkeypatch.setenv("TRINITY_HOME", str(state))
        assert config_path(None) == state / "config.json"

    @pytest.mark.parametrize("dotgit", ["", "not a gitdir line", "gitdir: /nowhere/at/all"])
    def test_a_malformed_link_falls_back_without_error(self, tmp_path, monkeypatch, dotgit):
        main, wt, state = self._worktree(tmp_path, monkeypatch)
        (wt / ".git").write_text(dotgit)
        assert config_path(None) == state / "config.json"

    def test_a_link_without_the_gitdir_prefix_is_not_followed(self, tmp_path, monkeypatch):
        """A .git file holding a valid git-directory path but not git's `gitdir:` format is malformed, not a
        link (Codex's verify read). MUTATION: drop the prefix check and this resolves to the main config."""
        main, wt, state = self._worktree(tmp_path, monkeypatch)
        (wt / ".git").write_text(str(main / ".git" / "worktrees" / "wt") + "\n")
        assert config_path(None) == state / "config.json"

    def test_a_worktree_whose_main_has_no_config_falls_back(self, tmp_path, monkeypatch):
        main, wt, state = self._worktree(tmp_path, monkeypatch, main_cfg=False)
        assert config_path(None) == state / "config.json"

    def test_the_real_layout_resolves(self):
        """This repository's own layout, when the test runs from a linked worktree: the link resolves to
        the directory holding the shared .git (a plain checkout has no link and returns None)."""
        from trinity_local import config as config_mod
        root = config_mod.project_root()
        main = getattr(config_mod._main_checkout, "__wrapped__", config_mod._main_checkout)(root)
        if (root / ".git").is_dir():
            assert main is None
        else:
            assert main is not None and (main / ".git").is_dir()

    def test_the_suite_cannot_reach_the_real_main_checkout(self, tmp_path, monkeypatch):
        """2026-11-08: with isolation removed by a mutant, config tests resolved and WROTE the founder's real
        config through this lookup. Under test it must never resolve the real main checkout, whatever else
        breaks. MUTATION: delete conftest's _no_real_main_checkout and this reds (run from a worktree)."""
        from trinity_local import config as config_mod
        real_main = getattr(config_mod._main_checkout, "__wrapped__", config_mod._main_checkout)(
            config_mod.project_root())
        if real_main is None or not (real_main / "config.json").exists():
            pytest.skip("not run from a linked worktree whose main checkout has a config.json")
        monkeypatch.delenv("TRINITY_HOME", raising=False)          # isolation broken, as the mutant broke it
        monkeypatch.setattr(config_mod, "_home_path", lambda: tmp_path)
        assert config_path(None) != real_main / "config.json"

    def test_init_creates_in_state_dir_and_is_idempotent(self, home, capsys):
        cfg = _init(home)
        assert cfg.exists()
        first = cfg.read_text()
        assert config_cmd.handle_config(_args(init=True)) == 0
        assert "already exists" in capsys.readouterr().out
        assert cfg.read_text() == first


class TestSet:
    def test_model_set_strips_conflicting_inline_flag(self, home):
        """`_reconcile_model_arg` makes an inline `--model X` authoritative.

        Editing only the `model` field would dispatch one model and record
        another, which is exactly the poisoning that function detects.
        """
        cfg = _init(home)
        before = json.loads(cfg.read_text())["providers"]["codex"]["args"]
        assert "--model" in before, "fixture must carry the inline flag to be meaningful"

        assert config_cmd.handle_config(
            _args(assignments=["providers.codex.model=gpt-6-astra"])) == 0

        codex = json.loads(cfg.read_text())["providers"]["codex"]
        assert codex["model"] == "gpt-6-astra"
        assert "--model" not in codex["args"]
        assert not any(str(a).startswith("--model=") for a in codex["args"])
        assert "--sandbox" in codex["args"], "unrelated args must survive"
        assert load_config(None).providers["codex"].model == "gpt-6-astra"

    def test_chair_round_trips_through_load_config(self, home):
        _init(home)
        assert config_cmd.handle_config(
            _args(assignments=["default_primary_provider=codex"])) == 0
        assert load_config(None).default_primary_provider == "codex"

    def test_disabling_a_provider_round_trips(self, home):
        _init(home)
        assert config_cmd.handle_config(
            _args(assignments=["providers.claude.enabled=false"])) == 0
        assert load_config(None).providers["claude"].enabled is False

    def test_backup_written_before_overwrite(self, home):
        cfg = _init(home)
        original = cfg.read_text()
        config_cmd.handle_config(_args(assignments=["default_primary_provider=codex"]))
        assert (home / "config.json.bak").read_text() == original


class TestRefusals:
    """A typo'd key is silently ignored by load_config, so an unvalidated
    --set would report success for a setting that never applies."""

    @pytest.mark.parametrize("assignment,fragment", [
        ("providers.nope.model=x", "no provider"),
        ("default_primary_provider=nope", "no provider"),
        ("typo=1", "unknown setting"),
        ("providers.codex.command=sh", "cannot set"),
        ("providers.codex.args=--x", "cannot set"),
        ("noequalssign", "KEY=VALUE"),
        ("providers.codex.enabled=maybe", "true/false"),
    ])
    def test_refused_with_nonzero_exit(self, home, assignment, fragment, capsys):
        cfg = _init(home)
        before = cfg.read_text()
        rc = config_cmd.handle_config(_args(assignments=[assignment]))
        assert rc == 1, f"{assignment!r} must be refused"
        assert fragment in capsys.readouterr().out
        assert cfg.read_text() == before, "a refused set must not write"

    def test_set_without_a_config_makes_one_unless_the_change_is_refused(self, home, tmp_path, capsys):
        """`status` advises this command alone on a home without a config.json; a file the user named is theirs to make."""
        named = tmp_path / "named.json"
        assert config_cmd.handle_config(_args(config=str(named), assignments=["default_primary_provider=codex"])) == 1
        assert "--init" in capsys.readouterr().out and not named.exists()
        assert config_cmd.handle_config(_args(assignments=["default_primary_provider=nobody"])) == 1
        assert not (home / "config.json").exists()
        assert config_cmd.handle_config(_args(assignments=["default_primary_provider=codex"])) == 0
        assert json.loads((home / "config.json").read_text())["default_primary_provider"] == "codex"


class TestTheBackupNeverShips:
    """`config --set` writes config.json.bak before every overwrite. That backup
    is per-machine provider state — which model, which effort, which provider is
    disabled. Two of them reached the public repo on 2026-09-08, one recording a
    provider that a mutation run had disabled. gitignore is the fix; this is the
    guard, because the exporter ships whatever is committed."""

    def test_backup_patterns_are_gitignored(self):
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        patterns = set(root.joinpath(".gitignore").read_text().split())
        assert "config.json.bak" in patterns
        assert "config.json.bak-*" in patterns
        # `config --init` sets an unloadable config aside under these names.
        assert "config.json.broken" in patterns
        assert "config.json.broken.*" in patterns


class TestHandEditedSwitches:
    """bool("false") is True: a provider switched off as the string "false" kept
    receiving the user's prompts. Switches read the words `config --set` accepts."""

    @pytest.mark.parametrize("value, expected", [
        ('"false"', False), ('"off"', False), ('"no"', False), ("0", False), ("null", False),
        ('"maybe"', False), ('"true"', True), ('"on"', True), ("1", True), ("true", True), ("false", False)])
    def test_a_provider_switch_reads_as_written(self, home, value, expected):
        cfg = _init(home)
        raw = json.loads(cfg.read_text(encoding="utf-8"))
        raw["providers"]["codex"]["enabled"] = json.loads(value)
        raw["notifications"] = json.loads(value)
        cfg.write_text(json.dumps(raw), encoding="utf-8")
        loaded = load_config()
        assert loaded.providers["codex"].enabled is expected, value
        assert loaded.notifications is expected, value

    def test_an_absent_switch_keeps_its_default(self, home):
        cfg = _init(home)
        raw = json.loads(cfg.read_text(encoding="utf-8"))
        raw["providers"]["codex"].pop("enabled", None)
        raw.pop("notifications", None)
        cfg.write_text(json.dumps(raw), encoding="utf-8")
        assert load_config().providers["codex"].enabled is True
        assert load_config().notifications is True

    def test_no_backup_is_tracked(self):
        import subprocess
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        out = subprocess.run(["git", "ls-files", "config.json.bak*"],
                             cwd=root, capture_output=True, text=True).stdout.strip()
        assert not out, f"a config backup is tracked and would be exported: {out}"


def test_a_written_real_config_is_healed_and_reported(tmp_path):
    """The session guard's restore: a changed file goes back byte for byte, a created one is removed, an
    untouched one is not reported. MUTATION: skip the restore and the bytes stay changed."""
    from tests import conftest
    changed_f, created_f, same_f = tmp_path / "a.json", tmp_path / "b.json", tmp_path / "c.json"
    changed_f.write_bytes(b"before")
    same_f.write_bytes(b"same")
    snap = {changed_f: b"before", created_f: None, same_f: b"same"}
    changed_f.write_bytes(b"after")
    created_f.write_bytes(b"new")
    assert sorted(conftest.heal_real_config(snap)) == sorted([changed_f, created_f])
    assert changed_f.read_bytes() == b"before" and not created_f.exists() and same_f.read_bytes() == b"same"


@pytest.mark.parametrize("where, inline", [("args", ["--effort", "low"]), ("args", ["--effort=low"]), ("command", ["claude", "--effort", "low", "-p"])])
def test_a_claude_effort_that_was_set_is_the_one_that_runs(tmp_path, monkeypatch, where, inline):
    """The setting was saved and shown, and the `--effort low` left in args is what Claude got."""
    from trinity_local.commands.config_cmd import _apply
    from trinity_local.config import load_config
    raw = {"providers": {"claude": {"type": "cli", "enabled": True, "command": ["claude", "-p"], "args": [], "effort": "xhigh", where: inline}}}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(raw))
    member = load_config(path).providers["claude"]
    assert member.effort == "low" and not any("effort" in a for a in [*member.command, *member.args]), "what runs is what is shown"
    _apply(raw, "providers.claude.effort=high")
    path.write_text(json.dumps(raw))
    member = load_config(path).providers["claude"]
    assert member.effort == "high" and not any("effort" in a for a in [*member.command, *member.args])
