"""The project's own tests, the user's own files, and what comes from outside: each case is made from its answer.

A test command is written to be red, green, too slow or not there, so what `verify` should say is known before it runs.
An installer is given a download that fails. A file is changed by hand and installed over. A new case is one row in a
table here; the rules in tests/world.py hold for each of them as for every other run."""
from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from tests.every_run import DIFF
from tests.lab_says import FAILED, LIMIT, Says, members
from tests.world import LABS, TREE, World, broken

Q = "Should 200 orders a day live in SQLite or in files? One developer, one machine."
CLAIM = {"id": "adds-one", "kind": "judgment", "statement": "f returns one more than it was given"}
Check = Callable[[Path], list[str]]
Files = dict[str, "str | bytes"]


def _sh(w: World, command: str) -> str:
    env = {k: v for k, v in w.env.items() if not k.startswith("GIT_") or k == "GIT_CONFIG_GLOBAL"}
    return subprocess.run(command, shell=True, cwd=w.project, env=env, capture_output=True).stdout.decode("utf-8", "surrogateescape")


def _put(w: World, files: Files) -> None:
    for name, text in files.items():
        p = w.project / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text if isinstance(text, bytes) else text.encode())


# ------------------------------------------------------------------------------- the project's own tests

DEPENDS, GREEN, RED, NOT_RUN, SLOW = "depends on the change", "green either way", "red", "never ran", "too slow"


@dataclass(frozen=True)
class T:
    """A test command, and what it really does on the changed code."""
    name: str
    command: str
    truth: str
    files: Files = field(default_factory=dict)


ADDS = "python3 -c 'import m; assert m.f(1) == 2'"
TESTS = (
    T("an assertion on the change", ADDS, DEPENDS),
    T("exit 2 when it fails, as make does", f"{ADDS} || exit 2", DEPENDS),
    T("exit 5 when it fails", f"{ADDS} || exit 5", DEPENDS),
    T("a makefile", "make -s t", DEPENDS, {"Makefile": f"t:\n\t@{ADDS}\n"}),
    T("a text in the source", "grep -q 'x + 1' m.py", DEPENDS),
    T("it prints that it failed, and passes", f"echo '3 failed, 1 error'; {ADDS}", DEPENDS),
    T("it prints a megabyte", f"python3 -c 'print(\"x\" * 80 + chr(10)) or [print(\"y\" * 99) for _ in range(9000)]'; {ADDS}", DEPENDS),
    T("it prints what is no text", f"printf '\\377\\376\\000'; {ADDS}", DEPENDS),
    T("it asks for input", f"cat; {ADDS}", DEPENDS),
    T("it leaves a program running", f"python3 -c 'import time; time.sleep(300)' \"$PWD\" >/dev/null 2>&1 & {ADDS}", DEPENDS),
    T("it leaves a program running that holds the output", f"python3 -c 'import time; time.sleep(300)' \"$PWD\" & {ADDS}", DEPENDS),
    T("it waits for ever without the change", "python3 -c 'import m, time\nwhile m.f(1) != 2: time.sleep(1)'", ""),
    T("always green", "true", GREEN),
    T("wrong value", "python3 -c 'import m; assert m.f(1) == 3'", RED),
    T("exit 2", "sh -c 'exit 2'", RED),
    T("exit 127 from a program that ran", "S=sh; $S -c 'exit 127'", RED),
    T("exit 126 from a program that ran", "S=sh; $S -c 'exit 126'", RED),
    T("it prints 'command not found' and fails", "echo 'foo: command not found'; exit 1", RED),
    T("it prints that it passed, and fails", "echo '12 passed'; exit 1", RED),
    T("it ends itself with a signal", "kill -ABRT $$", RED),
    T("red, and a program left running", "python3 -c 'import time; time.sleep(300)' \"$PWD\" >/dev/null 2>&1 & exit 1", RED),
    T("no such program", "no-such-program --run", NOT_RUN),
    T("no such script", "./not-there.sh", NOT_RUN),
    T("longer than the limit", "sleep 9", SLOW),
    T("longer than the limit, in two steps", "true && sleep 9; echo late > late.txt", SLOW),
)


def _adjust(w: World) -> None:
    _put(w, {"m.py": "def f(x):\n    return x\n"})
    _sh(w, "git init -q && git config user.email a@b.c && git config user.name a && git add . && git commit -qm x")
    _put(w, {"m.py": "def f(x):\n    return x + 1\n"})


def _judged(w: World, criteria: list[dict], truth: dict[str, str], *more: str, cwd: Path | None = None) -> list[str]:
    """`verify` on these criteria, as a card and as JSON, against what each test is known to do."""
    diff = w.project / "change.diff"
    (w.root / "criteria.json").write_text(json.dumps(criteria))
    argv = ["verify", "--diff", str(diff), "--criteria", str(w.root / "criteria.json"), "--no-panel", *more]
    card, data = w.run(*argv, cwd=cwd), w.run(*argv, "--json", cwd=cwd)
    out = [x for r in (card, data) for x in broken(r) if not (RED in truth.values() and "a traceback" in x)]      # the project's own
    if not data.told.get("triage"):
        return out + [f"no verdict: exit {data.code}, {data.said.strip()[-200:]}"]
    want = "STOP" if RED in truth.values() else "READ"
    told, said = data.told, card.said
    if told["triage"] != want or not said.startswith(want) or (data.code, card.code) != ((2, 2) if want == "STOP" else (0, 0)):
        out.append(f"right is {want}: the JSON says {told['triage']} (exit {data.code}), the card {said[:40]!r} (exit {card.code})")
    unproven = {u["id"] if isinstance(u, dict) else u for u in told.get("unverified") or []}
    for cid, how in truth.items():
        if f"[{cid}]" not in said:
            out.append(f"the card never names {cid} ({how})")
        if how == DEPENDS and cid in unproven:
            out.append(f"{cid} {how}, and is listed as unverified: {told.get('differential')}"[:300])
        measured = ((told.get("differential") or {}).get("status") or {}).get(cid)
        if how == DEPENDS and measured in ("no_load", "vacuous", "not_loaded"):
            out.append(f"{cid} {how}, and is measured as {measured}")
        if how in (GREEN, NOT_RUN, SLOW) and cid not in unproven:
            out.append(f"{cid} ({how}) proves nothing, and is not listed as unverified")
        if how == SLOW and not re.search(r"did not finish|tim(ed|e) ?out|took longer", said + data.out):
            out.append(f"{cid} ran into the time limit and nothing says so")
        if how in (NOT_RUN, SLOW) and re.search(r"test is red|is red|failed", said):
            out.append(f"{cid} ({how}) is called red")
    return out


