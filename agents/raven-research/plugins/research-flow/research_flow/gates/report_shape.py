"""Report-template shape: a per-turn reminder, and a deterministic bar on it.

``final_shape.report_structure`` asks the model for a three-section report
(``## Answer`` / ``## Findings`` / ``## Limitations``) and the same label added the rule
that the template outranks a format the question itself asks for. Both live in
the system prompt, and a system prompt is the weakest place to put an
instruction that a conversation can argue with. Under
``final_shape.report_layout = "reader"`` the same three parts take the reader's
form - the answer as the opening blockquote, the body under its own ``##``
headings, the limits as the last one - and are read back under the same three
names, so everything below applies to both layouts. When the flow also writes the
report's reading page (``sources``), the report closes with its list of sources after
the limits; that list is none of the three parts, and nothing here asks for it back:
the flow writes one into the report file when the reply has none.

* **Recency loses to it.** Measured on this repo's own demo sessions (30 turns
  carrying the template, dr@3.4): 8/14 research turns well-formed, but only
  2/9 of the turns the conversation gate ruled non-research. Those are the
  reformat/expand follow-ups, and the sessions where they failed had two or
  three earlier replies that were outlines - the model's own history is a
  stronger few-shot than one clause fifteen thousand tokens up the context.
* **Nothing checks it.** The verify gate reviews claims against evidence, not
  layout, and it is wrapped in ``GatedHook`` so it does not run on the
  non-research turns at all. The template was asked for and then never read
  back by anything.

So this module adds the two cheapest things that fix those two facts, and
nothing more.

**The reminder** (``render_reminder``) rides the current user message, the same
seam and the same lifetime as the research memo: injected at assembly, stripped
before persist, so it never accumulates across turns and never becomes history.
It is ~60 tokens of the same instruction, sitting where recency helps instead of
hurting.

**The bar** (:class:`ReportShapeGate`) is a deterministic markdown check - no
model call, no evidence, no latency - so unlike the verify gate it can afford to
run on *every* turn, which is exactly where the template was losing. A draft
missing a section bounces back once with an instruction to rewrite it into the
template while keeping every finding, source and caveat.

What it deliberately does **not** do, and why:

* **It never rewrites the draft itself.** Restructuring a finished answer is the
  failure class this repo has measured twice - an upstream framework's
  extraction stage carried gold on 71/120 questions into 58/120 boxed fields,
  dropping 10.83pp while inventing nothing, and dr@1.6's salvage seam failed
  identically. The rewrite is asked of the model, in the generation where it can
  still consult its own evidence; this module only decides whether to ask.
* **It bounces only for a MISSING section.** A decorated heading
  (``## 1. Answer``, ``## **Answer**``, ``## Findings (as a slide outline)`` - the
  last is a real shape from these sessions), a translated heading (a Chinese
  ``## Answer``), a heading at the wrong level, or three sections in the wrong
  order are all recorded and all shipped. Each bounce
  costs a full generation, and a reader loses nothing to a numbered or bolded
  heading; only an absent section is missing content the template promised.
  The ruler is deliberately lax in one direction and not the other: judging a
  present section absent spends a generation on punctuation, judging an absent
  one present ships one malformed reply. The second is the cheaper mistake, so
  the matcher takes it.
* **A bounce leaves no history.** The rejected draft and the rewrite request are
  injected as ``_recovery_synthetic`` scaffolding: the re-sample reads them, the
  session never stores them. Persisting them would contradict the paragraph
  above - the outline the bar just rejected would sit in the next turn's context
  as an example of what to write. Its length is kept (``draft_chars``): against
  the delivered ``final_shape.visible_chars`` that is the rewrite's shrink, and
  it is the only way to ask whether a bounce cost evidence, since the draft
  itself is gone from every record.
* **It never bounces an empty draft.** An answerless terminal belongs to
  ``ForcedFinalizeGate``, which runs ahead of this one. "May improve a record,
  never blank one" is the same rule ``final_shape`` states, one layer up.
* **It bounces at most once per turn**, and fails open on anything unexpected.
"""

