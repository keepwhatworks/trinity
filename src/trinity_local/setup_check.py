"""Read-only onboarding check for running Claude Code, Codex and agy together.

`trinity-local install --check` answers, for each of the three CLIs: is it
installed, is there a sign-in file, is Trinity registered in its MCP config,
how many of its transcripts does Trinity read, which model does its council
member run, and (agy only, the one CLI that lists its models) does it offer a
newer model family than the member. It writes nothing. Every fix it prints is
the command the rest of Trinity already teaches.

Chosen by council_fcb48fe49b232639 (amd_0280) as the one thing to ship for
people using all three CLIs. Two measured decisions shape it:
  * A newer model is reported, never switched to (amd_0282): a silent swap
    would merge two models' results in one trust-ledger cell.
  * The proof step is a tests-only verify. Codex's flags do catch real
    defects, on places the author then changed and merged (res_225, res_226);
    Gemini's, the wrong flags and the misses are unmeasured, so the readers
    are a second read, not proof.
"""
from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .config import trinity_command
from .utils import codex_home

# (config slug, CLI binary, name people know it by)
MEMBERS = (
    ("claude", "claude", "Claude Code"),
    ("codex", "codex", "Codex CLI"),
    ("antigravity", "agy", "Antigravity (agy)"),
)

# The two moments, in the words a user types to their agent. One copy: the
# README and the site teach the same two asks.
NEXT_ASKS = (
    "Before you build: \"Run a Trinity council on this plan.\"",
    "Before you call it done: \"Verify this change with our tests.\"",
)


@dataclass
class MemberCheck:
    provider: str
    label: str
    installed: bool
    version: str | None
    signed_in: bool
    registered: bool | None          # None: config exists but could not be read
    transcripts: int
    member_model: str | None
    member_enabled: bool
    broken: str | None = None        # it is there and does not even print its version
    newer_models: list[str] = field(default_factory=list)
    fixes: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def can_answer(self) -> bool:
        """What a council needs of a lab. It starts the CLI itself, so whether that CLI has Trinity's tools is no matter."""
        return self.installed and not self.broken and self.signed_in and self.member_enabled

    @property
    def ready(self) -> bool:
        return self.can_answer and bool(self.registered)


def mcp_config_path(provider: str) -> Path:
    """Where `install-mcp` registers Trinity for this CLI (user scope)."""
    home = Path.home()
    return {
        "claude": home / ".claude.json",
        "codex": codex_home() / "config.toml",
        "antigravity": home / ".gemini" / "settings.json",
    }[provider]


def _entry(provider: str) -> dict | None:
    """Trinity's entry in the CLI's own MCP config: {} when there is none, None when that cannot be read."""
    path = mcp_config_path(provider)
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
        if provider == "codex":
            from .commands.install import codex_registration
            return codex_registration(text)
        servers = json.loads(text).get("mcpServers") or {}
        ours = servers.get("trinity-local")
        return ours if isinstance(ours, dict) else {}
    except (OSError, ValueError, AttributeError):
        return None


def is_registered(provider: str) -> bool | None:
    """Does this CLI start Trinity? None when its MCP config exists but is unreadable. An entry that is switched off,
    names a program that is gone, or starts ours without `--mcp`, starts nothing."""
    from .commands.install import switched_off
    ours = _entry(provider)
    return None if ours is None else bool(ours) and not switched_off(ours) and _starts(ours)


def _starts(entry: dict) -> bool:
    command = entry.get("command")
    if not isinstance(command, str) or not command or entry.get("url") or entry.get("type") in ("http", "sse"):
        return False
    from .runtime_env import which_on_runtime_path
    path = Path(command)
    if not (path.is_file() and os.access(path, os.X_OK) if path.is_absolute() else which_on_runtime_path(command)):
        return False
    return path.name != "trinity-local" or "--mcp" in (entry.get("args") or [])


def codex_tool_timeout() -> int | None:
    """`tool_timeout_sec` from Trinity's Codex registration, or None when it is unset or unreadable."""
    try:
        text = mcp_config_path("codex").read_text(encoding="utf-8")
        from .commands.install import codex_registration, seconds
        return int(min(seconds((codex_registration(text) or {}).get("tool_timeout_sec")), 10**9)) or None    # `inf` is TOML
    except (OSError, ValueError):
        return None


def codex_timeout_fix() -> str | None:
    """The fix when Trinity's Codex registration would let Codex cut a council off, else None."""
    from .commands.install import CODEX_TIMEOUT_FLOOR_S
    t = codex_tool_timeout()
    if t is not None and t >= CODEX_TIMEOUT_FLOOR_S:
        return None
    return f"{trinity_command()} install-mcp"


