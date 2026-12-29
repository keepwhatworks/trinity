"""A scratch copy of the user's tree, and running their test commands in it.

verify's differential check reruns the change's own tests with the change's source
reverted, in a copy so the user's tree is never touched. The copy has to behave like
the original for the tests to mean anything; every rule below exists because a
difference made a test read wrong (the environment-fidelity class):

- Only what git would carry: tracked files plus untracked ones git does not ignore.
  Copying the whole directory took 524 MB from this repo (internal/ 375 MB, other
  worktrees under .claude/), and would copy a project's target/ or data/ in full.
- Regular files, directories and symlinks only: a socket (Rails tmp/sockets/puma.sock)
  or FIFO made copytree raise and crashed the whole verify.
- The copy gets its own throwaway git repo (see _throwaway_repo).
- A test command that times out takes its whole process group with it: killing only
  the shell left `sleep`, a server, or a test runner writing into the copy while it
  was deleted.

"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

# Environments the copy leaves out; link_env_dirs links them back.
_ENV_DIRS = (".venv", "venv", "node_modules")
# Not code under test: caches and environments, when the tree is not a git checkout.
_IGNORE = shutil.ignore_patterns(".git", *_ENV_DIRS, "__pycache__",
                                 ".pytest_cache", ".mypy_cache", ".ruff_cache")
# Test files are where the evidence lives, not what is being checked.
_TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.[^/]+$|\.(spec|test)\.[^/]+$")
# A revert can leave a program that does not even load. A test run that dies of that did
# not NOTICE the behaviour; it never ran it (council_1cef1a962d6c9a28).
_INVALID = re.compile(r"SyntaxError|IndentationError|TabError|ERROR collecting|errors during collection"
                      r"|ImportError while importing")
# pytest's own words for a run without a test in it.
_RAN_NOTHING = re.compile(r"no tests ran|INTERNALERROR|Interrupted: |(?m:^(ERROR: )?usage: )"
                          r"|(?m:^(?!.*\b(?:passed|failed)\b).*\b\d+ (?:deselected|errors?)\b.* in \d+\.\d+s)")


# What `git rev-parse --local-env-vars` lists: they point git at a repository, whatever folder it runs in.
_GIT_LOCAL_ENV = ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
                  "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE",
                  "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX",
                  "GIT_SHALLOW_FILE", "GIT_COMMON_DIR", "GIT_INTERNAL_SUPER_PREFIX", "GIT_NAMESPACE")


def without_git_env(env: Mapping[str, str]) -> dict[str, Any]:
    """`env` without the variables that name a repository. Verify started from a git hook has them, and then
    `git add -A` in the scratch copy wrote the USER'S index (release sweep, 2026-12-26)."""
    return {k: v for k, v in env.items() if k not in _GIT_LOCAL_ENV}


