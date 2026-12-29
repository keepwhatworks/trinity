"""The situations Trinity is run in: every command and tool, with labs that answer and labs that fail in every way
they are known to, in new, used, damaged and older homes. tests/world.py holds the rules each run is held to.

A scenario is a function from a fresh folder to a list of complaints. `python -m tests.every_run` prints them as JSON."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Iterator

from tests.fake_lab import FAILURES, gave_none
from tests.lab_says import FAILED, LIMIT, Says, chairs, members, readers
from tests.world import LABS, SHOWN, Run, World, broken, installed, printed_commands, split_command

Q = "Should 200 orders a day live in SQLite or in files? One developer, one machine."
DIFF = "--- a/m.py\n+++ b/m.py\n@@ -1,2 +1,2 @@\n def f(x):\n-    return x\n+    return x + 1\n"
CLAIM = {"id": "adds-one", "kind": "judgment", "statement": "f returns one more than it was given"}
PROMPTS = [f"No, {a} first and {b} later, because the {c} already waits for it this week, number {i}."
           for i, (a, b, c) in enumerate((a, b, c) for a in ("ship it", "check it", "write it down", "ask Ana")
                                         for b in ("polish it", "measure it", "rename it") for c in ("shop", "garden"))]
Check = Callable[[Path], list[str]]


def _label(run: Run) -> str:
    return " ".join(["trinity-local", *run.argv])[:90]


def _broken(*runs: Run) -> list[str]:
    return [f"[{_label(r)}] {why}" for r in runs for why in broken(r)] + _commands_work(runs)


# ---------------------------------------------------------------- what a run printed can be typed

_PARSE = """import contextlib, io, json, sys
from trinity_local.main import build_parser
for argv in json.load(sys.stdin):
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            build_parser().parse_args(argv)
    except SystemExit as e:
        if e.code:
            print(json.dumps([argv, err.getvalue().strip().splitlines()[-1][:160]]))
"""


def _commands_work(runs: tuple[Run, ...]) -> list[str]:
    """Every command a run printed splits as a shell splits it, and Trinity's own parser takes it."""
    out, argvs, where = [], [], {}
    for run in runs:
        for command in printed_commands(run.said):
            try:
                argv = split_command(command)[1:]
            except ValueError as e:
                out.append(f"[{_label(run)}] printed `{command}`, which a shell refuses: {e}")
                continue
            argvs.append(argv)
            where[json.dumps(argv)] = (run, command)
    if argvs:
        env = {**os.environ, "PYTHONPATH": str(installed())}
        told = subprocess.run([sys.executable, "-c", _PARSE], input=json.dumps(argvs), capture_output=True, text=True, env=env)
        for line in told.stdout.splitlines():
            argv, why = json.loads(line)
            run, command = where[json.dumps(argv)]
            out.append(f"[{_label(run)}] printed `{command}`, which Trinity refuses: {why}")
    return out


# ---------------------------------------------------------------- counts and names against what the labs did

def _council_tells_the_truth(run: Run, asked: tuple[str, ...] = LABS) -> list[str]:
    """What the record and the result say about who took part is what the labs' own call log says."""
    out, rec = [], run.council
    answered = [lab for lab in asked if not gave_none(lab, run.labs[lab])]
    if not answered:
        return out if not rec or not rec.get("winner_provider") else [f"[{_label(run)}] nobody answered and there is a winner"]
    if not rec:
        return [f"[{_label(run)}] {len(answered)} labs answered and no council is on record"]
    told = run.told.get("outcome") or run.told
    failed = sorted(set(asked) - set(answered))
    if run.verb == "--mcp":
        if bool(told.get("degraded")) != bool(failed):
            out.append(f"degraded is {told.get('degraded')!r} with {len(failed)} labs lost")
        if told.get("member_count") not in (None, len(answered)):
            out.append(f"member_count is {told['member_count']}, {len(answered)} answered")
        if sorted(m["provider"] for m in told.get("failed_members") or []) != failed:
            out.append(f"failed_members is {told.get('failed_members')!r}, {failed} failed")
    if told.get("decision") and "SQLite" not in told["decision"]:
        out.append(f"the decision is {told['decision']!r}")
    for m in rec.get("member_results") or []:
        used = {c["model"] for c in run.calls if c["lab"] == m["provider"]}
        if m.get("model") and used and m["model"] not in used and "other-model" not in run.labs[m["provider"]]:
            out.append(f"{m['provider']} is on record as {m['model']}, it was called as {sorted(map(str, used))}")
        if "ANSWER: keep the orders" not in (m.get("output_text") or "") and run.labs[m["provider"]] in ("good", "notice"):
            out.append(f"what {m['provider']} answered is not what is on record: {(m.get('output_text') or '')[:80]!r}")
    page = rec and list((run.home / ".trinity" / "review_pages").glob(f"{rec['council_run_id']}*"))
    if page:
        html = page[0].read_text(encoding="utf-8")
        for lab in failed:
            if not any(w in html.lower() for w in SHOWN[lab]):
                out.append(f"the council's page does not say that {lab} gave nothing")
    return [f"[{_label(run)}] {o}" for o in out]


