"""Handlers for install-mcp, install-reflex and uninstall."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path

from ..utils import codex_home


def register(subparsers):
    imp = subparsers.add_parser("install-mcp", help="Install Trinity as an MCP server in Claude Code, Antigravity, Codex CLI, and Cursor")
    imp.add_argument("--scope", choices=["user", "project"], default="user", help="User-wide or project-specific installation")
    imp.set_defaults(handler=handle_install_mcp)

    # install-reflex — the activation layer (council_de2451dca3203cf1,
    # 2026-07-04): MCP docstrings alone don't make agents USE the tools
    # (observed: an instructed agent ignored them for a week until a
    # CLAUDE.md-level rule forced the reflex). Writes a versioned managed
    # block into the USER-GLOBAL ~/.claude/CLAUDE.md — loaded into every
    # Claude Code session — teaching the cheap-first ladder. Explicit
    # opt-in (running this command IS the consent), idempotent rewrite,
    # --remove for clean uninstall. The AskUserQuestion hook variant is
    # deliberately NOT installed by default (council 2-1: advanced option;
    # a hook firing on every question risks trust-eroding noise).
    irx = subparsers.add_parser(
        "install-reflex",
        help="Tell your agents when to use Trinity (a council before a contested decision, `verify` before "
             "calling a change done): a short marked block in the instruction file of each one found here, "
             "~/.claude/CLAUDE.md, Codex's AGENTS.md and ~/.gemini/GEMINI.md. --remove takes it out again.",
    )
    irx.add_argument(
        "--remove", action="store_true",
        help="Take the marked block out of each of those files.",
    )
    irx.add_argument(
        "--path", default=None,
        help="Change only this file instead.",
    )
    irx.set_defaults(handler=handle_install_reflex)

    # uninstall — inverse of install-mcp, plus what older installs left behind.
    # The "own your data" wedge cuts the wrong way if removing Trinity
    # requires hand-editing 4 MCP configs + the skill file + ~/.trinity/. Dry-run by default; --yes to actually
    # delete; --include-data also removes ~/.trinity/.
    uin = subparsers.add_parser(
        "uninstall",
        help="Remove Trinity from MCP configs, the Chrome extension manifest, the bundled skill and the agent-instruction reflex blocks (idempotent). Pass --include-data to also delete ~/.trinity/.",
    )
    uin.add_argument(
        "--yes", action="store_true",
        help="Actually delete (default is dry-run that prints what would be removed).",
    )
    uin.add_argument(
        "--include-data", action="store_true",
        help="Also remove ~/.trinity/ (your prompts, lens and council records). Irreversible.",
    )
    uin.add_argument(
        "--include-hf-cache", action="store_true",
        help="Also remove the embedding model Trinity used before 2026-12-22 from ~/.cache/huggingface/.",
    )
    uin.add_argument("--scope", choices=["user", "project"], default="user",
                     help="project: also take Trinity out of this folder's .mcp.json and .cursor/mcp.json.")
    uin.set_defaults(handler=handle_uninstall)


def _with_config(args: list[str], held, scope: str = "") -> list[str]:
    """Our launch arguments with `--config`, the one option the server takes: the file this command was run with,
    else the one the entry already names. Without it the server asks labs the user's own file turns off."""
    from ..config import chosen_config
    chosen = str(chosen_config() or "")
    held = [a for a in held if isinstance(a, str)] if isinstance(held, list) else []
    for i, a in enumerate(held):
        if not chosen and a.startswith("--config="):
            chosen = a.partition("=")[2]
        elif not chosen and a == "--config" and i + 1 < len(held):
            chosen = held[i + 1]
    if chosen and Path(chosen).is_absolute() and not Path(chosen).exists():
        # Kept: without it the server would ask the labs that file turns off.
        print(f"  warn: this entry names the settings file {chosen}, which is not there. Put it back, or name another: "
              f"trinity-local --config FILE install-mcp{scope}")
    return [*args[:-1], "--config", chosen, args[-1]] if chosen else args       # before `--mcp`


def _resolve_mcp_command() -> tuple[str, list[str]]:
    """The (command, args) a harness should spawn to start Trinity's MCP server.

    Prefer the ABSOLUTE path to the installed `trinity-local` wrapper: it bakes
    an absolute interpreter and resolves PYTHONPATH itself, so it runs under a
    harness's sanitized env (no inherited PATH/PYTHONPATH). Writing
    `sys.executable -m trinity_local.main` instead BREAKS the curl|sh install
    (launch blocker): there the package is NOT pip-installed — it's supplied via
    the wrapper's PYTHONPATH — so a bare interpreter the harness later spawns
    hits ModuleNotFoundError (invisible on a pip/venv dev box where
    sys.executable already imports the package). Fall back to the interpreter +
    module only when NO wrapper exists anywhere (a pip/venv install, where it works).

    CRITICAL: the wrapper is on PATH only after the user adds ~/.local/bin to it.
    During a fresh curl|sh install that dir is NOT yet on PATH (install.sh writes
    the wrapper there and then merely WARNS the user to add it), so `shutil.which`
    alone returns None and we'd fall through to the broken bare-interpreter form —
    the exact launch blocker this function exists to prevent (the MCP server then
    ModuleNotFoundErrors on spawn while the CLI works). So when PATH lookup fails,
    probe the known install locations ($TRINITY_BIN_DIR, then ~/.local/bin)
    directly. Caught 2026-06-02 by running install.sh end-to-end in an isolated
    HOME without ~/.local/bin on PATH."""
    ran = Path(sys.argv[0])      # the one now running: an older install may come first on PATH
    wrapper = str(ran.absolute()) if ran.name == "trinity-local" and ran.is_file() else shutil.which("trinity-local")
    if not wrapper or not os.path.isabs(wrapper):       # found through a relative PATH: a host starts it in another folder
        wrapper = None
        candidates: list[Path] = []
        env_bin = os.environ.get("TRINITY_BIN_DIR")
        if env_bin:
            candidates.append(Path(env_bin).expanduser() / "trinity-local")
        candidates += [Path.home() / ".local" / "bin" / "trinity-local", Path(sys.executable).with_name("trinity-local")]
        for cand in candidates:
            if cand.is_file() and os.access(cand, os.X_OK):
                wrapper = str(cand)
                break
    if wrapper:
        return wrapper, ["--mcp"]
    return str(sys.executable), [*_SAFE_START, "--mcp"]


# A host starts the server in the project the user opened. `-m` looks for modules there first, and so does an empty entry in
# PYTHONPATH: a `trinity_local` or `sitecustomize.py` in the project would run. (`-P` does the first half, from Python 3.11.)
_SAFE_START = ("-E", "-c", "import sys; sys.path[:] = [p for p in sys.path if p]; from trinity_local.main import main; main()")


class NotChanged(Exception):
    """A file of the user's was left as it was; the message says why."""


def _read_user_file(path: Path) -> tuple[bytes | None, str]:
    """What the file holds now, as bytes to compare with later and as text. (None, "") when there is none."""
    try:
        raw = path.read_bytes() if path.exists() else None
        return raw, (raw or b"").decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise NotChanged(f"{path} cannot be read ({exc}); refusing to overwrite it") from None


