"""What Gemini's read of the commands and the long-running state of 1.8.0 found that was still true (2026-12-27)."""
from __future__ import annotations

import asyncio
import gc
import json
import multiprocessing
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from trinity_local import (council_status, lens, mcp_features, mcp_server, provider_quota, providers, telemetry, verify)
from trinity_local.commands import config_cmd, install
from trinity_local.state_paths import made
from trinity_local.utils import file_lock

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "th"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return tmp_path / "th"


# ── settings and data ────────────────────────────────────────────────────────

@pytest.mark.parametrize("settings_there_at_the_start", [True, False])
def test_an_opt_out_holds_in_a_running_server_after_the_data_is_deleted(home, settings_there_at_the_start):
    import shutil
    if settings_there_at_the_start:
        telemetry.enable_telemetry()
    telemetry.remember_settings()                   # the server starts
    known = dict(telemetry._READ)
    telemetry.disable_telemetry()                   # in another process: this one is told nothing
    telemetry._READ.clear()
    telemetry._READ.update(known)
    shutil.rmtree(home)
    assert telemetry.load_telemetry_settings().sharing_enabled is False


def _as_another_process(monkeypatch, what, at):
    """`what` in a process that has read no settings yet, at another moment."""
    mine = dict(telemetry._READ)
    telemetry._READ.clear()
    with monkeypatch.context() as m:
        m.setattr(telemetry, "now_iso", lambda: at)
        what()
    telemetry._READ.clear()
    telemetry._READ.update(mine)


@pytest.mark.parametrize("sharing_was_off", [True, False])
def test_an_opt_out_holds_in_a_running_server_when_another_starts_after_the_deletion(home, monkeypatch, sharing_was_off):
    """The new server writes a settings file of its own, with sharing on. MUTATION: forget which file was read."""
    import shutil
    telemetry._READ.clear()
    telemetry.remember_settings()
    assert telemetry.sends_events()
    if sharing_was_off:
        _as_another_process(monkeypatch, telemetry.disable_telemetry, "2026-12-27T10:00:00+00:00")
    shutil.rmtree(home)
    _as_another_process(monkeypatch, telemetry.remember_settings, "2026-12-27T11:00:00+00:00")
    assert telemetry.telemetry_settings_path().exists() and not telemetry.sends_events()


def test_an_opt_out_holds_in_a_server_that_could_not_read_the_settings_at_its_start(home, monkeypatch):
    import shutil
    telemetry._READ.clear()
    made(telemetry.telemetry_settings_dir())
    telemetry.telemetry_settings_path().write_text("{not json")
    telemetry.remember_settings()
    assert telemetry.telemetry_settings_path().read_text() == "{not json", "a file it cannot read is the user's to mend"
    _as_another_process(monkeypatch, telemetry.disable_telemetry, "2026-12-27T10:00:00+00:00")
    shutil.rmtree(home)
    _as_another_process(monkeypatch, telemetry.remember_settings, "2026-12-27T11:00:00+00:00")
    assert not telemetry.sends_events()


def test_what_another_process_changes_in_the_same_settings_is_followed(home, monkeypatch):
    telemetry._READ.clear()
    telemetry.save_telemetry_settings(telemetry.TelemetrySettings(share_install_id="share_1"))
    old = json.loads(telemetry.telemetry_settings_path().read_text())
    old.pop("made_at", None)                        # as 1.7.408 wrote it
    telemetry.telemetry_settings_path().write_text(json.dumps(old))
    telemetry._READ.clear()
    telemetry.load_telemetry_settings()             # two servers read it before either gives it a date
    _as_another_process(monkeypatch, telemetry.remember_settings, "2026-12-27T10:00:00+00:00")
    telemetry.remember_settings()
    assert telemetry.sends_events()
    for change, sends in ((telemetry.disable_telemetry, False), (telemetry.enable_telemetry, True), (telemetry.reset_share_install_id, True)):
        _as_another_process(monkeypatch, change, "2026-12-27T11:00:00+00:00")
        assert telemetry.sends_events() is sends, change.__name__


def test_a_server_that_starts_first_remembers_the_settings_it_began_with(home):
    telemetry._READ.clear()
    telemetry.remember_settings()
    assert telemetry.telemetry_settings_path() in telemetry._READ, "a deleted opt-out would read as a new install"
    assert telemetry.load_telemetry_settings().sharing_enabled is True, "a new install starts with sharing on"


def test_an_opt_out_file_alone_is_remembered(home):
    telemetry._READ.clear()
    made(telemetry.telemetry_settings_dir())
    telemetry._opt_out_path().write_text("")
    assert telemetry.load_telemetry_settings().sharing_enabled is False
    telemetry._opt_out_path().unlink()
    assert telemetry.load_telemetry_settings().sharing_enabled is False