def _verify_tells_the_truth(run: Run, asked: tuple[str, ...] = LABS) -> list[str]:
    votes = (run.told.get("panel") or {}).get("votes")
    voters = {lab for lab in asked if run.labs[lab].split()[0] in ("good", "object", "notice")}
    objects = {lab for lab in voters if "object" in run.labs[lab]}
    out = []
    loose = {lab for lab in voters if run.labs[lab].startswith("notice") and lab != "claude"}     # words around a vote may cost it
    if votes is not None and not voters - loose <= set(votes) <= voters:
        out.append(f"votes from {sorted(votes)}, {sorted(voters)} voted")
    if votes is not None and {lab for lab, ok in votes.items() if not ok} != objects:
        out.append(f"objections are {[v for v, ok in votes.items() if not ok]}, {sorted(objects)} objected")
    if not run.told:
        said = run.said
        if f"{len(voters)} of {len(asked)}" not in said and len(voters) != len(asked) and run.code is not None:
            out.append(f"does not say that {len(voters)} of {len(asked)} labs voted")
        for lab in objects:
            if "sees no guard for a missing x" not in said:
                out.append(f"the objection of {lab} is not shown")
    if run.told.get("triage", "READ") == "STOP" or run.said.startswith("STOP"):
        out.append("STOP without a red test")
    return [f"[{_label(run)}] {o}" for o in out]


# ---------------------------------------------------------------- the scenarios

def _verify_files(w: World, criteria: list[dict], diff: str = DIFF) -> list[str]:
    (w.project / "change.diff").write_text(diff)
    (w.project / "criteria.json").write_text(json.dumps(criteria))
    return ["--diff", "change.diff", "--criteria", "criteria.json"]


def _plan(labs: dict[str, str], how: str) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root, **labs)
        run = w.run("plan", Q, question=Q, asked=LABS) if how == "cli" else w.mcp("run_council", {"task": Q}, question=Q, asked=LABS)
        return _broken(run) + _council_tells_the_truth(run)
    return go


def _no_chair(act: str, how: str) -> Check:
    """The labs answered and none of them gives a verdict as chairman: no finished council, and what they said is told."""
    def go(root: Path) -> list[str]:
        w = World(root, **{lab: f"good chair={act}" for lab in LABS})
        run = w.run("plan", Q, question=Q, asked=LABS) if how == "cli" else w.mcp("run_council", {"task": Q}, question=Q, asked=LABS)
        out = _broken(run)
        if run.council:
            out.append(f"it is on record as a council, with winner {run.council.get('winner_provider')!r}")
        if run.code == 0 and how == "cli" or how == "mcp" and run.told.get("ok") is not False:
            out.append(f"it reads as a success: exit {run.code}, {str(run.told)[:100]}")
        told = run.out + run.err if how == "cli" else json.dumps(run.told)
        out += [f"what {SHOWN[lab][0]} answered was paid for and is not told" for lab, name in (("claude", "CLAUDE"), ("codex", "CODEX"), ("antigravity", "AGY")) if f"{name} ANSWER" not in told]
        for p in (w.trinity / "portal_pages" / "status").glob("*.json"):
            state = json.loads(p.read_text())
            if state.get("status") in ("completed", "running") or (state.get("synthesis") or {}).get("status") in ("done", "running", "completed"):
                out.append(f"its progress is on record as {state.get('status')!r}, the chair's part as {(state.get('synthesis') or {}).get('status')!r}")
        return out
    return go


def _verify(labs: dict[str, str], how: str, exclude: str | None = None) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root, **labs)
        asked = tuple(lab for lab in LABS if lab != exclude)
        if how == "mcp":
            run = w.mcp("verify", {"criteria": [CLAIM], "diff": DIFF, "cwd": str(w.project), **({"exclude_lab": exclude} if exclude else {})},
                        asked=asked, question=DIFF)
        else:
            run = w.run("verify", *_verify_files(w, [CLAIM]), *(["--exclude-lab", exclude] if exclude else []),
                        *(["--json"] if how == "json" else []), asked=asked, question=DIFF)
        return _broken(run) + _verify_tells_the_truth(run, asked)
    return go


def _lens(labs: dict[str, str]) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root, **labs)
        w.history(PROMPTS)
        w.run("ingest-recent")
        w.write(".trinity/memories/lens.md", "# the lens that was there\n")
        w.write(".trinity/core.md", "the core that was there\n")
        run = w.run("lens")
        out = _broken(run)
        now = (w.trinity / "memories" / "lens.md").read_text()
        works = any(how.split()[0] in ("good", "object") for how in labs.values()) or len(labs) < 3
        if works and (run.code != 0 or "the lens that was there" in now):
            out.append(f"a lab answered and no lens was built: exit {run.code}, {run.said.strip()[-200:]}")
        if not works and "the lens that was there" not in now:
            out.append("no lab answered and the old lens is gone")
        return out
    return go


def _looks(home: Callable[[World], object], *argv: str) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root)
        home(w)
        piped, shown = w.run(*argv), w.run(*argv, types="")
        out = _broken(piped) + [f"at a terminal: {x}" for x in _broken(shown)]
        a, b = (re.sub(r"[0-9a-f-]{8,}|\d+", "0", r.out) for r in (piped, shown))
        return out if a == b else [*out, f"a person at a terminal reads something else than a pipe gets: {b[-200:]!r}"]
    return go


def _used(w: World) -> None:
    """A home with a council, a verify and a lens in it."""
    w.history(PROMPTS)
    w.run("install")
    w.set(codex="crash").run("plan", Q)
    w.set(codex="object").run("verify", *_verify_files(w, [CLAIM]))
    w.set(codex="good").run("lens")