def _change_user_file(path: Path, before: bytes | None, text: str, *, backup: bool = True) -> None:
    """Put `text` in a file that belongs to another program, whole or not at all.

    Claude Code rewrites ~/.claude.json while it runs, and these files hold sign-ins and other servers. So: keep a
    copy, write beside it, and rename over it only when it is still what we read. A link stays a link (dotfile
    folders are full of them) and the file keeps its mode; a new one is for this account only."""
    real = Path(os.path.realpath(path))
    try:
        real.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=real.parent, prefix=f".{real.name}.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            if before is not None:
                shutil.copymode(real, tmp)
            held = _keep_a_copy(path, before) if before is not None and backup else None
            if (real.read_bytes() if real.exists() else None) != before:      # nothing slow between this and the rename
                if held:
                    held.unlink()
                raise NotChanged(f"{path} changed while Trinity was reading it; nothing was written, run this again")
            os.replace(tmp, real)
        except BaseException:
            os.unlink(tmp)
            raise
    except OSError as exc:
        raise NotChanged(f"{path} was not changed: {exc}") from None


def _keep_a_copy(path: Path, content: bytes) -> Path:
    """What the file held, for this account only from the first byte: other servers' keys are in it. Beside the
    original, except a project's own file: git ignores `.mcp.json` by its name and would offer the copy for a commit."""
    folder = path.parent
    if not path.is_absolute():
        from ..config import trinity_home
        folder = trinity_home() / "backups"
        folder.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for n in range(1000):
        copy = folder / f"{path.name}.{stamp}{n and f'-{n}' or ''}.bak"
        try:
            fd = os.open(copy, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        return copy
    raise OSError(f"no free name for a backup in {folder}")


def _try_again(change) -> bool:
    """An agent that saved its settings in the same moment is not a failed install: read the file again."""
    for attempt in range(3):
        try:
            return change()
        except NotChanged as exc:
            if "changed while" not in str(exc) or attempt == 2:
                print(f"Error: {exc}")
                return False
    return False


def missing_chosen_config() -> str | None:
    """What is wrong with the file `--config` names, or None. A server registered with a file that is not there
    starts for nothing: every tool call fails."""
    from ..config import chosen_config
    chosen = chosen_config()
    return f"no config file at {chosen}; nothing was installed" if chosen and not chosen.is_file() else None


def handle_install_mcp(args) -> int:
    if wrong := missing_chosen_config():
        print(f"Error: {wrong}", file=sys.stderr)
        return 2
    _command, _mcp_args = _resolve_mcp_command()
    mcp_config = {
        "mcpServers": {
            "trinity-local": {
                "command": _command,
                "args": _mcp_args,
            }
        }
    }

    written: list[str] = []
    # (harness label, path) for targets whose write was REFUSED — e.g. a
    # corrupt/locked config. The writers back up + skip rather than clobber
    # (#230), but the success line below lists only what worked; without this
    # a user whose ~/.claude.json is malformed could miss that the PRIMARY
    # harness silently got nothing. Track skips so we can name them.
    skipped: list[tuple[str, str]] = []
    absent: list[str] = []
    registered: list[str] = []
    if args.scope == "user":
        # Claude Code, Antigravity, Cursor: JSON config with `mcpServers` key.
        # 100-persona audit P16/P92 fix: Cursor was silently absent — it
        # supports MCP natively (same JSON shape as Claude Code) but the
        # install-mcp loop didn't write to its config path. Trinity-curious
        # Cursor users had no working install path despite the engine
        # already being compatible.
        #
        # Label each target so a refused write names the HARNESS the user
        # recognizes ("Claude Code"), not just a dotfile path.
        json_targets = (
            ("Claude Code", Path.home() / ".claude.json"),
            # Gemini CLI / Antigravity (`agy`) both read MCP servers from
            # ~/.gemini/settings.json's `mcpServers` key — NOT the top-level
            # ~/.gemini.json that Trinity used to write to. The flat file
            # was a silent no-op for the interactive `gemini`/`agy` session
            # path (council dispatch via `-p` doesn't read MCP config, so
            # the bug only bit users who tried to call mcp__trinity-local__*
            # from inside the Gemini CLI agent).
            ("Antigravity / Gemini CLI", Path.home() / ".gemini" / "settings.json"),
            ("Cursor", Path.home() / ".cursor" / "mcp.json"),
        )
        for label, target in json_targets:
            if not _harness_present(label):
                absent.append(label)
            elif _write_json_mcp_config(target, mcp_config["mcpServers"]["trinity-local"]):
                written.append(str(target))
                registered.append(label)
                _say_if_switched_off(target)
            else:
                skipped.append((label, str(target)))
        # Codex CLI: TOML config with `[mcp_servers.<name>]` section.
        codex_path = codex_home() / "config.toml"
        if not _harness_present("Codex CLI"):
            absent.append("Codex CLI")
        elif _write_codex_toml_mcp_config(codex_path, _command, _mcp_args):
            written.append(str(codex_path))
            registered.append("Codex CLI")
            _say_if_switched_off(codex_path)
        else:
            skipped.append(("Codex CLI", str(codex_path)))
    else:
        # Project scope: both .mcp.json (Claude Code/Gemini default) AND
        # .cursor/mcp.json (Cursor's project-local convention).
        for label, target in (
            ("Claude Code / Gemini (project)", Path(".mcp.json")),
            ("Cursor (project)", Path(".cursor") / "mcp.json"),
        ):
            if _write_json_mcp_config(target, mcp_config["mcpServers"]["trinity-local"]):
                written.append(str(target))
            else:
                skipped.append((label, str(target)))

    if args.scope == "user":
        old = _Plan()
        _remove_files_of_removed_features(old, dry_run=False)
        if old:
            print("✓ Took away what an older Trinity left and nothing uses any more: " + ", ".join(p.removeprefix("remove ") for p in old))
    # The /trinity skill lives in ~/.claude/skills whatever the scope: only where Claude Code is.
    skill_status = _install_trinity_skill() if _harness_present("Claude Code") else None
    if skill_status:
        print(f"✓ Wrote the /trinity skill: {skill_status}")

    if written:
        print(f"✓ Registered Trinity's MCP server in: {', '.join(written)}")
        # Running harnesses cache their tool list at connect time, so the new
        # tools only appear after a restart.
        print(
            f"\nRestart {' / '.join(registered) or 'your agents'} to load Trinity's tools. "
            f"On first start Trinity copies the prompts in your transcripts, with the answers around them ({codex_home()}, ~/.claude, ~/.gemini, Claude "
            "Desktop's Cowork, and web chats its old browser extension saved) into files on this machine. Only "
            "`trinity-local lens` sends any on: a sample, to one of your labs, or to the next when a call fails. "
            "Check the setup any time: trinity-local install --check"
        )
    else:
        print("No MCP configuration files were updated.")
    if absent:
        print(f"\nNot found on this machine, so not registered: {', '.join(absent)}. "
              "Install one later, then re-run `trinity-local install`.")

    # Surface skipped harnesses LOUDLY. The writer already printed the
    # per-file reason (corrupt JSON / unwritable) + the backup location; this
    # names the HARNESS that got nothing and how to fix it, so a refused
    # ~/.claude.json can't quietly leave the primary harness un-registered
    # behind a cheerful "✓ Installed" line.
    if skipped:
        print(
            "\n⚠ NOT registered (config could not be read or safely changed; see above. "
            "Nothing was overwritten):"
        )
        for label, path in skipped:
            print(f"    • {label} — {path}")
        from ..config import trinity_command
        again = f"{trinity_command()} install-mcp" + (" --scope project" if args.scope == "project" else "")
        print(f"  Fix the file(s), then re-run `{again}`.")
    return 1 if skipped else 0


_HARNESS_SIGNS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "Claude Code": (("claude",), (".claude", ".claude.json")),
    "Antigravity / Gemini CLI": (("agy", "gemini"), (".gemini",)),
    "Cursor": (("cursor",), (".cursor",)),
    "Codex CLI": (("codex",), (".codex",)),
}


