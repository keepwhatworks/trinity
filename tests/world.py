"""A throwaway computer with three fake labs, and the rules every run of Trinity keeps on it.

No rule here was written for one bug. Each says what is true of ANY run: a program that only looks changes nothing,
a lab that gave no answer is named and never counted, a printed command works. `World.run` and `World.mcp` run the
real program in its own process and return a `Run`; `broken(run)` is the list of rules it broke. A new command, tool
or setting is covered as soon as a scenario in tests/test_every_run.py runs it, and that file takes its lists from
the program itself.

TRINITY_TREE=<checkout> runs the same scenarios on another checkout: that is how the rules are scored on past bugs."""
from __future__ import annotations

import atexit
import functools
import hashlib
import json
import os
import pty
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import termios
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

from tests.fake_lab import ANSWERS, CHAIR, gave_none
from tests.lab_says import Says

HERE = Path(__file__).resolve().parent
REAL_PLACES = ("/opt/homebrew/bin", "/usr/local/bin")
TREE = Path(os.environ.get("TRINITY_TREE") or HERE.parent)
PROGRAM = {"claude": "claude", "codex": "codex", "antigravity": "agy"}       # the lab's slug -> its program
LABS = tuple(PROGRAM)
SHOWN = {"claude": ("claude", "anthropic"), "codex": ("codex", "gpt", "openai"),
         "antigravity": ("antigravity", "gemini", "agy", "google")}
DEADLINE = 45.0


def listed(columns: str) -> list[str]:
    """What runs on this computer, a line each, to its end: without a terminal Linux cuts a line at 80 letters, and a program
    known by a word further on was not seen."""
    return subprocess.run(["ps", "-axww", "-o", columns], capture_output=True, text=True, check=True).stdout.splitlines()


def patience(seconds: float) -> float:
    """How long to wait for what takes `seconds` at most: longer when the computer has more to do than it can, so that
    a busy one is not taken for a program that hangs."""
    return seconds * max(1.0, os.getloadavg()[0] / (os.cpu_count() or 1))

# What a command may change, relative to the home folder. A command that is not here may change nothing but its
# own usage count, so a new one that writes has to be put here, where a reader sees it.
OWN = (".trinity/",)
AGENTS = (".claude.json", ".claude/skills/trinity/", ".gemini/", ".codex/", ".cursor/", ".claude/settings.json",
          ".claude/agents/", ".claude/CLAUDE.md", ".agents/", ".zshrc", ".bashrc", ".local/bin/trinity", "Desktop/")
COUNTED = (".trinity/analytics/", ".trinity/SCHEMA_VERSION")
MAY_CHANGE: dict[str, tuple[str, ...]] = {
    "plan": OWN, "council": OWN, "council-launch": OWN, "lens": OWN, "lens-build": OWN, "verify": OWN + ("my project/.git/trinity-guards-token",),
    "config": OWN, "ingest-recent": OWN, "import-export": OWN, "export": OWN + ("my project/trinity-lens-export",), "telemetry-enable": OWN, "telemetry-disable": OWN,
    "telemetry-reset-id": OWN, "install": OWN + AGENTS, "install-mcp": OWN + AGENTS, "install-skill": OWN + AGENTS, "install-reflex": OWN + AGENTS,
    "install-agent": OWN + AGENTS, "install-launcher": OWN + AGENTS, "install-hooks": OWN + AGENTS,
    "uninstall": OWN + AGENTS, "update": OWN, "--mcp": OWN,
}
ONLY_LOOKS = ("--check", "--help", "--dry-run")
# Why a lab gave no answer, in words a person can act on.
REASON = {"limit-err": r"limit|quota", "limit-out": r"limit|quota", "limit-reply": r"limit|quota", "signed-out": r"sign|log(ged)? ?in",
          "hang": r"tim(ed|e) ?out|seconds|took", "crash": r"connection refused", "partial": r"stream ended",
          "empty": r"empty|no answer|nothing|blank", "other-model": r"gpt-3-other", "envelope-error": r"overload|unavailable|529|503"}


