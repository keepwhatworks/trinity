"""`trust <topic>`: the past council disagreements on a topic, with who argued which side."""
from __future__ import annotations

import json

from ..utils import for_terminal


def register(subparsers):
    p = subparsers.add_parser(
        "trust", help="Past disagreements between the labs on a topic, and who argued which side.")
    p.add_argument("query", nargs="?", help="The topic. Without it, only the count is shown.")
    p.add_argument("--top-k", type=int, default=5, dest="top_k",
                   help="How many disagreements to show (default 5).")
    p.add_argument("--json", dest="as_json", action="store_true", help="Output as JSON.")
    p.set_defaults(handler=handle_trust)


def handle_trust(args):
    from ..disagreement_ledger import find_disagreements, load_disagreements

    query = (args.query or "").strip()
    if not query:
        n = len(load_disagreements())
        print(json.dumps({"cross_provider_disagreements": n}) if args.as_json else
              f"The labs have split on {n} claim{'s' if n != 1 else ''} in your councils. "
              "Search them with `trinity-local trust \"<topic>\"`." if n else
              "No split between labs on record yet. They come from your councils: `trinity-local plan \"<a question>\"`.")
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
        print(for_terminal(f"- {d['claim']}"))
        if d["why_matters"]:
            print(for_terminal(f"    why it matters: {d['why_matters']}"))
        print(f"    for: {', '.join(d['providers_for'])}   against: {', '.join(d['providers_against'])}   "
              f"chairman picked: {d['chairman_winner'] or 'nobody'}")
        print(f"    matched: {', '.join(d['matched'])}   {d['council_id']}   {d['at'][:10]}")
    return 0
