#!/usr/bin/env python3
"""undo_check -- would anything notice if a change to the program were taken back?

A fix without a check comes back as a bug. Each changed piece of `src/` is put back as it was, alone, in a private copy
of the tree; then `scripts/lint.py` and the tests run there, those that name the module first. It is noticed when a test
fails that passes without the change, or when the program no longer holds together. An import or a variable that is now
unused is only what a half-undone change leaves behind, and counts for nothing, unless the piece is that import. A piece
nothing notices needs a check, or it does nothing and can go.

    python scripts/undo_check.py                      # everything since origin/main, committed or not
    python scripts/undo_check.py --since HEAD~3
    python scripts/undo_check.py verify.py:210 --since HEAD~3      # only the piece at that line

Exit 1: a piece went unnoticed. Exit 2: nothing was checked, or the tests do not run in the copy. A change of comments alone is left out; one of words alone
is listed and does not fail. A piece that no check can see is answered in a commit message of the range:
`Unchecked: verify.py: <why>` covers that file's pieces.
"""
from __future__ import annotations

import argparse
import ast
import difflib
import os
import queue
import re
import shlex
import shutil
import sys
import tempfile
import textwrap
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from trinity_local.scratch import Copy, git, run_shell

SOURCE = "src/trinity_local/"
_LEFTOVERS = {"F401", "F841", "ARG001"}
_READS_THE_SOURCE = re.compile(r"rglob\(|SRC\b|src/trinity_local")


@dataclass(frozen=True)
class Piece:
    file: str
    line: int
    undone: str         # the whole file with this piece as it was
    kind: str           # code | words | comment
    imports: bool = False       # nothing but imports: that one is unused is then what the undoing itself did

    def __str__(self) -> str:
        return f"{self.file.removeprefix(SOURCE)}:{self.line}"