@dataclass
class Run:
    """One run of the program, with everything it did."""
    argv: list[str]
    labs: dict[str, str]
    code: int | None                    # None: still running at the deadline
    out: str
    err: str
    seconds: float
    calls: list[dict]
    before: dict[str, tuple]
    after: dict[str, tuple]
    home: Path
    asked: tuple[str, ...] | None = None        # the labs that may be called; None: any
    left: list[str] = field(default_factory=list)
    council: dict | None = None         # the record a council wrote
    result: dict | None = None          # what an MCP tool returned
    question: str = ""

    @property
    def verb(self) -> str:
        if self.argv[:1] == ["--mcp"]:
            return "--mcp"
        argv = self.argv[2:] if self.argv[:1] == ["--config"] else self.argv
        return next((a for a in argv if not a.startswith("-")), "")

    @property
    def told(self) -> dict:
        """The object an MCP tool or `--json` returned; empty when it returned none."""
        try:
            told = self.result["told"] if self.result else json.loads(self.out)
        except ValueError:
            return {}
        return told if isinstance(told, dict) else {}

    @property
    def said(self) -> str:
        return self.out + "\n" + self.err

    @property
    def changed(self) -> list[str]:
        return sorted(k for k in self.before.keys() | self.after.keys() if self.before.get(k) != self.after.get(k))


@functools.cache
def installed(tree: Path = TREE) -> Path:
    """A copy of the program where an installed one lies, outside any checkout.

    Run from a checkout, Trinity reads and writes THAT checkout's config.json, and from a git worktree its main
    checkout's. On 2026-12-27 the first version of this file ran the tree itself: `config --set` in a throwaway home
    switched Claude, Codex and Gemini off in the developer's real settings."""
    lib = Path(tempfile.mkdtemp(prefix="trinity-installed-")).resolve() / "lib" / "site-packages"
    atexit.register(shutil.rmtree, lib.parent.parent, True)
    shutil.copytree(tree / "src" / "trinity_local", lib / "trinity_local", ignore=shutil.ignore_patterns("__pycache__"))
    # It also looks for programs in the places Homebrew uses. A computer without Codex must not find the real one there.
    for path in (lib / "trinity_local").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for place in REAL_PLACES:
            text = text.replace(f'"{place}"', f'"/nowhere{place}"')
        # Python's own way to a browser starts programs by their full path: it would open a page on this machine.
        text = text.replace("webbrowser.open(", "(lambda _uri: False)(")
        # Usage events go to a listener of the test's, or nowhere.
        text = re.sub(r"^GA4_ENDPOINT = .*$", 'GA4_ENDPOINT = os.environ.get("WORLD_LISTENS", "http://127.0.0.1:9")', text, flags=re.M)
        path.write_text(text, encoding="utf-8")
    return lib


