"""Tests for raven.providers.reasoning -- recovering an orphaned </think>.

A backend run without a reasoning parser swallows the opening tag into its
prompt template, so the completion carries bare reasoning prose followed by a
lone closing tag and no opener to pair it with. ``split_orphan_think`` is the
one place that shape gets recognized and split; a paired block or no tag at
all must pass through untouched for the existing complete-block handlers.
"""

from __future__ import annotations

from raven.providers.reasoning import split_orphan_think


def test_orphan_close_tag_splits_reasoning_from_content():
    reasoning, content = split_orphan_think("raw reasoning text</think>\nfinal answer")

    assert reasoning == "raw reasoning text"
    assert content == "final answer"


def test_paired_complete_block_is_left_untouched():
    text = "<think>raw reasoning</think>\nfinal answer"

    assert split_orphan_think(text) == (None, text)


def test_no_closing_tag_is_left_untouched():
    text = "just a plain answer, no tags at all"

    assert split_orphan_think(text) == (None, text)


def test_orphan_thinking_variant_splits_too():
    reasoning, content = split_orphan_think("some reasoning</thinking>\nthe answer")

    assert reasoning == "some reasoning"
    assert content == "the answer"


def test_whitespace_only_prefix_strips_the_tag_without_a_reasoning_value():
    reasoning, content = split_orphan_think("   \n</think>\nthe answer")

    assert reasoning is None
    assert content == "the answer"


def test_content_after_the_tag_is_preserved_beyond_the_first_newline():
    reasoning, content = split_orphan_think("reasoning</think>\nline one\nline two")

    assert reasoning == "reasoning"
    assert content == "line one\nline two"


def test_only_a_single_leading_newline_is_dropped_from_content():
    reasoning, content = split_orphan_think("reasoning</think>\n\nblank line kept")

    assert reasoning == "reasoning"
    assert content == "\nblank line kept"


def test_content_without_a_leading_newline_is_unchanged():
    reasoning, content = split_orphan_think("reasoning</think>immediate answer")

    assert reasoning == "reasoning"
    assert content == "immediate answer"


def test_mismatched_think_open_thinking_close_is_left_untouched():
    text = "<think>raw reasoning</thinking>\nfinal answer"

    assert split_orphan_think(text) == (None, text)


def test_mismatched_thinking_open_think_close_is_left_untouched():
    text = "<thinking>raw reasoning</think>\nfinal answer"

    assert split_orphan_think(text) == (None, text)


def test_namespaced_orphan_close_tag_is_recognized():
    """Vendors prefix the tag with their own namespace (MiniMax: ``<mm:think>``).

    Which prefix a backend picked is not knowable in advance, so the pattern
    matches the shape rather than a list of spellings. Missing one costs a
    reasoning block rendered to the user as if it were the answer.
    """
    reasoning, content = split_orphan_think("raw reasoning text</mm:think>\nfinal answer")

    assert reasoning == "raw reasoning text"
    assert content == "final answer"


def test_prose_mentioning_a_close_tag_still_splits_only_on_the_tag():
    """The pattern stays anchored to a tag, not to the word inside it."""
    text = "the model writes think and thinking a lot\nno tags here"

    assert split_orphan_think(text) == (None, text)


def test_fenced_think_tags_are_ignored_by_split_and_blocks():
    from raven.providers.reasoning import think_blocks

    text = ">\n> ```xml\n> </think>\n> ```\nfinal answer"
    assert split_orphan_think(text) == (None, text)
    spans, has_open = think_blocks(text)
    assert spans == []
    assert has_open is False

    malformed = "> ```xml\n</think>\n\nafter container"
    reasoning, content = split_orphan_think(malformed)
    assert reasoning == "> ```xml"
    assert content == "\nafter container"


def test_list_item_fenced_think_tags_are_ignored_by_split_and_blocks():
    from raven.providers.reasoning import think_blocks

    text = "Example:\n\n- ```xml\n  </think>\n  ```\nAnswer follows"
    assert split_orphan_think(text) == (None, text)
    spans, has_open = think_blocks("- ```xml\n  <think>example</think>\n  ```")
    assert spans == []
    assert has_open is False


def test_reasoning_fence_helpers_cover_quote_prefix_variants():
    from raven.providers.reasoning import (
        _fence_marker,
        _fenced_spans,
        _line_has_quote_prefix,
        _quote_prefix,
        _strip_quote_prefix,
    )

    assert _quote_prefix("no quote") == ""
    assert _line_has_quote_prefix("plain", "") is True
    assert _line_has_quote_prefix(">", "> ") is True
    assert _line_has_quote_prefix(">\ttext", "> ") is True
    assert _line_has_quote_prefix(">text", "> ") is True
    assert _line_has_quote_prefix("x", "> ") is False

    assert _strip_quote_prefix("plain", "") == "plain"
    assert _strip_quote_prefix(">", "> ") == ""
    assert _strip_quote_prefix(">\ttext", "> ") == "text"
    assert _strip_quote_prefix(">text", "> ") == "text"
    assert _strip_quote_prefix("x", "> ") == "x"

    assert _fence_marker("> not a fence", quote_prefix="> ") is None
    assert _fence_marker("outside", quote_prefix="> ") is None

    text = ">\n> ```xml\n> </think>\nnot quoted\n> ```\n"
    spans = _fenced_spans(text)
    assert spans and text[spans[0][0] : spans[0][1]].startswith("> ```xml")
