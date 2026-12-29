"""One command against another, over the states a computer can be in.

`status` says a lab is ready: then `plan` reaches it. `install --check` says Trinity is registered: then the command
that is registered starts it. A fix is printed: then running it ends the complaint. `verify` prints a card and a JSON:
then both tell the same story. None of these need a list of right words, so they hold when the words change."""
from __future__ import annotations

import itertools
import json
import re
import shlex
import subprocess
import tempfile
import tomllib
from collections.abc import Callable, Iterator
from pathlib import Path

from tests.lab_says import Says
from tests.world import LABS, PROGRAM, SHOWN, Run, World, broken

STATES = ("ready", "missing", "signed-out", "off", "unlisted")
Q = "Should 200 orders a day live in SQLite or in files? One developer, one machine."
Check = Callable[[Path], list[str]]


def machines() -> list[dict[str, str]]:
    """Every state on every lab, every pair of states on two labs, and all three alike."""
    rows = [dict(zip(LABS, (s, s, s))) for s in STATES]
    n = len(STATES)
    rows += [dict(zip(LABS, (STATES[a], STATES[b], STATES[(a + 2 * b) % n]))) for a, b in itertools.product(range(n), repeat=2)
             if not a == b == (a + 2 * b) % n]
    return rows


def _named(text: str, lab: str) -> bool:
    return any(w in text.lower() for w in SHOWN[lab])


def _fixes(run: Run) -> list[str]:
    """Trinity's own commands that a text offers as the repair."""
    return [c.strip().rstrip(".") for c in re.findall(r"(?:fix|run):\s+(trinity-local [^\n#]+)", run.said)]


def _one_machine(labs: dict[str, str]) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root).machine(**labs)
        w.run("install")
        ready = [lab for lab in LABS if labs[lab] == "ready"]
        status, as_json, check = w.run("status"), w.run("status", "--json"), w.run("install", "--check")
        plan = w.run("plan", Q, question=Q if ready else "", asked=tuple(lab for lab in LABS if labs[lab] in ("ready", "signed-out")))
        out = [x for r in (status, as_json, check, plan) for x in broken(r)]
        reached = {c["lab"] for c in plan.calls}
        for lab in ready:
            if lab not in reached:
                out.append(f"{lab} is ready and plan never asked it")
        # status against plan: what it calls ready is what answers
        checks = {c["name"].split(":")[1]: c for c in json.loads(as_json.out)["health"]["checks"] if c["name"].startswith("provider:")}
        for lab in LABS:
            row = checks.get(lab)
            if row and row["ok"] and lab not in ready and not re.search(r"off|disabled|not in|no entry|not used", row["detail"]):
                out.append(f"status calls {lab} fine ({row['detail'][:80]!r}); it is {labs[lab]}")
            if row and not row["ok"] and lab in ready:
                out.append(f"status faults {lab} ({row['detail'][:80]!r}); it is ready")
        if plan.code != 0 and re.search(r"Health:\s+green", status.said):
            out.append(f"status is green and plan fails: {plan.said.strip()[-160:]}")
        if (n := re.search(r"(\d) of 3 ready", check.said)) and int(n[1]) != len(ready):
            out.append(f"install --check counts {n[1]} ready, {len(ready)} are")
        for line in status.said.splitlines():
            for lab in LABS:
                if "✅" in line and PROGRAM[lab] in line.split() and labs[lab] == "missing":
                    out.append(f"status shows {lab} as installed: {line.strip()[:80]}")
        # what it tells the user to sign in to is not signed in
        for r in (status, check, plan):
            for lab, words in (("claude", "claude auth login|/login"), ("codex", "codex login"), ("antigravity", r"\bagy\b[^\n]{0,30}sign|agy auth")):
                for line in r.said.splitlines():
                    if labs[lab] == "ready" and re.search(rf"(fix|run):.*(?:{words})", line):
                        out.append(f"[{r.verb}] tells a signed-in {lab} to sign in: {line.strip()[:120]}")
        return out + _repairs(w, status, check)
    return go


