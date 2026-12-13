"""A reply that writes its tool calls as ``<use_mcp_tool>`` blocks is read as those calls."""

from __future__ import annotations

import time
from typing import Any

from raven.agent.loop import AgentLoop
from raven.contracts.llm_provider import LLMResponse
from raven.contracts.tool import Tool
from raven.providers.text_tool_calls import recover_text_tool_calls
from raven.spine.message import ChatType, Source
from raven.spine.turn import Origin, TurnRequest

_OFFERED = [
    {"type": "function", "function": {"name": "web_search"}},
    {"type": "function", "function": {"name": "web_fetch"}},
]

_BLOCK = (
    "<use_mcp_tool>\n<server_name>search_and_scrape_webpage</server_name>\n"
    "<tool_name>web_search</tool_name>\n<arguments>\n"
    '{"query": "personal agent new system July 2026", "count": 10}\n'
    "</arguments>\n</use_mcp_tool>"
)


def _reply(content: str | None, **extra: Any) -> LLMResponse:
    return LLMResponse(content=content, finish_reason=extra.pop("finish_reason", "stop"), **extra)


def test_a_block_naming_an_offered_tool_becomes_its_call():
    recovered = recover_text_tool_calls(_reply(f"Searching first.\n<toolbox> {_BLOCK} </toolbox>"), _OFFERED)

    assert recovered is not None
    assert [(c.name, c.arguments) for c in recovered.tool_calls] == [
        ("web_search", {"query": "personal agent new system July 2026", "count": 10})
    ]
    assert recovered.finish_reason == "tool_calls"
    assert recovered.content == "Searching first."
    assert recovered.tool_calls[0].id


def test_every_block_is_a_call_in_order():
    fetch = _BLOCK.replace("web_search", "web_fetch").replace('"count": 10', '"url": "https://a.example"')
    recovered = recover_text_tool_calls(_reply(_BLOCK + "\n" + fetch), _OFFERED)

    assert [c.name for c in recovered.tool_calls] == ["web_search", "web_fetch"]
    assert recovered.content is None
    assert len({c.id for c in recovered.tool_calls}) == 2


def test_a_block_without_its_closing_tag_ends_at_the_wrapper_or_the_reply():
    open_block = _BLOCK.removesuffix("</use_mcp_tool>")
    for content in (f"<toolbox>\n{open_block}\n</toolbox>", open_block, open_block + "\n" + _BLOCK):
        recovered = recover_text_tool_calls(_reply(content), _OFFERED)
        assert recovered is not None, content
        assert recovered.tool_calls[0].arguments["query"] == "personal agent new system July 2026"
        assert recovered.content is None
    assert len(recover_text_tool_calls(_reply(open_block + "\n" + _BLOCK), _OFFERED).tool_calls) == 2


def test_a_block_inside_the_thinking_is_no_call():
    """A thought can name the form - an example, an unclosed sketch - without calling anything."""
    sketch = "<use_mcp_tool><tool_name>shell</tool_name><arguments>{}</arguments>"
    for thought in (f"<think>I could write {sketch}</think>\n", f"I could write {sketch}</think>\n"):
        recovered = recover_text_tool_calls(_reply(thought + _BLOCK), _OFFERED)
        assert recovered is not None, thought
        assert [c.name for c in recovered.tool_calls] == ["web_search"]
        assert recovered.content == thought.strip()
        assert recover_text_tool_calls(_reply(thought + "No call after all."), _OFFERED) is None


def test_a_block_cut_before_its_arguments_is_no_empty_call():
    """A reply that stops inside a call block is left as text; a closed block may omit arguments."""
    cut = _BLOCK.split("<arguments>")[0].rstrip()
    for content in (cut, _BLOCK + "\n" + cut):
        assert recover_text_tool_calls(_reply(content), _OFFERED) is None, content
        assert recover_text_tool_calls(_reply(content, finish_reason="length"), _OFFERED) is None, content

    bare = "<use_mcp_tool><tool_name>web_search</tool_name></use_mcp_tool>"
    for content in (
        bare,
        f"<toolbox>{bare.removesuffix('</use_mcp_tool>')}</toolbox>",
        f"{bare.removesuffix('</use_mcp_tool>')}\n{_BLOCK}",
    ):
        recovered = recover_text_tool_calls(_reply(content), _OFFERED)
        assert recovered is not None, content
        assert recovered.tool_calls[0].arguments == {}, content


def test_a_thought_the_reply_never_closed_is_no_call():
    """A reply cut at the output ceiling leaves the think open, so a call in it is a thought."""
    thought = f"<think>I could write {_BLOCK}"

    assert recover_text_tool_calls(_reply(thought, finish_reason="length"), _OFFERED) is None

    recovered = recover_text_tool_calls(_reply(_BLOCK + "\n" + thought), _OFFERED)
    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]
    assert recovered.content == thought


def test_an_unclosed_think_owns_a_paired_think_inside_it():
    thought = f"<think>outer <thinking>inner</thinking> {_BLOCK}"

    assert recover_text_tool_calls(_reply(thought, finish_reason="length"), _OFFERED) is None


