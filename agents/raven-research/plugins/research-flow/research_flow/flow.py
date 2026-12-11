"""Chain assembly: the fork's ``build_dr_flow`` observers on the trunk's hook seams.

``build_chain`` is a faithful port of the fork's observer assembly
(``raven/agent/flow/dr.py``): same conditions, same constructor kwargs, same
order, ``GatedHook`` / ``ClarifyExemptHook`` wrapping preserved. What the fork's
loop did around the observers - the turn-mode decision, the memo / brief /
reminder injections, the memo update, the process appendix, the pending-clarify
persistence - is one extra hook here, :class:`TurnFrame`, built into the same
chain.

:class:`ResearchFlowHook` is the single contributed hook. The fork ran one loop
per session, so a flow assembly was per-session by construction; the trunk runs
one runtime for every session, so this hook keys a lazily built chain by
``(session_key, mode)``, resolving the knobs as the base :class:`FlowConfig`
deep-merged with the session mode's ``drFlow`` overlay, and dispatches each
phase to a :class:`~raven.agent.hook.composite.CompositeHook` over the chain so
short-circuit / rollback / note chaining semantics are the loop's own.
"""

from __future__ import annotations

import itertools
import os
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from loguru import logger

from raven.agent.hook.composite import CompositeHook
from raven.agent.hook.participant import ParticipantHook
from raven.agent.loop import TURN_ASK_KIND_KEY, TURN_BUDGETS_KEY, TURN_SYNTHESIS_KEY, TurnSynthesisPolicy
from raven.contracts.loop_hooks import HookDecision
from raven.contracts.participant import Accept, AgentParticipant, Answer, End, Intake, Resample, StepView
from research_flow.config import FlowConfig
from research_flow.gates.ask_user import (
    AskUserGate,
    ClarifyExemptHook,
    PendingClarify,
    clarify_verdict,
    is_reply_to,
    render_brief,
    reply_overlap,
    scaffold_language,
    set_chain_round,
    set_clarify_verdict,
    set_first_turn,
    set_turn_brief,
    take_pending_clarify,
    turn_brief,
)
from research_flow.gates.base import Gate, GateCtx
from research_flow.gates.bold_pass import BoldPassGate
from research_flow.gates.budget_note import BudgetNoteObserver
from research_flow.gates.conversation import (
    ConversationGate,
    GatedHook,
    ResearchMemo,
    TurnMode,
    is_research_turn,
    prior_sources,
    set_prior_sources,
    set_research_turn,
)
from research_flow.gates.cut_report import CutReportGate
from research_flow.gates.evidence_floor import EvidenceFloorGate
from research_flow.gates.fetch_floor import FetchFloorObserver
from research_flow.gates.fetch_gate import FetchGateObserver
from research_flow.gates.final_shape import shape_final_answer
from research_flow.gates.finalize import ForcedFinalizeGate
from research_flow.gates.plain_first import (
    PLAIN_TURN_SOURCE,
    PlainFirstGate,
    PlainScopedReview,
    PlainTurnGate,
    set_plain_turn,
)
from research_flow.gates.report_length import ReportLengthNote
from research_flow.gates.report_shape import (
    READER_LAYOUT,
    ReportShape,
    ReportShapeGate,
    interrupted_report_fallback,
    interrupted_report_guidance,
    interrupted_report_rewrite_prompt,
    render_reminder,
)
from research_flow.gates.spin_breaker import SpinEntryBreaker
from research_flow.gates.sufficiency import SufficiencyGate
from research_flow.gates.verify import DraftReviewerGate
from research_flow.gates.write_phase import WritePhaseGate
from research_flow.prompts import write_brief
from research_flow.state import SessionStore
from research_flow.support.answer_text import visible_answer
from research_flow.support.evidence_round import EvidenceRound
from research_flow.support.fetch_gate_core import FetchGate
from research_flow.support.harness_text import harness_ask_kind
from research_flow.support.ledger import close_product_ledger, ledger_append, ledger_path, open_product_ledger
from research_flow.support.mcp_ledger import harvest_mcp_rows
from research_flow.support.process_appendix import build_appendix, read_ledger
from research_flow.support.report_file import (
    file_digest,
    remove_file,
    still_held,
    sync_report_file,
    written_markdown,
)
from research_flow.support.report_page import ReportPage, page_line, tidy, written_pages
from research_flow.support.search_saturation import SearchSaturation
from research_flow.support.turn_observers import turn_observers
from research_flow.tools.web import set_current_session

if TYPE_CHECKING:
    from raven.contracts.llm_provider import LLMProvider

# Per-turn ledger file token, joined with the pid: one runtime serves many
# concurrent turns, and the token in the filename is what joins a row back to
# its turn (same scheme as the fork's loop).
_TURN_SEQ = itertools.count()


def _turn_cargo(
    cfg: FlowConfig,
    text: str,
    *,
    sources: bool = False,
    salvage: Callable[[list[dict]], Awaitable[str | None]] | None = None,
) -> dict[str, Any]:
    cargo: dict[str, Any] = {
        TURN_BUDGETS_KEY: {
            "wall_clock_seconds": cfg.wall_clock_seconds,
            "dead_end_retries": cfg.dead_end_retry.max_retries if cfg.dead_end_retry.enabled else 0,
            "dead_end_reasons": list(cfg.dead_end_retry.reasons),
        },
        TURN_ASK_KIND_KEY: harness_ask_kind,
    }
    if cfg.final_shape.report_structure:
        layout = cfg.final_shape.effective_layout
        titled = layout == READER_LAYOUT and cfg.final_shape.report_style == "outline"
        limits = cfg.final_shape.limits or not sources
        repair, fallback = interrupted_report_rewrite_prompt, interrupted_report_fallback
        if layout == READER_LAYOUT:
            repair = partial(repair, layout=layout, sources=sources, titled=titled, limits=limits)
            fallback = partial(fallback, layout=layout, language=scaffold_language(text), limits=limits)
        cargo[TURN_SYNTHESIS_KEY] = TurnSynthesisPolicy(
            guidance=interrupted_report_guidance(text, layout, sources, titled, limits),
            repair_prompt=repair if cfg.final_shape.report_bounce else None,
            format_fallback=fallback,
            reasoning_effort=cfg.force_finalize.wrap_up_reasoning_effort,
            max_tokens=cfg.force_finalize.wrap_up_max_tokens,
            salvage=salvage,
        )
    return cargo


def _appended(reply: str, sep: str, tail: str) -> str:
    """``tail`` after ``reply``, the reply's own text untouched.

    The reply has gone out as deltas, and a streaming surface is sent only what extends
    it, so trimming its trailing newlines would lose the tail there. The separator
    gives up as many leading newlines as the reply already ends with.
    """
    ends = len(reply) - len(reply.rstrip("\n"))
    leads = len(sep) - len(sep.lstrip("\n"))
    return reply + sep[min(ends, leads) :] + tail


def _closes_with_sources(cfg: FlowConfig) -> bool:
    """Whether the report closes with its list of sources: the page's report, as ``TurnFrame`` has it."""
    return (
        cfg.report_page.enabled
        and cfg.final_shape.report_structure
        and cfg.final_shape.effective_layout == READER_LAYOUT
    )