def _repairs(w: World, *texts: Run) -> list[str]:
    """Each printed repair, done as printed, is not printed again."""
    out = []
    for r in texts:
        for fix in dict.fromkeys(_fixes(r)):
            try:
                argv = shlex.split(fix)[1:]
            except ValueError:
                out.append(f"[{r.verb}] prints a repair no shell can read: {fix}")
                continue
            if any("<" in a for a in argv) or argv[:1] in (["plan"], ["lens"], ["status"]) or "--check" in argv:
                continue        # a question to ask or a place to look, not a repair
            done = w.run(*argv)
            again = w.run(*r.argv)
            if done.code != 0:
                out.append(f"[{r.verb}] its repair fails: {fix}: exit {done.code}, {done.said.strip()[-120:]}")
            elif fix in _fixes(again):
                out.append(f"[{r.verb}] its repair repairs nothing: {fix}")
    return out


# ------------------------------------------------------------------------------- is it registered, or does it say so

def _starts(command: list[str], w: World, extra: dict[str, str]) -> bool:
    """Start it as a host does, and ask it who it is."""
    hello = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "x", "version": "1"}}}) + "\n"
    try:
        p = subprocess.run(command, input=hello, capture_output=True, text=True, timeout=20, cwd=w.project, env=w.env | extra)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False
    return '"serverInfo"' in p.stdout


HARM: dict[str, Callable[[dict], object]] = {
    "as installed": lambda e: e,
    "gone": lambda e: None,
    "null": lambda e: "null",
    "a text": lambda e: "trinity",
    "no command": lambda e: {k: v for k, v in e.items() if k != "command"},
    "a program that is not there": lambda e: e | {"command": "/no/such/python"},
    "switched off": lambda e: e | {"enabled": False, "disabled": True},
    "no arguments": lambda e: e | {"args": []},
}


def _registration(name: str) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root)
        w.run("install")
        out = []
        files = {"claude": w.home / ".claude.json", "antigravity": w.home / ".gemini" / "settings.json"}
        for lab, path in files.items():
            held = json.loads(path.read_text())
            entry = held["mcpServers"].pop("trinity-local")
            new = HARM[name](entry)
            if new is not None:
                held["mcpServers"]["trinity-local"] = None if new == "null" else new
            path.write_text(json.dumps(held))
            truth = isinstance(new, dict) and new.get("enabled") is not False and isinstance(new.get("command"), str) and _starts(
                [new["command"], *new.get("args", [])], w, new.get("env") or {})
            said = json.loads(w.run("install", "--check", "--json").out)
            row = next(m for m in said["members"] if m["provider"] == lab)
            if bool(row["registered"]) != truth:
                out.append(f"{lab}'s entry is {name}: install --check says registered={row['registered']}, and a host {'can' if truth else 'cannot'} start it")
        text = w.run("install", "--check")
        return out + broken(text) + _repairs(w, text)
    return go


CODEX_SAYS = {         # what stands in Codex's settings; COMMAND is a command that starts Trinity
    **{f"a time of {v}": f"[mcp_servers.trinity-local]\nCOMMAND\ntool_timeout_sec = {v}\n"
       for v in ("3600", "3_600", "3600.0", "3.6e3", "0xE10", "+3600", "60", "59.5", "1_0", "0x3C", "inf", '"3600"')},
    "a time and a note": "[mcp_servers.trinity-local]\nCOMMAND\ntool_timeout_sec = 3600  # a long one\n",
    "a time whose name is quoted": '[mcp_servers.trinity-local]\nCOMMAND\n"tool_timeout_sec" = 3600\n',
    "names in quotes": '["mcp_servers"."trinity-local"]\nCOMMAND\ntool_timeout_sec = 3600\n',
    "spaces in the heading": "[ mcp_servers . trinity-local ]\nCOMMAND\ntool_timeout_sec = 3600\n",
    "a time further down": "[mcp_servers.trinity-local]\nCOMMAND\n\n[mcp_servers.other]\ncommand = \"o\"\ntool_timeout_sec = 3600\n",
    "an entry inside a text": 'notes = """\n[mcp_servers.trinity-local]\nCOMMAND\ntool_timeout_sec = 3600\n"""\n',
    "an entry inside a text of the other kind": "notes = '''\n[mcp_servers.trinity-local]\nCOMMAND\ntool_timeout_sec = 3600\n'''\n",
    "an entry that is a note": "# [mcp_servers.trinity-local]\n# COMMAND\n",
    "no entry": 'model = "gpt-6.3-astra"\n',
}