def codex_features_listing() -> str | None:
    """`codex features list`, or None when codex cannot answer. Read-only; one subprocess.

    Resolves codex on the same enriched PATH the adapter's version probe uses, so a
    codex counted as installed is also one this can ask."""
    import subprocess

    from .runtime_env import which_on_runtime_path

    exe = which_on_runtime_path("codex")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "features", "list"], capture_output=True, text=True, timeout=20,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 and r.stdout.strip() else None


def codex_successor(model: str | None) -> str | None:
    """The model Codex names for one it has retired, from the list it keeps on disk. 1.7.408 wrote gpt-5.6-sol into
    every new config, and Codex retired it on 2026-12-23."""
    from .utils import codex_home
    try:
        listed = json.loads((codex_home() / "models_cache.json").read_text(encoding="utf-8"))["models"]
        new = next(m for m in listed if m.get("slug") == model)["upgrade"]["model"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration):
        return None
    return new if isinstance(new, str) and re.fullmatch(r"[\w.-]+", new) else None


def unreadable_config_fix(provider: str) -> str:
    """A command that shows WHERE the config is broken. Not a rewrite: these
    files hold the user's other settings, so the user repairs them by hand."""
    path = mcp_config_path(provider)
    if provider == "codex":
        show = "codex mcp list"            # codex reports its own config.toml parse error
    else:
        show = f"python3 -m json.tool {shlex.quote(str(path))} > /dev/null"
    return f"{show}   # prints the parse error (none: \"mcpServers\" in it is not an object); repair it, then: {trinity_command()} install-mcp"


_VERSION = re.compile(r"gemini[-\s](\d+)(?:\.(\d+))?[-\s]*([a-z]*)", re.I)


def _version(model: str | None) -> tuple[int, int, int] | None:
    """(major, minor, tier) of a Gemini model id or name."""
    m = _VERSION.search(model or "")
    return (int(m.group(1)), int(m.group(2) or 0), _TIER.get(m.group(3).lower(), 1)) if m else None


def agy_listed_models(timeout: int = 30) -> list[str]:
    """Model ids from `agy models` (first column), or [] when it cannot be run."""
    from .runtime_env import run_with_runtime_env
    try:
        r = run_with_runtime_env(["agy", "models"], capture_output=True, text=True, timeout=timeout)
    except (OSError, ValueError):
        return []
    except Exception:            # subprocess.TimeoutExpired and friends: no listing, not a crash
        return []
    if r.returncode != 0:
        return []
    return [line.split()[0] for line in (r.stdout or "").splitlines()
            if line.strip() and not line.lower().startswith("fetching")]


def newer_families(member_model: str | None, listed: list[str]) -> list[str]:
    """Listed Gemini models newer than the member: of a later major version, or of a later minor version and no
    lower tier (3.8 Flash is no step up from 3.1 Pro)."""
    now = _version(member_model)
    if now is None:
        return []
    return [m for m in listed if (v := _version(m)) and (v[0] > now[0] or (v[:2] > now[:2] and v[2] >= now[2]))]


_GEMINI_ID = re.compile(r"^gemini-(\d+)(?:\.(\d+))?-([a-z]+)(?:-([a-z]+))?$")
_TIER = {"pro": 2, "flash": 0}    # a name not here (neon, carbon) ranks between the two
_EFFORT = {"xhigh": 4, "high": 3, "medium": 2, "low": 1}


def best_gemini(listed: list[str]) -> str | None:
    """The model a NEW user's Gemini member starts on: newest version first, then
    Pro over Flash at the same version, then the highest effort, then the one agy lists
    first: on 2026-12-26 that is gemini-4-neon-xhigh. Nobody is moved off a
    model that still runs (amd_0282): this seeds a new config, or replaces a model that is gone."""
    best, best_key = None, None
    for m in listed:
        g = _GEMINI_ID.match(m)
        if not g:
            continue
        key = (int(g.group(1)), int(g.group(2) or 0), _TIER.get(g.group(3), 1), _EFFORT.get(g.group(4) or "", 0))
        if best_key is None or key > best_key:
            best, best_key = m, key
    return best


def gemini_instead_of(model: str | None, listed: list[str]) -> str | None:
    """The Gemini to set when agy no longer serves `model`, else None. agy answers each call for one it does not list with
    an error; on 2026-12-27 that was every 3.8, the one 1.7.408 wrote into each config. A list without one Gemini in it,
    from Google's own CLI, is taken for no list."""
    if not re.fullmatch(r"gemini-\d[\w.-]*", model or "") or any(m in (model, *(f"{model}-{level}" for level in _EFFORT)) for m in listed):
        return None
    return best_gemini(listed)


