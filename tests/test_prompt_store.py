"""The prompt store (prompt_store.py). It is the only copy of many prompts, so it is append-only,
and rows written by older versions have to keep loading."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from trinity_local.prompt_store import PromptNode, append_prompts, read_prompts, stored_prompts
from trinity_local.state_paths import made, prompt_nodes_path, prompts_dir


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRINITY_HOME", str(tmp_path / ".trinity"))
    return tmp_path / ".trinity"


def _node(i: str, text: str = "x", **more) -> PromptNode:
    return PromptNode(id=i, transcript_id="t", provider="claude", source_path="", turn_index=0, text=text,
                      created_at="2026-12-22T00:00:00+00:00", **more)


def test_no_store_reads_as_no_prompts(home):
    assert read_prompts() == [] and set(stored_prompts().versions) == set()


def test_every_field_survives_the_file():
    node = _node("p1", "line one\nline two\u2028and a separator \u00e9", timestamp="2026-12-01T00:00:00Z",
                 preceding_assistant_text="before", following_assistant_text="after", model="m", effort="high",
                 origin="headless")
    assert append_prompts([node]) == 1 and append_prompts([]) == 0
    assert read_prompts() == [node] and set(stored_prompts().versions) == {"p1"}
    assert len(prompt_nodes_path().read_text(encoding="utf-8").splitlines()) == 1, "one row is one line"


def test_appending_never_changes_the_bytes_already_there():
    append_prompts([_node("p1", "first")])
    before = prompt_nodes_path().read_bytes()
    append_prompts([_node("p1", "second"), _node("p2")])
    assert prompt_nodes_path().read_bytes().startswith(before)
    assert {n.id: n.text for n in read_prompts()} == {"p1": "second", "p2": "x"}, "the later row wins"


def test_rows_from_older_versions_load():
    """They carry a vector and fields since removed; the oldest lack model, effort and origin."""
    old = {"id": "p1", "transcript_id": "t", "provider": "claude", "source_path": "", "turn_index": 3,
           "text": 'he said "embedding": [1, 2] out loud', "embedding": [0.25, -1e-3] * 384,
           "created_at": "2026-05-01T00:00:00Z", "council_run_ids": [], "replay_value": 0.4}
    made(prompts_dir())
    prompt_nodes_path().write_text(json.dumps(old) + "\n" + json.dumps({**old, "id": "p2", "embedding": []},
                                                                        separators=(",", ":")) + "\n")
    one, two = read_prompts()
    assert one.text == two.text == old["text"] and one.turn_index == 3
    assert one.model is None and one.origin is None
    assert set(stored_prompts().versions) == {"p1", "p2"}


def test_an_older_version_can_load_what_this_one_writes():
    """1.7.407 builds its row with these fields required and drops, without a word, a row that lacks
    one: going back would hide every prompt saved since."""
    append_prompts([_node("p1")])
    row = json.loads(prompt_nodes_path().read_text())
    assert {"id", "transcript_id", "provider", "source_path", "turn_index", "text", "embedding", "created_at"} <= set(row)
    assert row["embedding"] == []


def test_a_line_cut_short_by_a_crash_is_not_a_stored_prompt():
    append_prompts([_node("p1")])
    with prompt_nodes_path().open("a") as f:
        f.write('\n[1]\n"x"\n{"id": "half"}\n{"id": "p2", "text": "cut he')
    assert [n.id for n in read_prompts()] == ["p1"]
    assert "p2" not in set(stored_prompts().versions), "so the next pass reads that prompt again"
    append_prompts([_node("p2"), _node("p3")])
    assert [n.id for n in read_prompts()] == ["p1", "p2", "p3"], "the next row must not be joined to the broken one"
    assert set(stored_prompts().versions) >= {"p1", "p2", "p3"}


def test_a_row_cut_after_an_inner_object_is_read_again_and_a_whole_last_row_is_not():
    """The two readers of the file disagreed: one skipped the row as broken, the other counted it as stored, so the
    prompt never came back. And a whole last row without its line end was stored twice."""
    whole = json.dumps({**_node("whole").to_dict(), "metadata": {"a": "{"}})
    cut = json.dumps({**_node("cut").to_dict(), "metadata": {"a": 1}})[:-1]
    assert cut.endswith("}")
    made(prompts_dir())
    prompt_nodes_path().write_text(cut + "\n" + whole, encoding="utf-8")
    assert set(stored_prompts().versions) == {"whole"} == {n.id for n in read_prompts()}


def test_an_id_that_is_no_id_costs_nothing_else():
    made(prompts_dir())
    prompt_nodes_path().write_text('{"id": [1], "text": "x"}\n{"id": {"a": 1}}\n' + json.dumps(_node("ok").to_dict()) + "\n", encoding="utf-8")
    assert [n.id for n in read_prompts()] == ["ok"]


def test_a_byte_that_is_not_text_costs_nothing_else():
    append_prompts([_node("p1")])
    with prompt_nodes_path().open("ab") as f:
        f.write(b'{"id":"bad","text":"\xff"}\n')
    append_prompts([_node("p2")])
    assert [n.id for n in read_prompts()] == ["p1", "p2"] and set(stored_prompts().versions) == {"p1", "bad", "p2"}


def test_two_processes_writing_at_once_do_not_mix_their_rows(home):
    write = ("import sys; from trinity_local.prompt_store import *\n"
             "for i in range(40): append_prompts([PromptNode(f'{sys.argv[1]}{i}-{j}', 't', 'claude', '', 0, 'x' * 9000, '')"
             " for j in range(5)])")
    running = [subprocess.Popen([sys.executable, "-c", write, name]) for name in "ab"]
    assert [p.wait(timeout=60) for p in running] == [0, 0]
    lines = prompt_nodes_path().read_text().splitlines()
    assert len(lines) == len({json.loads(line)["id"] for line in lines}) == 400


def test_a_row_waits_for_the_one_being_written(home):
    """The look at the last byte does not come in the middle of another program's write (1.8.0 on Linux, 2026-12-27)."""
    append_prompts([_node("first")])
    half = ("import fcntl, json, sys, time\nf = open(sys.argv[1], 'a')\nfcntl.flock(f, fcntl.LOCK_EX)\nrow = sys.argv[2]\n"
            "f.write(row[:20]); f.flush(); print('half', flush=True); time.sleep(0.7); f.write(row[20:] + '\\n')")
    other = subprocess.Popen([sys.executable, "-c", half, str(prompt_nodes_path()), json.dumps(_node("theirs").to_dict())], stdout=subprocess.PIPE)
    assert other.stdout.readline() == b"half\n"
    append_prompts([_node("ours")])
    other.wait(timeout=20)
    assert [json.loads(line)["id"] for line in prompt_nodes_path().read_text().splitlines()] == ["first", "theirs", "ours"]