from __future__ import annotations

import logging
import re

from raven.contracts.loop_hooks import HookDecision
from raven.i18n import t_in
from research_flow.gates.base import Gate, GateCtx
from research_flow.support.answer_text import closing_tag_bar, visible_answer
from research_flow.support.brief_checklist import render_checklist
from research_flow.support.report_markdown import names_sources, scan_sections

logger = logging.getLogger(__name__)

#: Section headings the template promises, in the order it promises them.
REPORT_SECTIONS: tuple[str, ...] = ("Answer", "Findings", "Limitations")

#: ``finalShape.reportLayout`` value for the reader form of the template: the answer as
#: the opening blockquote, the body under its own ``##`` headings, the limits last.
READER_LAYOUT = "reader"

#: What each section is called in the reader layout, for text the model reads back.
_READER_PART_NAMES = {
    "Answer": "the opening answer blockquote",
    "Findings": "the body under `##` headings",
    "Limitations": "the closing section on what could not be verified",
}
#: The same part when the report closes with its list of sources: the limits are no longer the last section.
_SOURCED_LIMITS_NAME = "the section on what could not be verified"
#: The headings the contract fixes for the limits of that report. The clause and the
#: reminder spell them to the model, and the parse finds the limits by them.
LIMITS_HEADINGS = {"en": "Limitations", "zh": "\u672a\u6838\u9a8c\u9879"}

# Delimiters so ``strip_reminder`` can take the reminder back out before the
# turn is persisted. Same reasoning as the research memo's: the block is rebuilt
# at every assembly, so persisting it would accumulate - turn three would carry
# two stale copies as history plus a fresh one. Suffix-anchored on the way out
# (see strip_reminder), which is what lets it compose with the memo and recovery
# blocks: those are prepended and stripped by prefix, this one is appended and
# stripped by suffix.
REMINDER_OPEN = "[report format reminder]"
REMINDER_CLOSE = "[/report format reminder]"

_REMINDER_BODY = (
    "Reply with the three-section report: `## Answer`, `## Findings`, "
    "`## Limitations`, in that order, all three present. If this message asks "
    "for another shape - an outline, slides, a table, JSON, one word - that "
    "shape goes inside the sections, not in place of them."
)
# How the reader layout's last part is named to the model. With ``sources`` the report
# closes with its list of sources, and the limits are the section before it.
_READER_LIMITS = (
    "closing `##` section on what could not be verified (`## Limitations` in English; "
    "in any other language, that language's words, with no English word in the heading)"
)
_READER_LIMITS_SOURCED = (
    f"`##` section on what could not be verified (`## {LIMITS_HEADINGS['en']}` in English, "
    f"`## {LIMITS_HEADINGS['zh']}` in Chinese; in any other language, that "
    "language's words, with no English word in the heading), then the list of the pages "
    "the report cites under the last `##` heading (`## Sources` in English, "
    "`## \u6765\u6e90` in Chinese)"
)
_REMINDER_READER = (
    "Reply with the report in its three parts: the answer as the opening blockquote "
    "with no label before it (no word and colon, in any language), then the body "
    "under `##` headings, then the "
    "{limits}. "
    "If this message asks for another shape - an outline, slides, a table, JSON, one "
    "word - that shape goes inside the body, not in place of the report."
)
_REMINDER_BODY_READER = _REMINDER_READER.format(limits=_READER_LIMITS)
# The outline style puts the report's `#` title above the answer.
_UNTITLED_OPENING = "Reply with the report in its "
_TITLED_OPENING = "Reply with the report's `#` title line, then the report in its "
_UNTITLED_START = "begin it at the blockquote directly"
_TITLED_START = "begin it at the `#` title line, the blockquote right under it"
_REMINDER_BODY_READER_SOURCED = _REMINDER_READER.format(limits=_READER_LIMITS_SOURCED)
# The page's report without its limits: the answer and the body, the list of sources closing it.
_READER_SOURCES_ONLY = (
    "list of the pages the report cites under the last `##` heading (`## Sources` in English, "
    "`## \u6765\u6e90` in Chinese), with no section on what could not be verified"
)
_REMINDER_BODY_READER_NO_LIMITS = (
    _REMINDER_READER.format(limits=_READER_SOURCES_ONLY)
    .replace("in its three parts", "in its two parts", 1)
    .replace("then the body under `##` headings, then the ", "then the body under `##` headings, closing with the ", 1)
)
_THIRD_PART_WHERE = "the body"

