"""Provider CLIs run in their own session with stdin closed, so none can reach the server's terminal.

2026-11-15: a signed-out agy found the MCP server's terminal, opened /dev/tty for an interactive
login, and being in a background process group got SIGTTIN, which stopped the server and every
member with it; run_council then sat silent until its 1800 s timeout. run_with_runtime_env is the
one helper every provider CLI call goes through (members, chairs, verify readers, version probes,
`agy models`), so the containment lives there.

The rest is plain subprocess.run, deliberately (council_16373a1d8ada7d0d): a custom group-killing
runner failed three verify rounds, and a real codex exec timed out mid-tool-call showed the group
kill reaches nothing more (codex runs its tools in their own process groups). These tests pin what
the chosen design guarantees, and nothing it deliberately gave up.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from trinity_local.dispatch_errors import DispatchErrorKind, classify_dispatch_failure
from trinity_local.providers import describe_provider_failure
from trinity_local.runtime_env import run_with_runtime_env

PY = sys.executable

_TTY_PROBE = ("import os\ntry:\n    os.close(os.open('/dev/tty', os.O_RDWR)); print('tty')\n"
              "except OSError:\n    print('notty')")


def _gone(pid: int, seconds: float = 5) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def _reap(pid: int) -> None:
    try:
        os.kill(pid, 9)
    except ProcessLookupError:
        pass


def test_the_child_runs_in_its_own_session():
    """No shared session means no shared controlling terminal, so no SIGTTIN can reach the server.
    MUTATION: drop start_new_session and the child reports the parent's session."""
    r = run_with_runtime_env([PY, "-c", "import os; print(os.getsid(0))"], timeout=30)
    assert r.returncode == 0
    assert int(r.stdout.strip()) != os.getsid(0)


def test_under_a_real_terminal_the_child_cannot_reach_it():
    """The incident, reproduced: a caller that HAS a controlling terminal (a pty here, the
    founder's terminal on 2026-11-15) runs a provider CLI that tries to open /dev/tty. It must
    get no terminal. The suite usually runs without one, so the pty supplies it rather than the
    test skipping. MUTATION: drop start_new_session and the child reaches the pty."""
    import pty

    helper = ("import os, sys\n"
              "os.close(os.open('/dev/tty', os.O_RDWR))\n"     # the helper itself has a terminal
              "from trinity_local.runtime_env import run_with_runtime_env\n"
              f"r = run_with_runtime_env([sys.executable, '-c', {_TTY_PROBE!r}], timeout=30)\n"
              "print('RESULT', r.stdout.strip(), flush=True)\n")
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.execv(PY, [PY, "-c", helper])
        finally:
            os._exit(127)
    chunks = []
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            data = os.read(fd, 4096)
        except OSError:
            break
        if not data:
            break
        chunks.append(data)
    os.waitpid(pid, 0)
    os.close(fd)
    out = b"".join(chunks).decode("utf-8", "replace")
    assert "RESULT notty" in out, out[-500:]


def test_stdin_is_closed_unless_input_is_given(monkeypatch):
    """An inherited stdin is the MCP server's protocol stream. MUTATION: inherit stdin when no
    input is passed and the first assertion reds."""
    seen = {}
    real = subprocess.Popen

    def spy(*a, **k):
        seen.update(k)
        return real(*a, **k)
    monkeypatch.setattr(subprocess, "Popen", spy)
    run_with_runtime_env([PY, "-c", "import sys; print(len(sys.stdin.read()))"], timeout=30)
    assert seen["stdin"] is subprocess.DEVNULL and seen["start_new_session"] is True
    r = run_with_runtime_env([PY, "-c", "import sys; print(len(sys.stdin.read()))"],
                             timeout=30, input="abc")
    assert r.stdout.strip() == "3"


def test_a_timeout_kills_the_child_and_keeps_what_was_captured(tmp_path):
    pidfile = tmp_path / "child.pid"
    code = (f"import os, time; open({str(pidfile)!r}, 'w').write(str(os.getpid())); "
            "print('partial', flush=True); time.sleep(60)")
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        run_with_runtime_env([PY, "-c", code], timeout=2)
    out = exc.value.stdout
    out = out.decode() if isinstance(out, bytes) else out
    assert "partial" in (out or "")
    child = int(pidfile.read_text())
    try:
        assert _gone(child), f"child {child} outlived the timeout"
    finally:
        _reap(child)


def test_ctrl_c_during_the_wait_kills_the_child(monkeypatch, tmp_path):
    """In its own session a member no longer gets the terminal's Ctrl-C, so the caller must kill
    it on any exception, not only a timeout (council_16373a1d8ada7d0d). subprocess.run does."""
    real_popen = subprocess.Popen
    pidfile = tmp_path / "child.pid"

    class Interrupted(real_popen):
        def communicate(self, *a, **k):
            if k.get("timeout") is not None:
                deadline = time.time() + 10
                while not (pidfile.exists() and pidfile.read_text()) and time.time() < deadline:
                    time.sleep(0.05)
                raise KeyboardInterrupt
            return super().communicate(*a, **k)
    monkeypatch.setattr(subprocess, "Popen", Interrupted)
    code = f"import os, time; open({str(pidfile)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    with pytest.raises(KeyboardInterrupt):
        run_with_runtime_env([PY, "-c", code], timeout=30)
    child = int(pidfile.read_text())
    try:
        assert _gone(child), f"child {child} outlived the interrupt"
    finally:
        _reap(child)


def test_a_process_that_left_the_group_cannot_hang_the_caller(tmp_path):
    """A grandchild in its own session survives the kill and still holds stdout; a read to EOF
    after the kill would wait for it. subprocess.run does not read after the kill."""
    pidfile = tmp_path / "escaped.pid"
    code = ("import subprocess, sys, time\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],\n"
            "                     start_new_session=True)\n"
            f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
            "time.sleep(60)")
    t0 = time.monotonic()
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            run_with_runtime_env([PY, "-c", code], timeout=2)
        assert time.monotonic() - t0 < 30
    finally:
        if pidfile.exists():
            _reap(int(pidfile.read_text()))


def test_a_timeout_mid_character_is_still_a_timeout():
    """Codex's verify read, 2026-11-23: a cut inside a multi-byte character must not turn into
    UnicodeDecodeError, which no caller catches."""
    code = "import sys, time; sys.stdout.buffer.write(b'\\xe2\\x82'); sys.stdout.flush(); time.sleep(60)"
    with pytest.raises(subprocess.TimeoutExpired):
        run_with_runtime_env([PY, "-c", code], timeout=2)


def test_invalid_output_is_replaced_not_raised():
    """MUTATION: drop errors="replace" and the call raises UnicodeDecodeError."""
    r = run_with_runtime_env([PY, "-c", "import sys; sys.stdout.buffer.write(b'ok \\xff')"], timeout=30)
    assert r.stdout == "ok �"


def test_signed_out_agy_reads_as_a_sign_in_to_fix():
    """MUTATION: remove "not logged in" from the auth patterns and this reads UNKNOWN."""
    stderr = "error: not logged in and no controlling terminal"
    failure = classify_dispatch_failure(provider="antigravity", stderr=stderr)
    assert failure.kind is DispatchErrorKind.AUTH_FAILED
    assert describe_provider_failure("", stderr, 1).startswith("not authenticated")
