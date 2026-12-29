"""What Gemini's read of the pages, the help and the advice of 1.8.0 found that was still true (2026-12-27)."""
from __future__ import annotations

import asyncio
import json
import re
from importlib import resources
from pathlib import Path
from types import SimpleNamespace

import pytest

from trinity_local import config, health_checks, mcp_server, setup_check, telemetry, verify
from trinity_local.commands import config_cmd, council, install, status
from trinity_local.providers import ProviderError, ProviderResult
from trinity_local.state_paths import made
from trinity_local.verify_rule import Kernel, Panel, triage

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "th"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return tmp_path / "home"


@pytest.fixture
def chosen(monkeypatch, tmp_path):
    """Trinity was started with `--config FILE`."""
    path = tmp_path / "mine.json"
    path.write_text(resources.files("trinity_local").joinpath("data/config.example.json").read_text())
    monkeypatch.setattr(config, "_CHOSEN", str(path))
    return path


def _said(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", (REPO / name).read_text(encoding="utf-8")))


# ── what the pages promise ───────────────────────────────────────────────────

def test_an_activation_nobody_answers_is_sent_twice_and_then_never_again(monkeypatch):
    """The privacy page says it can arrive twice. MUTATION: drop `activation_retried`."""
    monkeypatch.setattr(telemetry, "_ga4_credentials", lambda: ("G-TEST", "secret"))
    sent = []
    monkeypatch.setattr(telemetry, "_send_event_to_ga4", lambda *a, **k: sent.append(1) or False)
    for _ in range(5):                              # five days of use with Google out of reach
        telemetry.record_activation("council")
        now = telemetry.load_telemetry_settings()
        if now.activation_attempted_at:
            now.activation_attempted_at = "2000-01-01T00:00:00+00:00"
            telemetry.save_telemetry_settings(now)
    assert len(sent) == 2


def test_the_privacy_page_names_everything_an_install_leaves_outside_the_folder(home, monkeypatch, capsys):
    (home / ".claude").mkdir()
    monkeypatch.setattr("trinity_local.runtime_env.which_on_runtime_path", lambda b: None)
    install.handle_install_mcp(SimpleNamespace(scope="user", project_dir=None, quiet=False))
    capsys.readouterr()
    left = {str(p.relative_to(home)) for p in home.rglob("*") if p.is_file()}
    assert ".claude/skills/trinity/SKILL.md" in left
    page = _said("docs/privacy.html")
    assert "~/.claude/skills/trinity" in page and "install-reflex" in page


@pytest.mark.parametrize("name", ["README.md", "docs/privacy.html"])
def test_the_pages_say_what_the_background_copy_takes_and_how_often(name):
    """A read cut short after five minutes goes on half an hour later, and the store keeps the answers too."""
    page = _said(name)
    assert "with the answers around them" in page and "at most once a day" not in page and "cut short" in page


def test_the_install_notice_says_the_answers_are_copied_too(home, monkeypatch, capsys):
    (home / ".claude").mkdir()
    monkeypatch.setattr("trinity_local.runtime_env.which_on_runtime_path", lambda b: None)
    install.handle_install_mcp(SimpleNamespace(scope="user", project_dir=None, quiet=False))
    assert "with the answers around them" in capsys.readouterr().out


# ── who chairs ───────────────────────────────────────────────────────────────

def test_a_member_that_is_switched_off_is_not_picked_to_chair(monkeypatch, tmp_path):
    raw = json.loads(resources.files("trinity_local").joinpath("data/config.example.json").read_text())
    raw["providers"]["claude"]["enabled"] = False
    (tmp_path / "mine.json").write_text(json.dumps(raw))
    got = {}
    monkeypatch.setattr("trinity_local.runtime_env.which_on_runtime_path", lambda b: b)
    monkeypatch.setattr(council, "run_council", lambda **k: got.update(k) or (_ for _ in ()).throw(ProviderError("enough")))
    args = {"task": "q", "task_positional": None, "goal": "", "instructions": "", "context_file": None, "project_hint": "",
            "primary_provider": None, "cwd": ".", "open_browser": False, "quiet": True, "config": str(tmp_path / "mine.json")}
    with pytest.raises(ProviderError):
        council.handle_council_launch(SimpleNamespace(**args, members=["claude", "antigravity"]))
    assert got["primary_provider"] == "antigravity"
    with pytest.raises(ProviderError):              # one the user named is still theirs: the refusal says it is off
        council.handle_council_launch(SimpleNamespace(**{**args, "primary_provider": "claude"}, members=["claude", "antigravity"]))
    assert got["primary_provider"] == "claude"


def _synthesis(monkeypatch, tmp_path, members, **enabled):
    raw = json.loads(resources.files("trinity_local").joinpath("data/config.example.json").read_text())
    for name, on in enabled.items():
        raw["providers"][name]["enabled"] = on
    (tmp_path / "mine.json").write_text(json.dumps(raw))
    monkeypatch.setattr(config, "_CHOSEN", str(tmp_path / "mine.json"))
    asked = []
    label = '```routing-json\n{"winner": "mlx", "decision": "ship"}\n```'
    monkeypatch.setattr("trinity_local.providers.make_provider", lambda conf: SimpleNamespace(
        run=lambda prompt, cwd: asked.append(conf.name) or ProviderResult(provider=conf.name, stdout=label, stderr="", returncode=0)))
    said = asyncio.run(mcp_server._run_council({"task": "q", "members": members, "responses": [{"provider": "mlx", "content": "Answer A"}]}))
    return json.loads(said[0]["text"]), asked


def test_a_local_lineup_can_chair_answers_it_was_given(monkeypatch, tmp_path):
    out, asked = _synthesis(monkeypatch, tmp_path, ["mlx"], mlx=True)
    assert out["ok"] is True and asked == ["mlx"], out
    out, asked = _synthesis(monkeypatch, tmp_path, None, mlx=True, claude=False, codex=False, antigravity=False)
    assert out["ok"] is True and asked == ["mlx"], out


def test_a_lineup_with_nobody_on_says_so(monkeypatch, tmp_path):
    out, asked = _synthesis(monkeypatch, tmp_path, ["codex"], codex=False)
    assert out["ok"] is False and not asked and "''" not in out["error"] and "codex" in out["error"], out


# ── what a result says ───────────────────────────────────────────────────────

@pytest.mark.parametrize("vote", [True, False])
def test_a_reader_of_no_known_lab_is_not_counted_as_a_lab(vote):
    kernel = Kernel(ran=True, relevant=True, green=True)
    said = triage(kernel, Panel(ran=True, asked=True, votes={"claude": vote, "codex": vote, "ollama_local": vote})).reason
    assert "from 2 labs and 1 whose lab is not known" in said, said


def test_status_does_not_say_a_test_of_an_installed_copy_never_tested_it(monkeypatch, tmp_path):
    from trinity_local.state_paths import analytics_dir
    analytics_dir().mkdir(parents=True, exist_ok=True)
    (analytics_dir() / "verify_runs.jsonl").write_text('{"differential": {"not_loaded": 3}}\n')
    assert verify.run_stats()["vacuous"] == 3
    line = status.verify_line(verify.run_stats())
    assert "3 of 3" in line and "installed copy" in line and "never tested it" not in line


# ── advice that repairs the file in use ──────────────────────────────────────

def test_the_setup_check_repairs_the_config_it_looked_at(chosen, monkeypatch):
    raw = json.loads(chosen.read_text())
    raw["providers"]["claude"]["enabled"] = False
    raw["providers"]["antigravity"]["model"] = "gemini-3.8-flash-high"
    chosen.write_text(json.dumps(raw))
    monkeypatch.setattr("trinity_local.runtime_env.which_on_runtime_path", lambda b: f"/bin/{b}")
    monkeypatch.setattr(setup_check, "agy_listed_models", lambda: ["gemini-4-neon-xhigh", "gemini-4-neon-high"])
    monkeypatch.setattr(setup_check, "codex_successor", lambda m: "gpt-9")
    said = setup_check.format_check(setup_check.run_check())
    bare = re.findall(r"trinity-local (?:config|install-mcp).*", said)
    assert not bare, bare
    assert f"trinity-local --config {chosen}" in said


def test_a_broken_chosen_config_is_repaired_by_name(chosen, capsys):
    chosen.write_text("{oops")
    with pytest.raises(ValueError, match=re.escape(f"trinity-local --config {chosen} config --init")):
        config_cmd.change_settings(chosen, ["default_primary_provider=codex"])
    chosen.unlink()
    args = SimpleNamespace(config=str(chosen), init=False, assignments=["default_primary_provider=codex"], as_json=False)
    assert config_cmd.handle_config(args) == 1
    assert f"trinity-local --config {chosen} config --init" in capsys.readouterr().out


def test_a_skipped_harness_is_registered_again_with_the_same_config(home, chosen, monkeypatch, capsys):
    (home / ".claude.json").write_text("{oops")
    monkeypatch.setattr("trinity_local.runtime_env.which_on_runtime_path", lambda b: None)
    assert install.handle_install_mcp(SimpleNamespace(scope="user", project_dir=None, quiet=False)) == 1
    assert f"re-run `trinity-local --config {chosen} install-mcp`" in capsys.readouterr().out


# ── help and labels ──────────────────────────────────────────────────────────

def test_the_config_listing_names_the_chair_a_council_takes(capsys):
    config_cmd.handle_config(SimpleNamespace(config=None, init=False, assignments=[], as_json=False))
    said = capsys.readouterr().out
    assert "first available" not in said and "Claude, then Codex" in said


def test_a_failed_check_is_not_called_optional():
    check = health_checks.CheckResult
    report = SimpleNamespace(ready_for_council=True, checks=[check(name="a", ok=True, detail=""), check(name="mcp", ok=False, detail="", fix="x")])
    assert "optional" not in health_checks.format_one_line(report) and "1 gap" in health_checks.format_one_line(report)
    report.checks[1] = check(name="b", ok=True, detail="", fix="x")
    assert "1 optional gap" in health_checks.format_one_line(report)


def test_a_missing_mcp_package_is_said_of_every_harness(monkeypatch):
    import builtins
    real = builtins.__import__
    monkeypatch.setattr(builtins, "__import__", lambda name, *a, **k: (_ for _ in ()).throw(ImportError(name)) if name == "mcp" else real(name, *a, **k))
    said = health_checks._check_mcp_available().detail
    assert "Claude Code" not in said and "server" in said


def test_help_and_setup_count_files_not_transcripts_read(capsys):
    from trinity_local.main import build_parser
    for argv in (["install", "--help"], ["verify", "--help"]):
        with pytest.raises(SystemExit):
            build_parser().parse_args(argv)
    said = re.sub(r"\s+", " ", capsys.readouterr().out)
    assert "transcripts Trinity reads" not in said and "the panel also answers" not in said
    assert "transcripts Trinity reads" not in _said("plugins/trinity-local/commands/setup.md")


@pytest.mark.parametrize("verb,tool", [("council", "run_council"), ("verify", "verify")])
def test_a_plugin_command_names_its_tool_as_the_plugin_serves_it(verb, tool):
    text = (REPO / f"plugins/trinity-local/commands/{verb}.md").read_text()
    assert f"mcp__plugin_trinity-local_trinity-local__{tool}" in text and f"mcp__trinity-local__{tool}" in text


def test_the_mcp_prompts_name_a_tool_every_host_has():
    for entry in mcp_server._PROMPT_CATALOG:
        text = entry["render"]("x")
        assert "mcp__" not in text and f"`{entry['tool']}`" in text


# ── the first hour: every advice clears by its own command ───────────────────

CLIS = {"claude": "claude", "codex": "codex", "antigravity": "agy"}


@pytest.fixture
def signed_in(monkeypatch):
    """Which CLIs are signed in; a test may change the set."""
    ready = {"claude", "codex"}
    check = health_checks.CheckResult
    monkeypatch.setattr(health_checks, "_check_provider", lambda p, cli: check(
        name=f"provider:{p}", ok=p in ready, detail="ready" if p in ready else "not signed in", fix=None if p in ready else f"{cli} login"))
    monkeypatch.setattr(setup_check, "agy_listed_models", lambda timeout=30: [])
    return ready


def _status(capsys) -> str:
    status.handle_status(SimpleNamespace(as_json=False, config=None))
    return capsys.readouterr().out


def _headless(home) -> Path:
    """What a council leaves behind: a transcript in which the user typed nothing."""
    path = home / ".claude/projects/-x/one.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"type": "user", "entrypoint": "sdk-cli", "sessionId": "s", "uuid": "u", "timestamp": "2026-12-27T10:00:00Z",
                                "message": {"role": "user", "content": "a prompt a program sent"}}) + "\n")
    return path


