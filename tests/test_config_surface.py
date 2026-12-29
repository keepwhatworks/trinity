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
import re
from pathlib import Path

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
        monkeypatch.setattr(config_mod, "trinity_home", lambda: state)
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
        monkeypatch.setattr(config_mod, "trinity_home", lambda: state)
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
        monkeypatch.setattr(config_mod, "trinity_home", lambda: tmp_path)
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

    def test_a_change_that_was_made_is_not_called_refused(self, home, capsys):
        """A folder had the backup's name: the change stood in the file, and the answer was "refused"."""
        cfg = _init(home)
        original = cfg.read_text()
        (home / "config.json.bak" / "mine").mkdir(parents=True)
        assert config_cmd.handle_config(_args(assignments=["default_primary_provider=codex"])) == 0
        assert load_config(None).default_primary_provider == "codex"
        copy = home / re.search(r"previous version at (\S+?)\)", capsys.readouterr().out)[1]
        assert copy.read_text() == original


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
        cfg.write_text(json.dumps(raw), encoding="utf-8")
        loaded = load_config()
        assert loaded.providers["codex"].enabled is expected, value

    def test_an_absent_switch_keeps_its_default(self, home):
        cfg = _init(home)
        raw = json.loads(cfg.read_text(encoding="utf-8"))
        raw["providers"]["codex"].pop("enabled", None)
        cfg.write_text(json.dumps(raw), encoding="utf-8")
        assert load_config().providers["codex"].enabled is True

    def test_no_backup_is_tracked(self):
        import subprocess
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


@pytest.mark.parametrize("written, runs", [({}, "high"), ({"effort": None}, "high"), ({"effort": "low"}, "low"), ({"effort": False}, None)])
def test_an_effort_that_was_switched_off_stays_off(tmp_path, written, runs):
    """`false` was read as "not said", and the default effort ran."""
    from trinity_local.config import load_config
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"providers": {"claude": {"type": "cli", "enabled": True, "command": ["claude", "-p"], "args": [], **written}}}))
    assert load_config(path).providers["claude"].effort == runs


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


def test_false_for_a_text_says_there_is_none(home):
    """`"fallback_model": false` is how a person switches one off. It made every lab unusable."""
    (home / "config.json").write_text('{"providers": {"claude": {"type": "cli", "command": ["claude"], "model": "m", "fallback_model": false, "verify_model": false}}}')
    claude = load_config().providers["claude"]
    assert (claude.model, claude.fallback_model, claude.verify_model) == ("m", None, None)


@pytest.mark.parametrize("text, wrong", [
    ("{oops", "not valid JSON"), ("[1]", "{ }"), ("{}", "`providers`"), ('{"providers": 7}', "`providers`"),
    ('{"providers": {"claude": 3}}', "`providers.claude`"), ('{"providers": {"claude": null}}', "`providers.claude`"),
    ('{"providers": {"claude": {"command": ["claude"]}}}', "`providers.claude.type`"),
    ('{"providers": {"claude": {"type": "cli", "command": "claude"}}}', "`providers.claude.command`"),
    ('{"providers": {"claude": {"type": "cli", "command": ["claude", 3]}}}', "`providers.claude.command`"),
    ('{"providers": {"claude": {"type": "cli", "command": ["claude"], "model": 5}}}', "`providers.claude.model`"),
    ('{"providers": {}, "default_primary_provider": 5}', "`default_primary_provider`")])
