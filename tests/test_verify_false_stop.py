"""verify must not STOP, or call a test vacuous, for reasons that are not the change
(coherence review 2026-10-15, second verify batch).

- Trinity pins HF_HUB_OFFLINE etc. for itself at startup; the user's tests inherited it, so a
  test that downloads a model went red only under verify: a false STOP.
- A command the shell could not run (exit 126/127, e.g. a GUI host's PATH without pytest)
  read as a red test: a false STOP.
- Over MCP without `cwd`, the tests ran in the server's own directory.
- With an editable install the reverted copy still imported the original tree, so a test that
  depends on the change read "vacuous" and the kernel "does NOT exercise the changed files".
- A kernel with no blocking result printed "tests: green".
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from trinity_local import verify as V
from trinity_local.commands.verify import render_card


def _verify(cwd, criteria, **kw):
    kw.setdefault("run_panel", False)
    kw.setdefault("quality", False)
    kw.setdefault("differential", False)
    return V.verify(criteria, "diff --git a/x b/x\n", "ctx", cwd, **kw)


class TestACommandThatCouldNotRun:
    def test_command_not_found_is_no_result_not_a_red_test(self, tmp_path):
        out = _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s",
                                  "command": "trinity-no-such-command-xyz --run"}])
        assert out["triage"] == "READ", out["reason"]
        run = out["kernel"]["runs"][0]
        assert run["green"] is None and run["could_not_run"]
        assert "t" in out["unverified"]
        card = render_card(out)
        assert "tests: no blocking result" in card and "could not run" in card
        assert "tests: green" not in card

    def test_a_real_red_test_still_stops(self, tmp_path):
        out = _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s", "command": "exit 1"}])
        assert out["triage"] == "STOP"


class TestTheMcpCwd:
    CALL = {"criteria": [{"id": "j", "kind": "judgment", "statement": "s"}, {"id": "t", "kind": "test", "statement": "s", "command": "exit 0"}],
            "diff": "--- a/m.py\n+++ b/m.py\n@@ -1 +1 @@\n-x = 0\n+x = 1\n"}

    @pytest.mark.parametrize("cwd", ["", ".", "sub", "../other", "~/shop"])
    def test_the_server_never_takes_its_own_folder_for_the_project(self, monkeypatch, tmp_path, patch_trinity_home, cwd):
        """It runs where the host started it. Even when the changed file is there, it can be the main checkout of a worktree."""
        from trinity_local import mcp_server
        (tmp_path / "m.py").write_text("x = 1\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(V, "verify", lambda *a, **k: pytest.fail("ran in the server's folder"))
        with pytest.raises(mcp_server.ToolError, match="`cwd` must be the absolute path"):
            asyncio.run(mcp_server.handle_call_tool("verify", {**self.CALL, "cwd": cwd}))

    def test_the_folder_that_is_named_is_the_one_used(self, monkeypatch, tmp_path, patch_trinity_home):
        from trinity_local import mcp_server
        monkeypatch.setattr(V, "verify", lambda *a, **k: {"triage": "READ", "cwd": str(a[3])})
        (res,) = asyncio.run(mcp_server.handle_call_tool("verify", {**self.CALL, "cwd": str(tmp_path / "shop")}))
        assert json.loads(res["text"] if isinstance(res, dict) else res.text)["cwd"] == str(tmp_path / "shop")

    def test_a_caller_is_told_before_it_calls(self):
        from trinity_local import mcp_server
        (tool,) = [t for t in asyncio.run(mcp_server.handle_list_tools()) if t.name == "verify"]
        assert set(tool.inputSchema["required"]) == {"criteria", "diff", "cwd"} and "absolute path" in tool.inputSchema["properties"]["cwd"]["description"]


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/opt/homebrew/bin"})


def test_a_test_that_imports_the_original_tree_is_not_called_vacuous(tmp_path):
    """An editable install's .pth names the original tree by a path the copy's rewrite cannot
    reach. Simulated with a second path to the same tree. The test DOES depend on the change, so
    "vacuous" was wrong; the positive control marks it not_loaded."""
    from trinity_local import differential
    root = tmp_path / "proj"
    (root / "src" / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "pkg" / "__init__.py").write_text("")
    (root / "src" / "pkg" / "mod.py").write_text("def f(x):\n    return x + 1\n")
    _git(root, "init", "-q"); _git(root, "add", "-A"); _git(root, "commit", "-qm", "b")
    (root / "src" / "pkg" / "mod.py").write_text("def f(x):\n    return x + 2\n")
    (root / "tests" / "test_m.py").write_text("from pkg.mod import f\n\ndef test_f():\n    assert f(1) == 3\n")
    _git(root, "add", "-A")
    diff = subprocess.run(["git", "diff", "--cached"], cwd=root, capture_output=True, text=True).stdout
    alias = tmp_path / "installed"           # what an editable install's .pth points at
    alias.symlink_to(root / "src", target_is_directory=True)
    cmd = f"{sys.executable} -m pytest -q -p no:cacheprovider tests"
    m = differential.measure([("t", cmd)], diff, root,
                             env={"PYTHONPATH": str(alias), "PATH": "/usr/bin:/bin"})
    assert m["status"] == {"t": "not_loaded"}, m


def test_a_test_that_could_not_run_does_not_make_the_kernel_relevant():
    from trinity_local.differential import relevance
    runs = [{"id": "ok", "green": True}, {"id": "gone", "green": None, "could_not_run": True}]
    measured = {"ran": True, "status": {"ok": "vacuous"}}
    assert relevance(runs, {"ok", "gone"}, measured) is False


def test_a_test_that_runs_a_missing_tool_is_still_red(tmp_path):
    """Exit 127 from INSIDE a test (it calls a tool the code needs) is a real red: only a
    command whose own program is missing is 'could not run' (Codex's verify read)."""
    out = _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s",
                              "command": "sh -c 'trinity-no-such-tool-xyz'"}])
    assert out["triage"] == "STOP" and out["kernel"]["runs"][0]["green"] is False


