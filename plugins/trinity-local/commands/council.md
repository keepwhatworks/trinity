---
description: Put a plan in front of Claude, Codex and Gemini before you commit to it.
argument-hint: <the plan or decision, with what you know>
---

Call Trinity's `run_council` tool (`mcp__trinity-local__run_council`, or
`mcp__plugin_trinity-local_trinity-local__run_council` where only the plugin is installed) on this:

$ARGUMENTS

Send the goal, the plan, the evidence you have, and one alternative. Then report
the council's `decision`, what would change it (`flip_condition`), what every lab
that answered agreed on, and each split: who was on which side, which side survived, and the
`check` that would settle it later. If it names a `first_check`, look at that
before acting on the decision and say what you found. Read its `command` before you
run it: Trinity keeps one only when its text is a plain read, and cannot see a link
that leads out of the project. If the argument is empty, ask what decision to put
to the council first.
