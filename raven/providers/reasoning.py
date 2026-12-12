"""Recovering reasoning text a backend meant to hide but couldn't.

Prompt caching answers "does this request understand the field" as
(wire x model family) -- two axes, both readable from the request. Reasoning
tagging has a third axis neither of those covers: whether the *inference
server* was started with a parser for the model's think tags. sglang and
vLLM both ship one, but it is an opt-in flag; run without it and the tag the
model was trained to emit at the start of its turn is swallowed into the
prompt template before generation even begins, so the completion that comes
back is not a well-formed ``<think>...</think>`` block but its second half:
bare reasoning prose followed by an orphaned ``</think>``, with no opening
tag anywhere in the text to pair it with.

LiteLLM has one fallback for this, ``_parse_content_for_reasoning`` in
``litellm_core_utils/prompt_templates/common_utils.py``, but it anchors on
the tag at the *start* of the string with ``re.match`` -- built for a model
that emits ``<think>reasoning</think>answer`` and drops only the wrapper, not
for a string that already begins mid-reasoning. It also runs on the
non-streaming path only. So this is where the missing half of that fallback
lives: given the shape sglang/vLLM without ``--reasoning-parser`` actually
produce, split the leading reasoning off from the answer that follows the
orphaned closing tag.

This module only ever sees text that is already whole. A streaming delta
cannot be judged as it arrives -- until the closing tag shows up there is no
way to tell "the model is still reasoning" apart from "the model already
started its answer and just writes like that", and buffering deltas on
spec to find out would turn a streaming response into a delayed one for
every model that behaves normally. So there is no delta-level counterpart
here; callers normalize once the full text is in hand, whether that text
came back in one response or was assembled from a stream.
"""

from __future__ import annotations

import re

_CLOSE_TAG_RE = re.compile(r"</(?:[a-z][\w.-]{0,15}:)?(?:think|thinking)>", re.IGNORECASE)
# The close flag separates an opening tag from a lone closing tag: a turn cut
# off inside an inlined block arrives as the latter, and must not read as prose.
THINK_TAG_RE = re.compile(r"<(?P<close>/)?(?:[a-z][\w.-]{0,15}:)?(?P<name>think|thinking|reasoning)>", re.IGNORECASE)
_FENCE_MARKER_RE = re.compile(r"(?P<fence>`{3,}|~{3,})(?=(?P<info>[^\r\n]*))")
_QUOTE_MARKER_RE = re.compile(r"[ ]{0,3}>[ \t]?")
_LIST_MARKER_RE = re.compile(r"[ ]{0,9}(?:[-+*]|\d{1,9}[.)])(?:[ \t]+|$)")


def _parse_container_markers(line: str, *, require_fence: bool = False) -> list[tuple[str, str]]:
    """Parse container markers at the start of *line*.

    Returns entries of ``(kind, marker)`` in source order. Quote markers accept
    0-3 leading spaces and an optional trailing space. List markers are
    recognized where a list item can start. An opaque indent prefix is preserved
    when a quote marker follows it (list continuation indent before a nested
    blockquote).
    """
    pos = 0
    markers: list[tuple[str, str]] = []
    lead = re.match(r"[ ]+", line)
    if lead:
        after = lead.end()
        if _QUOTE_MARKER_RE.match(line, after):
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
    return line[: sum(len(marker) for _, marker in markers)]


def _quote_prefix(line: str) -> str:
    return _container_prefix(line)


def _line_has_quote_prefix(line: str, prefix: str) -> bool:
    if not prefix:
        return True
    markers = _parse_container_markers(prefix)
    if not markers:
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
        return alt != prefix and line.startswith(alt)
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
                return False
        elif kind in ("indent", "qindent"):
            if kind == "qindent":
                m2 = _QUOTE_MARKER_RE.match(line, pos)
                if not m2:
                    found = False
                    for delta in range(0, 4):
                        if pos + delta > len(line):
                            break
                        if _QUOTE_MARKER_RE.match(line, pos + delta) and line[pos : pos + delta].strip() == "":
                            pos += delta
                            found = True
                            break
                    if not found:
                        return line[pos:].strip() == ""
                continue
            width = len(marker)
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