def test_a_stray_closing_think_after_thinking_is_spoken():
    for prefix in ("<think>reason</think>", "</think>"):
        recovered = recover_text_tool_calls(_reply(prefix + "</think>\n" + _BLOCK), _OFFERED)

        assert recovered is not None
        assert [c.name for c in recovered.tool_calls] == ["web_search"]
        assert recovered.content == prefix + "</think>"


def test_a_block_inside_a_fenced_example_is_no_call():
    """A reply that quotes the form names a tool in an example, not in a call."""
    example = f"Here is the form:\n\n```xml\n{_BLOCK}\n```\n"

    assert recover_text_tool_calls(_reply(example), _OFFERED) is None


def test_a_block_inside_a_quoted_or_list_fence_is_no_call():
    for opening, closing in (("> ```xml", "> ```"), ("1.  ```xml", "1.  ```")):
        example = f"{opening}\n{_BLOCK}\n{closing}\n"

        assert recover_text_tool_calls(_reply(example), _OFFERED) is None

        recovered = recover_text_tool_calls(_reply(example + _BLOCK), _OFFERED)
        assert recovered is not None
        assert [call.name for call in recovered.tool_calls] == ["web_search"]
        assert recovered.content == example.strip()


def test_wrapper_tags_inside_a_preserved_fence_remain_unchanged():
    example = f"```xml\n<toolbox>\n{_BLOCK}\n</toolbox>\n```\n"

    recovered = recover_text_tool_calls(_reply(example + _BLOCK), _OFFERED)

    assert recovered is not None
    assert recovered.content == example.strip()


def test_a_think_family_close_closes_an_open_think_without_closing_nested_thoughts():
    for opening, closing in (("<think>", "</thinking>"), ("<thinking>", "</think>")):
        thought = f"{opening}reason{closing}\n"
        recovered = recover_text_tool_calls(_reply(thought + _BLOCK), _OFFERED)

        assert recovered is not None
        assert [call.name for call in recovered.tool_calls] == ["web_search"]
        assert recovered.content == thought.strip()

    nested = f"<think>outer <thinking>inner</thinking> {_BLOCK}"
    assert recover_text_tool_calls(_reply(nested, finish_reason="length"), _OFFERED) is None


def test_a_fenced_example_leaves_the_call_after_it_running():
    example = f"Here is the form:\n\n```xml\n{_BLOCK}\n```\n\nNow searching.\n"

    recovered = recover_text_tool_calls(_reply(example + _BLOCK), _OFFERED)

    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]
    assert recovered.content == example.strip()


def test_a_fence_that_never_closes_covers_the_rest_of_the_reply():
    content = f"```xml\n{_BLOCK}\n"

    assert recover_text_tool_calls(_reply(content + _BLOCK), _OFFERED) is None


def test_a_fenced_example_can_hold_think_tags_without_hiding_the_fence():
    """Think tags inside a fence are example text, not a boundary around it."""
    for thought in ("<think>example</think>", "<think>example"):
        example = f"```xml\n{thought}\n{_BLOCK}\n```\n"

        assert recover_text_tool_calls(_reply(example), _OFFERED) is None

        recovered = recover_text_tool_calls(_reply(example + _BLOCK), _OFFERED)
        assert recovered is not None
        assert [c.name for c in recovered.tool_calls] == ["web_search"]
        assert recovered.content == example.strip()


def test_a_thought_can_hold_a_fence_without_hiding_the_call_after_it():
    """Fence markers inside thinking are thought text, not a fence around the answer."""
    thought = f"<think>```xml\n{_BLOCK}\n```</think>\n"

    recovered = recover_text_tool_calls(_reply(thought + _BLOCK), _OFFERED)

    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]
    assert recovered.content == thought.strip()


def test_an_orphan_closing_think_inside_a_fence_is_example_text():
    example = f"```xml\n</think>\n{_BLOCK}\n```\n"

    recovered = recover_text_tool_calls(_reply(example + _BLOCK), _OFFERED)

    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]
    assert recovered.content == example.strip()


def test_a_call_before_a_fenced_orphan_closing_think_is_recovered():
    example = f"```xml\n</think>\n{_BLOCK}\n```\n"

    recovered = recover_text_tool_calls(_reply(_BLOCK + "\n" + example), _OFFERED)

    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]
    assert recovered.content == example.strip()


def test_a_fence_marker_after_a_thought_on_the_same_line_is_not_an_opener():
    """A spoken run cut out of a thought does not begin a source line, so its
    first marker cannot open a fence and hide the call that follows."""
    reply = f"<think>reason</think>```\n{_BLOCK}\n"

    recovered = recover_text_tool_calls(_reply(reply), _OFFERED)

    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]
    assert recovered.content == "<think>reason</think>```"


