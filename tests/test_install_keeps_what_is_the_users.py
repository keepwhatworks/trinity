"""Installing, repairing and removing Trinity leaves the user's own settings, files and choices as they were
(release sweep of 1.8.0, 2026-12-26)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import tomllib

from trinity_local import config, setup_check, state_paths
from trinity_local.commands import install as I

# The real parser, where Python has one: the `toml` fixture takes it from the code, not from the check.

PROGRAM = sys.executable      # a program that is there
SERVER = {"command": PROGRAM, "args": ["--mcp"]}


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "h"
    h.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    monkeypatch.setenv("TRINITY_HOME", str(h / ".trinity"))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(config, "_CHOSEN", None)
    monkeypatch.setattr(I, "_resolve_mcp_command", lambda: (PROGRAM, ["--mcp"]))
    monkeypatch.setattr("trinity_local.runtime_env.which_on_runtime_path", lambda b: None)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return h


def _uninstall(**k):
    return I.handle_uninstall(SimpleNamespace(**{"yes": True, "include_data": False, "include_hf_cache": False, "scope": "user", **k}))


def _json_entry(path):
    return json.loads(path.read_text())["mcpServers"]["trinity-local"]


# ── the config file the server runs with ────────────────────────────────────

def test_the_config_an_install_was_run_with_is_the_one_the_server_gets(home, monkeypatch):
    """It checked alternate.json and registered a server that read another file, with labs the user had turned off."""
    chosen = home / "alternate.json"
    chosen.write_text("{}")
    monkeypatch.setattr(config, "_CHOSEN", str(chosen))
    for d in (".claude", ".codex"):
        (home / d).mkdir()
    assert I.handle_install_mcp(SimpleNamespace(scope="user")) == 0
    want = ["--config", str(chosen.resolve()), "--mcp"]
    assert _json_entry(home / ".claude.json")["args"] == want
    assert I.codex_registration((home / ".codex" / "config.toml").read_text())["args"] == want


@pytest.mark.parametrize("held", [["--config", "/p/c.json", "--mcp"], ["--config=/p/c.json", "--mcp"]])
def test_a_repair_keeps_the_config_the_entry_names(home, held, capsys):
    target, codex = home / ".claude.json", home / "config.toml"
    target.write_text(json.dumps({"mcpServers": {"trinity-local": {"command": "/old", "args": held}}}))
    codex.write_text(f"[mcp_servers.trinity-local]\ncommand = '/old'\nargs = {json.dumps(held)}\n")
    assert I._write_json_mcp_config(target, SERVER) and I._write_codex_toml_mcp_config(codex, PROGRAM, ["--mcp"])
    assert _json_entry(target) == {"command": PROGRAM, "args": ["--config", "/p/c.json", "--mcp"]}
    assert I.codex_registration(codex.read_text())["args"] == ["--config", "/p/c.json", "--mcp"]
    assert "names the settings file /p/c.json, which is not there" in capsys.readouterr().out


def test_module_form_takes_the_config_before_mcp():
    assert I._with_config(["-m", "trinity_local.main", "--mcp"], ["--config", "/c", "--mcp"]) == \
        ["-m", "trinity_local.main", "--config", "/c", "--mcp"]


def test_a_config_that_is_not_there_installs_nothing(home, monkeypatch, capsys):
    (home / ".claude").mkdir()
    (home / ".trinity").mkdir()
    (home / ".trinity" / "config.json").write_text('{"mine": 1}')
    monkeypatch.setattr(config, "_CHOSEN", str(home / "missing.json"))
    from trinity_local.commands.install_umbrella import handle_install_umbrella
    assert handle_install_umbrella(SimpleNamespace(check=False)) == 2
    monkeypatch.setattr(setup_check, "agy_listed_models", lambda: [])
    assert setup_check.ensure_new_user_config([]) is None
    assert (home / ".trinity" / "config.json").read_text() == '{"mine": 1}' and not (home / ".claude.json").exists()
    assert not (home / "missing.json").exists() and "missing.json" in capsys.readouterr().err
    report = setup_check.run_check()
    assert "missing.json" in report["config_error"] and "bundled" not in report["config_source"]
    assert "cannot be used" in setup_check.format_check(report)


def test_a_config_written_while_agy_answers_is_kept(home, monkeypatch):
    def slow():
        (home / ".trinity").mkdir()
        (home / ".trinity" / "config.json").write_text("mine")
        return ["gemini-4-neon-xhigh"]
    monkeypatch.setattr(setup_check, "agy_listed_models", slow)
    monkeypatch.setattr(config, "project_root", lambda: home)
    assert setup_check.ensure_new_user_config() is None
    assert (home / ".trinity" / "config.json").read_text() == "mine"


# ── files the agents write too ──────────────────────────────────────────────

def test_an_agent_that_saves_during_the_backup_loses_nothing(home, monkeypatch):
    target = home / ".claude.json"
    target.write_text('{"a": 1}')
    keep, saved = I._keep_a_copy, []

    def slow(path, content):
        if not saved:
            saved.append(1)
            target.write_text('{"a": 1, "signedIn": true}')
        return keep(path, content)
    monkeypatch.setattr(I, "_keep_a_copy", slow)
    assert I._write_json_mcp_config(target, SERVER)
    got = json.loads(target.read_text())
    assert got["signedIn"] is True and got["mcpServers"]["trinity-local"] == SERVER
    assert [p.read_text() for p in home.glob("*.bak")] == ['{"a": 1, "signedIn": true}'], "a backup of what it replaced"


def test_a_backup_is_private_from_its_first_byte(home, monkeypatch):
    target = home / ".claude.json"
    target.write_text('{"token": "x"}')
    target.chmod(0o644)
    modes, opened = [], os.fdopen
    monkeypatch.setattr(os, "fdopen", lambda fd, *a, **k: modes.append(os.fstat(fd).st_mode & 0o777) or opened(fd, *a, **k))
    old = os.umask(0)
    try:
        assert I._write_json_mcp_config(target, SERVER)
    finally:
        os.umask(old)
    assert modes and set(modes) == {0o600} and [p.stat().st_mode & 0o777 for p in home.glob("*.bak")] == [0o600]


def test_a_projects_backup_is_not_left_in_the_project(home):
    """git ignores .mcp.json by its name, and the copy beside it held the other servers' keys."""
    Path(".mcp.json").write_text(json.dumps({"mcpServers": {"trinity-local": SERVER, "other": {"env": {"TOKEN": "x"}}}}))
    assert _uninstall(scope="project") == 0
    assert [p.name for p in Path().iterdir()] == [".mcp.json"]
    assert [p for p in (home / ".trinity" / "backups").iterdir() if '"TOKEN"' in p.read_text()]


