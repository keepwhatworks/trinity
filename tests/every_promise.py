"""What a text says you get, against what you get.

test_every_name_in_a_text.py asks whether a named thing exists. This runs the program and compares: the fields a tool
says it returns, the examples and settings blocks a page shows, the numbers it gives for what is sent, and how many labs
see it. A new field, example or number is covered when it is written."""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path

from tests.every_corner import ADDS, _adjust, _sh
from tests.every_run import CLAIM, Q
from tests.lab_says import Says, _verdict
from tests.world import LABS, TREE, World

Check = Callable[[Path], list[str]]


def _tools(w: World) -> list[dict]:
    """The tools as an agent is told of them, by the running server."""
    run = w.mcp("", {}, method="tools/list")
    return ((run.result or {}).get("raw") or {}).get("tools") or []


def _keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, str):
        return {value} | set(re.findall(r"^(\w+):", value))         # a state, or `would_skip: a relevant test is green`
    return {k for v in value for k in _keys(v)} if isinstance(value, list) else set()


CHECKED = {"look_at": "m.py", "command": "cat m.py", "go_on_if": "one writer", "otherwise": "use Postgres"}
SPLIT = {"claim": "Files are simpler to back up.", "providers_for": ["claude"], "providers_against": ["codex"], "why_matters": "Backups run every night.",
         "resolution": "unresolved", "check": {"procedure": "restore one", "decision_rule": "under a minute"}}


def _full(w: World) -> None:
    """The labs so that a council has every field it can have: one lab gives nothing, and the chairman fills in everything."""
    w.set(antigravity="crash")
    full = _verdict(first_check=CHECKED, disagreed_claims=[SPLIT], runner_up="claude", task_type="architecture")
    w.says(chair=True, claude=Says("all", "Use SQLite.\n```routing-json\n" + json.dumps(full) + "\n```"))


def _fields(root: Path) -> list[str]:
    """Every field a tool says it returns is in an answer of that tool. What it takes is not asked for."""
    w = World(root)
    tools = {t["name"]: t for t in _tools(w)}
    if len(tools) < 4:
        return [f"the server told of {sorted(tools)}"]
    _full(w)
    _adjust(w)
    asked = w.mcp("run_council", {"task": Q})
    council = str(asked.told.get("council_run_id") or asked.told.get("council_id") or "")
    test = {"id": "t", "kind": "test", "statement": "it adds one", "command": ADDS}
    got = {"run_council": [asked], "get_council_status": [w.mcp("get_council_status", {"council_run_id": council})],
           "trust": [w.mcp("trust", {"query": "files back up"}), w.mcp("trust", {})]}
    w.set(antigravity="good")
    got |= {"verify": [w.mcp("verify", {"criteria": [CLAIM, test], "diff": _sh(w, "git diff HEAD"), "cwd": str(w.project)})]}
    out = []
    for name, runs in got.items():
        words = tools[name]["description"]
        takes = {m for m in re.findall(r"\w+", json.dumps(tools[name]["inputSchema"]))}
        said = set(re.findall(r"`?\b([a-z]+(?:_[a-z]+)+)\b`?", words)) | set(re.findall(r"`([a-z]+)`", words)) | set(re.findall(r"^- ([a-z_]+)(?= ?[:{,])", words, re.M))
        said |= {key for phrase, key in SAID_IN_WORDS.items() if phrase in words}
        there = {k for r in runs for k in _keys(r.told)}
        out += [f"{name} says it returns `{x}`, and no answer of it has that" for x in sorted(said - takes - there - set(tools) - NOT_A_FIELD)]
    return out


# A field a description gives in words, and names that stand in one without being a field of the answer.
SAID_IN_WORDS = {"elapsed seconds": "elapsed_seconds"}
NOT_A_FIELD = {"exit", "claude", "codex", "antigravity", "low", "medium", "high", "xhigh", "no_verdict"}


def _status_words(root: Path) -> list[str]:
    """The states a council can be found in are the ones get_council_status lists."""
    w = World(root)
    words = next(t["description"] for t in _tools(w) if t["name"] == "get_council_status")
    listed = set((re.search(r"status \(([\w/]+)\)", words) or [None, ""])[1].split("/"))
    seen = set()
    for labs, chair in (({}, None), ({lab: "crash" for lab in LABS}, None), ({}, "I would rather not decide.")):
        w.set(**({lab: "good" for lab in LABS} | labs))
        if chair:
            w.says(chair=True, **{lab: Says("prose", chair) for lab in LABS})
        told = w.mcp("run_council", {"task": Q}).told
        newest = max((w.trinity / "portal_pages" / "status").glob("*.json"), key=lambda p: p.stat().st_mtime_ns)
        council = str(told.get("council_run_id") or told.get("council_id") or json.loads(newest.read_text()).get("council_id") or newest.stem.removeprefix("council_status_"))
        got = w.mcp("get_council_status", {"council_run_id": council}).told
        seen |= {str(x["status"]) for x in (told, got) if x.get("status")}
    return [f"a council is {s!r}, and get_council_status speaks of {sorted(listed)}" for s in sorted(seen - listed)] + (
        [f"only {sorted(seen)} came up: this situation checks nothing"] if len(seen) < 3 else [])


