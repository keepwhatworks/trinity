"""What Trinity can ask of the MCP client during a tool call: log a line, report progress, ask
the user a question.

`set_active_session` records the client's session and event loop at the start of each tool call.
Council work runs in worker threads, so every call here is scheduled onto that loop. With no
client, no capability or a transport error, each function does nothing and returns None or False:
a log line must never break a council.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import time
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any

from .children import CURRENT

LogLevel = str  # one of: debug info notice warning error critical alert emergency

_LOG_RANK = {
    "debug": 0, "info": 1, "notice": 2, "warning": 3,
    "error": 4, "critical": 5, "alert": 6, "emergency": 7,
}

# Client-requested minimum log level (logging/setLevel). Default "info":
# emit info and above, drop debug, until the client asks otherwise. Module
# global (not a ContextVar) — the level is a connection-wide setting.
_min_log_level: LogLevel = "info"


def set_min_log_level(level: LogLevel) -> None:
    """Record the client's logging/setLevel request. Unknown levels are
    ignored (keep the prior threshold)."""
    global _min_log_level
    if level in _LOG_RANK:
        _min_log_level = level


def _level_enabled(level: LogLevel) -> bool:
    return _LOG_RANK.get(level, 1) >= _LOG_RANK.get(_min_log_level, 1)


@dataclass(frozen=True)
class _ActiveSession:
    session: Any  # mcp.server.session.ServerSession at runtime
    loop: asyncio.AbstractEventLoop


_active: contextvars.ContextVar[_ActiveSession | None] = contextvars.ContextVar(
    "trinity_mcp_session", default=None
)


def set_active_session(session: Any) -> None:
    """Record the client's session for this tool call. Pairs with clear_active_session()."""
    _active.set(_ActiveSession(session=session, loop=asyncio.get_running_loop()))


def clear_active_session() -> None:
    _active.set(None)


@dataclass
class _RequestContext:
    request_id: Any
    progress_token: Any  # str | int | None


_request: contextvars.ContextVar[_RequestContext | None] = contextvars.ContextVar(
    "trinity_mcp_request", default=None
)


def set_request_context(request_id: Any, progress_token: Any) -> None:
    """Capture the current request's id + progress token at tool entry, so
    worker-thread log/progress calls can attribute themselves correctly."""
    _request.set(_RequestContext(request_id=request_id, progress_token=progress_token))


def clear_request_context() -> None:
    _request.set(None)


def _session_and_loop() -> tuple[Any, asyncio.AbstractEventLoop | None]:
    """The active (session, loop) pair, or (None, None) when no client."""
    state = _active.get()
    if state is None:
        return None, None
    return state.session, state.loop


_SCHEDULED: set[asyncio.Task[Any]] = set()      # the loop holds a task only weakly: one nobody waits for could vanish midway


def _scheduled_one_ended(task: asyncio.Task[Any]) -> None:
    _SCHEDULED.discard(task)
    if not task.cancelled():
        task.exception()        # looked at, so that asyncio does not report it


def _run_on_loop(coro: Coroutine[Any, Any, Any], loop: asyncio.AbstractEventLoop | None,
                 timeout: float = 5.0) -> Any:
    """Schedule a coroutine onto the captured loop, swallow every failure. From a worker
    thread: wait up to `timeout` for the result, or until the call is given up. On the loop's own thread: schedule it and
    return None, since waiting there blocks the very loop that must run it. That wait cost
    5.0 s per log and progress call, measured (coherence review 2026-10-15)."""
    if loop is None:
        coro.close()
        return None
    try:
        on_loop = asyncio.get_running_loop() is loop
    except RuntimeError:
        on_loop = False
    try:
        if on_loop:
            task = loop.create_task(coro)
            _SCHEDULED.add(task)
            task.add_done_callback(_scheduled_one_ended)
            return None
        future = asyncio.run_coroutine_threadsafe(coro, loop)
    except Exception:
        coro.close()            # never scheduled: close it so it is not left unawaited
        return None
    until = time.monotonic() + timeout
    while not future.done() and (left := until - time.monotonic()) > 0 and not CURRENT.get().stopped:
        concurrent.futures.wait([future], timeout=min(0.5, left))
    try:
        if future.done():
            return future.result()
    except Exception:
        return None
    future.cancel()             # out of time, or the host gave the call up: the client's open question goes too
    return None


# ─── Logging (notifications/message) ────────────────────────────────


def mcp_log(level: LogLevel, message: str, *, logger: str = "trinity") -> bool:
    """Send a structured log line to the client. Returns True if dispatched,
    False on any degrade (no session / level filtered / transport error).
    Safe from worker threads."""
    if not _level_enabled(level):
        return False
    session, loop = _session_and_loop()
    if session is None:
        return False
    req = _request.get()
    rid = req.request_id if req else None
    coro = session.send_log_message(
        level=level, data=message, logger=logger, related_request_id=rid
    )
    # send_log_message returns None on success, so the result can't tell us
    # success from failure — _run_on_loop swallows transport errors. Report
    # "dispatched"; logging is fire-and-forget by contract.
    _run_on_loop(coro, loop)
    return True


# ─── Progress (notifications/progress) ──────────────────────────────


def mcp_progress(
    progress: float, total: float | None = None, *, message: str | None = None
) -> bool:
    """Report progress for the in-flight request. No-op unless the client
    attached a progressToken to this tool call. Safe from worker threads."""
    req = _request.get()
    if req is None or req.progress_token is None:
        return False
    session, loop = _session_and_loop()
    if session is None:
        return False
    coro = session.send_progress_notification(
        progress_token=req.progress_token,
        progress=progress,
        total=total,
        message=message,
        related_request_id=req.request_id,
    )
    _run_on_loop(coro, loop)
    return True


# ─── Elicitation (elicitation/create) ───────────────────────────────


def elicit(message: str, requested_schema: dict[str, Any]) -> dict[str, Any] | None:
    """Ask the user for structured input mid-tool. Returns the content dict on
    accept, or None on decline / cancel / no-client / unsupported. Callers MUST
    treat None as "proceed with the default" — elicitation is an enhancement,
    never a hard dependency (most harnesses don't support it yet). Safe from
    worker threads."""
    session, loop = _session_and_loop()
    if session is None:
        return None
    req = _request.get()
    rid = req.request_id if req else None
    result = _run_on_loop(
        session.elicit(
            message=message, requestedSchema=requested_schema, related_request_id=rid
        ),
        loop,
        timeout=300.0,  # a human is answering — give them time
    )
    if result is None:
        return None
    if getattr(result, "action", None) != "accept":
        return None
    return getattr(result, "content", None) or None
