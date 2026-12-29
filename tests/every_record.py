"""What Trinity keeps and reads back: every value in every file it keeps, its own questions among the user's transcripts, each
lab's transcripts as they grow, a council asked for again, a long history, a slow count, and what is there after an uninstall."""
from __future__ import annotations

import http.server
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from tests.every_corner import _sh
from tests.every_home import KEYS
from tests.every_pair import TEST, _git
from tests.every_run import CLAIM, PROMPTS, Q, _used, _verify_files
from tests.every_server import PYTHONS
from tests.fake_lab import CHAIR
from tests.lab_says import Says
from tests.world import LABS, World, broken, patience

Check = Callable[[Path], list[str]]


# ------------------------------------------------------------------------------- every value that is kept

VALUES: dict[str, object] = {"a number no clock knows": 10 ** 30, "less than nothing": -5, "a text": "x", "nothing": None, "a list": [], "a table": {"a": 1},
                             "a day that is none": "9999-99-99T99:99:99Z", "not finite": float("inf")}
READERS = (("status",), ("status", "--json"), ("ingest-recent",), ("trust", "orders in SQLite"), ("install", "--check"))


def _leaves(d: object, path: tuple = ()) -> Iterator[tuple]:
    """Where each value is, the first two of every list."""
    if isinstance(d, dict):
        for k, v in d.items():
            yield (*path, k)
            yield from _leaves(v, (*path, k))
    elif isinstance(d, list):
        for i, v in enumerate(d[:2]):
            yield (*path, i)
            yield from _leaves(v, (*path, i))


def _with(d: object, path: tuple, value: object) -> object:
    d = json.loads(json.dumps(d))
    at = d
    for k in path[:-1]:
        at = at[k]
    at[path[-1]] = value
    return d


def _kept(what: str) -> Check:
    """A value in a file Trinity keeps is not what it should be. The next commands end by themselves, with a sentence, and one
    odd value is one odd value: it stops nothing that does not need it. The records of councils are tried through the server,
    where one process answers for all of them (`_kept_asked_by_an_agent`)."""
    def go(root: Path) -> list[str]:
        w = World(root)
        _used(w)
        w.run("status")
        out, tried = [], 0
        files = [p for p in sorted(w.trinity.rglob("*.json")) + sorted(w.trinity.rglob("*.jsonl")) if p.is_file() and p.name != "config.json"
                 and p.parent.name not in ("council_outcomes", "status")]
        for path in files:
            was = path.read_text(encoding="utf-8")
            rows = [json.loads(x) for x in was.splitlines() if x.strip()] if path.suffix == ".jsonl" else [json.loads(was)]
            seen: set[str] = set()
            for leaf in _leaves(rows[-1]):
                name = ".".join("*" if isinstance(k, int) or "/" in k or len(k) > 40 else k for k in leaf)
                if name in seen:
                    continue
                seen.add(name)
                tried += 1
                bad = [*rows[:-1], _with(rows[-1], leaf, VALUES[what])]
                path.write_text("\n".join(json.dumps(r) for r in bad) + "\n", encoding="utf-8")
                verb = READERS[tried % len(READERS)] if path.parent.name not in ("prompts",) else READERS[tried % 3]
                run = w.run(*verb)
                for x in broken(run):
                    if x.startswith(("it_ends", "json_stays")):
                        out.append(f"[{' '.join(verb)}] {path.relative_to(w.trinity)}: {name} is {what}: {x}")
            path.write_text(was, encoding="utf-8")
        return out if tried > 40 else [*out, f"{tried} values were tried: this situation checks little"]
    return go


# ------------------------------------------------------------------------------- transcripts