def _wrap_up_salvage(
    cfg: FlowConfig, finalizer: ForcedFinalizeGate | None, ctx: Any, facts: Callable[[], dict[str, Any]]
) -> Callable[[list[dict]], Awaitable[str | None]] | None:
    """The salvage the loop asks when a budget-cut turn's wrap-up comes back empty.

    Its counters go to ``facts()``, the turn's participant facts the turn stamp exports,
    looked up at call time: the participant is seated only after this is built.
    """
    if finalizer is None or not cfg.force_finalize.wrap_up_salvage:
        return None
    session_key, question = ctx.session_key, ctx.inbound_content or ""

    async def salvage(messages: list[dict]) -> str | None:
        return await finalizer.wrap_up(
            GateCtx(session_key=session_key, messages=messages, turn_question=question, metadata=facts())
        )

    return salvage


# ``ctx.metadata`` is ONE dict per turn on this host: the loop seeds it at
# the inbound fire and hands the same dict to the iteration run (where it
# stamps ``mode`` / ``mode_overlay``) and to the outbound -- pinned by the
# trunk's ``test_metadata_is_one_dict_across_all_three_phase_groups`` -- and
# it is fresh every turn, whatever the origin. Per-turn state the plugin
# hands from one phase group to another rides that dict under the keys
# below, each read ONCE and popped, for the reason ``take_pending_clarify``
# states: ``before_user_inbound`` is skipped for some turn origins, and a
# value that survived by accident would classify the previous turn's
# question or stamp its verdict on this turn's record. (The gates keep their
# own cross-phase state in ContextVars -- gates/conversation.py -- under
# that file's rules.)

# What the USER wrote, before the memo / brief / reminder were folded in.
# ``ctx.turn_question`` is read after the inbound rewrite, so by then it
# carries our own blocks and the classifier would be reading them.
_USER_TEXT_KEY = "dr_user_text"

# The turn-mode decision, handed from the iteration phase that makes it to
# the turn-end stamp that records it.
_TURN_MODE_KEY = "dr_turn_mode"

# The markdown files the turn's ``write_file`` calls wrote, read off the transcript
# in the iteration phases - the only ones that carry it - for the turn end.
_REPORT_FILES_KEY = "dr_report_files"

# The report files an earlier turn left that still hold what it left, read at turn start
# before any tool runs; only these, and files the turn writes whole, are the session's.
_HELD_FILES_KEY = "dr_held_report_files"

# The HTML files the turn's ``write_file`` calls wrote whole, read off the transcript beside
# the markdown ones: an HTML twin of the report the turn wrote by hand gives way to its page.
_REPORT_PAGES_KEY = "dr_report_pages"


@dataclass
class ToolHandles:
    """The plugin's own tool instances, handed to the chain that steers them."""

    web_search: Any | None = None
    web_fetch: Any | None = None
    ask_user: Any | None = None


@dataclass
class SessionGear:
    """One session's chain-owned tool companions.

    The fork built one ``EvidenceRound`` / ``SearchSaturation`` per flow
    assembly and shared the instance between the gates and the search tool
    ("one instance, three holders"). Here the chain owns them and registers
    them in a shared per-session map; the tool factories close over
    ``current_session()`` and look the instances up here, so the gate that
    opens a round and the tool that spends it still hold the same object.
    """

    evidence_round: EvidenceRound | None = None
    saturation: SearchSaturation | None = None
    # The digest knobs a mode may move. ``web_fetch`` is built once from the
    # base config while the chain is rebuilt per (session, mode), so the tool
    # reads these off the session's gear at call time; ``None`` for the model
    # means the provider's default, exactly as ``DigestConfig.model`` does.
    digest_model: str | None = None
    digest_verbatim_head_chars: int = 0


def evidence_round_for(config: FlowConfig) -> EvidenceRound | None:
    """The fork's evidence-round construction, verbatim conditions."""
    if config.verify.enabled and config.verify.evidence_round:
        return EvidenceRound(
            depth=config.verify.evidence_round_depth,
            searches=config.verify.evidence_round_searches,
        )
    return None


def saturation_for(config: FlowConfig) -> SearchSaturation | None:
    """The fork's saturation construction, verbatim conditions."""
    if config.search.saturation.enabled:
        return SearchSaturation(
            k=config.search.saturation.k,
            identity_key=config.search.saturation.identity,
            on_saturate=config.search.saturation.on_saturate,
            max_pages=config.search.saturation.max_pages,
        )
    return None