def _codex_registration(name: str) -> Check:
    """What Codex's settings say is what Python's own reader of TOML finds in them, however it is spelled."""
    def go(root: Path) -> list[str]:
        w = World(root)
        path = w.home / ".codex" / "config.toml"
        w.run("install")
        ours = tomllib.loads(path.read_text())["mcp_servers"]["trinity-local"]
        command = f"command = {json.dumps(ours['command'])}\nargs = {json.dumps(ours['args'])}"
        path.write_text(CODEX_SAYS[name].replace("COMMAND", command.replace("\n", "\n# ") if name == "an entry that is a note" else command))
        held = (tomllib.loads(path.read_text()).get("mcp_servers") or {}).get("trinity-local") or {}
        run = w.run("install", "--check", "--json")
        told, out = json.loads(run.out), broken(run)
        row = next(m for m in told["members"] if m["provider"] == "codex")
        if bool(row["registered"]) != bool(held):
            out.append(f"{name}: a reader of TOML finds {held or 'no entry'}, install --check says registered={row['registered']}")
        text = w.run("install", "--check")
        seconds = held.get("tool_timeout_sec")
        short = bool(held) and not (isinstance(seconds, (int, float)) and seconds >= 600)
        if short != bool(re.search(r"tool_timeout_sec|cut (?:it |a council )?off|time ?out", text.said)):
            out.append(f"{name}: Codex waits {seconds!r} s, and install --check says {re.findall('.*(?:imeout|cut).*', text.said) or 'nothing of it'}")
        return out + broken(text)
    return go


# ------------------------------------------------------------------------------- the card of verify against its JSON

DIFF = "diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n@@ -1,2 +1,2 @@\n def f(x):\n-    return x\n+    return x + 1\n"
READS = {"pass": '{"votes": {"adds-one": "PASS"}, "where": {}, "why": ""}',
         "object": '{"votes": {"adds-one": "FAIL"}, "where": {"adds-one": "m.py:f"}, "why": "OBJECTION-%s: x may be missing"}',
         "silent": "", "broken": '{"votes": {"adds-one": "PA'}
TESTS = {"none": None, "green": "python3 -c 'import m; assert m.f(1) == 2'", "red": "python3 -c 'import m; assert m.f(1) == 3'",
         "green whatever": "true", "not there": "no-such-program-here", "exit 2": "sh -c 'exit 2'"}


