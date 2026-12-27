"""`trinity-local install --check`: the read-only three-CLI onboarding check (amd_0280)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from trinity_local import setup_check as sc

AGY_LISTED = sc.agy_listed_models        # conftest replaces it in every test


@pytest.fixture
def home(patch_trinity_home: Path, monkeypatch) -> Path:
    monkeypatch.setattr(Path, "home", lambda: patch_trinity_home)
    return patch_trinity_home


class TestIsRegistered:
    def test_absent_config_is_not_registered(self, home):
        for provider, _, _ in sc.MEMBERS:
            assert sc.is_registered(provider) is False

    def test_json_harnesses(self, home):
        (home / ".claude.json").write_text(json.dumps({"mcpServers": {"trinity-local": {"command": "sh"}}}))
        (home / ".gemini").mkdir()
        (home / ".gemini" / "settings.json").write_text(json.dumps({"mcpServers": {"other": {}}}))
        assert sc.is_registered("claude") is True
        assert sc.is_registered("antigravity") is False

    @pytest.mark.parametrize("toml, expected", [
        ('[mcp_servers.trinity-local]\ncommand = "sh"\n', True),
        ('[mcp_servers."trinity-local"]\ncommand = "sh"\n', True),
        ('[mcp_servers]\ntrinity-local = { command = "sh", args = [] }\n', True),
        ('[mcp_servers.other]\ncommand = "sh"\n', False),
        ('[mcp_servers.trinity-local]\ncommand = "a-program-that-is-gone"\n', False),
    ])
    def test_codex_toml_shapes(self, home, toml, expected):
        (home / ".codex").mkdir()
        (home / ".codex" / "config.toml").write_text(toml)
        assert sc.is_registered("codex") is expected

    def test_unreadable_config_is_none_not_false(self, home):
        """A corrupt config is a different fix from a missing registration."""
        (home / ".claude.json").write_text("{not json")
        assert sc.is_registered("claude") is None

    def test_unreadable_config_fix_is_a_command_that_finds_the_error(self, home):
        import subprocess
        (home / ".claude.json").write_text("{not json")
        cmd = sc.unreadable_config_fix("claude").split("   #")[0]
        r = subprocess.run(cmd.replace("python3", sys.executable, 1), shell=True, capture_output=True, text=True)
        assert r.returncode != 0 and "line 1" in (r.stderr + r.stdout)
        (home / ".claude.json").write_text("{}")
        assert subprocess.run(cmd.replace("python3", sys.executable, 1), shell=True).returncode == 0


class TestAdviceClosure:
    def test_install_mcp_clears_not_registered(self, home, monkeypatch):
        """The fix the check prints for 'NOT registered' must clear it."""
        from trinity_local.commands import install as _install
        assert all(sc.is_registered(p) is False for p, _, _ in sc.MEMBERS)
        for d in (".claude", ".gemini", ".codex"):   # installing a CLI creates its folder
            (home / d).mkdir()
        monkeypatch.setattr(_install, "_resolve_mcp_command",
                            lambda: (str(sys.executable), ["-m", "trinity_local.main", "--mcp"]))
        _install.handle_install_mcp(SimpleNamespace(scope="user"))
        assert all(sc.is_registered(p) is True for p, _, _ in sc.MEMBERS)


class TestNewerFamilies:
    LISTED = ["gemini-3.8-flash-high", "gemini-3.1-pro-high", "gemini-4-argon-high", "claude-opus-4-6-thinking"]

    def test_flags_a_newer_major_family_only(self):
        assert sc.newer_families("gemini-3.8-flash-high", self.LISTED) == ["gemini-4-argon-high"]

    def test_reads_display_names_too(self):
        assert sc.newer_families("Gemini 3.1 Pro (high)", self.LISTED) == ["gemini-4-argon-high"]

    def test_same_family_is_not_newer(self):
        assert sc.newer_families("gemini-3.1-pro-high", ["gemini-3.8-flash-high"]) == []

    def test_unknown_member_model_flags_nothing(self):
        assert sc.newer_families(None, self.LISTED) == []


def _adapter(installed=True, count=3):
    return SimpleNamespace(installed=installed, version="1.0" if installed else None, transcript_count=count)


def _config(model="gemini-3.8-flash-high", enabled=True):
    return SimpleNamespace(providers={"antigravity": SimpleNamespace(model=model, enabled=enabled)})


class TestCheckMember:
    @pytest.mark.parametrize("folder", [True, False])
    def test_missing_cli_gets_the_install_command(self, home, monkeypatch, folder):
        """`install-mcp` passes over a tool that is not on the machine, so it is named only where the tool left a trace."""
        from trinity_local.commands import install
        monkeypatch.setattr(install, "_harness_present", lambda label: folder)
        c = sc.check_member("codex", "codex", "Codex CLI", adapter=_adapter(installed=False), config=None)
        assert not c.ready
        assert any("npm install -g @openai/codex" in f for f in c.fixes)
        assert ("trinity-local install-mcp" in c.fixes) is folder

    def test_newer_model_is_reported_never_switched(self, home):
        c = sc.check_member("antigravity", "agy", "agy", adapter=_adapter(), config=_config(),
                          listed=["gemini-3.8-flash-high", "gemini-4-argon-high"])
        assert c.newer_models == ["gemini-4-argon-high"]
        assert c.member_model == "gemini-3.8-flash-high"           # untouched
        assert any("does not switch on its own" in n for n in c.notes)

    def test_a_model_name_cannot_carry_a_command_into_the_advice(self, home):
        """The names come from what agy lists. MUTATION: drop shlex.quote and pasting the advice runs `id`."""
        import shlex
        c = sc.check_member("antigravity", "agy", "agy", adapter=_adapter(), config=_config(), listed=["gemini-4-pro$(id)"])
        (note,) = [n for n in c.notes if "--set" in n]
        assert shlex.split(note.split("--set ")[1]) == ["providers.antigravity.model=gemini-4-pro$(id)"]
        assert "'gemini-4-pro$(id)'" in note

    def test_a_retired_codex_model_names_its_successor_and_the_fix_clears_it(self, home, monkeypatch):
        """MUTATION: drop codex_successor and an upgraded user learns of it when the lab stops answering."""
        from trinity_local.config import load_config
        from trinity_local.setup_check import ensure_new_user_config
        codex = home / "codex"
        codex.mkdir()
        monkeypatch.setenv("CODEX_HOME", str(codex))
        monkeypatch.setattr(sc, "codex_features_listing", lambda: None)
        ensure_new_user_config(listed=[])
        ask = lambda: sc.check_member("codex", "codex", "Codex CLI", adapter=_adapter(), config=load_config())  # noqa: E731
        now = ask().member_model
        for held in ("[]", "{}", '{"models": [1]}', "no json"):
            (codex / "models_cache.json").write_text(held)
            assert not any("codex.model" in f for f in ask().fixes)
        (codex / "models_cache.json").write_text(json.dumps({"models": [
            {"slug": "gpt-9-new", "upgrade": None}, {"slug": now, "upgrade": {"model": "gpt-9-new"}}]}))
        (fix,) = [f for f in ask().fixes if "codex.model" in f]
        from types import SimpleNamespace as NS
        from trinity_local.commands.config_cmd import handle_config
        assert handle_config(NS(assignments=[fix.split("--set ")[1]], config=None)) == 0
        assert ask().member_model == "gpt-9-new" and not any("codex.model" in f for f in ask().fixes)

    def test_disabled_member_is_not_ready(self, home):
        c = sc.check_member("antigravity", "agy", "agy", adapter=_adapter(), config=_config(enabled=False), listed=[])
        assert not c.member_enabled and not c.ready
        assert "trinity-local config --set providers.antigravity.enabled=true" in c.fixes


class TestRunCheck:
    def test_writes_nothing_and_names_its_config_source(self, home, monkeypatch):
        monkeypatch.setattr(sc, "agy_listed_models", lambda: [])
        before = sorted(str(p) for p in home.rglob("*"))
        report = sc.run_check()
        assert sorted(str(p) for p in home.rglob("*")) == before
        assert report["writes_nothing"] is True
        assert report["config_source"].startswith("bundled defaults")   # isolated home has no config.json
        assert len(report["members"]) == 3
        assert any("council" in a for a in report["next"]["asks"]) and any("Verify" in a for a in report["next"]["asks"])

    def test_council_ready_needs_two(self, home, monkeypatch):
        monkeypatch.setattr(sc, "agy_listed_models", lambda: [])
        report = sc.run_check()
        assert report["council_ready"] == (len(report["ready"]) >= 2)

    def test_cli_flag_prints_json(self, home, monkeypatch, capsys):
        from trinity_local.commands.install_umbrella import handle_install_umbrella
        monkeypatch.setattr(sc, "agy_listed_models", lambda: [])
        assert handle_install_umbrella(SimpleNamespace(check=True, as_json=True)) == 0
        assert json.loads(capsys.readouterr().out)["writes_nothing"] is True

    def test_the_command_leaves_no_file(self, home, monkeypatch, capsys):
        """It said `writes_nothing` and logged its own use on every run (sweep of 2026-12-26). MUTATION: drop
        `args.check` from main._record_verb_use."""
        from trinity_local import main as M
        monkeypatch.setattr(sc, "agy_listed_models", lambda: [])
        monkeypatch.setattr(sys, "argv", ["trinity-local", "install", "--check", "--json"])
        try:
            M.main()
        except SystemExit as stop:
            assert not stop.code
        assert json.loads(capsys.readouterr().out)["writes_nothing"] is True
        assert [p for p in Path(os.environ["TRINITY_HOME"]).rglob("*") if p.is_file()] == []


def test_with_every_member_off_status_names_one_that_is_installed(tmp_path, monkeypatch):
    """It named the first by the alphabet: enabling an absent CLI cleared the line and left `plan` with no member."""
    from trinity_local import health_checks, runtime_env
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    cfg = json.loads((Path(sc.__file__).parent / "data" / "config.example.json").read_text())
    for p in cfg["providers"].values():
        p["enabled"] = False
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    monkeypatch.setattr(runtime_env, "which_on_runtime_path", lambda name: "/bin/codex" if name == "codex" else None)
    assert health_checks._check_config().fix == "trinity-local config --set providers.codex.enabled=true"


def test_enable_fix_clears_a_disabled_member(tmp_path, monkeypatch):
    """Advice closure: the printed `config --set ... enabled=true` re-enables the member."""

    import subprocess
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    from trinity_local.config import load_config
    src = Path(sc.__file__).parent / "data" / "config.example.json"
    cfg = json.loads(src.read_text())
    cfg["providers"]["antigravity"]["enabled"] = False
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    assert not load_config().providers["antigravity"].enabled
    c = sc.check_member("antigravity", "agy", "agy", adapter=_adapter(), config=load_config(), listed=[])
    fix = next(f for f in c.fixes if "--set" in f)
    args = fix.split()[1:]                                   # drop the leading `trinity-local`
    env = dict(__import__("os").environ, TRINITY_HOME=str(tmp_path),
               PYTHONPATH=str(Path(sc.__file__).parents[1]))
    r = subprocess.run([sys.executable, "-m", "trinity_local.main", *args], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert load_config().providers["antigravity"].enabled



class TestNewUserGemini:
    def test_gemini_4_pro_wins_when_served(self):
        listed = ["gemini-3.8-flash-high", "gemini-3.1-pro-high", "gemini-4-flash-high",
                  "gemini-4-pro-low", "gemini-4-pro-high", "claude-opus-4-6-thinking"]
        assert sc.best_gemini(listed) == "gemini-4-pro-high"

    def test_today_newest_version_first(self):
        """Without Gemini 4 the newest 3.x wins over an older Pro (founder kept 3.8 Flash)."""
        assert sc.best_gemini(["gemini-3.8-flash-high", "gemini-3.1-pro-high", "gemini-3.8-flash-low"]) == "gemini-3.8-flash-high"

    def test_names_and_levels_it_does_not_know(self):
        """What agy listed on 2026-12-26: a new user got gemini-4-carbon-high, because `xhigh` ranked last
        and the name order decided the rest."""
        assert sc.best_gemini(["gemini-3.8-flash-high", "gemini-4-neon-high", "gemini-4-neon-xhigh", "gemini-4-neon-low",
                               "gemini-4-carbon-high", "gemini-4-hydrogen-xhigh"]) == "gemini-4-neon-xhigh"
        assert sc.best_gemini(["gemini-4-flash-xhigh", "gemini-4-neon-low"]) == "gemini-4-neon-low"
        assert sc.best_gemini(["gemini-4-neon-xhigh", "gemini-4-pro-high"]) == "gemini-4-pro-high"

    def test_nothing_listed(self):
        assert sc.best_gemini([]) is None

    def test_new_user_config_is_seeded_once_and_never_rewritten(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        msg = sc.ensure_new_user_config(listed=["gemini-4-pro-high", "gemini-3.8-flash-high"])
        cfg = json.loads((tmp_path / "config.json").read_text())
        assert cfg["providers"]["antigravity"]["model"] == "gemini-4-pro-high" and "gemini-4-pro-high" in msg
        cfg["providers"]["antigravity"]["model"] = "my-choice"
        (tmp_path / "config.json").write_text(json.dumps(cfg))
        assert sc.ensure_new_user_config(listed=["gemini-5-pro-high"]) is None       # existing user: untouched
        assert json.loads((tmp_path / "config.json").read_text())["providers"]["antigravity"]["model"] == "my-choice"


class TestAGeminiThatIsGone:
    """On 2026-12-27 agy no longer served any Gemini 3.8, the model 1.7.408 wrote into every config: the member answered
    nothing, and `status` and the install check called it ready. The live run of 1.8.0 found it; no test here could."""
    LISTED = ["gemini-4-neon-high", "gemini-4-neon-xhigh", "claude-opus-5-5-high"]

    @pytest.mark.parametrize("model, listed, instead", [
        ("gemini-3.8-flash-high", LISTED, "gemini-4-neon-xhigh"), ("gemini-4-neon-high", LISTED, None),
        ("gemini-4-neon", LISTED, None),                            # without its level: `--effort` gives it
        ("gemini-3.8-flash", ["gemini-3.8-flash-lite-high", *LISTED], "gemini-4-neon-xhigh"),      # another model, not a level
        ("Gemini Neon (High)", LISTED, None), (None, LISTED, None), ("my-tuned-one", LISTED, None),
        ("gemini-3.8-flash-high", [], None), ("gemini-3.8-flash-high", ["1.6.4"], None),       # agy gave no list: nothing is known
        ("gemini-3.8-flash-high", ["claude-opus-5-5-high"], None)])       # nor from Google's own list without one Gemini
    def test_which_model_is_gone(self, model, listed, instead):
        assert sc.gemini_instead_of(model, listed) == instead

    def test_the_list_is_read_as_agy_prints_it(self, tmp_path, monkeypatch):
        printed = "Fetching available models...\ngemini-4-neon-xhigh\tGemini Neon (XHigh)\nclaude-opus-5-5-high\tClaude\n"
        monkeypatch.setattr("trinity_local.runtime_env.run_with_runtime_env", lambda argv, **k: SimpleNamespace(
            returncode=0 if argv == ["agy", "models"] and k["timeout"] == 5 else 1, stdout=printed))
        assert AGY_LISTED(timeout=5) == ["gemini-4-neon-xhigh", "claude-opus-5-5-high"] and AGY_LISTED(timeout=6) == []

    def test_the_check_does_not_call_it_ready_and_its_fix_clears_it(self, tmp_path, monkeypatch):
        import subprocess

        from trinity_local.config import load_config
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        monkeypatch.setattr("trinity_local.health_checks._signed_in", lambda provider: True)
        monkeypatch.setattr("trinity_local.health_checks._check_provider", lambda *a: SimpleNamespace(ok=True, fix="", detail=""))
        sc.ensure_new_user_config(listed=[])
        raw = json.loads((tmp_path / "config.json").read_text())
        raw["providers"]["antigravity"]["model"] = "gemini-3.8-flash-high"
        (tmp_path / "config.json").write_text(json.dumps(raw))
        ask = lambda: sc.check_member("antigravity", "agy", "agy", adapter=_adapter(), config=load_config(), listed=self.LISTED)  # noqa: E731
        c = ask()
        assert not c.can_answer and any("no longer serves gemini-3.8-flash-high" in n for n in c.notes)
        (fix,) = [f for f in c.fixes if "--set" in f]
        env = dict(__import__("os").environ, TRINITY_HOME=str(tmp_path), PYTHONPATH=str(Path(sc.__file__).parents[1]))
        r = subprocess.run([sys.executable, "-m", "trinity_local.main", *fix.split()[1:]], env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert ask().can_answer and ask().member_model == "gemini-4-neon-xhigh"

    def test_install_sets_the_newest_and_says_so(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        sc.ensure_new_user_config(listed=["gemini-3.8-flash-high"])
        config = tmp_path / "config.json"
        held = config.read_text()
        for still_there in (["gemini-3.8-flash-high", "gemini-4-neon-high"], []):
            assert sc.replace_gone_gemini(listed=still_there) is None and config.read_text() == held
        said = sc.replace_gone_gemini(listed=self.LISTED)
        now = json.loads(config.read_text())
        assert now["providers"]["antigravity"]["model"] == "gemini-4-neon-xhigh" and "gemini-3.8-flash-high" in said and "gemini-4-neon-xhigh" in said
        now["providers"]["antigravity"]["model"] = "gemini-3.8-flash-high"
        assert now == json.loads(held) and (tmp_path / "config.json.bak").read_text() == held
        assert sc.replace_gone_gemini(listed=self.LISTED) is None
        config.write_text("{")
        assert sc.replace_gone_gemini(listed=self.LISTED) is None and config.read_text() == "{"

    def test_a_model_chosen_while_agy_was_asked_is_kept(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        sc.ensure_new_user_config(listed=["gemini-3.8-flash-high"])
        config = tmp_path / "config.json"

        def asked(timeout=0):
            config.write_text(config.read_text().replace("gemini-3.8-flash-high", "gemini-4-neon-high"))
            return self.LISTED
        monkeypatch.setattr(sc, "agy_listed_models", asked)
        assert sc.replace_gone_gemini() is None
        assert json.loads(config.read_text())["providers"]["antigravity"]["model"] == "gemini-4-neon-high"

    def test_a_config_named_on_the_command_line_is_not_rewritten(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        sc.ensure_new_user_config(listed=["gemini-3.8-flash-high"])
        monkeypatch.setattr("trinity_local.config.chosen_config", lambda: tmp_path / "config.json")
        assert sc.replace_gone_gemini(listed=self.LISTED) is None

    def test_the_failed_run_says_what_to_do(self, tmp_path, monkeypatch):
        """agy lists its thirty models after the reason, so a card kept the end of the list."""
        from trinity_local.config import load_config
        from trinity_local.providers import BaseProvider, ProviderResult, make_provider
        agy = 'invalid model selection (--model "gemini-3.8-flash-high" --effort ""): model gemini-3.8-flash-high is not recognized as a known model or custom model in settings\n' + "  Gemini Neon (High)\n" * 30
        monkeypatch.setattr(BaseProvider, "_run_command", lambda self, *a, **k: ProviderResult(provider="antigravity", stdout="", stderr=agy, returncode=1))
        got = make_provider(load_config(required=False).providers["antigravity"]).run("x", tmp_path)
        assert got.returncode == 1 and got.stderr == "agy does not serve gemini-3.8-flash-high. Run `trinity-local install --check`: it names one to set"


class TestUpdateOnUvInstall:
    """`update` on a one-line (uv tool) install re-runs the installer instead of
    failing with 'not a git checkout'."""

    def test_check_names_the_installer(self, tmp_path, monkeypatch, capsys):
        from trinity_local.commands import update as upd
        from trinity_local.facts import INSTALL_COMMAND
        (tmp_path / "uv-receipt.toml").write_text("[tool]\n")
        monkeypatch.setattr(sys, "prefix", str(tmp_path))
        assert upd.handle_update(SimpleNamespace(deps=False, check=True, json=False, skill_dir=None)) == 0
        assert INSTALL_COMMAND in capsys.readouterr().out

    def test_update_reruns_the_installer(self, tmp_path, monkeypatch):
        import subprocess

        from trinity_local.commands import update as upd
        from trinity_local.facts import INSTALL_COMMAND
        (tmp_path / "uv-receipt.toml").write_text("[tool]\n")
        monkeypatch.setattr(sys, "prefix", str(tmp_path))
        ran = []
        monkeypatch.setattr(subprocess, "run", lambda a, **k: ran.append(a) or SimpleNamespace(returncode=0))
        assert upd.handle_update(SimpleNamespace(deps=False, check=False, json=False, skill_dir=None)) == 0
        assert ran == [["sh", "-c", upd._download_then_run(INSTALL_COMMAND)]]

    @pytest.mark.parametrize("fetch,code", [("exit 22", 1), ("printf 'echo done; exit 0'", 0), ("printf 'exit 7'", 7), (":", 1)])
    def test_a_download_that_failed_is_a_failed_update(self, fetch, code):
        """`curl | sh` ends with the status of an sh that read nothing, which is 0."""
        import subprocess

        from trinity_local.commands import update as upd
        from trinity_local.facts import INSTALL_COMMAND
        curl, _, shell = INSTALL_COMMAND.partition(" | ")
        run = upd._download_then_run(INSTALL_COMMAND)
        assert curl.startswith("curl -LsSf https://") and shell == "sh" and curl in run
        got = subprocess.run(["sh", "-c", run.replace(curl, fetch)], capture_output=True)
        assert bool(got.returncode) is bool(code) and (code < 7 or got.returncode == code)


def test_the_unreadable_config_fix_survives_a_home_a_shell_would_act_on(tmp_path, monkeypatch):
    """The fix is pasted into a shell: a home path with a space, $(...) or backticks must
    reach json.tool as one path (so the parse error is found) and run nothing else."""
    import shlex
    import subprocess

    home = tmp_path / "h $(touch PWNED) `touch PWNED2` x"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    (home / ".claude.json").write_text("{not json")
    cmd = sc.unreadable_config_fix("claude").split("   #")[0].replace("python3", shlex.quote(sys.executable), 1)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    r = subprocess.run(["sh", "-c", cmd], cwd=cwd, capture_output=True, text=True)
    assert r.returncode != 0 and "line 1" in (r.stderr + r.stdout), r.stderr
    assert sorted(p.name for p in cwd.iterdir()) == [], "the advice ran a command"


def test_codex_features_listing_finds_codex_on_the_runtime_path(tmp_path, monkeypatch):
    """`installed` comes from the version probe, which runs on the enriched runtime PATH
    (adapters._run_version). The features listing used a bare shutil.which, so under a
    stripped PATH (a GUI-launched MCP host) codex counted as installed while its
    feature-gap note was silently skipped."""
    import trinity_local.runtime_env as runtime_env

    fake = tmp_path / "codex"
    fake.write_text("#!/bin/sh\necho 'apps  stable  true'\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))  # a bare shutil.which finds nothing
    monkeypatch.setattr(runtime_env, "which_on_runtime_path",
                        lambda binary, **kw: str(fake) if binary == "codex" else None)
    assert sc.codex_features_listing() == "apps  stable  true\n"


def test_a_lab_is_only_offered_when_enabling_it_gets_an_answer(tmp_path, monkeypatch):
    """An API key in the environment was enough to advise enabling a CLI that is not installed, and `config --set` refuses a
    lab that config.json does not name."""
    from trinity_local import health_checks, runtime_env
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    cfg = json.loads((Path(sc.__file__).parent / "data" / "config.example.json").read_text())
    cfg["providers"]["codex"]["enabled"] = False
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    monkeypatch.setattr(runtime_env, "which_on_runtime_path", lambda name: None)
    assert "providers.codex" not in health_checks._another_lab_fix()
    monkeypatch.setattr(runtime_env, "which_on_runtime_path", lambda name: "/bin/" + name)
    monkeypatch.setattr("trinity_local.adapters.version_of", lambda *args: ("1.0", True, None))
    assert "providers.codex.enabled=true" in health_checks._another_lab_fix()
    del cfg["providers"]["codex"]
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    assert "providers.codex" not in health_checks._another_lab_fix()
    from trinity_local.config import load_config
    m = sc.check_member("codex", "codex", "Codex", adapter=_adapter(), config=load_config(), listed=[])
    assert not m.ready and any("names no codex member" in n for n in m.notes)
