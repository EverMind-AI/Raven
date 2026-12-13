"""Tests for raven.providers.reasoning -- recovering an orphaned </think>.

A backend run without a reasoning parser swallows the opening tag into its
prompt template, so the completion carries bare reasoning prose followed by a
lone closing tag and no opener to pair it with. ``split_orphan_think`` is the
one place that shape gets recognized and split; a paired block or no tag at
all must pass through untouched for the existing complete-block handlers.
"""

from __future__ import annotations

from raven.providers.reasoning import split_orphan_think, think_blocks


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


def test_reasoning_container_helper_branches_more_coverage():
    from raven.providers.reasoning import (
        _fenced_spans,
        _has_matching_closer,
        _line_has_quote_prefix,
        _parse_container_markers,
        _strip_quote_prefix,
        split_orphan_think,
        think_blocks,
    )

    # literal prefix fallback: stripped match with extra space/tab after stripped (line 120)
    assert _line_has_quote_prefix(">  hi", "> ") is True
    assert _line_has_quote_prefix(">\thi", "> ") is True
    # literal prefix alt ">text" for "> " prefix (lines 121-122)
    assert _line_has_quote_prefix(">hi", "> ") is True

    # quote-kind marker where line has indented quote marker (delta scan) -> 136-138
    assert _line_has_quote_prefix("    > hi", "> ") is True
    assert _strip_quote_prefix("    > hi", "> ") == "hi"

    # qindent delta-scan paths and blank fallback (148,150-154)
    qprefix = "  > "  # [qindent "  ", quote "> "]
    # quote marker found after delta scan (tab before marker, not spaces) -> 150-152 / 225-226
    assert _line_has_quote_prefix("\t> hi", qprefix) is True
    assert _strip_quote_prefix("\t> hi", qprefix) == "hi"
    # qindent: no quote marker found within window, line is blank -> 153-154
    assert _line_has_quote_prefix("   ", qprefix) is True
    assert _strip_quote_prefix("   ", qprefix) == "   "
    # qindent: line with no quote marker and non-blank content is rejected
    assert _line_has_quote_prefix("x", qprefix) is False

    # indent kind (non-qindent) short-line and non-space segment (156-162) via 4-space indent prefix
    indent_prefix = "    > "  # [indent "    ", quote "> "]
    assert _parse_container_markers(indent_prefix) == [("indent", "    "), ("quote", "> ")]
    # line too short for indent width -> 157-158
    assert _line_has_quote_prefix("  > hi", indent_prefix) is False
    assert _strip_quote_prefix("  > hi", indent_prefix) == "  > hi"
    # non-space segment at indent position -> 160-161
    assert _line_has_quote_prefix("xx  > hi", indent_prefix) is False
    assert _strip_quote_prefix("xx  > hi", indent_prefix) == "xx  > hi"

    # list continuation by indentation width / short line / mismatch (173,183-198,212-214,223,225-226,228-234,245)
    list_prefix = "- "
    assert _line_has_quote_prefix("  continued", list_prefix) is True
    assert _strip_quote_prefix("  continued", list_prefix) == "continued"
    assert _line_has_quote_prefix("  ", list_prefix) is True
    assert _strip_quote_prefix("  ", list_prefix) == ""
    assert _line_has_quote_prefix("x", list_prefix) is False
    assert _strip_quote_prefix("x", list_prefix) == "x"
    # segment non-empty mismatch (173 / 245)
    assert _line_has_quote_prefix("x y", "- ") is False
    assert _strip_quote_prefix("x y", "- ") == "x y"

    # nested quote after list: quote marker delta scan inside structured prefix (212-214)
    assert _line_has_quote_prefix("- > hi", "- > ") is True
    assert _line_has_quote_prefix("-  > hi", "- > ") is True
    assert _strip_quote_prefix("-  > hi", "- > ") == "hi"

    # _strip_quote_prefix literal fallback branches (183-198)
    assert _strip_quote_prefix(">  hi", "> ") == " hi"
    assert _strip_quote_prefix(">hi", "> ") == "hi"
    assert _strip_quote_prefix("nope", "> ") == "nope"
    assert _strip_quote_prefix(">", "> ") == ""

    # _strip_quote_prefix structured: quote delta scan (212-214)
    assert _strip_quote_prefix(" > hi", "> ") == "hi"
    # structured qindent strip: delta scan (225-226) and blank/no-marker (228-234)
    assert _strip_quote_prefix(" > hi", "  > ") == "hi"
    assert _strip_quote_prefix("   ", "  > ") == "   "

    # structured list indent width fallback in strip (241-246 path via 242/245)
    assert _strip_quote_prefix(" ", "- ") == ""
    assert _strip_quote_prefix("x", "- ") == "x"

    # _has_matching_closer: malformed non-prefix line continues, then finds closer (333 continue)
    lines = ["> ```\n", "no prefix but has closer later\n", "> ```\n"]
    assert _has_matching_closer(lines, 1, fence_len=3, fence_char="`", prefix="> ") == 2
    # _has_matching_closer: blank line ends container (331-332 / 336)
    lines2 = ["> ```\n", "\n", "> ```\n"]
    assert _has_matching_closer(lines2, 1, fence_len=3, fence_char="`", prefix="> ") == -1
    # no closer at all -> 340
    lines3 = ["> ```\n", "> still open\n"]
    assert _has_matching_closer(lines3, 1, fence_len=3, fence_char="`", prefix="> ") == -1

    # malformed middle line in a prefixed fence: the malformed line is skipped if a matching
    # prefixed closer exists later in the same container.
    text = "> ```py\nno prefix\n> ```python\n> ```\n"
    spans = _fenced_spans(text)
    assert spans == [(0, len(text))]

    # 420: split_orphan_think continue when a fenced/close-like tag appears before the orphan closer
    reasoning, content = split_orphan_think("<think>real open</think>after")
    assert reasoning is None
    assert content == "<think>real open</think>after"
    # closer inside fenced span in prefix should be ignored by scan (continue path 420)
    reasoning, content = split_orphan_think("```\n</think>\n```\nreal </think> answer")
    assert reasoning == "```\n</think>\n```\nreal"
    assert content == " answer"

    # think_blocks branches: opener with no closer (373-380) and dotted-i name normalization (360-367)
    spans, has_open = think_blocks("before <think>open only")
    assert spans == []
    assert has_open is True
    spans, has_open = think_blocks("<thİnk>İnner</thİnk> after")
    assert has_open is False
    assert len(spans) == 1

    # fenced spans: backtick fence with backtick in info is not an opener (275->277 guard false path)
    # The opener is rejected; the later ``` line is then treated as an (unclosed) fence opener.
    spans = _fenced_spans("```js `code`\n<body>\n```\n")
    assert spans == [(20, 24)]

    # only-indent marker lines are not container prefixes (89)
    assert _parse_container_markers("   ", require_fence=False) == []
    assert _parse_container_markers("    ", require_fence=False) == []

    # literal (non-structured) prefix fallback branches (110-122, 183-198)
    assert _line_has_quote_prefix("Q: hi", "Q: ") is True
    assert _line_has_quote_prefix("Q:", "Q: ") is True
    assert _line_has_quote_prefix("Q:  hi", "Q: ") is True
    assert _line_has_quote_prefix(">  hi", "> ") is True
    assert _line_has_quote_prefix("x>hi", "x> ") is True
    assert _line_has_quote_prefix("nope", "Q: ") is False
    assert _strip_quote_prefix("Q: hi", "Q: ") == "hi"
    assert _strip_quote_prefix("Q:", "Q: ") == ""
    assert _strip_quote_prefix("Q:  hi", "Q: ") == " hi"
    assert _strip_quote_prefix(">  hi", "> ") == " hi"
    assert _strip_quote_prefix(">\thi", "> ") == "hi"
    assert _strip_quote_prefix("x>hi", "x> ") == "hi"
    assert _strip_quote_prefix("nope", "Q: ") == "nope"

    # non-qindent indent marker: success/short/non-space (158,162,223,230,234)
    p3 = "    > "
    assert _parse_container_markers(p3) == [("indent", "    "), ("quote", "> ")]
    assert _line_has_quote_prefix("    > hi", p3) is True
    assert _line_has_quote_prefix("   ", p3) is True
    assert _line_has_quote_prefix("xx  > hi", p3) is False
    assert _strip_quote_prefix("    > hi", p3) == "hi"
    assert _strip_quote_prefix("  > hi", p3) == "  > hi"
    assert _strip_quote_prefix("  ", p3) == ""
    assert _strip_quote_prefix("xx  > hi", p3) == "xx  > hi"

    # no-opener fenced span / branch coverage (310->313 false path): closer-like line with info is not a closer
    assert _fenced_spans("```py\ntext\n```notacloser\n```\n") == [(0, len("```py\ntext\n```notacloser\n```\n"))]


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