def _strip_quote_prefix(line: str, prefix: str) -> str:
    if not prefix:
        return line
    markers = _parse_container_markers(prefix)
    if not markers:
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
                    for delta in range(0, 4):
                        if pos + delta > len(line):
                            break
                        if _QUOTE_MARKER_RE.match(line, pos + delta) and line[pos : pos + delta].strip() == "":
                            pos += delta
                            break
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


def _fence_marker(line: str, *, quote_prefix: str = "") -> tuple[str, str] | None:
    if quote_prefix and not _line_has_quote_prefix(line, quote_prefix):
        return None
    content = _strip_quote_prefix(line, quote_prefix) if quote_prefix else line
    if quote_prefix:
        indent = len(content) - len(content.lstrip(" "))
        if indent > 3:
            # A marker indented four or more columns past the container is an
            # indented code block, not a fence.
            return None
    match = _FENCE_MARKER_RE.match(content.lstrip(" "))
    if match is None:
        return None
    marker = match.group("fence")
    info = match.group("info") or ""
    return marker, info


def _fenced_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    opened: tuple[int, int, str, str] | None = None
    think_depth = 0
    offset = 0
    lines = text.splitlines(keepends=True)
    index = 0
    memo: dict[tuple[int, str, str], tuple[int, int]] = {}
    while index < len(lines):
        line = lines[index]
        if opened is None:
            for hit in THINK_TAG_RE.finditer(line):
                think_depth += -1 if hit.group("close") else 1
                if think_depth < 0:
                    think_depth = 0
            prefix = _quote_prefix(line)
            mark = _fence_marker(line, quote_prefix=prefix)
            if think_depth == 0 and mark is not None:
                marker, info = mark
                if not (marker[0] == "`" and "`" in info):
                    opened = (offset, len(marker), marker[0], prefix)
            offset += len(line)
            index += 1
            continue

        start, fence_len, fence_char, prefix = opened
        line_stack = _parse_container_markers(line)
        if prefix and (
            (line.strip() == "" and not line.startswith(prefix))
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
                lines, index + 1, fence_len=fence_len, fence_char=fence_char, prefix=prefix, memo=memo
            )
            if closer >= 0:
                # Malformed line dropped its container prefix but a matching
                # closer still exists in this container; skip to that closer.
                offset += sum(len(lines[i]) for i in range(index, closer))
                index = closer
                line = lines[index]
                mark = _fence_marker(line, quote_prefix=prefix)
                if mark is not None:
                    marker, info = mark
                    if marker[0] == fence_char and len(marker) >= fence_len and not info.strip(" \t"):
                        spans.append((start, offset + len(line)))
                        opened = None
                        offset += len(line)
                        index += 1
                        continue
                offset += len(line)
                index += 1
                continue
            spans.append((start, offset))
            opened = None
            # Reprocess this line as potential opener.
            continue

        mark = _fence_marker(line, quote_prefix=prefix)
        if mark is not None:
            marker, info = mark
            if marker[0] == fence_char and len(marker) >= fence_len and not info.strip(" \t"):
                spans.append((start, offset + len(line)))
                opened = None
        offset += len(line)
        index += 1

    if opened is not None:
        spans.append((opened[0], len(text)))
    return spans


