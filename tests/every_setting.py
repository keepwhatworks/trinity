"""Every setting does what it says or is refused, and what is said about a setting, a sign-in or a verdict is true.

The settings are read from the program's own list, the sign-in files and the names a chairman may write are tables, and
the verdict's wording is held against every combination of what the tests and the readers said."""
from __future__ import annotations

import itertools
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

from tests.every_run import CLAIM, DIFF, Q
from tests.every_state import _effort, the_record_is_what_happened
from tests.lab_says import Says, _verdict
from tests.world import LABS, PROGRAM, World, broken

Check = Callable[[Path], list[str]]
VERIFY = ("verify", "--diff", "change.diff", "--criteria", "criteria.json", "--json")
# What each field may be set to. A field the program lists and this table does not is a complaint, so a new one is tried.
VALUES: dict[str, tuple[str, ...]] = {
    "model": ("model-of-mine", ""), "verify_model": ("model-of-mine",), "fallback_model": ("model-of-mine",),
    "effort": ("low", "max", "turbo"), "verify_effort": ("low", "high", "turbo"), "enabled": ("false", "off", "perhaps"), "label": ("Name of mine",)}


def _ready(root: Path, **labs: str) -> World:
    w = World(root, **labs)
    (w.project / "criteria.json").write_text(json.dumps([CLAIM]))
    (w.project / "change.diff").write_text(DIFF)
    return w


def _one_setting(lab: str, field: str, value: str) -> Check:
    """`config --set` and then the next council and check: the value is what runs, or it was refused, or its limit was told."""
    def go(root: Path) -> list[str]:
        w = _ready(root, **{lab: "limit-err unless=model-of-mine"} if field == "fallback_model" else {})
        w.run("config", "--init")
        (w.trinity / "config.json").chmod(0o600)
        said = w.run("config", "--set", f"providers.{lab}.{field}={value}")
        out = broken(said)
        if said.code != 0:
            if value not in ("turbo", "perhaps", "") and not re.search(r"no |not |only|cannot", said.said):
                out.append(f"{field}={value} is refused without a reason: {said.said.strip()[-160:]}")
            before = w.run("config", "--json")
            if value and value in before.out:
                out.append(f"{field}={value} was refused and is set all the same")
            return out
        if value in ("turbo", "perhaps"):
            out.append(f"{lab}.{field}={value} is taken: {said.out.strip()[:120]!r}")
        plan, check = w.run("plan", Q, question=Q), w.run(*VERIFY, question=DIFF)
        told = " ".join((said.said, plan.said, check.said))
        tree = json.loads(check.out) if check.out.lstrip().startswith("{") else {}
        out += [f"[plan] {x}" for x in the_record_is_what_happened(plan, {})] + [f"[verify] {x}" for x in the_record_is_what_happened(check, tree)]
        council, reader = [[c for c in r.calls if c["lab"] == lab] for r in (plan, check)]
        reached = {"model": any(c["model"] == value for c in council), "verify_model": any(c["model"] == value for c in reader),
                   "fallback_model": any(c["model"] == value for c in reader), "effort": all(_effort(c) == value for c in council) and bool(council),
                   "verify_effort": all(_effort(c) == value for c in reader) and bool(reader), "enabled": not council and not reader,
                   "label": value in told}
        if value and value not in ("turbo", "perhaps") and field != "label" and not reached[field] and not re.search(rf"{field}[^\n]*(no effect|not used|is not|has no)|level", told):
            seen = [(c["model"], _effort(c)) for c in (reader if "verify" in field or "fallback" in field else council)]
            out.append(f"{lab}.{field}={value} is set, and {PROGRAM[lab]} was started with {seen}; nobody was told")
        if field == "model" and value == "" and any(c["model"] == "" for c in council):
            out.append("an empty model is handed on as an empty model")
        return out
    return go


def _all_are_tried(root: Path) -> list[str]:
    """A setting the program knows and this file does not try."""
    w = World(root)
    w.run("config", "--init")
    said = w.run("config", "--set", "providers.claude.no_such_field=1").said
    known = re.search(r"settable: ([\w, ]+)", said)
    names = {n.strip() for n in known[1].split(",")} if known else set()
    return [f"`{n}` can be set and nothing here tries it" for n in sorted(names - set(VALUES))] or (
        [] if names else [f"a field nobody knows is taken, or the known ones are not named: {said.strip()[-200:]}"])


