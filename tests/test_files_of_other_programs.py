"""Install and uninstall write into files that belong to Claude Code, Codex, Gemini, Cursor and the user: sign-ins,
other servers, instructions. Release sweep, 2026-12-26: a write cut short, a link replaced by a file, an uninstall
that said "Removed" and had not, and a data folder that was the home folder."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import tomllib

from trinity_local import health_checks, setup_check, telemetry
from trinity_local.commands import install as I
from trinity_local.commands.install_umbrella import handle_install_umbrella

SERVER = {"command": sys.executable, "args": ["--mcp"]}      # a program that is there


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "h"
    h.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    monkeypatch.setenv("TRINITY_HOME", str(h / ".trinity"))
    monkeypatch.setattr(I, "_resolve_mcp_command", lambda: (SERVER["command"], ["--mcp"]))
    monkeypatch.setattr("trinity_local.runtime_env.which_on_runtime_path", lambda b: None)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return h


def _uninstall(**k):
    return I.handle_uninstall(SimpleNamespace(**{"yes": True, "include_data": False, "include_hf_cache": False, "scope": "user", **k}))


def test_a_link_stays_a_link_and_the_mode_stays(home):
    real = home / "dotfiles.json"
    real.write_text('{"oauthAccount": {"name": "Zoë"}}', encoding="utf-8")
    real.chmod(0o640)
    (home / ".claude.json").symlink_to(real)
    assert I._write_json_mcp_config(home / ".claude.json", SERVER)
    got = json.loads(real.read_text(encoding="utf-8"))
    assert (home / ".claude.json").is_symlink() and real.stat().st_mode & 0o777 == 0o640
    assert got["oauthAccount"]["name"] == "Zoë" and got["mcpServers"]["trinity-local"] == SERVER
    assert "Zoë" in real.read_text(encoding="utf-8")


def test_a_new_file_is_for_this_account_only(home):
    assert I._write_json_mcp_config(home / ".gemini" / "settings.json", SERVER)
    assert (home / ".gemini" / "settings.json").stat().st_mode & 0o077 == 0


def test_a_write_that_fails_leaves_the_file_and_no_scraps(home, monkeypatch):
    """MUTATION: write_text onto the file itself, and a full disk truncates the user's sign-in."""
    target = home / ".claude.json"
    target.write_text('{"a": 1}')
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    assert I._write_json_mcp_config(target, SERVER) is False
    assert target.read_text() == '{"a": 1}' and not [p for p in home.iterdir() if p.name.startswith("..")]


def test_a_file_that_changed_meanwhile_is_not_overwritten(home):
    """Claude Code rewrites ~/.claude.json while it runs."""
    target = home / ".claude.json"
    target.write_text('{"a": 1}')
    before, _ = I._read_user_file(target)
    target.write_text('{"a": 2}')
    with pytest.raises(I.NotChanged, match="changed while"):
        I._change_user_file(target, before, "{}")
    assert target.read_text() == '{"a": 2}'


def test_of_two_changes_in_the_same_moment_none_is_lost_in_silence(home, monkeypatch):
    """`config --set` twice at once, on a busy computer: the second wrote between the first one's look at the file and its
    rename. Both said "set", and one setting was gone (found 2026-12-27 by the situation "two settings changed at once")."""
    target, replace, second = home / "x.json", os.replace, []
    target.write_text("start")

    def write(new):
        try:
            I._change_user_file(target, b"start", new, backup=False)
            second.append("written")
        except I.JustChanged:
            second.append("told to look again")

    def in_the_gap(a, b):
        monkeypatch.setattr(os, "replace", replace)
        other = threading.Thread(target=write, args=("second",))
        other.start()
        other.join(0.5)
        replace(a, b)
        others.append(other)

    others: list[threading.Thread] = []
    monkeypatch.setattr(os, "replace", in_the_gap)
    I._change_user_file(target, b"start", "first", backup=False)
    others[0].join(20)
    assert (target.read_text(), second) == ("first", ["told to look again"])
    assert [f.name for f in home.iterdir() if "lock" in f.name] == []


