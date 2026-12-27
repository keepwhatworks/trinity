from __future__ import annotations

import os
import re
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from .children import Stopped, raise_if_stopped
from .config import CANONICAL_COUNCIL_PROVIDERS, AppConfig, _cli_of
from .utils import now_iso
from .council_status import (
    finalize_council_run_state,
    init_council_run_state,
    load_council_status,
    start_member_progress,
    update_member_failure,
    update_member_progress,
    update_synthesis_progress,
)
from .council_page import write_council_page
from .council_runtime import (
    chairman_format,
    member_prompt_framing,
    create_council_outcome,
    only_who_answered,
    parse_routing_label,
    parse_synthesis_sections,
    render_member_prompt,
    render_primary_council_prompt,
    save_council_outcome,
)
from .council_schema import (
    CouncilMemberResult,
    CouncilOutcome,
    PromptBundle,
    normalize_provider_slug,
)
from .providers import (
    ProviderError,
    describe_provider_failure,
    make_provider,
    no_answer,
)


def _emit_council_telemetry(outcome) -> None:
    """Fire a GA4 categorical event for the council completion.

    NEVER includes prompt text, lens text, member output bodies, or any
    free-form strings beyond the chairman's discrete labels (task_type +
    winner). Per CLAUDE.md "Architectural commitments" #2.

    Best-effort: any exception is swallowed; telemetry must never crash
    a successful council.
    """
    try:
        from .telemetry import record_event
        rl = getattr(outcome, "routing_label", None)
        task_type = (getattr(rl, "task_type", None) or "unknown") if rl else "unknown"
        winner = getattr(outcome, "winner_provider", None) or "unknown"      # not the label: it may name a lab that failed
        # CouncilOutcome's field is `member_results`, NOT `responses` — the old
        # `getattr(outcome, "responses", [])` silently defaulted to [] on EVERY
        # call, so the council_complete GA4 event always logged member_count=0
        # (a DISCLOSED_EVENT_PARAM, so the analytics stream was corrupted to a
        # constant). Bind to the real field the rest of the codebase reads.
        member_count = len(getattr(outcome, "member_results", []) or [])
        # The synthesis-only paths record their mode in metadata; `outcome.mode` stays the
        # dataclass default there, which would label every such council "parallel".
        mode = ((getattr(outcome, "metadata", None) or {}).get("mode")
                or getattr(outcome, "mode", "parallel") or "parallel")
        record_event(
            "council_complete",
            task_type=str(task_type)[:40],
            winner=str(winner)[:40],
            member_count=int(member_count),
            mode=str(mode)[:40],
        )
        from .telemetry import record_activation
        record_activation("council")
    except Exception:
        pass


@dataclass
class CouncilRunResult:
    outcome: CouncilOutcome
    outcome_path: Path
    review_path: Path | None   # None: the page could not be written


def _provider_model(config, override: str | None) -> str | None:
    """The model this council will ACTUALLY dispatch, not the config label.

    This used to be `return override or config.model`, and that was the founder's
    bug report one level deeper than it looked. `providers.dispatched_model()`
    already exists and its docstring already states the rule -- "what eval/council
    must RECORD (the recorded == dispatched invariant)" -- because for antigravity
    `config.model` is a value the CLI IGNORES: agy has no --model flag, so the
    user's `/model` selection in ~/.gemini/antigravity-cli/settings.json is what
    runs. ask.py called it. evals/runner.py called it twice. This function, which
    feeds the disagreement ledger that the whole which-model-to-trust claim rests
    on, did not.

    Measured 2026-08-18 across the 400 most recent councils: 68 antigravity rows
    recorded 'Gemini 3.1 Pro (high)' and 3 recorded 'Gemini 3.7 Flash', while agy's
    live setting was 'Gemini 3.7 Flash (Low)'. Two symptoms, one cause -- the window
    of Flash results filed under 3.1 Pro, and the missing effort leg, since for agy
    the effort lives INSIDE the model string and config.model drops it.
    """
    if override:
        return override
    if config is None:
        return None
    from .providers import dispatched_model
    return dispatched_model(config) or config.model


