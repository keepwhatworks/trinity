"""`trust <topic>`: the past council disagreements on a topic, with who argued which side."""
from __future__ import annotations

import argparse
import json
import sys

from ..config import trinity_command
from ..utils import counted


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = subparsers.add_parser(
        "trust", help="Past disagreements between the labs on a topic, and who argued which side.")
    p.add_argument("query", nargs="?", help="The topic. Without it, only the count is shown.")
    p.add_argument("--top-k", type=int, default=5, dest="top_k",
                   help="How many disagreements to show (default 5).")
    p.add_argument("--json", dest="as_json", action="store_true", help="Output as JSON.")
    p.set_defaults(handler=handle_trust)


def handle_trust(args: argparse.Namespace) -> int:
    from ..disagreement_ledger import find_disagreements, load_disagreements

    if args.top_k < 1:
        print("trinity-local trust: --top-k is how many to show, at least 1", file=sys.stderr)
        return 2
    query = (args.query or "").strip()
    if not query:
        n = len(load_disagreements())
        print(json.dumps({"cross_provider_disagreements": n}) if args.as_json else
              f"The labs have split on {counted(n, 'claim')} in your councils. "
              "Search them with `trinity-local trust \"<topic>\"`." if n else
              f"No split between labs on record yet. They come from your councils: `{trinity_command()} plan \"<a question>\"`.")
        return 0
    found = find_disagreements(query, top_k=args.top_k)
    if args.as_json:
        print(json.dumps({"query": query, "disagreements": found}, indent=2))
        return 0
    if not found:
        print(f"No past disagreement shares a word with: {query}   (single letters and words like \"the\" are not looked for)")
        return 0
    print(f"Where the labs split on: {query}\n")
    for d in found:
        print(f"- {d['claim']}")
        if d["why_matters"]:
            print(f"    why it matters: {d['why_matters']}")
        print(f"    for: {', '.join(d['providers_for'])}   against: {', '.join(d['providers_against'])}   "
              f"strongest answer of that council: {d['chairman_winner'] or 'nobody'}")
        print(f"    matched: {', '.join(d['matched'])}   {d['council_id']}   {d['at'][:10]}")
    return 0