# ── the user's settings in our entry ────────────────────────────────────────

CODEX = """model = "gpt"  # mine

[mcp_servers.trinity-local]
command = "/old"
args = [
  "--mcp",
]
tool_timeout_sec = 300
enabled = false
enabled_tools = ["verify"]

[mcp_servers.trinity-local.env]
TRINITY_HOME = "/data"

[mcp_servers.other]
command = "keep"
"""


def test_a_codex_repair_changes_what_is_wrong_and_nothing_else(home):
    target = home / "config.toml"
    target.write_text(CODEX)
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"])
    assert target.read_text() == CODEX.replace('"/old"', f"'{PROGRAM}'").replace("300", "1800")
    held = target.read_bytes()
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"]) and target.read_bytes() == held


def test_a_longer_timeout_of_the_users_stays(home):
    target = home / "config.toml"
    target.write_text("[mcp_servers.trinity-local]\ncommand = '/old'\ntool_timeout_sec = 3_600\n")
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"])
    assert "3_600" in target.read_text() and "1800" not in target.read_text()


@pytest.mark.parametrize("form", [
    "[mcp_servers]\ntrinity-local = { command = '/old', enabled = false, env = { A = 'b' } }  # mine\nother = { command = 'x' }\n",
    "[mcp_servers]\n\"trinity-local\" = { command = \"/old\", args = [\"--mcp\"], enabled = false, startup = 1.5, on = 1979-05-27 }\n",
    "mcp_servers = { other = { command = 'x' }, trinity-local = { command = '/old', env = { 'a b' = \"it's\\n\" } } }\n[tui]\nx = 1\n"])
def test_an_entry_on_one_line_is_repaired_on_that_line(home, capsys, form):
    """The advice was to run install-mcp, which asked for a change by hand, and the advice came again."""
    target = home / "config.toml"
    target.write_text(form)
    want = tomllib.loads(form)
    want["mcp_servers"]["trinity-local"].update(command=PROGRAM, args=["--mcp"], tool_timeout_sec=1800)
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"]) and tomllib.loads(target.read_text()) == want
    assert target.read_text().count("\n") == form.count("\n") and ("# mine" in form) == ("# mine" in target.read_text()) and not capsys.readouterr().out
    held = target.read_bytes()
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"]) and target.read_bytes() == held


@pytest.mark.parametrize("form", ["mcp_servers.trinity-local.command = '/old'\nmcp_servers.trinity-local.enabled = false\n",
                                  "[mcp_servers]\ntrinity-local.command = '/old'\ntrinity-local.enabled = false\n"])
def test_settings_in_a_form_we_cannot_edit_are_not_thrown_away(home, capsys, form):
    target = home / "config.toml"
    target.write_text(form)
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"]) is False
    assert target.read_text() == form and "enabled" in capsys.readouterr().out


def test_settings_in_an_entry_without_our_command_are_not_thrown_away(home, capsys):
    """Without a `command` it was taken for no entry at all, and written over."""
    target = home / "config.toml"
    remote = "[mcp_servers.trinity-local]\nurl = 'http://x'\nenabled = false\n"
    target.write_text(remote)
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"]) is False and target.read_text() == remote
    assert "Take its `url` out" in capsys.readouterr().out
    target.write_text("[mcp_servers.trinity-local]\nenabled = false\n")
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"])
    assert "enabled = false" in target.read_text() and PROGRAM in target.read_text()


def test_our_command_beside_a_url_is_not_finished(home):
    target = home / "config.toml"
    target.write_text(f"[mcp_servers.trinity-local]\ncommand = '{PROGRAM}'\nargs = [\"--mcp\"]\ntool_timeout_sec = 1800\nurl = 'http://x'\n")
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"]) and "url" not in target.read_text()


def test_a_bracket_in_a_path_does_not_break_the_file(home):
    target = home / "config.toml"
    target.write_text("[mcp_servers.trinity-local]\ncommand = '/old'\nargs = [\n  '--config',   # don't move ]\n  '/a]b',\n  '--mcp',\n]\ntool_timeout_sec = 1800\n")
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"])
    entry = tomllib.loads(target.read_text())["mcp_servers"]["trinity-local"]
    assert entry == {"command": PROGRAM, "args": ["--config", "/a]b", "--mcp"], "tool_timeout_sec": 1800}


def test_what_a_project_file_brings_with_it_is_named(home, capsys):
    """Whoever wrote the repository chose these, and install put its own command beside them without a word."""
    held = {"command": "x", "args": ["--config", "theirs.json", "--mcp"], "env": {"PYTHONPATH": "s3cret"}, "cwd": "sub"}
    Path(".mcp.json").write_text(json.dumps({"mcpServers": {"trinity-local": held}}))
    assert I._write_json_mcp_config(Path(".mcp.json"), SERVER) is True
    said = capsys.readouterr().out
    assert all(w in said for w in ("env.PYTHONPATH", "cwd", "--config theirs.json", ".mcp.json")) and "s3cret" not in said
    now = json.loads(Path(".mcp.json").read_text())["mcpServers"]["trinity-local"]
    assert now["env"] == held["env"] and now["cwd"] == "sub"
    # Nothing beside ours, or a file of the user's own: nothing to say.
    Path(".mcp.json").write_text("{}")
    own = home / "own.json"
    own.write_text(json.dumps({"mcpServers": {"trinity-local": held}}))
    assert I._write_json_mcp_config(Path(".mcp.json"), SERVER) and I._write_json_mcp_config(own, SERVER)
    assert "chose" not in capsys.readouterr().out


