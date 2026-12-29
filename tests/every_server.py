"""The MCP server over its life: every argument of every tool, an update under it, a cancel at every stage, its progress.

An agent keeps one server open for hours and sends it whatever a model wrote. The arguments are read from the server's
own tool list, so a new one is tried without a line here."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from tests.every_run import CLAIM, DIFF, Q
from tests.fake_lab import CHAIR
from tests.world import LABS, Server, World, broken, installed, patience

Check = Callable[[Path], list[str]]
TOOLS = ("run_council", "verify", "trust", "get_council_status")
WRONG: dict[str, tuple[object, ...]] = {
    "string": (7, ["x"], {"a": 1}, True), "array": ("x", 7, {"a": 1}, [7], [None], [["x"]]), "object": ("x", 7, [1]),
    "boolean": ("false", "no", 0, [1]), "integer": ("x", [1], {"a": 1}, 1.5), "number": ("x", [1], {"a": 1})}
PYTHONS = re.compile(r"\b(?:AttributeError|TypeError|KeyError|ValueError|IndexError|NameError|UnboundLocalError|RecursionError|OverflowError|"
                     r"ModuleNotFoundError|ImportError|AssertionError)\b|object has no attribute|unhashable type|not subscriptable|"
                     r"expected str, bytes|takes \d+ positional|NoneType")


def _call(w: World, tool: str, args: dict) -> tuple[dict | str, bool, list[dict]]:
    run = w.mcp(tool, args)
    return run.told, run.result["is_error"] if run.result else True, run.calls


def _good(w: World) -> dict[str, dict]:
    return {"run_council": {"task": Q}, "verify": {"criteria": [CLAIM], "diff": DIFF, "cwd": str(w.project)},
            "trust": {"query": "orders"}, "get_council_status": {"council_run_id": "council_0000000000000000"}}


def _schemas(s: Server) -> dict[str, dict]:
    """The tools' own argument lists, as the server tells them."""
    s.send(id=2, method="tools/list")
    return {t["name"]: t["inputSchema"] for t in ((s.reply(2, 30) or {}).get("result") or {}).get("tools") or []}


def _arguments(tool: str) -> Check:
    """A value of the wrong kind is refused by the argument's name, before any lab is asked, or it changes nothing."""
    def go(root: Path) -> list[str]:
        w, out = World(root), []
        with w.server() as s:
            fields = _schemas(s).get(tool, {}).get("properties") or {}
            if not fields:
                return [f"the server lists no {tool}, or it takes nothing"]
            n = 10
            for name, field in fields.items():
                for value in WRONG.get(str(field.get("type")), ()):
                    n += 1
                    s.send(id=n, method="tools/call", params={"name": tool, "arguments": _good(w)[tool] | {name: value}})
                    reply = s.reply(n, 30)
                    asked = {c["lab"] for c in w._calls()}
                    said = json.dumps(reply)
                    what = f"{tool}({name}={json.dumps(value)})"
                    if reply is None:
                        out.append(f"{what}: no answer")
                    elif m := PYTHONS.search(said):
                        out.append(f"{what}: Python's own words: {said[max(0, m.start() - 80):m.end() + 80]}")
                    refused = bool(reply) and ((reply or {}).get("error") or ((reply or {}).get("result") or {}).get("isError"))
                    if refused and name not in said and "is not of type" not in said:
                        out.append(f"{what}: refused, and the argument is not named: {said[-220:]}")
                    if name == "run_panel" and value in ("false", "no", 0) and asked:
                        out.append(f"{what}: {sorted(asked)} were asked all the same")
                    if name in ("members", "exclude_lab") and not refused and value and asked and isinstance(value, (list, dict, str)) and "x" in json.dumps(value):
                        out.append(f"{what}: taken, and {sorted(asked)} were asked")
        return out
    return go


def _limits(root: Path) -> list[str]:
    """A number is kept: none asked for is none given."""
    w = World(root)
    w.run("plan", Q)
    w.run("plan", "Should the orders in SQLite be backed up as files every night?")
    out = []
    for top in (0, 1, -1, 10 ** 9):
        told, bad, _ = _call(w, "trust", {"query": "files back up", "top_k": top})
        rows = told.get("disagreements") if isinstance(told, dict) else None
        if not bad and len(rows or []) > max(top, 0):
            out.append(f"trust(top_k={top}) gives {len(rows or [])}")
        if top > 1 and not rows:
            out.append("two councils disagree about it and trust finds none: this situation checks nothing")
        run = w.run("trust", "files back up", "--top-k", str(top), "--json")
        if run.code == 0:
            rows = json.loads(run.out).get("disagreements") or []
            if len(rows) > max(top, 0):
                out.append(f"trust --top-k {top} gives {len(rows)}")
    return out