def _card(reads: tuple[str, str, str], test: str, blocking: bool) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root)
        env = {k: v for k, v in w.env.items() if not k.startswith("GIT_") or k == "GIT_CONFIG_GLOBAL"}
        (w.project / "m.py").write_text("def f(x):\n    return x\n")
        subprocess.run("git init -q && git config user.email a@b.c && git config user.name a && git add . && git commit -qm x",
                       shell=True, cwd=w.project, env=env, check=True)
        (w.project / "m.py").write_text("def f(x):\n    return x + 1\n")
        labs = dict(zip(LABS, reads))
        for lab, how in labs.items():
            w.says(**{lab: Says(how, READS[how].replace("%s", lab), "" if how in ("pass", "object") else "Error: connection reset\n",
                                0 if how != "silent" else 1)})
        criteria = [{"id": "adds-one", "kind": "judgment", "statement": "f returns one more than it was given"}]
        if TESTS[test]:
            criteria.append({"id": "t", "kind": "test", "statement": "it adds", "command": TESTS[test], "blocking": blocking})
        (w.project / "criteria.json").write_text(json.dumps(criteria))
        (w.project / "change.diff").write_text(DIFF)
        argv = ["verify", "--diff", "change.diff", "--criteria", "criteria.json"]
        card, data = w.run(*argv, question=DIFF), w.run(*argv, "--json", question=DIFF)
        out = [x for r in (card, data) for x in broken(r) if "a_lab_that" not in x
               and not (test == "red" and "a traceback" in x)]     # the project's own test prints that one
        told, said = json.loads(data.out), card.said
        voters = [lab for lab in LABS if labs[lab] in ("pass", "object")]
        objectors = [lab for lab in LABS if labs[lab] == "object"]

        def wrong(text: str) -> None:
            out.append(f"{'/'.join(reads)}, test {test}{'' if blocking else ' (not blocking)'}: {text}")
        want = "STOP" if test in ("red", "exit 2") and blocking else "READ"
        for name, got in (("the JSON", told["triage"]), ("the card", said.split()[0])):
            if got != want:
                wrong(f"{name} says {got}, right is {want}")
        for r, name in ((card, "the card"), (data, "the JSON")):
            if (r.code == 2) != (want == "STOP"):
                wrong(f"{name}'s exit code is {r.code} at {want}")
        for lab in objectors:
            for name, text in (("the card", said), ("the JSON", data.out)):
                if f"OBJECTION-{lab}" not in text:
                    wrong(f"{name} leaves out the objection of {lab}")
        for lab in set(LABS) - set(voters):
            if not _named(said, lab):
                wrong(f"the card does not name {lab}, which gave no vote")
        if test in ("red", "exit 2") and (m := re.search(r"(?:[Nn]o test|without a test|[Nn]othing tested|not tested)[^\n]*(?:\n[ \t]+[^\n]*)*\n[ \t]+(?:- )?\[?t\b[^\n]*", said)):
            wrong(f"t was run just now and is red, and the card has it under {m[0][:160]!r}")
        n = len(voters)
        if n < 3 and f"{n} of 3" not in said:
            wrong(f"the card does not say that {n} of 3 voted")
        for claim, true in ((r"[Nn]o reviewer raised a concern", n > 0 and not objectors), (r"panel not run|no panel ran", False),
                            (r"panel agreed|panel unanim", n == 3 and not objectors), (r"none ran", not TESTS[test] or test == "not there"),
                            (r"no relevant test", test != "green")):
            if re.search(claim, said) and not true:
                wrong(f"the card says {re.search(claim, said)[0]!r}")      # type: ignore[index]
        open_ids = {u["id"] if isinstance(u, dict) else u for u in told.get("unverified") or []}
        for cid, proven in (("adds-one", False), ("t", test == "green")):
            if any(c["id"] == cid for c in criteria):
                if cid not in open_ids and not proven and not (test in ("red", "exit 2")):
                    wrong(f"{cid} was not shown by a test and is not on the list of what is unverified: {sorted(open_ids)}")
                if cid in open_ids and proven:
                    wrong(f"{cid} is green and depends on the change, and is listed as unverified")
        return out
    return go


def cards() -> Iterator[tuple[str, Check]]:
    kinds = list(READS)
    for i, test in enumerate(TESTS):
        for j in range(4):
            reads = (kinds[j], kinds[(j + i) % 4], kinds[(j + 2 * i + 1) % 4])
            yield f"verify's card: {'/'.join(reads)}, test {test}", _card(reads, test, True)
    for reads in (("pass",) * 3, ("object",) * 3, ("silent",) * 3, ("broken",) * 3):
        yield f"verify's card: {'/'.join(reads)}", _card(reads, "none", True)
    yield "verify's card: a red test that does not block", _card(("pass", "pass", "pass"), "red", False)


# ------------------------------------------------------------------------------- the settings, the calls and the record

def _effort(call: dict) -> str | None:
    """The effort a call really asked for, in each program's own way."""
    argv = call["argv"]
    for i, a in enumerate(argv):
        if a == "--effort":
            return argv[i + 1]
        if m := re.fullmatch(r'model_reasoning_effort="?(\w+)"?', a):
            return m[1]
    m = re.search(r"-(minimal|low|medium|high|xhigh|max)$", call["model"] or "") if call["lab"] == "antigravity" else None
    return m[1] if m else None


