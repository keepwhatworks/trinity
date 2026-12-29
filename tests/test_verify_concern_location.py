"""Every reader concern says where it is (res_207, 2026-11-08).

The catch meter found that 12-25% of concerns named any file or symbol in the diff they were about,
so most concerns could be neither acted on by the agent nor followed to what shipped, and the one
concern a test reproduced named nothing but a generic import. The readers now give, for each FAIL,
"<path>:<function or line>"; it reaches the card the agent reads and the local concern ledger. It is
optional: a reader that leaves it out keeps its vote (hq_107: a parse failure that correlates with
the verdict is a measurement bug)."""
from __future__ import annotations

import json
from types import SimpleNamespace

from trinity_local import verify as V
from trinity_local.commands.verify import render_card

IDS = ["a", "b"]


def _env(votes, why="w", where=None):
    d = {"votes": votes, "why": why}
    if where is not None:
        d["where"] = where
    return json.dumps(d)


class TestParse:
    def test_a_fail_keeps_its_location(self):
        votes, why, where = V._parse_read(_env({"a": "FAIL", "b": "PASS"}, where={"a": "calc.py:add"}), IDS)
        assert (votes, why, where) == ({"a": False, "b": True}, "w", {"a": "calc.py:add"})

    def test_a_location_for_a_pass_is_dropped(self):
        """MUTATION: drop the FAIL-only filter and a PASS's location is kept as a concern's."""
        _, _, where = V._parse_read(_env({"a": "FAIL", "b": "PASS"},
                                         where={"a": "calc.py:12", "b": "calc.py:add"}), IDS)
        assert where == {"a": "calc.py:12"}

    def test_the_format_lines_placeholder_is_not_a_location(self):
        """MUTATION: drop the placeholder check and an echoed format line reads as a location."""
        _, _, where = V._parse_read(_env({"a": "FAIL", "b": "PASS"}, where={"a": V.WHERE_PLACEHOLDER}), IDS)
        assert where == {}

    def test_a_read_without_where_keeps_its_vote(self):
        parsed = V._parse_read(_env({"a": "FAIL", "b": "PASS"}), IDS)
        assert parsed == ({"a": False, "b": True}, "w", {})
        assert V._parse_read(_env({"a": "FAIL", "b": "PASS"}), IDS) == ({"a": False, "b": True}, "w", {})

    def test_a_malformed_where_keeps_the_vote(self):
        for bad in (["calc.py:add"], "calc.py:add", {"a": 3}, {"a": "  "}):
            assert V._parse_read(_env({"a": "FAIL", "b": "PASS"}, where=bad), IDS)[0] == {"a": False, "b": True}
            assert V._parse_read(_env({"a": "FAIL", "b": "PASS"}, where=bad), IDS)[2] == {}

    def test_the_location_comes_from_the_envelope_that_carries_the_verdict(self):
        echo = _env({"a": "PASS|FAIL", "b": "PASS|FAIL"}, where={"a": "x.py:1"})   # the format line, echoed first
        text = echo + "\n" + _env({"a": "FAIL", "b": "PASS"}, where={"a": "calc.py:add"})
        assert V._parse_read(text, IDS)[2] == {"a": "calc.py:add"}


def test_the_prompt_asks_where_and_the_read_carries_it(monkeypatch, tmp_path):
    """MUTATION: stop passing `where` into the Read and the panel loses every location."""
    seen = []

    def fake(name, prompt, cwd, config, effort):
        seen.append(prompt)
        out = _env({"j": "FAIL"}, why="add now subtracts", where={"j": "calc.py:add"})
        return SimpleNamespace(stdout=out, stderr="", returncode=0, usage={}), SimpleNamespace(model=name, effort=None)
    monkeypatch.setattr(V, "_dispatch", fake)
    crit = [V.Criterion.from_dict({"id": "j", "kind": "judgment", "statement": "add adds", "blocking": True})]
    cfg = SimpleNamespace(providers={"codex": SimpleNamespace(enabled=True)})
    _, (read,) = V.read_panel(crit, "diff", "ctx", tmp_path, providers=("codex",), config=cfg)
    assert read.where == {"j": "calc.py:add"}
    assert '"where"' in seen[0] and V.WHERE_PLACEHOLDER in seen[0]
    assert "For each FAIL, say where: the file path as the diff shows it" in seen[0]


def test_where_is_asked_for_before_why():
    """A long `why` is where a reply gets cut off. With `where` after it, a cut inside `where` would lose a
    `why` that was whole. MUTATION: put `where` after `why` in the format line and this reds."""
    prompt = V._PROMPT.format(seat="s", code="x", context="c", diff="d", criteria="- j: s", vote_keys='"j": "PASS|FAIL"',
                              where_placeholder=V.WHERE_PLACEHOLDER)
    (fmt,) = [ln for ln in prompt.splitlines() if ln.startswith('{"votes"')]
    assert fmt.index('"votes"') < fmt.index('"where"') < fmt.index('"why"')
    json.loads(fmt)   # the format line itself is valid JSON


def test_the_ledger_and_the_card_carry_the_location(tmp_path, monkeypatch):
    """MUTATION: drop `where` from record_concerns, or from the card, and its assert reds."""
    home = tmp_path / "home"
    monkeypatch.setenv("TRINITY_HOME", str(home))
    reads = [V.Read(provider="codex", lab="openai", model="m", votes={"j": False}, passed=False, seconds=1.0,
                    why="add now subtracts", where={"j": "calc.py:add"}),
             V.Read(provider="antigravity", lab="google", model="m", votes={"j": False}, passed=False, seconds=1.0,
                    why="wrong sign")]
    panel = V.Panel(ran=True, votes={"codex": False, "antigravity": False})
    monkeypatch.setattr(V, "read_panel", lambda *a, **k: (panel, reads))
    out = V.verify([{"id": "j", "kind": "judgment", "statement": "add adds"}], "diff", "ctx", tmp_path)

    (row,) = [json.loads(l) for l in (home / "verify_concerns.jsonl").read_text().splitlines()]
    assert [(c["provider"], c["where"]) for c in row["concerns"]] == [("codex", "calc.py:add"), ("antigravity", None)]
    card = render_card(out)
    assert "openai at calc.py:add: add now subtracts" in card
    assert "google: wrong sign" in card
