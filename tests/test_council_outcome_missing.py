"""A missing or cut-off council file gives one clean error that names the council, not a traceback or a parser error."""
from __future__ import annotations

import json

import pytest

from trinity_local.council_runtime import load_council_outcome
from trinity_local.state_paths import council_outcomes_dir

pytestmark = pytest.mark.usefixtures("patch_trinity_home")


def test_a_missing_id_is_named():
    with pytest.raises(FileNotFoundError) as exc:
        load_council_outcome("no_such_id")
    assert "no_such_id" in str(exc.value)
    assert "/council_outcomes/no_such_id" not in str(exc.value), "the error shows the file path"


@pytest.mark.parametrize("body", ['{"council_run_id": "council_cut", "winner_provider', ""], ids=["cut off", "empty"])
@pytest.mark.parametrize("by_path", [False, True])
def test_a_cut_off_file_is_a_clean_error(body, by_path):
    path = council_outcomes_dir() / "council_cut.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load_council_outcome(str(path) if by_path else "council_cut")
    # JSONDecodeError is a ValueError, so the type has to be checked as well.
    assert not isinstance(exc.value, json.JSONDecodeError)
    assert "council_cut" in str(exc.value) and str(path) not in str(exc.value)