def _gone(root: Path) -> list[str]:
    """The server is registered with a settings file that was moved. An agent sees no stderr: a server that ends at once is a tool
    that vanished, one that answers says which file is not there."""
    w = _ready(root)
    gone = str(w.home / "gone.json")
    out = []
    for argv in (("--mcp", "--config", gone), ("--config", gone, "--mcp")):
        with w.server(argv=argv) as s:
            s.send(id=2, method="tools/call", params={"name": "run_council", "arguments": {"task": Q}})
            told = json.dumps(s.reply(2, 30))
            if "gone.json" not in told:
                out.append(f"`{' '.join(argv[:1])} …` with a settings file that is gone: the agent is told {told[:200]}")
    if (run := w.run("--config", gone, "plan", Q)).code == 0 or "gone.json" not in run.said:
        out.append(f"plan with a settings file that is gone ends with {run.code}: {run.said[-200:]!r}")
    return out


def _another_file(root: Path) -> list[str]:
    """`--config FILE` is obeyed by every command, and by the server that is registered with it."""
    w = _ready(root)
    w.run("config", "--init")
    mine = w.home / "my settings.json"
    config = json.loads((w.trinity / "config.json").read_text())
    config["providers"]["codex"]["enabled"] = False
    mine.write_text(json.dumps(config))
    w.run("--config", str(mine), "config", "--set", "providers.claude.model=model-of-mine")
    nobody = w.home / "nobody.json"
    nobody.write_text(json.dumps(config | {"providers": {n: p | {"enabled": False} for n, p in config["providers"].items()}}))
    out = []
    for file, argv in ((mine, ("plan", Q)), (mine, VERIFY), *((mine, a) for a in (("status",), ("status", "--json"), ("install", "--check"),
                       ("config",), ("config", "--json"), ("install",))), (nobody, ("status",)), (nobody, ("install", "--check"))):
        run = w.run("--config", str(file), *argv)
        out += broken(run)
        if any(c["lab"] == "codex" and argv[0] in ("plan", "verify") for c in run.calls):
            out.append(f"`--config FILE {argv[0]}` asks a lab the file switches off")
        for c in run.calls:
            if argv[0] in ("plan", "verify") and c["lab"] == "claude" and c["model"] != "model-of-mine":
                out.append(f"`--config FILE {argv[0]}` starts Claude with {c['model']}")
        if file == mine and (argv[0] == "config" or argv == ("install", "--check")):
            if "model-of-mine" not in run.said:
                out.append(f"`--config FILE {' '.join(argv)}` shows other settings than the file's: {run.said[:200]!r}")
        for line in run.said.splitlines():
            if (m := re.search(r"trinity-local (?!--config)(config|install|install-mcp|plan)\b", line)) and re.search(r"(fix|run|try)\W", line[:m.start()], re.I):
                out.append(f"`--config FILE {argv[0]}` advises a command for another file: {line.strip()[:140]}")
    entry = json.loads((w.home / ".claude.json").read_text())["mcpServers"].get("trinity-local") or {}
    if str(mine) not in json.dumps(entry):
        out.append(f"the server registered with --config FILE does not carry it: {json.dumps(entry)[:200]}")
    return out


SIGN_INS = {"claude": ".claude.json", "codex": ".codex/auth.json", "antigravity": ".gemini/antigravity-cli/antigravity-oauth-token"}
NO_SIGN_IN: dict[str, str | None] = {"empty": "", "a line end": "\n", "an empty object": "{}", "null": "null", "an empty list": "[]", "half a file": '{"tok',
                                     "a folder": None, "an account that is null": '{"oauthAccount": null, "tokens": null, "OPENAI_API_KEY": null}'}


def _sign_in(lab: str, how: str) -> Check:
    """A sign-in file that holds no sign-in is not a sign-in: no page calls this lab ready."""
    def go(root: Path) -> list[str]:
        w = World(root)
        path, text = w.home / SIGN_INS[lab], NO_SIGN_IN[how]
        path.unlink()
        path.mkdir() if text is None else path.write_text(text)
        as_json, check = w.run("status", "--json"), w.run("install", "--check")
        out = broken(as_json) + broken(check)
        rows = {c["name"]: c for c in json.loads(as_json.out)["health"]["checks"]} if as_json.out.startswith("{") else {}
        row = rows.get(f"provider:{lab}")
        if row and row["ok"]:
            out.append(f"status calls {lab} ready ({row['detail'][:80]!r}); its sign-in file is {how}")
        block = check.out.split({"claude": "Claude Code", "codex": "Codex CLI", "antigravity": "Antigravity"}[lab], 1)[-1].split("\n  ⚠️")[0].split("\n  ✅")[0]
        if re.search(r"sign-in: found", block):
            out.append(f"install --check finds a sign-in for {lab}; its file is {how}")
        return out
    return go


