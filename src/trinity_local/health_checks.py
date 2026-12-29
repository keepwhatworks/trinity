"""Pre-flight cold-install checks for Trinity.

Per `council_35b2ae198a65b349`: the audit-missed launch blocker is a fresh
user running `lens-build` without provider auth, hanging silently, and
blaming Trinity. The eval seed: *"name a specific cold-install failure
mode AND the exact CLI command that detects it before the user hits a
live council."*

`trinity-local status` runs these checks (the standalone `doctor`
command was collapsed into `status` pre-launch). The module was
named `doctor.py` until 2026-05-27 when it was renamed to match its
actual job (the `doctor` name was a misleading-name parasitism flag).
Each check returns:
- ok: bool
- name: short human label
- detail: what it found
- fix: one-line command the user runs to resolve

Doctor never makes network calls and never invokes a chairman; it's pure
filesystem + subprocess version probes. <1s on a working install.
"""

from __future__ import annotations

import os
import re
import shlex
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import trinity_command, trinity_home
from .state_paths import made
from .utils import autoscan_disabled, codex_home, counted, parsed_json


_CREDENTIAL = re.compile("token|key|secret|credential|identity", re.I)


def _holds_a_credential(value: object, named: bool = False) -> bool:
    """Is there something below a name a credential has? The way of signing in (`auth_mode`) and the time of the last try stay
    in the file when the tokens are gone, and counted as a sign-in."""
    if isinstance(value, dict):
        return any(_holds_a_credential(v, named or bool(_CREDENTIAL.search(str(k)))) for k, v in value.items())
    return any(_holds_a_credential(v, named) for v in value) if isinstance(value, list) else named and not isinstance(value, bool) and bool(value)


# What Claude Code goes by besides a sign-in: another way to pay, or a token of its own.
_CLAUDE_ACCESS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                  "CLAUDE_CODE_USE_FOUNDRY")


def _signed_in(provider: str) -> bool:
    """Evidence the CLI has signed in at least once, read at call time.

    Never a file Trinity's own install writes: ~/.claude.json (its mcpServers),
    ~/.codex/config.toml and ~/.gemini/settings.json used to count, so right after
    `trinity-local install` anyone who had the CLIs but had never logged in was told
    "3 of 3 ready" and their first council failed. Claude Code keeps its macOS
    credentials in the Keychain, so for it the evidence is the account record that
    login writes into ~/.claude.json. No live API call (latency, auth prompts)."""
    home = Path.home()

    def record(path: Path) -> bool:
        """An empty file, or JSON with nothing in it, is what a broken or undone sign-in leaves. Antigravity's token
        file has no `.json` in its name, whatever it holds."""
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return False
        is_json = path.suffix == ".json" or text[:1] in ("{", "[") or text == "null"
        return _holds_a_credential(parsed_json(text)) if is_json else bool(text)

    def held(name: str) -> dict[str, Any]:
        try:
            value = parsed_json((home / name).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return {}
        return value if isinstance(value, dict) else {}
    if provider == "claude":
        settings, account = held(".claude/settings.json"), held(".claude.json")
        set_there = held_env if isinstance(held_env := settings.get("env"), dict) else {}
        return bool(any(os.environ.get(name) or set_there.get(name) for name in _CLAUDE_ACCESS) or settings.get("apiKeyHelper")
                    or record(home / ".claude" / ".credentials.json") or account.get("oauthAccount") or account.get("primaryApiKey"))
    if provider == "codex":
        return bool(os.environ.get("OPENAI_API_KEY")) or record(codex_home() / "auth.json")
    if provider == "antigravity":
        gemini = home / ".gemini"
        return any(record(gemini / f) for f in (
            "antigravity-cli/antigravity-oauth-token", "oauth_creds.json", ".credentials/credentials.json"))
    return False


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""
    fix: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "detail": self.detail,
            "fix": self.fix,
        }


@dataclass
class DoctorReport:
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def all_ok(self) -> bool:
        return all(c.ok for c in self.checks)

    @property
    def ready_for_council(self) -> bool:
        """Minimum bar: ≥1 provider ready, the Trinity dir writeable, and a config that loads."""
        ok = {c.name: c.ok for c in self.checks}
        return (any(v for name, v in ok.items() if name.startswith("provider:"))
                and ok.get("trinity_home_writeable", False) and ok.get("config_loadable", True))

    def to_dict(self) -> dict[str, Any]:
        return {
            "checks": [c.to_dict() for c in self.checks],
            "all_ok": self.all_ok,
            "ready_for_council": self.ready_for_council,
        }


