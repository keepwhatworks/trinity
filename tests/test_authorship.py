"""Which prompts did the user write (authorship.py; amd_0310, res_162)? Every drop rule on a
hand-built store, and the two properties the user's words depend on: a later quote of them is not
a paste, and the earliest copy of a text must still pass every other rule.
"""
from __future__ import annotations

from trinity_local.authorship import TEMPLATE_MIN_SESSIONS, classify, own_prompts
from trinity_local.prompt_store import PromptNode

LONG_MODEL_ANSWER = ("The streaming parser now reads each line lazily, keeps a bounded buffer of four "
                     "kilobytes, flushes on every newline boundary, and reports malformed rows to stderr "
                     "without stopping, so a single corrupt record can no longer abort an entire ingest run.")


def _n(i, tx, turn, text, ts, *, origin=None, before="", after="", provider="claude"):
    return PromptNode(id=f"p{i}", transcript_id=tx, provider=provider, source_path="", turn_index=turn,
                      text=text, created_at="2026-10-07T00:00:00+00:00", timestamp=ts,
                      preceding_assistant_text=before, following_assistant_text=after, origin=origin)


def _store() -> list[PromptNode]:
    return [
        _n(1, "t1", 0, "please make the parser stream instead of loading the whole file", "2026-05-01T10:00:00Z",
           after=LONG_MODEL_ANSWER),
        _n(2, "t2", 0, "run the nightly eval and report the numbers back", "2026-05-01T11:00:00Z", origin="headless"),
        _n(3, "t3", 0, "Another Claude session sent a message: <teammate-message teammate_id=x>done</teammate-message>",
           "2026-05-01T12:00:00Z"),
        _n(4, "t4", 0, "review all md files for consistency and fix what drifted, then test", "2026-05-02T09:00:00Z"),
        _n(5, "t4", 1, "review all md files for consistency and fix what drifted, then test", "2026-05-02T10:00:00Z"),
        _n(6, "t5", 0, "please make the parser stream instead of loading the whole file", "2026-05-03T09:00:00Z"),
        _n(7, "t6", 0, "critique this before I send it: " + LONG_MODEL_ANSWER, "2026-05-04T09:00:00Z"),
        # the assistant quotes the user's earlier words back LATER: the user's prompt is not a paste
        _n(8, "t7", 0, "I want the compression to be solely of me, the directions I push, so that versions of me "
                        "can explore the world and bring back what surprised them; keep the lens honest about it",
           "2026-05-05T09:00:00Z"),
        _n(9, "t7", 1, "ok", "2026-05-05T10:00:00Z",
           before="You said: I want the compression to be solely of me, the directions I push, so that versions of me "
                  "can explore the world and bring back what surprised them; keep the lens honest about it"),
        # an earliest copy that is itself headless stays dropped as headless, and its later copy is a copy
        _n(10, "t8", 0, "summarise the overnight council results into a short status note", "2026-05-06T09:00:00Z",
           origin="headless"),
        _n(11, "t9", 0, "summarise the overnight council results into a short status note", "2026-05-06T10:00:00Z"),
    ]


def test_each_drop_rule():
    dropped, own = classify(_store())
    assert "p1" not in dropped                                       # the user's own request
    assert dropped["p2"] == "headless"
    assert dropped["p3"] == "machine"
    assert "p4" not in dropped and dropped["p5"] == "repeat"       # the first copy in a session stays
    assert dropped["p6"] == "copy"                                   # a later copy elsewhere
    assert dropped["p7"] == "paste" and own["p7"].startswith("critique this before I send it")
    assert "p8" not in dropped                                       # quoted back later is NOT a paste
    assert dropped["p10"] == "headless" and dropped["p11"] == "copy"


def test_a_one_word_framing_survives_the_paste():
    store = _store()
    store.append(_n(12, "t10", 0, "Thoughts?\n" + LONG_MODEL_ANSWER, "2026-05-07T09:00:00Z"))
    dropped, own = classify(store)
    assert dropped["p12"] == "paste" and own["p12"] == "Thoughts?"


def _form(i, tx, name, score, issue, ts):
    return _n(i, tx, 0, f'Fix the visual issue for plan "{name}" ({score}/10). ISSUE: {issue} PRIORITY: high', ts)


def test_a_form_filled_in_across_sessions_is_a_template():
    """Found 2026-10-08: an automated loop's prompts, unique text but one skeleton, were kept as the
    founder (their sessions predate the entrypoint field). Later instances are templates; the
    earliest stays, as for copies."""
    forms = [_form(i, f"s{i}", f"plan-{i}", 5 + i % 5, f"issue number {i} in the {i}th room", f"2026-05-0{1 + i}T09:00:00Z")
             for i in range(TEMPLATE_MIN_SESSIONS)]
    dropped, _ = classify(forms)
    assert "p0" not in dropped
    assert all(dropped.get(f"p{i}") == "template" for i in range(1, TEMPLATE_MIN_SESSIONS))


def test_a_skeleton_in_fewer_sessions_is_kept():
    forms = [_form(i, f"s{i}", f"plan-{i}", 7, f"issue {i}", f"2026-05-0{1 + i}T09:00:00Z")
             for i in range(TEMPLATE_MIN_SESSIONS - 1)]
    assert classify(forms)[0] == {}


def test_own_prompts_keeps_the_users_words_and_changes_nothing_it_was_given():
    store = _store()
    before = [n.to_dict() for n in store]
    kept = {n.id: n.text for n in own_prompts(store)}
    assert set(kept) == {"p1", "p4", "p7", "p8", "p9"}
    assert kept["p7"].startswith("critique this before I send it") and LONG_MODEL_ANSWER not in kept["p7"]
    assert [n.to_dict() for n in store] == before


def test_an_old_row_takes_its_origin_from_the_transcript(tmp_path):
    """Rows stored before `origin` existed say None; while the CLI still has the file, it knows."""
    transcript = tmp_path / "s.jsonl"
    transcript.write_text('{"type": "user", "entrypoint": "sdk-cli", "message": {"role": "user"}}\n')
    row = _n(1, "t1", 0, "run the nightly eval and report the numbers back", "2026-05-01T11:00:00Z")
    assert classify([row])[0] == {}, "unknown is kept"
    row.source_path = str(transcript)
    assert classify([row])[0] == {"p1": "headless"}