def test_a_think_block_behind_a_line_that_dropped_its_prefix_is_not_a_call():
    """The fence scanners must agree where a prefixed fence loses a content line.

    ``_fenced_spans`` closes the fence before a line that dropped its container
    prefix when no prefixed closer follows; ``_thinking_spans`` kept it open
    forever, so the paired think block after that line stayed fence-hidden for
    the split and its tool call was read out of the spoken text and run.
    """
    reply = f"> ```\n> a\nplain\n<think>\n{_BLOCK}\n</think>"

    from raven.providers.text_tool_calls import _fenced_spans, _thinking_spans

    assert _fenced_spans(reply) == [(0, len("> ```\n> a\n"))]
    assert _thinking_spans(reply) == [(len("> ```\n> a\nplain\n"), len(reply))]
    assert recover_text_tool_calls(_reply(reply), _OFFERED) is None


def test_a_fence_whose_content_dropped_its_prefix_closes_at_its_own_closer():
    """A prefixed closer after malformed content keeps the fence open over it.

    The think tags between the dropped-prefix line and the closer stay inside
    the fence (no think span), like ``_fenced_spans`` already reads them.
    """
    reply = f"> ```\n> a\nplain\n<think>\n{_BLOCK}\n</think>\n> ```\nafter"

    from raven.providers.text_tool_calls import _thinking_spans

    assert _thinking_spans(reply) == []
    assert recover_text_tool_calls(_reply(reply), _OFFERED) is None


def test_a_thought_on_the_line_that_dedents_out_of_a_prefixed_fence_is_counted_once():
    """The dedent line is read once: the fence ends before it, the line is then
    classified, and the scan advances -- a second visit must not duplicate the
    span or re-open the tag.
    """
    reply = "> ```\n> a\n<think>T</think>\nrest"

    from raven.providers.text_tool_calls import _thinking_spans

    assert _thinking_spans(reply) == [(len("> ```\n> a\n"), len("> ```\n> a\n<think>T</think>"))]
    assert recover_text_tool_calls(_reply(reply), _OFFERED) is None


def test_a_thought_opener_on_the_dedent_line_closes_at_its_own_closer_and_releases_the_call():
    """An opener on the dedent line counts depth once, so its closer ends the
    thought and the spoken call behind it is recovered, not swallowed.
    """
    reply = f"> ```\n> a\n<think>\nT\n</think>\n{_BLOCK}"

    recovered = recover_text_tool_calls(_reply(reply), _OFFERED)

    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]


def test_a_fence_closes_only_on_the_character_it_opened_with():
    """Markdown closes a backtick fence with backticks and a tilde fence with tildes."""
    mixed = f"~~~\n{_BLOCK}\n```\n{_BLOCK}\n~~~\n"

    assert recover_text_tool_calls(_reply(mixed), _OFFERED) is None

    recovered = recover_text_tool_calls(_reply(f"~~~\n{_BLOCK}\n~~~\n\n{_BLOCK}"), _OFFERED)
    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]


def test_a_tilde_fence_in_thinking_is_not_closed_by_a_backtick_line():
    """The thought scan closes a fence only on its own character, so the literal
    think tag stays inside the fence and the call after it is recovered."""
    from raven.providers.text_tool_calls import _thinking_spans

    reply = f"~~~\n```\n<think>example</think>\n~~~\n{_BLOCK}"

    assert _thinking_spans(reply) == []

    recovered = recover_text_tool_calls(_reply(reply), _OFFERED)
    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]


def test_a_backtick_info_string_cannot_open_a_fence():
    content = f"``` `inline code`\n{_BLOCK}"

    recovered = recover_text_tool_calls(_reply(content), _OFFERED)

    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]
    assert recovered.content == "``` `inline code`"


def test_a_fence_does_not_close_on_a_line_with_an_info_string():
    example = f"```xml\n{_BLOCK}\n``` javascript\n{_BLOCK}\n```\n"

    assert recover_text_tool_calls(_reply(example), _OFFERED) is None


def test_a_fence_closes_after_whitespace_only():
    example = f"```xml\n{_BLOCK}\n``` \t\n"

    recovered = recover_text_tool_calls(_reply(example + _BLOCK), _OFFERED)

    assert recovered is not None
    assert [call.name for call in recovered.tool_calls] == ["web_search"]
    assert recovered.content == example.strip()


def test_repaired_arguments_are_flagged_on_the_call():
    broken = _BLOCK.replace('"count": 10}', '"count": 10')
    call = recover_text_tool_calls(_reply(broken), _OFFERED).tool_calls[0]

    assert call.arguments["count"] == 10
    assert call.run_meta is not None and call.run_meta.arguments_repaired


def test_many_unclosed_think_tags_do_not_make_the_reader_quadratic():
    content = "<think>" * 16_000 + _BLOCK
    started = time.process_time()
    recovered = recover_text_tool_calls(_reply(content), _OFFERED)
    elapsed = time.process_time() - started

    assert recovered is None
    assert elapsed < 5.0


def test_what_cannot_be_read_as_calls_is_left_as_it_came():
    unoffered = _BLOCK.replace("web_search", "exec")
    not_an_object = _BLOCK.replace('{"query": "personal agent new system July 2026", "count": 10}', '["a"]')
    unclosed = _BLOCK.split("</arguments>")[0]
    for content in (unoffered, not_an_object, unclosed, _BLOCK + "\n" + unoffered, "no blocks here", None):
        assert recover_text_tool_calls(_reply(content), _OFFERED) is None, content
    # No tools on offer, a failed call, or a reply that already carries calls.
    assert recover_text_tool_calls(_reply(_BLOCK), None) is None
    assert recover_text_tool_calls(_reply(_BLOCK, finish_reason="error"), _OFFERED) is None
    native = recover_text_tool_calls(_reply(_BLOCK), _OFFERED)
    assert recover_text_tool_calls(native, _OFFERED) is None