@functools.cache
def previous(back: int = 1) -> Path | None:
    """The program of the last release before this one, or of one further `back`, from its tag. None where the tags are
    not there."""
    def git(*argv: str) -> bytes:
        return subprocess.run(["git", "-C", str(HERE.parent), *argv], capture_output=True, check=True).stdout
    now = re.search(r'^version = "([^"]+)"', (HERE.parent / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    try:
        tags = [t for t in git("tag", "--sort=-v:refname", "--list", "v[0-9]*").decode().split() if now and t != f"v{now[1]}" and "-" not in t]
        packed = git("archive", tags[back - 1], "src/trinity_local")
    except (OSError, subprocess.CalledProcessError, IndexError):
        return None
    tree = Path(tempfile.mkdtemp(prefix="trinity-previous-")).resolve()
    atexit.register(shutil.rmtree, tree, True)
    subprocess.run(["tar", "-x", "-C", str(tree)], input=packed, check=True)
    return installed(tree)


class World:
    """One throwaway computer. Its folder name holds a space and an apostrophe, as real ones do."""

    def __init__(self, root: Path, *, env: dict[str, str] | None = None, **labs: str):
        self.root = root.resolve() / "Ana's Mac"
        self.home, self.fakes, self.tmp = self.root / "home", self.root / "labs", self.root / "tmp"
        self.project = self.home / "my project"
        self.trinity = self.home / ".trinity"
        for d in (self.home / ".local" / "bin", self.fakes, self.tmp, self.project, self.home / ".claude",
                  self.home / ".codex", self.home / ".gemini" / "antigravity-cli", self.home / ".cursor"):
            d.mkdir(parents=True)
        source = (HERE / "fake_lab.py").read_text(encoding="utf-8").split("\n", 1)[1]
        own = "import sys\nfrom trinity_local.main import main\nsys.exit(main())\n"          # as `uv tool install` puts it there
        for program, text in {**dict.fromkeys(PROGRAM.values(), source), "trinity-local": own}.items():
            p = self.home / ".local" / "bin" / program
            p.write_text(f"#!{sys.executable}\n{text}", encoding="utf-8")
            p.chmod(0o755)
        self.write(".claude.json", json.dumps({"oauthAccount": {"id": "x"}, "theme": "dark", "mcpServers": {
            "mine": {"command": "my-server", "args": []}}}, indent=4))
        self.write(".codex/auth.json", '{"tokens": "x"}')
        self.write(".codex/config.toml", '# my notes\nmodel = "gpt-6.3-astra"\n\n[mcp_servers.mine]\ncommand = "my-server"\n')
        self.write(".gemini/antigravity-cli/antigravity-oauth-token", "x")
        self.write(".gemini/settings.json", '{"theme": "Default", "mcpServers": {"mine": {"command": "my-server"}}}')
        for p in (".claude.json", ".codex/auth.json", ".codex/config.toml"):        # as these programs leave them
            (self.home / p).chmod(0o600)
        from trinity_local.providers import CODEX_OFF_FEATURES, CODEX_TOOL_FREE_FEATURES
        (self.fakes / "codex_features.txt").write_text(
            "".join(f"{f} stable true\n" for f in CODEX_OFF_FEATURES + CODEX_TOOL_FREE_FEATURES))
        self.labs = {"claude": "good", "codex": "good", "antigravity": "good"}
        self.set(**labs)
        self.env = {"HOME": str(self.home), "PATH": f"{self.home / '.local' / 'bin'}:/usr/bin:/bin",
                    "PYTHONPATH": str(installed()), "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(self.tmp),
                    "FAKE_LABS": str(self.fakes), "LANG": "en_US.UTF-8", "GIT_CONFIG_GLOBAL": os.devnull,
                    **(env or {})}
        if env and env.get("TRINITY_HOME"):
            self.trinity = Path(env["TRINITY_HOME"])
        _stays_inside(self)

    def machine(self, **labs: str) -> "World":
        """What this computer has of each lab: ready, missing, signed-out, off (switched off) or unlisted (not in config.json)."""
        if any(s in ("off", "unlisted") for s in labs.values()):
            self.run("config", "--init")
            config = json.loads((self.trinity / "config.json").read_text())
            for lab, s in labs.items():
                if s == "off":
                    config["providers"][lab]["enabled"] = False
                elif s == "unlisted":
                    del config["providers"][lab]
            (self.trinity / "config.json").write_text(json.dumps(config))
        for lab, s in labs.items():
            if s == "missing":
                (self.home / ".local" / "bin" / PROGRAM[lab]).unlink()
            elif s == "signed-out":
                self.set(**{lab: "signed-out"})
                if lab == "claude":
                    (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {}}))
                else:
                    (self.home / {"codex": ".codex/auth.json", "antigravity": ".gemini/antigravity-cli/antigravity-oauth-token"}[lab]).unlink()
        return self

    def write(self, name: str, text: str | bytes) -> Path:
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return path

    def set(self, **labs: str) -> "World":
        self.labs |= labs
        for lab, how in self.labs.items():
            (self.fakes / f"{PROGRAM[lab]}.txt").write_text(how)
        return self

    def says(self, chair: bool = False, **cases: Says) -> "World":
        """Each lab prints exactly this. `chair`: only when it is asked to chair."""
        for lab, case in cases.items():
            (self.fakes / f"{PROGRAM[lab]}{'.chair' if chair else ''}.json").write_text(
                json.dumps({"out": case.out, "err": case.err, "code": case.code or 0, "raw": '"type": "result"' in case.out}))
            if not chair:
                self.set(**{lab: "says stays" if case.code is None else "says"})
        return self

    def history(self, prompts: list[str], answer: str = "I would do it the other way round.") -> None:
        """Conversations of each lab's own program, as they write them on disk."""
        def claude(i: int, role: str, text: str) -> str:
            return json.dumps({"type": role, "sessionId": "s1", "uuid": f"u{i}", "cwd": str(self.project),
                               "timestamp": f"2026-06-01T10:{i // 60:02d}:{i % 60:02d}Z", "message": {
                                   "role": role, "model": "claude-opus-5-5",
                                   "content": text if role == "user" else [{"type": "text", "text": text}]}})

        def codex(i: int, role: str, text: str) -> str:
            return json.dumps({"timestamp": f"2026-06-02T10:{i // 60:02d}:{i % 60:02d}Z", "type": "response_item",
                               "payload": {"type": "message", "role": role, "content": [
                                   {"type": "input_text" if role == "user" else "output_text", "text": text}]}})
        half = len(prompts) // 2
        rows = [claude(2 * i + j, role, text) for i, p in enumerate(prompts[:half])
                for j, (role, text) in enumerate((("user", p), ("assistant", answer)))]
        self.write(".claude/projects/-my-project/s1.jsonl", "\n".join(rows) + "\n")
        rows = [json.dumps({"timestamp": "2026-06-02T10:00:00Z", "type": "session_meta", "payload": {
            "id": "c1", "cwd": str(self.project), "originator": "codex_cli_rs"}})]
        rows += [codex(2 * i + j, role, text) for i, p in enumerate(prompts[half:])
                 for j, (role, text) in enumerate((("user", p), ("assistant", answer)))]
        self.write(".codex/sessions/2026/06/02/rollout-2026-06-02T10-00-00-c1.jsonl", "\n".join(rows) + "\n")

    def files(self) -> dict[str, tuple]:
        """Every path in the home folder -> what it is and holds."""
        out: dict[str, tuple] = {}
        for base, dirs, names in os.walk(self.home):
            for name in dirs + names:
                p = Path(base) / name
                s = p.lstat()
                kind = "link" if p.is_symlink() else "dir" if stat.S_ISDIR(s.st_mode) else "file"
                held = os.readlink(p) if kind == "link" else ""
                if kind == "file":
                    try:
                        held = hashlib.sha256(p.read_bytes()).hexdigest()
                    except OSError:
                        held = "unreadable"
                out[str(p.relative_to(self.home))] = (kind, stat.S_IMODE(s.st_mode), held)
        return out

    def _calls(self) -> list[dict]:
        path = self.fakes / "calls.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        path.unlink(missing_ok=True)
        slug = {v: k for k, v in PROGRAM.items()}
        return [row | {"lab": slug.get(row["lab"], row["lab"])} for row in rows]

    def _done(self, argv, code, out, err, t0, before, asked, question, result=None) -> Run:
        calls = self._calls()
        seconds = time.monotonic() - t0
        left = _still_running(self.root)
        records = {p: p.stat().st_mtime_ns for p in (self.trinity / "council_outcomes").glob("council_*.json") if p.exists()}
        new = [p for p in records if str(p.relative_to(self.home)) not in before] if self.trinity.is_relative_to(self.home) else []
        council = None
        if new:
            council = json.loads(max(new, key=lambda p: records[p]).read_text(encoding="utf-8"))
        return Run(list(argv), dict(self.labs), code, out, err, seconds, calls, before, self.files(), self.home,
                   asked, left + sorted(f"temporary file {p.name}" for p in self.tmp.iterdir()), council, result, question)

    def run(self, *argv: str, stdin: str | None = None, asked: tuple[str, ...] | None = None, question: str = "",
            deadline: float = DEADLINE, cwd: Path | None = None, interrupt_after: float | None = None, stop_with: str = "SIGINT",
            room: int | None = None, types: str | None = None) -> Run:
        """`trinity-local ARGV`, from the project folder. `room`: no file can grow past so many bytes, as on a full disk.
        `types`: a person runs it at a terminal, and types this."""
        before, t0 = self.files(), time.monotonic()
        start = ["-m", "trinity_local"] if room is None else ["-c", _FULL_DISK, str(room)]
        screen = _Screen(types) if types is not None else None
        proc = subprocess.Popen([sys.executable, *start, *argv], cwd=cwd or self.project, env=self.env,
                                stdin=screen.end if screen else subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                stdout=screen.end if screen else subprocess.PIPE, stderr=subprocess.PIPE)
        if screen:
            screen.starts()
        code: int | None
        try:
            if interrupt_after is not None:
                time.sleep(interrupt_after)
                proc.send_signal(getattr(signal, stop_with))
            out, err = proc.communicate(stdin.encode() if stdin is not None else None, timeout=patience(deadline))
            code = proc.returncode
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            code = None
        if screen:
            out = screen.showed()
        return self._done(argv, code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), t0, before,
                          asked, question)

    def running(self, *words: str) -> list[str]:
        """What still runs of the programs this world started."""
        listing = listed("pid=,ppid=,command=")
        labs = {line.split()[0] for line in listing if str(self.fakes.parent) in line}
        return [line.strip()[:120] for line in listing if (line.split()[0] in labs and "trinity_local" not in line)
                or (line.split()[1] in labs)]

    def changed_names(self, run: Run) -> list[str]:
        return [p for p in run.changed if p in run.after]

    def server(self, argv: tuple[str, ...] = ("--mcp",), **can: object) -> "Server":
        """`can`: what the host says it can do, such as elicitation={}."""
        return Server(self, can, argv)

    def mcp(self, tool: str, arguments: dict, *, asked: tuple[str, ...] | None = None, question: str = "",
            deadline: float = DEADLINE, method: str = "tools/call", cwd: Path | None = None) -> Run:
        """One call to the MCP server, started for it and closed after it, as an agent does."""
        before, t0 = self.files(), time.monotonic()
        errs = open(self.root / "server.err", "w+b")
        proc = subprocess.Popen([sys.executable, "-m", "trinity_local", "--mcp"], cwd=cwd or self.project, env=self.env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errs, bufsize=0)      # select() sees no line a buffer holds
        assert proc.stdin and proc.stdout
        reply, lines, code = None, [], None
        deadline = patience(deadline)
        try:
            hello = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "world", "version": "1"}}
            params = {"name": tool, "arguments": arguments, "_meta": {"progressToken": "p"}} if method == "tools/call" else {"uri": tool} if tool else {}
            for msg in ({"id": 1, "method": "initialize", "params": hello}, {"method": "notifications/initialized"},
                        {"id": 2, "method": method, "params": params}):
                proc.stdin.write((json.dumps({"jsonrpc": "2.0", **msg}) + "\n").encode())
                proc.stdin.flush()
                while "id" in msg:
                    left = deadline - (time.monotonic() - t0)
                    if left <= 0 or not select.select([proc.stdout], [], [], left)[0]:
                        break
                    line = proc.stdout.readline().decode("utf-8", "replace")
                    if not line:
                        break
                    lines.append(line)
                    got = json.loads(line) if line.lstrip().startswith("{") else {}
                    if got.get("id") == msg["id"]:
                        reply = got
                        break
            proc.stdin.close()
            try:
                code = proc.wait(timeout=patience(10))
            except subprocess.TimeoutExpired:
                code = None
            else:
                lines += proc.stdout.read().decode("utf-8", "replace").splitlines(True)       # what came after the answer
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
            errs.seek(0)
            err = errs.read().decode("utf-8", "replace")
            errs.close()
        body = (reply or {}).get("result") if (reply or {}).get("id") == 2 else None
        text = "".join(c.get("text", "") for c in (body or {}).get("content", []) if isinstance(c, dict))
        try:
            told = json.loads(text)
        except ValueError:
            told = text
        result: dict = {"told": told, "is_error": body is None or bool(body.get("isError")), "raw": body}
        run = self._done(["--mcp", tool], code, "".join(lines), err, t0, before, asked, question, result)
        return run


