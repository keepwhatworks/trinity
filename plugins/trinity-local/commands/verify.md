---
description: Check a change before calling it done - your tests first, the other labs as a second read.
argument-hint: "[optional: what the change is supposed to do]"
---

Call Trinity's `verify` tool (`mcp__trinity-local__verify`, or
`mcp__plugin_trinity-local_trinity-local__verify` where only the plugin is installed) on the change you just made.

1. `diff`: the whole unified diff of the change. Not committed yet: `git add -N` its new files, then `git diff HEAD`
   (plain `git diff` leaves out what is staged and what is new). Committed: `git diff <base> HEAD`,
   where `<base>` is the commit before your first one.
2. `cwd`: the absolute path of the project, or of the worktree the change is in. Your tests run there.
3. `criteria`: for each test that exercises the changed files, an item
   `{id, kind: "test", statement, command}` with the command this project already
   uses (pytest, npm test, cargo test...), never one you invented; plus the claim
   under test as `{id, kind: "judgment", statement}`.
4. `exclude_lab`: your own lab, so another lab reads your work.

Relay the result exactly. STOP: a relevant test is red; say which. READ: a person
still reads; name what is unverified. The other labs' read is a second opinion,
not approval. What the change is for: $ARGUMENTS
