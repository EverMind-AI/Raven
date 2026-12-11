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


def test_compact_container_fence_shapes_keep_think_tags_literal():
    from raven.providers.reasoning import think_blocks

    cases = [
        "> - ```xml\n>   <think>hidden</think>\n>   ```\n",
        "- > ```xml\n  > <think>hidden</think>\n  > ```\n",
        "- - ```xml\n    <think>hidden</think>\n    ```\n",
        "  > ```xml\n  > <think>hidden</think>\n> ```\n",
    ]
    for fenced in cases:
        spans, has_open = think_blocks(fenced)
        assert spans == []
        assert has_open is False
        assert split_orphan_think("Example:\n\n" + fenced + "Answer follows") == (
            None,
            "Example:\n\n" + fenced + "Answer follows",
        )


def test_reasoning_fence_continuation_and_literal_prefix_fallbacks():
    from raven.providers.reasoning import (
        _fenced_spans,
        _has_matching_closer,
        _line_has_quote_prefix,
        _parse_container_markers,
        _strip_quote_prefix,
    )

    # qindent (0-3 spaces before quote marker) and closer indent variation.
    text = "  > ```xml\n  > <think>x</think>\n> ```\n"
    spans = _fenced_spans(text)
    assert spans == [(0, len(text))]

    # List continuation by indentation width (no repeated list marker).
    list_text = "- ```xml\n  <think>x</think>\n  ```\n"
    assert _fenced_spans(list_text) == [(0, len(list_text))]

    # Malformed container line falls back to scanning until a prefixed closer.
    malformed = "> ```xml\nno-prefix\n> ```\n"
    assert _fenced_spans(malformed) == [(0, len(malformed))]
    lines = malformed.splitlines(keepends=True)
    assert _has_matching_closer(lines, 1, fence_len=3, fence_char="`", prefix="> ") == 2

    # Empty prefix fallback behavior.
    assert _line_has_quote_prefix("plain", "") is True
    assert _strip_quote_prefix("plain", "") == "plain"

    # Marker parser: non-fence rest returns no fence prefix.
    assert _parse_container_markers("- not a fence\n", require_fence=True) == []
    assert _parse_container_markers("   ", require_fence=False) == []


def test_reasoning_container_helper_branches_cover_fallback_paths():
    from raven.providers.reasoning import (
        _fenced_spans,
        _has_matching_closer,
        _line_has_quote_prefix,
        _parse_container_markers,
        _strip_quote_prefix,
    )

    # Literal (unparsed) prefix fallback branches.
    assert _line_has_quote_prefix(">", "> ") is True
    assert _line_has_quote_prefix(">\ttext", "> ") is True
    assert _line_has_quote_prefix(">text", "> ") is True
    assert _line_has_quote_prefix("x", "> ") is False
    assert _strip_quote_prefix(">", "> ") == ""
    assert _strip_quote_prefix(">\ttext", "> ") == "text"
    assert _strip_quote_prefix(">text", "> ") == "text"
    assert _strip_quote_prefix("x", "> ") == "x"

    # qindent continuation when quote marker appears after indent delta.
    prefix = "  > "
    assert _line_has_quote_prefix(" > x", prefix) is True
    assert _strip_quote_prefix(" > x", prefix) == "x"
    # qindent blank/missing marker fallback.
    assert _line_has_quote_prefix("   ", prefix) is True
    assert _strip_quote_prefix("   ", prefix) == "   "

    # List continuation by indentation width / short line.
    list_prefix = "- "
    assert _line_has_quote_prefix("  continued", list_prefix) is True
    assert _strip_quote_prefix("  continued", list_prefix) == "continued"
    assert _line_has_quote_prefix("  ", list_prefix) is True
    assert _strip_quote_prefix("  ", list_prefix) == ""
    assert _line_has_quote_prefix("x", list_prefix) is False
    assert _strip_quote_prefix("x", list_prefix) == "x"

    # No closer found after malformed missing-prefix line (blank line ends scan).
    broken = "> ```xml\nno-prefix\n\noutside\n"
    lines = broken.splitlines(keepends=True)
    assert _has_matching_closer(lines, 1, fence_len=3, fence_char="`", prefix="> ") == -1
    assert _fenced_spans(broken) == [(0, len("> ```xml\n"))]

    # Unclosed fence returns span to end.
    assert _fenced_spans("```xml\n<think>x</think>\n") == [(0, len("```xml\n<think>x</think>\n"))]

    # parse markers with require_fence False allows plain markers but not bare indent.
    assert _parse_container_markers("  > not fence", require_fence=False) == [("qindent", "  "), ("quote", "> ")]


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
    assert spans and text[spans[0][0] : spans[0][1]].startswith(">\n> ```xml")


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
