# How Trinity works

The [README](../README.md) covers what Trinity does and how to install it. This page covers how, and what is left out on purpose.

## The parts

```text
Claude Code / Codex / agy / Cursor
        │  MCP over stdio, <!-- canonical:mcp_tool_count -->4<!-- /canonical --> tools
        ▼
trinity-local ──► claude -p, codex exec, agy -p     councils and verify readers, read-only, on your own subscriptions
        │
        ▼
~/.trinity/                                         Markdown and JSON on your disk
```

There is no server, no listening port and no API key. The runtime needs one Python package, `mcp`.

## A council

1. Every member gets the same question in parallel, in its own lab's CLI, with no write access. Members do not see each other.
2. One of them, the chairman, reads all the answers and writes a structured verdict: the decision, what would change it, the cheapest look that could overturn it, what the labs agreed on, where they split and why it matters, and a check that would settle each split later.
3. The record is saved to `~/.trinity/council_outcomes/`, with a readable page in `~/.trinity/review_pages/`. If a member failed, the record says who took part.

The chairman's pick is a signal, not a fact. The agreements and splits are what to read.

## Verify

Verify answers one question about one change: does a person have to stop?

1. **Tests.** Each `test` criterion runs its command. A green test reruns with the change's source reverted; if it stays green, it never tested the change and does not count.
2. **Readers.** The labs that did not write the change read the diff, blind to each other and to the test result.
3. **The answer.** A deterministic function turns those into STOP (a relevant test is red) or READ (everything else). No model decides it.

A Claude Code subagent is always Claude and a Codex agent is always GPT, so neither can be a checker from a different lab. That is the gap Trinity fills.

A repository can list its own guard tests in `.trinity/guards.json`. They run on every verify call once you have trusted the file with `trinity-local verify --allow-guards`; other content in it needs a new yes.

## The lens

`trinity-local lens` reads the sessions your CLIs already keep on disk (`~/.claude/`, `~/.codex/`, `~/.gemini/`) and any ChatGPT, Claude or Gemini export you import. It looks for the moments you rewrote, redirected or shortened what a model gave you, and distills them into paired tensions: what you keep choosing, and over what.

| file | what is in it |
|---|---|
| `~/.trinity/core.md` | one paragraph: who you are when you decide |
| `~/.trinity/memories/lens.md` | the paired tensions, each with the moments behind it |

The chairman gets a few of the tensions with each council. Everything the lens reads passes one gate, `authorship.py`, which keeps your own words and drops prompts from machine-started sessions, agent messages, repeats, and model output pasted back in.

Trinity also runs inside Cursor, but does not read Cursor's chat history.

## Deliberately absent

Treat a proposal to add one of these as a regression until the evidence changes.

- **User ratings.** The chairman's pick is the only supervision signal. You just work.
- **Learning from councils.** The lens learns from your transcripts only. Feeding a tool's own results back into the thing it optimizes turns taste into a flattering mirror.
- **A goals layer.** Considered and declined on 2026-07-04. The pattern it would formalize, fast proxies checked against slow truth, already exists where it pays for itself, and layers built before their signal exists have been removed here every time.
- **A router.** Replayed on 653 real councils, picking a model per topic scored 42.9% against a pick-the-leader constant's 37.0%, indistinguishable from chance.
- **A hosted tier.** It would end both the cost basis (your subscriptions) and the privacy.