def the_record_is_what_happened(run: Run, tree: dict) -> Iterator[str]:
    """Every model and effort on record is one its program was started with, and nobody is counted twice."""
    reads = (tree.get("panel") or {}).get("reads") or []
    members = (run.council or {}).get("member_results") or []
    kinds = {"anthropic": "claude", "openai": "codex", "google": "antigravity"}
    for r in reads:
        lab = kinds.get(r["lab"], r["provider"])
        calls = [c for c in run.calls if c["lab"] == lab]
        if not calls and r.get("votes"):
            yield f"{r['provider']} is on record and its program was never started"
        if not calls:
            continue
        if None in {c["model"] for c in calls}:      # started without a model: the record is what the program says it took
            continue
        if r["model"] not in {c["model"] for c in calls} and not any("other-model" in str(v) for v in run.labs.values()):
            yield f"{r['provider']} is on record as {r['model']}, it was started as {sorted({str(c['model']) for c in calls})}"
        same = [c for c in calls if c["model"] == r["model"]]
        if r.get("effort") and same and r["effort"] not in {_effort(c) for c in same}:
            yield f"{r['provider']} is on record with effort {r['effort']}, it was started with {sorted({str(_effort(c)) for c in same})}"
    for m in members:
        calls = [c for c in run.calls if c["lab"] in (m["provider"], *(k for k in LABS if k in m["provider"]))]
        if calls and not {m.get("model"), None} & {c["model"] for c in calls}:
            yield f"{m['provider']} is on record as {m.get('model')}, it was started as {sorted({str(c['model']) for c in calls})}"
        said = (m.get("metadata") or {}).get("effort")
        if (same := [c for c in calls if c["model"] == m.get("model")]) and said not in {_effort(c) for c in same}:
            yield f"{m['provider']} is on record with effort {said}, it was started with {sorted({str(_effort(c)) for c in same})}"
    names = [m["provider"] for m in members]
    if len(names) != len(set(names)):
        yield f"a lab is counted twice: {names}"


def _set(**fields: object) -> Callable[[dict], object]:
    return lambda providers: providers["claude"].update(fields)


SETTINGS: dict[str, tuple[Callable[[dict], object], dict[str, str]]] = {
    "as they come": (lambda p: None, {}),
    "an alias for a model": (_set(model="opus", args=["--model", "opus"]), {}),
    "a model and other args": (_set(model="claude-fable-5-2", args=["--model", "claude-opus-5-5"]), {}),
    "no model": (lambda p: [p[lab].pop("model") for lab in LABS], {}),
    "a program by its full path": (lambda p: p["claude"].update(command=["$BIN/claude", "-p"]), {}),
    "a program behind env": (lambda p: p["claude"].update(command=["/usr/bin/env", "X=1", "$BIN/claude", "-p"]), {}),
    **{f"the effort in the args{how}": (lambda p, form=form: (p["claude"].update(args=["--effort", "low"]), p["codex"].update(args=["-c", form])), {})
       for how, form in (("", "model_reasoning_effort=low"), (", in quotes", 'model_reasoning_effort="low"'))},
    "verify at another effort": (lambda p: [p[lab].update(verify_effort="low") for lab in LABS], {}),
    "verify with another model": (lambda p: (p["claude"].update(verify_model="claude-sonnet-5-6"), p["codex"].update(verify_model="gpt-6-luna"),
                                             p["antigravity"].update(verify_model="gemini-4-flash-low")), {}),
    "effort on a Gemini without one": (lambda p: p["antigravity"].update(model="gemini-4-neon", verify_effort="high"), {}),
    "a second model at a limit": (lambda p: [p[lab].update(fallback_model=m) for lab, m in (
        ("claude", "claude-sonnet-5-6"), ("codex", "gpt-6-luna"), ("antigravity", "gemini-4-flash-medium"))],
        {"claude": "limit-err unless=claude-sonnet-5-6", "codex": "limit-err unless=gpt-6-luna", "antigravity": "limit-err unless=gemini-4-flash-medium"}),
    **{f"a second model, and the first one's limit {how}": (lambda p: [p[lab].update(fallback_model=m) for lab, m in (
        ("claude", "claude-sonnet-5-6"), ("codex", "gpt-6-luna"), ("antigravity", "gemini-4-flash-medium"))],
        {lab: f"{act} unless={m}" for lab, m in (("claude", "claude-sonnet-5-6"), ("codex", "gpt-6-luna"), ("antigravity", "gemini-4-flash-medium"))})
       for how, act in (("is an answer", "limit-out"), ("holds an old reply", "limit-reply"))},
    "the second model is at its limit too": (lambda p: p["claude"].update(fallback_model="claude-sonnet-5-6"), {"claude": "limit-err"}),
    "a second Claude by another name": (lambda p: p.update({"claude-work": p["claude"] | {"label": "Claude at work"}}), {}),
    "Claude by another name only": (lambda p: p.update({"writer": p.pop("claude")}), {}),
}


AGYS_OWN = "Gemini 4 Neon (High)"