def test_a_config_of_the_wrong_shape_is_one_plain_sentence(home, monkeypatch, capsys, text, wrong):
    """Which file, what is wrong, how to repair it, from every command; it was a traceback for all but broken JSON."""
    from trinity_local import health_checks, main, setup_check
    monkeypatch.setattr(setup_check, "MEMBERS", ())
    monkeypatch.setattr("trinity_local.adapters.check_all_adapters", lambda: [])
    path = home / "config.json"
    path.write_text(text)
    for command in (["config"], ["config", "--set", "default_primary_provider=codex"], ["plan", "Now or later?"], ["trust", "cache"]):
        monkeypatch.setattr("sys.argv", ["trinity-local", *command])
        try:
            main.main()
        except SystemExit as end:
            assert end.code in (0, 1), command
        said = "".join(capsys.readouterr())
        if command[0] != "trust":           # it needs no config
            assert str(path) in said and wrong in said and "trinity-local config --init" in said, (command, said)
            assert len(said.strip().splitlines()) == 1, said
    row = health_checks._check_config()
    assert not row.ok and wrong in row.detail and str(path) in row.detail and "config --init" in row.fix
    report = setup_check.run_check()
    assert wrong in report["config_error"]
    row, = [line for line in setup_check.format_check(report).splitlines() if wrong in line]
    assert row.count(str(path)) == 1, row
    assert path.read_text() == text


def test_every_setting_is_read_by_something():
    """`max_turns`, `notifications` and `task_preferences` were checked, shown and settable, and nothing used them."""
    import dataclasses
    import re

    from trinity_local import config, telemetry
    src = Path(config.__file__).parent
    fields = {(f.name, home) for cls, home in ((config.AppConfig, "config.py"), (config.ProviderConfig, "config.py"), (telemetry.TelemetrySettings, "telemetry.py"))
              for f in dataclasses.fields(cls)}
    used = "\n".join(p.read_text(encoding="utf-8") for p in src.rglob("*.py") if p.name != "config.py")
    unread = {name for name, _ in fields if not re.search(rf"\.{name}\b(?!\s*=[^=])|getattr\([^\n]*\"{name}\"", used)}
    assert not unread, f"nothing reads {sorted(unread)}"


def test_a_program_trinity_does_not_know_runs_as_it_is_written(tmp_path):
    """Its own `--model deep-9` was taken out of the command and never passed, while the record said deep-9 ran."""
    from trinity_local.commands.config_cmd import _apply
    from trinity_local.config import load_config
    raw = {"providers": {n: {"type": "cli", "enabled": True, "command": [n, "--model", "deep-9", "--effort", "max", "run"], "args": ["--model=deep-9"]} for n in ("mylab", "claude")}}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(raw))
    mine, claude = (load_config(path).providers[n] for n in ("mylab", "claude"))
    assert (mine.command, mine.args) == (raw["providers"]["mylab"]["command"], ["--model=deep-9"]) and (mine.model, mine.effort) == ("deep-9", "max")
    assert (claude.command, claude.args) == (["claude", "run"], []) and (claude.model, claude.effort) == ("deep-9", "max"), "Trinity passes these itself"
    for setting in ("model=deep-10", "effort=low"):
        with pytest.raises(ValueError, match="does not know"):
            _apply(raw, f"providers.mylab.{setting}")


def test_a_lab_without_a_program_cannot_be_switched_on(tmp_path):
    """status said "installed and authenticated", and the plan failed with "list index out of range"."""
    from trinity_local.commands.config_cmd import change_settings
    from trinity_local.config import ConfigError, load_config
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"providers": {"claude": {"type": "cli", "enabled": False, "command": [], "args": []}}}))
    assert not load_config(path).providers["claude"].enabled, "one that is off does no harm"
    with pytest.raises(ValueError, match="names no program"):
        change_settings(path, ["providers.claude.enabled=true"])
    path.write_text(path.read_text().replace("false", "true"))
    with pytest.raises(ConfigError, match="names no program"):
        load_config(path)


def test_the_lab_it_says_to_switch_on_is_one_that_has_a_program(monkeypatch):
    from trinity_local import config, health_checks
    def off(name, command): return config.ProviderConfig(name=name, type="cli", enabled=False, command=command, args=[])
    both = config.AppConfig(providers={"claude": off("claude", []), "codex": off("codex", ["codex", "exec"])})
    monkeypatch.setattr(config, "load_config", lambda *a, **k: both)
    assert "providers.codex.enabled=true" in health_checks._check_config().fix


