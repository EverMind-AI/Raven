"""Recovering tool calls a model wrote as text in the MCP ``<use_mcp_tool>`` form.

Some models are trained on an agent framework that calls tools by writing a block
into the reply instead of using the wire's tool-call field::

    <use_mcp_tool>
    <server_name>search_and_scrape_webpage</server_name>
    <tool_name>web_search</tool_name>
    <arguments>
    {"query": "...", "count": 10}
    </arguments>
    </use_mcp_tool>

The inference server's tool parser does not know that form, so the call arrives as
words and the loop reads a step that does something as an answer. MiroThinker-1.7-mini
behind vLLM does this under a long agent prompt while it answers a short one with
proper tool calls: on one research turn its first search came back as this text, a
report gate took it for a draft, and the turn spent its budget re-sampling it.

This module turns such a reply back into the calls it meant. A block whose closing
tag is missing ends where the ``<toolbox>`` wrapper closes, where the next block opens,
or at the end of the reply: the same model, on another turn, left it out every time
and the turn ended on the text. A terminated block may omit ``<arguments>`` entirely
and call with ``{}``; one cut before the element is left as text, since the model may
not have written arguments at all. Only names
among the tools the step offered become calls, and the arguments must be a JSON
object; a reply holding anything else is left as it came. Blocks are read only outside
the model's thinking - a paired ``<think>`` block, a think the reply never closed, or the
text before an orphan closing tag - since a thought can name the form without making a
call, and the thinking is left in the reply for the loop's own strip. A fenced code
block is an example of the form rather than the form itself, so a block inside one is
read as words. A fence and a think block each make their contents literal, so a tag of
the other kind inside one does not move the boundary. The server name is dropped: this
loop's tools are not grouped by server. Like the reasoning split
(``raven.providers.reasoning``) this needs the whole text, so it runs once the reply is
in hand; words of the block that already streamed to a reader stay shown, unless the
loop held the draft, which then shows the words around the blocks.
"""

from __future__ import annotations

import json
import re
import secrets
import string
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

import json_repair

from raven.contracts.llm_provider import LLMResponse, RunMeta, ToolCallRequest
from raven.providers.tool_names import normalized_tool_name

_BLOCK_RE = re.compile(
    r"<use_mcp_tool>(?P<body>.*?)(?P<end></use_mcp_tool>|(?=</toolbox>)|(?=<use_mcp_tool>)|\Z)", re.DOTALL
)
_TOOL_RE = re.compile(r"<tool_name>\s*(?P<name>.*?)\s*</tool_name>", re.DOTALL)
_ARGS_RE = re.compile(r"<arguments>(?P<args>.*?)</arguments>", re.DOTALL)
_WRAPPER_RE = re.compile(r"</?toolbox>")
_FENCE_PREFIX = r"(?:[ ]{0,3}(?:>[ ]{0,3})+(?:(?:[-+*]|\d{1,9}[.)])[ \t]+)?[ ]{0,3}|[ ]{0,3}(?:[-+*]|\d{1,9}[.)])[ \t]+[ ]{0,3}|[ ]{0,3})"
_FENCE_LINE = rf"^{_FENCE_PREFIX}(?P<fence>`{{3,}}|~{{3,}})(?=(?P<info>[^\r\n]*))"
_FENCE_RE = re.compile(_FENCE_LINE, re.MULTILINE)
_NS = r"(?:[a-z][\w.-]{0,15}:)?"
_CONTEXT_RE = re.compile(
    rf"{_FENCE_LINE}|<(?P<close>/)?{_NS}(?P<thought>think|thinking|reasoning)>", re.IGNORECASE | re.MULTILINE
)
_ALNUM = string.ascii_letters + string.digits


def _offered_names(tools: Iterable[dict[str, Any]] | None) -> set[str]:
    names: set[str] = set()
    for tool in tools or ():
        name = (tool.get("function") or {}).get("name") if isinstance(tool, dict) else None
        if isinstance(name, str):
            names.add(name)
    return names


def _arguments(text: str) -> tuple[dict[str, Any], bool] | None:
    """The block's arguments as an object, and whether they needed repair; None when they are not one."""
    text = text.strip()
    if not text:
        return {}, False
    try:
        value, repaired = json.loads(text), False
    except json.JSONDecodeError:
        value, repaired = json_repair.loads(text), True
    return (value, repaired) if isinstance(value, dict) else None


def _call(body: str, offered: set[str], *, terminated: bool) -> ToolCallRequest | None:
    name_hit = _TOOL_RE.search(body)
    if name_hit is None:
        return None
    name = normalized_tool_name(name_hit.group("name"))
    if name not in offered:
        return None
    args_hit = _ARGS_RE.search(body)
    if args_hit is None and ("<arguments>" in body or not terminated):
        # An unterminated block without <arguments> is a reply cut before the
        # arguments element, not a call that takes none.
        return None
    parsed = _arguments(args_hit.group("args") if args_hit else "")
    if parsed is None:
        return None
    args, repaired = parsed
    return ToolCallRequest(
        id="".join(secrets.choice(_ALNUM) for _ in range(9)),
        name=name,
        arguments=args,
        run_meta=RunMeta(arguments_repaired=True) if repaired else None,
    )


def _fenced_spans(text: str) -> list[tuple[int, int]]:
    """The spans of *text* a fenced code block covers.

    A fence opens at the start of a line with three or more backticks or
    tildes and closes at a matching line. Backtick fence info cannot contain
    another backtick, and a closing fence may be followed only by whitespace.
    A fence that is never closed runs to the end of the text, the way markdown
    reads it, and a marker of another character inside a fence is part of what
    the fence holds.
    """
    spans: list[tuple[int, int]] = []
    opened: tuple[int, int, str] | None = None
    for mark in _FENCE_RE.finditer(text):
        marker = mark.group("fence")
        character = marker[0]
        length = len(marker)
        info = mark.group("info") or ""
        if opened is None:
            if character == "`" and "`" in info:
                continue
            opened = (mark.start(), length, character)
        elif character == opened[2] and length >= opened[1] and not info.strip(" \t"):
            spans.append((opened[0], mark.end()))
            opened = None
    if opened is not None:
        spans.append((opened[0], len(text)))
    return spans