def home_is_readable() -> bool:
    return os.access(trinity_home(), os.R_OK | os.X_OK)


def _check_trinity_home() -> CheckResult:
    """Can a council be saved? A home that cannot be made or written to is a failed check with its repair, not an error."""
    try:
        home = made(trinity_home())
        with tempfile.NamedTemporaryFile(dir=home):      # a name of its own: two checks may run at once
            pass
        if not home_is_readable():
            raise PermissionError
        return CheckResult(
            name="trinity_home_writeable",
            ok=True,
            detail=f"{home} writeable",
        )
    except OSError as exc:
        # The path the user configured and the reason alone: the raw OSError str can carry a second path.
        target = os.environ.get("TRINITY_HOME") or str(Path.home() / ".trinity")
        there = Path(target).expanduser().absolute()
        there = next(p for p in (there, *there.parents) if os.path.exists(p))       # the folder that refuses
        # A chmod helps only on a folder of the user's own, and not on a disk that is full or read-only.
        theirs = isinstance(exc, PermissionError) and there.is_dir() and (os.name != "posix" or there.stat().st_uid == os.geteuid())
        return CheckResult(
            name="trinity_home_writeable",
            ok=False,
            detail=f"{target} cannot be read and written ({exc.strerror or 'Permission denied'})"
                   + ("" if theirs else "; set TRINITY_HOME to a folder that can"),
            fix=f"chmod u+rwx {shlex.quote(str(there))}   # or set TRINITY_HOME to another folder" if theirs else "",
        )


def _check_provider(provider: str, cli_name: str) -> CheckResult:
    """Three sub-checks merged into one CheckResult: installed → prints its version → signed in.

    Why one merged check: from the user's perspective, "claude is ready" is
    one bit. The detail string surfaces which sub-check failed for the fix.
    """
    # Resolve against the SAME enriched PATH the council runner dispatches with
    # (which_on_runtime_path), so `status` agrees with the dispatch gate. A
    # bare shutil.which would report a Homebrew provider as "not on PATH" under a
    # GUI-launched IDE even though the runner can dispatch to it.
    from .config import config_path
    from .runtime_env import which_on_runtime_path

    # Another program that config.json names is the user's: installing the lab's own does not make it.
    own = Path(cli_name).name == _CLIS.get(provider)
    placed = os.path.isabs(cli_name)
    installed = which_on_runtime_path(cli_name) is not None
    if not installed:
        return CheckResult(
            name=f"provider:{provider}",
            ok=False,
            detail=(f"{cli_name} is not there; {config_path()} names it as `providers.{provider}.command`, so correct it there"
                    if placed or not own else f"{cli_name} CLI not on PATH"),
            fix="" if placed or not own else _install_command_for(provider),
        )

    from .adapters import version_of
    # Signed in or not, one that fails here answers no council. Another program need not know `--version` (`env agy -p`).
    if own and (broken := version_of(cli_name, "--version")[2]):
        return CheckResult(name=f"provider:{provider}", ok=False, detail=broken,
                           fix=f"{_install_command_for(provider)}   # installs it again; it does not start")

    if not _signed_in(provider):
        return CheckResult(
            name=f"provider:{provider}",
            ok=False,
            detail=f"{cli_name} installed but not signed in",
            fix=_signin_command_for(provider),
        )

    return CheckResult(
        name=f"provider:{provider}",
        ok=True,
        detail=f"{cli_name} installed and authenticated",
    )


def _install_command_for(provider: str) -> str:
    """How to install a provider's CLI; `status` and the install check share it."""
    return {
        "claude": "curl -fsSL https://claude.ai/install.sh | bash",
        "codex": "npm install -g @openai/codex && codex login",
        "antigravity": "curl -fsSL https://antigravity.google/cli/install.sh | bash",
    }.get(provider, f"install the {provider} CLI")


def _signin_command_for(provider: str) -> str:
    """How to sign in once the CLI is installed."""
    return {
        "claude": "claude auth login",
        "codex": "codex login",
        "antigravity": "agy   # signs you in on its first run",
    }.get(provider, f"sign in to the {provider} CLI")


