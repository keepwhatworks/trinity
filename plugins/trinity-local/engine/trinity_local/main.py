from __future__ import annotations

import argparse
import importlib
from collections.abc import Callable, Coroutine
from collections.abc import Iterable
from pathlib import Path
from types import ModuleType
from typing import Any, TextIO, cast


CORE_COMMAND_MODULES = (
    "config_cmd",
    "council",
    "import_export",
    "install_umbrella",
    "lens",
    "status",
    "telemetry",
    "trust",
    "verify",
    "update",
    "watch",
)

OPTIONAL_COMMAND_MODULES = (
    "install",
)


def _module_path(name: str) -> str:
    package = __package__ or "trinity_local"
    return f"{package}.{name}"


def _import_optional(module_path: str) -> ModuleType | None:
    try:
        return importlib.import_module(module_path)
    except ModuleNotFoundError as exc:
        if exc.name == module_path:
            return None
        raise


def _iter_command_modules() -> Iterable[ModuleType]:
    for name in CORE_COMMAND_MODULES:
        yield importlib.import_module(_module_path(f"commands.{name}"))
    for name in OPTIONAL_COMMAND_MODULES:
        module = _import_optional(_module_path(f"commands.{name}"))
        if module is not None:
            yield module


def _load_mcp_runner() -> Callable[[], Coroutine[Any, Any, None]]:
    module_path = _module_path("mcp_server")
    module = _import_optional(module_path)
    if module is None:
        raise SystemExit("error: MCP server support is not available in this checkout.")
    runner: Callable[[], Coroutine[Any, Any, None]] = module.run_stdio_server
    return runner


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trinity-local")
    parser.add_argument("--config", help="Path to config.json", default=None)

    # `metavar` overrides argparse's auto-generated choice list (which
    # would print all 40+ registered subparsers in both the usage line
    # AND the descriptive table heading). Q4 surface-collapse (#213) leads
    # with the two product words — `lens` and `council` — then the setup +
    # cold-start essentials.
    subparsers = parser.add_subparsers(
        dest="command",
        required=False,
        metavar="{lens,plan,verify,trust,status,install}",
    )

    for module in _iter_command_modules():
        module.register(subparsers)

    _hide_non_canonical_from_help(subparsers)
    return parser


# The advertised verbs, in help order. Everything else stays registered under its own name
# and is left out of `trinity-local --help`.
USER_FACING_COMMANDS = (
    "lens",
    # The two gates, in the order you meet them: `plan` before you commit to a
    # decision, `verify` before you deploy the change. `council` is `plan`'s
    # alias and stays (it is in scripts).
    "plan",
    "verify",
    "trust",
    "status",
    "install",
)