# ------------------------------------------------------------------------------- what a page shows

PAGES = ("README.md", "docs/install-deep.md", "docs/architecture.md", "docs/enterprise.md", "docs/telemetry-spec.md", "skills/trinity/SKILL.md",
         "plugins/trinity-local/README.md", "plugins/trinity-local/commands/council.md", "plugins/trinity-local/commands/verify.md")


def _blocks(kind: str) -> list[tuple[str, str]]:
    return [(p, b) for p in PAGES if (TREE / p).exists() for b in re.findall(rf"^```{kind}\n(.*?)^```", (TREE / p).read_text(encoding="utf-8"), re.M | re.S)]


def _shapes(value: object, path: str = "") -> set[str]:
    if isinstance(value, dict):
        return {f"{path}.{k}" for k in value} | {x for k, v in value.items() for x in _shapes(v, f"{path}.{k}")}
    return {x for v in value for x in _shapes(v, path + "[]")} if isinstance(value, list) else set()


def _examples(root: Path) -> list[str]:
    """A JSON example on a page is, where its keys are a verdict's, a part of a real record in the place the page names."""
    w = World(root)
    _full(w)
    w.run("plan", Q)
    record = next(iter((w.trinity / "council_outcomes").glob("council_*.json")), None)
    if record is None:
        return ["no council was written: this situation checks nothing"]
    real, out, seen = json.loads(record.read_text()), [], 0
    for page, text in _blocks("json"):
        shown = json.loads(text)
        if "winner" not in shown:
            continue
        seen += 1
        before = (TREE / page).read_text(encoding="utf-8").split(text)[0][-400:]
        place = re.search(r"`(\w+)` part of", before)
        part = real.get(place[1]) if place else real
        if gone := sorted(_shapes(shown) - _shapes(part)):
            out.append(f"{page} shows a record with {gone}; a real one{' has no such keys there' if place else ' has not, at its top'}")
    return out + ([] if seen else ["no page shows a verdict: this situation checks nothing"])


def _by_hand(root: Path) -> list[str]:
    """A settings block a page gives to paste holds what `install` writes for the same program."""
    w = World(root)
    w.run("install")
    out, seen = [], 0
    for page, text in _blocks("json"):
        if "mcpServers" not in text:
            continue
        seen += 1
        shown = json.loads(text)["mcpServers"]["trinity-local"]
        real = json.loads((w.home / ".claude.json").read_text())["mcpServers"]["trinity-local"]
        if shown.get("args") != real.get("args"):
            out.append(f"{page}: args {shown.get('args')} by hand, {real.get('args')} by install")
    codex = (w.home / ".codex" / "config.toml").read_text()
    ours = codex.split("[mcp_servers.trinity-local]")[-1].split("\n[")[0]
    real_keys = dict(re.findall(r"^(\w+)\s*=\s*(.+)$", ours, re.M))
    for page, text in _blocks("toml"):
        if "mcp_servers.trinity-local" not in text:
            continue
        seen += 1
        shown_keys = dict(re.findall(r"^(\w+)\s*=\s*(.+)$", text, re.M))
        out += [f"{page}: by hand `{k}` is {shown_keys.get(k)}, install writes {v}" for k, v in real_keys.items() if k != "command" and shown_keys.get(k) != v]
    return out + ([] if seen >= 2 else [f"{seen} blocks to paste were found: this situation checks nothing"])


WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}


def _promised(pattern: str) -> dict[str, int]:
    """The number each page gives in words of this shape."""
    out = {}
    for page in ("README.md", "docs/privacy.html"):
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", (TREE / page).read_text(encoding="utf-8"))) if (TREE / page).exists() else ""
        if m := re.search(pattern, text):
            out[page] = WORDS.get(m[1]) or int(m[1])
    return out


def _amounts(root: Path) -> list[str]:
    """How much a lens build and a council send is what the pages say, and one lab gets it when that lab answers."""
    w = World(root)
    w.history([f"MARK{i:03d} No, ship garden number {i} first and polish the shop later, because Ana waits." for i in range(400)])
    run = w.run("lens")
    typed = {m for c in run.calls for m in re.findall(r"MARK\d{3}", c["prompt"])}
    labs = {c["lab"] for c in run.calls}
    out = []
    # `lens` reads the prompts it samples and, apart from them, the replies: together at most both numbers.
    prompts, replies = _promised(r"(\d+) prompts"), _promised(r"up to (\d+) replies")
    if not prompts or not replies:
        out.append(f"README.md and docs/privacy.html give no number of prompts ({prompts}) or replies ({replies}) that `lens` sends")
    for page in prompts.keys() & replies.keys():
        if len(typed) > prompts[page] + replies[page]:
            out.append(f"{page} says {prompts[page]} prompts and up to {replies[page]} replies; {len(typed)} of the user's prompts were sent")
    if len(typed) < 100:
        out.append(f"{len(typed)} prompts were sent: this situation checks nothing")
    if len(labs) > 1:
        out.append(f"one lens build, every lab well: {sorted(labs)} got the user's prompts, the pages say one lab")
    (w.trinity / "memories").mkdir(parents=True, exist_ok=True)
    (w.trinity / "memories" / "lens.md").write_text("# Lens\n\n" + "\n".join(f"## TENSION{i} over that\n\nx\n" for i in range(20)))
    council = w.run("plan", Q)
    most = max(len(set(re.findall(r"TENSION\d+", c["prompt"]))) for c in council.calls)
    for page, n in _promised(r"up to (\w+) of its trade-offs").items():
        if most > n:
            out.append(f"{page} says up to {n} trade-offs, the chairman got {most}")
    return out


