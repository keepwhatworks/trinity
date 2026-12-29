#!/usr/bin/env python3
"""A stand-in for `claude`, `codex` and `agy`, put on PATH under each of those names by tests/world.py.

What it does is read from $FAKE_LABS/<name>.txt: one of BEHAVIOURS, then options. It writes down every call. The
words it prints for a limit, a missing sign-in or a version are the real programs' own (recorded 2026-12-27)."""
import json
import os
import re
import resource
import signal
import subprocess
import sys
import time

# An answer is one the program must use; every other behaviour is a lab that gave none.
ANSWERS = ("good", "object", "notice")
FAILURES = ("empty", "crash", "limit-err", "limit-out", "envelope-error", "partial", "signed-out", "hang",
            "limit-reply")


def gave_none(lab: str, how: str) -> bool:
    """This lab, played this way, gave no answer. Only Codex says which model answered: one nobody asked for is no answer."""
    act = how.split()[0]
    return act in FAILURES or act == "other-model" and lab == "codex"


BEHAVIOURS = ANSWERS + FAILURES + ("bytes", "echo", "other-model", "says", "tidy")
LIMIT = {"claude": "You've hit your session limit · resets 5pm (America/New_York)",
         "codex": "ERROR: You've hit your usage limit. Upgrade to Pro or try again in 2 hours 11 minutes.",
         "agy": "Individual quota reached. Contact your administrator to enable overages. Resets in 3h20m1s."}
SIGNED_OUT = {"claude": "Not logged in · Please run /login",
              "codex": "ERROR: Not logged in. Run `codex login` first.",
              "agy": "Error: not logged in and no controlling terminal"}


# What only Trinity's own instructions say: a question may quote a verdict or a vote.
CHAIR = "Output ONLY this JSON inside the routing-json fence"
_VOTE = re.compile(r'\{"votes": \{([^\n]*?)\}, "where"[^\n]*"why": "<one sentence per')

# The steps of building a lens, and what only that step's question says. <lab>.<step>.txt is said there instead.
STEPS = {"pairs": "from the pair header", "chunks": "from the chunk header", "core": "You are distilling a user's lens", "tensions": '"pole_a"'}


def answer(name: str, prompt: str, objects: bool, winner: str) -> str:
    """What a lab says to each kind of question Trinity asks."""
    if m := _VOTE.search(prompt):
        ids = [json.loads(i) for i in re.findall(r'("(?:[^"\\]|\\.)+")\s*:', m[1])]
        where = {i: "m.py:f" for i in ids} if objects else {}
        return json.dumps({"votes": {i: "FAIL" if objects else "PASS" for i in ids}, "where": where,
                           "why": f"{name} sees no guard for a missing x" if objects else ""})
    if CHAIR in prompt:
        return "## Decision\nUse SQLite.\n\n```routing-json\n" + json.dumps({
            "winner": winner, "runner_up": None, "confidence": "medium", "task_type": "architecture",
            "decision": "Use SQLite.", "flip_condition": "more than one writer", "first_check": None,
            "agreed_claims": ["One writer is enough."], "routing_lesson": "none",
            "disagreed_claims": [{"claim": "Files are simpler to back up.", "providers_for": ["claude"],
                                  "providers_against": ["codex", "antigravity"], "resolution": "unresolved",
                                  "why_matters": "Backups run every night."}]}) + "\n```\n"
    step = next((s for s, mark in STEPS.items() if mark in prompt), "")
    if os.path.exists(told := f"{os.environ['FAKE_LABS']}/{name}.{step}.txt"):
        return open(told, encoding="utf-8").read()
    if step == "pairs":
        return "NONE"
    if step == "chunks":
        chunks = re.findall(r"^\[(\w+)\]\s*(.+)$", prompt.split("CHUNKS:")[-1], re.M)
        return "\n".join(json.dumps({"chunk": n, "privileged": ("speed now", "being sure")[i % 2],
                                     "sacrificed": ("being sure", "speed now")[i % 2], "valence": "correction",
                                     "subject": ("releases", "taxes", "gardens")[i % 3],
                                     "verbatim": " ".join(text.split()[:8])}) for i, (n, text) in enumerate(chunks))
    if step == "core":
        said = (
            "Across releases, taxes and gardens you keep choosing to ship first and to polish later, and you would rather be corrected "
            "by a customer than be sure on paper. You ask for the measurement before the opinion, and you take being wrong early over being late.")
        return f"<portrait>\n{said}\n</portrait>" if "<portrait>" in prompt else said       # a real one marks it when it is asked to
    if step == "tensions":
        ids = re.findall(r'^\{"id": "([^"]+)"', prompt, re.M)
        return json.dumps([{"pole_a": "speed now", "pole_b": "being sure", "failure_a": "haste", "failure_b": "delay",
                            "tension_decisions": ids, "dual_evidence": {"pole_a": ids[::2], "pole_b": ids[1::2]},
                            "verdict": "accepted"}])
    return f"{name.upper()} ANSWER: keep the orders in one SQLite file, because one developer writes them."


