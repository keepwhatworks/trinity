from __future__ import annotations

import contextlib
import hashlib
import os
import threading
import re
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path


# Standing constraint #43102d25 — error strings that reach a user-facing surface
# must be TYPE-only honest: NEVER leak a raw `{exc}` carrying an absolute
# filesystem path, an `[Errno N]`, a Python type name, or a traceback frame. A council
# member's failure detail is the main path: `update_member_failure(..., str(exc))` puts it in the
# council's status, which users and agents read.
_ABS_PATH_RX = re.compile(
    r"(?:[A-Za-z]:)?[/\\](?:Users|home|private|tmp|var|root|opt|usr|Library)"
    r"[/\\][^\s'\"]*"
)
_ERRNO_RX = re.compile(r"\[Errno\s*-?\d+\]\s*")
# A leading "pkg.mod.SomeError:" / "SomeError:" traceback line — capture the
# human-readable tail so a diagnosable summary survives without the type name.
_PY_EXC_RX = re.compile(
    r"^(?:[A-Za-z_][\w.]*\.)?([A-Z][A-Za-z0-9]*(?:Error|Exception|Warning))\s*:?\s*"
)


_TERMINAL_CODES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[\]PX^_].*?(?:\x1b\\|\x07)|\x1b[=>]|[\x00-\x08\x0b-\x1f\x7f-\x9f]", re.DOTALL)


def for_terminal(text: str) -> str:
    """A model's words without the codes a terminal obeys: one of them sets the clipboard, others hide or rewrite text."""
    return _TERMINAL_CODES.sub("", text.replace("\r\n", "\n"))


def safe_error_message(raw: object, *, fallback: str = "the command failed") -> str:
    """Map an arbitrary error string to a TYPE-only, leak-free message.

    Strips absolute filesystem paths, `[Errno N]` codes, a leading Python
    exception type name, and traceback frames — anything that leaks an internal
    or that a non-technical user can't act on. Keeps already-clean short
    messages (`bundle not found`, `usage limit reached`, hyphenated type slugs
    like `native-host-unavailable`) intact. Always returns a non-empty honest
    string so the surface never paints a raw traceback.
    """
    text = str(raw or "").strip()
    if not text:
        return fallback
    # Multi-line traceback → keep only the most informative (last non-empty,
    # non-frame) line; a "File ..." frame is pure path noise.
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if lines:
        non_frame = [ln for ln in lines if not ln.startswith('File "')
                     and not ln.startswith("Traceback")]
        text = (non_frame or lines)[-1]
    text = _PY_EXC_RX.sub("", text)
    text = _ERRNO_RX.sub("", text)
    text = _ABS_PATH_RX.sub("a local file", text)
    text = text.strip().strip(":").strip()
    text = re.sub(r"['\"]\s*a local file\s*['\"]", "a local file", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text or fallback


def now_iso() -> str:
    """The current UTC time as an ISO 8601 string with second precision."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@contextlib.contextmanager
def file_lock(path: Path, wait_s: float = 0.0) -> Iterator[bool]:
    """Yields whether this process holds the lock. The system lets go of it when the process ends, however it ends."""
    try:
        import fcntl
    except ImportError:         # native Windows: no lock, so nobody is turned away
        yield True
        return
    until = time.monotonic() + wait_s
    with path.open("a") as fh:
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= until:
                    yield False
                    return
                time.sleep(0.05)
        yield True


def autoscan_disabled() -> bool:
    """TRINITY_AUTOSCAN_DISABLED stops Trinity from reading transcripts by itself. Tests and CI set
    it. Empty, "0" and "false" leave the reading on."""
    return os.environ.get("TRINITY_AUTOSCAN_DISABLED", "").strip() not in ("", "0", "false", "False")


def stable_id(prefix: str, *parts: str) -> str:
    """Derive a deterministic short ID from a prefix and variable-length key parts."""
    digest = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def append_private_line(path: Path, line: str) -> None:
    """Append one line to a file only this account can read, whatever the folder allows. A file an
    earlier version left readable is closed too."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        if os.fstat(f.fileno()).st_mode & 0o077:
            os.chmod(path, 0o600)
        f.write(line + "\n")


def codex_home() -> Path:
    """Where Codex keeps its config, sign-in, instructions and sessions."""
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()


def atomic_write_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """Write ``content`` to ``path`` atomically via tmp+rename.

    Why: ``path.write_text(content)`` can leave a half-written file on disk
    if the process is killed mid-write (crash, OOM, disk full, signal). The
    consumer then sees an invalid file at the canonical path. Atomic
    rename means readers always see either the old content or the full new
    content — never a partial write.

    The tmp name carries the process and the thread, so two concurrent
    writers never share a tmp file. Last-rename
    wins on the target path, but each writer's bytes were complete.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp.write_text(content, encoding=encoding)
        tmp.replace(path)
    finally:
        # If the rename failed, clean up the leftover tmp so the dir
        # doesn't accumulate orphans on repeated failures.
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
