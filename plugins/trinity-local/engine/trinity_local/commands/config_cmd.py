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

import json
import os
import shutil
import tempfile
from pathlib import Path

from ..config import _reconcile_effort_arg, _reconcile_model_arg, config_path, load_config, project_root, trinity_command, trinity_home
from .install import NotChanged, _change_user_file, _read_user_file

# Top-level scalar keys a user may set. Anything else is refused rather than
# written: a typo'd key in a JSON file is silently ignored by load_config, so
# an unvalidated `--set` would report success for a setting that never applies.
_SCALAR_KEYS = {
    "default_primary_provider": str,
    "max_turns": int,
}
# Per-provider keys. `command` and `args` are lists and stay hand-edited —
# a flag-splitting CLI would guess wrong on quoting.
_PROVIDER_KEYS = {
    "model": str,
    "effort": str,
    "enabled": bool,
    "label": str,
    # verify's own reader model and level, and the model a walled verify read retries on once.
    # An empty value clears the setting.
    "verify_model": str,
    "verify_effort": str,
    "fallback_model": str,
}


def register(subparsers):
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


def _free_aside_name(path):
    """config.json.broken, then .broken.2, ... — never overwrites an earlier one."""
    aside = path.with_name(path.name + ".broken")
    n = 2
    while aside.exists():
        aside = path.with_name(f"{path.name}.broken.{n}")
        n += 1
    return aside


def _coerce(value: str, kind):
    if kind is bool:
        low = value.strip().lower()
        if low in {"true", "1", "yes", "on"}:
            return True
        if low in {"false", "0", "no", "off"}:
            return False
        raise ValueError(f"expected true/false, got {value!r}")
    if kind is int:
        return int(value)
    return value


def _apply(raw: dict, assignment: str) -> str:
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
        if key == "default_primary_provider" and value and value not in (have := raw.get("providers") or {}):
            raise ValueError(f"no provider {value!r} in config (have: {', '.join(sorted(have)) or 'none'})")
        raw[key] = _coerce(value, _SCALAR_KEYS[key])
        return f"{key} = {raw[key]!r}"

    if len(parts) == 3 and parts[0] == "providers":
        _, name, field = parts
        providers = raw.get("providers") or {}
        if name not in providers:
            raise ValueError(
                f"no provider {name!r} in config (have: {', '.join(sorted(providers)) or 'none'})")
        if field not in _PROVIDER_KEYS:
            raise ValueError(
                f"cannot set {field!r} here (settable: {', '.join(sorted(_PROVIDER_KEYS))}; "
                "command and args stay hand-edited)")
        providers[name][field] = _coerce(value, _PROVIDER_KEYS[field])
        note = ""
        # The parsing load_config uses, so a flag it would obey is a flag this takes out.
        if field in ("model", "effort"):
            entry = providers[name]
            command, args = list(entry.get("command") or []), list(entry.get("args") or [])
            if field == "model":
                _, new_command, new_args = _reconcile_model_arg(command, args, None)
            else:
                (_, new_command), (_, new_args) = _reconcile_effort_arg(command, None), _reconcile_effort_arg(args, None)
            if (new_command, new_args) != (command, args):
                entry["command"], entry["args"] = new_command, new_args
                note = f"  (stripped the conflicting inline {field} flag so dispatch matches what is recorded)"
        return f"providers.{name}.{field} = {providers[name][field]!r}{note}"

    raise ValueError(f"unrecognized key {key!r}")


def change_settings(path: Path, assignments: list[str]) -> list[str]:
    """Set each KEY=VALUE in the config at `path` and return the lines that say so. ValueError: nothing was changed."""
    try:
        before, text = _read_user_file(path)
        raw = json.loads(text)
    except (NotChanged, ValueError) as exc:
        raise ValueError(f"{path} cannot be read ({exc}); `{trinity_command()} config --init` keeps it aside and starts again") from exc
    applied = [f"set {_apply(raw, assignment)}" for assignment in assignments]
    backup = path.with_suffix(".json.bak")
    coming = None           # beside the backup until the change is made: a refused one must not cost the backup there is
    try:
        fd, coming = tempfile.mkstemp(dir=path.parent, prefix=f".{backup.name}.")
        os.close(fd)
        shutil.copy2(path, coming)          # with its mode: the copy is as private as the config
        _change_user_file(path, before, json.dumps(raw, indent=2) + "\n", backup=False)
        os.replace(coming, backup)
    except (OSError, NotChanged) as exc:
        if coming:
            Path(coming).unlink(missing_ok=True)
        raise ValueError(str(exc)) from exc
    return [*applied, f"wrote {path}  (previous version at {backup.name})"]


def handle_config(args) -> int:
    explicit = getattr(args, "config", None)
    path = config_path(explicit)

    if getattr(args, "path", False):
        print(path)
        return 0

    if getattr(args, "init", False):
        # A config that exists but cannot load (a hand-edit that broke the JSON)
        # is not a config, and this is the repair the config_loadable check
        # names; refusing it as "already exists" left that warning with no fix.
        broken = None
        if path.exists():
            try:
                load_config(explicit)
            except Exception as exc:
                broken = type(exc).__name__
            if broken is None:
                print(f"config already exists at {path} — nothing written")
                return 0
        default = _bundled_default()
        if default is None:
            print("no bundled default config to copy from")
            return 1
        target = trinity_home() / "config.json" if explicit is None else path
        if broken and target.exists():
            aside = _free_aside_name(target)
            target.rename(aside)
            print(f"{target.name} could not be loaded ({broken}); kept it as {aside.name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(default, encoding="utf-8")
        print(f"wrote {target}")
        path = target

    if args.assignments:
        made = False
        if not path.exists() and not explicit:      # advice names this command alone, also before there is a config
            from ..setup_check import ensure_new_user_config
            made = ensure_new_user_config() and config_path(explicit).read_bytes()
            path = config_path(explicit)
        if not path.exists():
            print(f"no config at {path} — run `{trinity_command()} config --init` first")
            return 1
        try:
            print("\n".join(change_settings(path, args.assignments)))
        except ValueError as exc:
            if made and path.exists() and path.read_bytes() == made:
                path.unlink(missing_ok=True)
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