def _with_settings(name: str, verb: str, renamed: bool = False) -> Check:
    """`renamed`: the same labs under names of the user's own. The name of a provider decides nothing."""
    def go(root: Path) -> list[str]:
        change, labs = SETTINGS[name]
        w = World(root, **labs)
        w.run("config", "--init")
        path = w.trinity / "config.json"
        config = json.loads(path.read_text())
        change(config["providers"])
        if renamed:
            config["providers"] = {f"{k}-mine" if k in LABS else k: v for k, v in config["providers"].items()}
        path.write_text(json.dumps(config).replace("$BIN", str(w.home / ".local" / "bin")))
        w.write(".gemini/antigravity-cli/settings.json", json.dumps({"model": AGYS_OWN}))      # what agy takes when it is given none
        seats = [n for n in config["providers"] if n.endswith("-mine")]
        panel = ("--members", ",".join(seats)) if seats else ()
        (w.project / "criteria.json").write_text(json.dumps([{"id": "adds-one", "kind": "judgment", "statement": "f returns one more"}]))
        (w.project / "change.diff").write_text(DIFF)
        out = []
        if verb == "verify":
            run = w.run("verify", "--diff", "change.diff", "--criteria", "criteria.json", "--json", *panel, question=DIFF)
            tree = json.loads(run.out)
            if not tree["panel"]["reads"] or not run.calls:
                out.append("[verify] three labs are there and none was asked")
            out += [f"[verify] {x}" for x in the_record_is_what_happened(run, tree)]
            for lab in LABS:
                left = w.run("verify", "--diff", "change.diff", "--criteria", "criteria.json", "--json", *panel, "--exclude-lab", lab, question=DIFF)
                if any(c["lab"] == lab for c in left.calls):
                    out.append(f"[verify] --exclude-lab {lab} and {PROGRAM[lab]} was started")
                out += [f"[verify, without {lab}] {x}" for x in the_record_is_what_happened(left, json.loads(left.out))]
            card = w.run("verify", "--diff", "change.diff", "--criteria", "criteria.json", *panel, question=DIFF).out
            out += [f"[verify] {r['provider']} is lost ({r['error']}) and the card says it read" for r in tree["panel"]["reads"]
                    if r.get("error") and re.search(rf"\b{re.escape(r['provider'])} read on\b", card)]
            voted = {k for k, v in tree["panel"]["votes"].items() if v}      # an objection from an old reply is no vote
            if "unless=" in str(labs) and len(voted) != len(LABS):
                out.append(f"[verify] each lab has a second model that answers, and only {sorted(voted)} voted")
        else:
            run = w.mcp("run_council", {"task": Q} | ({"members": seats} if seats else {}), question=Q)
            out += [f"[run_council] {x}" for x in the_record_is_what_happened(run, {})]
            for m in (run.council or {}).get("member_results") or [] if name == "no model" else ():
                if "antigravity" in m["provider"] and m.get("model") != AGYS_OWN:
                    out.append(f"[run_council] agy was given no model, so it took {AGYS_OWN}, and {m.get('model')} is on record")
            if not run.calls:
                out.append("[run_council] three labs are there and none was asked")
            if not run.told.get("council_run_id"):
                return out + [x for x in broken(run) if "a_lab_that" not in x]
            known = w.mcp("get_council_status", {"council_run_id": run.told.get("council_run_id")})
            if known.told.get("status") in (None, "unknown") or known.told.get("status") != run.told.get("status"):
                out.append(f"get_council_status of the council just run says {known.told.get('status')!r}, run_council said {run.told.get('status')!r}")
        return out + [x for x in broken(run) if "a_lab_that" not in x]
    return go


def _asked_twice(names: list[str]) -> Check:
    """The same lab named twice, in any spelling, is one lab."""
    def go(root: Path) -> list[str]:
        w = World(root)
        run = w.mcp("run_council", {"task": Q, "members": names}, question=Q)
        out = [f"members {names}: {x}" for x in the_record_is_what_happened(run, {})]
        given = [{"provider": n, "content": f"{n}: keep them in SQLite, one developer writes."} for n in names]
        run = w.mcp("run_council", {"task": Q, "responses": given})
        out += [x for x in broken(run) if "a_lab_that" not in x]
        told = run.told.get("outcome") or run.told
        if (told.get("member_count") or 0) > len({n.lower().replace("gemini", "antigravity").replace("gpt", "codex") for n in names}):
            out.append(f"responses from {names}: counted as {told.get('member_count')} labs")
        return out
    return go