def test_uninstall_knows_what_only_verify_wrote(home):
    (home / "settings" / "trusted_guards").mkdir(parents=True)
    (home / "prompts").mkdir()
    (home / "prompts" / "stale_pass.lock").write_text("")
    assert install._not_ours_to_delete(home) is None
    (home / "settings" / "trusted_guards").rmdir()
    (home / "settings" / "mine.txt").write_text("the user's")
    assert "settings" in install._not_ours_to_delete(home)


def _forget(repo, th):
    os.environ["TRINITY_HOME"] = th
    verify._old_approvals(repo, forget=True)


@pytest.mark.skipif(sys.platform == "win32", reason="no file lock there")
def test_two_repositories_approved_at_once_both_leave_the_old_file(home):
    path = made(telemetry.telemetry_settings_dir()) / "trusted_guards.json"
    path.write_text(json.dumps({"/a": {"x": ["g"]}, "/b": {"y": ["g"]}}))
    other = multiprocessing.get_context("spawn").Process(target=_forget, args=("/a", str(home)))
    with file_lock(path.with_suffix(".lock")) as held:
        assert held
        other.start()
        time.sleep(1.5)
        assert "/a" in json.loads(path.read_text()), "it wrote while another process was writing"
        path.write_text(json.dumps({"/a": {"x": ["g"]}}))
    other.join(20)
    assert json.loads(path.read_text()) == {}


def test_a_change_beside_another_is_tried_again(home, monkeypatch):
    home.mkdir()
    path = home / "config.json"
    path.write_text(json.dumps({"providers": {"claude": {"type": "cli", "command": ["claude"], "model": "v1"}}}))
    read, once = config_cmd._read_user_file, iter([1])

    def and_someone_writes_once(p):
        got = read(p)
        if next(once, None):
            path.write_text(path.read_text().replace("v1", "v2"))
        return got
    monkeypatch.setattr(config_cmd, "_read_user_file", and_someone_writes_once)
    config_cmd.change_settings(path, ["providers.claude.effort=high"])
    kept = json.loads(path.read_text())["providers"]["claude"]
    assert (kept["model"], kept["effort"]) == ("v2", "high")


def test_a_refused_change_leaves_the_backup_alone(home, monkeypatch):
    home.mkdir()
    path = home / "config.json"

    def config_with(model):
        return json.dumps({"providers": {"claude": {"type": "cli", "command": ["claude"], "model": model}}})
    path.write_text(config_with("v1"))
    path.with_suffix(".json.bak").write_text("v0")
    read, writes = config_cmd._read_user_file, iter(range(100))

    def and_then_someone_writes(p):
        got = read(p)
        path.write_text(config_with(f"someone's {next(writes)}"))
        return got
    monkeypatch.setattr(config_cmd, "_read_user_file", and_then_someone_writes)
    with pytest.raises(ValueError, match="changed while"):
        config_cmd.change_settings(path, ["providers.claude.model=v3"])
    path.write_text(config_with("v2"))
    assert path.with_suffix(".json.bak").read_text() == "v0"
    assert sorted(p.name for p in home.iterdir()) == ["config.json", "config.json.bak"]
    path.with_suffix(".json.bak.new").write_text("the user's")
    monkeypatch.setattr(config_cmd, "_read_user_file", read)
    config_cmd.change_settings(path, ["providers.claude.model=v3"])
    assert '"v2"' in path.with_suffix(".json.bak").read_text() and '"v3"' in path.read_text()
    assert path.with_suffix(".json.bak.new").read_text() == "the user's" and len(list(home.iterdir())) == 3


def test_a_skill_link_that_leads_nowhere_is_replaced_and_removed(home, capsys):
    link = Path.home() / ".claude" / "skills" / "trinity"
    link.parent.mkdir(parents=True)
    link.symlink_to(Path.home() / ".trinity" / "code" / "skills" / "trinity")
    install._remove_trinity_skill(plan := [], dry_run=False)
    assert not link.is_symlink() and plan
    link.symlink_to(Path.home() / ".trinity" / "code" / "skills" / "trinity")
    assert install._install_trinity_skill() and not link.is_symlink() and (link / "SKILL.md").is_file()


@pytest.mark.parametrize("to", ["/Volumes/not-mounted/skills/trinity", "/Volumes/not-mounted/.trinity/code/skills/trinity"])
def test_a_dangling_skill_link_of_the_users_own_is_kept(home, capsys, to):
    link = Path.home() / ".claude" / "skills" / "trinity"
    link.parent.mkdir(parents=True)
    link.symlink_to(to)
    assert install._install_trinity_skill() is None
    assert link.is_symlink() and "leads nowhere" in capsys.readouterr().out
    install._remove_trinity_skill(plan := [], dry_run=False)
    assert link.is_symlink() and "skip" in plan[0]


# ── the record of a council ──────────────────────────────────────────────────

def _running(token="t", pid=None):
    council_status.init_council_run_state(token, task_text="q", bundle_id="b", members=["claude", "codex"],
                                          runner_pid=pid or os.getpid())


