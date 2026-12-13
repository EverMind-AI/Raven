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
read as words; a fence marker must begin a source line, so cutting the text around a
thought does not let a marker mid-line open one. Indented code is outside this model:
without a fence marker, indentation does not make an example literal, and a tab-indented
marker is not read as a fence at all. The indent rule is container-relative only: at top
level a marker indented four spaces is still a fence and can close one, and a container's
continuation is matched by width in spaces -- tabs are never expanded to columns. A
fence and a think block each make their contents literal, so a tag of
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
_NS = r"(?:[a-z][\w.-]{0,15}:)?"
_FENCE_MARKER_RE = re.compile(r"(?P<fence>`{3,}|~{3,})(?=(?P<info>[^\r\n]*))")
_THINK_TAG_RE = re.compile(rf"<(?P<close>/)?{_NS}(?P<thought>think|thinking|reasoning)>", re.IGNORECASE)
_QUOTE_MARKER_RE = re.compile(r"[ ]{0,3}>[ \t]?")
_LIST_MARKER_RE = re.compile(r"[ ]{0,9}(?:[-+*]|\d{1,9}[.)])(?:[ \t]+|$)")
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


def _parse_container_markers(line: str, *, require_fence: bool = False) -> list[tuple[str, str]]:
    """Parse container markers at the start of *line*.

    Returns entries of ``(kind, marker)`` in source order. Quote markers accept
    0-3 leading spaces and an optional trailing space. List markers are
    recognized where a list item can start (line start or after a quote marker).
    An opaque indent prefix is preserved when a quote marker follows it (list
    continuation indent before a nested blockquote). When *require_fence* is
    true, only accept a prefix whose remainder starts a fence marker.
    """
    pos = 0
    markers: list[tuple[str, str]] = []
    # Opaque leading indent before a quote marker (e.g. list continuation).
    lead = re.match(r"[ ]+", line)
    if lead:
        after = lead.end()
        if _QUOTE_MARKER_RE.match(line, after):
            # 0-3 spaces is optional quote-marker indentation and may vary;
            # 4+ spaces is a structural continuation indent (e.g. list item).
            kind = "qindent" if after <= 3 else "indent"
            markers.append((kind, line[:after]))
            pos = after
    while pos < len(line):
        quote = _QUOTE_MARKER_RE.match(line, pos)
        if quote:
            markers.append(("quote", quote.group(0)))
            pos = quote.end()
            continue
        list_marker = _LIST_MARKER_RE.match(line, pos)
        if list_marker:
            marker = list_marker.group(0)
            rest = line[list_marker.end() :]
            if not rest.lstrip(" ").startswith(("`", "~", ">", "-", "+", "*")) and not rest[:1].isdigit():
                if not (rest == "" or rest.strip() == ""):
                    break
            markers.append(("list", marker))
            pos = list_marker.end()
            continue
        break
    if not markers:
        return []
    if require_fence:
        rest = line[pos:]
        if not rest.lstrip(" ").startswith(("`", "~")):
            return []
    if all(kind in ("indent", "qindent") for kind, _ in markers):
        return []
    return markers


def _container_prefix(line: str) -> str:
    """The literal container-marker prefix on *line* for a fence opener."""
    markers = _parse_container_markers(line, require_fence=True)
    if not markers:
        return ""
    pos = sum(len(marker) for _, marker in markers)
    return line[:pos]


