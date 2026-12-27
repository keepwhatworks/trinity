# Contributing

Bug fixes, tests and transcript parsers for other tools are the most useful contributions. For anything bigger, open an issue first.

## Set up

```bash
git clone https://github.com/keepwhatworks/trinity
cd trinity-local
python3 -m venv .venv
.venv/bin/pip install -e ".[test]"
```

## Test

```bash
TRINITY_HOME=$(mktemp -d) PYTHONPATH=src .venv/bin/python -m pytest -q
```

Always set `TRINITY_HOME` to an empty folder, so a test never touches your real `~/.trinity`. Inside a test, set state with a fixture or `monkeypatch.setenv`, never at module level: pytest imports every test file before it runs any of them.

A new test should fail when the thing it guards is taken away. Try it before you open the PR.

`bash scripts/launch-check.sh` runs the release checks.

## A new transcript source

Parsers live in `src/trinity_local/ingest.py`. Each one turns a session file into a normalized session (`parse_claude_code_session()` is a good model) and yields the user's turns with sidechains, API errors and injected system text removed. Add two or three cases to `tests/test_ingest.py`, with made-up conversations only.

## What will not be merged

- **Model calls outside councils, `verify` and the lens build.** Those run on the user's own subscriptions.
- **Anything that uploads a prompt, an answer or a transcript.** Telemetry is a short list of categorical labels (`task_type`, `winner`, `member_count`, `mode`, and once per install `activation_source` and `surface`), on by default and off with `trinity-local telemetry-disable`.
- **A hosted service, or per-call API billing.** Trinity uses the CLIs people already pay for.
- **User ratings, a goals layer, or councils feeding the lens.** [Why](docs/architecture.md#deliberately-absent).

## Style

- Python 3.10+, `from __future__ import annotations`, dataclasses with a `to_dict()`.
- One runtime dependency, `mcp`. A second needs a strong reason.
- Stdout is for output a program or person asked for. Diagnostics go to stderr.
- Timestamps come from `utils.now_iso()`, ids from `utils.stable_id()`.

Your contribution is licensed under the MIT License (see `LICENSE`).