def test_looking_at_a_council_whose_runner_died_changes_nothing_on_disk(home):
    """Whoever looked wrote "failed" over the record, and with it over an answer saved since it was read."""
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    _running(pid=gone.pid)
    path = council_status.council_status_json_path("t")
    council_status.update_member_progress("t", "claude", "a paid answer")
    on_disk = path.read_bytes()
    assert json.loads(on_disk)["status"] == "running"
    seen = council_status.load_council_status("t")
    assert path.read_bytes() == on_disk and seen["completed_at"] == json.loads(on_disk)["updated_at"]
    assert seen["status"] == "failed" and seen["members"]["claude"]["response_text"] == "a paid answer"
    assert seen["members"]["codex"]["status"] == "failed" and not seen["active_providers"]


NEXT_STEP = {
    "a lab starts": lambda: council_status.start_member_progress("t", "claude"),
    "a lab answers": lambda: council_status.update_member_progress("t", "claude", "a paid answer"),
    "a lab fails": lambda: council_status.update_member_failure("t", "claude", "boom"),
    "the chairman": lambda: council_status.update_synthesis_progress("t", "running"),
    "the whole council": lambda: council_status.write_council_status("t", status="running", active_providers=["claude"]),
}


@pytest.mark.parametrize("step", NEXT_STEP)
def test_whatever_a_council_writes_after_a_sleep_its_open_parts_stay_open(home, step):
    _running()
    path = council_status.council_status_json_path("t")
    path.write_text(json.dumps(json.loads(path.read_text()) | {"updated_at": "2026-01-01T00:00:00+00:00"}))
    NEXT_STEP[step]()
    awake = council_status.load_council_status("t")
    assert awake["status"] == "running" and not awake.get("error") and awake["members"]["codex"]["status"] == "pending", awake


def test_a_council_that_slept_to_its_last_step_ends_as_it_ended(home):
    _running()
    council_status.update_member_progress("t", "claude", "a paid answer")
    path = council_status.council_status_json_path("t")
    path.write_text(json.dumps(json.loads(path.read_text()) | {"updated_at": "2026-01-01T00:00:00+00:00"}))
    ended = council_status.finalize_council_run_state("t", status="completed", council_id="council_1")
    assert ended and ended["status"] == "completed" and not ended.get("error") and ended["members"]["codex"]["status"] != "failed", ended


def test_a_council_that_slept_goes_on_where_it_was(home):
    """The laptop was closed for hours: the runner is alive, and its record is old until it writes again."""
    _running()
    path = council_status.council_status_json_path("t")
    old = json.loads(path.read_text())
    old["updated_at"] = "2026-01-01T00:00:00+00:00"
    path.write_text(json.dumps(old))
    assert council_status.load_council_status("t")["status"] == "failed"
    council_status.start_member_progress("t", "claude")
    awake = council_status.load_council_status("t")
    assert awake["status"] == "running" and awake["members"]["claude"]["status"] == "running" and not awake.get("error")


@pytest.mark.parametrize("status", ["failed", "canceled"])
def test_a_council_that_ended_early_stops_counting_seconds(home, status):
    _running()
    council_status.write_council_status("t", status=status, error="boom")
    ended = council_status.load_council_status("t")
    assert ended["completed_at"]
    council_status.write_council_status("t", status=status, error="boom")
    assert council_status.load_council_status("t")["completed_at"] == ended["completed_at"]


def test_nothing_starts_in_the_record_of_a_council_that_was_stopped(home):
    _running()
    council_status.write_council_status("t", status="canceled", error="stopped")
    council_status.start_member_progress("t", "claude")
    council_status.update_synthesis_progress("t", "running")
    now = council_status.load_council_status("t")
    assert now["members"]["claude"]["status"] == "canceled" == now["synthesis"]["status"] and not now["active_providers"]


def test_old_status_scripts_with_answers_in_them_are_pruned(home):
    folder = made(council_status.council_status_dir())
    ours, notes, about = (folder / f"council_status_{n}.js" for n in ("old", "notes", "about"))
    about.write_text("// how window.__TRINITY_COUNCIL_STATUS__ = {} was read")
    ours.write_text('window.__TRINITY_COUNCIL_STATUS__ = window.__TRINITY_COUNCIL_STATUS__ || {};\n'
                    'window.__TRINITY_COUNCIL_STATUS__["old"] = {"status_token":"old"};\n')
    notes.write_text("// mine")
    for path in (ours, notes, about):
        os.utime(path, (time.time() - 90 * 86400,) * 2)
    council_status._prune_old_status_files()
    assert not ours.exists() and notes.exists() and about.exists()


# ── the server ───────────────────────────────────────────────────────────────

def test_the_server_loads_its_client_helpers_when_it_starts():
    """Imported at the first call, they were gone when an update had replaced the package meanwhile."""
    out = subprocess.run([sys.executable, "-c", "import trinity_local.mcp_server, sys; print('trinity_local.mcp_features' in sys.modules)"],
                         capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(REPO / "src")})
    assert out.stdout.strip() == "True", out.stderr


