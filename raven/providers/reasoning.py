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
_QUOTE_PREFIX_RE = re.compile(
    r"(?:[ ]{0,3}>[ \t]?)+"
    r"|[ ]{0,9}(?:[-+*]|\d{1,9}[.)])[ \t]+(?:(?:[ ]{0,3}>[ \t]?)+)?"
)


def _quote_prefix(line: str) -> str:
    match = _QUOTE_PREFIX_RE.match(line)
    return match.group(0) if match else ""


def _line_has_quote_prefix(line: str, prefix: str) -> bool:
    if not prefix:
        return True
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


def _strip_quote_prefix(line: str, prefix: str) -> str:
    if not prefix:
        return line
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


def _fence_marker(line: str, *, quote_prefix: str = "") -> tuple[str, str] | None:
    if quote_prefix and not _line_has_quote_prefix(line, quote_prefix):
        return None
    content = _strip_quote_prefix(line, quote_prefix) if quote_prefix else line
    match = _FENCE_MARKER_RE.match(content.lstrip(" "))
    if match is None:
        return None
    marker = match.group("fence")
    info = match.group("info") or ""
    return marker, info


def _fenced_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    opened: tuple[int, int, str, str] | None = None
    offset = 0
    lines = text.splitlines(keepends=True)
    index = 0
    while index < len(lines):
        line = lines[index]
        if opened is None:
            prefix = _quote_prefix(line)
            mark = _fence_marker(line, quote_prefix=prefix)
            if mark is not None:
                marker, info = mark
                if not (marker[0] == "`" and "`" in info):
                    opened = (offset, len(marker), marker[0], prefix)
            offset += len(line)
            index += 1
            continue

        start, fence_len, fence_char, prefix = opened
        if prefix and not _line_has_quote_prefix(line, prefix):
            spans.append((start, offset))
            opened = None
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
