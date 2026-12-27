# Trinity for teams

> **One product. Free for individuals. The same MCP runs in your org. You pay
> for support, not a different app.**

Trinity convenes Claude, ChatGPT, and Gemini in a structured council so your team
sees where the models agree and where they split before a plan is built, and gets a
second lab's read of a change before it ships.

Trinity is not a separate enterprise SKU. A platform team deploys the *exact
same artifact* an individual installs with one curl line: the plugin, the MCP
server, the `~/.trinity/` files. There is no
"Trinity Enterprise" fork to maintain, no feature wall, no second codebase. What
an enterprise buys is **support**, not software (an open-core / Red-Hat shape).

This page is written for the platform owner, eng leader, and security reviewer.

---

## What a team gets

- **A council on a plan.** Claude, ChatGPT and Gemini answer the same question
  independently. A chairman reports what they agree on and where they split.
- **A check on a change.** `verify` runs the tests you give it and asks labs other than
  the author's to read the diff. It says stop or read, never approved.
- **A record.** Every council is a file on the developer's machine, and `trust` finds
  past disagreements by topic.

> Trinity does **not** add a hosted API tier or a per-call billing controller.
> Dispatch rides your own provider credentials. There is no Trinity-operated
> inference path and no per-call markup. That would destroy both the cost basis
> and the privacy guarantee.

---

## What's free, what's paid

| | Individuals | Enterprises |
|---|---|---|
| The MCP server + CLI + plugin | Free, forever | The **same** artifact |
| Dispatch | Your own flat-rate subscriptions (~$0 marginal) | Your own per-token API credentials |
| Data | Stays on the machine | Stays on the machine |
| **What you pay for** | Nothing | **Support**: deployment, SLAs, upgrade guidance, security review, roadmap input |

There is no feature gate between the two columns. An enterprise that never buys
support runs the identical free product. Support is the commercial relationship,
not a license key.

---

## Security & privacy posture

The privacy properties are not an enterprise add-on. They are architectural, and
they hold for every user:

- **Transcripts stay on the machine.** Reading, storing and searching them runs locally, with no model.
  What does go out goes to the labs you signed in to, on *your* credentials, and only when someone asks:
  a council sends the question, and to the lab that chairs it also the answers and, once there is a lens, its
  one-paragraph portrait of the user and up to six of its trade-offs; `verify` sends the diff, what it should do and any context given with it;
  `trinity-local lens` sends a sample of the
  user's own prompts (80 unless `--sample-size` says otherwise) and up to 200 of their replies, with the start of
  the model answer before each, to one of their labs, and to the next when a call fails. Beside that there is only the anonymous telemetry below.
- **No large-model calls outside councils, `verify` and the lens build.** Nothing calls a model in the background,
  and there is no hosted controller.
- **Prompt content never uploads.** Telemetry is categorical-only and on by default, off
  with one command (routing labels: `task_type`, `winner`, `member_count`, `mode`, and once
  per install the install channel and first-use surface). Never prompt text.
  When a release includes a wheel, `install.sh` installs it and it carries the analytics
  key: anyone can extract it and use it to add fake events to the counts; it cannot read
  data and can be rotated. A release without that wheel, or a source install, carries no
  key and sends nothing.
  Disable it with `trinity-local telemetry-disable`, or for a fleet, install from source
  or a mirror without the key.
- **Nothing to host.** No server, no listening port and no model to download. Every model
  call is one of the CLIs you already run.
- **At rest:** `~/.trinity/` lives on the user's disk under normal filesystem
  permissions. Deploy with a restrictive umask (e.g. `077`) per your standard for
  developer machines. (At-rest encryption is the host's responsibility today, not
  Trinity's. Call this out in your review.)

See [`SECURITY.md`](../SECURITY.md) for the threat model and disclosure process.

---

## Deployment

- **Install** is the same curl-bash flow or `install-mcp`, run per developer
  machine. The MCP server registers into **Claude Code, Codex CLI, Antigravity, and
  Cursor** (`trinity-local install-mcp` writes all four configs). Cursor is an
  install target (Trinity runs as an MCP server inside it) and is not yet an
  ingest source (it stores chats in SQLite `state.vscdb`, which no parser reads
  yet).
- **Dispatch mode is per developer:** the same Trinity routes through whatever
  provider credential a given machine has. A consumer subscription on a laptop, or
  an org API key in a managed environment. The product doesn't change. The credential
  does.
- **Platform support** (Linux / Windows beyond WSL2, fleet telemetry pre-seed,
  managed install) is exactly the kind of work the support relationship covers.

---

## Status & honesty

Trinity is **consumer-shipped today** and pre-PyPI (install via the curl-bash
script, which `uv tool install`s the newest release wheel). The enterprise **support offering**
described here is the forward-looking commercial model. We onboard design partners
first. If you're evaluating Trinity for an org, the technical claims above are live
and verifiable in the repo. The support contract is a conversation, not a checkout.

**Talk to us:** open an issue on
[github.com/keepwhatworks/trinity](https://github.com/keepwhatworks/trinity).
