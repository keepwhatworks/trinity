"""Advice-closure guards — a warning's recommended fix must be able to CLEAR it.

THE AUDIT CLASS (named 2026-07-04, two live instances found within 24h):
a staleness/health warning recommends a command, but the command's writers
don't touch the signal the checker reads — so the warning survives its own
advice forever, and the user learns to distrust the product's self-reports.

Instance 1 (fixed 2026-07-03): `status` said "corpus stale — run
`trinity-local ingest-recent`", but the checker read ONLY the background
stale-pass marker, which the CLI never writes. Guard:
tests/test_stale_pass.py::test_cli_ingest_cursors_clear_stale_without_marker.

Instance 3 (pre-empted 2026-07-31): per-source ingest staleness computed from
the cursor's `last_mtime`. That field is a content watermark and the scan
boundary is inclusive, so a source whose newest file is old and fully drained
pins it forever — the live `gemini` source read "86.5 days behind" while being
perfectly current, and `trinity-local ingest-recent` could not move it by a
second. The guards below pin the clearable clock (`source_scan_ages`) as the one
a freshness surface may read.

When you add a NEW staleness warning with a `fix=` command, add its closure
test here.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest


def _age(path, days: float) -> None:
    past = time.time() - days * 86400
    os.utime(path, (past, past))


class TestIngestSourceFreshnessAdviceClosure:
    """Instance 3. Whichever number a future surface reports for "how far behind
    is this source", running the advised command must move it."""

    def _pinned_home(self, tmp_path, monkeypatch):
        """A source whose only transcript is old and already fully ingested."""
        home = tmp_path / "home"
        (home / ".claude" / "projects" / "proj").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("TRINITY_HOME", str(home / ".trinity"))
        sess = home / ".claude" / "projects" / "proj" / "s1.jsonl"
        sess.write_text(
            json.dumps({"type": "user", "sessionId": "s1",
                        "timestamp": "2026-05-06T13:48:00Z",
                        "message": {"role": "user", "content": "an old prompt"}}) + "\n",
            encoding="utf-8",
        )
        _age(sess, 86.5)
        return home


    def test_the_unclearable_number_is_still_unclearable(self, tmp_path, monkeypatch):
        """The negative half, and the reason the separate clock exists: no
        amount of running the fix moves `last_mtime`, because the content did
        not change. Anyone tempted to report that field as freshness is
        reporting something their own advice cannot fix."""
        from types import SimpleNamespace
        from trinity_local.commands.watch import handle_ingest_recent
        from trinity_local.state_paths import ingest_cursors_path

        self._pinned_home(tmp_path, monkeypatch)
        for _ in range(3):
            handle_ingest_recent(SimpleNamespace(sources=["claude"], deadline=10.0))
        entry = json.loads(ingest_cursors_path().read_text(encoding="utf-8"))["claude"]
        assert time.time() - entry["last_mtime"] > 80 * 86400, (
            "if the watermark now advances past a drained boundary file, re-check "
            "that equal-mtime siblings can still be picked up before relaxing this"
        )

    def test_no_surface_derives_freshness_from_the_watermark(self):
        """Ratchet. `last_mtime` is a content watermark; only the ingest engine
        may touch it. A freshness surface reads source_scan_ages() instead."""
        src = Path(__file__).resolve().parent.parent / "src" / "trinity_local"
        allowed = {"incremental_ingest.py"}
        offenders = sorted(
            str(p.relative_to(src)) for p in src.rglob("*.py")
            if p.name not in allowed
            and "last_mtime" in p.read_text(encoding="utf-8", errors="replace")
        )
        assert not offenders, (
            "these modules read/write the ingest watermark `last_mtime`: "
            f"{offenders}. It cannot move past a fully-drained boundary file, so "
            "a staleness number derived from it can never be cleared by "
            "`trinity-local ingest-recent`. Use "
            "incremental_ingest.source_scan_ages()."
        )


def _run_fix(fix: str) -> int:
    """Run a check's fix string through the real CLI parser and handler."""
    import shlex

    from trinity_local.main import build_parser
    argv = shlex.split(fix.split("#", 1)[0])
    assert argv[0] == "trinity-local", f"the fix is not a command: {fix!r}"
    args = build_parser().parse_args(argv[1:])
    return args.handler(args)


