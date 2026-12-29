"""Which providers have hit a usage wall, for the life of this process.

WHY THIS EXISTS. Provider quota exhaustion killed three measurement runs in one
week (res_081, res_098, res_112) and each time the loop kept dispatching into a
wall it had already hit. The experiment harness grew a circuit breaker; the
PRODUCT never did. A user on a subscription hits the identical wall, and today
every council re-dispatches to the exhausted provider and reports "member
failed" with a raw stderr excerpt — which reads as a Trinity bug rather than as
"you are out of quota until 4:12 AM".

SCOPE IS THE PROCESS, DELIBERATELY. A CLI council is one-shot, so this changes
nothing there; the long-lived `--mcp` server is where several councils share a
process and where re-dispatching into a known wall actually costs something.
Nothing is persisted: a reset time is short-lived, and a stale skip written to
disk would silently drop a provider that had already recovered.

THE SKIP IS NEVER SILENT. Trinity's recurring defect is a green over degenerate
data, and "quietly consulted two of three models" is that same shape. Every
caller that skips MUST surface the reason; `council_runner` records it in
`metadata.failed_members` + the member failure payload, and `status` prints it.
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

# How long a provider stays marked when the CLI did not state a reset time.
# Conservative on purpose: too long silently drops a recovered provider, and the
# cost of being wrong the other way is one wasted dispatch.
_BLIND_TTL = timedelta(minutes=45)


@dataclass(frozen=True)
class Exhaustion:
    provider: str
    marked_at: datetime
    retry_after: str | None  # the CLI's own words, e.g. "4:12 AM"; None if unstated
    kind: str                # the DispatchErrorKind that caused it
    asked_as: str = ""       # what `_asked_as` said then

    def describe(self) -> str:
        when = self.retry_after or ""
        return f"{self.provider}: usage limit reached" + (f", resets {when}" if when.startswith("in ") else
                                                          f" until {when}" if when else "")


_LOCK = threading.Lock()
_STATE: dict[str, Exhaustion] = {}


def mark_exhausted(provider: str, *, kind: str, retry_after: str | None = None,
                   now: datetime | None = None) -> Exhaustion:
    """Record that `provider` reported a usage wall. Idempotent per provider."""
    entry = Exhaustion(provider=provider, marked_at=now or datetime.now().astimezone(),
                       retry_after=retry_after, kind=kind, asked_as=_asked_as(provider))
    with _LOCK:
        _STATE[provider] = entry
    return entry


def usage_wall(provider: str, stdout: str | None, stderr: str | None, returncode: int | None = None) -> Exhaustion | None:
    """Record and return the usage limit a failed run reported, printed as its answer or on stderr; None when it
    failed on something else. The one place a wall is noticed: council members and chairs both ask here."""
    from .dispatch_errors import DispatchErrorKind, classify_dispatch_failure, crashed, parse_retry_after, quota_banner_kind
    if crashed(returncode, stderr):
        return None
    kind, words = quota_banner_kind(stdout), stdout or ""
    if kind is None:
        words = stderr or ""
        kind = classify_dispatch_failure(provider=provider, stderr=words).kind
    if kind not in (DispatchErrorKind.RATE_LIMITED, DispatchErrorKind.BILLING_EXCEEDED):
        return None
    return mark_exhausted(provider, kind=kind.value, retry_after=parse_retry_after(words))


def _skip_for(entry: Exhaustion) -> timedelta:
    """The blind TTL, or less when the CLI said the limit lifts sooner. Never more: the banner carries no date or
    timezone, so a time read wrong must not park a lab for a day; asking once too often costs one banner."""
    said = (entry.retry_after or "").strip().lower()
    if said.startswith("in "):
        units = {"d": "days", "h": "hours", "m": "minutes", "s": "seconds"}
        try:
            return min(_BLIND_TTL, timedelta(**{units[u]: int(n) for n, u in re.findall(r"(?<!\d)(\d+)([dhms])", said)}))
        except (OverflowError, ValueError):     # longer than a calendar holds: it stopped every council, not this lab alone
            return _BLIND_TTL
    clock = re.fullmatch(r"(\d{1,2}):(\d{2})\s*(?:([ap])\.?m)?", said)
    if not clock:
        return _BLIND_TTL
    hour, minute = int(clock[1]) % (12 if clock[3] else 24) + (12 if clock[3] == "p" else 0), int(clock[2])
    if minute > 59:
        return _BLIND_TTL
    lifts = entry.marked_at.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if lifts + timedelta(minutes=1) <= entry.marked_at:         # in this very minute it is now, not tomorrow
        lifts += timedelta(days=1)
    return min(_BLIND_TTL, lifts + timedelta(minutes=1) - entry.marked_at)


def _asked_as(provider: str) -> str:
    """The account, and the settings as they stood: with others, written or taken away, another model or program is worth
    asking again."""
    from .config import config_path
    try:
        return f"{_account(provider)} {config_path().stat().st_mtime_ns}"
    except OSError:
        return _account(provider)


def _account(provider: str) -> str:
    """A text that is another one after a sign-in to another account, since a limit is an account's: the account in Claude's
    own settings, and the time of another lab's sign-in file. One that is only renewed costs a question to a lab at its limit."""
    from .utils import codex_home
    home = Path.home()
    try:
        if provider == "claude":
            signed_in = json.loads((home / ".claude.json").read_text(encoding="utf-8")).get("oauthAccount") or {}
            return str(signed_in.get("accountUuid"))
        return str({"codex": codex_home() / "auth.json",
                    "antigravity": home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"}[provider].stat().st_mtime_ns)
    except (OSError, ValueError, KeyError, AttributeError):
        return ""


def is_exhausted(provider: str, *, now: datetime | None = None) -> bool:
    """True while `provider` should be skipped."""
    now = now or datetime.now().astimezone()
    with _LOCK:
        entry = _STATE.get(provider)
        if entry is None:
            return False
        if now - entry.marked_at >= _skip_for(entry) or entry.asked_as != _asked_as(provider):
            del _STATE[provider]
            return False
        return True


def exhausted(*, now: datetime | None = None) -> dict[str, Exhaustion]:
    """Every currently-skipped provider. Expired entries are dropped first, so
    a caller never renders a wall that has already lifted."""
    now = now or datetime.now().astimezone()
    for name in list(_STATE):
        is_exhausted(name, now=now)
    with _LOCK:
        return dict(_STATE)


def limit_lifted(entry: Exhaustion) -> None:
    """The provider answered a call that began after `entry` was recorded. One recorded during that call stands."""
    with _LOCK:
        if _STATE.get(entry.provider) is entry:
            del _STATE[entry.provider]


def clear(provider: str | None = None) -> None:
    """Forget one provider or all of them. Used by tests and by an explicit
    user retry; never called automatically, because an automatic clear would
    re-dispatch into the wall this module exists to avoid."""
    with _LOCK:
        if provider is None:
            _STATE.clear()
        else:
            _STATE.pop(provider, None)
