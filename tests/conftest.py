"""Shared test fixtures for trinity-local."""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

# Tests never touch the real ~/.trinity (AGENTS.md; internal/rule-enforcement.md found nothing enforcing it,
# 2026-10-26). A run with no TRINITY_HOME, as public CI's and CONTRIBUTING's plain `pytest -q` are, gets a fresh
# temporary home, removed at the end; a run pointed at the real home stops before any test.
_SESSION_HOME: str | None = None
_SESSION_USER: str | None = None


def pytest_configure(config):
    global _SESSION_HOME, _SESSION_USER
    home = os.environ.get("TRINITY_HOME")
    if not home:
        _SESSION_HOME = tempfile.mkdtemp(prefix="trinity-test-home-")
        os.environ["TRINITY_HOME"] = _SESSION_HOME
    elif Path(home).expanduser().resolve() == (Path.home() / ".trinity").resolve():
        pytest.exit("TRINITY_HOME points at the real ~/.trinity; the suite runs only against an isolated home "
                    "(TRINITY_HOME=$(mktemp -d) pytest ...)", returncode=4)
    # Nor the rest of the user's home: 29 test files started the program with it, and a test "in an empty home" read all
    # of its transcripts for a minute (2026-12-27). The slow and the browser tests need the real programs' own files.
    if os.environ.get("TRINITY_SLOW") != "1" and not config.getoption("-m", default=""):
        _SESSION_USER = tempfile.mkdtemp(prefix="trinity-test-user-")
        os.environ["HOME"] = _SESSION_USER
    # Repositories made by tests are not the user's: without this they are signed with the user's own key, run the
    # user's hooks, and, when a commit hook starts the suite, are written into the repository being committed to.
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        os.environ.pop(name, None)
    os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
    # A shell starts `pytest ... &` with Ctrl-C ignored, every program started from here inherits that, and Trinity
    # leaves an ignored signal ignored: the tests that press Ctrl-C would wait for nothing.
    if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.default_int_handler)
    _snapshot_real_config()


def pytest_unconfigure(config):
    for made in filter(None, (_SESSION_HOME, _SESSION_USER)):
        shutil.rmtree(made, ignore_errors=True)


# THE USER'S OWN config.json (2026-11-08 incident). Mutation-testing the worktree config lookup, a mutant that
# removed the TRINITY_HOME isolation let config tests resolve the main checkout's real config.json, and
# `config --set` wrote it: Claude disabled and the default chair set to Codex in the founder's live config,
# so the next council ran without Claude. Two layers: under test the worktree lookup never resolves the
# real main checkout (_no_real_main_checkout), and the real files are snapshotted here, healed at the end,
# and a changed one fails the run, loudly, rather than healing silently.
_REAL_MAIN: Path | None = None
_REAL_CONFIG: dict[Path, bytes | None] = {}


def _real_config_files() -> list[Path]:
    from trinity_local import config as _cfg
    roots = [_cfg.project_root()]
    main = _cfg._main_checkout(roots[0])
    if main is not None:
        roots.append(main)
    return [r / n for r in roots for n in ("config.json", "config.json.bak")]


def _snapshot_real_config() -> None:
    global _REAL_MAIN
    from trinity_local import config as _cfg
    _REAL_MAIN = _cfg._main_checkout(_cfg.project_root())
    for p in _real_config_files():
        _REAL_CONFIG[p] = p.read_bytes() if p.exists() else None


def heal_real_config(snapshot: dict[Path, bytes | None]) -> list[Path]:
    """Put every snapshotted file back as it was (a file that did not exist is removed). Returns the changed."""
    changed = []
    for p, before in snapshot.items():
        now = p.read_bytes() if p.exists() else None
        if now == before:
            continue
        changed.append(p)
        if before is None:
            p.unlink(missing_ok=True)
        else:
            p.write_bytes(before)
    return changed


def pytest_sessionfinish(session, exitstatus):
    changed = heal_real_config(_REAL_CONFIG)
    if changed:
        sys.stderr.write("\nA TEST WROTE THE USER'S REAL CONFIG (restored): "
                         + ", ".join(str(p) for p in changed) + "\n")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(autouse=True)