class TurnFrame(Gate):
    """The turn-boundary work the fork's loop did outside its observers.

    ``before_user_inbound`` resets the turn-scoped ContextVars, consumes an open
    clarify round from the session store, and rewrites the inbound text (memo
    prepended, brief prepended outermost, report reminder appended).
    ``before_iteration`` decides, once per turn, whether this is a research turn
    - the decision needs prior history, which ``before_user_inbound`` does not
    carry. ``after_send`` folds the turn's ledger rows into the memo, appends
    the process appendix to the outbound, writes the report's reading page and
    names it on the outbound, persists a clarify round the gate opened, and
    saves the session record.

    First in the chain, never wrapped in ``GatedHook``: it is the hook that
    SETS the research flag every wrapped observer's predicate reads.
    """

    def __init__(
        self,
        cfg: FlowConfig,
        store: SessionStore,
        gate: ConversationGate | None,
        mode: str = "",
        page: ReportPage | None = None,
        finalizer: ForcedFinalizeGate | None = None,
    ) -> None:
        self._cfg = cfg
        self._store = store
        # Handed to the loop's wrap-up by ``ResearchFlowHook``: the cargo this frame
        # writes lands in the participant's facts, not in the metadata the loop reads.
        self.finalizer = finalizer
        self._gate = gate
        self._mode = mode
        # Resolved once, the way the fork's assembly resolved them: a feature
        # switch read alone downstream cannot then act on a surface that is off.
        self._conversation = cfg.conversation.enabled
        self._research_memo = cfg.conversation.enabled and cfg.conversation.research_memo
        self._report_reminder = cfg.final_shape.report_structure and cfg.final_shape.report_reminder
        self._process_appendix = cfg.final_shape.process_appendix
        self._ask_user_brief = cfg.ask_user_on and cfg.ask_user.brief
        self._layout = cfg.final_shape.effective_layout
        self._report_file = cfg.final_shape.report_structure and self._layout == READER_LAYOUT
        # The reading page is a second form of the reader layout's report, and of nothing else.
        self._page = page if self._report_file else None
        # With the page, the report closes with its list of sources (the page clause of the contract).
        self._sources = self._page is not None
        self._titled = self._layout == READER_LAYOUT and cfg.final_shape.report_style == "outline"
        # Without limits the page's report closes its body with the list of sources alone.
        self._limits = cfg.final_shape.limits or not self._sources

    @property
    def name(self) -> str:
        return "TurnFrame"

    # -- turn entry -----------------------------------------------------

    async def before_user_inbound(self, ctx: GateCtx) -> HookDecision:
        # Cleared first and unconditionally, before any early return: a turn
        # that inherited the previous one's chain count would be refused a
        # legitimate first question, and a turn that inherited a brief would
        # prepend a stale Q/A pair to an unrelated question. Both failures are
        # silent. ``prior_sources`` is cleared for the reason its own comment
        # states: a stale list would absolve a citation to a page nobody opened.
        set_chain_round(0)
        set_turn_brief("")
        set_clarify_verdict(None)
        set_first_turn(False)
        set_plain_turn(False)
        set_prior_sources(())
        # The bounds this product asks the loop to run the turn under. Data rather
        # than config the loop reads: the loop serves every agent and must not know
        # any of them, so an agent that leaves this key alone is bounded exactly as
        # it was before the key existed.
        # This product's asks are this product's wording, so the loop is handed the
        # name for them rather than a copy of the prefixes. Without it a dead end on
        # any of the three reads as ``stranded:harness_ask_unknown``, and a
        # ``dead_end_reasons`` narrowed to one of them would match nothing and switch
        # off the rerun it meant to narrow.
        ctx.metadata.pop(_TURN_MODE_KEY, None)
        text = ctx.inbound_content or ""
        ctx.metadata[_USER_TEXT_KEY] = text
        ctx.metadata.update(_turn_cargo(self._cfg, text, sources=self._sources))
        record = self._store.load(ctx.session_key)
        if self._report_file:
            ctx.metadata[_HELD_FILES_KEY] = still_held(record.report_files)
        if self._conversation:
            self._consume_pending_clarify(ctx.session_key, record, text)
        content = text
        if self._research_memo:
            memo = ResearchMemo.from_metadata(record.research_memo)
            # Recorded before the render, and independently of whether the block
            # ends up injected: "did this conversation open that page" is a fact
            # about the conversation, not about whether we showed the list.
            set_prior_sources(tuple(memo.opened))
            block = memo.render(max_chars=self._cfg.conversation.memo_max_chars)
            if block:
                content = f"{block}\n\n{content}"
        # The brief is the OUTERMOST prefix - injected after the memo, exactly
        # as the fork ordered its three injection call sites.
        brief = turn_brief()
        if brief:
            content = f"{brief}\n\n{content}"
        if self._report_reminder:
            # The turn's own text, not the assembled content: the checklist reads the
            # request, and the memo and brief prefixed above are ours, not the user's.
            content = f"{content}\n\n{render_reminder(text, self._layout, self._sources, self._titled, self._limits)}"
        if content != text:
            return HookDecision(modified_content=content)
        return HookDecision()

    def _consume_pending_clarify(self, session_key: str, record: Any, text: str) -> None:
        """Take this session's open clarify round, if any, and decide what it means.

        Popped, not read: exactly one turn may consume a pending, and the pop is
        the only place that guarantee lives - the record is saved back without
        it before anything else happens.
        """
        raw = record.pending_clarify
        if raw is None:
            return
        record.pending_clarify = None
        record.chain_round = 0
        self._store.save(session_key, record)
        pending = PendingClarify.from_metadata(raw)
        if pending is None:
            return
        # The chain count passes THROUGH the consume rather than resetting -
        # zeroing here would make ``maxRounds > 1`` structurally unreachable.
        set_chain_round(pending.chain_round)
        answered = True
        if self._cfg.ask_user.brief_requires_answer_check:
            answered = is_reply_to(pending, text, threshold=self._cfg.ask_user.reply_overlap_threshold)
        # The overlap is recorded, not just used: ``pending_verdict`` must be
        # re-computable offline from the session record.
        set_clarify_verdict(
            "answered" if answered else "new_request",
            round(reply_overlap(pending, text), 4),
        )
        if not answered:
            set_chain_round(0)
            logger.info("ask_user: pending clarify abandoned - the message reads as a new request")
            return
        if self._ask_user_brief:
            set_turn_brief(render_brief(pending, text))

    # -- turn-mode decision ----------------------------------------------

    async def before_iteration(self, ctx: GateCtx) -> HookDecision:
        """Set this turn's research flag. Turn one by config, later turns by gate.

        Runs at iteration 1 rather than in ``before_user_inbound`` because the
        gate needs the conversation so far, and only the iteration phases carry
        ``ctx.messages``; everything before ``ctx.turn_base`` is prior history.
        The flag it sets defaults to True, so with the feature off nothing
        downstream can tell this method exists.
        """
        if ctx.iteration != 1 or not self._conversation:
            return HookDecision()
        # The filed record, not the trimmed window: the fork's gate read the
        # session's own record, and judging on the post-compaction window makes
        # a long session's gate (and the first-turn detection below) see a
        # stump. The iteration context carries that record natively (hook
        # surface v3); the window slice stays the fallback for a host that
        # populates none.
        source = list(ctx.session_history) if ctx.session_history else (ctx.messages or [])[: ctx.turn_base]
        prior = [m for m in source if m.get("role") in ("user", "assistant")]
        # ``askUser.mode="first_turn"`` mandates a clarify round on exactly this
        # turn, and the gate cannot see it from a session_key alone.
        set_first_turn(not prior)
        if not prior:
            # The first message is the one the user opened the product to ask,
            # and there is no conversation for a classifier to read.
            mode = TurnMode(True, "first_turn")
        elif (_verdict := clarify_verdict()) is not None and _verdict[0] == "answered":
            # This message answers questions THIS flow asked before researching,
            # so the research it was gating has not happened yet. Consult the
            # commit marker rather than letting the classifier re-derive it.
            mode = TurnMode(True, "clarify_answer")
        elif self._gate is None:
            mode = TurnMode(True, "config_always")
        else:
            text = str(ctx.metadata.pop(_USER_TEXT_KEY, None) or "") or ctx.turn_question
            mode = await self._gate.decide(text, prior)
        set_research_turn(mode.research)
        # The gate's third verdict, read by the plain-first gate one hook later in
        # the same phase. Only ``PlainTurnGate`` ever emits the source.
        set_plain_turn(mode.source == PLAIN_TURN_SOURCE)
        ctx.metadata[_TURN_MODE_KEY] = mode
        if not mode.research:
            logger.info("conversation-gate: answering from context ({}) - {}", mode.source, mode.why)
        return HookDecision()

    def _harvest_mcp(self, ctx: GateCtx) -> None:
        if not ledger_path():
            return
        messages = ctx.messages or []
        if not messages:
            return
        done = ctx.metadata.setdefault("_mcp_ledger_done", set())
        for row in harvest_mcp_rows(messages[ctx.turn_base or 0 :], done):
            ledger_append(row)

    async def after_iteration(self, ctx: GateCtx) -> HookDecision:
        self._harvest_mcp(ctx)
        if self._report_file:
            held = ctx.metadata.get(_HELD_FILES_KEY) or {}
            paths = written_markdown(ctx.messages or [], since=ctx.turn_base or 0, held=held)
            if paths:
                ctx.metadata[_REPORT_FILES_KEY] = paths
        if self._page is not None:
            pages = written_pages(ctx.messages or [], since=ctx.turn_base or 0)
            if pages:
                ctx.metadata[_REPORT_PAGES_KEY] = pages
        return HookDecision()

    # -- turn exit --------------------------------------------------------

    async def after_send(self, ctx: GateCtx) -> HookDecision:
        self._harvest_mcp(ctx)
        record = self._store.load(ctx.session_key)
        # The plugin's own handoff keys come off before the counters are read:
        # they are phase-to-phase freight, not a gate's measurement.
        turn_mode = ctx.metadata.pop(_TURN_MODE_KEY, None)
        ctx.metadata.pop(_USER_TEXT_KEY, None)
        report_paths = ctx.metadata.pop(_REPORT_FILES_KEY, None)
        ctx.metadata.pop("_mcp_ledger_done", None)
        held = ctx.metadata.pop(_HELD_FILES_KEY, None) or {}
        own_pages = ctx.metadata.pop(_REPORT_PAGES_KEY, None) or []
        # The gates' own counters first, the turn-level ones over them - the
        # order the fork stamped them in, and the one that lets a turn-level key
        # win a name collision.
        observers: dict[str, Any] = turn_observers(ctx.metadata)
        final_content = ctx.outbound_content or ""
        changed = False

        if self._cfg.final_shape.record:
            # Read-only, recorded beside the raw answer, never instead of it.
            # The fork additionally waived the closing-tag bar when the final
            # response's reasoning arrived out-of-band; that per-response fact
            # never reaches ``after_send``, so the configured bar is used as is.
            shaped = shape_final_answer(
                final_content,
                closing_tag_required=self._cfg.think_closing_tag_required,
            )
            observers["final_shape"] = shaped.counters()
            if self._cfg.final_shape.report_structure or self._cfg.final_shape.record:
                observers["report_shape"] = {
                    "expected": bool(self._cfg.final_shape.report_structure),
                    **ReportShape(shaped.visible, self._layout, self._sources, self._limits).counters(),
                }

        # The reply as a reader sees it, when it reads as the report; None for a clarify
        # or any other reply. Read before the appendix is appended: the trail rides on
        # the reply only. No closing-tag bar: whether reasoning came out of band is a
        # per-response fact this phase never sees, and the reply has gone out whole
        # either way.
        report: str | None = None
        if self._report_file and (report_paths or self._page is not None):
            visible = visible_answer(final_content)
            if ReportShape(visible, self._layout, self._sources, self._limits).well_formed:
                report = visible
        if self._report_file and report_paths:
            if report is not None:
                # With the page on, the file is tidied as the page is: the two hold the same text.
                observers["report_file"] = sync_report_file(
                    report_paths, report, tidy=partial(tidy, limits=self._limits) if self._page is not None else None
                )
            else:
                # A clarify or a reply that is not the report: the model's own file stands.
                observers["report_file"] = {"synced": False, "reason": "reply_not_a_report"}
        if self._report_file:
            # After the sync: what the session leaves in each file is what a later turn
            # must still find there before an append or an edit makes it the report.
            left = dict(held)
            for path in report_paths or []:
                digest = file_digest(path)
                if digest is None:
                    left.pop(path, None)
                else:
                    left[path] = digest
            record.report_files = left

        mode = turn_mode
        if isinstance(mode, TurnMode):
            observers["conversation_gate"] = mode.counters()

        # A turn the conversation gate answered from context did no research, so
        # an appendix would report an empty trail as though it were the record
        # behind the reply. The memo is NOT gated on the research flag: a
        # non-research turn opens no pages, so its rows are empty and the merge
        # is a no-op except for the turn counter - but the ledger file still has
        # to be read under the same condition it was opened.
        research = is_research_turn()
        trail_text = ""
        wants_appendix = research and self._process_appendix
        wants_memo = self._research_memo
        if wants_appendix or wants_memo or self._process_appendix:
            path = ledger_path()
            rows = read_ledger(path) if path else []
            if wants_memo:
                memo = ResearchMemo.from_metadata(record.research_memo)
                memo.merge_ledger(
                    rows,
                    max_sources=self._cfg.conversation.memo_max_sources,
                    max_queries=self._cfg.conversation.memo_max_queries,
                    max_opened=self._cfg.conversation.memo_max_opened,
                )
                if not memo.empty:
                    record.research_memo = memo.to_metadata()
            if wants_appendix:
                appendix, trail = build_appendix(path, final_content, prior_sources())
                observers["process_appendix"] = trail
                if appendix:
                    # Rides on the outbound reply only: the persisted transcript
                    # never carries it, so no model reads it this turn or as
                    # history next turn.
                    final_content = _appended(final_content, "\n", appendix)
                    changed = True
                    # And the rendered trail parked where a HOST can reach it.
                    # The line above is the whole of the appendix's distribution
                    # neutrality, and it is also why a caller reading the session
                    # record - the only machine-readable channel this product has
                    # - could otherwise not see the trail at all: the turn's
                    # ledger is deleted moments later. Kept OUT of
                    # ``process_appendix``, which is counters a reader parses as
                    # a measurement payload; a multi-kilobyte string does not
                    # belong beside them.
                    observers["research_trail"] = appendix
                    trail_text = appendix

        if self._page is not None and report is not None:
            synced = observers.get("report_file") or {}
            page_path, observers["report_page"] = await self._page.write(
                report,
                beside=synced.get("path") if synced.get("synced") or synced.get("kept") else None,
                own=own_pages,
            )
            removed: str | None = None
            if page_path and self._page.removes_file and observers["report_page"].get("follows") == "file":
                # The page holds the file's text now.
                file = str(synced["path"])
                synced["removed"] = remove_file(file)
                if synced["removed"]:
                    record.report_files.pop(file, None)
                    removed = file
            if page_path:
                # Like the trail, on the outbound reply only. It is the reply's last
                # line, so whoever dispatched the turn reads which file to deliver. Added
                # to the end and nothing above it changed: the reply has gone out as
                # deltas, and only a tail reaches a streaming surface.
                lead = "\n\n" if trail_text else "\n\n---\n\n"
                final_content = _appended(final_content, lead, page_line(page_path, removed))
                changed = True
        elif self._page is not None and research:
            # The contract promises the page for a reply that is the report. A research
            # turn that ends on any other reply has none, and the record says so.
            observers["report_page"] = {"written": False, "reason": "reply_not_a_report"}

        # ``take_*`` clears as it reads. Without that a later turn that asked
        # nothing would re-persist the previous turn's pending and answer it twice.
        pending = take_pending_clarify()
        if pending:
            pending["asked_at"] = datetime.now().isoformat()
            record.pending_clarify = pending
            try:
                record.chain_round = int(pending.get("chain_round") or 1)
            except (TypeError, ValueError):
                record.chain_round = 1
        # The chain's own mode, not the context's metadata: the chain IS what
        # governed the turn, and a host that hands a bare send context still
        # gets the right label.
        record.mode = self._mode
        record.observers = observers
        # The trunk stamps this dict onto the turn's last substantive assistant
        # message at persist -- the seam the fork's loop had natively -- so the
        # per-turn history survives beyond this record's latest-turn copy. The
        # stamp is copied after this phase returns, so it reads the dict as
        # finished here.
        if observers:
            ctx.metadata["observers"] = observers
        self._store.save(ctx.session_key, record)
        if changed:
            return HookDecision(modified_content=final_content)
        return HookDecision()


