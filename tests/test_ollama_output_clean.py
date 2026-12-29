"""Guards for clean_ollama_output (v1.7.94).

Raw `ollama run` stdout from a reasoning model carries (a) the full
chain-of-thought, (b) a "...done thinking." sentinel, then (c) the answer, plus
ANSI spinner/cursor escape bytes emitted even to a pipe. The cleaner must leave
ONLY the final answer so a local council member is comparable to a flagship and
the chairman's context isn't polluted with terminal garble.
"""
import pytest

from trinity_local.providers import clean_ollama_output


def test_drops_thinking_keeps_answer():
    raw = "Thinking...\nThe user wants a pick. Weigh options.\n...done thinking.\n\nRecommend: **(b)**. Done."
    out = clean_ollama_output(raw)
    assert out == "Recommend: **(b)**. Done."


def test_strips_ansi_and_control_bytes():
    raw = "\x1b[?25l\x1b[1G⠋ \x1b[K\x1b[?25h...done thinking.\n\nHELLO"
    out = clean_ollama_output(raw)
    assert out == "HELLO"
    assert "\x1b" not in out


def test_a_models_words_cannot_steer_the_terminal(capsys):
    """MUTATION: take `]` out of the pattern and an answer sets the reader's clipboard."""
    from trinity_local.utils import for_terminal
    said = "a\x1b]52;c;cm0gLXJmIH4=\x07b\x1b[2Jc\rd\x9b1me\r\n\tf\x1b]0;title\x1b\\g"
    assert for_terminal(said) == clean_ollama_output(said) == "abcd1me\n\tfg"


def test_nothing_a_lab_prints_is_slow_to_read():
    """Eight thousand codes without an end held the server for nine seconds: a pattern looked for the end of each one to the
    last letter. Every reader of a lab's words, on a flood of whatever its patterns begin with."""
    import time

    from trinity_local import council_runtime, dispatch_errors, lens, markdown_utils, utils, verify
    from trinity_local.providers import not_an_answer, parse_claude_json, parse_codex_usage, parse_model_echo
    readers = [parse_claude_json, parse_codex_usage, parse_model_echo, dispatch_errors.parse_unavailable_model, dispatch_errors.parse_retry_after,
               council_runtime.parse_synthesis_sections, lambda text: lens._json_lines(text, "a", "x"), utils.for_terminal, clean_ollama_output, utils.safe_error_message, not_an_answer, dispatch_errors.last_lines, dispatch_errors.quota_banner_kind,
               council_runtime.parse_routing_label, council_runtime.without_verdict, markdown_utils.render_markdown,
               lens._portrait_in, lens._list_in, lambda text: verify._parse_read(text, ["c"]), lambda text: council_runtime._read_verdict(text)]
    slow = []
    for piece in ("\x1b]", "\x1b[", "\x1bP1", "{", '{"', '{"a":', "[", "[{", '[{"a":', '{"votes":{"c":', "```\n", "~~~", "`", "'", '"', "<think>", "**", "](", " ", "\n", " \n", "\n\n ", "error ", "I ",
                  "you ", "a", "/a", "0", '"votes":', '{"votes":', '"winner":', "```routing-json\n", "| a ", "# ", "- ", "\\"):
        text = piece * (40_000 // len(piece))
        for reader in readers:
            t0 = time.process_time()
            try:
                reader(text)
            except lens.LensError:
                pass            # "this cannot be read" is an answer
            except RecursionError:
                slow.append(f"{reader.__code__.co_filename.rsplit('/', 1)[-1]}:{reader.__code__.co_firstlineno} {reader.__name__} on {piece!r}: gives up")
            if (took := time.process_time() - t0) > 1.5:
                slow.append(f"{reader.__code__.co_filename.rsplit('/', 1)[-1]}:{reader.__code__.co_firstlineno} {reader.__name__} on {piece!r}: {took:.1f} s for 40,000 letters")
    assert not slow, "\n".join(slow)


def test_removes_think_tags():
    raw = "<think>internal reasoning here</think>The answer is 42."
    out = clean_ollama_output(raw)
    assert out == "The answer is 42."
    assert "reasoning" not in out


def test_no_sentinel_returns_cleaned_full_text():
    # A non-reasoning model (no sentinel) — keep everything, just de-ANSI.
    raw = "\x1b[?25lPlain answer with no thinking.\x1b[?25h"
    assert clean_ollama_output(raw) == "Plain answer with no thinking."


def test_last_sentinel_wins():
    # "done thinking." could appear inside the trace: only a line of its own ends it.
    raw = "Thinking...\nstep one done thinking. about it\n...done thinking.\n\nFinal answer."
    assert clean_ollama_output(raw) == "Final answer."


def test_empty_passthrough():
    assert clean_ollama_output("") == ""
    assert clean_ollama_output(None) is None


@pytest.mark.parametrize("answer", [
    "Ollama prints a line when it is done thinking.", "Look for the words done thinking. Then cut there.", "Strip `<think>x</think>` from the reply before you save it."])
def test_an_answer_about_the_thinking_mark_is_whole(answer):
    """The words were cut wherever they stood: an answer that ended in them was empty, and nobody was told."""
    assert clean_ollama_output(answer) == answer
    assert clean_ollama_output(f"Thinking...\nWhat do they want?\n...done thinking.\n\n{answer}") == answer
    assert clean_ollama_output(f"Thinking...What do they want?...done thinking.\n\n{answer}") == answer, "with no line end of its own"
    assert clean_ollama_output(f"<think>What do they want?</think>\n{answer}") == answer
    assert clean_ollama_output(f"<think>One.</think>\n\n<think>Two.</think>\n{answer}") == answer