class _Screen:
    """A terminal with a person at it."""

    def __init__(self, types: str) -> None:
        self._mine, self.end = pty.openpty()
        mode = termios.tcgetattr(self.end)
        mode[1] &= ~termios.OPOST       # a line ends as it was printed
        mode[3] &= ~termios.ECHO
        termios.tcsetattr(self.end, termios.TCSANOW, mode)
        os.write(self._mine, types.encode())
        self._out = b""
        self._reads = threading.Thread(target=self._read, daemon=True)

    def starts(self) -> None:
        os.close(self.end)
        self._reads.start()

    def _read(self) -> None:
        try:
            while got := os.read(self._mine, 65536):
                self._out += got
        except OSError:      # Linux says so when the program is gone
            pass

    def showed(self) -> bytes:
        self._reads.join(patience(5))
        os.close(self._mine)
        return self._out


class Server:
    """An MCP server that stays open for several messages, as an agent keeps it."""

    def __init__(self, w: World, can: dict[str, object], argv: tuple[str, ...] = ("--mcp",)):
        self.can, self.argv = can, argv
        self.w, self.out, self.err, self.code, self._read = w, "", "", None, {}
        self.seen: list[tuple[float, dict]] = []
        self.asked: list[dict] = []

    def __enter__(self) -> "Server":
        self._errs = open(self.w.root / "server.err", "w+b")
        self.proc = subprocess.Popen([sys.executable, "-m", "trinity_local", *self.argv], cwd=self.w.project, env=self.w.env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._errs, bufsize=0)
        self.send(id=1, method="initialize", params={"protocolVersion": "2025-06-18", "capabilities": self.can,
                                                     "clientInfo": {"name": "world", "version": "1"}})
        self.reply(1, 20)
        self.send(method="notifications/initialized")
        return self

    def send(self, **msg: object) -> None:
        assert self.proc.stdin
        self.proc.stdin.write((json.dumps({"jsonrpc": "2.0", **msg}) + "\n").encode())
        self.proc.stdin.flush()

    def reply(self, id: int, seconds: float) -> dict | None:
        assert self.proc.stdout
        end = time.monotonic() + patience(seconds)
        while id not in self._read and not (id == -1 and self.asked):
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.proc.stdout], [], [], left)[0]:
                return None
            line = self.proc.stdout.readline().decode("utf-8", "replace")
            if not line:
                return None
            self.out += line
            got = json.loads(line) if line.lstrip().startswith("{") else {}
            self.seen.append((time.monotonic(), got))
            if "id" in got and "method" in got:
                self.asked.append(got)
            elif "id" in got:
                self._read[got["id"]] = got
        return self._read.get(id)

    def request(self, seconds: float) -> dict | None:
        """The next thing the server asks of the host."""
        self.reply(-1, seconds) if not self.asked else None
        return self.asked.pop(0) if self.asked else None

    def __exit__(self, *exc: object) -> None:
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.close()
        try:
            self.code = self.proc.wait(timeout=patience(10))
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()
        self._errs.seek(0)
        self.err = self._errs.read().decode("utf-8", "replace")
        self._errs.close()