# Any heading level, any decoration around the name. Every one of these
# deviations shows up in real replies and none costs the reader anything, so they
# are measured here and tolerated by the gate rather than paid for with a
# re-generation. ``##`` is what the clause asks for; a model that writes ``###``
# still delivered the section.
_HEADING_RE = re.compile(r"^[ \t]{0,3}(#{1,6})[ \t]+(.+?)[ \t]*$", re.M)

# Leading decoration: a list number (``1.`` / ``2)``), bold markers, an emoji, a
# bullet. Stripped before matching. Numbered and bolded headings are among the
# most common things a model does to a template it was given, and treating them
# as absent sections would make the bar's measured price mostly the price of
# punctuation - which is the number that decides whether it ships on.
_LABEL_NOISE_RE = re.compile(r"^(?:[\W_]*\d+[.)])?[\W_]*")

# Matched anywhere in the cleaned label, not just at its start: ``## Key
# Findings`` and ``## The Answer`` are the section. Singular stems so
# ``## Limitation`` counts, and the left guard is ``[a-z]`` rather than ``\b`` so
# a CJK-prefixed heading (a Chinese word before ``Answer``) still matches - CJK
# is a word character, and ``\b`` would refuse the boundary.
#
# The Chinese alternates are tolerance, not endorsement. Product traffic here is
# largely Chinese - the session that motivated this whole module was - and a model
# answering in Chinese translates its headings. Reading those as three absent
# sections would bounce an entire language for the spelling of its headings, which
# is the same mistake as bouncing ``## 1. Answer``, one order of magnitude up.
# ``annotated`` still records the deviation, so a batch can ask how often it happens.
#
# The alternates are spelled as ``\u`` escapes so the source carries no CJK
# characters; the compiled patterns are unchanged. The three "could not be verified"
# forms are the reader layout's own Chinese heading for the limits.
_SECTION_RE = {
    name: re.compile(rf"(?<![a-z]){stem}|{alt}", re.I)
    for name, stem, alt in (
        ("Answer", "answer", "\u56de\u7b54|\u7b54\u6848|\u7ed3\u8bba"),
        ("Findings", "finding", "\u53d1\u73b0|\u7814\u7a76\u53d1\u73b0|\u8c03\u7814"),
        (
            "Limitations",
            "limitation",
            "\u5c40\u9650|\u9650\u5236|\u4e0d\u8db3|\u672a\u80fd\u6838\u5b9e|\u672a\u6838\u5b9e|\u65e0\u6cd5\u6838\u5b9e",
        ),
    )
}

# The limits heading of a report that closes with its sources. The English name opens
# the heading, so a body heading that only holds the word ("Rate limitations") is not
# the limits. No list of other words stands beside it: a word list reads a body heading
# that holds one of its words as the limits, and never names every wording.
_FIXED_LIMITS_RE = re.compile(rf"^limitations?(?![a-z])|{LIMITS_HEADINGS['zh']}", re.I)
# The fixed heading opening the label, after a Chinese numeral if one numbers it. Limits
# under a heading that opens with another topic (advice, then the Chinese heading) share their
# section with it, so that report is missing them and gets the one rewrite.
_FIXED_LIMITS_FIRST_RE = re.compile(
    rf"(?:[\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341]{{1,3}}\u3001)?\s*"
    rf"(?:limitations?(?![a-z])|{LIMITS_HEADINGS['zh']})",
    re.I,
)

# The reader layout's answer: an optional ``#`` title, then the blockquote that opens
# the reply.
_LEAD_RE = re.compile(r"\s*(?:#[ \t][^\n]*\n)?\s*")
_QUOTE_RE = re.compile(r"(?:[ \t]{0,3}>[^\n]*(?:\n|\Z))+")


