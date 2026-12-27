from __future__ import annotations

import os

import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .children import Stopped
from .config import _CLI_OF_BINARY, ProviderConfig, _binary, _cli_of
from .provider_quota import exhausted, limit_lifted, usage_wall
from .runtime_env import run_with_runtime_env, which_on_runtime_path
from .utils import for_terminal


# Defense-in-depth ceiling for any single provider invocation. The real bug
# we hit was inherited-stdin causing codex to block forever; that's fixed by
# `input=""` in `_run_command`. This timeout catches anything else that goes
# wrong (network, model server hang, etc.) without holding up the council.
# 8 minutes was described here as "comfortable headroom for codex on xhigh on a
# hard prompt", with a single member taking longer being "almost certainly
# stuck". MEASURED FALSE on council_2797722d0cf6e1e3 (2026-08-18): on a long
# premise-review task BOTH claude and codex hit 480.1s and were killed, while
# Gemini 3.7 Flash finished. They were not stuck, they were thinking — and the
# council degraded to ONE member whose only distinction was being the fastest,
# then named that member the winner. A timeout that selects on speed does not
# produce a weak council, it produces a fake one.
#
# So the ceiling is now overridable for the tasks that genuinely need it, and
# the default stays put because raising it globally makes a truly stuck member
# hold up every council instead.
def _seconds_per_answer() -> float:
    """TRINITY_PROVIDER_TIMEOUT_SECONDS, or eight minutes when that is no time a run could take."""
    try:
        asked = float(os.environ.get("TRINITY_PROVIDER_TIMEOUT_SECONDS") or 0)
    except ValueError:
        asked = 0
    return asked if 0 < asked < float("inf") else 8 * 60


DEFAULT_PROVIDER_TIMEOUT_SECONDS = _seconds_per_answer()


@dataclass
class ProviderResult:
    provider: str
    stdout: str
    stderr: str
    returncode: int
    elapsed_seconds: float = 0.0
    # GROUND TRUTH when the CLI states it. Trinity used to record
    # `providers.<name>.model` from config as "the model that answered", which
    # for a provider invoked WITHOUT --model is a static label, not an
    # observation — and nothing verified it or warned. Measured 2026-08-17:
    # codex prints `model: gpt-5.5` on stderr and it was being discarded, while
    # claude and antigravity print nothing at all, so their labels have no
    # ground truth behind them whatsoever. None here means "not stated".
    model_echo: str | None = None
    # What the run COST, when the CLI reports it. claude states dollars and a
    # token breakdown under `--output-format json`; codex states a token total
    # on stderr; agy states nothing. None means "the CLI did not say", never
    # zero -- a zero here would read as free (2026-09-03, plan item 1B).
    usage: dict | None = None


class ProviderError(RuntimeError):
    pass


_MODEL_ECHO = re.compile(r"(?im)^\s*model:\s*([A-Za-z0-9][\w.\-]*)\s*$")


def _claude_envelope(s: str) -> dict | None:
    """The result object Claude Code printed: the whole output, or a line of its own among notices before or after
    it. On a line of its own it must say it is one (`"type": "result"`): an answer in plain text may end with a
    JSON example, and unwrapping that turned "I vote FAIL" into the PASS it quoted. An answer may be JSON too, so
    `is_error` alone makes none; with a list of `errors` beside it, it does."""
    import json as _json
    for i, text in enumerate([s, *map(str.strip, reversed(s.splitlines()))]):
        try:
            d = _json.loads(text) if text.startswith(("{", "[")) else None
        except ValueError:
            continue
        if isinstance(d, list):
            d = d[-1] if d else None
        if isinstance(d, dict) and (d.get("type") == "result" or i == 0 and (
                "result" in d or "is_error" in d and isinstance(d.get("errors"), list))):
            return d
    return None


def parse_claude_json(stdout: str | None) -> dict | None:
    """Unwrap `claude -p --output-format json`, or None if this is not that.

    Returns `{text, usage, model}`. `text` is the `result` field, which is where
    JSON mode moves the answer -- the reason this switch was deferred until it
    could be made deliberately rather than as a side effect (see
    `claude_settings_model`). Every failure path returns None so the caller
    keeps the raw stdout: a CLI output-format change must not break dispatch on
    the most-used provider.
    """
    s = (stdout or "").strip()
    try:
        d = _claude_envelope(s)
        if d is None:
            return None
        # A failed run can come without `result` (error_max_turns): its reason is in `errors`. Read as
        # "not an envelope", the raw JSON went on as the member's answer (release sweep, 2026-12-26). Any
        # one sign of failure is enough: `is_error: 1` or "true", or an error subtype beside a partial result.
        failed = str(d.get("is_error") or "").lower() not in ("", "false", "0", "no") \
            or str(d.get("subtype")).startswith("error")
        text = d.get("result")
        if failed:
            errors = d.get("errors") if isinstance(d.get("errors"), list) else []
            # Marked as errors: what stopped the run is read from them, not from a partial answer about limits.
            text = "\n".join([str(text), *(f"ERROR: {e}" for e in errors if e)]) if text else \
                "; ".join(str(e) for e in errors if e) or str(d.get("subtype") or "failed, no reason given")
        u = d.get("usage") if isinstance(d.get("usage"), dict) else {}
        usage = {
            "cost_usd": d.get("total_cost_usd"),
            "input_tokens": u.get("input_tokens"),
            "output_tokens": u.get("output_tokens"),
            "cache_read_tokens": u.get("cache_read_input_tokens"),
            "cache_creation_tokens": u.get("cache_creation_input_tokens"),
            "source": "claude_json",
        }
        # GROUND TRUTH for claude at last. Until now claude echoed no model at
        # all, so every trust-ledger row for it carried an ASSUMED label with
        # nothing behind it. `modelUsage` keys the models that actually ran.
        # ...but `modelUsage` can hold SEVERAL models. Claude Code runs a small
        # model for background work (titles, summaries) alongside the one that
        # answered, and this used to take `next(iter(...))` -- whichever landed
        # first in the dict. On 2026-09-16 that surfaced as claude-haiku-4-5
        # while the answer itself said "Claude Fable 5.1", and because the
        # substitution guard compares the requested model against this echo, a
        # HEALTHY member was dropped from every council as an impostor. The
        # guard was right to act on what it was told; it was told wrong.
        #
        # The model that ANSWERED is the one that generated the output tokens.
        # Background helpers produce few or none. Ties and missing counts fall
        # back to dict order, which is no worse than before.
        model = None
        mu = d.get("modelUsage")
        if isinstance(mu, dict) and mu:
            def _out_tokens(v):
                n = v.get("outputTokens") if isinstance(v, dict) else 0
                return n if isinstance(n, (int, float)) else 0      # a count this cannot read must not hide `failed`
            # AND "MOST TOKENS" IS ALSO A GUESS. Replacing first-in-dict with
            # biggest-producer fixed the observed case and kept the shape: a
            # terse answer (20 tokens) beside a chatty helper (100) records the
            # HELPER. Found by an Astra audit hours after that fix shipped.
            #
            # One producer is an observation. Several is ambiguity, and the
            # honest report is None -- the substitution guard treats a missing
            # echo as "nothing to compare" and leaves the member alone, so
            # uncertainty costs a stamp rather than a healthy council member.
            producers = [(k, v) for k, v in mu.items() if _out_tokens(v) > 0]
            if len(producers) == 1:
                name, stats = producers[0]
            elif not producers and len(mu) == 1:
                name, stats = next(iter(mu.items()))
            else:
                name, stats = None, None
            if isinstance(stats, dict):
                model = stats.get("canonicalModel")
            model = model if model and isinstance(model, str) else name
        return {"text": str(text or ""), "usage": usage, "model": model, "is_error": failed}
    except Exception:
        return None


_CODEX_TOKENS = re.compile(r"tokens\s+used\s*[\r\n]+\s*(\d[\d,]*)", re.I)