class _Search(Tool):
    def __init__(self) -> None:
        self.queries: list[str] = []

    @property
    def name(self) -> str:
        return "web_search"

    @property
    def description(self) -> str:
        return "search"

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {"query": {"type": "string"}, "count": {"type": "integer"}}}

    async def execute(self, **kwargs: Any) -> str:
        self.queries.append(kwargs["query"])
        return "results"


class _TextCaller:
    def __init__(self) -> None:
        self.responses = [_reply(_BLOCK), _reply("done")]
        self.seen: list[list[dict[str, Any]]] = []

    async def chat_with_retry(self, **kwargs) -> LLMResponse:
        self.seen.append(list(kwargs["messages"]))
        return self.responses.pop(0)

    def get_default_model(self) -> str:
        return "fake/model"


def test_compact_container_fence_shapes_keep_examples_literal():
    cases = [
        (
            "blockquote then list marker fence",
            '> - ```xml\n>   <use_mcp_tool>\n>   <tool_name>web_search</tool_name>\n>   <arguments>\n>   {"query": "x"}\n>   </arguments>\n>   </use_mcp_tool>\n>   ```\n',
        ),
        (
            "list marker then blockquote fence",
            '- > ```xml\n  > <use_mcp_tool>\n  > <tool_name>web_search</tool_name>\n  > <arguments>\n  > {"query": "x"}\n  > </arguments>\n  > </use_mcp_tool>\n  > ```\n',
        ),
        (
            "nested list markers on one line",
            '- - ```xml\n    <use_mcp_tool>\n    <tool_name>web_search</tool_name>\n    <arguments>\n    {"query": "x"}\n    </arguments>\n    </use_mcp_tool>\n    ```\n',
        ),
        (
            "blockquote indent varies across fence lines",
            '  > ```xml\n  > <use_mcp_tool>\n  > <tool_name>web_search</tool_name>\n  > <arguments>{"query": "x"}</arguments>\n  > </use_mcp_tool>\n> ```\n',
        ),
    ]

    for _name, example in cases:
        assert recover_text_tool_calls(_reply(example), _OFFERED) is None

        mixed = example.rstrip("\n") + "\n\n" + _BLOCK
        recovered = recover_text_tool_calls(_reply(mixed), _OFFERED)
        assert recovered is not None
        assert [call.name for call in recovered.tool_calls] == ["web_search"]
        assert recovered.content.strip() == example.strip()


def test_nested_container_fences_keep_example_calls_literal():
    cases = [
        (
            "nested list continuation",
            "- outer\n  - inner\n\n    ```xml\n    " + _BLOCK.replace("\n", "\n    ") + "\n    ```\n",
        ),
        (
            "blockquote inside list",
            "- item\n\n  > ```xml\n  > " + _BLOCK.replace("\n", "\n  > ") + "\n  > ```\n",
        ),
        (
            "ordered list four-space continuation",
            "10. item\n\n    ```xml\n    " + _BLOCK.replace("\n", "\n    ") + "\n    ```\n",
        ),
        (
            "ordered list with blockquote fence",
            "10. item\n\n    > ```xml\n    > " + _BLOCK.replace("\n", "\n    > ") + "\n    > ```\n",
        ),
    ]

    for _name, example in cases:
        assert recover_text_tool_calls(_reply(example), _OFFERED) is None

        recovered = recover_text_tool_calls(_reply(example + _BLOCK), _OFFERED)
        assert recovered is not None
        assert [call.name for call in recovered.tool_calls] == ["web_search"]
        assert recovered.content == example.strip()


def test_a_quote_fence_closes_when_the_blockquote_container_ends():
    example = (
        "> ```xml\n"
        "> <use_mcp_tool>\n"
        "> <tool_name>web_search</tool_name>\n"
        '> <arguments>{"query": "example"}</arguments>\n'
        "> </use_mcp_tool>\n"
        "\n"
    )

    recovered = recover_text_tool_calls(_reply(example + _BLOCK), _OFFERED)

    assert recovered is not None
    assert [call.name for call in recovered.tool_calls] == ["web_search"]
    assert recovered.content == example.strip()


def test_an_incomplete_call_before_a_fenced_example_does_not_consume_the_fence():
    incomplete = (
        "<use_mcp_tool>\n"
        "<server_name>search_and_scrape_webpage</server_name>\n"
        "<tool_name>web_search</tool_name>\n"
        "<arguments>\n"
        '{"query": "outer", "count": 10}\n'
        "</arguments>\n"
        "\n"
        "Here is an example:\n"
    )
    example = f"```xml\n{_BLOCK}\n```\n"

    recovered = recover_text_tool_calls(_reply(incomplete + example), _OFFERED)

    assert recovered is not None
    assert [call.name for call in recovered.tool_calls] == ["web_search"]
    assert recovered.tool_calls[0].arguments["query"] == "outer"
    assert recovered.content is not None
    assert recovered.content.startswith("```xml")
    assert '"query": "personal agent new system July 2026"' in recovered.content
    assert recovered.content.rstrip().endswith("```")


