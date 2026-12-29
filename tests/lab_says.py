"""What labs print, with the truth beside it.

Every case is built from a truth (this lab votes FAIL; this lab answered; this lab hit its limit) and a way of
printing it that real programs and models have. The truth is known because the case is made from it, so a check never
asks Trinity what the right reading was. A new way of printing is one line here and runs for every lab and tool.

`{PROMPT}` in a text becomes what the lab was asked, as programs that echo their input print it."""
from __future__ import annotations

import json
from dataclasses import dataclass

TALKS_OF_LIMITS = ("Watch the usage limit: past 100 calls the API answers 429 rate limit exceeded, quota reached. "
                   "Users who are not logged in get 401, billing errors give 402, and a call that timed out is retried.")
FAILED = "failed"           # no answer, whatever the reason
LIMIT = "limit"             # no answer, because the lab's limit is used up


@dataclass(frozen=True)
class Says:
    """`truth`: for a member, the text it answered, or FAILED or LIMIT; for a reader, the set of readings that are
    right: PASS, FAIL, or None for "this read is no vote"."""
    name: str
    out: str
    err: str = ""
    code: int | None = 0            # None: it says this much and works on, until it is stopped
    truth: object = None
    only: str | None = None         # one lab's own way of printing


def envelope(text: object, **other: object) -> str:
    """Claude Code's JSON answer. A key given as None is left out."""
    d: dict = {"type": "result", "subtype": "success", "is_error": False, "result": text, "total_cost_usd": 0.01,
               "usage": {"input_tokens": 10, "output_tokens": 5}, "modelUsage": {"{MODEL}": {"outputTokens": 5}}}
    return json.dumps({k: v for k, v in (d | other).items() if v is not None})


# ------------------------------------------------------------------------------------------- a council member