def _model_provenance(config, override: str | None) -> str:
    """How trustworthy is the model string this run will record?

    Trinity recorded `providers.<name>.model` as "the model that answered" and
    every ledger row looked equally reliable. For a provider invoked WITHOUT
    --model that string is a static label — a settings alias or a stale hand-edit
    silently falsifies it, and a window of Gemini Flash councils was filed under
    3.1 Pro exactly that way. `pinned` means argv enforces it; `assumed` means
    nobody checked. `echoed` is only knowable after the member runs and is
    attached then.
    """
    if override:
        return "pinned"
    if config is None:
        return "unknown"
    try:
        from .providers import model_provenance
        return model_provenance(config)
    except Exception:
        return "assumed"


def stamp_member_model(config, override: str | None,
                       echo: str | None) -> tuple[str | None, str, str | None]:
    """(recorded_model, source, label) for one member.

    A module-level function rather than inline in run_council for the reason
    `_has_model_flag` gives two functions up: the stamping lives inside a
    subprocess-dispatching loop and so could not be tested there, and an
    untestable guard is how the first version ships wrong. Mine did — the first
    provenance fix wrote to run STATE, which the ledger never reads, and the
    tests I wrote around it reimplemented the logic instead of calling it, so a
    mutation reverting the behaviour left them green.

    CAPTURE INSTEAD OF ASSUME: a CLI that states its model outranks the config
    label, because the label is a static string a settings alias or stale
    hand-edit can silently falsify. The label is kept alongside so drift stays
    visible rather than being overwritten.
    """
    from .providers import model_provenance
    recorded = _provider_model(config, override)
    # The LABEL is deliberately the static config string, not the dispatched
    # model. Setting label = recorded would make drift invisible by definition:
    # the whole point of carrying both is that a reader can see Trinity's label
    # disagree with what actually ran, which is how the Flash-under-3.1-Pro
    # window would have been caught the day it started.
    label = override or (getattr(config, "model", None) if config is not None else None)
    if override:
        return recorded, "pinned", label
    if config is None:
        return (echo or recorded), "unknown", label
    return (echo or recorded), model_provenance(config, echo), label


def _warn_model_drift(provider_name: str, config, result) -> None:
    """Say so at dispatch time whenever the label disagrees with what will run.

    TWO sources can outrank the label, and this used to watch only the first:

      echo        the CLI states what it used. codex prints `model: gpt-5.6-sol`.
                  Ground truth, because it describes the run that happened.
      settings    the CLI's OWN config file. agy has no --model flag at all, so
                  ~/.gemini/antigravity-cli/settings.json is the only honest
                  source; claude's ~/.claude/settings.json is what a changed
                  default lands in.

    The early `if not echo: return` meant this warned for codex ONLY -- and codex
    is the one provider that was never the problem. The two that motivated the
    whole provenance arc, precisely because they announce nothing, could drift in
    silence. The record was fixed and the warning was left half-wired.

    Stale docstring corrected with it: claude and agy no longer "stay `assumed`",
    they stamp `configured` when their settings can be read.
    """
    import sys as _sys

    if config is None:
        return
    label = getattr(config, "model", None)
    if not label:
        return

    echo = getattr(result, "model_echo", None)
    if echo:
        if str(label).strip().lower() != echo.strip().lower():
            print(f"  [{provider_name}] MODEL DRIFT: config says {label!r} but the CLI "
                  f"reports {echo!r} — the ECHO is ground truth and the label is not.",
                  flush=True, file=_sys.stderr)
        return

    from .providers import (injects_model_flag, read_claude_settings_model,
                            settings_model)

    # A PINNED model is not drift, it is an override -- a different fact deserving a
    # different sentence. Trinity injects `--model` for claude, so a settings value
    # that disagrees is the user's chosen default being overridden, not a mislabelled
    # row. Saying "DRIFT" there would be false, and crying drift on a correct row is
    # how a warning gets trained out of a reader's attention.
    if injects_model_flag(config):
        # Read the settings file belonging to THIS provider. Hardcoding claude's
        # reader was invisible while claude was the only injected provider; the
        # moment agy joined, an antigravity override printed "your settings
        # choose 'opus'" -- claude's default, attributed to Gemini.
        chosen = (read_claude_settings_model() if provider_name == "claude"
                  else settings_model(config))
        if chosen and chosen.strip().lower() not in str(label).strip().lower():
            print(f"  [{provider_name}] OVERRIDING your {provider_name} default: your "
                  f"settings choose {chosen!r}, Trinity dispatches --model {label!r}.",
                  flush=True, file=_sys.stderr)
        return

    declared = settings_model(config)
    if declared and declared.strip().lower() not in str(label).strip().lower():
        print(f"  [{provider_name}] MODEL DRIFT: config says {label!r} but "
              f"{provider_name}'s own settings say {declared!r} — the SETTINGS decide "
              "what runs, and this label does not.", flush=True, file=_sys.stderr)