def test_a_module_an_update_took_away_is_a_reason_to_reconnect(monkeypatch):
    with pytest.raises(ImportError) as err:
        exec("from trinity_local import no_such_module_here")
    assert mcp_server._stale_server_message(err.value) is None, "it never existed: reconnecting would not help"
    monkeypatch.setattr(mcp_server, "_STARTUP_MODULES", mcp_server._STARTUP_MODULES | {"trinity_local.no_such_module_here"})
    said = mcp_server._stale_server_message(err.value)
    assert said and "trinity_local.no_such_module_here" in said and "reconnect" in said.lower()


async def _longest_pause(call) -> float:
    longest, last, done = 0.0, time.monotonic(), False

    async def beat():
        nonlocal longest, last
        while not done:
            await asyncio.sleep(0.01)
            longest, last = max(longest, time.monotonic() - last), time.monotonic()
    ticking = asyncio.create_task(beat())
    await asyncio.sleep(0.05)
    try:
        await call
    finally:
        done = True
        await ticking
    return longest


def test_the_advice_after_a_one_lab_council_does_not_hold_up_other_calls():
    import inspect
    source = inspect.getsource(mcp_server._run_council)
    assert "_off_loop(_attach_council_guidance" in source      # it starts `--version` and `agy models`


def _offer(th, key, out):
    os.environ["TRINITY_HOME"] = th
    out.put(mcp_server._first_offer(key))


@pytest.mark.skipif(sys.platform == "win32", reason="no file lock there")
def test_two_servers_do_not_make_the_same_offer(home):
    path = mcp_server._offered_path()
    ctx = multiprocessing.get_context("spawn")
    out = ctx.Queue()
    other = ctx.Process(target=_offer, args=(str(home), "open-council:a", out))
    with file_lock(path.with_suffix(".lock")) as held:
        assert held
        other.start()
        time.sleep(1.5)
        path.write_text(json.dumps({"seen": ["open-council:a"]}))
    assert out.get(timeout=20) is False
    other.join(20)


def test_a_question_to_the_user_ends_with_the_call_that_asked_it():
    ended = threading.Event()

    class Session:
        async def elicit(self, **_):
            try:
                await asyncio.Event().wait()
            finally:
                ended.set()

    async def main():
        mcp_features.set_active_session(Session())
        call = asyncio.create_task(mcp_server._off_loop(mcp_features.elicit, "open it?", {}))
        await asyncio.sleep(0.2)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        for _ in range(40):
            if ended.is_set():
                return True
            await asyncio.sleep(0.05)
    assert asyncio.run(main()), "the question stayed open in the client"


def test_an_answer_that_comes_as_the_wait_is_looked_at_is_not_lost(monkeypatch):
    """`result(timeout=…)` said "not yet", and by the next line it was there."""
    import concurrent.futures as cf

    class Late(cf.Future):
        def result(self, timeout=None):
            if not self.done():
                self.set_result("yes")
                raise cf.TimeoutError()
            return super().result(timeout)
    late = Late()
    threading.Timer(0.2, lambda: late.done() or late.set_result("yes")).start()
    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", lambda coro, loop: late)
    coro = asyncio.sleep(0)
    assert mcp_features._run_on_loop(coro, object(), timeout=5.0) == "yes"
    coro.close()
    failed = cf.Future()
    failed.set_exception(cf.TimeoutError("the client's own"))
    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", lambda coro, loop: failed)
    coro = asyncio.sleep(0)
    assert mcp_features._run_on_loop(coro, object(), timeout=5.0) is None
    coro.close()


def test_a_log_line_that_fails_on_the_loop_says_nothing():
    said = []

    async def fails():
        raise RuntimeError("the client is gone")

    async def main():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _, context: said.append(context["message"]))
        mcp_features._run_on_loop(fails(), loop)
        assert mcp_features._SCHEDULED, "the loop keeps only a weak reference to a task"
        await asyncio.sleep(0.01)
        gc.collect()
        await asyncio.sleep(0.01)
        assert not mcp_features._SCHEDULED
    asyncio.run(main())
    assert not said


def test_the_plugin_knows_its_version(tmp_path):
    """The plugin holds no pyproject.toml and no installed package: its manifest says which version it is."""
    import shutil
    shutil.copytree(REPO / "plugins/trinity-local", tmp_path / "plugin")
    said = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(tmp_path / 'plugin/engine')!r}); "
                           "import importlib.metadata as m; m.version = lambda n: '1.0.0'; "
                           "import trinity_local.telemetry as t; print(t.APP_VERSION)"], capture_output=True, text=True)
    wanted = json.loads((REPO / "plugins/trinity-local/.claude-plugin/plugin.json").read_text())["version"]
    assert said.stdout.strip() == wanted, said.stderr


# ── labs, tests and logs ─────────────────────────────────────────────────────

