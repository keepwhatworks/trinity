# Security policy

Trinity's promise is that your prompts, transcripts and the models' answers never leave your machine, except to the labs you signed in to. A bug that breaks that promise is treated as the most serious kind.

## Report privately

Use [GitHub private vulnerability reporting](https://github.com/keepwhatworks/trinity/security/advisories/new). Include the version (`trinity-local --version`), the steps, and what a user would see. We aim to answer within five business days. For other bugs, open a normal issue.

## What Trinity defends

- **Your data leaving the machine.** `telemetry.py` is the only module that sends anything, and `tests/test_network_egress_allowlist.py` fails if another one starts to. Council questions go from your own CLI to its lab.
- **Models that act on your files.** Council members and verify readers run read-only.
- **Commands built from text.** Provider CLIs are started with an argument list, never through a shell string.
- **Commands from a repository you are reviewing.** Verify runs a repository's own guard tests only after you trust that exact file with `trinity-local verify --allow-guards`. Any edit takes the trust away.

## What it does not

- A provider CLI that is itself malicious. It already has your prompt.
- Another process with access to your account. `~/.trinity/` is not encrypted. Trinity opens it to your account only; a folder you chose with `TRINITY_HOME` keeps the access you gave it.
- Other accounts on the same machine, for Gemini: Trinity hands `agy` its prompt as a command-line argument, so while it answers, anyone who can list the machine's processes can read what it was given: the question, the diff, or for `lens` a sample of your past prompts and the start of the answers before some of them. Claude Code and Codex get theirs through a pipe. Where that matters, turn Gemini off for councils, `verify` and `lens` alike: `trinity-local config --init` once, then `trinity-local config --set providers.antigravity.enabled=false`.
- The network between you and a lab. That is the lab's TLS.