def _given_a_failure(root: Path) -> list[str]:
    """An answer handed in that is a lab's limit notice or error is no answer."""
    out = []
    bad = {"claude": "You've hit your session limit · resets 5pm (America/New_York)",
           "codex": "ERROR: You've hit your usage limit. Upgrade to Pro or try again in 2 hours 11 minutes.",
           "antigravity": "Individual quota reached. Contact your administrator to enable overages. Resets in 3h20m1s."}
    from tests.lab_says import envelope
    for lab, text in [*bad.items(), ("claude", envelope("API Error: 529 overloaded", is_error=True))]:
        w = World(Path(tempfile.mkdtemp(dir=root)))
        given = [{"provider": n, "content": text if n == lab else f"{n}: keep them in SQLite, one developer writes."} for n in LABS]
        run = w.mcp("run_council", {"task": Q, "responses": given})
        told = run.told.get("outcome") or run.told
        out += [x for x in broken(run) if "a_lab_that" not in x]
        if (told.get("member_count") or 0) > 2 or lab in {m["provider"] for m in (run.council or {}).get("member_results") or []}:
            out.append(f"{text[:40]!r} of {lab}, handed in as its answer, was counted as one")
    return out


# ------------------------------------------------------------------------------- what is sent to whom

KEPT = {"a prompt you typed": "MARK-PROMPT", "a model's old answer": "MARK-ANSWER", "the lens": "MARK-LENS", "the lens in one paragraph": "MARK-CORE",
        "an old council": "MARK-COUNCIL", "the concerns of old checks": "MARK-CONCERN", "the user's notes to their agent": "MARK-NOTES",
        "another project's file": "MARK-FILE", "the user's settings": "MARK-SETTING"}
# Every kind of thing that may reach a lab, by command. README.md and docs/privacy.html say each of them in words; a new
# one here is a new promise there first.
SENT = {
    "plan": {"the question", "the lens", "the lens in one paragraph"},
    "verify": {"the change", "what it should do", "the context"},
    "lens": {"a prompt you typed", "a model's old answer"},
}


def _what_is_sent(root: Path) -> list[str]:
    w = World(root)
    w.history([f"No, MARK-PROMPT-{i} ship the garden first and polish the shop later, because Ana waits for it this week." for i in range(24)],
              answer="MARK-ANSWER: I would polish the shop first.")
    w.run("ingest-recent")
    w.write(".trinity/memories/lens.md", "# Lens\n\n## Tensions\n\n### 1. MARK-LENS speed now \u2194 being sure\n\nboth\n")
    w.write(".trinity/core.md", "MARK-CORE likes to ship.\n")
    w.write(".trinity/council_outcomes/council_00000000000000aa.json", json.dumps({"council_run_id": "council_00000000000000aa", "task": "MARK-COUNCIL"}))
    w.write(".trinity/verify_concerns.jsonl", json.dumps({"why": "MARK-CONCERN"}) + "\n")
    w.write(".claude/CLAUDE.md", "MARK-NOTES")
    w.write("other project/secret.txt", "MARK-FILE")
    w.write(".claude/settings.json", json.dumps({"env": {"KEY": "MARK-SETTING"}}))
    (w.project / "criteria.json").write_text(json.dumps([{"id": "adds-one", "kind": "judgment", "statement": "MARK-CLAIM"}]))
    (w.project / "change.diff").write_text(DIFF.replace("return x + 1", "return x + 1  # MARK-DIFF"))
    (w.project / "context.txt").write_text("MARK-CONTEXT")
    marks = KEPT | {"the question": "MARK-QUESTION", "the change": "MARK-DIFF", "what it should do": "MARK-CLAIM", "the context": "MARK-CONTEXT"}
    out = []
    runs = {"plan": ["plan", f"MARK-QUESTION {Q}"], "verify": ["verify", "--diff", "change.diff", "--criteria", "criteria.json", "--context", "context.txt"],
            "status": ["status"], "trust": ["trust", "MARK"], "install": ["install"], "install --check": ["install", "--check"],
            "ingest-recent": ["ingest-recent"], "telemetry-show": ["telemetry-show"], "uninstall": ["uninstall"], "lens": ["lens"]}
    for verb, argv in runs.items():
        run = w.run(*argv)
        sent = {name for name, mark in marks.items() for c in run.calls if mark in c["prompt"] or mark in " ".join(c["argv"])}
        for name in sorted(sent - SENT.get(verb, set())):
            out.append(f"`{verb}` sends {name} to {sorted({c['lab'] for c in run.calls if marks[name] in c['prompt']})}, and nobody was told")
        for name in sorted(SENT.get(verb, set()) - sent):
            out.append(f"`{verb}` is said to send {name}, and did not: this situation checks nothing")
        logged = [p for p in w.trinity.glob("analytics/*") for m in marks.values() if m in p.read_text(errors="replace")]
        if logged:
            out.append(f"`{verb}` writes the user's words into {sorted({p.name for p in logged})}")
    return out