def parse_codex_usage(blob: str | None) -> dict | None:
    """codex prints `tokens used` then a comma-grouped total. No cost figure.

    Returns cost_usd=None rather than multiplying tokens by a price nobody
    measured. The meters are NOT comparable across CLIs: codex's total appears
    to exclude the cache reads that dominate claude's count (res_116).
    """
    if not blob:
        return None
    counts = _CODEX_TOKENS.findall(blob)       # the last one: a file codex printed can hold the words too
    if not counts:
        return None
    return {"cost_usd": None, "total_tokens": int(counts[-1].replace(",", "")),
            "source": "codex_stderr"}


def parse_model_echo(stderr: str | None) -> str | None:
    """The model a CLI SAYS it used, or None when it says nothing.

    Only `codex exec` currently announces one (`model: gpt-5.5` on stderr).
    `claude -p` and `agy -p` announce nothing, which is exactly why their
    recorded model is an assumption rather than an observation.
    """
    if not stderr:
        return None
    m = _MODEL_ECHO.search(stderr)
    return m.group(1) if m else None


class BaseProvider:
    def __init__(self, config: ProviderConfig) -> None:
        self.config = config

    def run(self, prompt: str, cwd: Path) -> ProviderResult:
        raise NotImplementedError

    def _ensure_binary(self) -> None:
        binary = self.config.command[0]
        # Resolve against the SAME enriched PATH the dispatch executes with
        # (which_on_runtime_path → build_runtime_env: venv bin + ~/.local/bin +
        # /opt/homebrew/bin + /usr/local/bin, then the inherited PATH). A bare
        # shutil.which here used to REJECT a provider that IS installed and
        # runnable — e.g. a Homebrew CLI under a GUI-launched IDE whose MCP server
        # inherits a stripped PATH lacking /opt/homebrew/bin — defeating the very
        # injection that lets _run_command find it. Gate must match execution.
        if which_on_runtime_path(binary) is None:
            raise ProviderError(f"Provider binary not found: {binary}")

    def _run_command(
        self,
        command: list[str],
        cwd: Path,
        *,
        prompt: str = "",
        timeout: float | None = DEFAULT_PROVIDER_TIMEOUT_SECONDS,
    ) -> ProviderResult:
        """`prompt` goes in on stdin. As an argument every user of the machine could read it in the process list
        for as long as the run took, and a long one was refused ("Argument list too long")."""
        self._ensure_binary()
        t0 = time.monotonic()
        try:
            # Never the inherited stdin: Codex waited 30 minutes for more prompt from it.
            completed = run_with_runtime_env(
                command,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=timeout,
                input=prompt,
            )
        except subprocess.TimeoutExpired as exc:
            elapsed = time.monotonic() - t0
            # The partial output arrives as BYTES even in text mode, and was discarded. It is
            # kept in the failure detail, not used as the answer: a reply cut off mid-thought
            # must not reach the chairman as if it were complete.
            partial = exc.stdout or b""
            if isinstance(partial, bytes):
                partial = partial.decode("utf-8", "replace")
            partial = partial.strip()
            detail = f"Timed out after {elapsed:.1f}s"
            if partial:
                detail += f"; partial output: {partial[:300]}"
            return ProviderResult(
                provider=self.config.name,
                stdout="",
                stderr=detail,
                returncode=-1,
                elapsed_seconds=elapsed,
            )
        elapsed = time.monotonic() - t0
        out, err = completed.stdout.strip(), completed.stderr.strip()
        # codex prints the prompt back on stderr, where the failure readers look: a diff that mentions a rate
        # limit then parked the lab, and a prompt that says `model: x` named the model.
        for part in (*command, prompt):
            if len(part) >= 40:
                err = err.replace(part.strip(), "(the prompt)")
        usage = None
        model_echo = parse_model_echo(err) if _cli_of(self.config) == "codex" else None      # no other CLI says it there
        # claude answers in JSON when asked to; unwrap it back to prose so every
        # existing consumer of stdout is unaffected, and keep the cost and the
        # model it reports. A parse miss keeps raw stdout untouched.
        parsed = parse_claude_json(out) if _cli_of(self.config) == "claude" else None
        rc = completed.returncode
        if parsed is not None:
            # The envelope parsed, so its `result` IS the answer, empty or not; the
            # raw JSON used to stand in for an empty result and read as an answer.
            out = parsed["text"].strip()
            usage = parsed["usage"]
            model_echo = parsed["model"] or model_echo
            if parsed["is_error"]:
                # claude reports a failed run (credit wall, auth, API error) as
                # is_error with the reason in `result` and exit 0. The reason is
                # an error, not an answer: it goes to stderr, where every caller's
                # failure path (quota detection, member and chair fallback) reads
                # it, and the run fails. council_04b782978684464a named this.
                # Last, because what stopped a CLI is read from the end of its stderr.
                err = "\n".join(x for x in (err, out) if x)
                out, rc = "", rc or 1
        elif _cli_of(self.config) == "codex":
            usage = parse_codex_usage(out + "\n" + err)
        return ProviderResult(
            provider=self.config.name,
            stdout=out,
            stderr=err,
            returncode=rc,
            elapsed_seconds=elapsed,
            model_echo=model_echo,
            usage=usage,
        )


def _effective_model(config: ProviderConfig) -> str | None:
    """Return the configured model for this provider. Use CLI aliases
    like Claude's `'opus'` in config.json to track latest."""
    return config.model


def model_provenance(config: ProviderConfig, echo: str | None = None) -> str:
    """How much is the recorded model worth? `echoed` > `pinned` > `assumed`.

    The distinction exists because Trinity recorded `config.model` as "the model
    that answered" and every row looked equally trustworthy. It is not:

      echoed   the CLI stated it (codex prints `model: gpt-5.5` on stderr).
               An OBSERVATION.
      pinned   argv carries --model, so the value is enforced even though the
               CLI never confirms it. A guarantee about the request.
      configured  read from the PROVIDER'S OWN settings file -- the model it
               will use, straight from the CLI's config rather than Trinity's.
               Weaker than `echoed` (not an observation of the run that
               happened) and stronger than `assumed` (nothing is being taken on
               faith). agy WAS the case that needed it: until 2026-09-04 its CLI
               had no --model flag, so nothing could be pinned and the CLI never
               echoes, leaving its settings.json as the only honest source. agy
               now has the flag and Trinity injects it, so antigravity reads
               `pinned`; this rung stays for any provider still in that shape.
      assumed  none of the above. `claude -p` announces nothing and is invoked
               without --model, so the label is a static string that a settings
               alias or a hand-edit can silently falsify. Exactly how a window
               of Gemini Flash councils got filed under 3.1 Pro.
    """
    if echo:
        return "echoed"
    if _has_model_flag(list(config.args or [])) or injects_model_flag(config):
        return "pinned"
    if settings_model(config):
        return "configured"
    return "assumed"


def injects_model_flag(config: ProviderConfig) -> bool:
    """Does the DISPATCH add `--model`, even though config.args does not carry it?

    This existed as a hole rather than a decision. `model_provenance` inspected
    config.args only, while CLIProvider injects `--model` for claude at dispatch
    time -- so claude rows were stamped `assumed` when the flag was on the command
    line the whole time. The provenance ladder was reading the CONFIG where the
    thing it describes is the INVOCATION.

    Mirrors CLIProvider's own condition. If that condition moves, this must move
    with it; the pairing is asserted by test_claude_is_pinned_by_injection.
    antigravity joined 2026-09-04 when agy gained a --model flag.

    CODEX joined 2026-09-11, and it had been wrong since the ladder was written.
    `CodexProvider.run` has always appended `--model <model>` when args do not
    already carry it -- the same injection claude does -- but this predicate never
    listed codex, so every codex row stamped `assumed` while argv enforced the
    model the whole time. Exactly the hole this docstring describes for claude,
    left open in the seat next to it. Found when a founder asked why one seat's
    stamp disagreed with what the model answered: antigravity turned out already
    fixed and codex turned out quietly mislabelled.
    """
    if config is None or _cli_of(config) not in ("claude", "antigravity", "codex"):
        return False
    if not getattr(config, "model", None):
        return False
    return not _has_model_flag([*(getattr(config, "command", None) or []), *(getattr(config, "args", None) or [])])