def test_a_quote_fence_container_end_is_not_reopened_by_a_later_fence():
    example = (
        "> ```xml\n"
        "> <use_mcp_tool>\n"
        "> <tool_name>web_search</tool_name>\n"
        '> <arguments>{"query": "example"}</arguments>\n'
        "> </use_mcp_tool>\n"
        "\n"
    )

    recovered = recover_text_tool_calls(
        _reply(example + _BLOCK + "\nThe implementation:\n```python\nprint(1)\n```\n"),
        _OFFERED,
    )

    assert recovered is not None
    assert [call.name for call in recovered.tool_calls] == ["web_search"]
    assert recovered.content == (example + "\nThe implementation:\n```python\nprint(1)\n```").strip()


def test_malformed_quoted_fence_content_still_closes_at_prefixed_fence():
    example = (
        "> ```xml\n"
        "<use_mcp_tool>\n"
        "<server_name>search_and_scrape_webpage</server_name>\n"
        "<tool_name>web_search</tool_name>\n"
        "<arguments>\n"
        '{"query": "personal agent new system July 2026", "count": 10}\n'
        "</arguments>\n"
        "</use_mcp_tool>\n"
        "> ```\n"
    )

    assert recover_text_tool_calls(_reply(example), _OFFERED) is None

    recovered = recover_text_tool_calls(_reply(example + _BLOCK), _OFFERED)
    assert recovered is not None
    assert [call.name for call in recovered.tool_calls] == ["web_search"]
    assert recovered.content == example.strip()


def test_a_compact_quote_closer_keeps_a_malformed_fence_example_literal():
    """A closer that omits the optional space after '>' still closes the fence,
    so the example after a prefix-less line stays text."""
    from raven.providers.text_tool_calls import _fenced_spans

    example = f"> ```xml\nno-prefix line\n{_BLOCK}\n>```\n"

    assert _fenced_spans(example) == [(0, len(example))]
    assert recover_text_tool_calls(_reply(example), _OFFERED) is None

    recovered = recover_text_tool_calls(_reply(example + _BLOCK), _OFFERED)
    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]
    assert recovered.content == example.strip()


def test_a_list_continuation_closer_keeps_a_malformed_fence_example_literal():
    """A closer indented to the list item's content column, without repeating
    the marker, still closes the fence after a prefix-less line."""
    from raven.providers.text_tool_calls import _fenced_spans

    example = f"- ```xml\nno-prefix line\n{_BLOCK}\n  ```\n"

    assert _fenced_spans(example) == [(0, len(example))]
    assert recover_text_tool_calls(_reply(example), _OFFERED) is None

    recovered = recover_text_tool_calls(_reply(example + _BLOCK), _OFFERED)
    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]
    assert recovered.content == example.strip()


def test_fence_markers_without_container_prefix_are_literalized():
    assert recover_text_tool_calls(_reply("````\n```xml\n````\n" + _BLOCK), _OFFERED) is not None
    assert recover_text_tool_calls(_reply("> ````\n> ```xml\n> ````\n" + _BLOCK), _OFFERED) is not None


def test_quote_prefix_edge_cases_keep_recovery_safe():
    # Prefix marker without trailing space at EOL still counts as container.
    assert (
        recover_text_tool_calls(_reply(">\n> ```xml\n> " + _BLOCK.replace("\n", "\n> ") + "\n> ```\n"), _OFFERED)
        is None
    )
    # A missing optional space after '>' is tolerated for prefix matching.
    recovered = recover_text_tool_calls(_reply(">```xml\n>" + _BLOCK.replace("\n", "\n>") + "\n>```\n"), _OFFERED)
    assert recovered is None

    # The same fence seen through think-tag scanning keeps the real call
    # recoverable (the unclosed thought remains conservative).
    thought = ">\n> ```xml\n> " + _BLOCK.replace("\n", "\n> ") + "\n> ```\n<think>unfinished"
    assert recover_text_tool_calls(_reply(thought + _BLOCK), _OFFERED) is None