# ------------------------------------------------------------------------------- one after the other

def _then_status(root: Path) -> list[str]:
    """What was just made is what `status` shows."""
    w = World(root)
    w.history([f"No, ship the garden first and polish the shop later, number {i}, because Ana waits for it this week." for i in range(24)])
    w.run("ingest-recent")
    before = w.run("status").said
    out = [] if "not built" in before else [f"no lens was built, and status says {before[-300:]!r}"]
    if w.run("lens").code == 0 and re.search(r"Lens:\s+not built|never been built", w.run("status").said):
        out.append("a lens was just built and status says there is none")
    w.run("plan", Q)
    n = re.search(r"Councils:\s+(\d+)", w.run("status").said)
    if not n or n[1] != "1":
        out.append(f"one council was run and status counts {n and n[1]}")
    return out


COMMANDS = ('rg "a  b" src', "git log --format='%h  %s' -5", "ls 'my  folder'", "grep -n \"it's\" README.md", "cat 'x\ty'")


def _a_command_stays_as_it_was(command: str) -> Check:
    """The chairman's first check is shown letter for letter, or not at all."""
    def go(root: Path) -> list[str]:
        w = World(root)
        block = {"winner": "codex", "confidence": "medium", "task_type": "architecture", "decision": "Use SQLite.", "flip_condition": "x",
                 "first_check": {"look_at": "who writes to the file", "command": command, "go_on_if": "one writer", "otherwise": "ask again"},
                 "agreed_claims": [], "disagreed_claims": [], "routing_lesson": "n"}
        w.says(chair=True, claude=Says("a command", "Use SQLite.\n```routing-json\n" + json.dumps(block) + "\n```"))
        run = w.mcp("run_council", {"task": Q}, question=Q)
        told = (run.told.get("outcome") or {}).get("first_check") or {}
        if told.get("look_at") != "who writes to the file":
            return [f"the chairman's first check is lost: {told}"]
        shown = told.get("command")
        out = [f"the chairman's command {command!r} is handed on as {shown!r}"] if shown not in (None, command) else []
        if shown is None and "\t" not in command:
            out.append(f"the chairman's command {command!r} only reads, and it is dropped")
        import html
        for page in (w.trinity / "review_pages").glob("*.html"):
            text = html.unescape(page.read_text(encoding="utf-8"))
            if shown and command not in text and " ".join(command.split())[:12] in text:
                out.append(f"the page shows the command {command!r} in another way")
        return out
    return go


def scenarios() -> Iterator[tuple[str, Check]]:
    for labs in machines():
        yield f"a computer: {', '.join(f'{k} {v}' for k, v in labs.items())}", _one_machine(labs)
    for name in HARM:
        yield f"the registration is {name}", _registration(name)
    for name in CODEX_SAYS:
        yield f"Codex's settings hold {name}", _codex_registration(name)
    yield from cards()
    for name in SETTINGS:
        for verb in ("verify", "run_council"):
            yield f"settings: {name}, {verb}", _with_settings(name, verb)
            yield f"settings: {name}, {verb}, other names", _with_settings(name, verb, renamed=True)
    for names in (["claude", "claude"], ["claude", "Claude", "codex"], ["gemini", "antigravity"], ["gpt", "codex", "claude"]):
        yield f"asked twice: {names}", _asked_twice(names)
    yield "an answer handed in that is a limit notice", _given_a_failure
    yield "what is sent to whom", _what_is_sent
    yield "status after a lens and a council", _then_status
    for command in COMMANDS:
        yield f"a first check: {command!r}", _a_command_stays_as_it_was(command)