def _line_has_container_prefix(line: str, prefix: str) -> bool:
    """Whether *line* continues the container structure that opened *prefix*.

    Quote markers may vary their 0-3 space indent and optional trailing space.
    A list marker continues either by repeating a marker or by indentation of
    the marker's width. An opaque indent marker (list continuation before a
    nested quote) requires the same width.
    """
    if not prefix:
        return True
    markers = _parse_container_markers(prefix)
    if not markers:
        return _line_has_quote_prefix_literal(line, prefix)
    pos = 0
    for kind, marker in markers:
        if kind == "quote":
            m = _QUOTE_MARKER_RE.match(line, pos)
            if m:
                pos = m.end()
                continue
            # Quote marker indent can vary (0-3 spaces). Try scanning a small
            # window for a quote marker at this logical position.
            found = False
            for delta in range(0, 4):
                if pos + delta > len(line):
                    break
                m2 = _QUOTE_MARKER_RE.match(line, pos + delta)
                if m2 and line[pos : pos + delta].strip() == "":
                    pos = m2.end()
                    found = True
                    break
            if not found:
                return False
        elif kind in ("indent", "qindent"):
            width = len(marker)
            if kind == "qindent":
                # Quote-marker indent may vary 0-3 spaces.
                # Consume up to 3 spaces when followed by a quote marker.
                m2 = _QUOTE_MARKER_RE.match(line, pos)
                if m2:
                    # indent is included in the quote marker match? no; we split it.
                    # If quote marker appears at pos, no indent to consume.
                    pass
                else:
                    # Try to find quote marker within 0-3 spaces.
                    consumed = 0
                    while consumed < 4 and pos + consumed <= len(line):
                        if _QUOTE_MARKER_RE.match(line, pos + consumed):
                            if line[pos : pos + consumed].strip() == "":
                                pos += consumed
                                break
                        consumed += 1
                    else:
                        # No quote marker found; allow if line is blank.
                        return line[pos:].strip() == ""
                continue
            if len(line) - pos < width:
                return line[pos:].strip() == ""
            segment = line[pos : pos + width]
            if any(ch != " " for ch in segment):
                return False
            pos += width
        else:
            list_marker = _LIST_MARKER_RE.match(line, pos)
            if list_marker:
                pos = list_marker.end()
            else:
                width = len(marker)
                if len(line) - pos < width:
                    return line[pos:].strip() == ""
                segment = line[pos : pos + width]
                if segment.strip() != "":
                    return False
                pos += width
    return True


def _strip_container_prefix(line: str, prefix: str) -> str:
    """Strip the container prefix structure from *line*."""
    if not prefix:
        return line
    markers = _parse_container_markers(prefix)
    if not markers:
        return _strip_quote_prefix_literal(line, prefix)
    pos = 0
    for kind, marker in markers:
        if kind == "quote":
            m = _QUOTE_MARKER_RE.match(line, pos)
            if m:
                pos = m.end()
                continue
            found = False
            for delta in range(0, 4):
                if pos + delta > len(line):
                    break
                m2 = _QUOTE_MARKER_RE.match(line, pos + delta)
                if m2 and line[pos : pos + delta].strip() == "":
                    pos = m2.end()
                    found = True
                    break
            if not found:
                return line
        elif kind in ("indent", "qindent"):
            if kind == "qindent":
                m2 = _QUOTE_MARKER_RE.match(line, pos)
                if not m2:
                    consumed = 0
                    found = False
                    while consumed < 4 and pos + consumed <= len(line):
                        if _QUOTE_MARKER_RE.match(line, pos + consumed):
                            if line[pos : pos + consumed].strip() == "":
                                pos += consumed
                                found = True
                                break
                        consumed += 1
                    if not found:
                        return line[pos:].lstrip(" ") if line[pos:].strip() == "" else line
                continue
            width = len(marker)
            if len(line) - pos < width:
                return line[pos:].lstrip(" ") if line[pos:].strip() == "" else line
            segment = line[pos : pos + width]
            if any(ch != " " for ch in segment):
                return line
            pos += width
        else:
            list_marker = _LIST_MARKER_RE.match(line, pos)
            if list_marker:
                pos = list_marker.end()
            else:
                width = len(marker)
                if len(line) - pos < width:
                    return line[pos:].lstrip(" ") if line[pos:].strip() == "" else line
                segment = line[pos : pos + width]
                if segment.strip() != "":
                    return line
                pos += width
    return line[pos:]