def _span_containing(spans: list[tuple[int, int]], position: int) -> tuple[int, int] | None:
    """The span of *spans* that holds *position*, or None when it holds none."""
    for start, end in spans:
        if start <= position < end:
            return start, end
    return None


def _blocks_outside_fences(text: str) -> list[re.Match[str]]:
    """The call blocks in *text* that no fenced code block covers.

    A block whose text a fence covers is an example of the form, so the scan
    resumes after the fence: a block the example swallowed is a block of the
    text that follows it.
    """
    fenced = _fenced_spans(text)
    blocks: list[re.Match[str]] = []
    at = 0
    while at < len(text):
        hit = next(_BLOCK_RE.finditer(text, at), None)
        if hit is None:
            break
        fence = _span_containing(fenced, hit.start())
        if fence is None:
            blocks.append(hit)
            at = hit.end()
        else:
            at = fence[1]
    return blocks


def _without(text: str, spans: list[tuple[int, int]]) -> str:
    """*text* with the given spans taken out of it."""
    pieces: list[str] = []
    at = 0
    for start, end in spans:
        pieces.append(text[at:start])
        at = end
    pieces.append(text[at:])
    return "".join(pieces)


def _thinking_spans(content: str) -> list[tuple[int, int]]:
    """The spans of *content* that are model thinking.

    A fence and a think block both make their contents literal: think tags
    inside a fence do not split it, and fence markers inside thinking do not
    open one. The context that opens first therefore wins until it closes.
    """
    spans: list[tuple[int, int]] = []
    opened: tuple[str, int, str, int] | None = None
    seen_open = False
    orphan_seen = False
    for hit in _CONTEXT_RE.finditer(content):
        fence = hit.group("fence")
        if fence is not None:
            info = hit.group("info") or ""
            if opened is None:
                if fence[0] != "`" or "`" not in info:
                    opened = ("fence", hit.start(), fence[0], len(fence))
            elif opened[0] == "fence" and fence[0] == opened[2] and len(fence) >= opened[3] and not info.strip(" \t"):
                opened = None
            continue

        close = hit.group("close") is not None
        name = hit.group("thought").casefold()
        if opened is not None and opened[0] == "think":
            depth = opened[3] + (-1 if close else 1)
            if depth == 0:
                spans.append((opened[1], hit.end()))
                opened = None
            else:
                opened = ("think", opened[1], opened[2], depth)
            continue
        if opened is not None:
            continue
        if close:
            # The first close with no opener before it is the shape a server
            # leaves when it swallows the opener into its prompt template.
            if not seen_open and not orphan_seen:
                spans.append((0, hit.end()))
                orphan_seen = True
            continue
        seen_open = True
        opened = ("think", hit.start(), name, 1)
    if opened is not None and opened[0] == "think":
        spans.append((opened[1], len(content)))
    return spans


def _spoken(content: str) -> list[tuple[bool, str]]:
    """``content`` in order as (spoken, text) runs: thinking is the runs that are not spoken."""
    runs: list[tuple[bool, str]] = []
    at = 0
    for start, end in _thinking_spans(content):
        runs += [(True, content[at:start]), (False, content[start:end])]
        at = end
    runs.append((True, content[at:]))
    return runs


def _strip_wrappers_outside_fences(text: str) -> str:
    """Remove toolbox wrappers from *text*, leaving fenced examples byte-for-byte intact."""
    pieces: list[str] = []
    at = 0
    for start, end in _fenced_spans(text):
        pieces.append(_WRAPPER_RE.sub("", text[at:start]))
        pieces.append(text[start:end])
        at = end
    pieces.append(_WRAPPER_RE.sub("", text[at:]))
    return "".join(pieces)


def recover_text_tool_calls(response: LLMResponse, tools: Iterable[dict[str, Any]] | None) -> LLMResponse | None:
    """``response`` with the ``<use_mcp_tool>`` blocks of its reply as tool calls, or None to keep it.

    None unless the response carries no tool call of its own, did not fail, and every
    block in its reply names an offered tool with object arguments: a reply that is
    partly a call the loop cannot run is not guessed at. The reply keeps the words
    outside the blocks, and with them an example of the form a fenced code block
    holds and a thought the reply never closed.
    """
    content = response.content
    if response.has_tool_calls or response.finish_reason == "error" or not content or "<use_mcp_tool>" not in content:
        return None
    offered = _offered_names(tools)
    if not offered:
        return None
    runs = _spoken(content)
    calls: list[ToolCallRequest] = []
    kept: list[str] = []
    for spoken, text in runs:
        if not spoken:
            kept.append(text)
            continue
        blocks = _blocks_outside_fences(text)
        for hit in blocks:
            terminated = bool(hit.group("end")) or text[hit.end() :].startswith(("</toolbox>", "<use_mcp_tool>"))
            call = _call(hit.group("body"), offered, terminated=terminated)
            if call is None:
                return None
            calls.append(call)
        kept.append(_without(text, [hit.span() for hit in blocks]))
    if not calls:
        return None
    rest = "".join(
        _strip_wrappers_outside_fences(piece) if spoken else piece for (spoken, _), piece in zip(runs, kept)
    ).strip()
    return replace(response, content=rest or None, tool_calls=calls, finish_reason="tool_calls")


__all__ = ["recover_text_tool_calls"]