def _section_heading(line: str) -> tuple[int, str] | None:
    match = _HEADING_RE.match(line)
    return (len(match.group(1)), match.group(2).strip()) if match else None


def _reader_sections(
    text: str, sources: bool = False, limits: bool = True
) -> tuple[dict[str, tuple[float, bool, bool]], bool]:
    """Sections found under the reader layout, and whether a ``##`` follows the limits.

    With ``sources`` the report closes with its list of sources: a last ``##`` heading
    that names one is neither the limits nor a section out of place after them. The
    limits of that report are the section under the fixed heading (``LIMITS_HEADINGS``);
    without one, the last ``##`` section above the sources, recorded as annotated.

    Same direction of tolerance as the sections parse: a reply written in the old
    three-heading form still delivers all three parts, so ``## Answer`` counts as the
    answer (recorded as annotated), and a body written without headings counts when an
    answer blockquote stands above it. The second condition is what keeps a clarify
    written as prose - no blockquote, no headings - reading as no report at all.
    """
    found: dict[str, tuple[float, bool, bool]] = {}
    quote = _QUOTE_RE.match(text, _LEAD_RE.match(text).end())
    quote_end = None
    if quote and re.sub(r"[>\s]", "", quote.group()):
        found["Answer"] = (-1, False, False)
        quote_end = quote.end()
    heads = [
        (section.heading.start, section.heading.level, section.heading.label)
        for section in scan_sections(text, _section_heading)
        if section.heading.level >= 2
    ]
    labels = [_LABEL_NOISE_RE.sub("", label) for _, _, label in heads]

    level_two = [i for i, (_, level, _) in enumerate(heads) if level == 2]
    closing = None
    limits_re = _FIXED_LIMITS_RE if sources else _SECTION_RE["Limitations"]
    if sources and level_two:
        last = labels[level_two[-1]]
        # A heading that names the limits is the limits, whatever else it names.
        if names_sources(last) and not limits_re.search(last):
            closing = level_two.pop()
    above = range((len(heads) if closing is None else closing) - 1, -1, -1)
    # Without limits in the contract every ``##`` above the sources is body.
    limits_at = next((i for i in above if limits_re.search(labels[i])), None) if limits else None
    named = limits_at is not None
    shared = sources and named and not _FIXED_LIMITS_FIRST_RE.match(labels[limits_at])
    if shared:
        limits_at = None
    # The contract puts the limits in the last ``##`` section, in the reply's own
    # language, so no word list names every heading it allows: with a section above
    # it, the last ``##`` heading is the limits. A listed word in the first heading
    # with no body above it is a body heading that names a limit (export limits, a
    # labour shortfall), since the body comes before the limits.
    body_above = quote_end is not None and bool(heads) and bool(text[quote_end : heads[0][0]].strip())
    if not limits:
        pass
    elif sources:
        if limits_at is None and not shared and level_two and (len(level_two) >= 2 or body_above):
            limits_at = level_two[-1]
    elif (limits_at is None or (limits_at == 0 and not body_above)) and len(level_two) >= 2:
        limits_at = level_two[-1]
    answer_at = None
    if "Answer" not in found:
        answer_at = next(
            (i for i in reversed(above) if i != limits_at and _SECTION_RE["Answer"].search(labels[i])), None
        )
        if answer_at is not None:
            found["Answer"] = (answer_at, True, heads[answer_at][1] != 2)

    body = [i for i in reversed(above) if i not in (limits_at, answer_at) and (limits_at is None or i < limits_at)]
    if body:
        found["Findings"] = (body[0], False, all(heads[i][1] != 2 for i in body))
    elif quote_end is not None:
        ends = [heads[i][0] for i in (limits_at, closing) if i is not None]
        if text[quote_end : min(ends, default=len(text))].strip():
            found["Findings"] = (-0.5, True, False)

    trailing = False
    if limits_at is not None:
        found["Limitations"] = (limits_at, sources and not named, heads[limits_at][1] != 2)
        trailing = any(heads[i][1] == 2 for i in range(limits_at + 1, len(heads)) if i != closing)
    return found, trailing