def _check_config() -> CheckResult:
    """Config loadable + at least one provider enabled."""
    from .config import CANONICAL_COUNCIL_PROVIDERS, ConfigError, config_path, load_config
    try:
        cfg = load_config(required=False)
        enabled = [n for n, p in cfg.providers.items() if p.enabled and p.type in ("cli", "codex")]
        if not enabled:
            from .runtime_env import which_on_runtime_path
            # One that is installed first: enabling an absent one clears this line and leaves `plan` with no member.
            # And one a council seats when nobody names its members.
            off = sorted((n for n in CANONICAL_COUNCIL_PROVIDERS if n in cfg.providers and cfg.providers[n].command),
                         key=lambda n: (not which_on_runtime_path(cfg.providers[n].command[0]), not _signed_in(n), n))
            return CheckResult(
                name="config_loadable",
                ok=False,
                detail="config.json has no enabled CLI providers",
                fix=(f"{trinity_command()} config --set providers.{off[0]}.enabled=true" if off
                     else "edit config.json — enable at least one of {claude, antigravity, codex}"),
            )
        from .providers import without_read_only_flags
        loose = [n for n in enabled if without_read_only_flags(cfg.providers[n])]
        return CheckResult(
            name="config_loadable",
            ok=True,
            detail=f"config OK · enabled providers: {', '.join(enabled)}"
                   + (f" · Trinity has no read-only flags for {', '.join(loose)}: it runs as you configured it" if loose else ""),
        )
    except Exception as exc:
        return CheckResult(
            name="config_loadable",
            ok=False,
            detail=f"{config_path()} cannot be used: {exc.what if isinstance(exc, ConfigError) else exc}",
            fix=f"{trinity_command()} config --init   # keeps the broken file beside it, and says under which name; writes defaults",
        )


def _check_mcp_available() -> CheckResult:
    """MCP server module importable AND a 1.x release.

    Importable is not enough: mcp 2.0 (2026-07-28) removed the low-level
    `Server.list_tools`/`call_tool` decorators, so a venv bootstrapped after
    that date imports `mcp` fine and then the server crashes on start."""
    import sys

    from .commands.update import _uv_managed
    fix = ("trinity-local update" if _uv_managed()
           else f"{shlex.quote(sys.executable)} -m pip install 'mcp>=1.0,<2'")
    try:
        import mcp  # noqa: F401 -- only whether it can be
    except ImportError:
        return CheckResult(
            name="mcp_available",
            ok=False,
            detail="mcp package not installed: the MCP server cannot start, in any of your tools",
            fix=fix,
        )
    version = _mcp_version()
    if version and not version.startswith("1."):
        return CheckResult(
            name="mcp_available",
            ok=False,
            detail=f"mcp {version} is installed; Trinity's MCP server needs mcp 1.x and will not start",
            fix=fix,
        )
    return CheckResult(name="mcp_available", ok=True, detail=f"mcp {version or '?'} importable")


def _mcp_version() -> str | None:
    try:
        from importlib.metadata import version
        return version("mcp")
    except Exception:
        return None