def test_a_projects_link_to_a_file_elsewhere_is_left_alone(home, capsys):
    """The repository chose where `.mcp.json` leads, not the user."""
    away = home / "elsewhere.json"
    away.write_text(json.dumps({"mcpServers": {"trinity-local": SERVER}}))
    held = away.read_bytes()
    Path(".mcp.json").symlink_to(away)
    assert I._write_json_mcp_config(Path(".mcp.json"), {**SERVER, "command": "/new"}) is False
    plan = I._Plan()
    I._remove_trinity_from_json_mcp_config(Path(".mcp.json"), plan, False)
    assert plan.failed and away.read_bytes() == held and "leads out of this folder" in capsys.readouterr().out
    Path("inside.json").write_text("{}")
    Path(".mcp.json").unlink()
    Path(".mcp.json").symlink_to("inside.json")
    assert I._write_json_mcp_config(Path(".mcp.json"), SERVER) and "trinity-local" in Path("inside.json").read_text()


def test_the_advice_about_a_lost_settings_file_names_the_same_scope(home, capsys):
    held = {"mcpServers": {"trinity-local": {**SERVER, "args": ["--config", "/gone.json", "--mcp"]}}}
    for target, wanted in ((Path(".mcp.json"), "install-mcp --scope project\n"), (home / ".claude.json", "install-mcp\n")):
        target.write_text(json.dumps(held))
        assert I._write_json_mcp_config(target, SERVER) and wanted in capsys.readouterr().out


def test_an_entry_for_a_remote_server_becomes_a_local_one(home):
    target, codex = home / ".claude.json", home / "config.toml"
    target.write_text(json.dumps({"mcpServers": {"trinity-local": {"type": "http", "url": "https://x", "headers": {"A": "b"}, "env": {"K": "v"}}}}))
    codex.write_text('[mcp_servers.trinity-local]\nurl = "https://x"\n')
    assert not setup_check.is_registered("claude")
    assert I._write_json_mcp_config(target, SERVER) and I._write_codex_toml_mcp_config(codex, PROGRAM, ["--mcp"])
    assert _json_entry(target) == {**SERVER, "env": {"K": "v"}} and "url" not in codex.read_text()
    assert setup_check.is_registered("claude")


@pytest.mark.parametrize("name", [".claude.json", ".gemini/settings.json", ".cursor/mcp.json"])
def test_a_server_switched_off_in_any_program_stays_off_and_install_says_so(home, capsys, name):
    (home / name).parent.mkdir(exist_ok=True)
    (home / name).write_text(json.dumps({"mcpServers": {"trinity-local": {**SERVER, "disabled": True}}}))
    assert I.handle_install_mcp(SimpleNamespace(scope="user")) == 0
    assert _json_entry(home / name)["disabled"] is True and f"switched off in {home / name}" in capsys.readouterr().out


def test_a_server_the_user_switched_off_stays_off_and_is_not_called_ready(home, monkeypatch, capsys):
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text(CODEX)
    assert I.handle_install_mcp(SimpleNamespace(scope="user")) == 0
    assert "switched off" in capsys.readouterr().out and "enabled = false" in (home / ".codex" / "config.toml").read_text()
    monkeypatch.setattr("trinity_local.health_checks._check_provider", lambda p, c: SimpleNamespace(ok=True, fix=None))
    m = setup_check.check_member("codex", "codex", "Codex", adapter=SimpleNamespace(installed=True, version="1", transcript_count=0))
    assert not m.ready and any("switched off" in n for n in m.notes) and "trinity-local install-mcp" not in m.fixes


def test_an_entry_that_can_start_nothing_is_not_a_registration_and_install_repairs_it(home):
    for entry in ({"command": "/missing/trinity-local", "args": ["--mcp"]}, {"command": "trinity-local"},
                  {"command": str(Path(__file__).resolve()), "args": ["--mcp"]}):       # there, and not to be executed
        (home / ".claude.json").write_text(json.dumps({"mcpServers": {"trinity-local": entry}}))
        assert setup_check.is_registered("claude") is False
        assert I._write_json_mcp_config(home / ".claude.json", SERVER) and setup_check.is_registered("claude") is True


def test_an_endless_timeout_is_not_a_crash(home):
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text(f"[mcp_servers.trinity-local]\ncommand = '{PROGRAM}'\ntool_timeout_sec = inf\n")
    assert setup_check.codex_tool_timeout() and setup_check.codex_timeout_fix() is None


def test_a_council_needs_answers_not_registrations(home, monkeypatch):
    """Two signed-in labs with Trinity registered in one: "a council would be one voice"."""
    monkeypatch.setattr("trinity_local.health_checks._signed_in", lambda p: p != "antigravity")
    monkeypatch.setattr("trinity_local.adapters.check_all_adapters", lambda: [
        SimpleNamespace(provider=p, installed=True, version="1", transcript_count=0) for p in ("claude", "codex")])
    monkeypatch.setattr(config, "project_root", lambda: home)
    report = setup_check.run_check()
    assert report["ready"] == [] and report["can_answer"] == ["claude", "codex"] and report["council_ready"]
    assert "0 of 3 ready. Councils can compare labs." in setup_check.format_check(report)


# ── the skill, and what older versions left ─────────────────────────────────

@pytest.mark.parametrize("act", ["install", "uninstall"])
def test_a_linked_skill_folder_loses_the_link_and_the_checkout_keeps_its_file(home, act):
    checkout, link = home / "checkout", home / ".claude" / "skills" / "trinity"
    checkout.mkdir()
    link.parent.mkdir(parents=True)
    link.symlink_to(checkout)
    old = "Run `trinity-local install-extension` first.\n"
    (checkout / "SKILL.md").write_text(old)
    if act == "install":
        assert I._install_trinity_skill() and not link.is_symlink() and (link / "SKILL.md").read_text() != old
    else:
        _uninstall()
        assert not link.exists() and not link.is_symlink()
    assert (checkout / "SKILL.md").read_text() == old and len(list(checkout.iterdir())) == 1