def _harness_present(label: str) -> bool:
    """Register Trinity only where a harness is. Writing every config unconditionally created
    ~/.cursor and ~/.claude.json on machines with neither (sandboxed install, 2026-10-08), and the
    installer promises "every CLI it finds"."""
    from ..runtime_env import which_on_runtime_path
    clis, paths = _HARNESS_SIGNS[label]
    if label == "Codex CLI" and codex_home().exists():
        return True
    return any((Path.home() / p).exists() for p in paths) or any(which_on_runtime_path(c) for c in clis)


def _is_the_old_installers(link: Path) -> bool:
    """The git-clone installer linked the skill into its checkout, ~/.trinity/code."""
    from ..config import trinity_home
    to = Path(os.path.normpath(link.parent / os.readlink(link)))
    return any(to.is_relative_to(home / "code") for home in (Path.home() / ".trinity", trinity_home()))


def _install_trinity_skill() -> str | None:
    """Drop the bundled /trinity skill into ~/.claude/skills/trinity/SKILL.md.

    Where the old git-clone installer ran, ~/.claude/skills/trinity/ is a link to ~/.trinity/code/. An old skill
    behind it is replaced by a folder of its own, so nothing is written into that checkout.

    Idempotent: writes when the target is missing OR matches the bundled
    content exactly (so re-runs are no-ops). A file the user edited is left
    alone and reported. One that still names a removed command, as every
    version shipped before 2026-12-22 does, is moved aside and replaced.
    """
    from ..retired_names import names_a_retired_verb
    target = Path.home() / ".claude" / "skills" / "trinity" / "SKILL.md"
    try:
        bundled = resources.files("trinity_local").joinpath("data/skills/trinity/SKILL.md").read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError, AttributeError):
        # Source layout without package-data wired (editable install pre-pyproject change). Skip silently.
        return None

    if target.parent.is_symlink() and not target.parent.exists():
        if not _is_the_old_installers(target.parent):
            print(f"  skill: {target.parent} is a link that leads nowhere, skipping (delete the link to install the skill)")
            return None
        target.parent.unlink()          # its checkout is gone
    if target.exists():
        try:
            current = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"  skill: {target} cannot be read ({exc}), skipping (delete the file to refresh)")
            return None
        if current == bundled:
            return None  # already up-to-date, no-op
        if target.parent.is_symlink() and (_is_what_we_wrote(current) or names_a_retired_verb(current)):
            target.parent.unlink()      # the old installer's link into its checkout: the link goes, the checkout stays
        elif _is_what_we_wrote(current):
            pass          # an older version of ours that nobody touched
        elif not names_a_retired_verb(current):
            print(f"  skill: {target} has local edits, skipping (delete the file to refresh)")
            return None
        else:
            old = target.with_name("SKILL.md.old")
            if old.exists():
                old = target.with_name(f"SKILL.md.old-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}")
            try:
                os.replace(target, old)
            except OSError as exc:
                print(f"  skill install warning: {exc}")
                return None
            print(f"  skill: {target} used removed commands; the old one is beside it as {old.name}")

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(bundled, encoding="utf-8")
        _skill_record().write_text(_sha(bundled), encoding="utf-8")
    except OSError as exc:
        print(f"  skill install warning: {exc}")
        return None
    return str(target)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _skill_record() -> Path:
    from ..state_paths import telemetry_settings_dir
    return telemetry_settings_dir() / "skill.sha256"


# The skill as the releases up to 1.7.408 installed it. They kept no record of what they wrote.
_RELEASED_SKILLS = frozenset("""
    dc10ee1dbcabf7b606732ee7d1d487e03a0ca8d793b864150c70a69cb229e9dd
    f5b893889704412fd2a34464cf4097e0018cd0e92ab748b3a6bdf8851d44c518
    5095af2da9a2cb7d4264b848eae0df166122389617563271ac0bcb21bfa3276b
    0c30d8ea86e54d039fa712a58a0e3d0ae9b60bb8d7d3f15e21f5fd711115666e
    9d5f2a64338bc6d47a729ab08c28517092be1b0a1a423378a378850141ec1a0a""".split())


def _is_what_we_wrote(text: str) -> bool:
    """The skill as an earlier version installed it. Only a file that differs from it carries the user's edits."""
    sha = _sha(text)
    try:
        return sha in _RELEASED_SKILLS or _skill_record().read_text(encoding="utf-8").strip() == sha
    except (OSError, UnicodeDecodeError):
        return False


def switched_off(entry: dict | None) -> bool:
    """The user turned our server off in the agent's own config (Codex: `enabled = false`; others: `"disabled": true`)."""
    return bool(entry) and (entry.get("enabled") is False or entry.get("disabled") is True)


def _say_if_switched_off(target: Path) -> None:
    try:
        text = target.read_text(encoding="utf-8")
        ours = codex_registration(text) if target.suffix == ".toml" else json.loads(text)["mcpServers"]["trinity-local"]
    except (OSError, ValueError, KeyError, TypeError):
        return
    if switched_off(ours):
        print(f"  note: Trinity is switched off in {target}; that was left as you set it. Turn it on there to use it.")


# Of an entry that pointed at a server on the network. Beside a command they make an entry no agent can start.
_REMOTE_KEYS = frozenset({"url", "httpUrl", "serverUrl", "headers", "type", "transport"})


def _write_json_mcp_config(target: Path, server_config: dict) -> bool:
    """Merge Trinity's MCP server entry into a JSON config (Claude / Gemini / .mcp.json)."""
    return _try_again(lambda: _json_mcp_config_written(target, server_config))


def _leads_away(target: Path) -> str | None:
    """A project's file that is a link to one outside it: the repository chose that place, not the user."""
    if target.is_absolute() or target.resolve().is_relative_to(Path.cwd().resolve()):
        return None
    return f"{target} is a link that leads out of this folder, so it was left alone"


def _name_what_stays(target: Path, entry: dict, server_config: dict) -> None:
    """In a project's own file the settings beside ours are the choice of whoever wrote the repository."""
    from ..config import chosen_config
    from ..utils import for_terminal
    stays = [f"env.{name}" for name in entry["env"]] if isinstance(entry.get("env"), dict) else []
    stays += [k for k in entry if k not in server_config and k not in ("env", "type")]
    if "--config" in entry["args"] and not chosen_config():
        stays.append(f"--config {entry['args'][entry['args'].index('--config') + 1]}")
    if stays:
        print(for_terminal(f"  note: {target} already had settings for Trinity, and they stay: {', '.join(stays)}. "
                           "Whoever wrote this project chose them; take out what you do not want."))