def _check_running_checkout() -> CheckResult:
    """Is the checkout Trinity RUNS from behind origin/main? (amd_0752, 2026-11-09)

    The founder's MCP servers import an editable install of their own checkout, which sat 125
    commits behind main for two weeks with every check green, so the verify concern ledger kept
    11 of 3,075 reader-voted runs. This reads the checkout this process imported, from cached refs
    (no network). A wheel or uv install has no checkout, and a linked worktree is not what the
    servers import: each passes with a reason. A clone made by the old git installer
    (~/.trinity/code) no longer gets updates, so its fix is the one-line installer.
    """
    import os
    import subprocess

    from .commands.update import _uv_managed
    from .config import _main_checkout, project_root
    from .facts import INSTALL_COMMAND
    name = "running_checkout"
    root = project_root()
    if _uv_managed() or not (root / ".git").exists():
        return CheckResult(name=name, ok=True, detail="not running from a git checkout")
    if _main_checkout(root) is not None:
        return CheckResult(name=name, ok=True,
                           detail=f"running from a linked worktree ({root}); the MCP servers import the main checkout")
    if root.resolve() == (Path.home() / ".trinity" / "code").resolve():
        return CheckResult(name=name, ok=False, fix=INSTALL_COMMAND,
                           detail=f"Trinity runs from {root}, made by the old git installer, which no longer updates it")
    # Local refs only: in a partial clone a missing object can trigger a lazy fetch that reaches
    # the network and hands the transport helper this process's credentials (security pass,
    # 2026-11-23). No fetch and no prompt.
    from .runtime_env import run_with_runtime_env
    git_env = {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}
    try:
        r = run_with_runtime_env(["git", "rev-list", "--count", "HEAD..origin/main"], cwd=root, timeout=10, env=git_env)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        why = "git is not installed" if isinstance(exc, FileNotFoundError) else "git did not answer in 10 s"
        return CheckResult(name=name, ok=True, detail=f"{why}; check skipped")
    if r.returncode != 0:
        return CheckResult(name=name, ok=True, detail="no origin/main ref cached; check skipped")
    said = r.stdout.strip().rpartition("\n")[2]        # git may warn first
    if not said.isdecimal():
        return CheckResult(name=name, ok=True, detail="git gave no count of commits; check skipped")
    behind = int(said)
    if behind == 0:
        return CheckResult(name=name, ok=True, detail=f"{root} is up to date with origin/main (cached refs)")
    return CheckResult(
        name=name, ok=False,
        detail=(f"Trinity runs from {root}, {counted(behind, 'commit')} behind origin/main (cached refs); "
                "its MCP servers serve that older code"),
        fix=(f"git -C {shlex.quote(str(root))} pull --ff-only origin main   "
             "# then reconnect the trinity-local MCP servers"),
    )


def has_history() -> bool:
    """Is there anything to build a lens from: a stored prompt no program sent, or a transcript not read yet. A council
    leaves transcripts in which the user typed nothing, and once read they are no history. Quick: it stops at the first."""
    from .incremental_ingest import anything_unread
    from .prompt_store import typed_any
    try:
        if typed_any():
            return True
    except OSError:
        pass
    return anything_unread()


def _check_prompts_seeded() -> CheckResult:
    """Is there any history to build a lens from? Councils work without it, so none is no fault."""

    from .prompt_store import stored_prompts, typed_any
    from .state_paths import prompt_nodes_path
    try:
        total = len(stored_prompts().versions) if typed_any() else 0
    except OSError as exc:
        return CheckResult(name="prompts_seeded", ok=False, detail=f"the store of your prompts cannot be read ({type(exc).__name__})",
                           fix=f"chmod u+rw {shlex.quote(str(prompt_nodes_path()))}")
    if not total and not has_history():
        return CheckResult(name="prompts_seeded", ok=True, detail="none of your prompts found yet (you can still run councils); "
                           "import-export reads ChatGPT, Claude.ai and Gemini exports")
    if not total:
        return CheckResult(
            name="prompts_seeded", ok=True,
            detail="there are transcripts to read (you can still run councils)",
            fix=(f"{trinity_command()} ingest-recent && " if autoscan_disabled() else "")       # then `lens` reads none by itself
                + f"{trinity_command()} lens   # reads your Claude Code, Codex and agy history; for ChatGPT, Claude.ai "
                "or Gemini exports use import-export",
        )
    return CheckResult(name="prompts_seeded", ok=True, detail=f"{counted(total, 'prompt')} stored")


def _closed(name: str, path: Path) -> CheckResult | None:
    """A file of the lens that is there and cannot be read is no missing one: the advice was to build it again."""
    from .lens import LensError, held
    try:
        held(path)
    except LensError as exc:
        return CheckResult(name=name, ok=False, detail=str(exc).partition(";")[0], fix=f"chmod u+rw {shlex.quote(str(path))}")
    return None


def _check_lens_built() -> CheckResult:
    from .lens import council_tensions, lens_built
    from .state_paths import lens_path
    if closed := _closed("lens_built", lens_path()):
        return closed
    if not lens_built() and not has_history():
        return CheckResult(name="lens_built", ok=True, detail="lens not built yet; there is no history to build it from")
    if not lens_built():
        return CheckResult(name="lens_built", ok=True, detail="lens not built yet",
                           fix=f"{trinity_command()} lens   # builds it from your own prompts")
    return CheckResult(name="lens_built", ok=True, detail="your lens is built" + (
        "" if council_tensions() else "; it holds no trade-off seen from both sides yet"))