def test_a_thought_closes_even_when_it_holds_an_unterminated_fence_marker():
    joined = "<think>reasoning\n```xml\nexample\n</think>\nanswer"
    spans, has_open = think_blocks(joined)
    assert has_open is False
    assert len(spans) == 1
    assert joined[spans[0][0] : spans[0][1]] == "<think>reasoning\n```xml\nexample\n</think>"
    assert split_orphan_think(joined) == (None, joined)


def test_a_prefixed_fence_ends_when_the_list_container_dedents():
    from raven.providers.reasoning import _fenced_spans as spans

    text = "> - ```xml\n>   <think>example</think>\n> plain call\n"
    assert spans(text) == [(0, len("> - ```xml\n>   <think>example</think>\n"))]


def test_an_unprefixed_blank_line_ends_a_prefixed_fence():
    from raven.providers.reasoning import _fenced_spans as spans

    text = "> ```xml\n> <think>example</think>\n\n> <think>real</think>\ntail"
    assert spans(text)[0] == (0, len("> ```xml\n> <think>example</think>\n"))


def test_a_fence_marker_indented_past_the_quote_prefix_is_literal_code():
    from raven.providers.reasoning import _fenced_spans as spans

    example = ">     ```xml\n> <think>example</think>\n>     ```\n"
    assert spans(example) == []
    # The paired think tags in the example are left alone; split_orphan_think only
    # reacts to an orphan closer.
    text = ">     ```xml\n> <think>keep</think>\nreal </think> tail"
    assert split_orphan_think(text) == (None, text)