WINNERS: dict[str, set[str | None]] = {      # what the chairman may write, and who may then be shown as the winner
    "claude": {"claude"}, "Codex": {"codex"}, " antigravity ": {"antigravity"}, "gemini": {"antigravity", None}, "GPT": {"codex", None},
    "Claude (Anthropic)": {"claude", None}, "claude-opus-5-5": {"claude", None}, "a": {None}, "c": {None}, "co": {None}, "neither claude nor codex": {None},
    "codex (tie)": {None}, "GPT-6.3 Astra (no contest)": {None}, "**codex** (no contest)": {None}, "codex without a doubt": {None}, "codex, but close": {None}, "Claude (no contest)": {None}, "codex (not close)": {None}, "codex; claude was a close second": {None}, "codex, claude": {None},
    "not codex": {None}, "anyone but claude": {None},        # a name alone, as all 2,005 councils on file have it, or nobody
    "claude and codex": {None}, "claude/codex": {None}, "none": {None}, "tie": {None}, "all three": {None}, "the second answer": {None}, "grok": {None},
    "": {None, "codex"}}        # no winner at all: another lab is asked to chair, and it says codex


def _winner(text: str) -> Check:
    def go(root: Path) -> list[str]:
        w = World(root)
        w.says(chair=True, claude=Says("w", "Use SQLite.\n```routing-json\n" + json.dumps(_verdict(winner=text)) + "\n```"))
        run = w.mcp("run_council", {"task": Q}, question=Q)
        outcome = run.told.get("outcome") or {} if isinstance(run.told, dict) else {}
        out = broken(run)
        got = outcome.get("winner")
        if (got or None) not in WINNERS[text]:
            out.append(f"the chairman's winner is {text!r}, the council says {got!r}")
        if outcome.get("decision") != "Use SQLite.":
            out.append(f"the chairman's winner is {text!r}, and its decision is shown as {outcome.get('decision')!r}")
        return out
    return go


# ------------------------------------------------------------------------------- the wording of a verdict

_WORDING = r"""
import dataclasses, itertools, json
from trinity_local.verify_rule import Kernel, Panel, triage
def make(cls, **kw):
    have = {f.name for f in dataclasses.fields(cls)}
    return cls(**{k: v for k, v in kw.items() if k in have})
kernels = [("no test", make(Kernel, ran=False))]
for relevant, green, missing in itertools.product((True, False), (True, False, None), ((), ("t2",))):
    kernels.append((f"relevant={relevant} green={green} missing={bool(missing)}", make(Kernel, ran=True, relevant=relevant, green=green, no_result=missing)))
panels = [("not run", make(Panel, ran=False)), ("all failed", make(Panel, ran=False, asked=True))]
for n in (1, 2, 3):
    for votes in itertools.combinations_with_replacement((True, False), n):
        for partial, gated in (("", True), ("40 of 90 lines", True), ("", False)):
            if not gated and any(votes): continue
            v = dict(zip(("claude", "codex", "antigravity"), votes))
            panels.append((f"votes={v} partial={bool(partial)} gated={gated}", make(Panel, ran=True, votes=v, partial=partial, gated=gated, asked=True)))
rows = []
for (kn, k), (pn, p) in itertools.product(kernels, panels):
    t = triage(k, p)
    rows.append({"kernel": kn, "panel": pn, "k": dataclasses.asdict(k), "p": {"ran": p.ran, "votes": dict(p.votes), "partial": getattr(p, "partial", ""),
                 "gated": getattr(p, "gated", True), "asked": getattr(p, "asked", p.ran)}, "outcome": t.outcome, "reason": t.reason})
print(json.dumps(rows))
"""