def render_reminder(
    task: str = "", layout: str = "sections", sources: bool = False, titled: bool = False, limits: bool = True
) -> str:
    """The per-turn reminder block, delimiters included.

    ``task`` is this turn's user message. When it carries constraints a parser can settle -
    how many items, what is excluded, what artefacts are named - they ride inside the same
    block, for the same reason the template reminder does: the request itself is fifteen
    thousand tokens up the context by the time the report is written, and the 2026-09-04
    head-to-head lost three dimensions to constraints that were stated there and satisfied
    by intention rather than by checking.

    Inside the block rather than beside it, so one delimiter pair still bounds everything
    injected and ``strip_reminder`` needs no second case. Empty task, or a task with no
    machine-readable constraints, renders exactly the bytes this function always rendered.

    ``sources`` is the reader layout whose report closes with its list of sources, and
    ``titled`` the outline style, whose report opens with a ``#`` title line. Without
    ``limits`` that report has no section on what could not be verified.
    """
    if layout == READER_LAYOUT and sources and not limits:
        body = _REMINDER_BODY_READER_NO_LIMITS + render_checklist(task, limits=_THIRD_PART_WHERE)
    elif layout == READER_LAYOUT and sources:
        body = _REMINDER_BODY_READER_SOURCED + render_checklist(task, limits=_SOURCED_LIMITS_NAME)
    elif layout == READER_LAYOUT:
        body = _REMINDER_BODY_READER + render_checklist(task, limits=_READER_PART_NAMES["Limitations"])
    else:
        body = _REMINDER_BODY + render_checklist(task)
    if titled and layout == READER_LAYOUT:
        body = body.replace(_UNTITLED_OPENING, _TITLED_OPENING, 1)
    return f"{REMINDER_OPEN} {body} {REMINDER_CLOSE}"


def strip_reminder(content: str) -> str:
    """Remove an injected reminder from a message before it is persisted.

    Suffix-anchored and delimiter-exact, for the reason ``strip_memo`` gives for
    being prefix-anchored and delimiter-exact: a looser match that cut at a blank
    line would leave half a block behind on some inputs, and half a block is
    worse than either whole outcome. A message that does not end in the closing
    delimiter is returned untouched.
    """
    if not content:
        return content
    stripped = content.rstrip()
    if not stripped.endswith(REMINDER_CLOSE):
        return content
    start = stripped.rfind(REMINDER_OPEN)
    if start < 0:
        return content
    return stripped[:start].rstrip()