def test_malformed_fence_scanning_is_bounded_for_repeated_openers(monkeypatch):
    import raven.providers.reasoning as module

    text = "".join("> ```xml\nno-prefix content line\n" for _ in range(256))
    assert len(text.splitlines()) == 512
    checks = {"n": 0}
    real = module._line_has_quote_prefix

    def counting(line, prefix):
        checks["n"] += 1
        return real(line, prefix)

    monkeypatch.setattr(module, "_line_has_quote_prefix", counting)
    module._fenced_spans(text)
    assert checks["n"] <= 4 * len(text.splitlines())


def test_a_tilde_fence_keeps_think_tags_literal_for_reasoning_normalization():
    text = "~~~xml\n<think>example</think>\n~~~\nAnswer follows"
    assert split_orphan_think(text) == (None, text)
    spans, has_open = think_blocks(text)
    assert spans == []
    assert has_open is False


def test_list_item_fenced_think_tags_are_ignored_by_split_and_blocks():
    from raven.providers.reasoning import think_blocks

    text = "Example:\n\n- ```xml\n  </think>\n  ```\nAnswer follows"
    assert split_orphan_think(text) == (None, text)
    spans, has_open = think_blocks("- ```xml\n  <think>example</think>\n  ```")
    assert spans == []
    assert has_open is False


def test_a_compact_quote_closer_keeps_a_malformed_fence_literal_for_reasoning():
    from raven.providers.reasoning import _fenced_spans

    text = "> ```xml\nno-prefix line\n</think>\n>```\nAnswer follows"
    assert _fenced_spans(text) == [(0, len("> ```xml\nno-prefix line\n</think>\n>```\n"))]
    assert split_orphan_think(text) == (None, text)
    assert think_blocks(text) == ([], False)


def test_a_blank_line_inside_a_list_fence_keeps_literal_think_tags():
    from raven.providers.reasoning import _fenced_spans

    text = "- ```xml\n  first\n\n  </think>\n  ```\nAnswer follows"
    assert _fenced_spans(text) == [(0, len("- ```xml\n  first\n\n  </think>\n  ```\n"))]
    assert split_orphan_think(text) == (None, text)


def test_reasoning_quote_prefix_helpers_cover_prefixed_fences():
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


def test_a_fenced_think_example_before_an_orphan_closer_still_splits():
    text = "Reply\n```xml\n<think>example</think>\n```\n</think>the answer"

    assert split_orphan_think(text) == ("Reply\n```xml\n<think>example</think>\n```", "the answer")


def test_a_fence_opener_with_a_think_info_string_keeps_its_example_whole():
    # The fence opens on its marker line: the tags in its info string and body
    # are literal, matching the recovery reader's precedence.
    text = "```<think>\nexample\n```\n</think>answer"

    assert split_orphan_think(text) == ("```<think>\nexample\n```", "answer")
    assert think_blocks(text) == ([], False)


def test_a_longer_closing_fence_keeps_the_example_literal_for_the_split():
    text = "```xml\n<think>example</think>\n````\n</think>answer"

    assert split_orphan_think(text) == ("```xml\n<think>example</think>\n````", "answer")


def test_reasoning_span_filtering_walks_the_spans_once(monkeypatch):
    import raven.providers.reasoning as module

    text = "".join("```xml\n<think>example</think>\n```\n" for _ in range(128))
    calls = {"n": 0}
    real = module._span_containing

    def counting(spans, position):
        calls["n"] += 1
        return real(spans, position)

    monkeypatch.setattr(module, "_span_containing", counting)
    module.think_blocks(text)
    module.split_orphan_think(text)
    assert calls["n"] <= len(text.splitlines())


def test_reasoning_malformed_fence_scanning_is_bounded_across_distinct_prefixes(monkeypatch):
    import raven.providers.reasoning as module

    text = "".join(f"  {i}. ```xml\n  word word word word\n" for i in range(1, 129))
    assert len(text.splitlines()) == 256
    checks = {"n": 0}
    real = module._line_has_quote_prefix

    def counting(line, prefix):
        checks["n"] += 1
        return real(line, prefix)

    monkeypatch.setattr(module, "_line_has_quote_prefix", counting)
    module._fenced_spans(text)
    assert checks["n"] <= 4 * len(text.splitlines())