def read_verdict(text: str | None, answered: list[str], asked: Iterable[str] = ()):
    """(label, winner, why there is none) in what a chairman wrote. Only labs that answered are left in the label. One
    that names nobody else, and decides and claims nothing, is no verdict."""
    label, error = parse_routing_label(text)
    if label is None:
        return None, None, error
    winner = _resolve_winner(routing_label=label, sequence=answered, asked=asked)
    only_who_answered(label, answered)
    label.winner = winner or ""         # what every reader of the label sees is who really won
    if not (winner or label.decision or label.agreed_claims or label.disagreed_claims):
        return None, None, "names_nobody_who_answered"
    return label, winner, None


def unreadable_verdict(answered: list[str], asked: Iterable[str] = ()):
    """For the chairs' fallback: why no verdict can be read in an answer, or None when one can."""
    def why(text: str | None) -> str | None:
        label, _, error = read_verdict(text, answered, asked)
        return None if label is not None else f"no verdict could be read in its answer ({error})"
    return why


def _synthesize_with_fallback(
    prompt, config, primary_provider, primary_model, cwd, state_token, among=None, answered=()
):
    """Run the chairman synthesis with provider fallback — when the primary
    chair (default Claude) raises, gives no answer (tokens exhausted, rate-limited) or one
    without a readable verdict, fall through to the others of this council (`among`) so
    the council still produces a verdict instead of failing.

    Returns ``(output, sections, error, chair_provider, chair_model)``. The
    chair fields reflect whoever ACTUALLY synthesized (reassigned on fallback)
    so the outcome is honest. Always flips the synthesis progress to 'done'.
    """
    from .providers import run_with_chairman_fallback

    output = ""
    sections: dict[str, str] = {}
    error: str | None = None
    chair, model = primary_provider, primary_model
    # Pass council_runner's make_provider so tests patching it (+ the council
    # dispatch path) flow through the fallback unchanged.
    res, used, ferr = run_with_chairman_fallback(
        prompt, config, primary_provider, cwd, provider_factory=make_provider, among=among,
        unreadable=unreadable_verdict(list(answered), [*(among or ()), *config.providers]),
    )
    try:
        if res is not None:
            if used and used != primary_provider:
                chair = used
                model = _provider_model(config.providers.get(used), None)
            output = res.stdout or ""
            model = getattr(res, "model_echo", None) or model      # what the CLI says it ran outranks the label
            sections = parse_synthesis_sections(output)
            error = ferr            # set when no chair gave a verdict: `output` is then what the first one wrote
        else:
            error = ferr or "all chairmen unavailable (rate-limited / exhausted?)"
    finally:
        update_synthesis_progress(state_token, "failed" if error or not output else "done", output_text=output)
    return output, sections, error, chair, model


