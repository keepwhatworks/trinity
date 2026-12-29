"""Tests for the status command."""
from __future__ import annotations

import contextlib
import json
from unittest.mock import patch

import pytest

from trinity_local.commands.status import handle_status


class Args:
    def __init__(self, as_json: bool = False):
        self.as_json = as_json


class TestStatusCommand:
    """Test the status command outputs."""

    def test_status_json_output(self, tmp_path, monkeypatch, capsys):
        """Test status --json produces valid JSON."""
        # Isolate TRINITY_HOME so run_doctor() + signal helpers probe
        # tmp_path instead of the dev machine's real ~/.trinity/. Without
        # this the test took ~4s walking real state (40k+ transcripts);
        # with it the test runs in ~0.3s.
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        with patch("trinity_local.commands.status.trinity_home") as mock_state:
            mock_state.return_value = tmp_path
            mock_state_dir = tmp_path / "test"
            mock_state_dir.mkdir()

            with contextlib.nullcontext():
                with patch(
                    "trinity_local.commands.status.check_all_adapters"
                ) as mock_adapters:
                    from trinity_local.adapters import AdapterStatus

                    mock_adapters.return_value = [
                        AdapterStatus(
                            provider="claude",
                            cli_name="claude",
                            installed=True,
                            version="1.0",
                            transcript_root=None,
                        )
                    ]
                    # (count_actions_by_status mock retired with the action
                    # store, #332 — nullcontext preserves the nesting depth.)
                    with contextlib.nullcontext():
                        args = Args(as_json=True)
                        handle_status(args)

                        captured = capsys.readouterr()
                        output = json.loads(captured.out)
                        assert "trinity_home" in output
                        assert "adapters" in output
                        # drift retired 2026-10-27: outcomes.jsonl had no writer since 2026-05-18
                        assert "drift_alerts" not in output

    def test_status_human_output(self, tmp_path, monkeypatch, capsys):
        """Test status with human-readable output."""
        # Same TRINITY_HOME isolation as the JSON variant — keeps the
        # test from probing real ~/.trinity/ state.
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        with patch("trinity_local.commands.status.trinity_home") as mock_state:
            mock_state.return_value = tmp_path
            mock_state_dir = tmp_path / "test"
            mock_state_dir.mkdir()

            with contextlib.nullcontext():
                with patch(
                    "trinity_local.commands.status.check_all_adapters"
                ) as mock_adapters:
                    from trinity_local.adapters import AdapterStatus

                    mock_adapters.return_value = [
                        AdapterStatus(
                            provider="claude",
                            cli_name="claude",
                            installed=True,
                            version="1.0",
                            transcript_root=None,
                        )
                    ]
                    # (count_actions_by_status mock retired with the action
                    # store, #332 — nullcontext preserves the nesting depth.)
                    with contextlib.nullcontext():
                        args = Args(as_json=False)
                        handle_status(args)

                        captured = capsys.readouterr()
                        assert "Trinity Local — Status" in captured.out
                        assert "Adapters:" in captured.out
                        assert "Drift:" not in captured.out


# (TestActionsSuggestionFraming removed 2026-07-02 with the action store,
# #332 — the "Actions: N suggested" line it guarded no longer exists.)


