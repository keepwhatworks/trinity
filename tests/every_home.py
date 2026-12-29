"""What the program keeps, over time: an update from the last release, transcripts read in pieces, each printed id,
the words a disagreement can be found by, a page that cannot be opened, and what is said and sent about usage."""
from __future__ import annotations

import http.server
import itertools
import json
import os
import re
import shlex
import shutil
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

from tests.every_run import CLAIM, DIFF, Q
from tests.lab_says import Says, _verdict
from tests.world import LABS, World, broken, previous

Check = Callable[[Path], list[str]]


def _files(w: World) -> None:
    (w.project / "criteria.json").write_text(json.dumps([CLAIM]))
    (w.project / "change.diff").write_text(DIFF)


# ------------------------------------------------------------------------------- an update from the last release

def _updated(back: int = 1, **env: str) -> Check:
    """Used with the last release, updated, used on, removed: what the user had is there again, and nothing of either."""
    def go(root: Path) -> list[str]:
        old = previous(back)
        if old is None:
            return ["the last release is not there to update from: fetch the tags"] if os.environ.get("CI") else []
        w = World(root, env={k: v.replace("HOME", str(root.resolve() / "Ana's Mac" / "home")) for k, v in env.items()})
        _files(w)
        w.history([f"No, ship garden number {i} first and polish the shop later, because Ana waits for it this week." for i in range(24)])
        before, new = w.files(), w.env["PYTHONPATH"]
        w.env["PYTHONPATH"] = str(old)
        for argv in (("install",), ("plan", Q), ("ingest-recent",)):
            w.run(*argv)
        for left in w.tmp.iterdir():        # what the old release leaves in the temporary folder is not the new one's
            shutil.rmtree(left, True) if left.is_dir() else left.unlink()
        w.env["PYTHONPATH"] = new
        out = []
        for argv in (("status",), ("install", "--check"), ("plan", Q), ("trust", "files back up"), ("install",), ("status",), ("lens",)):
            run = w.run(*argv)
            # A folder of its own for Codex or Trinity is one it may write in; the rules know the usual ones.
            out += [f"[after the update, {' '.join(argv)[:20]}] {x}" for x in broken(run) if not re.search(r" (?:codex|trinity) place\b", x)]
        councils = re.search(r"Councils:\s+(\d+)", w.run("status").said)
        if not councils or councils[1] != "2":
            out.append(f"one council before the update and one after it: status counts {councils and councils[1]}")
        gone = w.run("uninstall", "--yes", "--include-data")
        if gone.code:
            out.append(f"uninstall after an update: exit {gone.code}: {gone.said.strip()[-300:]}")
        after = w.files()
        named = gone.said
        for path in sorted(before.keys() | after.keys()):
            if before.get(path) != after.get(path) and Path(path).name not in named:
                state = "is left" if path not in before else "is gone" if path not in after else "is not what it was"
                if not (after.get(path, ("",))[0] == "dir" and state == "is left" and not any(p.startswith(path + "/") for p in after)):
                    out.append(f"after uninstall {path} {state}")
                elif path.startswith((".trinity", "Library")):
                    out.append(f"after uninstall the empty folder {path} is left")
        return out
    return go


def _guard_over_an_update(root: Path) -> list[str]:
    """A guard the user approved goes on guarding after an update, or the next check says that it does not."""
    old = previous()
    if old is None:
        return []
    w = World(root)
    _files(w)
    (w.project / ".trinity").mkdir()
    (w.project / ".trinity" / "guards.json").write_text(json.dumps([{"id": "g", "kind": "test", "statement": "it holds", "command": "exit 1"}]))
    new, w.env["PYTHONPATH"] = w.env["PYTHONPATH"], str(old)
    w.run("verify", "--allow-guards", "--cwd", str(w.project))
    w.env["PYTHONPATH"] = new
    run = w.run("verify", "--diff", "change.diff", "--criteria", "criteria.json")
    return [] if run.out.startswith("STOP") or "guards" in run.said else [f"the approved red guard is silent after an update: {run.said[:300]!r}"]


# ------------------------------------------------------------------------------- transcripts read in pieces