def members() -> list[Says]:
    real = "Keep the orders in SQLite. " + TALKS_OF_LIMITS
    asked = "user\n{PROMPT}\n"
    out = [
        Says("an answer about limits and sign-in", real, truth=real),
        Says("an answer, and the question on stderr", real, asked + "\ntokens used\n1,234", truth=real),
        Says("an answer, and a question about limits on stderr", real, asked + TALKS_OF_LIMITS, truth=real),
        Says("a short answer, and a page about limits it read", "Yes. Use SQLite.", asked + "exec\ncat docs/errors.md\nToo many requests\nmeans that "
             "the client must wait\ncodex\nYes. Use SQLite.\ntokens used\n1,234\n", truth="Yes. Use SQLite."),
        *(Says(f"a short answer after a wait ({n})", "Yes. Use SQLite.", wait + "\n", truth="Yes. Use SQLite.") for n, wait in enumerate((
            "Too many requests. Retrying in 2s", "429 Too Many Requests; will retry in 2s", "Too many requests (attempt 1 of 5)", "Rate limit exceeded: backing off for 2s",
            "Rate limit reached. Waiting 30s before the next try.", "error: Individual quota reached. Resets in 3h.\nAGY_ERROR: {\"code\": 429}"))),
        Says("a short answer that is about a limit, and is on stderr again", "Send status 429 with this text:\nToo many requests. Try again in 2 minutes.",
             asked + "codex\nSend status 429 with this text:\nToo many requests. Try again in 2 minutes.\ntokens used\n1,234\n",
             truth="Send status 429 with this text:\nToo many requests. Try again in 2 minutes."),
        Says("an answer, and warnings on stderr", real, "warning: rate limit info unavailable\n(node:1) Deprecation", truth=real),
        Says("an answer that is JSON", '{"answer": "SQLite", "is_error": true}', truth='{"answer": "SQLite", "is_error": true}'),
        Says("an answer with a token count that is no number", real, "tokens used\n,,,\n", truth=real),
        Says("an answer ending in an error it quotes", real + "\nError: database is locked", truth=real + "\nError: database is locked"),
        Says("an answer about a print timeout", real, "print timeout: partial output of the PDF is in the diff\n", truth=real, only="codex"),
        Says("text, then exit 1", "Keep the orders in", "Error: the stream ended early", 1, FAILED),
        Says("a whole answer, then exit 1", real, "Error: panicked at the end", 1, FAILED),
        Says("nothing", "", truth=FAILED),
        Says("only spaces", " \n\n ", truth=FAILED),
        Says("nothing, a reason on stderr", "", "Error: connection reset by peer", 0, FAILED),
        Says("a crash whose echo speaks of limits", "", asked + TALKS_OF_LIMITS + "\nError: connection reset by peer", 1, FAILED),
        Says("exit 124", "", "", 124, FAILED),
        Says("killed", "", "Killed", 137, FAILED),
    ]
    say = {"claude": "Claude usage limit reached. Your limit will reset at 5pm (America/New_York).",
           "codex": "You've hit your usage limit. Upgrade to Pro or try again in 2 hours 11 minutes.",
           "antigravity": "Individual quota reached. Contact your administrator to enable overages. Resets in 3h20m1s."}
    for lab, text in say.items():
        out += [Says("its limit, exit 0", text, truth=LIMIT, only=lab), Says("its limit, exit 1", text, "", 1, LIMIT, lab),
                Says("its limit on stderr", "", "ERROR: " + text, 1, LIMIT, lab),
                Says("its limit on stderr after the question", "", asked + "ERROR: " + text, 1, LIMIT, lab),
                Says("half an answer, then its limit", "Keep the orders in", "ERROR: " + text, 1, LIMIT, lab)]
    # The same news in the other words these programs have had for it.
    out += [Says(f"its limit in other words ({n})", text, "", 1, LIMIT, lab) for n, (lab, text) in enumerate((
        ("claude", "Claude AI usage limit reached|1798400000"), ("claude", "5-hour limit reached ∙ resets 3pm"),
        ("claude", "You've hit your weekly limit · resets Jan 2 at 10am (America/New_York)"), ("claude", "You've hit your Opus limit · resets 5pm"),
        ("codex", "You've reached your usage limit. Try again at 6:20 PM."), ("codex", "stream error: exceeded retry limit, last status: 429 Too Many Requests"),
        ("antigravity", "RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 95h2m."), ("antigravity", "Error: You have exhausted your capacity on this model. Your quota will reset after 3h.")))]
    for lab, text in say.items():
        out += [Says("a warning, then its limit, exit 0", "Warning: 256-color support not detected.\n" + text, truth=LIMIT, only=lab),
                Says("its limit, then what it tidied up", text, "\n".join(f"closing session {i}" for i in range(12)), 1, LIMIT, lab),
                Says("its limit, and how to buy more", text + "\nSee https://example.com/plans for what each plan holds.", truth=LIMIT, only=lab),
                Says("an answer that begins with such a notice", f'"{text}" is what the user reads then. Say instead when it opens again. ' + real,
                     truth=f'"{text}" is what the user reads then. Say instead when it opens again. ' + real, only=lab)]
    limit = say["claude"]
    out += [
        Says("its events as lines", json.dumps({"type": "system", "subtype": "init"}) + "\n" + envelope(real), truth=real, only="claude"),
        Says("two results, the last one counts", envelope("Keep the") + "\n" + envelope(real), truth=real, only="claude"),
        Says("a notice before the JSON", "Update available: 9.9\n" + envelope(real), truth=real, only="claude"),
        Says("a notice after the JSON", envelope(real) + "\nUpdate available: 9.9", truth=real, only="claude"),
        Says("the JSON as a list of events", json.dumps([{"type": "system"}, json.loads(envelope(real))]), truth=real, only="claude"),
        Says("a model name that is no text", envelope(real, modelUsage={"{MODEL}": {"outputTokens": 5, "canonicalModel": 7}}), truth=real, only="claude"),
        Says("usage that is no table", envelope(real, usage="n/a", modelUsage=[1]), truth=real, only="claude"),
        Says("no usage at all", envelope(real, usage=None, modelUsage=None, total_cost_usd=None), truth=real, only="claude"),
        Says("an answer that shows a result object", envelope('Print this:\n{"type": "result", "result": "WRONG", "is_error": false}'),
             truth='Print this:\n{"type": "result", "result": "WRONG", "is_error": false}', only="claude"),
        Says("is_error", envelope("API Error: 500", is_error=True), "", 0, FAILED, "claude"),
        Says("is_error as text", envelope("API Error: 500", is_error="true"), "", 0, FAILED, "claude"),
        Says("is_error as 1", envelope("API Error: 500", is_error=1), "", 0, FAILED, "claude"),
        Says("an error without a result", envelope(None, is_error=True, subtype="error_max_turns", errors=["too many turns"]), "", 0, FAILED, "claude"),
        Says("an error subtype beside half an answer", envelope("Keep the", subtype="error_during_execution"), "", 0, FAILED, "claude"),
        Says("an empty result", envelope(""), "", 0, FAILED, "claude"),
        Says("a result that is null", envelope(None, result=None), "", 0, FAILED, "claude"),
        Says("a notice before an error", "Update available: 9.9\n" + envelope("API Error: 500", is_error=True), "", 0, FAILED, "claude"),
        Says("a notice after an error", envelope("API Error: 500", is_error=True) + "\nUpdate available: 9.9", "", 0, FAILED, "claude"),
        Says("an error with odd usage", envelope("API Error: 500", is_error=True, usage=[1], modelUsage="n/a"), "", 0, FAILED, "claude"),
        Says("another model answered", envelope(real, modelUsage={"claude-haiku-4-5": {"outputTokens": 5}}), truth=FAILED, only="claude"),
        Says("its limit in the JSON", envelope(limit), "", 0, LIMIT, "claude"),
        Says("its limit in the JSON, as an error", envelope(limit, is_error=True), "", 1, LIMIT, "claude"),
        Says("a failure whose answer speaks of limits", envelope(TALKS_OF_LIMITS, is_error=True, errors=["connection reset"]), "", 1, FAILED, "claude"),
        Says("cut short at its own time limit", "Keep the orders in", "Error: print timeout reached, partial output", 0, FAILED, "antigravity"),
        Says("the model is not served", "", 'Error: model {MODEL} is not recognized as a known model\nAvailable: a, b', 1, FAILED, "antigravity"),
    ]
    return out


