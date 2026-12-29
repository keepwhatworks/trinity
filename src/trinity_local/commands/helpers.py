"""Shared helpers used by multiple command modules."""
from __future__ import annotations

import errno
from pathlib import Path


def read_text_file(path: str | None) -> str:
    if not path:
        return ""
    try:
        return Path(path).expanduser().read_text(encoding="utf-8")
    except UnicodeDecodeError:      # said as every other file that cannot be read
        raise OSError(errno.EILSEQ, "not UTF-8 text", path) from None


