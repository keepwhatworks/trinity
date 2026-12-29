# ⠕ Trinity Local

[![tests](https://github.com/keepwhatworks/trinity/actions/workflows/test.yml/badge.svg)](https://github.com/keepwhatworks/trinity/actions/workflows/test.yml)
[![license](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![security](https://img.shields.io/badge/security-policy-green.svg)](SECURITY.md)
[![stars](https://img.shields.io/github/stars/keepwhatworks/trinity?style=flat&logo=github&color=3f777c&label=stars)](https://github.com/keepwhatworks/trinity/stargazers)
[![site](https://img.shields.io/badge/site-keepwhatworks.com-3f777c)](https://keepwhatworks.com)

## Ask all three. Keep what works.

You cannot tell which of your agent's confident outputs is wrong, and one model cannot tell you, because its checker shares its generator's blind spots. Trinity sends one question to Claude, Codex and Gemini at once. A chairman shows you what they agreed on and, more to the point, exactly **where they split**.

It is an MCP server inside the CLIs you already use. Free, local, on the subscriptions you already pay for. No new app, no API key, and no Trinity server: your transcripts stay in files on your machine.

## Install

<!-- canonical:install_command -->
```bash
curl -LsSf https://keepwhatworks.com/install.sh | sh
```
<!-- /canonical -->

It installs [uv](https://docs.astral.sh/uv/) if you don't have it (uv brings its own Python, so a stock Mac works), installs Trinity from the newest public release, and registers its MCP server in every CLI it finds: Claude Code, Codex, agy and Cursor. Restart those CLIs to load the tools. Not comfortable in a terminal? Paste the line into **Claude Code** and let Claude run it for you.

You need at least one of `claude`, `codex` or `agy` signed in. Two give you a real second voice, and three the full council.

- `trinity-local install --check` shows whether Claude Code, Codex and agy are signed in and registered, and which model each council member runs. It changes nothing.
- `trinity-local update` moves to the newest release. (A copy in `~/.trinity/code`, from the older installer, moves over when you run the install line again.) `trinity-local uninstall --yes` takes Trinity out of every CLI, keeps your data, and names the command that removes the program. A registration you made for one project only goes with `--scope project`, run in that folder.

## Two moments

**Before you commit to a plan.** Ask your agent: *"Run a Trinity council on this plan."* The three labs answer independently, and you get one decision, what would change it, and where they split:

> **Winner: DuckDB.** All three agree it wins on analytical scan speed.
> **Where they split:** Claude flags SQLite's simpler ops story. Codex and Gemini don't.

**Before you call a change done.** Ask: *"Verify this change with our tests."* Trinity runs your tests, has the other labs read the diff, and returns **one** answer. (It cannot know who wrote a change: your agent names its own lab so that one does not read it, and in a terminal you do that with `--exclude-lab claude`.) It blocks nothing itself: your agent and you act on it.

| | |
|---|---|
| **STOP** | a relevant test is red. The test wins over any consensus. (One you marked `"blocking": false` is reported, and stops nothing.) |
| **READ** | everything else, including a green test with unanimous approval. A person still reads it. |

Trinity's MCP server tells your agent when each moment comes up. From a terminal: `trinity-local plan "..."` and `trinity-local verify --diff change.patch --criteria acceptance.json`.

`acceptance.json` is a list of `{id, kind, statement, command?}`. A `test` criterion runs its command, the one your project already runs, and exit 0 is green. When the diff is in git's format and changes more than tests, each green test then reruns in a scratch copy with the change's source reverted: a test that stays green without the change does not show that the change works, so it does not count, and the card says which ones. A `judgment` criterion goes to the readers, who cannot see each other or the test result. With `TRINITY_VERIFY_QUALITY=1` they also answer three advisory questions from the diff alone (does it re-implement something, does it fix the cause at the right depth, does it leave dead code), which never change the answer.

## What the numbers say, and what they don't

- **A split is a risk signal.** In a leave-one-out over six model configurations from all three labs, when three models independently produced fixes that all passed the commit's own test, a fourth model's fix was wrong **8%** of the time. When they split, **58%** (p = 0.0001). That is about *independent* fixes. It is **not** a measurement of a verdict on *one* artifact, which is what you see in the product.
- **Unanimous approval is not a test.** On fixes written by AI agents in this repository, when three models from three labs all approved one, it failed its own guard **26% of the time** (9 of 34). On the 22 human fix commits in the same run they were wrong zero times. More reasoning effort recovered none of the misses. So a green test is required, and Trinity still never tells you to skip reading.
- **The readers' flags do catch real defects.** We took 60 places a reader had flagged, where the author then changed the code or text and the change was merged. Claude and Codex each said what the change fixed, without knowing which places had been flagged. In 39 of the 60 both found a real defect that the reader had named; in 49 at least one did. Among 30 merged changes nobody flagged, 12 to 16 fixed a real defect, counted the same way. All of it comes from one developer's projects, and Codex raised every one of the 60 flags. Not measured: how many flags are wrong, what the readers miss, and whether the author would have found the defect anyway.
- **Trinity does not pick your model for you.** We built that router and removed it: replayed on 653 real councils it scored 42.9% against a pick-the-leader constant's 37.0%, indistinguishable from chance.

## The lens

Run `trinity-local lens` and Trinity reads the sessions already on your disk (Claude Code, Codex, Antigravity, and any ChatGPT, Claude or Gemini export you import) and distills how you rephrase, push back and decide into a short list of tensions. The chairman reads it when it weighs a split. It learns from what you typed and the model answers you typed it to. No council result, rating or benchmark is fed into it, so it stays a record of your judgment and not a mirror of the tool; what an agent told you about a council is in it only where you answered. A council is full-fidelity without it.

`trinity-local trust "<topic>"` returns the disagreements the labs keep having on a topic, with who argued which side.

Everything lives under `~/.trinity/` as Markdown and JSON you can read, copy and keep if you stop using Trinity.

## Privacy by default

- **There is no Trinity server.** Your transcripts, prompt history and lens stay in files on your
  machine. What a model reads, it reads through the CLIs *you* already signed in to, the same path
  as typing it there yourself, and only when you or your agent ask: a council sends your question, and to the
  lab that chairs it also the answers and, once you have a lens, its one-paragraph portrait of you and up to six
  of its trade-offs (and to the next lab, when that one gives no verdict that can be read); `verify` sends your diff, what you say it should do and any context given with it;
  `trinity-local lens` sends a sample of what you typed, 80 prompts
  (`--sample-size` changes that) and up to 200 replies, each reply with the start of the model answer
  before it. A lens call goes to one of your labs, and to the next one when that lab gives no answer.
- **Anonymous categorical telemetry is on by default** (Google Analytics 4), from the CLI
  and MCP server. Six allowlisted fields, never prompt
  content, lens text or file paths: per council `task_type` (from a fixed list; any other
  label goes out as `other`), `winner`, `member_count` and `mode`, and once per install which channel you came from and whether a council or a
  verify ran first (`activation_source`, `surface`). The id is a hash that changes
  every month: by that id, events from one install can be linked within a month and not beyond it. The install
  id on your disk never leaves. A release wheel carries the send key, and
  the one-line installer takes it when the release has one; a build from source carries none and sends nothing
  unless you give it a key of your own.
  `trinity-local telemetry-show --wire` prints the exact bytes, with example values;
  `trinity-local telemetry-disable` turns it off. Full account: [privacy](docs/privacy.html).
- **No hosted controller, no bill from Trinity.** It runs the CLIs you already use, under the account
  each is signed in to: on a subscription, within its limits. If you signed one in with a paid API key,
  its lab bills those calls like any other. The taste signal you build stays yours.

## Questions

**Is anything running in the background?** Only while one of your CLIs is open. The MCP server starts with it and exits when it closes, and about once a day it copies the prompts in your new transcripts, with the answers around them, into `~/.trinity/`; a read that was cut short, as the first one of a long history can be, goes on when you next use Trinity, half an hour later or more, or open a new session. There is no listening port.

**A new model lands.** A new install starts its Gemini member on the newest model agy serves. An existing install keeps its model for as long as agy serves it (when it is gone, `install`, which every update runs, puts the newest in its place and says so), and `install --check` names a newer Gemini, or the model Codex gives as the successor of yours. Switch with `trinity-local config --set providers.antigravity.model=<id>`.

**Verify is using up my plan.** Verify runs far more often than councils. Give a lab its own reader with `trinity-local config --set providers.<lab>.verify_model=<id>` (and `verify_effort=<level>`; for Gemini, only a model whose name ends in a level has one to change); councils keep the member's model. With `providers.<lab>.fallback_model=<id>`, a read that hits a usage limit retries once on that model, if it is another model and not another level of the same one, which shares the limit. The result names the model that answered, or the one that was asked when the CLI does not say. A reader that fails, or whose CLI answers with another model than the one asked for, counts as no read.

**Won't a lab just build this?** Anthropic can't recommend ChatGPT. OpenAI can't recommend Claude. Google can't recommend either. The constraint is commercial, not technical, so this layer has to come from outside the labs.

**Who's behind it?** A single developer, MIT, public source. Running it across a team? Same product, with support: [Trinity for teams](docs/enterprise.md).

## A real council

A real verdict, from the `routing_label` part of `~/.trinity/council_outcomes/<id>.json`, after the council ran *"name the single biggest remaining launch risk"* against itself:

```json
{
  "winner": "claude",
  "runner_up": "codex",
  "confidence": "high",
  "agreed_claims": [
    "The #1 risk is the /trinity skill not installing by the pip path.",
    "install-mcp must drop SKILL.md into ~/.claude/skills/trinity/ before ship."
  ],
  "disagreed_claims": [{
    "claim": "Post-validator must check for skill cache-staleness.",
    "providers_for": ["claude"],
    "providers_against": ["antigravity", "codex"],
    "why_matters": "install-mcp can succeed on disk but /trinity stays invisible to the open Claude Code session."
  }],
  "routing_lesson": "For launch_readiness_decision, prefer claude — surfaces second-order failure modes."
}
```

Councils now also lead with a `decision`, what would change it, one first thing to look at before acting on it (`first_check`, with a command to run when a plain read of the project shows it), and for each split the `check` that would settle it later.

## Wiring it by hand

**Manual MCP config.** If the bootstrap missed a harness, or you want to wire one by hand, that's exactly what `trinity-local install-mcp` writes. Put the path that `command -v trinity-local` prints in place of `TRINITY`.

For **Claude Code** (`~/.claude.json`), **Cursor** (`~/.cursor/mcp.json`), **Antigravity** (`~/.gemini/settings.json`), and other JSON harnesses, merge into the top-level `mcpServers` object:

```json
{
  "mcpServers": {
    "trinity-local": {
      "command": "TRINITY",
      "args": ["--mcp"]
    }
  }
}
```

For **Codex CLI**, append to `~/.codex/config.toml` (or `config.toml` in the folder you set as `CODEX_HOME`):

```toml
[mcp_servers.trinity-local]
command = "TRINITY"
args = ["--mcp"]
tool_timeout_sec = 1800
```

Without `tool_timeout_sec` Codex cuts a council off after 300 seconds.

If you keep Trinity's files in a folder of your own (`TRINITY_HOME`), the entry has to say so, as `install-mcp` does: an agent does not always pass on what your terminal set. In JSON that is `"env": {"TRINITY_HOME": "/your/folder"}`, and for Codex `env = { TRINITY_HOME = "/your/folder" }`.

Local models are not auto-discovered. An Ollama or MLX model can be configured as a provider in `~/.trinity/config.json`; it does not join the default council.

## More

- [How Trinity works](docs/architecture.md)
- [Install details](docs/install-deep.md)
- [What it sends, and how to turn it off](docs/telemetry-spec.md)
- [Contributing](CONTRIBUTING.md) and [security](SECURITY.md)

This is `v<!-- canonical:version -->1.8.1<!-- /canonical -->`. MIT licensed: see [`LICENSE`](LICENSE).