def test_transcripts_that_were_read_and_hold_no_prompt_ask_for_nothing(home, signed_in, capsys):
    import os
    import time

    from trinity_local.stale_pass import run_stale_pass
    path = _headless(home)
    before = {c.name: c for c in (health_checks._check_prompts_seeded(), health_checks._check_lens_built())}
    assert all("trinity-local lens" in c.fix for c in before.values())
    os.utime(path, (time.time() - 60,) * 2)
    run_stale_pass()                                 # what `trinity-local lens` does first
    after = (health_checks._check_prompts_seeded(), health_checks._check_lens_built())
    assert not [c.fix for c in after if c.fix]
    os.utime(path, (time.time() + 60,) * 2)          # something new to read
    assert health_checks._check_prompts_seeded().fix


@pytest.mark.parametrize("mode", [0o500, 0o000, 0o300])
def test_status_explains_a_folder_it_cannot_write_to(monkeypatch, tmp_path, signed_in, capsys, mode):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(mode)
    monkeypatch.setenv("TRINITY_HOME", str(locked))
    try:
        said = _status(capsys)
    finally:
        locked.chmod(0o700)
    assert "chmod u+rwx" in said and "not ready for council" in said


@pytest.mark.parametrize("mode", [0o500, 0o000])
def test_status_explains_a_folder_it_cannot_make(monkeypatch, tmp_path, signed_in, capsys, mode):
    """Under a locked parent, or on a disk that is read-only: `chmod` on the missing folder itself would fail too."""
    parent = tmp_path / "locked parent"
    parent.mkdir()
    parent.chmod(mode)
    monkeypatch.setenv("TRINITY_HOME", str(parent / "deep/th"))
    try:
        said = _status(capsys)
    finally:
        parent.chmod(0o700)
    assert f"chmod u+rwx '{parent}'" in said and "not ready for council" in said


