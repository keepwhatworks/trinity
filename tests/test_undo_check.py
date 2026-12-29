"""scripts/undo_check.py: a piece of a change that no check would miss is named, and only such a piece."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("undo_check", REPO / "scripts" / "undo_check.py")
undo = importlib.util.module_from_spec(_spec)
sys.modules["undo_check"] = undo
_spec.loader.exec_module(undo)

BEFORE = '''"""Sums."""


def add(a, b):
    """Add."""
    return a - b


def half(n):
    # rounds
    return n / 2


def name():
    return "a sum"
'''
AFTER = BEFORE.replace("a - b", "a + b").replace("# rounds", "# rounds down").replace("n / 2", "n // 2").replace('"a sum"', '"the sum"')


@pytest.mark.parametrize("before,after,kind", [
    ("x = 1  # one\n", "x = 1\n", "comment"), ('def f():\n    """A."""\n', 'def f():\n    """B."""\n', "comment"), ("x = (1)\n", "x = 1\n", "comment"),
    ('x = "a"\n', 'x = "b"\n', "words"), ('x = f"a{y}"\n', 'x = f"b{y}"\n', "words"), ('x = f"a{y}"\n', 'x = f"a{z}"\n', "code"),
    ("x = 1\n", "x = 2\n", "code"), ("x = 1\n", "x = 1\ny = 2\n", "code"), ("if a:\n", "if a:\n    b\n", "code")])
def test_what_kind_of_change_a_piece_is(before, after, kind):
    assert undo.kind_of(before, after) == undo.kind_of(after, before) == kind


def test_each_piece_is_undone_alone():
    pieces = undo.pieces_of("src/trinity_local/calc.py", BEFORE, AFTER)
    assert [(str(p), p.kind) for p in pieces] == [("calc.py:6", "code"), ("calc.py:10", "code"), ("calc.py:15", "words")]
    for p in pieces:
        changed = [(a, b) for a, b in zip(AFTER.splitlines(), p.undone.splitlines(), strict=True) if a != b]
        assert changed and all(b in BEFORE.splitlines() for _, b in changed)


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    for name, text in {"src/trinity_local/__init__.py": "", "src/trinity_local/calc.py": BEFORE,
                       "scripts/lint.py": "import ast\nast.parse(open('src/trinity_local/calc.py').read())\n",
                       "tests/test_calc.py": "from trinity_local.calc import add\ndef test_add():\n    assert add(1, 1) == 2\n",
                       "tests/test_a_red_one.py": "import trinity_local.calc\ndef test_red():\n    assert not trinity_local.calc\n"}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "before"]):
        _git(root, *args)
    (root / "src/trinity_local/calc.py").write_text(AFTER)
    monkeypatch.setattr(undo, "REPO", root)
    return root


def _git(root, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                   cwd=root, check=True, capture_output=True)


def _check(monkeypatch, capsys, *args):
    monkeypatch.setattr("sys.argv", ["undo_check.py", "--workers", "2", *args])
    return undo.main(), capsys.readouterr().out


def test_a_change_no_test_reads_is_named(project, monkeypatch, capsys):
    code, said = _check(monkeypatch, capsys, "--since", "HEAD")
    assert code == 1 and "UNNOTICED calc.py:10" in said and "1 of 3 pieces" in said, said
    assert "ok        calc.py:6  tests/test_calc.py::test_add" in said and "ok        calc.py:15  nothing reads these words" in said, said
    assert "red in the copy without any change: tests/test_a_red_one.py" in said, "a test that is red anyway notices nothing"
    assert (project / "src/trinity_local/calc.py").read_text() == AFTER


@pytest.mark.parametrize("repair", ["a test", "a reason"])
def test_a_test_or_a_reason_answers_it(project, monkeypatch, capsys, repair):
    if repair == "a test":
        (project / "tests/test_half.py").write_text("from trinity_local import calc\ndef test_half():\n    assert calc.half(3) == 1\n")
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "after" + ("\n\nUnchecked: calc.py: only the tide can see it" if repair == "a reason" else ""))
    code, said = _check(monkeypatch, capsys, "calc.py:10", "--since", "HEAD~1")
    assert code == 0 and ("only the tide can see it" if repair == "a reason" else "tests/test_half.py::test_half") in said, said


@pytest.mark.parametrize("args", [("--since", "HEAD", "calc.py:1"), ()])
def test_nothing_checked_is_no_pass(project, monkeypatch, capsys, args):
    assert _check(monkeypatch, capsys, *args)[0] == 2


def test_tests_that_do_not_start_notice_nothing(project, monkeypatch, capsys):
    """pytest refused the home it was given, on every piece, and each read "noticed"."""
    (project / "tests/conftest.py").write_text("import pytest\npytest.exit('not in this home', returncode=4)\n")
    code, said = _check(monkeypatch, capsys, "--since", "HEAD")
    assert code == 2 and "ok " not in said, said


@pytest.mark.parametrize("fault,counts", [("F401 [*] `x` imported but unused", False), ("F841 Local variable `x`", False), ("F821 Undefined name `x`", True),
                                          ("src/x.py:1: error: Name \"x\" is not defined", True)])
def test_what_a_half_undone_change_leaves_behind_is_no_notice(project, monkeypatch, capsys, fault, counts):
    (project / "scripts/lint.py").write_text(f"import sys\nif 'n / 2' in open('src/trinity_local/calc.py').read():\n    sys.exit(print({fault!r}) or 1)\n")
    code, said = _check(monkeypatch, capsys, "calc.py:10", "--since", "HEAD")
    assert code == (0 if counts else 1), said


def test_a_second_copy_of_the_file_notices_nothing(project, monkeypatch, capsys):
    """In the public repository the plugin holds a copy of the program, and a test compares the two."""
    twin = project / "plugins/engine/calc.py"
    twin.parent.mkdir(parents=True)
    twin.write_text(AFTER)
    (project / "tests/test_twin.py").write_text("def test_twin():\n    assert open('src/trinity_local/calc.py').read() == open('plugins/engine/calc.py').read()\n")
    _git(project, "add", "plugins", "tests")
    code, said = _check(monkeypatch, capsys, "calc.py:10", "--since", "HEAD")
    assert code == 1 and "UNNOTICED calc.py:10" in said and "test_twin" not in said, said


def test_an_import_that_is_unused_again_is_noticed(project, monkeypatch, capsys):
    """The change took out an import nothing used. Put back alone, all it does is what lint says of it."""
    (project / "src/trinity_local/calc.py").write_text(BEFORE.replace("def add", "import os\n\n\ndef add"))
    _git(project, "commit", "-qam", "with the import")
    (project / "src/trinity_local/calc.py").write_text(BEFORE)
    (project / "scripts/lint.py").write_text("import sys\nif 'import os' in open('src/trinity_local/calc.py').read():\n"
                                             "    sys.exit(print('F401 [*] `os` imported but unused') or 1)\n")
    code, said = _check(monkeypatch, capsys, "--since", "HEAD")
    assert code == 0 and "F401" in said, said


def test_lint_that_is_red_anyway_notices_nothing(project, monkeypatch, capsys):
    (project / "scripts/lint.py").write_text("print('src/x.py:1: error: mypy is of another version')\n")
    code, said = _check(monkeypatch, capsys, "--since", "HEAD")
    assert code == 2 and "ok " not in said, said


def test_a_test_that_fails_once_by_chance_notices_nothing(project, monkeypatch, capsys, tmp_path):
    (project / "tests/test_chance.py").write_text(
        f"import pathlib, trinity_local.calc\ndef test_chance():\n    p = pathlib.Path({str(tmp_path / 'met')!r})\n    met = p.exists()\n    p.touch()\n    assert met\n")
    code, said = _check(monkeypatch, capsys, "calc.py:10", "--since", "HEAD")
    assert code == 1 and "UNNOTICED calc.py:10" in said, said