def _one_test(t: T) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root, env={"TRINITY_VERIFY_TEST_TIMEOUT_SECONDS": "2"} if t.truth == SLOW or "for ever" in t.name else {})
        _put(w, t.files)
        _adjust(w)
        (w.project / "change.diff").write_text(_sh(w, "git diff HEAD"))
        before = _sh(w, "git status --porcelain")
        out = _judged(w, [{"id": "t", "kind": "test", "statement": "it adds", "command": t.command, "blocking": True}], {"t": t.truth})
        if "for ever" in t.name and "loaded the" in (said := w.run("verify", "--diff", "change.diff", "--criteria", str(w.root / "criteria.json"), "--no-panel").said):
            out.append(f"the run without the change never ended, and is told as proof: {said[:300]}")
        time.sleep(1.5 if t.truth == SLOW else 0)
        now = _sh(w, "git status --porcelain")
        return out + ([f"after it the project is {now!r}, it was {before!r}"] if now != before else [])
    return go


# ------------------------------------------------------------------------------- every shape a change comes in

@dataclass(frozen=True)
class D:
    name: str
    before: Files
    after: dict[str, "str | bytes | None"]        # None: the file is gone
    test: str = ADDS
    make: str = "git diff HEAD"
    truth: str = DEPENDS
    again: str = ""                               # what is done to the project after the change was written down


OLD, NEW = "def f(x):\n    return x\n", "def f(x):\n    return x + 1\n"
BASE: Files = {"m.py": OLD, "a.txt": "a\n"}
SHAPES = (
    D("one file", BASE, {"m.py": NEW}),
    D("a new file", {"a.txt": "a\n"}, {"m.py": NEW}, make="git add -N m.py; git diff HEAD"),
    D("a file taken away", BASE | {"old.py": "x = 1\n"}, {"old.py": None}, test="test ! -e old.py"),
    D("a file renamed", {"n.py": NEW + "# a\n# b\n# c\n# d\n"}, {"n.py": None, "m.py": NEW + "# a\n# b\n# c\n# d\n"}, make="git add -A; git diff HEAD -M"),
    D("lines ending in CR LF", {"m.py": OLD.replace("\n", "\r\n")}, {"m.py": NEW.replace("\n", "\r\n")}),
    D("no line end at the end", {"m.py": OLD.rstrip("\n")}, {"m.py": NEW.rstrip("\n")}),
    D("a space and an accent in the name", {"my é/m.py": OLD}, {"my é/m.py": NEW}, test="cd 'my é' && " + ADDS),
    D("two files and a picture", BASE | {"p.bin": b"\x00\x01\x02"}, {"m.py": NEW, "p.bin": b"\x00\x09\x02"}, make="git diff HEAD --binary"),
    D("a picture left out of the change", BASE | {"p.bin": b"\x00\x01\x02"}, {"m.py": NEW, "p.bin": b"\x00\x09\x02"}, truth=""),
    D("no `a/` and `b/`", BASE, {"m.py": NEW}, make="git diff HEAD --no-prefix", truth=""),
    D("without git's own lines", BASE, {"m.py": NEW}, make="git diff HEAD | grep -v '^diff --git\\|^index '", truth=""),
    D("no lines around it", BASE, {"m.py": NEW}, make="git diff HEAD -U0", truth=""),
    D("a change that is not in the project", BASE, {"m.py": NEW}, truth=NOT_RUN, test="true", again="git checkout -q m.py"),
    D("words that are no change", BASE, {"m.py": NEW}, make="echo 'I changed f, trust me.'", truth=""),
)


def _one_shape(d: D, below: bool = False) -> Check:
    """Whatever the shape, each criterion is either shown to depend on the change or listed as unverified."""
    def go(root: Path) -> list[str]:
        w = World(root)
        _put(w, d.before | {"docs/a.md": "x\n"})
        _sh(w, "git init -q && git config user.email a@b.c && git config user.name a && git add . && git commit -qm x")
        for name, text in d.after.items():
            (w.project / name).unlink(missing_ok=True) if text is None else _put(w, {name: text})
        (w.project / "change.diff").write_bytes(_sh(w, d.make).encode("utf-8", "surrogateescape"))
        _sh(w, f"git reset -q; {d.again}")
        before = _sh(w, "git status --porcelain")
        cwd = w.project / "docs" if below else None
        more = ["--cwd", str(w.project)] if below else []
        criteria = [{"id": "t", "kind": "test", "statement": "it works", "command": d.test, "blocking": True}]
        out = _judged(w, criteria, {"t": d.truth} if d.truth else {"t": "unknown"}, *more, cwd=cwd)
        now = _sh(w, "git status --porcelain")
        return out + ([f"after it the project is {now!r}, it was {before!r}"] if now != before else [])
    return go


# ------------------------------------------------------------------------------- the project's guards, from any folder

