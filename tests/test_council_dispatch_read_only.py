"""A council member or chairman reads the user's repo; it never writes to it.

Members and the chairman run with cwd in the user's repo, often while the host
agent is editing it. Until 2026-10-15 the shipped config gave codex
`--sandbox workspace-write` there, and `claude -p` inherited the user's
permission mode and every MCP server in ~/.claude.json, Trinity's own included,
so a member could edit the tree or start a nested council. The 2026-07-13
incident (codex refactored 22 files from an eval dispatch) was fixed for evals
only; councils kept the write grant.

These tests drive the real `run_council` with the real providers and replace
only the subprocess call, so every argv checked is the one the shipped path
builds, members and chairman alike.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from trinity_local import provider_quota
from trinity_local.providers import BaseProvider, ProviderResult, _codex_read_only_args

CHAIRMAN = ("Agreed claims\n- one\n\n```json\n"
            '{"winner":"codex","confidence":"medium","task_type":"comparison"}\n```\n')

# Every spelling of a write grant a user's existing config.json could carry.
WRITE_GRANTS = [
    ["--sandbox", "workspace-write"],
    ["-s", "workspace-write"],
    ["--sandbox=danger-full-access"],
    ["-sworkspace-write"],
    ["--full-auto"],
    ["--dangerously-bypass-approvals-and-sandbox"],
]


@pytest.fixture(autouse=True)
def _clean():
    provider_quota.clear()
    yield
    provider_quota.clear()


def _dispatches(patch_trinity_home, monkeypatch, *, primary, codex_grant):
    from trinity_local.config import load_config
    from trinity_local.council_runner import run_council
    from trinity_local.council_runtime import create_prompt_bundle

    seen: list[tuple[str, list[str]]] = []

    def _fake_run_command(self, command, cwd, *, timeout=None, prompt=""):
        command = [*command, prompt]
        seen.append((self.config.name, command))
        if any("synthesizer" in str(a).lower() for a in command):
            return ProviderResult(provider=self.config.name, stdout=CHAIRMAN,
                                  stderr="", returncode=0)
        return ProviderResult(provider=self.config.name, stdout=f"{self.config.name} answer",
                              stderr="", returncode=0)

    monkeypatch.setattr(BaseProvider, "_run_command", _fake_run_command)
    config = load_config()
    codex = config.providers["codex"]
    config.providers["codex"] = replace(codex, args=[*codex_grant, *codex.args])
    run_council(
        config=config,
        bundle=create_prompt_bundle(task_cluster_id="cluster_read_only",
                                    task_text="review src/app.py", goal="pick one"),
        member_providers=["claude", "codex", "antigravity"],
        primary_provider=primary, cwd=Path(patch_trinity_home))
    return seen


def _sandbox_value(argv):
    i = argv.index("--sandbox")
    return argv[i + 1]


@pytest.mark.parametrize("grant", WRITE_GRANTS, ids=lambda g: " ".join(g))
@pytest.mark.parametrize("primary", ["claude", "codex"])
def test_no_member_or_chair_can_write(patch_trinity_home, monkeypatch, grant, primary):
    seen = _dispatches(patch_trinity_home, monkeypatch, primary=primary, codex_grant=grant)
    names = {name for name, _ in seen}
    assert {"claude", "codex", "antigravity"} <= names, f"a member never dispatched: {names}"
    chair_argvs = [a for _, a in seen if any("synthesizer" in str(x).lower() for x in a)]
    assert chair_argvs, "the chairman never dispatched"

    for name, argv in seen:
        if name == "codex":
            joined = " ".join(argv)
            assert "workspace-write" not in joined and "danger-full-access" not in joined, argv
            for flag in ("--full-auto", "--dangerously-bypass-approvals-and-sandbox"):
                assert flag not in argv, argv
            assert _sandbox_value(argv) == "read-only", argv
            assert [a for a in argv if a in ("--sandbox", "-s")] == ["--sandbox"], argv
        elif name == "claude":
            _assert_claude_reads_only(argv)
        elif name == "antigravity":
            assert "--sandbox" in argv, argv


def _assert_claude_reads_only(argv):
    assert "--strict-mcp-config" in argv, "a member would boot every MCP server, Trinity's included"
    assert argv.count("--mcp-config") == 1 and argv[argv.index("--mcp-config") + 1] == '{"mcpServers":{}}'
    # Plan mode, and no settings source whose allow rules could grant a write:
    # `--permission-mode manual` still let `git tag` through `Bash(git *)` (probed 2026-10-15).
    assert argv.count("--permission-mode") == 1 and argv[argv.index("--permission-mode") + 1] == "plan"
    assert argv.count("--setting-sources") == 1 and argv[argv.index("--setting-sources") + 1] == ""
    for flag in ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions",
                 "--allowedTools", "--allowed-tools", "--settings"):
        assert flag not in argv, (flag, argv)
    denied = argv[argv.index("--disallowedTools") + 1].split(",")
    for tool in ("Edit", "Write", "NotebookEdit"):
        assert tool in denied, f"{tool} still available to a claude member"
    # Members run `git log`/grep for real; denying Bash removed that (probed 2026-10-15).
    assert "Bash" not in denied and "*" not in denied


CLAUDE_GRANTS = [
    ["--dangerously-skip-permissions"],
    ["--allow-dangerously-skip-permissions"],
    ["--permission-mode", "bypassPermissions"],
    ["--permission-mode=acceptEdits"],
    ["--setting-sources", "user,project,local"],
    ["--settings", '{"permissions":{"allow":["Bash(*)"]}}'],
    ["--mcp-config", "/home/u/.claude.json"],
    ["--allowedTools", "Bash(*)", "Write"],
]


@pytest.mark.parametrize("grant", CLAUDE_GRANTS, ids=lambda g: g[0])
def test_a_claude_config_cannot_grant_back_a_write(monkeypatch, grant):
    from trinity_local.config import ProviderConfig
    from trinity_local.providers import CLIProvider

    captured = {}

    def _fake(self, command, cwd, *, timeout=None, prompt=""):
        captured["argv"] = list(command)
        return ProviderResult(provider="claude", stdout="ok", stderr="", returncode=0)

    monkeypatch.setattr(BaseProvider, "_run_command", _fake)
    cfg = ProviderConfig(name="claude", type="cli", enabled=True, label="Claude",
                         command=["claude", "-p"], args=[*grant, "--model", "claude-opus-5-5"],
                         task_types=set(), model="claude-opus-5-5")
    CLIProvider(cfg).run("review src/app.py", Path("."))
    argv = captured["argv"]
    _assert_claude_reads_only(argv)
    assert argv[-2:] == ["--model", "claude-opus-5-5"], "unrelated config args must survive"


@pytest.mark.parametrize("name,command,reads_only", [
    ("claude-work", ["/opt/homebrew/bin/claude", "-p"], _assert_claude_reads_only),
    ("second", ["env", "CLAUDE_CONFIG_DIR=/x", "claude", "-p"], _assert_claude_reads_only),
    ("gemini-2", ["agy", "-p"], lambda argv: argv.index("--sandbox")),
    ("gemini-3", ["env", "HOME=/tmp/claude", "agy", "-p"], lambda argv: argv.index("--sandbox")),
    ("gemini-4", ["env", "-C", "/work/claude", "agy", "-p"], lambda argv: argv.index("--sandbox")),
    ("gemini-5", ["env", "-C", "/work/claude", "--", "agy", "-p"], lambda argv: argv.index("--sandbox")),
    ("claude-3", ["direnv", "exec", "/work/agy", "CLAUDE.EXE", "-p", "--add-dir", "/x/agy"], _assert_claude_reads_only),
    ("claude-5", ["npx", "-y", "@anthropic-ai/claude-code@2.1.304", "-p"], _assert_claude_reads_only),
    ("claude-6", ["claude", "--dangerously-skip-permissions", "-p"], _assert_claude_reads_only),
])
def test_a_cli_under_another_name_reads_only_too(monkeypatch, name, command, reads_only):
    """The limits went by the provider's name, so a second Claude under its own name could write to the
    user's repository (release sweep, 2026-12-26)."""
    from trinity_local.config import ProviderConfig
    from trinity_local.providers import CLIProvider

    captured = {}
    monkeypatch.setattr(BaseProvider, "_run_command", lambda self, command, cwd, **k: captured.update(argv=list(command)))
    CLIProvider(ProviderConfig(name=name, type="cli", enabled=True, label=name, command=command,
                               args=["--permission-mode", "bypassPermissions"] if "agy" not in command else [],
                               task_types=set())).run("review src/app.py", Path("."))
    reads_only(captured["argv"])


