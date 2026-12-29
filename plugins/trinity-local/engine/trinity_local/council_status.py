from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from threading import RLock
from typing import Any

from .state_paths import council_status_dir, council_status_json_path
from .utils import atomic_write_text, in_words, now_iso, safe_error_message


_STATUS_LOCK = RLock()     # reentrant: Ctrl-C's handler writes the end of a council from inside one of these writes

# Status files outlive their usefulness as soon as the council completes
# and the canonical outcome lands in council_outcomes/. But they stayed
# on disk forever — observed on a real install: 250 files / 5.8MB after
# ~30 days. Linear growth with council launches. Prune on launch (free
# rate-limiting via launch cadence) anything older than the polling
# window. 14 days is generous: in-flight councils complete in minutes,
# users re-polling a recent council have well under 14 days of recency.
_STATUS_FILE_MAX_AGE_S = 14 * 24 * 3600


def _we_wrote(path: Path) -> bool:
    """The name is not enough: only a file this module wrote says which council it is. Releases up to 1.7.408 wrote
    the same record, answers included, as a script beside it."""
    if path.suffix == ".js":
        return path.read_text(encoding="utf-8").startswith("window.__TRINITY_COUNCIL_STATUS__ = ")
    return path.suffix == ".json" and "status_token" in (_read_status(path) or {})


def _prune_old_status_files() -> None:
    cutoff = time.time() - _STATUS_FILE_MAX_AGE_S
    try:
        for path in council_status_dir().iterdir():
            if not path.is_file():
                continue
            if not path.name.startswith("council_status_"):
                continue
            try:
                if path.stat().st_mtime < cutoff and _we_wrote(path):
                    path.unlink()
            except (OSError, UnicodeDecodeError):
                continue
    except OSError:
        pass


def _runner_is_alive(payload: dict[str, Any]) -> bool:
    pid = payload.get("runner_pid")
    try:
        if isinstance(pid, int) and pid > 0:
            os.kill(pid, 0)
            return True
    except OSError:
        pass
    return False


# A "running" council whose status hasn't been written in this long is dead: pid-liveness
# ALONE can't tell, because a dead runner's pid can be REUSED by an unrelated live process
# (observed 2026-06-08: an interrupted council 17h old still read "running"). So a council is "alive" only if its
# pid is alive AND its status is fresh.
#
# There is no heartbeat: the status is written as members start and finish, so a member
# legitimately silent for its whole timeout writes nothing meanwhile. The window is the
# longest a live council can go quiet (one member timeout, then up to three chairs in
# turn), not a fixed 30 minutes, which marked live councils "failed" mid-run once
# TRINITY_PROVIDER_TIMEOUT_SECONDS passed 30 minutes (coherence review 2026-10-15).
def _stale_running_seconds() -> float:
    from .providers import DEFAULT_PROVIDER_TIMEOUT_SECONDS
    return max(30 * 60, 4 * DEFAULT_PROVIDER_TIMEOUT_SECONDS + 5 * 60)


_STALE_RUNNING_SECONDS = _stale_running_seconds()


def _running_status_is_stale(status_token: str, payload: dict[str, Any]) -> bool:
    from datetime import datetime, timezone

    epoch: float | None = None
    ts = payload.get("updated_at")
    if isinstance(ts, str) and ts:
        try:
            when = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            epoch = when.timestamp()
        except ValueError:
            epoch = None
    if epoch is None:
        try:
            epoch = council_status_json_path(status_token).stat().st_mtime
        except OSError:
            return False  # can't tell when it last updated → fail open (keep running)
    limit = payload.get("quiet_for_at_most")        # the run's own limit: this process may have a shorter one
    return (time.time() - epoch) > (limit if isinstance(limit, (int, float)) else _STALE_RUNNING_SECONDS)