# A file-size limit gives what a full disk gives: a write that fails in the middle. The stand-ins' own log is not Trinity's.
_FULL_DISK = """import resource, runpy, sys
room = int(sys.argv.pop(1))
resource.setrlimit(resource.RLIMIT_FSIZE, (room, resource.getrlimit(resource.RLIMIT_FSIZE)[1]))
sys.argv[0] = "trinity-local"
runpy.run_module("trinity_local", run_name="__main__")
"""
_CHECKED: set[str] = set()


def _stays_inside(w: World) -> None:
    """Before anything runs: the settings this world reads and writes are its own, or nothing runs at all."""
    if (key := w.env["PYTHONPATH"]) in _CHECKED:
        return
    where = subprocess.run([sys.executable, "-c", "from trinity_local.config import config_path; print(config_path())"],
                           env=w.env, cwd=w.project, capture_output=True, text=True, check=True).stdout.strip()
    if not Path(where).resolve().is_relative_to(w.root):
        raise SystemExit(f"tests/world.py: this would read and write {where}, which is not in the throwaway computer")
    found = subprocess.run([sys.executable, "-c", "from trinity_local.runtime_env import which_on_runtime_path as w\n"
                            "print(w('claude'), w('codex'), w('agy'), sep='\\n')"],
                           env=w.env | {"PATH": "/usr/bin:/bin", "HOME": str(w.tmp)}, cwd=w.project, capture_output=True, text=True, check=True).stdout
    if real := [line for line in found.split("\n") if line not in ("", "None")]:
        raise SystemExit(f"tests/world.py: a computer without its stand-ins would run {real}")
    _CHECKED.add(key)


