"""Provider adapter discovery and status.

Checks which provider CLIs are available, their versions, and transcript paths.
Used by ``trinity-local status`` to render the provider-adapter table.
(The dedicated ``adapters`` CLI verb was retired 2026-05-27 — see
``retired_names.py``.)
"""
from __future__ import annotations

import re
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .dispatch_errors import quota_banner_kind
from .ingest import ANTIGRAVITY_TRANSCRIPT_GLOB
from .runtime_env import run_with_runtime_env, which_on_runtime_path
from .watch_runtime import _source_root


@dataclass
class AdapterStatus:
    """Status of a single provider adapter."""
    provider: str
    cli_name: str
    installed: bool
    version: str | None = None
    transcript_root: str | None = None
    transcript_count: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


_PROVIDER_SPECS: list[dict[str, Any]] = [
    {
        "provider": "claude",
        "cli_name": "claude",
        "version_args": ["claude", "--version"],
        "transcript_root": lambda: _source_root("claude"),
        "glob": "**/*.jsonl",
    },
    {
        "provider": "codex",
        "cli_name": "codex",
        "version_args": ["codex", "--version"],
        "transcript_root": lambda: _source_root("codex"),
        "glob": "**/rollout-*.jsonl",
    },
    {
        "provider": "antigravity",
        "cli_name": "agy",
        "version_args": ["agy", "--version"],
        # The same glob ingest parses, as each root is the one it reads. This used to
        # be conversations/*.pb; agy now keeps .db files there, so status said
        # 0 agy transcripts while ingest read every one. The legacy gemini
        # CLI's `~/.gemini/tmp` sessions are obsolete; import them once with
        # `import-export ~/.gemini/tmp`.
        "transcript_root": lambda: _source_root("antigravity"),
        "glob": ANTIGRAVITY_TRANSCRIPT_GLOB,
    },
    {
        "provider": "cowork",
        "cli_name": "claude-desktop",
        "version_args": None,  # No CLI version command — desktop app
        "transcript_root": lambda: _source_root("cowork"),
        "glob": "**/local_*.json",
    },
]


_ASKED: dict[tuple[str, ...], tuple[float, tuple[str | None, bool, str | None]]] = {}


def version_of(*args: str) -> tuple[str | None, bool, str | None]:
    """(version, is it there, what went wrong) of `args`, asked once for the several rows of one `status`."""
    program = (which_on_runtime_path(args[0]) or args[0], *args[1:])
    at, said = _ASKED.get(program, (0.0, None))
    if said is None or time.monotonic() - at > 5:
        said = _run_version(list(args))
        _ASKED[program] = (time.monotonic(), said)
    return said


def _run_version(args: list[str]) -> tuple[str | None, bool, str | None]:
    """A CLI that is there and fails is not "not in PATH", and a usage-limit notice printed with exit 0 is not a version."""
    cli = args[0]
    try:
        result = run_with_runtime_env(args, capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        return None, False, f"{cli} not found in PATH"
    except subprocess.TimeoutExpired:
        return None, True, f"{cli} is installed, but `{cli} --version` gave no answer in 10 seconds"
    except OSError as exc:
        return None, True, f"{cli} is there but does not start: {exc.strerror or exc}"
    line = next(iter((result.stdout or result.stderr or "").strip().splitlines()), "").strip()
    if result.returncode == 0 and re.search(r"(?<!\d)\d+\.\d+", line) and not re.match(r"\[?\s*\{", line) and quota_banner_kind(line) is None:       # an error in JSON can name one
        return line, True, None
    return None, True, f"{cli} is installed, but `{cli} --version` failed (exit {result.returncode}): {line[:120] or 'no output'}"


def _count_transcripts(root: Path, glob: str) -> int:
    """Count transcript files under a root directory."""
    if not root.exists():
        return 0
    try:
        return sum(1 for _ in root.glob(glob))
    except OSError:
        return 0


def check_adapter(spec: dict[str, Any]) -> AdapterStatus:
    """Check one provider adapter."""
    provider = spec["provider"]
    cli_name = spec["cli_name"]
    transcript_root: Path = spec["transcript_root"]()
    glob = spec["glob"]

    # Check CLI availability
    version = None
    installed = False
    error = None

    transcript_count = _count_transcripts(transcript_root, glob)
    if spec["version_args"]:
        version, installed, error = version_of(*spec["version_args"])
    else:
        # A desktop app has no version to ask for. Its folder alone is what an app that was removed leaves behind.
        installed = transcript_count > 0
        if not installed:
            error = f"No transcript in {transcript_root}"

    return AdapterStatus(
        provider=provider,
        cli_name=cli_name,
        installed=installed,
        version=version,
        transcript_root=str(transcript_root) if transcript_root.exists() else None,
        transcript_count=transcript_count,
        error=error,
    )


def check_all_adapters() -> list[AdapterStatus]:
    """Check all known provider adapters.

    Each check_adapter runs a `<cli> --version` subprocess + a
    transcript-dir glob count — independent per provider. Sequential
    cost on the real install: ~290ms (3 subprocs × ~70ms + claude's
    39K-file glob ~100ms). Parallel cost: ~110ms wall (bounded by
    claude's count). Saves ~180ms.
    """
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=len(_PROVIDER_SPECS)) as ex:
        return list(ex.map(check_adapter, _PROVIDER_SPECS))