class TestConfigLoadableAdviceClosure:
    """Instance 4 (fixed 2026-10-26): a config.json that failed to load said
    "run `trinity-local install-mcp` # rewrites a default config". install-mcp
    writes the harnesses' MCP configs, never Trinity's own, and `config --init`
    refused any file that existed, so a hand-edit that broke the JSON had no
    command that cleared it. These run the check's own fix string through the
    real CLI parser, so rewording the advice into something that does not work
    goes red here."""

    _run_fix = staticmethod(_run_fix)

    @staticmethod
    def _home(tmp_path, monkeypatch):
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        return tmp_path / "config.json"

    def _assert_fix_clears(self, cfg_path, bad: str):
        from trinity_local.health_checks import _check_config
        cfg_path.write_text(bad, encoding="utf-8")
        before = _check_config()
        assert not before.ok and before.fix, before
        assert self._run_fix(before.fix) == 0
        after = _check_config()
        assert after.ok, f"{before.fix!r} did not clear the warning: {after.detail}"
        assert (cfg_path.parent / "config.json.broken").read_text(encoding="utf-8") == bad, (
            "the repair must keep the user's broken file, not overwrite it")

    def test_broken_json_is_cleared_by_its_own_fix(self, tmp_path, monkeypatch):
        self._assert_fix_clears(self._home(tmp_path, monkeypatch), '{"providers": {')

    def test_json_of_the_wrong_shape_is_cleared_by_its_own_fix(self, tmp_path, monkeypatch):
        self._assert_fix_clears(self._home(tmp_path, monkeypatch), '{"max_turns": 4}')

    def test_a_second_repair_keeps_the_first_broken_file(self, tmp_path, monkeypatch):
        cfg_path = self._home(tmp_path, monkeypatch)
        self._assert_fix_clears(cfg_path, "{first")
        cfg_path.write_text("{second", encoding="utf-8")
        assert self._run_fix("trinity-local config --init") == 0
        assert (tmp_path / "config.json.broken").read_text(encoding="utf-8") == "{first"
        assert (tmp_path / "config.json.broken.2").read_text(encoding="utf-8") == "{second"

    def test_all_providers_off_is_cleared_by_its_own_fix(self, tmp_path, monkeypatch):
        from trinity_local.health_checks import _check_config
        cfg_path = self._home(tmp_path, monkeypatch)
        assert self._run_fix("trinity-local config --init") == 0
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        for provider in raw["providers"].values():
            provider["enabled"] = False
        cfg_path.write_text(json.dumps(raw), encoding="utf-8")
        before = _check_config()
        assert not before.ok and before.fix.startswith("trinity-local config --set"), before
        assert self._run_fix(before.fix) == 0
        assert _check_config().ok

    def test_init_still_leaves_a_working_config_alone(self, tmp_path, monkeypatch):
        cfg_path = self._home(tmp_path, monkeypatch)
        assert self._run_fix("trinity-local config --init") == 0
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        raw["max_turns"] = 7
        cfg_path.write_text(json.dumps(raw), encoding="utf-8")
        assert self._run_fix("trinity-local config --init") == 0
        assert json.loads(cfg_path.read_text(encoding="utf-8"))["max_turns"] == 7
        assert not (tmp_path / "config.json.broken").exists()


