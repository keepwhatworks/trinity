# Green-gate checklist: don't ship a green check over degenerate data

The bug that has come back most often in Trinity is **a green check (ok, ready, healthy, complete, a headline number)
passing while the data under it is empty, broken or too thin.** It has even appeared inside a check built to catch it.
This page is the rule for any code that says "good".

## The rule

**A green must test the thing it claims, not something cheaper that usually goes with it. Whatever would make it false
goes inside the check, never in a field beside it. Below a floor set in advance, it says "can't tell".**

"The process finished", "the file exists" and "the JSON parsed" are cheap stand-ins. Bad data passes them.

## Six steps

1. **Name what the green claims.** Most of these bugs were a green tied to the wrong claim: "ready" meant "the process
   ran", never "there is something in it".
2. **Look at the data.** Pull the real distribution and read raw rows, not the total. Nearly every case was found by
   running the feature on real or broken data, not by reading code.
3. **Put the disqualifier inside the check.** A caller reads the boolean and ignores the warning next to it.
4. **Set the floor before you see the data** when "enough" is a judgment. Name it as a constant and print it, so
   "can't tell, 4 of 10" can't be tuned into a green later.
5. **Below the floor, say so.** "Can't tell yet" is a result.
6. **Test both sides, then break it.** One test shows the green on good data, one shows it refused on bad data. Delete
   the check and the second test must fail.

## Before you add or change a green

- [ ] Does it test the claim itself?
- [ ] Is every disqualifier inside the one decision?
- [ ] If "enough" is a judgment, is the floor a named constant, set first and printed?
- [ ] Below the floor, does it say it can't tell?
- [ ] Does a test show it refused on bad data, and does deleting the check fail that test?
- [ ] Did you run it on real data and on broken data, and read the rows?

## The greens we have

A new one can't ship until it is listed here (`tests/test_green_gate_registry.py`). "Hard" means a failure is
`ok=False`; "soft" means it only warns, with the command that fixes it.

| Green | File | Kind | What it tests |
|---|---|---|---|
| `Kernel.relevant` (verify) | `differential.py`, `verify_rule.py` | decides STOP or READ | Each green test runs again in a scratch copy with the change's source put back. Still green there means it never tested the change, so it doesn't count. A control run must first reproduce the green in the copy; if it can't, the test keeps the relevance it was declared with. A red test always counts. |
| `_check_trinity_home` | `health_checks.py` | hard | The folder exists and a file can be written in it |
| `_check_provider` | `health_checks.py` | hard, per CLI | Installed and signed in; otherwise the exact install or login command |
| `_check_config` | `health_checks.py` | hard | The config parses and at least one provider is on |
| `_check_mcp_available` | `health_checks.py` | hard | The `mcp` package imports; the server can't start without it |
| `_check_running_checkout` | `health_checks.py` | soft | This process's own checkout is not behind the last fetched main. Each case it can't judge (a wheel, a linked worktree, no git) passes with that reason, never as "up to date" |
| `_check_prompts_seeded` | `health_checks.py` | soft | At least one prompt is stored |
| `_check_lens_built` | `health_checks.py` | soft | `lens.md` holds at least one trade-off; an empty file is not a lens |
| `_check_core_distilled` | `health_checks.py` | soft | `core.md` has text in it |
| `_check_council_breadth` | `health_checks.py` | soft | Two or more labs are signed in; one voice is not a council |
| `_check_telemetry_destination` | `health_checks.py` | hard when sharing is on | There is somewhere to send to; "sharing on" with no destination fails |
| `_check_retired_dirs_reclaimable` | `health_checks.py` | soft | Folders nothing reads any more, with their size and the exact `rm` command |
| `render_docs --check` exit 0 | `scripts/render_docs.py` | decides whether docs ship | Every fact in `facts.py` that a doc quotes between markers is current. The check never writes: it once fixed the drift and then reported it, so it could fail only once |
| `undo_check` exit 0 | `scripts/undo_check.py` | decides whether a fix is guarded | Each changed piece was put back alone, and then a named test failed that passes without the change, or the program no longer held together. Tests that do not start, a lint step that is red anyway, a test that fails by chance and a leftover import are no notice; the first two end with exit 2 |
| Every situation passes | `tests/test_every_run.py` | decides whether a release ships | The installed program ran on a throwaway computer against stand-ins for the labs, and every rule in `tests/world.py` held. A situation that never reached what it is about says "this situation checks nothing" and is red |

## Shapes this bug has taken

1. **The writer says it happened and nothing checks.** Telemetry recorded "queued" as "sent". A command exited 0 when
   the build inside it had failed.
2. **The tests ran on something other than what ships.** Files read from the repository were missing from the wheel.
   `scripts/wheel_smoke.py` now builds the wheel, installs it into an empty environment and checks it there.
3. **A dormant path wakes up when something else changes.** A path nobody runs is code nobody has tested.
4. **A copy of the user's environment that differs from the original.** Verify's scratch copy once lacked files, and
   its readers judged the first part of a long diff as the whole. A long-lived server keeps the code it started with.
5. **Copy that contradicts the code.** When a feature or a claim goes, its words go in the same commit.
6. **The next step ran anyway.** Cleanup after a rejected push deleted the only copy of a branch. Chain each step on
   the exit code before it.
7. **Timeouts that aren't deadlines, and states that never age.** A council whose process died read "running" forever.

## The sibling bug: two copies that drift

One idea written in two places gets fixed in one of them. Look for it when the same area needs a third patch, when you
are about to harden one of two similar places, or when a constant or helper turns up twice outside the tests.

Merge the copies only when the result is simpler: they compute the same thing (not just similar-looking code), no
caller needs a flag to get its old behavior, and there is one obvious home. If merging would add branches, share a
constant or a test instead.