def read_claude_settings_model() -> str | None:
    """The model `claude -p` will use, from claude's own ~/.claude/settings.json.

    Usually an ALIAS ("opus", "sonnet") rather than a full id, which is why the
    caller prefers Trinity's more precise label when the two AGREE and only
    overrides when they do not. An imprecise truth beats a precise falsehood, but
    there is no reason to accept the imprecision when both point the same way.

    Note what this is NOT: an observation of the run. `claude -p --output-format
    json` does report the model that actually answered, under
    `modelUsage.<model>.canonicalModel` (measured 2026-08-18) -- but switching the
    dispatch to JSON moves the answer text into a `result` field and breaks every
    consumer of stdout, on the most-used provider. That upgrade is worth making
    deliberately, not as a side effect of a provenance fix.
    """
    try:
        import json as _json

        path = Path.home() / ".claude" / "settings.json"
        if not path.exists():
            return None
        model = _json.loads(path.read_text()).get("model")
        return model if isinstance(model, str) and model else None
    except Exception:
        return None


def settings_model(config: ProviderConfig) -> str | None:
    """The model the provider's OWN config declares, or None.

    agy and claude both publish this; codex's ~/.codex/config.toml does too and is
    deliberately left out for now, because codex ECHOES its model on stderr and an
    observation outranks a config reading -- adding it would only matter when the
    echo is missing, which has not been observed.
    """
    if config is not None and _cli_of(config) == "antigravity":
        return read_agy_active_model_raw()
    # claude is deliberately NOT here. Trinity injects --model for claude, so its
    # settings.json cannot decide what runs and consulting it would only introduce
    # a value the dispatch overrides. read_claude_settings_model() is kept for
    # diagnostics -- knowing Trinity is overriding a user's chosen default is
    # useful -- but it must never feed the recorded model.
    return None


def _effective_effort(config: ProviderConfig) -> str | None:
    """Return the configured reasoning/thinking effort level.

    Per-provider valid values (we pass through verbatim — the CLI itself
    validates):
      - claude:       low / medium / high / xhigh / max (CLI flag --effort)
      - codex:        none / low / medium / high / xhigh
                      (-c model_reasoning_effort=<level>; xhigh added with
                      GPT-5.5 in Codex CLI 0.124+; "minimal" deprecated in
                      favor of "none"/"low" depending on the CLI version)
      - antigravity:  NONE at CLI invocation time — agy CLI exposes no flag.
                      The user picks via agy's `/model` slash command, which
                      persists to ~/.gemini/antigravity-cli/settings.json and
                      sticks across sessions. Trinity reads that file to
                      display the active model+effort, but can't set it
                      programmatically per-council (no CLI flag).

    Trinity stores this on ProviderConfig.effort. agy users set it via
    `/model` inside agy; the live council card reads back the persisted
    selection so the chip shows the actual model+effort, not a guess.

    An explicit `-c model_reasoning_effort=<level>` in config.args WINS over
    config.effort at dispatch time (CodexProvider skips its own append when
    args already carry the override), so it must win here too — otherwise
    every surface that stamps identity (eval results' target_effort, the
    #239 triple) records an effort the CLI never ran. Found 2026-07-03: a
    config with args `-c model_reasoning_effort="xhigh"` + effort "high"
    dispatched xhigh but stamped high, corrupting cross-run comparability.
    """
    args = config.args or []
    for i, a in enumerate(args):
        if a == "-c" and i + 1 < len(args) and "model_reasoning_effort" in str(args[i + 1]):
            _, _, value = str(args[i + 1]).partition("=")
            value = value.strip().strip('"').strip("'")
            if value:
                return value
    return config.effort


def effort_provenance(config: ProviderConfig) -> str:
    """How trustworthy is the effort string this run will record?

    The model got this ladder first (`model_provenance`) after a window of
    Flash councils filed under 3.1 Pro. Effort had the same defect and no
    ladder: the founder's feedback doc (v3, 2026-08-24) reports a council that
    recorded "high" and ran xhigh, and the 2026-07-03 note on
    `_effective_effort` documents the same shape from the args-override side.

      pinned      argv enforces it. claude gets --effort injected; codex gets
                  -c model_reasoning_effort appended (or carries it in args,
                  which _effective_effort already treats as authoritative).
      configured  Trinity's config string, with NO enforcement at dispatch.
                  antigravity: agy exposes no effort flag — the user's /model
                  selection inside agy decides, and config.effort is a label
                  that can drift from it silently.
      unknown     no effort recorded at all.

    ANTIGRAVITY MOVED 2026-09-11, and this ladder had gone stale the same way
    `injects_model_flag` had for codex. agy still exposes no effort FLAG, but
    Trinity now injects `--model`, and agy's level lives INSIDE the SKU
    (`gemini-3.8-flash-high`). So the level is enforced at dispatch after all --
    by the model string rather than by a flag -- and reading `configured` there
    understated a row that argv actually pins.

    It is pinned only when the SKU really carries a level AND the config's
    effort field AGREES with it. A field saying `low` beside a `-high` SKU is
    not a weaker guarantee, it is a MISLABEL: the row would record `low` for a
    dispatch that runs high. Nothing guarded that before; it reads `mismatch`
    now, which is louder than `configured` and is meant to be.
    """
    if config is None or not _effective_effort(config):
        return "unknown"
    cli = _cli_of(config)
    if cli in ("claude", "codex"):
        return "pinned"
    if cli == "antigravity" and injects_model_flag(config):
        sku_level = sku_effort(getattr(config, "model", None))
        if sku_level:
            return "pinned" if sku_level == str(_effective_effort(config)).lower() else "mismatch"
    return "configured"


# The effort levels agy encodes in a model SKU. Conservative on purpose: an
# unrecognised suffix means the SKU carries no level, not that it carries a
# strange one -- guessing there would invent a stamp.
_SKU_EFFORTS = ("xhigh", "high", "medium", "low", "minimal")


def sku_effort(model: str | None) -> str | None:
    """The effort level baked into a model SKU, or None.

    agy has no --effort flag; `gemini-3.8-flash-high` IS the high-effort model.
    Matching is on the trailing segment only, so `gemini-3.8-flash` returns None
    rather than pattern-matching `flash` into something it is not.
    """
    if not model:
        return None
    tail = str(model).strip().lower().rsplit("-", 1)[-1]
    return tail if tail in _SKU_EFFORTS else None


def is_model_substitution(requested: str | None, echoed: str | None) -> bool:
    """Did the CLI answer as a DIFFERENT model than the one argv pinned?

    Trinity asked for `claude-fable-5-1` on 2026-09-11, the CLI was out of
    credits for it, and the row came back echoing `claude-haiku-4-5`. The stamp
    was right -- echo outranks the config label -- but the COUNCIL still
    counted a member. A silent downgrade is worse than a failure, because the
    council looks complete: three answers, one of them from a model nobody
    chose, and the ledger cell keyed to whatever answered.

    A longer, more specific echo (a dated build, a level) or a shorter, coarser one (a
    family name) is the SAME model identified differently, and must not trip
    this -- a guard that fires on aliasing would fail every healthy council. So the names are compared
    part by part: the version has to be the same number (`gpt-5.1` is not `gpt-5.10`, nor `gpt-5`), a word in the
    echo that was not asked for is another model (`gpt-5` answered by `gpt-5-mini`), and so is a size that is
    missing from it. An alias without a number (`opus`) names a family, so any model of that family answers it.
    """
    asked, answered = _model_parts(requested), _model_parts(echoed)
    if not any(asked) or not any(answered) or asked == (frozenset({"default"}), ()):
        return False          # nothing to compare is not evidence of a swap
    (words, version), (echo_words, echo_version) = asked, answered
    if not version and (alias := next((f for f in _CLAUDE_FAMILIES if any(f in w for w in words)), None)):
        return alias not in echo_words
    if version and echo_version and version != echo_version:
        return True
    return bool(echo_words - words or (words - echo_words) & _SIZES)