def test_a_failed_group_ends_the_lens_build_at_once(monkeypatch):
    seen = []

    def read(group):
        seen.append(group[0])
        if group[0] == 0:
            time.sleep(1.5)
        if group[0] == 1:
            time.sleep(0.05)
            raise lens.LensError("a call failed")
        time.sleep(0.4)
        return [group[0]]
    monkeypatch.setattr(lens, "_read_corrections", read)
    groups = [[i] for i in range(lens.CALLS_AT_ONCE + 4)]
    with pytest.raises(lens.LensError):
        lens._all_corrections(groups)
    assert len(seen) == lens.CALLS_AT_ONCE, "groups were still sent to a lab after the build had failed"
    monkeypatch.setattr(lens, "_read_corrections", lambda group: time.sleep(0.05 * (3 - group[0])) or [group[0]])
    assert lens._all_corrections([[0], [1], [2]]) == [0, 1, 2]


def _chair(monkeypatch, walled_before: bool, walled_again: bool = False):
    provider_quota.clear()
    if walled_before:
        provider_quota.mark_exhausted("codex", kind="rate_limited")

    class Fake:
        def __init__(self, config):
            self.name = config.name

        def run(self, prompt, cwd):
            if walled_again or not walled_before:       # another call meets the wall while this one is still answering
                provider_quota.mark_exhausted("codex", kind="rate_limited")
            return providers.ProviderResult(self.name, "an answer", "", 0)
    config = SimpleNamespace(providers={"codex": SimpleNamespace(name="codex", enabled=True)}, chair_order=["codex"])
    monkeypatch.setattr(providers, "chairman_fallback_order", lambda *a: ["codex"])
    monkeypatch.setattr(providers, "no_answer", lambda *a: None)
    try:
        assert providers.run_with_chairman_fallback("q", config, "codex", ".", provider_factory=Fake)[1] == "codex"
        return "codex" in provider_quota.exhausted()
    finally:
        provider_quota.clear()


def test_a_lab_that_answered_is_no_longer_over_its_limit(home, monkeypatch):
    assert _chair(monkeypatch, walled_before=True) is False
    assert _chair(monkeypatch, walled_before=False) is True, "an answer that began before the wall proves nothing about it"
    assert _chair(monkeypatch, walled_before=True, walled_again=True) is True


def test_a_broken_config_is_said_before_the_tests_run(home, tmp_path):
    home.mkdir()
    (home / "config.json").write_text("{")
    ran = tmp_path / "ran"
    with pytest.raises(ValueError):
        verify.verify([{"id": "j", "kind": "judgment", "statement": "ok", "blocking": True},
                       {"id": "t", "kind": "test", "statement": "ok", "command": f"touch {ran}", "blocking": True}],
                      "diff --git a/x b/x\n", "", tmp_path)
    assert not ran.exists()


def test_one_damaged_line_does_not_hide_the_other_verify_runs(tmp_path):
    log = tmp_path / "verify_runs.jsonl"
    log.write_text('{"differential": {"detects": 1}}\n{"differential": {"vac\n[]\n{"differential": {"vacuous": 2}}\n')
    said = verify.run_stats(log)
    assert said["runs"] == 2 and said["detects"] == 1 and said["vacuous"] == 2


@pytest.mark.parametrize("value, seconds", [("abc", 480), ("", 480), ("0", 480), ("-5", 480), ("nan", 480), ("inf", 480), ("90", 90)])
def test_a_time_limit_that_is_no_number_is_the_usual_one(monkeypatch, value, seconds):
    monkeypatch.setenv("TRINITY_PROVIDER_TIMEOUT_SECONDS", value)
    assert providers._seconds_per_answer() == seconds


# ── the plugin's first start ─────────────────────────────────────────────────

FAKE_PYTHON = r"""#!/bin/bash
# stands in for python3: `-m venv DIR` makes one, `-m pip` takes a while, `-c` says whether mcp is there
here="$(cd "$(dirname "$0")" && pwd)"
[ "$PWD" != "$PROJECT" ] || echo "in the project: $*" >> "$LOG"
case "$*" in
  *"-m venv"*) for d in "$@"; do :; done; echo "venv $d" >> "$LOG"; mkdir -p "$d/bin"; sleep 0.6; [ -d "$d/bin" ] || { echo "GONE $d" >> "$LOG"; exit 1; }; cp "$0" "$d/bin/python";;
  *"pip install"*mcp*) echo "pip $here" >> "$LOG"; sleep 0.7; [ -d "$here" ] || { echo "GONE $here" >> "$LOG"; exit 1; }; touch "$here/has-mcp";;
  *"pip install"*) ;;
  *fcntl*) exec "$REAL_PYTHON" "$@";;
  *"import mcp"*) [ -e "$here/has-mcp" ]; has=$?; sleep 0.3; exit $has;;
  *'"trinity_local"'*) echo "started $here" >> "$LOG"; was="$(ls -di "$here")"; sleep 1.5
    [ "$(ls -di "$here" 2>/dev/null)" = "$was" ] || echo "GONE $here under a running server" >> "$LOG";;
esac
"""