def _has_matching_closer(
    lines: list[str],
    start: int,
    *,
    fence_len: int,
    fence_char: str,
    prefix: str,
    memo: dict[tuple[int, str, str], tuple[int, int]] | None = None,
) -> int:
    """Index of a matching fence closer after *start*, or -1.

    For container-prefixed fences this tolerates malformed content lines that
    dropped the prefix, but only when a later line still closes the fence in
    the same container. An unprefixed blank line ends the container.

    *memo* records where a failed scan stopped so a later opener of the same
    fence shape does not rescan the covered stretch again (O(n^2) otherwise).
    """
    key = (fence_len, fence_char, prefix)
    if memo is not None and key in memo:
        covered_start, stop = memo[key]
        if covered_start <= start < stop:
            return -1
    stop = len(lines)
    result = -1
    for i in range(start, len(lines)):
        line = lines[i]
        if prefix and not _line_has_quote_prefix(line, prefix):
            if line.strip() == "":
                stop = i
                break
            continue
        mark = _fence_marker(line, quote_prefix=prefix)
        if mark is None:
            continue
        marker, info = mark
        if marker[0] == fence_char and len(marker) >= fence_len and not info.strip(" \t"):
            result = i
            break
    if result < 0 and memo is not None:
        prev = memo.get(key)
        if prev is None:
            memo[key] = (start, stop)
        else:
            memo[key] = (min(prev[0], start), max(prev[1], stop))
    return result


def _span_containing(spans: list[tuple[int, int]], position: int) -> tuple[int, int] | None:
    for start, end in spans:
        if start <= position < end:
            return start, end
    return None


def think_blocks(text: str) -> tuple[list[tuple[int, int, int, int]], bool]:
    """The spans of *text* paired think blocks cover, and whether an opener remains.

    Tags inside fenced code blocks are literal text, not think markers.
    """
    fenced = _fenced_spans(text)
    tags = [tag for tag in THINK_TAG_RE.finditer(text) if _span_containing(fenced, tag.start()) is None]
    next_closer: dict[str, int] = {}
    partners: dict[int, int] = {}
    for index in range(len(tags) - 1, -1, -1):
        tag = tags[index]
        # IGNORECASE backreference matching reads dotted capital I as i, while a
        # straightforward lower() leaves the combining dot behind.
        name = tag.group("name").lower().replace("i̇", "i")
        if tag.group("close"):
            next_closer[name] = index
        elif name in next_closer:
            partners[index] = next_closer[name]

    spans: list[tuple[int, int, int, int]] = []
    has_open = False
    index = 0
    while index < len(tags):
        tag = tags[index]
        if index in partners:
            end = partners[index]
            spans.append((tag.start(), tags[end].end(), tag.end(), tags[end].start()))
            index = end + 1
        else:
            has_open |= not bool(tag.group("close"))
            index += 1
    return spans, has_open


def split_orphan_think(text: str) -> tuple[str | None, str]:
    """Split ``text`` into ``(reasoning, content)`` if it holds an orphan closing tag.

    An orphan is a ``</think>`` or ``</thinking>`` with no matching opening tag
    before it -- the shape produced when the server swallowed the opener into
    its prompt template. A paired block (an opener present earlier in the
    text) is left alone and returned as ``(None, text)`` unchanged, for the
    existing complete-block handlers (``_strip_think`` et al.) to take care
    of; so is text with no closing tag at all.

    The pairing check looks for the ``<think`` prefix shared by both opening
    variants, not the one matching the closing tag's own spelling -- a model
    that opens ``<think>`` and closes ``</thinking>`` (or vice versa) is still
    a paired block, and treating the mismatched opener as absent would leak it
    into the reasoning text this function returns.

    Tags inside fenced code blocks are literal examples, not think markers.

    Everything before the tag becomes ``reasoning`` once stripped, unless that
    strips to nothing, in which case ``reasoning`` is ``None`` and only the
    stray tag is removed. Everything after the tag becomes ``content``, minus
    a single leading newline (the one the model wrote to separate reasoning
    from answer, not meaningful content).
    """
    fenced = _fenced_spans(text)
    match = None
    for hit in _CLOSE_TAG_RE.finditer(text):
        if _span_containing(fenced, hit.start()) is None:
            match = hit
            break
    if match is None:
        return None, text

    prefix = text[: match.start()]
    for hit in THINK_TAG_RE.finditer(prefix):
        if hit.group("close") or _span_containing(fenced, hit.start()) is not None:
            continue
        return None, text

    rest = text[match.end() :]
    if rest.startswith("\n"):
        rest = rest[1:]

    reasoning = prefix.strip()
    return (reasoning or None), rest