def test_building_the_lens_clears_the_three_rows_that_ask_for_it(tmp_path, monkeypatch):
    """`status` tells a new install to run `trinity-local lens` for _check_prompts_seeded, then _check_lens_built and
    _check_core_distilled. One run of that command, over transcripts on disk, clears all three. The models are faked."""
    from tests.test_lens import ANSWER, Model
    from trinity_local import health_checks as H
    from trinity_local import lens
    from trinity_local.state_paths import core_path, lens_path, made
    home = tmp_path / "home"
    project = home / ".claude" / "projects" / "p"
    project.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TRINITY_HOME", str(home / ".trinity"))
    monkeypatch.delenv("TRINITY_AUTOSCAN_DISABLED")
    monkeypatch.setattr(lens, "_ask", Model())
    for c in range(3):
        said = [("user", f"Compare the caching designs for service number {c} and pick one"), ("assistant", ANSWER),
                ("user", f"no, reframe it around what service {c} costs us each month"), ("assistant", ANSWER)]
        (project / f"s{c}.jsonl").write_text("".join(json.dumps(
            {"type": who, "sessionId": f"s{c}", "timestamp": f"2026-0{c + 1}-01T10:0{i}:00Z",
             "message": {"role": who, "content": text}}) + "\n" for i, (who, text) in enumerate(said)), encoding="utf-8")

    assert not H._check_core_distilled().fix, "with no lens there is nothing to distil"
    made(lens_path().parent)
    lens_path().write_text("# Your lens\n", encoding="utf-8")
    assert H._check_lens_built().fix, "a file with no trade-off in it is not a lens"
    fixes = {H._check_prompts_seeded().fix, H._check_lens_built().fix}
    assert {" ".join(fix.split("#")[0].split()) for fix in fixes} == {"trinity-local lens"}
    assert _run_fix(fixes.pop()) == 0
    assert not (H._check_prompts_seeded().fix or H._check_lens_built().fix or H._check_core_distilled().fix)

    core_path().write_text(" \n", encoding="utf-8")
    assert _run_fix(H._check_core_distilled().fix) == 0 and H._check_core_distilled().fix == ""


# A directory name a shell would act on if the advice left it unquoted or in double quotes.
HOSTILE = "tri $(touch PWNED) `touch PWNED2` x"


def _paste(fix: str, cwd: Path) -> None:
    """Run a check's shell advice the way a user does: pasted into sh."""
    import subprocess

    subprocess.run(["sh", "-c", fix], cwd=cwd, check=True)


class TestRetiredDirsAdviceClosure:
    """retired_dirs_reclaimable advises `rm -rf` on the directories it lists. Until
    2026-10-26 it put each path in double quotes, where a shell still runs $(...) and
    backticks: from a TRINITY_HOME of that shape the pasted advice ran a command, and the
    rewritten path sent the rm to a different directory. This pastes the fix into sh and
    checks the warning clears, nothing else ran, and the rm reached only what it listed."""

    def test_rm_fix_clears_it_and_runs_nothing_else(self, tmp_path, monkeypatch):
        import re

        from trinity_local.health_checks import _check_retired_dirs_reclaimable
        home = tmp_path / HOSTILE / "trinity"
        for name in ("cache", "task_sync", "prompts"):
            (home / name).mkdir(parents=True)
            (home / name / ({"cache": "embeddings.jsonl", "task_sync": "task_1.json"}.get(name, "f.json"))).write_text("{}")
        # Where a double-quoted path lands once the shell has expanded $(...) and `...` to nothing.
        decoy = tmp_path / re.sub(r"\$\([^)]*\)|`[^`]*`", "", HOSTILE) / "trinity" / "cache"
        decoy.mkdir(parents=True)
        (decoy / "keep.txt").write_text("not on the list")
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        monkeypatch.setenv("TRINITY_HOME", str(home))

        before = _check_retired_dirs_reclaimable()
        assert before.fix and before.fix.startswith("rm -rf "), before
        _paste(before.fix, cwd)
        assert sorted(p.name for p in cwd.iterdir()) == [], "the pasted advice ran a command"
        assert (decoy / "keep.txt").exists(), "the rm reached a directory it did not list"
        assert (home / "prompts" / "f.json").exists()
        after = _check_retired_dirs_reclaimable()
        assert not after.fix and after.detail == "no retired-feature directories holding disk", after


class TestTrinityHomeAdviceClosure:
    """trinity_home_writeable advises `chmod u+rwx` on the home it could not write. The path
    went in bare, so a home with a space split into several arguments and one carrying
    $(...) ran it. This makes the home read-only, pastes the fix into sh, and checks the
    warning clears and nothing else ran."""

    def test_chmod_fix_clears_it(self, tmp_path, monkeypatch):
        import os

        import pytest

        from trinity_local.health_checks import _check_trinity_home
        if os.geteuid() == 0:
            pytest.skip("root writes through a read-only mode bit")
        home = tmp_path / HOSTILE / "trinity"
        home.mkdir(parents=True)
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        monkeypatch.setenv("TRINITY_HOME", str(home))
        home.chmod(0o500)
        try:
            before = _check_trinity_home()
            assert not before.ok and before.fix, before
            _paste(before.fix, cwd)
            assert sorted(p.name for p in cwd.iterdir()) == [], "the pasted advice ran a command"
            after = _check_trinity_home()
            assert after.ok, after
        finally:
            home.chmod(0o700)


