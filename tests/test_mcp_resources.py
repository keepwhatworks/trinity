"""The two MCP resources, core.md and lens.md: what an agent can read before the user types anything.

A missing file returns a note on how to make it, not an error, so an agent in a new install can say what to run.
"""
from __future__ import annotations

import asyncio

import pytest
from pydantic import AnyUrl

from trinity_local.mcp_server import handle_list_resources, handle_read_resource

CORE, LENS = "trinity://memories/core.md", "trinity://memories/lens.md"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    return tmp_path


def _read(uri: str) -> str:
    (content,) = asyncio.run(handle_read_resource(AnyUrl(uri)))
    assert content.mime_type == "text/markdown"
    return content.content


def test_both_are_listed_before_their_files_exist():
    """Adding or removing one is a deliberate change: agents store these addresses."""
    listed = asyncio.run(handle_list_resources())
    assert [str(r.uri) for r in listed] == [CORE, LENS]
    assert all(r.name and r.description and r.mimeType == "text/markdown" for r in listed)


def test_each_returns_its_file(home):
    (home / "core.md").write_text("identity", encoding="utf-8")      # one level above memories/, unlike its address
    (home / "memories").mkdir()
    (home / "memories" / "lens.md").write_text("paired tensions", encoding="utf-8")
    assert (_read(CORE), _read(LENS)) == ("identity", "paired tensions")


@pytest.mark.parametrize("uri", [CORE, LENS])
def test_a_missing_file_says_how_to_make_it(uri):
    assert "does not exist yet" in _read(uri) and "`trinity-local lens`" in _read(uri)


def test_damaged_bytes_are_shown_not_an_error(home):
    (home / "core.md").write_bytes(b"# Core \xff\xfe still here")
    assert _read(CORE).startswith("# Core \ufffd") and "still here" in _read(CORE)


def test_an_unknown_address_is_an_error():
    with pytest.raises(ValueError, match="Unknown Trinity resource"):
        asyncio.run(handle_read_resource(AnyUrl("trinity://not-a-thing")))