def _prompts(w: World) -> dict[str, tuple]:
    path = w.trinity / "prompts" / "prompt_nodes.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8", errors="replace").splitlines()] if path.exists() else []
    last = {r["id"]: r for r in rows}
    return {(r.get("provider"), r["text"]): ((r.get("following_assistant_text") or "")[:60], r.get("model")) for r in last.values()}


SAME_START = "Please look at the garden plan for the shop in the old street and tell me what you would do first. " * 3


def _in_pieces(lab: str, where: str) -> Check:
    """A transcript read while its conversation goes on gives, in the end, what it gives when read once."""
    texts = [f"No, ship garden number {i} first and polish the shop later, because Ana waits." for i in range(6)] + [SAME_START + "Garden A.", SAME_START + "Garden B."]

    def go(root: Path) -> list[str]:
        once, twice = World(root / "a"), World(root / "b")
        name = {"claude": ".claude/projects/-my-project/s1.jsonl", "codex": ".codex/sessions/2026/06/02/rollout-2026-06-02T10-00-00-c1.jsonl"}[lab]
        for w in (once, twice):
            w.history(texts + texts)
        once.run("ingest-recent")
        path = twice.home / name
        whole = path.read_bytes()
        lines = whole.splitlines(keepends=True)
        cuts = {"after each line": [b"".join(lines[:i]) for i in range(1, len(lines))],
                "in the middle of a line": [b"".join(lines[:i]) + lines[i][:len(lines[i]) // 2] for i in range(1, len(lines), 2)],
                "after a prompt": [b"".join(lines[:i]) for i in range(1, len(lines)) if b'"user"' in lines[i - 1]]}[where]
        for n, part in enumerate([*cuts, whole]):
            path.write_bytes(part)
            os.utime(path, (1_790_000_000 + n, 1_790_000_000 + n))
            twice.run("ingest-recent")
        a, b = _prompts(once), _prompts(twice)
        out = [f"read once it has {t[1][-60:]!r}, read in pieces it has not" for t in a.keys() - b.keys()]
        out += [f"read in pieces it has {t[1][-60:]!r}, read once it has not" for t in b.keys() - a.keys()]
        out += [f"{t[1][-50:]!r} is {a[t]} read once and {b[t]} read in pieces" for t in a.keys() & b.keys() if a[t] != b[t]]
        return out + ([f"{len(a)} prompts were read: this situation checks nothing"] if len(a) < 4 else [])
    return go


def _bad_row(root: Path) -> list[str]:
    """One row that cannot be read costs that row, in every file that is read row by row."""
    out = []
    for name in ("prompts/prompt_nodes.jsonl", "prompts/dispatched_prompts.jsonl", "verify_concerns.jsonl", "analytics/verify_runs.jsonl"):
        for n, bad in enumerate((b'{"id": ["x"], "text": "y"}\n', b'\xff\xfe\n', b'{"id": "cu', b'[]\n', b'null\n')):
            w = World(root / f"{name.replace('/', '-')}{n}")
            _files(w)
            w.history([f"No, ship garden number {i} first and polish the shop later, because Ana waits for it this week." for i in range(24)])
            w.run("ingest-recent")
            w.run("verify", "--diff", "change.diff", "--criteria", "criteria.json")
            path = w.trinity / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(bad + (b"" if bad.endswith(b"\n") else b"\n") + (path.read_bytes() if path.exists() else b""))
            for argv in (("ingest-recent",), ("status",), ("lens",)):
                run = w.run(*argv)
                out += [f"a bad row in {name}: [{argv[0]}] {x}" for x in broken(run)]
                if run.code and argv[0] != "status":
                    out.append(f"a bad row in {name} stops `{argv[0]}`: {run.said.strip()[-200:]}")
            break_after = 2 if name.startswith("prompts") else 1
            if n >= break_after:
                break
    return out


# ------------------------------------------------------------------------------- ids, and words to find it by

def _each_id(how: str) -> Check:
    """Every id a council prints can be asked for, and tells the same council."""
    def go(root: Path) -> list[str]:
        w = World(root)
        if how == "no verdict":
            w.says(chair=True, **{lab: Says("prose", "I would rather not decide.") for lab in LABS})
        elif how == "nobody answers":
            w.set(**{lab: "crash" for lab in LABS})
        run = w.mcp("run_council", {"task": Q})
        ids = set(re.findall(r"\b(?:council|bundle)_[0-9a-f]{8,}", run.out))
        for p in (w.trinity / "portal_pages" / "status").glob("*.json"):
            state = json.loads(p.read_text())
            ids |= {i for i in (state.get("council_id"), state.get("bundle_id")) if i}
        told = run.told if isinstance(run.told, dict) else {}
        want = told.get("status")
        out = [] if ids else ["no id anywhere: this situation checks nothing"]
        for i in sorted(ids):
            got = w.mcp("get_council_status", {"council_run_id": i})
            said = got.told if isinstance(got.told, dict) else {}
            if said.get("status") in (None, "unknown", "running"):
                out.append(f"{i} was printed, and get_council_status says {str(said.get('status') or got.told)[:160]!r}")
            elif want and said["status"] != want:
                out.append(f"run_council said {want!r}, get_council_status({i}) says {said['status']!r}")
            if (told.get("outcome") or {}).get("decision") and (said.get("outcome") or {}).get("decision") != told["outcome"]["decision"]:
                out.append(f"get_council_status({i}) has no decision, the council had one")
        return out
    return go


CLAIMS = ("Files are simpler to back up.", "Go is a better fit than C.", "Die Bücher gehören in eine Datenbank.", "用文件备份更简单。",
          "It should not be one of these.", "CI on macOS 15 breaks x86.")


def _found_by_its_words(claim: str) -> Check:
    """A disagreement on record is found by each word in it that says something."""
    def go(root: Path) -> list[str]:
        w = World(root)
        split = {"claim": claim, "providers_for": ["claude"], "providers_against": ["codex"], "why_matters": "x", "resolution": "unresolved"}
        w.says(chair=True, claude=Says("d", "Use SQLite.\n```routing-json\n" + json.dumps(_verdict(disagreed_claims=[split])) + "\n```"))
        handed = [{"provider": lab, "content": f"{lab} answers at length."} for lab in LABS]
        out = []
        for how, args in (("asked", {"task": Q}), ("handed in", {"task": Q, "responses": handed})):
            before = _splits(w, claim)
            w.mcp("run_council", args)
            now = _splits(w, claim)
            if now != before + 1:
                out.append(f"a council whose answers were {how}: `trust` finds {now - before} of its 1 disagreement by the claim's own words")
        words = [x for x in re.findall(r"\w+", claim) if x.lower() not in "is are to than a an it should not be one of these on in the eine die".split()]
        for word in words:
            run = w.run("trust", word)
            if claim not in run.said and "are not looked for" not in run.said:
                out.append(f"`trust {word}` does not find {claim!r}: {run.said.strip()[:140]!r}")
        return out
    return go


def _splits(w: World, query: str) -> int:
    run = w.run("trust", query, "--json", "--top-k", "50")
    try:
        rows = json.loads(run.out).get("disagreements") or []
    except ValueError:
        return 0
    return sum(r.get("claim") == query for r in rows)


# ------------------------------------------------------------------------------- opening a page, usage events, a switch

def _opener(how: str, types: str | None = None) -> Check:
    """'Opened' is said when something opened it. `types`: what a person at a terminal answers when they are asked."""
    def go(root: Path) -> list[str]:
        w = World(root)
        for name in ("open", "xdg-open", "x-www-browser", "firefox", "www-browser", "osascript"):
            p = w.home / ".local" / "bin" / name
            p.write_text(f"#!/bin/sh\necho \"$0 $*\" >> {shlex.quote(str(w.root / 'opened'))}\n" + {"works": "exit 0", "fails": "exit 1", "hangs": "sleep 60"}[how] + "\n")
            p.chmod(0o755)
        run = w.run("plan", Q, *(["--open-browser"] if types is None else []), question=Q, types=types)
        out = broken(run)
        if types is not None and "Open the result" not in run.said:
            out.append(f"a person at a terminal is not asked whether to open the page: {run.said[-300:]!r}")
        if types is not None and "Decision:" not in run.said:
            out.append("a person at a terminal does not see the decision")
        if types and types[0] in "n\x04":
            return out + ([f"answered {types!r}, and the page was opened"] if (w.root / "opened").exists() else [])
        if not (w.root / "opened").exists():
            return [*out, "nothing was started to open the page: this situation checks nothing"]
        said = re.search(r"opened\W+(true|yes)|(?<!not )\bopened\b(?!\W+false)", run.said, re.I)
        if bool(said) != (how == "works") and (said or how == "works"):
            out.append(f"the opener {how}, and plan says {run.said.strip()[-200:]!r}")
        if how != "works" and "review_pages" not in run.said:
            out.append("the page could not be opened, and its path is not printed")
        return out
    return go


KEYS = {"TRINITY_GA4_MEASUREMENT_ID": "G-TEST", "TRINITY_GA4_API_SECRET": "test"}


def _usage(switch: tuple[str, ...], key: bool = True) -> Check:
    """What is sent is what `telemetry-show` lists and holds none of the user's words. Switched off, or built without a
    key, nothing is sent or said to be; and install says which of the three it is."""
    def go(root: Path) -> list[str]:
        got: list[bytes] = []

        class Listen(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                got.append(self.path.encode() + b"\n" + self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Listen)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            w = World(root, env=(KEYS if key else {}) | {"WORLD_LISTENS": f"http://127.0.0.1:{server.server_port}"})
            _files(w)
            if switch:
                w.run(*switch)
                got.clear()
            runs = [w.run(*argv) for argv in (("install",), ("status",), ("plan", "MARKED garden question about Ana"), ("telemetry-show",), ("status", "--json"),
                                              ("install", "--check"), ("verify", "--diff", "change.diff", "--criteria", "criteria.json"))]
            runs.append(w.mcp("run_council", {"task": "MARKED garden question about Ana"}))
        finally:
            server.shutdown()
        out = []
        off = bool(switch) or not key
        if off and got:
            out.append(f"after `{' '.join(switch) or 'a build without a key'}` {len(got)} events are sent: {got[0][:200]!r}")
        wanted = r"telemetry is off" if switch else r"telemetry is on:.*telemetry-disable" if key else r"telemetry is on, but .*sends nothing"
        if not re.search(wanted, runs[0].said):
            out.append(f"install does not say {wanted!r}: {re.findall('.*elemetry.*', runs[0].said)}")
        if not off and not got:
            out.append("nothing was sent with the switch on: this situation checks nothing")
        for body in got:
            for word in (b"MARKED", b"garden", b"Ana", str(w.home).encode(), b"return x"):
                if word in body:
                    out.append(f"an event holds {word!r}: {body[-300:]!r}")
        if off:
            for run in runs:
                if m := re.search(r"[^\n]*(?:sharing is on|events are (?:being )?sent|events go to|sends? anonymous)[^\n]*", run.said):
                    out.append(f"nothing is sent, and `{run.verb}` says {m[0].strip()[:160]!r}")
        return out
    return go


def _no_reading_by_itself(root: Path) -> list[str]:
    """TRINITY_AUTOSCAN_DISABLED: nothing is read by itself, and nobody promises that it will be."""
    w = World(root, env={"TRINITY_AUTOSCAN_DISABLED": "1"})
    w.history([f"No, ship garden number {i} first and polish the shop later, because Ana waits for it this week." for i in range(24)])
    run, _ = w.run("status"), w.mcp("trust", {"query": "x"})
    out = broken(run)
    if (w.trinity / "prompts" / "prompt_nodes.jsonl").exists():
        out.append("the switch is off and transcripts were read")
    if m := re.search(r"[^\n]*(?:next (?:council|tool call|call)|by itself|once a day|automatically)[^\n]*", run.said):
        if not re.search(r"off|disabled|ingest-recent", m[0]):
            out.append(f"the switch is off, and status promises {m[0].strip()[:160]!r}")
    return out


# ------------------------------------------------------------------------------- the advice of a new computer

def _advice(history: int) -> Check:
    """Every command `status` tells a user to run runs, and then `status` no longer asks for it."""
    def go(root: Path) -> list[str]:
        w = World(root)
        w.run("install")
        if history:
            w.history([f"No, ship garden number {i} first and polish the shop later, because Ana waits for it this week." for i in range(history)])
        out: list[str] = []
        done: set[str] = set()
        for _ in range(5):
            said = w.run("status").said
            told = [c.strip().rstrip(".") for c in re.findall(r"(?:run|fix|try|next):\s+(trinity-local [^\n#]+)", said, re.I)]
            told = [re.sub(r'"<[^>]*>"|<[^>]*>|"\.\.\."', shlex.quote(Q), c) for c in told]
            if again := [c for c in told if c in done]:
                out.append(f"`{again[0]}` was run as advised, and status advises it again")
            todo = [c for c in told if c not in done]
            if not todo:
                break
            done.add(todo[0])
            run = w.run(*shlex.split(todo[0])[1:])
            if run.code:
                out.append(f"status advises `{todo[0]}`, and it fails: {run.said.strip()[-200:]}")
        return out
    return go


def _read_only_home(root: Path) -> list[str]:
    """A home that takes no file: the commands that look still look, and say what is wrong with it."""
    w = World(root)
    w.run("config", "--init")
    w.trinity.chmod(0o500)
    try:
        out = []
        for argv in (("status",), ("status", "--json"), ("trust", "x"), ("config",), ("install", "--check"), ("telemetry-show",)):
            run = w.run(*argv)
            out += [f"[{argv[0]}] {x}" for x in broken(run)]
            if run.code and argv[0] != "status":
                out.append(f"`{' '.join(argv)}` fails in a home that takes no file: {run.said.strip()[-160:]}")
        if not re.search(r"chmod|writ", w.run("status").said):
            out.append("status does not say that the home takes no file")
    finally:
        w.trinity.chmod(0o700)
    return out


IDS = ("votes", "where", "why", "@types/node", "a b", "ü", 'q"q', "__proto__", "x" * 200, "routing-json", "1")


def _claim_id(cid: str) -> Check:
    """Whatever a claim is called, each reader's vote on it is counted under that name."""
    def go(root: Path) -> list[str]:
        w = World(root, codex="object")
        run = w.mcp("verify", {"criteria": [CLAIM | {"id": cid}, CLAIM], "diff": DIFF, "cwd": str(w.project)}, question=DIFF)
        told = run.told if isinstance(run.told, dict) else {}
        votes = (told.get("panel") or {}).get("votes") or {}
        out = broken(run)
        if set(votes) != set(LABS):
            return [*out, f"a claim called {cid[:30]!r}: only {sorted(votes)} voted: {str(told or run.told)[-260:]}"]
        if votes["codex"] or not votes["claude"] or not votes["antigravity"]:
            out.append(f"a claim called {cid[:30]!r}: the votes are {votes}, codex alone objects")
        if "sees no guard" not in json.dumps(told):
            out.append(f"a claim called {cid[:30]!r}: what codex objects is not told")
        return out
    return go


def scenarios() -> Iterator[tuple[str, Check]]:
    yield "an update from the last release", _updated()
    for back in (2, 3, 4):
        yield f"an update from the release {back} before this one", _updated(back)
    yield "an update from the last release, Codex in its own folder", _updated(CODEX_HOME="HOME/codex place")
    yield "an update from the last release, Trinity in its own folder", _updated(TRINITY_HOME="HOME/trinity place")
    yield "an approved guard over an update", _guard_over_an_update
    for lab, where in itertools.product(("claude", "codex"), ("after each line", "in the middle of a line", "after a prompt")):
        yield f"a {lab} transcript is read {where}", _in_pieces(lab, where)
    yield "a row that cannot be read", _bad_row
    for how in ("verdict", "no verdict", "nobody answers"):
        yield f"each id a council prints: {how}", _each_id(how)
    for claim in CLAIMS:
        yield f"trust finds {claim!r}", _found_by_its_words(claim)
    for how in ("works", "fails", "hangs"):
        yield f"plan --open-browser: the opener {how}", _opener(how)
    for types in ("\n", "y\n", "n\n", "\x04"):
        yield f"plan at a terminal, answered {types!r}", _opener("works", types)
    for switch in ((), ("telemetry-disable",), ("telemetry-enable", "--without-usage-events")):
        yield f"usage events: {' '.join(switch) or 'as installed'}", _usage(switch)
    yield "usage events: a build without a key", _usage((), key=False)
    yield "transcripts are not read by themselves", _no_reading_by_itself
    for n in (0, 3, 40):
        yield f"the advice of status, {n} prompts", _advice(n)
    yield "a home that takes no file", _read_only_home
    for cid in IDS:
        yield f"a claim called {cid[:20]!r}", _claim_id(cid)
