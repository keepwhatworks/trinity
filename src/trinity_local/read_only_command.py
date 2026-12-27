"""Does this shell command, by its text, only read files of the project?

A chairman may put a command in a council's `first_check` (amd_0911), and a host agent may run it. The chairman is a
model that has read other models' words, so this keeps a command only when a list of what is allowed covers it: a few
reading programs with pipes between them, no other shell syntax, no wildcard the shell would expand, no path that
leaves the project, no search through ignored files. Only options on the list pass. A command that runs code, a test included, is not one.

It is a filter and not a boundary: text cannot show what a file holds, or that it is a link to somewhere else. What the
user set up in their own Git, such as an external diff, still runs. So the server tells the host to read the command first and to run it only under the user's own permission rules.
"""
from __future__ import annotations

import re
import shlex

# Each program with the options it may carry, single letters and long ones. Everything else is refused: a list of what
# to forbid was broken twice in one day (`jq -f`, `diff --paginate`, `rg -g`, which searches ignored files again).
_READERS = {
    "cat": ("n", ()),
    "cut": ("cdf", ()),
    "diff": ("bBiquw", ("--brief", "--unified")),
    "git": ("aBbcCeEFGiLlMnPpqrsStuvwz", (
        "--abbrev-ref", "--all", "--author", "--cached", "--count", "--date", "--decorate", "--diff-filter", "--first-parent",
        "--follow", "--format", "--graph", "--grep", "--is-ancestor", "--max-count", "--merges", "--name-only", "--name-status",
        "--no-color", "--no-merges", "--no-patch", "--numstat", "--oneline", "--patch", "--pretty", "--reverse", "--short",
        "--shortstat", "--since", "--staged", "--stat", "--summary", "--until", "--word-diff")),
    "grep": ("ABCcEeFhHilmnoPqsvwx", ("--count", "--extended-regexp", "--fixed-strings", "--ignore-case", "--line-number")),
    "head": ("cn", ()),
    "jq": ("cejMnrsS", ("--arg", "--compact-output", "--raw-output", "--slurp")),
    "ls": ("1adFhlrSt", ()),
    "rg": ("ABCceFilmnoPsStTUvwx", (
        "--context", "--count", "--files", "--files-with-matches", "--fixed-strings", "--ignore-case", "--line-number",
        "--max-count", "--multiline", "--no-heading", "--type", "--word-regexp")),
    "tail": ("cn", ()),
    "wc": ("clmw", ()),
}
_GIT_READS = {"blame", "cat-file", "diff", "grep", "log", "ls-files", "ls-tree", "merge-base", "rev-list",
              "rev-parse", "shortlog", "show", "status"}
_SHELL_SYNTAX = re.compile(r"[;&<>`$(){}\\]|[^\x20-\x7e]")
_PIECE = re.compile(r"'[^']*'|\"[^\"]*\"|\||[^'\"|]+")
_EXPANDS = re.compile(r"[*?\[\]#!]|(?:^|\s)=")       # unquoted: a wildcard, a comment, history, zsh's `=ls`
MAX_CHARS = 300


def reads_only(command: str) -> bool:
    if not command.strip() or len(command) > MAX_CHARS or _SHELL_SYNTAX.search(command):
        return False
    parts = [""]
    for piece in _PIECE.findall(command):
        if piece == "|":
            parts.append("")        # a quoted one is part of a word
        elif piece[0] not in "'\"" and _EXPANDS.search(piece):
            return False
        else:
            parts[-1] += piece
    try:
        return "".join(_PIECE.findall(command)) == command and all(_reads(shlex.split(part)) for part in parts)
    except ValueError:
        return False


def _reads(words: list[str]) -> bool:
    if not words or words[0] not in _READERS:
        return False
    program, args = words[0], words[1:]
    if program == "git":
        if not args or args[0] not in _GIT_READS:
            return False
        command, args = args[0], args[1:]
        if any(re.search(r"%[-+ ]?G", a) for a in args):
            return False            # a format that checks a signature starts gpg
        # Git expands a quoted wildcard and `:(glob)` itself, so either could name .env. Only the pattern of `grep` may hold one.
        end = args.index("--") if "--" in args else len(args)       # past it, all is a path
        by_flag = [re.fullmatch(r"-[^-e]*e(.*)", a) for a in args[:end]] if command == "grep" else []
        after_e = {i + 1 for i, m in enumerate(by_flag) if m and not m[1]}
        names = [a for i, a in enumerate(args[:end]) if not a.startswith("-") and i not in after_e]
        if command == "grep" and not any(by_flag):
            names = names[1:]
        names += args[end + 1:]
        if any(a.startswith(":") or re.search(r"[*?\[]", a) for a in names):
            return False
    if program == "jq" and any(re.search(r"\benv\b", a) for a in args):
        return False                # it prints the environment, keys included
    letters, long = _READERS[program]
    for arg in args:
        name, _, value = arg.partition("=")
        if name.startswith("--"):
            if name != "--" and name not in long:
                return False
        elif arg.startswith("-") and set(arg[1:]) - set(letters + "0123456789"):
            return False
        for path in (arg, value):
            steps = re.split(r"[/:]", path.lower())     # .GIT is .git on a Mac
            if path.startswith(("/", "~")) or ":/" in path or {"..", ".git"} & set(steps) or any(p.startswith(".env") or p.endswith(".env") for p in steps):
                return False
    return True