def build_chain(
    cfg: FlowConfig,
    provider: "LLMProvider | None",
    *,
    max_iterations: int,
    context_window_tokens: int,
    tools: ToolHandles,
    store: SessionStore,
    evidence_round: EvidenceRound | None = None,
    mode: str = "",
    side: "tuple[LLMProvider | None, str | None] | None" = None,
) -> list[Gate]:
    """The fork's ``build_dr_flow`` observer assembly, as one hook chain.

    ``max_iterations`` / ``context_window_tokens`` are the resolved loop values
    the fork's assembly received; ``cfg.max_iterations`` / ``cfg.context_window_tokens``
    override them for this chain only, exactly as the fork's ``effective_*`` did.
    ``evidence_round`` defaults to a fresh instance built from ``cfg`` (the
    fork's conditions); the caller that shares it with the search tool passes
    the shared instance in. The saturation rule has no chain-side holder - the
    hook builds it with :func:`saturation_for` straight into the session gear.
    An LLM-backed gate whose provider is absent is skipped with a warning,
    never built to crash. ``mode`` names the session profile this chain was
    resolved for; the chain records it, it does not read it. ``side`` is the
    digest's own provider and model, which the review and the page highlights
    run on when their config asks for it.
    """
    effective_iterations = cfg.max_iterations or max_iterations
    effective_window = cfg.context_window_tokens or context_window_tokens

    if evidence_round is None:
        evidence_round = evidence_round_for(cfg)

    ask_user_on = cfg.ask_user_on
    layout = cfg.final_shape.effective_layout
    if ask_user_on and cfg.prompt_section_override:
        logger.warning(
            "drFlow.askUser is on but promptSectionOverride replaces the contract, "
            "so the ask_user clause is not rendered; the tool is registered without "
            "it being asked for"
        )
    if (
        ask_user_on
        and cfg.ask_user.outline
        and cfg.final_shape.report_structure
        and not cfg.final_shape.report_reminder
    ):
        logger.warning(
            "drFlow.askUser.outline is on with finalShape.reportStructure on and "
            "finalShape.reportReminder off - the measured bad combination (2/9 "
            "well-formed on outline-carrying history); read the ask rate stratified "
            "by reportReminder"
        )
    if ask_user_on and tools.ask_user is None:
        logger.warning(
            "research-flow: askUser is on for this chain but no ask_user tool was "
            "contributed at activation (the base config had it off); the clause "
            "may name a tool the model cannot call"
        )

    def _skip(gate: str) -> None:
        logger.warning(
            "research-flow: {} is enabled but no provider was lent to the plugin; skipping the gate",
            gate,
        )

    gate = None
    if cfg.conversation.enabled and cfg.conversation.gate == "agentic":
        if provider is None:
            _skip("conversation.gate=agentic")
        else:
            # The plain verdict is offered only when there is a plain-first gate to
            # act on it; otherwise the two-key prompt stays byte for byte.
            gate_cls = PlainTurnGate if cfg.plain_first.enabled else ConversationGate
            gate = gate_cls(
                provider,
                model=cfg.conversation.gate_model,
                max_tokens=cfg.conversation.gate_max_tokens,
                timeout_seconds=cfg.conversation.gate_timeout_seconds,
                history_messages=cfg.conversation.gate_history_messages,
                history_chars=cfg.conversation.gate_history_chars,
                reasoning_effort=cfg.conversation.gate_reasoning_effort,
            )

    # Observer order is part of the flow contract: note appenders first, then
    # the spin breaker (a restart must be intercepted before the terminal gates
    # see it), then ForcedFinalizeGate ahead of the evidence floor ahead of the
    # reviewer - an answerless terminal is salvaged, never reviewed, and a draft
    # below the floor is bounced, never reviewed.
    observers: list[Gate] = []
    if cfg.plain_first.enabled:
        # First in the chain: it decides, on the first model call, whether there is a
        # research turn at all, and on the first response whether the plain answer
        # stands - before any terminal gate reads that response as a draft.
        if cfg.plain_first.judge and provider is None:
            _skip("plainFirst.judge")
        plain: Gate = PlainFirstGate(
            provider if cfg.plain_first.judge else None,
            judge_model=cfg.plain_first.judge_model,
            judge_timeout_seconds=cfg.plain_first.judge_timeout_seconds,
            judge_max_tokens=cfg.plain_first.judge_max_tokens,
            judge_reasoning_effort=cfg.plain_first.judge_reasoning_effort,
            closing_tag_required=cfg.think_closing_tag_required,
        )
        if ask_user_on:
            plain = ClarifyExemptHook(plain, layout)
        observers.append(plain)
    if cfg.budget_note.enabled:
        observers.append(
            BudgetNoteObserver(
                max_iterations=effective_iterations,
                context_window_tokens=effective_window,
                warn_ratio=cfg.budget_note.warn_ratio,
                close_after=cfg.budget_note.close_after,
                evidence_round=evidence_round,
                reserve_tokens=cfg.budget_note.reserve_tokens,
            )
        )
    if cfg.final_shape.report_structure and layout == READER_LAYOUT:
        budget = cfg.draft_revisions
        observers.append(
            ReportLengthNote(
                note_after=budget.note_after if budget.enabled else None,
                stop_after=budget.stop_after if budget.enabled else None,
            )
        )
    if cfg.fetch_floor.enabled:
        observers.append(
            FetchFloorObserver(
                min_searches=cfg.fetch_floor.min_searches,
                max_notes=cfg.fetch_floor.max_notes,
            )
        )
    if cfg.fetch_gate.enabled:
        observers.append(
            FetchGateObserver(
                FetchGate(
                    k=cfg.fetch_gate.k,
                    release_after_failed_fetches=cfg.fetch_gate.release_after_failed_fetches,
                    release_after_closed_iterations=cfg.fetch_gate.release_after_closed_iterations,
                )
            )
        )
    if cfg.sufficiency.enabled:
        if provider is None:
            _skip("sufficiency")
        else:
            observers.append(
                SufficiencyGate(
                    provider,
                    model=cfg.sufficiency.model,
                    min_searches=cfg.sufficiency.min_searches,
                    min_fetches=cfg.sufficiency.min_fetches,
                    judge_listing=cfg.sufficiency.judge_listing,
                    timeout_seconds=cfg.sufficiency.timeout_seconds,
                    attempt_timeout_seconds=cfg.sufficiency.attempt_timeout_seconds,
                    max_tokens=cfg.sufficiency.max_tokens,
                    reasoning_effort=cfg.sufficiency.reasoning_effort,
                    evidence_items=cfg.sufficiency.evidence_items,
                    evidence_item_chars=cfg.sufficiency.evidence_item_chars,
                )
            )
    if cfg.spin_breaker.enabled:
        observers.append(
            SpinEntryBreaker(
                max_iterations=effective_iterations,
                context_window_tokens=effective_window,
                phrase_hits=cfg.spin_breaker.phrase_hits,
                min_budget_ratio=cfg.spin_breaker.min_budget_ratio,
                min_entity_overlap=cfg.spin_breaker.min_entity_overlap,
                max_triggers=cfg.spin_breaker.max_triggers,
                evidence_round=evidence_round,
            )
        )
    forced: ForcedFinalizeGate | None = None
    if cfg.force_finalize.enabled:
        if provider is None:
            _skip("forceFinalize")
        else:
            forced = ForcedFinalizeGate(
                provider,
                model=cfg.force_finalize.model,
                max_nudges=cfg.force_finalize.max_nudges,
                timeout_seconds=cfg.force_finalize.timeout_seconds,
                attempt_timeout_seconds=cfg.force_finalize.attempt_timeout_seconds,
                max_tokens=cfg.force_finalize.max_tokens,
                evidence_items=cfg.force_finalize.evidence_items,
                evidence_item_chars=cfg.force_finalize.evidence_item_chars,
                reasoning_excerpt_chars=cfg.force_finalize.reasoning_excerpt_chars,
                closing_tag_required=cfg.think_closing_tag_required,
                reasoning_effort=cfg.force_finalize.reasoning_effort,
            )
            finalizer: Gate = forced
            # The third terminal gate, and the one the commit marker cannot
            # reach: a prose clarify is "answerless" to it, so it is exempted
            # whenever the clarify round exists.
            if ask_user_on:
                finalizer = ClarifyExemptHook(finalizer, layout)
            observers.append(finalizer)
    if cfg.evidence_floor.enabled:
        floor: Gate = EvidenceFloorGate(
            min_pages=cfg.evidence_floor.min_pages,
            min_domains=cfg.evidence_floor.min_domains,
            max_rollbacks=cfg.evidence_floor.max_rollbacks,
            closing_tag_required=cfg.think_closing_tag_required,
        )
        # A prose clarify reads as a draft here too, and more pages are not the
        # answer to "which sense of the term did you mean".
        if ask_user_on:
            floor = ClarifyExemptHook(floor, layout)
        observers.append(floor)
    if cfg.final_shape.write_phase and cfg.final_shape.report_structure:
        # After the floor, whose bounce means the research is not over; before the
        # reviewer, which reads the report the write step produces, not the draft it sets aside.
        writer: Gate = WritePhaseGate(write_brief(cfg), closing_tag_required=cfg.think_closing_tag_required)
        if ask_user_on:
            writer = ClarifyExemptHook(writer, layout)
        observers.append(writer)
    if cfg.final_shape.cut_rewrites > 0:
        # After the write step, which sets its draft aside cut or not; before the reviewer,
        # which should not review a reply that stops mid-way.
        rewriter: Gate = CutReportGate(cfg.final_shape.cut_rewrites, cfg.think_closing_tag_required)
        if ask_user_on:
            rewriter = ClarifyExemptHook(rewriter, layout)
        observers.append(rewriter)
    if cfg.verify.enabled:
        review_on, review_model = _on_side(provider, cfg.verify.model, cfg.verify.on_digest_provider, side)
        if review_on is None:
            _skip("verify")
        else:
            reviewer: Gate = DraftReviewerGate(
                review_on,
                model=review_model,
                timeout_seconds=cfg.verify.timeout_seconds,
                attempt_timeout_seconds=cfg.verify.attempt_timeout_seconds,
                attempt_http_timeout_seconds=cfg.verify.attempt_http_timeout_seconds,
                max_revisions=cfg.verify.max_revisions,
                review_final_draft=cfg.verify.review_final_draft,
                max_tokens=cfg.verify.max_tokens,
                reasoning_effort=cfg.verify.reasoning_effort,
                temperature=cfg.verify.temperature,
                constraint_rubric=cfg.verify.constraint_rubric,
                strict_reject_only=cfg.verify.strict_reject_only,
                fail_open_on_elided_evidence=cfg.verify.fail_open_on_elided_evidence,
                evidence_round=evidence_round,
                closing_tag_required=cfg.think_closing_tag_required,
                capture_requests=cfg.verify.capture_requests,
                independent_views=cfg.independent_views,
                context_window_tokens=effective_window,
                min_revision_room_tokens=cfg.verify.min_revision_room_tokens,
            )
            # An accepted plain answer carries no evidence for this reviewer to
            # check and the judge has already read it; the scoped wrapper ships it
            # and hands every researched draft straight through.
            if cfg.plain_first.enabled and cfg.plain_first.review == "skip":
                reviewer = PlainScopedReview(reviewer, closing_tag_required=cfg.think_closing_tag_required)
            # A clarify the model wrote as prose instead of calling the tool
            # arrives here as an ordinary draft, and the reviewer rejects it
            # for being one.
            if ask_user_on:
                reviewer = ClarifyExemptHook(reviewer, layout)
            observers.append(reviewer)

    # Wrapping happens here, after every observer is built, so the gate covers
    # the whole observer set by construction - an observer added later cannot
    # forget to opt in. Inert when the feature is off: the predicate reads a
    # ContextVar that defaults True and that nothing sets unless
    # ``conversation.enabled``.
    if cfg.conversation.enabled:
        observers = [GatedHook(o, is_research_turn) for o in observers]

    # Deliberately outside the wrap above: the stratum this bar exists for IS
    # the non-research turn, and wrapping it would gate it out of the only
    # place it was built for.
    if cfg.final_shape.report_structure and cfg.final_shape.report_bounce:
        bar: Gate = ReportShapeGate(
            closing_tag_required=cfg.think_closing_tag_required,
            layout=layout,
            sources=cfg.report_page.enabled and layout == READER_LAYOUT,
            titled=layout == READER_LAYOUT and cfg.final_shape.report_style == "outline",
            limits=cfg.final_shape.limits,
        )
        # Same exemption as the reviewer's: a clarify has no report sections to
        # be missing, and demanding them turns the one turn that must not
        # answer into a rewrite.
        if ask_user_on:
            bar = ClarifyExemptHook(bar, layout)
        observers.append(bar)

    # The second observer outside the wrap, for the opposite reason: it has to
    # run on a NON-research turn, because that is the turn where ``ask_user``
    # must be taken out of the schema.
    if ask_user_on:
        observers.append(
            AskUserGate(
                mode=cfg.ask_user.mode,
                max_rounds=cfg.ask_user.max_rounds,
                first_iteration_only=cfg.ask_user.first_iteration_only,
                max_questions=cfg.ask_user.max_questions,
                max_outline_items=cfg.ask_user.max_outline_items,
                outline=cfg.ask_user.outline,
                delivery=cfg.ask_user.delivery,
                tool=tools.ask_user,
            )
        )

    # Last: it reads the report every other gate let through, and nothing after it can
    # send that report back.
    if cfg.final_shape.skim_floor > 0:
        bold_on, bold_model = _on_side(provider, None, cfg.final_shape.bold_on_digest_provider, side)
        if bold_on is None:
            _skip("bold pass")
        else:
            bolder: Gate = BoldPassGate(
                bold_on,
                model=bold_model,
                floor=cfg.final_shape.skim_floor,
                closing_tag_required=cfg.think_closing_tag_required,
            )
            if ask_user_on:
                bolder = ClarifyExemptHook(bolder, layout)
            observers.append(bolder)

    # First, never wrapped: it sets the research flag every GatedHook predicate
    # reads, and its ``after_send`` must see the outbound before the chain ends.
    page = None
    if cfg.report_page.enabled:
        if cfg.report_page.highlights and provider is None:
            logger.warning(
                "research-flow: reportPage.highlights is on but no provider was lent to the plugin; "
                "the page is written without highlights"
            )
        on, model = _on_side(
            provider, cfg.report_page.highlights_model, cfg.report_page.highlights_on_digest_provider, side
        )
        page = ReportPage(cfg.report_page, on, model, limits=cfg.final_shape.limits)
    return [TurnFrame(cfg, store, gate, mode, page, forced), *observers]


