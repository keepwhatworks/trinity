"""Open a file with the system's default program: `open` on macOS, `xdg-open` on Linux, and the web browser if those
fail or there is neither (on Windows it asks the system itself, with no command line to quote for)."""
from __future__ import annotations

import platform
import shutil
import subprocess
import webbrowser
from pathlib import Path


_OPENERS = {"darwin": "open", "linux": "xdg-open"}


def open_path(path: str | Path) -> bool:
    """True when the system took the file: an opener that failed, or hung, opened nothing."""
    target = Path(path).expanduser().resolve()
    try:
        opener = _OPENERS.get(platform.system().lower())
        if opener and shutil.which(opener):  # noqa: TID251 -- a program of the system
            done = subprocess.run([opener, str(target)], capture_output=True, text=True, check=False, timeout=15)  # noqa: TID251 -- what it opens stays open
            if done.returncode == 0:
                return True
        return webbrowser.open(target.as_uri())
    except Exception:
        return False
