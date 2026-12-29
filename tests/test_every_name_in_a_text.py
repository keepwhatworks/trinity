"""Every command, flag, setting, path and field a text names exists in the program.

About one past bug in seven was a text that named something the program no longer had, or never had. A person who
removes or renames a thing does not remember every page that says its name; this reads them all, so a new page or a new
sentence is covered when it is written. It says nothing about whether a sentence is true: only that what it names is there."""
from __future__ import annotations

import argparse
import ast
import asyncio
import html
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src" / "trinity_local"
# The founder's essays, papers and posts tell a story, and a changelog tells the past.
STORIES = re.compile(r"^(docs/(articles|papers|blog)/|docs/principles\.md|docs/the-little-boat|CHANGELOG|internal/|\.claude/|\.agents/|AGENTS|CLAUDE|"
                     r"docs/(SITE_README|LAUNCH|launch)|THIRD_PARTY|tests/)")


def _texts() -> list[Path]:
    listed = subprocess.run(["git", "ls-files", "*.md", "*.html", "*.sh", "plugins", "skills"], cwd=REPO, capture_output=True, text=True).stdout.split("\n")
    if not any(listed):         # an exported copy that is no repository yet
        listed = [str(p.relative_to(REPO)) for g in ("*.md", "docs/**/*", "plugins/**/*", "skills/**/*") for p in REPO.glob(g)]
    return [REPO / n for n in sorted(set(listed)) if n and not STORIES.search(n) and "/engine" not in n and (REPO / n).is_file()
            and (REPO / n).suffix in (".md", ".html", ".sh", ".json", "")]


def _code_in(path: Path) -> str:
    """What a text sets as code: the only place where a word is certainly a name."""
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".html":
        text = re.sub(r"<(script|style)\b.*?</\1>", "", text, flags=re.S)
        found = re.findall(r"<(code|pre)\b[^>]*>(.*?)</\1>", text, re.S)
        return "\n".join(html.unescape(re.sub(r"<[^>]+>", "", body)) for _, body in found)
    if path.suffix == ".md":
        return "\n".join(re.findall(r"^```.*?^```", text, re.S | re.M) + re.findall(r"`([^`\n]+)`", re.sub(r"^```.*?^```", "", text, flags=re.S | re.M)))
    return text


def _said_by_the_program(command: str = "trinity-local") -> dict[str, str]:
    """Every string the program can print, module by module, without its docstrings and without the list of what is gone."""
    out = {}
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "retired_names.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        notes = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                 and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        said = []
        for n in ast.walk(tree):
            if isinstance(n, ast.JoinedStr):
                said.append("".join(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else
                                    command if ast.unparse(v) == "f'{trinity_command()}'" else "{}" for v in n.values))
            elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in notes:
                said.append(n.value)
        out[str(path.relative_to(REPO))] = "\n".join(said)
    return out


def _parsers() -> dict[str, argparse.ArgumentParser]:
    from trinity_local.main import build_parser
    top = build_parser()
    subs = next(a for a in top._actions if isinstance(a, argparse._SubParsersAction))
    return {"": top, **subs.choices}


def _wrong_commands(text: str, parsers: dict[str, argparse.ArgumentParser]) -> list[str]:
    """In a sentence the word after trinity-local may be any word; after a backtick, `run:` or a line's start it is a command."""
    from trinity_local.retired_names import RETIRED_VERBS
    out = []
    for before, line in re.findall(r"(^\s*(?:\$ )?|`|(?:run|fix|with|try|re-run|again): *)?trinity-local((?:[ \t]+[^\s`'\"()|;&#]+)*)", text, re.M | re.I):
        words = [w.rstrip(".,:") for w in line.split()]
        verb = words[0] if words and re.fullmatch(r"[a-z][a-z-]+", words[0]) else ""
        if words and not verb and not words[0].startswith("-"):
            continue
        if verb and verb not in parsers:
            if before.strip() or verb in RETIRED_VERBS:
                out.append(f"trinity-local {verb}: there is no such command")
            continue
        flags = {o for a in parsers[verb]._actions for o in a.option_strings} | {o for a in parsers[""]._actions for o in a.option_strings} | {"--version", "--mcp"}
        out += [f"trinity-local {verb} {w}: {verb or 'it'} has no such option" for w in words if w.startswith("--") and w.split("=")[0] not in flags]
    return out


_OURS = None