def test_compact_container_fence_scanner_covers_continuation_and_fallback_branches():
    from raven.providers.text_tool_calls import (
        _container_prefix,
        _fenced_spans,
        _has_matching_closer,
        _line_has_container_prefix,
        _line_has_quote_prefix_literal,
        _parse_container_markers,
        _strip_container_prefix,
        _strip_quote_prefix_literal,
    )

    # qindent opener (1-3 leading spaces before quote marker) and closer indent variation.
    qindent = " > ```xml\n > <use_mcp_tool>\n > </use_mcp_tool>\n> ```\n"
    assert _fenced_spans(qindent) == [(0, len(qindent))]

    # Nested list marker fence line and indented continuation without repeated marker.
    nested = "- - ```xml\n    <use_mcp_tool>\n    </use_mcp_tool>\n    ```\n"
    assert _fenced_spans(nested) == [(0, len(nested))]

    # Malformed line missing container prefix but a real closer exists later.
    malformed = "> ```xml\nno-prefix content\n> ```\n"
    assert _fenced_spans(malformed) == [(0, len(malformed))]
    lines = malformed.splitlines(keepends=True)
    assert _has_matching_closer(lines, 1, fence_len=3, fence_char="`", prefix="> ") == 2

    # No matching closer after malformed missing-prefix content: container ends at blank line.
    broken = "> ```xml\nno-prefix content\n\noutside\n"
    spans = _fenced_spans(broken)
    assert spans == [(0, len("> ```xml\n"))]
    assert _has_matching_closer(broken.splitlines(keepends=True), 1, fence_len=3, fence_char="`", prefix="> ") == -1

    # Literal prefix fallback helpers.
    assert _line_has_quote_prefix_literal("plain", "plain") is True
    assert _line_has_quote_prefix_literal(">", "> ") is True
    assert _line_has_quote_prefix_literal(">\ttext", "> ") is True
    assert _line_has_quote_prefix_literal(">text", "> ") is True
    assert _line_has_quote_prefix_literal("x", "> ") is False
    assert _strip_quote_prefix_literal("plain", "plain") == ""
    assert _strip_quote_prefix_literal(">", "> ") == ""
    assert _strip_quote_prefix_literal(">\ttext", "> ") == "text"
    assert _strip_quote_prefix_literal(">text", "> ") == "text"
    assert _strip_quote_prefix_literal("x", "> ") == "x"

    # Container helper fallbacks / structural branches.
    assert _parse_container_markers("   ", require_fence=False) == []
    assert _parse_container_markers("- not a fence", require_fence=True) == []
    assert _container_prefix("- not a fence") == ""
    assert _line_has_container_prefix("plain", "") is True
    assert _strip_container_prefix("plain", "") == "plain"

    # qindent continuation where quote marker appears after consumed indent delta.
    prefix = "  > "
    assert _line_has_container_prefix(" > x", prefix) is True
    assert _strip_container_prefix(" > x", prefix) == "x"
    # qindent blank/missing marker fallback.
    assert _line_has_container_prefix("   ", prefix) is True
    assert _strip_container_prefix("   ", prefix) == ""
    # list continuation by indentation width (no repeated marker).
    list_prefix = "- "
    assert _line_has_container_prefix("  continued", list_prefix) is True
    assert _strip_container_prefix("  continued", list_prefix) == "continued"
    # short/blank continuation line.
    assert _line_has_container_prefix("  ", list_prefix) is True
    assert _strip_container_prefix("  ", list_prefix) == ""
    assert _line_has_container_prefix("x", list_prefix) is False
    assert _strip_container_prefix("x", list_prefix) == "x"
    # nested list continuation prefix used by blockquote-inside-list fences.
    nested_prefix = "-   > "
    assert _line_has_container_prefix("    > x", nested_prefix) is True
    assert _strip_container_prefix("    > x", nested_prefix) == "x"