def _on_side(
    provider: "LLMProvider | None",
    model: str | None,
    asked: bool,
    side: "tuple[LLMProvider | None, str | None] | None",
) -> "tuple[LLMProvider | None, str | None]":
    """The provider and model a side call runs on: the digest's own when asked and there is one."""
    if asked and side is not None and side[0] is not None and side[1]:
        return side[0], side[1]
    return provider, model


def _finalizer_of(chain: list[Gate]) -> ForcedFinalizeGate | None:
    return chain[0].finalizer if chain and isinstance(chain[0], TurnFrame) else None


@dataclass
class _ChainSlot:
    """One (session, mode) chain and the facts the hook needs beside it."""

    mode: str
    cfg: FlowConfig
    composite: CompositeHook
    opens_ledger: bool
    finalizer: ForcedFinalizeGate | None = None


class ResearchFlow:
    """The process-level half of the research flow: per-(session, mode) chains.

    ``session_gear`` is the shared per-session map the web-tool factories read
    (see :class:`SessionGear`); the flow writes a session's instances into it
    when it builds that session's chain, and drops them - together with the
    tools' per-session slots - when the session switches mode, so the next
    turn's tool state is rebuilt against the new chain's instances.

    Only an ITERATION step is guaranteed to name the session's mode: the loop
    stamps ``mode`` / ``mode_overlay`` at its entry, after the inbound fire. A
    chain is therefore built from an iteration step alone, and the other two
    phases reuse the one the session's last iteration resolved - otherwise
    every turn built a second, base-config chain for the rewrite, threw the
    real one away, and ran the turn's exit under the wrong knobs.
    """

    def __init__(
        self,
        cfg: FlowConfig,
        provider: "LLMProvider | None",
        tools: ToolHandles,
        store: SessionStore,
        max_iterations: int = 40,
        context_window_tokens: int = 0,
        session_gear: dict[str, SessionGear] | None = None,
        side: "tuple[LLMProvider | None, str | None] | None" = None,
    ) -> None:
        self.cfg = cfg
        self.provider = provider
        self.side = side
        self.tools = tools
        self.store = store
        self.max_iterations = max_iterations
        self.context_window_tokens = context_window_tokens
        self.session_gear: dict[str, SessionGear] = session_gear if session_gear is not None else {}
        self._chains: dict[tuple[str, str], _ChainSlot] = {}
        self._session_mode: dict[str, str] = {}
        self._current: dict[str, _ChainSlot] = {}
        self._unmoded: _ChainSlot | None = None

    def _resolve(self, ctx: GateCtx) -> _ChainSlot:
        """This turn's chain.

        ``"mode" in metadata`` is the test, not a truthy mode: a deployment
        that declares no modes reports ``""`` as its mode on the iteration
        steps, and that is a real answer, while the absent key means the
        phase simply is not told.
        """
        if "mode" not in (ctx.metadata or {}):
            return self._reuse(ctx)
        key = ctx.session_key
        mode = str(ctx.metadata.get("mode") or "")
        prev = self._session_mode.get(key)
        if prev is not None and prev != mode:
            self._chains.pop((key, prev), None)
            self.session_gear.pop(key, None)
            for tool in (self.tools.web_search, self.tools.web_fetch):
                forget = getattr(tool, "forget_session", None)
                if callable(forget):
                    forget(key)
        self._session_mode[key] = mode
        slot = self._chains.get((key, mode))
        if slot is None:
            overlay = ctx.metadata.get("mode_overlay") or {}
            dr_diff = overlay.get("drFlow") or {}
            try:
                cfg = self.cfg.with_overlay(dr_diff)
            except Exception as e:  # noqa: BLE001 - a bad overlay must not kill the turn
                logger.error(
                    "research-flow: mode {!r} overlay rejected ({}); running the base config",
                    mode,
                    e,
                )
                cfg = self.cfg
            max_iterations = self.max_iterations
            if isinstance(ctx.max_iterations, int) and ctx.max_iterations > 0:
                max_iterations = ctx.max_iterations
            window = self.context_window_tokens
            if isinstance(ctx.context_window_tokens, int) and ctx.context_window_tokens > 0:
                window = ctx.context_window_tokens
            er = evidence_round_for(cfg)
            sat = saturation_for(cfg)
            self.session_gear[key] = SessionGear(
                evidence_round=er,
                saturation=sat,
                digest_model=cfg.digest.model,
                digest_verbatim_head_chars=cfg.digest.verbatim_head_chars,
            )
            observers = build_chain(
                cfg,
                self.provider,
                max_iterations=max_iterations,
                context_window_tokens=window,
                tools=self.tools,
                store=self.store,
                evidence_round=er,
                mode=mode,
                side=self.side,
            )
            slot = _ChainSlot(
                mode=mode,
                cfg=cfg,
                composite=CompositeHook(observers),
                finalizer=_finalizer_of(observers),
                opens_ledger=(
                    cfg.final_shape.process_appendix or (cfg.conversation.enabled and cfg.conversation.research_memo)
                ),
            )
            self._chains[(key, mode)] = slot
        self._current[key] = slot
        return slot

    def _reuse(self, ctx: GateCtx) -> _ChainSlot:
        """The chain for a phase whose step does not name the mode.

        The session's last iteration resolved one, and within a turn that IS
        this turn's chain - so ``after_send`` runs the mode's gates and closes
        the ledger the mode's chain opened, and the next turn's inbound rewrite
        runs the mode the session is on.

        Before any turn of this process has reached an iteration there is
        nothing to reuse, and the base config stands in for that one rewrite.
        Kept out of ``_chains`` so it can never be served to an iteration phase
        as if it were a mode's chain, and it does not claim the session's mode:
        a slot built from an overlay nobody handed us is not that mode's chain.
        """
        slot = self._current.get(ctx.session_key)
        if slot is not None:
            return slot
        if self._unmoded is None:
            cfg = self.cfg
            chain = build_chain(
                cfg,
                self.provider,
                max_iterations=self.max_iterations,
                context_window_tokens=self.context_window_tokens,
                tools=self.tools,
                store=self.store,
                side=self.side,
            )
            self._unmoded = _ChainSlot(
                mode="",
                cfg=cfg,
                composite=CompositeHook(chain),
                finalizer=_finalizer_of(chain),
                opens_ledger=(
                    cfg.final_shape.process_appendix or (cfg.conversation.enabled and cfg.conversation.research_memo)
                ),
            )
        return self._unmoded

    def _start_turn(self, slot: _ChainSlot) -> None:
        """What the fork's loop did at the top of every turn, tool side."""
        cfg = slot.cfg
        if self.tools.web_search is not None:
            keep = cfg.conversation.enabled and cfg.conversation.identity_scope == "topic"
            self.tools.web_search.start_turn(keep_identities=keep)
        if self.tools.web_fetch is not None:
            self.tools.web_fetch.start_turn()
        if slot.opens_ledger:
            open_product_ledger(f"{os.getpid()}-{next(_TURN_SEQ)}")