class ReportShape:
    """What one draft's markdown says about the template. Pure; no I/O.

    ``missing`` is the only field the gate acts on. The rest exist so a batch can
    ask how often the model deviated in ways nobody bounced - a deviation that is
    tolerated but never counted is indistinguishable from one that never happened,
    which is the shape that made ``dedup_skipped`` unreadable for two versions.
    """

    __slots__ = ("present", "missing", "annotated", "off_level", "in_order", "empty")

    def __init__(self, text: str, layout: str = "sections", sources: bool = False, limits: bool = True) -> None:
        if layout == READER_LAYOUT:
            found, trailing = _reader_sections(text or "", sources, limits=limits or not sources)
            required = REPORT_SECTIONS if limits or not sources else REPORT_SECTIONS[:2]
            self._settle(text, found, trailing, required)
            return
        found: dict[str, tuple[float, bool, bool]] = {}
        for order, section in enumerate(scan_sections(text or "", _section_heading)):
            label = section.heading.label
            cleaned = _LABEL_NOISE_RE.sub("", label)
            # No ``break``: one heading can satisfy two sections
            # (``## Findings and Limitations``, or its Chinese equivalent) and is
            # counted for both, which is the same direction as the tolerance
            # above - the reader has both sections, and refusing them would spend
            # a generation on a conjunction. The pair then shares one ``order``,
            # so a combined heading can read ``in_order=False`` on a layout nobody
            # would call out of order; that is a recorded deviation, not a bounce.
            for name in REPORT_SECTIONS:
                if name not in found and _SECTION_RE[name].search(cleaned):
                    # ``annotated`` compares the RAW label: the decoration the
                    # matcher just ignored is still a deviation, and a tolerated
                    # deviation nobody counts reads exactly like one that never
                    # happened.
                    found[name] = (order, label.lower() != name.lower(), section.heading.level != 2)
        self._settle(text, found, False)

    def _settle(
        self,
        text: str,
        found: dict[str, tuple[float, bool, bool]],
        trailing: bool,
        required: tuple[str, ...] = REPORT_SECTIONS,
    ) -> None:
        self.empty = not (text or "").strip()
        self.present = tuple(n for n in required if n in found)
        self.missing = tuple(n for n in required if n not in found)
        self.annotated = tuple(n for n in self.present if found[n][1])
        self.off_level = tuple(n for n in self.present if found[n][2])
        seen = [found[n][0] for n in self.present]
        self.in_order = seen == sorted(seen) and not trailing

    @property
    def well_formed(self) -> bool:
        return not self.missing

    def counters(self) -> dict[str, object]:
        """Observer payload. Read-only; recorded beside the answer."""
        return {
            "well_formed": self.well_formed,
            "present": list(self.present),
            "missing": list(self.missing),
            "annotated_headings": list(self.annotated),
            "off_level_headings": list(self.off_level),
            "in_order": self.in_order,
        }


# The closing sentence exists because a bounced model tends to answer the bounce
# like a chat message: one observed rewrite opened with "The reviewer says my
# reply is missing..." and ran that deliberation straight into "## Answer" on the
# same line - the preamble shipped as answer text, and a glued heading is not a
# markdown heading, so the rewrite left unsatisfied the very section it was
# bought to add (the gate's receipt read bounces=1, shipped_malformed=true).
_REWRITE_PROMPT = (
    "Your reply above is missing the required section(s): {missing}. Rewrite it "
    "as the three-section report - `## Answer`, `## Findings`, `## Limitations`, "
    "in that order, all three present - keeping every finding, every source URL "
    "and every caveat you already wrote. Do not shorten it, do not drop evidence, "
    "and do not research anything new. If this turn was asked for another shape "
    "(an outline, slides, a table), keep that content inside `## Findings`. "
    "The rewrite is itself the reply the reader receives: begin it at `## Answer` "
    "directly, each heading at the start of its own line, and do not acknowledge "
    "this instruction or narrate what you are changing."
)
_REWRITE_PROMPT_READER = (
    "Your reply above is missing: {missing}. Rewrite it as the report in its three "
    "parts - the answer as the opening blockquote with no label before it (no word "
    "and colon, in any language), "
    "then the body under `##` headings, then the {limits} - keeping every finding, every "
    "source URL and every caveat you already wrote, and every section name the task "
    "gave, word for word with its numbering. Do not shorten it, do not drop "
    "evidence, and do not research anything new. If this turn was asked for another "
    "shape (an outline, slides, a table), keep that content inside the body. The "
    "rewrite is itself the reply the reader receives: begin it at the blockquote "
    "directly, each heading at the start of its own line, and do not acknowledge this "
    "instruction or narrate what you are changing."
)


def rewrite_prompt(
    missing: tuple[str, ...], layout: str = "sections", sources: bool = False, titled: bool = False, limits: bool = True
) -> str:
    if layout == READER_LAYOUT and sources and not limits:
        text = (
            _REWRITE_PROMPT_READER.replace("in its three", "in its two", 1)
            .replace("headings, then the {limits}", "headings, closing with the {limits}", 1)
            .format(missing=", ".join(_READER_PART_NAMES[n] for n in missing), limits=_READER_SOURCES_ONLY)
        )
        return text.replace(_UNTITLED_START, _TITLED_START, 1) if titled else text
    if layout == READER_LAYOUT:
        sourced = {"Limitations": f"{_SOURCED_LIMITS_NAME}, under its fixed heading and no other"}
        names = {**_READER_PART_NAMES, **sourced} if sources else _READER_PART_NAMES
        text = _REWRITE_PROMPT_READER.format(
            missing=", ".join(names[n] for n in missing),
            limits=_READER_LIMITS_SOURCED if sources else _READER_LIMITS,
        )
        return text.replace(_UNTITLED_START, _TITLED_START, 1) if titled else text
    return _REWRITE_PROMPT.format(missing=", ".join(missing))


