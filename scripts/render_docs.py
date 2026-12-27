"""Renders facts into docs from the one place that owns each.

A fact that several docs quote (the version, the install command, a tool count) is written once, in code, and
planted between HTML comments::

    Current version: <!-- canonical:version -->1.7.407<!-- /canonical -->

Only a fact that changes at a release or when an interface changes belongs here
(tests/test_doc_count_consistency.py pins the list). A number that moves with ordinary work, such as a test or file
count, made 47% of commits touch a generated file, so docs do not quote those (amd_0854).

Usage::

    .venv/bin/python scripts/render_docs.py                  # re-render
    .venv/bin/python scripts/render_docs.py --check          # exit 1 if drift
    .venv/bin/python scripts/render_docs.py --canonical-only # print values, don't touch docs
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]


# ───────────────────────────────────────────────────────────────────────
# Canonical-value extractors
# ───────────────────────────────────────────────────────────────────────

def canonical_mcp_tool_count() -> int:
    """Count MCP Tool() registrations in mcp_server.py."""
    mcp = (REPO / "src" / "trinity_local" / "mcp_server.py").read_text()
    return len(set(re.findall(r'\s+name="([a-z_]+)"', mcp)))


def canonical_version() -> str:
    """Read version from pyproject.toml."""
    pyp = (REPO / "pyproject.toml").read_text()
    m = re.search(r'^version\s*=\s*"([^"]+)"', pyp, re.MULTILINE)
    if not m:
        raise RuntimeError("Couldn't parse version from pyproject.toml")
    return m.group(1)


CANONICAL: dict[str, callable] = {
    "mcp_tool_count": canonical_mcp_tool_count,
    "version": canonical_version,
}

# #131: extend the canonical-placeholder registry with string-valued
# facts that recur across ≥2 user-facing surfaces. Counts stay above
# (they're computed via codebase introspection); string facts live in
# src/trinity_local/facts.py so Python code can `import LANDING_DOMAIN`
# directly while doc surfaces stay in sync via the same placeholder
# syntax. New facts: add to facts.FACTS, no render_docs.py change needed.
sys.path.insert(0, str(REPO / "src"))
try:
    from trinity_local.facts import FACTS as _FACTS  # noqa: E402

    CANONICAL.update(_FACTS)
finally:
    sys.path.pop(0)


# ───────────────────────────────────────────────────────────────────────
# Renderer
# ───────────────────────────────────────────────────────────────────────

# Block syntax: <!-- canonical:NAME -->VALUE<!-- /canonical -->
PLACEHOLDER_PATTERN = re.compile(
    r"<!--\s*canonical:(\w+)\s*-->(.*?)<!--\s*/canonical\s*-->",
    re.DOTALL,
)


def render_file(
    path: Path, values: dict[str, str], write: bool = True
) -> tuple[bool, int]:
    """Replace placeholders in `path` with `values`.

    Returns (changed, replacement_count). `changed=True` if the rendered
    content differs from what is on disk.

    `write=False` makes this a pure comparison — it reports the drift it
    would fix without touching the file. `--check` passes it. Until
    2026-07-31 check mode called this with the write unconditional, so the
    "read-only" verification step silently RE-RENDERED every doc and then
    reported the drift it had just erased; a second `--check` would then
    pass. A verifier that repairs what it measures cannot fail twice.
    """
    text = path.read_text(encoding="utf-8")
    original = text
    replacements = 0

    def _replace(match: re.Match[str]) -> str:
        nonlocal replacements
        name = match.group(1)
        if name not in values:
            return match.group(0)  # unknown placeholder — leave alone
        replacements += 1
        return f"<!-- canonical:{name} -->{values[name]}<!-- /canonical -->"

    text = PLACEHOLDER_PATTERN.sub(_replace, text)
    if text != original:
        if write:
            path.write_text(text, encoding="utf-8")
        return True, replacements
    return False, replacements


def _rel(path: Path) -> str:
    """Repo-relative label for logging, tolerant of paths outside the repo.

    `Path.relative_to` RAISES on a non-subpath, which turned a logging line
    into a crash whenever the doc set was pointed anywhere else.
    """
    try:
        return str(path.relative_to(REPO))
    except ValueError:
        return str(path)


def find_placeholders(path: Path) -> list[str]:
    """Return names of all canonical-placeholders found in path."""
    text = path.read_text(encoding="utf-8")
    return [m.group(1) for m in PLACEHOLDER_PATTERN.finditer(text)]


_SKIP_DIRS = {".venv", "node_modules", "build", ".pytest_cache"}


def _skipped(path: Path) -> bool:
    """Skip by a directory INSIDE the repo, never by the repo's own location. The test was a
    substring of the absolute path, so a checkout under any directory named `build` (a worktree
    called build, 2026-10-18) skipped every doc, and `--check` passed having checked nothing."""
    parts = path.relative_to(REPO).parts[:-1]
    return any(p in _SKIP_DIRS or p.endswith(".egg-info") for p in parts)


def docs_with_placeholders() -> list[Path]:
    """Scan the repo for any md/html file containing canonical-placeholders."""
    found: list[Path] = []
    for pattern in ("*.md", "*.html"):
        for path in REPO.rglob(pattern):
            if _skipped(path):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if "canonical:" in text:
                found.append(path)
    return found


# ───────────────────────────────────────────────────────────────────────
# CLI
# ───────────────────────────────────────────────────────────────────────

# The plugin manifests carry the release version too, and JSON has no room for a
# canonical placeholder, so the version is written into them here. They sat at 1.7.389
# while pyproject moved to 1.7.407, because nothing tied them together (2026-10-27).
PLUGIN_JSON = REPO / "plugins" / "trinity-local" / ".claude-plugin" / "plugin.json"
MARKETPLACE_JSON = REPO / ".claude-plugin" / "marketplace.json"


def render_plugin_versions(version: str, write: bool) -> list[Path]:
    """Set the plugin's version in plugin.json and in its marketplace entry (the
    marketplace's own version is left alone). Returns the files whose version differs;
    writes them only when `write`."""
    changed = []
    for path in (PLUGIN_JSON, MARKETPLACE_JSON):
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = [data] if path == PLUGIN_JSON else [
            e for e in data.get("plugins", []) if e.get("name") == "trinity-local"]
        if not entries:
            raise RuntimeError(f"{_rel(path)} has no trinity-local plugin entry")
        if all(e.get("version") == version for e in entries):
            continue
        for e in entries:
            e["version"] = version
        changed.append(path)
        if write:
            path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit 1 if any doc would change. Don't write.",
    )
    parser.add_argument(
        "--canonical-only",
        action="store_true",
        help="Print canonical values and exit. Don't touch docs.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print all replacements made.",
    )
    args = parser.parse_args()

    print("Computing canonical values...")
    values: dict[str, str] = {}
    for name, fn in CANONICAL.items():
        try:
            values[name] = str(fn())
        except Exception as exc:  # noqa: BLE001 — surface every extractor failure
            print(f"  ERROR computing {name}: {exc}", file=sys.stderr)
            return 1
        print(f"  {name} = {values[name]}")

    if args.canonical_only:
        return 0

    docs = docs_with_placeholders()
    if not docs:
        print(
            "\nNo docs contain canonical-placeholders yet. Migrate at least "
            "one fact to use the <!-- canonical:NAME -->VALUE<!-- /canonical --> "
            "syntax to start using this renderer."
        )
        return 0

    changed: list[Path] = []
    print(f"\nScanning {len(docs)} doc(s) with canonical-placeholders...")
    for path in docs:
        # write=not args.check — `--check` must observe drift, not repair it.
        is_changed, count = render_file(path, values, write=not args.check)
        if is_changed:
            changed.append(path)
            print(f"  rendered {count} placeholder(s): {_rel(path)}")
        elif args.verbose:
            ph = find_placeholders(path)
            print(f"  unchanged ({len(ph)} placeholder(s)): {_rel(path)}")

    for path in render_plugin_versions(values["version"], write=not args.check):
        changed.append(path)
        print(f"  plugin version -> {values['version']}: {_rel(path)}")

    if args.check and changed:
        print(
            f"\n--check: {len(changed)} doc(s) would change. "
            "Run `python scripts/render_docs.py` to re-render.",
            file=sys.stderr,
        )
        return 1

    if changed:
        print(f"\nRendered {len(changed)} doc(s).")
    else:
        print("\nAll docs already current.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