def _stored(w: World) -> list[str]:
    path = w.trinity / "prompts" / "prompt_nodes.jsonl"
    return [json.loads(x)["text"] for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def _transcript(w: World, lab: str, texts: list[str], name: str = "s9") -> Path:
    """A conversation as that lab's own program writes it, one line per message; the path of the file that grows."""
    stamp = "2026-06-03T10:{:02d}:{:02d}Z"
    turns = [(role, text) for t in texts for role, text in (("user", t), ("assistant", "I would do it the other way round."))]
    at = [stamp.format(i // 60, i % 60) for i in range(len(turns))]
    if lab == "claude":
        rows: list[dict] = [{"type": r, "sessionId": name, "uuid": f"{name}{i}", "cwd": str(w.project), "timestamp": at[i], "message": {
            "role": r, "model": "claude-opus-5-5", "content": t if r == "user" else [{"type": "text", "text": t}]}} for i, (r, t) in enumerate(turns)]
        where = f".claude/projects/-my-project/{name}.jsonl"
    elif lab == "codex":
        rows = [{"timestamp": stamp.format(0, 0), "type": "session_meta", "payload": {"id": name, "cwd": str(w.project), "originator": "codex_cli_rs"}}] + [
            {"timestamp": at[i], "type": "response_item", "payload": {"type": "message", "role": r, "content": [
                {"type": "input_text" if r == "user" else "output_text", "text": t}]}} for i, (r, t) in enumerate(turns)]
        where = f".codex/sessions/2026/06/03/rollout-2026-06-03T10-00-00-{name}.jsonl"
    elif lab == "antigravity":
        rows = [{"type": "USER_INPUT" if r == "user" else "PLANNER_RESPONSE", "created_at": at[i],
                 "content": f"<USER_REQUEST>\n{t}\n</USER_REQUEST>" if r == "user" else t} for i, (r, t) in enumerate(turns)]
        where = f".gemini/antigravity-cli/brain/{name}/.system_generated/logs/transcript.jsonl"
    else:
        folder = f"Library/Application Support/Claude/local-agent-mode-sessions/a/b/local_{name}"
        w.write(f"{folder}.json", json.dumps({"sessionId": f"local_{name}", "model": "claude-opus-5-5"}))
        rows = [{"type": r, "timestamp": at[i], "message": {"role": r, "model": "claude-opus-5-5", "content": t}} for i, (r, t) in enumerate(turns)]
        where = f"{folder}/audit.jsonl"
    return w.write(where, "\n".join(json.dumps(r) for r in rows) + "\n")


def _grows(lab: str) -> Check:
    """A conversation that goes on after it was read is read again: what was said later is there too."""
    def go(root: Path) -> list[str]:
        w = World(root)
        texts = [p + f" Conversation {i}." for i, p in enumerate(PROMPTS[:6])]
        path = _transcript(w, lab, texts[:3])
        other = [p for p in path.parent.parent.glob("*.json") if p.is_file()] if lab == "cowork" else []
        for p in (path, *other):
            os.utime(p, (1_790_000_000, 1_790_000_000))
        w.run("ingest-recent")
        if len(_stored(w)) != 3:
            return [f"{len(_stored(w))} of 3 prompts of {lab} were read: this situation checks nothing"]
        was = {p: p.read_bytes() for p in other}
        _transcript(w, lab, texts)
        for p, text in was.items():         # only the conversation grew
            p.write_bytes(text)
            os.utime(p, (1_790_000_000, 1_790_000_000))
        os.utime(path, (1_790_000_500, 1_790_000_500))
        w.run("ingest-recent")
        missing = [t for t in texts if t not in _stored(w)]
        return [f"{len(missing)} prompts said after the first reading are missing: {missing[:1]}"] if missing else []
    return go


def _own_questions(lab: str) -> Check:
    """What Trinity asked a lab stands in that lab's transcripts as a user's words. It never becomes the user's: not the next
    day, and not when the note of what was asked is gone."""
    def go(root: Path) -> list[str]:
        w = World(root)
        w.history(PROMPTS)
        w.run("ingest-recent")
        calls = [c for argv in (("plan", Q), ("verify", *_verify_files(w, [CLAIM])), ("lens",)) for c in w.run(*argv).calls]
        own = list(dict.fromkeys(c["prompt"] for c in calls if Q != c["prompt"].strip()))
        if len(own) < 5:
            return [f"{len(own)} questions of Trinity's own: this situation checks nothing"]
        before = set(_stored(w))
        (w.trinity / "prompts" / "dispatched_prompts.jsonl").unlink(missing_ok=True)
        _transcript(w, lab, [own[0], *own], "own1")
        _transcript(w, lab, [PROMPTS[0] + " And this one is mine."], "mine")
        w.run("ingest-recent")
        new = [t for t in _stored(w) if t not in before]
        if not any("this one is mine" in t for t in new):
            return [f"the user's own prompt in {lab} was not read: this situation checks nothing"]
        return [f"a question of Trinity's own is kept as the user's: {t[:120]!r}" for t in new if "this one is mine" not in t]
    return go


# ------------------------------------------------------------------------------- the server while something else goes on

def _asked_again(root: Path) -> list[str]:
    """A council is asked for again. While it runs, its progress is that of this run, not of the last one."""
    w = World(root)
    w.mcp("run_council", {"task": Q})
    w.set(claude="good after=4", codex="good after=4", antigravity="good after=4")
    out = []
    with w.server() as s:
        s.send(id=5, method="tools/call", params={"name": "run_council", "arguments": {"task": Q}, "_meta": {"progressToken": "p"}})
        until, calls = time.monotonic() + 25, w.fakes / "calls.jsonl"
        while not calls.exists() and time.monotonic() < until:
            time.sleep(0.05)
        if not calls.exists():
            return ["the second council asked nobody: this situation checks nothing"]
        time.sleep(0.5)
        s.send(id=6, method="ping")
        s.reply(6, 3)
        said = " ".join(str(m["params"].get("message")) for _, m in s.seen if m.get("method") == "notifications/progress")
        told_id = re.search(r"(?:council|bundle)_[0-9a-f]{8,}", said)
        if not told_id:
            return [f"the council that runs is not told by name: this situation checks nothing: {said[-200:]!r}"]
        s.send(id=20, method="tools/call", params={"name": "get_council_status", "arguments": {"council_run_id": told_id[0]}})
        answer = s.reply(20, 3)
        state = json.loads(((answer or {}).get("result") or {}).get("content", [{}])[0].get("text") or "{}")
        if state.get("status") != "running":
            out.append(f"the council runs again, and asked after by the name it was told under it is {state.get('status')!r}: {json.dumps(state)[:160]}")
        s.reply(5, 40)
    return out


def _offered_once(root: Path) -> list[str]:
    """Two agents ask after the same councils at the same moment. The user is asked about each once."""
    w = World(root)
    ids = []
    for i in range(6):
        run = w.mcp("run_council", {"task": f"{Q} Case {i}."})
        ids.append((run.told.get("outcome") or run.told).get("council_run_id") or (run.council or {}).get("council_run_id"))
    asked: list[str] = []
    can = {"elicitation": {}}
    with w.server(**can) as a, w.server(**can) as b:
        for i, cid in enumerate(ids):
            for s in (a, b):
                s.send(id=10 + i, method="tools/call", params={"name": "get_council_status", "arguments": {"council_run_id": cid}})
            for s in (a, b):
                s.reply(10 + i, 2)
        for s in (a, b):
            until = time.monotonic() + 3
            while time.monotonic() < until and (one := s.request(1)):
                asked.append(json.dumps(one.get("params")))
                s.send(id=one["id"], result={"action": "decline"})
    twice = sorted({x for x in asked if asked.count(x) > 1})
    return [f"the user is asked twice: {x[:200]}" for x in twice]


def _long_history(root: Path) -> list[str]:
    """Thousands of councils are on record. While one call reads them all, the server answers the others."""
    w = World(root)
    w.run("plan", Q)
    folder = w.trinity / "council_outcomes"
    one = next(folder.glob("council_*.json"))
    text = json.loads(one.read_text(encoding="utf-8"))
    for i in range(6000):
        cid = f"council_{i:016x}"
        (folder / f"{cid}.json").write_text(json.dumps(text | {"council_run_id": cid, "bundle_id": f"bundle_{i:016x}"}), encoding="utf-8")
    with w.server() as s:
        s.send(id=5, method="tools/call", params={"name": "trust", "arguments": {"query": "files back up"}})
        time.sleep(0.05)
        t0 = time.monotonic()
        s.send(id=6, method="ping")
        s.reply(6, 40)
        waited = time.monotonic() - t0
        ours, first = s._read.get(6), s._read.get(5)
        s.reply(5, 40)
    if not ours:
        return ["the server did not answer at all"]
    return [f"while `trust` read 6,000 councils the server answered nothing for {waited:.1f} s"] if first and waited > patience(0.8) else []


def _slow_count(root: Path) -> list[str]:
    """The computer that counts uses answers slowly. Nobody waits for it: not the call that is counted, not the next one."""
    class Slow(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            got.append(self.path)
            time.sleep(8)

        def log_message(self, *args: object) -> None:
            pass
    got: list[str] = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    out = []
    try:
        for name, args in (("answers handed in", {"task": Q, "responses": [{"provider": "claude", "content": "SQLite."}, {"provider": "codex", "content": "Files."}]}),
                           ("a council", {"task": Q})):
            w = World(root / name, env=KEYS | {"WORLD_LISTENS": f"http://127.0.0.1:{server.server_port}"})
            with w.server() as s:
                t0 = time.monotonic()
                s.send(id=5, method="tools/call", params={"name": "run_council", "arguments": args})
                longest, i = 0.0, 20
                while 5 not in s._read and time.monotonic() - t0 < 25:
                    i += 1
                    t1 = time.monotonic()
                    s.send(id=i, method="ping")
                    s.reply(i, 20)
                    longest = max(longest, time.monotonic() - t1)
                    time.sleep(0.1)
            if longest > 3:
                out.append(f"{name}: the server answered nothing for {longest:.1f} s while a use was counted")
    finally:
        server.shutdown()
    return out if got else [*out, "nothing was counted: this situation checks nothing"]


# ------------------------------------------------------------------------------- what is said to be there

def _after_uninstall(root: Path) -> list[str]:
    """Whatever is registered or not, uninstall says where the user's data is and how it goes, as long as it is there."""
    w = World(root)
    _used(w)
    out = []
    for argv in (("uninstall",), ("uninstall", "--yes"), ("uninstall",), ("uninstall", "--yes")):
        run = w.run(*argv)
        out += broken(run)
        if w.trinity.exists() and "--include-data" not in run.said:
            out.append(f"`{' '.join(argv)}`: ~/.trinity is there and it does not say so: {run.said.strip()[-200:]!r}")
    w.run("uninstall", "--yes", "--include-data")
    return out + (["the data is there after --include-data"] if w.trinity.exists() else [])


def _every_test_is_counted(root: Path) -> list[str]:
    """What status says of the tests adds up: each test verify ran is in one of its numbers."""
    w = World(root)
    _git(w, "def f(x):\n    return x\n", "def f(x):\n    return x + 1\n")
    change = _sh(w, "git diff HEAD")
    ran = 0
    for command in (*TEST.values(), "cd / && true", "python3 -c 'import json; json.dumps(1)'"):
        items = [CLAIM, {"id": "t", "kind": "test", "statement": "it adds", "command": command, "blocking": True}]
        run = w.run("verify", *_verify_files(w, items, change), "--no-panel", "--json")
        ran += len((json.loads(run.out).get("differential") or {}).get("status") or {})
    told = json.loads(w.run("status", "--json").out)
    found = re.search(r'"measured_tests": (\d+).*?"not_measured": (\d+)', json.dumps(told))
    if not found or not ran:
        return [f"status counts no tests ({ran} ran): this situation checks nothing"]
    if sum(map(int, found.groups())) != ran:
        return [f"verify compared {ran} tests with the change taken back, and status has {found[1]} measured and {found[2]} not"]
    return []


def _two_names_one_program(root: Path) -> list[str]:
    """Two entries that start one lab's program are one lab: they are no two voices in what the labs keep splitting on."""
    w = World(root)
    w.run("config", "--init")
    path = w.trinity / "config.json"
    config = json.loads(path.read_text())
    config["providers"]["claude-two"] = config["providers"]["claude"] | {"label": "Claude, second", "model": "claude-sonnet-5-6"}
    path.write_text(json.dumps(config))
    block = {"winner": "claude", "runner_up": None, "confidence": "medium", "task_type": "architecture", "decision": "Use SQLite.", "flip_condition": "x",
             "first_check": None, "agreed_claims": [], "routing_lesson": "none", "disagreed_claims": [{
                 "claim": "Files are simpler to back up.", "providers_for": ["claude"], "providers_against": ["claude-two"], "resolution": "unresolved", "why_matters": "x"}]}
    w.says(chair=True, claude=Says("two names", "Use SQLite.\n```routing-json\n" + json.dumps(block) + "\n```"))
    run = w.run("plan", Q, "--members", "claude", "claude-two", "codex")
    if len([c for c in run.calls if CHAIR not in c["prompt"]]) < 2:
        return [f"the two entries were not both asked: this situation checks nothing: {run.said.strip()[-200:]}"]
    told = json.loads(w.run("trust", "files back up", "--json").out)
    return [f"one lab under two names is told as a disagreement between labs: {json.dumps(told)[:260]}"] if told.get("disagreements") else []


def _kept_asked_by_an_agent(what: str) -> Check:
    """The same, for the records of councils, asked for through the server."""
    def go(root: Path) -> list[str]:
        w = World(root)
        run = w.mcp("run_council", {"task": Q})
        cid = (run.council or {}).get("council_run_id")
        out, tried = [], 0
        with w.server() as s:
            for path in [*(w.trinity / "council_outcomes").glob("*.json"), *(w.trinity / "portal_pages" / "status").glob("*.json")]:
                was = path.read_text(encoding="utf-8")
                for leaf in list(_leaves(json.loads(was)))[:70]:
                    tried += 1
                    path.write_text(json.dumps(_with(json.loads(was), leaf, VALUES[what])), encoding="utf-8")
                    s.send(id=100 + tried, method="tools/call", params={"name": "get_council_status", "arguments": {"council_run_id": cid}} if tried % 2 else {
                        "name": "trust", "arguments": {"query": "files back up"}})
                    said = json.dumps(s.reply(100 + tried, 15))
                    name = ".".join(map(str, leaf))
                    if said == "null":
                        out.append(f"{path.parent.name}: {name} is {what}: no answer")
                    elif m := PYTHONS.search(said):
                        out.append(f"{path.parent.name}: {name} is {what}: Python's own words: {said[max(0, m.start() - 60):m.end() + 60]}")
                path.write_text(was, encoding="utf-8")
        return out if tried > 20 else [*out, f"{tried} values were tried: this situation checks little"]
    return go


def _no_line_end(root: Path) -> list[str]:
    """The last row of the store has no line end, as a copy may leave it. It is a prompt like the others, once."""
    w = World(root)
    w.history(PROMPTS)
    w.run("ingest-recent")
    path = w.trinity / "prompts" / "prompt_nodes.jsonl"
    n = len(_stored(w))
    path.write_bytes(path.read_bytes().rstrip(b"\n"))
    (w.trinity / "prompts" / "ingest_cursors.json").unlink(missing_ok=True)
    for other in (w.trinity / "prompts").glob("*cursor*"):
        other.unlink()
    w.run("ingest-recent")
    return [f"{n} prompts were stored, the last without a line end; read again there are {len(_stored(w))}"] if len(_stored(w)) != n else []


def scenarios() -> Iterator[tuple[str, Check]]:
    for what in ("a text", "a list", "nothing", "a number no clock knows"):      # each a kind of its own; every one is a start of the program per value
        yield f"a value that is kept is {what}", _kept(what)
    for what in VALUES:
        yield f"a council's record holds {what} where something else belongs", _kept_asked_by_an_agent(what)
    yield "the last prompt has no line end", _no_line_end
    for lab in (*LABS, "cowork"):
        yield f"a conversation with {lab} goes on after it was read", _grows(lab)
        yield f"Trinity's own questions among those of {lab}", _own_questions(lab)
    yield "a council is asked for again", _asked_again
    yield "two agents ask after one council", _offered_once
    yield "a long history", _long_history
    yield "a slow count of uses", _slow_count
    yield "what uninstall says of the data", _after_uninstall
    yield "every test is counted", _every_test_is_counted
    yield "two names for one lab's program", _two_names_one_program