def test_status_names_no_chmod_that_would_not_help(monkeypatch, tmp_path, signed_in, capsys):
    """A file where the folder should be, or a disk that is read-only."""
    (tmp_path / "a file").write_text("mine")
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "a file/th"))
    said = _status(capsys)
    assert "chmod u+" not in said and "run:" not in said and "set TRINITY_HOME to a folder" in said
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "th"))
    (tmp_path / "th").mkdir(exist_ok=True)
    for number, why in ((30, "Read-only file system"), (28, "No space left on device")):
        monkeypatch.setattr("tempfile.NamedTemporaryFile", lambda **k: (_ for _ in ()).throw(OSError(number, why)))
        row = health_checks._check_trinity_home()
        assert not row.ok and not row.fix and why in row.detail and "set TRINITY_HOME to a folder" in row.detail


def test_a_cli_that_is_not_installed_is_only_told_to_install(monkeypatch, signed_in):
    monkeypatch.setattr("trinity_local.runtime_env.which_on_runtime_path", lambda b: None)
    signed_in.clear()
    rows = {p: setup_check.check_member(p, cli, p) for p, cli in CLIS.items()}
    assert not [f for r in rows.values() for f in r.fixes if "install-mcp" in f] and all(r.fixes for r in rows.values())
    monkeypatch.setattr("trinity_local.runtime_env.which_on_runtime_path", lambda b: f"/bin/{b}" if b == "claude" else None)
    there = setup_check.check_member("claude", "claude", "Claude Code", adapter=SimpleNamespace(installed=True, version="1", transcript_count=0, error=None))
    assert [f for f in there.fixes if "install-mcp" in f]