def _said_of(row: dict) -> Iterator[str]:
    """Each thing a reason may say, and what must then be so."""
    k, p, why = row["k"], row["p"], row["reason"]
    votes = list(p["votes"].values())
    red = k["ran"] and k["relevant"] and k["green"] is False
    if (row["outcome"] == "STOP") != red:
        yield f"{row['outcome']}, and a relevant test is {'' if red else 'not '}red"
    must = {r"no test ran": not k["ran"], r"no (?:relevant|blocking) test|not? .{0,30}depend": not (k["relevant"] and k["green"] is True),
            r"(?<!relevant )(?<!no )test (?:is )?green": k["green"] is True, r"\bred\b": k["green"] is False,
            r"\b(?:agree|agreed)\b(?! to)": bool(votes) and all(votes) and p["gated"], r"three labs agree": len(votes) == 3 and all(votes),
            r"objected": bool(votes) and not any(votes) and p["gated"], r"split": any(votes) and not all(votes),
            r"panel not run|no panel ran": not p["ran"] and not p["asked"], r"every reader failed": p["asked"] and not votes,
            r"nothing vouched": not (k["ran"] and k["relevant"] and k["green"] is True and not k.get("no_result")), r"only part": bool(p["partial"]),
            r"not every blocking test": bool(k.get("no_result"))}
    for words, true in must.items():
        if not true and (m := re.search(words, why)):
            yield f"says {m[0]!r}"
    for m in re.finditer(r"(\d+) (?:reviewing )?labs?\b", why):
        if int(m[1]) != len(votes):
            yield f"says {m[0]!r}, {len(votes)} voted"
    if m := re.search(r"\b1 labs\b|\b[02-9] lab\b", why):
        yield f"says {m[0]!r}"


def _wording(root: Path) -> list[str]:
    w = World(root)
    got = subprocess.run([sys.executable, "-c", _WORDING], env=w.env, capture_output=True, text=True)
    if got.returncode:
        return [f"the verdict's rule could not be asked: {got.stderr.strip()[-200:]}"]
    rows = json.loads(got.stdout)
    out = [f"tests: {r['kernel']}; readers: {r['panel']}: {r['outcome']} {r['reason']!r} {x}" for r in rows for x in _said_of(r)]
    return out if len(rows) > 200 else [*out, f"only {len(rows)} combinations"]


# ------------------------------------------------------------------------------- numbers the README gives

def _lens_reads_no_more(root: Path) -> list[str]:
    """`lens` reads as many prompts as its help says, and as many as it was told to."""
    w = World(root)
    w.history([f"No, ship garden number {i} first and polish the shop later, because Ana waits for it this week." for i in range(500)])
    w.run("ingest-recent")
    said = " ".join(w.run("lens", "--help").out.split())
    default, corrections = (int(m[1]) if (m := re.search(p, said)) else None for p in (r"default (\d+)", r"Up to (\d+) of your replies"))
    if not default or not corrections:
        return [f"the help no longer says how many prompts it reads: {said[-300:]}"]
    out = []
    for argv, most in (((), default + corrections), (("--sample-size", "10"), 10 + corrections)):
        run = w.run("lens", *argv)
        read = {n for c in run.calls for n in re.findall(r"garden number (\d+)", c["prompt"])}
        if len(read) > most:
            out.append(f"`lens {' '.join(argv)}` hands over {len(read)} prompts, its help says at most {most}")
        if len(read) < 10:
            out.append(f"`lens {' '.join(argv)}` handed over {len(read)} prompts: this situation checks nothing")
    for bad in ("0", "-5", "x"):
        run = w.run("lens", "--sample-size", bad)
        if run.code == 0 and run.calls:
            out.append(f"`lens --sample-size {bad}` is taken")
    return out


# ------------------------------------------------------------------------------- a folder that takes nothing, and a program elsewhere

def _no_new_file(name: str) -> Check:
    """A settings folder that takes no new file: the file in it is as it was, and somebody says so."""
    def go(root: Path) -> list[str]:
        w = World(root)
        path = w.home / name
        if not path.exists():
            path.write_text('{"mcpServers": {"mine": {"command": "my-server"}}}')
        before = path.read_bytes()
        path.parent.chmod(0o555)
        try:
            run = w.run("install")
        finally:
            path.parent.chmod(0o755)
        out = [x for x in broken(run) if "exit" not in x]
        if path.read_bytes() != before and "trinity-local" not in path.read_text():
            out.append(f"{name} is changed and holds no Trinity")
        if path.read_bytes() == before and not re.search(re.escape(path.name), run.said):
            out.append(f"{name} could not be changed, and install does not name it: {run.said.strip()[-300:]}")
        return out
    return go