def _resolve_winner(*, routing_label, sequence: list[str], asked: Iterable[str] = ()) -> str | None:
    """Resolve the winning provider from the chairman's Routing JSON. `sequence` answered; `asked` were asked.

    Trusts `routing_label.winner` only. The prior implementation had two
    additional fallbacks (first line of the "Winner" prose section, A/B/C
    label mapping) that existed for chairmen which used to write prose. With
    parse-success ≥85% on Routing JSON, those fallbacks now silently mask
    parse failures rather than fix them, so a missing or unmatched winner is
    `None`: an honest absence, never a guess from the prose.
    """
    if routing_label is None:
        return None
    candidate = str(getattr(routing_label, "winner", "") or "").strip().lower()
    candidate = normalize_provider_slug(candidate)       # "gemini" is antigravity
    if not candidate:
        return None
    sequence_lower = {p.lower(): p for p in sequence}
    if candidate in sequence_lower:
        return sequence_lower[candidate]
    # A whole word, for a chairman that wrote "claude-opus" instead of "claude", and only when it names one lab, one
    # that answered: "codex over claude" names two, also when codex gave no answer. The longest name goes first and is
    # taken out, for `claude-work-opus` is not `claude`.
    known, named = {*sequence_lower, *CANONICAL_COUNCIL_PROVIDERS, *(str(n).lower() for n in asked)} - {""}, set()
    for name in sorted(known, key=len, reverse=True):
        candidate, found = re.subn(rf"(?<![a-z0-9_]){re.escape(name)}(?![a-z0-9_])", " ", candidate)
        named |= {name} if found else set()
    named |= {normalize_provider_slug(word) for word in re.findall(r"[a-z0-9_]+", candidate)} & known      # "gpt-6 over claude"
    return sequence_lower.get(named.pop()) if len(named) == 1 else None


@dataclass
class MemberExecutionResult:
    provider_name: str
    provider_config: object | None = None
    output_text: str = ""
    returncode: int | None = None
    stderr: str = ""
    stdout: str = ""
    error_payload: dict[str, object] | None = None
    # What the CLI SAID it ran, when it says anything. Carried this far because
    # the member record is where the ledger reads the model from, and an
    # unstamped council can never gain provenance later — the same argument the
    # effort leg was added under.
    model_echo: str | None = None
    # What the run COST, when the CLI reports it. Carried for the same reason as
    # model_echo: the member record is where the ledger reads, and a council
    # that recorded no cost can never gain it later. None means the CLI said
    # nothing, never zero (plan item 1B, 2026-09-03).
    usage: dict | None = None
    # Set when this member's FIRST attempt failed transiently and it was run
    # once more; the value is the first attempt's failure reason.
    retried_after: str | None = None
    # One entry per attempt, failed ones included: {started_at, seconds, ended}.
    # 32% of councils lost a lab and those took 322 s vs 199 s at the median
    # (2026-09-28), but nothing recorded where the time went (amd_0267).
    timings: list = field(default_factory=list)


# ONE bounded retry, for failures that are plausibly transient. A usage wall, a
# model substitution or a missing provider fails identically the second time
# and only spends quota, so they are never retried. 70% of the last 30 days'
# councils ran with a lab missing (measured 2026-09-28).
#
# Exceptions are NOT retried: the one this runner sees in practice is
# "Provider binary not found", which is permanent.
_RETRYABLE_MEMBER_FAILURES = frozenset({"nonzero_exit", "empty_answer", "headless_tool_denied"})


def _failure_detail(failure: dict) -> str:
    """The human-readable reason a member failed, short enough for one line."""
    text = str(failure.get("detail") or failure.get("error") or failure.get("reason") or "failed")
    return text.strip().splitlines()[0][:160] if text.strip() else "failed"


_NO_TOOLS_PREAMBLE = (
    "Answer from the text of this prompt only. Do not run commands, read files, "
    "or use any tool; nothing in your working directory is relevant, and a tool "
    "call here cannot be approved.\n\n"
)