_CLAUDE_FAMILIES = ("opus", "sonnet", "haiku", "fable")
_SIZES = frozenset({"mini", "nano", "micro", "lite", "pro", "max", "turbo"})
# What a CLI may leave out or add without meaning another model: the maker, a build, a context size, a level.
_MODEL_NOISE = re.compile(r"\[?\d+[mk]\]?\b|\bv\d+\b|\b20\d\d-\d\d-\d\d\b|(?<=preview-)\d\d-\d\d\b|\b\d{3,}\b"
                          r"|\b(?:latest|preview|xhigh|high|medium|low|minimal|claude|gpt|gemini|models)\b")


def _model_parts(name: str | None) -> tuple[frozenset, tuple]:
    """(the words that name the model, its version): `claude-opus-5-5-20260101` is ({opus}, (5, 5))."""
    text = _MODEL_NOISE.sub(" ", str(name or "").lower().replace("_", "-"))
    version = [int(n) for n in re.findall(r"\d+", text)]
    while len(version) > 1 and version[-1] == 0:        # 5 and 5.0
        version.pop()
    return frozenset(re.findall(r"[a-z]+", text)), tuple(version)


def read_agy_active_model_raw() -> str | None:
    """The raw model SKU agy will ACTUALLY dispatch (e.g. ``"Gemini 3.5 Flash
    (High)"``), read from agy's own ``~/.gemini/antigravity-cli/settings.json``.

    HISTORICAL as the primary source: agy gained a ``--model`` flag and Trinity
    now injects it, so ``config.model`` is enforced at dispatch and this file no
    longer decides what runs. Kept as a diagnostic — knowing Trinity overrides a
    user's chosen default is worth surfacing — and as the fallback for any
    invocation that does not pin. Returns
    ``None`` on any miss (file absent, unknown key, parse error) so callers
    degrade quietly to ``config.model``. The schema isn't public, so we probe a
    few likely keys.
    """
    try:
        import json as _json

        path = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
        if not path.exists():
            return None
        settings = _json.loads(path.read_text())
        model = (
            settings.get("defaultReasoningModel")
            or settings.get("reasoningModel")
            or settings.get("model")
        )
        return model if isinstance(model, str) and model else None
    except Exception:
        return None


def dispatched_model(config: ProviderConfig) -> str | None:
    """The model that will ACTUALLY run for this provider — what eval/council
    must RECORD (the recorded == dispatched invariant). For antigravity this is
    ``config.model`` when it is pinned on the argv, and agy's settings.json
    selection only when nothing is pinned (``config.model`` was a dead value
    for agy until its CLI gained a --model flag); for every other provider it
    is ``config.model``.
    """
    if _cli_of(config) == "antigravity" and not injects_model_flag(config):
        # Settings decide ONLY when nothing is pinned. Trinity began injecting
        # --model for agy on 2026-09-04, and from that moment reading settings
        # here would record a model the argv overrode -- the same mistake this
        # function's own docstring warns about for claude, arriving at agy from
        # the other direction. Reachable whenever config.model is empty, which
        # is exactly when settings really are the only source.
        agy_model = read_agy_active_model_raw()
        if agy_model:
            return agy_model
    # claude is NOT the agy case, and an earlier version of this function treated
    # it as one. CLIProvider INJECTS `--model <config.model>` for claude at
    # dispatch (see inject_model), so config.model is not a hopeful label -- it is
    # the flag the CLI receives, and it OVERRIDES whatever ~/.claude/settings.json
    # says. Reading those settings here and returning them would record a model
    # Trinity did not dispatch, i.e. make the row LESS true in the name of
    # provenance. The founder's question "if the claude default is changed, would
    # it be recorded correctly?" has the answer: changing it does not affect
    # Trinity at all, because Trinity pins over it.
    return config.model


# Provider-specific flags that turn an agentic CLI invocation into a plain
# one-shot COMPLETION — no MCP servers, no tools, no agent loop. A caller sets
# `clean_completion=True` so a prompt is *answered*, not *executed*: without these,
# `claude -p` inherits the user's full ~/.claude.json (6 MCP hosts + tools) and a prompt
# that says "look at the live app" makes the model try to USE the browser and hang (#270).
# No settings sources either: measured 2026-10-31 (council_87d1359eee8105aa
# asked), these flags without `--setting-sources ""` still put the user's
# global ~/.claude/CLAUDE.md in the context of a run from an empty dir; with
# it, nothing. A cwd with project auto-memory still attaches its MEMORY.md
# index, so a caller that needs a sealed context also runs from an empty cwd.
_CLEAN_COMPLETION_FLAGS = {
    "claude": ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--setting-sources", "",
               "--disallowedTools", "*"],
}

# Every OTHER dispatch (council member, chairman, lens stage) reads but never
# acts. Members run with cwd in the user's repo while the host agent is editing
# it, and `claude -p` otherwise inherits the user's permission mode, allow rules
# and every MCP server in ~/.claude.json, Trinity's own included, so a member
# could edit the tree or start a nested council.
#
# Measured 2026-10-15 with real dispatches into a throwaway git repo (council
# council_34633698184fa40b asked for exactly this check): the shipped argv wrote
# the file; denying Bash blocked the write but also `git log`, a read members
# really use; `--permission-mode manual` still let `git tag` through the user's
# `Bash(git *)` allow rule. Plan mode keeps reads and shell reads, and with no
# setting sources no user or project allow rule can grant a write even if the
# model tries. Plan mode answered a council-shaped question in full (248 words).
_READ_ONLY_FLAGS = {
    "claude": ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--permission-mode", "plan", "--setting-sources", "",
               "--disallowedTools", "Edit,Write,NotebookEdit"],
}

# Config args that would undo `_READ_ONLY_FLAGS`: config args land after the
# prompt, and the later flag wins. Valued flags take one value; the tool lists
# are variadic and take every following arg up to the next flag.
# `--output-format` is no grant, but what reads the answer expects the form Trinity asks for.
_CLAUDE_GRANT_VALUED = {"--permission-mode", "--setting-sources", "--mcp-config", "--settings", "--output-format"}
_CLAUDE_GRANT_VARIADIC = {"--allowedTools", "--allowed-tools"}
_CLAUDE_GRANT_BARE = {"--dangerously-skip-permissions", "--allow-dangerously-skip-permissions"}


def _claude_args_without_grants(args: list[str]) -> list[str]:
    out: list[str] = []
    skip, variadic = False, False
    for a in args:
        if skip:
            skip = False
            continue
        if variadic:
            if not a.startswith("-"):
                continue
            variadic = False
        if a in _CLAUDE_GRANT_VALUED:
            skip = True
            continue
        if a in _CLAUDE_GRANT_VARIADIC:
            variadic = True
            continue
        if a in _CLAUDE_GRANT_BARE or any(a.startswith(f + "=") for f in
                                         _CLAUDE_GRANT_VALUED | _CLAUDE_GRANT_VARIADIC):
            continue
        out.append(a)
    return out


def _without_grants(cli: str, args: list[str]) -> list[str]:
    """The user's own command or arguments without what would let the run act."""
    if cli == "claude":
        return _claude_args_without_grants(list(args))
    if cli == "antigravity":        # one dash or two; `--sandbox=false` would undo the one Trinity adds
        return [a for a in args if not a.startswith("-")
                or a.lstrip("-").partition("=")[0] not in ("dangerously-skip-permissions", "sandbox")]
    return list(args)


_ZWSP = "\u200b"
_FILE_MENTION = re.compile(r"(?<!\w)@(?=[^\s\u200b])")   # a defused @ is skipped, so it is idempotent


