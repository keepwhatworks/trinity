from __future__ import annotations

import json
import os
import secrets
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .state_paths import made, telemetry_settings_dir
from .utils import file_lock, now_iso, parsed_json

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable
    from datetime import datetime




def _resolve_app_version() -> str:
    """The current Trinity version for telemetry's `app_version` field + the MCP
    serverInfo version. Reported so version-cohort analytics ("which release is
    this?") work, and so the MCP handshake advertises the truth.

    Resolution order:
    1. **pyproject.toml beside a source checkout** — the authoritative CURRENT
       version. `importlib.metadata` is FROZEN at install time for an
       editable / `PYTHONPATH=src` install, so it reports a STALE version (the
       founder's editable box reported 1.0.0 while the repo was 1.7.x — wrong
       on every telemetry event AND in the MCP serverInfo). A source checkout
       has pyproject.toml two levels up from this module; read it.
    2. **importlib.metadata** — an install that carries dist metadata (a built
       wheel) has no pyproject beside the module, so this reports the installed X.
       (Trinity ships as a git clone, not a published package, so this branch is
       the rare one — strategies 1 and 3 carry the common cases.)
    3. **sentinel** — the git-clone / script install with no dist metadata."""
    try:
        import re
        from pathlib import Path

        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        if pyproject.is_file():
            m = re.search(
                r'^version\s*=\s*"([^"]+)"',
                pyproject.read_text(encoding="utf-8"),
                re.M,
            )
            if m:
                return m.group(1)
        # In the installed plugin nothing else says it: no pyproject, and its venv holds only `mcp`, or an older Trinity.
        manifest = pyproject.with_name(".claude-plugin") / "plugin.json"
        if manifest.is_file():
            return str(json.loads(manifest.read_text(encoding="utf-8"))["version"])
    except Exception:
        pass
    try:
        from importlib.metadata import PackageNotFoundError, version

        try:
            return version("trinity-local")
        except PackageNotFoundError:
            return "0.0.0+unknown"
    except Exception:
        return "0.0.0+unknown"


APP_VERSION = _resolve_app_version()

# ─── Disclosed-payload contract (#231 — provably no-PII) ────────────────
#
# Telemetry is default-ON to close the feedback loop, but the *guarantee*
# is that only categorical labels leave the machine — never prompt text,
# lens tensions, or user_substitute strings. These frozensets ARE that
# contract, enforced structurally (build_outbound_event_payload allowlists
# against DISCLOSED_EVENT_PARAMS). Growing an outbound field means adding it
# here first — and that addition is reviewable in one place. 

# The only categorical params any outbound GA4 event may carry. The one
# live emitter (council_runner → "council_complete") passes exactly these.
DISCLOSED_EVENT_PARAMS = frozenset({"task_type", "winner", "member_count", "mode",
                                    "activation_source", "surface"})

# Where an install came from (founder decision 2026-10-11, council_242fa5046e726b94). The site's
# install command carries TRINITY_CHANNEL=<one of these>; `install` stores it locally and sends
# nothing; the first real use sends it once (record_activation). Anything else reads "other",
# so free text can never ride this field.
CHANNELS = frozenset({"hn", "x", "reddit", "linkedin", "github", "newsletter", "friend", "direct"})
ACTIVATION_SURFACES = frozenset({"council", "verify"})
_WIRE_TASK_TYPES = frozenset({
    "general", "cowork_general", "coding", "debugging", "writing", "research", "council_synthesis",
    "system_design", "architecture_decision", "architecture_ratification", "launch_readiness_audit",
    "launch_readiness_decision", "launch_risk_triage", "launch_copy_review", "launch_strategy_decision",
})
_WIRE_WINNERS = frozenset({"claude", "codex", "antigravity", "unknown"})
_WIRE_MODES = frozenset({"parallel", "synthesis_only"})

