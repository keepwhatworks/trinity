"""Handler for the `config` command — read and change provider settings.

WHY THIS EXISTS
---------------
Trinity's engine has always been provider-portable: `ProviderConfig` is just
command + args + model, so pointing every council at a different subscription
is a JSON edit. The PRODUCT was not portable, because the JSON lived at
`project_root()/config.json`, which for a wheel install resolves into the
Python lib directory. A pip user had no writable config and therefore no way
to switch providers at all. `config_path()` now prefers the state dir; this
verb is the surface that makes it usable without a text editor.

THE TRAP THIS VERB CLOSES
-------------------------
`_reconcile_model_arg` makes a `--model X` baked into args authoritative over
the `model` field, because that inline flag is what the CLI actually
dispatches. So a user who edits `model` by hand and leaves the old inline
flag in place dispatches one model and records another — the exact poisoning
`_reconcile_model_arg` was written to detect. Setting a model through this
verb strips the conflicting inline flag in the same write.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ..config import (
    EFFORTS, AppConfig, ConfigError, _cli_of, _field, _parsed, _reconcile_effort_arg, _reconcile_model_arg, config_path, is_there, knows_program, load_config,
    project_root, read_config, trinity_command, trinity_home,
)
from ..state_paths import made
from ..utils import in_words, write_new
from .install import JustChanged, NotChanged, _alone_in, _change_user_file, _delete_user_file, _read_user_file

# Top-level scalar keys a user may set. Anything else is refused rather than
# written: a typo'd key in a JSON file is silently ignored by load_config, so
# an unvalidated `--set` would report success for a setting that never applies.
_SCALAR_KEYS = {
    "default_primary_provider": str,
}
# Per-provider keys. `command` and `args` are lists and stay hand-edited —
# a flag-splitting CLI would guess wrong on quoting.
_PROVIDER_KEYS = {
    "model": str,
    "effort": str,
    "enabled": bool,
    # verify's own reader model and level, and the model a walled verify read retries on once.
    # An empty value clears the setting.
    "verify_model": str,
    "verify_effort": str,
    "fallback_model": str,
}


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "config", help="Show or change provider settings (which subscription Trinity dispatches to)"
    )
    parser.add_argument("--init", action="store_true",
                        help="Create a writable config.json in the state dir from the bundled defaults")
    parser.add_argument("--path", action="store_true", help="Print the resolved config path and exit")
    parser.add_argument("--set", dest="assignments", action="append", metavar="KEY=VALUE", default=[],
                        help="Set a key, e.g. providers.codex.model=gpt-6-astra or default_primary_provider=codex")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output as JSON")
    parser.set_defaults(handler=handle_config)


def _bundled_default() -> str | None:
    try:
        from importlib import resources
        return resources.files("trinity_local").joinpath(
            "data/config.example.json").read_text(encoding="utf-8")
    except (FileNotFoundError, ModuleNotFoundError, AttributeError):
        return None


def _free_aside_name(path: Path) -> Path:
    """config.json.broken, then .broken.2, ... — never overwrites an earlier one."""
    aside = path.with_name(path.name + ".broken")
    n = 2
    while os.path.lexists(aside):       # also a link that leads nowhere: it was the user's config
        aside = path.with_name(f"{path.name}.broken.{n}")
        n += 1
    return aside


def _coerce(value: str, kind: type) -> object:
    if kind is bool:
        low = value.strip().lower()
        if low in {"true", "1", "yes", "on"}:
            return True
        if low in {"false", "0", "no", "off"}:
            return False
        raise ValueError(f"expected true/false, got {value!r}")
    return value


def _no_such_effort(name: str, entry: dict[str, Any], field: str, value: str) -> str | None:
    """Why this effort would never run, or None. It was written down, shown as set, and had no effect or failed every call."""
    if field not in ("effort", "verify_effort"):
        return None
    if value not in EFFORTS:
        return f"{value!r} is no effort level (one of: {', '.join(EFFORTS)})"
    from ..providers import _SKU_EFFORTS
    cli = _cli_of(SimpleNamespace(name=name, type=entry.get("type"), command=entry.get("command")))
    if cli == "antigravity" and value not in _SKU_EFFORTS:
        return f"{value!r} is no level of a Gemini model (one of: {', '.join(_SKU_EFFORTS)})"
    if cli == "antigravity" and field == "effort":
        return f"Gemini has no effort setting: its level is the end of the model's name, e.g. providers.{name}.model=gemini-4-neon-{value}"
    if cli not in ("claude", "codex", "antigravity"):
        return f"Trinity has no way to give {name} an effort, so it would run without one"
    return None


def _providers(raw: dict[str, Any]) -> dict[str, Any]:
    """The labs of a config that may be broken elsewhere."""
    providers = _field(raw, "providers", dict) or {}
    return {name: _field(providers, name, dict, inside="providers.", needed=True) for name in providers}


def _apply(raw: dict[str, Any], assignment: str) -> str:
    if "=" not in assignment:
        raise ValueError(f"expected KEY=VALUE, got {assignment!r}")
    key, value = assignment.split("=", 1)
    key = key.strip()
    parts = key.split(".")

    if len(parts) == 1:
        if key not in _SCALAR_KEYS:
            raise ValueError(
                f"unknown setting {key!r} (known: {', '.join(sorted(_SCALAR_KEYS))}, "
                "or providers.<name>.<field>)")
        if key == "default_primary_provider" and value and value not in (have := _providers(raw)):
            raise ValueError(f"no provider {value!r} in config (have: {', '.join(sorted(have)) or 'none'})")
        raw[key] = _coerce(value, _SCALAR_KEYS[key])
        return f"{key} = {raw[key]!r}"

    if len(parts) == 3 and parts[0] == "providers":
        _, name, field = parts
        providers = _providers(raw)
        if name not in providers:
            raise ValueError(
                f"no provider {name!r} in config (have: {', '.join(sorted(providers)) or 'none'})")
        if field not in _PROVIDER_KEYS:
            raise ValueError(
                f"cannot set {field!r} here (settable: {', '.join(sorted(_PROVIDER_KEYS))}; "
                "command and args stay hand-edited)")
        if field in ("model", "effort") and not knows_program(SimpleNamespace(**{"name": name, "type": "", "command": []} | providers[name])):
            raise ValueError(f"{name} runs a program Trinity does not know, so its {field} is part of its command: change it in the settings file")
        if value and (wrong := _no_such_effort(name, providers[name], field, value)):
            raise ValueError(wrong)
        providers[name][field] = _coerce(value, _PROVIDER_KEYS[field])
        note = ""
        # The parsing load_config uses, so a flag it would obey is a flag this takes out.
        if field in ("model", "effort"):
            entry = providers[name]
            command, args = (held if isinstance(held := entry.get(part), list) else [] for part in ("command", "args"))      # else _parsed refuses it
            if field == "model":
                _, new_command, new_args = _reconcile_model_arg(command, args, None, codex=entry.get("type") == "codex")
            else:
                (_, new_command), (_, new_args) = _reconcile_effort_arg(command, None), _reconcile_effort_arg(args, None)
            if (new_command, new_args) != (command, args):
                entry["command"], entry["args"] = new_command, new_args
                note = f"  (stripped the conflicting inline {field} flag so dispatch matches what is recorded)"
        return f"providers.{name}.{field} = {providers[name][field]!r}{note}"

    raise ValueError(f"unrecognized key {key!r}")


def change_settings(path: Path, assignments: list[str], only_if: Callable[[AppConfig], bool] | None = None) -> list[str]:
    """Set each KEY=VALUE in the config at `path` and return the lines that say so. ValueError: nothing was changed.
    When another command changed the file in the same moment, it is read again, and `only_if` is asked again whether the
    change is still wanted: a Gemini chosen in that moment was replaced by the one meant for the model before it."""
    for wait in (0.02, 0.05, 0.1, 0.2, None):
        try:
            return _changed_once(path, assignments, only_if)
        except (OSError, NotChanged) as exc:
            if wait is None or not isinstance(exc, JustChanged):
                raise ValueError(in_words(exc)) from exc
            time.sleep(wait)
    raise AssertionError("the last try returns or raises")


def _changed_once(path: Path, assignments: list[str], only_if: Callable[[AppConfig], bool] | None) -> list[str]:
    before, held = _read_user_file(path)
    try:
        raw = json.loads(held)
    except (ValueError, RecursionError):
        raw = None
    if before is None or not isinstance(raw, dict) or only_if:
        raw, app = read_config(path)        # which says what is wrong with it
        if only_if and not only_if(app):
            return []
    # What else is wrong in it is asked of the result: this may be the very change that repairs it.
    try:
        applied = [f"set {_apply(raw, assignment)}" for assignment in assignments]
    except ValueError:
        read_config(path)       # a config that is broken itself is the thing to say
        raise
    text = json.dumps(raw, indent=2) + "\n"
    try:
        _parsed(text)           # as every command will read it: a change that leaves settings none can use is refused
    except ValueError as exc:
        raise ConfigError(path, str(exc)) from None
    backup = path.with_name(path.name + ".bak")
    # Beside the backup until the change is made: a refused one must not cost the backup there is.
    fd, coming = tempfile.mkstemp(dir=path.parent, prefix=f".{backup.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(before or b"")
        shutil.copymode(path, coming)          # the copy is as private as the config

        def publish() -> None:
            nonlocal backup
            try:
                os.replace(coming, backup)
            except OSError:         # a folder has that name: the change is made, so say so, and where the copy is
                backup = Path(coming)
        _change_user_file(path, before, text, backup=False, then=publish)
    except (OSError, NotChanged):
        Path(coming).unlink(missing_ok=True)
        raise
    return [*applied, f"wrote {path}  (previous version at {backup.name})"]


def _init(target: Path) -> str | None:
    """Write the defaults to `target`, a broken config there kept aside. Returns what it said, None when there is one that
    can be used. In one step for every other Trinity: one started in the same second had written a config and set a
    model in it, and lost both."""
    default = _bundled_default()
    if default is None:
        raise ValueError("no bundled default config to copy from")
    said, aside = "", None
    with _alone_in(made(target.parent)):
        if is_there(target):
            try:
                read_config(target)
                return None
            except ConfigError as exc:
                aside = _free_aside_name(target)
                target.rename(aside)
                said = f"{target.name} could not be used ({exc.what}); kept it as {aside.name}\n"
        try:
            if not write_new(target, default):
                return None
        except OSError:
            if aside:
                aside.rename(target)        # a broken config is easier to repair than one that is gone
            raise
    return f"{said}wrote {target}"


def handle_config(args: argparse.Namespace) -> int:
    explicit = getattr(args, "config", None)
    path = config_path(explicit)

    if getattr(args, "path", False):
        print(path)
        return 0

    if getattr(args, "init", False):
        # A config that exists but cannot load (a hand-edit that broke the JSON)
        # is not a config, and this is the repair the config_loadable check
        # names; refusing it as "already exists" left that warning with no fix.
        try:
            usable = is_there(path) and bool(read_config(path))
        except ConfigError:
            usable = False
        target = trinity_home() / "config.json" if explicit is None else path
        try:
            said = None if usable else _init(target)
        except (OSError, ValueError, NotChanged) as exc:
            print(f"refused: {in_words(exc)}")
            return 1
        print(said or f"config already exists at {path if usable else target} — nothing written")
        if said is None:
            return 0
        path = target

    if args.assignments:
        starter = None
        if not is_there(path) and not explicit:      # advice names this command alone, also before there is a config
            from ..setup_check import write_starter
            starter = write_starter()
            path = config_path(explicit)
        if not is_there(path):
            print(f"no config at {path} — run `{trinity_command()} config --init` first")
            return 1
        try:
            print("\n".join(change_settings(path, args.assignments)))
        except ValueError as exc:
            if starter:
                with contextlib.suppress(NotChanged):       # another command has written in it since: then it is theirs
                    _delete_user_file(path, starter.text.encode("utf-8"), backup=False)
            print(f"refused: {exc}")
            return 1

    cfg = load_config(explicit, required=False)
    rows = []
    for name, provider in sorted(cfg.providers.items()):
        rows.append({
            "provider": name,
            "enabled": provider.enabled,
            "model": provider.model,
            "effort": provider.effort,
            "command": " ".join(provider.command),
        })
    chair = getattr(cfg, "default_primary_provider", None)

    if getattr(args, "as_json", False):
        print(json.dumps({
            "config_path": str(path),
            "exists": path.exists(),
            "state_dir": str(trinity_home()),
            "repo_root": str(project_root()),
            "default_primary_provider": chair,
            "providers": rows,
        }, indent=2))
        return 0

    print(f"config: {path}{'' if path.exists() else '  (not created yet — using bundled defaults)'}")
    print(f"default chair: {chair or '(none set: Claude, then Codex, then the others)'}")
    print()
    for row in rows:
        mark = "on " if row["enabled"] else "off"
        effort = f" · {row['effort']}" if row["effort"] else ""
        chair_mark = "  <- chair" if row["provider"] == chair else ""
        print(f"  {mark}  {row['provider']:<12} "
              f"{row['model'] or '(cli default)'}{effort}{chair_mark}")
    if not path.exists():
        print(f"\nrun `{trinity_command()} config --init` to create a config you can edit")
    return 0