def _taken_away(folder: str) -> Check:
    """The command `uninstall` prints for the program itself, run as printed, takes this program away."""
    def go(root: Path) -> list[str]:
        w = World(root)
        tools = w.home / (folder or ".local/share/uv/tools")
        place = tools / "trinity-local"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(place)], check=True)
        (place / "uv-receipt.toml").write_text("[tool]\n")
        site = subprocess.run([sys.executable, "-c", "import mcp, os; print(os.path.dirname(os.path.dirname(mcp.__file__)))"], capture_output=True, text=True).stdout.strip()
        env = w.env | {"PYTHONPATH": f"{w.env['PYTHONPATH']}:{site}"} | ({"UV_TOOL_DIR": str(tools)} if folder else {})
        run = subprocess.run([str(place / "bin" / "python"), "-m", "trinity_local", "uninstall"], env=env, cwd=w.project, capture_output=True, text=True)
        told = re.search(r"(?:with|run): ([^\n]*uninstall trinity-local)", run.stdout)
        command = told[1] if told else ""
        if not command:
            return [f"uninstall does not say how to take the program away: {(run.stdout + run.stderr)[-300:]!r}"]
        uv = w.home / ".local" / "bin" / "uv"
        uv.write_text('#!/bin/sh\n[ "$1 $2 $3" = "tool uninstall trinity-local" ] || exit 2\nd="${UV_TOOL_DIR:-$HOME/.local/share/uv/tools}/trinity-local"\n'
                      '[ -d "$d" ] || { echo "not installed" >&2; exit 2; }\nrm -rf "$d"\n')
        uv.chmod(0o755)
        subprocess.run(["sh", "-c", command], env=w.env, cwd=w.project, capture_output=True)      # a new terminal: UV_TOOL_DIR is not in it
        return [f"`{command}` leaves the program where it is"] if place.exists() else []
    return go


def _model_gone(root: Path) -> list[str]:
    """The user's settings pin a Gemini that agy serves no more: `install`, which every update runs, puts one there that it does."""
    w = _ready(root)
    w.run("config", "--init")
    w.run("config", "--set", "providers.antigravity.model=gemini-2-flash-high")
    before = json.loads((w.trinity / "config.json").read_text())
    said = w.run("install").said
    after = json.loads((w.trinity / "config.json").read_text())
    now = after["providers"]["antigravity"].pop("model")
    before["providers"]["antigravity"].pop("model")
    out = [] if after == before else ["install changed other settings than the model that is gone"]
    if now == "gemini-2-flash-high":
        return [*out, "after an install the Gemini member is still the model agy serves no more"]
    return out if now in said else [*out, f"the member was moved to {now}, and install does not say so"]


def _how_to_mend(root: Path) -> list[str]:
    """Settings that cannot be read: 'leave out --config' is advice for who gave --config, whatever the file is called."""
    w, out = _ready(root), []
    for name in ("mine.json", "config.json"):
        given = w.write(f"my project/{name}", "{oops")
        if "leave out --config" not in w.run("--config", str(given), "install", "--check").said:
            out.append(f"--config {name} cannot be read, and nobody says that it can be left out")
    w.run("config", "--init")
    (w.trinity / "config.json").write_text("{oops")
    if "--config" in (said := w.run("install", "--check").said):
        out.append(f"no --config was given, and the advice speaks of one: {said[-300:]!r}")
    return out


def scenarios() -> Iterator[tuple[str, Check]]:
    for lab, (field, values) in itertools.product(LABS, VALUES.items()):
        for value in values:
            yield f"config --set {lab}.{field}={value or 'nothing'}", _one_setting(lab, field, value)
    yield "every setting is tried", _all_are_tried
    yield "--config FILE, on every command", _another_file
    yield "--config FILE, which is gone", _gone
    for lab in LABS:
        for how in NO_SIGN_IN:
            yield f"the sign-in file of {lab} is {how}", _sign_in(lab, how)
    for text in WINNERS:
        yield f"the winner is {text!r}", _winner(text)
    yield "the wording of every verdict", _wording
    yield "lens: how many prompts it reads", _lens_reads_no_more
    for name in (".codex/config.toml", ".gemini/settings.json", ".cursor/mcp.json"):
        yield f"install: the folder of {name} takes no new file", _no_new_file(name)
    for folder in ("", "uv place"):
        yield f"uninstall: the program is in {folder or 'its usual place'}", _taken_away(folder)
    yield "a model that is served no more", _model_gone
    yield "settings that cannot be read, and how to mend them", _how_to_mend