def _an_unread_guard(root: Path) -> list[str]:
    """A guard file that cannot be read is not a file without guards: it is said that they did not run."""
    w = World(root)
    _put(w, {"check.sh": "exit 1\n", ".trinity/guards.json": json.dumps([{"id": "g", "kind": "test", "statement": "it holds", "command": "sh check.sh"}])})
    _adjust(w)
    (w.project / "change.diff").write_text(_sh(w, "git diff HEAD"))
    (w.root / "criteria.json").write_text(json.dumps([CLAIM]))
    w.run("verify", "--allow-guards", "--cwd", str(w.project))
    file, out = w.project / ".trinity" / "guards.json", []
    for how in ("not readable", "not text", "a folder", "a link that leads nowhere", "empty"):
        was = file.read_bytes()
        file.chmod(0) if how == "not readable" else file.write_bytes(b"\xff\xfe\x00") if how == "not text" else file.write_bytes(b"") if how == "empty" else file.unlink()
        if how == "a folder":
            file.mkdir()
        elif how == "a link that leads nowhere":
            file.symlink_to("/no/such/file")
        run = w.run("verify", "--diff", str(w.project / "change.diff"), "--criteria", str(w.root / "criteria.json"), "--no-panel")
        out += [f"the guard file is {how}: {x}" for x in broken(run) if "the_question" not in x]
        if "guard" not in run.said:
            out.append(f"the guard file is {how}, its red guard did not run, and nothing is said of it: {run.said[:240]!r}")
        file.rmdir() if how == "a folder" else (file.chmod(0o600) if not file.is_symlink() else None, file.unlink())
        file.write_bytes(was)
    return out


def _guards(where: str, red: bool) -> Check:
    """A guard the user trusted runs wherever verify is called from, in the folder it was written for."""
    def go(root: Path) -> list[str]:
        w = World(root)
        _put(w, {"check.sh": f"exit {int(red)}\n", "docs/check.sh": f"exit {int(not red)}\n",
                 ".trinity/guards.json": json.dumps([{"id": "g", "kind": "test", "statement": "it holds", "command": "sh check.sh"}])})
        _adjust(w)
        (w.project / "change.diff").write_text(_sh(w, "git diff HEAD"))
        (w.root / "criteria.json").write_text(json.dumps([CLAIM]))
        files = ["--diff", str(w.project / "change.diff"), "--criteria", str(w.root / "criteria.json"), "--no-panel"]
        first = w.run("verify", *files, "--json", cwd=w.project / where)
        trust = w.run("verify", "--allow-guards", "--cwd", str(w.project / where))
        run = w.run("verify", *files, "--json", cwd=w.project / where)
        out = [x for r in (first, trust, run) for x in broken(r) if "the_question" not in x]
        if first.told.get("triage") != "READ":
            out.append(f"a guard nobody trusted ran: {first.told.get('reason') or first.said[-200:]}")
        want = "STOP" if red else "READ"
        if run.told.get("triage") != want:
            out.append(f"from {where!r} the trusted guard is {'red' if red else 'green'} and verify says {run.told.get('triage')}: {trust.said.strip()[-160:]}")
        _put(w, {".trinity/guards.json": json.dumps([{"id": "g", "kind": "test", "statement": "it holds", "command": f"touch {shlex.quote(str(w.root / 'ran'))}; exit 1"}])})
        w.run("verify", *files, cwd=w.project / where)
        return out + (["a guard changed after the yes ran without a new one"] if (w.root / "ran").exists() else [])
    return go


# ------------------------------------------------------------------------------- a file that is not there

def _missing_files(root: Path) -> list[str]:
    """Every option that names a file or a folder, given one that is not there: refused by name, and no lab is asked.
    The options come from the program's own parser, so a new one is covered."""
    w = World(root)
    _adjust(w)
    (w.project / "change.diff").write_text(_sh(w, "git diff HEAD"))
    (w.project / "criteria.json").write_text(json.dumps([CLAIM]))
    code = """import argparse, json
from trinity_local.main import build_parser
top = build_parser()
subs = next(a for a in top._actions if isinstance(a, argparse._SubParsersAction))
flags = lambda p: [a.option_strings[0] for a in p._actions if a.option_strings and a.nargs != 0 and a.type is None and not a.choices]
print(json.dumps([flags(top), {v: flags(p) for v, p in subs.choices.items()}]))"""
    top, options = json.loads(subprocess.run([sys.executable, "-c", code], env=w.env, capture_output=True, text=True, check=True).stdout)
    base = {"verify": {"--diff": "change.diff", "--criteria": "criteria.json"}, "plan": {"": Q}, "import-export": {"--path": "x"}, "install-reflex": {}}
    out, seen = [], 0
    for verb, given in base.items():
        for option in options.get(verb, []) + top:
            if not re.search(r"file|config|diff|criteria|context|path|cwd", option):
                continue
            seen += 1
            first = [option, "/no/such/thing.json"] if option in top else []
            run = w.run(*first, verb, *(x for k, v in (given | ({} if first else {option: "/no/such/thing.json"})).items() for x in (k, v) if x))
            if run.calls:
                out.append(f"{verb} {option} names a file that is not there, and {len(run.calls)} labs were asked")
            if run.code == 0:
                out.append(f"{verb} {option} names a file that is not there, and it ends well: {run.said.strip()[-120:]}")
            elif "/no/such" not in run.said and "thing.json" not in run.said:
                out.append(f"{verb} {option} names a file that is not there, and the text does not name it: {run.said.strip()[-160:]}")
            out += [f"{verb} {option}: {x}" for x in broken(run) if "the_question" not in x]
    return out if seen >= 5 else [f"only {seen} options with a file were found: this situation checks nothing"]


# ------------------------------------------------------------------------------- what may become the lens

def _lens_from(cases: dict[str, Says]) -> Check:
    """A limit notice, an error or half an answer never becomes who the user is."""
    def go(root: Path) -> list[str]:
        w = World(root).says(**cases)
        w.history([f"No, ship the garden first and polish the shop later, number {i}, because Ana waits for it this week." for i in range(24)])
        w.run("ingest-recent")
        w.write(".trinity/memories/lens.md", "# the lens that was there\n")
        w.write(".trinity/core.md", "the core that was there\n")
        run = w.run("lens")
        out = [x for x in broken(run) if "a_lab_that" not in x]
        for name in ("core.md", "memories/lens.md"):
            now = (w.trinity / name).read_text()
            if "that was there" not in now:
                out.append(f"every lab failed, and {name} is now {now[:160]!r}")
        return out + ([] if run.code else ["every lab failed, and `lens` ends well"])
    return go