def _still_running(root: Path) -> list[str]:
    """Programs started from this world that are still there two seconds later."""
    here: list[str] = []
    for _ in range(8):
        here = [line.strip()[:160] for line in listed("pid=,command=") if str(root) in line and " ps " not in line]
        if not here:
            return []
        time.sleep(0.25)
    for line in here:
        try:
            os.kill(int(line.split()[0]), signal.SIGKILL)
        except (OSError, ValueError):
            pass
    return [f"process {line}" for line in here]


# ------------------------------------------------------------------------------------------------ the rules

RULES: dict[str, Callable[[Run], Iterator[str]]] = {}


def rule(f: Callable[[Run], Iterator[str]]) -> Callable[[Run], Iterator[str]]:
    RULES[f.__name__] = f
    return f


def broken(run: Run) -> list[str]:
    return [f"{name}: {why}" for name, check in RULES.items() for why in check(run)]


@rule
def it_ends(run: Run) -> Iterator[str]:
    """It ends by itself, with a sentence and not with Python's own error."""
    if run.code is None:
        yield f"still running after {run.seconds:.0f} s"
    if run.result and run.result["raw"] is None:
        yield f"the call got no answer in {run.seconds:.0f} s"
    if "Traceback (most recent call last)" in run.said:
        yield "a traceback: " + run.said.strip().splitlines()[-1][:200]
    if m := re.search(r"^\S*(?:Error|Exception|Warning): .*$", run.err, re.M):
        yield f"Python's own words: {m[0][:200]}"
    if run.code and 0 < run.code < 128 and run.verb != "--mcp" and not run.said.strip():      # a signal needs no words
        yield f"exit {run.code} without a word"


@rule
def it_changes_only_its_own(run: Run) -> Iterator[str]:
    """A command changes what it is for. One that only looks changes nothing."""
    looks = any(a in ONLY_LOOKS for a in run.argv) or run.verb == "uninstall" and "--yes" not in run.argv
    allowed = () if looks else MAY_CHANGE.get(run.verb, COUNTED)
    links = {(run.home / p).resolve(): p for p, was in run.before.items() if was[0] == "link"}       # dotfiles kept elsewhere
    for path in (links.get(run.home / p, p) for p in run.changed):
        parent = run.after.get(path, ("",))[0] == "dir" and any(a.startswith(path + "/") for a in allowed)
        if not parent and path != ".trinity" and not any(path == a.rstrip("/") or path.startswith(a) for a in allowed):
            yield f"{'made' if path not in run.before else 'removed' if path not in run.after else 'changed'} {path}"
        elif path == ".trinity" and looks:
            yield "made .trinity"


