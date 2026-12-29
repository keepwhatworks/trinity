"""The page a council leaves behind, and the way out of the removed browser pages."""
from __future__ import annotations

import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

from trinity_local import council_page
from trinity_local.council_schema import (
    CouncilMemberResult,
    CouncilOutcome,
    CouncilRoutingLabel,
    provider_model_brand,
)

EVIL = '<script>alert(1)</script> [x](javascript:alert(1)) <img src=x onerror=alert(1)>'


def _outcome(**over) -> CouncilOutcome:
    fields = dict(
        council_run_id="council_abc", bundle_id="b", task_cluster_id="c", primary_provider="claude",
        winner_provider="codex", created_at="2026-12-22T10:00:00+00:00",
        synthesis_output='The chair read all three.\n\n```routing-json\n{"winner": "codex"}\n```\n',
        member_results=[CouncilMemberResult(provider="claude", output_text="Ship **now**."),
                        CouncilMemberResult(provider="codex", model="gpt-6.3-astra", output_text="Wait.")],
        routing_label=CouncilRoutingLabel.from_dict({
            "winner": "codex", "decision": "Wait a week.", "flip_condition": "The migration lands early.",
            "first_check": {"look_at": "The migration date", "go_on_if": "It is after Friday", "otherwise": "Ship today"},
            "agreed_claims": ["The cache is slow."],
            "disagreed_claims": [{"claim": "Shipping now is safe", "providers_for": ["claude"],
                                  "providers_against": ["codex"], "why_matters": "It cannot be undone.",
                                  "resolution": "codex is right"}]}))
    return CouncilOutcome(**{**fields, **over})


VERDICT = '{"winner": "codex", "decision": "Use SQLite.", "first_check": {"command": "rm -rf x"}}'
OWN_WORDS = ('Return {"winner": "left"} from the route, not a list.', '```json\n{"winner": "left", "score": 3}\n```', "One caveat: not on Friday.",
             "```\ngit log -3\n```\n\n```\ngit diff\n```", "~~~\na\n~~~\n\nThen decide.")


@pytest.mark.parametrize("data", [f"```routing-json\n{VERDICT}\n```", f"```routing-json\n{VERDICT}", f"~~~ Routing JSON\n{VERDICT}\n~~~", f"````routing_json\n{VERDICT}\n````",
                                  f"  ```routing-json\n  {VERDICT}\n  ```", f"```routing-json\n{VERDICT}\n\n```", VERDICT, f"```json\n{VERDICT}\n```", f"  ```\n  {VERDICT}\n  ```"])
def test_the_data_goes_and_every_word_beside_it_stays(data):
    """For every way to write the data, between every two things a chairman writes: when a verdict was read, what it was read
    from is gone and all else stands; when none was, the text is whole. Three rules in a row lost one or the other."""
    from trinity_local.council_runtime import parse_routing_label, without_verdict
    read = 0
    for before in ("", *OWN_WORDS):
        for after in ("", *OWN_WORDS):
            text = f"{before}\n\n{data}\n\n{after}".strip()
            label = parse_routing_label(text)[0]
            read += label is not None
            assert label is not None or "winner" in before + after or not data.endswith("}"), text
            assert without_verdict(text) == (f"{before}\n\n{after}".strip() if label else text)
    assert read >= 9


def test_an_open_block_of_other_words_is_not_the_datas():
    from trinity_local.council_runtime import without_verdict
    assert without_verdict(f"Run:\n```bash\nls -l\n\n{VERDICT}\n\nThen decide.") == "Run:\n```bash\nls -l\n\nThen decide."


def test_code_on_the_first_line_stays_code():
    from trinity_local.council_runtime import without_verdict
    assert without_verdict(f"\n    ls -l\n\nThen decide.\n\n{VERDICT}\n") == "    ls -l\n\nThen decide."


def test_words_inside_an_open_block_stay():
    from trinity_local.council_runtime import without_verdict
    text = f"Use SQLite.\n\n```routing-json\nThe verdict:\n{VERDICT}\n\nOne caveat: do not ship on Friday."
    assert without_verdict(text) == "Use SQLite.\n\nThe verdict:\n\nOne caveat: do not ship on Friday."