LOOKS = (("status",), ("status", "--json"), ("install", "--check"), ("install", "--check", "--json"), ("trust",),
         ("trust", "orders in SQLite"), ("trust", "orders", "--json"), ("uninstall",), ("telemetry-show",),
         ("telemetry-show", "--wire"), ("config",), ("config", "--json"), ("config", "--path"), ("lens-show",))

DAMAGE: dict[str, Callable[[Path], object]] = {
    "empty": lambda p: p.write_bytes(b""),
    "cut off": lambda p: p.write_bytes(p.read_bytes()[: max(1, len(p.read_bytes()) // 2)]),
    "a list": lambda p: p.write_text("[]"),
    "null": lambda p: p.write_text("null"),
    "other values": lambda p: p.write_text(json.dumps({k: 7 for k in _keys(p)})),
    "not text": lambda p: p.write_bytes(b"\xff\xfe\x00\x80garbage\n"),
    "a folder": lambda p: (p.unlink(), p.mkdir()),
    "a dead link": lambda p: (p.unlink(), p.symlink_to("/nowhere/at/all")),
    "not readable": lambda p: p.chmod(0),
}


def _keys(p: Path) -> list[str]:
    try:
        first = json.loads(p.read_text().splitlines()[0]) if p.suffix == ".jsonl" else json.loads(p.read_text())
        return list(first) if isinstance(first, dict) else ["x"]
    except (ValueError, OSError, IndexError):
        return ["x"]


def _damaged(kind: str, part: int, parts: int) -> Check:
    """One damage to one file of a used home at a time, then the commands that read it."""
    def go(root: Path) -> list[str]:
        w = World(root)
        _used(w)
        home = w.home
        files = [p for p in sorted(home.rglob("*")) if p.is_file() and not p.is_symlink() and "bin" not in p.parts
                 and (".trinity" in p.parts or p.suffix in (".json", ".toml")) and p.suffix != ".lock"]
        out: list[str] = []
        for i, path in enumerate(files):
            if i % parts != part:
                continue
            was, mode = path.read_bytes(), path.stat().st_mode
            DAMAGE[kind](path)
            verb = (("status",), ("trust", "orders"), ("plan", Q), ("install", "--check"))[(i // parts + part) % 4]
            for run in (w.run(*verb), w.run("status", "--json")):
                name = str(path.relative_to(home))
                for why in broken(run):
                    if not why.startswith(("it_speaks_plainly", "a_lab_that")):
                        out.append(f"[{_label(run)}] with {name} {kind}: {why}")
            if path.is_dir() and not path.is_symlink():
                import shutil
                shutil.rmtree(path)
            else:
                path.chmod(0o600) if not path.is_symlink() and path.exists() else None
                path.unlink(missing_ok=True)
            path.write_bytes(was)
            path.chmod(mode)
        return out
    return go


CONFIGS = (".claude.json", ".codex/config.toml", ".gemini/settings.json")


def _round_trip(before: Callable[[World], object]) -> Check:
    """install, install again, uninstall: the second changes nothing, and the third gives the user's files back."""
    def go(root: Path) -> list[str]:
        w = World(root)
        before(w)
        first = w.files()
        texts = {n: (w.home / n).read_bytes() for n in CONFIGS if (w.home / n).is_file()}
        runs = [w.run("install"), w.run("install"), w.run("install", "--check"), w.run("uninstall", "--yes")]
        out = _broken(*runs)
        if again := [p for p in runs[1].changed if not p.startswith(".trinity/")]:
            out.append(f"a second install changed {again}")
        for n, text in texts.items():
            now = (w.home / n).read_bytes() if (w.home / n).exists() else None
            if now != text and _means(n, now) != _means(n, text):
                out.append(f"after uninstall {n} does not hold what it held: {(now or b'nothing')[:200]!r}")
        for p in sorted(set(w.files()) - set(first)):
            copy = p.endswith(".bak") and any(Path(p).name in r.said for r in runs)      # it said where it keeps the old one
            if not p.startswith(".trinity") and w.files()[p][0] != "dir" and not copy:
                out.append(f"after uninstall {p} is still there")
        return out
    return go


def _means(name: str, data: bytes | None):
    try:
        return json.loads(data or b"") if name.endswith(".json") else (data or b"").decode().split()
    except ValueError:
        return data


def _as_links(w: World) -> None:
    """Dotfiles kept in a repository of their own, as many people do."""
    for n in CONFIGS:
        p = w.home / n
        real = w.home / "dotfiles" / p.name.lstrip(".")
        real.parent.mkdir(exist_ok=True)
        p.rename(real)
        p.symlink_to(real)


def _odd_configs(w: World) -> None:
    w.write(".claude.json", '{"oauthAccount": {"id": "x"}, "emoji": "é✓", "mcpServers": {}, "big": 1.0}')
    w.write(".gemini/settings.json", "{}")
    w.write(".codex/config.toml", 'model = "x"\r\n\r\n[profiles.a]\r\nmodel = "y"\r\n')


def _broken_configs(w: World) -> None:
    w.write(".claude.json", '{"oauthAccount": {"id": "x"}, // mine\n "mcpServers": {}}')
    w.write(".gemini/settings.json", "[]")
    w.write(".codex/config.toml", "model = \n[[[")


def _bare(w: World) -> None:
    for n in CONFIGS:
        (w.home / n).unlink()


def _interrupted(*argv: str, after: float) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root, claude="hang", codex="hang", antigravity="hang")
        w.history(PROMPTS)
        if argv[0] == "lens":
            w.run("ingest-recent")
        args = [*argv, *_verify_files(w, [CLAIM])] if argv[0] == "verify" else list(argv)
        run = w.run(*args, interrupt_after=after, deadline=15)
        return _broken(run) + ([f"[{_label(run)}] Ctrl-C ended it with exit code {run.code}"] if run.code in (0, 1) else [])
    return go


def _slow_lab(*argv: str) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root, env={"TRINITY_PROVIDER_TIMEOUT_SECONDS": "3"}, codex="hang")
        args = [*argv, *_verify_files(w, [CLAIM])] if argv[0] == "verify" else list(argv)
        return _broken(w.run(*args, question=Q, asked=LABS))
    return go


def _three_at_a_time(cases: list[Says]) -> Iterator[tuple[str, dict[str, Says]]]:
    """Every case on every lab it can come from, three labs to a run."""
    queues = {lab: [c for c in cases if c.only in (None, lab)] for lab in LABS}
    for i in range(max(map(len, queues.values()))):
        yield f"case {i}", {lab: q[i] for lab, q in queues.items() if i < len(q)}


def _members_say(cases: dict[str, Says]) -> Check:
    """What a member printed is its answer, word for word, or it is a member that failed; a limit is a limit."""
    def go(root: Path) -> list[str]:
        w = World(root).says(**cases)
        run = w.mcp("run_council", {"task": Q}, question=Q)
        told = run.told.get("outcome") or run.told
        record = {m["provider"]: m.get("output_text") or "" for m in (run.council or {}).get("member_results") or []}
        lost = {m["provider"]: m for m in told.get("failed_members") or []}
        said, out = json.dumps(run.result), [x for x in _broken(run) if "a_lab_that" not in x]
        for lab, case in cases.items():
            name = f"{lab} printed {case.name}"
            if case.truth in (FAILED, LIMIT):
                if lab in record:
                    out.append(f"{name}: taken as its answer: {record[lab][:80]!r}")
                parked = "quota" in json.dumps(lost.get(lab) or "") or "limit" in json.dumps(lost.get(lab) or "")
                if run.council and lab in lost and parked != (case.truth == LIMIT):
                    out.append(f"{name}: reported as {lost[lab]}")
            elif lab not in record:
                out.append(f"{name}: its answer was lost: {json.dumps(lost.get(lab) or said[:200])[:200]}")
            elif record[lab].strip() != str(case.truth).strip():
                out.append(f"{name}: on record as {record[lab][:120]!r}")
        return out
    return go


def _readers_say(cases: dict[str, Says]) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root).says(**cases)
        run = w.mcp("verify", {"criteria": [CLAIM], "diff": DIFF, "cwd": str(w.project)}, question=DIFF)
        votes = (run.told.get("panel") or {}).get("votes") or {}
        out = [x for x in _broken(run) if "a_lab_that" not in x]
        for lab, case in cases.items():
            got = {True: "PASS", False: "FAIL", None: None}[votes.get(lab)]
            if got not in case.truth:       # type: ignore[operator]
                out.append(f"{lab} printed {case.name}: read as {got}, right is {sorted(map(str, case.truth))}")    # type: ignore[call-overload]
        return out
    return go


def _chair_says(case: Says) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root).says(chair=True, claude=case)
        run = w.mcp("run_council", {"task": Q}, question=Q)
        told, out = run.told.get("outcome") or run.told, _broken(run)
        decision = told.get("decision") or None
        if decision not in case.truth and not str(decision).startswith("UNDETERMINED"):     # type: ignore[operator]
            out.append(f"the chairman printed {case.name}: the decision shown is {decision!r}")
        if told.get("winner") not in (None, "", *LABS):
            out.append(f"the chairman printed {case.name}: the winner is {told['winner']!r}")
        if run.council and not list((w.trinity / "review_pages").glob("*.html")):
            out.append(f"the chairman printed {case.name}: no page was written")
        if not run.council:
            out.append(f"the chairman printed {case.name}: three paid answers and nothing on record: {json.dumps(run.result)[:200]}")
        return out
    return go


def _switched_off(lab: str, how: str) -> Check:
    """A lab the user turned off gets nothing, from any command."""
    def go(root: Path) -> list[str]:
        w = World(root)
        w.run("install")
        off = w.run("config", "--set", f"providers.{lab}.enabled=false")
        asked = tuple(x for x in LABS if x != lab)
        w.history(PROMPTS)
        w.run("ingest-recent")
        run = {"plan": lambda: w.run("plan", Q, asked=asked), "mcp": lambda: w.mcp("run_council", {"task": Q}, asked=asked),
               "verify": lambda: w.run("verify", *_verify_files(w, [CLAIM]), asked=asked),
               "verify-mcp": lambda: w.mcp("verify", {"criteria": [CLAIM], "diff": DIFF, "cwd": str(w.project)}, asked=asked),
               "lens": lambda: w.run("lens", asked=asked)}[how]()
        out = _broken(off, run)
        if how in ("plan", "mcp"):
            out += _council_tells_the_truth(run, asked)
        if how.startswith("verify"):
            out += _verify_tells_the_truth(run, asked)
        return out
    return go


def _two_at_once(first: tuple[str, ...], second: tuple[str, ...]) -> Check:
    """Two agents on one machine: neither loses what the other wrote."""
    def go(root: Path) -> list[str]:
        w = World(root)
        args = [[*a, *_verify_files(w, [CLAIM])] if a[0] == "verify" else list(a) for a in (first, second)]
        procs = [subprocess.Popen([sys.executable, "-m", "trinity_local", *a], cwd=w.project, env=w.env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for a in args * 2]
        out = []
        for p, a in zip(procs, args * 2):
            _, err = p.communicate(timeout=60)
            if p.returncode or b"Traceback" in err:
                out.append(f"[{' '.join(a)[:60]}] beside another run: exit {p.returncode}, {err.decode()[-200:]}")
        want = 2 * sum(a[0] == "plan" for a in (first, second))
        got = len(list((w.trinity / "council_outcomes").glob("council_*.json")))
        if got != want:
            out.append(f"{want} councils ran at once and {got} are on record")
        return out + _broken(w.run("status"), w.run("trust", "orders"))
    return go


def _tests(script: str, want: str, **kw) -> Check:
    """The project's own test, run by verify: what it did decides, whatever it printed."""
    def go(root: Path) -> list[str]:
        w = World(root)
        for cmd in (["init", "-q"], ["config", "user.email", "a@b.c"], ["config", "user.name", "a"]):
            subprocess.run(["git", *cmd], cwd=w.project, env=w.env, check=True)
        (w.project / "m.py").write_text("def f(x):\n    return x\n")
        subprocess.run(["git", "add", "."], cwd=w.project, env=w.env, check=True)
        subprocess.run(["git", "commit", "-qm", "x"], cwd=w.project, env=w.env, check=True)
        (w.project / "m.py").write_text("def f(x):\n    return x + 1\n")
        (w.project / "check.sh").write_text(script)
        files = _verify_files(w, [{"id": "t", "kind": "test", "statement": "it works", "command": "sh check.sh",
                                   "blocking": True} | kw])
        run = w.run("verify", *files, "--no-panel", "--json")
        card = w.run("verify", *files, "--no-panel")
        out = _broken(run, card)
        got = run.told.get("triage")
        if got != want:
            out.append(f"[verify] a test that {script.splitlines()[-1]!r} gives {got}, expected {want}: {run.told.get('reason')}")
        if not card.out.startswith(want):
            out.append(f"[verify] the card says {card.out[:80]!r}, the JSON says {got}")
        return out
    return go


# ---------------------------------------------------------------- what a real shell and a real machine have

def _settings() -> dict[str, str]:
    """Every TRINITY_* variable the program reads, from its source: a new one is covered when it is written."""
    found = {m: str(p) for p in sorted((installed() / "trinity_local").rglob("*.py"))
             for m in re.findall(r"""["'](TRINITY_[A-Z_]+)["']""", p.read_text(encoding="utf-8"))}
    return {k: v for k, v in found.items() if k not in ("TRINITY_HOME", "TRINITY_BIN_DIR")}


SHELLS: dict[str, Callable[[World], dict[str, str]]] = {
    "an ASCII shell": lambda w: {"LANG": "C", "LC_ALL": "C", "PYTHONIOENCODING": "ascii"},
    "a narrow dumb terminal": lambda w: {"TERM": "dumb", "COLUMNS": "20", "NO_COLOR": "1"},
    "its own folder for Codex": lambda w: {"CODEX_HOME": str(w.home / "codex files")},
    "its own folder for Trinity": lambda w: {"TRINITY_HOME": str(w.home / "trinity files")},
    "a folder for Trinity with ~": lambda w: {"TRINITY_HOME": "~/trinity files"},
    "XDG folders": lambda w: {f"XDG_{n}_HOME": str(w.home / "xdg" / n.lower()) for n in ("CONFIG", "DATA", "CACHE", "BIN", "STATE")},
    "git's own variables": lambda w: {"GIT_DIR": str(w.project / ".git"), "GIT_WORK_TREE": str(w.project),
                                      "GIT_INDEX_FILE": str(w.project / ".git" / "index")},
    "no temporary folder": lambda w: {"TMPDIR": str(w.home / "gone")},
    "a proxy and colours": lambda w: {"HTTPS_PROXY": "http://127.0.0.1:9", "FORCE_COLOR": "1", "PAGER": "less", "DEBUG": "1"},
}


def _repo(w: World) -> None:
    """The project as a git repository with one commit, a staged file and a change that is not staged."""
    env = {k: v for k, v in w.env.items() if not k.startswith("GIT_") or k == "GIT_CONFIG_GLOBAL"}
    (w.project / "m.py").write_text("def f(x):\n    return x\n")
    for cmd in (["init", "-q"], ["config", "user.email", "a@b.c"], ["config", "user.name", "a"], ["add", "."], ["commit", "-qm", "x"]):
        subprocess.run(["git", *cmd], cwd=w.project, env=env, check=True)
    (w.project / "notes.txt").write_text("staged and not committed\n")
    subprocess.run(["git", "add", "notes.txt"], cwd=w.project, env=env, check=True)
    (w.project / "m.py").write_text("def f(x):\n    return x + 1\n")


def _state(w: World) -> str:
    env = {k: v for k, v in w.env.items() if not k.startswith("GIT_") or k == "GIT_CONFIG_GLOBAL"}
    return subprocess.run("git status --porcelain; git diff --cached; git stash list; git worktree list; git branch -a",
                          shell=True, cwd=w.project, env=env, capture_output=True, text=True).stdout


def _a_day(shell: Callable[[World], dict[str, str]]) -> Check:
    """Install, ask, check a change with a test, look, take out: under one kind of shell."""
    def go(root: Path) -> list[str]:
        w = World(root)
        extra = shell(w)
        w.env |= extra
        if "CODEX_HOME" in extra:
            (w.home / ".codex").rename(w.home / "codex files")
        if home := extra.get("TRINITY_HOME"):
            w.trinity = Path(home.replace("~", str(w.home)))
        _repo(w)
        files = _verify_files(w, [CLAIM, {"id": "t", "kind": "test", "statement": "it adds", "blocking": True,
                                          "command": "python3 -c 'import m; assert m.f(1) == 2'"}])
        before, question = _state(w), "Is « é » fine in a file name? \u2713"
        runs = [w.run("install"), w.run("plan", question, question=question), w.run("verify", *files), w.run("install-mcp"), w.run("install-reflex")]
        told = {name: "trinity" in p.read_text().lower() for name in ("config.toml", "AGENTS.md")
                if (p := Path(w.env.get("CODEX_HOME", w.home / ".codex")) / name).exists()}
        runs += [w.run("status"), w.run("trust", "é"), w.run("install", "--check"), w.run("uninstall", "--yes")]
        named = {k: v for k, v in extra.items() if k in ("CODEX_HOME", "TRINITY_HOME")}
        out = [x for x in _broken(*runs) if not (named and ("it_changes_only_its_own" in x or "is_private" in x))]
        if told != {"config.toml": True, "AGENTS.md": True}:
            out.append(f"Codex is told of Trinity in {told}")
        if _state(w) != before:
            out.append(f"the repository is not as it was: {_state(w)!r} was {before!r}")
        for name in named:
            old = ".codex" if name == "CODEX_HOME" else ".trinity"
            if (w.home / old).exists():
                out.append(f"{name} is set and ~/{old} was made")
            for r in runs:
                if f"~/{old}" in r.said or f"{w.home / old}/" in r.said:
                    out.append(f"[{_label(r)}] {name} is set and it speaks of ~/{old}")
        for r in runs[:6]:
            if r.code not in (0,):
                out.append(f"[{_label(r)}] exit {r.code}: {r.said.strip()[-200:]}")
        return out
    return go


def _odd_setting(name: str) -> Check:
    """A setting holding something nobody meant: it is ignored or refused in words, never half-believed."""
    def go(root: Path) -> list[str]:
        out = []
        for i, value in enumerate(("", "abc", "-1", "nan", "0", "1e999", "false")):
            w = World(root / str(i), env={name: value})
            run = (w.run("status", "--json") if i % 3 == 0 else w.run("plan", Q) if i % 3 == 1
                   else w.run("verify", *_verify_files(w, [CLAIM])))
            out += [f"{name}={value!r}: {x}" for x in _broken(run)]
            if run.code != 0:
                out.append(f"{name}={value!r}: exit {run.code}, {run.said.strip()[-160:]}")
        return out
    return go


# ---------------------------------------------------------------- two at once, stopped, and left alone

def _nothing_lost(argvs: list[list[str]], holds: Callable[[World], list[str]], before: Callable[[World], object]) -> Check:
    """The same second, two processes: what each reported as done is there afterwards."""
    def go(root: Path) -> list[str]:
        w = World(root)
        before(w)
        procs = [subprocess.Popen([sys.executable, "-m", "trinity_local", *a], cwd=w.project, env=w.env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for a in argvs]
        ends = [(p, *p.communicate(timeout=60)) for p in procs]
        out = [f"{' '.join(a)[:70]} beside its twin: exit {p.returncode}, {err.strip()[-200:]}"
               for a, (p, _, err) in zip(argvs, ends) if p.returncode or "Traceback" in err]
        return out + (holds(w) if not out else []) + _broken(w.run("status"))
    return go


def _long_config(w: World) -> None:
    """So long that reading it and writing it back take a while: what falls between the two is then seen every time."""
    w.run("config", "--init")
    path = w.trinity / "config.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"notes": ["mine"] * 2_000_000}))


def _both_settings(w: World) -> list[str]:
    held = json.loads((w.trinity / "config.json").read_text())["providers"]
    return [f"two settings were changed at once and {lab} is {held[lab].get('model')!r}" for lab in LABS if held[lab].get("model") != f"new-{lab}"]


def _both_exports(w: World) -> list[str]:
    zips = list(w.project.glob("*.zip"))
    out = [f"two exports were made and {len(zips)} are there"] if len(zips) != 2 else []
    for z in zips:
        out += [f"{z.name} is not a whole archive"] if subprocess.run(["unzip", "-tq", str(z)], capture_output=True).returncode else []
        out += [f"{z.name} can be read by others: mode {z.stat().st_mode & 0o777:o}"] if z.stat().st_mode & 0o077 else []
    return out


def _agent_stops_waiting(tool: str) -> Check:
    """The host cancels a call whose lab hangs, asks something else meanwhile, and then goes away."""
    def go(root: Path) -> list[str]:
        w = World(root, claude="hang", codex="hang", antigravity="hang")
        args = {"task": Q} if tool == "run_council" else {"criteria": [CLAIM], "diff": DIFF, "cwd": str(w.project)}
        out, before = [], w.files()
        with w.server() as s:
            s.send(id=5, method="tools/call", params={"name": tool, "arguments": args})
            end = time.monotonic() + 20
            while not (w.fakes / "calls.jsonl").exists() and time.monotonic() < end:
                time.sleep(0.1)
            t0 = time.monotonic()
            s.send(id=6, method="tools/call", params={"name": "get_council_status", "arguments": {"council_run_id": "council_0000000000000000"}})
            if not s.reply(6, 10):
                out.append(f"while {tool} waits for a lab, another call gets no answer in 10 s")
            s.send(id=8, method="tools/call", params={"name": "trust", "arguments": {}})
            if not s.reply(8, 10):
                out.append(f"while {tool} waits for a lab, `trust` gets no answer in 10 s")
            took = time.monotonic() - t0
            s.send(method="notifications/cancelled", params={"requestId": 5, "reason": "the user stopped it"})
            time.sleep(3.5)
            if left := w.running("sleep 300", "labs"):
                out.append(f"3 s after the host cancelled {tool} there still run {left[:3]}")
            s.send(id=7, method="tools/list", params={})
            if not s.reply(7, 5):
                out.append(f"after a cancelled {tool} the server answers no more")
        run = w._done(["--mcp", tool], s.code, s.out, s.err, time.monotonic() - took, before, None, Q)
        states = [json.loads(p.read_text()).get("status") for p in (w.trinity / "portal_pages" / "status").glob("*.json")]
        out += [f"a cancelled council is on record as {x}" for x in states if x == "running"]
        return out + [x for x in _broken(run) if "a_lab_that" not in x]
    return go


def _others_files_stay(root: Path) -> list[str]:
    """TRINITY_HOME is a folder that holds more than Trinity's files; taking Trinity out leaves the rest."""
    w = World(root, env={"TRINITY_HOME": str(root.resolve() / "Ana's Mac" / "home" / "shared")})
    w.write("shared/thesis.docx", "years of work")
    w.write("shared/photos/a.jpg", "x")
    w.run("install")
    w.run("plan", Q)
    run = w.run("uninstall", "--yes", "--include-data")
    out = [f"uninstall --include-data deleted shared/{n}" for n in ("thesis.docx", "photos/a.jpg") if not (w.home / "shared" / n).exists()]
    return out + [x for x in _broken(run) if "it_changes_only_its_own" not in x]


def _stopped_by(name: str, argv: tuple[str, ...]) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root, claude="hang", codex="hang", antigravity="hang")
        args = [*argv, *_verify_files(w, [CLAIM])] if argv[0] == "verify" else list(argv)
        run = w.run(*args, interrupt_after=1.5, deadline=15, stop_with=name)
        out = [x for x in _broken(run) if "a_lab_that" not in x]
        want = {128 + getattr(signal, name), -getattr(signal, name)}
        if run.code not in want:
            out.append(f"{name} ended it with exit code {run.code}, a caller expects {max(want)}")
        return out
    return go


def _huge(argv: Callable[[World], list[str]]) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root)
        run = w.run(*argv(w))
        out = _broken(run)
        gone = {lab for lab in ("claude", "codex") if lab not in {c["lab"] for c in run.calls}}
        return out + [f"[{run.verb}] with a very long text {lab} was never reached" for lab in sorted(gone)]
    return go


def _long_verify(w: World) -> list[str]:
    big = DIFF + "".join(f"--- a/x{i}.py\n+++ b/x{i}.py\n@@ -1 +1 @@\n-a = {i}\n+a = {i + 1}\n" for i in range(40000))
    (w.project / "context.txt").write_text("why this was needed. " * 90000)
    return ["verify", *_verify_files(w, [CLAIM], big), "--context", "context.txt"]


def _long_plan(w: World) -> list[str]:
    (w.project / "context.txt").write_text("a long story about orders. " * 90000)
    return ["plan", Q, "--context-file", "context.txt"]


def scenarios() -> Iterator[tuple[str, Check]]:
    everyone = dict.fromkeys(LABS, "good")
    yield "plan: everyone answers", _plan(everyone, "cli")
    yield "run_council: everyone answers", _plan(everyone, "mcp")
    for name, how in (("verify", "text"), ("verify --json", "json"), ("verify tool", "mcp")):
        yield f"{name}: everyone answers", _verify(everyone, how)
    for how in (*(f for f in FAILURES if f != "hang"), "notice", "bytes", "echo", "other-model"):
        for lab in LABS if how != "other-model" else ("codex",):
            yield f"plan: {lab} {how}", _plan({lab: how}, "cli")
            yield f"run_council: {lab} {how}", _plan({lab: how}, "mcp")
            yield f"verify: {lab} {how}", _verify({lab: how}, "text")
            yield f"verify tool: {lab} {how}", _verify({lab: how}, "mcp")
        if how in FAILURES:
            yield f"plan: everyone {how}", _plan(dict.fromkeys(LABS, how), "cli")
            yield f"run_council: everyone {how}", _plan(dict.fromkeys(LABS, how), "mcp")
            if how != "limit-reply":        # a whole verdict after such a notice is taken for one that speaks of limits
                yield f"plan: every chair {how}", _no_chair(how, "cli")
                yield f"run_council: every chair {how}", _no_chair(how, "mcp")
            yield f"verify: everyone {how}", _verify(dict.fromkeys(LABS, how), "text")
            yield f"lens: everyone {how}", _lens(dict.fromkeys(LABS, how))
            yield f"lens: claude {how}", _lens({"claude": how})
            yield f"plan: only one lab left, {how}", _plan({"claude": how, "codex": "crash"}, "cli")
    for lab in LABS:
        yield f"verify: {lab} objects", _verify({lab: "object"}, "text")
        yield f"verify --json: {lab} objects", _verify({lab: "object"}, "json")
        yield f"verify: without {lab}", _verify({}, "text", exclude=lab)
        yield f"verify tool: without {lab}", _verify({}, "mcp", exclude=lab)
        yield f"run_council: {lab} wins and failed", _plan({**{x: f"good winner={lab}" for x in LABS if x != lab}, lab: "crash"}, "mcp")
        for how in ("plan", "mcp", "verify", "verify-mcp", "lens"):
            yield f"{how}: {lab} is switched off", _switched_off(lab, how)
    yield "lens: everyone answers", _lens(everyone)
    for argv in LOOKS:
        yield f"{' '.join(argv)}: a new home", _looks(lambda w: None, *argv)
        yield f"{' '.join(argv)}: a used home", _looks(_used, *argv)
    for kind in DAMAGE:
        for part in range(4):
            yield f"a file is {kind} ({part + 1} of 4)", _damaged(kind, part, 4)
    for name, before in {"as they are": lambda w: None, "as links": _as_links, "written oddly": _odd_configs,
                         "not there": _bare, "not valid": _broken_configs}.items():
        yield f"install and uninstall: configs {name}", _round_trip(before)
    for argv in (("plan", Q), ("verify",), ("lens",)):
        yield f"{argv[0]}: Ctrl-C", _interrupted(*argv, after=1.5)
        if argv[0] != "lens":
            yield f"{argv[0]}: a lab hangs", _slow_lab(*argv)
    for name, cases in _three_at_a_time(members()):
        yield f"members print odd things: {name}", _members_say(cases)
    for name, cases in _three_at_a_time(readers()):
        yield f"readers print odd things: {name}", _readers_say(cases)
    for case in chairs():
        yield f"the chairman prints {case.name}", _chair_says(case)
    for name, shell in SHELLS.items():
        yield f"a day in {name}", _a_day(shell)
    for name in _settings():
        yield f"{name} holds nonsense", _odd_setting(name)
    yield "two settings changed at once", _nothing_lost(
        [["config", "--set", f"providers.{lab}.model=new-{lab}"] for lab in LABS], _both_settings, _long_config)
    yield "two exports at once", _nothing_lost([["export"], ["export"]], _both_exports, _used)
    yield "two installs at once", _nothing_lost([["install"], ["install"]], lambda w: [
        f"two installs at once and {n} is not registered" for n in CONFIGS if "trinity" not in (w.home / n).read_text()], lambda w: None)
    for tool in ("run_council", "verify"):
        yield f"{tool}: the agent stops waiting", _agent_stops_waiting(tool)
    yield "a shared folder for Trinity", _others_files_stay
    for name in ("SIGTERM", "SIGHUP"):
        for argv in (("plan", Q), ("verify",)):
            yield f"{argv[0]}: {name}", _stopped_by(name, argv)
    yield "verify: a very long change", _huge(_long_verify)
    yield "plan: a very long context", _huge(_long_plan)
    yield "two plans at once", _two_at_once(("plan", Q), ("plan", "And the backups?"))
    yield "two plans of one question at once", _two_at_once(("plan", Q), ("plan", Q))
    yield "plan and verify at once", _two_at_once(("plan", Q), ("verify",))
    yield "test passes", _tests("exit 0", "READ")
    yield "test fails", _tests("grep -q 'x + 2' m.py", "STOP")
    yield "test says it passed and fails", _tests("echo '12 passed'; grep -q 'x + 2' m.py", "STOP")
    yield "test says it failed and passes", _tests("echo '1 failed'; exit 0", "READ")


def play(situations: dict[str, Check], workers: int = 0) -> dict[str, list[str]]:
    """Each situation in a throwaway computer of its own, side by side. One that could not be played says so: never a pass."""
    def one(item: tuple[str, Check]) -> tuple[str, list[str]]:
        with tempfile.TemporaryDirectory(prefix="w", ignore_cleanup_errors=True) as d:
            try:
                return item[0], list(dict.fromkeys(item[1](Path(d).resolve())))
            except Exception as e:
                return item[0], [f"COULD NOT RUN: {type(e).__name__}: {e}"]
    with ThreadPoolExecutor(workers or max(4, (os.cpu_count() or 4) - 4)) as ex:
        return dict(ex.map(one, situations.items()))


def run_all(only: str = "", workers: int = 0) -> dict[str, list[str]]:
    return play({n: f for n, f in scenarios() if only in n}, workers)


if __name__ == "__main__":
    print(json.dumps(run_all(*sys.argv[1:2]), indent=1, ensure_ascii=False))