class TestSoftDegradedSurfacing:
    """#273: a check that PASSES (ok=True) but carries a fix is degraded-but-
    functional. format_human only prints fixes for FAILING checks, and
    the one-line verdict says "green — N/N pass", so without surfacing these
    the gap is silent.
    Status must print the soft-degraded detail + fix right under Health."""

    def _run(self, tmp_path, monkeypatch, capsys, checks):
        from trinity_local.health_checks import DoctorReport
        from trinity_local.commands import status as status_mod
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        with patch.object(status_mod, "run_doctor", lambda: DoctorReport(checks=checks)), \
             patch.object(status_mod, "trinity_home", lambda: tmp_path), \
             patch.object(status_mod, "check_all_adapters", lambda: []):
            handle_status(Args(as_json=False))
        return capsys.readouterr().out

    def test_a_passing_check_with_a_fix_flips_verdict_to_yellow_not_silent_green(
        self, tmp_path, monkeypatch, capsys
    ):
        from trinity_local.health_checks import CheckResult
        out = self._run(tmp_path, monkeypatch, capsys, [
            CheckResult(name="trinity_home_writeable", ok=True, detail="ok"),
            CheckResult(name="provider:claude", ok=True, detail="ready"),
            CheckResult(
                name="council_breadth", ok=True,
                detail="only one lab is signed in",
                fix="codex login",
            ),
        ])
        health_line = out.split("Health:")[1].split("\n")[0]
        # A soft-degraded (ok=True + fix) check must NOT be counted green: the
        # verdict goes yellow and counts the gap, so the header no longer
        # contradicts the ⚠ shown below it. (Was "green — 3/3 checks pass".)
        assert "yellow" in health_line, f"degradation hid under a green verdict: {health_line!r}"
        assert "green — 3/3" not in out, "soft-degraded check still counted as fully green"
        assert "2/3 green" in health_line and "1 optional gap" in health_line, health_line
        # ...and the degradation detail + fix still surface.
        assert "only one lab is signed in" in out and "codex login" in out

    def test_header_gap_count_equals_displayed_warning_count(
        self, tmp_path, monkeypatch, capsys
    ):
        """The core invariant: the "(N optional gaps)" number in the Health
        header must equal the number of ⚠ nudges printed beneath it. Before the
        fix the header counted only FAILED checks while the block printed every
        soft-degraded (ok=True + fix) check — so a home with 3 soft-degraded
        checks read "(0 optional gaps)"/"green" above 3 warnings."""
        import re
        from trinity_local.health_checks import CheckResult
        from trinity_local.commands import status as status_mod
        # This test is about a USED install. On a fresh one the first-run rung
        # collapses the cold-start checks — that case is pinned by the sibling below.
        monkeypatch.setattr(status_mod, "_first_run_rung", lambda *a, **k: None)
        out = self._run(tmp_path, monkeypatch, capsys, [
            CheckResult(name="trinity_home_writeable", ok=True, detail="ok"),
            CheckResult(name="provider:claude", ok=True, detail="ready"),
            CheckResult(name="lens_built", ok=True, detail="lens not built", fix="trinity-local lens"),
            CheckResult(name="core_distilled", ok=True, detail="core not distilled", fix="trinity-local lens"),
            CheckResult(name="council_breadth", ok=True, detail="one lab", fix="codex login"),
        ])
        health_block = out.split("Health:")[1]
        warning_count = health_block.count("⚠")
        m = re.search(r"\((\d+) optional gap", health_block)
        assert m, f"no gap count in header: {health_block!r}"
        header_gaps = int(m.group(1))
        assert header_gaps == warning_count == 3, (
            f"header claims {header_gaps} gaps but {warning_count} ⚠ shown "
            f"(3 soft-degraded checks): {health_block!r}"
        )

    def test_fresh_install_header_counts_only_what_the_rung_leaves_visible(
        self, tmp_path, monkeypatch, capsys
    ):
        """Same invariant on a FRESH home: the first-run rung subsumes lens_built
        and core_distilled, so the header must count the one ⚠ that still
        prints (council_breadth), not the three the doctor reported — and say 'first run'."""
        import re
        from trinity_local.health_checks import CheckResult
        out = self._run(tmp_path, monkeypatch, capsys, [
            CheckResult(name="trinity_home_writeable", ok=True, detail="ok"),
            CheckResult(name="provider:claude", ok=True, detail="ready"),
            CheckResult(name="lens_built", ok=True, detail="lens not built", fix="trinity-local lens"),
            CheckResult(name="core_distilled", ok=True, detail="core not distilled", fix="trinity-local lens"),
            CheckResult(name="council_breadth", ok=True, detail="one lab", fix="codex login"),
        ])
        health_block = out.split("Health:")[1]
        assert "▶ First run" in health_block and "first run" in health_block.split("\n")[0]
        assert "lens not built" not in health_block and "core not distilled" not in health_block
        warning_count = health_block.count("⚠")
        m = re.search(r"\((\d+) optional gap", health_block)
        assert m and int(m.group(1)) == warning_count == 1, health_block

    def test_fully_healthy_install_shows_no_degradation_noise(
        self, tmp_path, monkeypatch, capsys
    ):
        """No soft check has a fix → nothing extra prints under Health."""
        from trinity_local.health_checks import CheckResult
        out = self._run(tmp_path, monkeypatch, capsys, [
            CheckResult(name="trinity_home_writeable", ok=True, detail="ok"),
            CheckResult(name="mcp_available", ok=True, detail="mcp installed"),
        ])
        health_block = out.split("Health:")[1]
        assert "⚠" not in health_block, "healthy install should not show degradation warnings"