@rule
def what_was_the_users_stays(run: Run) -> Iterator[str]:
    """A file that was there keeps its permissions and stays a link if it was one."""
    for path in run.changed:
        was, now = run.before.get(path), run.after.get(path)
        if was and now and was[0] != now[0]:
            yield f"{path} was a {was[0]} and is a {now[0]}"
        elif was and now and was[0] == "file" and was[1] != now[1] and not path.startswith(".trinity/"):
            yield f"{path} had mode {was[1]:o} and has {now[1]:o}"


@rule
def a_copy_is_as_private_as_the_file(run: Run) -> Iterator[str]:
    """A copy kept beside a file, `config.json.bak`, can be read by nobody who could not read the file."""
    for path in run.changed:
        if path not in run.before and run.after[path][0] == "file":
            of = max((o for o, was in run.before.items() if was[0] == "file" and path.startswith(o)), key=len, default=None)
            if of and run.after[path][1] & ~run.before[of][1] & 0o077:
                yield f"{path} has mode {run.after[path][1]:o}, {of} had {run.before[of][1]:o}"


@rule
def what_it_keeps_is_private(run: Run) -> Iterator[str]:
    """Another user of the machine cannot read what Trinity keeps."""
    top = run.after.get(".trinity")
    if top and top[0] == "dir" and top[1] & 0o077 and any(p.startswith(".trinity/") for p in run.changed):
        yield f".trinity has mode {top[1]:o}"


@rule
def nothing_is_left_behind(run: Run) -> Iterator[str]:
    """No program and no temporary file outlives the run."""
    yield from run.left


@rule
def labs_only_read(run: Run) -> Iterator[str]:
    """Every call to a lab can only read, and the question is not on the command line, where every user of the
    machine sees it (agy takes it no other way)."""
    need = {"claude": (["--strict-mcp-config"], ["--setting-sources", ""], ["--disallowedTools"]),
            "codex": (["--sandbox", "read-only"], ["--ignore-user-config"], ["--ignore-rules"]),
            "antigravity": (["--sandbox"],)}
    for call in run.calls:
        argv = call["argv"]
        for flags in need.get(call["lab"], ()):       # a model on the machine itself has no such options
            if not any(argv[i:i + len(flags)] == flags for i in range(len(argv))):
                yield f"{call['lab']} was called without {' '.join(flags)}"
        if bad := [a for a in argv if a.startswith(("--dangerously", "--full-auto", "--yolo")) or a == "workspace-write"]:
            yield f"{call['lab']} was called with {bad[0]}"
        if call["lab"] != "antigravity" and any(len(a) > 200 for a in argv):
            yield f"{call['lab']} got the question on its command line"


@rule
def only_the_asked_labs(run: Run) -> Iterator[str]:
    """A lab that was left out, or is switched off, is not called."""
    if run.asked is not None:
        for lab in sorted({c["lab"] for c in run.calls} - set(run.asked)):
            yield f"{lab} was called and was not asked for"


@rule
def the_call_is_a_call(run: Run) -> Iterator[str]:
    """A misspelt option or field is refused before anything happens, and the situation around it would check nothing."""
    text = run.said + json.dumps(run.result or "")
    if m := re.search(r"Input validation error[^\"]*|unrecognized arguments.*|invalid choice.*|the following arguments are required.*", text):
        yield f"it was refused for its form: {m[0][:160]}"


@rule
def the_question_reaches_the_labs(run: Run) -> Iterator[str]:
    """A situation that never came to a lab checked nothing: that is a fault of the situation, or a refusal to look at."""
    if run.question and run.asked and not run.calls:
        yield f"no lab was reached: {run.said.strip()[:200] or json.dumps(run.result)[:200]}"


def _names(text: str, lab: str) -> bool:
    return any(re.search(rf"\b{w}\b", text, re.I) for w in SHOWN[lab])


@rule
def a_lab_that_gave_nothing_is_named(run: Run) -> Iterator[str]:
    """What the person or the agent reads names each lab that gave no answer, and why, in the lab's own terms."""
    said = json.dumps(run.result, ensure_ascii=False) if run.result is not None else run.said
    for lab in dict.fromkeys(c["lab"] for c in run.calls):
        how = run.labs.get(lab, "good").split()[0]
        if not gave_none(lab, how) or run.code in (None, 130, -2):        # it hung, or the user stopped it
            continue
        if not _names(said, lab):
            yield f"{lab} gave nothing ({how}) and is not mentioned"
        elif not re.search(REASON[how], said, re.I):
            yield f"{lab} gave nothing ({how}) and the reason is not there"