def replace_gone_gemini(listed: list[str] | None = None) -> str | None:
    """In Trinity's own config.json, and return what was done. A member is never moved off a model that still runs
    (amd_0282); one whose model is gone answers nothing, so no choice of the user's is lost."""
    from .commands.config_cmd import change_settings
    from .config import chosen_config, config_path, load_config
    from .state_paths import trinity_home
    path = trinity_home() / "config.json"
    if chosen_config() or not path.exists() or config_path() != path:
        return None
    try:
        listed = listed if listed is not None else agy_listed_models()       # first: it takes a second, and the user may write
        model = load_config().providers["antigravity"].model
        new = gemini_instead_of(model, listed)
        if new:
            change_settings(path, [f"providers.antigravity.model={new}"])
    except (KeyError, TypeError, AttributeError, ValueError, OSError):      # `status` reports a config that cannot be read
        return None
    return new and f"agy no longer serves {model}, so your Gemini member now runs {new}, the newest it serves ({path}; the one before is {path.name}.bak)."


def ensure_new_user_config(listed: list[str] | None = None) -> str | None:
    """Write a starter config.json only when none exists; return what was done."""
    from .config import chosen_config, config_path
    from .state_paths import trinity_home
    if chosen_config() or config_path().exists():      # `--config` names a file of the user's; the usual one is not ours to fill
        return None
    try:
        from importlib import resources
        raw = json.loads(resources.files("trinity_local").joinpath("data/config.example.json").read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("providers"), dict):
        return None
    pick = best_gemini(listed if listed is not None else agy_listed_models())
    if pick and "antigravity" in raw.get("providers", {}):
        raw["providers"]["antigravity"]["model"] = pick
    target = trinity_home() / "config.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("x", encoding="utf-8") as f:      # agy took seconds to answer; one written meanwhile stays
            f.write(json.dumps(raw, indent=2) + "\n")
    except FileExistsError:
        return None
    return f"Wrote {target}" + (f"; your Gemini member starts on {pick}, the newest agy serves." if pick else ".")


def check_member(provider: str, cli: str, label: str, *, adapter=None, config=None,
               listed: list[str] | None = None) -> MemberCheck:
    from .health_checks import _check_provider, _install_command_for

    installed = bool(adapter and adapter.installed)
    auth = _check_provider(provider, cli)
    signed_in = auth.ok
    registered = is_registered(provider)
    pconf = (config.providers.get(provider) if config is not None else None)
    member_model = getattr(pconf, "model", None)
    member_enabled = bool(pconf is not None and getattr(pconf, "enabled", False))
    c = MemberCheck(provider=provider, label=label, installed=installed,
                  version=getattr(adapter, "version", None), signed_in=signed_in,
                  registered=registered, transcripts=int(getattr(adapter, "transcript_count", 0) or 0),
                  member_model=member_model, member_enabled=member_enabled,
                  broken=getattr(adapter, "error", None) if installed else None)
    if not installed:
        c.fixes.append(_install_command_for(provider))
    elif c.broken:
        c.notes.append(c.broken)
        c.fixes.append(_install_command_for(provider))
    elif not signed_in:
        c.fixes.append(auth.fix or f"{cli} login")
    from .commands.install import _harness_present, switched_off
    if switched_off(_entry(provider)):
        c.notes.append(f"Trinity is switched off in {mcp_config_path(provider)}. Trinity leaves that as you set it; turn it on there to use it")
    elif registered is None:
        c.fixes.append(unreadable_config_fix(provider))
    elif not registered and not _harness_present(
            {"claude": "Claude Code", "codex": "Codex CLI", "antigravity": "Antigravity / Gemini CLI"}[provider]):
        pass        # `install-mcp` leaves out one that is not on this machine, so that would clear nothing
    elif not registered:
        c.fixes.append(f"{trinity_command()} install-mcp")
    elif provider == "codex" and (fix := codex_timeout_fix()):
        c.fixes.append(fix)
        c.notes.append(f"Codex cuts off an MCP tool call after 300 s unless tool_timeout_sec is set "
                       f"(now {codex_tool_timeout() or 'unset'}); a council often runs longer and the cut "
                       "call loses its council_run_id. install-mcp sets it to 1800.")
    if provider == "codex" and installed and (listing := codex_features_listing()):
        from .providers import codex_feature_gaps

        if gaps := codex_feature_gaps(listing):
            c.notes.append(
                f"this Codex no longer knows feature(s) {', '.join(gaps)}, which Trinity turns off so that a "
                "council member can only read, or a verify reader has no tools at all. A renamed feature stays on "
                "until Trinity is updated for this Codex version.")
    if config is not None and pconf is None:
        c.notes.append(f"config.json names no {provider} member, so councils skip it")
    if pconf is not None and not member_enabled:
        c.fixes.append(f"{trinity_command()} config --set providers.{provider}.enabled=true")
        c.notes.append(f"the {provider} member is disabled in config.json, so councils skip it")
    if provider == "codex" and installed and (new := codex_successor(member_model)):
        c.fixes.append(f"{trinity_command()} config --set providers.codex.model={shlex.quote(new)}")
        c.notes.append(f"Codex says {member_model} is retired and names {new} as its successor; until you switch, it may stop answering")
    if provider == "antigravity" and installed:
        listed = listed if listed is not None else agy_listed_models()
        for key in ("model", "verify_model", "fallback_model"):
            if new := gemini_instead_of(held := getattr(pconf, key, None), listed):
                said = f"agy no longer serves {held}, so what runs on it answers nothing"
                c.broken = c.broken or (said if key == "model" else None)
                c.notes.append(said)
                c.fixes.append(f"{trinity_command()} config --set providers.antigravity.{key}={shlex.quote(new)}")
        c.newer_models = [] if c.broken else newer_families(member_model, listed)
        if c.newer_models:
            c.notes.append(
                f"agy offers newer models ({', '.join(c.newer_models)}) than this member's "
                f"({member_model}). Trinity does not switch on its own. To use it: {trinity_command()} config --set "
                f"providers.antigravity.model={shlex.quote(best_gemini(c.newer_models) or c.newer_models[0])}")
    return c