def test_a_file_is_deleted_only_while_no_other_of_ours_writes_it(home, monkeypatch):
    target, unlink, second = home / "x.json", Path.unlink, []
    target.write_text("start")

    def in_the_gap(path, missing_ok=False):
        if path == target:
            monkeypatch.setattr(Path, "unlink", unlink)
            other = threading.Thread(target=lambda: second.append(_refused(I._change_user_file, target, b"start", "second")))
            other.start()
            other.join(0.5)
            others.append(other)
        unlink(path, missing_ok)

    others: list[threading.Thread] = []
    monkeypatch.setattr(Path, "unlink", in_the_gap)
    I._delete_user_file(target, b"start", backup=False)
    others[0].join(20)
    assert second == [True] and not target.exists()


def _refused(change, *args) -> bool:
    try:
        change(*args, backup=False)
    except I.JustChanged:
        return True
    return False


def test_two_changes_in_one_second_keep_two_backups(home):
    target = home / "x.json"
    target.write_text("one")
    I._change_user_file(target, b"one", "two")
    I._change_user_file(target, b"two", "three")
    assert sorted(p.read_text() for p in home.glob("*.bak")) == ["one", "two"]


@pytest.mark.parametrize("held,ok", [('{"mcpServers": null}', True), ("", True), ('{"mcpServers": []}', False), ("[]", False),
                                     (b"\xff\xfe{}", False)])
def test_odd_configs_are_added_to_or_left_alone_never_a_crash(home, held, ok):
    target = home / ".claude.json"
    held = held if isinstance(held, bytes) else held.encode()
    target.write_bytes(held)
    assert I._write_json_mcp_config(target, SERVER) is ok
    assert setup_check.is_registered("claude") is (True if ok else setup_check.is_registered("claude"))
    assert ok or target.read_bytes() == held


def test_a_reinstall_keeps_what_the_user_gave_our_server_and_changes_nothing_else(home):
    target = home / ".claude.json"
    target.write_text(json.dumps({"mcpServers": {"trinity-local": {**SERVER, "env": {"TRINITY_HOME": "/data"}}}}))
    held = target.read_bytes()
    assert I._write_json_mcp_config(target, SERVER) and target.read_bytes() == held and not list(home.glob("*.bak"))
    assert I._write_json_mcp_config(target, {**SERVER, "command": "/new"})
    assert json.loads(target.read_text())["mcpServers"]["trinity-local"]["env"] == {"TRINITY_HOME": "/data"}


@pytest.mark.parametrize("text,registered,timeout", [
    ('mcp_servers = { trinity-local = { command = "/bin/sh", tool_timeout_sec = 1_800 } }\n', True, 1800),
    ('mcp_servers.trinity-local.command = "/bin/sh"\n', True, None),
    ("[mcp_servers]\n'trinity-local' = { command = '/bin/sh' }\n", True, None),
    ('note = """\n[mcp_servers.trinity-local]\ncommand = "/bin/sh"\n"""\n', False, None),
    ('[mcp_servers.trinity-local-dev]\ncommand = "/bin/sh"\n', False, None),
    ('[mcp_servers.trinity-local]\nenabled = true\n', False, None),
    ("[mcp_servers.trinity-local\n", None, None)])
def test_a_codex_registration_is_read_as_toml(home, text, registered, timeout):
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text(text)
    assert setup_check.is_registered("codex") is registered and setup_check.codex_tool_timeout() == timeout


def test_the_advice_for_a_closed_table_gives_a_config_that_parses(home, capsys):
    target = home / "config.toml"
    target.write_text('mcp_servers = { other = { command = "keep" } }\n')
    assert I._write_codex_toml_mcp_config(target, "/x", ["--mcp"]) is False
    entry = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("trinity-local = {"))
    done = tomllib.loads(target.read_text().replace(" } }", " }, " + entry + " }"))
    assert done["mcp_servers"]["trinity-local"]["tool_timeout_sec"] == 1800 and "other" in done["mcp_servers"]


def test_codex_home_is_where_codex_is(home, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(home / "cx"))
    (home / "cx" / "sessions").mkdir(parents=True)
    I.handle_install_mcp(SimpleNamespace(scope="user"))
    assert "trinity-local" in (home / "cx" / "config.toml").read_text() and not (home / ".codex").exists()
    assert setup_check.is_registered("codex")
    from trinity_local.watch_runtime import _source_root
    assert _source_root("codex") == home / "cx" / "sessions"


