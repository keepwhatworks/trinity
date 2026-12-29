"""`ingest-recent`: read new transcripts now. Trinity also does this once a day by itself (stale_pass.py)."""
from __future__ import annotations

import argparse
import json
import sys

from ..registry import INGEST_SOURCES


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    ip = subparsers.add_parser(
        "ingest-recent",
        help="Read what is new in your transcripts now (Trinity also does this once a day by itself).",
    )
    ip.add_argument("--source", action="append", dest="sources", choices=list(INGEST_SOURCES), default=[])
    ip.add_argument("--deadline", type=float, default=10.0, help="Max seconds to spend reading (default: 10). It first loads what is stored, and waits as "
                         "long again when another Trinity is reading")
    ip.set_defaults(handler=handle_ingest_recent)


def handle_ingest_recent(args: argparse.Namespace) -> int:
    from ..stale_pass import run_stale_pass
    result = run_stale_pass(wait_s=args.deadline, sources=args.sources, deadline_s=args.deadline)
    if result is None:
        print("trinity-local ingest-recent: another Trinity is reading them now", file=sys.stderr)
        return 1
    print(json.dumps(result.to_dict(), indent=2))
    return 0
