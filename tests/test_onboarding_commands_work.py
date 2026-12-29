"""The commands a new user is shown work (coherence review 2026-10-15).

Reproduced on the shipped v1.7.402 wheel in a clean venv: `status` printed none of its
failing checks, and the first-run hint `trinity-local council "<question>"` exited 2.
"""
from __future__ import annotations

import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest


REPO = Path(__file__).resolve().parents[1]


def test_status_names_every_failing_check(monkeypatch, capsys, patch_trinity_home):
    from trinity_local import health_checks
    from trinity_local.commands import status as S
    real = health_checks.run_doctor

    def doctored():
        r = real()
        r.checks.append(health_checks.CheckResult(name="provider:codex", ok=False,
                                                  detail="codex is signed out",
                                                  fix="codex login"))
        return r
    monkeypatch.setattr(S, "run_doctor", doctored)
    S.handle_status(SimpleNamespace(json=False, as_json=False))
    out = capsys.readouterr().out
    assert "✗ codex is signed out" in out and "codex login" in out


def test_the_first_run_hint_is_a_command_that_parses(patch_trinity_home, monkeypatch):
    from trinity_local.commands.status import _first_run_rung
    health = SimpleNamespace(checks=[
        SimpleNamespace(name="lens_built", ok=True, fix="trinity-local lens", detail="lens not built yet"),
        SimpleNamespace(name="provider:claude", ok=True, fix=None, detail=""),
        SimpleNamespace(name="provider:codex", ok=True, fix=None, detail="")])
    skill = Path.home() / ".claude" / "skills" / "trinity" / "SKILL.md"
    for transcripts, has_skill in ((0, True), (24901, True), (0, False)):
        monkeypatch.setattr("trinity_local.commands.status._has_skill", lambda: has_skill)
        rung = _first_run_rung(health, 0, transcripts)
        assert ("/trinity" in rung["fix"]) is has_skill, f"the skill is only named when {skill} is there"
        cmd = rung["fix"].split("# or:", 1)[-1].strip()
        argv = shlex.split(cmd)
        assert argv[:2] == ["trinity-local", "plan"], cmd
        from trinity_local.main import build_parser
        ns = build_parser().parse_args(argv[1:])
        assert ns.task_positional, "the question must reach the parser"


def test_plan_takes_the_question_positionally():
    from trinity_local.main import build_parser
    ns = build_parser().parse_args(["plan", "Ship now or after the migration?"])
    assert ns.task_positional == "Ship now or after the migration?" and ns.task is None
    ns = build_parser().parse_args(["plan", "--task", "x"])
    assert ns.task == "x"


def test_plan_without_a_question_says_how(capsys):
    from trinity_local.commands.council import handle_council_launch
    assert handle_council_launch(SimpleNamespace(task=None, task_positional=None)) == 2
    assert 'trinity-local plan "' in capsys.readouterr().err


def test_update_reruns_the_installer_on_a_uv_install_only(monkeypatch, capsys):
    from trinity_local.commands import update as U
    from trinity_local.facts import INSTALL_COMMAND
    ran = []
    monkeypatch.setattr(U.subprocess, "run", lambda argv, **_: ran.append(argv[-1]) or
                        SimpleNamespace(returncode=0))
    monkeypatch.setattr(U, "_uv_managed", lambda: True)
    monkeypatch.setattr(U, "uv_places", dict)       # the usual ones
    assert U.handle_update(SimpleNamespace(check=True)) == 0 and not ran
    assert INSTALL_COMMAND in capsys.readouterr().out
    assert U.handle_update(SimpleNamespace(check=False)) == 0 and ran == [U._download_then_run(INSTALL_COMMAND)]
    # A clone from the old git installer: nothing runs, and the message names the way forward.
    monkeypatch.setattr(U, "_uv_managed", lambda: False)
    assert U.handle_update(SimpleNamespace(check=False)) == 1 and len(ran) == 1
    assert INSTALL_COMMAND in capsys.readouterr().err