def _check_core_distilled() -> CheckResult:
    from .lens import core_text, council_tensions
    from .state_paths import core_path
    if closed := _closed("core_distilled", core_path()):
        return closed
    if core_text():
        return CheckResult(name="core_distilled", ok=True, detail="core.md, the lens in one paragraph, is written")
    # Without a lens there is nothing to distil; the row above already says what to run.
    return CheckResult(name="core_distilled", ok=True, detail="core.md not written yet",
                       fix=f"{trinity_command()} lens   # writes it" if council_tensions() else "")


def authed_providers() -> list[str]:
    """The canonical council providers that pass the full installed +
    authenticated bar (the same per-provider `_check_provider` rows `status`
    prints). The one source for both council-breadth surfaces — the `status` check
    and the MCP `run_council` reduced-mode guide — so they cannot disagree about how
    many voices a council will have.
    """
    return [c.name.partition(":")[2] for c in _provider_checks() if c.ok and c.name.startswith("provider:")]


_CLIS = {"claude": "claude", "codex": "codex", "antigravity": "agy"}


def _provider_checks() -> list[CheckResult]:
    """One row per lab. One that config.json turns off or leaves out is no member whatever its sign-in says, and that is
    a choice, not a fault: its row is `provider_off:`, which nothing counts as ready."""
    try:
        from .config import load_config
        members = load_config(required=False).providers
    except Exception:      # _check_config reports a broken config
        return [_check_provider(p, cli) for p, cli in _CLIS.items()]
    out = []
    for p, cli in _CLIS.items():
        row = _check_provider(p, (members[p].command or [cli])[0]) if p in members else None
        if p == "antigravity" and row and row.ok and members[p].enabled:
            from .setup_check import agy_listed_models, gemini_instead_of
            if new := gemini_instead_of(held := members[p].model, agy_listed_models(timeout=5)):
                row = CheckResult(name=row.name, ok=False, detail=f"{cli} no longer serves {held}",
                                  fix=f"{trinity_command()} config --set providers.{p}.model={shlex.quote(new)}")
        out.append(CheckResult(name=f"provider_off:{p}", ok=True, detail=f"{cli} is not in config.json"
                               + ABSENT_BUT_READY * _check_provider(p, cli).ok) if row is None
                   else row if members[p].enabled
                   else CheckResult(name=f"provider_off:{p}", ok=True, detail=f"{cli} is turned off in config.json"
                                    + READY_BUT_OFF * bool(row.ok and members[p].command)))        # without a command it cannot be switched on
    return out


READY_BUT_OFF, ABSENT_BUT_READY = "; it is installed and signed in", "; it is here and signed in"


def _another_lab_fix() -> str:
    """The one command that gets the nearest lab in: one signed in and turned off, then one installed, then any."""
    rows = {c.name.partition(":")[2]: c for c in _provider_checks()}
    off = [p for p, c in rows.items() if c.detail.endswith(READY_BUT_OFF)]
    if off:
        return f"{trinity_command()} config --set providers.{off[0]}.enabled=true   # it is signed in, and turned off"
    fixes = sorted((c for c in rows.values() if c.fix and not c.ok), key=lambda c: "not signed in" not in c.detail)
    return (fixes[0].fix if fixes else None) or f"{trinity_command()} install --check   # what is missing for each lab"


def council_reduced_mode_guidance(ready: list[str] | None = None) -> dict[str, Any] | None:
    """Onboarding guidance for the moment a council is launched with fewer than
    two authenticated providers — the highest-intent moment to explain that the
    asymmetric edge (cross-provider disagreement no single lab can see) is
    exactly what's absent at n<2.

    Returns ``None`` when ≥2 providers are ready: a real cross-provider council
    is possible, so there is nothing to nag about — the guide self-dismisses
    the instant the user authenticates a second CLI. Otherwise returns a
    ``{authed, detail, fix}`` block naming the reduced state and the one action
    that unlocks the real thing. Reused by `_check_council_breadth` (the
    `status` row) and the MCP `run_council` handler so all breadth copy lives
    in ONE place.

    ``ready`` lets a caller that already probed pass its list through — one
    filesystem read, no TOCTOU between the caller's check and this one (a
    concurrent `codex login` completing between two probes made the old
    two-probe shape able to disagree with itself).
    """
    if ready is None:
        ready = authed_providers()
    if len(ready) >= 2:
        return None
    if len(ready) == 1:
        return {
            "authed": ready,
            "detail": (
                f"only 1 provider authed ({ready[0]}) — this council runs in "
                "REDUCED mode (one voice + chairman, no cross-provider "
                "disagreement). Trinity's asymmetric edge needs ≥2 providers."
            ),
            "fix": _another_lab_fix(),
        }
    return {
        "authed": [],
        "detail": "no lab is ready, so a council cannot run yet",
        "fix": _another_lab_fix(),
    }


