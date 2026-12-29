from __future__ import annotations

import json
import os
import re
from collections.abc import Collection
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    type: str
    enabled: bool
    command: list[str]
    args: list[str]
    model: str | None = None
    # Reasoning/thinking level — standardized across providers. The CLIs
    # each spell it differently (claude `--effort low|medium|high|xhigh|max`;
    # codex `-c model_reasoning_effort=minimal|low|medium|high`;
    # antigravity bakes it into the model name e.g. "Gemini 3.1 Pro (high)"
    # and exposes no CLI knob — agy users set it in the IDE dropdown).
    # Trinity normalizes to a small vocabulary and translates per-provider
    # in providers.py. Value: low / medium / high / None. agy gets None
    # by design (its CLI has no flag for it as of 2026-05-26).
    effort: str | None = None
    # verify's reader for this lab, when it should differ from the council member (budget, 2026-11-23:
    # verify ran 35-189 times a day with two readers against 1-6 councils, and the top Gemini ran out
    # of quota twice in a week under that load). None keeps the member's model and effort.
    verify_model: str | None = None
    verify_effort: str | None = None
    # The model a verify read retries on once when this lab reports a usage limit. None: no retry.
    fallback_model: str | None = None


# From the least to the most. Each program takes some of these; one that is none of them is a slip of the pen.
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def _cli_of(config: ProviderConfig | SimpleNamespace) -> str:
    """Which CLI this provider runs, for the flags that keep it from acting: by its command, or else, for a
    wrapper script, by its name. Keyed on the name alone, a second Claude configured as `claude-work` got no read-only flags
    and no JSON answer (release sweep, 2026-12-26)."""
    if getattr(config, "type", None) == "codex":
        return "codex"
    # Past a wrapper and its arguments (`env -C /x/claude agy -p`): the last CLI named before the first flag after one.
    ran = None
    for part in getattr(config, "command", None) or []:
        if ran and part.startswith("-") and part != "--":
            break
        if "=" not in part:
            ran = _CLI_OF_BINARY.get(_binary(part)) or ran
    return ran or str(getattr(config, "name", "") or "").lower()


def knows_program(config: ProviderConfig | SimpleNamespace) -> bool:
    """Does Trinity know which flags this provider's program takes?"""
    return config.type != "cli" or _cli_of(config) in _CLI_OF_BINARY.values()


_CLI_OF_BINARY = {"claude": "claude", "claude-code": "claude", "codex": "codex", "agy": "antigravity"}


def _binary(part: str) -> str:
    """`/opt/bin/claude`, `CLAUDE.EXE` and `@anthropic-ai/claude-code@2.1` by their bare name."""
    return Path(Path(part.lower()).name.split("@")[0]).stem


@dataclass(frozen=True)
class AppConfig:
    providers: dict[str, ProviderConfig]
    # Who chairs when the caller names nobody. None keeps the historic
    # behaviour (the built-in default). Set it when you want every council to
    # land on one provider without passing primary_provider on every call --
    # the "all my dispatch goes to X" case, e.g. moving spend to whichever
    # subscription is cheapest this quarter (2026-09-04).
    default_primary_provider: str | None = None


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def trinity_home() -> Path:
    """Where Trinity keeps its state: `TRINITY_HOME`, or ~/.trinity. Whatever writes there makes it (state_paths.made)."""
    env = os.environ.get("TRINITY_HOME")
    return Path(env).expanduser().resolve() if env else Path.home() / ".trinity"


def home_is_a_link() -> bool:
    """The state folder as it was named, before a link is followed: what a link leads to is not Trinity's to delete
    or to close for others."""
    return Path(os.environ.get("TRINITY_HOME") or Path.home() / ".trinity").expanduser().is_symlink()


def chosen_config() -> Path | None:
    """The file `--config` named, for this process. None when it was not given."""
    return Path(_CHOSEN).expanduser().resolve() if _CHOSEN else None


def trinity_command() -> str:
    """How to call Trinity in advice: with the `--config` this process was given, or the advice repairs another file."""
    import shlex
    return "trinity-local" + (f" --config {shlex.quote(str(chosen_config()))}" if _CHOSEN else "")


_CHOSEN: str | None = None


def choose_config(path: str | None) -> None:
    """The global `--config`, for everything this process reads after it: the council's default members, the
    checks and the MCP server had each read the user's usual config instead."""
    global _CHOSEN
    _CHOSEN = path