def interrupted_report_guidance(
    task: str, layout: str = "sections", sources: bool = False, titled: bool = False, limits: bool = True
) -> str:
    return (
        "This research turn was interrupted before completion. Give the best-supported "
        "partial answer, preserve source URLs and uncertainty, and state what remains "
        "unfinished. Do not present the partial result as a completed investigation. "
        "Reply in the same language as the user's request.\n\n"
        f"{render_reminder(task, layout, sources, titled, limits)}"
    )


def interrupted_report_rewrite_prompt(
    draft: str, layout: str = "sections", sources: bool = False, titled: bool = False, limits: bool = True
) -> str | None:
    missing = ReportShape(draft, layout, sources, limits).missing
    if not missing:
        return None
    where = (
        (_THIRD_PART_WHERE if not limits else _SOURCED_LIMITS_NAME if sources else _READER_PART_NAMES["Limitations"])
        if layout == READER_LAYOUT
        else "Limitations"
    )
    return (
        rewrite_prompt(missing, layout, sources, titled, limits)
        + f" Keep the interruption and unfinished work explicit {'in' if where == _THIRD_PART_WHERE else 'under'} {where}."
    )


def interrupted_report_fallback(
    reason: str, layout: str = "sections", language: str = "en", limits: bool = True
) -> str:
    """The reply when nothing better survives. The reader layout's headings are in ``language``."""
    if layout == READER_LAYOUT and not limits:
        return (
            f"> {reason}\n\n"
            f"## {t_in(language, 'Partial result')}\n"
            f"{t_in(language, 'The available record could not be summarized into a reliable partial result.')} "
            f"{t_in(language, 'The research turn ended before the task was complete.')}"
        )
    if layout == READER_LAYOUT:
        return (
            f"> {reason}\n\n"
            f"## {t_in(language, 'Partial result')}\n"
            f"{t_in(language, 'The available record could not be summarized into a reliable partial result.')}\n\n"
            f"## {t_in(language, 'Limitations')}\n"
            f"{t_in(language, 'The research turn ended before the task was complete.')}"
        )
    return (
        f"## Answer\n{reason}\n\n"
        "## Findings\nThe available record could not be summarized into a reliable partial result.\n\n"
        "## Limitations\nThe research turn ended before the task was complete."
    )