def test_a_setting_can_be_changed_before_there_is_a_config(tmp_path, capsys):
    """`status` and `install --check` print this command on a home without a config.json."""
    ask = SimpleNamespace(config=None, init=False, assignments=["providers.antigravity.model=gemini-5-pro-high"], as_json=False)
    assert config_cmd.handle_config(ask) == 0
    made = json.loads((tmp_path / "th/config.json").read_text())
    assert made["providers"]["antigravity"]["model"] == "gemini-5-pro-high" and made["providers"]["claude"]


@pytest.mark.parametrize("why", ["turned off", "its model is gone"])
def test_a_signed_in_cli_is_not_called_signed_out(home, signed_in, monkeypatch, tmp_path, capsys, why):
    signed_in.clear()
    signed_in.add("antigravity")
    raw = json.loads(resources.files("trinity_local").joinpath("data/config.example.json").read_text())
    if why == "turned off":
        raw["providers"]["antigravity"]["enabled"] = False
    else:
        monkeypatch.setattr(setup_check, "agy_listed_models", lambda timeout=30: ["gemini-5-pro-high"])
    (tmp_path / "th").mkdir()
    (tmp_path / "th/config.json").write_text(json.dumps(raw))
    said = _status(capsys)
    assert "is signed in yet" not in said and "no providers authed" not in said
    assert "config --set providers.antigravity." in said