def test_text_tool_call_container_helper_branches_more_coverage():
    from raven.providers.text_tool_calls import (
        _container_prefix,
        _fenced_spans,
        _line_has_container_prefix,
        _line_has_quote_prefix,
        _parse_container_markers,
        _quote_prefix,
        _span_containing,
        _strip_container_prefix,
        _strip_quote_prefix,
        _thinking_spans,
    )

    # literal prefix fallback (no parseable markers) for line_has/strip_container_prefix (185,256)
    assert _line_has_container_prefix("Q: hi", "Q: ") is True
    assert _strip_container_prefix("Q: hi", "Q: ") == "hi"

    # quote marker delta scan in structured container prefix (201-203, 270-272)
    qp = "> "
    assert _line_has_container_prefix("    > hi", qp) is True
    assert _strip_container_prefix("    > hi", qp) == "hi"
    # quote marker not found within delta window and no fallback
    assert _line_has_container_prefix("xxxxx", qp) is False

    # qindent branch: quote marker after delta (221-223, 283-286) and blank fallback (230,233,293,296)
    qindent = "  > "  # [qindent "  ", quote "> "]
    assert _line_has_container_prefix("\t> hi", qindent) is True
    assert _strip_container_prefix("\t> hi", qindent) == "hi"
    assert _line_has_container_prefix(" > hi", qindent) is True
    assert _strip_container_prefix(" > hi", qindent) == "hi"
    assert _line_has_container_prefix("   ", qindent) is True
    assert _strip_container_prefix("   ", qindent) == ""
    assert _line_has_container_prefix("x", qindent) is False
    assert _strip_container_prefix("x", qindent) == "x"
    # qindent branch where no quote marker found but line is blank (230/293 path)
    assert _line_has_container_prefix("  ", qindent) is True
    assert _strip_container_prefix("  ", qindent) == ""

    # list continuation short/segment mismatch (already partly covered) and literal fallback strip (308)
    assert _strip_container_prefix("x", "- ") == "x"

    # _parse_container_markers returns [] for indent-only marker -> container_prefix "" (160 path via 159-160)
    assert _parse_container_markers("   ", require_fence=False) == []
    assert _parse_container_markers("    ", require_fence=False) == []
    assert _container_prefix("    ```") == ""
    # require_fence path: marker parsed but rest is not a fence (157-158 false -> 160? no, 160 is indent-only)
    assert _parse_container_markers("  > not fence", require_fence=True) == []

    # _span_containing miss (483)
    assert _span_containing([(0, 5)], 10) is None
    assert _span_containing([(0, 5)], 2) == (0, 5)

    # quote_prefix wrapper (375) and literal quote helpers via _line_has_quote_prefix fallback (405)
    assert _quote_prefix("> ```") == "> "
    assert _line_has_quote_prefix("Q: hi", "Q: ") is True
    assert _strip_quote_prefix("Q: hi", "Q: ") == "hi"

    # malformed line inside container: closer still found later, so span extends to real closer
    text = "> ```py\nno prefix\n> ```python\n> ```\n"
    spans = _fenced_spans(text)
    assert spans == [(0, len(text))]

    # missing-prefix line with no later closer: span closes at boundary (457-459 exercised by safe reprocess)
    broken = "> ```xml\nno-prefix content\n\noutside\n"
    assert _fenced_spans(broken) == [(0, len("> ```xml\n"))]

    # _fenced_spans: malformed line where closer exists but jumped-to line is not a valid closer (457-459)
    # Use a prefix where _has_matching_closer finds a line but recheck fails? Not possible by construction.
    # Instead cover 405 (has_matching_closer continue on non-mark line) and 483 via direct calls above.

    # literal quote prefix fallback in _line_has_quote_prefix (405)
    assert _line_has_quote_prefix("Q: hi", "Q: ") is True
    assert _strip_quote_prefix("Q: hi", "Q: ") == "hi"

    # _container_prefix when no markers (160)
    assert _container_prefix("no fence here") == ""

    # _thinking_spans: fence opens on line with no think tag, then closes (598-599 path)
    spans = _thinking_spans("```txt\n<use_mcp_tool>literal</use_mcp_tool>\n```\n")
    assert spans == []
    # fence_here is set and think_hit is also set on same line (596-599): fence wins
    spans = _thinking_spans("```txt <think>\ninside fence\n```\n")
    assert spans == []


def test_quote_prefix_helper_paths_cover_empty_and_tolerant_matches():
    from raven.providers.text_tool_calls import (
        _fence_marker,
        _fenced_spans,
        _line_has_quote_prefix,
        _quote_prefix,
        _span_containing,
        _strip_quote_prefix,
    )

    assert _quote_prefix("plain") == ""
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

    assert _fence_marker("> not fence", quote_prefix="> ") is None
    assert _span_containing([(1, 2)], 5) is None
    spans = _fenced_spans(">\n> ```\n> hi\nnot quoted\n> ```\n")
    assert spans and spans[0][0] == 2


def test_provider_normalization_keeps_fenced_think_example_before_recovery():
    from raven.providers.streaming import _split_unparsed_thought

    class _Provider:
        def emits_unparsed_reasoning(self):
            return True

    example = "Example:\n```xml\n</think>\n```\n"
    content, reasoning = _split_unparsed_thought(_Provider(), example + _BLOCK, None)

    assert reasoning is None
    assert content == example + _BLOCK

    recovered = recover_text_tool_calls(
        LLMResponse(content=content, finish_reason="stop", reasoning_content=reasoning),
        _OFFERED,
    )

    assert recovered is not None
    assert [call.name for call in recovered.tool_calls] == ["web_search"]
    assert recovered.content == example.strip()


async def test_the_loop_runs_the_call_a_reply_wrote_as_text(tmp_path):
    provider = _TextCaller()
    agent = AgentLoop(provider=provider, workspace=tmp_path, model="fake/model")
    search = _Search()
    agent.tools.register(search)

    result, _media = await agent._process_message(
        TurnRequest(
            origin=Origin.USER,
            source=Source(channel="tui", chat_id="default", sender_id="user", chat_type=ChatType.DM),
            text="go",
            conversation="session-a",
        ),
        session_key="session-a",
    )

    assert search.queries == ["personal agent new system July 2026"]
    assert result == "done"
    # The model is shown its own call in the wire's form, not the text it wrote.
    assistant = [m for m in provider.seen[-1] if m.get("role") == "assistant"][-1]
    assert assistant["tool_calls"][0]["function"]["name"] == "web_search"
    assert "<use_mcp_tool>" not in (assistant.get("content") or "")


def test_a_fence_marker_indented_past_the_quote_prefix_is_literal_code():
    from raven.providers.text_tool_calls import _fenced_spans as spans

    example = ">     ```xml\n> " + _BLOCK + "\n>     ```\n"
    assert spans(example) == []

    real = ">     ```xml\n> ```\nafter " + _BLOCK + "\n"
    recovered = recover_text_tool_calls(_reply(real), _OFFERED)
    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]


