---
description: Check that Trinity is set up for Claude Code, Codex and agy, and say the one thing to fix.
argument-hint: (no arguments)
---

If `trinity-local` is on PATH, run `trinity-local install --check` and relay its
report: for each CLI whether it is installed, signed in and registered, how many
transcript files it has, and which model its council member runs. It changes
nothing. Each gap comes with the command that fixes it; offer to run those.

If `trinity-local` is not on PATH, this plugin starts Trinity's MCP server on its
own. Look whether its tools (`run_council`, `verify`) are among yours. If they are,
say that they work here, and that the one-line installer on keepwhatworks.com adds
the CLI and registers Trinity in Codex and agy too. If they are not, the server did
not start: say so, and that `/mcp` shows why. Most often there is no Python 3.11 or
newer on this machine; the one-line installer brings its own.

Do not run a council or verify here: this command only checks the setup. End with
the single most important next step, not a wall of checks.