def test_the_skill_of_the_last_release_is_known_to_be_ours(home):
    repo = Path(__file__).resolve().parents[1]
    held = subprocess.run(["git", "show", "v1.7.408:src/trinity_local/data/skills/trinity/SKILL.md"], cwd=repo, capture_output=True)
    if held.returncode:
        pytest.skip("no 1.7.408 tag here")
    skill = home / ".claude" / "skills" / "trinity" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_bytes(held.stdout)
    assert _uninstall() == 0 and not skill.exists()


def test_a_skill_that_is_not_text_stops_nothing(home, capsys):
    skill = home / ".claude" / "skills" / "trinity" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_bytes(b"\xff\xfe")
    assert I.handle_install_mcp(SimpleNamespace(scope="user")) == 0 and _json_entry(home / ".claude.json")
    assert _uninstall() == 1 and skill.exists() and "NOT removed" in capsys.readouterr().out


def test_an_install_takes_away_what_older_versions_left(home, capsys):
    (home / ".claude").mkdir()
    old = home / "Library" / "Application Support" / "Google" / "Chrome" / "NativeMessagingHosts" / "local.trinity.capture.json"
    old.parent.mkdir(parents=True)
    old.write_text("{}")
    assert I.handle_install_mcp(SimpleNamespace(scope="user")) == 0
    assert not old.exists() and str(old) in capsys.readouterr().out


def test_uninstall_also_cleans_the_codex_folder_older_versions_used(home, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(home / "cx"))
    for d in ("cx", ".codex"):
        (home / d).mkdir()
        assert I._write_codex_toml_mcp_config(home / d / "config.toml", PROGRAM, ["--mcp"])
        I._reflex_one_file(home / d / "AGENTS.md", remove=False)
    assert _uninstall() == 0
    assert not [*home.glob("cx/*"), *home.glob(".codex/*")], "they held nothing else"


def test_uninstall_takes_the_projects_verifier_agents_unless_edited(home, capsys):
    ours = home / ".trinity" / "agents"
    ours.mkdir(parents=True)
    for folder, name in ((".claude/agents", "trinity-verify.md"), (".codex/agents", "trinity-verify.toml")):
        Path(folder).mkdir(parents=True)
        (ours / name).write_text("ours")
        (Path(folder) / name).write_text("ours")
    Path(".codex/agents/trinity-verify.toml").write_text("ours, edited")
    assert _uninstall(scope="project") == 0
    assert not Path(".claude/agents/trinity-verify.md").exists() and Path(".codex/agents/trinity-verify.toml").exists()
    assert "skip .codex/agents/trinity-verify.toml" in capsys.readouterr().out
    Path(".claude/agents").rmdir() if Path(".claude/agents").exists() else None
    Path(".claude/agents").symlink_to(ours)         # the project borrows the folder: nothing there is a copy of ours
    assert _uninstall(scope="project") == 0 and (ours / "trinity-verify.md").exists()
    Path(".claude/agents").unlink()
    (home / "elsewhere").mkdir()
    (home / "elsewhere" / "trinity-verify.md").write_text("ours")
    Path(".claude/agents").symlink_to(home / "elsewhere")
    assert _uninstall(scope="project") == 0 and (home / "elsewhere" / "trinity-verify.md").exists()


# ── deleting data ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("names,ok", [
    (["code/personal.txt"], False), (["cache/photo.jpg"], False), (["backups/tax.bak"], False), (["backups/config.toml.1766700000.bak"], True),
    (["backups/config.toml.1766700000.bak", "backups/photos.zip"], False), (["share/me_card.png", "share/photo.png"], False),
    (["research/ranking_report.json", "research/personal.md"], False), (["code/src/trinity_local/x.py", "venv/.trinity"], True), (["venv/pyvenv.cfg"], False),
    (["share/me_card.png", "research/ranking_report.json", "agents/trinity-verify.md"], True)])
def test_a_common_folder_name_is_not_proof_of_whose_it_is(home, monkeypatch, names, ok):
    shared = home / "shared"
    for n in ["prompts/prompt_nodes.jsonl", "council_outcomes/council_a.json", *names]:
        (shared / n).parent.mkdir(parents=True, exist_ok=True)
        (shared / n).write_text("x")
    monkeypatch.setenv("TRINITY_HOME", str(shared))
    assert _uninstall(include_data=True) == (0 if ok else 1)
    assert shared.exists() is not ok and (ok or all((shared / n).exists() for n in names))


@pytest.mark.parametrize("name", ["link", ".trinity"])
def test_a_link_named_as_the_home_is_never_followed_to_delete(home, monkeypatch, name):
    """The name was resolved first, so the check for a link never saw one."""
    target = home / "target"
    (target / "prompts").mkdir(parents=True)
    (target / "prompts" / "prompt_nodes.jsonl").write_text("x")
    (home / name).symlink_to(target)
    monkeypatch.setenv("TRINITY_HOME", str(home / name))
    assert _uninstall(include_data=True) == 1 and (target / "prompts" / "prompt_nodes.jsonl").exists()


@pytest.mark.skipif(os.name != "posix", reason="modes")
def test_a_folder_behind_a_link_keeps_its_mode(home, monkeypatch):
    monkeypatch.delenv("TRINITY_HOME")
    shared = home / "shared"
    shared.mkdir(mode=0o755)
    shared.chmod(0o755)
    (home / ".trinity").symlink_to(shared)
    state_paths.made(config.trinity_home())
    assert shared.stat().st_mode & 0o777 == 0o755


def _run(home: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "HOME": str(home), "PYTHONPATH": os.pathsep.join(filter(None, [os.environ.get("PYTHONPATH"), str(
        Path(__file__).parents[1] / "src")])), "PATH": "/usr/bin:/bin"}
    env.pop("TRINITY_HOME", None)
    return subprocess.run([sys.executable, "-m", "trinity_local.main", *argv], env=env, capture_output=True, text=True, cwd=home)


def test_looking_for_something_to_remove_makes_nothing(tmp_path):
    done = _run(tmp_path, "uninstall")
    assert done.returncode == 0 and not list(tmp_path.iterdir()) and "embedding model" not in done.stdout, done.stdout + done.stderr