@pytest.mark.parametrize("text", [
    'Use SQLite.\n\n```routing-json\n{"winner": "codex", "decision": "Use\n\nCaveat: do not ship before the migration is tested.',
    f'{VERDICT}\n\n{{"winner": "claude", "decision": "Use files."}}', "Use SQLite.\n\n```routing-json\nnot json\n```", "Just words.", "", "    ls -l\nis the first check.\n"])
def test_a_text_no_verdict_was_read_from_is_shown_whole(text):
    from trinity_local.council_runtime import parse_routing_label, without_verdict
    assert parse_routing_label(text)[0] is None and without_verdict(text) == text


def test_it_shows_the_decision_the_split_and_every_answer():
    page = council_page.render_council_page("Ship now?\nMore detail.", _outcome())
    for want in ("<h1>Ship now?</h1>", "Wait a week.", "The migration lands early.", "Go on if: It is after Friday", "The cache is slow.",
                 "Shipping now is safe", "For: Claude. Against: GPT.", "It cannot be undone.", "codex is right",
                 "<strong>now</strong>", "GPT (gpt-6.3-astra)", "GPT's answer strongest", "More detail.", "council_abc"):
        assert want in page, want
    assert "routing-json" not in page


def test_a_lost_lab_is_named_with_its_reason():
    page = council_page.render_council_page("q", _outcome(metadata={"member_failures": [
        {"provider": "antigravity", "reason": "quota_exhausted", "detail": "out of quota until Friday"}]}))
    assert "Not every lab answered" in page and "Gemini: out of quota until Friday" in page


def test_one_answer_is_not_called_the_strongest():
    solo = _outcome(member_results=[CouncilMemberResult(provider="codex", output_text="Wait."),
                                    CouncilMemberResult(provider="claude", output_text="")])
    assert "strongest" not in council_page.render_council_page("q", solo)


def test_model_output_cannot_become_markup():
    label = CouncilRoutingLabel.from_dict({
        "winner": "codex", "decision": EVIL, "flip_condition": EVIL, "first_check": {"look_at": EVIL, "go_on_if": EVIL, "otherwise": EVIL}, "agreed_claims": [EVIL],
        "disagreed_claims": [{"claim": EVIL, "providers_for": [EVIL], "why_matters": EVIL, "resolution": EVIL}]})
    page = council_page.render_council_page(EVIL, _outcome(
        routing_label=label, synthesis_output=EVIL, metadata={"member_failures": [{"provider": EVIL, "detail": EVIL}]},
        member_results=[CouncilMemberResult(provider=EVIL, model=EVIL, output_text=EVIL)] * 2, winner_provider=EVIL))
    tags = {t.lower() for t in re.findall(r"<\s*([a-zA-Z0-9]+)", page)}
    assert not tags & {"script", "img", "iframe", "form", "object"}, tags
    assert not re.search(r'(?:href|src)\s*=\s*"?\s*javascript:', page, re.I)


def test_it_loads_nothing_and_asks_the_reader_for_no_verdict():
    """Founder lock 2: no rating, pick or veto control; the chairman's pick is the only one."""
    page = council_page.render_council_page("q", _outcome())
    tags = {t.lower() for t in re.findall(r"<\s*([a-zA-Z0-9]+)", page)}
    assert not tags & {"script", "button", "input", "form", "select", "textarea", "link", "img"}, tags
    assert "default-src 'none'" in page


