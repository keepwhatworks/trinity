"""What Gemini's read of 1.8.0 found that was still true of main (2026-12-27); Claude and Codex had read the same code."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from trinity_local import children, council_runtime, dispatch_errors, lens, providers, verify
from trinity_local.config import load_config
from trinity_local.council_schema import CouncilRoutingLabel, normalize_provider_slug
from trinity_local.mcp_server import members_from_responses
from trinity_local.providers import ProviderResult

F = "```"


def _ask_with(monkeypatch, tmp_path, answers):
    """lens._ask over fake providers; returns [(name, effort, clean_completion)] as they were asked."""
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path))
    asked = []

    class Fake:
        clean_completion = False

        def __init__(self, config):
            self.config = config

        def run(self, prompt, cwd):
            asked.append((self.config.name, self.config.effort, self.clean_completion))
            got = answers[min(len(asked), len(answers)) - 1]
            if isinstance(got, BaseException):
                raise got
            return ProviderResult(self.config.name, *got)
    monkeypatch.setattr(providers, "make_provider", Fake)
    return asked


def test_a_lens_build_has_no_tools_while_it_reads_what_others_wrote(monkeypatch, tmp_path):
    asked = _ask_with(monkeypatch, tmp_path, [("an answer", "", 0)])
    assert lens._ask("q", quick=True) == "an answer" and lens._ask("q") == "an answer"
    assert asked[0] == ("claude", "low", True) and asked[1][2] is True and asked[1][1] != "low"


def test_ctrl_c_during_a_lens_build_asks_no_other_lab(monkeypatch, tmp_path):
    asked = _ask_with(monkeypatch, tmp_path, [children.Stopped(), ("an answer", "", 0)])
    with pytest.raises(children.Stopped):
        lens._ask("q")
    assert len(asked) == 1


def test_a_usage_wall_met_by_the_lens_is_remembered(monkeypatch, tmp_path):
    asked = _ask_with(monkeypatch, tmp_path, [("You've hit your usage limit. Try again at 4:12 AM.", "", 0), ("an answer", "", 0)])
    assert lens._ask("q") == "an answer" and lens._ask("q") == "an answer"
    assert [name for name, *_ in asked].count("claude") == 1, asked


def test_a_usage_notice_after_a_warning_is_still_one():
    kind = dispatch_errors.quota_banner_kind
    assert kind("Warning: 256-color support not detected\nYou've hit your usage limit. Try again at 4:12 AM.")
    assert kind("Warning: the code never checks that you've hit your usage limit.\nFix that first.") is None
    assert kind("Warning: 256-color support not detected") is None


def test_a_failed_claude_run_behind_an_indented_line_is_a_failure():
    got = providers.parse_claude_json('Notice\n  {"type":"result","is_error":true,"result":"Credit limit"}')
    assert got and got["is_error"] and got["text"] == "Credit limit"


def test_a_brace_in_the_prose_does_not_hide_the_verdict():
    label, error = council_runtime.parse_routing_label(
        f'## Decision\nUse `{{` here.\n\n{F}json\n{{"winner":"claude","decision":"ok","agreed_claims":[],"disagreed_claims":[]}}\n{F}')
    assert error is None and label.winner == "claude" and label.decision == "ok"


@pytest.mark.parametrize("before", ["", f"{F}json\n", "Use `{` here.\n"])
def test_a_winner_inside_a_verdict_that_is_cut_off_is_not_the_verdict(before):
    cut = '{"winner":"claude","decision":"x","facets":[{"name":"speed","winner":"codex"}],"agreed_cla'
    assert council_runtime.parse_routing_label(before + cut)[0] is None


def test_a_brace_and_a_quotation_in_the_prose_do_not_hide_the_verdict():
    label, _ = council_runtime.parse_routing_label('He wrote { "like this and went on.\n{"winner":"claude","decision":null,'
                                                   '"flip_condition":null,"agreed_claims":[],"disagreed_claims":[]}')
    assert label and label.winner == "claude"


def test_an_approval_in_a_fence_with_windows_line_ends_counts():
    text = f'{F}json\r\n{{"votes": {{"c": "PASS"}}, "where": {{}}, "why": ""}}\r\n{F}'
    assert verify._parse_votes(text, ["c"])[0] == {"c": True}


def test_a_reading_given_as_a_json_list_loses_no_row():
    for reply in ('[\n{"pair":"0"},\n{"pair":"1"}\n]', '[{"pair":"0"},{"pair":"1"}]', 'Pairs [2]:\n[{"pair":"0"},\n {"pair":"1"}]',
                  '{"pair":"0","of":[{"pair":"9"}]}\n{"pair":"1"}'):
        assert [r["pair"] for r in lens._json_lines(reply, "pair", "x")] == ["0", "1"], reply
    with pytest.raises(lens.LensError):
        lens._json_lines('[\n{"pair":"0"},\n{"pair":"1', "pair", "x")


@pytest.mark.parametrize("around", ["[Summary] Pairs:\n%s", "%s\n(see [d1])", "- [ ] two poles each\n%s", "%s"])
def test_brackets_around_the_tensions_do_not_end_the_build(monkeypatch, around):
    row = {"pole_a": "a", "pole_b": "b", "verdict": "preserve_as_ordering", "tension_decisions": ["d1"]}
    monkeypatch.setattr(lens, "_ask", lambda prompt, *, quick=False: around % json.dumps([row]))
    decision = lens.Decision("d1", "a", "b", "chose", "s", "said so", "c1")
    assert len(lens._read_tensions([decision])[1]) == 1


@pytest.mark.parametrize("reply", ['[{"pole_a": "a", "tension_decisions": []', "no list", "see [d1]", "- [ ] two poles each", '{"tensions": []', ""])
def test_a_list_of_tensions_that_is_cut_off_or_missing_is_no_reading(monkeypatch, reply):
    monkeypatch.setattr(lens, "_ask", lambda prompt, *, quick=False: reply)
    with pytest.raises(lens.LensError):
        lens._read_tensions([])


@pytest.mark.parametrize("reply", ["[]", f"{F}json\n[]\n{F}", "None of them hold.\n\n[ ]"])
def test_an_empty_list_of_tensions_is_an_answer(monkeypatch, reply):
    monkeypatch.setattr(lens, "_ask", lambda prompt, *, quick=False: reply)
    assert lens._read_tensions([]) == ([], [])


def test_an_answer_that_is_missing_is_not_the_word_none():
    assert members_from_responses([{"provider": "claude", "content": None}])[0].output_text == ""


def test_a_lab_named_with_a_capital_is_that_lab():
    assert [normalize_provider_slug(s) for s in ("Gemini", "GPT", "Claude", "Codex", "MyOwn")] == ["antigravity", "codex", "claude", "codex", "MyOwn"]
    assert CouncilRoutingLabel.from_dict({"winner": "Gemini"}).winner == "antigravity"
    assert verify.panel_members("Claude,Gemini") == ("claude", "antigravity")


def test_the_config_cannot_make_claude_answer_in_another_form(monkeypatch, tmp_path):
    import dataclasses
    seen = []
    monkeypatch.setattr(providers.BaseProvider, "_run_command", lambda self, command, *a, **k: seen.append(command))
    conf = load_config(required=False).providers["claude"]
    providers.make_provider(dataclasses.replace(conf, args=["--output-format", "text"])).run("q", tmp_path)
    assert seen[0].count("--output-format") == 1 and seen[0][seen[0].index("--output-format") + 1] == "json"


@pytest.mark.parametrize("name, echo", [("antigravity", None), ("codex", "foo")])
def test_only_codex_says_its_model_on_stderr(monkeypatch, tmp_path, name, echo):
    monkeypatch.setattr(children, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="ok", stderr="model: foo"))
    monkeypatch.setattr(providers.BaseProvider, "_ensure_binary", lambda self: None)     # a CI machine has no lab's program
    got = providers.make_provider(load_config(required=False).providers[name])._run_command(["x"], tmp_path)
    assert got.model_echo == echo