def test_status_says_when_the_history_was_last_read(tmp_path, monkeypatch):
    """In June 2026 reading stopped for 13 days and no screen said so."""
    import time

    from trinity_local.commands.status import _lens_lines
    from trinity_local.incremental_ingest import INGEST_SOURCES
    from trinity_local.state_paths import ingest_cursors_path, made
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.delenv("TRINITY_AUTOSCAN_DISABLED")
    assert not any("History:" in line for line in _lens_lines())
    made(ingest_cursors_path().parent)
    for days, due in ((13, True), (0, False)):
        ingest_cursors_path().write_text(json.dumps(
            {s: {"last_mtime": 1.0, "scanned_at": time.time() - days * 86400} for s in INGEST_SOURCES}))
        (line,) = [line for line in _lens_lines() if "History:" in line]
        assert ("reads what is new" in line) is due, line
    monkeypatch.setenv("TRINITY_AUTOSCAN_DISABLED", "1")
    ingest_cursors_path().write_text(json.dumps({s: {"scanned_at": 5.0} for s in INGEST_SOURCES}))
    assert any("switched off (TRINITY_AUTOSCAN_DISABLED)" in line for line in _lens_lines()), "nothing will read it by itself"
    ingest_cursors_path().write_text(json.dumps({s: {"scanned_at": 1e20} for s in INGEST_SOURCES}))
    assert not any("History:" in line for line in _lens_lines()), "a time no calendar has is no time, and no crash"


# ---- what status said that was not so (release sweep of 1.8.0, 2026-12-26) ----------------------

def _json(capsys) -> dict:
    handle_status(Args(as_json=True))
    return json.loads(capsys.readouterr().out)


def test_core_is_renamed_in_the_home_in_use_and_never_deleted(tmp_path, monkeypatch):
    from trinity_local.commands.status import _lens_lines
    home = tmp_path / "my home"
    monkeypatch.setenv("TRINITY_HOME", str(home))
    home.mkdir()
    (home / "core.md").write_text("You decide by cost.\n")
    text = "\n".join(_lens_lines())
    assert f"mv -n '{home}/core.md' '{home}/core.md.old'" in text and "delete" not in text and "~/.trinity" not in text
    (home / "core.md").write_text("")
    assert "core.md" not in "\n".join(_lens_lines()), "an empty one is not what the chairman reads"


def test_with_no_history_nothing_tells_you_to_build_a_lens(tmp_path, monkeypatch, capsys):
    """`lens` refuses there, so the advice came back after it was followed."""
    from trinity_local.commands.status import _lens_lines
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / ".trinity"))
    checks = {c["name"]: c for c in _json(capsys)["health"]["checks"]}
    assert not checks["prompts_seeded"]["fix"] and not checks["lens_built"]["fix"]
    assert "no history" in _lens_lines()[0]
    (tmp_path / ".claude" / "projects" / "p").mkdir(parents=True)
    (tmp_path / ".claude" / "projects" / "p" / "s.jsonl").write_text("{}")
    (tmp_path / ".trinity" / "prompts").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".trinity" / "prompts" / "prompt_nodes.jsonl").write_text("")       # empty, and not the only place to look
    checks = {c["name"]: c for c in _json(capsys)["health"]["checks"]}
    assert checks["prompts_seeded"]["fix"] and checks["lens_built"]["fix"] and "`trinity-local lens`" in _lens_lines()[0]


