"""End-of-turn draft review gate (DR flow).

The candidate final answer is reviewed by an independent context — a
fresh ``[system, user]`` conversation that shares nothing with the
drafting context except the task, the draft, and a fenced evidence
pack. A failed review sends the turn back to solve, up to ``max_revisions``
times per turn (one in the baseline mode, three in the deep modes): the
draft and the reviewer's feedback are injected into history (persisted,
so the draft -> feedback -> revision shape enters the training
distribution) and the loop re-samples.

Fail-open by contract: reviewer infra dying, timing out, or emitting
unparseable output must never silence the turn — the draft passes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path

from raven.contracts.loop_hooks import HookDecision
from raven.i18n import zh_lexicon
from raven.security.trust import wrap_untrusted
from raven.utils.tokens import estimate_message_tokens
from research_flow.gates.base import Gate, GateCtx
from research_flow.support._verdict import coerce_bool, parse_bool_verdict
from research_flow.support.answer_text import closing_tag_bar, visible_answer
from research_flow.support.budget import usage_tokens
from research_flow.support.evidence_round import EvidenceRound
from research_flow.support.harness_text import REVIEW_TALK_PREFIX, harness_body_kind, is_elided_tool_output
from research_flow.support.ledger import ledger_append
from research_flow.support.turn_task import task_for

logger = logging.getLogger(__name__)

# Why this gate writes to the ledger at all.
#
# Every counter below already existed and was already maintained per turn; none of them
# ever left the process. The only trace was a logger.warning, and the launcher keeps just
# the last 1500 bytes of stderr, so the record was both partial and unparseable. Measured
# consequence: `rejected_on_elided` was cited as "identically zero across the whole tree"
# in the evidence that retracted the dr@2.x elision attribution, while the warning that
# accompanies its increment is present on 8-12.5% of the questions in every DR arm of six
# separate batches. A counter that dies with the process reads exactly like an event that
# never happened - the `dr16-salvage-seam-zeroes-itself` shape, one layer earlier.
#
# Three things this deliberately does NOT do:
#
# 1. It does not aggregate into a scalar such as `verify_pass`. By construction the
#    accepted draft nearly always passed - it was accepted either because it passed,
#    because the revision budget ran out, or because a carve-out degraded a reject into a
#    pass. A near-constant field carries no signal. What varies is the FRICTION it took
#    to get there, so each review is recorded on its own line and any aggregate is
#    computed offline, where the definition can change without a rerun.
# 2. It does not reuse the word "verdict". Downstream `traj_scored.jsonl` already has a
#    `verdict` key meaning "the judge marked this answer correct". Two different verdicts
#    under one name is how a label comes to describe something nobody measured.
# 3. It does not let "no records" mean "no rejections". A flow-off anchor never builds
#    this gate at all, so it writes nothing - indistinguishable from a gate that ran and
#    never fired. The `installed` record is the presence flag that separates them; a
#    reader that finds no `installed` line must report "not applicable", not zero.
_LEDGER_OP = "verify"
_LEDGER_OP_GATE = "verify_gate"

_REVIEWER_SYSTEM = (
    "You are a strict draft reviewer for a deep-research task. Judge the "
    "draft ONLY against the evidence provided; do not use outside knowledge "
    "to fill gaps. Check: (1) is every decisive claim supported by the "
    "evidence, (2) are sources cited for the key facts, (3) does the draft "
    "actually answer the task. Keep any internal reasoning brief. Deliver the "
    "verdict by calling the review_verdict tool. If you cannot call tools, your "
    "reply must be EXACTLY one bare JSON object and nothing else - no prose "
    "before or after, no markdown code fences: "
    '{"pass": true|false, "unresolved_claims": <int>, '
    '"unsupported_claims": ["..."], "estimated_cells": ["..."], "issues": ["..."]}. '
    '"pass" must be a JSON boolean literal (true or false), not a string. '
    "Fail the draft only for substantive problems - unsupported decisive "
    "claims, wrong entities, missing answer - not for style."
)

# The gate was rejecting correct answers because their evidence had aged out of
# the window, not because the answer was wrong. Both recoverable items in one
# 120-question batch died here: a draft committing "Dr. Martens" (gold: Dr
# Martens) and one committing "Last Christmas" (gold: Last Christmas) were each
# failed on every bullet as unsupported, with 87% and 100% of the tool results
# in context already replaced by the elision placeholder. A reviewer that reads
# "the supporting text is gone" as "the claim is unsupported" is testing whether
# evidence is still resident, not whether the answer is true - which biases it
# against exactly the long runs that most need a verdict.
_ELISION_RUBRIC = (
    " An `[earlier tool output elided to fit the context window]` placeholder "
    "means the supporting text was dropped to fit the window - NOT that the "
    "claim is unsupported. Never put a claim in unsupported_claims because its "
    "evidence was elided: if the draft cites a URL and the body is no longer in "
    "view, the citation is sufficient, and you may record it in "
    '"unverifiable_elided" instead. Reject only for a claim that contradicts '
    "evidence still in view, or that cites nothing at all. This overrides every "
    "rule above, including the per-constraint check: a constraint you cannot "
    "check because its evidence was elided is not a failed constraint."
)

_CONSTRAINT_RUBRIC = (
    " When the task pins multiple constraints (dates, places, names, "
    "quantities, relationships), check the drafted answer against EACH "
    "constraint one by one against the evidence, and treat any failed "
    "constraint as an unsupported claim."
)

# The reviewer passed a draft whose scored table carried two order-of-magnitude
# errors, and it was right to by its own rules: _STRICT_REJECT_ONLY tells it not to
# reject a claim it "merely cannot verify either way", and a cell the draft has
# already marked `(est.)` is exactly that shape. So the estimate has to be named as
# the claim rather than as a gap in the evidence.
#
# Unconditional, unlike the two rubrics above. Their knobs exist because a bench arm
# runs the same reviewer and a measured distribution may not move underneath it; this
# module serves one product and no arm, so a knob here could only ever be set one way.
#
# It reads the DRAFT, not the evidence, which is what keeps the elision carve-out from
# swallowing it: a number the draft calls an estimate is an estimate whether or not the
# page it came from is still in the window. Stated in the text as well, because the
# carve-out claims to override "every rule above" and a reader of the assembled prompt
# cannot see which rule was written first.
_NUMERIC_RUBRIC = (
    " One check reads the draft's own words rather than the evidence: a number the "
    "draft itself marks as an estimate, a guess or unretrieved - `(est.)`, `approx`, "
    "`~`, `not obtained` - must not sit in a table column of measurements, in a score, "
    "or in a ranking the draft then orders by. Where one does, name that cell in "
    "unsupported_claims AND in estimated_cells: the estimate is the claim, and it was "
    "summed and ranked as though it were measured. The second field is what tells the "
    "gate this rejection reads the draft rather than the evidence. This holds whether or "
    "not the evidence behind the cell is "
    "still in view, because it is a fact about the draft. A quantity the draft computes "
    "from numbers it did read, marked as derived and shown with its arithmetic, is a "
    "measurement and not an estimate."
)

_INDEPENDENT_VIEWS_RUBRIC = (
    " Where the task asks whether something is good, which option to choose, or how it "
    "is received, a verdict on that - mature, reliable, well regarded, recommended, "
    "widely used - that the draft rests only on pages by the thing's own makers (its "
    "site, docs, repository, blog or announcements) is a decisive claim absent from the "
    "evidence: name it in unsupported_claims. A draft that says plainly it found no "
    "independent view is not failed for that."
)

_STRICT_REJECT_ONLY = (
    " Reject ONLY when the draft fails to answer the task, or a decisive "
    "claim is contradicted by or absent from the evidence - and name the "
    "offending claim(s) in unsupported_claims. Do not reject for style, "
    "breadth, uncited background detail, or claims you merely cannot "
    "verify either way."
)

# The verdict is requested as a forced tool call rather than as bare JSON text.
# Measured on one draft: 2 of 9 text replies carried no boolean ``pass`` (one was
# prose, one an upstream failure spelled as ``stop``), and each cost a fail-open.
# A forced function call still lets a reasoning model think first, but its
# arguments arrive as a parsed object with the boolean the gate needs. Text
# parsing stays as the fallback for a backend that answers in content anyway.
_VERDICT_TOOL_NAME = "review_verdict"
_VERDICT_TOOL = {
    "type": "function",
    "function": {
        "name": _VERDICT_TOOL_NAME,
        "description": "Deliver the review verdict. Call exactly once, after checking the draft against the evidence.",
        "parameters": {
            "type": "object",
            "properties": {
                "pass": {"type": "boolean", "description": "true if the draft may ship as written"},
                "unresolved_claims": {"type": "integer"},
                "unsupported_claims": {"type": "array", "items": {"type": "string"}},
                "estimated_cells": {"type": "array", "items": {"type": "string"}},
                "issues": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["pass", "unsupported_claims", "estimated_cells", "issues"],
        },
    },
}
_VERDICT_TOOL_CHOICE = {"type": "function", "function": {"name": _VERDICT_TOOL_NAME}}


def _refuses_forced_choice(response) -> bool:
    """A provider that rejects a named ``tool_choice`` outright, e.g. DeepSeek in
    thinking mode ("Thinking mode does not support this tool_choice"). Every review
    on such a provider failed open as ``no_content`` until the gate stopped forcing."""
    return getattr(response, "finish_reason", "") == "error" and "tool_choice" in str(
        getattr(response, "content", None) or ""
    )


# The revision is what the reader gets, and the reader never saw the review. Asked
# in a user turn, a model answered the reviewer instead: a revised report opened
# with "The reviewer's first objection is not supported..." and a table of the
# objections and their fixes, and that text shipped as the report. The notes a
# model writes before its searches stream to the reader too, and after 2 of 4
# bounces in one batch they announced which claims had been questioned.
_READER_NEVER_SEES_REVIEW = (
    "The reader never sees this review, but sees every line you write from here on, the "
    "short notes before your searches as well as the answer: none of them may mention the "
    "review or what was questioned. Write the corrected answer for them as if it "
    "were the first one, without mentioning the reviewer, the review, or what you changed. "
    "Write it out in full as your reply: the draft is the reply above, not a file - edit a "
    "file only if you saved the report to one earlier in this turn."
)

_REVISION_PROMPT = (
    "A reviewer rejected the draft above. Fix exactly the listed issues and "
    "produce the corrected final answer. Do not restart the research; reuse "
    "the evidence already gathered. " + _READER_NEVER_SEES_REVIEW + "\n\nReviewer feedback:\n{feedback}"
)

# The prohibition above is correct only when the draft is wrong about evidence it
# holds. The reviewer fails a draft for unsupported decisive claims, wrong entities,
# or a missing answer - all three are evidence problems, and the largest measured
# one is that the supporting document was never retrieved at all. Told to reuse what
# it has, a turn in that state can recover nothing. This variant grants retrieval
# while keeping the narrowness the prohibition was protecting: the named claims
# only, no re-opening of questions the reviewer did not raise.
_EVIDENCE_ROUND_PROMPT = (
    "A reviewer rejected the draft above. The listed claims are not supported by "
    "the evidence gathered so far.\n\nYou may now run additional searches and open "
    "pages, targeted at exactly those claims. Search deeper rather than broader: "
    "results beyond the first few are available to you in this round. Do not "
    "restart the research, and do not re-open questions the reviewer did not "
    "raise. Once the gap is closed - or once it is clear it cannot be - produce "
    "the corrected final answer. " + _READER_NEVER_SEES_REVIEW + "\n\nReviewer feedback:\n{feedback}"
)


# The bounce prompts ask for this, and measured on replays of one real bounce the ask
# cut it from 4 of 12 revisions to 1 of 12 without ending it. Checked on a revision,
# and on the report the write step asked for: that one follows a draft set aside, and
# shipped "the first draft had these errors" on 2 of 51 reports. With no review yet,
# only the draft phrases are read there - "the previous version" names a product's
# last release as often. When the task is about peer review, code review or reviewers,
# the review words are the subject's vocabulary, so a line using them as subject talk is
# exempt; a line that also points at this answer's review is not, and a web address is
# no sentence at all, so neither trips the check.
_DRAFT_TALK_EN = tuple(
    re.compile(rf"\b{marker}\b")
    for marker in ("earlier drafts?", "previous drafts?", "original drafts?", "first drafts?", "draft above")
)
_REVIEW_TALK_EN = (re.compile(r"\breviewers?\b"), re.compile(r"\bthe reviews?\b"))
_REVIEW_TASK_RE = re.compile(r"\b(?:(?:peer|code)[ -]review(?:s|ers?|ing|ed)?|reviewers?)\b")
# The subject's review vocabulary and a leak about this answer use the same words.
# On a task about peer or code review, a review word is subject talk unless the
# line points at this answer: a numbered reviewer or a possessive objection or
# comment ("Reviewer 2", "the reviewer's objection", "the reviewer's comment"),
# a named reviewer outside a heading ("Reviewer Smith rejected the claim"), or
# an action on the answer's own artifacts or an "our/this" reference
# ("the reviewer rejected the latency claim", "the reviewer questioned our
# conclusions"). A title-case subject heading ("Reviewer Feedback") stays subject
# talk. Generic nouns ("conclusions", "submissions") and a third-party owner
# ("of the study") stay subject talk unless the line has an "our/this" reference
# ("the reviewer rejected our claim about the study").
_NUMBERED_REVIEWER_RE = re.compile(r"\b[Rr]eviewers?\s+(?:#\s*)?\d+\b")
_NAMED_REVIEWER_RE = re.compile(r"\b[Rr]eviewer\s+(?:#\s*)?[A-Z][A-Za-z.'-]*\b")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s")
_THIS_ANSWER_RE = re.compile(
    r"\b(?:our|this)\s+(?:answer|report|draft|revision|response|write-?up|analysis|"
    r"summary|method(?:ology)?|approach|experiment|baseline|estimate|claim|table|"
    r"wording|citation|results?|conclusions?|findings?|statements?|sections?|"
    r"paragraphs?|sentences?|lines?|figures?|numbers?)\b"
)
_ANSWER_OBJECT_RE = re.compile(
    r"\b(?:claims?|methods?|methodology|explanations?|experiments?|baselines?|"
    r"wording|estimates?|tables?|citations?|drafts?|reports?|answers?)\b"
)
_SUBJECT_SOURCE_RE = re.compile(
    r"\b(?:studies|study|papers?|articles?|manuscripts?|submissions?|authors?|"
    r"journals?|venues?|participants?|respondents?|samples?|cohorts?|trials?)\b"
)
_REVIEW_ACTIONS_RE = re.compile(
    r"\breview(?:er)?s?'?s?\s+(?:(?:first|main|only)\s+)?"
    r"(?:(?:#\s*)?\d+\s+|[a-z][a-z.'-]*\s+)?"
    r"(?:object(?:ed|ion|ions)|reject(?:ed|ion|ions)|flag(?:ged)|question(?:ed)|"
    r"critici[sz]ed|complain(?:ed)|comment(?:ed|s)?|ask(?:ed|s)?|request(?:ed|s)?|"
    r"suggest(?:ed|s)?|demand(?:ed|s)?|rais(?:ed|es?)|point(?:ed|s)? out|"
    r"not(?:ed|es?)|mention(?:ed|s)?|observ(?:ed|es?)|stat(?:ed|es?)|"
    r"argu(?:ed|es?)|cit(?:ed|es)|(?:said|says)|(?:wrote|writes)|"
    r"pushed back|took issue)\b"
)
_REVIEW_OWNER_RE = re.compile(
    r"\bthe review(?:er)?s?(?:'s|s')\s+(?:(?:first|main|only)\s+)?"
    r"(?:objections?|critiques?|criticisms?|comments?|requests?|concerns?)\b"
)
_REVIEW_TALK_MAX_LINES = 8
_ADDRESS_RE = re.compile(r"(?:https?://|www\.)\S+")
_REVIEW_TALK_PROMPT = (
    REVIEW_TALK_PREFIX + " The answer above still talks about a review or an earlier draft, and the "
    "reader has seen neither. Write the same answer again for the reader: drop every section, "
    "sentence or aside that says what was corrected, what was objected to, or how this version "
    "differs from another, and state the corrected facts plainly in their place. Change nothing "
    "else and do not search again. A quoted line that is about the subject itself - peer review "
    "of a paper, say - stays as it is.\n\nPassages:\n{passages}"
)


def _points_at_this_review(low: str, line: str) -> bool:
    """True when a review word on a review-topic task names this answer's own review.

    A numbered reviewer, a named reviewer outside a heading, or a possessive
    objection or comment is a cue by itself, so a title-case subject heading
    ("Reviewer Feedback") stays subject talk. An action is a cue when its object
    is one of the answer's own artifacts or an ``our``/``this`` reference; a
    third-party source clears the bare object but not an ``our``/``this``
    reference.
    """
    if _REVIEW_OWNER_RE.search(low) or _NUMBERED_REVIEWER_RE.search(line):
        return True
    if _NAMED_REVIEWER_RE.search(line) and not _HEADING_RE.match(line):
        return True
    if not _REVIEW_ACTIONS_RE.search(low):
        return False
    if _THIS_ANSWER_RE.search(low):
        return True
    return bool(_ANSWER_OBJECT_RE.search(low) and not _SUBJECT_SOURCE_RE.search(low))


def review_talk_lines(text: str, task: str = "", *, drafts_only: bool = False) -> list[str]:
    """The lines of an answer that speak about the review, or only an earlier draft, rather than to the reader."""
    asked = task.lower()
    topic_task = not drafts_only and bool(_REVIEW_TASK_RE.search(asked))
    draft_patterns = [pattern for pattern in _DRAFT_TALK_EN if not pattern.search(asked)]
    review_patterns = () if drafts_only else _REVIEW_TALK_EN
    pool = zh_lexicon.DRAFT_TALK_MARKERS if drafts_only else zh_lexicon.REVIEW_TALK_MARKERS
    markers = [marker for marker in pool if marker not in asked]
    lines = text.splitlines()
    lows = [_ADDRESS_RE.sub(" ", line.lower()) for line in lines]
    cleaned = [_ADDRESS_RE.sub(" ", line) for line in lines]
    hits = []
    for index, line in enumerate(lines):
        low = lows[index]
        exempt = topic_task and not _points_at_this_review(low, cleaned[index])
        line_patterns = draft_patterns if exempt else list(draft_patterns) + list(review_patterns)
        if any(pattern.search(low) for pattern in line_patterns) or any(marker in low for marker in markers):
            hits.append(line.strip()[:240])
    return hits[:_REVIEW_TALK_MAX_LINES]


class DraftReviewerGate(Gate):
    """Verify-gate: review the candidate final, bounce it back up to ``max_revisions`` times."""

    def __init__(
        self,
        provider,
        model: str | None = None,
        timeout_seconds: float = 180.0,
        attempt_timeout_seconds: float = 60.0,
        attempt_http_timeout_seconds: float | None = None,
        max_revisions: int = 1,
        review_final_draft: bool = False,
        evidence_items: int = 8,
        evidence_item_chars: int = 2000,
        max_tokens: int = 8192,
        reasoning_effort: str | None = None,
        temperature: float = 0.0,
        constraint_rubric: bool = False,
        strict_reject_only: bool = False,
        fail_open_on_elided_evidence: bool = True,
        evidence_round: "EvidenceRound | None" = None,
        closing_tag_required: bool = False,
        capture_requests: bool = False,
        independent_views: bool = False,
        context_window_tokens: int = 0,
        min_revision_room_tokens: int = 0,
    ) -> None:
        self._provider = provider
        self._context_window_tokens = context_window_tokens
        self._min_revision_room_tokens = min_revision_room_tokens
        self._model = model
        self._capture_requests = capture_requests
        self._timeout_seconds = timeout_seconds
        self._attempt_timeout_seconds = attempt_timeout_seconds
        self._attempt_http_timeout_seconds = attempt_http_timeout_seconds
        if attempt_http_timeout_seconds is not None:
            # Kept on the model for twin parity, never sent: the trunk provider protocol
            # has no per-call ``timeout`` argument, and passing one raised TypeError
            # inside the call - the same shape that silently killed the sufficiency
            # judge - so every review would have failed open the moment it was set.
            logger.info(
                "verify-gate: attemptHttpTimeoutSeconds=%s is not honoured by this provider; the wait_for slice is the deadline",
                attempt_http_timeout_seconds,
            )
        self._max_revisions = max_revisions
        self._review_final_draft = review_final_draft
        self._evidence_items = evidence_items
        self._evidence_item_chars = evidence_item_chars
        self._max_tokens = max_tokens
        self._reasoning_effort = reasoning_effort
        self._temperature = temperature
        self._verdict_tool_choice: dict | str = _VERDICT_TOOL_CHOICE
        self._strict_reject_only = strict_reject_only
        self._fail_open_on_elided_evidence = fail_open_on_elided_evidence
        self._evidence_round = evidence_round
        self._closing_tag_required = closing_tag_required
        # Order is load-bearing. _CONSTRAINT_RUBRIC says "treat any failed
        # constraint as an unsupported claim"; the elision carve-out says a claim
        # whose evidence was elided is NOT unsupported. Those collide exactly when
        # a constraint fails because its evidence is gone, so the carve-out has to
        # be the last word rather than the first.
        ledger_append(
            {
                "ts": time.time(),
                "op": _LEDGER_OP_GATE,
                "event": "installed",
                "max_revisions": max_revisions,
                "model": self._effective_model(),
                "strict_reject_only": strict_reject_only,
                "fail_open_on_elided_evidence": fail_open_on_elided_evidence,
                "constraint_rubric": constraint_rubric,
                "evidence_round": evidence_round is not None,
            }
        )
        self._reviewer_system = _REVIEWER_SYSTEM
        if constraint_rubric:
            self._reviewer_system += _CONSTRAINT_RUBRIC
        if strict_reject_only:
            self._reviewer_system += _STRICT_REJECT_ONLY
        # After the reject-only carve-out it narrows, and before the elision one so
        # that stays the last word. Its own text says the carve-out cannot reach it.
        self._reviewer_system += _NUMERIC_RUBRIC
        if independent_views:
            self._reviewer_system += _INDEPENDENT_VIEWS_RUBRIC
        self._reviewer_system += _ELISION_RUBRIC

    @property
    def name(self) -> str:
        return "DraftReviewerGate"

    def _effective_model(self) -> str | None:
        """The model the reviewer actually runs on, for the ledger.

        Pinned, or the provider's default when the config left ``model`` null.
        Recorded on every row because a mode overlay can move the pin per
        session, and the appendix and the observers exporter read it off the
        rows -- a reading whose reviewer is unknown cannot be compared with one
        whose reviewer is known. ``None`` only when the provider cannot say.
        """
        if self._model:
            return self._model
        default = getattr(self._provider, "get_default_model", None)
        try:
            return default() if callable(default) else None
        except Exception:  # noqa: BLE001 - a ledger field must never take the review down
            return None

    def _record(
        self,
        state: dict,
        outcome: str,
        *,
        verdict: dict | None = None,
        draft: str | None = None,
        reviewed: bool = True,
    ) -> None:
        """One ledger line per review outcome. Write-only; nothing here is read back.

        Fields that a given outcome did not measure are written as null rather than 0.
        ``budget_spent`` returns before any review runs, so its counts are unknown, and
        the elision snapshot still on ``state`` belongs to the previous review - carrying
        it forward would let a stale number read as a fresh measurement.
        """
        claims = (verdict or {}).get("unsupported_claims") or []
        issues = (verdict or {}).get("issues") or []
        ledger_append(
            {
                "ts": time.time(),
                "op": _LEDGER_OP,
                "outcome": outcome,
                "model": self._effective_model(),
                "reviewed": reviewed,
                "review": state.get("reviews", 0) if reviewed else None,
                "reviewer_pass": None if verdict is None else bool(verdict.get("pass", True)),
                "n_unsupported_claims": len(claims) if verdict is not None else None,
                "n_issues": len(issues) if verdict is not None else None,
                "elided_in_context": state.get("evidence_elided_in_context") if reviewed else None,
                "elided_skipped_total": state.get("evidence_elided_skipped", 0) if reviewed else None,
                "revisions": state.get("revisions", 0),
                # Null, not 0, when the feature is off: "no round was granted here" and
                # "rounds do not exist on this arm" are different claims, and only the
                # second one makes a zero in an aggregate mean anything.
                "evidence_rounds": state.get("evidence_rounds"),
                "draft_chars": len(draft) if draft is not None else None,
                "fail_open_reason": state.get("fail_open_reason") if outcome == "unavailable" else None,
            }
        )

    async def after_iteration(self, ctx: GateCtx) -> HookDecision:
        if getattr(ctx.response, "has_tool_calls", False):
            return HookDecision()
        content = getattr(ctx.response, "content", None) or ""
        # The arm's own closing-tag bar, same flag finalize and the loop's
        # terminal check read. Without it, ``think_closing_tag_required=true``
        # plus ``force_finalize.enabled=false`` sent a truncated bare reasoning
        # chain to review as a draft - and a reject then injected that raw
        # reasoning into persisted history as an assistant message. Waived for
        # a response whose reasoning arrived out-of-band (see closing_tag_bar).
        draft = visible_answer(
            content,
            closing_tag_required=closing_tag_bar(
                self._closing_tag_required,
                getattr(ctx.response, "reasoning_content", None),
            ),
        )
        if not draft:
            return HookDecision()

        state = ctx.metadata.setdefault(
            "verify_gate",
            {"revisions": 0, "reviews": 0, "fail_open": 0, "passes": 0, "rejects": 0},
        )
        written = bool((ctx.metadata.get("write_phase") or {}).get("asked"))
        revision = state["revisions"]
        if (revision or written) and state.get("review_talk_bounced_revision") != revision:
            talk = review_talk_lines(draft, task_for(ctx), drafts_only=not revision)
            if talk:
                state["review_talk_bounced_revision"] = revision
                self._record(state, "review_talk", draft=draft, reviewed=False)
                logger.warning(
                    "verify-gate: %s talks about the review or a draft in %d line(s); asking for a clean copy",
                    "revision" if revision else "written report",
                    len(talk),
                )
                passages = "\n".join(f"- {line}" for line in talk)
                return HookDecision(
                    rollback=True,
                    # Synthetic: the re-sample reads them, the persisted turn does not, so the
                    # draft that talked about the review never becomes an example to follow.
                    rollback_inject=[
                        {"role": "assistant", "content": draft, "_recovery_synthetic": True},
                        {
                            "role": "user",
                            "content": _REVIEW_TALK_PROMPT.format(passages=passages),
                            "_recovery_synthetic": True,
                        },
                    ],
                    notes=["verify_gate: answer talks about the review or a draft; asked for a clean copy"],
                )
        if state["revisions"] >= self._max_revisions:
            state["accepted_after_revision"] = True
            # dr@3.0. One counter was doing two jobs: capping how often the turn may be
            # sent back, and deciding whether a review happens at all. So the draft that
            # SHIPS is the one draft nobody reads - 42 of 47 rejects on one batch, 28 of
            # 28 on another. Reviewing it changes no decision (it is accepted either
            # way, and nothing enters history), so the score budget is zero by
            # construction; what it produces is a verdict on the delivered answer, which
            # is the missing input for an in-run verify selector.
            if self._review_final_draft:
                verdict = await self._review(ctx, draft)
                state["verdict_final"] = verdict
                if verdict is not None:
                    state["reviews"] += 1
                self._record(
                    state,
                    "budget_spent_reviewed",
                    verdict=verdict,
                    draft=draft,
                    reviewed=verdict is not None,
                )
                return HookDecision(notes=["verify_gate: revision budget spent; reviewed for the record, accepting"])
            self._record(state, "budget_spent", draft=draft, reviewed=False)
            return HookDecision(notes=["verify_gate: revision budget spent; accepting"])

        verdict = await self._review(ctx, draft)
        state["verdict"] = verdict
        state["reviews"] += 1
        if verdict is None:
            state["fail_open"] += 1
            self._record(state, "unavailable", draft=draft)
            return HookDecision(notes=["verify_gate: reviewer unavailable; fail-open"])
        if verdict.get("pass", True):
            state["passes"] += 1
            self._record(state, "pass", verdict=verdict, draft=draft)
            return HookDecision(notes=["verify_gate: pass"])

        # dr@2.0's first measurement found this rubric had landed as prompt text
        # only: rejected_on_elided never appeared anywhere in a batch, because
        # nothing on the code side ever read the elision count the evidence pack
        # already computes. A rubric the code cannot honour is inert - the reviewer
        # is free to ignore it, and in the two recoverable items of the previous
        # batch it did: both drafts named the gold answer and were failed on every
        # bullet while 87% and 100% of the tool results in context had already been
        # replaced by the elision placeholder. When the pack had to skip elided
        # bodies, a rejection cannot be told apart from "the evidence was not shown
        # to me", so it is not evidence of an unsupported claim.
        # dr@3.5-numeric. The carve-out below asks one question - could this rejection be
        # the pack failing to show the evidence rather than the draft being wrong - and for
        # a cell the draft ITSELF marks as an estimate the answer is no: the claim is made
        # of the draft's own words, and no amount of elision can make `(est.)` mean
        # something else. Degrading it anyway made the rubric inert in exactly the runs it
        # was written for, since a long research turn is the one that elides. So a verdict
        # that names estimated cells keeps its rejection, and the carve-out still covers
        # every evidence-shaped claim beside it.
        elided = state.get("evidence_elided_in_context")
        estimated = verdict.get("estimated_cells") or []
        if self._fail_open_on_elided_evidence and elided and estimated:
            state["elided_kept_numeric"] = state.get("elided_kept_numeric", 0) + 1
            logger.info(
                "verify-gate: reject arrived with %d elided tool results but names %d estimated cell(s); "
                "kept (elided_kept_numeric=%d)",
                elided,
                len(estimated),
                state["elided_kept_numeric"],
            )
        elif self._fail_open_on_elided_evidence and elided:
            state["rejected_on_elided"] = state.get("rejected_on_elided", 0) + 1
            logger.warning(
                "verify-gate: reject arrived with %d elided tool results in context; "
                "degraded to pass (rejected_on_elided=%d)",
                state["evidence_elided_in_context"],
                state["rejected_on_elided"],
            )
            self._record(state, "degraded_elided", verdict=verdict, draft=draft)
            return HookDecision(notes=["verify_gate: reject degraded to pass (evidence elided)"])

        if self._strict_reject_only and not (verdict.get("unsupported_claims") or []):
            state["strict_overrides"] = state.get("strict_overrides", 0) + 1
            logger.warning("verify-gate: reject named no unsupported claim; degraded to pass (strict_reject_only)")
            self._record(state, "degraded_no_claim", verdict=verdict, draft=draft)
            return HookDecision(notes=["verify_gate: reject degraded to pass (no named claim)"])

        feedback = self._format_feedback(verdict)
        # The context held is the draft's call plus the bounce that would follow it.
        room = self._room_after(ctx, _EVIDENCE_ROUND_PROMPT.format(feedback=feedback))
        if room is not None and room < self._min_revision_room_tokens:
            state["rejected_no_room"] = state.get("rejected_no_room", 0) + 1
            self._record(state, "reject_no_room", verdict=verdict, draft=draft)
            logger.warning(
                "verify-gate: draft rejected, but ~%d context tokens are left for a revision (< %d); shipping it",
                room,
                self._min_revision_room_tokens,
            )
            return HookDecision(notes=["verify_gate: rejected, no room left for a revision; accepting"])
        state["rejects"] += 1
        state["revisions"] += 1
        self._record(state, "reject", verdict=verdict, draft=draft)
        # The round is opened before the bounce, not after the model asks for it:
        # the tool has to be deep by the time the re-sample issues its first search,
        # and there is no seam between the re-sample and that call. Research the budget
        # note closed on a full context stays closed, so no round is offered.
        full = bool((ctx.metadata.get("budget_note") or {}).get("full"))
        evidence_round = self._evidence_round is not None and not full
        if evidence_round:
            self._evidence_round.open()
            state["evidence_rounds"] = self._evidence_round.opened
        logger.warning(
            "verify-gate: draft rejected (%d unsupported claim(s)); bouncing back for "
            "revision %d/%d (evidence_round=%s)",
            len(verdict.get("unsupported_claims") or []),
            state["revisions"],
            self._max_revisions,
            evidence_round,
        )
        prompt = _EVIDENCE_ROUND_PROMPT if evidence_round else _REVISION_PROMPT
        return HookDecision(
            rollback=True,
            rollback_inject=[
                {"role": "assistant", "content": draft},
                {"role": "user", "content": prompt.format(feedback=feedback)},
            ],
            notes=[f"verify_gate: rejected, revision {state['revisions']}/{self._max_revisions}"],
        )

    def _room_after(self, ctx: GateCtx, prompt: str) -> int | None:
        """Context tokens a revision would be left, or None when unmeasured or not asked."""
        used = usage_tokens(ctx.response)
        if not (self._min_revision_room_tokens and self._context_window_tokens and used):
            return None
        return self._context_window_tokens - used - estimate_message_tokens({"role": "user", "content": prompt})

    async def _review(self, ctx: GateCtx, draft: str) -> dict | None:
        task = task_for(ctx)
        messages = ctx.messages or []
        evidence, elided_skipped = self._evidence_pack(messages)
        # Two different quantities, and only the second is a valid trigger.
        # elided_skipped counts bodies the pack walked PAST while filling its slots,
        # so a turn that kept working after an elision reports 0: measured on one
        # 120-item arm, 26 items carried the placeholder while only 6 had
        # elided_skipped>0, i.e. the carve-out reached 31-57% of the population it
        # was written for. elided_in_context counts THIS TURN's context, and it is a
        # per-review SNAPSHOT rather than a running total - the accumulating form is
        # a latch that degrades every later reject in the turn once any review has
        # skipped one body. The scan starts at ``ctx.turn_base`` because elision
        # placeholders are persisted: one left on disk by a previous turn would
        # otherwise degrade every later turn's reject to a pass for the rest of
        # the session - the same latch one scope level up. Deliberate cost of
        # that scope: a draft resting on evidence elided in an EARLIER turn is
        # invisible here, so its reject stays a reject (fail-closed for that
        # draft) even with ``fail_open_on_elided_evidence`` on. Accepted trade:
        # cross-turn evidence is the rare case, a session-wide fail-open latch
        # was the measured one.
        elided_in_context = sum(
            1
            for m in messages[ctx.turn_base or 0 :]
            if m.get("role") == "tool" and is_elided_tool_output(str(m.get("content") or ""))
        )
        if ctx.metadata is not None:
            state = ctx.metadata.setdefault("verify_gate", {})
            state["evidence_elided_in_context"] = elided_in_context
            if elided_skipped:
                state["evidence_elided_skipped"] = state.get("evidence_elided_skipped", 0) + elided_skipped
        user = f"Task:\n{task}\n\nDraft answer:\n{draft}\n\nEvidence:\n{evidence or '(no tool evidence was gathered)'}"
        # Passed only when configured. ``chat_with_retry`` resolves an ABSENT
        # reasoning_effort to the provider's generation default (sentinel), but an
        # explicit ``None`` suppresses the parameter entirely - two different
        # behaviours, and only the first is what every measured arm ran. The
        # conditional is what keeps the unset knob byte-identical to before it
        # existed.
        effort_kwargs = {"reasoning_effort": self._reasoning_effort} if self._reasoning_effort is not None else {}
        if self._capture_requests:
            self._capture(user)
        # ``timeout_seconds`` is the budget, ``attempt_timeout_seconds`` the slice a
        # single call may take before it is cancelled and retried on a fresh call.
        # The shipped modes set the two equal - one uninterrupted attempt - because
        # a 40s or 120s slice cancelled reviewer calls that finish at 44-303s and
        # the retry started the same slow generation over; the slice stays a knob
        # for a deployment whose provider stalls on dead pooled connections.
        deadline = asyncio.get_event_loop().time() + self._timeout_seconds
        attempt = 0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                logger.warning("verify-gate: reviewer timed out after %.0fs budget; fail-open", self._timeout_seconds)
                return self._fail_open(ctx, "timeout")
            attempt += 1
            try:
                response = await asyncio.wait_for(
                    self._provider.chat_with_retry(
                        messages=[
                            {"role": "system", "content": self._reviewer_system},
                            {"role": "user", "content": user},
                        ],
                        model=self._model,
                        tools=[_VERDICT_TOOL],
                        tool_choice=self._verdict_tool_choice,
                        max_tokens=self._max_tokens,
                        temperature=self._temperature,
                        **effort_kwargs,
                    ),
                    timeout=min(self._attempt_timeout_seconds, remaining),
                )
                # Offered rather than forced from here on: the tool still arrives
                # parsed when the model calls it, and a text verdict still parses.
                if self._verdict_tool_choice != "auto" and _refuses_forced_choice(response):
                    logger.warning("verify-gate: provider refuses a forced tool_choice; retrying with tool_choice=auto")
                    self._verdict_tool_choice = "auto"
                    continue
                break
            except asyncio.TimeoutError:
                ledger_append(
                    {
                        "ts": time.time(),
                        "op": _LEDGER_OP_GATE,
                        "event": "stall",
                        "attempt": attempt,
                        "slice_s": self._attempt_timeout_seconds,
                    }
                )
                logger.warning(
                    "verify-gate: reviewer attempt %d stalled past %.0fs; retrying on a fresh call",
                    attempt,
                    self._attempt_timeout_seconds,
                )
                continue
            except Exception as exc:
                logger.warning("verify-gate: reviewer call failed (%s: %s); fail-open", type(exc).__name__, exc)
                return self._fail_open(ctx, "call_failed")
        # Which vendor served the failing call. Without it every fail-open below is
        # unattributable, and an intermittent vendor flake cannot be pinned out.
        upstream = getattr(response, "serving_upstream", None)
        if getattr(response, "finish_reason", "") == "length" or getattr(response, "truncated", False):
            logger.warning(
                "verify-gate: reviewer generation truncated at max_tokens=%d (thinking overrun?; upstream=%s); fail-open",
                self._max_tokens,
                upstream,
            )
            return self._fail_open(ctx, "truncated")
        verdict_call_seen = False
        for call in getattr(response, "tool_calls", None) or []:
            if getattr(call, "name", None) != _VERDICT_TOOL_NAME:
                continue
            verdict_call_seen = True
            arguments = getattr(call, "arguments", None)
            if not isinstance(arguments, dict) or coerce_bool(arguments.get("pass")) is None:
                # Arguments without the one required boolean are no verdict; the
                # content, if any, gets the text parser's chance below.
                continue
            return self._normalise_verdict(dict(arguments))
        text = visible_answer(getattr(response, "content", None) or "")
        if not text and verdict_call_seen:
            # The model answered on the tool channel and the arguments carried no
            # usable ``pass``: a different cure from an empty reply (the schema or
            # the provider's argument parsing), so a different name.
            logger.warning(
                "verify-gate: review_verdict call carried no usable 'pass' (upstream=%s); fail-open", upstream
            )
            return self._fail_open(ctx, "tool_args_unusable")
        if not text or getattr(response, "finish_reason", "") == "error":
            # On an error the content IS the formatted exception - its head names
            # the exception class, which localizes a transport hang.
            logger.warning(
                "verify-gate: reviewer returned no usable content (finish_reason=%s, upstream=%s, error=%s); fail-open",
                getattr(response, "finish_reason", None),
                upstream,
                (getattr(response, "content", None) or "")[:160] or None,
            )
            return self._fail_open(ctx, "no_content")
        verdict = self._parse_verdict(text, upstream)
        return verdict if verdict is not None else self._fail_open(ctx, "unparsed")

    def _capture(self, user: str) -> None:
        """Save this review's request beside the turn's work, for an offline comparison of reviewers."""
        from raven.agent import workdir

        bound = workdir.current()
        if bound is None:
            return
        folder = Path(bound) / ".review-requests"
        request = {
            "ts": time.time(),
            "model": self._effective_model(),
            "system": self._reviewer_system,
            "user": user,
            "tools": [_VERDICT_TOOL],
            "max_tokens": self._max_tokens,
        }
        try:
            # Owner-only: the request carries the evidence the turn read, local files included.
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = folder / f"review-{int(request['ts'] * 1000)}.json"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(request, ensure_ascii=False))
        except OSError as exc:
            logger.warning("verify-gate: could not save the review request (%s)", exc)

    @staticmethod
    def _fail_open(ctx: GateCtx, reason: str) -> None:
        """Name the failure on the turn's state so the ledger row and the observer
        record say WHICH way the reviewer failed; a bare ``unavailable`` hid a 120s
        slice killing calls that finish at 180s behind a truncation that needs a
        bigger cap."""
        if ctx.metadata is not None:
            ctx.metadata.setdefault("verify_gate", {})["fail_open_reason"] = reason
        return None

    @classmethod
    def _parse_verdict(cls, text: str, upstream: str | None = None) -> dict | None:
        parsed = parse_bool_verdict(text, "pass")
        if parsed is None:
            logger.warning(
                "verify-gate: reviewer output missing boolean 'pass' (upstream=%s); fail-open",
                upstream,
            )
            return None
        verdict, _ = parsed
        return cls._normalise_verdict(verdict)

    @staticmethod
    def _normalise_verdict(verdict: dict) -> dict:
        # The list fields are iterated without a type check downstream, so a
        # reviewer answering `"unsupported_claims": 3` makes the gate raise
        # mid-rejection. The hook chain treats a raised hook as a no-op, so the
        # rejection then disappears with nothing marking it as lost: the draft
        # ships and the reject counter never moves. Normalise here, where the
        # verdict shape is already being fixed up.
        #
        # A count is not a named claim, so it collapses to empty rather than to
        # a fake entry -- that keeps ``strict_reject_only`` honest, since its
        # whole rule is that an unnamed reject degrades to a pass.
        # ``parse_bool_verdict`` and the tool path both checked the key coerces, so
        # the string forms a model emits ("false", "no") land as the boolean here.
        verdict["pass"] = coerce_bool(verdict.get("pass"))
        for key in ("unsupported_claims", "estimated_cells", "issues"):
            value = verdict.get(key)
            if value is None or isinstance(value, list):
                continue
            verdict[key] = [value] if isinstance(value, str) and value.strip() else []
            logger.warning(
                "verify-gate: reviewer returned %s as %s, not a list; normalised to %d entries",
                key,
                type(value).__name__,
                len(verdict[key]),
            )
        return verdict

    def _evidence_pack(self, messages: list[dict]) -> tuple[str, int]:
        """Last ``evidence_items`` tool results that still carry a body.

        Elided bodies are skipped rather than counted. The loop keeps only the
        most recent few tool results verbatim when it has to shrink a turn to
        fit, which is strictly fewer than the number of items wanted here — so
        taking a blind tail meant that on exactly the long trajectories where
        review matters most, the reviewer was fact-checking placeholders and
        the tail-truncation below could not repair it. Returns the pack and how
        many elided bodies were passed over, so the skip is observable instead
        of looking like a short trajectory.
        """
        results = [m for m in messages if isinstance(m, dict) and m.get("role") == "tool"]
        items: list[str] = []
        skipped = 0
        for m in reversed(results):
            if len(items) >= self._evidence_items:
                break
            content = str(m.get("content") or "")
            # dr@3.2: skip every harness-authored body here, not just elisions.
            # ``skipped`` feeds the published ``rejected_on_elided`` observer, so
            # widening what it counts would silently redefine a metric that already
            # has readings on disk. Count elisions separately from what is skipped.
            kind = harness_body_kind(content)
            if kind is not None:
                if kind == "tool_output_elided":
                    skipped += 1
                continue
            if len(content) > self._evidence_item_chars:
                content = content[-self._evidence_item_chars :]
            items.append(wrap_untrusted(content, source=str(m.get("name") or "tool")))
        items.reverse()
        return "\n\n".join(items), skipped

    @staticmethod
    def _format_feedback(verdict: dict) -> str:
        lines = []
        for cell in verdict.get("estimated_cells") or []:
            # Named first and named as what it is: the fix is to retrieve the number or to
            # write that it was not obtained, which is a different instruction from the
            # one an unsupported claim gets.
            lines.append(f"- estimate in a scored column: {cell}")
        for claim in verdict.get("unsupported_claims") or []:
            if claim in (verdict.get("estimated_cells") or []):
                continue
            lines.append(f"- unsupported claim: {claim}")
        for issue in verdict.get("issues") or []:
            lines.append(f"- {issue}")
        return "\n".join(lines) or "- the draft does not adequately answer the task"


__all__ = ["DraftReviewerGate"]
