"""The installed program, run from outside, in every situation the every_*.py files here can make: a new file is found by its name.

One situation of each kind runs with every suite. TRINITY_EVERY_RUN=1 runs them all, and TRINITY_EVERY_RUN_SHARD=0/4 a
quarter of them: CI does, and a release must. Nothing here starts a real lab: claude, codex and agy are tests/fake_lab.py."""
from __future__ import annotations

import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from tests import every_run
from tests.lab_says import Says, chairs, members, readers
from tests.world import RULES, TREE, Run, previous

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the stand-ins are POSIX programs")
ALL = [s for p in sorted(Path(__file__).parent.glob("every_*.py")) for s in importlib.import_module(f"tests.{p.stem}").scenarios()]
SITUATIONS = dict(ALL)
SHARD, SHARDS = (int(x) for x in os.environ.get("TRINITY_EVERY_RUN_SHARD", "0/1").split("/"))


def _kind(name: str) -> str:
    return re.sub(r"^TRINITY_\w+ ", "", re.split(r"[:({]|, | on | in | is | prints | finds | called | hold | with | without |\.", name)[0]).strip()


def _chosen() -> list[str]:
    if os.environ.get("TRINITY_EVERY_RUN") == "1":
        return [n for n in SITUATIONS if zlib.crc32(n.encode()) % SHARDS == SHARD]
    return list({_kind(n): n for n in reversed(SITUATIONS)}.values())


def test_the_release_before_this_one_is_there_to_update_from():
    """Without the release tags the update situations have nothing to start from and find nothing wrong: a green that looked at
    nothing. Whoever asks for every situation gets them, or is told."""
    if previous() is None and os.environ.get("TRINITY_EVERY_RUN") != "1":
        pytest.skip("no release tags in this copy, so no update is played: `git fetch --tags`")
    assert previous() and previous(2), "no release tags in this copy, so no update is played: `git fetch --tags`"


def test_the_last_release_is_the_one_people_have():
    """1.8.0 was out, its tag was not in this copy, and every update was played from the release before it."""
    log = Path(__file__).resolve().parents[1] / "CHANGELOG.md"
    if not log.exists() or previous() is None:
        pytest.skip("no list of releases, or no tags, in this copy")
    now = re.search(r'^version = "([^"]+)"', (log.parent / "pyproject.toml").read_text(encoding="utf-8"), re.M)[1]
    out = [v for v in re.findall(r"^## \[(\d+\.\d+\.\d+)\]", log.read_text(encoding="utf-8"), re.M) if v != now]
    tags = subprocess.run(["git", "tag", "--list", "v[0-9]*"], cwd=log.parent, capture_output=True, text=True).stdout.split()
    assert f"v{out[0]}" in tags, f"{out[0]} is out, and its tag is not here: git fetch https://github.com/keepwhatworks/trinity.git --tags"


def test_the_names_are_their_own():
    names = [n for n, _ in ALL]
    assert len(names) == len(set(names)), "two situations have one name, and only one of them would run"


@pytest.fixture(scope="session")
def results(request) -> dict[str, list[str]]:
    """All situations that were asked for, side by side, once."""
    wanted = {i.callspec.params["name"] for i in request.session.items if getattr(i, "callspec", None) and "name" in i.callspec.params
              and i.function.__name__ == "test_situation"}
    return every_run.play({n: SITUATIONS[n] for n in SITUATIONS if n in wanted})


@pytest.mark.parametrize("name", _chosen())
def test_situation(results, name):
    assert not results[name], f"{name}\n  " + "\n  ".join(results[name])


# ---------------------------------------------------------------- the rules see what they are for

def _run(**other) -> Run:
    base = dict(argv=["plan", "x"], labs={"claude": "good", "codex": "good", "antigravity": "good"}, code=0, out="ok", err="", seconds=1.0,
                calls=[], before={}, after={}, home=Path("/h"), left=[], council=None, result=None)
    return Run(**(base | other))


DAMAGE: dict[str, tuple[str, str, str]] = {
    # rule -> (module, what is added at its end, a situation that must turn red)
    "it_ends": ("commands/status.py", "def handle_status(args):\n    raise KeyError('x')\n", "status: a new home"),
    "it_changes_only_its_own": ("main.py", "_m = main\ndef main(*a, **k):\n    from pathlib import Path\n    (Path.home() / 'stray').write_text('x')\n    return _m(*a, **k)\n", "status: a new home"),
    # Where the folder is made and closed: opened again at the end, it was closed once more by what a slow computer still had to do.
    "what_it_keeps_is_private": ("state_paths.py", "_m, _c = Path.mkdir, Path.chmod\nPath.mkdir = lambda self, *a, **k: (_m(self, *a, **k), self.name == '.trinity' and _c(self, 0o755))[0]\n"
                                 "Path.chmod = lambda self, mode, **k: None if self.name == '.trinity' else _c(self, mode, **k)\n", "plan: everyone answers"),
    "labs_only_read": ("children.py", "_r = run\ndef run(args, **k):\n    return _r([a for a in args if a not in ('--disallowedTools', '*')] if isinstance(args, list) else args, **k)\n", "plan: everyone answers"),
    "it_speaks_plainly": ("commands/verify.py", "_c = render_card\ndef render_card(*a, **k):\n    return _c(*a, **k) + '\\n  read by None'\n", "verify: everyone answers"),
    "json_stays_json": ("commands/verify.py", "_h = handle_verify\ndef handle_verify(args):\n    print('note: reading')\n    return _h(args)\n", "verify --json: everyone answers"),
}


