"""Verbs and flags that no longer exist, and what to use instead ("" when nothing replaces them).

`main` looks a mistyped or stale verb up here and exits 0 with the hint: a launchd or cron job
that still calls a removed verb would otherwise be restarted forever on argparse's exit 2, which
once wrote 250 MB of errors on a real install. The history of each removal is in CHANGELOG.md
and at the git tag archive/2026-12-22.
"""
from __future__ import annotations

import re

_PAGE = "each council's own page, ~/.trinity/review_pages/<council id>.html"

RETIRED_VERBS: dict[str, str] = {
    # The browser pages, share cards and Chrome extension (2026-12-22).
    "portal-html": _PAGE,
    "serve": _PAGE,
    "open-review": _PAGE,
    "review-link": _PAGE,
    "council-start": "plan",
    "council-stop": "Ctrl-C in the terminal that runs `plan`",
    "council-share": "",
    "me-card": "",
    "install-extension": "import-export, which reads official ChatGPT, Claude and Gemini exports",
    "install-launcher": "",
    "extension": "",
    # The lens upkeep, topics, vocabulary and the embedding model (2026-12-22).
    "choose": "",
    "download-embedder": "",
    "dream": "lens",
    "install-skill": "",
    "lens-acts": "",
    "lens-generators": "",
    "lens-health": "status",
    "lens-import": "",
    "lens-prompt": "",
    "lens-resync": "lens",
    "lens-skill": "",
    "lens-stop": "Ctrl-C in the terminal that runs `lens`",
    "vocabulary": "",
    # Model scoring and the sub-agent writer (2026-12-22).
    "eval-prompt": "",
    "eval-import": "",
    "eval-replay": "",
    "eval-build": "",
    "eval-stats": "",
    "eval-run": "",
    "eval-show": "",
    "eval-judge-check": "",
    "eval-audit": "",
    "eval-selfpref": "",
    "install-agent": "the trinity-local plugin, which carries the same trinity-verify agent",
    # Earlier removals.
    "adapters": "status",
    "auto-chain-disable": "",
    "auto-chain-enable": "",
    "auto-open-disable": "",
    "auto-open-enable": "",
    "bootstrap-pairs": "lens",
    "bundle-create": "",
    "cache-clear": "",
    "cache-stats": "",
    "consolidate": "",
    "core-show": "cat ~/.trinity/core.md",
    "cortex-override": "",
    "council-last": "",
    "council-rate": "",
    "debug": "",
    "decision-log": "",
    "depth-show": "",
    "distill": "lens",
    "doctor": "status",
    "features": "ingest-recent",
    "install-app": "",
    "install-hooks": "lens",
    "launch-create": "",
    "me-build": "lens",
    "merges-show": "",
    "metric": "",
    "polish-auto-disable": "",
    "polish-auto-enable": "",
    "replay-history": "",
    "review": "verify",
    "seed-from-taste-terminal": "import-export",
    "shortcut-install": "",
    "stats": "status",
    "task-create": "",
    "task-show": "",
    "task-sync": "",
    "telemetry-endpoint": "",
    "trust-init": "",
    "trust-show": "",
    "unrated": "",
    "watch-loop": "ingest-recent",
    "watch-once": "ingest-recent",
}

# Flags that went on 2026-12-22 from commands that stay. Old help texts told people to use some of them.
_LENS = ("--acts", "--deep", "--dry-run", "--force", "--generators", "--k-basins", "--only-distill", "--resync",
         "--setup", "--stop")
RETIRED_FLAGS: dict[str, tuple[str, ...]] = {
    "lens": _LENS, "lens-build": _LENS, "lens-setup": _LENS,
    "plan": ("--status-token",), "council": ("--status-token",), "council-launch": ("--status-token",),
    "trust": ("--build", "--dissent", "--force", "--silver"),
    "update": ("--deps", "--json", "--skill-dir"),
    "import-export": ("--batch-size", "--dim"),
}


def flag_hint(verb: str, rest: list[str]) -> str | None:
    """One line when `rest`, what follows a live `verb`, uses a flag that verb lost. It points at the help, not
    at the command without the flag: `lens --stop` must not start a build."""
    options = rest[:rest.index("--")] if "--" in rest else rest      # after "--" everything is text
    gone = next((a.split("=")[0] for a in options if a.split("=")[0] in RETIRED_FLAGS.get(verb, ())), None)
    return gone and (f"trinity-local: `{verb} {gone}` was removed. "
                     f"`trinity-local {verb} --help` shows what it does now.")


def names_a_retired_verb(text: str) -> bool:
    """Whether `text`, a skill file an older version installed, still tells its reader to run one."""
    return any(verb in RETIRED_VERBS for verb in re.findall(r"trinity-local ([a-z][a-z-]+)", text))


def hint(verb: str) -> str:
    """One line for whoever still calls `verb`."""
    instead = RETIRED_VERBS[verb]
    if not instead:
        return f"trinity-local: `{verb}` was removed; nothing replaces it."
    shown = instead if " " in instead else f"`trinity-local {instead}`"
    return f"trinity-local: `{verb}` was removed. Use {shown}."