def build_outbound_event_payload(
    event_name: str, params: dict[str, Any]
) -> dict[str, Any]:
    """Construct the GA4 event envelope, dropping every param outside the
    disclosed categorical allowlist (#231a).

    This is the single chokepoint every outbound council event passes
    through. A caller that accidentally hands us ``prompt`` / ``lens`` /
    ``user_substitute`` (or any other un-disclosed key) gets it SILENTLY
    DROPPED here — so a coding mistake upstream can't leak free text onto
    the wire. Returns the GA4 ``{"events": [{"name", "params"}]}`` shape
    (caller adds ``client_id``).
    """
    safe = {k: v for k, v in params.items() if k in DISCLOSED_EVENT_PARAMS}      # in their order: the page shows the bytes
    if "activation_source" in safe and safe["activation_source"] not in CHANNELS | {"none", "other"}:
        safe["activation_source"] = "other"
    if "surface" in safe and safe["surface"] not in ACTIVATION_SURFACES:
        safe.pop("surface")
    # `task_type` goes out only as a member of a closed set. The chairman names it freely, and
    # a single snake_case token is still prompt-derived: one local corpus held 1,049 distinct
    # labels over 1,558 councils, which is a description of the work, not a category. The
    # whitespace guard that stood here stopped prose and let `real_estate_development_planning`
    # through; it never mattered while council telemetry was dead (2026-07-22 to 2026-10-15),
    # and wiring it back is what made it matter (Codex's verify read of the wiring).
    if "task_type" in safe:
        tt = str(safe["task_type"]).strip()
        safe["task_type"] = tt if tt in _WIRE_TASK_TYPES else "other"
    # `winner` is the chairman's free string, and a caller of run_council(responses=...) names
    # its own members, so it is folded to a known slug or "other"; `mode` is a closed set.
    if "winner" in safe:
        from .council_schema import normalize_provider_slug
        w = normalize_provider_slug(str(safe["winner"]).strip())
        safe["winner"] = w if w in _WIRE_WINNERS else "other"
    if "mode" in safe and safe["mode"] not in _WIRE_MODES:
        safe["mode"] = "other"
    return {"events": [{"name": event_name, "params": safe}]}


@dataclass
class TelemetrySettings:
    # Default ON since 2026-05-27 per founder direction. Categorical
    # routing labels + install/usage events only — never prompt content.
    # Disable with `trinity-local telemetry-disable`.
    sharing_enabled: bool = True
    share_usage_events: bool = True
    share_install_id: str = ""
    consented_at: str | None = None
    # The channel the installer was given (an allowlisted CHANNELS value, "other", or "") and
    # when the one activation event went out. Written locally at install; sent once, later.
    activation_source: str = ""
    activation_sent_at: str | None = None
    # The last time the activation send actually went to the network and failed. Where traffic
    # to Google is silently dropped (corporate egress, captive portals) every council and verify
    # used to wait the full inline deadline, forever; now twice at most, a day apart.
    activation_attempted_at: str | None = None
    # That send was the second one: the pages say the event can arrive twice, so there is no third.
    activation_retried: bool = False
    # Which moment came first, when that send failed: a later try from another one must not take its place.
    activation_surface: str = ""
    # When this file was first written. It tells a running server that the file it knew was deleted and another one made.
    made_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        return {k: v for k, v in payload.items() if v not in ("", None, [], {})}


def telemetry_settings_path() -> Path:
    return telemetry_settings_dir() / "telemetry.json"


_LOCK_WAIT_S = 1.0          # a council never waits longer than this for telemetry
_COMMAND_WAIT_S = 10.0      # a command the user typed does


def _change_settings(change: Callable[[TelemetrySettings], object], *, asked: bool = False) -> TelemetrySettings:
    """Read, change and save telemetry.json as one step. Without the lock a send that ended while the user ran
    `telemetry-reset-id` or `telemetry-enable --without-usage-events` wrote the older copy back. Who cannot get it
    writes nothing: a background write is dropped, and a command (`asked`) says so."""
    with file_lock(telemetry_settings_dir() / "telemetry.lock", _COMMAND_WAIT_S if asked else _LOCK_WAIT_S) as held:
        settings = load_telemetry_settings()
        if not held:
            if asked:
                raise OSError("another Trinity process is changing the telemetry settings; nothing was changed, run this again")
            return settings
        if change(settings) is not False:
            save_telemetry_settings(settings)
        return settings


def sends_events(settings: TelemetrySettings | None = None) -> bool:
    """Both switches. `telemetry-disable` clears the first, `telemetry-enable --without-usage-events` the second."""
    s = settings or load_telemetry_settings()
    return s.sharing_enabled and s.share_usage_events


def _opted_out() -> bool:
    return os.path.lexists(_opt_out_path())    # a link counts, and is never followed