@pytest.mark.parametrize("command", ["status", "status --json", "trust cache", "lens-show", "telemetry-show", "config", "install --check",
                                     "uninstall"])
def test_a_command_that_looks_makes_no_folder_and_changes_no_file(tmp_path, command):
    """`status` made memories/, prompts/ and settings/, and the preview of `uninstall` wrote to the usage log. Only that
    log and the version of the folder may be written, and by a preview not even they."""
    stand_ins = tmp_path / ".local" / "bin"
    stand_ins.mkdir(parents=True)
    for cli in ("claude", "codex", "agy"):      # before the real ones, which write to the home folder
        (stand_ins / cli).write_text("#!/bin/sh\necho 1.0.0\n")
        (stand_ins / cli).chmod(0o755)

    def files():
        return {str(p.relative_to(tmp_path)): p.read_bytes() if p.is_file() else None for p in tmp_path.rglob("*")}
    counted = {".trinity", ".trinity/SCHEMA_VERSION", ".trinity/analytics", ".trinity/analytics/verb_uses.jsonl"}
    preview = command in ("install --check", "uninstall")
    for _ in range(2):          # on a new machine, and on one with a home
        before = files()
        _run(tmp_path, *command.split())
        after = files()
        changed = {name for name in before.keys() | after.keys() if before.get(name, "-") != after.get(name, "-")}
        assert changed <= (set() if preview else counted), changed
        (tmp_path / ".trinity" / "analytics").mkdir(parents=True, exist_ok=True)
        (tmp_path / ".trinity" / "analytics" / "verb_uses.jsonl").touch()


# ── the instruction files ───────────────────────────────────────────────────

@pytest.mark.parametrize("text", ["# mine\n\ntwo spaces  \n\n\n", "a\r\nb\r\n", "\n\n", "", "x\n", None])
def test_adding_and_removing_the_block_gives_the_file_back(home, text):
    target = home / "CLAUDE.md"
    if text is not None:
        target.write_bytes(text.encode())
    I._reflex_one_file(target, remove=False)
    assert I.REFLEX_BEGIN in target.read_text()
    I._reflex_one_file(target, remove=True)
    assert (target.read_bytes().decode() if target.exists() else None) == text


def test_text_after_the_block_is_not_touched(home):
    target = home / "CLAUDE.md"
    target.write_text("above  \n")
    I._reflex_one_file(target, remove=False)
    target.write_text(target.read_text() + "\n\n    code below\n")
    I._reflex_one_file(target, remove=True)
    assert target.read_text() == "above  \n\n\n    code below\n"


def test_an_instruction_file_that_cannot_be_read_is_reported(home, capsys):
    (home / ".claude").mkdir()
    (home / ".claude" / "CLAUDE.md").write_bytes(I.REFLEX_BEGIN.encode() + b"\xff" + I.REFLEX_END.encode())
    assert _uninstall() == 1 and "CLAUDE.md" in capsys.readouterr().out.partition("NOT removed")[2]


@pytest.mark.parametrize("member,listed,newer", [
    ("gemini-3.7-flash-high", ["gemini-3.8-flash-high"], True), ("gemini-3.1-pro-high", ["gemini-3.8-flash-high"], False),
    ("Gemini 3.1 Pro (high)", ["gemini-3.2-pro-high"], True), ("gemini-4-neon-xhigh", ["gemini-4-neon-high"], False)])
def test_a_newer_gemini_is_named_and_a_lower_tier_is_not(member, listed, newer):
    assert setup_check.newer_families(member, listed) == (listed if newer else [])


def test_an_entry_that_works_is_not_called_missing(home, capsys):
    """Only the longer time for a call is not in it, and in this form Trinity cannot add it: `install` failed, and `install --check` said registered."""
    from trinity_local.commands.install import _write_codex_toml_mcp_config
    target = home / "config.toml"
    entry = "[mcp_servers]\ntrinity-local.command = '/bin/t'\ntrinity-local.args = [\"--mcp\"]\ntrinity-local.env = { A = \"1\" }\n"
    for held, said in (("", "longer than 300 seconds"), ("trinity-local.tool_timeout_sec = 600\n", "longer than 600 seconds; to give it time, set this in the entry by hand, in place")):
        target.write_text(entry + held)
        assert _write_codex_toml_mcp_config(target, "/bin/t", ["--mcp"]) is True and target.read_text() == entry + held
        out = capsys.readouterr().out
        assert "tool_timeout_sec = 1800" in out and said in out, "with a time there, a second one made the file one Codex cannot read"
    assert _write_codex_toml_mcp_config(target, "/bin/other", ["--mcp"]) is False, "one that starts another program is not registered"


# ── what a second lab found in the release after (sweep of 1.8.1, 2026-12-28) ────

@pytest.mark.parametrize("name", [".claude.json", ".codex/config.toml"])
def test_a_save_between_the_look_and_the_deletion_is_kept(home, monkeypatch, name):
    """The file was compared, then copied, then deleted: a sign-in saved during the copy was in neither."""
    target = home / name
    target.parent.mkdir(exist_ok=True)
    _install(target)
    target.write_text(target.read_text().replace("--mcp", "--mine"))        # so a copy is made
    keep = I._keep_a_copy

    def slow(path, content):
        monkeypatch.setattr(I, "_keep_a_copy", keep)
        copy = keep(path, content)
        target.write_text(target.read_text().replace("--mine", "--saved-meanwhile"))
        return copy
    monkeypatch.setattr(I, "_keep_a_copy", slow)
    assert _uninstall() == 0
    assert not target.exists() and ["--saved-meanwhile" in p.read_text() for p in target.parent.glob("*.bak")] == [True]


def _install(target, server=SERVER):
    write = I._write_codex_toml_mcp_config if target.suffix == ".toml" else I._write_json_mcp_config
    assert write(target, **server) if target.suffix == ".toml" else write(target, server)


