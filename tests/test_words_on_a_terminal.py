"""What every command writes: a count with the word that fits it, and characters any terminal can take."""
from __future__ import annotations

import ast
import io
import json
import re
import sys
from pathlib import Path

import pytest

from trinity_local import main
from trinity_local.commands import install
from trinity_local.commands.verify import render_card

SRC = Path(main.__file__).parent


def test_a_count_and_its_word():
    from trinity_local.utils import counted
    assert [counted(n, "claim") for n in (0, 1, 2, 5000)] == ["0 claims", "1 claim", "2 claims", "5,000 claims"]
    assert [counted(n, "criterion", "criteria") for n in (1, 2)] == ["1 criterion", "2 criteria"]


@pytest.mark.parametrize("n, words", [(1, "1 criterion"), (2, "2 criteria")])
def test_the_card_counts_criteria_in_words(n, words):
    ids = [f"c{i}" for i in range(n)]
    card = render_card({"criteria": [{"id": i, "kind": "judgment", "statement": "Done."} for i in ids], "panel": {"reads": [
        {"provider": "codex", "lab": "openai", "votes": dict.fromkeys(ids, False), "why": "no"}]}})
    assert f"unverified: {words} without a test" in card and f"  {words} drew a concern" in card, card


@pytest.mark.parametrize("broken, words", [(1, "Fix the file, then"), (2, "Fix those files, then")])
def test_install_says_how_many_files_to_mend(monkeypatch, tmp_path, capsys, broken, words):
    monkeypatch.setattr(install.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(install, "_harness_present", lambda label: label != "Codex CLI")
    (tmp_path / ".gemini").mkdir()
    for name in (".claude.json", ".gemini/settings.json")[:broken]:
        (tmp_path / name).write_text("{broken")
    assert main.build_parser().parse_args(["install-mcp"]).handler(
        main.build_parser().parse_args(["install-mcp"])) == 1
    assert words in capsys.readouterr().out


def test_no_text_leaves_the_word_to_the_reader():
    """"file(s)", "criterion/criteria". A regular expression is no text: it is not flagged unless it reads as one."""
    found = []
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(r"[a-z]{2}\(e?s\)|criterion/", node.value):
                found.append(f"{path.name}:{node.lineno}")
    assert not found, found


def test_a_character_the_terminal_cannot_show_stops_nothing(monkeypatch, tmp_path):
    """Every command ended in UnicodeEncodeError under PYTHONIOENCODING=ascii or a Windows code page."""
    out, err = (io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict") for _ in range(2))
    (tmp_path / "d.patch").write_text("--- a\n+++ b\n")
    (tmp_path / "c.json").write_text(json.dumps([{"id": "t", "kind": "test", "statement": "caf\u00e9", "command": "true"}]))
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(sys, "argv", ["trinity-local", "verify", "--diff", str(tmp_path / "d.patch"), "--criteria", str(tmp_path / "c.json"),
                                      "--cwd", str(tmp_path), "--no-panel"])
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    main.main()
    print("\u2713", file=err, flush=True)
    out.flush()
    assert (out.encoding, err.encoding) == ("ascii", "ascii")
    assert b"READ  \\u2014  " in out.buffer.getvalue() and err.buffer.getvalue().endswith(b"\\u2713\n"), out.buffer.getvalue()


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_no_command_can_print_a_code_the_terminal_obeys(monkeypatch, stream):
    """Whatever a handler prints, from a model, a transcript or a repository's file, goes through one place."""
    shown = io.StringIO()
    monkeypatch.setattr(sys, stream, shown)
    monkeypatch.setattr(sys, "argv", ["trinity-local", "config"])
    monkeypatch.setattr("trinity_local.commands.config_cmd.handle_config", lambda _args: print("a\x1b]52;c;aGk=\x07b\x1b[2J\u20ac\n\tc", file=getattr(sys, stream)))
    main.main()
    assert shown.getvalue() == "ab\u20ac\n\tc\n" and getattr(sys, stream) is shown


def test_a_program_started_without_an_output_runs(monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "argv", ["trinity-local", "--version"])
    main.main()