def run_check() -> dict[str, Any]:
    from .adapters import check_all_adapters
    from .config import config_path, load_config

    adapters = {a.provider: a for a in check_all_adapters()}
    config, config_error = None, None
    try:
        config = load_config(required=False)
    except Exception as exc:
        config_error = f"{type(exc).__name__}: {exc}" if isinstance(exc, (KeyError, TypeError, AttributeError)) else str(exc)
    members = [check_member(p, cli, label, adapter=adapters.get(p), config=config) for p, cli, label in MEMBERS]
    ready = [s.provider for s in members if s.ready]
    # Member models come from whichever config dispatch will load. When there is
    # no config.json, that is the bundled example, and the report says so
    # rather than presenting example models as the user's choice.
    cfg_path = config_path()
    config_source = str(cfg_path) if cfg_path.exists() or config_error else f"bundled defaults (no config.json at {cfg_path})"
    return {
        "config_source": config_source,
        "config_error": config_error,
        "members": [dict(asdict(s), ready=s.ready) for s in members],
        "ready": ready,
        "can_answer": [s.provider for s in members if s.can_answer],
        "council_ready": sum(s.can_answer for s in members) >= 2,
        "transcripts_total": sum(s.transcripts for s in members),
        "next": {
            "asks": list(NEXT_ASKS),
            "why_tests_only": "Your tests are the proof; the other labs' read is a second opinion, not approval.",
        },
        "writes_nothing": True,
    }


def format_check(report: dict[str, Any]) -> str:
    from .config import chosen_config
    out = ["What is set up now:" if report.get("after_install") else "Trinity install check (read-only: nothing was changed)", ""]
    for s in report["members"]:
        mark = "✅" if s["ready"] else "⚠️ "
        reg = {True: "registered", False: "NOT registered", None: "config unreadable"}[s["registered"]]
        ver = f" {s['version']}" if s["version"] else ""
        out.append(f"  {mark} {s['label']}{ver}")
        out.append(f"       installed: {'yes' if s['installed'] else 'no'} · sign-in: "
                   f"{'found' if s['signed_in'] else 'not found'} · Trinity: {reg} · "
                   f"transcript files: {s['transcripts']:,}")
        if s["member_model"]:
            out.append(f"       council member model: {s['member_model']}" + ("" if s["member_enabled"] else " (disabled)"))
        for f in s["fixes"]:
            out.append(f"       fix: {f}")
        for n in s["notes"]:
            out.append(f"       note: {n}")
    if report.get("config_error"):
        out.append(f"  ⚠️  {report['config_source']} cannot be used, so no council or verify starts: {report['config_error']}")
        out.append("       fix: repair or move that file" + (", or leave out --config" if chosen_config() else ""))
    else:
        out.append(f"  Member models from: {report['config_source']}")
    out.append("")
    out.append(f"  {len(report['ready'])} of 3 ready. " + (
        "Councils can compare labs." if report["council_ready"]
        else "A council would be one voice; two or more can be compared." if report.get("can_answer")
        else "A council needs at least one, and two to compare."))
    out.append(f"  Transcript files across all three: {report['transcripts_total']:,}. Trinity reads the prompts you typed in them, "
               "and skips the runs agents start themselves.")
    out.append("")
    out.append("  Next, in Claude Code, Codex or agy (restart them first so they load Trinity):")
    for ask in report["next"]["asks"]:
        out.append(f"    {ask}")
    out.append(f"  {report['next']['why_tests_only']}")
    return "\n".join(out)