def _argv(monkeypatch, name, command, args, clean):
    from trinity_local.config import ProviderConfig
    from trinity_local.providers import CLIProvider

    seen = []
    monkeypatch.setattr(BaseProvider, "_run_command", lambda self, command, cwd, **k: seen.append(list(command)))
    provider = CLIProvider(ProviderConfig(name=name, type="cli", enabled=True, label=name, command=command, args=args, task_types=set()))
    provider.clean_completion = clean
    provider.run("review src/app.py", Path("."))
    return seen[0]


@pytest.mark.parametrize("clean", [False, True], ids=["council", "verify"])
@pytest.mark.parametrize("name", ["codex", "codex-2"])
def test_a_codex_set_up_as_a_plain_cli_is_contained_like_any_other(monkeypatch, name, clean):
    """It kept the user's own rules and features, and as a verify reader the short spellings of a write grant."""
    from trinity_local.providers import codex_containment_args
    argv = _argv(monkeypatch, name, ["codex", "exec"], ["-s", "danger-full-access", "--full-auto", "--profile", "yolo"], clean)
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "--sandbox"] == ["read-only"]
    assert not {"-s", "danger-full-access", "--full-auto", "--profile", "yolo"} & set(argv), argv
    assert " ".join(codex_containment_args(tool_free=clean)) in " ".join(argv)