def _line_has_quote_prefix_literal(line: str, prefix: str) -> bool:
    if line.startswith(prefix):
        return True
    stripped = prefix.rstrip(" \t")
    if line == stripped:
        return True
    if (
        stripped != prefix
        and line.startswith(stripped)
        and (len(line) == len(stripped) or line[len(stripped)] in " \t")
    ):
        return True
    alt = prefix.replace("> ", ">", 1) if prefix.endswith(" ") else prefix
    if alt != prefix and line.startswith(alt):
        return True
    return False


def _strip_quote_prefix_literal(line: str, prefix: str) -> str:
    if line.startswith(prefix):
        return line[len(prefix) :]
    stripped = prefix.rstrip(" \t")
    if line == stripped:
        return ""
    if (
        stripped != prefix
        and line.startswith(stripped)
        and (len(line) == len(stripped) or line[len(stripped)] in " \t")
    ):
        rest = line[len(stripped) :]
        return rest[1:] if rest.startswith((" ", "\t")) else rest
    alt = prefix.replace("> ", ">", 1) if prefix.endswith(" ") else prefix
    if alt != prefix and line.startswith(alt):
        return line[len(alt) :]
    return line


def _line_has_quote_prefix(line: str, prefix: str) -> bool:
    """Whether *line* continues the container structure opened by *prefix*."""
    return _line_has_container_prefix(line, prefix)


def _strip_quote_prefix(line: str, prefix: str) -> str:
    """*line* without its required container prefix; original when absent."""
    stripped = _strip_container_prefix(line, prefix)
    return stripped


def _quote_prefix(line: str) -> str:
    """The container prefix on a fence opener line, or ``""`` when none."""
    return _container_prefix(line)


def _fence_marker(line: str, *, quote_prefix: str = "") -> tuple[str, int, str] | None:
    """The fence marker on *line*, or None when the line is not a fence marker.

    A fence is three or more backticks or tildes. When the fence sits inside a
    blockquote the quote prefix is stripped before the marker is recognized, and
    a missing quote prefix means the container has ended so the line is not a
    fence.
    """
    if quote_prefix and not _line_has_quote_prefix(line, quote_prefix):
        return None
    content = _strip_quote_prefix(line, quote_prefix) if quote_prefix else line
    indent = len(content) - len(content.lstrip(" "))
    if quote_prefix and indent > 3:
        # A marker indented four or more columns past the container is an
        # indented code block, not a fence.
        return None
    match = _FENCE_MARKER_RE.match(content.lstrip(" "))
    if match is not None:
        marker = match.group("fence")
        info = match.group("info") or ""
        return marker, indent, info
    return None


def _may_close(line: str) -> bool:
    """Whether the line's tail could grow into a bare fence marker."""
    content = line.rstrip()
    char = content[-1:] if content else ""
    if char not in ("`", "~"):
        return False
    length = 0
    while length < len(content) and content[len(content) - 1 - length] == char and length < 3:
        length += 1
    return length >= 3


def _prefix_can_continue(own: str, prefix: str) -> bool:
    """Whether a line with container prefix *own* may continue *prefix*.

    The literal text is not authoritative: a quote marker's 0-3 space indent
    and its optional trailing space may vary, and a line that continues by
    indentation has no fence-opening prefix of its own. This rejects only the
    clearly different shapes; the caller still runs the full prefix check.
    """
    if not own or own.startswith(prefix):
        return True
    return own.strip(" \t") == prefix.strip(" \t")