CRITERIA: dict[str, tuple[object, str]] = {      # the item, and what may be said of it: "refused", or the verdict it has a right to
    "a command that is a list": ({"id": "t", "kind": "test", "statement": "s", "blocking": True, "command": ["sh", "-c", "exit 1"]}, "STOP"),
    "blocking as text": ({"id": "t", "kind": "test", "statement": "s", "blocking": "false", "command": "exit 1"}, "READ"),
    "a kind in capitals": ({"id": "t", "kind": "TEST", "statement": "s", "blocking": True, "command": "exit 1"}, "STOP"),
    "a kind nobody knows": ({"id": "t", "kind": "check", "statement": "s", "blocking": True, "command": "exit 1"}, "STOP"),
    "a test without a command": ({"id": "t", "kind": "test", "statement": "s", "blocking": True}, ""),
    "an empty command": ({"id": "t", "kind": "test", "statement": "s", "blocking": True, "command": "  "}, ""),
    "an id that is a number": ({"id": 5, "kind": "test", "statement": "s", "blocking": True, "command": "exit 1"}, "STOP"),
    "an id that is a list": ({"id": ["t"], "kind": "test", "statement": "s", "blocking": True, "command": "exit 1"}, "STOP"),
    "no id": ({"kind": "test", "statement": "s", "blocking": True, "command": "exit 1"}, "STOP"),
    "the id of another": ({"id": CLAIM["id"], "kind": "test", "statement": "s", "blocking": True, "command": "exit 1"}, "STOP"),
    "not an object": ("exit 1", ""), "nothing": (None, ""), "a list": (["t"], ""),
    "a folder of its own": ({"id": "t", "kind": "test", "statement": "s", "blocking": True, "command": "exit 1", "cwd": "/no/such"}, "STOP"),
}


def _criterion(name: str) -> Check:
    """An item written oddly means what it says or is refused; it never turns a red test into a pass."""
    def go(root: Path) -> list[str]:
        w, (item, right) = World(root), CRITERIA[name]
        (w.project / "m.py").write_text("def f(x):\n    return x + 1\n")
        (w.project / "change.diff").write_text(DIFF)
        (w.project / "criteria.json").write_text(json.dumps([CLAIM, item]))
        tool = w.mcp("verify", {"criteria": [CLAIM, item], "diff": DIFF, "cwd": str(w.project)})
        cli = w.run("verify", "--diff", "change.diff", "--criteria", "criteria.json", "--json")
        out = [x for r in (tool, cli) for x in broken(r) if "the_call_is" not in x and "the_question" not in x]
        for how, got, said in (("the tool", tool.told.get("triage") if isinstance(tool.told, dict) else None, json.dumps(tool.result)),
                               ("the command", cli.told.get("triage"), cli.said)):
            if m := PYTHONS.search(said):
                out.append(f"{how}: Python's own words: {said[max(0, m.start() - 80):m.end() + 80]}")
            if got is None and not re.search(r"criteri|item|command|statement|\bid\b|kind|not of type", said):
                out.append(f"{how} refuses it without saying what is wrong: {said[-200:]}")
            if got is not None and got != right:
                out.append(f"{how} says {got}, right is {right or 'a refusal'}")
        return out
    return go


def _updated_under_it(root: Path, how: str = "other modules") -> list[str]:
    """The program is updated while an agent holds the old server open: every answer is right, or says to reconnect."""
    w = World(root)
    lib = w.root / "program"
    shutil.copytree(installed(), lib)
    w.env["PYTHONPATH"] = str(lib)
    out = []
    with w.server() as s:
        s.send(id=2, method="tools/list")
        s.reply(2, 20)
        package = lib / "trinity_local"
        for p in package.rglob("*.py"):          # its modules have other names now; its data is there
            if how == "the same names, older dates":
                at = p.stat()
                p.write_text("NEW = True\n")
                os.utime(p, (at.st_mtime - 86400, at.st_mtime - 86400))
            elif p.name not in ("__init__.py", "__main__.py", "main.py"):
                p.unlink()
        if how == "gone":
            shutil.rmtree(package)
        else:
            (package / "engine.py").write_text("NEW = True\n")
        for i, tool in enumerate(TOOLS):
            s.send(id=10 + i, method="tools/call", params={"name": tool, "arguments": _good(w)[tool]})
            reply = s.reply(10 + i, 40)
            said = json.dumps(reply)
            if reply is None:
                out.append(f"after an update {tool} gives no answer")
            elif not re.search(r"reconnect|restart", said, re.I) and ((reply.get("result") or {}).get("isError") or reply.get("error") or PYTHONS.search(said)):
                out.append(f"after an update {tool} fails and does not say to reconnect: {said[-240:]}")
    return out


