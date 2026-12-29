"""Tests for shared utilities."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from trinity_local.utils import append_private_line, atomic_write_text, autoscan_disabled, file_lock, now_iso, parsed_json, stable_id


@pytest.mark.parametrize(
    "value, disabled",
    [(None, False), ("", False), ("0", False), ("false", False), ("False", False),
     ("1", True), ("true", True), ("yes", True)],
)
def test_autoscan_disabled_parses_the_kill_switch(monkeypatch, value, disabled):
    """One parser for TRINITY_AUTOSCAN_DISABLED. The embedder wizard used its own
    and honoured only "1", so `=true` silenced the cold-start scan and the stale
    pass but not the wizard."""
    if value is None:
        monkeypatch.delenv("TRINITY_AUTOSCAN_DISABLED", raising=False)
    else:
        monkeypatch.setenv("TRINITY_AUTOSCAN_DISABLED", value)
    assert autoscan_disabled() is disabled


class TestNowIso:
    def test_format(self):
        ts = now_iso()
        assert ts.endswith("+00:00")
        # Should not have microseconds
        assert "." not in ts

    def test_different_calls_monotonic(self):
        ts1 = now_iso()
        ts2 = now_iso()
        assert ts2 >= ts1


class TestStableId:
    def test_deterministic(self):
        id1 = stable_id("task", "hello", "world")
        id2 = stable_id("task", "hello", "world")
        assert id1 == id2

    def test_prefix(self):
        result = stable_id("task", "test")
        assert result.startswith("task_")

    def test_length(self):
        result = stable_id("action", "test")
        # prefix + _ + 16 hex chars
        assert len(result) == len("action_") + 16

    def test_different_inputs_different_ids(self):
        id1 = stable_id("task", "alpha")
        id2 = stable_id("task", "beta")
        assert id1 != id2

    def test_different_prefixes_different_ids(self):
        id1 = stable_id("task", "hello")
        id2 = stable_id("action", "hello")
        assert id1 != id2


class TestAtomicWriteText:
    def test_basic_write(self, tmp_path):
        target = tmp_path / "out.json"
        atomic_write_text(target, '{"hello": "world"}')
        assert target.read_text() == '{"hello": "world"}'

    def test_creates_parent_dirs(self, tmp_path):
        target = tmp_path / "deep" / "nested" / "out.txt"
        atomic_write_text(target, "ok")
        assert target.read_text() == "ok"

    def test_overwrite_existing(self, tmp_path):
        target = tmp_path / "out.txt"
        target.write_text("OLD")
        atomic_write_text(target, "NEW")
        assert target.read_text() == "NEW"

    def test_tmp_file_cleaned_up_on_success(self, tmp_path):
        """The PID-stamped tmp file must NOT remain after successful
        rename — otherwise the directory accumulates `.tmp.<pid>`
        orphans on every write."""
        target = tmp_path / "out.txt"
        atomic_write_text(target, "ok")
        tmp_orphans = list(tmp_path.glob("*.tmp*"))
        assert tmp_orphans == [], (
            f"atomic_write_text left tmp orphans: {tmp_orphans}"
        )

    def test_tmp_file_uses_pid_so_concurrent_writers_dont_collide(self, tmp_path):
        """Cross-process safety: two simultaneous writers must use
        DIFFERENT tmp paths so neither sees a half-written file from
        the other. We can't easily fork in a unit test, but we can
        assert the tmp path contains the PID."""
        target = tmp_path / "out.txt"
        # Track tmp paths that get created by intercepting Path.write_text
        # is overkill — easier: monkey-patch tmp.replace to capture the
        # tmp path BEFORE it gets cleaned up.
        captured: dict[str, Path] = {}
        real_replace = Path.replace

        def capturing_replace(self, target_arg):
            captured["tmp"] = self
            return real_replace(self, target_arg)

        Path.replace = capturing_replace
        try:
            atomic_write_text(target, "ok")
        finally:
            Path.replace = real_replace

        tmp_path_used = captured["tmp"]
        assert str(os.getpid()) in tmp_path_used.name, (
            f"tmp path {tmp_path_used.name!r} doesn't carry PID — "
            "two concurrent writers in different processes would "
            "share the same tmp file and clobber each other"
        )

    def test_partial_write_doesnt_leave_corrupt_target(self, tmp_path):
        """The core invariant: if the write fails mid-stream, the canonical path keeps what it held, and nothing half
        done is left beside it. A real failure, not a stand-in for one call: half of a character cannot be written."""
        target = tmp_path / "out.txt"
        target.write_text("OLD_CONTENT")
        with pytest.raises(UnicodeEncodeError):
            atomic_write_text(target, "NEW_CONTENT_LARGER" * 9999 + "\ud800")
        assert target.read_text() == "OLD_CONTENT" and [p.name for p in tmp_path.iterdir()] == ["out.txt"]


class TestNoInlineAtomicWritePattern:
    """Earned 2026-05-16 after Principle #17 audit found the tmp+rename
    pattern inlined in 5 places (cortex, cold_start, capture_host,
    incremental_ingest, council_runtime). After refactor, only
    ``utils.atomic_write_text`` should carry the pattern — anyone
    reintroducing inline ``tmp = path.with_suffix(...".tmp")`` is
    duplicating logic that's already a helper. Same shape as
    test_no_module_level_env_mutation.py: a structural ban prevents
    re-drift after a one-time cleanup.
    """

    def test_only_utils_carries_the_atomic_write_inline(self):
        import re
        from pathlib import Path as P

        repo = P(__file__).resolve().parent.parent
        src = repo / "src" / "trinity_local"
        offenders: list[tuple[str, int, str]] = []
        # Match: path.with_suffix( ... ".tmp" ... )  — the inline
        # signature of the tmp+rename pattern. The utils.py
        # implementation is the only allowed home.
        pattern = re.compile(r'\.with_suffix\([^)]*"\.tmp')
        for py in src.rglob("*.py"):
            if py.name == "utils.py":
                continue
            text = py.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    rel = str(py.relative_to(repo))
                    offenders.append((rel, lineno, line.strip()))
        assert not offenders, (
            "Inline tmp+rename atomic-write pattern reintroduced: "
            f"{offenders}. Use `utils.atomic_write_text(path, content)` "
            "instead — that helper already handles tmp suffix, parent-"
            "dir creation, PID-stamping for cross-process safety, and "
            "tmp cleanup on success."
        )


@pytest.mark.parametrize("why", ["ENOTSUP", "ENOLCK"])
def test_a_drive_without_locks_turns_nobody_away(tmp_path, monkeypatch, why):
    """"Another one is building" was said forever on a drive that has no locks. A network drive says so with ENOLCK."""
    import errno
    import fcntl

    def none_here(*_):
        raise OSError(getattr(errno, why), "no locks here")
    monkeypatch.setattr(fcntl, "flock", none_here)
    with file_lock(tmp_path / "x.lock") as ours:
        assert ours


@pytest.mark.parametrize("on_a_folder", [False, True])
def test_one_at_a_time_holds_a_lock(tmp_path, on_a_folder):
    path = tmp_path if on_a_folder else tmp_path / "x.lock"
    with file_lock(path) as first, file_lock(path) as second:
        assert (first, second) == (True, False)
    with file_lock(path) as again:
        assert again


@pytest.mark.skipif(os.name != "posix", reason="modes")
def test_what_trinity_writes_in_its_own_folder_is_for_this_account_only(tmp_path, monkeypatch):
    """A state folder that was there before, open to others, showed them every council's question and answers."""
    home, umask = tmp_path / "state", os.umask(0o022)
    home.mkdir(mode=0o755)
    monkeypatch.setenv("TRINITY_HOME", str(home))
    try:
        atomic_write_text(home / "council_outcomes" / "a.json", "{}")
        append_private_line(home / "analytics" / "b.jsonl", "{}")
        with file_lock(home / "settings" / "c.lock"):
            pass
        made = [home / "council_outcomes" / "a.json", home / "analytics" / "b.jsonl", home / "settings" / "c.lock"]
        assert [f.stat().st_mode & 0o777 for f in made] == [0o600] * 3
        for f in made:
            f.chmod(0o644)          # as an earlier version made it
        atomic_write_text(made[0], "{}")
        append_private_line(made[1], "{}")
        with file_lock(made[2]):
            pass
        assert [f.stat().st_mode & 0o777 for f in made] == [0o600] * 3
        theirs = tmp_path / "notes.txt"
        theirs.write_text("a file of the user's")
        theirs.chmod(0o640)
        atomic_write_text(theirs, "rewritten")
        assert theirs.stat().st_mode & 0o777 == 0o640
    finally:
        os.umask(umask)