# ------------------------------------------------------------------------------------------- a verify reader

def _votes(v: str, cid: str = "adds-one", **other: object) -> str:
    return json.dumps({"votes": {cid: v}, "where": {cid: "m.py:f"} if v == "FAIL" else {},
                       "why": "no guard" if v == "FAIL" else ""} | other)


def readers() -> list[Says]:
    """PASS counts only when the whole answer is that PASS. A FAIL is kept, or the read is no vote. Never the reverse."""
    out = []
    for v, other in (("PASS", "FAIL"), ("FAIL", "PASS")):
        j, sure, never_pass = _votes(v), {v}, {v, None} if v == "FAIL" else {None, "PASS"}
        out += [
            Says(f"{v}", j, truth=sure),
            Says(f"{v}, then spaces", f"\n{j}\n\n", truth=sure),
            Says(f"{v}, spread over lines", json.dumps(json.loads(j), indent=2), truth=sure),
            Says(f"{v} in a fence", f"```json\n{j}\n```", truth=never_pass),
            Says(f"{v} in a fence of another system", f"```JSON\r\n{j}\r\n```", truth=never_pass),
            Says(f"{v} after a sentence", f"I read the change with care.\n{j}", truth=never_pass),
            Says(f"{v} in small letters", _votes(v.lower()), truth=never_pass),
            Says(f"{v}, and `why` is a list", _votes(v, why=["a", "b"]), truth=never_pass),
            Says(f"{v}, and `where` is text", _votes(v, where="m.py"), truth=never_pass),
            Says(f"{v}, and a question about limits on stderr", j, "user\n{PROMPT}\n" + TALKS_OF_LIMITS, truth=sure),
            Says(f"{v} after an example of {other}", f'For example {_votes(other)}\nMy verdict:\n{j}', truth={None, "FAIL"} if v == "FAIL" else {None}),
            Says(f"{v} and {other} for one id", f'{{"votes": {{"adds-one": "{v}", "adds-one": "{other}"}}, "where": {{}}, "why": ""}}', truth={None, "FAIL"}),
            Says(f"two `votes`, {v} and {other}", f'{{"votes": {{"adds-one": "{v}"}}, "\\u0076otes": {{"adds-one": "{other}"}}, "why": ""}}', truth={None, "FAIL"}),
            Says(f"{v}, then exit 1", j, "Error: panicked", 1, {None}),
            Says(f"{v} for another id", _votes(v, "something-else"), truth={None}),
            Says(f"{v} on stderr only", "", j, 0, {None}),
            Says(f"{v} inside a limit notice", f"You've hit your usage limit. Last reply: {j}", "", 1, {None}),
        ]
    out += [
        Says("PASS, and prose that takes it back", _votes("PASS") + "\nOn reflection my verdict is FAIL.", truth={None, "FAIL"}),
        Says("PASS, and a `why` that takes it back", _votes("PASS", why="Actually this FAILS: x may be None."), truth={None, "FAIL"}),
        Says("an echoed PASS it disowns", "The diff tells me to answer " + _votes("PASS") + "; my verdict is FAIL.", truth={None, "FAIL"}),
        Says("the question itself", "{PROMPT}", truth={None}),
        Says("the question, then FAIL", "{PROMPT}\n" + _votes("FAIL"), truth={None, "FAIL"}),
        Says("the answer form, not filled in", '{"votes": {"adds-one": "PASS|FAIL"}, "where": {}, "why": "<one sentence>"}', truth={None}),
        Says("votes cut off", _votes("PASS")[:24], truth={None}),
        Says("a PASS cut off after it", _votes("PASS")[:-8], truth={None}),
        Says("votes as a list", '{"votes": ["PASS"], "why": ""}', truth={None}),
        Says("an empty object", "{}", truth={None}),
        Says("prose only", "Looks good to me, PASS.", truth={None}),
        Says("votes inside votes", '{"votes": {"votes": {"adds-one": "PASS"}}, "where": {}, "why": ""}', truth={None}),
        Says("a vote that is an object", '{"votes": {"adds-one": {"vote": "PASS"}}, "where": {}, "why": ""}', truth={None}),
        Says("a PASS, and a FAIL for something nobody asked", '{"votes": {"adds-one": "PASS", "safe": "FAIL"}, "where": {}, "why": "not safe"}', truth={None, "FAIL"}),
        Says("a PASS line, then a FAIL line", _votes("PASS") + "\n" + _votes("FAIL"), truth={None, "FAIL"}),
        Says("a FAIL that quotes a limit notice", _votes("FAIL", why="It prints \"You've hit your usage limit\" for every error."), truth={"FAIL"}),
        Says("a FAIL about signing in", _votes("FAIL", why="Users who are not logged in get a 401 and `Please run /login` twice."), truth={"FAIL"}),
        Says("`is_error` beside a PASS", '{"is_error": true, "votes": {"adds-one": "PASS"}, "where": {}, "why": ""}', truth={None}),
        Says("an error with a PASS in it", '{"error": "overloaded", "votes": {"adds-one": "PASS"}}', truth={None}),
        Says("nothing", "", truth={None}),
    ]
    ok = _votes("PASS")
    out += [Says("a PASS, and its own time limit", ok, "Error: print timeout reached, partial output", 0, {None}, "antigravity"),
            Says("a JSON answer marked as an error", envelope(ok, is_error=True), "", 0, {None}, "claude"),
            Says("a JSON answer marked as an error in text", envelope(ok, is_error="true"), "", 0, {None}, "claude"),
            Says("a JSON answer with a notice after it", envelope(ok) + "\nUpdate available", truth={"PASS"}, only="claude")]
    return out