@pytest.mark.parametrize("scope,again", [("user", "install-mcp`"), ("project", "install-mcp --scope project`")])
def test_a_refused_registration_is_a_failed_install(home, capsys, scope, again):
    for broken in (home / ".claude.json", Path(".mcp.json")):
        broken.write_text("{oops")
    assert I.handle_install_mcp(SimpleNamespace(scope=scope)) == 1
    assert again in capsys.readouterr().out


def test_the_skill_alone_is_not_a_registration(home, capsys):
    (home / ".claude").mkdir()
    (home / ".claude.json").write_text("{oops")
    I.handle_install_mcp(SimpleNamespace(scope="user"))
    out = capsys.readouterr().out
    assert "Wrote the /trinity skill" in out and "Registered Trinity's MCP server" not in out


def test_an_untouched_older_skill_is_replaced_and_an_edited_one_is_kept(home, capsys):
    skill = home / ".claude" / "skills" / "trinity" / "SKILL.md"
    assert I._install_trinity_skill() == str(skill)
    now = skill.read_text(encoding="utf-8")
    older = now + "\nan older ending\n"
    skill.write_text(older, encoding="utf-8")
    I._skill_record().write_text(I._sha(older), encoding="utf-8")
    assert I._install_trinity_skill() == str(skill) and skill.read_text(encoding="utf-8") == now
    skill.write_text(now + "\nmine\n", encoding="utf-8")
    capsys.readouterr()
    assert I._install_trinity_skill() is None and "local edits" in capsys.readouterr().out
    assert skill.read_text(encoding="utf-8").endswith("mine\n") and not list(skill.parent.glob("*.old*"))


def test_uninstall_says_removed_only_of_what_is_gone(home, capsys, monkeypatch):
    """rmtree(ignore_errors=True) kept the prompts and the report said they were removed."""
    (home / ".trinity" / "prompts").mkdir(parents=True)
    monkeypatch.setattr(I.shutil, "rmtree", lambda *a, **k: (_ for _ in ()).throw(PermissionError("not yours")))
    (home / ".gemini").mkdir()
    (home / ".gemini" / "settings.json").write_text("{oops")
    assert _uninstall(include_data=True) == 1
    done, _, not_done = capsys.readouterr().out.partition("NOT removed")
    assert "• remove" not in done and str(home / ".trinity") in not_done and "settings.json" in not_done


@pytest.mark.parametrize("which", ["home", "above", "mixed", "link"])
def test_a_folder_that_is_not_only_trinitys_is_never_deleted(home, monkeypatch, capsys, which):
    """MUTATION: drop _not_ours_to_delete and `TRINITY_HOME=$HOME ... uninstall --yes --include-data` is the end of it."""
    mixed = home / "Documents"
    (mixed / "prompts").mkdir(parents=True)
    (mixed / "thesis.txt").write_text("mine")
    (home / "link").symlink_to(mixed)
    monkeypatch.setenv("TRINITY_HOME", str({"home": home, "above": home.parent, "mixed": mixed, "link": home / "link"}[which]))
    monkeypatch.setattr(I.shutil, "rmtree", lambda p, *a, **k: pytest.fail(f"deleted {p}"))
    assert _uninstall(include_data=True) == 1 and (mixed / "thesis.txt").exists()
    assert "left alone" in capsys.readouterr().out


def test_every_folder_trinity_makes_is_known_to_be_trinitys(home):
    from trinity_local import state_paths
    folders = [getattr(state_paths, n)() for n in dir(state_paths) if n.endswith("_dir") and not n.startswith("_") and n != "conversations_provider_dir"]
    assert len(folders) > 8 and {p.relative_to(home / ".trinity").parts[0] for p in folders} <= set(I._OUR_FILES)


CONFIGS = [("claude.json", '{"oauthAccount": {"id": "x"}, "mcpServers": {}, "big": 1.0}'), ("settings.json", "{}"), ("mcp.json", ""),
           ("mcp.json", '{"mcpServers": {"other": {"command": "x"}}}\n\n'), ("config.toml", 'model = "x"\r\n\r\n[profiles.a]\r\nmodel = "y"\r\n\r\n'),
           ("config.toml", "# mine\n"), ("config.toml", "")]


def _add(target):
    return I._write_codex_toml_mcp_config(target, SERVER["command"], ["--mcp"]) if target.suffix == ".toml" else I._write_json_mcp_config(target, SERVER)