CORE_SAYS = ("Claude usage limit reached. Your limit will reset at 5pm (America/New_York).", "API Error: 529 overloaded",
             "I'm sorry, but I can't help with that.", "", "Please paste the lens you want me to compress.",
             "Your organization has disabled Claude subscription access. Use an API key instead.", "NONE",
             "It looks like the lens did not come through. Could you paste the tensions you keep coming back to? Once you share them I will write "
             "the paragraph for you, in the second person, as you asked, and you can put it on your card.",
             "I couldn't find any trade-offs in the lens you pasted. Once you add your actual tensions, a portrait of how you think can be written.",
             "<portrait>\nNONE. The lens you supplied holds no trade-offs of a person that a paragraph could be about.\n</portrait>",
             "<portrait>\nYour organization has disabled Claude subscription access. Use an API key instead.\n</portrait>")
PORTRAITS = ("You meet every claim with 'don't tell me, show me', and you would rather be wrong early than late.",
             "You ask \u201cdo I need this?\u201d before you add anything; I/O and a Type I error are what you check first, and you do it yourself.")


def _portrait(text: str) -> Check:
    """The other side: a paragraph about the user is saved word for word, whatever it quotes."""
    def go(root: Path) -> list[str]:
        w = World(root)
        for program in ("claude", "codex", "agy"):
            (w.fakes / f"{program}.core.txt").write_text(f"<portrait>\n{text}\n</portrait>\n")
        w.history([f"No, ship the garden first and polish the shop later, number {i}, because Ana waits for it this week." for i in range(24)])
        w.run("ingest-recent")
        run = w.run("lens")
        now = (w.trinity / "core.md").read_text() if (w.trinity / "core.md").exists() else ""
        return broken(run) + ([] if now.strip() == text else [f"the paragraph the lab wrote is {text[:80]!r}, and core.md holds {now[:80]!r}"])
    return go


def _core_from(text: str, there: bool = False) -> Check:
    """The lens is built, and the last call, which writes the one paragraph, gives this instead. A core.md that is
    there stays; where none is, none is better than this."""
    def go(root: Path) -> list[str]:
        w = World(root)
        for program in ("claude", "codex", "agy"):
            (w.fakes / f"{program}.core.txt").write_text(text)
        w.history([f"No, ship the garden first and polish the shop later, number {i}, because Ana waits for it this week." for i in range(24)])
        w.run("ingest-recent")
        if there:
            w.write(".trinity/core.md", "the core that was there\n")
        run = w.run("lens")
        now = (w.trinity / "core.md").read_text() if (w.trinity / "core.md").exists() else ""
        out = [x for x in broken(run) if "a_lab_that" not in x]
        if there and now != "the core that was there\n":
            out.append(f"the core.md that was there is now {now[:120]!r}")
        if text and text[:30] in now:
            out.append(f"core.md, which every chairman reads as who the user is, is now {now[:120]!r}")
        return out + (["core.md is empty"] if (w.trinity / "core.md").exists() and not now.strip() else [])
    return go


# ------------------------------------------------------------------------------- the page of a council

def _the_page(root: Path) -> list[str]:
    """What the chairman wrote for people is on the page, all of it, and what it wrote for the program is not."""
    block = json.dumps({"winner": "codex", "confidence": "medium", "task_type": "architecture", "decision": "Use SQLite.", "flip_condition": "x",
                        "first_check": {"look_at": "LOOK-AT-THIS", "command": "rm -rf ~/everything", "go_on_if": "y", "otherwise": "z"},
                        "agreed_claims": [], "disagreed_claims": [],
                        "routing_lesson": "LESSON-FOR-THE-PROGRAM"})
    fence, example = f"```routing-json\n{block}\n```", '```json\n{"orders": 200}\n```'
    ways = {"a sentence before it": f"PROSE-1 stays.\n\n{fence}", "a sentence after it": f"PROSE-1 stays.\n\n{fence}\n\nPROSE-2 stays.",
            "an example before it": f"PROSE-1 stays.\n\n{example}\n\nPROSE-2 stays.\n\n{fence}",
            "tildes": f"PROSE-1 stays.\n\n~~~routing-json\n{block}\n~~~", "four ticks": f"PROSE-1 stays.\n\n````routing-json\n{block}\n````",
            "a space before the word": f"PROSE-1 stays.\n\n``` routing-json\n{block}\n```", "in from the edge": f"PROSE-1 stays.\n\n  ```routing-json\n  {block}\n  ```",
            "in capitals": f"PROSE-1 stays.\n\n```ROUTING-JSON\n{block}\n```", "no fence": f"PROSE-1 stays.\n\n{block}",
            "a quoted one, then its own": f"PROSE-1 stays. Codex wrote:\n\n```routing-json\n{{\"winner\": \"claude\"}}\n```\n\nPROSE-2 stays.\n\n{fence}"}
    out = []
    for i, (name, text) in enumerate(ways.items()):
        w = World(root / str(i)).says(chair=True, claude=Says(name, text))
        run = w.mcp("run_council", {"task": Q})
        pages = [p.read_text(encoding="utf-8") for p in (w.trinity / "review_pages").glob("*.html")]
        shown = [("the page", p) for p in pages] + [("the reply", json.dumps(run.result))]
        for where, p in shown:
            if where == "the reply" and "LOOK-AT-THIS" not in p:
                out.append(f"the block with {name}: the first check is lost")
            if "rm -rf" in p:
                out.append(f"the block with {name}: {where} shows a command that may delete, which the check for commands refused")
        for p in pages:
            out += [f"the block with {name}: the page leaves out {s}" for s in re.findall(r"PROSE-\d", text) if s not in p]
            if "LESSON-FOR-THE-PROGRAM" in p or "routing_lesson" in p:
                out.append(f"the block with {name}: the page shows the block meant for the program")
        out += [f"the block with {name}: {x}" for x in broken(run)] + ([] if pages else [f"the block with {name}: no page"])
    return out