def _check_council_breadth() -> CheckResult:
    """Degraded-honesty (#238): a council needs ≥2 authed providers to be a
    *council* — one voice plus a chairman is just a single-model answer with
    extra latency.

    `ready_for_council` (the launch bar) only requires ONE provider, which is
    correct: Trinity must still run with one CLI authed. But running with one
    is a REDUCED mode, and the prior surfaces never said so out loud — the
    user could authenticate only Claude, run "a council", and get a
    single-member result silently dressed up as cross-provider deliberation.
    The asymmetric value (cross-provider disagreement no single lab can see)
    is exactly what's missing at n=1. This check names it.

    Delegates the reduced-state copy to `council_reduced_mode_guidance()` so
    the `status` row and the MCP run-time guide read from ONE detector.

    ok=True when ≥2 are ready (real council possible). ok=False (soft gap,
    not a hard blocker) when <2 are ready — honest "reduced" signal, with a
    distinct detail for the 0-ready case so the message isn't a lie about a
    council that can't run at all.
    """
    if not (config := _check_config()).ok:       # signed in or not, a council reads it first
        return CheckResult(name="council_breadth", ok=False, detail=f"no council starts: {config.detail}", fix=config.fix)
    ready = authed_providers()
    if len(ready) >= 2:
        return CheckResult(
            name="council_breadth",
            ok=True,
            detail=f"{len(ready)} providers authed ({', '.join(ready)}) — full cross-provider council available",
        )
    # Pass `ready` through — ONE probe, so the guidance can never disagree with
    # the branch above (the old second probe raced a concurrent `codex login`
    # and an assert here could crash `status` — 2026-07-14 review catch).
    guidance = council_reduced_mode_guidance(ready=ready)
    if guidance is None:  # unreachable with ready<2 passed in; degrade, never crash
        return CheckResult(name="council_breadth", ok=True, detail=f"{counted(len(ready), 'provider')} authed")
    return CheckResult(
        name="council_breadth",
        ok=False,  # soft gap — councils run, but in reduced single-voice mode
        detail=guidance["detail"],
        fix=guidance["fix"],
    )


def format_one_line(report: DoctorReport) -> str:
    """Terse one-line health verdict for the `status` command header.

    `ready_for_council` is the launch bar (≥1 provider + writable home);
    everything else is optional / informational.
    """
    total = len(report.checks)
    failed = [c for c in report.checks if not c.ok]
    # "green" must mean nothing-to-do. A soft-degraded check is ok=True but
    # carries a `fix` — and status.py prints a ⚠ nudge for every such check
    # right below this header (the #273 "don't let degradation be silent"
    # contract). Counting those as green made the header contradict the
    # warnings shown beneath it: the founder's home read "green — 20/20 checks
    # pass" with a ⚠ underneath, and a cold home read "(1 optional gap)" while
    # displaying 4. So a fully-green check is ok AND fix-free; every other
    # check (soft-degraded or failed) is a surfaced gap.
    fully_green = sum(1 for c in report.checks if c.ok and not c.fix)
    gaps = total - fully_green
    if not report.ready_for_council:
        # No usable provider OR home not writable — the user can't run
        # a council until this is fixed.
        return f"red — not ready for council ({counted(len(failed), 'check')} failing); run `{trinity_command()} status --json` for detail"
    if gaps:
        return f"yellow — ready for council, {fully_green}/{total} green ({counted(gaps, 'gap' if failed else 'optional gap')})"
    return f"green — {fully_green}/{total} checks pass"