@pytest.mark.parametrize("command,resolves", [
    ("trinity-no-such-command-xyz --run", False),
    ("FOO=1 trinity-no-such-command-xyz", False),
    ("sh -c 'exit 127'", True),
    ("exit 127", True),
    ("/no/such/bin/pytest -q", False),
    ("trinity-no-such-command-xyz; true", False),
    ('"$CHECK"', True), ("`which make`", True), ("(exit 127)", True), ("if true; then exit 127; fi", True),
])
def test_program_resolution(command, resolves):
    assert V._program_resolves(command, {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}, Path.cwd()) is resolves


def test_the_positive_control_removes_code_not_config(tmp_path):
    """A changed config file stays: removing it could fail the test for an unrelated reason."""
    from trinity_local import differential
    root = tmp_path / "proj"
    (root / "src" / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "pkg" / "__init__.py").write_text("")
    (root / "src" / "pkg" / "mod.py").write_text("def f(x):\n    return x + 1\n")
    (root / "settings.toml").write_text("mode = 'a'\n")
    _git(root, "init", "-q"); _git(root, "add", "-A"); _git(root, "commit", "-qm", "b")
    (root / "src" / "pkg" / "mod.py").write_text("def f(x):\n    return x + 2\n")
    (root / "settings.toml").write_text("mode = 'b'\n")
    (root / "tests" / "test_m.py").write_text(
        "from pathlib import Path\nfrom pkg.mod import f\n\ndef test_f():\n"
        "    assert Path('settings.toml').exists()\n    assert f(1) == 3\n")
    _git(root, "add", "-A")
    diff = subprocess.run(["git", "diff", "--cached"], cwd=root, capture_output=True, text=True).stdout
    alias = tmp_path / "installed"
    alias.symlink_to(root / "src", target_is_directory=True)
    cmd = f"{sys.executable} -m pytest -q -p no:cacheprovider tests"
    m = differential.measure([("t", cmd)], diff, root,
                             env={"PYTHONPATH": str(alias), "PATH": "/usr/bin:/bin"})
    assert m["status"] == {"t": "not_loaded"}, m