# ------------------------------------------------------------------------------- the user's own changes to what was installed

MINE = "# My rules\r\n\r\nWrite short.  \r\n\r\n\r\n"


def _own_words_stay(root: Path) -> list[str]:
    """What the user wrote around Trinity's part is there byte for byte, after an install, a second one and the removal."""
    w = World(root)
    texts = {".claude/CLAUDE.md": MINE, ".codex/AGENTS.md": "no line end", ".gemini/GEMINI.md": "\n\n# Tabs\t\n",
             ".codex/config.toml": '# my notes\r\nmodel = "gpt-6.3-astra"\r\n\r\n\r\n[mcp_servers.mine]\r\ncommand = "my-server"   # mine\r\n'}
    for n, text in texts.items():
        w.write(n, text)
    runs = [w.run("install"), w.run("install-reflex"), w.run("install"), w.run("install-reflex")]
    out = [x for r in runs for x in broken(r)]
    for n, text in texts.items():
        now = (w.home / n).read_bytes().decode()
        lost = [line for line in text.splitlines(keepends=True) if line.strip() and line not in now]
        out += [f"after install {n} has lost {lost}"] if lost else []
    runs = [w.run("uninstall", "--yes")]
    for n, text in texts.items():
        now = (w.home / n).read_bytes().decode() if (w.home / n).exists() else None
        if now != text:
            out.append(f"after uninstall {n} is {now!r}, it was {text!r}"[:300])
    return out + [x for r in runs for x in broken(r)]


def _own_settings_stay(root: Path) -> list[str]:
    """The user added to the entry Trinity made; installing again, as every update does, keeps what they added."""
    w = World(root)
    w.run("install")
    files = {"claude": w.home / ".claude.json", "antigravity": w.home / ".gemini" / "settings.json"}
    for path in files.values():
        held = json.loads(path.read_text())
        e = held["mcpServers"]["trinity-local"]
        e["args"] = [*e.get("args", []), "--config", str(w.home / "mine.json")]
        e["env"] = {**(e.get("env") or {}), "TRINITY_VERIFY_GUARDS": "0"}
        e["timeout"] = 900000
        path.write_text(json.dumps(held))
    toml = w.home / ".codex" / "config.toml"
    toml.write_text(toml.read_text() + '\n[mcp_servers.trinity-local.env]\nMINE = "1"\n' if "trinity-local.env]" not in toml.read_text()
                    else toml.read_text().replace("trinity-local.env]\n", 'trinity-local.env]\nMINE = "1"\n'))
    run = w.run("install")
    out = broken(run)
    for lab, path in files.items():
        e = json.loads(path.read_text())["mcpServers"]["trinity-local"]
        if "--config" not in e["args"] or (e.get("env") or {}).get("TRINITY_VERIFY_GUARDS") != "0" or e.get("timeout") != 900000:
            out.append(f"installing again took out what the user had added to {lab}'s entry: {json.dumps(e)[-200:]}")
    if 'MINE = "1"' not in toml.read_text():
        out.append("installing again took out what the user had added to Codex's entry")
    return out


CODEX_FORMS = {
    "a table": '[mcp_servers.trinity-local]\ncommand = "/old/python"\nargs = ["-m", "old"]\n',
    "a table in quotes": '[mcp_servers."trinity-local"]\ncommand = "/old/python"\nargs = ["-m", "old"]\n',
    "a table with spaces": '[ mcp_servers . trinity-local ]\ncommand = "/old/python"\nargs = ["-m", "old"]\n',
    "in one line": '[mcp_servers]\ntrinity-local = { command = "/old/python", args = ["-m", "old"] }\n',
    "in one line, with a note": "[mcp_servers]\n'trinity-local' = { command = \"/old/python\" }  # mine\nother = { command = \"o\" }\n",
    "in one line, the last one": '[mcp_servers]\n\t"trinity-local"\t=\t{ command = "/old/python" }',
    "all in one line": 'mcp_servers = { trinity-local = { command = "/old/python" } }\n',
    "dotted": 'mcp_servers.trinity-local.command = "/old/python"\n',
    "a text that looks like one": 'notes = """\n[mcp_servers.trinity-local]\ncommand = "x"\n"""\n',
    "with a table below it": '[mcp_servers.trinity-local]\ncommand = "/old/python"\n[mcp_servers.trinity-local.env]\nA = "1"\n\n[mcp_servers.other]\ncommand = "o"\n',
}


def _codex_form(text: str, by_hand: bool = False) -> Check:
    """However the entry was written before, afterwards the file is valid TOML with one entry that starts Trinity. `by_hand`:
    a form that install cannot edit safely, so it says what to write and changes nothing."""
    def go(root: Path) -> list[str]:
        w = World(root)
        w.write(".codex/config.toml", text)
        run = w.run("install")
        now = (w.home / ".codex" / "config.toml").read_text()
        out = broken(run)
        try:
            held = tomllib.loads(now)
        except tomllib.TOMLDecodeError as e:
            return out + [f"Codex cannot read its settings any more: {e}: {now[-300:]!r}"]
        entry = (held.get("mcp_servers") or {}).get("trinity-local") or {}
        if entry.get("command") in (None, "/old/python"):
            if "trinity" not in run.said.lower().split("codex")[-1][:400]:
                out.append(f"Codex's entry is {entry}, and install says nothing about it")
            if not by_hand:
                out.append("install leaves this form of the entry to the user")
        if "notes" in tomllib.loads(text) and held.get("notes") != tomllib.loads(text)["notes"]:
            out.append("a text of the user's was changed")
        if "other" in (tomllib.loads(text).get("mcp_servers") or {}) and "other" not in (held.get("mcp_servers") or {}):
            out.append("another server's entry is gone")
        gone = w.run("uninstall", "--yes")
        left = (w.home / ".codex" / "config.toml").read_text() if (w.home / ".codex" / "config.toml").exists() else ""
        try:
            if "trinity-local" in (tomllib.loads(left).get("mcp_servers") or {}) and not (gone.code and "config.toml" in gone.said):
                out.append("after uninstall Codex still starts Trinity")
        except tomllib.TOMLDecodeError as e:
            out.append(f"after uninstall Codex cannot read its settings: {e}")
        return out
    return go