class ResearchFlowParticipant(AgentParticipant):
    """One turn of the research flow: the chain, run over a context the participant builds.

    The gates keep their six phases and the composite keeps its merge rules;
    what this class adds is the seam. Every phase's ``GateCtx`` is built from
    the step's read-only fields and this turn's private ``facts`` dict, so the
    gates read what they always read and can no longer write the loop's
    context. A phase runs once per step object -- the host hands the same
    ``StepView`` to every verb it asks in one phase, which is what lets
    ``select_tools`` and ``advise`` share one ``before_iteration`` run.
    """

    def __init__(self, flow: ResearchFlow) -> None:
        self._flow = flow
        self._facts: dict[str, Any] = {}
        self._ran: dict[tuple[str, int], tuple[StepView, HookDecision]] = {}

    @property
    def facts(self) -> dict[str, Any]:
        """This turn's private facts: every phase's ``GateCtx.metadata``, and what ``archive`` exports."""
        return self._facts

    def _ctx(self, step: StepView, *, inbound: str | None = None, outbound: str | None = None) -> GateCtx:
        facts = self._facts
        # The three loop readings the chain consults, refreshed from the step.
        if step.mode is not None:
            facts["mode"] = step.mode
        if step.mode_overlay is not None:
            facts["mode_overlay"] = step.mode_overlay
        # Written only once a rollback has happened, as the loop writes it: the
        # turn stamp exports every scalar it finds, and a zero the loop never
        # wrote would be a new column.
        if step.rollbacks:
            facts["hook_rollbacks"] = step.rollbacks
        return GateCtx(
            session_key=step.session_key,
            inbound_content=inbound,
            session_history=list(step.history) or None,
            iteration=step.iteration or None,
            messages=list(step.transcript),
            tools=list(step.tools),
            response=step.response,
            turn_question=step.question,
            turn_base=step.turn_base,
            max_iterations=step.max_iterations,
            context_window_tokens=step.window,
            outbound_content=outbound,
            metadata=facts,
        )

    async def _phase(self, phase: str, step: StepView, ctx: GateCtx) -> HookDecision:
        key = (phase, id(step))
        cached = self._ran.get(key)
        if cached is not None and cached[0] is step:
            return cached[1]
        slot = self._flow._resolve(ctx)
        if phase == "before_iteration":
            set_current_session(step.session_key)
            if step.iteration == 1:
                self._flow._start_turn(slot)
        if phase == "after_send":
            try:
                decision = await slot.composite.after_send(ctx)
            finally:
                if slot.opens_ledger:
                    close_product_ledger()
        else:
            decision = await getattr(slot.composite, phase)(ctx)
        for line in decision.notes:
            self.note(line)
        self._ran[key] = (step, decision)
        return decision

    def _verdict(self, decision: HookDecision) -> Answer:
        if decision.short_circuit_result is not None:
            return End(decision.short_circuit_result)
        if decision.rollback:
            return Resample(
                "the research flow sent the step back",
                inject=decision.rollback_inject,
                overrides=decision.rollback_overrides,
            )
        return Accept()

    async def intake(self, text: str, step: StepView) -> Answer | None:
        decision = await self._phase("before_user_inbound", step, self._ctx(step, inbound=text))
        if decision.short_circuit_result is not None:
            return Intake(text=text, reply=decision.short_circuit_result)
        if decision.modified_content is not None:
            return Intake(text=decision.modified_content)
        return None

    async def select_tools(self, offered: list[dict[str, Any]], step: StepView) -> list[dict[str, Any]] | None:
        decision = await self._phase("before_iteration", step, self._ctx(step))
        return decision.modified_tools

    async def advise(self, step: StepView) -> str | None:
        if step.response is None:
            decision = await self._phase("before_iteration", step, self._ctx(step))
        else:
            decision = await self._phase("after_iteration", step, self._ctx(step))
        return decision.append_note or None

    async def system_addendum(self, step: StepView) -> Answer | None:
        decision = await self._phase("before_iteration", step, self._ctx(step))
        if decision.short_circuit_result is not None:
            return Intake(text="", reply=decision.short_circuit_result)
        return None

    async def review(self, step: StepView) -> Answer:
        phase = "after_iteration" if step.tools_ran else "before_execute_tools"
        return self._verdict(await self._phase(phase, step, self._ctx(step)))

    async def salvage(self, step: StepView) -> Any | None:
        decision = await self._phase("terminal_answerless", step, self._ctx(step))
        return decision.short_circuit_result

    async def outbound(self, reply: str, step: StepView) -> str | None:
        decision = await self._phase("after_send", step, self._ctx(step, outbound=reply))
        return decision.modified_content

    async def archive(self, step: StepView, reply: str | None) -> dict[str, Any] | None:
        await self._phase("after_send", step, self._ctx(step, outbound=reply or ""))
        observers = self._facts.get("observers")
        return dict(observers) if isinstance(observers, dict) and observers else None