def test_a_wrapper_the_user_calls_codex_keeps_one_model(tmp_path):
    """`config --set` said "set", and Codex went on starting with the `-m` in args."""
    from trinity_local.commands.config_cmd import _apply
    from trinity_local.config import load_config
    raw = {"providers": {"codex": {"type": "codex", "enabled": True, "command": ["mycodex", "exec"], "args": ["-m", "old-1"]}}}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(raw))
    assert (load_config(path).providers["codex"].model, load_config(path).providers["codex"].args) == ("old-1", [])
    for python in ("python", "python3.12", "/usr/bin/python3", "py"):
        raw["providers"]["codex"]["command"] = [python, "-m", "my_wrapper", "exec"]
        path.write_text(json.dumps(raw))
        assert load_config(path).providers["codex"].command == [python, "-m", "my_wrapper", "exec"], "there it names the program"
    raw["providers"]["codex"]["command"] = ["mycodex", "exec"]
    _apply(raw, "providers.codex.model=new-2")
    path.write_text(json.dumps(raw))
    assert (load_config(path).providers["codex"].model, load_config(path).providers["codex"].args) == ("new-2", [])


# ── the sweep of 1.8.1 (2026-12-28) ─────────────────────────────────────────

@pytest.mark.parametrize("held, wrong", [
    ({"providers": {"codex": {"type": "codex", "command": "env API_KEY=s3cr3t-value codex exec"}}}, "`providers.codex.command` must be a list of texts, in [ ], and it is a text"),
    ({"providers": {"codex": {"type": "codex", "command": ["codex"], "model": ["s3cr3t-value"]}}}, "a list"),
    ({"providers": "s3cr3t-value"}, "it is a text"), (["s3cr3t-value"], "it holds a list")])
def test_what_is_wrong_is_said_without_what_is_there(home, held, wrong):
    """The message goes to the agent that asked, and a command written as one text had a key in its first words."""
    from trinity_local.config import ConfigError
    (home / "config.json").write_text(json.dumps(held))
    with pytest.raises(ConfigError) as said:
        load_config()
    assert wrong in str(said.value) and "s3cr3t" not in str(said.value)


def test_settings_in_a_closed_folder_are_not_absent(tmp_path, monkeypatch, capsys):
    """They turned Claude off, and `os.path.lexists` answers no for what may not be looked at: Claude got the diff."""
    import os
    shut = tmp_path / "state"
    shut.mkdir()
    (shut / "config.json").write_text(json.dumps({"providers": {"claude": {"type": "cli", "command": ["claude"], "enabled": False}}}))
    monkeypatch.setenv("TRINITY_HOME", str(shut))
    monkeypatch.setattr(os.path, "lexists", lambda p: False)       # as on Python 3.11 to 3.13
    shut.chmod(0)
    try:
        if os.access(shut, os.X_OK):
            pytest.skip("this account may read everything")
        with pytest.raises(ValueError, match="cannot be read"):
            load_config(required=False)
        assert config_cmd.handle_config(_args(assignments=["providers.claude.enabled=true"])) == 1
        assert "Permission denied" in (said := capsys.readouterr().out) and "--init" not in said, "it is not one that has to be made"
        # The usual folder, with the settings of a checkout to fall back on.
        monkeypatch.delenv("TRINITY_HOME")
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        (tmp_path / ".trinity").symlink_to(shut)
        monkeypatch.setattr("trinity_local.config.project_root", lambda: tmp_path / "repo")
        (tmp_path / "repo").mkdir()
        (tmp_path / "repo" / "config.json").write_text(json.dumps({"providers": {}}))
        assert config_path() == tmp_path / ".trinity" / "config.json"
        monkeypatch.setenv("TRINITY_HOME", str(shut))
    finally:
        shut.chmod(0o700)
    assert not load_config().providers["claude"].enabled
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "none"))
    assert load_config().providers["claude"].enabled, "where there is none, the defaults"