def _blank_ends_container(lines: list[str], index: int, prefix: str) -> bool:
    """Whether the unprefixed blank line at *index* ends the container *prefix*.

    A blockquote ends at a blank line. A list item continues over one while the
    next non-blank line still belongs to the item; a sibling item (a list
    marker at or before the item's content column) or a dedent ends it.
    """
    markers = _parse_container_markers(prefix)
    if any(kind in ("quote", "qindent", "indent") for kind, _ in markers):
        return True
    for next_index in range(index + 1, len(lines)):
        if lines[next_index].strip():
            break
    else:
        return False
    next_line = lines[next_index]
    if not _line_has_quote_prefix(next_line, prefix):
        return True
    list_marker = _LIST_MARKER_RE.match(next_line)
    if list_marker is not None:
        indent = len(next_line) - len(next_line.lstrip(" "))
        if indent < sum(len(marker) for _, marker in markers):
            return True
    return False


def _has_matching_closer(
    lines: list[str],
    start: int,
    *,
    fence_len: int,
    fence_char: str,
    prefix: str,
    memo: dict[tuple[int, str, str], tuple[int, int]] | None = None,
    own_prefixes: list[str | None] | None = None,
    tail_runs: list[tuple[str, int] | None] | None = None,
    stops: list[int | None] | None = None,
) -> int:
    """Index of a matching fence closer after *start*, or -1.

    For container-prefixed fences this tolerates malformed content lines that
    dropped the prefix, but only when a later line still closes the fence in
    the same container. A blank line ends a blockquote; inside a list item it
    only ends when the next non-blank line leaves the item.

    *memo* records where a failed scan stopped so a later opener of the same
    fence shape does not rescan the covered stretch again. *own_prefixes*
    caches each line's container prefix so a line whose container cannot hold
    *prefix* is skipped without re-parsing it. *tail_runs* caches each line's
    trailing run so a line whose tail cannot be the fence marker is skipped
    without re-reading it. *stops* holds, per line, the next line the scan can
    change course at -- a blank, or a line whose tail could be a fence marker:
    a closer's stripped content is a suffix of its line ending in the bare
    fence run, so every line between is skippable for any shape and prefix,
    and the scan jumps instead of walking them again.
    """
    key = (fence_len, fence_char, prefix)
    if memo is not None and key in memo:
        covered_start, stop = memo[key]
        if covered_start <= start < stop:
            return -1
    if stops is not None and stops[0] is None:
        nxt = len(lines)
        for idx in range(len(lines) - 1, -1, -1):
            if lines[idx].strip() == "" or _may_close(lines[idx]):
                nxt = idx
            stops[idx] = nxt
        stops[len(lines)] = len(lines)

    def advance(pos: int) -> int:
        if stops is None:
            return pos + 1
        next_pos = stops[pos + 1]
        return next_pos if next_pos is not None else pos + 1

    stop = len(lines)
    result = -1
    i: int = start
    if stops is not None:
        candidate = stops[start]
        i = candidate if candidate is not None else start
    while i < len(lines):
        line = lines[i]
        if prefix and line.strip() == "":
            # A blank line is never a closer; it only ends the container when
            # the next non-blank line leaves it.
            if _blank_ends_container(lines, i, prefix):
                stop = i
                break
            i = advance(i)
            continue
        # Cheap necessary condition: a closer's stripped content ends in the
        # bare fence run, so a line whose trailing run is anything else can
        # never close this fence.
        if tail_runs is not None:
            tr = tail_runs[i]
            if tr is None:
                content = line.rstrip()
                run_char = content[-1] if content else ""
                run_len = 0
                while run_len < len(content) and content[len(content) - 1 - run_len] == run_char:
                    run_len += 1
                tr = (run_char, run_len)
                tail_runs[i] = tr
            if tr[0] != fence_char or tr[1] < fence_len:
                i = advance(i)
                continue
        if prefix and own_prefixes is not None and own_prefixes[i] is None:
            own_prefixes[i] = _quote_prefix(line)
        if prefix and own_prefixes is not None and not _prefix_can_continue(own_prefixes[i], prefix):
            i = advance(i)
            continue
        if prefix and not _line_has_quote_prefix(line, prefix):
            # A non-blank line that dropped its prefix can neither close the
            # fence nor end the container.
            i = advance(i)
            continue
        mark = _fence_marker(line, quote_prefix=prefix)
        if mark is None:
            i = advance(i)
            continue
        marker, _, info = mark
        if marker[0] == fence_char and len(marker) >= fence_len and not info.strip(" \t"):
            result = i
            break
        i = advance(i)
    if result < 0 and memo is not None:
        prev = memo.get(key)
        if prev is None:
            memo[key] = (start, stop)
        else:
            memo[key] = (min(prev[0], start), max(prev[1], stop))
    return result