def _sources() -> str:
    global _OURS
    if _OURS is None:
        _OURS = "\n".join(p.read_text(encoding="utf-8") for p in [*sorted(SRC.rglob("*.py")), REPO / "docs" / "install.sh",
                          REPO / "plugins" / "trinity-local" / "bin" / "trinity-mcp",
                          REPO / "tests" / "test_every_run.py"] if p.name != "retired_names.py" and p.is_file())
    return _OURS


def _wrong_settings(text: str) -> list[str]:
    return [f"{name}: nothing reads it" for name in sorted(set(re.findall(r"\bTRINITY_[A-Z][A-Z_]+\b", text)))
            if not re.search(rf"""["'${{(]{name}\b""", _sources())]


def _wrong_paths(text: str) -> list[str]:
    out = []
    for path in sorted(set(re.findall(r"~/\.trinity/([\w./-]*[\w])", text))):
        parts = [p for p in path.split("/") if p]
        if missing := [p for p in parts if not re.search(rf"""["'/]{re.escape(p)}["'/]|{re.escape(p)}\b""", _sources())]:
            out.append(f"~/.trinity/{path}: the program has no {missing[0]}")
    return out


def _wrong_names(text: str) -> list[str]:
    return _wrong_commands(text, _parsers()) + _wrong_settings(text) + _wrong_paths(text)


@pytest.mark.parametrize("path", _texts(), ids=lambda p: str(p.relative_to(REPO)))
def test_a_page_names_only_what_is_there(path):
    assert not (wrong := _wrong_names(_code_in(path))), f"{path.relative_to(REPO)}:\n  " + "\n  ".join(wrong)


def test_the_program_names_only_what_is_there():
    wrong = {where: found for where, text in _said_by_the_program().items() if (found := _wrong_names(text))}
    assert not wrong, "\n".join(f"{where}: {x}" for where, found in wrong.items() for x in found)


def test_a_tool_names_only_its_own_fields():
    """A field or argument set as code in a tool's description is one the tool takes, or one its module puts in the answer."""
    from trinity_local import mcp_server
    out = []
    for tool in asyncio.run(mcp_server.handle_list_tools()):
        words = tool.description + " ".join(str(p.get("description", "")) for p in tool.inputSchema["properties"].values())
        for name in sorted(set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", words))):
            if name not in tool.inputSchema["properties"] and not re.search(rf"""["']{name}["']|\b{name}\s*[=:]""", _sources()):
                out.append(f"{tool.name} speaks of `{name}`")
    assert not out, "\n".join(out)


@pytest.mark.parametrize("text", ["run `trinity-local dream`", "trinity-local plan --goals x", "set TRINITY_NO_SUCH_THING=1",
                                  "see ~/.trinity/scoreboard/elo.json", "`trinity-local install-extension --yes`", "fix: trinity-local portal-html",
                                  "`trinity-local councl`"])
def test_a_wrong_name_is_seen(text):
    assert _wrong_names(text), text


@pytest.mark.parametrize("text", ["`trinity-local plan \"a question\" --context-file x`", "trinity-local is installed", "remove trinity-local from the file", "the trinity-local entry", "set TRINITY_HOME=~/x",
                                  "~/.trinity/core.md and ~/.trinity/memories/lens.md", "trinity-local verify --diff - --criteria c.json"])
def test_a_right_name_is_not(text):
    assert not _wrong_names(text), text


# Said to everyone, or of the command and not as a next step.
NOT_ADVICE = {
    "trinity-local lens` send what": "says what the command sends",
    "trinity-local verify --allow-guards`; other content": "the descriptions of the tools are the same for every host",
}


def test_advice_names_the_settings_file_this_run_uses():
    """`trinity-local --config FILE status` told people to run `trinity-local config --set …`, which changes another file:
    `config.trinity_command()` gives the command to name."""
    reads_it = re.compile(r"(?<![\w/-])trinity-local (?:lens|config|install|install-mcp|plan|status|verify)(?![\w-]|:)[^\n]{0,60}")
    found = [(where, x) for where, text in _said_by_the_program("{}").items() for x in reads_it.findall(text)]
    unused = [known for known in NOT_ADVICE if not any(x.startswith(known) for _, x in found)]
    wrong = [f"{where}: {x}" for where, x in found if not x.startswith(tuple(NOT_ADVICE))]
    assert not wrong and not unused, "\n".join([*wrong, *(f"no text says this any more: {x}" for x in unused)])


def test_no_text_names_a_tool_the_way_one_host_does():
    """`mcp__trinity-local__verify` is Claude Code's name for it, with this name for the server; the texts go to every host."""
    assert not [where for where, text in _said_by_the_program().items() if "mcp__" in text]
