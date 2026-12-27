"""`describe_provider_failure` — honest degradation: a failed dispatch (rc!=0 /
empty stdout) is turned into ONE clean human reason instead of a raw multi-line
CLI banner.

The live example (2026-06-09): codex's usage cap. `codex exec` prints a 10-line
startup banner to stderr THEN the real error — so a council member's failure detail
used to read as that whole blob (or a generic
'rc=1'). This names the cause: 'usage limit reached — resets Jun 12th, 2026 11:25 PM'.
"""
from __future__ import annotations


# A representative codex usage-cap output (real banner shape, sanitized: the
# workdir + session id are placeholders). The cause is buried under the banner.
CODEX_USAGE_LIMIT = (
    "Reading additional input from stdin...\n"
    "OpenAI Codex v0.133.0\n"
    "--------\n"
    "workdir: /Users/you/projects/trinity-local\n"
    "model: gpt-5.5\n"
    "provider: openai\n"
    "approval: never\n"
    "sandbox: workspace-write [workdir, /tmp, $TMPDIR]\n"
    "reasoning effort: xhigh\n"
    "session id: 00000000-0000-7000-8000-000000000000\n"
    "--------\n"
    "user\n"
    "Reply with exactly: OK\n"
    "ERROR: You've hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), "
    "visit https://chatgpt.com/codex/settings/usage to purchase more credits or try again "
    "at Jun 12th, 2026 11:25 PM."
)


class TestDescribeProviderFailure:
    def test_codex_usage_limit_names_cause_and_reset(self):
        from trinity_local.providers import describe_provider_failure
        msg = describe_provider_failure("", CODEX_USAGE_LIMIT, 1, provider="codex")
        assert "usage limit reached" in msg
        assert "Jun 12th, 2026 11:25 PM" in msg
        assert msg.startswith("codex ")
        # the banner noise must NOT leak into the reason
        assert "session id" not in msg
        assert "workdir" not in msg
        assert "OpenAI Codex" not in msg

    def test_rate_limit_phrasing_also_recognized(self):
        from trinity_local.providers import describe_provider_failure
        msg = describe_provider_failure("", "Error: rate limit exceeded, retry later", 1)
        assert "usage limit reached" in msg

    def test_auth_failure_recognized(self):
        from trinity_local.providers import describe_provider_failure
        msg = describe_provider_failure("", "Error: not logged in. Please run `claude login`.", 1)
        assert "not authenticated" in msg

    def test_generic_error_line_surfaced_over_banner(self):
        from trinity_local.providers import describe_provider_failure
        out = "OpenAI Codex v0.133.0\nworkdir: /\nERROR: model overloaded, try later"
        msg = describe_provider_failure("", out, 1)
        assert "model overloaded" in msg
        assert "OpenAI Codex" not in msg

    def test_empty_output_falls_back_to_exit_code(self):
        from trinity_local.providers import describe_provider_failure
        msg = describe_provider_failure("", "", 137, provider="agy")
        assert "137" in msg