def _fenced_spans(text: str, *, first_line_is_line_start: bool = True) -> list[tuple[int, int]]:
    """The spans of *text* a fenced code block covers.

    A fence opens at the start of a line with a backtick or tilde run and closes
    at a matching line. When the fence lives inside a Markdown container, its
    prefix is tracked so a line that leaves the container closes the fence
    instead of letting it swallow the text that follows the container. A text
    that begins in the middle of a source line cannot open a fence on its first
    line, because a fence marker must begin a line.
    """
    spans: list[tuple[int, int]] = []
    opened: tuple[int, int, str, str] | None = None
    offset = 0
    lines = text.splitlines(keepends=True)
    index = 0
    memo: dict[tuple[int, str, str], tuple[int, int]] = {}
    own_prefixes: list[str | None] = [None] * len(lines)
    tail_runs: list[tuple[str, int] | None] = [None] * len(lines)
    stops: list[int | None] = [None] * (len(lines) + 1)
    while index < len(lines):
        line = lines[index]
        if opened is None:
            prefix = _quote_prefix(line)
            mark = _fence_marker(line, quote_prefix=prefix)
            if index == 0 and not first_line_is_line_start:
                mark = None
            if mark is not None:
                marker, _, info = mark
                if not (marker[0] == "`" and "`" in info):
                    opened = (offset, len(marker), marker[0], prefix)
            offset += len(line)
            index += 1
            continue

        start, fence_len, fence_char, prefix = opened
        line_stack = _parse_container_markers(line)
        if prefix and (
            (line.strip() == "" and _blank_ends_container(lines, index, prefix))
            or (
                not _line_has_quote_prefix(line, prefix) and 0 < len(line_stack) < len(_parse_container_markers(prefix))
            )
        ):
            # The container ends here: an unprefixed blank line, or a line
            # whose own container stack is shallower than the opener's (a
            # dedent out of the list or quote the fence lives in).
            spans.append((start, offset))
            opened = None
            # Reprocess this line as a potential new opener.
            continue
        if prefix and not _line_has_quote_prefix(line, prefix):
            closer = _has_matching_closer(
                lines,
                index + 1,
                fence_len=fence_len,
                fence_char=fence_char,
                prefix=prefix,
                memo=memo,
                own_prefixes=own_prefixes,
                tail_runs=tail_runs,
                stops=stops,
            )
            if closer >= 0:
                # A malformed line dropped its container prefix but a matching
                # closer still exists in this container; skip to that closer.
                offset += sum(len(lines[i]) for i in range(index, closer))
                index = closer
                line = lines[index]
                mark = _fence_marker(line, quote_prefix=prefix)
                if mark is not None:
                    marker, _, info = mark
                    if marker[0] == fence_char and len(marker) >= fence_len and not info.strip(" \t"):
                        spans.append((start, offset + len(line)))
                        opened = None
                        offset += len(line)
                        index += 1
                        continue
                # Should not happen, but keep scanning safely.
                offset += len(line)
                index += 1
                continue
            spans.append((start, offset))
            opened = None
            # Reprocess this line as a potential new opener.
            continue

        mark = _fence_marker(line, quote_prefix=prefix)
        if mark is not None:
            marker, _, info = mark
            if marker[0] == fence_char and len(marker) >= fence_len and not info.strip(" \t"):
                spans.append((start, offset + len(line)))
                opened = None
        offset += len(line)
        index += 1

    if opened is not None:
        spans.append((opened[0], len(text)))
    return spans