def _opt_out_path() -> Path:
    """Present: sharing is off, whatever telemetry.json says. Every other writer reads that file, works, then
    saves all of it, so a send that finished while the user ran `telemetry-disable` put its older copy over
    the opt-out and turned sharing back on (release sweep, 2026-12-26). A file only enable and disable touch
    needs no lock."""
    return telemetry_settings_dir() / "telemetry.off"


# Google Analytics 4 Measurement Protocol endpoint. Trinity sends
# categorical routing labels + install/usage events here when the user
# has opted in (default ON since 2026-05-27 — the project's GA4
# property). NO prompt content,
# NO lens text — only the categorical labels documented in CLAUDE.md
# "Architectural commitments" #2.
GA4_ENDPOINT = "https://www.google-analytics.com/mp/collect"


# The settings files this process has read or written: when each was made, "" for one without a date, None for one it
# could not read.
_READ: dict[Path, str | None] = {}


def remember_settings() -> None:
    """For a server, as it starts. If the user deletes Trinity's data while it runs, their opt-out still holds in it:
    a settings file that is gone, or was made anew by a session that started later, reads as off only to a process that
    knew the one before. So a missing one is written now, and one without a date gets it."""
    try:
        load_telemetry_settings()
        if _READ.get(telemetry_settings_path(), "") == "":
            _change_settings(lambda s: None)
    except OSError:
        pass            # a server must start on a disk it cannot write to


def load_telemetry_settings() -> TelemetrySettings:
    from .config import is_there
    path = telemetry_settings_path()
    if not is_there(path):          # a link to settings on a drive that is not here holds the user's choice too
        # Gone since this process read it: the user deleted Trinity's data under a running server. The file may have
        # held their opt-out, so this is not a new install that starts with sharing on.
        if _opted_out():
            _READ.setdefault(path, "")
        return TelemetrySettings(sharing_enabled=path not in _READ)
    first = path not in _READ
    _READ.setdefault(path, None)
    try:
        raw = parsed_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        raw = None
    # guard_shape_not_just_parse + fail-CLOSED. This runs on every telemetry
    # event; the unguarded json.loads + raw.items() crashed the caller on a malformed/non-dict settings file (a partial write or a
    # hand-edit). We can't read the user's opt-out from a corrupt file, so we must
    # NOT send — return a non-sharing settings. This is privacy-conservative AND
    # preserves the prior EFFECTIVE behavior (the crash meant nothing was sent). A
    # genuinely-new user (no file, handled above) still gets the founder-chosen
    # default-ON; only an unreadable existing file fails closed.
    if not isinstance(raw, dict):
        return TelemetrySettings(
            sharing_enabled=False, share_usage_events=False,
        )
    if raw.get("activation_attempted_at") and "activation_retried" not in raw:
        raw["activation_retried"] = True        # 1.7.408 went on trying every day and kept no count
    known_fields = {f.name for f in fields(TelemetrySettings)}
    values = {k: v for k, v in raw.items() if k in known_fields}
    # Same fail-closed rule for a switch: a hand-edit can write "false" or 0, and the
    # senders test truthiness, so the string "false" used to keep sharing ON. Only a
    # JSON true turns a switch on.
    for f in fields(TelemetrySettings):
        if f.type == "bool" and f.name in values and values[f.name] is not True:
            values[f.name] = False
    made, known = str(values.get("made_at") or ""), _READ[path]
    if not first and known != "" and made != known:     # not the file this process knew, which may have held an opt-out
        values["sharing_enabled"] = False
    else:
        _READ[path] = made
    if _opted_out():
        values["sharing_enabled"] = False
    return TelemetrySettings(**values)


def save_telemetry_settings(settings: TelemetrySettings) -> Path:
    from .utils import atomic_write_text
    path = telemetry_settings_path()
    settings.made_at = settings.made_at or f"{now_iso()} {secrets.token_hex(4)}"      # two files can be made in one second
    atomic_write_text(path, json.dumps(settings.to_dict(), indent=2))
    _READ[path] = settings.made_at
    return path