def test_a_line_after_one_that_was_cut_short_is_a_line_of_its_own(tmp_path):
    """Both were lost: the half one, and the good one that was written onto its end."""
    ledger = tmp_path / "runs.jsonl"
    append_private_line(ledger, '{"n": 1}')
    with ledger.open("a") as f:
        f.write('{"n":')
    append_private_line(ledger, '{"n": 2}')
    append_private_line(ledger, '{"n": 3}')
    assert ledger.read_text().splitlines() == ['{"n": 1}', '{"n":', '{"n": 2}', '{"n": 3}']


@pytest.mark.parametrize("text, held", [("[" * 200_000, None), ("1" + "0" * 5000, None), ("{oops", None), ("", None), ('{"a": [1]}', {"a": [1]}),
                                        ("1" + "0" * 400, 10 ** 400)], ids=["deep nesting", "long number", "broken", "empty", "an object", "a large number"])
def test_json_that_python_refuses_is_no_json(text, held):
    assert parsed_json(text) == held


@pytest.mark.skipif(os.name != "posix", reason="links as POSIX has them")
@pytest.mark.parametrize("write", ["atomic_write_text", "write_new"])
def test_nothing_is_written_through_a_link_that_lies_where_the_half_done_file_goes(write, tmp_path, patch_trinity_home):
    import threading

    from trinity_local import utils
    other, path = tmp_path / "other.txt", patch_trinity_home / "made.json"
    other.write_text("the user's")
    patch_trinity_home.mkdir(exist_ok=True)
    for name in (f".made.json.{os.getpid()}.{threading.get_ident()}", f"made.json.tmp.{os.getpid()}.{threading.get_ident()}"):
        (patch_trinity_home / name).symlink_to(other)
    getattr(utils, write)(path, "ours")
    assert other.read_text() == "the user's" and path.read_text() == "ours"
