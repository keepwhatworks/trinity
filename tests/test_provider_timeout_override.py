"""A member timeout that selects on SPEED manufactures a fake council.

council_2797722d0cf6e1e3: a long premise-review task killed both claude and
codex at 480.1s while Gemini 3.7 Flash finished. The council reported one
member and named it the winner. The two that "failed" had not failed — they
were still thinking — so the surviving verdict was selected by latency and
nothing else.

The default stays at 8 minutes on purpose: raising it globally lets a genuinely
stuck member hold up every council. What changes is that a task known to be hard
can buy headroom.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("value,seconds", [("1500", 1500.0), (None, 480.0), ("", 480.0)],
                         ids=["raised", "unset", "empty"])
def test_the_ceiling_is_read_from_the_environment(value, seconds):
    """In a fresh interpreter: reloading the module here would leave other tests patching classes nothing uses."""
    env = {k: v for k, v in os.environ.items() if k != "TRINITY_PROVIDER_TIMEOUT_SECONDS"}
    if value is not None:
        env["TRINITY_PROVIDER_TIMEOUT_SECONDS"] = value
    out = subprocess.run(
        [sys.executable, "-c", "from trinity_local.providers import DEFAULT_PROVIDER_TIMEOUT_SECONDS as s; print(s)"],
        capture_output=True, text=True, env=env, timeout=60)
    assert out.returncode == 0, out.stderr
    assert float(out.stdout) == seconds