def test_a_broken_config_is_not_followed_by_a_council_that_cannot_run(home, signed_in, tmp_path, capsys):
    (tmp_path / "th").mkdir()
    (tmp_path / "th/config.json").write_text("{broken")
    said = _status(capsys)
    assert "red" in said and "trinity-local plan" not in said and "config --init" in said


def test_uninstall_names_the_data_also_when_nothing_is_registered(tmp_path, capsys):
    install.handle_uninstall(SimpleNamespace(yes=False, scope="user", include_data=False, include_hf_cache=False))
    assert "--include-data" not in capsys.readouterr().out
    (tmp_path / "th").mkdir()
    (tmp_path / "th/config.json").write_text("{}")
    install.handle_uninstall(SimpleNamespace(yes=False, scope="user", include_data=False, include_hf_cache=False))
    assert "--include-data" in capsys.readouterr().out


def test_the_core_that_status_says_to_rename_does_not_stop_an_uninstall(tmp_path):
    from trinity_local.lens import rewrite_core_advice
    (tmp_path / "th").mkdir()
    (tmp_path / "th/config.json").write_text("{}")
    old = Path(re.search(r"mv -n \S+ (\S+?)`", rewrite_core_advice()).group(1))
    old.write_text("me")
    assert install._not_ours_to_delete(tmp_path / "th") is None


# ── the kernel ───────────────────────────────────────────────────────────────

def test_compiled_python_does_not_go_into_the_scratch_copy(tmp_path):
    """Without a .gitignore git lists it, and one compiled in the same second from a source of the same length is run
    in place of the reverted source: a test that detects the change was called vacuous."""
    import subprocess

    from trinity_local.scratch import scratch_copy
    src = tmp_path / "repo"
    (src / "pkg/__pycache__").mkdir(parents=True)
    (src / "pkg/app.py").write_text("x = 1\n")
    (src / "pkg/__pycache__/app.cpython-312.pyc").write_bytes(b"old")
    subprocess.run(["git", "init", "-q"], cwd=src, check=True)
    subprocess.run(["git", "add", "pkg/app.py"], cwd=src, check=True)
    copy = scratch_copy(src, tmp_path / "copy")
    assert (copy / "pkg/app.py").exists() and not list(copy.rglob("*.pyc"))


# ── what Codex objected to in the repairs above, and was right about ─────────

def test_no_advice_names_a_command_that_would_read_another_config():
    """`lens`, `plan`, `install` and `config` all read config.json: after `--config FILE`, advice without it repairs another file."""
    import ast
    bare = re.compile(r"trinity-local (?:lens|plan|install|config)\b(?!-)")
    for name in ("health_checks.py", "setup_check.py", "lens.py", "commands/status.py", "commands/config_cmd.py"):
        tree = ast.parse((REPO / "src/trinity_local" / name).read_text())
        docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef))
                and n.body and isinstance(n.body[0], ast.Expr)}
        found = [(name, n.lineno, n.value) for n in ast.walk(tree)
                 if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and bare.search(n.value)]
        assert not found, found