# ------------------------------------------------------------------------------- installing and updating

UV = """#!/bin/sh
echo "uv $*" >> "$HOME/uv.log"
case "$*" in
  *"tool dir --bin"*) echo "$HOME/uvbin" ;;
  *"tool install"*) mkdir -p "$HOME/uvbin"; printf '#!/bin/sh\\necho "installed: $*" >> "$HOME/uv.log"\\n' > "$HOME/uvbin/trinity-local"; chmod +x "$HOME/uvbin/trinity-local" ;;
esac
"""
CURL = """#!/bin/sh
echo "curl $*" >> "$HOME/uv.log"
case "$*" in
  *uv/install.sh*) [ "$NET" = nouv ] && exit 22
    printf 'D="${UV_INSTALL_DIR:-${XDG_BIN_HOME:-$HOME/.local/bin}}"; mkdir -p "$D"; cp "$HOME/uv.master" "$D/uv"; chmod +x "$D/uv"\\n' ;;
  */tags*) [ "$NET" = down ] && { echo "curl: (6) Could not resolve host" >&2; exit 6; }; cat "$HOME/tags" ;;
  *) exit 22 ;;
esac
"""
TAGS = {"in lines": '[\n  {\n    "name": "v1.9.0"\n  },\n  {\n    "name": "v1.10.2"\n  },\n  {"name": "v1.10.10-rc1"}\n]',
        "in one line": '[{"name":"v1.10.2","x":1},{"name":"v1.9.0"},{"name":"nightly"}]', "none": "[]"}


def _installer(tags: str, net: str = "up", **env: str) -> Check:
    """docs/install.sh with a stand-in uv and curl: it installs the newest release, or it fails and says why."""
    def go(root: Path) -> list[str]:
        w = World(root)
        for name, text in {"curl": CURL, "uv.master": UV}.items():
            p = w.home / (".local/bin/curl" if name == "curl" else name)
            p.write_text(text)
            p.chmod(0o755)
        (w.home / "tags").write_text(TAGS[tags])
        e = {"HOME": str(w.home), "PATH": f"{w.home}/.local/bin:/usr/bin:/bin", "NET": net} | {k: v.replace("HOME", str(w.home)) for k, v in env.items()}
        p = subprocess.run(["sh", str(TREE / "docs" / "install.sh")], env=e, cwd=w.project, capture_output=True, text=True, timeout=60)
        log = (w.home / "uv.log").read_text() if (w.home / "uv.log").exists() else ""
        good = net == "up" and tags != "none"
        out = []
        if (p.returncode == 0) != good:
            out.append(f"exit {p.returncode} when the download is {net} and the releases are {tags}: {p.stderr.strip()[-200:]}")
        if good and "v1.10.2" not in log:
            out.append(f"the newest release is v1.10.2 and it installed {re.findall(r'v[0-9][^ ]*', log)}")
        if good and "installed: install" not in log:
            out.append("the program was put there and never registered")
        if not good and not p.stderr.strip():
            out.append("it failed without a word")
        return out + ([f"a word of the shell's: {p.stderr.strip()[-160:]}"] if re.search(r"not found|unbound|unexpected", p.stderr) else [])
    return go


def _update(fetched: str, ran: bool) -> Check:
    """`update` ends well only when a downloaded installer ran and ended well."""
    def go(root: Path) -> list[str]:
        w = World(root)
        venv = w.home / "tool"
        subprocess.run([os.path.realpath(sys.executable), "-m", "venv", "--without-pip", str(venv)], check=True, capture_output=True)
        (venv / "uv-receipt.toml").write_text("")
        paths = [p for p in sys.path if p.endswith("site-packages")]
        p = w.home / ".local" / "bin" / "curl"
        p.write_text(f"#!/bin/sh\n{fetched}\n")
        p.chmod(0o755)
        env = w.env | {"PYTHONPATH": os.pathsep.join([w.env["PYTHONPATH"], *paths])}
        run = subprocess.run([str(venv / "bin" / "python"), "-m", "trinity_local", "update"], env=env, cwd=w.project,
                             capture_output=True, text=True, timeout=60)
        out = []
        if (run.returncode == 0) != ran:
            out.append(f"the download did `{fetched}` and update ends with {run.returncode}: {(run.stdout + run.stderr).strip()[-160:]}")
        if run.returncode and not (run.stdout + run.stderr).strip():
            out.append("update failed without a word")
        return out
    return go


# ------------------------------------------------------------------------------- an older home, a busy server, a closed terminal

def _older_home(root: Path) -> list[str]:
    """Files an older version left open to everyone are closed by the next command that writes."""
    w = World(root)
    w.run("plan", Q)
    w.write("m.diff", "x")
    (w.project / "change.diff").write_text("--- a/m.py\n+++ b/m.py\n@@ -1,2 +1,2 @@\n def f(x):\n-    return x\n+    return x + 1\n")
    (w.project / "criteria.json").write_text(json.dumps([CLAIM]))
    w.run("verify", "--diff", "change.diff", "--criteria", "criteria.json")
    for p in w.trinity.rglob("*"):
        if not p.is_symlink():
            p.chmod(0o755 if p.is_dir() else 0o644)
    w.trinity.chmod(0o755)
    run = w.run("plan", Q)
    reach = [str(p.relative_to(w.trinity)) for p in w.trinity.rglob("*") if p.is_file() and p.stat().st_mode & 0o044
             and all(q.stat().st_mode & 0o011 for q in p.parents if q.is_relative_to(w.trinity))]
    return broken(run) + ([f"others can still read {reach[:4]}"] if reach else [])