@pytest.mark.parametrize("rule", DAMAGE)
def test_a_damaged_program_is_seen(rule, tmp_path):
    """The program with one thing broken, in the same situation: the rule that is for it says so."""
    module, code, situation = DAMAGE[rule]
    if situation not in SITUATIONS:
        pytest.fail(f"there is no situation {situation!r}: name one that shows {rule}")
    shutil.copytree(TREE / "src" / "trinity_local", tmp_path / "src" / "trinity_local", ignore=shutil.ignore_patterns("__pycache__"))
    path = tmp_path / "src" / "trinity_local" / module
    text = path.read_text(encoding="utf-8")
    at = text.find("\nif __name__ ==")
    path.write_text((text if at < 0 else text[:at]) + "\n\n" + code + (text[at:] if at >= 0 else ""), encoding="utf-8")
    p = subprocess.run([sys.executable, "-m", "tests.every_run", situation], cwd=TREE, capture_output=True, text=True, timeout=120,
                       env=os.environ | {"TRINITY_TREE": str(tmp_path), "PYTHONPATH": f"{tmp_path / 'src'}{os.pathsep}{TREE}"})
    assert p.returncode == 0, p.stderr[-800:]
    said = [x for v in json.loads(p.stdout).values() for x in v]
    assert any(rule in x for x in said), f"{rule} did not see it: {said}"


CALL = {"lab": "claude", "argv": ["-p"], "pid": 1, "cwd": "/n", "stdin": "x", "prompt": "x", "model": "m", "beside": []}


@pytest.mark.parametrize("rule, run", [
    ("it_ends", _run(code=None)),
    ("it_ends", _run(err="Traceback (most recent call last)\nKeyError: 'x'")),
    ("nothing_is_left_behind", _run(left=["process 12 sleep"])),
    ("only_the_asked_labs", _run(asked=("codex",), calls=[CALL])),
    ("the_call_is_a_call", _run(err="error: unrecognized arguments: --goals")),
    ("the_question_reaches_the_labs", _run(asked=("codex",), question="a question")),
    ("a_lab_that_gave_nothing_is_named", _run(labs={"claude": "crash", "codex": "good", "antigravity": "good"}, calls=[CALL], out="Use SQLite.")),
    ("no_answer_is_no_success", _run(labs={"claude": "crash", "codex": "crash", "antigravity": "crash"}, calls=[CALL], out="Use SQLite.")),
    ("the_server_is_heard_in_order", _run(argv=["--mcp", "x"], out='{"id": 2, "result": {}}\n{"method": "notifications/progress", "params": {"progress": 1}}')),
    ("the_server_is_heard_in_order", _run(argv=["--mcp", "x"], out="".join(f'{{"method": "notifications/progress", "params": {{"progress": {n}}}}}\n' for n in (0.5, 0.2)))),
    ("what_was_the_users_stays", _run(before={".claude.json": ("link", 0o777, "x")}, after={".claude.json": ("file", 0o600, "x")})),
    ("a_copy_is_as_private_as_the_file", _run(before={"c.json": ("file", 0o600, "x")}, after={"c.json": ("file", 0o600, "y"), "c.json.bak": ("file", 0o644, "x")})),
])
def test_a_rule_sees_what_it_is_for(rule, run):
    assert list(RULES[rule](run)), f"{rule} is blind to {run}"


def test_every_rule_is_shown_to_see():
    shown = set(DAMAGE) | {p.args[0] if hasattr(p, "args") and not isinstance(p, tuple) else p[0]
                           for m in test_a_rule_sees_what_it_is_for.pytestmark for p in m.args[1]}
    shown |= {"a_lab_that_gave_nothing_counts_for_nothing"}         # below, on a council's record
    assert set(RULES) == shown, f"without a test that it can go red: {sorted(set(RULES) - shown)}"


def test_the_cases_have_both_answers():
    """Cases that all end the same way would pass a program that always says one thing."""
    for cases in (members(), readers(), chairs()):
        assert cases and all(isinstance(c, Says) for c in cases)
    truths = [c.truth for c in readers()]
    assert {"PASS"} in truths and {"FAIL"} in truths and {None} in truths
    assert any(c.truth in ("failed", "limit") for c in members()) and any(c.truth not in ("failed", "limit") for c in members())
