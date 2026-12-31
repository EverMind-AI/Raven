"""The default Memory strategy: the window this turn's model calls see.

The context engine stays the thing that assembles -- it holds the history
strategy's per-session state and each segment builder's provider binding, and
the builders were sized against this generation's context window, so a
generation's window *is* its engine and replacing it is a new generation.
What this module adds is
the seat: the loop asks the Memory role rather than reaching past it, and the
turn-side decisions that were never the shell's live here with it.

``candidate_messages`` turns on ``owns_compaction``, which is this role's own
property: an engine that archives for itself wants the whole append-only log
so it can decide what to evict, one that does not wants the post-consolidation
slice so the view matches what the consolidator left behind.

``token_budget`` accounts for local reply headroom, the tool definitions and
the system prompt before allocating room for history. Reply headroom combines
the configured floor with what context refusals have taught us about the model
the turn actually sends to. The inputs are read through callables so the budget
follows the current model binding and generation settings.

Still with the shell on purpose: the assembly orchestration around ``assemble``
(building the TurnContext, save for the brief this role fills in; the
degraded-segment stash; the injected-skill bookkeeping the loop reads back
afterwards). Half of that is the window's and half is the shell's, so it is
not a move this role can make honestly.

``shrink`` is the window's mid-turn seat: the five ways a transcript is made to
fit again (see ``raven.agent.window.shrink``), asked for by the loop under a
``WindowPressure`` and answered against a ``WindowState`` the loop carries. The
policy -- what to give up, when a summary is worth paying for -- lives here;
the retry itself (re-entering the iteration) stays with the loop, so the hooks
see a retried call exactly as they saw the first.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from loguru import logger

from raven.agent.harness.participants import Intake, compose_addendum, compose_intake, compose_record
from raven.agent.window import compaction, shrink
from raven.agent.window.images import ATTACHED_IMAGE_KEY
from raven.context_engine import headroom
from raven.context_engine.history_trimmer import HistoryTrimmer
from raven.context_engine.runtime_context import retell_notices, without_runtime_context
from raven.contracts.assembled import TokenBudget
from raven.contracts.harness import MemoryModule, ShrinkResult, WindowPressure, WindowState
from raven.contracts.participant import AgentParticipant, StepView
from raven.providers.rates import declared_max_output_tokens
from raven.utils.tokens import (
    context_used_anchor,
    estimate_prompt_tokens,
    estimate_prompt_tokens_with_reading,
)

if TYPE_CHECKING:
    from raven.contracts.assembled import AssembledContext
    from raven.contracts.context import ContextEngine, TurnContext


class DefaultMemory:
    """This generation's context engine, plus the window's own turn decisions."""

    def __init__(
        self,
        engine: "ContextEngine",
        *,
        provider: Callable[[], Any],
        model: Callable[[], str],
        context_window_tokens: Callable[[], int],
        tool_definitions: Callable[[], list[dict[str, Any]]],
        system_prompt: Callable[[list[Any] | None], str],
        compaction: Callable[[], Any],
        headroom: Callable[[], Any] | None = None,
        context_model: Callable[[], str | None] | None = None,
        keep_recent_exchanges: Callable[[], int] | None = None,
    ) -> None:
        self._engine = engine
        self._headroom = headroom
        self._compaction = compaction
        self._provider = provider
        self._model = model
        self._window = context_window_tokens
        self._tool_definitions = tool_definitions
        self._system_prompt = system_prompt
        self._context_model = context_model
        self._keep_recent_exchanges = keep_recent_exchanges

    @property
    def owns_compaction(self) -> bool:
        return self._engine.owns_compaction

    def candidate_messages(self, session: Any) -> list[dict[str, Any]]:
        if self._engine.owns_compaction:
            return list(session.messages)
        return session.get_history(max_messages=0)

    def _wire_model(self, model: str) -> str:
        return getattr(self._provider(), "wire_model_id", lambda name: name)(model)

    def _effective_model(self) -> str:
        """The model this turn's window was resolved for.

        An auto-routed turn holds the window of the model it will send to and
        names that model beside the figure; the reply room read here has to be
        that model's, or the room one model learned to need is spent on another.
        Without a held window -- a turn that never routed one away, and anything
        outside a turn -- this is the binding's own model, as before. Selection
        is untouched: ``self._model`` answers a caller that names no model,
        while the history shrink path hands the summariser this turn's model,
        so a summary follows that model when one is given.
        """
        held = self._context_model() if self._context_model is not None else None
        return held or self._model()

    def _reply_headroom(self, model: str, window: int) -> int:
        cfg = self._headroom() if self._headroom is not None else None
        minimum = cfg.min_tokens if cfg is not None else headroom.DEFAULT_MIN_REPLY_HEADROOM_TOKENS
        wire = self._wire_model(model)
        return headroom.reply_headroom(wire, window=window, minimum=minimum)

    def token_budget(self, selected_skills: list[Any] | None = None) -> TokenBudget:
        window = self._window()
        reserved_output = self._reply_headroom(self._effective_model(), window)
        tool_tokens = estimate_prompt_tokens([], self._tool_definitions())
        system_tokens = estimate_prompt_tokens([{"role": "system", "content": self._system_prompt(selected_skills)}])
        return TokenBudget(
            context_length=window,
            reserved_output=reserved_output,
            reserved_tools=tool_tokens,
            reserved_system=system_tokens,
            available_history=max(0, window - reserved_output - tool_tokens - system_tokens),
        )

    async def assemble(
        self,
        session_key: str,
        session_messages: list[dict[str, Any]],
        budget: TokenBudget,
        *,
        turn: "TurnContext",
    ) -> "AssembledContext":
        return await self._engine.assemble(session_key, session_messages, budget, turn=self._briefed(turn))

    @staticmethod
    def _briefed(turn: "TurnContext") -> "TurnContext":
        """The turn with what this dispatch's Charter asked of it, if anything.

        Read here rather than where the text is rendered: what a turn shows its
        model is this role's question, so a later field ("carry the memory
        segment this time", "recall five rather than three") has one obvious
        home.

        The rendering stays with the segment that owns the identity's shape.
        This hands over the two strings and nothing about how they look.

        Imported in the call for the reason ``DefaultAction.judge`` states:
        naming the charter at the top makes importing the harness import the
        whole sub-agent package. Nothing is caught around it -- a catch would
        trade a loud failure for a turn that silently ran unbriefed.
        """
        from raven.agent.subagent.charter import current_charter

        charter = current_charter()
        if charter is None or not (charter.task_brief or charter.stop_when):
            return turn
        return replace(turn, task_brief=charter.task_brief, task_done_when=charter.stop_when)

    async def shrink(
        self,
        messages: list[dict[str, Any]],
        *,
        pressure: WindowPressure,
        state: WindowState,
        model: str | None,
    ) -> ShrinkResult:
        if pressure == WindowPressure.PROACTIVE:
            return await self._compact_ahead(messages, state, model)
        if pressure == WindowPressure.STANDING:
            return self._standing_window(messages, state)
        if pressure == WindowPressure.OVERFLOW:
            return await self._on_overflow(messages, state, model)
        if pressure == WindowPressure.TOOL_IMAGES_REFUSED:
            return self._on_tool_images_refused(messages, state)
        if pressure == WindowPressure.IMAGES_TOO_LARGE:
            return self._on_images_too_large(messages, state)
        # ``==`` rather than ``is`` above: ``WindowPressure`` is a ``str`` Enum,
        # so the documented string a config, an event payload or a replacement
        # shell hands over compares equal to the member but is not it.
        raise ValueError(f"unknown window pressure {pressure!r}")

    async def _summarize_head(
        self, messages: list[dict[str, Any]], model: str | None, cfg: Any, keep_exchanges: int = 0
    ) -> tuple[list[dict[str, Any]], str]:
        chosen = model or self._model()
        ceiling = declared_max_output_tokens(self._wire_model(chosen), allow_fetch=False)
        summarized, verdict = await shrink.summarize_head(
            messages,
            provider=self._provider(),
            model=chosen,
            window=self._window(),
            ceiling=ceiling or compaction.SUMMARY_MAX_TOKENS,
            cfg=cfg,
            keep_exchanges=keep_exchanges,
        )
        if verdict == "changed":
            # The replaced head may be the only place a still-standing plugin
            # note was told, and the brief that replaces it is prose, not a
            # notice block, so what it took away is said again on the question.
            summarized = retell_notices(messages, summarized)
        return summarized, verdict

    def _proactive_keep_exchanges(self) -> int:
        if self._keep_recent_exchanges is None:
            return shrink.PROACTIVE_KEEP_RECENT_EXCHANGES
        return max(0, int(self._keep_recent_exchanges()))

    async def _compact_ahead(
        self, messages: list[dict[str, Any]], state: WindowState, model: str | None
    ) -> ShrinkResult:
        """The proactive layer: act before the next call once its prompt
        crosses the line, so recovery does not have to wait for the window to
        blow.

        The prompt is sized from the last billed reading plus cl100k for what
        has been added since. Compaction rewrites only the context the reading
        covered; rows added after it are carried across the rewrite unchanged
        and rejoined to it, so an oversized new input cannot pin the old
        context or be summarized away. Only when the old context alone cannot
        clear the line, even after compaction, are the new rows pruned as well;
        they are still never summarized. Deterministic pruning runs first; the
        LLM head summary runs only when pruning is not enough, and shares the
        overflow-retry budget so summary calls stay bounded per turn.
        """
        cfg = self._compaction()
        if not (cfg.enabled and state.last_context_used):
            return ShrinkResult(messages, False)
        limit = self._window()
        # The reserve follows the window in force: the prompt was trimmed for
        # that window, and a fallback or a before_llm_call model must not spend
        # another model's learned room against it.
        reserved = compaction.reserved_tokens(cfg.reserved_tokens, self._reply_headroom(self._effective_model(), limit))
        anchor = context_used_anchor(messages, state.last_context_used)
        if anchor >= 0:
            used = estimate_prompt_tokens_with_reading(
                messages,
                self._tool_definitions(),
                reading=state.last_context_used,
                anchor=anchor,
            )
            base, added = messages[: anchor + 1], messages[anchor + 1 :]
        else:
            used = state.last_context_used
            base, added = messages, []
        if not compaction.should_compact(used, limit, reserved, cfg.trigger_ratio):
            return ShrinkResult(messages, False)
        changed = False
        projected = used
        keep_exchanges = self._proactive_keep_exchanges()
        base_keep = keep_exchanges
        if (
            keep_exchanges > 0
            and anchor >= 0
            and base[-1].get("tool_calls")
            and anchor in HistoryTrimmer.exchange_starts(messages)
        ):
            # The anchor's exchange continues into the rows held out, so it is
            # one of the exchanges the config protects: count it here.
            base_keep -= 1

        async def compact_part(
            part: list[dict[str, Any]], keep: int, remaining: int
        ) -> tuple[list[dict[str, Any]], int, bool]:
            # No server reading exists for a rewritten list until the next
            # response, so judge the summary tier by projecting the estimated
            # savings onto the observed size (local estimates do not know the
            # server's tokenizer; the delta is safer than the absolute).
            saved = 0
            touched = False
            if cfg.prune:
                pruned, elided = shrink.emergency_shrink(part, keep_exchanges=keep)
                if elided > 0:
                    saved += max(0, estimate_prompt_tokens(part) - estimate_prompt_tokens(pruned))
                    part = pruned
                    touched = True
                    logger.warning(
                        "Context near window; elided {} older transcript item(s) before the next call{}",
                        elided,
                        (
                            " (the head summary failed earlier this turn, so eliding is all that is left)"
                            if state.head_summary_failures
                            else ""
                        ),
                    )
            if (
                compaction.should_compact(remaining - saved, limit, reserved, cfg.trigger_ratio)
                and state.compress_retries < shrink.MAX_COMPRESS_RETRIES
            ):
                summarized, verdict = await self._summarize_head(part, model, cfg, keep_exchanges=keep)
                if verdict != "skipped":
                    state.compress_retries += 1
                if verdict == "failed":
                    state.head_summary_failures += 1
                if verdict == "changed":
                    saved += max(0, estimate_prompt_tokens(part) - estimate_prompt_tokens(summarized))
                    part = summarized
                    touched = True
                    logger.warning(
                        "Context near window; summarized the transcript head before the next call ({}/{})",
                        state.compress_retries,
                        shrink.MAX_COMPRESS_RETRIES,
                    )
            return part, saved, touched

        base, saved, touched = await compact_part(base, base_keep, projected)
        if touched:
            projected = max(0, projected - saved)
            state.last_context_used = 0
            changed = True
        if added and cfg.prune and compaction.should_compact(projected, limit, reserved, cfg.trigger_ratio):
            joined = [*base, *added]
            pruned, elided = shrink.emergency_shrink(joined, keep_exchanges=keep_exchanges)
            if elided > 0:
                saved = max(0, estimate_prompt_tokens(joined) - estimate_prompt_tokens(pruned))
                base, added = pruned, []
                projected = max(0, projected - saved)
                state.last_context_used = 0
                changed = True
                logger.warning(
                    "Context near window; elided {} newer transcript item(s) before the next call{}",
                    elided,
                    (
                        " (the head summary failed earlier this turn, so eliding is all that is left)"
                        if state.head_summary_failures
                        else ""
                    ),
                )
        return ShrinkResult([*base, *added] if changed else messages, changed)

    @staticmethod
    def _standing_window(messages: list[dict[str, Any]], state: WindowState) -> ShrinkResult:
        """The standing image window, in place: pictures stay while they fit the
        budget and collapse to the newest ``image_window`` messages when they do
        not; a picture withdrawn once stays withdrawn (see ``shrink.window_images``)."""
        if state.image_budget is None and state.image_window >= shrink.IMAGE_WINDOW_RECENT_MESSAGES:
            return ShrinkResult(messages, False)
        windowed, withdrawn = shrink.window_images(
            messages,
            state.image_window,
            budget=state.image_budget,
            reason="budget" if state.image_budget is not None else "superseded",
        )
        if windowed:
            logger.info(
                "Image window: withdrew {} picture(s) from {} older message(s); the newest {} keep theirs "
                "(budget {} bytes)",
                withdrawn,
                windowed,
                state.image_window,
                state.image_budget,
            )
        return ShrinkResult(messages, bool(windowed))

    async def _on_overflow(self, messages: list[dict[str, Any]], state: WindowState, model: str | None) -> ShrinkResult:
        """The endpoint refused the request as too long.

        First the refusal is learned from, every time and outside the retry
        budget: it says the room this request left the reply was not enough,
        and the history strategy's trigger reads that on the next assembly.
        Then the engine is asked, because a strategy that put the history
        there knows what it can give back of it; when it declines, elide the
        bulk of accumulated tool output (a smaller window would not help), and
        when nothing is left to elide, summarize the head once per turn. Both
        fallbacks rewrite only the context through the row the last reading
        was stamped on, carrying the rows added after it across unchanged.
        Bounded by the shared retry budget."""
        window = self._window()
        self._learn_from_overflow(messages, model, window, state.refused_output_limit)
        if state.compress_retries >= shrink.MAX_COMPRESS_RETRIES:
            return ShrinkResult(messages, False)
        # Read with a default: an engine slotted in through the runtime door
        # need not subclass the contract.
        ask = getattr(self._engine, "on_context_overflow", None)
        outcome = None
        if ask is not None:
            try:
                outcome = await ask(state.session_key, messages, attempt=state.compress_retries + 1, window=window)
            except Exception:
                # The engine loses its say on this refusal, never the turn: the
                # elision below is what answers instead.
                logger.opt(exception=True).error("the context engine failed on a refused prompt; eliding instead")
        if outcome is not None and not _keeps_the_question(messages, outcome.messages):
            # Whatever the engine meant to give back, a retry without the turn's
            # own question answers something the user did not ask this turn.
            logger.error("the context engine's reclaim dropped the turn's question; eliding instead")
            outcome = None
        if outcome is not None:
            state.compress_retries += 1
            state.last_context_used = 0
            logger.warning(
                "Context overflow; the history strategy reclaimed ~{} token(s), retrying ({}/{})",
                outcome.reclaimed_tokens,
                state.compress_retries,
                shrink.MAX_COMPRESS_RETRIES,
            )
            return ShrinkResult(outcome.messages, True)
        anchor = context_used_anchor(messages, state.last_context_used)
        base, added = (messages[: anchor + 1], messages[anchor + 1 :]) if anchor >= 0 else (messages, [])
        shrunk, elided = shrink.emergency_shrink(base)
        if elided > 0:
            state.compress_retries += 1
            state.last_context_used = 0
            logger.warning(
                "Context overflow; elided {} old tool result(s), retrying ({}/{})",
                elided,
                state.compress_retries,
                shrink.MAX_COMPRESS_RETRIES,
            )
            return ShrinkResult([*shrunk, *added], True)
        if added:
            shrunk, elided = shrink.emergency_shrink(messages)
            if elided > 0:
                state.compress_retries += 1
                state.last_context_used = 0
                logger.warning(
                    "Context overflow; elided {} old tool result(s), retrying ({}/{})",
                    elided,
                    state.compress_retries,
                    shrink.MAX_COMPRESS_RETRIES,
                )
                return ShrinkResult(shrunk, True)
        cfg = self._compaction()
        if cfg.enabled and not state.reactive_summary_tried:
            state.reactive_summary_tried = True
            summarized, verdict = await self._summarize_head(base, model, cfg)
            if verdict == "failed":
                state.head_summary_failures += 1
            if verdict == "changed":
                state.compress_retries += 1
                state.last_context_used = 0
                logger.warning(
                    "Context overflow with nothing left to elide; summarized the transcript head, retrying ({}/{})",
                    state.compress_retries,
                    shrink.MAX_COMPRESS_RETRIES,
                )
                return ShrinkResult([*summarized, *added], True)
            if verdict == "skipped" and added:
                summarized, verdict = await self._summarize_head(messages, model, cfg)
                if verdict == "failed":
                    state.head_summary_failures += 1
                if verdict == "changed":
                    state.compress_retries += 1
                    state.last_context_used = 0
                    logger.warning(
                        "Context overflow with nothing left to elide; summarized the transcript head, retrying ({}/{})",
                        state.compress_retries,
                        shrink.MAX_COMPRESS_RETRIES,
                    )
                    return ShrinkResult(summarized, True)
        return ShrinkResult(messages, False)

    def _learn_from_overflow(
        self, messages: list[dict[str, Any]], model: str | None, window: int, refused_output_limit: int | None
    ) -> None:
        window_model = self._effective_model()
        wire = self._wire_model(model or window_model)
        if wire != self._wire_model(window_model):
            # The sample was measured against the window in force, not the
            # window of the model the call named; filing it under the latter
            # would teach a model a room this request never measured.
            logger.info(
                "Context overflow on {}: no learning; the window in force belongs to {}",
                wire,
                window_model,
            )
            return
        cfg = self._headroom() if self._headroom is not None else None
        step = cfg.overflow_backoff_tokens if cfg is not None else headroom.DEFAULT_OVERFLOW_BACKOFF_TOKENS
        prompt = estimate_prompt_tokens(messages, self._tool_definitions())
        learned = headroom.learn_from_overflow(
            wire,
            window=window,
            prompt_tokens=prompt,
            step=step,
            required_limit=refused_output_limit,
        )
        logger.info("Context overflow on {}: the reply room it needs is now {} token(s)", wire, learned)

    @staticmethod
    def _on_tool_images_refused(messages: list[dict[str, Any]], state: WindowState) -> ShrinkResult:
        """This endpoint takes a picture only in a user message: rebuild onto
        the placeholder path -- the shape a False capability verdict would have
        produced -- so the retry lands on the already-tested shape rather than
        a third one. Once per turn: a refusal is deterministic for the model,
        and the shell caches the verdict on the first retry."""
        if state.image_demote_retries >= shrink.MAX_IMAGE_DEMOTE_RETRIES:
            return ShrinkResult(messages, False)
        demoted_messages, demoted = shrink.demote_tool_images(messages)
        if demoted == 0:
            return ShrinkResult(messages, False)
        state.image_demote_retries += 1
        logger.warning(
            "Endpoint refused {} image(s) in a tool result; moved them to a user message and retrying ({}/{})",
            demoted,
            state.image_demote_retries,
            shrink.MAX_IMAGE_DEMOTE_RETRIES,
        )
        return ShrinkResult(demoted_messages, True)

    @staticmethod
    def _on_images_too_large(messages: list[dict[str, Any]], state: WindowState) -> ShrinkResult:
        """Pictures refused for their size: the window closes a notch and the same
        ask goes again. A notch, not a one-off strip: the strip left the history
        as it was, and both measured runs refused again a few calls later once the
        pictures had built back up (amber 09:59 and 10:05, red 11:14 and 11:39,
        2026-09-05). First notch: the budget goes and only the newest message
        keeps its pictures, since that is the one the model has not read yet; when
        it alone is over the cap the second notch takes it too. The closed window
        then stands for the rest of the turn, so the refusal cannot recur.

        At zero every picture goes, the current question's included: the endpoint
        has refused the request's pictures, and a text answer beats a failed turn.
        The standing window still keeps the current question's picture; this
        ladder is the last resort. Accepted rather than papered over with a
        per-batch byte budget: reaching zero takes a single batch over the cap on
        its own, which at the measured render sizes means a build of thirty-odd
        pages returned in one call, and the four measured refusals were all
        accumulation (75-80 pictures over 14-19 messages; the window's replay
        peak on those same runs is 6.87 MB against a cap measured at ~26.3 MB
        decoded). Add the budget when a run actually gets here.
        """
        if state.image_strip_retries >= shrink.MAX_IMAGE_STRIP_RETRIES:
            return ShrinkResult(messages, False)
        withdrawn = 0
        while not withdrawn and (state.image_budget is not None or state.image_window > 0):
            if state.image_budget is not None or state.image_window > 1:
                state.image_budget = None
                state.image_window = min(state.image_window, 1)
            else:
                state.image_window = 0
            _, withdrawn = shrink.window_images(
                messages,
                state.image_window,
                reason="refused",
                last_resort=state.image_window == 0,
            )
        if withdrawn == 0:
            return ShrinkResult(messages, False)
        state.image_strip_retries += 1
        logger.warning(
            "Endpoint refused the request's pictures as too large; withdrew {} and closed the "
            "image window to {} for the rest of the turn, retrying ({}/{})",
            withdrawn,
            state.image_window,
            state.image_strip_retries,
            shrink.MAX_IMAGE_STRIP_RETRIES,
        )
        return ShrinkResult(messages, True)

    async def after_turn(self, session_key: str, outcome: dict[str, Any]) -> None:
        await self._engine.after_turn(session_key, outcome)

    async def ask_intake(self, text: str, step: StepView, participants: Sequence[AgentParticipant]) -> Intake | None:
        return await compose_intake(text, step, participants)

    async def ask_system_addendum(self, step: StepView, participants: Sequence[AgentParticipant]) -> Intake | None:
        return await compose_addendum(step, participants)

    async def ask_archive(
        self, step: StepView, reply: str | None, participants: Sequence[AgentParticipant]
    ) -> dict[str, Any] | None:
        return await compose_record(step, reply, participants)


def _keeps_the_question(sent: list[dict[str, Any]], reclaimed: list[dict[str, Any]]) -> bool:
    """Whether ``reclaimed`` still holds the latest user message ``sent`` held.

    A message carrying only pictures a tool showed (``ATTACHED_IMAGE_KEY``) is the
    loop's, not the user's, and is not the question. The lines each side recorded
    for itself are left out of the comparison: a reclaim may retell a plugin note
    into the question's block without touching the words it opened with.
    """
    question = next(
        (m for m in reversed(sent) if m.get("role") == "user" and not m.get(ATTACHED_IMAGE_KEY)),
        None,
    )
    if question is None:
        return True
    return any(
        m.get("role") == "user" and without_runtime_context(m) == without_runtime_context(question) for m in reclaimed
    )


def bind(memory: DefaultMemory) -> MemoryModule:
    """Admit a built Memory role, naming a missing member at assembly rather
    than as an AttributeError inside somebody's turn."""
    if not isinstance(memory, MemoryModule):
        raise TypeError(
            f"{type(memory).__name__} cannot serve as the Memory role: it must provide "
            "owns_compaction, candidate_messages, token_budget, assemble, shrink, ask_intake, ask_system_addendum, ask_archive and after_turn"
        )
    return memory


__all__ = ["DefaultMemory", "bind"]