def is_there(path: Path) -> bool:
    """Also a link that leads nowhere, and what a closed folder may hold: `os.path.lexists` says no to that up to Python
    3.13. The settings that turn a lab off then counted as absent, and the lab got the question."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        pass
    return True


def config_path(explicit: str | None = None) -> Path:
    """Resolve config.json, preferring a location the user can actually write.

    `project_root()` is `Path(__file__).parents[2]`, which for a wheel install
    is the Python lib directory (e.g. /usr/local/lib/python3.12/). A pip user
    therefore had NOWHERE to put config.json and could not change providers at
    all — every portability claim ("point Trinity at a different subscription")
    was unreachable for anyone who did not clone the repo. Prefer the
    user-owned state dir, where the rest of Trinity's state already lives, and
    fall back to project_root() so a repo checkout keeps working unchanged.

    When neither exists the state-dir path is returned, so `--init` and the
    missing-config error both name somewhere the user owns.
    """
    explicit = explicit or _CHOSEN
    if explicit:
        return Path(explicit).expanduser().resolve()
    home_cfg = trinity_home() / "config.json"
    if is_there(home_cfg):        # a link that leads nowhere is still where the user keeps it
        return home_cfg
    # An explicit TRINITY_HOME is an isolation contract: tests and scratch
    # runs set it precisely so nothing reaches the real machine. Falling
    # through to project_root() would break that — an isolated run would
    # read, and `config --set` would WRITE, the developer's checked-out
    # config.json. Caught by exactly that happening during development.
    if os.environ.get("TRINITY_HOME"):
        return home_cfg
    repo_cfg = project_root() / "config.json"
    if os.path.lexists(repo_cfg):
        return repo_cfg
    # A linked git worktree has no config.json of its own (it is gitignored), so a script run from one
    # fell through to the bundled models: in Nov 2026 Gemini 3.8 Flash where the user had chosen Gemini 4
    # Argon High. Its main checkout's config.json is the user's, so read (and `config --set` writes) that.
    main = _main_checkout(project_root())
    if main is not None and os.path.lexists(main / "config.json"):
        return main / "config.json"
    return home_cfg


def _main_checkout(root: Path) -> Path | None:
    """The main checkout of the linked git worktree at `root`, or None.

    A linked worktree's `.git` is a FILE, "gitdir: <main>/.git/worktrees/<name>", and that directory's
    `commondir` names the shared `.git`, whose parent is the main checkout. Files only, no subprocess:
    this runs on every config load. Anything else (a normal checkout, a wheel, a bare repository, an
    unreadable or malformed file) is None."""
    dotgit = root / ".git"
    try:
        if not dotgit.is_file():
            return None
        line = dotgit.read_text(encoding="utf-8").strip()
        if not line.startswith("gitdir:"):     # git's own format; a bare path is not a link (Codex's verify read)
            return None
        gitdir = Path(line[len("gitdir:"):].strip())
        if not gitdir.is_absolute():
            gitdir = root / gitdir
        common = (gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()).resolve()
    except (OSError, UnicodeDecodeError):
        return None
    return common.parent if common.name == ".git" and common.is_dir() else None


def _reconcile_effort_arg(args: list[Any], effort: Any) -> tuple[Any, list[Any]]:
    """Lift an inline `-c model_reasoning_effort=X` (Codex) or `--effort X` (Claude) out of args into the effort
    field (the dispatched value wins — args override the field at dispatch, so
    load-time reconciliation makes them agree). Returns (effort, args)."""
    out = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-c" and i + 1 < len(args) and "model_reasoning_effort" in str(args[i + 1]):
            _, _, value = str(args[i + 1]).partition("=")
            value = value.strip().strip('"').strip("'")
            if value:
                effort = value
            i += 2
            continue
        if a == "--effort" and i + 1 < len(args):
            effort = args[i + 1]
            i += 2
            continue
        if str(a).startswith("--effort="):
            effort = str(a).partition("=")[2] or effort
            i += 1
            continue
        out.append(a)
        i += 1
    return effort, out


# Capture default (2026-07-19): a council/dispatch with no configured effort runs
# at the CLI's own default and STAMPS NOTHING — behavioral data that can never gain
# effort fidelity later (council_runner.py). Default an unset effort so every
# dispatch runs at + records a KNOWN reasoning level (the model×size×effort unit).
# Scoped to the providers whose CLI takes an effort flag: claude (--effort) and
# codex (model_reasoning_effort). antigravity is excluded — agy exposes no flag and
# owns its level via the IDE dropdown (config gives it None by design), so forcing a
# default here would stamp a level the CLI never ran. Local mlx/ollama likewise have
# no knob. Explicit config / inline args still win (they set effort before this).
DEFAULT_EFFORT = "high"
_EFFORT_FLAG_PROVIDERS = frozenset({"claude", "codex"})


def _reconcile_model_arg(
    command: list[str], args: list[str], model: str | None, codex: bool = False
) -> tuple[str | None, list[str], list[str]]:
    """Lift an inline `--model X` (or `--model=X`) out of command/args into the
    authoritative `model` field and strip it from the token lists.

    The CLI dispatches whatever `--model` is on the command line, so when one
    is present it — not the JSON `model` field — is the truth. We make
    `config.model` equal that dispatched value and remove the inline flag, so
    the recording path (which reads `config.model`) can never disagree with
    what actually ran. Returns (model, cleaned_command, cleaned_args)."""

    # `-m` selects a model for codex only; in `python -m mlx_lm.generate` it names the program.
    # `codex`: a wrapper script that the user's settings call Codex. One that Python starts has its `-m` in front.
    short = any(_binary(tok) == "codex" for tok in command) or codex and not any(re.match(r"py(?:thon[\w.]*)?$", Path(tok).name.lower()) for tok in command)

    def _extract(tokens: list[str]) -> tuple[str | None, list[str]]:
        out: list[str] = []
        found: str | None = None
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok == "--model" and i + 1 < len(tokens):
                found = tokens[i + 1]
                i += 2
                continue
            if tok.startswith("--model="):
                found = tok[len("--model="):]
                i += 1
                continue
            # The Codex CLI's own short alias, separated and clustered. These
            # were missing, and the gap became SILENT rather than loud on
            # 2026-08-07: before that, dispatch did not recognise `-m` either, so
            # it appended a second --model and the CLI exited 2 — a crash, but a
            # visible one. Teaching dispatch the short form without teaching this
            # extractor would mean `-m X` runs correctly while `config.model`
            # keeps the JSON value, so the recording path stamps a model that
            # never ran. A wrong identity stamp is worse than a failed dispatch:
            # it lands in the council record and the disagreement ledger keys on
            # model x version.
            if short and tok == "-m" and i + 1 < len(tokens):
                found = tokens[i + 1]
                i += 2
                continue
            if short and tok.startswith("-m") and len(tok) > 2 and not tok.startswith("--"):
                found = tok[2:]
                i += 1
                continue
            out.append(tok)
            i += 1
        return found, out

    cmd_model, command = _extract(command)
    arg_model, args = _extract(args)
    # Dispatched value wins over the JSON field; args override command if both.
    effective = arg_model or cmd_model or model
    return effective, command, args


class ConfigError(ValueError):
    """The settings file cannot be used. `what` is wrong; the whole message also names the file and the repair."""

    def __init__(self, path: Path, what: str) -> None:
        self.what = what
        super().__init__(f"{path} cannot be used: {what}. Correct that, or run `{trinity_command()} config --init`, "
                         "which starts again from the defaults and keeps this file")


_KINDS: dict[type, str] = {dict: "an object, in { }", list: "a list of texts, in [ ]", str: "a text, in quotes"}


def _it_is(value: Any) -> str:
    """What stands there instead, by its kind and never by its words: the message goes to an agent, and a command written
    as one text can hold a key."""
    kinds = {dict: "an object", list: "a list with something else in it" if value else "an empty list", str: "a text", bool: "true or false", type(None): "null"}
    return kinds.get(type(value), "a number")


def _field(raw: dict[str, Any], key: str, kind: type, *, inside: str = "", needed: bool = False) -> Any:
    """The value of `key`, None when it is left out or null, or `false` for a text. ValueError when it is of another kind."""
    value = raw.get(key)
    if (value is None or (value is False and kind is str)) and not needed:
        return None
    if not isinstance(value, kind) or (isinstance(value, list) and not all(isinstance(v, str) for v in value)):
        is_now = f"it is {_it_is(value)}" if key in raw else "it is not there"
        raise ValueError(f"`{inside}{key}` must be {_KINDS[kind]}, and {is_now}")
    return value


def read_config(path: Path) -> tuple[dict[str, Any], AppConfig]:
    """The settings file at `path`, as it is written and as Trinity reads it. ConfigError when it cannot be used."""
    try:
        return _parsed(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(path, f"it cannot be read ({exc.strerror or exc})") from None
    except UnicodeDecodeError:
        raise ConfigError(path, "it is not text in UTF-8") from None
    except ValueError as exc:
        raise ConfigError(path, str(exc)) from None


def load_config(explicit: str | None = None, *, required: bool = True) -> AppConfig:
    """Load configuration from disk.

    Args:
        explicit: explicit path to config.json; uses project_root()/config.json if None.
        required: if True (default), raises FileNotFoundError when the config
            file is missing.  When False, returns a minimal empty config instead
            — useful for read-only CLI commands that only inspect state.
    """
    path = config_path(explicit)
    if is_there(path):
        return read_config(path)[1]
    if explicit or _CHOSEN:      # a mistyped --config ran the council on the bundled defaults
        raise FileNotFoundError(f"no config file at {path}")
    # 100-persona audit D1 fix: a fresh wheel install has no
    # `config.json` next to project_root(), so the README's first
    # command (`council-launch --task "hello"`) used to crash with a
    # FileNotFoundError pointing at a site-packages path the user
    # neither owns nor knows about — the tweet-screenshot failure
    # mode. Fall through to the bundled `data/config.example.json`
    # so the hero command works on a clean pip install.
    try:
        from importlib import resources
        bundled = resources.files("trinity_local").joinpath("data/config.example.json").read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError, AttributeError):
        if not required:
            return _empty_config()
        raise FileNotFoundError(
            f"Missing config file at {path} and no bundled fallback found. "
            "This install lacks its bundled default config; reinstall with "
            "`curl -LsSf https://keepwhatworks.com/install.sh | sh`."
        ) from None
    return _parsed(bundled)[1]


def _parsed(text: str) -> tuple[dict[str, Any], AppConfig]:
    """The text of a config.json as it is written and as Trinity reads it. ValueError says what is wrong with it."""
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"it is not valid JSON ({exc})") from None
    if not isinstance(raw, dict):
        raise ValueError(f"it must hold {_KINDS[dict]}, and it holds {_it_is(raw)}")
    providers: dict[str, ProviderConfig] = {}
    entries: dict[str, Any] = _field(raw, "providers", dict, needed=True)
    for name in entries:
        provider: dict[str, Any] = _field(entries, name, dict, inside="providers.", needed=True)
        own = partial(_field, provider, inside=f"providers.{name}.")
        command = list(own("command", list, needed=True))
        args = list(own("args", list) or [])
        # Make `model` authoritative. A `--model X` baked into command/args
        # is what the CLI actually dispatches, but the recording path reads
        # `config.model` — so if they disagree (the shipped config does this:
        # model "gpt-5.5" with args carrying "--model gpt-5.3-codex"), councils
        # dispatch one model and record another, poisoning the routing table
        # and every "Model X scored Y on your taste" claim. Lift the inline
        # --model into config.model (the dispatched value wins) and strip it,
        # so there is exactly one source of truth and dispatch is unchanged.
        # A program Trinity does not know keeps them where they are: nothing else would pass them.
        model, bare, bare_args = _reconcile_model_arg(
            command, args, own("model", str), codex=own("type", str) == "codex"
        )
        # Same one-source-of-truth rule for EFFORT (Ousterhout closure,
        # 2026-07-05): an inline `-c model_reasoning_effort=X` in args WINS at
        # dispatch (CodexProvider skips its own append), so a config carrying
        # both mechanisms dispatched X while surfaces read `effort` — the
        # 2026-07-04 stamp bug. Lift the inline value into config.effort and
        # strip it, so downstream sees exactly one mechanism.
        effort, bare = _reconcile_effort_arg(bare, own("effort", str))
        effort, bare_args = _reconcile_effort_arg(bare_args, effort)
        made = ProviderConfig(
            name=name,
            type=own("type", str, needed=True),
            enabled=_switch(provider, "enabled", True),
            command=command,
            args=args,
            model=model,
            effort=effort,
            verify_model=own("verify_model", str) or None,
            verify_effort=own("verify_effort", str) or None,
            fallback_model=own("fallback_model", str) or None,
        )
        if made.enabled and not command:
            raise ValueError(f"`providers.{name}.command` names no program, and {name} is switched on")
        if knows_program(made):
            made = replace(made, command=bare, args=bare_args)
        if effort is None and provider.get("effort") is not False and _cli_of(made) in _EFFORT_FLAG_PROVIDERS:
            made = replace(made, effort=DEFAULT_EFFORT)
        providers[name] = made

    return raw, AppConfig(
        providers=providers,
        default_primary_provider=(_field(raw, "default_primary_provider", str) or "").strip() or None,
    )


def _switch(raw: dict[str, Any], key: str, default: bool) -> bool:
    """A hand-edited on/off value. bool("false") is True, so a provider switched off
    as the string "false" kept receiving the user's prompts. Read the words
    `config --set` accepts; anything else reads as off, since an unreadable switch
    must not send work to a provider."""
    if key not in raw:
        return default
    value = raw[key]
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "on"}


def _empty_config() -> AppConfig:
    """Return a minimal config with no providers — used when config is optional."""
    return AppConfig(providers={})


# Canonical 3-provider lineup for parallel councils, in display order.
# Codex-only / claude-only / antigravity-only users (persona audit P89)
# had broken 3-column councils because 9 sites hardcoded this list as a
# default; the helper below picks the enabled subset so a single-
# provider user gets a clean single-call instead of failed 3-of-3.
# (Renamed "gemini" → "antigravity" 2026-05-20 alongside the provider
# slug flip in config.example.json; the legacy `gemini` slug no longer
# exists in any shipped config.)
CANONICAL_COUNCIL_PROVIDERS: tuple[str, ...] = ("claude", "antigravity", "codex")


def installed_council_providers(explicit: str | None = None) -> list[str]:
    """Return the canonical lineup filtered to providers whose CLI binary
    is actually on PATH.

    The audience-expansion claim is "Trinity works with one provider —
    add the other two for richer disagreement signal." Today's default
    lineup ignores binary availability, so a user with only Claude
    installed gets a 3-member council that fails 2 of 3. Pre-filter to
    only the providers whose CLI we can actually invoke; `install --check`
    names the missing ones.

    Fallback: if NO canonical providers have binaries on PATH, return
    the full canonical list. Caller's existing "Provider binary not
    found" error path becomes the diagnostic (the council fails
    clearly with a list of what to install, instead of silently
    rendering an empty council page).
    """
    try:
        config = load_config(explicit, required=False)
    except Exception:
        config = None

    enabled: set[str] = set(CANONICAL_COUNCIL_PROVIDERS)
    if config is not None:
        enabled = {
            name for name, p in config.providers.items()
            if getattr(p, "enabled", True) and name in CANONICAL_COUNCIL_PROVIDERS
        }
        if not enabled:
            enabled = set(CANONICAL_COUNCIL_PROVIDERS)

    # Resolve against the SAME enriched PATH the council runner dispatches with
    # (which_on_runtime_path → providers._ensure_binary gate + run_with_runtime_env
    # execution). A bare shutil.which would drop a provider that IS installed and
    # dispatchable — a Homebrew CLI under a GUI-launched IDE on a stripped PATH —
    # silently shrinking the lineup below what the user actually has.
    from .runtime_env import which_on_runtime_path

    available: list[str] = []
    for name in CANONICAL_COUNCIL_PROVIDERS:
        if name not in enabled:
            continue
        provider_config = (
            config.providers.get(name) if config is not None else None
        )
        binary = (
            provider_config.command[0]
            if provider_config and provider_config.command
            else name
        )
        if which_on_runtime_path(binary) is not None:
            available.append(name)
    if not available:
        return list(CANONICAL_COUNCIL_PROVIDERS)
    return available


def default_primary_provider(config: "AppConfig | None" = None, among: Collection[str] | None = None) -> str | None:
    """The configured default chair, if it is usable, else None. `among` is the lineup the user named: a lab they left out
    does not get the question by way of the chair.

    Refuses to return a provider that is missing or disabled rather than
    handing the runner a name it cannot dispatch: a chair that does not exist
    fails the whole council, while None falls through to the existing default.
    """
    if config is None:
        try:
            config = load_config()
        except Exception:
            return None
    name = getattr(config, "default_primary_provider", None)
    if not name:
        return None
    p = config.providers.get(str(name))
    return str(name) if p is not None and p.enabled and (not among or name in among) else None


def default_council_members(explicit: str | None = None) -> list[str]:
    """Return the canonical lineup filtered by enable+install status.

    Alias for ``installed_council_providers`` — kept as the public
    name every CLI and MCP caller already uses. The PATH
    filter (added 2026-05-19) makes the 1-member council case the
    natural default for users who haven't installed all three CLIs,
    rather than a 3-member council that fails 2 of 3.
    """
    return installed_council_providers(explicit)