def test_the_count_is_of_prompts_also_after_a_row_cut_short(home):
    append_prompts([_node("a")])
    with prompt_nodes_path().open("a") as f:
        f.write('{"id": "cut')
    assert append_prompts([_node("b")]) == 1
    assert [n.id for n in read_prompts()] == ["a", "b"]


def test_the_folder_from_before_launch_goes_on_being_used(home):
    """`status` renamed it, and a command that looks must change nothing."""
    (home / "memory").mkdir(parents=True)
    (home / "memory" / "prompt_nodes.jsonl").write_text(json.dumps(_node("p1").to_dict()) + "\n")
    assert [n.id for n in read_prompts()] == ["p1"]
    append_prompts([_node("p2")])
    assert [n.id for n in read_prompts()] == ["p1", "p2"] and not (home / "prompts").exists()


def test_a_first_prompt_is_stored_where_the_system_has_no_locks_and_no_folder_is_there(home, monkeypatch):
    """Native Windows: the folder was made on the way to the lock, and there is none."""
    monkeypatch.setitem(sys.modules, "fcntl", None)
    assert append_prompts([_node("p1")]) == 1 and [n.id for n in read_prompts()] == ["p1"]


@pytest.mark.parametrize("line", ['{"id": "p0", "text": "x", "turn_index": 1%s}' % ("0" * 5000), "[" * 200_000 + "]" * 200_000], ids=["long number", "deep nesting"])
def test_a_row_python_refuses_to_read_costs_nothing_else(line):
    made(prompts_dir())
    prompt_nodes_path().write_text(line + "\n")
    append_prompts([_node("ok")])
    assert [n.id for n in read_prompts()] == ["ok"] and set(stored_prompts().versions) == {"ok"}


def test_of_two_rows_with_the_same_words_the_one_with_the_answer_counts():
    """Two imports at once: one wrote the answered prompt, and the other the unanswered one after it."""
    append_prompts([_node("p1", following_assistant_text="the answer")])
    append_prompts([_node("p1")])
    assert [n.following_assistant_text for n in read_prompts()] == ["the answer"]
    append_prompts([_node("p1", "other words")])
    assert [n.text for n in read_prompts()] == ["other words"], "an edit is newer, answered or not"


@pytest.mark.skipif(sys.platform == "win32", reason="modes")
def test_only_this_account_may_read_the_prompts(home):
    home.mkdir(mode=0o755)
    append_prompts([_node("p1")])
    assert prompt_nodes_path().stat().st_mode & 0o777 == 0o600
    prompt_nodes_path().chmod(0o644)        # as an earlier version made it
    append_prompts([_node("p2")])
    assert prompt_nodes_path().stat().st_mode & 0o777 == 0o600