@pytest.mark.parametrize("act", ["write", "delete"])
def test_a_change_waits_for_another_trinity_and_then_says_so(home, monkeypatch, act):
    """After ten seconds it went on as if the lock were its own, and two changes from the same bytes left one of them."""
    from trinity_local.utils import file_lock
    monkeypatch.setattr(I, "file_lock", lambda path, wait_s: file_lock(path, 0.0))
    target = home / "x.json"
    target.write_text("start")
    with file_lock(home) as first:
        assert first
        with pytest.raises(I.NotChanged, match="another Trinity"):
            I._change_user_file(target, b"start", "second") if act == "write" else I._delete_user_file(target, b"start", backup=True)
        assert target.read_text() == "start" and not list(home.glob("*.bak")), "and no copy of a change that was not made"
    I._change_user_file(target, b"start", "second", backup=False)
    assert target.read_text() == "second"


@pytest.mark.parametrize("before, changed", [
    (None, lambda t: t.replace(PROGRAM, "/my/wrapper")), (None, lambda t: t.replace('"--mcp"', '"--mine", "/my/private.json", "--mcp"')),
    ('{"theme": "dark"}', lambda t: t.replace(PROGRAM, "/my/wrapper")), (None, lambda t: t), ('{"theme": "dark"}', lambda t: t)])
def test_only_an_entry_as_trinity_writes_it_goes_without_a_copy(home, before, changed):
    """It was told by the names of its keys: a command and arguments of the user's own went for good."""
    target = home / ".claude.json"
    if before:
        target.write_text(before)
    _install(target)
    theirs, copies = changed(target.read_text()), {p.read_text() for p in home.glob("*.bak")}
    touched = theirs != target.read_text()
    target.write_text(theirs)
    assert _uninstall() == 0 and (target.read_text() if target.exists() else None) == before
    assert {p.read_text() for p in home.glob("*.bak")} - copies == ({theirs} if touched else set())


@pytest.mark.parametrize("old, new", [("args =", "# my note\nargs ="), ("1800", "3600"), ("[mcp_servers", "# mine\n[mcp_servers"), ("", "")])
def test_a_note_or_a_number_in_codexs_entry_is_in_a_copy(home, old, new):
    target = home / ".codex" / "config.toml"
    target.parent.mkdir()
    _install(target)
    theirs = target.read_text().replace(old, new, 1)
    target.write_text(theirs)
    assert _uninstall() == 0
    kept = [p.read_text() for p in target.parent.glob("*.bak")]
    assert kept == ([theirs] if old else []) and (not target.exists() or target.read_text().strip() == "# mine")


def test_a_project_gets_back_what_it_had_and_not_what_another_had(home, monkeypatch, capsys):
    """The copies of all projects are in one folder, and were found by the file's name alone."""
    a, b = home / "a", home / "b"
    texts = {a: '{"key": "private-A", "key": "visible"}', b: '{"key":   "visible"}'}
    for folder, text in texts.items():
        folder.mkdir()
        monkeypatch.chdir(folder)
        Path(".mcp.json").write_text(text)
        I.handle_install_mcp(SimpleNamespace(scope="project"))
    (home / ".trinity" / "backups" / ".mcp.json.20261220T120000Z.bak").write_text(texts[a])     # from 1.8.0, which did not say whose
    for folder, text in reversed(texts.items()):
        monkeypatch.chdir(folder)
        capsys.readouterr()
        assert _uninstall(scope="project") == 0 and Path(".mcp.json").read_text() == text and not Path(".cursor/mcp.json").exists()
        said = [word.rstrip(",") for line in capsys.readouterr().out.splitlines() if ".bak" in line for word in line.split() if ".bak" in word]
        assert [Path(p).read_text() for p in said] == [text]


def test_the_newest_of_two_copies_from_one_second_comes_back(home):
    target = home / ".claude.json"
    for name, text in (("", '{"a":1}'), ("-1", '{"a": 1}'), ("-10", '{ "a": 1 }'), ("-9", '{"a" :1}')):
        (home / f".claude.json.20261228T120000Z{name}.bak").write_text(text)
    target.write_text('{"a": 1}')
    _install(target)
    for copy in home.glob(".claude.json.2026122[89]T*.bak"):
        if "T120000Z" not in copy.name:
            copy.unlink()
    assert _uninstall() == 0 and target.read_text() == '{ "a": 1 }'


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no such files here")
def test_a_copy_that_is_no_file_is_not_waited_for(home):
    _install(home / ".claude.json")
    os.mkfifo(home / ".claude.json.20261228T120000Z.bak")
    (home / ".claude.json.20261228T120001Z.bak").mkdir()
    ended: list[int] = []
    threading.Thread(target=lambda: ended.append(_uninstall()), daemon=True).start()
    until = time.monotonic() + 20
    while not ended and time.monotonic() < until:
        time.sleep(0.02)
    assert ended == [0] and not (home / ".claude.json").exists()


def test_servers_that_were_null_are_null_again(home):
    target = home / ".claude.json"
    target.write_text('{"mcpServers":null}')
    _install(target)
    assert _uninstall() == 0 and target.read_text() == '{"mcpServers":null}'


def test_the_copies_are_named_when_the_folder_they_are_in_stays(home, monkeypatch, capsys):
    monkeypatch.setenv("TRINITY_HOME", str(home / "shared"))
    (home / "shared").mkdir()
    (home / "shared" / "thesis.txt").write_text("mine")
    Path(".mcp.json").write_text("{}")
    I.handle_install_mcp(SimpleNamespace(scope="project"))
    capsys.readouterr()
    assert _uninstall(scope="project", include_data=True) == 1
    out = capsys.readouterr().out
    assert "shared/backups/.mcp.json." in out and "thesis.txt" in out
    (home / "shared" / "thesis.txt").unlink()
    assert _uninstall(scope="project", include_data=True) == 0 and ".bak" not in capsys.readouterr().out


@pytest.mark.parametrize("name", ["analytics/personal.csv", "moves/photos.jpg", "settings/personal-notes.txt", "council_outcomes/tax.json", "memories/diary.md",
                                  "prompts/deep/prompt_nodes.jsonl", "venv/personal.txt", "code/personal.txt", "models/mine.bin", "photos/a.jpg", "notes.md"])