def git(args: list[str], cwd: str | Path, *, input: str | None = None, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    """Run git in the repository `cwd` is in, whatever the caller's environment says. A missing git or a
    timeout is a failed run (returncode 1), never an exception. Any file name survives the round trip. It belongs
    to the run that started it (children.py): cancelling verify waited minutes for a `git add` of a large tree."""
    from . import children
    try:
        return children.run(["git", *args], cwd=str(cwd), input=input, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, encoding="utf-8", errors="surrogateescape", timeout=timeout,
                            env=without_git_env(os.environ))
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(["git", *args], 1, "", str(exc))


def _rebase(value: str, src: str, dst: str) -> str:
    return value.replace(src, dst) if src else value


def tree_spellings(cwd: str | Path) -> list[str]:
    """Every ABSOLUTE spelling of the tree's path, longest first, for rewriting commands
    and env onto a scratch copy. On macOS /var is a symlink to /private/var, so both the
    given and the resolved spelling occur (hq_123 run 1). A relative spelling is never
    rewritten: verify's CLI passes --cwd ".", and replacing "." rewrote every dot in a
    command (`.venv/bin/python`, `test_x.py`), so no test ran in the copy (found
    dogfooding the differential check, 2026-10-09). Relative paths resolve inside the copy
    on their own."""
    p = Path(cwd)
    return sorted({str(p.absolute()), str(p.resolve())}, key=len, reverse=True)


def run_shell(command: str, cwd: Path, env: dict[str, Any] | None, timeout: float) -> tuple[int | None, str]:
    """Run one shell command in its own process group. (returncode, combined output);
    returncode None means it timed out and the whole group was killed.

    `subprocess.run(shell=True, timeout=...)` kills only the shell: `true && sleep 7` with a
    1 s timeout left the sleep running, and in the scratch copy an orphaned test kept
    writing while the copy was deleted (coherence review 2026-10-15)."""
    from . import children
    try:
        done = children.run(command, shell=True, cwd=cwd,  # noqa: S604 -- the test command, as it was given
                            env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace", timeout=timeout)
        return done.returncode, done.stdout or ""
    except subprocess.TimeoutExpired as exc:
        out = exc.output or ""
        return None, out.decode("utf-8", "replace") if isinstance(out, bytes) else out


STARTS_ANOTHER = ("env", "nohup", "exec", "command", "time")              # and the program is the next word
_RUNS_ANOTHER = ("uv", "poetry", "pipenv", "pdm", "rye", "hatch")        # `uv run pytest`


# `;>` is two things, and starts another program; so does `&>`, for the shell that is /bin/sh on many Linux systems.
_REDIRECTS = (">", ">>", ">|", "<", "<<<", ">&", "<&")


def pytest_ran_nothing(command: str, rc: int | None, output: str) -> bool:
    """pytest exit 4 (usage error) or 5 (no tests collected): no test ran, so no result.

    Narrow on purpose (Codex's verify read: matching any `pytest` word let `sh -c 'exit 4' pytest` through). All three
    must hold: the command is ONE invocation whose program is pytest (`pytest ...`, `python -m pytest ...`, either after
    VAR=value or `uv run`) with no shell control operators; it exited 4 or 5; and for a 4, pytest itself printed "no tests
    ran", its usage message, or a line that begins with "ERROR: ", which is all a quiet one says of a file that is not
    there; or its words went elsewhere (`>/dev/null 2>&1`). A 5 needs no words: `pytest -k typo` prints only "12 deselected". Another program's 4 or 5, and pytest's 3
    (internal error), stay red."""
    if rc not in (4, 5) or rc == 4 and (output or "").strip() and not re.search(r"no tests ran|(?m:^(ERROR: |usage: ))", output or ""):
        return False
    lexer = shlex.shlex(command.strip(), posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.whitespace, lexer.commenters = True, " \t", ""
    try:
        words = list(lexer)
    except ValueError:
        return False
    # What another program can follow; `-k "a or b;c"` is one word, and `2>&1` starts nothing.
    if re.search(r"`|\$\(", command) or any("\n" in w or re.fullmatch(r"[();<>|&]+", w) and w not in _REDIRECTS for w in words):
        return False
    while words and (words[0] in STARTS_ANOTHER or re.match(r"[A-Za-z_]\w*=", words[0], re.ASCII)):
        words.pop(0)
    if len(words) > 2 and words[0] in _RUNS_ANOTHER and words[1] == "run":
        words = words[2:]
    prog = os.path.basename(words[0]) if words else ""
    return prog == "pytest" or prog.startswith("python") and words[1:3] == ["-m", "pytest"]


def classify(rc: int | None, out: str, command: str = "") -> str:
    """One run's outcome: 'green' | 'failed' (a test failed) | 'invalid' (the code did not load)
    | 'timeout'. pytest exits 1 when tests fail, 2 on an interrupt or collection error, 3/4 on an
    internal or usage error, 5 when it selected none. `make test` exits 2 for an ordinary failing test, so 2 to 5
    count as "ran nothing" only when the output says so. A shell's 126/127 ran nothing either."""
    if rc is None:
        return "timeout"
    if rc == 0:
        return "green"
    ran_nothing = rc in (126, 127) or (rc in (2, 3, 4, 5) and _RAN_NOTHING.search(out or "")) or pytest_ran_nothing(command, rc, out)
    return "invalid" if ran_nothing or _INVALID.search(out or "") else "failed"


def _run(commands: list[str], cwd: Path, env: dict[str, Any] | None, timeout: int) -> str:
    """The first non-green outcome of `commands`, else 'green' (see classify)."""
    for cmd in commands:
        status = classify(*run_shell(cmd, cwd, env, timeout), cmd)
        if status != "green":
            return status
    return "green"


def _apply(patch: Path, cwd: Path, reverse: bool) -> bool:
    return git(["apply", "--whitespace=nowarn", *(["-R"] if reverse else []), str(patch)], cwd).returncode == 0


def _source_objects(cwd: Path) -> Path | None:
    """The source checkout's object store, for a worktree too (its .git is a file pointing at
    the common dir)."""
    r = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd)
    objects = Path(r.stdout.strip()) / "objects" if r.returncode == 0 and r.stdout.strip() else None
    return objects if objects is not None and objects.is_dir() else None


def _source_tracked(cwd: Path) -> list[str]:
    """Paths the source repo tracks (NUL-separated, so any filename survives)."""
    r = git(["ls-files", "-z"], cwd)
    return [p for p in r.stdout.split("\0") if p] if r.returncode == 0 else []


def _git_visible(cwd: Path) -> list[str] | None:
    """Tracked files plus untracked files git does not ignore, or None outside a work tree."""
    # Compiled Python is no part of a change, and one made in the same second from a source of the same length is run in
    # place of that source once the copy has it reverted. `--exclude` leaves out only what is not tracked.
    r = git(["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--exclude=__pycache__/"], cwd)
    return sorted({p for p in r.stdout.split("\0") if p}) if r.returncode == 0 else None


def _copy_entry(src: Path, dst: Path) -> None:
    """Copy one entry git lists: a regular file, a symlink, or a directory (a submodule,
    copied whole). Anything else (socket, FIFO, device) is skipped."""
    try:
        mode = src.lstat().st_mode
    except OSError:
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if stat.S_ISLNK(mode):
        dst.symlink_to(os.readlink(src))
    elif stat.S_ISREG(mode):
        shutil.copy2(src, dst)
    elif stat.S_ISDIR(mode) and not dst.exists():
        shutil.copytree(src, dst, ignore=_skip_special(), symlinks=True)


def _throwaway_repo(work: Path, borrow: Path | None = None, tracked: list[str] | None = None) -> None:
    """Give the scratch copy its OWN one-commit git repo. Tests that call git (e.g.
    `git rev-parse HEAD`) need a repo, and the copy leaves out .git on purpose: linking
    it to the user's repo would let a test write to the user's index. hq_123 run 1 read
    37% of commits as red for exactly this reason.
    The snapshot commit passes git's auto-gc threshold on a large tree, and git then repacks in
    a detached background process still writing into .git when the copy is deleted ("Directory
    not empty" killed verify, 2026-10-10). The throwaway repo never runs maintenance.
    `borrow` is the source's object store, added as a read-only git alternate: a test that
    resolves a historic commit (a doc-cited SHA) ran red in a history-less copy, so verify's
    differential reported it 'not checked' (res_186). Git never writes into an alternate, and the
    copy keeps its own index and refs.
    `tracked` is the source's tracked paths: `add -A` honours .gitignore, so a file the source
    force-tracks would read untracked in the copy and a test asserting it is tracked would go red
    there. Those paths are force-added; ignored files the source does NOT track stay out."""
    own = _OWN_GIT
    if git([*own, "init", "-q"], work).returncode != 0:
        return                      # no git here: the copy still runs tests that do not call it
    if borrow is not None:
        (work / ".git" / "objects" / "info" / "alternates").write_text(f"{borrow}\n")
    git([*own, "add", "-A"], work, timeout=600)
    present = [p for p in (tracked or []) if (work / p).exists() or (work / p).is_symlink()]
    if present:
        # --literal-pathspecs: a tracked name like "*.txt" is a filename, not a glob that would
        # force-add ignored files the source never tracked.
        git([*own, "--literal-pathspecs", "add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul"], work,
            input="\0".join(present), timeout=600)
    git([*own, "commit", "-q", "--no-verify", "-m", "scratch snapshot"], work, timeout=600)


_OWN_GIT = ["-c", "user.name=trinity", "-c", "user.email=trinity@localhost",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
            "-c", "gc.auto=0", "-c", "maintenance.auto=false"]


class Copy:
    """A scratch copy of `src` that can be put back to its last saved state.

    What one run of the tests leaves behind (a flag file, a build, a commit) must not decide the next one: a test
    that creates a file and fails when it finds one was said to detect whatever change it was run on, because the
    control had made the file (release sweep, 2026-12-26). Outside git there is nothing to go back to, so the copy
    is made again and `redo`, what `save` was given, is applied to it."""

    def __init__(self, src: Path, work: Path) -> None:
        self.src, self.work = Path(src), Path(work)
        self._redo: list[Callable[[], object]] = []
        self._make()

    def _make(self) -> None:
        scratch_copy(self.src, self.work)
        link_env_dirs(self.src, self.work)
        self._head = self._git("rev-parse", "HEAD").stdout.strip() if (self.work / ".git").is_dir() else ""
        # Not in the snapshot and part of the copy all the same: the linked environments, a submodule's build.
        self._kept = [p for p in self._git("ls-files", "-o", "--directory", "-z").stdout.split("\0") if p] \
            if self._head else []

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        # A test can point the copy's repository at another folder, and `reset` and `clean` would follow it there.
        # Named on the command line: `-c core.worktree=` does not win over the repository's own setting.
        here = self.work.resolve()
        return git([*_OWN_GIT, f"--git-dir={here / '.git'}", f"--work-tree={here}", *args], self.work, timeout=600)

    def save(self, redo: Callable[[], object]) -> bool:
        """Make a change to the copy with `redo` and let `restore` come back to it. False when `redo` failed."""
        if not redo():
            return False
        self._redo.append(redo)
        if self._head:
            self._git("add", "-A", "--", ".", *(f":(exclude,literal){p.rstrip('/')}" for p in self._kept))
            # Committed, so a test that only asks whether the tree is clean sees a clean one.
            self._git("commit", "-q", "--no-verify", "--allow-empty", "-m", "scratch snapshot")
            self._head = self._git("rev-parse", "HEAD").stdout.strip()
        return True

    def restore(self) -> None:
        if self._head and self._git("reset", "-q", "--hard", self._head).returncode == 0:
            keep = [a for p in self._kept for a in ("-e", "/" + re.sub(r"([\\*?\[\]!# ])", r"\\\1", p.rstrip("/")))]
            if self._git("clean", "-ffdxq", *keep).returncode == 0:
                link_env_dirs(self.src, self.work)
                return
        shutil.rmtree(self.work, ignore_errors=True)
        self._make()
        for redo in self._redo:
            redo()


def _is_environment(path: Path) -> bool:
    """A folder someone called `venv` can hold the project's own files, and what a test writes through a link stays."""
    return path.exists() and (path.is_symlink() or path.name != "venv" or (path / "pyvenv.cfg").exists() or (path / "bin").is_dir())


def link_env_dirs(src: Path, work: Path) -> None:
    """Symlink into `work` the environments a scratch copy of `src` left out, so a
    command such as `.venv/bin/python` still runs in the copy. One already in `work`
    is kept."""
    for name in _ENV_DIRS:
        if _is_environment(src / name) and not (work / name).exists():
            (work / name).symlink_to((src / name).resolve())


def scratch_copy(cwd: Path, dest: Path) -> Path:
    """Copy the tree to `dest`. In a git work tree: the files git would carry (tracked, plus
    untracked and not ignored), and a throwaway repo of its own. Elsewhere: everything but
    caches, environments and non-regular files."""
    cwd = Path(cwd)
    visible = _git_visible(cwd)
    if visible is None:
        shutil.copytree(cwd, dest, ignore=_skip_special(), symlinks=True)
        return dest
    dest.mkdir(parents=True, exist_ok=True)
    tracked = _source_tracked(cwd)
    ours = {rel.split("/", 1)[0] for rel in tracked}
    envs = {name for name in _ENV_DIRS if _is_environment(cwd / name)}
    for rel in visible:         # an environment git does not ignore (`.venv/` in .gitignore is no word about a link) is linked, too
        if (top := rel.split("/", 1)[0]) not in envs or top in ours:     # one the project tracks files in cannot be a link
            _copy_entry(cwd / rel, dest / rel)
    _throwaway_repo(dest, _source_objects(cwd), tracked)
    return dest


def _skip_special() -> Callable[[str, list[str]], set[str]]:
    """copytree ignore: the fixed cache/env list plus anything that is not a regular file,
    directory or symlink (a socket made copytree raise and crashed verify)."""
    def ignore(directory: str, names: list[str]) -> set[str]:
        skip = set(_IGNORE(directory, names))
        for n in names:
            try:
                mode = os.lstat(os.path.join(directory, n)).st_mode
            except OSError:
                skip.add(n)
                continue
            if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
                skip.add(n)
        return skip
    return ignore