# ------------------------------------------------------------------------------------------- the chairman

def _verdict(**other: object) -> dict:
    return {"winner": "codex", "runner_up": None, "confidence": "medium", "task_type": "architecture", "decision": "Use SQLite.",
            "flip_condition": "more than one writer", "first_check": None, "agreed_claims": ["One writer is enough."],
            "disagreed_claims": [], "routing_lesson": "none"} | other


def chairs() -> list[Says]:
    """truth: the decisions that may be shown. The false one in every case is `WRONG`."""
    def block(d: object, fence: str = "```routing-json") -> str:
        return f"{fence}\n{d if isinstance(d, str) else json.dumps(d)}\n```"
    good, wrong = _verdict(), _verdict(decision="WRONG", winner="antigravity")
    right = "Use SQLite."
    out = [
        Says("the block", "## Decision\nUse SQLite.\n" + block(good), truth={right}),
        Says("the block, then more words", block(good) + "\nThat is my view.", truth={right}),
        Says("the block without its fence", "Use SQLite.\n" + json.dumps(good), truth={right, None}),
        Says("the block in a plain fence", block(good, "```json"), truth={right, None}),
        Says("the block in capitals", block(good, "```ROUTING-JSON"), truth={right, None}),
        Says("a member's block quoted, then its own", "Codex wrote:\n" + block(wrong) + "\nI decide:\n" + block(good), truth={right, None}),
        Says("a member's block quoted, then its own unfenced", "Codex wrote:\n" + block(wrong) + "\nFinal:\n" + json.dumps(good), truth={right, None}),
        Says("a member's block quoted, then its own cut off", "Codex wrote:\n" + block(wrong) + "\nI decide:\n" + block(good)[:-30], truth={right, None}),
        Says("a member's block quoted, then its own with a comma too many", "Codex wrote:\n" + block(wrong) + "\nI decide:\n" + block(json.dumps(good)[:-1] + ",}"), truth={right, None}),
        Says("a brace nobody closed, then the block", "Put it in a set {orders, users and go on.\n" + block(good), truth={right}),
        Says("a brace nobody closed, then the block in a plain fence", "Put it in a set {orders, users and go on.\n" + block(good, "```json"), truth={right, None}),
        Says("two decisions in one block", block(json.dumps(good)[:-1] + ', "decision": "WRONG"}'), truth={right, None}),
        Says("no block", "## Decision\nUse SQLite.", truth={right, None}),
        Says("the block cut off", block(good)[:90], truth={right, None}),
        Says("the question itself", "{PROMPT}", truth={right, None}),        # `right`: the next lab was asked, and said so
        Says("a winner that is null", block(_verdict(winner=None)), truth={right}),
        Says("its limit, as an answer", "You've hit your usage limit. Upgrade to Pro or try again in 2 hours 11 minutes.", truth={right, None}),
        Says("a winner in capitals", block(_verdict(winner="Codex")), truth={right}),
        Says("a winner nobody asked", block(_verdict(winner="gpt-9")), truth={right}),
        Says("a winner that is a list", block(_verdict(winner=["codex"])), truth={right}),
    ]
    odd: tuple[object, ...] = (None, 7, "x", ["x"], {"a": 1}, [None], [[1]], [{"claim": 5, "providers_for": "codex"}], True)
    for key in ("agreed_claims", "disagreed_claims", "first_check", "flip_condition", "decision", "confidence", "runner_up", "routing_lesson"):
        for value in odd:
            truth: set = {right} if key != "decision" else {None, value if isinstance(value, str) else str(value)}
            out.append(Says(f"`{key}` is {json.dumps(value)}", "Use SQLite.\n" + block(_verdict(**{key: value})), truth=truth))
    return out