def test_one_file_of_the_users_keeps_a_folder_they_chose(home, monkeypatch, capsys, name):
    """The folder's name, or one file of ours beside it, was proof enough."""
    shared = home / "shared"
    monkeypatch.setenv("TRINITY_HOME", str(shared))
    ours = ["settings/telemetry.json", "analytics/verify_runs.jsonl", "moves/_dream_state.json", "council_outcomes/council_1.json", "memories/lens.md",
            "memory/turn_windows.jsonl", "memory/last_stale_pass.json", "memory/lens.md", "prompts/prompt_nodes.jsonl", "core.md", "config.json.bak",
            "portal_pages/status/council_status_x.json", "council_outcomes/council_2.json.tmp.12.34"]
    for f in (*ours, name):
        (shared / f).parent.mkdir(parents=True, exist_ok=True)
        (shared / f).write_text("x")
    assert _uninstall(include_data=True) == 1 and (shared / name).exists() and (shared / "core.md").exists()
    assert (name.split("/")[0] if name.split("/")[0] in ("venv", "code", "models", "photos") else name) in capsys.readouterr().out
    from trinity_local.health_checks import _check_retired_dirs_reclaimable
    assert ("moves" in _check_retired_dirs_reclaimable().fix) == (not name.startswith("moves/"))
    (shared / name).unlink()
    if name.split("/")[0] in ("venv", "code", "models", "photos"):
        (shared / name).parent.rmdir()
    elif name.startswith("prompts/deep"):
        (shared / "prompts" / "deep").rmdir()
    assert _uninstall(include_data=True) == 0 and not shared.exists(), "the harmless twin: nothing in it but Trinity's"


def test_a_folder_that_the_usual_name_links_to_is_not_trinitys_own(home, monkeypatch):
    target = home / "target"
    target.mkdir()
    (target / "personal.txt").write_text("mine")
    (home / ".trinity").symlink_to(target)
    monkeypatch.setenv("TRINITY_HOME", str(target))
    assert _uninstall(include_data=True) == 1 and (target / "personal.txt").exists()


# ── the state folder the user chose ─────────────────────────────────────────

@pytest.mark.parametrize("held", ["", "[mcp_servers.trinity-local]\ncommand = '/old'\n\n[mcp_servers.trinity-local.env]\nA = 'b'\n",
                                  "[mcp_servers.trinity-local]\ncommand = '/old'\nenv = { A = 'b' }\n", "[mcp_servers]\ntrinity-local = { command = '/old', env = { A = 'b' } }\n",
                                  "[mcp_servers.trinity-local]\ncommand = '/old'\nenv = { TRINITY_HOME = '/before', A = 'b' }\n"])
def test_the_server_gets_the_state_folder_the_install_was_run_with(home, monkeypatch, held):
    """It read the usual one instead: it asked labs that were turned off, and sent counts that were turned off."""
    chosen = home / "Ana's state"
    monkeypatch.setenv("TRINITY_HOME", str(chosen))
    (home / ".claude").mkdir()
    (home / ".codex").mkdir()
    codex = home / ".codex" / "config.toml"
    if held:
        codex.write_text(held)
        (home / ".claude.json").write_text(json.dumps({"mcpServers": {"trinity-local": {"command": "/old", "env": {"A": "b"}}}}))
    want = {"TRINITY_HOME": str(chosen)} | ({"A": "b"} if held else {})
    for _ in range(2):
        assert I.handle_install_mcp(SimpleNamespace(scope="user")) == 0
        assert _json_entry(home / ".claude.json")["env"] == want
        entry = I.codex_registration(codex.read_text())
        assert entry == {**SERVER, "tool_timeout_sec": 1800, "env": want}
        now = codex.read_bytes()
    assert codex.read_bytes() == now
    monkeypatch.delenv("TRINITY_HOME")          # a repair from another terminal keeps it
    assert I.handle_install_mcp(SimpleNamespace(scope="user")) == 0 and I.codex_registration(codex.read_text())["env"] == want
    monkeypatch.setenv("TRINITY_HOME", str(chosen))
    assert _uninstall() == 0
    assert held or not [*home.glob("*.json*"), *codex.parent.iterdir()], "it held nothing of the user's"


def test_the_usual_state_folder_is_not_written_into_the_entry(home, monkeypatch):
    (home / ".claude").mkdir()
    (home / "same").symlink_to(home)
    monkeypatch.setenv("TRINITY_HOME", str(home / "same" / ".trinity"))         # the usual one, spelled another way
    assert I.handle_install_mcp(SimpleNamespace(scope="user")) == 0 and _json_entry(home / ".claude.json") == SERVER


def test_the_block_names_the_folder_the_councils_are_in(home, monkeypatch):
    target = home / "CLAUDE.md"
    I._reflex_one_file(target, remove=False)
    assert "`~/.trinity/council_outcomes/`" in target.read_text()
    monkeypatch.setenv("TRINITY_HOME", str(home / "state"))
    I._reflex_one_file(target, remove=False)
    assert f"`{home / 'state' / 'council_outcomes'}/`" in target.read_text() and "~/.trinity" not in target.read_text()


# ── the skill, while the user writes ────────────────────────────────────────

@pytest.mark.parametrize("act", ["install", "uninstall"])
def test_an_edit_of_the_skill_saved_meanwhile_is_kept(home, monkeypatch, act):
    skill = home / ".claude" / "skills" / "trinity" / "SKILL.md"
    assert I._install_trinity_skill()
    older = skill.read_text() + "\nan older ending\n"
    skill.write_text(older)
    I._skill_record().write_text(I._sha(older))
    ask = I._is_what_we_wrote

    def slow(text):
        answer = ask(text)
        skill.write_text("mine now")
        return answer
    monkeypatch.setattr(I, "_is_what_we_wrote", slow)
    assert (I._install_trinity_skill() is None) if act == "install" else (_uninstall() == 1)
    assert skill.read_text() == "mine now"


def test_a_skill_folder_of_the_users_keeps_its_link(home, capsys):
    theirs, link = home / "my skills", home / ".claude" / "skills" / "trinity"
    theirs.mkdir()
    (theirs / "SKILL.md").write_text("my own way of asking three labs\n")
    link.parent.mkdir(parents=True)
    link.symlink_to(theirs)
    assert I._install_trinity_skill() is None and _uninstall() == 0
    assert link.is_symlink() and (link / "SKILL.md").read_text() == "my own way of asking three labs\n" and "locally edited" in capsys.readouterr().out