@pytest.mark.parametrize("held, change", [
    ({"codex": {"type": "codex", "command": ["codex", "exec"], "model": 123}}, "providers.codex.model=gpt-6.2-sol"),
    ({"codex": {"type": "codex", "command": ["codex", "exec"]}, "unused": {"type": "cli", "command": [], "enabled": True}}, "providers.unused.enabled=false")])
def test_a_change_that_repairs_the_settings_is_made(home, held, change, capsys):
    """The settings had to be whole before the change that makes them whole."""
    from trinity_local.config import ConfigError
    (home / "config.json").write_text(json.dumps({"providers": held}))
    with pytest.raises(ConfigError):
        load_config()
    assert config_cmd.handle_config(_args(assignments=[change])) == 0 and load_config()
    # A change beside the fault leaves settings none can use, and is refused with the name of the file.
    (home / "config.json").write_text(json.dumps({"providers": held}))
    capsys.readouterr()
    assert config_cmd.handle_config(_args(assignments=["providers.codex.verify_effort=high"])) == 1
    assert str(home / "config.json") in capsys.readouterr().out and json.loads((home / "config.json").read_text()) == {"providers": held}


@pytest.mark.parametrize("value, ok", [("max", False), ("none", False), ("high", True), ("minimal", True), ("", True)])
def test_a_gemini_level_is_one_that_verify_takes(home, value, ok, capsys):
    """`max` was set, and every read of Gemini's failed after it."""
    _init(home)
    capsys.readouterr()
    assert config_cmd.handle_config(_args(assignments=[f"providers.antigravity.verify_effort={value}"])) == (0 if ok else 1)
    assert ok or "no level of a Gemini model" in capsys.readouterr().out
    assert config_cmd.handle_config(_args(assignments=[f"providers.codex.verify_effort={value}"])) == 0, "for the others both are levels"
    if value:
        capsys.readouterr()
        assert config_cmd.handle_config(_args(assignments=[f"providers.antigravity.effort={value}"])) == 1
        assert (f"gemini-4-neon-{value}" in capsys.readouterr().out) == ok, "a name is offered only when there is such a level"


@pytest.mark.parametrize("providers, change", [({"claude": 3}, "providers.claude.model=x"), ({"codex": {"type": "codex", "command": "codex exec"}}, "providers.codex.model=x")])
def test_a_change_makes_no_sense_of_a_setting_that_has_none(home, providers, change, capsys):
    """`"codex exec"` was taken apart into its letters, and written back as a list of them."""
    (home / "config.json").write_text(json.dumps({"providers": providers}))
    assert config_cmd.handle_config(_args(assignments=[change])) == 1 and "must be" in capsys.readouterr().out
    assert json.loads((home / "config.json").read_text()) == {"providers": providers}


def test_a_local_model_takes_no_effort(home, capsys):
    path = _init(home)
    raw = json.loads(path.read_text())
    raw["providers"]["mlx"] = {"type": "mlx", "command": ["python3"], "model": "m", "enabled": False}
    path.write_text(json.dumps(raw))
    assert config_cmd.handle_config(_args(assignments=["providers.mlx.effort=high"])) == 1 and "no way to give mlx an effort" in capsys.readouterr().out
    assert config_cmd.handle_config(_args(assignments=["providers.mlx.model=n"])) == 0


def test_two_settings_files_keep_two_backups(tmp_path):
    for name in ("work.json", "work.conf", "work"):
        path = tmp_path / name
        path.write_text(json.dumps({"providers": {"codex": {"type": "codex", "command": ["codex"], "model": name}}}))
        assert config_cmd.handle_config(_args(config=str(path), assignments=["providers.codex.model=new"])) == 0
    assert {p.name: json.loads(p.read_text())["providers"]["codex"]["model"] for p in tmp_path.glob("*.bak")} == {
        "work.json.bak": "work.json", "work.conf.bak": "work.conf", "work.bak": "work"}


