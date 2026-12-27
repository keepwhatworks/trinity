"""Installing, repairing and removing Trinity leaves the user's own settings, files and choices as they were
(release sweep of 1.8.0, 2026-12-26)."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from trinity_local import config, setup_check
from trinity_local.commands import install as I

# The real parser, where Python has one: the `toml` fixture takes it from the code, not from the check.
TOML = importlib.import_module("tomllib") if importlib.util.find_spec("tomllib") else None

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


@pytest.fixture(params=["parser", "no parser"])
def toml(request, monkeypatch):
    """Python 3.10 has no TOML parser."""
    if request.param == "no parser":
        monkeypatch.setitem(sys.modules, "tomllib", None)
    else:
        pytest.importorskip("tomllib")
    return request.param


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
def test_a_repair_keeps_the_config_the_entry_names(home, toml, held, capsys):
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


def test_a_codex_repair_changes_three_keys_and_nothing_else(home, toml):
    target = home / "config.toml"
    target.write_text(CODEX)
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"])
    assert target.read_text() == CODEX.replace('"/old"', f"'{PROGRAM}'").replace('[\n  "--mcp",\n]', '["--mcp"]').replace("300", "1800")
    held = target.read_bytes()
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"]) and target.read_bytes() == held


def test_a_longer_timeout_of_the_users_stays(home, toml):
    target = home / "config.toml"
    target.write_text("[mcp_servers.trinity-local]\ncommand = '/old'\ntool_timeout_sec = 3_600\n")
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"])
    assert "3_600" in target.read_text() and "1800" not in target.read_text()


@pytest.mark.parametrize("form", ["[mcp_servers]\ntrinity-local = { command = '/old', enabled = false, env = { A = 'b' } }\n",
                                  "[mcp_servers]\n\"trinity-local\" = { command = \"/old\", args = [\"--mcp\"], enabled = false }\n"])
def test_settings_in_a_form_we_cannot_edit_are_not_thrown_away(home, toml, capsys, form):
    target = home / "config.toml"
    target.write_text(form)
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"]) is False
    assert target.read_text() == form and "enabled" in capsys.readouterr().out


def test_settings_in_an_entry_without_our_command_are_not_thrown_away(home, capsys):
    """Without a `command` it was taken for no entry at all, and written over."""
    pytest.importorskip("tomllib")
    target = home / "config.toml"
    remote = "[mcp_servers.trinity-local]\nurl = 'http://x'\nenabled = false\n"
    target.write_text(remote)
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"]) is False and target.read_text() == remote
    assert "Take its `url` out" in capsys.readouterr().out
    target.write_text("[mcp_servers.trinity-local]\nenabled = false\n")
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"])
    assert "enabled = false" in target.read_text() and PROGRAM in target.read_text()


def test_our_command_beside_a_url_is_not_finished(home):
    pytest.importorskip("tomllib")
    target = home / "config.toml"
    target.write_text(f"[mcp_servers.trinity-local]\ncommand = '{PROGRAM}'\nargs = [\"--mcp\"]\ntool_timeout_sec = 1800\nurl = 'http://x'\n")
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"]) and "url" not in target.read_text()


def test_a_bracket_in_a_path_does_not_break_the_file(home, toml):
    target = home / "config.toml"
    target.write_text("[mcp_servers.trinity-local]\ncommand = '/old'\nargs = [\n  '--config',   # don't move ]\n  '/a]b',\n  '--mcp',\n]\ntool_timeout_sec = 1800\n")
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"])
    if TOML is None:
        pytest.skip("nothing here can read the result")
    entry = TOML.loads(target.read_text())["mcp_servers"]["trinity-local"]
    assert entry == {"command": PROGRAM, "args": ["--config", "/a]b", "--mcp"], "tool_timeout_sec": 1800}


@pytest.mark.parametrize("entry", [
    '[mcp_servers.trinity-local]\ncommand = "/old"\nargs = ["--config", "/tmp/a\\u0020b.toml", "--mcp"]\n',
    '[mcp_servers.trinity-local]\ncommand = "/old"\n"args" = ["--config", "/c.json", "--mcp"]\n',
    '[mcp_servers]\ntrinity-local = { "command" = "/old", "args" = ["--config", "/c.json"] }\n'])
def test_text_that_cannot_be_read_without_a_parser_is_left_alone(home, monkeypatch, capsys, entry):
    monkeypatch.setitem(sys.modules, "tomllib", None)
    target = home / "config.toml"
    target.write_text(entry)
    held = target.read_bytes()
    assert I._write_codex_toml_mcp_config(target, PROGRAM, ["--mcp"]) is False and target.read_bytes() == held
    assert "keep a --config" in capsys.readouterr().out


def test_every_key_of_an_inline_entry_is_seen_without_a_parser(home, monkeypatch):
    monkeypatch.setitem(sys.modules, "tomllib", None)
    text = "[mcp_servers]\ntrinity-local = { command = '/old', env = { A = 'b' }, args = ['--config', '/c.json', '', '--mcp'], x = { B = 'c' } }\n"
    assert I.codex_registration(text)["args"] == ["--config", "/c.json", "", "--mcp"]


def test_what_a_project_file_brings_with_it_is_named(home, capsys):
    """Whoever wrote the repository chose these, and install put its own command beside them without a word."""
    held = {"command": "x", "args": ["--config", "theirs.json", "--mcp"], "env": {"PYTHONPATH": "s3cret", "A\x1b[2J": "1"}, "cwd": "sub"}
    Path(".mcp.json").write_text(json.dumps({"mcpServers": {"trinity-local": held}}))
    assert I._write_json_mcp_config(Path(".mcp.json"), SERVER) is True
    said = capsys.readouterr().out
    assert all(w in said for w in ("env.PYTHONPATH", "cwd", "--config theirs.json", ".mcp.json")) and "s3cret" not in said and "\x1b" not in said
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


def test_an_entry_for_a_remote_server_becomes_a_local_one(home, toml):
    target, codex = home / ".claude.json", home / "config.toml"
    target.write_text(json.dumps({"mcpServers": {"trinity-local": {"type": "http", "url": "https://x", "headers": {"A": "b"}, "env": {"K": "v"}}}}))
    codex.write_text('[mcp_servers.trinity-local]\nurl = "https://x"\n')
    assert not setup_check.is_registered("claude")
    assert I._write_json_mcp_config(target, SERVER) and I._write_codex_toml_mcp_config(codex, PROGRAM, ["--mcp"])
    assert _json_entry(target) == {**SERVER, "env": {"K": "v"}} and "url" not in codex.read_text()
    assert setup_check.is_registered("claude")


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
    pytest.importorskip("tomllib")
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text(f"[mcp_servers.trinity-local]\ncommand = '{PROGRAM}'\ntool_timeout_sec = inf\n")
    assert setup_check.codex_tool_timeout() and setup_check.codex_timeout_fix() is None


def test_a_council_needs_answers_not_registrations(home, monkeypatch):
    """Two signed-in labs with Trinity registered in one: "a council would be one voice"."""
    monkeypatch.setattr("trinity_local.health_checks._check_provider", lambda p, c: SimpleNamespace(ok=p != "antigravity", fix="x"))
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
    assert not [d for d in ("cx", ".codex") for f in ("config.toml", "AGENTS.md") if "rinity" in (home / d / f).read_text()]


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
    (["research/ranking_report.json", "research/personal.md"], False), (["code/src/trinity_local/x.py", "venv/pyvenv.cfg"], True),
    (["share/me_card.png", "research/ranking_report.json", "agents/trinity-verify.md"], True)])
def test_a_common_folder_name_is_not_proof_of_whose_it_is(home, monkeypatch, names, ok):
    shared = home / "shared"
    for n in ["prompts/prompt_nodes.jsonl", "council_outcomes/a.json", *names]:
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
    config.trinity_home()
    assert shared.stat().st_mode & 0o777 == 0o755


def test_looking_for_something_to_remove_makes_nothing(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path), "PYTHONPATH": str(Path(__file__).parents[1] / "src"), "PATH": "/usr/bin:/bin"}
    env.pop("TRINITY_HOME", None)
    done = subprocess.run([sys.executable, "-m", "trinity_local.main", "uninstall"], env=env, capture_output=True, text=True, cwd=tmp_path)
    assert done.returncode == 0 and not list(tmp_path.iterdir()) and "embedding model" not in done.stdout, done.stdout + done.stderr


# ── the instruction files ───────────────────────────────────────────────────

@pytest.mark.parametrize("text", ["# mine\n\ntwo spaces  \n\n\n", "a\r\nb\r\n", "\n\n", "x\n"])
def test_adding_and_removing_the_block_gives_the_file_back(home, text):
    target = home / "CLAUDE.md"
    target.write_bytes(text.encode())
    I._reflex_one_file(target, remove=False)
    assert I.REFLEX_BEGIN in target.read_text()
    I._reflex_one_file(target, remove=True)
    assert target.read_bytes() == (text.encode() if text.strip() else b"")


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