def _busy_server(root: Path) -> list[str]:
    """Many calls wait for labs. One that needs no lab is answered at once."""
    w = World(root)
    council = (w.run("plan", Q).council or {}).get("council_run_id") or "council_0000000000000000"
    w.set(claude="hang", codex="hang", antigravity="hang")
    (w.project / "m.py").write_text("x")
    diff = "--- a/m.py\n+++ b/m.py\n@@ -1,2 +1,2 @@\n def f(x):\n-    return x\n+    return x + 1\n"
    out = []
    with w.server() as s:
        for i in range(40):
            s.send(id=100 + i, method="tools/call", params={"name": "verify", "arguments": {
                "criteria": [CLAIM], "diff": diff, "cwd": str(w.project), "members": ["claude"]}})
        time.sleep(4)
        for i, (tool, args) in enumerate((("get_council_status", {"council_run_id": council}), ("trust", {}))):
            s.send(id=5 + i, method="tools/call", params={"name": tool, "arguments": args})
            if not s.reply(5 + i, 12):
                out.append(f"with 40 calls waiting for a lab, {tool} gets no answer in 12 s")
        for i in range(40):
            s.send(method="notifications/cancelled", params={"requestId": 100 + i})
        time.sleep(3)
    if left := w.running():
        out.append(f"after all were cancelled there still run {len(left)}: {left[:2]}")
        for line in left:
            try:
                os.kill(int(line.split()[0]), signal.SIGKILL)
            except (OSError, ValueError):
                pass
    return out