def without_file_mentions(prompt: str) -> str:
    """The prompt with every `@` that could start a file mention defused.

    `claude -p` reads `@<path>` in the PROMPT TEXT as a file mention and attaches the file before the
    model runs: no tool call, no permission check, so plan mode and `--disallowedTools "*"` do not stop
    it. Measured 2026-10-20 (Claude Code 2.1.304, a canary file, reader and member flags alike):
    `@/abs`, `@~/rel`, `@./rel`, `@rel` (against the cwd) and `@"quoted path"` attached, after a space
    or a backtick; `x@path`, `(@path`, `"@path` and a missing path did not; `@` followed by U+200B did
    not. A member's answer that quoted a curl command naming the Codex auth file after an at-sign sent
    that file's tokens to the API inside the chairman's prompt (res_197). Every prompt Trinity sends carries text it did not write
    (member answers, diffs, transcripts), so the defusing is unconditional: a zero-width space after
    every `@` not preceded by a word character, wider than the measured rule so a CLI that widens its
    rule stays covered. agy and codex did not attach on the same probe. When anything was defused a
    closing note says so, so a reader does not report the inserted character as a defect in a diff.
    """
    out, n = _FILE_MENTION.subn("@" + _ZWSP, prompt)
    return out + _DEFUSED_NOTE if n else out


_DEFUSED_NOTE = ("\n\n(Trinity put an invisible U+200B after each at-sign above so the CLI does not "
                 "attach files. It is not in the source.)")


def without_read_only_flags(config: ProviderConfig) -> bool:
    """A program Trinity does not know, so it runs exactly as the user configured it."""
    return config.type == "cli" and _cli_of(config) not in _CLI_OF_BINARY.values()


class CLIProvider(BaseProvider):
    clean_completion: bool = False

    def run(self, prompt: str, cwd: Path) -> ProviderResult:
        cli = _cli_of(self.config)
        if cli == "codex":          # `type: cli`, or a second Codex under its own name: one way to contain it
            twin = CodexProvider(self.config)
            twin.clean_completion = self.clean_completion
            return twin.run(prompt, cwd)

        # Every CLI dispatch, keyed on nothing: a provider configured under another name can still run
        # `claude`, and the transform is harmless for a CLI that does not attach. The
        # transcript holds this spelling, so the ingest guard records it.
        prompt = without_file_mentions(prompt)

        # This subprocess writes a transcript the ingest pipeline will later
        # scan as role=user text. Record the dispatch hash so the ingest gate
        # can tell Trinity's own echo from the founder typing (corpus
        # self-pollution fix, 2026-06-09: a quoted founder prompt is
        # invisible to every shape filter).
        from .dispatch_ledger import record_dispatched_prompt

        record_dispatched_prompt(prompt)
        command = _without_grants(cli, self.config.command)
        # Inject --model BEFORE the prompt-consuming flag (e.g. -p, --prompt).
        # If the last token of `command` is a flag, --model goes in front of it
        # so the prompt sits immediately after -p. Putting --model between -p
        # and the prompt makes Gemini fail with "Not enough arguments following: p".
        model = _effective_model(self.config)
        effort = _effective_effort(self.config)
        # Inject claude's --effort flag too (low/medium/high/xhigh/max).
        # Only Claude's CLI supports this — agy CLI has no equivalent
        # (Antigravity bakes the level into the model SKU and only
        # exposes selection via the IDE dropdown). Skip for non-claude
        # CLIProvider instances.
        inject_effort = (
            effort
            and cli == "claude"
            and "--effort" not in command
            and "--effort" not in self.config.args
        )
        # Compute the tail-flag once so both --model and --effort can
        # land BEFORE it. Walk-through:
        #   command = ["claude", "-p"]  →  tail = "-p"
        #   command = ["claude"]        →  tail = None
        tail: str | None = None
        if len(command) > 1 and command[-1].startswith("-"):
            tail = command.pop()
        # --model is injected for claude AND agy. agy was excluded because its
        # CLI genuinely had no --model flag and exited 2 if given one; that is
        # no longer true (verified 2026-09-04 against agy on the exact argv this
        # builds, `agy --model <sku> -p <prompt>`, exit 0). While it was true,
        # antigravity dispatched with NO model flag and whatever
        # ~/.gemini/antigravity-cli/settings.json happened to say is what ran —
        # so config.model was decorative for this provider and every council
        # recorded a value the invocation never enforced. Injecting pins it, and
        # lifts model_provenance from "configured" to "pinned".
        #
        # NOT extended to --effort for agy: its SKU carries the level as a
        # suffix ("gemini-3.8-flash-high"), which the CLI treats as complete —
        # a bare "gemini-3.8-flash" is what requires --effort. Passing both
        # would be two mechanisms for one value, the 2026-07-04 stamp bug.
        if model and injects_model_flag(self.config):
            command.extend(["--model", model])
        if inject_effort:
            command.extend(["--effort", effort])
        # #270: clean-completion mode (eval dispatch) — strip MCP + tools so the
        # item is answered, not executed agentically. Flags land before the
        # prompt-consuming tail flag, like --model/--effort.
        # 1B: ask claude for JSON so the run reports its cost and the model
        # that actually answered. parse_claude_json unwraps `result` back into
        # stdout, so consumers see prose exactly as before. Placed with the
        # other pre-tail flags because --output-format takes a value and must
        # not land between -p and the prompt.
        if cli == "claude" and "--output-format" not in command:
            command.extend(["--output-format", "json"])
        if self.clean_completion:
            command.extend(_CLEAN_COMPLETION_FLAGS.get(cli, []))
        else:
            command.extend(_READ_ONLY_FLAGS.get(cli, []))
        # A COUNCIL MEMBER MUST NOT ACT EITHER. agy has no tool-deny flag, so
        # `_CLEAN_COMPLETION_FLAGS` has no entry for it and the verify reader
        # path appends `--sandbox` by hand. The COUNCIL path never got that,
        # and the failure is silent in the worst way: on a short prompt Gemini
        # just answers, but on a long one it reaches for a tool, headless mode
        # denies it, and the member returns a permission error with EMPTY
        # output. Measured 2026-09-11 on council_2e54c56dacdcae08 — agy scored
        # 0 across every axis and the council degraded to one member plus a
        # chairman from the same seat, which is not a council at all.
        #
        # Restrictions only, never a grant: the prompt a member reads is
        # untrusted content, and this is the same reasoning that put readers
        # under --sandbox rather than a permission bypass.
        if cli == "antigravity":
            command.append("--sandbox")      # `_without_grants` took out the config's own spelling of it
        if tail is not None:
            command.append(tail)
        on_stdin = cli == "claude"      # agy and a program Trinity does not know take it as an argument
        if not on_stdin:
            command.append(prompt)
        command.extend(_without_grants(cli, self.config.args))
        result = self._run_command(command, cwd, prompt=prompt if on_stdin else "")
        if cli == "antigravity" and result and result.returncode and (gone := _NO_SUCH_GEMINI.search(result.stderr or "")):
            # agy lists every model it has after this, and the end of that list was all a card or a council kept of it.
            result.stderr = f"agy does not serve {gone[1]}. Run `trinity-local install --check`: it names one to set"
        return result


_NO_SUCH_GEMINI = re.compile(r"model (\S+) is not recognized as a known model")


def _has_model_flag(args: list[str]) -> bool:
    """Does argv already select a model, in ANY spelling Codex accepts?

    A module-level function rather than an inline test because the guard lives in
    run(), which dispatches a subprocess and so could not be tested — and an
    untestable guard is how the first version of it shipped wrong. Appending a
    second --model makes the CLI exit 2 with empty stdout, and the dispatch layer
    reports that as a MODEL failure rather than as bad argv we built ourselves,
    which is what made it expensive to diagnose.

    Four spellings, because getopt accepts all four: `--model X`, the `-m X`
    alias, joined `--model=X`, and clustered `-mX`. The first fix caught only the
    two separated forms.
    """
    for before, a in zip(["", *args], args):
        if a == "-m" and _binary(before).startswith("python"):
            continue                    # `python3 -m my_wrapper` names a module
        if a in ("--model", "-m") or a.startswith("--model="):
            return True
        if a.startswith("-m") and len(a) > 2 and not a.startswith("--"):
            return True
    return False