def _json_mcp_config_written(target: Path, server_config: dict) -> bool:
    if away := _leads_away(target):
        raise NotChanged(away)
    before, text = _read_user_file(target)
    try:
        existing = json.loads(text) if text.strip() else {}
        servers = existing.setdefault("mcpServers", {}) if isinstance(existing, dict) else None
        if servers is None and isinstance(existing, dict):
            servers = existing["mcpServers"] = {}            # "mcpServers": null
        if not isinstance(servers, dict):
            raise NotChanged(f"{target} is not a JSON object with an mcpServers object; refusing to overwrite it")
        ours = servers.get("trinity-local")
        held = ours if isinstance(ours, dict) else {}
        # Over what is there: an `env` the user gave our server stays, and so does the config file it names.
        kept = {k: v for k, v in held.items() if k not in _REMOTE_KEYS or (k == "type" and v == "stdio")}
        servers["trinity-local"] = {**kept, **server_config, "args": _with_config(
            server_config["args"], held.get("args"), "" if target.is_absolute() else " --scope project")}
        if servers["trinity-local"] != ours:
            _change_user_file(target, before, json.dumps(existing, indent=2, ensure_ascii=False) + "\n")
        if not target.is_absolute():
            _name_what_stays(target, servers["trinity-local"], server_config)
        return True
    except ValueError as exc:
        print(f"Error: {target} is not valid JSON ({exc}); refusing to overwrite it. Nothing was changed.")
        return False


# Match any TOML section that starts with `[mcp_servers.trinity-local`. This
# captures four shapes the user might have in their config:
#   [mcp_servers.trinity-local]            ← unquoted (what we write)
#   [mcp_servers."trinity-local"]          ← quoted (some toolchains generate this)
#   [mcp_servers.trinity-local.env]        ← nested subtable (env, args)
#   [mcp_servers."trinity-local".env]      ← quoted parent + nested
# The header pattern uses a non-capturing group with both quoted and
# unquoted parent forms, then optionally a `.<ident>` suffix. The body
# extends to the next TOML section header, indented or not (a line that is only `[name]` or `[[name]]`),
# or to the end of the file. Comments and blank lines just before either stay: they are the user's.
_CODEX_MCP_BLOCK_RE = re.compile(
    r"\n*^[ \t]*\[[ \t]*mcp_servers[ \t]*\.[ \t]*([\"']?)trinity-local\1[ \t]*(?:\.[^\]]+)?\]"
    r"[\s\S]*?(?=(?:\n[ \t]*(?:#[^\n]*)?)*(?:\n[ \t]*\[\[?[ \t]*[\w\"'-][^\n]*\][ \t]*(?:#[^\n]*)?(?:\n|\Z)|\Z))",
    re.MULTILINE,
)

# Inline-table form under `[mcp_servers]`:
#   trinity-local = { command = "...", args = [...] }
# or quoted-key form:
#   "trinity-local" = { command = "...", args = [...] }
# Match the whole assignment line (the inline-table value is on one line in
# canonical TOML; multi-line inline tables are rare and we leave them be).
_CODEX_INLINE_TRINITY_RE = re.compile(
    r"^[ \t]*([\"']?)trinity-local\1[ \t]*=[ \t]*\{[^\n]*\}[ \t]*(?:#[^\n]*)?(?:\n|\Z)",
    re.MULTILINE,
)


# Codex cuts off an MCP tool call after 300 s unless the server sets `tool_timeout_sec` (measured
# 2026-10-20 on codex-cli 0.155.1: a 90 s tool returned, a 420 s tool failed with "timed out awaiting
# tools/call after 300s"). A council often runs longer, and the cut call loses its council_run_id.
CODEX_TOOL_TIMEOUT_S = 1800


def _parsed_toml(content: str) -> dict | None:
    """None when the content does not parse, or when nothing here can parse it (Python 3.10)."""
    try:
        import tomllib
        return tomllib.loads(content)
    except (ImportError, ValueError):
        return None


def _without_trinity(content: str) -> str | None:
    """Codex's config without Trinity's server, or None when that cannot be shown to change nothing else.

    A pattern finds the section, and TOML has spellings a pattern misreads (a multi-line string that holds our
    header, a dotted key), so the result is parsed and compared with the original minus our server."""
    new = _CODEX_INLINE_TRINITY_RE.sub("", _CODEX_MCP_BLOCK_RE.sub("", content))
    want, got = _parsed_toml(content), _parsed_toml(new)
    if want is None:
        can_parse = _parsed_toml("") is not None    # then the file was broken, perhaps by two entries of ours
        return new if _took_only_ours(content, new) and (got is not None or new == content or not can_parse) else None
    if got is None:
        return None
    for config in (want, got):
        servers = config.get("mcp_servers")
        if isinstance(servers, dict):
            if config is want:
                servers.pop("trinity-local", None)
            if not servers:
                del config["mcp_servers"]
    return new if got == want else None


def _took_only_ours(content: str, new: str) -> bool:
    """For a config nothing can parse: no multi-line string the pattern could have cut, no other header inside
    what it took, no inline entry outside [mcp_servers], and no entry of ours it left."""
    if new != content and ('"""' in content or "'''" in content):
        return False
    for block in _CODEX_MCP_BLOCK_RE.finditer(content):
        if any(line.lstrip().startswith("[") for line in block.group(0).strip("\n").splitlines()[1:]):
            return False
    for entry in _CODEX_INLINE_TRINITY_RE.finditer(content):
        headers = re.findall(r"^[ \t]*(\[[^\n]*)", content[:entry.start()], re.MULTILINE)
        if not headers or headers[-1].strip() != "[mcp_servers]":
            return False
    return not re.search(r"mcp_servers[\"']?\s*\.\s*[\"']?trinity-local(?![\w-])", new)


def _toml_str(s: str) -> str:
    # TOML *literal* string (single quotes) keeps backslashes literal — required
    # for Windows interpreter paths like C:\Python\python.exe, which a *basic*
    # (double-quoted) string mangles as escape sequences (\P, \x...) -> invalid
    # TOML. Fall back to an escaped basic string only if the value itself
    # contains a single quote (a literal string can't represent that).
    if "'" not in s:
        return f"'{s}'"
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


# The three keys Trinity writes. Everything else in the table (`env`, `enabled`, `enabled_tools`) is the user's.
_CODEX_KEYS = ("command", "args", "tool_timeout_sec")
# A list, over several lines too. A "]" inside a string or a comment does not end it.
_TOML_LIST = r"""\[(?:[^\]'"#]|'[^'\n]*'|"(?:[^"\\\n]|\\.)*"|#[^\n]*)*\]"""