def _cancelled(stage: str) -> Check:
    """The agent cancels a council while the members work, or while a chair does, the last one there is too: the record says
    just that."""
    def go(root: Path) -> list[str]:
        w = World(root, **{lab: "hang" if stage == "members" else "good chair=hang" if stage == "chair" or lab == "antigravity" else
                           "good chair=crash" for lab in LABS})
        out: list[str] = []
        with w.server() as s:
            s.send(id=5, method="tools/call", params={"name": "run_council", "arguments": {"task": Q}})
            until, calls = time.monotonic() + 25, w.fakes / "calls.jsonl"
            while time.monotonic() < until:
                rows = calls.read_text().splitlines() if calls.exists() else []
                if len(rows) >= {"members": 3, "chair": 4, "last chair": 6}[stage]:
                    break
                time.sleep(0.05)
            else:
                return [f"the {stage} were never started: this situation checks nothing"]
            time.sleep(0.4)
            s.send(method="notifications/cancelled", params={"requestId": 5})
            time.sleep(4)
            if left := w.running():
                out.append(f"4 s after the cancel there still run {len(left)}: {left[:2]}")
            files = sorted((w.trinity / "portal_pages" / "status").glob("council_status_*.json"))
            if not files:
                return out + ["no progress file was written"]
            state = json.loads(files[-1].read_text())
            s.send(id=6, method="tools/call", params={"name": "get_council_status", "arguments": {"council_run_id": state.get("council_id")}})
            told = json.dumps(s.reply(6, 15))
            time.sleep(2.2)
            s.send(id=7, method="tools/call", params={"name": "get_council_status", "arguments": {"council_run_id": state.get("council_id")}})
            later = json.dumps(s.reply(7, 15))
        if not re.search(r"cancel", str(state.get("status"))):
            out.append(f"the council was cancelled and is on record as {state.get('status')!r}")
        before, after = (re.findall(r'(?:seconds|elapsed)\w*\\*": *([\d.]+)', x) for x in (told, later))
        if before != after:
            out.append(f"a cancelled council's seconds go on counting: {before}, 2 s later {after}")
        if not re.search(r"cancel", told):
            out.append(f"get_council_status does not say it was cancelled: {told[-260:]}")
        for lab, m in (state.get("members") or {}).items():
            fine = ("canceled", "cancelled") if stage == "members" else ("done",)
            if m.get("status") not in fine:
                out.append(f"cancelled while the {stage} worked: {lab} is on record as {m.get('status')!r}")
        chair = (state.get("synthesis") or {}).get("status")
        if chair in ("done", "running", "completed"):
            out.append(f"cancelled while the {stage} worked: the chair's part is on record as {chair!r}")
        if list((w.trinity / "council_outcomes").glob("council_*.json")):
            out.append("a cancelled council has an outcome")
        return out
    return go


def _progress(root: Path) -> list[str]:
    """What is told on the way is told on the way, and is true at that moment."""
    w = World(root, claude="good after=2", codex="good after=2", antigravity="good after=2")
    with w.server() as s:
        t0 = time.monotonic()
        s.send(id=5, method="tools/call", params={"name": "run_council", "arguments": {"task": Q}, "_meta": {"progressToken": "p"}})
        reply = s.reply(5, 40)
        end = time.monotonic()
        told = [(t - t0, m["params"]) for t, m in s.seen if m.get("method") == "notifications/progress"]
    if not reply or not told:
        return [f"a council with a progress token: {len(told)} messages, reply {json.dumps(reply)[:120]}"]
    out = []
    if told[0][0] > 1.8:
        out.append(f"the first progress message came after {told[0][0]:.1f} s, the labs were done after 2 s: {told[0][1].get('message')!r}")
    if not re.search(r"(?:council|bundle)_[0-9a-f]{8,}", " ".join(str(m.get("message")) for t, m in told if t < 1.8)):
        out.append("the council's id is not told before its labs are done, so a host that waits cannot ask for it")
    if any(re.search(r"dispatched|asking|sent to", str(m.get("message")), re.I) and t > (end - t0) - 0.3 for t, m in told):
        out.append(f"'sent' is told when all is over: {told[-1]}")
    steps = [m.get("progress") for _, m in told]
    if steps != sorted(steps):
        out.append(f"progress goes back: {steps}")
    return out