_CODEX_WRITE_FLAGS = {"--full-auto", "--dangerously-bypass-approvals-and-sandbox", "--yolo",
                      "--dangerously-bypass-hook-trust", "--approve-for-me"}
# Valued flags that would load or grant what the containment below removes: a profile layers a config
# with its own MCP servers, --enable can switch a disabled feature back on, --add-dir widens the sandbox.
_CODEX_GRANT_VALUED = {"--enable", "-p", "--profile", "--add-dir"}
# The only `-c` overrides config.json may pass, spelled exactly; every other `-c` is dropped. This was a
# denylist of pinned keys, and it lost to three spellings in a row (an attached `-cK=V`, a leading `=`,
# then Unicode whitespace codex may trim and the scrub did not): an allowlist cannot lose to a spelling.
# The shipped configs pass none of these; Trinity adds the effort itself.
_CODEX_ALLOWED_OVERRIDE = re.compile(r"(model_reasoning_effort|model_reasoning_summary|model_verbosity)=[\w.-]+")


def _codex_config_override(args: list[str], i: int) -> int:
    """How many args starting at i form a `-c` override config.json may not pass (0: not one, or allowed).
    `-c K=V`, `--config K=V`, `-cK=V` and `--config=K=V` are all overrides; a `-c` with no value is dropped
    too, or it would swallow the flag after it."""
    a = args[i]
    if a in ("-c", "--config"):
        if i + 1 >= len(args) or args[i + 1].startswith("-"):
            return 1                       # dangling: drop only the -c, keep the flag after it
        return 0 if _CODEX_ALLOWED_OVERRIDE.fullmatch(args[i + 1]) else 2
    value = a[len("--config="):] if a.startswith("--config=") else a[2:] if a.startswith("-c") and len(a) > 2 else None
    return 0 if value is None or _CODEX_ALLOWED_OVERRIDE.fullmatch(value) else 1

# Everything a "read-only" codex dispatch could still act with, measured 2026-10-20 on codex-cli 0.155.1
# (res_196, council_418bd4763624dcbf). `--sandbox read-only` governs the commands codex runs, nothing else:
#   * the user's MCP servers from ~/.codex/config.toml (here 9, ~280 tools: a JS REPL with the user's
#     permissions, GUI control, a browser, GitHub writes, a nested Trinity server) run outside the
#     sandbox; with the shell off, codex still read a file outside its cwd through one of them.
#     `-c mcp_servers={}` merges and strips nothing; --ignore-user-config drops them (auth stays).
#   * execpolicy rules: the user's `curl -fL` allow rule wrote a file outside the cwd under
#     --sandbox read-only; --ignore-rules blocked it.
#   * cloud connectors (apps), plugins, web search, browser and computer use, hooks, image generation.
# Features go off as `-c features.X=false`, not `--disable X`: an unknown name in --disable exits 1, so an
# upstream rename would take the Codex seat down, while -c tolerates it. The price is a silent no-op after a
# rename, which `codex_feature_gaps` reports in `install --check`. Sub-agents inherit all of it (probed).
CODEX_OFF_FEATURES = (
    "apps", "plugins", "remote_plugin", "plugin_sharing", "browser_use", "browser_use_external",
    "browser_use_full_cdp_access", "in_app_browser", "computer_use", "in_app_local_automation",
    "image_generation", "goals", "multi_agent", "hooks", "skill_mcp_dependency_install", "tool_suggest",
    "mentions_v2", "code_mode",
)
# code_mode_host is NOT on that list. It was (amd_0490, codex-cli 0.155.1), but from codex-cli 0.177.3 every
# shell and exec call routes through the code-mode host: with it off, each command a member ran failed closed
# ("code-mode host is disabled"), so council members answered without reading the repo
# while their argv still looked right (found 2026-12-14 by hq_149's pilot: both Codex patches guessed at files
# that did not exist). Probed on 0.177.3 under --sandbox read-only with it on: reads work; a write inside the
# cwd and one outside it were both denied, and the escalation requests rejected. `code_mode` itself (model code
# run in the host) stays off. Readers lose the host with the rest of their tools.
# A reader answers from what is in its prompt: no shell (0 of 1,646 verify sessions on disk made a tool
# call, council_418bd4763624dcbf), matching the tool-free Claude reader. apply_patch stays listed: under
# --sandbox read-only it wrote nothing inside or outside the cwd (probed).
CODEX_TOOL_FREE_FEATURES = ("shell_tool", "unified_exec", "view_image", "code_mode_host")


def codex_containment_args(*, tool_free: bool) -> list[str]:
    out = ["--ignore-user-config", "--ignore-rules"]
    for f in CODEX_OFF_FEATURES + (CODEX_TOOL_FREE_FEATURES if tool_free else ()):
        out += ["-c", f"features.{f}=false"]
    return out + ["-c", 'web_search="disabled"', "-c", 'shell_environment_policy.inherit="core"']


def codex_feature_gaps(listing: str) -> list[str]:
    """Names Trinity turns off that this codex's `codex features list` no longer knows (a rename)."""
    known = {line.split()[0] for line in listing.splitlines() if line.strip()}
    return [f for f in CODEX_OFF_FEATURES + CODEX_TOOL_FREE_FEATURES if f not in known]


def _codex_read_only_args(args: list[str]) -> list[str]:
    """Config args with every write grant removed and `--sandbox read-only` first.

    A module-level function for the same reason as `_has_model_flag`: the guard
    lives in run(), which dispatches a subprocess. Every spelling getopt accepts
    is scrubbed (`--sandbox X`, `-s X`, `--sandbox=X`, `-sX`), plus the flags
    that grant writes without naming the sandbox, because a scrub that missed
    one spelling would let the config's grant win (codex: later flag wins).
    Also dropped: flags that would load or re-enable what `codex_containment_args`
    removes (a profile, --enable, --add-dir), and every `-c` outside a short allowlist.
    """
    out: list[str] = []
    skip_next = False
    for i, a in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if a in ("--sandbox", "-s") or a in _CODEX_GRANT_VALUED:
            skip_next = True
            continue
        if a.startswith("--sandbox=") or (a.startswith("-s") and len(a) > 2 and not a.startswith("--")):
            continue
        if any(a.startswith(f + "=") for f in _CODEX_GRANT_VALUED if f.startswith("--")):
            continue
        if a in _CODEX_WRITE_FLAGS or a in ("--ignore-user-config", "--ignore-rules", "--"):
            continue                       # `--` would turn every flag after it into prompt text
        if a.startswith("-p") and len(a) > 2 and not a.startswith("--"):
            continue                       # -pPROFILE
        if n := _codex_config_override(args, i):
            skip_next = n == 2
            continue
        out.append(a)
    return ["--sandbox", "read-only", *out]


def _codex_command(command: list[str]) -> tuple[list[str], list[str]]:
    """(what starts codex, the options written after it). A write grant in `command` counts like one in `args`."""
    at = next((i for i, part in enumerate(command) if _binary(part) == "codex"), 0) + 1
    rest = list(command[at:])
    verb = next((v for v in ("exec", "e") if v in rest), None)
    if verb:
        rest.remove(verb)
    return [*command[:at], *([verb] if verb else [])], rest