@pytest.mark.parametrize("name, text", [*CONFIGS, ("mcp.json", None), ("config.toml", None)])
@pytest.mark.parametrize("linked", [False, True])
def test_uninstall_gives_back_the_file_the_user_had(home, capsys, name, text, linked):
    """An empty `mcpServers` of the user's went, the layout changed, and a file Trinity made stayed as `{}`. The copies
    hold the user's settings, so they stay, and one line says where."""
    target = home / {"claude.json": ".claude.json", "settings.json": ".gemini/settings.json", "mcp.json": ".cursor/mcp.json",
                     "config.toml": ".codex/config.toml"}[name]
    target.parent.mkdir(exist_ok=True)
    if text is not None:
        real = home / "dotfiles" if linked else target
        real.write_bytes(text.encode())
        if linked:
            target.symlink_to(real)
    assert _add(target) and _add(target) and b"trinity-local" in target.read_bytes()
    assert _uninstall() == 0
    assert (target.read_bytes().decode() if target.exists() else None) == text and target.is_symlink() == (linked and text is not None)
    copies = [str(p) for p in target.parent.iterdir() if p.name.endswith(".bak")]
    said = [line for line in capsys.readouterr().out.splitlines() if ".bak" in line]
    assert len(copies) == (text is not None) == len(said) and all(c in said[0] for c in copies), (copies, said)


def test_uninstall_keeps_what_the_user_changed_since(home):
    """And the empty `mcpServers` that was there before."""
    target = home / ".claude.json"
    target.write_text('{"mcpServers": {}}')
    assert _add(target)
    held = json.loads(target.read_text())
    target.write_text(json.dumps({**held, "theme": "dark"}))
    assert _uninstall() == 0 and json.loads(target.read_text()) == {"mcpServers": {}, "theme": "dark"}


@pytest.mark.parametrize("name, text", [CONFIGS[0], ("mcp.json", None), ("config.toml", None)])
def test_a_setting_the_user_gave_our_entry_is_in_a_copy(home, name, text):
    target = home / {"claude.json": ".claude.json", "mcp.json": ".cursor/mcp.json", "config.toml": ".codex/config.toml"}[name]
    target.parent.mkdir(exist_ok=True)
    if text:
        target.write_text(text)
    assert _add(target)
    if name == "config.toml":
        target.write_text(target.read_text() + 'env = { KEY = "mine" }\n')
    else:
        held = json.loads(target.read_text())
        held["mcpServers"]["trinity-local"]["env"] = {"KEY": "mine"}
        target.write_text(json.dumps(held))
    assert _uninstall() == 0 and any("mine" in p.read_text() for p in target.parent.glob("*.bak"))


def test_a_projects_own_file_is_left_unless_asked(home, capsys):
    Path(".mcp.json").write_text(json.dumps({"mcpServers": {"trinity-local": SERVER, "other": SERVER}}))
    _uninstall()
    assert "trinity-local" in Path(".mcp.json").read_text() and "uninstall --scope project" in capsys.readouterr().out
    assert _uninstall(scope="project") == 0 and list(json.loads(Path(".mcp.json").read_text())["mcpServers"]) == ["other"]


def test_markers_in_the_wrong_order_are_not_a_block(home):
    target = home / "CLAUDE.md"
    text = f"a {I.REFLEX_END} b {I.REFLEX_BEGIN} c\n"
    target.write_text(text)
    assert I._reflex_one_file(target, remove=True)["removed"] is False and target.read_text() == text


def test_a_reinstall_does_not_say_telemetry_is_on_when_it_is_off(home, capsys, monkeypatch):
    monkeypatch.setattr(I, "handle_install_mcp", lambda a: 0)
    monkeypatch.setattr(setup_check, "run_check", lambda: {})
    monkeypatch.setattr(setup_check, "format_check", lambda r: "")
    monkeypatch.setattr(setup_check, "ensure_new_user_config", lambda: None)
    telemetry.disable_telemetry()
    assert handle_install_umbrella(SimpleNamespace(check=False)) == 0
    assert "telemetry is off" in capsys.readouterr().out
    monkeypatch.setattr(I, "handle_install_mcp", lambda a: 1)
    assert handle_install_umbrella(SimpleNamespace(check=False)) == 1