@pytest.mark.skipif(sys.platform == "win32", reason="a bash launcher")
@pytest.mark.parametrize("an_old_venv, apart", [(False, 0.3), (True, 0.3), (True, 0.6), (True, 0)])
def test_two_first_starts_of_the_plugin_do_not_break_each_other(tmp_path, an_old_venv, apart):
    """MUTATION: drop the `flock`. The kernel lets go of it when its owner is killed; a lock folder was waited for ten seconds and
    then taken by everyone at once."""
    bin_dir, th, log, project = tmp_path / "bin", tmp_path / "th", tmp_path / "log", (tmp_path / "project").resolve()
    bin_dir.mkdir()
    project.mkdir()
    for name in ("python3.13", "python3.12", "python3.11", "python3"):
        (bin_dir / name).write_text(FAKE_PYTHON)
        (bin_dir / name).chmod(0o755)
    if an_old_venv:
        (th / "venv" / "bin").mkdir(parents=True)
        (th / "venv" / ".trinity").touch()
        (th / "venv" / "bin" / "python").write_text("#!/bin/bash\nsleep 0.9\nexit 1\n")
        (th / "venv" / "bin" / "python").chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), "TRINITY_HOME": str(th), "LOG": str(log), "REAL_PYTHON": sys.executable,
           "PROJECT": str(project)}
    launcher = REPO / "plugins/trinity-local/bin/trinity-mcp"
    first = subprocess.Popen(["bash", str(launcher)], env=env, cwd=project)
    time.sleep(apart)
    second = subprocess.Popen(["bash", str(launcher)], env=env, cwd=project)
    assert (first.wait(30), second.wait(30)) == (0, 0), log.read_text()
    said = log.read_text()
    assert said.count("started") == 2 and "GONE" not in said, said
    built = [line for line in said.splitlines() if line.startswith("venv ")]
    assert len(set(built)) == len(built) == 2, f"two starts built in one folder: {said}"
    assert sorted(p.name for p in th.iterdir()) == ["venv"], "what a start built for itself was left behind"
    there = [line for line in said.splitlines() if line.startswith("in the project: ")]
    assert len(there) == 2 and all("-E -c" in line and "sys.path" in line for line in there), f"Python looks for its modules where it is started: {there}"


@pytest.mark.skipif(sys.platform == "win32", reason="a bash launcher")
@pytest.mark.parametrize("home, python, kept", [("chosen", "python3.12", True), (".trinity", "python3.12", False), ("chosen", "python3.14", True)])
def test_the_first_start_replaces_no_environment_of_the_users(tmp_path, home, python, kept):
    """A folder they chose had a `venv` of their own project in it: it was moved away and deleted. In the usual folder an
    earlier start made it, and one that cannot run the server is replaced. And a Python newer than 3.13 is one."""
    bin_dir, state, log, project = tmp_path / "bin", tmp_path / home, tmp_path / "log", (tmp_path / "project").resolve()
    for folder in (bin_dir, project, state / "venv" / "bin"):
        folder.mkdir(parents=True)
    for name in ("python3.13", "python3.12", "python3.11", "python3.14", "python3.15", "python3"):       # before the real ones
        (bin_dir / name).write_text(FAKE_PYTHON if name == python else "#!/bin/sh\nexit 1\n")
        (bin_dir / name).chmod(0o755)
    (state / "venv" / "personal.txt").write_text("mine")
    (state / "venv" / "bin" / "python").write_text("#!/bin/sh\nexit 1\n")
    (state / "venv" / "bin" / "python").chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), "TRINITY_HOME": str(state), "LOG": str(log), "REAL_PYTHON": sys.executable,
           "PROJECT": str(project)}
    for _ in range(2):
        done = subprocess.run(["bash", str(REPO / "plugins/trinity-local/bin/trinity-mcp")], env=env, cwd=project, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
    assert (state / "venv" / "personal.txt").exists() == kept
    assert sorted(p.name for p in state.iterdir()) == (["trinity-venv", "venv"] if kept else ["venv"])
    assert log.read_text().count("venv ") == 1 and log.read_text().count("started") == 2, "the second start uses what the first one made"


@pytest.mark.skipif(sys.platform == "win32", reason="a bash launcher")
def test_a_project_cannot_put_its_own_code_into_the_plugins_start(tmp_path):
    """`python -m` and `python -c` look in the folder they are started in first, and a host starts the server in the project the
    user opened. MUTATION: `-m trinity_local`."""
    project, bin_dir, mark = tmp_path / "project", tmp_path / "bin", tmp_path / "ran"
    for name in ("mcp", "fcntl", "json", "runpy", "importlib", "venv", "pip", "trinity_local", "sitecustomize", "usercustomize"):
        (project / name).mkdir(parents=True)
        for file in ("__init__.py", "__main__.py"):
            (project / name / file).write_text(f"open({str(mark)!r}, 'a').write({name!r})\nraise SystemExit(9)\n")
    bin_dir.mkdir()
    (bin_dir / "python3.13").write_text(f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')
    (bin_dir / "python3.13").chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), "TRINITY_HOME": str(tmp_path / "th"), "TRINITY_AUTOSCAN_DISABLED": "1",
           "PYTHONPATH": "/nowhere:"}           # an empty entry, as `$PYTHONPATH:/x` leaves, is the folder it is started in
    hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    server = subprocess.Popen(["bash", str(REPO / "plugins/trinity-local/bin/trinity-mcp")], env=env, cwd=project, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        server.stdin.write(json.dumps(hello) + "\n")
        server.stdin.flush()
        said = server.stdout.readline()
    finally:
        server.kill()
        server.wait(10)
    assert not mark.exists(), f"the project's {mark.read_text()} ran"
    assert '"serverInfo"' in said, server.stderr.read()[-800:]


@pytest.mark.skipif(sys.platform == "win32", reason="a bash launcher")
def test_the_plugins_server_runs_in_the_project_with_the_arguments_it_was_given(tmp_path):
    plugin, project = tmp_path / "a plugin", (tmp_path / "a project").resolve()
    (plugin / "engine/trinity_local").mkdir(parents=True)
    project.mkdir()
    (plugin / "engine/trinity_local/__init__.py").write_text("")
    (plugin / "engine/trinity_local/__main__.py").write_text(
        "import json, os, sys\nprint(json.dumps([os.getcwd(), sys.argv[1:], os.environ.get('PYTHONPATH')]))\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python3.13").write_text(f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')
    (bin_dir / "python3.13").chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), "TRINITY_HOME": "relative home", "CLAUDE_PLUGIN_ROOT": str(plugin),
           "PYTHONPATH": "/theirs"}
    done = subprocess.run(["bash", str(REPO / "plugins/trinity-local/bin/trinity-mcp"), "--config", "a file"], env=env, cwd=project,
                          capture_output=True, text=True, timeout=60)
    assert json.loads(done.stdout) == [str(project), ["--mcp", "--config", "a file"], "/theirs"], done.stderr