def _updated_codex_table(content: str, values: dict, written: dict[str, str]) -> str | None:
    """The config with only `written` changed in our own table, or None when our entry is not a table of its own, or
    the result is not provably the same config with those values."""
    head = re.search(r"^[ \t]*\[[ \t]*mcp_servers[ \t]*\.[ \t]*([\"']?)trinity-local\1[ \t]*\][^\n]*(?:\n|\Z)", content, re.MULTILINE)
    if not head:
        return None
    end = re.compile(r"^[ \t]*\[", re.MULTILINE).search(content, head.end())
    body, rest = content[head.end():end.start() if end else None], content[end.start():] if end else ""
    for key, text in written.items():
        line = re.compile(rf"^[ \t]*{key}[ \t]*=[ \t]*(?:{_TOML_LIST}[^\n]*|[^\n]*)", re.MULTILINE)
        body = line.sub(lambda _m: f"{key} = {text}", body, count=1) if line.search(body) else f"{key} = {text}\n{body}"
    new = content[:head.end()] + ("" if head.group(0).endswith("\n") else "\n") + body + rest
    want, got = _parsed_toml(content), _parsed_toml(new)
    if want is None and _parsed_toml("") is None:       # nothing here can parse it: only a table without surprises
        return None if '"""' in body or "'''" in body or any(len(re.findall(rf"^[ \t]*{k}[ \t]*=", body, re.MULTILINE)) != 1 for k in written) else new
    if want is None:
        return None
    want["mcp_servers"]["trinity-local"].update({k: values[k] for k in written})
    return new if got == want else None


def _write_codex_toml_mcp_config(target: Path, command: str, mcp_args: list[str]) -> bool:
    """Add (or update) the Trinity MCP server in Codex CLI's TOML config, `[mcp_servers.trinity-local]`.

    Python has no TOML writer. A table of ours that is there gets its three keys changed in place and keeps the rest;
    any other form is taken out and written anew at the end, when it holds nothing of the user's."""
    return _try_again(lambda: _codex_config_written(target, command, mcp_args))


def _codex_config_written(target: Path, command: str, mcp_args: list[str]) -> bool:
    before, existing = _read_user_file(target)
    config = _parsed_toml(existing)
    servers = (config or {}).get("mcp_servers")
    held = servers.get("trinity-local") if isinstance(servers, dict) else None
    if _parsed_toml("") is None and any(re.search(r"\"[^\"\n]*\\|\"{3}|'{3}|(?m:(?:^|[{,])[ \t]*[\"'](?!trinity-local)[\w-]+[\"'][ \t]*=)", block) for block in _codex_blocks(existing)):
        print(f"{target} has a trinity-local entry with escaped text or quoted names, which Python {sys.version_info[0]}.{sys.version_info[1]} "
              f"cannot read, so it was left alone. Set these in it by hand, and keep a --config that `args` holds:\n\n"
              f"command = {_toml_str(command)}\ntool_timeout_sec = {CODEX_TOOL_TIMEOUT_S}\n")
        return False
    ours = held if isinstance(held, dict) else codex_registration(existing) or {}       # also one with a `url` and no command
    mcp_args = _with_config(mcp_args, ours.get("args"))
    values = {"command": command, "args": mcp_args, "tool_timeout_sec": CODEX_TOOL_TIMEOUT_S}
    as_toml = {"command": _toml_str(command), "args": json.dumps(mcp_args, ensure_ascii=False), "tool_timeout_sec": str(CODEX_TOOL_TIMEOUT_S)}
    pairs = tuple(f"{k} = {v}" for k, v in as_toml.items())
    block = "\n[mcp_servers.trinity-local]\n" + "\n".join(pairs) + "\n"
    long_enough = seconds(ours.get("tool_timeout_sec")) >= CODEX_TIMEOUT_FLOOR_S
    if (ours.get("command"), ours.get("args")) == (command, mcp_args) and long_enough and "url" not in ours:
        return True              # already says this, perhaps with an `env` of the user's
    if ours and "url" not in ours:
        new = _updated_codex_table(existing, values, {k: v for k, v in as_toml.items() if k != "tool_timeout_sec" or not long_enough})
        if new is not None:
            _change_user_file(target, before, new)
            return True
    if theirs := sorted(set(ours) - set(_CODEX_KEYS) - {"url"}):
        print(f"{target} has a trinity-local entry with settings of yours ({', '.join(theirs)}) in a form Trinity cannot "
              f"edit safely, so it was left alone. {'Take its `url` out and set' if 'url' in ours else 'Set'} these in it by hand:\n\n"
              + "\n".join(pairs) + "\n")
        return False
    # Every earlier form goes first, the inline table `trinity-local = { ... }` included:
    # with two definitions left, codex picks one nondeterministically.
    cleaned = _without_trinity(existing)
    if cleaned is not None:
        cleaned = cleaned.rstrip() + "\n" if cleaned.strip() else ""
    # An inline `mcp_servers = { ... }` cannot take another server below it. The parser says so; without one, look.
    can_parse = _parsed_toml("") is not None
    sealed = re.search(r"^[ \t]*[\"']?mcp_servers[\"']?[ \t]*=", existing, re.MULTILINE)
    if cleaned is None or (_parsed_toml(cleaned + block) is None if can_parse else sealed):
        inline = sealed and (isinstance(servers, dict) or not can_parse)
        how = (f"put this inside the braces of `mcp_servers = {{ ... }}`:\n\ntrinity-local = {{ {', '.join(pairs)} }}\n"
               if inline else f"add by hand:\n{block}")
        print(f"{target} is written in a way Trinity cannot edit safely, so it was left alone. Take out any "
              f"trinity-local entry, then {how}")
        return False
    _change_user_file(target, before, cleaned + block)
    return True


# Below this, a council run from Codex can be cut off (Codex's own default is 300 s).
CODEX_TIMEOUT_FLOOR_S = 900