class CodexProvider(BaseProvider):
    # Every codex dispatch is read-only. Incident 2026-07-13: an eval dispatch
    # with cwd inside this repo let `codex exec` under the configured
    # `--sandbox workspace-write` refactor 22 files unprompted, and the fix then
    # covered evals only. Councils kept the write sandbox ("they legitimately
    # read the project"), but reading needs no write grant: members and the
    # chairman ran with cwd in the user's repo while the host agent edited it.
    # The read-only sandbox and `codex_containment_args` apply to every dispatch;
    # `clean_completion` (verify readers, evals) also takes the shell away.
    clean_completion: bool = False

    def run(self, prompt: str, cwd: Path) -> ProviderResult:
        prompt = without_file_mentions(prompt)   # codex did not attach on the probe; uniform anyway
        # Same corpus self-pollution guard as CLIProvider.run — codex exec
        # writes ~/.codex session transcripts the ingest pipeline scans.
        from .dispatch_ledger import record_dispatched_prompt

        record_dispatched_prompt(prompt)
        command, own = _codex_command(self.config.command)
        args = _codex_read_only_args([*own, *self.config.args])
        if "--skip-git-repo-check" not in args:
            args.append("--skip-git-repo-check")
        model = _effective_model(self.config)
        if model and not _has_model_flag(args):
            args.extend(["--model", model])
        # Codex reasoning effort takes a TOML config override:
        #   codex exec -c model_reasoning_effort=xhigh
        # Valid values per Codex CLI 0.124+ docs:
        #   none / low / medium (default) / high / xhigh.
        # "xhigh" landed with GPT-5.5 in April 2026 — use it on hard
        # tasks where latency matters less ("the hardest asynchronous
        # agentic tasks or evals that test the bounds of model
        # intelligence" per OpenAI's release notes). Skip if the user
        # already passed -c model_reasoning_effort=... explicitly in
        # args; we don't want to layer two overrides.
        effort = _effective_effort(self.config)
        if effort:
            already_set = any(
                a == "-c" and i + 1 < len(args)
                and "model_reasoning_effort" in args[i + 1]
                for i, a in enumerate(args)
            )
            if not already_set:
                args.extend(["-c", f"model_reasoning_effort={effort}"])
        args.extend(codex_containment_args(tool_free=self.clean_completion))
        command.extend(args)
        command.append("-")             # "read the prompt from stdin"
        return self._run_command(command, cwd, prompt=prompt)


class MLXProvider(BaseProvider):
    def run(self, prompt: str, cwd: Path) -> ProviderResult:
        if not self.config.model:
            raise ProviderError("MLX provider requires a model name in config.")
        command = [
            *self.config.command,
            "--model",
            self.config.model,
            "--prompt",
            "-",                        # "read the prompt from stdin"
            *self.config.args,
        ]
        return self._run_command(command, cwd, prompt=prompt)


# Ollama's `run` streams a reasoning model's full chain-of-thought followed by
# a "...done thinking." sentinel and then the actual answer, and it emits ANSI
# spinner/cursor escape sequences even when stdout is redirected to a pipe.
# Neither belongs in a council member's captured response — the thinking trace
# balloons the output 6-9x and the escape bytes render as terminal garble in
# the chairman's context. `--hidethinking`/`--think false` would suppress it at
# the source but return EMPTY on Qwen3.6-class models (whose whole reply lives
# in the thinking stream), so we strip in post instead.
_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_DONE_THINKING = "done thinking."


def clean_ollama_output(text: str) -> str:
    """Strip ANSI/control bytes and the chain-of-thought trace from raw
    `ollama run` stdout, leaving only the model's final answer."""
    if not text:
        return text
    text = for_terminal(text)
    text = _THINK_TAG_RE.sub("", text)
    # Reasoning models close their thinking with "...done thinking." right
    # before the answer. Keep only what follows the LAST such sentinel.
    idx = text.lower().rfind(_DONE_THINKING)
    if idx != -1:
        text = text[idx + len(_DONE_THINKING):]
    return text.strip()


# Provider-CLI banner/noise lines that carry no failure information — codex prints
# a 10-line startup banner (model/sandbox/session id/…) to stderr BEFORE the real
# error, so a raw `result.stderr` failure detail is mostly noise. We extract the
# meaningful cause instead.
_FAILURE_BANNER_PREFIXES = (
    "reading additional input", "openai codex", "workdir:", "model:", "provider:",
    "approval:", "sandbox:", "reasoning", "session id:", "--------", "user", "tokens used",
)


def describe_provider_failure(
    stdout: str | None, stderr: str | None, returncode: int | None, *, provider: str | None = None
) -> str:
    """Turn a failed dispatch (rc!=0 / empty stdout) into ONE clean human reason.

    A quota-exhausted CLI exits non-zero with the real cause on stderr buried under
    a startup banner — e.g. codex prints its model/sandbox/session banner then
    ``ERROR: You've hit your usage limit … try again at Jun 12th, 2026 11:25 PM.``
    Surfacing the raw multi-line blob as a council member's failure detail is noise; this names the cause so a degraded run says
    WHY — 'usage limit reached — resets Jun 12th…' beats 'provider failed'.

    Recognizes usage/rate-limit and auth failures across claude / codex / agy
    (all three print a 'usage limit'/'rate limit'/login phrase); otherwise returns
    the most informative non-banner line, else 'exited with code N'."""
    from .dispatch_errors import last_lines
    label = f"{provider} " if provider else ""
    if (stderr or "").startswith("Timed out after"):     # Trinity's own words; what follows is a cut-off answer
        return f"{label}{(stderr or '').split(';')[0]}".strip()[:200]
    text = f"{stdout or ''}\n{stderr or ''}".strip()       # stderr last: that is where most say what stopped them
    low = last_lines(text).lower()       # where a CLI says what stopped it; above that is its session

    if "usage limit" in low or "rate limit" in low or "quota" in low or "out of credits" in low:
        m = re.search(r"try again (?:at|on|after)\s+([^.\n]+)", text, re.IGNORECASE)
        # agy states a duration, not a clock time (captured 2026-11-11): "Individual quota
        # reached. ... Resets in 45h2m39s."
        m = m or re.search(r"resets? (in\s+\d+h(?:\d+m)?(?:\d+s)?|in\s+\d+m(?:\d+s)?|in\s+\d+s)",
                           text, re.IGNORECASE)
        when = f" — resets {m.group(1).strip()}" if m else ""
        return f"{label}usage limit reached{when}".strip()
    if any(k in low for k in ("not logged in", "unauthorized", "not authenticated",
                              "please log in", "please login", "run `claude login",
                              "authentication", "401 ", "401:")):
        return f"{label}not authenticated — log in to the provider CLI".strip()

    # Most informative line: prefer an explicit ERROR line; skip banner noise.
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.upper().startswith("ERROR"):
            return re.sub(r"(?i)^error\W*", "", ln)[:200] or ln[:200]
    for ln in reversed(lines):
        if not any(ln.lower().startswith(p) for p in _FAILURE_BANNER_PREFIXES):
            return ln[:200]
    return f"exited with code {returncode}" if returncode is not None else "dispatch failed"


class OllamaProvider(BaseProvider):
    """Local model dispatch via Ollama. Each model the user has pulled (via
    `ollama pull <name>`) is a candidate worker; the chosen model goes through
    `ollama run <model>`, reads the prompt from stdin and returns stdout.

    Cost: $0 (runs on user hardware). Latency depends on the model + hardware.
    """

    def run(self, prompt: str, cwd: Path) -> ProviderResult:
        if not self.config.model:
            raise ProviderError("Ollama provider requires a model name in config.")
        # We post-process to drop the thinking trace +
        # ANSI escape bytes (see clean_ollama_output) rather than rely on
        # --hidethinking, which returns empty on Qwen3.6-class reasoners.
        command = [
            *self.config.command,
            "run",
            self.config.model,
            *self.config.args,
        ]
        result = self._run_command(command, cwd, prompt=prompt)
        result.stdout = clean_ollama_output(result.stdout)
        return result


def make_provider(config: ProviderConfig) -> BaseProvider:
    if config.type == "cli":
        return CLIProvider(config)
    if config.type == "codex":
        return CodexProvider(config)
    if config.type == "mlx":
        return MLXProvider(config)
    if config.type == "ollama":
        return OllamaProvider(config)
    raise ProviderError(f"Unsupported provider type: {config.type}")