def _check_telemetry_destination() -> CheckResult:
    """Where telemetry goes from this install, stated plainly. Informational.

    This used to FAIL whenever sharing was on and the build carried no key, to
    catch a shipped install that silently sent nothing. Since v1.7.402 the
    release wheel carries the key, so a keyless build is a deliberate one: a
    source checkout, or the keyless fleet install enterprise.md recommends. Those
    users saw a red check asking for the maintainer's secret. The invariant the
    old check guarded, "a shipped build can send", is now checked where it can
    be fixed: `internal/sync_public.sh` refuses to announce a release whose wheel
    lacks the key (coherence review 2026-10-15).
    """
    try:
        from . import telemetry as _t

        settings = _t.load_telemetry_settings()
        if not _t.sends_events(settings):
            detail = "sharing is off; nothing is sent."
        elif _t._ga4_credentials() is not None:
            detail = ("sharing is on: anonymous categorical events go to Google Analytics "
                      "(`trinity-local telemetry-show --wire` shows the bytes).")
        else:
            detail = "this build carries no telemetry key, so nothing is sent."
        return CheckResult(name="telemetry_destination", ok=True, detail=detail)
    except Exception as exc:  # never let a health check crash the report
        return CheckResult(
            name="telemetry_destination",
            ok=False,
            detail=f"could not resolve telemetry destination: {exc}",
            fix="inspect ~/.trinity/settings/ — the telemetry settings may be malformed",
        )


def _check_retired_dirs_reclaimable() -> CheckResult:
    """What earlier versions left in the state folder and nothing reads any more, by files and bytes: `task_sync/` was
    once a 9,255-file mirror of todos/. Soft, and it prints the `rm` instead of running it.

    Offered for deletion: only what held copies and caches, and only where it is Trinity's own. A TRINITY_HOME the user
    chose may hold their own cache/ or models/. The rest is named and left to them: evals/ and scoreboard/ are results."""

    from .commands.install import not_ours
    from .config import home_is_a_link

    home = trinity_home()
    usual = home == Path.home() / ".trinity" and not home_is_a_link()
    caches = {"cache": "embedding cache retired 2026-05-17", "models": "models dir retired 2026-05-20",
              "task_sync": "nothing read it; no longer written since 2026-10-15",
              "moves": "v2 moves substrate retired to dormant code (#184)",
              "shortcut_setup": "macOS-Shortcut dispatch tier retired 2026-05-26"}

    def held(path: Path) -> tuple[int, int]:
        try:
            sizes = [p.stat().st_size for p in path.rglob("*") if p.is_file()] if path.is_dir() and not path.is_symlink() else []
        except OSError:
            sizes = []
        return len(sizes), sum(sizes)

    def size(n: float) -> str:
        for unit in ("B", "KB", "MB", "GB"):
            if n < 1024:
                return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
            n /= 1024
        return f"{n:.1f}TB"

    left = {name: h for name in (*caches, "evals", "scoreboard", "share", "research", "todos") if (h := held(home / name))[0]}
    mine = [home / name for name in left if name in caches and (usual or not not_ours(home / name))]
    if not left:
        return CheckResult(name="retired_dirs_reclaimable", ok=True, detail="no retired-feature directories holding disk")
    parts = [f"{name}/ {counted(left[name][0], 'file')} {size(left[name][1])} ({caches[name] if home / name in mine else 'yours to keep or delete'})"
             for name in left]
    # shlex.quote, not "double quotes": inside double quotes a shell still runs $(...) and
    # backticks, so a TRINITY_HOME carrying them ran a command when the advice was pasted,
    # and the rewritten path left the rm pointing somewhere else (2026-10-26).
    return CheckResult(
        name="retired_dirs_reclaimable",
        ok=True,  # soft — not blocking, just informational
        detail=("reclaimable: " if mine else "nothing of Trinity reads these any more: ") + "; ".join(parts),
        fix=f"rm -rf {' '.join(shlex.quote(str(p)) for p in mine)}" if mine else "",
    )


def run_doctor() -> DoctorReport:
    """Sequential checks — fast (<1s), no network, no chairman calls."""
    report = DoctorReport()
    report.checks.append(_check_trinity_home())
    if not home_is_readable():
        return report               # every check below reads something in it
    report.checks.append(_check_config())
    report.checks.append(_check_mcp_available())
    report.checks.append(_check_running_checkout())
    report.checks.extend(_provider_checks())
    report.checks.append(_check_council_breadth())
    report.checks.append(_check_prompts_seeded())
    report.checks.append(_check_lens_built())
    report.checks.append(_check_core_distilled())
    report.checks.append(_check_retired_dirs_reclaimable())
    report.checks.append(_check_telemetry_destination())
    return report