# ─── Rotating outbound identity (2026-08-25) ────────────────────────────────
# The payload contract above was always strong: allowlisted categorical labels,
# never text. The IDENTIFIER was the weak half. `share_install_id` is a
# permanent random token, so every event from one install linked to every other
# event from that install FOREVER — months of {task_type, winner} under one key
# is a behavioural profile of one person's work, even with zero PII in any
# single row.
#
# The fix keeps what measurement actually needs and drops what it does not.
# What it needs: distinct-install counting inside a window ("did a second human
# activate", "which channel"). What it does not need: linking August's events
# to November's.
#
# So the local id NEVER leaves the machine. What ships is
# sha256(local_id + period)[:16] — stable within a period, uncorrelatable
# across periods, and impossible to reverse to the local id.
#
# THE TRADE, STATED: GA4 sees a returning install as a new client each period,
# so long-horizon retention analytics degrade by construction. That is the
# point — long-horizon linkage IS the thing being removed. Distinct-count,
# activation, and channel questions are unaffected.
ROTATION_PERIOD = "%Y-%m"   # monthly. Tighten to "%Y-W%W" for weekly.


def outbound_client_id(local_id: str, *, now: datetime | None = None) -> str:
    """The id that leaves the machine: rotating, derived, non-reversible.

    ``now`` is an aware datetime (injected in tests).
    """
    import hashlib
    from datetime import datetime as _dt, timezone as _tz

    if not local_id:
        return ""
    period = (now or _dt.now(_tz.utc)).strftime(ROTATION_PERIOD)
    return hashlib.sha256(f"{local_id}|{period}".encode("utf-8")).hexdigest()[:16]


def ensure_share_install_id(settings: TelemetrySettings) -> TelemetrySettings:
    if settings.share_install_id:
        return settings
    settings.share_install_id = f"share_{secrets.token_hex(8)}"
    return settings


def enable_telemetry(
    *,
    share_usage_events: bool = True,
) -> TelemetrySettings:
    def on(s: TelemetrySettings) -> None:
        ensure_share_install_id(s)
        s.sharing_enabled, s.share_usage_events = True, share_usage_events
        s.consented_at = s.consented_at or now_iso()
    settings = _change_settings(on, asked=True)
    _opt_out_path().unlink(missing_ok=True)      # last: until the choice is saved, sharing stays off
    return settings