class ReportShapeGate(Gate):
    """Bounce a terminal draft that is missing a template section, once.

    Deliberately **not** wrapped in ``GatedHook``: it is the one DR observer that
    must run on a non-research turn, because that is the stratum where the
    template loses (2/9 well-formed against 8/14 on research turns). It is safe
    there in a way the other observers are not - it makes no model call, reads no
    evidence, and its whole verdict is a markdown parse of text the turn already
    produced.

    Ordered after ``DraftReviewerGate`` so substance is settled before layout: on
    a turn the reviewer rejects, its bounce short-circuits the chain (first
    rollback wins) and this gate reads the revision instead of the draft that was
    already going to be replaced.
    """

    def __init__(
        self,
        *,
        closing_tag_required: bool = False,
        layout: str = "sections",
        sources: bool = False,
        titled: bool = False,
        limits: bool = True,
    ) -> None:
        self._closing_tag_required = closing_tag_required
        self._layout = layout
        self._sources = sources
        self._titled = titled
        self._limits = limits

    @property
    def name(self) -> str:
        return "ReportShapeGate"

    async def after_iteration(self, ctx: GateCtx) -> HookDecision:
        if getattr(ctx.response, "has_tool_calls", False):
            return HookDecision()
        draft = visible_answer(
            getattr(ctx.response, "content", None) or "",
            closing_tag_required=closing_tag_bar(
                self._closing_tag_required,
                getattr(ctx.response, "reasoning_content", None),
            ),
        )
        if not draft:
            # An answerless terminal is ForcedFinalizeGate's, and a gate that
            # bounced it would be asking a turn with nothing to say to say it in
            # three sections.
            return HookDecision()

        shape = ReportShape(draft, self._layout, self._sources, self._limits)
        # ``report_shape_gate``, not ``report_shape``: the loop seam records the
        # shape that SHIPPED under the latter, and these are two different facts.
        # Same split the verify gate draws - the delivered verdict is near
        # constant, what varies is the friction it took to get there.
        state = ctx.metadata.setdefault("report_shape_gate", {"bounces": 0})
        # A joined string, not a list: ``_scalar_snapshot`` exports scalars only
        # and drops everything else without a word, which is how three
        # ForcedFinalizeGate counters went missing and a downstream scorer never
        # fired. This field is the one that says WHY a bounce happened, and the
        # observer writing it cannot see that it was dropped.
        # Union across the turn's passes, not the latest read. Overwriting blanks
        # the field exactly when the bar WORKED: a bounce whose rewrite landed
        # exported ``bounces: 1, missing_seen: ""`` and lost the one fact that
        # says what the generation was spent on. The cost is that on a
        # ``shipped_malformed`` turn the union cannot say which half triggered
        # the bounce and which survived the rewrite; the delivered
        # ``report_shape.missing`` gives the residual, and the trigger set is
        # exact whenever the rewrite worked - which is the population the knob is
        # priced on.
        seen = {n for n in state.get("missing_seen", "").split(",") if n}
        seen.update(shape.missing)
        state["missing_seen"] = ",".join(n for n in REPORT_SECTIONS if n in seen)
        if shape.well_formed:
            return HookDecision()
        if state["bounces"] >= 1:
            # Fail-open, and say so in the record: the second malformed draft
            # ships. "Asked twice and still shipped" and "never asked" are
            # different states, and only the first one is evidence that the
            # prompt-side fix has run out of road.
            state["shipped_malformed"] = True
            return HookDecision(notes=["report_shape: still malformed after one rewrite; shipping"])

        state["bounces"] += 1
        # The other half of the shrink ratio: ``final_shape`` stamps the
        # delivered ``visible_chars``, and without the pre-rewrite size nothing
        # can ask whether the rewrite dropped evidence - the one failure this
        # module is built to avoid, asserted in _REWRITE_PROMPT and unverifiable
        # until now. The draft itself leaves no trace to fall back on: it is
        # synthetic scaffolding, so it never reaches the session, and benchmarks
        # run with tracing off, so the journal checkpoint is not there either.
        state["draft_chars"] = len(draft)
        logger.warning(
            "report-shape: draft missing %s; bouncing back for one rewrite",
            ", ".join(shape.missing),
        )
        return HookDecision(
            rollback=True,
            rollback_inject=[
                # ``_recovery_synthetic``: visible to the re-sample, gone before
                # the turn is persisted. Without it the malformed draft becomes
                # permanent history - and this module's whole argument is that an
                # earlier outline in the history outweighs a clause in the system
                # prompt, so a bounce would plant the very few-shot it just paid a
                # generation to remove. It also stops a bounced turn from
                # persisting its answer twice.
                {"role": "assistant", "content": draft, "_recovery_synthetic": True},
                {
                    "role": "user",
                    "content": rewrite_prompt(shape.missing, self._layout, self._sources, self._titled, self._limits),
                    "_recovery_synthetic": True,
                },
            ],
            notes=[f"report_shape: missing {', '.join(shape.missing)}, rewriting"],
        )


__all__ = [
    "LIMITS_HEADINGS",
    "READER_LAYOUT",
    "REMINDER_CLOSE",
    "REMINDER_OPEN",
    "REPORT_SECTIONS",
    "ReportShape",
    "ReportShapeGate",
    "render_reminder",
    "strip_reminder",
]