class _Plain(ast.NodeTransformer):
    """A program without its docstrings, and without its texts when `words` is set."""

    def __init__(self, words: bool) -> None:
        self.words = words

    def _undocumented(self, node: ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> ast.AST:
        self.generic_visit(node)
        first = node.body[0] if node.body else None
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            node.body = node.body[1:] or [ast.Pass()]
        return node

    visit_Module = visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _undocumented

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        return ast.Constant("") if self.words and isinstance(node.value, str) else node

    def visit_JoinedStr(self, node: ast.JoinedStr) -> ast.AST:
        self.generic_visit(node)
        if self.words:
            node.values = [v for v in node.values if isinstance(v, ast.FormattedValue)]
        return node


def kind_of(before: str, after: str) -> str:
    def shape(text: str, words: bool) -> str:
        return ast.dump(_Plain(words).visit(ast.parse(text)))
    try:
        return "comment" if shape(before, False) == shape(after, False) else "words" if shape(before, True) == shape(after, True) else "code"
    except SyntaxError:
        return "code"


def _only_imports(lines: list[str]) -> bool:
    try:
        return all(isinstance(node, (ast.Import, ast.ImportFrom)) for node in ast.parse(textwrap.dedent("".join(lines))).body)
    except SyntaxError:
        return False


def pieces_of(file: str, before: str, after: str) -> list[Piece]:
    old, new = before.splitlines(keepends=True), after.splitlines(keepends=True)
    out = []
    for tag, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag != "equal":
            undone = "".join(new[:c] + old[a:b] + new[d:])
            out.append(Piece(file, c + 1, undone, kind_of(undone, after), _only_imports(old[a:b]) and _only_imports(new[c:d])))
    return out


def changed(since: str) -> list[Piece]:
    """The pieces of each file that was there and still is. A new file is undone by nothing smaller than itself."""
    names = git(["diff", "--name-only", "--diff-filter=M", since, "--", SOURCE], REPO)
    if names.returncode:
        raise SystemExit(f"undo_check: {names.stderr.strip()}")
    return [p for f in names.stdout.splitlines() if f.endswith(".py")
            for p in pieces_of(f, git(["show", f"{since}:{f}"], REPO).stdout, (REPO / f).read_text(encoding="utf-8"))]


def tests_for(module: str, texts: dict[str, str], first: set[str]) -> tuple[list[str], list[str]]:
    """The test files that can see `module`, the changed ones first; and all the others."""
    name = re.compile(rf"\b{re.escape(module)}\b")
    near = [f for f, text in texts.items() if f in first or name.search(text) or _READS_THE_SOURCE.search(text)]
    near.sort(key=lambda f: (f not in first, -len(name.findall(texts[f]))))
    return near, [f for f in texts if f not in near]


class NothingRan(Exception):
    """The tests end without a result on the unchanged tree too."""


class Checker:
    def __init__(self, since: str, workers: int, room: Path) -> None:
        self.texts = {f"tests/{p.name}": p.read_text(encoding="utf-8") for p in sorted((REPO / "tests").glob("test_*.py"))}
        self.new = {f for f in self.texts if f in git(["diff", "--name-only", since], REPO).stdout.split()
                    or git(["ls-files", "--error-unmatch", f], REPO).returncode}
        self.room, self.red, self.lock = room, set(), threading.Lock()       # red: red without any change, so of no use here
        self.copies: queue.Queue[Copy] = queue.Queue()
        with ThreadPoolExecutor(workers) as pool:
            for copy in pool.map(lambda i: Copy(REPO, room / f"tree{i}"), range(workers)):
                self.copies.put(copy)
        self.control = Copy(REPO, room / "control")
        uv = shutil.which("uv")         # scripts/lint.py may start its tools with uv, which looks for them under HOME
        self.uv_cache = run_shell(f"{shlex.quote(uv)} cache dir", REPO, None, 30)[1].strip() if uv else ""
        if faults := self._lint(self.control, all_of_them=True):
            raise NothingRan(f"scripts/lint.py is red without any change: {faults[0]}")

    def _run(self, copy: Copy, command: str) -> tuple[int | None, str]:
        with tempfile.TemporaryDirectory(dir=self.room) as home, tempfile.TemporaryDirectory(dir=self.room) as state:
            env = {**{k: v for k, v in os.environ.items() if not k.startswith(("TRINITY_", "PYTEST_"))}, "HOME": home,
                   "TRINITY_HOME": state, "PYTHONPATH": str(copy.work / "src"), "PYTHONDONTWRITEBYTECODE": "1",
                   "MYPY_CACHE_DIR": f"{copy.work}-types", **({"UV_CACHE_DIR": self.uv_cache} if self.uv_cache else {})}
            return run_shell(command, copy.work, env, 1200)

    def _lint(self, copy: Copy, all_of_them: bool) -> list[str]:
        _, said = self._run(copy, shlex.join([sys.executable, "scripts/lint.py"]))
        return [line for line in said.splitlines()
                if ("error:" in line or re.match(r"[A-Z]+\d+ ", line)) and (all_of_them or line.split()[0] not in _LEFTOVERS)]

    def _pytest(self, copy: Copy, files: list[str]) -> tuple[bool, re.Match[str] | None, str]:
        """(all passed, the first test that failed, what was printed)"""
        code, said = self._run(copy, shlex.join([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "--tb=line", *files]))
        return code in (0, 5), re.search(r"^(?:FAILED|ERROR) (tests/[\w.]+)(\S*)", said, re.M), said

    def _first_red(self, copy: Copy, files: list[str]) -> str:
        while files := [f for f in files if f not in self.red]:
            passed, hit, said = self._pytest(copy, files)
            if passed:
                return ""
            with self.lock:             # is it this piece, or is it so without the change too?
                suspects = [hit[1]] if hit else files
                if hit and hit[1] in self.red:
                    passes = False
                else:
                    passes, _, there = self._pytest(self.control, suspects)
                    self.control.restore()
                    if not passes and not hit:
                        raise NothingRan(there.strip()[-400:])
            if passes and not self._pytest(copy, suspects)[0]:      # twice: a test may fail by chance
                return hit[1] + hit[2] if hit else f"the tests stop: {said.strip().splitlines()[-1][:140] if said.strip() else 'no word'}"
            if not passes:
                self.red.update(suspects)
            files = files[files.index(suspects[0]) + 1:] if hit else []
        return ""

    def noticed_by(self, piece: Piece) -> str:
        copy = self.copies.get()
        try:
            now = (copy.work / piece.file).read_bytes()
            for place in [p for p in copy.work.rglob(Path(piece.file).name) if p.is_file() and p.read_bytes() == now]:
                place.write_text(piece.undone, encoding="utf-8")        # a second copy that ships would only say that the two differ
            if faults := self._lint(copy, all_of_them=piece.imports):
                return f"lint: {faults[0][:140]}"
            near, far = tests_for(Path(piece.file).stem, self.texts, self.new)
            return self._first_red(copy, near) or self._first_red(copy, far)
        finally:
            copy.restore()
            self.copies.put(copy)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("only", nargs="*", help="pieces to check, as module.py:line (default: all)")
    parser.add_argument("--since", default="", help="the commit to compare with (default: where this branch left origin/main)")
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 3))
    args = parser.parse_args()
    since = args.since or git(["merge-base", "origin/main", "HEAD"], REPO).stdout.strip()
    if not since:
        print("undo_check: there is no origin/main here; name a commit with --since", file=sys.stderr)
        return 2
    found = [p for p in changed(since) if p.kind != "comment"]
    pieces = [p for p in found if not args.only or str(p) in args.only]
    if not pieces or len(pieces) < len(args.only):
        print(f"undo_check: changed since {since[:12]}: {', '.join(map(str, found)) or 'no code'}", file=sys.stderr)
        return 2
    answered = dict(re.findall(r"^Unchecked: ([\w/.]+): *(\S.*)$", git(["log", "--format=%B", f"{since}..HEAD"], REPO).stdout, re.M))
    try:
        unnoticed = _check(since, pieces, answered, args.workers)
    except NothingRan as exc:
        print(f"undo_check: the tests do not run in the copy, so this says nothing: {exc}", file=sys.stderr)
        return 2
    print(f"{unnoticed} of {len(pieces)} pieces went unnoticed")
    return 1 if unnoticed else 0


def _check(since: str, pieces: list[Piece], answered: dict[str, str], workers: int) -> int:
    unnoticed = 0
    with tempfile.TemporaryDirectory(prefix="undo-", ignore_cleanup_errors=True) as room:
        checker = Checker(since, min(workers, len(pieces)), Path(room).resolve())
        with ThreadPoolExecutor(checker.copies.qsize()) as pool:
            for piece, by in zip(pieces, pool.map(checker.noticed_by, pieces), strict=True):
                why = answered.get(str(piece).rpartition(":")[0])
                bad = not by and not why and piece.kind == "code"
                unnoticed += bad
                print(f"{'UNNOTICED' if bad else 'ok       '} {piece}  {by or (why and 'answered: ' + why) or ('' if bad else 'nothing reads these words')}", flush=True)
        if checker.red:
            print(f"not used, red in the copy without any change: {', '.join(sorted(checker.red))}")
    return unnoticed


if __name__ == "__main__":
    sys.exit(main())