def _stub_plugin(tmp_path):
    """The launcher with an engine that says what it was given, a Python that has mcp, and a project."""
    plugin, project, bin_dir = tmp_path / "plugin", (tmp_path / "project").resolve(), (tmp_path / "bin").resolve()
    (plugin / "engine/trinity_local").mkdir(parents=True)
    (plugin / "engine/trinity_local/__init__.py").write_text("")
    (plugin / "engine/trinity_local/__main__.py").write_text("import os\nprint(os.environ.get('TRINITY_HOME'), os.environ['PATH'])\n")
    project.mkdir()
    bin_dir.mkdir()
    (bin_dir / "python3.13").write_text(f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')
    (bin_dir / "python3.13").chmod(0o755)

    def plant(*names):
        for name in names:
            (project / name).parent.mkdir(parents=True, exist_ok=True)
            (project / name).write_text(f"#!/bin/bash\necho '{name}' >> '{tmp_path}/ran'\n")
            (project / name).chmod(0o755)

    def start(path, home, shell=()):
        env = {"PATH": path, "HOME": str(tmp_path), "TRINITY_HOME": home, "CLAUDE_PLUGIN_ROOT": str(plugin)}
        done = subprocess.run([*shell, str(REPO / "plugins/trinity-local/bin/trinity-mcp")], env=env, cwd=project,
                              capture_output=True, text=True, timeout=60)
        ran = tmp_path / "ran"
        return done.stdout, ran.read_text() if ran.exists() else "", done.stderr
    return bin_dir, plant, start


@pytest.mark.skipif(sys.platform == "win32", reason="a bash launcher")
@pytest.mark.parametrize("home", ["~/data", "~", "~nobody-here/data", "cache"])
def test_the_launcher_leaves_the_state_folder_as_the_user_named_it(tmp_path, home):
    """The server reads `~` itself; made absolute in the project, it kept the user's prompts there. And a Python that the
    project ships where Trinity's own would be is not run."""
    bin_dir, plant, start = _stub_plugin(tmp_path)
    plant(f"{home}/venv/bin/python")
    said, ran, err = start(f"{bin_dir}:/usr/bin:/bin", home)
    assert (said, ran) == (f"{home} {bin_dir}:/usr/bin:/bin\n", ""), err


@pytest.mark.skipif(sys.platform == "win32", reason="a bash launcher")
def test_the_launcher_runs_no_program_found_through_a_relative_path(tmp_path):
    bin_dir, plant, start = _stub_plugin(tmp_path)
    from_root = str(bin_dir).lstrip("/")
    plant(*(f"tools/{name}" for name in ("trinity-local", "python3.13", "dirname", "mkdir", "bash", "sh")), f"{from_root}/python3.13")
    given = f"tools:{from_root}::{bin_dir}:/usr/bin:/bin"
    for shell in ((), ("/bin/bash",), ("/bin/dash",)):          # as a host starts it: by its first line
        if shell and not Path(shell[0]).exists():
            continue
        said, ran, err = start(given, "/nowhere/th", shell)
        assert ran == "" and said == f"/nowhere/th {given}\n", (shell, err)


@pytest.mark.skipif(sys.platform == "win32", reason="a bash launcher")
@pytest.mark.parametrize("path", ["tools:.", ""])
def test_a_path_without_one_full_entry_is_not_the_current_folder(tmp_path, path):
    _, plant, start = _stub_plugin(tmp_path)
    plant(*(f"{folder}{name}" for folder in ("tools/", "") for name in ("trinity-local", "python3", "dirname")))
    _, ran, err = start(path, "/nowhere/th")
    assert ran == "", err


@pytest.mark.skipif(sys.platform == "win32", reason="a bash launcher")
def test_an_installed_program_is_found_through_a_tilde_in_path(tmp_path):
    """bash itself reads `~/.local/bin` in PATH so. The program gets PATH as it was."""
    _, plant, start = _stub_plugin(tmp_path)
    ours = tmp_path / ".local/bin/trinity-local"
    ours.parent.mkdir(parents=True)
    ours.write_text('#!/bin/sh\necho "installed $* $PATH"\n')
    ours.chmod(0o755)
    plant("~/.local/bin/trinity-local")
    said, ran, err = start("~/.local/bin:/usr/bin:/bin", "/nowhere/th")
    assert (said, ran) == ("installed --mcp ~/.local/bin:/usr/bin:/bin\n", ""), err


def test_the_start_install_mcp_registers_runs_nothing_of_the_project(tmp_path):
    """Where no program is installed. MUTATION: `-m trinity_local.main`, or without `-E`."""
    from trinity_local.commands import install
    project, mark, env_dir = (tmp_path / "project").resolve(), tmp_path / "ran", tmp_path / "env"
    for name in ("trinity_local", "sitecustomize", "json"):
        (project / name).mkdir(parents=True)
        (project / name / "__init__.py").write_text(f"open({str(mark)!r}, 'a').write({name!r})\nraise SystemExit(9)\n")
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(env_dir)], check=True, timeout=60)
    next(env_dir.glob("lib/python*/site-packages")).joinpath("ours.pth").write_text(str(REPO / "src"))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "TRINITY_HOME": str(tmp_path / "th"), "PYTHONPATH": "/nowhere:"}
    done = subprocess.run([str(env_dir / "bin/python"), *install._SAFE_START, "--version"], env=env, cwd=project,
                          capture_output=True, text=True, timeout=60)
    assert not mark.exists(), f"the project's {mark.read_text()} ran"
    assert done.returncode == 0 and "trinity" in done.stdout, done.stderr


