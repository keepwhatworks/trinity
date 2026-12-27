# Install details

The [README](../README.md) has the one line. This page is for when you want to know what it did, change it, or undo it.

## What the installer does

`curl -LsSf https://keepwhatworks.com/install.sh | sh` ([read it](install.sh)):

1. installs [uv](https://docs.astral.sh/uv/) if you don't have it;
2. installs the newest public release with `uv tool install`, which puts `trinity-local` in `~/.local/bin`;
3. runs `trinity-local install`, which registers the MCP server in each CLI it finds and prints a read-only check.

It writes one entry in each of these, and leaves the rest of the file alone: `~/.claude.json` (Claude Code), `~/.codex/config.toml` (Codex), `~/.gemini/settings.json` (agy), `~/.cursor/mcp.json` (Cursor). It also adds the `/trinity` skill to Claude Code.

You need at least one of the `claude`, `codex` and `agy` CLIs, signed in to your subscription.

## Local models

An Ollama or MLX model can be a provider: add it to `~/.trinity/config.json` with `"type": "ollama"` or `"type": "mlx"` and its `model` name. It does not join the default council. Name it in `members` when you want it.

## Update

`trinity-local update` moves to the newest release. Restart your CLIs afterwards: an MCP server that is already running keeps the old code.

## Remove

```bash
trinity-local uninstall                        # lists what would be removed
trinity-local uninstall --yes                  # removes the MCP entries and the skill
trinity-local uninstall --yes --include-data   # also deletes ~/.trinity/, which cannot be undone
```

## From source

```bash
git clone https://github.com/keepwhatworks/trinity
cd trinity-local
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/trinity-local install
```

A source install carries no analytics key, so it sends no telemetry. If you installed from a git clone at `~/.trinity/code` before December 2026, run the one-line installer once: the old install script is gone.