@pytest.mark.parametrize("damaged", [b"{not json", b"\xff\xfe[]"])
def test_a_criteria_file_that_cannot_be_read_is_refused_by_name(tmp_path, capsys, damaged):

    from trinity_local.commands.verify import handle_verify
    diff, criteria = tmp_path / "d.diff", tmp_path / "criteria.json"
    diff.write_text("x")
    criteria.write_bytes(damaged)
    assert handle_verify(SimpleNamespace(diff=str(diff), criteria=str(criteria), context=None)) == 1
    assert str(criteria) in capsys.readouterr().err


def test_a_blank_command_is_refused_and_an_unknown_pytest_option_is_no_result(tmp_path):
    """`"   "` exits 0 in a shell, a green nobody asked for; a mistyped option never ran a test."""
    for blank in ("   ", ["true"]):
        with pytest.raises(ValueError, match="requires a command"):
            _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s", "command": blank}])
    out = _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s",
                              "command": f"{sys.executable} -m pytest --no-such-option"}])
    assert out["triage"] == "READ" and out["kernel"]["runs"][0]["could_not_run"], out["reason"]


def test_a_program_on_the_path_the_command_sets_is_found(tmp_path):
    """`PATH=./bin:$PATH mytool` ran and exited 127 by itself: a red test, not a missing program."""
    tool = tmp_path / "bin" / "mytool"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\nexit 127\n")
    tool.chmod(0o755)
    out = _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s", "command": "PATH=./bin:$PATH mytool"}])
    assert out["triage"] == "STOP"


def test_a_timeout_beside_a_vacuous_test_shows_nothing():
    from trinity_local.differential import relevance
    runs = [{"id": "a", "green": True}, {"id": "b", "green": True}]
    assert relevance(runs, {"a", "b"}, {"ran": True, "status": {"a": "vacuous", "b": "timeout"}}) is False
    assert relevance(runs, {"a", "b"}, {"ran": True, "status": {"a": "vacuous", "b": "no_load"}}) is True


def test_a_program_with_shell_punctuation_after_it_did_run(tmp_path):
    """`./check;` was looked for under that very name, so a check that ran and exited 127 read "could not run"."""
    check = tmp_path / "check"
    check.write_text("#!/bin/sh\nexit 127\n")
    check.chmod(0o755)
    for command in ("./check;", "./check&& true", 'CHECK=./check; "$CHECK"'):
        out = _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s", "command": command}])
        assert out["triage"] == "STOP", command


def test_a_test_cut_off_by_the_clock_is_no_result(tmp_path, monkeypatch):
    """A slow suite read "a relevant test is red". It has no result, and the answer names it and the limit."""
    from trinity_local.commands.verify import render_card
    monkeypatch.setenv(V.TEST_TIMEOUT_ENV, "1")
    slow = {"id": "slow", "kind": "test", "statement": "s", "command": "sleep 20"}
    out = _verify(tmp_path, [slow, {"id": "ok", "kind": "test", "statement": "s", "command": "true"}])
    assert out["triage"] == "READ" and "no result from blocking test: slow" in out["reason"]
    assert "did not finish in 1 s" in render_card(out) and V.TEST_TIMEOUT_ENV in render_card(out)
    assert _verify(tmp_path, [slow, {"id": "red", "kind": "test", "statement": "s", "command": "false"}])["triage"] == "STOP"