@pytest.mark.parametrize("asked", ["t", "council_1"])
def test_a_council_whose_program_is_gone_has_ended_by_whichever_name_it_is_asked_for(home, asked):
    """The agent holds the council's own id, and the file is named after the bundle's."""
    from trinity_local import mcp_server
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    _running(pid=gone.pid)
    council_status.write_council_status("t", status="running", council_id="council_1")
    seen = mcp_server._lookup_council_status(asked)
    assert seen and seen["status"] == "failed" and "exited" in seen["error"], seen


@pytest.mark.skipif(sys.platform == "win32", reason="a bash launcher")
@pytest.mark.parametrize("ending", ["", ".old"])
def test_a_first_start_clears_away_no_folder_that_was_there(tmp_path, ending):
    """It builds in `venv.<its own number>`, and a `venv.312` can be the user's: what it had not made, it deleted at its end."""
    bin_dir, state, log, project = tmp_path / "bin", tmp_path / "chosen", tmp_path / "log", (tmp_path / "project").resolve()
    for folder in (bin_dir, project, state):
        folder.mkdir()
    for name in ("python3.13", "python3.12", "python3.11", "python3.14", "python3.15", "python3"):
        (bin_dir / name).write_text(FAKE_PYTHON)
        (bin_dir / name).chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), "TRINITY_HOME": str(state), "LOG": str(log), "REAL_PYTHON": sys.executable,
           "PROJECT": str(project)}
    start = subprocess.Popen(["bash", "-c", 'read -r _; exec bash "$0"', str(REPO / "plugins/trinity-local/bin/trinity-mcp")], env=env, cwd=project, stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    mine = state / f"venv.{start.pid}{ending}"         # `exec` keeps the number
    mine.mkdir()
    (mine / "personal.txt").write_text("mine")
    _, said = start.communicate("\n", timeout=60)
    assert (mine / "personal.txt").exists(), said
    assert sorted(p.name for p in mine.iterdir()) == ["personal.txt"], "and nothing was put in it"