def test_the_check_and_a_missing_config_create_nothing(tmp_path):
    """`install --check` says it changes nothing."""
    env = {**os.environ, "HOME": str(tmp_path / "new"), "PYTHONPATH": str(Path(__file__).parents[1] / "src"), "PATH": "/usr/bin:/bin"}
    env.pop("TRINITY_HOME", None)
    (tmp_path / "new").mkdir()
    run = [sys.executable, "-m", "trinity_local.main"]
    done = subprocess.run([*run, "install", "--check"], env=env, capture_output=True, text=True, cwd=tmp_path)
    assert done.returncode == 0 and "0 of 3 ready" in done.stdout, done.stderr
    # A codex installed here is asked for its version, and makes its own folder.
    assert {p.name for p in (tmp_path / "new").iterdir()} <= {".codex"}
    done = subprocess.run([*run, "--config", "typo.json", "plan", "q"], env=env, capture_output=True, text=True, cwd=tmp_path)
    assert done.returncode and "typo.json" in done.stderr and "Traceback" not in done.stderr


def test_a_lab_turned_off_is_not_ready(home, monkeypatch):
    """Three signed-in CLIs, all turned off, read "ready for council"."""
    from importlib import resources
    raw = json.loads(resources.files("trinity_local").joinpath("data/config.example.json").read_text())
    for p in raw["providers"].values():
        p["enabled"] = False
    (home / ".trinity").mkdir()
    (home / ".trinity" / "config.json").write_text(json.dumps(raw))
    monkeypatch.setattr(health_checks, "_check_provider", lambda p, c: health_checks.CheckResult(name=f"provider:{p}", ok=True))
    report = health_checks.run_doctor()
    assert not report.ready_for_council and health_checks.authed_providers() == []
    row = next(c for c in report.checks if c.name == "config_loadable")
    assert "no enabled CLI providers" in row.detail and any(f"providers.{p}." in row.fix for p in ("claude", "codex", "antigravity"))


def test_an_opt_out_between_queuing_and_sending_holds(home, monkeypatch):
    import threading
    import urllib.request
    monkeypatch.setattr(telemetry, "_ga4_credentials", lambda: ("G-TEST", "s"))
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: pytest.fail("sent after the opt-out"))
    held = []
    monkeypatch.setattr(threading, "Thread", lambda target, daemon: SimpleNamespace(start=lambda: held.append(target), is_alive=lambda: False, join=lambda _s: None))
    assert telemetry.record_event("council_complete", mode="parallel")
    telemetry.disable_telemetry()
    assert held[0]() is False


def test_the_first_use_is_sent_once_with_its_own_surface(home, monkeypatch):
    sent = []
    monkeypatch.setattr(telemetry, "_ga4_credentials", lambda: ("G-TEST", "s"))

    def send(name, params, **k):
        sent.append(params["surface"])
        assert telemetry.record_activation("verify") is False, "a second first use, while the first is being sent"
        return len(sent) > 1
    monkeypatch.setattr(telemetry, "_send_event_to_ga4", send)
    assert telemetry.record_activation("council") is False
    monkeypatch.setattr(telemetry, "ACTIVATION_RETRY_SECONDS", 0)
    assert telemetry.record_activation("verify") is True and sent == ["council", "council"]
    assert telemetry.record_activation("verify") is False and len(sent) == 2


def test_the_installer_reads_the_newest_tag_from_a_reply_on_one_line(tmp_path):
    script = (Path(__file__).parents[1] / "docs" / "install.sh").read_text()
    line = script[script.index('    REF="$(printf'):script.index('    [ -z "$REF" ] ||')]
    for reply in ('[{"name": "v1.7.9"},{"name":"v1.7.408","zip":"x"},{"name":"v1.7.12"}]',
                  '[\n  {\n    "name": "v1.7.9"\n  },\n  {\n    "name": "v1.7.408"\n  }\n]'):
        out = subprocess.run(["sh", "-c", line + '\nprintf %s "$REF"'], env={"PATH": os.environ["PATH"], "TAGS": reply},
                             capture_output=True, text=True)
        assert out.stdout == "1.7.408", (reply, out)
    assert '\n"$BIN/trinity-local" install' in script