def run_council(
    *,
    config: AppConfig,
    bundle: PromptBundle,
    member_providers: list[str],
    primary_provider: str,
    cwd: Path,
    member_model_overrides: dict[str, str] | None = None,
    primary_model_override: str | None = None,
) -> CouncilRunResult:
    from .stale_pass import maybe_kick_stale_pass
    maybe_kick_stale_pass()
    member_model_overrides = member_model_overrides or {}
    member_results: list[CouncilMemberResult] = []

    failed_members: list[str] = []
    member_failures: list[dict[str, object]] = []

    council_id = bundle.bundle_id
    state_token = council_id
    # Resolved up front so the run record names the chairman before synthesis starts.
    chairman_config = config.providers.get(primary_provider)
    chairman_model = _provider_model(chairman_config, primary_model_override) if chairman_config else None
    if load_council_status(state_token) is None:
        member_models = {
            name: _provider_model(config.providers.get(name), None)
            for name in member_providers
            if config.providers.get(name) is not None
        }
        init_council_run_state(
            state_token,
            task_text=bundle.task_text,
            bundle_id=bundle.bundle_id,
            council_id=council_id,
            members=member_providers,
            runner_pid=os.getpid(),
            member_models=member_models,
            metadata={
                "kind": "council",
                "chairman_provider": primary_provider,
                "chairman_model": chairman_model,
                # Not every recorded model is worth the same. See
                # _model_provenance: `assumed` rows are labels nobody verified.
                "chairman_model_source": _model_provenance(chairman_config,
                                                           primary_model_override),
                "member_model_sources": {
                    name: _model_provenance(config.providers.get(name), None)
                    for name in member_providers
                    if config.providers.get(name) is not None
                },
            },
        )
    if chairman_config is None or not chairman_config.enabled:      # before any member is paid
        raise ProviderError(f"Unknown or disabled provider: {primary_provider} (asked to chair this council)")
    member_prompt = render_member_prompt(bundle)

    def _note_quota_wall(provider_name: str, stderr_text: str, why: str, stdout: str = "") -> tuple[str, bool]:
        """Classify a member failure and remember a usage wall for this process.

        The classifier had the wrong string until 2026-09-02: it carried
        "usage limit reached", which nothing emits, while codex actually prints
        "You've hit your usage limit ... try again at 4:12 AM". That real banner
        classified as UNKNOWN with retry_with_other_provider=False — the one
        verdict that tells the caller not to try anybody else. Fixed in
        dispatch_errors from a captured sample.

        Returns the message to show (quota walls get a plain-language one) and
        whether this was a wall.
        """
        from .provider_quota import usage_wall
        wall = usage_wall(provider_name, stdout, stderr_text)
        return (wall.describe(), True) if wall else (why, False)

    def _run_member_once(provider_name: str) -> MemberExecutionResult:
        provider_config = config.providers.get(provider_name)
        if provider_config is None or not provider_config.enabled:
            update_member_failure(state_token, provider_name, "Provider missing or disabled.")
            return MemberExecutionResult(
                provider_name=provider_name,
                error_payload={
                    "provider": provider_name,
                    "stage": "member",
                    "reason": "provider_missing_or_disabled",
                },
            )

        # QUOTA WALL ALREADY OBSERVED THIS PROCESS. Dispatching again buys a
        # second copy of the same banner. The skip is DISCLOSED, never silent:
        # it lands in metadata.failed_members and in the payload below, so a
        # council that consulted two of three models says which one it lost
        # and why (2026-09-02; the same shape that cost res_081/098/112).
        from .provider_quota import exhausted as _exhausted_providers
        _wall = _exhausted_providers().get(provider_name)
        if _wall is not None:
            update_member_failure(state_token, provider_name, _wall.describe())
            return MemberExecutionResult(
                provider_name=provider_name,
                provider_config=provider_config,
                error_payload={
                    "provider": provider_name,
                    "stage": "member",
                    "reason": "quota_exhausted",
                    "detail": _wall.describe(),
                    "retry_after": _wall.retry_after,
                    "dispatched": False,
                },
            )

        provider = make_provider(provider_config)
        try:
            start_member_progress(state_token, provider_name)
            # Gemini's CLI cannot approve a tool in headless mode, so any prompt
            # that mentions a file sends it for one, the tool is denied, and it
            # answers with nothing. Live A/B on 2026-09-28, same file-mentioning
            # prompt: 0/3 answered without this line, 3/3 with it. verify's
            # reader prompt has always carried the equivalent sentence, which is
            # why Gemini voted normally there while failing in councils.
            _prompt = (_NO_TOOLS_PREAMBLE + member_prompt
                       if _cli_of(provider_config) == "antigravity" else member_prompt)
            result = provider.run(_prompt, cwd)
        except Stopped:                 # not a failure of this member: the run was stopped
            raise
        except Exception as exc:
            error_text = str(exc)
            error_text, _quota = _note_quota_wall(provider_name, error_text, error_text)
            update_member_failure(state_token, provider_name, error_text)
            return MemberExecutionResult(
                provider_name=provider_name,
                provider_config=provider_config,
                error_payload={
                    "provider": provider_name,
                    "stage": "member",
                    "reason": "exception",
                    "error": error_text,
                },
            )

        # stdout ONLY, and only when `no_answer` finds nothing wrong with it. Of 914 member results measured on
        # 2026-09-28, 34 "answers" came from stderr and none was one; 34 councils had counted Claude's credit notice.
        output_text = result.stdout or ""
        bad = no_answer(result, provider_config)
        if bad is None:
            _warn_model_drift(provider_name, provider_config, result)
        else:
            reason, why = bad
            stdout, stderr = result.stdout or "", result.stderr or ""
            quota = False
            if reason == "nonzero_exit" or (reason == "empty_answer" and stderr.strip()):
                why = describe_provider_failure(stdout, stderr, result.returncode, provider=provider_name)
            elif reason == "timeout" and result.returncode == -1:
                why = describe_provider_failure("", stderr, -1, provider=provider_name)
            if reason in ("quota_banner", "nonzero_exit", "empty_answer"):
                why, quota = _note_quota_wall(provider_name, stderr, why, stdout=stdout)
            update_member_failure(state_token, provider_name, why)
            # What it printed is kept here and nowhere the chairman reads. It was paid for, and 21 councils once
            # lost a healthy member to a wrong model name with nothing left to repair them from (2026-09-16).
            return MemberExecutionResult(
                provider_name=provider_name, provider_config=provider_config, returncode=result.returncode,
                stderr=stderr, stdout=stdout, model_echo=getattr(result, "model_echo", None),
                usage=getattr(result, "usage", None),
                error_payload={
                    "provider": provider_name, "stage": "member", "dispatched": True,
                    # A usage limit gives the same banner the second time, so it is not retried.
                    "reason": "quota_exhausted" if quota else reason,
                    "returncode": result.returncode, "stderr": stderr, "detail": why,
                    **({"answer_text": stdout, "answer_chars": len(stdout)} if stdout.strip() else {}),
                    **({"requested": getattr(provider_config, "model", None), "answered": result.model_echo}
                       if reason == "model_substitution" else {}),
                })
        update_member_progress(state_token, provider_name, output_text, model=getattr(result, "model_echo", None))
        return MemberExecutionResult(
            provider_name=provider_name,
            provider_config=provider_config,
            output_text=output_text,
            returncode=result.returncode,
            stderr=result.stderr,
            stdout=result.stdout,
            model_echo=getattr(result, "model_echo", None),
            usage=getattr(result, "usage", None),
        )

    def _timed_attempt(provider_name: str) -> tuple[MemberExecutionResult, dict]:
        started, t0 = now_iso(), time.monotonic()
        result = _run_member_once(provider_name)
        return result, {"started_at": started, "seconds": round(time.monotonic() - t0, 1),
                        "ended": (result.error_payload or {}).get("reason") or "ok"}

    def _run_member(provider_name: str) -> MemberExecutionResult:
        first, t1 = _timed_attempt(provider_name)
        reason = (first.error_payload or {}).get("reason")
        if reason not in _RETRYABLE_MEMBER_FAILURES:
            first.timings = [t1]
            if first.error_payload is not None:
                first.error_payload = {**first.error_payload, "timings": [t1]}
            return first
        second, t2 = _timed_attempt(provider_name)
        second.retried_after = str(reason)
        second.timings = [t1, t2]
        if second.error_payload is not None:
            second.error_payload = {**second.error_payload,
                                    "retried_after": str(reason), "attempts": 2,
                                    "timings": [t1, t2]}
        return second

    executions: dict[str, MemberExecutionResult] = {}
    # The MCP session set in mcp_server.handle_call_tool (progress and log
    # notifications) must reach the worker threads.
    # Python's ThreadPoolExecutor doesn't propagate ContextVars to
    # workers by default. Each submit needs its OWN fresh context
    # copy — a single Context can only be entered once (ctx.run()
    # raises 'cannot enter context: already entered' if reused).
    import contextvars
    members_t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=max(1, len(member_providers))) as executor:
        future_map = {
            executor.submit(
                contextvars.copy_context().run, _run_member, provider_name
            ): provider_name
            for provider_name in member_providers
        }
        for future in as_completed(future_map):
            provider_name = future_map[future]
            executions[provider_name] = future.result()
    # Stop here: result processing below is not part of the member phase.
    members_seconds = round(time.monotonic() - members_t0, 1)
    raise_if_stopped()      # members killed on a stop are not failures, and no chairman is paid

    for provider_name in member_providers:
        execution = executions[provider_name]
        if execution.error_payload is not None:
            failed_members.append(provider_name)
            member_failures.append(execution.error_payload)
            continue
        assert execution.provider_config is not None
        # Identity-triple stamping (#239 extended to the behavioral stream,
        # 2026-07-14): the disagreement ledger joins claims to member models,
        # and effort was the missing leg — every unstamped council is
        # behavioral data that can never gain effort fidelity later.
        from .providers import _effective_effort
        from .providers import effort_provenance as _effort_source
        _model, _source, _label = stamp_member_model(
            execution.provider_config,
            member_model_overrides.get(provider_name),
            execution.model_echo,
        )
        member = CouncilMemberResult(
            provider=provider_name,
            model=_model,
            session_id=None,
            output_text=execution.output_text,
            metadata={
                "returncode": execution.returncode,
                "stderr": execution.stderr,
                "stdout": execution.stdout,
                "effort": _effective_effort(execution.provider_config),
                "effort_source": _effort_source(execution.provider_config),
                "model_source": _source,
                "model_label": _label,
                # Absent when the CLI reported nothing. to_dict() drops None,
                # so "no cost recorded" and "cost was zero" stay distinguishable.
                "usage": execution.usage,
                # Present only when the first attempt failed and this answer came
                # from the single retry -- so a recovered member is visible.
                "retried_after": execution.retried_after,
                "timings": execution.timings,
            },
        )
        member_results.append(member)

    if not member_results:
        # Each member's own reason ("codex usage limit reached, resets 4:12 AM"), not just its
        # name: the agent relaying this can then tell the user what actually happened.
        reasons = "; ".join(
            f"{f.get('provider')}: {_failure_detail(f)}" for f in member_failures if isinstance(f, dict))
        raise ProviderError(
            f"All council members failed ({reasons or ', '.join(failed_members)}). "
            "Cannot proceed with zero successful responses."
        )

    primary_model = _provider_model(chairman_config, primary_model_override)
    synthesis_prompt = render_primary_council_prompt(bundle, member_results)
    primary_prompt = synthesis_prompt or (render_member_prompt(bundle) if not member_results else "")

    # --- Primary synthesis with failure handling + chairman fallback ---
    update_synthesis_progress(state_token, "running")
    chairman_t0 = time.monotonic()
    synthesis_failure: dict[str, object] | None = None
    # Chairman fallback: if the primary chair is rate-limited / exhausted,
    # synthesize with the next enabled provider. primary_provider/_model are
    # reassigned to whoever actually chaired.
    synthesis_output, sections, synthesis_error, primary_provider, primary_model = (
        _synthesize_with_fallback(
            primary_prompt, config, primary_provider, primary_model, cwd, state_token, member_providers,
            [m.provider for m in member_results],
        )
    )
    chairman_seconds = round(time.monotonic() - chairman_t0, 1)
    raise_if_stopped()
    if synthesis_error:
        synthesis_failure = {
            "provider": primary_provider,
            "stage": "primary_synthesis",
            "reason": "all_chairmen_failed",
            "error": synthesis_error,
        }

    differences = []
    if "differences" in sections:
        differences = [
            line.strip("- ").strip()
            for line in sections["differences"].splitlines()
            if line.strip()
        ]
    needs_followup = None
    if "followup" in sections:
        # The answer itself, not a word in a sentence: "No migration is needed" says nothing about a follow-up.
        said = re.match(r"\W*(yes|true|no|false)\b\s*(?:[^\w\s]|$)", sections["followup"].lower())
        needs_followup = said.group(1) in ("yes", "true") if said else None

    # Only the structured winner counts, and only a lab that answered can be it. Scanning the prose matched labs
    # mentioned in passing.
    routing_label, winner_provider, routing_label_error = read_verdict(
        synthesis_output, [m.provider for m in member_results], [*member_providers, *config.providers])
    if routing_label is not None:
        try:
            update_synthesis_progress(state_token, "done", output_text=synthesis_output, routing_label=routing_label.to_dict())
        except Exception:
            pass

    final_metadata: dict = {
        "cwd": str(cwd),
        "failed_members": failed_members,
        "member_failures": member_failures,
        # §2 of the compression-turn plan. Framing is a property of the COUNCIL
        # (every member answers the same rendered prompt), so it is recorded
        # here rather than per member. DisagreementPattern already carries
        # council_id, so the ledger-key change (§2's schema half, still not
        # built) has the join it needs whenever it is funded.
        "framing": member_prompt_framing(bundle),
        # Wall time of the parallel member phase (the slowest attempt chain)
        # and of the chairman, fallback chairs included. Per-attempt detail is
        # on each member's metadata.timings and each failure's timings.
        "timings": {"members_seconds": members_seconds, "chairman_seconds": chairman_seconds},
        "chairman_format": chairman_format(),
    }
    if synthesis_error:
        final_metadata["synthesis_error"] = synthesis_error
        final_metadata["synthesis_failure"] = synthesis_failure
    else:
        # The winning chair (possibly a fallback) returned usable output.
        final_metadata["primary_returncode"] = 0
        final_metadata["primary_stderr"] = ""
        final_metadata["parsed_sections"] = sections
        # Record who ACTUALLY chaired (reassigned on fallback) for honesty.
        final_metadata["chairman_provider"] = primary_provider
    if routing_label_error:
        final_metadata["routing_label_error"] = routing_label_error

    final_outcome = create_council_outcome(
        bundle=bundle,
        primary_provider=primary_provider,
        member_results=member_results,
        primary_model=primary_model,
        agreement_score=None,
        winner_provider=winner_provider,
        winner_model=next((m.model for m in member_results if m.provider == winner_provider), None),
        needs_followup=needs_followup,
        differences=differences,
        synthesis_output=synthesis_output,
        synthesis_prompt=synthesis_prompt,
        routing_label=routing_label,
        metadata=final_metadata,
    )
    outcome_path = save_council_outcome(final_outcome)
    review_path = write_council_page(bundle, final_outcome)

    finalize_council_run_state(
        state_token,
        status="completed",
        council_id=final_outcome.council_run_id,
        review_path=str(review_path) if review_path else None,
    )
    # After the record: a run stopped while this sends was filed as canceled, with no link to its saved verdict.
    # The only council_complete / activation("council") emit. Its last callers went with the
    # chain and consensus modes on 2026-07-22, and the tests called the helper directly, so
    # councils sent nothing for three months while the suite stayed green.
    _emit_council_telemetry(final_outcome)

    return CouncilRunResult(
        outcome=final_outcome,
        outcome_path=outcome_path,
        review_path=review_path,
    )