def test_a_prefixed_fence_ends_when_the_list_container_dedents():
    from raven.providers.text_tool_calls import _fenced_spans as spans

    text = "> - ```xml\n>   example\n> plain call\nafter " + _BLOCK + "\n"
    assert spans(text)[0] == (0, len("> - ```xml\n>   example\n"))

    recovered = recover_text_tool_calls(_reply(text), _OFFERED)
    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]


def test_an_unprefixed_blank_line_ends_a_prefixed_fence():
    from raven.providers.text_tool_calls import _fenced_spans as spans

    text = "> ```xml\n> example\n\n> " + _BLOCK + "\n> ```\nafter\n"
    assert spans(text)[0] == (0, len("> ```xml\n> example\n"))

    recovered = recover_text_tool_calls(_reply(text), _OFFERED)
    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]


def test_a_blank_line_inside_a_list_fence_does_not_end_it():
    """A list item continues over a blank line while the next content line is
    still indented into it, so the example after the blank stays literal."""
    from raven.providers.text_tool_calls import _fenced_spans as spans

    example = "- ```xml\n  first\n\n  " + _BLOCK.replace("\n", "\n  ") + "\n  ```\n"
    assert spans(example) == [(0, len(example))]
    assert recover_text_tool_calls(_reply(example), _OFFERED) is None

    recovered = recover_text_tool_calls(_reply(example + _BLOCK), _OFFERED)
    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]
    assert recovered.content == example.strip()


def test_a_sibling_item_after_a_blank_line_ends_a_list_fence():
    from raven.providers.text_tool_calls import _fenced_spans as spans

    text = "- ```xml\n  example\n\n- next item\n" + _BLOCK + "\n"
    assert spans(text) == [(0, len("- ```xml\n  example\n"))]

    recovered = recover_text_tool_calls(_reply(text), _OFFERED)
    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]


def test_malformed_fence_scanning_is_bounded_for_repeated_openers(monkeypatch):
    import raven.providers.text_tool_calls as module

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


def test_a_terminated_block_with_an_unclosed_arguments_element_yields_no_call():
    body = (
        "<use_mcp_tool>\n<server_name>search_and_scrape_webpage</server_name>\n"
        '<tool_name>web_search</tool_name>\n<arguments>\n{"query": "x"}\n</use_mcp_tool>'
    )
    recovered = recover_text_tool_calls(_reply(f"Answer.\n{body}"), _OFFERED)

    assert recovered is None


def test_an_indented_unfenced_block_is_still_scanned_as_the_form():
    # Indented code is not modeled: without a fence marker the indentation
    # does not make an example literal, so the block reads as a call.
    indented = "\n".join("    " + line for line in _BLOCK.splitlines())
    recovered = recover_text_tool_calls(_reply(f"    a code line\n{indented}"), _OFFERED)

    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]


def test_a_tab_indented_fence_marker_is_not_a_fence():
    # A tab is never stripped by the marker scan, so a tab-indented fence is
    # no fence: the example leaks as calls and the real block follows.
    example = "".join("\t" + line + "\n" for line in _BLOCK.splitlines())
    recovered = recover_text_tool_calls(_reply(f"\t```xml\n{example}\t```\n{_BLOCK}"), _OFFERED)

    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search", "web_search"]


def test_an_unclosed_indented_fence_opener_still_owns_the_remainder():
    recovered = recover_text_tool_calls(_reply("    ```xml\n    example\n\n" + _BLOCK), _OFFERED)

    assert recovered is None


def test_a_longer_closing_fence_closes_a_shorter_opener_and_releases_the_call():
    text = "```xml\nexample\n````\n" + _BLOCK

    recovered = recover_text_tool_calls(_reply(text), _OFFERED)

    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]


def test_a_longer_closing_tilde_fence_closes_a_shorter_opener_and_releases_the_call():
    text = "~~~xml\nexample\n~~~~\n" + _BLOCK

    recovered = recover_text_tool_calls(_reply(text), _OFFERED)

    assert recovered is not None
    assert [c.name for c in recovered.tool_calls] == ["web_search"]


def test_malformed_fence_scanning_is_bounded_across_distinct_prefixes(monkeypatch):
    import raven.providers.text_tool_calls as module

    text = "".join(f"  {i}. ```xml\n  word word word word\n" for i in range(1, 129))
    assert len(text.splitlines()) == 256
    checks = {"n": 0, "reads": 0}
    real = module._line_has_quote_prefix
    real_closer = module._has_matching_closer

    def counting(line, prefix):
        checks["n"] += 1
        return real(line, prefix)

    def counting_closer(lines, start, **kwargs):
        class Counted(list):
            def __getitem__(self, index):
                checks["reads"] += 1
                return super().__getitem__(index)

        return real_closer(Counted(lines), start, **kwargs)

    monkeypatch.setattr(module, "_line_has_quote_prefix", counting)
    monkeypatch.setattr(module, "_has_matching_closer", counting_closer)
    module._fenced_spans(text)
    assert checks["n"] <= 4 * len(text.splitlines())
    # The walk itself must not revisit the tail per distinct opener. A
    # quadratic rescan reads the tail once per opener (O(n^2) total); a linear
    # scan reads each line a bounded number of times across the whole document.
    assert checks["reads"] <= 8 * len(text.splitlines())