def test_the_wire_view_prints_what_is_posted(home, monkeypatch, capsys):
    """It promised the exact bytes and printed another layout, a placeholder hashed as an id, and one of two events."""
    import urllib.request
    from trinity_local.commands import telemetry as C
    posted = []
    monkeypatch.setattr(telemetry, "_ga4_credentials", lambda: ("G-TEST", "s"))

    class Reply:
        __enter__ = lambda s: s
        __exit__ = lambda s, *a: None
        read = lambda s: b""
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: posted.append(req.data.decode()) or Reply())
    assert telemetry.record_activation("council")
    telemetry._send_event_to_ga4("council_complete", {"task_type": "coding", "winner": "claude", "member_count": 3, "mode": "parallel"}, blocking=True)
    C._print_wire(telemetry.load_telemetry_settings())
    out = capsys.readouterr().out.splitlines()
    assert len(posted) == 2 and all(body in out for body in posted)


def test_a_reset_during_a_send_is_not_written_back(home, monkeypatch):
    """The send takes seconds, and its last write carried the settings it had read before."""
    monkeypatch.setattr(telemetry, "_ga4_credentials", lambda: ("G-TEST", "s"))
    got = []

    def send(*a, **k):
        got.append(telemetry.reset_share_install_id().share_install_id)
        telemetry.enable_telemetry(share_usage_events=False)
        return True
    monkeypatch.setattr(telemetry, "_send_event_to_ga4", send)
    telemetry.record_activation("council")
    now = telemetry.load_telemetry_settings()
    assert now.share_install_id == got[0] and now.share_usage_events is False and now.activation_sent_at


def test_config_set_keeps_the_mode_and_takes_out_the_flag_that_would_win(home, capsys):
    from trinity_local.commands.config_cmd import handle_config
    from trinity_local.config import load_config
    path = home / ".trinity" / "config.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"providers": {"codex": {"type": "codex", "command": ["codex", "exec", "-m", "old"],
                                                        "args": ["-c", "model_reasoning_effort=low"]}}}))
    path.chmod(0o600)
    run = lambda *a: handle_config(SimpleNamespace(assignments=list(a), config=None))
    assert run("providers.codex.model=new", "providers.codex.effort=high") == 0
    codex = load_config().providers["codex"]
    assert (codex.model, codex.effort) == ("new", "high")
    assert {p.stat().st_mode & 0o777 for p in path.parent.glob("config.json*")} == {0o600}
    path.write_text("{oops")
    assert run("default_primary_provider=codex") == 1 and path.read_text() == "{oops" and "config --init" in capsys.readouterr().out


COMMANDS = {
    "install-mcp": lambda: I.handle_install_mcp(SimpleNamespace(scope="user")),
    "install-reflex": lambda: I.handle_install_reflex(SimpleNamespace(remove=False)),
    "uninstall": _uninstall,
}


@pytest.mark.parametrize("verb,theirs", [("install-mcp", True), ("install-reflex", True), ("uninstall", True), ("uninstall", False)])
def test_what_another_program_saves_in_the_same_moment_stays(home, monkeypatch, verb, theirs):
    """Claude Code rewrites its settings while it runs. Every file is changed once between our reading and our writing.
    `theirs`: the file was there before Trinity; one that Trinity made is deleted with it, unless it holds more by now."""
    for name, held in ((".claude.json", "{}"), (".gemini/settings.json", "{}"), (".cursor/mcp.json", "{}"), (".codex/config.toml", "x = 1\n"),
                       (".claude/CLAUDE.md", "mine\n"), (".codex/AGENTS.md", "mine\n"), (".gemini/GEMINI.md", "mine\n")):
        (home / name).parent.mkdir(exist_ok=True)
        if theirs:
            (home / name).write_text(held)
    if verb == "uninstall":
        assert COMMANDS["install-mcp"]() == COMMANDS["install-reflex"]() == 0
    real, changed = I._read_user_file, set()

    def read(path):
        got = real(path)
        if got[0] is not None and path not in changed and path.suffix != ".bak":
            changed.add(path)
            path.write_text(json.dumps(json.loads(got[1]) | {"saved": "meanwhile"}) if path.suffix == ".json" else got[1] + "\n[meanwhile]\nsaved = true\n")
        return got
    monkeypatch.setattr(I, "_read_user_file", read)
    assert COMMANDS[verb]() == 0
    assert len(changed) == {"install-mcp": 4, "install-reflex": 3, "uninstall": 7}[verb], changed
    for path in changed:
        now = path.read_text()
        assert "meanwhile" in now and ("trinity" in now.lower()) == (verb != "uninstall"), f"{path.name}: {now}"