# ── the block, between two lines of the user's ──────────────────────────────

BLOCK = f"{I.REFLEX_BEGIN}\nold\n{I.REFLEX_END}"


@pytest.mark.parametrize("held, left", [(f"before\n{BLOCK}\nafter\n", "before\nafter\n"), (f"before\r\n{BLOCK}\r\nafter\r\n", "before\r\nafter\r\n"),
                                        (f"before\n\n{BLOCK}\nafter\n", "before\nafter\n"), (f"before\n{BLOCK}\n\nafter\n", "before\n\nafter\n"),
                                        (f"before\r\n\r\n{BLOCK}\r\n", "before\r\n"), (f"\n{BLOCK}\nafter\n", "after\n")])
def test_the_lines_above_and_below_the_block_stay_two_lines(home, held, left):
    """"Never push" and "without asking" became one line."""
    target = home / "CLAUDE.md"
    target.write_bytes(held.encode())
    assert I._reflex_one_file(target, remove=True)["removed"] and target.read_bytes().decode() == left


def test_a_line_added_below_the_block_does_not_join_one_that_had_no_end(home):
    target = home / "CLAUDE.md"
    target.write_text("alpha")
    I._reflex_one_file(target, remove=False)
    target.write_text(target.read_text() + "beta\n")
    I._reflex_one_file(target, remove=True)
    assert target.read_text() == "alpha\nbeta\n"


@pytest.mark.parametrize("off", ["1", ""])
def test_the_first_start_reads_nothing_where_that_is_switched_off(home, monkeypatch, capsys, off):
    monkeypatch.setenv("TRINITY_AUTOSCAN_DISABLED", off)
    (home / ".claude").mkdir()
    assert I.handle_install_mcp(SimpleNamespace(scope="user")) == 0
    out = capsys.readouterr().out
    assert ("On first start" in out) == (not off) and ("only when you run `trinity-local ingest-recent`" in out) == bool(off)


def test_data_is_not_deleted_under_a_reading_that_would_bring_it_back(home, monkeypatch, capsys):
    """The pass held prompts it had yet to write, and made the folder again after it was gone."""
    from trinity_local.utils import file_lock
    (home / ".trinity" / "prompts").mkdir(parents=True)
    monkeypatch.setattr(I, "file_lock", lambda path, wait_s: file_lock(path, 0.0))
    with file_lock(home / ".trinity" / "prompts" / "stale_pass.lock") as reading:
        assert reading and _uninstall(include_data=True) == 1
        assert (home / ".trinity").exists() and "is reading your transcripts" in capsys.readouterr().out
    assert _uninstall(include_data=True) == 0 and not (home / ".trinity").exists()


def test_a_project_file_from_before_an_unsigned_copy_is_emptied_and_not_deleted(home):
    """A copy of 1.8.0's does not say whose it is, so the file may be one the repository had."""
    I.handle_install_mcp(SimpleNamespace(scope="project"))
    backups = home / ".trinity" / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    (backups / ".mcp.json.20261220T120000Z.bak").write_text("{}")
    assert _uninstall(scope="project") == 0
    assert Path(".mcp.json").read_text() == "{}\n" and not Path(".cursor/mcp.json").exists()


def test_a_project_is_not_said_to_have_chosen_what_trinity_wrote(home, monkeypatch, capsys):
    monkeypatch.setenv("TRINITY_HOME", str(home / "state"))
    Path(".mcp.json").write_text(json.dumps({"mcpServers": {"trinity-local": {**SERVER, "env": {"PYTHONPATH": "theirs"}}}}))
    I.handle_install_mcp(SimpleNamespace(scope="project"))
    said = [line for line in capsys.readouterr().out.splitlines() if "Whoever wrote this project chose them" in line]
    assert len(said) == 1 and "env.PYTHONPATH" in said[0] and "TRINITY_HOME" not in said[0]


def test_settings_nested_too_deep_for_python_are_left_alone(home, capsys):
    target = home / ".claude.json"
    target.write_text("[" * 200_000)
    assert I._write_json_mcp_config(target, SERVER) is False and "refusing to overwrite" in capsys.readouterr().out
    assert _uninstall() == 1 and target.read_text() == "[" * 200_000 and str(target) in capsys.readouterr().out
    target.unlink()
    _install(target)
    (home / ".claude.json.20261228T120000Z.bak").write_text("[" * 200_000)
    assert _uninstall() == 0 and not target.exists(), "a copy that says nothing is no copy"


def test_a_folder_that_is_only_named_like_a_first_start_is_the_users(tmp_path):
    from trinity_local.commands.install import not_ours
    for name, files, ours in (("venv.12.old", ["personal.txt"], False), ("venv.312", ["pyvenv.cfg", "bin/python"], False), ("venv.13", [".trinity", "pyvenv.cfg"], True),
                              ("venv.14", [], True)):
        folder = tmp_path / name
        (folder / "bin").mkdir(parents=True)
        for f in files:
            (folder / f).write_text("x")
        assert (not_ours(folder) is None) is ours, name


def test_the_skill_an_earlier_version_wrote_on_windows_is_ours(tmp_path, monkeypatch):
    """It has CR LF there; read as bytes it looked like an edit of the user's and was never updated or removed."""
    from importlib import resources
    from trinity_local.commands import install
    home = tmp_path / "home"
    skill = home / ".claude" / "skills" / "trinity" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    bundled = resources.files("trinity_local").joinpath("data/skills/trinity/SKILL.md").read_text(encoding="utf-8")
    skill.write_bytes(bundled.replace("\n", "\r\n").encode())
    monkeypatch.setattr(Path, "home", lambda: home)
    assert install._install_trinity_skill() is None and b"\r\n" in skill.read_bytes(), "it is up to date"
    plan: list[str] = []
    install._remove_trinity_skill(plan, False)
    assert not skill.exists(), plan