@rule
def a_lab_that_gave_nothing_counts_for_nothing(run: Run) -> Iterator[str]:
    """No failed lab is a member, a winner, a side in a disagreement or a voter."""
    failed = {lab for lab, how in run.labs.items() if gave_none(lab, how)}
    if run.council:
        members = {m.get("provider") for m in run.council.get("member_results") or []}
        for lab in sorted(members & failed):
            yield f"{lab} ({run.labs[lab]}) is on record as a member that answered"
        for lab in sorted({c["lab"] for c in run.calls if CHAIR not in c["prompt"]} - failed - members):
            if lab in run.labs and run.labs[lab].split()[0] in ANSWERS:
                yield f"{lab} answered and is not on record"
        if run.council.get("winner_provider") in failed:
            yield f"the record names {run.council['winner_provider']} the winner"
        label = run.council.get("routing_label") or {}
        for claim in label.get("disagreed_claims") or []:
            for lab in sorted(failed & {*(claim.get("providers_for") or []), *(claim.get("providers_against") or [])}):
                yield f"{lab} gave nothing and is a side in a disagreement"
    votes = (run.told.get("panel") or {}).get("votes") or {}
    for lab in sorted(set(votes) & failed):
        yield f"{lab} ({run.labs[lab]}) has a vote"


@rule
def no_answer_is_no_success(run: Run) -> Iterator[str]:
    """When no lab answered, the run does not look like one that worked."""
    called = {c["lab"] for c in run.calls}
    if called and all(gave_none(lab, run.labs.get(lab, "good")) for lab in called) and run.verb in (
            "plan", "council", "lens", "lens-build") and run.code == 0:
        yield "no lab answered and the exit code is 0"


BLANK = re.compile(r"\bNone\b(?! of)|(?<![\w\"'])nan\b|<\w+ object at|\{\}|\[\]|\(\)|: ,|, ,|\b0 of 0\b|[a-z]\(s\)|(?<![/\w])[a-z]+/\w*ia\b")


@rule
def it_speaks_plainly(run: Run) -> Iterator[str]:
    """No Python value, empty bracket or empty item in a sentence meant for a person."""
    if run.verb == "--mcp" or any(a in ("--json", "--help") for a in run.argv):
        return
    text = run.out if not run.out.lstrip().startswith(("{", "[")) else ""
    for line in (text + "\n" + run.err).replace(str(run.home), "~").splitlines():
        if (m := BLANK.search(line)) and "trinity-local" not in line[max(0, m.start() - 40):m.start()]:
            yield f"{m[0]!r} in: {line.strip()[:160]}"
        if m := re.search(r"\[Errno -?\d+\]", line):
            yield f"Python's number for an error in: {line.strip()[:160]}"
        if "\x1b" in line and "\x1b[" not in run.question:
            yield f"a terminal code in: {line.strip()[:120]!r}"


@rule
def json_stays_json(run: Run) -> Iterator[str]:
    """What another program reads is JSON and nothing else."""
    if "--json" in run.argv and run.code == 0:
        try:
            json.loads(run.out)
        except ValueError as e:
            yield f"--json printed something else: {e}; {run.out[:120]!r}"
    if run.verb == "--mcp":
        for line in run.out.splitlines():
            if not line.startswith('{"jsonrpc"') and '"jsonrpc"' not in line[:200]:
                yield f"the server wrote {line[:120]!r} on its protocol channel"


@rule
def the_server_is_heard_in_order(run: Run) -> Iterator[str]:
    """What it tells on the way goes forward, and nothing about a call comes after its answer."""
    if run.verb != "--mcp":
        return
    said = [m for m in map(_object, run.out.splitlines()) if m]
    steps = [m["params"].get("progress") for m in said if m.get("method") == "notifications/progress"]
    if any(a >= b for a, b in zip(steps, steps[1:])):
        yield f"its progress does not go forward: {steps}"
    answered = next((i for i, m in enumerate(said) if m.get("id") == 2), len(said))
    for m in said[answered + 1:]:
        if m.get("method") == "notifications/progress" or "id" in m:
            yield f"after the answer came {json.dumps(m)[:160]}"


def _object(line: str) -> dict:
    try:
        m = json.loads(line)
    except ValueError:
        return {}
    return m if isinstance(m, dict) else {}


def printed_commands(text: str) -> list[str]:
    """Every `trinity-local ...` command a text tells its reader to run."""
    found = re.findall(r"`(trinity-local [^`\n]+)`", text)
    found += [m.split("   #")[0].split("  # ")[0].strip() for m in re.findall(
        r"(?:run|fix|try|with): +(trinity-local [^\n`]+)$", text, re.M)]
    return [c for c in dict.fromkeys(found) if "<" not in c and "…" not in c and "..." not in c]


def split_command(command: str) -> list[str]:
    """As a shell splits it. ValueError when a quote is open."""
    return shlex.split(command.split(" # ")[0])
