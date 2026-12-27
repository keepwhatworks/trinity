"""Data-producing stages dispatch from a neutral cwd, not the project.

res_090, measured 2026-08-24. A `claude -p` spawned with cwd inside the project
inherits that project's Claude Code context — its CLAUDE.md, its memory files,
and its git history. On an open-ended prompt (the shape distill sends) the
subprocess opened with a model-disclosure header taken from a founder
instruction meant for interactive REPLIES, and recited recent commit messages as
if they were its own knowledge. From a neutral cwd it did neither.

That is fine for a council answering a question about the repo. It is wrong for
a stage whose output becomes a stored artifact: core.md is supposed to distil
the FOUNDER, not the working notes of whoever last committed.

tests/test_lens.py checks that the lens build uses this directory.
"""
from __future__ import annotations

import pathlib

class TestTheHelperIsSafeAndActuallyNeutral:
    def test_it_creates_a_real_empty_directory(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        from trinity_local.state_paths import neutral_dispatch_dir

        d = neutral_dispatch_dir()
        assert d.is_dir()
        assert not list(d.iterdir()), "the dispatch dir must stay empty to stay neutral"

    def test_it_is_not_inside_the_repo(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        from trinity_local.state_paths import neutral_dispatch_dir

        d = neutral_dispatch_dir().resolve()
        repo = pathlib.Path(__file__).resolve().parent.parent
        assert repo not in d.parents and d != repo, (
            "a dispatch dir inside the repo still inherits the project's "
            "CLAUDE.md and git history through parent-directory search")

    def test_it_is_idempotent(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
        from trinity_local.state_paths import neutral_dispatch_dir

        assert neutral_dispatch_dir() == neutral_dispatch_dir()