def test_a_refused_first_setting_leaves_what_someone_else_wrote_meanwhile(monkeypatch, tmp_path, capsys):
    def refused(path, assignments):
        path.write_text('{"providers": {"mine": {}}}')
        raise ValueError("changed meanwhile")
    monkeypatch.setattr(config_cmd, "change_settings", refused)
    assert config_cmd.handle_config(SimpleNamespace(config=None, init=False, assignments=["x=y"], as_json=False)) == 1
    assert "mine" in (tmp_path / "th/config.json").read_text()


@pytest.mark.parametrize("way", ["plan", "run_council", "answers brought"])
def test_the_usual_chair_does_not_read_a_council_it_was_left_out_of(monkeypatch, tmp_path, way):
    """`members` says who may see the question. MUTATION: `default_primary_provider(config)` without the lineup."""
    raw = json.loads(resources.files("trinity_local").joinpath("data/config.example.json").read_text())
    raw["default_primary_provider"] = "claude"
    (tmp_path / "mine.json").write_text(json.dumps(raw))
    monkeypatch.setattr(config, "_CHOSEN", str(tmp_path / "mine.json"))
    monkeypatch.setattr("trinity_local.runtime_env.which_on_runtime_path", lambda b: b)
    got, lineup = {}, ["antigravity", "codex"]

    def ran(**k):
        got["chair"] = k["primary_provider"]
        raise ProviderError("enough")
    monkeypatch.setattr(council, "run_council", ran)
    ask = {"task": "q", "task_positional": None, "goal": "", "instructions": "", "context_file": None, "project_hint": "",
           "primary_provider": None, "cwd": ".", "open_browser": False, "quiet": True, "config": None}
    if way == "plan":
        for members, chair in ((lineup, "codex"), (None, "claude")):
            with pytest.raises(ProviderError):
                council.handle_council_launch(SimpleNamespace(**ask, members=members))
            assert got["chair"] == chair
        return
    if way == "run_council":
        for named, chair in (({"members": lineup}, "codex"), ({}, "claude")):
            with pytest.raises(ProviderError):
                asyncio.run(mcp_server._run_council({"task": "q", **named}))
            assert got["chair"] == chair
        return
    label = '```routing-json\n{"winner": "codex", "decision": "ship"}\n```'
    monkeypatch.setattr("trinity_local.providers.make_provider", lambda conf: SimpleNamespace(
        run=lambda prompt, cwd: got.update(chair=conf.name) or ProviderResult(provider=conf.name, stdout=label, stderr="", returncode=0)))
    asyncio.run(mcp_server._run_council({"task": "q", "members": lineup, "responses": [{"provider": "codex", "content": "Answer A"}]}))
    assert got["chair"] == "codex"


def test_an_activation_an_older_release_kept_retrying_is_not_sent_once_more(monkeypatch):
    """1.7.408 tried every day and kept no count, so what it left says only that it tried."""
    monkeypatch.setattr(telemetry, "_ga4_credentials", lambda: ("G-TEST", "secret"))
    sent = []
    monkeypatch.setattr(telemetry, "_send_event_to_ga4", lambda *a, **k: sent.append(1) or False)
    made(telemetry.telemetry_settings_dir())
    telemetry.telemetry_settings_path().write_text(json.dumps({"sharing_enabled": True, "share_usage_events": True,
                                                               "activation_attempted_at": "2026-12-01T00:00:00+00:00"}))
    telemetry.record_activation("council")
    assert not sent and telemetry.load_telemetry_settings().sharing_enabled is True


def test_a_transcript_copied_here_with_its_old_date_is_still_history(home):
    """The next pass reads what changed after the newest transcript read, not after the last look."""
    import os
    import time

    from trinity_local.stale_pass import run_stale_pass
    path, now = _headless(home), time.time()
    os.utime(path, (now - 600,) * 2)
    run_stale_pass()
    assert not health_checks.has_history()
    other = path.with_name("two.jsonl")
    other.write_text(path.read_text().replace('"s"', '"s2"').replace('"u"', '"u2"'))
    os.utime(other, (now - 300,) * 2)
    assert health_checks.has_history()
    from trinity_local.incremental_ingest import ingest_recent
    ingest_recent()                 # and that pass does read it
    assert not health_checks.has_history()