class TestRunningCheckoutAdviceClosure:
    """running_checkout (amd_0752, 2026-11-09): the checkout Trinity RUNS from is behind origin/main.
    Its fix pulls that checkout, run here in a shell against real git."""

    @staticmethod
    def _git(*args, cwd):
        import subprocess
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)

    def _running(self, tmp_path, monkeypatch, where="home/projects/my trinity"):
        import shutil
        import sys

        import pytest
        import trinity_local.config as config_mod
        if shutil.which("git") is None:
            pytest.skip("git not available")
        origin, work, running = tmp_path / "origin.git", tmp_path / "work", tmp_path / where
        self._git("init", "-q", "--bare", "--initial-branch=main", str(origin), cwd=tmp_path)
        self._git("clone", "-q", str(origin), str(work), cwd=tmp_path)
        self._git("config", "user.email", "t@t.co", cwd=work)
        self._git("config", "user.name", "t", cwd=work)
        for msg in ("base", "fix 1", "fix 2"):
            (work / "f.txt").write_text(msg)
            self._git("add", "f.txt", cwd=work)
            self._git("commit", "-q", "-m", msg, cwd=work)
        self._git("push", "-q", "origin", "HEAD:main", cwd=work)
        running.parent.mkdir(parents=True)
        self._git("clone", "-q", "--branch", "main", str(origin), str(running), cwd=tmp_path)
        self._git("reset", "-q", "--hard", "HEAD~2", cwd=running)      # behind by the two fixes
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "trinity"))
        monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))     # not a uv install, whatever runs the tests
        monkeypatch.setattr(config_mod, "project_root", lambda: running)
        return running

    def test_its_fix_clears_it(self, tmp_path, monkeypatch):
        """MUTATION: point the fix at another checkout and the warning stays."""
        from trinity_local.health_checks import _check_running_checkout
        running = self._running(tmp_path, monkeypatch)
        before = _check_running_checkout()
        assert not before.ok and "2 commits behind" in before.detail and str(running) in before.detail, before
        _paste(before.fix, tmp_path)
        after = _check_running_checkout()
        assert after.ok and "up to date" in after.detail, after

    def test_it_clears_on_a_branch_that_follows_another_one(self, tmp_path, monkeypatch):
        """The line compares with origin/main. A plain pull follows the branch's own upstream, said "up to date" and
        left the warning (sweep of 2026-12-26). MUTATION: drop `origin main` from the fix."""
        from trinity_local.health_checks import _check_running_checkout
        running = self._running(tmp_path, monkeypatch)
        self._git("push", "-q", "origin", "HEAD:release", cwd=running)
        self._git("checkout", "-q", "-B", "release", "--track", "origin/release", cwd=running)
        _paste(_check_running_checkout().fix, tmp_path)
        assert _check_running_checkout().ok

    def test_a_clone_from_the_old_installer_is_sent_to_the_new_one(self, tmp_path, monkeypatch):
        """`update` no longer pulls ~/.trinity/code, so that clone is named even when it is current, and
        the installer clears it: what it installs is a uv tool, not a checkout."""
        import sys

        from trinity_local.facts import INSTALL_COMMAND
        from trinity_local.health_checks import _check_running_checkout
        running = self._running(tmp_path, monkeypatch, where="home/.trinity/code")
        self._git("pull", "-q", "--ff-only", cwd=running)
        before = _check_running_checkout()
        assert not before.ok and before.fix == INSTALL_COMMAND, before
        tool = tmp_path / "uv-tool"
        tool.mkdir()
        (tool / "uv-receipt.toml").write_text("")
        monkeypatch.setattr(sys, "prefix", str(tool))
        assert _check_running_checkout().ok

    def test_the_git_call_cannot_fetch_or_prompt(self, tmp_path, monkeypatch):
        """Security pass, 2026-11-23: in a partial clone `rev-list` can lazily fetch a missing object,
        reaching the network with this process's credentials. MUTATION: drop the env and this reds."""
        from trinity_local import children
        from trinity_local.health_checks import _check_running_checkout
        self._running(tmp_path, monkeypatch)
        seen = []
        real = children.run

        def spy(cmd, *a, **k):
            if list(cmd[:2]) == ["git", "rev-list"]:
                seen.append(k.get("env") or {})
            return real(cmd, *a, **k)
        monkeypatch.setattr(children, "run", spy)
        assert not _check_running_checkout().ok          # it still reads the cached refs
        assert seen and seen[0].get("GIT_NO_LAZY_FETCH") == "1" and seen[0].get("GIT_TERMINAL_PROMPT") == "0"

    def test_a_linked_worktree_is_not_what_the_servers_run(self, tmp_path, monkeypatch):
        """MUTATION: drop the worktree skip and a feature branch reads as a stale server."""
        from trinity_local.health_checks import _check_running_checkout
        running = self._running(tmp_path, monkeypatch)
        wt = tmp_path / "wt"
        self._git("worktree", "add", "-q", "-b", "feature", str(wt), cwd=running)
        import trinity_local.config as config_mod
        monkeypatch.setattr(config_mod, "project_root", lambda: wt)
        result = _check_running_checkout()
        assert result.ok and "linked worktree" in result.detail, result

    def test_no_checkout_passes(self, tmp_path, monkeypatch):
        from trinity_local.health_checks import _check_running_checkout
        import trinity_local.config as config_mod
        monkeypatch.setattr(config_mod, "project_root", lambda: tmp_path)
        assert _check_running_checkout().ok