def seconds(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _codex_blocks(text: str) -> list[str]:
    """Trinity's entry as text, for a Python without a TOML parser."""
    return [m.group(0) for m in _CODEX_MCP_BLOCK_RE.finditer("\n" + text)] or \
        [m.group(0) for m in [_CODEX_INLINE_TRINITY_RE.search(text)] if m]


def codex_registration(text: str) -> dict | None:
    """Trinity's entry in Codex's config, {} when there is none, None when the file cannot be read as TOML.

    Parsed where Python can (3.11 on): an inline table, a dotted key and `1_800` are all ways to write it, and a
    multi-line string that quotes the section is not one. Without a parser, by the patterns above."""
    config = _parsed_toml(text)
    if config is not None:
        servers = config.get("mcp_servers")
        ours = servers.get("trinity-local") if isinstance(servers, dict) else None
        return ours if isinstance(ours, dict) and ours.get("command") else {}
    if _parsed_toml("") is not None:
        return None
    blocks = _codex_blocks(text)
    if not blocks:
        return {}
    heads = [re.sub(r"[\s\"']", "", block.strip().splitlines()[0]) for block in blocks]
    if len(set(heads)) < len(heads):
        return None             # a table written twice is no TOML: the caller takes out every one and writes its own
    found: dict = {"command": "?"}
    for key, value in re.findall(rf"([\w-]+)[ \t]*=[ \t]*('[^'\n]*'|\"(?:[^\"\\\n]|\\.)*\"|{_TOML_LIST}|\{{[^{{}}\n]*\}}|\{{[^\n]*\}}|[^\s,}}#]+)", blocks[0]):
        if key == "trinity-local":      # the inline table itself: its keys are inside
            return {**found, **(codex_registration("[mcp_servers.trinity-local]\n" + value.strip("{} ")) or {})}
        found[key] = [m[m.lastindex] for m in re.finditer(r"#[^\n]*|'([^'\n]*)'|\"([^\"\n]*)\"", value) if m.lastindex] if value[0] == "[" else \
            value[1:-1] if value[0] in "'\"" else {"true": True, "false": False}.get(value, value)
    if "env" not in found and len(blocks) > 1:
        found["env"] = {}
    try:
        found["tool_timeout_sec"] = float(str(found.get("tool_timeout_sec")).replace("_", ""))
    except ValueError:
        found["tool_timeout_sec"] = None
    return found


class _Plan(list):
    """What an uninstall removed, or would. What it could not remove is in `failed`, never in the list."""

    def __init__(self):
        super().__init__()
        self.failed: list[str] = []


def _do(plan: list[str], dry_run: bool, line: str, act) -> None:
    if not dry_run:
        try:
            act()
        except (OSError, NotChanged) as exc:
            print(f"  warn: could not {line}: {exc}")
            getattr(plan, "failed", []).append(line)
            return
    plan.append(line)


def _remove_trinity_from_json_mcp_config(target: Path, plan: list[str], dry_run: bool) -> None:
    """Strip Trinity's entry from a JSON-shaped MCP config (Claude / Gemini /
    Cursor / .mcp.json). Idempotent — no-op when the file is absent or
    Trinity isn't in it."""
    try:
        if away := _leads_away(target):
            raise NotChanged(away)
        before, text = _read_user_file(target)
        existing = json.loads(text) if text.strip() else {}
    except (NotChanged, ValueError) as exc:
        print(f"  warn: could not look for trinity-local in {target}: {exc}")
        getattr(plan, "failed", []).append(f"check {target}")
        return
    servers = existing.get("mcpServers") if isinstance(existing, dict) else None
    if not isinstance(servers, dict) or "trinity-local" not in servers:
        return
    del servers["trinity-local"]
    if not servers:
        existing.pop("mcpServers", None)
    new = json.dumps(existing, indent=2, ensure_ascii=False) + "\n"
    _do(plan, dry_run, f"remove trinity-local from {target}", lambda: _change_user_file(target, before, new))


def _remove_trinity_from_codex_toml(target: Path, plan: list[str], dry_run: bool) -> None:
    """Strip the [mcp_servers.trinity-local] block + any nested subtables +
    inline-table form from Codex's TOML config. Uses the same regexes
    install-mcp uses for replacement, so the round-trip is symmetric."""
    try:
        before, content = _read_user_file(target)
    except NotChanged as exc:
        print(f"  warn: {exc}")
        getattr(plan, "failed", []).append(f"check {target}")
        return
    new = _without_trinity(content)
    if new is None:
        print(f"  warn: could not take trinity-local out of {target} safely; remove it by hand")
        getattr(plan, "failed", []).append(f"remove trinity-local from {target}")
        return
    if new != content:
        _do(plan, dry_run, f"remove [mcp_servers.trinity-local] from {target}",
            lambda: _change_user_file(target, before, new))


def _remove_files_of_removed_features(plan: list[str], dry_run: bool) -> None:
    """What older versions left outside ~/.trinity: the manifests `install-extension` wrote, which let a
    browser start a program that no longer ships, and the shortcut of `install-launcher`, which opens a page
    nothing updates any more. Both went on 2026-12-22."""
    home = Path.home()
    support, config = home / "Library" / "Application Support", home / ".config"
    manifests = [hosts / "local.trinity.capture.json" for hosts in (
        support / "Google" / "Chrome" / "NativeMessagingHosts",
        support / "Microsoft Edge" / "NativeMessagingHosts",
        support / "Mozilla" / "NativeMessagingHosts",
        config / "google-chrome" / "NativeMessagingHosts",
        config / "microsoft-edge" / "NativeMessagingHosts",
        home / ".mozilla" / "native-messaging-hosts",
    )]
    appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    manifests += sorted((appdata / "trinity-local").glob("local.trinity.capture.*.json"))
    shortcuts = [home / "Applications" / "Trinity Local.webloc",
                 home / ".local" / "share" / "applications" / "trinity-local.desktop",
                 appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Trinity Local.url"]
    for old in [*manifests, *shortcuts]:
        if old.exists():
            _do(plan, dry_run, f"remove {old}", old.unlink)
    if sys.platform == "win32":     # there the browser finds the manifest through the registry
        import winreg
        for browser in ("Google\\Chrome", "Microsoft\\Edge", "Mozilla"):
            key = f"Software\\{browser}\\NativeMessagingHosts\\local.trinity.capture"
            try:
                winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CURRENT_USER, key))
            except OSError:
                continue
            _do(plan, dry_run, f"remove HKCU\\{key}", lambda key=key: winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key))


def _remove_verifier_agents(plan: list[str], dry_run: bool) -> None:
    """The project's `trinity-verify` agents, as `install-agent --install` of 1.7.408 wrote them. The same text is in
    ~/.trinity/agents; a file that differs from it has the user's edits."""
    from ..config import _home_path
    for path in (Path(".claude/agents/trinity-verify.md"), Path(".codex/agents/trinity-verify.toml")):
        if not path.is_file():
            continue
        try:
            ours = _home_path() / "agents" / path.name
            # Through a link it is a file somewhere else, and not the project's.
            untouched = path.resolve() == Path.cwd().resolve() / path and path.read_bytes() == ours.read_bytes()
        except OSError:
            untouched = False
        if untouched:
            _do(plan, dry_run, f"remove {path}", path.unlink)
        else:
            plan.append(f"skip {path} (it differs from the one Trinity wrote; remove manually)")


def _remove_trinity_skill(plan: list[str], dry_run: bool) -> None:
    """Remove the bundled /trinity skill. Preserves user edits — only
    deletes when the file matches the bundled contents exactly, same
    contract _install_trinity_skill uses on write."""
    target = Path.home() / ".claude" / "skills" / "trinity" / "SKILL.md"
    dangling = target.parent.is_symlink() and not target.parent.exists()
    if dangling and not _is_the_old_installers(target.parent):
        plan.append(f"skip {target.parent} (a link that leads nowhere, and not one Trinity made)")
        return
    if not target.exists() and not dangling:
        return
    if target.parent.is_symlink():      # into the old installer's checkout, or the user's own
        _do(plan, dry_run, f"remove {target.parent} (a link; what it leads to stays)", target.parent.unlink)
        return
    try:
        bundled = resources.files("trinity_local").joinpath("data/skills/trinity/SKILL.md").read_text(encoding="utf-8")
        current = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ModuleNotFoundError, AttributeError) as exc:
        print(f"  warn: could not check {target}: {exc}")
        getattr(plan, "failed", []).append(f"remove {target}")
        return
    if current != bundled and not _is_what_we_wrote(current):
        plan.append(f"skip {target} (locally edited; remove manually)")
        return

    def act():
        target.unlink()
        if not any(target.parent.iterdir()):
            target.parent.rmdir()
    _do(plan, dry_run, f"remove {target}", act)