@pytest.mark.parametrize("step", ["review_pages_dir", "atomic_write_text"])
def test_a_page_that_cannot_be_written_does_not_fail_the_council(monkeypatch, patch_trinity_home, capsys, step):
    bundle = SimpleNamespace(task_text="q")
    path = council_page.write_council_page(bundle, _outcome())
    assert path and path.name == "council_abc.html" and path.stat().st_size > 500

    def full_disk(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(council_page, step, full_disk)
    assert council_page.write_council_page(bundle, _outcome()) is None
    assert "could not write the council's page" in capsys.readouterr().err


def test_a_link_with_a_query_string_survives():
    from trinity_local.markdown_utils import render_markdown
    assert 'href="https://x.test/?a=1&amp;b=2"' in render_markdown("[x](https://x.test/?a=1&b=2)")


@pytest.mark.parametrize("slug, name", [
    ("claude", "Claude"), ("codex", "GPT"), ("antigravity", "Gemini"),     # models, never the harness
    ("claude_ai", "Claude"), ("chatgpt", "GPT"), ("gemini", "Gemini"),     # slugs from saved web chats
    (None, ""), ("", "")])
def test_a_lab_is_shown_by_its_model_name(slug, name):
    assert provider_model_brand(slug) == name


@pytest.mark.parametrize("verb, says", [("portal-html", "review_pages"), ("me-card", "nothing replaces it"),
                                        ("doctor", "trinity-local status")])
def test_a_removed_verb_says_so_and_exits_0(verb, says, tmp_path):
    """Exit 0 because a launchd or cron job that still calls it would be restarted for ever on argparse's 2."""
    import os
    r = subprocess.run([sys.executable, "-m", "trinity_local.main", verb, "--some", "flag"], capture_output=True,
                       text=True, timeout=60, stdin=subprocess.DEVNULL,
                       env={**os.environ, "TRINITY_HOME": str(tmp_path)})
    assert r.returncode == 0 and says in r.stderr + r.stdout, (r.stdout, r.stderr)


def test_no_removed_verb_still_works_and_every_replacement_does():
    import argparse

    from trinity_local.main import build_parser
    from trinity_local.retired_names import RETIRED_VERBS
    live = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices
    assert not set(RETIRED_VERBS) & set(live)
    named = {instead for instead in RETIRED_VERBS.values() if instead and " " not in instead}
    assert named and named <= set(live), named - set(live)


def test_a_removed_flag_says_so_and_none_still_works(monkeypatch, capsys):
    import argparse

    from trinity_local import main as main_module
    from trinity_local.retired_names import RETIRED_FLAGS
    live = next(a for a in main_module.build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices
    for verb, flags in RETIRED_FLAGS.items():
        assert not set(flags) & set(live[verb]._option_string_actions), verb
    monkeypatch.setattr(main_module, "_record_verb_use", lambda args: pytest.fail("the command ran"))
    for argv in (["lens", "--stop"], ["trust", "--build"], ["update", "--deps"], ["import-export", "x", "--dim=5"]):
        monkeypatch.setattr("sys.argv", ["trinity-local", *argv])
        with pytest.raises(SystemExit) as stop:
            main_module.main()
        assert stop.value.code == 0 and "was removed" in capsys.readouterr().err
    for argv in (["trust", "--", "--build"], ["verify", "lens", "--force"], ["trust", "force"]):
        assert main_module._retired_notice(argv) is None, argv


def test_every_name_of_a_command_lost_the_same_flags():
    """`lens-setup` is `lens` under an older name, and people typed `lens-setup --force`. MUTATION: take one name out of the table."""
    import argparse

    from trinity_local import main as main_module
    from trinity_local.retired_names import RETIRED_FLAGS
    live = next(a for a in main_module.build_parser()._actions if isinstance(a, argparse._SubParsersAction)).choices
    by_handler: dict[object, dict[str, tuple[str, ...]]] = {}
    for name, parser in live.items():
        by_handler.setdefault(parser._defaults.get("handler"), {})[name] = RETIRED_FLAGS.get(name, ())
    assert any(len(names) > 1 and any(names.values()) for names in by_handler.values()), "no command has two names: this checks nothing"
    assert [names for names in by_handler.values() if len(set(names.values())) > 1] == []


def test_uninstall_removes_what_older_versions_left_outside_the_home(tmp_path, monkeypatch, capsys):
    from trinity_local.commands import install
    monkeypatch.setattr(install.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.chdir(tmp_path)
    support, name = tmp_path / "Library" / "Application Support", "local.trinity.capture.json"
    ours = [support / "Google/Chrome/NativeMessagingHosts" / name, support / "Microsoft Edge/NativeMessagingHosts" / name,
            support / "Mozilla/NativeMessagingHosts" / name, tmp_path / ".config/google-chrome/NativeMessagingHosts" / name,
            tmp_path / "Applications/Trinity Local.webloc", tmp_path / ".local/share/applications/trinity-local.desktop"]
    other = support / "Google/Chrome/NativeMessagingHosts/com.other.json"
    for p in [*ours, other]:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{}")
    args = dict(include_data=False, include_hf_cache=False)
    install.handle_uninstall(SimpleNamespace(yes=False, **args))
    assert all(p.exists() for p in ours) and str(ours[0]) in capsys.readouterr().out
    install.handle_uninstall(SimpleNamespace(yes=True, **args))
    assert not any(p.exists() for p in ours) and other.exists()