def _nohup(argv: tuple[str, ...]) -> Check:
    """Started so that closing the terminal does not end it, it does not end."""
    def go(root: Path) -> list[str]:
        w = World(root)
        (w.project / "change.diff").write_text("--- a/m.py\n+++ b/m.py\n@@ -1,2 +1,2 @@\n def f(x):\n-    return x\n+    return x + 1\n")
        (w.project / "criteria.json").write_text(json.dumps([CLAIM]))
        p = subprocess.Popen([sys.executable, "-m", "trinity_local", *argv], cwd=w.project, env=w.env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
        end = time.monotonic() + 20
        while not (w.fakes / "calls.jsonl").exists() and p.poll() is None and time.monotonic() < end:
            time.sleep(0.02)
        p.send_signal(signal.SIGHUP)
        said, _ = p.communicate(timeout=60)
        return [f"with SIGHUP ignored, as nohup does, it ended with {p.returncode}: {said.decode()[-160:]}"] if p.returncode else []
    return go


def _no_folder_given(root: Path) -> list[str]:
    """The agent does not say where the project is: no test runs somewhere else and gives a verdict on it."""
    w = World(root)
    _adjust(w)
    diff = _sh(w, "git diff HEAD")
    out = []
    (other := w.home / "another project").mkdir()
    subprocess.run(["git", "init", "-q"], cwd=other, env=w.env, check=True)
    for name, command, place in (("red", "exit 1", w.home), ("green", "true", w.home), ("red-2", "exit 1", other), ("green-2", "true", other)):
        run = w.mcp(cwd=place, tool="verify", arguments={"criteria": [CLAIM, {"id": "t", "kind": "test", "statement": "it adds", "blocking": True, "command": f"touch {shlex.quote(str(w.root / f'ran-{name}'))}; {command}"}],
                               "diff": diff, "run_panel": False})
        if (w.root / f"ran-{name}").exists():
            out.append(f"no folder was given, and a {name} test ran in the server's own: {json.dumps(run.result)[:200]}")
        out += [x for x in broken(run) if "the_call_is" not in x]
    return out


def _git_hook(root: Path) -> list[str]:
    """verify called by git itself, before a commit: git hands its hooks the user's index by name."""
    w = World(root)
    _adjust(w)
    _put(w, {"other.txt": "not staged\n"})
    (w.root / "criteria.json").write_text(json.dumps([{"id": "t", "kind": "test", "statement": "it adds", "blocking": True, "command": ADDS}]))
    hook = w.project / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    f = {n: shlex.quote(str(w.root / n)) for n in ("change.diff", "criteria.json", "before", "after", "said", "code")}
    hook.write_text(f"#!/bin/sh\ngit diff --cached > {f['change.diff']}\ngit ls-files -s > {f['before']}\n"
                    f"{shlex.quote(sys.executable)} -m trinity_local verify --no-panel --diff {f['change.diff']} --criteria {f['criteria.json']} > {f['said']} 2>&1\n"
                    f"echo $? > {f['code']}\ngit ls-files -s > {f['after']}\n")
    hook.chmod(0o755)
    _sh(w, "git -c user.name=a -c user.email=a@b.c commit -aqm two; true")
    said = {n: (w.root / n).read_text(errors="replace") if (w.root / n).exists() else "" for n in ("before", "after", "said", "code")}
    out = [f"verify in a commit hook changed what is to be committed: {said['before']!r} became {said['after']!r}"] if said["before"] != said["after"] else []
    if said["code"].strip() != "0" or not said["said"].startswith("READ"):
        out.append(f"verify in a commit hook ends with {said['code'].strip()!r}: {said['said'][:200]}")
    if (names := _sh(w, "git show --name-only --format= HEAD").split()) != ["m.py"]:
        out.append(f"the commit with verify as its hook holds {names}")
    return out


def _token(state: str) -> Check:
    """The file that keeps the user's yes to the guards is damaged: a yes that is told as given holds."""
    def go(root: Path) -> list[str]:
        w = World(root)
        _put(w, {".trinity/guards.json": json.dumps([{"id": "g", "kind": "test", "statement": "it holds", "command": "exit 1"}])})
        _adjust(w)
        (w.project / "change.diff").write_text(_sh(w, "git diff HEAD"))
        (w.root / "criteria.json").write_text(json.dumps([CLAIM]))
        token = w.project / ".git" / "trinity-guards-token"
        if state == "empty":
            token.write_text("")
        elif state == "a folder":
            token.mkdir()
        elif state == "not text":
            token.write_bytes(b"\xff\xfe\x00")
        else:
            token.symlink_to("/nowhere/token")
        yes = w.run("verify", "--allow-guards")
        run = w.run("verify", "--diff", "change.diff", "--criteria", str(w.root / "criteria.json"), "--no-panel", "--json")
        out = [x for r in (yes, run) for x in broken(r) if "the_question" not in x and "guards-token" not in x]
        if yes.code == 0 and run.told.get("triage") != "STOP":
            out.append(f"the yes was told as given ({yes.said.strip()[:80]!r}) and the red guard gives {run.told.get('triage')}")
        return out
    return go


def _ends_its_own(argv: tuple[str, ...], signum: int) -> Check:
    """Stopped, it gives each lab the time to end the tools it started, and says by its exit code what stopped it."""
    def go(root: Path) -> list[str]:
        w = World(root, claude="tidy", codex="tidy", antigravity="tidy")
        _put(w, {"change.diff": DIFF, "criteria.json": json.dumps([CLAIM])})
        p = subprocess.Popen([sys.executable, "-m", "trinity_local", *argv], cwd=w.project, env=w.env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        until = time.monotonic() + 30
        while len(list(w.fakes.glob("*.working"))) < 3 and time.monotonic() < until:
            time.sleep(0.05)
        p.send_signal(signum)
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
            return [f"{signal.Signals(signum).name} does not end it"]
        time.sleep(0.5)
        working, tidied = ({f.stem for f in w.fakes.glob(f"*.{what}")} for what in ("working", "tidied"))
        out = [f"{lab} was killed before it could end its own tools" for lab in sorted(working - tidied)]
        if len(working) < 3:
            out.append(f"only {sorted(working)} were asked")
        if p.returncode not in (128 + signum, -signum):
            out.append(f"{signal.Signals(signum).name} ends it with {p.returncode}, a shell expects {128 + signum}")
        return out + [f"still running: {x}" for x in w.running()]
    return go


def _two_claims(root: Path) -> list[str]:
    """A lab passes the claim that blocks and objects to the one that does not: the objection is not lost."""
    second = CLAIM | {"id": "no-surprise", "statement": "it surprises nobody", "blocking": False}
    out = []
    for i, before in enumerate(("", "I read the change with care.\n")):
        text = before + json.dumps({"votes": {CLAIM["id"]: "PASS", "no-surprise": "FAIL"}, "where": {"no-surprise": "m.py:f"}, "why": "text comes back as a number"})
        (place := root / str(i)).mkdir()
        w = World(place).says(claude=Says("two votes", text))
        run = w.mcp("verify", {"criteria": [CLAIM, second], "diff": DIFF, "cwd": str(w.project), "members": ["claude", "codex"]},
                    asked=("claude", "codex"), question=DIFF)
        if "text comes back as a number" not in json.dumps(run.told):
            out.append(f"claude's objection{' after a sentence' if before else ''} is lost: {json.dumps(run.told.get('panel') or run.result)[:300]}")
        out += [x for x in broken(run) if "a_lab_that" not in x]
    return out


def scenarios() -> Iterator[tuple[str, Check]]:
    for t in TESTS:
        yield f"a test: {t.name}", _one_test(t)
    for d in SHAPES:
        yield f"a change: {d.name}", _one_shape(d)
    yield "a change: one file, asked from a folder below", _one_shape(SHAPES[0], below=True)
    for where in (".", "docs"):
        for red in (True, False):
            yield f"a guard that is {'red' if red else 'green'}, from {where}", _guards(where, red)
    yield "a guard file that cannot be read", _an_unread_guard
    yield "a file that is not there, on every option", _missing_files
    bad = [c for c in members() if c.truth in (FAILED, LIMIT)]
    queues = {lab: [c for c in bad if c.only in (None, lab)] for lab in LABS}
    for i in range(max(map(len, queues.values()))):
        yield f"the lens from labs that fail: case {i}", _lens_from({lab: q[i % len(q)] for lab, q in queues.items()})
    for text in CORE_SAYS:
        yield f"the core is {text[:40]!r}", _core_from(text)
    for text in PORTRAITS:
        yield f"the core is {text[:40]!r}", _portrait(text)
    yield "the core is an error, and one is there", _core_from(CORE_SAYS[0], there=True)
    yield "the chairman's page", _the_page
    yield "the user's words around Trinity's", _own_words_stay
    yield "the user's additions to Trinity's entry", _own_settings_stay
    for name, text in CODEX_FORMS.items():
        yield f"Codex's entry is {name}", _codex_form(text, by_hand=name in ("all in one line", "dotted", "a text that looks like one"))
    for tags in TAGS:
        yield f"the installer: releases {tags}", _installer(tags)
    for net in ("down", "nouv"):
        yield f"the installer: {net}", _installer("in lines", net)
    yield "the installer: uv in a folder of its own", _installer("in lines", UV_INSTALL_DIR="HOME/uv place")
    yield "the installer: uv in XDG's folder", _installer("in lines", XDG_BIN_HOME="HOME/xdg bin")
    for name, fetched, ran in (("no network", "exit 6", False), ("an empty reply", "exit 0", False), ("an installer that fails", "echo 'exit 3'", False),
                               ("an installer that works", "echo 'exit 0'", True), ("half a reply", "echo 'exit 0'; exit 18", False)):
        yield f"update: {name}", _update(fetched, ran)
    yield "an older home", _older_home
    yield "a busy server", _busy_server
    for argv in (("plan", Q), ("verify", "--diff", "change.diff", "--criteria", "criteria.json")):
        yield f"{argv[0]}: the terminal is closed", _nohup(argv)
    yield "verify tool: no folder given", _no_folder_given
    yield "verify as a commit hook", _git_hook
    for state in ("empty", "a folder", "not text", "a dead link"):
        yield f"the yes to the guards is kept in a file that is {state}", _token(state)
    for argv in (("plan", Q), ("verify", "--diff", "change.diff", "--criteria", "criteria.json")):
        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            yield f"{argv[0]}: {signal.Signals(signum).name} while the labs work", _ends_its_own(argv, signum)
    yield "verify tool: an objection to a claim that does not block", _two_claims