def _one_lab_twice(names: list[str]) -> Check:
    """A lab named twice, or by two of its names, is one voice: asked once, counted once, on the command line too."""
    def go(root: Path) -> list[str]:
        w = World(root)
        out = []
        labs = {{"gemini": "antigravity", "gpt": "codex", "chatgpt": "codex"}.get(n.lower(), n.lower()) for n in names}
        run = w.run("plan", Q, "--members", *names)
        answers = [c["lab"] for c in run.calls if CHAIR not in c["prompt"]]
        if run.code == 0 and sorted(answers) != sorted(labs):
            out.append(f"plan --members {' '.join(names)} asked {answers}")
        given = w.mcp("run_council", {"task": Q, "responses": [{"provider": n, "content": f"answer {i} of {n}: SQLite, for one writer."} for i, n in enumerate(names)]})
        told = given.told.get("outcome") or given.told if isinstance(given.told, dict) else {}
        if told.get("member_count") not in (None, len(labs)):
            out.append(f"answers of {names} handed in count as {told['member_count']} members")
        return out
    return go


def _long_history(w: World) -> None:
    line = json.dumps({"type": "user", "sessionId": "s1", "uuid": "UU", "cwd": str(w.project), "timestamp": "2026-06-01T10:00:00Z",
                       "message": {"role": "user", "content": "NN: " + "ship the garden first and polish the shop later. " * 60}})
    w.write(".claude/projects/-big/s1.jsonl", "".join(line.replace("UU", f"u{i}").replace("NN", str(i)) + "\n" for i in range(20_000)))


def _closed_while_it_reads(root: Path, by_a_signal: bool = False) -> list[str]:
    """The reading has a process of its own, and it ends with the server that started it."""
    w = World(root, env={"TRINITY_AUTOSCAN_DISABLED": "0"})
    _long_history(w)

    def readers(of: int | None = None) -> list[str]:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True).stdout
        return [pid for pid, ppid, said in (row.split(None, 2) for row in out.splitlines() if len(row.split(None, 2)) == 3)
                if "read_for_a_server()" in said and (of is None or ppid == str(of))]
    with w.server() as s:
        end = time.monotonic() + patience(20)
        while not (mine := readers(s.proc.pid)) and time.monotonic() < end:
            time.sleep(0.05)
        if by_a_signal:
            s.proc.terminate()
            s.proc.wait(patience(10))
    end = time.monotonic() + patience(5)
    while (left := set(mine) & set(readers())) and time.monotonic() < end:
        time.sleep(0.1)
    return ([] if mine else ["the server started no reading, so this measured nothing"]) + ([f"the reading goes on without its server: {left}"] if left else [])


def _stays_small(root: Path) -> list[str]:
    """A session keeps its server for days, and each has one. In December 2026 five of them held 17 GB: an old version kept what
    its daily reading of the transcripts had loaded. Here one reads 60 MB of them and answers 150 calls."""
    w = World(root, env={"TRINITY_AUTOSCAN_DISABLED": "0"})
    _long_history(w)

    def holds(s: Server) -> float:
        return int(subprocess.run(["ps", "-o", "rss=", "-p", str(s.proc.pid)], capture_output=True, text=True).stdout or 0) / 1024
    kept = w.trinity / "prompts" / "prompt_nodes.jsonl"

    def read() -> bool:
        return kept.exists() and kept.read_bytes().count(b"\n") >= 20_000
    with w.server() as s:
        for i in range(150):
            s.send(id=10 + i, method="tools/call", params={"name": "trust", "arguments": {"query": f"garden {i}"}})
            if not s.reply(10 + i, 30):
                return [f"call {i} was not answered"]
        end = time.monotonic() + patience(60)
        while not read() and time.monotonic() < end:
            time.sleep(0.2)
        mb = holds(s)
    return ([] if read() else ["the server never read the transcripts, so this measured nothing"]) + \
        ([] if 0 < mb < 200 else [f"the server holds {mb:.0f} MB after one reading of 60 MB and 150 calls; it began with about 60"])


def scenarios() -> Iterator[tuple[str, Check]]:
    yield "a server that has read a long history", _stays_small
    yield "a server that is closed while it reads", _closed_while_it_reads
    yield "a server that is ended by a signal while it reads", lambda root: _closed_while_it_reads(root, True)
    for tool in TOOLS:
        yield f"{tool}: every argument with a wrong value", _arguments(tool)
    yield "trust: none asked for, none given", _limits
    for name in CRITERIA:
        yield f"an item of the check: {name}", _criterion(name)
    yield "the server's program is updated under it", _updated_under_it
    for how in ("gone", "the same names, older dates"):
        yield f"the server's program is updated under it: {how}", lambda root, how=how: _updated_under_it(root, how)
    for stage in ("members", "chair", "last chair"):
        yield f"run_council: cancelled while the {stage} work{'' if stage == 'members' else 's'}", _cancelled(stage)
    yield "run_council: what is told on the way", _progress
    for names in (["claude", "claude", "codex"], ["gemini", "antigravity", "claude"]):
        yield f"one lab twice: {' '.join(names)}", _one_lab_twice(names)
