"""A Gemini Takeout file is a flat list of prompts; ingest puts the conversations back together.

A gap of more than 30 minutes starts a new one. (Grouping by topic went with the embedding model
on 2026-12-22.)
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from trinity_local.ingest import (
    _gemini_parse_takeout_timestamp,
    _group_cells_into_sessions,
    parse_gemini_takeout_html,
)


def _outer_cell(href: str, prompt: str, ts: str, response: str) -> str:
    """Render one Takeout outer-cell. Matches the regex shape in ingest.py
    (outer-cell wraps mdl-grid → header-cell + 3 content-cells)."""
    return (
        '<div class="outer-cell mdl-cell mdl-cell--12-col mdl-shadow--2dp">'
        '<div class="mdl-grid">'
        '<div class="header-cell mdl-cell mdl-cell--12-col">'
        '<p class="mdl-typography--title">Gemini Apps<br></p></div>'
        '<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">'
        f'Prompted <a href="{href}">{prompt}</a><br>'
        f"{ts}"
        f"<p>{response}</p></div>"
        '<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1 mdl-typography--text-right"></div>'
        '<div class="content-cell mdl-cell mdl-cell--12-col mdl-typography--caption">'
        "<b>Products:</b><br>&emsp;Gemini Apps</div></div></div>"
    )


def test_a_gap_over_thirty_minutes_starts_a_new_session(tmp_path: Path):
    page = tmp_path / "MyActivity.html"
    page.write_text("<html><body>" + "".join(       # Takeout lists the newest first
        _outer_cell(f"https://gemini.google.com/app/{n}", f"question {n}", f"May 1, 2026, {at} AM EDT", f"answer {n}")
        for n, at in (("c", "10:30:00"), ("b", "9:20:00"), ("a", "9:00:00"))) + "</body></html>", encoding="utf-8")
    one, two = parse_gemini_takeout_html(page)
    assert [m.text for m in one.messages] == ["question a", "answer a", "question b", "answer b"]
    assert [m.text for m in two.messages] == ["question c", "answer c"]
    assert one.session_id == "gemini_takeout_a" and one.source_format_version == "2"
    assert one.metadata == {"cell_count": 2, "reconstruction": "time_proximity"}


def _dated_and_undated() -> list[dict]:
    a = _gemini_parse_takeout_timestamp("Apr 12, 2026, 3:34:31 PM EDT")
    b = _gemini_parse_takeout_timestamp("Apr 12, 2026, 3:40:00 PM EDT")
    assert a and a.endswith("Z") and b and b.endswith("Z")
    return [{"prompt": "p", "response": "r", "ts_iso": ts, "native_id": n} for n, ts in (("a", a), ("u", None), ("b", b))]


def test_a_cell_without_a_time_stands_alone_and_splits_nothing():
    """One used to crash the grouping: an aware time sorted against a naive datetime.max."""
    assert [[c["native_id"] for c in g] for g in _group_cells_into_sessions(_dated_and_undated())] == [["a", "b"], ["u"]]


def test_a_trailing_Z_is_read_where_fromisoformat_refuses_it(monkeypatch):
    """Stands in for 3.10's fromisoformat, which refuses `...Z`, on whatever interpreter runs the suite."""
    from trinity_local import ingest

    class Py310(datetime):
        @classmethod
        def fromisoformat(cls, s):
            if s.endswith("Z"):
                raise ValueError(f"Invalid isoformat string: {s!r}")
            return super().fromisoformat(s)

    monkeypatch.setattr(ingest, "datetime", Py310)
    a, _undated, b = _dated_and_undated()
    assert [len(g) for g in ingest._group_cells_into_sessions([a, b])] == [2]