def _numbers(root: Path) -> list[str]:
    """One measurement has one value: a page or a tool gives a share only as one of the README's."""
    w = World(root)
    home = (TREE / "README.md").read_text(encoding="utf-8")
    known = set(re.findall(r"\b\d+(?:\.\d+)?%", home)) | {f"{a} of {b}" for a, b in re.findall(r"\b(\d+) of (?:the |its )?(\d+)\b", home)}
    said = {f"the tool {t['name']}": t["description"] for t in _tools(w)}
    agents = sorted((TREE / "plugins" / "trinity-local").glob("agents/*.md")) + sorted((TREE / "plugins" / "trinity-local").glob("commands/*.md")) + [TREE / "skills" / "trinity" / "SKILL.md"]
    said |= {str(p.relative_to(TREE)): p.read_text(encoding="utf-8") for p in agents if p.exists()}
    out = []
    for where, text in said.items():
        found = set(re.findall(r"\b\d+(?:\.\d+)?%", text)) | {f"{a} of {b}" for a, b in re.findall(r"\b(\d+) of (?:the |its )?(\d+)\b", text)}
        found |= {m for m in re.findall(r"\b(?:one|two|three|four|five) times? (?:in|out of) (?:two|three|four|five|six|ten)\b", text)}
        out += [f"{where} says {x!r}, a figure README.md does not give" for x in sorted(found - known - ONLY_THERE)]
    return out


# Measured, and told only to the agent that calls the tool.
ONLY_THERE = {"11%", "12 of 50"}


# What a feature was called in a text, for the ones that are gone. Removing a feature adds its words here; then
# each page, help text and description that still offers it is found.
RETIRED_WORDS = ("personal benchmarks?", "leaderboard", "elo", "trust.ledger", "launchpad", "share cards?", "side panel", "chrome extension",
                 "JSON-Schema", "embedding model", "topic basins?", "vocabulary", "learned router", "routing table", "scoreboard", "win rates?",
                 "rate (?:the|a) council", "auto-chain", "polish pass",
                 "never leaves? (?:this|your|the) machine")      # a council sends what it needs to the labs


def _descriptions(root: Path) -> list[str]:
    """What the package, the plugin and the marketplace say of it speaks of nothing that was removed."""
    said = {}
    for name in ("pyproject.toml", "plugins/trinity-local/.claude-plugin/plugin.json", ".claude-plugin/marketplace.json", "README.md", "docs/privacy.html",
                 "docs/index.html", "docs/architecture.md", "docs/install-deep.md", "docs/enterprise.md", "docs/telemetry-spec.md", "skills/trinity/SKILL.md",
                 "plugins/trinity-local/README.md", "docs/llms.txt"):
        if (TREE / name).exists():
            said[name] = (TREE / name).read_text(encoding="utf-8")
    w = World(root)
    said |= {f"the tool {t['name']}": t["description"] for t in _tools(w)}
    for verb in ("", "install", "lens", "plan", "verify", "trust", "status", "install-reflex", "uninstall", "config", "update", "export", "import-export"):
        said[f"trinity-local {verb} --help".replace("  ", " ")] = w.run(*([verb] if verb else []), "--help").out
    said["trinity-local telemetry-show --wire"] = w.run("telemetry-show", "--wire").out
    out = [f"{where} says nothing" for where, text in said.items() if not text.strip()]
    for where, text in said.items():
        plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
        for words in RETIRED_WORDS:
            if m := re.search(rf"[^.]{{0,60}}\b{words}\b[^.]{{0,40}}", plain, re.I):
                if not re.search(r"removed|no longer|there is no|used before|never built|was built|built that", m[0], re.I):
                    out.append(f"{where} speaks of {words!r}, which is gone: {m[0].strip()!r}")
    return out


def scenarios() -> Iterator[tuple[str, Check]]:
    yield "the fields the tools say they return", _fields
    yield "the states a council is said to have", _status_words
    yield "the examples on the pages", _examples
    yield "the settings to paste by hand", _by_hand
    yield "how much is sent, and to how many", _amounts
    yield "the figures the pages give", _numbers
    yield "nothing speaks of what is gone", _descriptions