def main() -> int:
    hard = resource.getrlimit(resource.RLIMIT_FSIZE)[1]
    resource.setrlimit(resource.RLIMIT_FSIZE, (hard, hard))     # the disk is full for Trinity, not for the test's own log
    name, argv, root = os.path.basename(sys.argv[0]), sys.argv[1:], os.environ["FAKE_LABS"]
    if "--version" in argv:
        if os.path.exists(f"{root}/{name}.no-version"):
            sys.stderr.write("Error: EACCES: permission denied, open 'settings.lock'\n")
            return 1
        print({"claude": "2.1.358 (Claude Code)", "codex": "codex-cli 0.179.0", "agy": "1.6.4"}[name])
        return 0
    if name == "codex" and argv[:2] == ["features", "list"]:
        print(open(f"{root}/codex_features.txt").read(), end="")
        return 0
    if name == "agy" and argv[:1] == ["models"]:
        print("Fetching available models...\ngemini-4-neon-xhigh\tGemini Neon (XHigh)\n"
              "gemini-4-neon-medium\tGemini Neon (Medium)")
        return 0
    if argv[:1] in (["login"], ["auth"], ["mcp"], ["plugin"]):
        return 0
    try:
        acts = open(f"{root}/{name}.txt").read().split()
    except OSError:
        acts = ["good"]
    act = acts[0]
    asked_for = next((argv[i + 1] for i, a in enumerate(argv[:-1]) if a in ("--model", "-m")), None)
    stdin = "" if sys.stdin.isatty() else sys.stdin.buffer.read().decode("utf-8", "replace")
    prompt = stdin or next((a for a in reversed(argv) if len(a) > 60), "")
    if CHAIR in prompt:
        act = next((a[6:] for a in acts if a.startswith("chair=")), act)
    if f"unless={asked_for}" in acts:       # its limit is on one model, and this is another
        act = "good"
    model = next((argv[i + 1] for i, a in enumerate(argv[:-1]) if a in ("--model", "-m")), None)
    with open(f"{root}/calls.jsonl", "a") as f:
        f.write(json.dumps({"lab": name, "argv": argv, "cwd": os.getcwd(), "pid": os.getpid(), "stdin": stdin,
                            "prompt": prompt, "model": model, "beside": sorted(os.listdir("."))}) + "\n")

    time.sleep(next((float(a[6:]) for a in acts if a.startswith("after=")), 0))
    script = f"{root}/{name}{'.chair' if CHAIR in prompt else ''}.json"
    if os.path.exists(script) and (act == "says" or script.endswith(".chair.json")):
        case = json.load(open(script))      # exactly these words (tests/lab_says.py), and nothing of our own

        def put(text: str, answer: bool = False) -> str:
            text = text.replace("{MODEL}", model or "claude-opus-5-5").replace("{PROMPT}", prompt)
            if answer and name == "claude" and "json" in argv and not case.get("raw"):
                text = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": text,
                                   "total_cost_usd": 0.01, "usage": {"input_tokens": 10, "output_tokens": 5},
                                   "modelUsage": {model or "claude-opus-5-5": {"outputTokens": 5}}})
            return text
        sys.stdout.write(put(case["out"], answer=True))
        sys.stdout.flush()
        sys.stderr.write((f"model: {model or 'gpt-6.2-sol'}\n" if name == "codex" else "") + put(case["err"]))
        sys.stderr.flush()
        if "stays" in acts:                 # it has said this much, and goes on working
            time.sleep(300)
        return case["code"]

    def out(text: str, err: str = "", failed: bool = False) -> None:
        if name == "claude" and "json" in argv:
            text = json.dumps({"type": "result", "subtype": "error_during_execution" if failed else "success",
                               "is_error": failed, "result": text, "total_cost_usd": 0.01,
                               "usage": {"input_tokens": 10, "output_tokens": 5},
                               "modelUsage": {model or "claude-opus-5-5": {"outputTokens": 5}}})
        if "shows-question" in acts:
            err = f"user\n{prompt}\n{name}\n{err}"
        if name == "codex":
            said = "gpt-3-other" if act == "other-model" else model or "gpt-6.2-sol"
            err = f"model: {said}\n{err}\ntokens used\n1,234\n"
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
        sys.stderr.write(err)

    said = answer(name, prompt, act == "object", next((a[7:] for a in acts if a.startswith("winner=")), "codex"))
    if act in ("good", "object", "other-model", "says"):
        out(said)
    elif act == "notice":
        print("A new version is available: 9.9.9")
        out(said)
        print("Run the update command to get it.")
    elif act == "empty":
        out("")
    elif act == "crash":
        sys.stderr.write((f"user\n{prompt}\n{name}\n" if "shows-question" in acts else "") + "Error: connection refused\n")
        return 1
    elif act == "limit-err":
        sys.stderr.write(LIMIT[name] + "\n")
        return 1
    elif act == "limit-out":
        out(LIMIT[name])
    elif act == "limit-reply":                      # its limit, with a reply of an earlier turn in it
        out(LIMIT[name] + "\nLast reply: " + answer(name, prompt, True, "codex"))
    elif act == "envelope-error":
        if name == "claude":
            out("API Error: 529 overloaded", failed=True)
        else:
            sys.stderr.write("stream error: 503 service unavailable\n")
            return 1
    elif act == "partial":
        sys.stdout.write(said[:30])
        sys.stdout.flush()
        sys.stderr.write("Error: the stream ended early\n")
        return 1
    elif act == "signed-out":
        if name == "claude":
            out(SIGNED_OUT[name], failed=True)
        sys.stderr.write(SIGNED_OUT[name] + "\n")
        return 1
    elif act == "bytes":
        sys.stdout.buffer.write(b"\xff\xfe caf\xe9 \x80\n")
        sys.stdout.flush()
    elif act == "echo":
        out(prompt)
    elif act == "hang":
        subprocess.Popen(["/bin/sleep", "300"])     # a child of its own, as the real programs have
        time.sleep(300)
    elif act == "tidy":                             # it has a tool running, and needs a moment to end it when it is stopped
        tool = subprocess.Popen(["/bin/sleep", "300"], start_new_session=True)

        def end(*_: object) -> None:
            time.sleep(0.8)
            tool.kill()
            open(f"{root}/{name}.tidied", "w").close()
            os._exit(0)
        signal.signal(signal.SIGTERM, end)
        open(f"{root}/{name}.working", "w").close()
        time.sleep(300)
    return 0


if __name__ == "__main__":
    sys.exit(main())
