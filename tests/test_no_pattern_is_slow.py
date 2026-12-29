"""No pattern in src/ takes long on a flood. A model that is stuck repeats one thing for pages, a tool prints ten thousand blank
lines, and a pattern that looks from each of them to the end took a minute, in which the MCP server answered nobody."""
from __future__ import annotations

import ast
import importlib
import re
import time
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "trinity_local"
LETTERS = 40_000
PIECES = ("\n", " ", " \n", "\n\n ", "\t", "\x1b", "\x1b]", "\x1b[", "{", '{"', "[", "[{", "(", "<", "<a", "`", "```\n", "~~~\n", '"', "'", "*", "**", "_", "|", "| a ", "#",
          "- ", "-", "--", ":", ".", "..", "/", "/a", "\\", "=", "@", "$", "+", ",", "a", "a ", "A", "I ", "0", "0.", "1 ", "a:", "a=", "a.", "error ", "error: ", "limit ", "you ",
          "model:", "http://", "https://a", "a@", "diff --git a/", "--- a", "tokens used\n")


def _patterns() -> dict[tuple[str, int, str], set[str]]:
    """Every pattern that stands in the code as text, with how it is used and where; and every one a module has made, for those
    put together from parts."""
    found: dict[tuple[str, int, str], set[str]] = {}
    for file in sorted(SRC.rglob("*.py")):
        if file.name == "__main__.py":
            continue            # it starts the program
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in ("re", "_re") and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                continue
            flags = 0
            for part in (n for arg in [*node.args[1:], *(k.value for k in node.keywords if k.arg == "flags")] for n in ast.walk(arg)):
                if isinstance(part, ast.Attribute) and isinstance(part.value, ast.Name) and part.value.id in ("re", "_re") and part.attr.isupper():
                    flags |= int(getattr(re, part.attr))
            how = node.func.attr if node.func.attr in ("match", "fullmatch") else "findall"
            found.setdefault((node.args[0].value, flags, how), set()).add(f"{file.name}:{node.lineno}")
        module = importlib.import_module(".".join(["trinity_local", *file.relative_to(SRC).with_suffix("").parts]).removesuffix(".__init__"))
        for name, value in vars(module).items():
            for pattern in value if isinstance(value, (tuple, list, set, frozenset)) else [value]:
                for one in pattern if isinstance(pattern, tuple) else [pattern]:
                    if isinstance(one, re.Pattern) and isinstance(one.pattern, str):
                        known = {(t, h) for t, _, h in found}
                        if (one.pattern, "findall") not in known:
                            found.setdefault((one.pattern, one.flags & ~re.UNICODE, "findall"), set()).add(f"{file.name}:{name}")
    return found


def _too_slow(pattern: re.Pattern[str], how: str) -> str | None:
    for piece in PIECES:
        text = piece * (LETTERS // len(piece))
        t0 = time.process_time()
        getattr(pattern, how)(text)
        if (took := time.process_time() - t0) > 1:
            return f"{took:.1f} s for {LETTERS:,} letters of {piece!r}"
    return None


def test_no_pattern_in_the_program_is_slow_on_a_flood():
    patterns = _patterns()
    assert len(patterns) > 100, "the patterns are not found"
    slow = [f"{', '.join(sorted(where))}  {text[:90]!r}: {why}" for (text, flags, how), where in patterns.items()
            if (why := _too_slow(re.compile(text, flags), how))]
    assert not slow, "\n".join(slow)


@pytest.mark.parametrize("bad", [r"(?m)^\s*model:", r"\[([^\]]+)\]\(", r"(?s)\x1b\].*?\x07"])
def test_a_slow_one_is_seen(bad):
    assert _too_slow(re.compile(bad), "findall")