class ResearchFlowHook(ParticipantHook):
    """The single contributed hook: one research participant per turn over one flow.

    Kept as a named class because its constructor is the product's assembly
    surface -- the plugin and a shelf of tests build it with the flow's
    arguments -- and the flow's session gear is read off it by the tool
    factories.
    """

    # A gate's rollback is rendered by the adapter, so the declaration the
    # loop reads to hold this turn's deltas sits here, once for every gate.
    rolls_back_iterations = True

    def __init__(
        self,
        cfg: FlowConfig,
        provider: "LLMProvider | None",
        tools: ToolHandles,
        store: SessionStore,
        max_iterations: int = 40,
        context_window_tokens: int = 0,
        session_gear: dict[str, SessionGear] | None = None,
        side: "tuple[LLMProvider | None, str | None] | None" = None,
    ) -> None:
        self.flow = ResearchFlow(
            cfg,
            provider,
            tools,
            store,
            max_iterations=max_iterations,
            context_window_tokens=context_window_tokens,
            session_gear=session_gear,
            side=side,
        )
        super().__init__("research_flow", lambda: ResearchFlowParticipant(self.flow))

    @property
    def name(self) -> str:
        return "ResearchFlowHook"

    @property
    def cfg(self) -> FlowConfig:
        return self.flow.cfg

    @property
    def provider(self) -> "LLMProvider | None":
        return self.flow.provider

    @property
    def tools(self) -> ToolHandles:
        return self.flow.tools

    @property
    def store(self) -> SessionStore:
        return self.flow.store

    @property
    def session_gear(self) -> dict[str, SessionGear]:
        return self.flow.session_gear

    def _resolve(self, ctx: Any) -> _ChainSlot:
        return self.flow._resolve(ctx)

    async def before_user_inbound(self, ctx) -> HookDecision:
        text = ctx.inbound_content or ""
        slot = self.flow._reuse(GateCtx(session_key=ctx.session_key))
        ctx.metadata.update(
            _turn_cargo(
                slot.cfg,
                text,
                sources=_closes_with_sources(slot.cfg),
                salvage=_wrap_up_salvage(slot.cfg, slot.finalizer, ctx, lambda: self._turn_facts(ctx)),
            )
        )
        return await super().before_user_inbound(ctx)

    def _turn_facts(self, ctx: Any) -> dict[str, Any]:
        participant = self._seat(ctx).participant
        return participant.facts if isinstance(participant, ResearchFlowParticipant) else ctx.metadata


__all__ = [
    "ResearchFlow",
    "ResearchFlowParticipant",
    "ResearchFlowHook",
    "SessionGear",
    "ToolHandles",
    "TurnFrame",
    "build_chain",
    "evidence_round_for",
    "saturation_for",
]