def test_pytest_that_deselected_everything_ran_nothing(tmp_path):
    """With `-k typo` pytest exits 5 and prints only "1 deselected"."""
    (tmp_path / "test_a.py").write_text("def test_a():\n    pass\n")
    out = _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s",
                              "command": f"{sys.executable} -m pytest -q -p no:cacheprovider -k typo test_a.py"}])
    assert out["triage"] == "READ" and out["kernel"]["runs"][0]["could_not_run"], out["reason"]


@pytest.mark.parametrize("start", ["pytest", "/opt/bin/pytest", "python -m pytest", "python3.12 -m pytest", "A=1 pytest", "A= B='x y' pytest",
                                   "A=/opt/x python3 -m pytest", "A=-x B=.y pytest"])
def test_pytest_is_known_however_it_is_started(start):
    assert V.pytest_ran_nothing(f"{start} -k typo", 5, "1 deselected")
    assert not V.pytest_ran_nothing(f"{start} -k typo", 1, "1 failed")
    assert not V.pytest_ran_nothing(f"echo {start}", 5, "1 deselected")


def test_a_misspelled_lab_is_refused_before_a_test_runs(tmp_path):
    with pytest.raises(ValueError, match="names no known lab"):
        _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s", "command": "touch ran"}], exclude_lab="antropic")
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize("diff,criteria,said", [("", '[{"id": "j", "kind": "judgment", "statement": "s"}]', "is empty"),
                                                ("+x\n", "[]", "at least one criterion")])
def test_an_empty_review_is_refused(tmp_path, capsys, diff, criteria, said):

    from trinity_local.commands.verify import handle_verify
    (tmp_path / "d").write_text(diff)
    (tmp_path / "c").write_text(criteria)
    assert handle_verify(SimpleNamespace(diff=str(tmp_path / "d"), criteria=str(tmp_path / "c"), context=None)) == 1
    assert said in capsys.readouterr().err


@pytest.mark.parametrize("command", [
    "if true; then true; fi", "for i in 1; do true; done", "while false; do :; done", "until true; do :; done", "case a in a) true;; esac", "{ true; }",
    "! false", "time true", "(true)", ": ok", "[ 1 = 1 ]", "test 1 = 1", "A=1 true", "A=1", "true; true", "true && true", "false || true", "true | true",
    "$(echo true)", "`echo true`", "eval true", "exec true", "command true", ". ./sourced", "cd . && true", "./runs", "PATH=.:$PATH runs", "'./runs' x",
    "export A=1; true", "set -e; true", "true # a note", "\ntrue\n", "> made true", "umask 022", "alias x=y", "ulimit -n", "unset A", "shift 0", "hash true"])