def test_a_cli_that_does_not_start_is_not_ready_until_it_does(tmp_path, monkeypatch):
    """`status` called it ready beside a line that said it does not start, and advised the check that had just failed.
    The advice installs it again, which is what makes it start (health_checks._check_provider)."""
    from trinity_local import adapters, health_checks as h, runtime_env
    program = tmp_path / "codex"
    monkeypatch.setattr(runtime_env, "which_on_runtime_path", lambda name: str(program))
    monkeypatch.setenv("OPENAI_API_KEY", "x")

    def row(script):
        program.write_text(f"#!/bin/sh\n{script}\n")
        program.chmod(0o755)
        adapters._ASKED.clear()
        return h._check_provider("codex", str(program))
    before = row("exit 1")
    assert not before.ok and "--version` failed" in before.detail and before.fix.startswith("npm install -g @openai/codex")
    assert row("echo codex-cli 1.2.3").ok


def test_a_gemini_that_agy_no_longer_serves_is_not_ready_until_another_is_set(tmp_path, monkeypatch):
    """health_checks._provider_checks: on 2026-12-27 `status` called a member ready whose model Google had taken out."""
    from trinity_local import health_checks, setup_check
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.setattr(health_checks, "_check_provider", lambda p, cli: health_checks.CheckResult(name=f"provider:{p}", ok=True))
    setup_check.ensure_new_user_config(listed=["gemini-3.8-flash-high"])

    def row(*listed):
        monkeypatch.setattr(setup_check, "agy_listed_models", lambda timeout=0: list(listed))
        return next(c for c in health_checks._provider_checks() if c.name == "provider:antigravity")
    assert row("gemini-3.8-flash-high", "gemini-4-neon-xhigh").ok and row().ok, "still served, or agy gave no list"
    gone = row("gemini-4-neon-high", "gemini-4-neon-xhigh")
    assert not gone.ok and "no longer serves gemini-3.8-flash-high" in gone.detail
    assert _run_fix(gone.fix) == 0
    assert row("gemini-4-neon-high", "gemini-4-neon-xhigh").ok


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="modes")
@pytest.mark.parametrize("name", ["core.md", "memories/lens.md"])
def test_a_lens_file_that_is_closed_is_said_and_its_fix_opens_it(tmp_path, monkeypatch, name):
    """health_checks._closed. `status` called it missing, and the lens it said to build deleted it."""
    from trinity_local.health_checks import _check_core_distilled, _check_lens_built
    home = tmp_path / HOSTILE
    monkeypatch.setenv("TRINITY_HOME", str(home))
    (home / "memories").mkdir(parents=True)
    path = home / name
    path.write_text("my own words")
    path.chmod(0)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    row = (_check_core_distilled if name == "core.md" else _check_lens_built)()
    assert not row.ok and "cannot be read" in row.detail and str(path) in row.detail
    _paste(row.fix, cwd)
    assert (_check_core_distilled if name == "core.md" else _check_lens_built)().ok and path.read_text() == "my own words" and not list(cwd.iterdir())