def _span_containing(spans: list[tuple[int, int]], position: int) -> tuple[int, int] | None:
    """The span of *spans* that holds *position*, or None when it holds none."""
    for start, end in spans:
        if start <= position < end:
            return start, end
    return None


def _unfenced_ranges(text: str, *, first_line_is_line_start: bool = True) -> list[tuple[int, int]]:
    """The ranges of *text* that no fenced code block covers."""
    fenced = _fenced_spans(text, first_line_is_line_start=first_line_is_line_start)
    ranges: list[tuple[int, int]] = []
    at = 0
    for start, end in fenced:
        if at < start:
            ranges.append((at, start))
        at = max(at, end)
    if at < len(text):
        ranges.append((at, len(text)))
    return ranges


def _blocks_outside_fences(text: str, *, first_line_is_line_start: bool = True) -> list[re.Match[str]]:
    """The call blocks in *text* that no fenced code block covers.

    Matches are bounded to the unfenced range where they begin so an
    unterminated block cannot consume a later fenced example.
    """
    blocks: list[re.Match[str]] = []
    for start, end in _unfenced_ranges(text, first_line_is_line_start=first_line_is_line_start):
        at = start
        while at < end:
            hit = next(_BLOCK_RE.finditer(text, at, end), None)
            if hit is None:
                break
            blocks.append(hit)
            at = hit.end()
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
    A content line that lost its container prefix is read exactly as
    ``_fenced_spans`` reads it: the fence skips to a prefixed closer when one
    follows, and ends before the line when none does.
    """
    lines = content.splitlines(keepends=True)
    spans: list[tuple[int, int]] = []
    opened: tuple[str, int, str, int, str] | None = None  # kind,start,char_or_name,len_or_depth,quote_prefix
    seen_open = False
    orphan_seen = False
    offset = 0
    memo: dict[tuple[int, str, str], tuple[int, int]] = {}
    own_prefixes: list[str | None] = [None] * len(lines)
    tail_runs: list[tuple[str, int] | None] = [None] * len(lines)
    stops: list[int | None] = [None] * (len(lines) + 1)
    index = 0
    while index < len(lines):
        line = lines[index]
        line_start = offset
        line_end = offset + len(line)

        if opened is not None and opened[0] == "fence":
            prefix = opened[4]
            fence_char = opened[2]
            fence_len = opened[3]
            line_stack = _parse_container_markers(line)
            if prefix and (
                (line.strip() == "" and _blank_ends_container(lines, index, prefix))
                or (
                    not _line_has_quote_prefix(line, prefix)
                    and 0 < len(line_stack) < len(_parse_container_markers(prefix))
                )
            ):
                # The container ends here: the fence closes before this line.
                opened = None
            elif prefix and not _line_has_quote_prefix(line, prefix):
                closer = _has_matching_closer(
                    lines,
                    index + 1,
                    fence_len=fence_len,
                    fence_char=fence_char,
                    prefix=prefix,
                    memo=memo,
                    own_prefixes=own_prefixes,
                    tail_runs=tail_runs,
                    stops=stops,
                )
                if closer >= 0:
                    # Malformed line dropped its container prefix but a matching
                    # closer still exists in this container; skip to that closer.
                    offset += sum(len(lines[i]) for i in range(index, closer))
                    index = closer
                    line = lines[index]
                    line_start = offset
                    line_end = offset + len(line)
                    mark = _fence_marker(line, quote_prefix=prefix)
                    if mark is not None:
                        marker, _, info = mark
                        if marker[0] == fence_char and len(marker) >= fence_len and not info.strip(" \t"):
                            opened = None
                    offset = line_end
                    index += 1
                    continue
                # No closer follows: the fence ends before this line, the way
                # ``_fenced_spans`` ends it, so the line is read for itself.
                opened = None
            else:
                mark = _fence_marker(line, quote_prefix=prefix)
                if mark is not None:
                    marker, _, info = mark
                    if marker[0] == fence_char and len(marker) >= fence_len and not info.strip(" \t"):
                        opened = None
                offset = line_end
                index += 1
                continue

        pos = 0
        while pos < len(line):
            if opened is not None and opened[0] == "think":
                think_hit = _THINK_TAG_RE.search(line, pos)
                if think_hit is None:
                    break
                close = think_hit.group("close") is not None
                tag_end = line_start + think_hit.end()
                depth = opened[3] + (-1 if close else 1)
                if depth == 0:
                    spans.append((opened[1], tag_end))
                    opened = None
                    pos = think_hit.end()
                    continue
                opened = ("think", opened[1], opened[2], depth, "")
                pos = think_hit.end()
                continue

            # No open context: a fence opener at this line may win over a think tag.
            fence_here: tuple[int, str, str] | None = None
            if pos == 0:
                prefix = _quote_prefix(line)
                mark = _fence_marker(line, quote_prefix=prefix)
                if mark is not None:
                    marker, _, info = mark
                    if not (marker[0] == "`" and "`" in info):
                        fence_here = (len(marker), marker[0], prefix)

            think_hit = _THINK_TAG_RE.search(line, pos)
            if fence_here is not None and think_hit is None:
                opened = ("fence", line_start, fence_here[1], fence_here[0], fence_here[2])
                break
            if fence_here is not None and think_hit is not None:
                # The fence marker is the line itself; the think tag is inside that line.
                # A fence line is a fence context, not a think context.
                opened = ("fence", line_start, fence_here[1], fence_here[0], fence_here[2])
                break
            if think_hit is None:
                break

            close = think_hit.group("close") is not None
            name = think_hit.group("thought").lower().replace("i̇", "i")
            tag_end = line_start + think_hit.end()
            if close:
                if not seen_open and not orphan_seen:
                    spans.append((0, tag_end))
                    orphan_seen = True
                pos = think_hit.end()
                continue
            seen_open = True
            opened = ("think", line_start + think_hit.start(), name, 1, "")
            pos = think_hit.end()

        offset = line_end
        index += 1

    if opened is not None and opened[0] == "think":
        spans.append((opened[1], len(content)))
    return spans


def _spoken(content: str) -> list[tuple[bool, str, bool]]:
    """``content`` in order as (spoken, text, starts_a_line) runs.

    Thinking is the runs that are not spoken. A spoken run is cut at a think tag,
    which may sit mid-line, so the run carries whether it begins a source line.
    """
    runs: list[tuple[bool, str, bool]] = []
    at = 0
    for start, end in _thinking_spans(content):
        runs += [(True, content[at:start], at == 0 or content[at - 1] == "\n"), (False, content[start:end], False)]
        at = end
    runs.append((True, content[at:], at == 0 or content[at - 1] == "\n"))
    return runs


def _strip_wrappers_outside_fences(text: str, *, first_line_is_line_start: bool = True) -> str:
    """Remove toolbox wrappers from *text*, leaving fenced examples byte-for-byte intact."""
    pieces: list[str] = []
    at = 0
    for start, end in _fenced_spans(text, first_line_is_line_start=first_line_is_line_start):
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
    for spoken, text, line_start in runs:
        if not spoken:
            kept.append(text)
            continue
        blocks = _blocks_outside_fences(text, first_line_is_line_start=line_start)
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
        _strip_wrappers_outside_fences(piece, first_line_is_line_start=line_start) if spoken else piece
        for (spoken, _, line_start), piece in zip(runs, kept)
    ).strip()
    return replace(response, content=rest or None, tool_calls=calls, finish_reason="tool_calls")


__all__ = ["recover_text_tool_calls"]