def test_only_councils_the_user_ran_are_counted(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    out = tmp_path / "council_outcomes"
    out.mkdir()
    (out / "a.json").write_text("not json")
    (out / "b.json").write_text(json.dumps({"metadata": {"mode": "synthesis_only"}}))
    assert _json(capsys)["councils"] == 0
    (out / "c.json").write_text(json.dumps({"metadata": {}}))
    assert _json(capsys)["councils"] == 1


def test_a_prompt_store_that_cannot_be_read_is_a_line_and_not_a_crash(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    (tmp_path / "prompts" / "prompt_nodes.jsonl").mkdir(parents=True)
    row = next(c for c in _json(capsys)["health"]["checks"] if c["name"] == "prompts_seeded")
    assert row["ok"] is False and row["fix"].startswith("chmod")


def _labs(tmp_path, monkeypatch, providers: dict | str, signed_in=("claude", "codex")):
    """Three CLIs on PATH, and a config.json that names some of them."""
    home, bin_ = tmp_path / "h", tmp_path / "h" / ".local" / "bin"       # looked in before Homebrew's (runtime_env)
    for d in (home / ".trinity", home / ".codex", bin_):
        d.mkdir(parents=True)
    for cli in ("claude", "codex", "agy"):
        (bin_ / cli).write_text("#!/bin/sh\necho 9.9.9\n")
        (bin_ / cli).chmod(0o755)
    if "codex" in signed_in:
        (home / ".codex" / "auth.json").write_text('{"tokens": 1}')
    (home / ".claude.json").write_text(json.dumps({"oauthAccount": {"x": 1}} if "claude" in signed_in else {}))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{bin_}:/usr/bin:/bin")
    monkeypatch.setenv("TRINITY_HOME", str(home / ".trinity"))
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_HOME"):
        monkeypatch.delenv(key, raising=False)
    config = tmp_path / "config.json"
    config.write_text(providers if isinstance(providers, str) else json.dumps({"providers": providers}))
    monkeypatch.setenv("TRINITY_CONFIG", str(config))
    from trinity_local import config as C
    monkeypatch.setattr(C, "config_path", lambda explicit=None: config)
    return home, bin_


def _member(cli: str, enabled: bool = True) -> dict:
    return {"type": "codex" if cli == "codex" else "cli", "enabled": enabled, "command": [cli], "args": []}


def test_a_config_that_does_not_load_or_names_no_lab_is_not_ready(tmp_path, monkeypatch):
    from trinity_local import health_checks as H
    _labs(tmp_path, monkeypatch, "{broken")
    assert H.run_doctor().ready_for_council is False
    (tmp_path / "two").mkdir()
    _labs(tmp_path / "two", monkeypatch, {})
    assert H.authed_providers() == [], "a lab config.json leaves out has no member to run"


def test_the_advice_for_a_second_lab_names_the_one_that_is_nearest(tmp_path, monkeypatch):
    """It said "sign in: codex login or claude auth login", to people signed in to both with one turned off."""
    from trinity_local import health_checks as H
    _labs(tmp_path, monkeypatch, {"claude": _member("claude"), "codex": _member("codex", False), "antigravity": _member("agy")})
    assert H.council_reduced_mode_guidance()["fix"].startswith("trinity-local config --set providers.codex.enabled=true")
    (tmp_path / "two").mkdir()
    _labs(tmp_path / "two", monkeypatch, {"claude": _member("claude"), "codex": _member("codex"), "antigravity": _member("agy")}, ("codex",))
    assert H.council_reduced_mode_guidance()["fix"] == "claude auth login"


def test_the_configured_command_is_what_has_to_be_there(tmp_path, monkeypatch):
    from trinity_local import health_checks as H
    home, bin_ = _labs(tmp_path, monkeypatch, {"claude": _member(str(tmp_path / "wrap" / "my-claude"))})
    (bin_ / "claude").unlink()
    assert H.authed_providers() == []
    (tmp_path / "wrap").mkdir()
    (tmp_path / "wrap" / "my-claude").write_text("#!/bin/sh\necho 1.0\n")
    (tmp_path / "wrap" / "my-claude").chmod(0o755)
    assert H.authed_providers() == ["claude"]


def test_a_cli_that_does_not_print_its_version_is_not_counted_ready(tmp_path, monkeypatch, capsys):
    from trinity_local import adapters
    home, bin_ = _labs(tmp_path, monkeypatch, {"claude": _member("claude"), "codex": _member("codex")})
    assert _json(capsys)["adapters"]["ready"] == 2
    (bin_ / "codex").write_text("#!/bin/sh\nexit 1\n")
    adapters._ASKED.clear()
    said = _json(capsys)
    assert said["adapters"]["ready"] == 1
    # Turned off as well: enabling it gets no second lab, so nothing advises that.
    off = json.dumps({"providers": {"claude": _member("claude"), "codex": {**_member("codex"), "enabled": False}}})
    (tmp_path / "config.json").write_text(off)
    assert "enabled=true" not in json.dumps(_json(capsys))
    (bin_ / "codex").write_text("#!/bin/sh\necho 9.9.9\n")
    adapters._ASKED.clear()
    assert "providers.codex.enabled=true" in json.dumps(_json(capsys))


def test_advice_repairs_the_config_that_was_named(tmp_path, monkeypatch):
    from trinity_local import config as C
    from trinity_local import health_checks as H
    bad = tmp_path / "my config.json"
    bad.write_text("{broken")
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(C, "_CHOSEN", str(bad))
    monkeypatch.setattr(C, "load_config", lambda required=False: json.loads(bad.read_text()))
    assert H._check_config().fix.startswith(f"trinity-local --config '{bad}' config --init")


def test_a_folder_of_the_users_own_is_never_offered_for_deletion(tmp_path, monkeypatch):
    """TRINITY_HOME may be a shared folder. Its cache/ and models/ were offered to `rm -rf`."""
    from trinity_local.health_checks import _check_retired_dirs_reclaimable
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "shared"))
    for name in ("models/personal.dat", "cache/embeddings.jsonl", "cache/mine.txt", "task_sync/task_a.json", "evals/eval_1.json"):
        path = tmp_path / "shared" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    row = _check_retired_dirs_reclaimable()
    assert row.fix == f"rm -rf {tmp_path}/shared/task_sync"
    assert all(f"{n}/ " in row.detail for n in ("models", "cache", "evals")), "what is there is still named"