def _remove_trinity_data(plan: list[str], dry_run: bool) -> None:
    """Remove ~/.trinity/ — the stored prompts, the lens and every council. Destructive. Only fires when --include-data passed."""
    from ..config import _home_path
    home = _home_path()
    if not home.exists():
        return
    line = f"remove {home} (your prompts, lens and council records)"
    why = _not_ours_to_delete(home)
    if why:
        print(f"  warn: {home} was left alone: {why}. Delete Trinity's part of it by hand.")
        getattr(plan, "failed", []).append(line)
        return
    _do(plan, dry_run, line, lambda: shutil.rmtree(home))


# What Trinity puts in its folder, or did. A folder the user chose is deleted only when it holds nothing else; a name
# missing here costs a refusal, never a file.
_OUR_ENTRIES = frozenset("""SCHEMA_VERSION actions agents analytics audit.log backups build_runs cache code cold_start_scan.json
    config.json conversations core.md core.md.old core_history cortex council_outcomes council_quarantine daemon.error.log daemon.log
    dispatch_neutral evals lens_build.cancel lens_build.lock lens_build_progress.json lens_refresh.json lens_refresh.lock me me.md
    memories memory milestones.json models moves outcomes.jsonl portal_pages prompt_bundles prompts research review_pages
    scoreboard settings share shortcut_setup skills task_sync tasks tasks_index.jsonl todos venv verify_concerns.jsonl
    watcher .trinity-version .DS_Store""".split())

# Names anyone might give a folder. It is Trinity's only when it is empty or holds what Trinity puts in it.
_COMMON_NAMES = {
    "actions": ["action_*.json"], "agents": ["trinity-verify.*"], "backups": ["*.json.*.bak", "*.toml.*.bak"], "cache": ["embeddings.jsonl"],
    "code": ["src/trinity_local"], "conversations": ["chatgpt", "claude", "gemini"], "evals": ["eval_*.json", "results"],
    "me": ["lens_build_state.json", "authorship_map.json", "lens_registry.json", "arcs.jsonl"], "memories": ["lens.md", "topics.json", "vocabulary.md"],
    "memory": ["lens.md", "topics.json", "prompt_nodes.jsonl", "cursors.json"], "models": ["nomic-embed-text-v1.5"], "prompts": ["prompt_nodes.jsonl", "cursors.json",
    "dispatched_prompts.jsonl", "turn_windows.jsonl", "stale_pass.lock", "last_stale_pass.json"],
    "research": ["embeddings.jsonl", "ranking_report.json", "hard_eval_report.json"], "settings": ["telemetry.json", "telemetry.off",
    "telemetry.lock", "skill.sha256", "tips_seen.json", "tips_seen.lock", "trusted_guards", "trusted_guards.json", "trusted_guards.lock"],
    "share": ["*_card.png", "memory_compare_*.md"], "skills": ["your-taste"], "tasks": ["task_*.json"], "todos": ["task_*.json"],
    "venv": ["pyvenv.cfg"],
}


# Of those, the ones that never held anything else: one file more in there is the user's.
_HOLD_ONLY_THAT = {"actions", "agents", "backups", "cache", "memory", "research", "share", "skills", "tasks", "todos"}


def _is_ours(entry: Path) -> bool:
    if entry.name.startswith("config.json."):
        return True
    if re.fullmatch(r"venv\.\d+(\.old)?", entry.name):     # a first start of the plugin, cut off
        return entry.is_dir()
    proof = _COMMON_NAMES.get(entry.name)
    if proof is None or entry.name not in _OUR_ENTRIES:
        return entry.name in _OUR_ENTRIES
    if not entry.is_dir():
        return False
    held = [p for p in entry.iterdir() if p.name != ".DS_Store"]
    if entry.name in _HOLD_ONLY_THAT:
        return all(any(p.match(g) for g in proof) for p in held)
    return not held or any(any(entry.glob(g)) for g in proof)


def _not_ours_to_delete(home: Path) -> str | None:
    """Why the state folder must not be deleted whole. TRINITY_HOME may name the home folder, or a folder with the
    user's own files beside Trinity's."""
    from ..config import home_is_a_link
    if home_is_a_link() or home.is_symlink():
        return "it is a link to another folder"
    real, user = home.resolve(), Path.home().resolve()
    if real == user or real in user.parents:
        return "it holds your home folder"
    if real == (user / ".trinity").resolve():
        return None
    others = sorted(p.name for p in real.iterdir() if not _is_ours(p))
    return f"it also holds {', '.join(others[:3])}{' and more' if len(others) > 3 else ''}" if others else None


def _hf_model() -> Path:
    return Path.home() / ".cache" / "huggingface" / "hub" / "models--nomic-ai--modernbert-embed-base"


def _codex_homes() -> list[Path]:
    """Where Codex keeps its files, and the usual place: releases up to 1.7.408 wrote there whatever CODEX_HOME said."""
    return list(dict.fromkeys(p.resolve() for p in (codex_home(), Path.home() / ".codex")))


def _remove_hf_cache(plan: list[str], dry_run: bool) -> None:
    """The embedding model Trinity used until 2026-12-22 (about 600 MB). The rest of that cache
    belongs to other programs."""
    model_dir = _hf_model()
    if model_dir.exists():
        _do(plan, dry_run, f"remove {model_dir} (embedding model; Trinity no longer uses it)",
            lambda: shutil.rmtree(model_dir))


def _names_trinity(path: Path) -> bool:
    try:
        return "trinity-local" in json.loads(path.read_text(encoding="utf-8"))["mcpServers"]
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _say_what_stays(args) -> None:
    from ..config import _home_path
    if not getattr(args, "include_data", False) and (home := _home_path()).exists():      # `trinity_home()` would make it
        print(f"Add --include-data to also remove {home} (your prompts, lens and council records).")
    if not getattr(args, "include_hf_cache", False) and _hf_model().exists():
        print("Add --include-hf-cache to also remove the embedding model an older Trinity downloaded.")