def test_what_a_shell_runs_is_never_called_a_missing_program(tmp_path, command):
    """The shell is asked, so a word it knows and this list does not shows here."""
    (tmp_path / "sourced").write_text("true\n")
    (tmp_path / "runs").write_text("#!/bin/sh\n")
    (tmp_path / "runs").chmod(0o755)
    ran = subprocess.run(["/bin/sh", "-c", command], cwd=tmp_path, capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    assert V._program_resolves(command, None, tmp_path)


@pytest.mark.parametrize("given", ["a", "a@b", "a@\u200bb", "@src/x.py stays", "caf\u00e9", "a.b", "a:b", "a (b)", "1", "votes", "why"])
def test_a_vote_counts_under_the_name_its_reader_was_shown(given):
    """An `@` in an id is broken up for the readers, and the caller may hold either form."""
    plain = given.replace("\u200b", "")
    for shown in (plain, plain.replace("@", "@\u200b")):
        for vote in ("PASS", "FAIL"):
            got = V._parse_read(json.dumps({"votes": {shown: vote}, "where": {shown: "x.py:f"} if vote == "FAIL" else {}, "why": "no" if vote == "FAIL" else ""}), [given])
            assert got and got[0] == {given: vote == "PASS"}, (shown, vote, got)


@pytest.mark.parametrize("found", ["PATH=./bin:$PATH", "PATH=$PWD/bin:$PATH", 'PATH="$PWD/bin:$PATH"', "PATH=${PWD}/bin", "PATH=$HERE/bin:$PATH", "PATH=~/bin:$PATH", "PATH=/nowhere:~/bin:$PATH"])
def test_a_test_the_shell_finds_and_that_fails_is_red(tmp_path, monkeypatch, found):
    """Only the shell knows what stands in its PATH. A test that ran and lacked a tool of its own was called missing: READ, not STOP."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "run-tests").write_text("#!/bin/sh\necho 'check 3:'\nexit 127\n")
    (tmp_path / "bin" / "run-tests").chmod(0o755)
    monkeypatch.setenv("HERE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    red = _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s", "command": f"{found} run-tests"}])
    gone = _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s", "command": f"{found} run-tets"}])
    assert (red["triage"], gone["triage"]) == ("STOP", "READ"), (red["reason"], gone["reason"])


@pytest.mark.parametrize("asked", ["gone.py", "t.py::gone", "--rootdir=/nope t.py", "-W bad::x::y::z::q::r t.py", "--no-such"])
def test_a_quiet_pytest_that_could_not_start_is_no_red_test(tmp_path, asked):
    """`addopts = -q` in the project and `-q` from the agent leave out the words it was known by, and a test that does not exist was a STOP."""
    (tmp_path / "t.py").write_text("def test_a():\n    assert True\n")
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = -q\n")
    out = _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s", "command": f"{sys.executable} -m pytest -q -p no:cacheprovider {asked}"}])
    assert out["triage"] == "READ", out["reason"]
    (tmp_path / "t.py").write_text("def test_a():\n    print('ERROR: x')\n    assert False\n")
    red = _verify(tmp_path, [{"id": "t", "kind": "test", "statement": "s", "command": f"{sys.executable} -m pytest -q -p no:cacheprovider t.py"}])
    assert red["triage"] == "STOP"


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="a folder that is closed to its owner")
def test_guards_in_a_folder_that_cannot_be_read_are_not_none(tmp_path, patch_trinity_home, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".trinity").mkdir()
    (tmp_path / ".trinity" / "guards.json").write_text('[{"id": "g", "command": "exit 1"}]')
    V.allow_guards(tmp_path)
    (tmp_path / ".trinity").chmod(0)
    try:
        guards, info = V.load_guards(tmp_path)
    finally:
        (tmp_path / ".trinity").chmod(0o700)
    assert guards == [] and info["declared"] and "cannot be read" in info["unreadable"]
    away = tmp_path / "away"            # where git has nothing to say
    (away / ".trinity").mkdir(parents=True)
    (away / ".trinity" / "guards.json").write_text("[]")
    (away / ".trinity").chmod(0)
    monkeypatch.setattr(V, "git", lambda *a, **k: SimpleNamespace(returncode=128, stdout=""))
    try:
        assert "cannot be read" in V.load_guards(away)[1]["unreadable"]
    finally:
        (away / ".trinity").chmod(0o700)


def test_a_guard_whose_command_is_no_text_is_refused_when_it_is_approved(tmp_path, patch_trinity_home):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".trinity").mkdir()
    (tmp_path / ".trinity" / "guards.json").write_text('[{"id": "g", "command": ["make", "test"]}]')
    with pytest.raises(ValueError, match="a text"):
        V.allow_guards(tmp_path)


def test_a_reader_that_was_killed_is_not_at_its_limit():
    """The lab's next model was asked in its place, and its own was left out, for a page about limits it had been reading."""
    read = "cat docs/errors.md\nYou've hit your usage limit. Try again at 4:12 AM."
    assert V._hit_a_wall(SimpleNamespace(stdout="", stderr=read, returncode=1), "codex")
    assert not V._hit_a_wall(SimpleNamespace(stdout="", stderr=read, returncode=137), "codex")