# ── the sweep of 1.8.1 (2026-12-28) ─────────────────────────────────────────

@pytest.mark.parametrize("vacuous, said", [(0, False), (2, True)])
def test_the_verify_line_explains_only_tests_it_counts(vacuous, said):
    from trinity_local.commands.status import verify_line
    line = verify_line({"vacuous": vacuous, "measured_tests": 3, "runs": 1})
    assert f"{vacuous} of 3 green tests" in line and ("do not show what it changed" in line) == said and ("true before it too" in line) == said


def test_the_first_run_does_not_hide_a_store_that_cannot_be_read(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    from trinity_local.commands.status import handle_status
    home, _ = _labs(tmp_path, monkeypatch, {"claude": _member("claude"), "codex": _member("codex")})
    (home / ".trinity" / "prompts" / "prompt_nodes.jsonl").mkdir(parents=True)
    handle_status(SimpleNamespace(as_json=False))
    out = capsys.readouterr().out
    assert "First run" in out and "the store of your prompts cannot be read" in out and "1 gap" in out or "failing" in out


def test_the_first_run_names_labs_that_only_the_settings_leave_out(tmp_path, monkeypatch, capsys):
    """"Sign in to a second", to people signed in to all of them."""
    _labs(tmp_path, monkeypatch, {"claude": _member("claude")})
    rung = _json(capsys)["first_run"]
    assert "no entry for codex" in rung["detail"] and "sign in" not in rung["detail"] and rung["fix"].startswith("trinity-local install --check")
    from pathlib import Path

    from trinity_local import setup_check
    monkeypatch.setattr(setup_check, "agy_listed_models", lambda: [])
    note, = [n for m in setup_check.run_check()["members"] if m["provider"] == "codex" for n in m["notes"] if "names no codex member" in n]
    assert Path(note.split("; ")[1].removesuffix(" has an entry to copy")).is_file(), "and there it says where one is"
    (tmp_path / "two").mkdir()
    _labs(tmp_path / "two", monkeypatch, {"claude": _member("claude")}, ("claude",))
    assert "sign in to a second" in _json(capsys)["first_run"]["detail"]


@pytest.mark.parametrize("said, ok", [("0\n", True), ("warning: repository moved\n0\n", True), ("3\n", False), ("oops\n", True), ("", True)])
def test_what_git_adds_to_its_count_is_no_crash(tmp_path, monkeypatch, said, ok):
    from types import SimpleNamespace

    from trinity_local import config, health_checks as H, runtime_env
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(config, "project_root", lambda: tmp_path)
    monkeypatch.setattr(runtime_env, "run_with_runtime_env", lambda *a, **k: SimpleNamespace(returncode=0, stdout=said))
    row = H._check_running_checkout()
    assert row.ok is ok and (ok or "3 commits behind" in row.detail)


def test_the_advice_reads_the_transcripts_first_where_nothing_reads_them_by_itself(tmp_path, monkeypatch):
    from trinity_local import health_checks as H
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.setattr(H, "has_history", lambda: True)
    monkeypatch.setenv("TRINITY_AUTOSCAN_DISABLED", "1")
    assert H._check_prompts_seeded().fix.startswith("trinity-local ingest-recent && trinity-local lens ")
    monkeypatch.setenv("TRINITY_AUTOSCAN_DISABLED", "0")
    assert H._check_prompts_seeded().fix.startswith("trinity-local lens ")