def test_uninstall_removes_the_reflex_blocks_and_nothing_else(tmp_path, monkeypatch, capsys):
    from trinity_local.commands import install as I
    monkeypatch.setattr(I.Path, "home", classmethod(lambda cls: tmp_path))
    (tmp_path / ".claude").mkdir()
    claude_md = tmp_path / ".claude" / "CLAUDE.md"
    claude_md.write_text("# my rules\nkeep me\n", encoding="utf-8")
    I._reflex_one_file(claude_md, remove=False)
    assert I.REFLEX_BEGIN in claude_md.read_text()
    monkeypatch.chdir(tmp_path)
    I.handle_uninstall(SimpleNamespace(yes=True, include_data=False, include_hf_cache=False))
    text = claude_md.read_text()
    assert I.REFLEX_BEGIN not in text and "keep me" in text


def test_plan_prints_the_decision_not_just_paths():
    from trinity_local.commands.council import format_verdict
    outcome = SimpleNamespace(
        routing_label=SimpleNamespace(decision="Ship after the migration.",
                                      flip_condition="If the migration slips past Friday.",
                                      first_check={"look_at": "The migration ticket", "go_on_if": "It is done", "otherwise": "Wait"},
                                      disagreed_claims=[{"claim": "The cache is safe to ship now."}]),
        member_results=[], metadata={"member_failures": [{"provider": "codex", "reason": "quota_exhausted"}]})
    text = format_verdict(outcome)
    for want in ("Ship after the migration.", "If the migration slips", "Look at: The migration ticket", "Otherwise: Wait", "safe to ship now",
                 "codex (quota_exhausted)"):
        assert want in text, want


def test_the_positional_question_reaches_the_council(monkeypatch, patch_trinity_home):
    from trinity_local.commands import council as C
    seen = {}
    monkeypatch.setattr(C, "run_council", lambda **k: seen.update(k) or SimpleNamespace(
        review_path=None, outcome_path=patch_trinity_home / "o.json",
        outcome=SimpleNamespace(council_run_id="council_x", member_results=[], metadata={})))
    monkeypatch.setattr(C, "load_config", lambda config: None)
    C.handle_council_launch(SimpleNamespace(
        task=None, task_positional="Ship now or after the migration?", goal="g", instructions="i",
        context_file=None, project_hint="", members=["claude", "codex"], primary_provider=None,
        cwd=".", config=None, open_browser=False))
    assert seen["bundle"].task_text == "Ship now or after the migration?"


@pytest.mark.parametrize("moved", ["", "UV_TOOL_DIR", "XDG_DATA_HOME"])
@pytest.mark.parametrize("then", ["", "UV_TOOL_DIR", "XDG_DATA_HOME"], ids=lambda t: f"then {t or 'nothing'}")
def test_the_uninstall_command_finds_the_program_from_any_terminal(tmp_path, monkeypatch, moved, then):
    """The command printed is run by a stand-in for uv, which looks where uv looks. `then` is what the terminal has set."""
    from trinity_local.commands import install as I
    home, places = tmp_path / "home", {"UV_TOOL_DIR": tmp_path / "my tools", "XDG_DATA_HOME": tmp_path / "data"}
    usual = home / ".local" / "share" / "uv" / "tools"
    tools = {"": usual, "UV_TOOL_DIR": places["UV_TOOL_DIR"], "XDG_DATA_HOME": places["XDG_DATA_HOME"] / "uv" / "tools"}[moved]
    (tools / "trinity-local").mkdir(parents=True)
    (tools / "trinity-local" / "uv-receipt.toml").write_text("")
    uv = tmp_path / "bin" / "uv"
    uv.parent.mkdir()
    uv.write_text('#!/bin/sh\ntest -d "${UV_TOOL_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/uv/tools}/$3"\n')
    uv.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    for name in places:
        monkeypatch.delenv(name, raising=False)
    if then:
        monkeypatch.setenv(then, str(places[then]))
    monkeypatch.setattr("sys.prefix", str(tools / "trinity-local"))
    said = I._program_uninstall_command()
    assert "uv tool uninstall" in said
    assert subprocess.run(said, shell=True, env={"PATH": f"{uv.parent}:/usr/bin:/bin", "HOME": str(home)}).returncode == 0, said