def test_a_tracked_file_in_a_pycache_folder_stays_in_the_scratch_copy(tmp_path):
    import subprocess

    from trinity_local.scratch import scratch_copy
    src = tmp_path / "repo"
    (src / "tests/__pycache__").mkdir(parents=True)
    (src / "tests/__pycache__/fixture.txt").write_text("needed")
    subprocess.run(["git", "init", "-q"], cwd=src, check=True)
    subprocess.run(["git", "add", "-A"], cwd=src, check=True)
    (src / "tests/__pycache__/x.pyc").write_bytes(b"old")
    copy = scratch_copy(src, tmp_path / "copy")
    assert [p.name for p in (copy / "tests/__pycache__").iterdir()] == ["fixture.txt"]


def test_a_list_cut_off_before_its_end_is_not_an_empty_one():
    from trinity_local.lens import _list_in
    assert _list_in("Of all {names} none is one.\n[]") == [] and _list_in('{"id": "a"}\n[]') is None
    assert _list_in('{"items": []}') is None and _list_in('so {"items": []') is None
    assert _list_in("[[]]") is None
    assert _list_in("[[]") is None and _list_in("[Summary] nothing here\n[]") == [] == _list_in("[ ]")


def test_a_file_named_like_a_build_folder_is_not_ours_to_delete(tmp_path):
    (tmp_path / "venv.123").write_text("mine")
    (tmp_path / "venv.124").mkdir()
    assert install.not_ours(tmp_path / "venv.123") == "venv.123" and install.not_ours(tmp_path / "venv.124") is None


def test_the_first_run_advice_brings_in_every_lab_it_names(home, signed_in, tmp_path, capsys, monkeypatch):
    """It named two labs that are switched off and its command switched on one."""
    import shlex
    raw = json.loads(resources.files("trinity_local").joinpath("data/config.example.json").read_text())
    raw["providers"]["claude"]["enabled"] = raw["providers"]["codex"]["enabled"] = False
    (tmp_path / "th").mkdir()
    (tmp_path / "th/config.json").write_text(json.dumps(raw))
    said = _status(capsys)
    command = re.search(r"trinity-local (config --set providers\.\S+\.enabled=true.*)", said).group(1).split("   #")[0]
    from trinity_local.main import build_parser
    args = build_parser().parse_args(shlex.split(command))
    assert args.handler(args) == 0
    capsys.readouterr()
    assert "leaves out" not in _status(capsys)


def test_a_gemini_whose_model_is_gone_is_named_beside_a_ready_lab(home, signed_in, tmp_path, capsys, monkeypatch):
    signed_in.clear()
    signed_in.update({"antigravity", "claude"})
    monkeypatch.setattr(setup_check, "agy_listed_models", lambda timeout=30: ["gemini-5-pro-high"])
    said = _status(capsys)
    assert "sign in to a second" not in said and "config --set providers.antigravity.model=gemini-5-pro-high" in said


def test_no_public_page_promises_what_is_not_so():
    """A council and a lens build send text to the labs, and no verdict is weighted by a record of one's choices."""
    root = Path(__file__).resolve().parents[1]
    false = re.compile(r"nothing (?:ever )?uploads|(?:transcripts|prompts)[^.]{0,20} never (?:ever )?(?:leaves? (?:my|your|the|this)|uploaded)|nothing leaves|side with|nothing but categorical", re.I)
    found = {str(p.relative_to(root)): n for p in [root / "README.md", *(root / "docs").rglob("*.html"), *(root / "docs").rglob("*.md"), root / "docs/llms.txt", *(root / "plugins").rglob("*.md")]
             if p.is_file() and not {"articles", "papers"} & set(p.parts) and (n := len(false.findall(" ".join(p.read_text(encoding="utf-8").split()))))}
    assert not found