# ─── Chairman fallback (token exhaustion / rate-limit resilience) ────────
#
# The chairman is a single provider (default Claude). When its tokens are
# exhausted or it rate-limits, its CLI returns non-zero / empty stdout (or the
# call raises) — and a council/lens build that depends on it would simply fail.
# These helpers let the caller fall back through the other enabled providers so
# a dead primary degrades to "synthesized by GPT/Gemini instead" rather than a
# hard failure.

# A local model (mlx/ollama) is a council member, not a chair, unless the council has no one else.
_CHAIR_TYPES = {"cli", "codex"}


# The chair is a fixed strong model, never Gemini while another can do it: in the experiment that
# chose it, Claude and GPT agreed on 8 of 10 verdicts with no preference for their own lab, and
# Gemini judged too fast (about 9 s). `--primary-provider` and `primary_provider=` override it.
CHAIR_PREFERENCE = ("claude", "codex")


def chair_order(names) -> list[str]:
    """`names` with the preferred chairs first, in CHAIR_PREFERENCE order, then
    the rest in the order given."""
    names = list(dict.fromkeys(names))
    return [n for n in CHAIR_PREFERENCE if n in names] + [n for n in names if n not in CHAIR_PREFERENCE]


def chairman_fallback_order(config, primary_provider: str, among=None) -> list[str]:
    """Ranked chair providers for a synthesis: the requested primary first, then
    the other enabled chair-capable providers in `chair_order`. Config insertion
    order used to decide the rest, which put Gemini second in the shipped config.

    A provider that already hit its usage wall in this process goes LAST, not
    first: retrying it buys a second copy of the same banner (the members' quota
    breaker skips it for the same reason). It stays in the chain as a last resort
    rather than being dropped, since a wall can lift.

    `among` is the council's own lineup: a lab left out of it never gets the question by way of the chair. A
    lineup of local models is chaired by one of them, for the same reason."""
    from .provider_quota import exhausted
    asked = [name for name, cfg in config.providers.items() if getattr(cfg, "enabled", False)
             and (among is None or name in among or name == primary_provider)]
    enabled = [n for n in asked if getattr(config.providers[n], "type", None) in _CHAIR_TYPES] \
        or (asked if among is not None else [])
    ranked = ([primary_provider] if primary_provider in enabled else []) + chair_order(enabled)
    ranked = list(dict.fromkeys(ranked))
    walled = set(exhausted())
    return [n for n in ranked if n not in walled] + [n for n in ranked if n in walled]


def not_an_answer(text: str | None) -> tuple[str, str] | None:
    """Why a text handed in as a lab's answer is none, by its words alone: empty, a usage-limit notice, or the
    record of a run that failed."""
    if not (text or "").strip():
        return "empty_answer", "the supplied answer was empty"
    from .dispatch_errors import quota_banner_kind
    if quota_banner_kind(text) is not None:
        return "quota_banner", text.strip()
    run = parse_claude_json(text) if text.lstrip()[0] in "{[" else None       # not a line quoted in an answer
    if run is not None and run["is_error"]:
        return "failed_run", run["text"].strip()[:500]
    return None


def no_answer(res: "ProviderResult", config: ProviderConfig | None = None) -> tuple[str, str] | None:
    """(reason, in words) when what this run printed is no answer, whatever it says; None when it is one.

    The one rule for council members, chairs, verify's readers and the lens build. Each had its own, and each
    missed something another caught. Every case has happened, with text on stdout that read like an answer:

      quota_banner       claude prints its credit notice as the answer and exits 0. On 2026-08-24 forty-seven were
                         taken for syntheses, one reaching core.md as the user's identity; 34 stored councils
                         counted one as a member.
      nonzero_exit       the CLI says it failed. Of 2,507 stored member results 38 did, and the 12 looked at held an
                         error text, not an answer (2026-12-26). What it printed is a fragment at best.
      headless_tool_denied, empty_answer
                         agy reached for a tool, was refused, and exited 0 with the reason on stderr.
      timeout            Trinity's own limit (rc -1), or agy's, which prints what it had so far and exits 0.
      model_substitution argv pinned one model and the CLI says another answered: a silent downgrade is worse than
                         a failure, because the council looks complete. Without a pin the CLI's own settings
                         rightly decide.
    """
    from .dispatch_errors import headless_tool_denial, print_timeout, quota_banner_kind
    rc = getattr(res, "returncode", 0)
    out, err = getattr(res, "stdout", "") or "", getattr(res, "stderr", "") or ""
    if quota_banner_kind(out) is not None:
        return "quota_banner", "a usage limit, not an answer"
    if rc:
        return ("timeout", "ran out of time") if rc == -1 else ("nonzero_exit", f"the CLI failed (rc={rc})")
    if not out.strip():
        return (("headless_tool_denied", "a tool it asked for was refused, and it gave no answer")
                if headless_tool_denial(out, err) else ("empty_answer", "the CLI exited 0 and printed no answer"))
    if config is None:
        return None
    if _cli_of(config) == "antigravity" and print_timeout(err):
        return "timeout", "agy ran out of time and printed what it had"
    asked, echo = getattr(config, "model", None), getattr(res, "model_echo", None)
    if injects_model_flag(config) and is_model_substitution(asked, echo):
        return "model_substitution", f"asked for {asked}, answered by {echo}"
    return None


def run_with_chairman_fallback(
    prompt: str,
    config,
    primary_provider: str,
    cwd,
    *,
    on_fallback=None,
    provider_factory=None,
    among=None,
    unreadable=None,
) -> tuple["ProviderResult | None", str | None, str | None]:
    """Run `prompt` through the chairman, falling back through the other enabled
    providers when the primary raises OR gives no answer (`no_answer`)
    — e.g. Claude's tokens are exhausted.

    Returns ``(result, provider_used, error)``: on success the winning result +
    which provider actually chaired; on total failure ``(None, None, error)``
    with the last error. ``on_fallback(failed_provider, reason)`` is called each
    time it advances, so the caller can record/telemetry the substitution.

    ``unreadable(text)`` says why an answer holds no verdict, or None. The members are paid for by then, so the
    next chair is asked; when none gives one, the first such answer comes back with the error.
    """
    factory = provider_factory or make_provider
    order = chairman_fallback_order(config, primary_provider, among)
    last_error: str | None = None
    kept: tuple[ProviderResult, str] | None = None
    for name in order:
        cfg = config.providers.get(name)
        if cfg is None or not getattr(cfg, "enabled", False):
            continue
        limit = exhausted().get(name)
        try:
            res = factory(cfg).run(prompt, cwd)
        except Stopped:             # Ctrl-C or a cancelled call: no further chair is paid
            raise
        except Exception as exc:  # noqa: BLE001 — any failure → try next chair
            last_error = f"{name}: {type(exc).__name__}: {exc}"
            if on_fallback:
                on_fallback(name, last_error)
            continue
        bad = no_answer(res, cfg)
        if bad is None:
            if limit:       # asked as a last resort, and it answered: the next council asks it again
                limit_lifted(limit)
            why = unreadable(res.stdout) if unreadable else None
            if why is None:
                return res, name, None
            kept = kept or (res, name)
            last_error = f"{name}: {why}"
            if on_fallback:
                on_fallback(name, last_error)
            continue
        last_error = f"{name}: {bad[1]}"
        if bad[0] == "nonzero_exit":
            last_error += f": {describe_provider_failure(res.stdout, res.stderr, res.returncode)}"
        wall = None if bad[0] in ("timeout", "model_substitution") else usage_wall(name, res.stdout, res.stderr)
        if wall is not None:        # so the next council in this process does not begin with the same chair
            last_error = f"{name}: {wall.describe()}"
        if on_fallback:
            on_fallback(name, last_error)
    return (*kept, last_error) if kept else (None, None, last_error)