def _no_real_main_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Under test the worktree lookup never returns the real main checkout; fake layouts under tmp still
    resolve. The unguarded function stays reachable as `_main_checkout.__wrapped__`."""
    from trinity_local import config as _cfg
    real = _cfg._main_checkout

    def guarded(root):
        found = real(root)
        if found is not None and _REAL_MAIN is not None and found.resolve() == _REAL_MAIN.resolve():
            return None
        return found
    guarded.__wrapped__ = real
    monkeypatch.setattr(_cfg, "_main_checkout", guarded)


def pytest_collection_modifyitems(config, items):
    """Two-tier test split (gstack pattern, 2026-05-27).

    Tests marked ``@pytest.mark.slow`` are skipped by default so
    ``pytest -q`` stays under a minute. Run the slow shard explicitly:

      TRINITY_SLOW=1 pytest -q       # run everything
      pytest -m slow                  # run only the slow shard
      pytest -m "not slow"            # explicit fast-only

    Without the env or an explicit ``-m`` selector, slow tests are
    deselected at collection time — same behavior as gstack's
    ``EVALS=1`` gate. Treats retries as a non-determinism budget,
    not cover for real bugs (see gstack pattern #7 in the audit).
    """
    if os.environ.get("TRINITY_SLOW") == "1":
        return
    selected_marker = config.getoption("-m", default="") or ""
    if selected_marker:
        return
    skip_slow = pytest.mark.skip(
        reason="slow test (browser or provider subprocess). "
        "Run with TRINITY_SLOW=1 or `pytest -m slow`."
    )
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip_slow)


_REPO_ROOT = Path(__file__).resolve().parents[1]

# The public export (internal/export_public_repo.py) drops internal/, CLAUDE.md and .claude/. A test that reads
# them is marked private_only; a file of nothing else goes on the export's EXCLUDE_TESTS instead. Public CI sat
# red from 2026-10-16 on 20 files that read them unguarded (2026-10-26).
PRIVATE_TREE = (_REPO_ROOT / "internal").is_dir()
private_only = pytest.mark.skipif(not PRIVATE_TREE, reason="reads the private tree (internal/, CLAUDE.md, .claude/), "
                                                           "which the public export drops")


# No test starts a real provider: each call spends the user's subscription and sends a prompt out. A test that means to
# fake one can miss (2026-12-22: a reloaded module left the fake on a dead class, and one test ran real councils for six
# minutes), so the refusal sits where the program starts. A fake CLI in a temporary directory is fine, and so are the
# subcommands that only report. A test marked slow may start one; those run only when asked for by name.
_PROVIDER_PROGRAMS = {"claude", "codex", "agy", "gemini"}
_REPORT_ONLY = {"--version", "--help", "features", "mcp"}
_real_popen_init = subprocess.Popen.__init__
_refused: list[str] = []
_provider_allowed = False


def real_provider(args: Any, env: dict[str, str] | None = None) -> str | None:
    """The installed provider program `args` would start, or None."""
    argv = [str(a) for a in args] if isinstance(args, (list, tuple)) else str(args).split()
    if not argv or Path(argv[0]).name not in _PROVIDER_PROGRAMS or (len(argv) > 1 and argv[1] in _REPORT_ONLY):
        return None
    exe = shutil.which(argv[0], path=(env if env is not None else os.environ).get("PATH"))
    # Resolved, so a link in a temporary directory to the installed program still counts as the installed program.
    if exe is None or Path(tempfile.gettempdir()).resolve() in Path(exe).resolve().parents:
        return None
    return exe


def _guarded_popen_init(self, args, *rest, **kwargs):
    exe = None if _provider_allowed else real_provider(args, kwargs.get("env"))
    if exe:
        _refused.append(exe)
        raise RuntimeError(f"a test tried to start the real {exe}")
    return _real_popen_init(self, args, *rest, **kwargs)


subprocess.Popen.__init__ = _guarded_popen_init


@pytest.fixture(autouse=True)
def _no_real_provider(request):
    """Fail the test that tried, even when the code under test turned the refusal into a failed member."""
    global _provider_allowed
    _provider_allowed = request.node.get_closest_marker("slow") is not None
    _refused.clear()
    yield
    _provider_allowed = False
    if _refused:
        pytest.fail(f"this test tried to start a real provider: {sorted(set(_refused))}")


@pytest.fixture(autouse=True)
def _no_real_model_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """What agy serves changes from day to day (2026-12-27: all of Gemini 3.8 gone), and no test may change with it."""
    monkeypatch.setattr("trinity_local.setup_check.agy_listed_models", lambda timeout=0: [])


@pytest.fixture(autouse=True)
def _no_real_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    """A shell that exported the GA4 pair for a release build must not turn every test council
    into a real event. Tests that exercise sending set their own credentials or stub the send."""
    monkeypatch.delenv("TRINITY_GA4_MEASUREMENT_ID", raising=False)
    monkeypatch.delenv("TRINITY_GA4_API_SECRET", raising=False)


@pytest.fixture(autouse=True)
def _no_background_transcript_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """A council or a tool call starts the daily transcript pass, which would read this machine's own history."""
    monkeypatch.setenv("TRINITY_AUTOSCAN_DISABLED", "1")


@pytest.fixture(scope="module")
def render_docs_module():
    """scripts/render_docs.py imported as a module, without making scripts/ a package."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    try:
        import render_docs  # type: ignore[import-not-found]

        return render_docs
    finally:
        sys.path.pop(0)


@pytest.fixture
def tmp_state_dir(tmp_path: Path) -> Path:
    """Create a temporary state directory mimicking trinity-local's ~/.trinity/ layout."""
    state = tmp_path / "trinity_home"
    for sub in [
        "prompt_bundles", "council_outcomes", "portal_pages", "review_pages",
    ]:
        (state / sub).mkdir(parents=True)
    return state


@pytest.fixture
def patch_trinity_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Patch TRINITY_HOME env var so all state goes to temp."""
    home = tmp_path / "trinity_home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("TRINITY_HOME", str(home))
    return home


def write_prompt_node(
    home: Path, prompt_id: str, text: str, *, provider: str = "claude"
) -> None:
    """Seed the real REJECTION transcript shape into the prompts index: a QUESTION
    turn (turn 0) followed by the REACTION turn ``prompt_id`` points at (turn 1),
    in one transcript.

    A rejection is [question] → [model answer] → [user reaction]. The lens
    extraction stores ``prompt_id`` = the REACTION node; the eval PROMPT is the
    prior user turn (the question, #316). So ``text`` goes on turn 0 — keeping
    ``item.prompt == text`` for callers — and turn 1 holds the reaction node that
    ``prompt_id`` resolves to (its text is irrelevant to the recovered prompt; it
    carries the provider attribution).

    Unifies the two byte-divergent copies that used to live in
    ``test_evals_builder.py`` and ``test_output_shape_smoke.py`` — the divergence
    that bit the #316 eval-unification work (the smoke copy lacked the
    ``provider`` kwarg). Module-level so both import it as
    ``from tests.conftest import write_prompt_node``.
    """
    from trinity_local.memory.schemas import PromptNode
    from trinity_local.memory.store import upsert_prompt_node

    tid = f"t_{prompt_id}"

    def _node(node_id: str, turn_index: int, node_text: str) -> PromptNode:
        return PromptNode(
            id=node_id,
            transcript_id=tid,
            provider=provider,
            source_path=f"/fake/{provider}.json",
            turn_index=turn_index,
            text=node_text,
            embedding=None,
            created_at="2026-05-01T10:00:00",
            timestamp="2026-05-01T10:00:00",
            preceding_assistant_text="",
            following_assistant_text="",
            themes=[],
        )

    upsert_prompt_node(_node(f"{prompt_id}__q", 0, text))  # turn 0 — the QUESTION
    upsert_prompt_node(  # turn 1 — the REACTION node prompt_id points at
        _node(prompt_id, 1, f"[reaction turn for {prompt_id}]")
    )


# ---------------------------------------------------------------------------
# Gemini CLI session fixtures
# ---------------------------------------------------------------------------

GEMINI_SESSION_MINIMAL: dict[str, Any] = {
    "sessionId": "gemini-test-001",
    "kind": "INTERACTIVE",
    "startTime": "2026-04-01T12:00:00Z",
    "lastUpdated": "2026-04-01T12:05:00Z",
    "messages": [
        {"type": "user", "content": "Explain Python generators", "timestamp": "2026-04-01T12:00:01Z"},
        {
            "type": "gemini",
            "content": "A generator is a special type of iterator...",
            "model": "gemini-2.5-pro",
            "timestamp": "2026-04-01T12:00:02Z",
            "tokens": {"input": 8, "output": 120},
        },
    ],
}

GEMINI_SESSION_WITH_TOOLS: dict[str, Any] = {
    "sessionId": "gemini-test-002",
    "kind": "INTERACTIVE",
    "startTime": "2026-04-01T13:00:00Z",
    "lastUpdated": "2026-04-01T13:10:00Z",
    "messages": [
        {"type": "user", "content": "List files in /tmp", "timestamp": "2026-04-01T13:00:01Z"},
        {
            "type": "gemini",
            "content": "Let me list the files for you.",
            "model": "gemini-2.5-flash",
            "timestamp": "2026-04-01T13:00:02Z",
            "toolCalls": [
                {"id": "tc1", "name": "list_directory", "args": {"path": "/tmp"}, "result": ["/tmp/foo"]},
            ],
        },
        {"type": "user", "content": "Thanks", "timestamp": "2026-04-01T13:00:03Z"},
        {
            "type": "gemini",
            "content": "You're welcome!",
            "model": "gemini-2.5-flash",
            "timestamp": "2026-04-01T13:00:04Z",
        },
    ],
}


@pytest.fixture
def gemini_session_file(tmp_path: Path) -> Path:
    """Write a minimal Gemini CLI session JSON file."""
    path = tmp_path / "session-gemini-001.json"
    path.write_text(json.dumps(GEMINI_SESSION_MINIMAL), encoding="utf-8")
    return path


@pytest.fixture
def gemini_session_dir(tmp_path: Path) -> Path:
    """Set up a Gemini CLI session directory tree."""
    project = tmp_path / "my-project" / "chats"
    project.mkdir(parents=True)
    (project / "session-001.json").write_text(
        json.dumps(GEMINI_SESSION_MINIMAL), encoding="utf-8"
    )
    (project / "session-002.json").write_text(
        json.dumps(GEMINI_SESSION_WITH_TOOLS), encoding="utf-8"
    )
    return tmp_path


# ---------------------------------------------------------------------------
# Claude Code session fixtures
# ---------------------------------------------------------------------------

CLAUDE_SESSION_LINES: list[dict[str, Any]] = [
    {
        "type": "user",
        "timestamp": "2026-04-02T10:00:00Z",
        "cwd": "/Users/test/project",
        "version": "1.0.30",
        "gitBranch": "main",
        "permissionMode": "auto",
        "message": {"content": "Fix the authentication bug"},
    },
    {
        "type": "assistant",
        "timestamp": "2026-04-02T10:00:05Z",
        "message": {
            "model": "claude-sonnet-4-20250514",
            "content": [
                {"type": "text", "text": "I'll fix the authentication bug."},
                {"type": "tool_use", "id": "tu1", "name": "write_file", "input": {"path": "auth.py", "content": "fixed"}},
            ],
            "usage": {
                "input_tokens": 150,
                "output_tokens": 80,
                "cache_read_input_tokens": 50,
                "cache_creation_input_tokens": 0,
            },
        },
    },
    {
        "type": "assistant",
        "timestamp": "2026-04-02T10:00:10Z",
        "message": {
            "model": "claude-sonnet-4-20250514",
            "content": "The authentication bug has been fixed.",
            "usage": {"input_tokens": 200, "output_tokens": 30},
        },
    },
]


@pytest.fixture
def claude_session_file(tmp_path: Path) -> Path:
    """Write a minimal Claude Code JSONL session file."""
    path = tmp_path / "test-session-123.jsonl"
    with path.open("w", encoding="utf-8") as f:
        for entry in CLAUDE_SESSION_LINES:
            f.write(json.dumps(entry) + "\n")
    return path


# ---------------------------------------------------------------------------
# Codex session fixtures
# ---------------------------------------------------------------------------

CODEX_SESSION_LINES: list[dict[str, Any]] = [
    {
        "type": "session_meta",
        "timestamp": "2026-04-03T14:00:00Z",
        "payload": {
            "id": "codex-session-001",
            "cwd": "/Users/test/codex-project",
            "cli_version": "0.3.2",
            "model_provider": "openai",
        },
    },
    {
        "type": "turn_context",
        "timestamp": "2026-04-03T14:00:01Z",
        "payload": {"model": "o3"},
    },
    {
        "type": "response_item",
        "timestamp": "2026-04-03T14:00:02Z",
        "payload": {
            "type": "message",
            "role": "user",
            "content": "Write a test for the auth module",
        },
    },
    {
        "type": "response_item",
        "timestamp": "2026-04-03T14:00:05Z",
        "payload": {
            "type": "message",
            "role": "assistant",
            "content": "Here's a test for the auth module...",
        },
    },
    {
        "type": "response_item",
        "timestamp": "2026-04-03T14:00:06Z",
        "payload": {
            "type": "function_call",
            "call_id": "fc1",
            "name": "write_file",
            "arguments": '{"path": "test_auth.py", "content": "def test_login(): pass"}',
        },
    },
]


@pytest.fixture
def codex_session_file(tmp_path: Path) -> Path:
    """Write a minimal Codex JSONL session file."""
    path = tmp_path / "rollout-codex-001.jsonl"
    with path.open("w", encoding="utf-8") as f:
        for entry in CODEX_SESSION_LINES:
            f.write(json.dumps(entry) + "\n")
    return path


# ---------------------------------------------------------------------------
# Cowork session fixtures
# ---------------------------------------------------------------------------

COWORK_META: dict[str, Any] = {
    "sessionId": "cowork-session-001",
    "model": "claude-sonnet-4-20250514",
    "cwd": "/Users/test/cowork-project",
    "title": "Research quantum computing",
    "hostLoopMode": "agent",
    "processName": "Claude Desktop",
    "slashCommands": ["/code", "/search"],
    "remoteMcpServersConfig": [{"name": "puppeteer"}],
}

COWORK_AUDIT_LINES: list[dict[str, Any]] = [
    {
        "type": "user",
        "timestamp": "2026-04-04T09:00:00Z",
        "message": {"content": "Research quantum computing basics"},
    },
    {
        "type": "assistant",
        "timestamp": "2026-04-04T09:00:10Z",
        "message": {
            "model": "claude-sonnet-4-20250514",
            "content": "Quantum computing uses qubits...",
            "usage": {"input_tokens": 50, "output_tokens": 200},
        },
    },
]


@pytest.fixture
def cowork_session_dir(tmp_path: Path) -> Path:
    """Create a cowork session with metadata JSON and audit JSONL."""
    meta_path = tmp_path / "local_cowork-session-001.json"
    meta_path.write_text(json.dumps(COWORK_META), encoding="utf-8")
    session_dir = tmp_path / "local_cowork-session-001"
    session_dir.mkdir()
    audit_path = session_dir / "audit.jsonl"
    with audit_path.open("w", encoding="utf-8") as f:
        for entry in COWORK_AUDIT_LINES:
            f.write(json.dumps(entry) + "\n")
    return meta_path


@pytest.fixture(autouse=True)
def _nothing_remembered_from_another_test():
    """A usage limit and a `--config` are remembered for the life of the process."""
    from trinity_local import config, provider_quota
    provider_quota.clear()
    config.choose_config(None)
    yield
    provider_quota.clear()
    config.choose_config(None)


@pytest.fixture(autouse=True)
def _no_run_stays_stopped():
    """A test that stops a run stops its whole process (children.stop_all): later tests start programs again."""
    yield
    from trinity_local import children
    for group in list(children._GROUPS):
        group.stopped = False