def disable_telemetry() -> TelemetrySettings:
    try:            # O_EXCL: never through a link that someone put there
        os.close(os.open(made(telemetry_settings_dir()) / "telemetry.off", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        pass

    def off(s: TelemetrySettings) -> None:
        s.sharing_enabled = False
    return _change_settings(off)


def reset_share_install_id() -> TelemetrySettings:
    def new(s: TelemetrySettings) -> None:
        s.share_install_id = f"share_{secrets.token_hex(8)}"
    return _change_settings(new, asked=True)


def telemetry_destination() -> str:
    """Where this install's events go, for display: Google Analytics (from the CLI and MCP
    server), or "" when this build carries no analytics key and nothing can be sent."""
    if _ga4_credentials() is not None:
        return "Google Analytics (sent by the CLI and MCP server)"
    return ""


# ─── GA4 Measurement Protocol ───────────────────────────────────────────
#
# Trinity sends categorical labels + install/usage events to GA4 unless the
# user has turned sharing off (on by default; `telemetry-disable`). This is the
# only outbound data Trinity emits. Per AGENTS.md "Architectural commitments" #2:
# NO prompt content, NO lens text, NO user_substitute strings — only the
# allowlisted labels in DISCLOSED_EVENT_PARAMS.
#
# Implementation:
#   - Fire-and-forget via a daemon thread so the CLI flow never blocks.
#   - Silent no-op when measurement_id + api_secret env vars are missing
#     (lets contributors run Trinity without GA4 credentials).
#   - Best-effort: HTTP failures are swallowed; telemetry must never
#     fail-open into a user-visible error.

def _bundled_ga4_credentials() -> tuple[str, str] | None:
    """Credentials shipped INSIDE the wheel, absent from git.

    A pip install has no GA4 env vars, so env-only lookup meant every shipped
    install silently sent nothing (see health_checks._check_telemetry_destination).
    The fix cannot be to COMMIT the pair: this repo mirrors to a public
    repository, so a committed api_secret is a published one.

    So the module is written at PUBLISH time from the maintainer's environment
    and is gitignored. Absent — every dev checkout, every contributor — this
    returns None and the env path below is unchanged. A GA4 api_secret is a
    write-only ingestion key by design: the worst case is junk events in the
    property, not data disclosure. It is not a password and must never be
    treated as one.
    """
    try:
        from . import _ga4_bundled  # type: ignore[attr-defined]
    except Exception:
        return None
    mid = str(getattr(_ga4_bundled, "MEASUREMENT_ID", "") or "").strip()
    sec = str(getattr(_ga4_bundled, "API_SECRET", "") or "").strip()
    return (mid, sec) if mid and sec else None


def _ga4_credentials() -> tuple[str, str] | None:
    """Return (measurement_id, api_secret) from env, else the bundled pair,
    else None (which causes the documented silent no-op).

    Measurement ID format is `G-XXXXXXXXXX` (not the numeric property
    ID — different field in GA4 admin). API secret is created at
    Admin → Data Streams → Web → Measurement Protocol API secrets.
    """
    measurement_id = os.environ.get("TRINITY_GA4_MEASUREMENT_ID", "").strip()
    api_secret = os.environ.get("TRINITY_GA4_API_SECRET", "").strip()
    if measurement_id and api_secret:
        return measurement_id, api_secret
    # ENV WINS so a developer can always point a checkout at their own property
    # without rebuilding. The bundled pair is the fallback that makes a shipped
    # install able to report at all.
    return _bundled_ga4_credentials()


def wire_body(install_id: str, event_name: str, params: dict[str, Any]) -> bytes:
    """The request body, byte for byte: what the sender posts and what `telemetry-show --wire` prints.

    The id is the rotating one (outbound_client_id), never the token on disk, and the params pass the
    disclosed-param allowlist (#231a), so an upstream caller cannot leak free text."""
    return json.dumps({"client_id": outbound_client_id(install_id),
                       **build_outbound_event_payload(event_name, params)}).encode("utf-8")


def _send_event_to_ga4(
    event_name: str,
    params: dict[str, Any],
    *,
    settings: TelemetrySettings | None = None,
    blocking: bool = False,
    on_delivered: Callable[[], object] | None = None,
) -> bool:
    """Fire-and-forget GA4 Measurement Protocol POST.

    Returns True when the event was queued for send, False when it
    was suppressed (telemetry disabled / no credentials / load error).
    The actual HTTP call runs in a background daemon thread so the
    caller never waits; pending sends get a short flush at exit. ``blocking=True`` sends inline and
    returns whether the POST was delivered (the once-per-install activation uses it).

    Args:
      event_name: GA4 event name (e.g. "council_complete"). Must match
        GA4's naming rules: snake_case, ≤40 chars.
      params: Categorical event params only. Keys snake_case ≤40 chars.
        Values must be primitives (str/int/float/bool). NO prompt content,
        NO lens text — only routing labels per CLAUDE.md commitment #2.
      settings: Optional TelemetrySettings; loads from disk when None.
      blocking: When True, run the POST inline: the activation send, so that marking it sent
        means delivered.
      on_delivered: called once the server has answered, also when that was after the deadline.
    """
    settings = settings or load_telemetry_settings()
    if not sends_events(settings):
        return False
    creds = _ga4_credentials()
    if creds is None:
        return False
    measurement_id, api_secret = creds

    if not settings.share_install_id:
        settings = _change_settings(ensure_share_install_id)
    url = f"{GA4_ENDPOINT}?measurement_id={measurement_id}&api_secret={api_secret}"

    def _post() -> bool:
        import urllib.error
        import urllib.request
        now = load_telemetry_settings()     # turned off, or given a new id, between queuing this and sending it
        if not sends_events(now) or not now.share_install_id:
            return False
        try:
            req = urllib.request.Request(
                url,
                data=wire_body(now.share_install_id, event_name, params),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                resp.read()
            if on_delivered:
                on_delivered()
            return True
        except Exception:
            # Telemetry must never error out a real flow (urllib.error, OSError, TimeoutError, and
            # http.client errors such as IncompleteRead alike). Drop the event.
            return False

    import threading
    if blocking:
        # urlopen's timeout bounds each socket operation, not the request, so a server that
        # trickles bytes could hold the caller indefinitely. A hard deadline instead: past it the
        # POST counts as not delivered (verify's Codex reader, 2026-10-12).
        result: list[bool] = []
        t = threading.Thread(target=lambda: result.append(_post()), daemon=True)
        t.start()
        t.join(_BLOCKING_DEADLINE_S)
        if t.is_alive():
            _remember_pending(t)        # a slow server may still take it, and then it was sent
        return bool(result and result[0])
    t = threading.Thread(target=_post, daemon=True)
    t.start()
    _remember_pending(t)
    return True


# A daemon thread dies with the process: a CLI command (verify, a council from the terminal) that
# exits right after recording an event dropped it (reproduced 2026-10-12: queued, server got 0).
# At exit, wait briefly for sends still in flight.
_PENDING: list[threading.Thread] = []
_FLUSH_BUDGET_S = 3.0
_BLOCKING_DEADLINE_S = 6.0


def _remember_pending(t: threading.Thread) -> None:
    if not _PENDING:
        import atexit
        atexit.register(_flush_pending)
    _PENDING[:] = [x for x in _PENDING if x.is_alive()] + [t]


def _flush_pending() -> None:
    deadline = time.monotonic() + _FLUSH_BUDGET_S
    for t in list(_PENDING):
        t.join(max(0.0, deadline - time.monotonic()))


def channel_from(value: str | None) -> str:
    """An installer-supplied channel mapped onto the allowlist: "" when absent, "other" when
    not one of CHANNELS."""
    v = (value or "").strip().lower()
    return "" if not v else (v if v in CHANNELS else "other")


def remember_channel(value: str | None) -> str:
    """Store the install's channel locally; the first stored value wins. Sends nothing."""
    channel = channel_from(value)

    def first(s: TelemetrySettings) -> bool | None:
        if not channel or s.activation_source:
            return False
        s.activation_source = channel
        return None
    return _change_settings(first).activation_source


def record_activation(surface: str) -> bool:
    """Send the one activation event (channel + which moment) on the first real use.

    Not at install: an install is not use, and nothing should leave the machine before the user
    has run Trinity once. Marked sent only when the POST was delivered, so an install without
    credentials (a source checkout), sharing turned off, or a failed send sends it on a later use.
    """
    if surface not in ACTIVATION_SURFACES or not _activation_due(load_telemetry_settings()):
        return False
    # One sender: a council and a verify that both came first each sent it.
    with file_lock(telemetry_settings_dir() / "activation.lock") as ours:
        settings = load_telemetry_settings()     # another process may have sent it before the lock was ours
        if not ours or not _activation_due(settings):
            return False
        surface = settings.activation_surface or surface

        def sent_now(s: TelemetrySettings) -> None:
            s.activation_sent_at = s.activation_sent_at or now_iso()

        noted = []

        def trying(s: TelemetrySettings) -> None:
            s.activation_retried = bool(s.activation_attempted_at)
            s.activation_attempted_at, s.activation_surface = now_iso(), surface
            noted.append(surface)
        # Written down before it is sent, and not sent when that cannot be: a send that arrived while another process held
        # the settings left no mark, and went out again with every council.
        _change_settings(trying)
        if not noted:
            return False
        # Sent inline, once per install: marking it sent must mean it was delivered, not merely queued.
        sent = _send_event_to_ga4("activation", {"activation_source": settings.activation_source or "none",
                                                 "surface": surface}, settings=settings, blocking=True,
                                  on_delivered=lambda: _change_settings(sent_now))
        if sent:
            _change_settings(sent_now)
        return sent


def _activation_due(settings: TelemetrySettings) -> bool:
    """Unsent, sharing on, something to send with, at most one failed try and none in the last day."""
    return (not settings.activation_sent_at and not settings.activation_retried and sends_events(settings) and _ga4_credentials() is not None
            and not _within(settings.activation_attempted_at, ACTIVATION_RETRY_SECONDS))


ACTIVATION_RETRY_SECONDS = 24 * 3600


def _within(stamp: str | None, seconds: float) -> bool:
    """True when `stamp` (an ISO time) is less than `seconds` old. An unreadable stamp is old."""
    if not stamp:
        return False
    try:
        from datetime import datetime, timezone
        t = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - t).total_seconds() < seconds
    except ValueError:
        return False


def record_event(event_name: str, **params: Any) -> bool:
    """Public entry point — top-level callers invoke this.

    Wraps `_send_event_to_ga4` with the live settings load. Returns
    True when fired, False when suppressed (opt-out, no creds, etc.).

    Example:
        record_event(
            "council_complete",
            task_type="design",
            winner="claude",
            member_count=3,
        )

    Keep params categorical — task_type, winner, provider, harness,
    council_count_bucket. NEVER pass prompt text, lens content, or
    user_substitute strings.
    """
    return _send_event_to_ga4(event_name, params)
