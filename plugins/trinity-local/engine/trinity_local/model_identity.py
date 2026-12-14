"""Canonical model identity — the #239 triple made first-class (2026-07-14).

"Which model to trust" is the product's core value, and the founder's fidelity
requirement is model x SIZE x EFFORT: not "Claude" but "Opus 4.8 at xhigh".
Every behavioral instrument (disagreement ledger, routing picks, exposure
lane) slices on this, so the parse lives in ONE place instead of being
re-derived per surface (the drift-by-two-copies trap).

A ModelIdentity decomposes a (model_string, effort) pair into:
  family  — the lab: claude | openai | google | local | ?
  tier    — the capability class WITHIN the family (the "size" leg):
            opus/sonnet/haiku/fable (claude), flagship/codex/mini and the
            named variants flagship-sol/-luna/-astra (openai), pro/flash and
            from Gemini 4 the named lanes such as argon/hydrogen (google).
            This is what "size" means operationally.
  version — the release (4.8, 5.6, 3.1) — parsed from BOTH dot and dash forms
            ("claude-opus-4-8" -> 4.8), the bug an earlier probe hit.
  effort  — the reasoning level: low/medium/high/xhigh/max, recovered from an
            explicit effort arg OR baked into the string (agy: "... (high)").

FIDELITY IS DATA-BOUND, and the honest surfaces say so: `.project(dims)`
returns the identity at a requested fidelity, and any leg that couldn't be
parsed is the sentinel "?" — so a slice can report "opus/?/? (effort
unknown)" instead of silently pretending full fidelity. Effort is "?" on
every council dispatched before the 2026-07-14 stamping; it accrues forward
and lives (measured now) in the judged-eval instrument.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

UNKNOWN = "?"
_EFFORTS = ("low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class ModelIdentity:
    family: str
    tier: str
    version: str
    effort: str

    def project(self, *dims: str) -> tuple[str, ...]:
        """The identity at a requested fidelity — e.g. project('family',
        'tier') for a size-level slice. Order is preserved; unknown legs stay
        the '?' sentinel so a caller can filter or disclose them."""
        return tuple(getattr(self, d) for d in dims)

    def label(self, *dims: str) -> str:
        chosen = dims or ("family", "tier", "version", "effort")
        return " · ".join(getattr(self, d) for d in chosen)

    @property
    def is_full(self) -> bool:
        """True iff every leg parsed — the only identities that can carry an
        effort-fidelity claim."""
        return UNKNOWN not in (self.family, self.tier, self.version, self.effort)


def _tier(m: str) -> tuple[str, str]:
    if "opus" in m:
        return "claude", "opus"
    if "sonnet" in m:
        return "claude", "sonnet"
    if "haiku" in m:
        return "claude", "haiku"
    if "fable" in m or "mythos" in m:
        return "claude", "fable"
    if "codex" in m:
        return "openai", "codex"
    if "gpt" in m or "o1" in m or "o3" in m:
        if "mini" in m:
            return "openai", "mini"
        # NAMED VARIANTS SHARE A VERSION AND ARE NOT THE SAME MODEL. gpt-5.6-sol
        # and gpt-5.6-luna both parse to version 5.6, so without this they land
        # in ONE tally cell and their win rates average into a number describing
        # neither — this repo dispatches luna as its resolver/extraction seat and
        # sol as the general flagship, and treats them as distinct everywhere
        # else. Filed as res_037 while the collision was still LATENT (zero 5.6
        # rows in the ledger); fixing it before 5.6 lands is cheap, after is a
        # re-key of every per-model number.
        # astra joined 2026-11-17 with gpt-6.2-astra, before any 6.2 row landed.
        for variant in ("sol", "luna", "astra"):
            if re.search(rf"\b{variant}\b|-{variant}\b", m):
                return "openai", f"flagship-{variant}"
        return "openai", "flagship"
    if "gemini" in m:
        # The lane is the word after the version: flash, pro, and from Gemini 4 named lanes
        # (argon, hydrogen). Before 2026-11-17 everything not flash read "pro", so
        # gemini-4-argon-high and gemini-4-hydrogen-xhigh shared one cell (32 council rows).
        # Anchored, like every rule added here: only an id that starts with the family name.
        lane = re.search(r"^gemini[- ]\d+(?:[.-]\d+)?[- ]([a-z]+)", m)
        if lane and lane.group(1) not in _EFFORTS and lane.group(1) != "preview":
            return "google", lane.group(1)
        return "google", "flash" if "flash" in m else "pro"
    if any(x in m for x in ("qwen", "llama", "gemma", "mlx", "mistral", "phi")):
        return "local", m.split(":")[0].split("/")[-1][:16] or UNKNOWN
    return UNKNOWN, UNKNOWN


def _version(m: str) -> str:
    # dot form (5.6, 4.8) OR dash form (opus-4-8 -> 4.8); the dash form is what
    # every Claude slug uses and what the earlier probe missed.
    dot = re.search(r"(?<!\d)(\d+\.\d+)(?!\d)", m)
    if dot:
        return dot.group(1)
    dash = re.search(r"-(\d+)-(\d+)(?:\b|-)", m)
    if dash:
        return f"{dash.group(1)}.{dash.group(2)}"
    # bare single-int version at the end of a name (claude-fable-5 -> "5") —
    # fires only when neither dotted nor dashed form matched.
    #
    # The lookahead, not a bare `$`: councils record the member WITH its effort
    # suffix ("claude-opus-5 (high)"), and an end-anchor silently dropped the
    # version off every one of them. Measured 2026-08-16: all 197
    # `claude · opus · ?` rows in the disagreement ledger are dated on or after
    # 2026-07-24, the day Opus 5 became the default claude member — the largest
    # Claude bucket in the ledger, its identity erased by this anchor. The same
    # bug hid `claude · fable · ? · high` (42 rows).
    bare = re.search(r"(?:^|[- ])([a-z]+)-(\d+)(?=\s*\(|$)", m)
    if bare:
        return bare.group(2)
    # Single-int version followed by a named lane (gemini-4-argon-high -> 4, gpt-6-astra -> 6).
    # Every Gemini 4 row read version "?" until 2026-11-17.
    # Gemini and GPT only: a bare word-int-word pattern would hand "garbage-4-weird" a version.
    # Space too: ingest stores agy's notice verbatim ("Gemini 4 Argon (High)"), and the slug and the
    # notice must land in one cell (independent review, 2026-11-17).
    laned = re.search(r"^(?:gemini|gpt)[- ](\d+)[- ][a-z]", m)
    if laned:
        return laned.group(1)
    return UNKNOWN


def known_efforts() -> tuple[str, ...]:
    """The effort vocabulary this module can parse — the ONE source of truth.

    Ingest needs it to decide whether a provider-side field is really an
    effort before storing it in an effort slot: claude.ai's
    ``thinking_mode`` (auto/extended) and chatgpt's ``thinking_effort``
    (extended/standard) are adjacent-but-different axes, and copying them
    into `effort` unchecked manufactures the appearance of effort coverage
    where there is none. Callers gate with ``is_known_effort``; anything
    that gets stored anyway still degrades to the "?" sentinel here.
    """
    return _EFFORTS


def is_known_effort(value: str | None) -> bool:
    """True iff ``value`` is an effort level this module parses."""
    return (value or "").strip().lower() in _EFFORTS


def _effort(m: str, effort: str | None) -> str:
    e = (effort or "").strip().lower()
    if e in _EFFORTS:
        return e
    baked = re.search(r"\(([a-z]+)\)", m)
    if baked and baked.group(1) in _EFFORTS:
        return baked.group(1)
    # agy's SKU carries the level as its last segment (gemini-3.8-flash-high,
    # gemini-4-hydrogen-xhigh); providers.sku_effort reads it the same way at dispatch.
    # Gemini only: no other family encodes the level in the id, and garbage-4-high is not a model.
    tail = m.rsplit("-", 1)[-1] if m.startswith("gemini-") else ""
    if tail in _EFFORTS:
        return tail
    return UNKNOWN


def parse_identity(model: str | None, effort: str | None = None) -> ModelIdentity:
    """(model_string, effort) -> ModelIdentity. Total: any unparseable leg is
    the '?' sentinel; never raises."""
    m = (model or "").strip().lower()
    fam, tier = _tier(m)
    return ModelIdentity(family=fam, tier=tier, version=_version(m),
                         effort=_effort(m, effort))
