"""Files that ship in two places have one home (amd_0850, amd_0852). In the private repository the second place is a
symlink; the public export and the wheel carry real copies, made from the home when they are built.

The list is explicit because a guard that looks for equal files misses the copy that has already drifted.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.conftest import private_only

REPO = Path(__file__).resolve().parents[1]
HOMES = {
    "plugins/trinity-local/engine/trinity_local": "src/trinity_local",
    "src/trinity_local/data/config.example.json": "config.example.json",
    "src/trinity_local/data/skills/trinity/SKILL.md": "skills/trinity/SKILL.md",
}


def contents(p: Path) -> dict[str, bytes]:
    if p.is_file():
        return {"": p.read_bytes()}
    return {str(q.relative_to(p)): q.read_bytes() for q in p.rglob("*")
            if q.is_file() and "__pycache__" not in q.parts and q.suffix != ".pyc" and q.name != ".DS_Store"}


@pytest.mark.parametrize("place", sorted(HOMES))
def test_each_place_holds_what_its_home_holds(place):
    there, home = contents(REPO / place), contents(REPO / HOMES[place])
    assert home, f"{HOMES[place]} is missing or empty"
    differ = sorted(k for k in there.keys() | home.keys() if there.get(k) != home.get(k))
    assert not differ, f"{place} differs from its home {HOMES[place]}: {differ[:8]}. Edit the home, never the copy."


@private_only
def test_the_links_are_exactly_the_listed_ones():
    """A link replaced by a real file starts drifting on the next edit; a new link needs a line in HOMES."""
    tracked = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, text=True, check=True).stdout
    links = {f: str((REPO / f).resolve().relative_to(REPO)) for f in tracked.split("\0") if f and (REPO / f).is_symlink()}
    assert links == HOMES | {"CLAUDE.md": "AGENTS.md"}


@private_only
@pytest.mark.parametrize("link, target", [
    ("docs/a.md", "../internal/secret.md"),       # its home is removed before links are copied
    ("docs/a.md", "../../outside.md"),
    ("docs/a.md", "gone.md"),
    ("docs/up", ".."),                            # would copy itself for ever
    ("src/pkg/nested.md", "../../../outside.md"),  # reached through plugin/, which links to src/pkg
])
def test_the_export_stops_on_a_link_it_must_not_copy(tmp_path, link, target):
    from internal import export_public_repo as export
    tree = tmp_path / "export"
    for d in ("docs", "internal", "src/pkg"):
        (tree / d).mkdir(parents=True)
    for f in (tree / "internal/secret.md", tmp_path / "outside.md", tree / "src/pkg/code.py"):
        f.write_text("private")
    (tree / "plugin").symlink_to("src/pkg")
    (tree / link).symlink_to(target)
    export.remove_excluded(tree)
    with pytest.raises((ValueError, OSError)):
        export.materialize_links(tree)
    assert (tree / "plugin").is_symlink(), "a link was copied before all of them were checked"
    (tree / link).unlink()
    assert export.materialize_links(tree) == 1 and (tree / "plugin/code.py").read_text() == "private"
