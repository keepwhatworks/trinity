from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
import re
import shutil
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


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


_TERMINAL_CODES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[\]PX^_][^\x07\x1b]*(?:\x1b\\|\x07)|\x1b[=>]|[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def counted(n: int, one: str, many: str = "") -> str:
    """"1 claim", "3 claims"; `many` for a word that takes more than an s."""
    return f"{n:,} {one if n == 1 else many or one + 's'}"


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


def in_words(exc: BaseException) -> str:
    """An error for a person: what the system says and the file, without Python's number for it."""
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror + (f": {exc.filename}" if exc.filename else "")
    return str(exc) or type(exc).__name__


def now_iso() -> str:
    """The current UTC time as an ISO 8601 string with second precision."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parsed_json(text: str) -> Any:
    """What the text holds, or None when it is no JSON. A number of thousands of digits and a value nested a thousand deep are
    JSON, and Python refuses both with errors of their own: one such line cost a whole transcript, and one such file the
    start of the server."""
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _open_private(path: Path, flags: int) -> int:
    """Open a file of Trinity's, made for this account only whatever the folder and the umask allow. One that an earlier
    version left readable for others is closed too."""
    fd = os.open(path, flags | os.O_CREAT, 0o600)
    if os.fstat(fd).st_mode & 0o077:
        with contextlib.suppress(OSError):      # a drive that keeps no modes says so by refusing
            os.chmod(path, 0o600)
    return fd


@contextlib.contextmanager
def file_lock(path: Path, wait_s: float = 0.0) -> Iterator[bool]:
    """Yields whether this process holds the lock: on a file of its own, or on a folder, where it leaves nothing behind.
    The system lets go of it when the process ends, however it ends."""
    from .state_paths import made
    made(path.parent)           # with a lock or without: the caller writes there next
    try:
        import fcntl
    except ImportError:         # native Windows: no lock, so nobody is turned away
        yield True
        return
    until = time.monotonic() + wait_s
    fd = os.open(path, os.O_RDONLY) if path.is_dir() else _open_private(path, os.O_WRONLY | os.O_APPEND)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    yield False
                    return
                time.sleep(0.05)
            except OSError:     # a drive that has no locks: as on Windows, "somebody else has it" would be said forever
                break
        yield True
    finally:
        os.close(fd)


def autoscan_disabled() -> bool:
    """TRINITY_AUTOSCAN_DISABLED stops Trinity from reading transcripts by itself. Tests and CI set
    it. Empty, "0" and "false" leave the reading on."""
    return os.environ.get("TRINITY_AUTOSCAN_DISABLED", "").strip() not in ("", "0", "false", "False")


def stable_id(prefix: str, *parts: str) -> str:
    """Derive a deterministic short ID from a prefix and variable-length key parts."""
    digest = hashlib.sha1("|".join(parts).encode("utf-8", "replace")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def append_private_line(path: Path, line: str) -> None:
    """Append one line to a file only this account can read. When a crash cut the last line short, the new one does not
    join it: both were lost."""
    from .state_paths import made
    made(path.parent)
    with os.fdopen(_open_private(path, os.O_RDWR | os.O_APPEND), "ab+") as f:
        f.write((after_a_cut_line(f) + line + "\n").encode("utf-8"))


def after_a_cut_line(f: Any) -> str:
    """A line end when the file, open to read and append in bytes, does not end with one."""
    size = f.seek(0, os.SEEK_END)
    return "\n" if size and (f.seek(size - 1), f.read(1))[1] != b"\n" else ""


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

    Only this account may read what is made: a council's texts lay open to others in a state folder that was there
    before with a wider mode. A file outside that folder is not Trinity's, and keeps the mode it has.
    """
    from .config import trinity_home
    from .state_paths import made
    made(path.parent)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp.unlink(missing_ok=True)
        with os.fdopen(_open_private(tmp, os.O_WRONLY | os.O_EXCL), "w", encoding=encoding) as f:       # never through a link that lies there
            if trinity_home() not in path.parents and path.exists():
                shutil.copymode(path, tmp)
            f.write(content)
        tmp.replace(path)
    finally:
        # If the rename failed, clean up the leftover tmp so the dir
        # doesn't accumulate orphans on repeated failures.
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def write_new(path: Path, content: str) -> bool:
    """Make a file whole, for this account only; False when there is one already, and that one stays. Opened first and
    then written, it lay empty for a moment: another command read it as broken, and one that was stopped left it so."""
    from .state_paths import made
    made(path.parent)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp.unlink(missing_ok=True)
        with os.fdopen(_open_private(tmp, os.O_WRONLY | os.O_EXCL), "w", encoding="utf-8") as f:       # never through a link that lies there
            f.write(content)
        try:
            os.link(tmp, path)
        except FileExistsError:
            return False
        except OSError:             # a drive that has no links
            try:
                with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                    f.write(content)
            except FileExistsError:
                return False
        return True
    finally:
        tmp.unlink(missing_ok=True)
