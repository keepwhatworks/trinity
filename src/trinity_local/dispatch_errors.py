"""Provider dispatch error classification.

The Trinity v1.5 killer flow: when Claude (or whatever the user's harness is)
hits a rate limit, Trinity routes the next subtask to a different provider
seamlessly. To do that we need to recognize WHY a dispatch failed — not just
"it failed."

Each provider CLI has its own stderr shape on the same logical failure. This
module classifies the stderr text into a structured DispatchErrorKind so the
caller can decide:
  - rate_limited / billing_exceeded → try a different provider
  - auth_failed → surface to user; can't auto-recover
  - model_deprecated → fall back to a different model alias
  - timeout → maybe retry once, then escalate
  - unknown → bail with the raw stderr

No regexes-as-source-of-truth; the patterns are scoped to known-shape error
markers (HTTP status codes, billing keywords, specific CLI exit messages) so
we don't accidentally over-match.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class DispatchErrorKind(str, Enum):
    """Classified outcomes. The names map 1:1 to recovery strategies in
    `ask.run_ask` and the documentation Claude reads to decide whether to
    retry or escalate.
    """

    RATE_LIMITED = "rate_limited"
    BILLING_EXCEEDED = "billing_exceeded"
    AUTH_FAILED = "auth_failed"
    MODEL_NOT_FOUND = "model_not_found"
    TIMEOUT = "timeout"
    UNKNOWN = "unknown"


@dataclass
class DispatchFailure:
    """A classified dispatch failure. `retry_with_other_provider` tells the
    caller whether automatic provider-fallback is sensible for this failure.
    """

    kind: DispatchErrorKind
    provider: str
    raw_stderr_excerpt: str
    retry_with_other_provider: bool
    # When the CLI states when the wall lifts ("try again at 4:12 AM"), keep
    # it verbatim. A user told "quota exhausted until 4:12 AM" can plan; one
    # told "member failed" reads it as a Trinity bug.
    retry_after: str | None = None
    # The model the CLI named as unreachable, when it names one. Lets a caller
    # say "gpt-6-astra is not on your plan yet" instead of echoing raw stderr.
    unavailable_model: str | None = None

    def to_dict(self) -> dict:
        out = {
            "kind": self.kind.value,
            "provider": self.provider,
            "retry_with_other_provider": self.retry_with_other_provider,
            "excerpt": self.raw_stderr_excerpt[:200],
        }
        if self.retry_after:
            out["retry_after"] = self.retry_after
        if self.unavailable_model:
            out["unavailable_model"] = self.unavailable_model
        return out


# Pattern markers — case-insensitive substring matches. Ordered by recovery
# strategy specificity so multi-cause stderr (rare) classifies to the most
# actionable kind.
_PATTERNS_RATE_LIMITED = (
    "rate limit",
    "rate-limit",
    "ratelimit",
    "too many requests",
    "429 ",  # HTTP status — trailing space stops accidental match in "4290..."
    "429,",
    "request limit",
    "throttle",
    # CAPTURED, not imagined. Until 2026-09-02 this tuple held only
    # "usage limit reached" -- a phrasing no CLI emits. The string codex
    # actually prints, observed twice on 2026-08-30 and 2026-08-31, is
    # "You've hit your usage limit. Upgrade to Pro (...) or try again at
    # 4:12 AM." It matched NOTHING here, so a real quota wall classified as
    # UNKNOWN with retry_with_other_provider=False -- the one classification
    # that tells the caller not to try anyone else. "usage limit" subsumes
    # both phrasings; the marker stays narrow because this function only
    # ever sees text from a FAILED dispatch.
    "usage limit",
    "purchase more credits",
    # Claude Code's wall: "You've hit your session limit · resets 2:10pm".
    # Captured 2026-09-18. Without it a session-limit banner was marked failed
    # but never tripped the breaker, so the next council paid for it again.
    "hit your session limit",
    # agy's wall, captured 2026-11-11: "error: Individual quota reached. Please upgrade your
    # subscription to increase your limits. Resets in 45h2m39s." It matched only through the
    # `"error_code":429,` inside the AGY_ERROR JSON line that follows it, so a reworded JSON
    # line would have dropped it to UNKNOWN.
    "quota reached",
)

_PATTERNS_BILLING = (
    "billing",
    "out of credits",
    # CAPTURED 2026-09-25 from 34 banked councils: claude prints "You're out of
    # usage credits. Switch to another model, or manage usage credits at ...".
    # "out of credits" does not match it -- "usage" sits between the words -- so
    # a claude credit wall classified as UNKNOWN even on the stderr path.
    "out of usage credits",
    "credit balance",
    "insufficient_quota",
    "quota exceeded",
    "payment required",
    "402 ",
    "402,",
    "subscription expired",
)

_PATTERNS_AUTH = (
    "401 ",
    "401,",
    "unauthorized",
    "invalid api key",
    "invalid_api_key",  # snake_case variant — common in SDK error codes
    "invalid token",
    "authentication failed",
    "auth failed",
    "not authenticated",
    # agy signed out and spawned without a terminal (captured 2026-11-15): "not logged in and no
    # controlling terminal". Without this it read as UNKNOWN, not a sign-in to fix.
    "not logged in",
    "please log in",
    "session expired",
)

_PATTERNS_MODEL_NOT_FOUND = (
    "model not found",
    "model_not_found",
    "unknown model",
    "model does not exist",
    "no such model",
    "model has been deprecated",
    # CAPTURED 2026-09-04, the day after GPT-6 Astra launched. codex says
    # "The 'gpt-6-astra' model is not supported when using Codex with a
    # ChatGPT account." for a model the account cannot reach YET -- staged
    # rollouts mean this is the normal state for days after any launch.
    # It matched nothing here, so it classified as UNKNOWN: an opaque failure
    # in the exact week every user is typing a new model name. Same shape as
    # the quota banner (res_121 era): patterns written from imagination
    # rather than from a captured sample.
    "model is not supported",
    "is not supported when using",
)

_PATTERNS_TIMEOUT = (
    "timed out after",
    "timeout",
    "deadline exceeded",
    "request canceled",
)


# "try again at 4:12 AM" / "try again at 09:22" — the reset time codex states.
# The capture stops at the meridiem so the sentence's own full stop stays out
# of the value ("try again at 4:12 AM." -> "4:12 AM", not "4:12 AM.").
# Claude says "resets 2:10pm" and agy a duration, "Resets in 45h2m39s"; codex puts a date first when it is far off.
_RETRY_AT = re.compile(r"(?:try again at|resets(?: at)?)\s+((?:[A-Z][a-z]{2,8} \d{1,2}(?:st|nd|rd|th)?,? (?:\d{4},? )?)?"
                       r"[0-9]{1,2}:[0-9]{2}\s*(?:[AaPp]\.?[Mm])?|in\s+(?:\d+[dhms])+)", re.I)


_UNAVAILABLE_MODEL = re.compile(r"[\"']([A-Za-z0-9][\w.\-]{2,60})[\"']\s+model is not supported")


def parse_unavailable_model(stderr: str | None) -> str | None:
    """The model name the CLI said it could not use, or None.

    Staged rollouts make "this model exists but not for you yet" the normal
    state for days after a launch. Naming it turns an opaque refusal into an
    answerable question: wait for the rollout, or point the provider at a
    model the plan already has.
    """
    if not stderr:
        return None
    m = _UNAVAILABLE_MODEL.search(stderr)
    return m.group(1) if m else None


def parse_retry_after(stderr: str | None) -> str | None:
    """The reset time the CLI stated, verbatim, or None when it stated none.

    Deliberately returns the CLI's own string rather than a parsed datetime:
    the banner carries no date or timezone, so anything richer would be a
    guess presented as a fact.
    """
    if not stderr:
        return None
    m = _RETRY_AT.search(last_lines(stderr))
    return m.group(1).strip() if m else None


def classify_dispatch_failure(
    *,
    provider: str,
    returncode: int,
    stderr: str,
    timed_out: bool = False,
) -> DispatchFailure:
    """Classify a provider dispatch failure. Returns DispatchFailure even on
    success-returncode-but-non-empty-stderr — caller decides what to do with
    UNKNOWN if returncode is 0.

    Args:
        provider: name from config (claude / codex / antigravity / ollama / mlx)
        returncode: subprocess exit code
        stderr: captured stderr text from the CLI
        timed_out: True if the caller hit our wall-clock timeout (we don't
            see CLI stderr in that case)

    Strategy: prefer the most-actionable classification when multiple
    patterns match — rate-limit > billing > auth > model > timeout.
    """
    haystack = (stderr or "").lower()
    last = last_lines(haystack)

    # Trinity's own timeout quotes what the CLI had said so far: a cut-off answer about rate limits is no limit.
    if timed_out or haystack.startswith("timed out after"):
        return DispatchFailure(
            kind=DispatchErrorKind.TIMEOUT,
            provider=provider,
            raw_stderr_excerpt=stderr,
            retry_with_other_provider=True,
        )

    if _matches_any(last, _PATTERNS_RATE_LIMITED):
        return DispatchFailure(
            kind=DispatchErrorKind.RATE_LIMITED,
            provider=provider,
            raw_stderr_excerpt=stderr,
            retry_with_other_provider=True,
            retry_after=parse_retry_after(stderr),
        )

    if _matches_any(last, _PATTERNS_BILLING):
        return DispatchFailure(
            kind=DispatchErrorKind.BILLING_EXCEEDED,
            provider=provider,
            raw_stderr_excerpt=stderr,
            retry_with_other_provider=True,
            retry_after=parse_retry_after(stderr),
        )

    if _matches_any(haystack, _PATTERNS_AUTH):
        return DispatchFailure(
            kind=DispatchErrorKind.AUTH_FAILED,
            provider=provider,
            raw_stderr_excerpt=stderr,
            # Auth failure on one provider doesn't tell you anything about
            # the others; retry with a different provider is sensible.
            retry_with_other_provider=True,
        )

    if _matches_any(haystack, _PATTERNS_MODEL_NOT_FOUND):
        return DispatchFailure(
            kind=DispatchErrorKind.MODEL_NOT_FOUND,
            provider=provider,
            raw_stderr_excerpt=stderr,
            # A model alias is a CONFIG fact, not a transient one, and no other
            # provider can answer for this one's misconfiguration. The operator
            # fixes the alias. In a council the other members still answer --
            # one member's bad model is recorded in failed_members and does not
            # stop the run.
            retry_with_other_provider=False,
            unavailable_model=parse_unavailable_model(stderr),
        )

    if _matches_any(haystack, _PATTERNS_TIMEOUT):
        return DispatchFailure(
            kind=DispatchErrorKind.TIMEOUT,
            provider=provider,
            raw_stderr_excerpt=stderr,
            retry_with_other_provider=True,
        )

    return DispatchFailure(
        kind=DispatchErrorKind.UNKNOWN,
        provider=provider,
        raw_stderr_excerpt=stderr,
        # Don't auto-retry on unknown failures — could be a content-policy
        # rejection, a deterministic bug in the CLI, etc. Surface to the
        # operator. Caller can override if they're confident.
        retry_with_other_provider=False,
    )


_LAST_LINES = 12


_ERROR_LINE = re.compile(r"\W{0,3}(?:api |fatal )?error\b|fatal\b", re.I)


def last_lines(text: str | None) -> str:
    """What a CLI said stopped it, from the end of what it printed.

    A usage limit parks the lab for 45 minutes, so only the end of a long stderr counts: Codex prints its whole
    session there, and a file it read that says "rate limit" is not a limit. When the CLI marks its errors, only
    those lines and what follows the last one count: `workdir: /project/billing` above `ERROR: invalid API key` is
    no unpaid bill. A line that is itself a usage limit counts though a dozen lines of cleanup, or a marked error, come after it."""
    lines = [line for line in (text or "").splitlines() if line.strip()]
    end = lines[-_LAST_LINES:]
    marked = [i for i, line in enumerate(end) if _ERROR_LINE.match(line)]
    if marked:
        end = [end[i] for i in marked] + end[marked[-1] + 1:]
    walls = [line for line in lines[-4 * _LAST_LINES:] if line not in end and not line[0].isspace() and quota_banner_kind(line)]
    return "\n".join(walls + end)


def _matches_any(haystack: str, patterns: tuple[str, ...]) -> bool:
    return any(p in haystack for p in patterns)


# ---------------------------------------------------------------------------
# A usage wall returned AS THE ANSWER.
#
# `claude -p` does not fail when it is out of credits: it exits 0 and prints the
# banner on stdout, where it is indistinguishable from a 145-character answer.
# Everything above only ever sees FAILED dispatches, so a banner that arrived as
# content bypassed the breaker, the degraded-council flag and the routing guard.
# Measured 2026-09-25: 34 banked councils carried one, 0 recorded the member as
# failed, and the chairman scored the banner as a weak answer.
#
# This matcher is deliberately NARROWER than the stderr patterns. "rate limit"
# is a safe marker in the stderr of a dispatch that already failed; in an answer
# it is a topic. Only phrasings captured from real CLI walls count, and only in
# short text -- the conjunction core_gate.looks_like_provider_error uses.
#
# And only where the text BEGINS with it: "A banner such as You've hit your usage limit is not an answer" is a
# review of this file. All 36 banners in the council records begin so (counted 2026-12-26). A quotation mark in
# front makes it a quotation: `"Individual quota reached" is the message to look for` is an answer.
_SAID_TO_YOU = (
    # claude, 34 captured
    (r"you(?:'re| are) out of (?:usage |extra )?credits", DispatchErrorKind.BILLING_EXCEEDED),
    # codex 2026-08-30; claude code 2026-09-18
    (r"you(?:'ve| have) (?:hit|reached) your (?:\w+ )?(?:usage|session|weekly|rate|message) limit", DispatchErrorKind.RATE_LIMITED),
)
# These are also topics ("Rate limit exceeded is the right error here"), so the sentence has to end with them.
_SAID_AS_A_FACT = (
    (r"individual quota reached", DispatchErrorKind.RATE_LIMITED),         # agy, 2026-11-11
    (r"(?:usage|rate|session) limit (?:exceeded|reached)|quota exceeded|too many requests", DispatchErrorKind.RATE_LIMITED),
    (r"(?:your )?credit balance is too low", DispatchErrorKind.BILLING_EXCEEDED),
)
_BANNER_MAX_CHARS = 400
_BANNER_LEAD = re.compile(r"^[^\w\"'`\u201c\u2018]*(?:(?:api |fatal )?error\W+|(?:claude|codex|agy|gemini)\W+|[45]\d\d\W+)*")
_FOR = r"(?: for (?:this|your|the) (?:model|account|plan|project))?"
_SENTENCE_END = r"\s*(?:$|[.!:;(\u00b7|\u2014-]|,\s*(?:please|try|retry|wait|slow|resets?|upgrade)\b)"


def quota_banner_kind(answer: str | None) -> "DispatchErrorKind | None":
    """The kind of usage wall `answer` IS, or None if it is an answer.

    Beginning with a captured banner, AND short or with the sentence over right after it. Length alone is not
    suspicious (a terse answer is legitimate) and a phrase alone is not either (an answer can quote a banner).
    """
    said = (answer or "").lower().replace("\u2019", "'")
    lines = [" ".join(line.split()) for line in said.splitlines() if line.strip()]
    while lines and lines[0].startswith("warning:"):       # the CLI's own notice, printed before the wall
        lines.pop(0)
    short = len(" ".join(lines)) < _BANNER_MAX_CHARS
    for t in {" ".join(lines), " \u00b7 ".join(lines)}:       # a line that ends ends the sentence, or is only wrapped
        t = _BANNER_LEAD.sub("", t)
        for phrases, over in ((_SAID_TO_YOU, "" if short else _SENTENCE_END), (_SAID_AS_A_FACT, _SENTENCE_END if short else None)):
            for phrase, kind in phrases if over is not None else ():
                if re.match(f"(?:{phrase}){_FOR}{over}", t):
                    return kind
    return None


# ---------------------------------------------------------------------------
# A headless TOOL DENIAL returned as success.
#
# `agy -p` reaches for a tool whenever a prompt mentions a file. Headless mode
# cannot prompt for the permission, so the tool is auto-denied, stdout comes back
# EMPTY, the reason goes to stderr, and the CLI exits 0. council_runner then read
# `stdout or stderr` and recorded the denial AS GEMINI'S ANSWER. Measured
# 2026-09-28: 32 member answers in banked councils were this string, all exit 0,
# none marked failed; 8 of 11 councils on 2026-09-27 lost Gemini this way.
#
# Captured phrasing only, and only when stdout is empty -- a real answer that
# quotes this message is still an answer.
_HEADLESS_DENIAL = ("no output produced", "headless mode cannot prompt")


def headless_tool_denial(stdout: str | None, stderr: str | None) -> bool:
    """True when the CLI produced no answer because a tool was auto-denied."""
    if (stdout or "").strip():
        return False
    t = " ".join((stderr or "").lower().split())
    return all(marker in t for marker in _HEADLESS_DENIAL)


def print_timeout(stderr: str | None) -> bool:
    """True when agy says its answer is only what it had when its own print timeout ran out."""
    t = (stderr or "").lower()
    return "print timeout" in t and "partial output" in t