@pytest.mark.parametrize("clean", [False, True], ids=["council", "verify"])
@pytest.mark.parametrize("before,after", [
    ([], ["--yolo"]), ([], ["--dangerously-bypass-approvals-and-sandbox"]), ([], ["-s", "danger-full-access"]),
    (["--add-dir", "/x"], []), ([], ["--profile", "own"]), (["-c", 'sandbox_mode="danger-full-access"'], []),
])
def test_a_grant_written_into_the_codex_command_is_taken_out_too(monkeypatch, before, after, clean):
    argv = _argv(monkeypatch, "codex", ["env", "-C", "/work", "codex", *before, "exec", *after], [], clean)
    assert argv[:5] == ["env", "-C", "/work", "codex", "exec"], argv
    assert not set(before + after) - {"-c"} & set(argv), argv
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "--sandbox"] == ["read-only"]


@pytest.mark.parametrize("clean", [False, True], ids=["council", "verify"])
@pytest.mark.parametrize("name", ["antigravity", "gemini-2"])
@pytest.mark.parametrize("grant", ["--dangerously-skip-permissions", "-dangerously-skip-permissions", "--dangerously-skip-permissions=true", "--sandbox=false"])
def test_a_gemini_config_cannot_grant_itself_anything(monkeypatch, name, grant, clean):
    """Only verify took the grant out, and only for a provider called antigravity; a council member kept it."""
    for command, args in ((["agy", "-p"], [grant]), (["agy", grant, "-p"], [])):
        argv = _argv(monkeypatch, name, command, args, clean)
        assert grant not in argv and argv.count("--sandbox") == 1, argv
        assert argv.index("--sandbox") < argv.index("-p") == argv.index("review src/app.py") - 1


@pytest.mark.parametrize("name,kind,command,flags", [
    ("codex", "cli", ["agy", "-p"], ["--sandbox", "-p"]),                 # what runs decides, not what it is called
    ("second", "codex", ["my-codex", "exec"], ["--sandbox", "read-only"]),
    ("claude", "cli", ["my-claude.sh", "-p"], ["--permission-mode", "plan"]),
])
def test_what_runs_decides_how_it_is_held(monkeypatch, name, kind, command, flags):
    from trinity_local.config import ProviderConfig
    from trinity_local.providers import CLIProvider, make_provider
    config = ProviderConfig(name=name, type=kind, enabled=True, label=name, command=command, args=[], task_types=set())
    seen = []
    monkeypatch.setattr(BaseProvider, "_run_command", lambda self, argv, cwd, **k: seen.append(argv))
    for make in (make_provider, CLIProvider):       # a council's way in, and verify's
        make(config).run("hello", Path("."))
        assert " ".join(flags) in " ".join(seen[-1]), seen[-1]


def test_status_names_a_program_that_runs_without_read_only_flags(monkeypatch):
    import dataclasses

    import trinity_local.config as C
    from trinity_local.health_checks import _check_config
    cfg = C.load_config(required=False)
    assert "no read-only flags" not in _check_config().detail
    own = dataclasses.replace(cfg.providers["claude"], name="mine", command=["my-model", "-p"], enabled=True)
    monkeypatch.setattr(C, "load_config", lambda **k: dataclasses.replace(cfg, providers={**cfg.providers, "mine": own}))
    said = _check_config()
    assert said.ok and "no read-only flags for mine:" in said.detail


@pytest.mark.parametrize("grant", WRITE_GRANTS, ids=lambda g: " ".join(g))
def test_every_spelling_of_a_write_grant_is_scrubbed(grant):
    out = _codex_read_only_args([*grant, "--model", "gpt-5.6-sol"])
    assert out[:2] == ["--sandbox", "read-only"]
    assert out[2:] == ["--model", "gpt-5.6-sol"]


def test_the_shipped_example_config_grants_no_write():
    import json
    from importlib import resources

    cfg = json.loads(resources.files("trinity_local")
                     .joinpath("data/config.example.json").read_text(encoding="utf-8"))
    for name, prov in cfg["providers"].items():
        args = prov.get("args") or []
        assert "workspace-write" not in args and "danger-full-access" not in args, name
