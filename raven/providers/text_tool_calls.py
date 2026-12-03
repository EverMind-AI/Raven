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
read as words. The server name is dropped: this loop's tools are not grouped by server.
Like the reasoning split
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
_FENCE_RE = re.compile(r"^[ \t]{0,3}(?P<mark>`{3,}|~{3,})", re.MULTILINE)
_NS = r"(?:[a-z][\w.-]{0,15}:)?"
_THOUGHT_RE = re.compile(rf"<{_NS}(think|thinking|reasoning)>[\s\S]*?</{_NS}\1>", re.IGNORECASE)
_OPEN_THOUGHT_RE = re.compile(rf"<{_NS}(?:think|thinking|reasoning)>", re.IGNORECASE)
_CLOSE_THOUGHT_RE = re.compile(rf"</{_NS}(?:think|thinking|reasoning)>", re.IGNORECASE)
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
    tildes and closes at the next line that opens with the same character at
    least as many times. A fence that is never closed runs to the end of the
    text, the way markdown reads it, and a marker of another character inside
    a fence is part of what the fence holds.
    """
    spans: list[tuple[int, int]] = []
    opened: tuple[int, int, str] | None = None
    for mark in _FENCE_RE.finditer(text):
        character = mark.group("mark")[0]
        length = len(mark.group("mark"))
        if opened is None:
            opened = (mark.start(), length, character)
        elif character == opened[2] and length >= opened[1]:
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


def _spoken(content: str) -> list[tuple[bool, str]]:
    """``content`` in order as (spoken, text) runs: thinking is the runs that are not spoken."""
    runs: list[tuple[bool, str]] = []
    close = _CLOSE_THOUGHT_RE.search(content)
    if close is not None and not _OPEN_THOUGHT_RE.search(content, 0, close.start()):
        runs.append((False, content[: close.end()]))
        content = content[close.end() :]
    at = 0
    for hit in _THOUGHT_RE.finditer(content):
        runs += [(True, content[at : hit.start()]), (False, hit.group(0))]
        at = hit.end()
    tail = content[at:]
    opening = _OPEN_THOUGHT_RE.search(tail)
    if opening is None:
        runs.append((True, tail))
    else:
        # A think the reply never closed: what follows it is still the
        # thought, so a call written in it is a call the model only thought of.
        runs += [(True, tail[: opening.start()]), (False, tail[opening.start() :])]
    return runs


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
    rest = "".join(_WRAPPER_RE.sub("", piece) if spoken else piece for (spoken, _), piece in zip(runs, kept)).strip()
    return replace(response, content=rest or None, tool_calls=calls, finish_reason="tool_calls")


__all__ = ["recover_text_tool_calls"]
