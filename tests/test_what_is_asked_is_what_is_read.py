"""Two sides that have to name the same things: what a prompt asks for and what is read from the answer; what a tool
says it takes and what it takes; what a text says a switch does and what it does when nobody sets it."""
from __future__ import annotations

import ast
import asyncio
import re

from tests.test_every_name_in_a_text import REPO, SRC, _code_in, _said_by_the_program, _texts
from trinity_local import council_runtime, mcp_server, read_only_command
from trinity_local.council_schema import CouncilMemberResult, PromptBundle


def _function(module: str, name: str) -> ast.AST:
    tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def _keys_read(tree: ast.AST, of: str | None = None) -> set[str]:
    """x.get("key"), x["key"], and the keys a loop or a comprehension goes through; `of`: only those of this name."""
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get" and n.args and isinstance(n.args[0], ast.Constant):
            if of is None or isinstance(n.func.value, ast.Name) and n.func.value.id == of:
                out.add(n.args[0].value)
        elif isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant) and isinstance(n.ctx, ast.Load) and isinstance(n.slice.value, str):
            if of is None or isinstance(n.value, ast.Name) and n.value.id == of:
                out.add(n.slice.value)
        elif of is None and isinstance(n, (ast.For, ast.comprehension)) and isinstance(n.iter, ast.Tuple):
            out |= {x.value for x in n.iter.elts if isinstance(x, ast.Constant)}
    return {k for k in out if isinstance(k, str)}


def _asked_of_the_chairman() -> str:
    bundle = PromptBundle(bundle_id="b", task_cluster_id="t", created_at="2026-01-01T00:00:00+00:00", task_text="SQLite or files?")
    members = [CouncilMemberResult(provider=p, model="m", output_text="SQLite.") for p in ("claude", "codex")]
    return council_runtime.render_primary_council_prompt(bundle, members)


def test_the_chairman_is_asked_for_each_field_that_is_read(monkeypatch):
    monkeypatch.setenv(council_runtime.COMBINE_ENV_VAR, "1")        # it asks for a few more
    read = _keys_read(_function("council_runtime.py", "_normalize_routing_dict"))
    asked = set(re.findall(r'"([a-z_]+)"\s*:', _asked_of_the_chairman()))
    assert len(read) > 15
    assert not (missing := read - asked), f"read from the verdict and never asked for: {sorted(missing)}"


def test_each_field_the_chairman_is_asked_for_is_read(monkeypatch):
    monkeypatch.setenv(council_runtime.COMBINE_ENV_VAR, "1")
    asked = set(re.findall(r'"([a-z_]+)"\s*:', _asked_of_the_chairman()))
    code = "\n".join(p.read_text(encoding="utf-8") for p in sorted(SRC.glob("*.py")))
    scores = {"overall", "planning", "execution", "evaluation", "specificity", "user_fit", "risk", "conciseness"}
    assert not (unread := {k for k in asked - scores if not re.search(rf"""["']{k}["'](?!\s*:\s*["'\[{{<])|\.{k}\b""", code)}), f"asked for, and nothing reads it: {sorted(unread)}"


def test_the_chairman_is_told_every_program_its_command_may_use():
    """The filter drops a command that uses any other, so a chairman who was not told loses its first check."""
    asked = re.search(r"- first_check:.*", _asked_of_the_chairman())
    assert asked and not (untold := [p for p in read_only_command._READERS if not re.search(rf"\b{p}\b", asked[0])]), untold


def _tools() -> dict[str, dict]:
    return {t.name: t.inputSchema["properties"] for t in asyncio.run(mcp_server.handle_list_tools())}


def test_each_argument_a_tool_names_is_one_it_reads():
    tree = ast.parse((SRC / "mcp_server.py").read_text(encoding="utf-8"))
    read = _keys_read(tree, "args") | _keys_read(tree, "arguments")
    idle = {f"{tool}.{name}" for tool, properties in _tools().items() for name, about in properties.items()
            if name not in read and "has no effect" not in about.get("description", "")}
    assert not idle, f"offered to every agent, and nothing reads it: {sorted(idle)}"


def _switches() -> dict[str, set[str]]:
    """Each TRINITY_ switch the program reads, and what it is when nobody sets it."""
    out: dict[str, set[str]] = {}
    named = {t.id: n.value.value for path in SRC.rglob("*.py") for n in ast.parse(path.read_text(encoding="utf-8")).body
             if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant) for t in n.targets if isinstance(t, ast.Name)}
    for path in SRC.rglob("*.py"):
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and ast.unparse(n.func).endswith("environ.get"):
                name = n.args[0].value if isinstance(n.args[0], ast.Constant) else named.get(getattr(n.args[0], "id", ""))
                unset = n.args[1].value if len(n.args) > 1 and isinstance(n.args[1], ast.Constant) else None
                out.setdefault(str(name), set()).add(str(unset))
    return out


def test_no_text_tells_the_user_to_set_what_is_so_already():
    """"TRINITY_X=0 turns it off", where it is off unless somebody turns it on, was true once."""
    switches = _switches()
    assert len([s for s in switches if s.startswith("TRINITY_")]) > 8
    texts = {str(p.relative_to(REPO)): _code_in(p) for p in _texts()} | _said_by_the_program()
    wrong = [f"{where}: {name}={value}" for where, text in texts.items() for name, value in re.findall(r"\b(TRINITY_[A-Z0-9_]+)=(\w+)", text)
             if value in switches.get(name, set())]
    assert not wrong, f"set to what it is anyway: {wrong}"


def test_no_text_quotes_our_own_ledgers():
    """An id of an experiment, a decision or a council means nothing to a user, and the figure beside it may be dead."""
    ours = re.compile(r"\b(?:hq|res|amd)_\d{2,}\b|\bcouncil_[0-9a-f]{16}\b")
    texts = {str(p.relative_to(REPO)): p.read_text(encoding="utf-8") for p in _texts() if p.parent.name != "scripts"} | _said_by_the_program()
    wrong = [f"{where}: {m[0]}" for where, text in texts.items() for m in ours.finditer(text)]
    assert not wrong, wrong
