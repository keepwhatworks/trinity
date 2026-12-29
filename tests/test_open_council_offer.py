"""The offer to open a finished council's page (mcp_server._maybe_offer_open_council)."""
from __future__ import annotations

def test_open_council_disabled_by_env(monkeypatch, tmp_path):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.setenv("TRINITY_OPEN_COUNCIL_PROMPT", "0")
    from trinity_local.mcp_server import _maybe_offer_open_council
    assert _maybe_offer_open_council("council_x", "/tmp/p.html") is None


def test_open_council_accept_opens_once(monkeypatch, tmp_path):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.setenv("TRINITY_OPEN_COUNCIL_PROMPT", "1")
    opened: list[str] = []
    monkeypatch.setattr("trinity_local.mcp_features.elicit", lambda m, s: {"open": True})
    monkeypatch.setattr("trinity_local.notifications.open_path", lambda p: opened.append(p) or True)
    from trinity_local.mcp_server import _maybe_offer_open_council
    rec = _maybe_offer_open_council("council_y", "/tmp/page.html")
    assert rec == {"opened": True, "review_path": "/tmp/page.html"} and opened == ["/tmp/page.html"]
    # asked at most once per council — the marker blocks the re-poll.
    assert _maybe_offer_open_council("council_y", "/tmp/page.html") is None


def test_open_council_degrades_to_text_when_unsupported(monkeypatch, tmp_path):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.setenv("TRINITY_OPEN_COUNCIL_PROMPT", "1")
    monkeypatch.setattr("trinity_local.mcp_features.elicit", lambda m, s: None)  # no client support
    from trinity_local.mcp_server import _maybe_offer_open_council
    rec = _maybe_offer_open_council("council_z", "/tmp/p.html")
    assert rec["kind"] == "text" and rec["cta"] == "/tmp/p.html"


def test_open_council_decline_does_not_open(monkeypatch, tmp_path):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.setenv("TRINITY_OPEN_COUNCIL_PROMPT", "1")
    monkeypatch.setattr("trinity_local.mcp_features.elicit", lambda m, s: {"open": False})
    monkeypatch.setattr("trinity_local.notifications.open_path",
                        lambda p: (_ for _ in ()).throw(AssertionError("must not open on decline")))
    from trinity_local.mcp_server import _maybe_offer_open_council
    assert _maybe_offer_open_council("council_w", "/tmp/p.html") == {"opened": False}


def test_completed_status_returns_link_without_confirmation(monkeypatch, tmp_path):
    import asyncio
    import json
    from trinity_local import mcp_server

    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.delenv("TRINITY_OPEN_COUNCIL_PROMPT", raising=False)
    calls = []
    page = tmp_path / "review.html"
    page.write_text("<p>the council")
    monkeypatch.setattr("trinity_local.mcp_features.elicit",
                        lambda *a, **k: calls.append("dialog") or {"open": True})
    monkeypatch.setattr("trinity_local.notifications.open_path",
                        lambda *a: calls.append("browser"))
    monkeypatch.setattr(mcp_server, "_lookup_council_status", lambda _: {
        "status": "completed", "review_path": str(page)})
    result = asyncio.run(mcp_server._get_council_status({"council_run_id": "council_quiet"}))
    payload = json.loads(result[0]["text"])
    assert payload["status"] == "completed"
    assert payload["open_council"]["cta"] == str(page)
    assert calls == []
    page.unlink()
    gone = json.loads(asyncio.run(mcp_server._get_council_status({"council_run_id": "council_other"}))[0]["text"])
    assert gone["review_path"] is None and "open_council" not in gone, "a link to a page that is not there"


def test_open_council_rejects_path_traversal_id(monkeypatch, tmp_path):
    """The council_run_id is joined into a filesystem path — a crafted id must be
    rejected before any path build / open (security review, 2026-06-16)."""
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    monkeypatch.delenv("TRINITY_OPEN_COUNCIL_PROMPT", raising=False)
    monkeypatch.setattr("trinity_local.notifications.open_path",
                        lambda p: (_ for _ in ()).throw(AssertionError("opened a traversal path")))
    monkeypatch.setattr("trinity_local.mcp_features.elicit",
                        lambda m, s: (_ for _ in ()).throw(AssertionError("elicited on a crafted id")))
    from trinity_local.mcp_server import _maybe_offer_open_council
    # Rejected even when a review_path is supplied (the id guard is first).
    for bad in ("../../etc/passwd", "council/../x", "a/b", "..", "x.y", "a b", ""):
        assert _maybe_offer_open_council(bad, "/tmp/legit.html") is None