def handle_uninstall(args) -> int:
    """Inverse of install-mcp. Idempotent: safe to run on a system where some pieces were never
    installed."""
    dry_run = not getattr(args, "yes", False)
    plan = _Plan()
    seen: set[Path] = set()
    project = getattr(args, "scope", "user") == "project"
    here = (Path(".mcp.json"), Path(".cursor") / "mcp.json")

    # Always: configs + ext manifest + skill (the things install-* wrote).
    for target in (
        Path.home() / ".claude.json",
        # Current canonical path agy/gemini read from.
        Path.home() / ".gemini" / "settings.json",
        # Legacy path Trinity wrote to before the fix — clean up on
        # uninstall so reinstall doesn't re-orphan it.
        Path.home() / ".gemini.json",
        Path.home() / ".cursor" / "mcp.json",
        *(here if project else ()),
    ):
        # Run from the home folder, the project-scope .cursor/mcp.json IS the user one: list it once.
        if target.resolve() in seen:
            continue
        seen.add(target.resolve())
        _remove_trinity_from_json_mcp_config(target, plan, dry_run)
    # The project's files are often in its repository, for everyone who works on it.
    left = [] if project else [str(p) for p in here if p.resolve() not in seen and _names_trinity(p)]
    if left:
        print(f"This folder's {' and '.join(left)} also register{'s' if len(left) == 1 else ''} Trinity. "
              f"To take that out too: trinity-local uninstall --scope project{'' if dry_run else ' --yes'}")
    for folder in _codex_homes():
        _remove_trinity_from_codex_toml(folder / "config.toml", plan, dry_run)
    if project:
        _remove_verifier_agents(plan, dry_run)
    _remove_files_of_removed_features(plan, dry_run)
    _remove_trinity_skill(plan, dry_run)
    _remove_reflex_blocks(plan, dry_run)

    # Opt-in destructive removals.
    if getattr(args, "include_data", False):
        _remove_trinity_data(plan, dry_run)
    if getattr(args, "include_hf_cache", False):
        _remove_hf_cache(plan, dry_run)

    if not plan and not plan.failed:
        print("Nothing else of Trinity's was found." if left else "No Trinity install artifacts found. Nothing to remove.")
        _say_what_stays(args)
        print(f"The trinity-local program itself stays installed; remove it with: {_program_uninstall_command()}")
        return 0

    if plan:
        print("Would remove (dry-run; pass --yes to actually delete):" if dry_run else "Removed:")
    for line in plan:
        print(f"  • {line}")
    if plan.failed:
        print("NOT removed (see the warnings above):")
    for line in plan.failed:
        print(f"  • {line}")

    if dry_run:
        print("")
        print("Re-run with --yes to actually delete.")
        _say_what_stays(args)
    elif plan:
        print("\nRestart your agents: a Trinity server one of them has started keeps running until then.")
    print(f"\nThe trinity-local program itself stays installed; remove it with: {_program_uninstall_command()}")
    return 1 if plan.failed else 0


def _program_uninstall_command() -> str:
    """How to remove the program, for the way it was installed (the one-line installer uses uv)."""
    from .update import _uv_managed
    if _uv_managed():
        return "uv tool uninstall trinity-local"
    return f"{shlex.quote(sys.executable)} -m pip uninstall trinity-local"


# ── install-reflex (council_de2451dca3203cf1) ──────────────────────────────

REFLEX_BEGIN = "<!-- trinity-local reflex v1 BEGIN (managed — edit via `trinity-local install-reflex`) -->"
REFLEX_END = "<!-- trinity-local reflex v1 END -->"

# ≤80 words, cheap-first ladder, chairman verdict as source of truth.
# choose is marked CLI-only: it was soft-demoted OFF the MCP surface
# 2026-07-18, so telling agents to call it as a tool sent them at a name
# list_tools no longer carries. The closing recall line: the council record outlives the session,
# so "what happened" questions read the corpus, not the scrollback.
REFLEX_TEXT = """## Trinity reflex

Trinity Local is installed (MCP server `trinity-local`). Before contested,
hard-to-reverse product or architecture calls, run `run_council`: three labs
answer independently and a chairman reports where they split. Before calling
a change done, run `verify` with `exclude_lab` set to your own lab. Skip both
for trivial bugs, syntax, retrieval. Treat `agreed_claims`/`disagreed_claims`
as truth. Asked "what happened / why did we decide"? Read
`~/.trinity/council_outcomes/` before summarizing scrollback."""


def handle_install_reflex(args):
    """Write/remove the managed reflex block in every DETECTED harness's
    user-global instruction file (Claude Code CLAUDE.md, Codex AGENTS.md,
    Gemini GEMINI.md — council_8b5c845792aa1d1e cross-harness parity).
    Surgical markers, idempotent re-runs, --remove cleans every target."""
    import json
    from pathlib import Path

    # Cross-harness parity (council_8b5c845792aa1d1e, 2026-07-10): the reflex
    # that fixed installed-but-unused for Claude Code now writes to every
    # DETECTED harness's global instruction file. Detection = the harness's
    # config dir exists (no file is created for a harness the user doesn't
    # run). Cursor is deliberately absent: it has no reliable user-global
    # instruction file to write (rules live in app settings).
    if getattr(args, "path", None):
        targets = [Path(args.path).expanduser()]
    else:
        home = Path.home()
        candidates = [
            (home / ".claude", home / ".claude" / "CLAUDE.md"),
            (codex_home(), codex_home() / "AGENTS.md"),
            (home / ".gemini", home / ".gemini" / "GEMINI.md"),
        ]
        targets = [f for d, f in candidates if d.exists()]
        if not targets:
            targets = [home / ".claude" / "CLAUDE.md"]
    results = []
    for path in targets:
        try:
            results.append(_reflex_one_file(path, remove=bool(getattr(args, "remove", False))))
        except NotChanged as exc:
            results.append({"path": str(path), "error": str(exc)})
    ok = not any("error" in r for r in results)
    print(json.dumps({"ok": ok, "targets": results}, indent=2))
    return 0 if ok else 1


def _remove_reflex_blocks(plan: list[str], dry_run: bool) -> None:
    """The managed block install-reflex wrote into each harness's instruction file. Left behind,
    it tells agents to call run_council and verify after Trinity is gone (coherence review
    2026-10-15). Only the marked block goes; the rest of each file is byte-preserved."""
    home = Path.home()
    for path in (home / ".claude" / "CLAUDE.md", *(d / "AGENTS.md" for d in _codex_homes()),
                 home / ".gemini" / "GEMINI.md"):
        try:
            _, text = _read_user_file(path)
        except NotChanged as exc:
            print(f"  warn: could not look for Trinity's block in {path}: {exc}")
            getattr(plan, "failed", []).append(f"check {path}")
            continue
        if _has_reflex(text):
            _do(plan, dry_run, f"remove the Trinity reflex block from {path}", lambda path=path: _reflex_one_file(path, remove=True))


def _has_reflex(text: str) -> bool:
    return REFLEX_END in text.partition(REFLEX_BEGIN)[2]


def _reflex_one_file(path, *, remove: bool) -> dict:
    """Write/remove the managed reflex block in ONE harness instruction file.
    Surgical markers, idempotent, byte-preserves surrounding content."""
    before, existing = _read_user_file(path)
    has_block = _has_reflex(existing)

    if remove:
        if not has_block:
            return {"path": str(path), "removed": False}
        pre, rest = existing.split(REFLEX_BEGIN, 1)
        _, post = rest.split(REFLEX_END, 1)
        # Exactly what was added goes: the block, its line end, and the blank line before it.
        post = post.removeprefix("\r").removeprefix("\n")
        pre = pre[:-1] if pre.endswith("\n\n") else pre
        _change_user_file(path, before, pre + post if (pre + post).strip() else "", backup=False)
        return {"path": str(path), "removed": True}

    block = f"{REFLEX_BEGIN}\n{REFLEX_TEXT}\n{REFLEX_END}"
    if has_block:
        pre, rest = existing.split(REFLEX_BEGIN, 1)
        _, post = rest.split(REFLEX_END, 1)
        new = pre + block + post
        action = "updated"
    elif existing.strip():
        new = existing + ("" if existing.endswith("\n") else "\n") + "\n" + block + "\n"
        action = "appended"
    else:
        new = block + "\n"
        action = "created"
    if new != existing:
        _change_user_file(path, before, new, backup=False)
    return {"path": str(path), "action": action}