def _hide_non_canonical_from_help(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Suppress non-canonical subparsers from `--help` output without
    dropping them from the live argparse surface.

    People and scripts may still type the bare names; they keep working and are just no
    longer advertised.

    Mechanism: argparse formats subparser help by iterating
    `subparsers._choices_actions`. Setting `help = argparse.SUPPRESS`
    leaks the literal "==SUPPRESS==" string into the output (it's
    only honored for argument actions, not subparser choices), so we
    remove the entries entirely. The parsers stay in `subparsers.choices`
    — still callable, just no longer advertised in `--help`.
    """
    kept = {
        action.dest: action
        for action in subparsers._choices_actions
        if action.dest in USER_FACING_COMMANDS
    }
    # Render in the canonical product-first order, not registration order.
    subparsers._choices_actions = [
        kept[name] for name in USER_FACING_COMMANDS if name in kept
    ]


def _retired_notice(argv: list[str]) -> str | None:
    """The line to print instead of running, when ``argv`` names a RETIRED verb or a removed flag of a live one.

    A retired subcommand (e.g. a stale launchd/cron job still calling `watch-loop`
    after the watcher subsystem was retired 2026-05-17) would otherwise hit
    argparse's `invalid choice` path and `SystemExit(2)`. A KeepAlive launchd
    agent with `SuccessfulExit:false` reads exit 2 as a crash and relaunches
    instantly — an infinite spin that spammed `~/.trinity/daemon.error.log` to
    250M+ on a real install. Recognizing the retired name lets `main()` exit 0
    with a migration hint, so KeepAlive lets the dead agent rest.

    Identifies the subcommand the same way argparse would: the first bare token
    after the top-level options (`--config` takes a value; `--mcp` is a flag).
    """
    from .retired_names import RETIRED_VERBS, flag_hint, hint

    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in ("--config", "-c"):
            i += 2  # option + its value
            continue
        if tok.startswith("-"):  # --config=..., --mcp, -h — self-contained
            i += 1
            continue
        return hint(tok) if tok in RETIRED_VERBS else flag_hint(tok, argv[i + 1:])
    return None


def _record_verb_use(args: argparse.Namespace) -> None:
    """Append one line to ~/.trinity/analytics/verb_uses.jsonl per CLI invocation.

    WHY THIS EXISTS. 61 subcommands are registered and 6 are advertised. Deciding
    which of the other 55 to retire needs usage, and Trinity did not log any: a
    2026-09-08 audit read zero for every retirement candidate AND zero for `lens`,
    `status` and `trust`, which are certainly used. That is absence of logging read
    as absence of use -- the exact mistake this repo's discipline exists to prevent,
    and the reason no verb was cut that day. Mirrors the surface_opens.jsonl
    precedent (council_25c534c5f1bf826c: browser surfaces may not be cut without
    measurement).

    The verb NAME and a timestamp, nothing else. No arguments, no paths, no query
    text -- an argument can carry a task, a filename or a person. Best-effort and
    silent: analytics never crash a command, and a read-only home just skips.
    """
    try:
        import json as _json
        from .config import trinity_home
        from .state_paths import analytics_dir
        from .utils import append_private_line, now_iso
        verb = getattr(args, "command", None)
        # `install --check` and `uninstall` without --yes say that they change nothing, and `uninstall --yes` must not
        # make the folder it finds missing.
        if not verb or getattr(args, "check", False) or (
                verb == "uninstall" and not (getattr(args, "yes", False) and trinity_home().is_dir())):
            return
        append_private_line(analytics_dir() / "verb_uses.jsonl", _json.dumps({"at": now_iso(), "verb": str(verb)}))
    except Exception:
        pass


class _Shown:
    """Where a command prints. Trinity uses no terminal code of its own, so one in the text is a model's, a transcript's
    or a file's, and is left out here for every command: a lab can write it as \\u001b in its JSON, past any cleaning
    of what it sent."""

    def __init__(self, to: TextIO) -> None:
        self._to = to

    def write(self, text: str) -> int:
        from .utils import for_terminal
        return self._to.write(for_terminal(text))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._to, name)


def main() -> None:
    import contextlib
    import sys
    out, err = (cast(TextIO, _Shown(s)) if s else s for s in (sys.stdout, sys.stderr))      # None where a program was started without one
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        _main()


def _main() -> None:
    import io
    import sys

    # A character the terminal cannot show (LANG=C, a Windows code page) is written as its code. The encoding stays as it
    # is, and MCP opens its own streams.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, _Shown) and isinstance(stream._to, io.TextIOWrapper):
            stream._to.reconfigure(errors="backslashreplace")

    # Intercept a retired CLI verb BEFORE argparse: a stale scheduler still invoking it should exit 0 with a
    # pointer to the replacement, not crash-loop under a KeepAlive agent.
    notice = _retired_notice(sys.argv[1:])
    if notice:
        sys.stderr.write(notice + "\n")
        raise SystemExit(0)

    parser = build_parser()
    parser.add_argument("--mcp", action="store_true", help="Run as an MCP server")
    parser.add_argument("--version", action="store_true", help="Print the version")
    # A mistyped command made argparse print every registered verb, the ~58 compatibility and
    # internal ones `--help` hides included (coherence review 2026-10-16). Say it briefly.
    first = sys.argv[1] if len(sys.argv) > 1 else ""
    sub = next((a for a in getattr(parser, "_actions", ()) if isinstance(a, argparse._SubParsersAction)), None)
    if sub is not None and first and not first.startswith("-") and first not in sub.choices:
        sys.stderr.write(f"trinity-local: unknown command {first!r}. "
                         "Run `trinity-local --help` for the commands.\n")
        raise SystemExit(2)
    args = parser.parse_args()
    if getattr(args, "version", False):        # SECURITY.md asks a reporter for it
        from .telemetry import _resolve_app_version
        print(f"trinity-local {_resolve_app_version()}")
        return
    from .config import ConfigError, choose_config
    named = getattr(args, "config", None)
    # `config --init` makes it. The MCP server starts all the same and says so in its answers: an agent sees no stderr.
    if named and args.command != "config" and not args.mcp and not Path(named).expanduser().is_file():
        sys.stderr.write(f"trinity-local: --config names {named}, and there is no such file\n")
        raise SystemExit(2)
    choose_config(named)

    from .children import stop_on_signals
    stop_on_signals(die=bool(args.mcp))
    if args.mcp:
        import asyncio
        try:
            asyncio.run(_load_mcp_runner()())
        except KeyboardInterrupt:
            pass
        return

    if not args.command:
        parser.print_help()
        return

    if not hasattr(args, "handler"):
        parser.error(f"Unknown command: {args.command}")

    # Propagate the handler's exit code so failures are visible to shells/CI.
    # Handlers return an int exit code (0/None = success, non-zero = failure);
    # without this, a handler that `return 1`s (a missing
    # input file, say) still exited 0, so `import … && next` chained right past the failure.
    # Only non-zero raises — success paths return normally, leaving callers that
    # invoke main() directly (tests) unaffected.
    _record_verb_use(args)
    try:
        rc = args.handler(args)
    except (OSError, ConfigError) as exc:    # a missing file, a home that cannot be written: the message names the path
        from .utils import in_words
        sys.stderr.write(f"trinity-local {args.command}: {in_words(exc)}\n")
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    if isinstance(rc, int) and rc != 0:
        raise SystemExit(rc)


if __name__ == "__main__":
    main()