def test_the_backup_is_the_version_just_before(home, monkeypatch):
    """The copy was put in place after the lock was let go: of two changes at once the older version could end there."""
    import os

    from trinity_local.utils import file_lock
    _init(home)
    replace, held = os.replace, []

    def look(a, b):
        if str(b).endswith(".bak"):
            with file_lock(home) as free:
                held.append(not free)
        replace(a, b)
    monkeypatch.setattr(os, "replace", look)
    assert config_cmd.handle_config(_args(assignments=["default_primary_provider=codex"])) == 0 and held == [True]


def test_a_config_link_that_leads_nowhere_is_kept_through_two_repairs(home, capsys):
    path = home / "config.json"
    path.symlink_to(home / "unmounted" / "config.json")
    assert config_cmd.handle_config(_args(init=True)) == 0
    path.write_text("{oops")
    assert config_cmd.handle_config(_args(init=True)) == 0
    assert (home / "config.json.broken").is_symlink() and (home / "config.json.broken.2").read_text() == "{oops"
    assert "config.json.broken.2" in capsys.readouterr().out and load_config()


@pytest.mark.parametrize("held", [None, "{oops"])
def test_init_writes_over_nothing_another_command_wrote_meanwhile(home, monkeypatch, held, capsys):
    """Between the look and the write another one had made the config and set a model in it."""
    path = home / "config.json"
    if held:
        path.write_text(held)
    ask = config_cmd._bundled_default

    def slow():
        monkeypatch.setattr(config_cmd, "_bundled_default", ask)
        assert config_cmd.handle_config(_args(init=True)) == 0
        assert config_cmd.handle_config(_args(assignments=["providers.codex.model=mine"])) == 0
        return ask()
    monkeypatch.setattr(config_cmd, "_bundled_default", slow)
    assert config_cmd.handle_config(_args(init=True)) == 0 and "already exists" in capsys.readouterr().out
    assert load_config().providers["codex"].model == "mine"
    assert [p.read_text() for p in home.glob("*.broken*")] == ([held] if held else [])


def test_a_refused_first_change_leaves_what_another_command_wrote(home, monkeypatch):
    change = config_cmd.change_settings

    def slow(path, assignments, **more):
        monkeypatch.setattr(config_cmd, "change_settings", change)
        change(path, ["providers.codex.model=mine"])
        return change(path, assignments, **more)
    monkeypatch.setattr(config_cmd, "change_settings", slow)
    assert config_cmd.handle_config(_args(assignments=["default_primary_provider=nobody"])) == 1
    assert load_config().providers["codex"].model == "mine"


def test_a_new_file_is_whole_or_not_there(tmp_path, monkeypatch):
    """The first config lay empty for a moment, and a command started then called it broken."""
    import os

    from trinity_local.utils import write_new
    path, link = tmp_path / "config.json", os.link
    seen = []
    monkeypatch.setattr(os, "link", lambda a, b: seen.append(path.exists()) or link(a, b))
    assert write_new(path, "whole") and path.read_text() == "whole" and seen == [False] and path.stat().st_mode & 0o777 == 0o600
    assert not write_new(path, "second") and path.read_text() == "whole"

    def no_links(a, b):
        raise OSError("not on this drive")
    monkeypatch.setattr(os, "link", no_links)
    assert not write_new(path, "third") and path.read_text() == "whole"
    assert write_new(tmp_path / "b.json", "whole") and (tmp_path / "b.json").read_text() == "whole"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["b.json", "config.json"]


def test_a_broken_config_is_there_again_when_the_new_one_cannot_be_written(patch_trinity_home, monkeypatch):
    from trinity_local.commands import config_cmd
    path = patch_trinity_home / "config.json"
    path.write_text("{broken")

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(config_cmd, "write_new", full)
    with pytest.raises(OSError):
        config_cmd._init(path)
    assert path.read_text() == "{broken" and [p.name for p in patch_trinity_home.glob("config.json*")] == ["config.json"]
    path.unlink()
    with pytest.raises(OSError):        # and with none there it is the same plain error
        config_cmd._init(path)