def _coerce_stale_running_status(status_token: str, payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("status") != "running":
        return payload
    # Alive ONLY if the runner process is alive AND the status is fresh. Staleness
    # catches the pid-reuse case the liveness check alone misses.
    def runs(status: dict[str, Any]) -> bool:
        return _runner_is_alive(status) and not _running_status_is_stale(status_token, status)
    if runs(payload):
        return payload
    # Look again: the run may have written its end, or the next step, since `payload` was read, and then ended.
    payload = _read_status(council_status_json_path(status_token)) or payload
    if payload.get("status") != "running" or runs(payload):
        return payload
    # Said, never written: another process may be saving an answer at this moment, and one that slept goes on.
    why = "Council runner exited before completion." if not _runner_is_alive(payload) else \
        "The council wrote nothing for longer than its labs may take, so it counts as stopped."     # asleep, or its pid reused
    payload = {**payload, "status": "failed", "error": payload.get("error") or why,
               "completed_at": payload.get("updated_at") or now_iso()}
    _close_open_parts(payload, "failed", why)
    return payload


_OPEN = ("pending", "running")


def _close_open_parts(payload: dict[str, Any], status: str, why: str | None = None) -> None:
    """What was still running when a council ended early ended with it."""
    payload["active_provider"], payload["active_providers"] = None, []
    said = {"completed_at": now_iso(), "reasoning_summary": why} if why else {}
    payload["members"] = {n: {**m, "status": status, **said} if m.get("status") in _OPEN else m
                          for n, m in (payload.get("members") or {}).items()}
    if (payload.get("synthesis") or {}).get("status") in _OPEN:
        payload["synthesis"] = {**payload["synthesis"], "status": status}


def _extract_reasoning_summary(text: str, max_length: int = 120) -> str:
    if not text:
        return ""
    text = text.strip()
    for delimiter in (".", "\n", "?"):
        idx = text.find(delimiter)
        if idx > 0:
            summary = text[:idx].strip()
            if summary:
                return summary[:max_length]
    return text[:max_length]


def _read_status(path: Path) -> dict[str, Any] | None:
    """The file as a dict, or None: missing, damaged (bytes that are no text included), or not an object."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    for part in ("members", "synthesis", "metadata"):       # one of another shape says nothing, and stopped the answer that stands elsewhere
        if part in payload and not isinstance(payload[part], dict):
            payload[part] = {}
    if "members" in payload:
        payload["members"] = {name: m for name, m in payload["members"].items() if isinstance(m, dict)}
    return payload


def load_council_status(status_token: str) -> dict[str, Any] | None:
    payload = _read_status(council_status_json_path(status_token))
    return None if payload is None else _coerce_stale_running_status(status_token, payload)


def _write_status(status_token: str, payload: dict[str, Any]) -> dict[str, Any]:
    payload["status_token"] = status_token
    payload["updated_at"] = now_iso()
    # Whole or not at all: the host polls this file while the council writes it, and half of one read as no council.
    try:
        atomic_write_text(council_status_json_path(status_token), json.dumps(payload, indent=2))
    except OSError as exc:      # it is how far a council is, never what it said: a verdict was lost to it
        print(f"trinity: how far the council is could not be written ({in_words(exc)})", file=sys.stderr)
    return payload


_ENDED_EARLY = ("failed", "canceled")


def write_council_status(
    status_token: str,
    *,
    status: str,
    task_text: str | None = None,
    bundle_id: str | None = None,
    council_id: str | None = None,
    review_path: str | None = None,
    error: str | None = None,
    metadata: dict[str, Any] | None = None,
    members: dict[str, dict[str, Any]] | None = None,
    synthesis: dict[str, Any] | None = None,
    active_provider: str | None = None,
    active_providers: list[str] | None = None,
) -> dict[str, Any]:
    with _STATUS_LOCK:
        payload = _read_status(council_status_json_path(status_token)) or {}
        payload["status"] = status
        if task_text is not None:
            payload["task_text"] = task_text
        if bundle_id is not None:
            payload["bundle_id"] = bundle_id
        if council_id is not None:
            payload["council_id"] = council_id
        if review_path is not None:
            payload["review_path"] = review_path
        if error is not None:
            payload["error"] = error
        elif "error" in payload and status in {"running", "completed"}:
            payload["error"] = None
        if metadata:
            existing = dict(payload.get("metadata") or {})
            existing.update(metadata)
            payload["metadata"] = existing
        if members is not None:
            payload["members"] = members
        if synthesis is not None:
            payload["synthesis"] = synthesis
        if active_provider is not None or "active_provider" in payload:
            payload["active_provider"] = active_provider
        if active_providers is not None:
            payload["active_providers"] = active_providers
        if status in _ENDED_EARLY:
            _close_open_parts(payload, status)
            payload["completed_at"] = payload.get("completed_at") or now_iso()      # or its seconds count on for ever
        return _write_status(status_token, payload)


def init_council_run_state(
    status_token: str,
    *,
    task_text: str,
    bundle_id: str,
    members: list[str],
    metadata: dict[str, Any] | None = None,
    council_id: str | None = None,
    runner_pid: int | None = None,
    member_models: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    member_models = member_models or {}
    payload: dict[str, Any] = {
        "status": "running",
        "task_text": task_text,
        "bundle_id": bundle_id,
        "council_id": council_id or bundle_id,
        "started_at": now_iso(),
        "members": {
            provider: {"status": "pending", "model": member_models.get(provider)}
            for provider in members
        },
        "active_provider": None,
        "active_providers": [],
        "synthesis": {"status": "pending"},
        "review_path": None,
        "error": None,
        "runner_pid": runner_pid,
        "quiet_for_at_most": _STALE_RUNNING_SECONDS,
        "metadata": metadata or {},
    }
    # Opportunistic GC on every council launch — keeps the status dir
    # from accumulating without bound. No-op when the dir is small.
    _prune_old_status_files()
    with _STATUS_LOCK:
        return _write_status(status_token, payload)


def _existing_member_model(payload: dict[str, Any], provider: str) -> str | None:
    members = payload.get("members") or {}
    existing = members.get(provider) if isinstance(members, dict) else None
    if isinstance(existing, dict):
        return existing.get("model")
    return None


def start_member_progress(status_token: str, provider: str, *, model: str | None = None) -> None:
    with _STATUS_LOCK:
        payload = _read_status(council_status_json_path(status_token))
        if not payload or payload.get("status") != "running":       # stopped meanwhile: nothing starts in it any more
            return
        members = dict(payload.get("members") or {})
        active = list(payload.get("active_providers") or [])
        if provider not in active:
            active.append(provider)
        members[provider] = {
            "status": "running",
            "started_at": now_iso(),
            "model": model or _existing_member_model(payload, provider),
        }
        payload["members"] = members
        payload["active_provider"] = provider
        payload["active_providers"] = active
        _write_status(status_token, payload)


def update_member_progress(
    status_token: str, provider: str, response_text: str, *, model: str | None = None,
) -> None:
    with _STATUS_LOCK:
        payload = _read_status(council_status_json_path(status_token))
        if not payload:
            return
        members = dict(payload.get("members") or {})
        members[provider] = {
            "status": "done",
            "completed_at": now_iso(),
            "model": model or _existing_member_model(payload, provider),
            "reasoning_summary": _extract_reasoning_summary(response_text),
            "response_text": response_text,
        }
        active = [item for item in (payload.get("active_providers") or []) if item != provider]
        payload["members"] = members
        payload["active_providers"] = active
        payload["active_provider"] = active[0] if active else None
        _write_status(status_token, payload)


def update_member_failure(
    status_token: str, provider: str, error_text: str, *, model: str | None = None,
) -> None:
    # The member-failure detail is shown VERBATIM as the failed member's
    # reasoning_summary in the council's status. Several
    # callers pass a raw `str(exc)` (council_runner member/chain exception paths)
    # or `result.stderr`, which can carry an absolute filesystem path / [Errno N]
    # / a Python type name. Sanitize at this SINK — the one choke point every
    # caller flows through — so no leak reaches the painted member row (#43102d25).
    safe_text = safe_error_message(error_text, fallback="Provider failed.")
    with _STATUS_LOCK:
        payload = _read_status(council_status_json_path(status_token))
        if not payload:
            return
        members = dict(payload.get("members") or {})
        members[provider] = {
            "status": "failed",
            "completed_at": now_iso(),
            "model": model or _existing_member_model(payload, provider),
            "reasoning_summary": _extract_reasoning_summary(safe_text),
        }
        active = [item for item in (payload.get("active_providers") or []) if item != provider]
        payload["members"] = members
        payload["active_providers"] = active
        payload["active_provider"] = active[0] if active else None
        _write_status(status_token, payload)


def update_synthesis_progress(
    status_token: str,
    status: str,
    *,
    output_text: str | None = None,
    routing_label: dict[str, Any] | None = None,
) -> None:
    with _STATUS_LOCK:
        payload = _read_status(council_status_json_path(status_token))
        if not payload or (status == "running" and payload.get("status") != "running"):
            return
        synthesis: dict[str, Any] = {
            "status": status,
            "updated_at": now_iso(),
        }
        if output_text:
            from .council_runtime import without_verdict
            synthesis["response_text"] = without_verdict(output_text)
        if routing_label is not None:
            synthesis["routing_label"] = routing_label
        payload["synthesis"] = synthesis
        if status == "running":
            payload["active_provider"] = None
            payload["active_providers"] = []
        _write_status(status_token, payload)


def finalize_council_run_state(
    status_token: str,
    *,
    status: str,
    review_path: str | None = None,
    error: str | None = None,
    council_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    with _STATUS_LOCK:
        payload = _read_status(council_status_json_path(status_token))
        if not payload:
            return None
        payload["status"] = status
        payload["completed_at"] = now_iso()
        if review_path is not None:
            payload["review_path"] = review_path
        if error is not None:
            payload["error"] = error
        if council_id is not None:
            payload["council_id"] = council_id
        if metadata:
            existing = dict(payload.get("metadata") or {})
            existing.update(metadata)
            payload["metadata"] = existing
        return _write_status(status_token, payload)
