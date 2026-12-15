"""Optional-organ glue: context assembly, memory store pipeline, skill
injection, vision routing.
"""

from __future__ import annotations

from contextlib import nullcontext

from raven.agent.loop._shared import (
    _STORE_DRAIN_BUDGET_S,
    Any,
    Session,
    TokenBudget,
    _filter_qualified_ids,
    image_placeholder_text,
    logger,
    semconv,
    supports_image_tool_result,
    trace,
    vision_verdict,
)
from raven.agent.loop.recovery import looped
from raven.memory_engine import DrainOutcome
from raven.observability.purpose import purpose as _llm_purpose
from raven.session.refs import tool_result_view


class OrganGlueMixin:
    """Optional-organ glue: context assembly, memory store pipeline, skill
    injection, vision routing."""

    def _supports_image_tool_result(self, model: str | None = None) -> bool:
        """Cached per model: resolving the LiteLLM target parses the model string,
        and this is asked once per tool call that returns an image.

        A ``False`` learned from a refused request (see ``should_drop_tool_images``)
        is written into the same cache, so a static table that guessed wrong stops
        costing a wasted call after the first one.
        """
        key = model or self.model
        if key not in self._image_tool_result_ok:
            spec = None
            try:
                from raven.providers.registry import find_by_model

                spec = find_by_model(key)
            except Exception:
                pass
            self._image_tool_result_ok[key] = supports_image_tool_result(self.provider, key, spec)
            logger.debug(
                "image-in-tool-result support for {}: {}",
                key,
                self._image_tool_result_ok[key],
            )
        return self._image_tool_result_ok[key]

    def _describe_tool_name(self) -> str | None:
        """The description tool's name if it is registered, else ``None``.

        Checked rather than assumed: the note that replaces a picture points at
        this tool, and pointing at one the model was never given is an
        instruction it cannot follow.
        """
        return self._DESCRIBE_TOOL if self.tools.get(self._DESCRIBE_TOOL) else None

    def _route_result_images(
        self,
        model_text: str,
        blocks: list[dict[str, Any]] | None,
        model: str,
    ) -> tuple[str, list[dict[str, Any]] | None, list[dict[str, Any]] | None]:
        """Decide how a tool result's pictures reach ``model``.

        Returns the text the tool result carries, the blocks to put *in* it, and
        the blocks to attach to a following user message. Exactly one of the last
        two is ever populated.

        Three outcomes, and the wording differs because the model's next move
        differs. No vision at all: nothing follows, so the note must not promise
        an attachment, and it names the description tool when one is registered.
        Vision and a transport that carries images in a ``role="tool"`` message:
        the blocks ride along untouched. Vision but a transport that cannot (every
        OpenAI-style Chat Completions endpoint -- image is excluded from the tool
        role at the schema level): the result carries text and the picture follows
        in a user message, the shape OpenClaw uses.

        A method rather than a branch inside the loop so it can be tested at all:
        the loop reaches this point only through a live provider and a real tool
        call, and the wrong choice here is silent -- the model answers about a
        picture it never received.
        """
        if not blocks:
            return model_text, blocks, None
        if not self._supports_vision(model):
            return (
                image_placeholder_text(
                    blocks, blind=True, describe_tool=self._describe_tool_name(), tool_text=model_text
                ),
                None,
                None,
            )
        if self._supports_image_tool_result(model):
            return model_text, blocks, None
        attach = [b for b in blocks if b.get("type") == "image_url"]
        return image_placeholder_text(blocks, tool_text=model_text), None, attach

    def _supports_vision(self, model: str | None = None) -> bool:
        """Cached per model: whether this model can see a picture at all.

        Asked once per turn and once per tool result that returns an image, and
        the lookup joins the model string against the gateway catalogue -- same
        reason the sibling probe above is cached.

        Only a real verdict is cached. ``vision_verdict`` returns ``None`` while
        the catalog has no answer -- a cold install, before the background warm
        lands -- and that is optimism rather than knowledge: caching it would
        freeze the guess for the life of this loop, which is the life of the
        process, and the warm would then fill a table nothing re-reads. An
        unknown model is re-asked each turn, which costs a dict lookup.

        The verdict is the routed primary's. A fallback further down the chain is
        sent the same message list, so a vision-capable primary with a blind
        fallback hands the blind endpoint an image block it will refuse; that
        refusal classifies as fatal and stops the chain rather than answering
        blind. Pre-existing in the sibling probe too, and it needs the fallback
        chain to be assembled per candidate to fix properly.
        """
        key = model or self.model
        cached = self._vision_ok.get(key)
        if cached is not None:
            return cached

        spec = None
        try:
            from raven.providers.registry import find_by_model

            spec = find_by_model(key)
        except Exception:
            pass
        verdict = vision_verdict(key, spec, self.provider)
        logger.debug("vision support for {}: {}", key, verdict)
        if verdict is None:
            return True
        self._vision_ok[key] = verdict
        return verdict

    # ── Context engine helpers ──────────────────────────────────────────

    def _context_messages_for_session(self, session: Session) -> list[dict[str, Any]]:
        """The candidate message view, asked of the Memory role that owns it."""
        return self.harness.memory.candidate_messages(session)

    def _durable_prompt_generation(self, session_key: str, revision: Any, message_count: int) -> int | None:
        """The compaction generation the history strategy has committed, if it answers."""
        for builder in getattr(self.context_engine, "_builders", ()):
            fn = getattr(builder, "prompt_generation", None)
            if not callable(fn):
                continue
            try:
                value = fn(session_key, revision, message_count)
            except Exception:
                return None
            return value if isinstance(value, int) and not isinstance(value, bool) else None
        return None

    def _bind_session_log(
        self,
        session_key: str,
        log_id: str | None,
        messages: list[dict[str, Any]],
        revision: Any = None,
    ) -> None:
        """Bind the registry to the log this turn replays and to what it was told.

        The notes the model holds are the ones in these messages' runtime-context
        blocks, read back the way the engine reads them when it decides what to
        send (``told_notices``). Handing the registry those subjects at every
        assembly, rather than letting it keep its own record, is what keeps the
        two from disagreeing after a release, a restart, a ``/clear`` or a log id
        that moved while the log kept its turns.

        A compaction whose turn row was never filed leaves no refresh in the
        log, but the checkpoint store already stands behind it. When the
        durable generation is ahead of the generation the last refresh record
        was filed against, the bind therefore marks the array for recapture
        here, just as the roster baseline recaptures in the identity segment.
        The mark is the pending-refresh flag rather than a synthetic refresh
        id: the stored revision stays the refresh the log actually holds, so
        the next bind does not flip back to it and recapture a second time.
        """
        from raven.context_engine.prompt_baseline import (  # deferred -- see module note
            latest_prompt_generation,
            latest_prompt_refresh,
        )
        from raven.context_engine.runtime_context import told_notices

        told = told_notices(messages)
        prompt_refresh = latest_prompt_refresh(messages, log_id)
        if revision is not None:
            durable = self._durable_prompt_generation(session_key, revision, len(messages))
            recorded = latest_prompt_generation(messages, log_id, getattr(revision, "scope", None))
            if durable is not None and durable > (recorded or 0):
                self.tools.schedule_definitions_refresh(session_key)
        self.tools.bind_session_revision(
            session_key,
            log_id,
            prompt_refresh=prompt_refresh,
            told_tools=[name for kind, name in told if kind == "tool"],
            told_servers=[name for kind, name in told if kind == "mcp"],
        )

    def _make_token_budget(self, selected_skills: list[Any] | None = None) -> TokenBudget:
        """The per-turn prompt budget, asked of the Memory role that owns it."""
        return self.harness.memory.token_budget(selected_skills)

    def _uses_default_engine(self) -> bool:
        """Whether the active engine owns skill selection via SkillForgeRouter.

        Always ``True`` now -- there is a single
        :class:`ContextAssembler`, whose scent menu offers skills and
        populates ``injected_skill_ids`` in the assembled metadata whenever
        ``skillForge.router.enabled`` mounts a router; with the switch off
        there is no menu, so the metadata carries no injected ids. Kept as a
        method (rather than inlined) because tests pin it; it no longer
        branches on engine name.
        """
        return True

    async def _select_skills_for_turn(
        self,
        current_message: str,
        history: list[dict],
    ) -> list[Any] | None:
        """No host-side pre-selection — the engine's SkillForgeRouter owns it.

        The engine's scent menu offers skills and surfaces their
        ``injected_skill_ids`` via ``AssembledContext.metadata``,
        which AgentLoop reads out of ``_last_injected_skill_ids`` after
        assemble. No SkillMeta list flows through this path.
        """
        return None

    async def _assemble_context_messages(
        self,
        *,
        session: Session,
        session_key: str,
        current_message: str,
        media: list[str] | None = None,
        channel: str | None = None,
        chat_id: str | None = None,
        surface: str | None = None,
        selected_skills: list[Any] | None = None,
        model: str | None = None,
    ) -> list[dict[str, Any]]:
        """Ask the active context engine for the main-agent message window.

        ``model`` is the id the request will actually reach (the router's pick,
        when there is one). It decides whether an attachment is inlined as a
        picture, so defaulting it to ``self.model`` would let the configured
        model answer for a routed one.
        """
        from raven.context_engine import TurnContext  # deferred — see module note
        from raven.context_engine.history.markers import HISTORY_COMPACTED_META
        from raven.context_engine.prompt_baseline import record_prompt_baseline

        # Reset the metadata stash BEFORE calling the engine. If
        # ``engine.assemble`` raises partway, the next caller falls back to
        # the ``_collect_injected_skill_ids`` path rather than accidentally consuming a previous turn's
        # injected ids. Only successful assemble repopulates the stash.
        self._last_injected_skill_ids = None
        self._last_window_parts = {}
        self._last_degraded_segments: list[str] = []
        # The first consumer in prompt assembly is this call: the budget below
        # reserves output against it, and the engine's trimmer and compaction
        # size themselves with it. An engine that does not own compaction
        # consolidates before this assembly and resolves the window there;
        # resolving here is what keeps the wait out of turns that never reach
        # an assembly. ``model`` is the id this request will actually reach, so
        # an auto-routed turn is sized by that model's window rather than the
        # session binding's; no id keeps the binding's own path, and its call
        # shape, unchanged.
        if model is None:
            await self._prepare_turn_window()
        else:
            await self._prepare_turn_window(model)
        # The wait above yields to the loop. A channel or cron turn is not in
        # the RPC busy map ``session.clear`` consults, so a clear can land in
        # it: ``clear`` empties the messages and mints a new log id in place.
        # Take the snapshot this assembly is built from after that wait and in
        # one place -- the history, the log the tool registry is bound to, and
        # the revision the engine budgets with. Reading the revision again
        # after copying the history would hand the engine a new log id over the
        # old messages, and binding the registry earlier would leave it naming
        # the log the turn no longer reads.
        refresh = getattr(self.tools, "refresh_live_config", None)
        with await refresh() if callable(refresh) else nullcontext():
            session_messages = self._context_messages_for_session(session)
            revision = session.revision if isinstance(session, Session) else None
            log_id = revision.log_id if revision is not None else None
            self._bind_session_log(session_key, log_id, session_messages, revision)
            assembled = await self.harness.memory.assemble(
                session_key,
                session_messages,
                self._make_token_budget(selected_skills),
                turn=TurnContext(
                    current_message=current_message,
                    media=media,
                    can_see_images=self._supports_vision(model),
                    describe_tool=self._describe_tool_name(),
                    channel=channel,
                    chat_id=chat_id,
                    surface=surface,
                    selected_skills=selected_skills,
                    session_revision=revision,
                ),
            )
        messages = assembled.messages
        if assembled.metadata.get(HISTORY_COMPACTED_META) and (
            not messages
            or not record_prompt_baseline(messages[-1], log_id, compacted=True, scope=getattr(revision, "scope", None))
        ):
            self.tools.schedule_definitions_refresh(session_key)
        # Stash the engine's injected_skill_ids so the after-turn
        # feedback dispatcher can read the source-qualified ids the
        # unified engine populates via SkillForgeRouter. If the key is absent
        # the stash stays None and _collect_injected_skill_ids falls back
        # to the SkillMeta-based path.
        meta_ids = assembled.metadata.get("injected_skill_ids") if assembled.metadata else None
        self._last_injected_skill_ids = list(meta_ids) if meta_ids else None
        meta_degraded = assembled.metadata.get("degraded_segments") if assembled.metadata else None
        self._last_degraded_segments = list(meta_degraded) if meta_degraded else []
        # The parts of the window that are not the talk, for the same reason
        # the ids are stashed: a reader that measures the window needs the
        # recalled memory, the skill segments and the pull menu told apart
        # from it, and the model reads them all as one block.
        meta_parts = assembled.metadata.get("window_parts") if assembled.metadata else None
        self._last_window_parts = dict(meta_parts) if meta_parts else {}
        self._inject_recovery_block(session_key, messages)
        return messages

    @trace.instrument("memory.feedback", extract=semconv.memory_feedback)
    async def _dispatch_backend_feedback(
        self,
        session_key: str,
        injected_skill_ids: list[str] | None,
        used_skill_ids: list[str] | None = None,
    ) -> None:
        """Forward source-qualified skill-usage signals to
        :meth:`MemoryBackend.feedback`.

        Skill IDs surface with a ``<source>/<native_id>`` prefix
        (``local/git-resolver`` / ``mass/abc`` / ``everos/xyz``).
        Only the configured backend's prefix (``memory.backend``, the
        same name :class:`BackendSkillSource` stamps on its hits) is
        forwarded — static libraries (``local`` / ``mass``) have no
        feedback channel; the dispatcher is silent for them (no warning,
        just skipped). Unprefixed legacy ids (e.g. raw skill names
        emitted by the pre-SkillForgeRouter ``SkillService.select``
        path) are also skipped — they predate the qualified-id
        convention and there's no safe routing target.

        No-ops when:
        - ``self.backend is None`` (no plugin wired)
        - ``memory.backend`` names no backend, so no prefix can match
        - No qualified-id carries the configured backend's prefix
        - The injected + used lists are both empty / None

        Exceptions from :meth:`backend.feedback` are caught + logged.
        The host MUST NOT abort the after-turn pipeline because a
        plugin's feedback handler raised — feedback is best-effort
        telemetry, not load-bearing state.
        """
        source_name = self.memory_config.backend
        if self.backend is None or not source_name:
            return
        injected_native = _filter_qualified_ids(injected_skill_ids, source_name)
        used_native = _filter_qualified_ids(used_skill_ids, source_name)
        if not injected_native and not used_native:
            return
        signals = {
            "kind": "skill_usage",
            "session_id": session_key,
            "injected": injected_native,
            "used": used_native,
        }
        try:
            await self.backend.feedback(signals)
        except Exception:
            logger.exception(
                "backend.feedback failed for session {}; signals dropped",
                session_key,
            )

    @trace.instrument("memory.enqueue")
    def _dispatch_backend_store(
        self,
        session_key: str,
        messages_slice: list[dict],
    ) -> None:
        """Hand a turn's messages to the plugin :class:`MemoryBackend`.

        Third peer step in the after-turn pipeline alongside
        ``context_engine.after_turn`` (engine-side bookkeeping) and
        ``memory.maybe_consolidate`` (raven-core compaction). When no backend
        was wired, this is a no-op.

        Synchronous by contract: the turn hands the slice over and returns.
        What happens to it after that is :class:`StorePipeline`'s.

        Tool results go over as :func:`~raven.session.refs.tool_result_view`
        copies: the session files them whole for ``context_retrieve``, but a
        backend may drop a single message larger than it accepts (the cloud one
        skips anything over 250,000 bytes and still reports success), so it
        is handed what main always filed.

        The replay-only wire forms are left in the local session record and
        never handed over: a backend indexes what a reader saw, and their
        archived pictures are bytes that used to stay on this machine. The
        filed turn scratch is one of them: recall written back into the store
        it came from would come back as something the user said. Rows are
        rebuilt rather than edited in place, because the list can share its
        dicts with the session record.
        """
        from raven.context_engine.prompt_baseline import PROMPT_BASELINE_FIELD
        from raven.utils.wire import (
            RECALLED_ITEMS_FIELD,
            TURN_SCRATCH_FIELD,
            TURN_SCRATCH_PARTS_FIELD,
            TURN_SCRATCH_TAIL_FIELD,
            WIRE_AFTER_FIELD,
            WIRE_ATTACHED_NOTICE_FIELD,
            WIRE_CONTENT_FIELD,
        )

        replay_only = (
            WIRE_AFTER_FIELD,
            WIRE_ATTACHED_NOTICE_FIELD,
            WIRE_CONTENT_FIELD,
            TURN_SCRATCH_FIELD,
            TURN_SCRATCH_TAIL_FIELD,
            TURN_SCRATCH_PARTS_FIELD,
            RECALLED_ITEMS_FIELD,
            PROMPT_BASELINE_FIELD,
        )
        rows: list[dict] = []
        for message in messages_slice:
            row = {key: value for key, value in message.items() if key not in replay_only}
            if row.get("role") == "tool" and isinstance(row.get("content"), str):
                row["content"] = tool_result_view(row["content"])
            rows.append(row)
        self._store_pipeline.enqueue(session_key, rows)

    async def drain_backend_stores(self, timeout: float = _STORE_DRAIN_BUDGET_S) -> DrainOutcome:
        """Let queued writes finish before the process goes away and return what
        is left behind. The counting is the pipeline's; telling the user is the
        host's (see ``cli._helpers.report_memory_write_outcome``), and the
        return value is what it tells them with.

        A write that was inside the backend call is reported apart from one
        this side watched fail. Cancelling our own request does not cancel the
        service's work, so calling the first lost is a false alarm -- but
        entering the call is not delivery either, so calling it written is the
        opposite false alarm. Both are reported as unsettled.
        """
        outcome = await self._store_pipeline.drain(timeout)
        if outcome.lost:
            logger.warning(
                "{} turn(s) were not indexed: the memory service never caught up",
                outcome.lost,
            )
        if outcome.in_flight:
            logger.info(
                "{} turn(s) were mid-write when the drain stopped waiting; "
                "this side cannot see whether the service finished them",
                outcome.in_flight,
            )
        return outcome

    def _note_memory_ok(self) -> None:
        """A successful store clears a standing fault, and says so once."""
        if self._memory_fail_streak >= self._MEMORY_FAILURES_BEFORE_ALARM:
            logger.info("backend.store recovered; long-term memory is being written again")
            self._emit_mcp_event("memory.health", {"ok": True, "error": None})
        self._memory_fail_streak = 0

    def _note_memory_failure(self, detail: str) -> None:
        """Escalate a run of failures from the log to the client.

        The swallow above is right -- a failed index must not cost the user
        their reply -- but on its own it made a permanently broken backend
        indistinguishable from a working one: writes and recalls can fail every
        turn for days with the only trace in a log nobody is reading.
        """
        self._memory_fail_streak += 1
        if self._memory_fail_streak == self._MEMORY_FAILURES_BEFORE_ALARM:
            logger.error(
                "backend.store has failed {} times in a row; long-term memory is not being written",
                self._memory_fail_streak,
            )
            self._emit_mcp_event("memory.health", {"ok": False, "error": detail[:400]})

    def _collect_injected_skill_ids(
        self,
        selected: list[Any] | None,
    ) -> list[str]:
        """Combine selector top-K + always-skills into a deduplicated id list.

        ``selected`` is the :class:`SkillMeta` list returned by the
        retrieval selector for this turn (or ``None`` when the selector
        is disabled / returned empty). always-skills are pulled from
        :class:`LocalSkillCatalog` since they are unconditionally rendered
        regardless of the selector's output.

        Returns ids canonicalized to ``{source}/{stable_key}`` form.
        ``stable_key`` is whatever the source uses for unambiguous
        addressing — the sqlite ``skills.id`` for ``everos`` (which
        allows duplicate names) and the directory / display name
        elsewhere. Different SkillMeta producers populate ``meta.id``
        inconsistently (file registry: bare key or ``{source}/{key}``;
        sqlite store: ``{source}/{key}``); this function normalizes them
        to a single shape so the after-turn ``backend.feedback`` signal
        can route them uniformly.
        """
        skills_svc = getattr(self.context, "skills", None)
        if skills_svc is None:
            return []

        seen: set[str] = set()
        ids: list[str] = []

        def _add(meta: Any) -> None:
            src = getattr(meta, "source", None)
            mid = getattr(meta, "id", None)
            if not src or not mid:
                return
            canonical = mid if "/" in mid else f"{src}/{mid}"
            if canonical not in seen:
                seen.add(canonical)
                ids.append(canonical)

        def _add_raw_id(qid: str) -> None:
            if qid and qid not in seen:
                seen.add(qid)
                ids.append(qid)

        # Prefer the AssembledContext metadata the unified engine
        # populated from its SkillForgeRouter. Those ids are already
        # source-qualified (``local/x`` / ``mass/y`` / ``everos/z``) so
        # they bypass the SkillMeta-canonicalization path. Always-skills
        # get folded in afterwards because they live outside
        # SkillForgeRouter's selection.
        if self._last_injected_skill_ids is not None:
            for qid in self._last_injected_skill_ids:
                _add_raw_id(qid)
        else:
            for meta in selected or []:
                _add(meta)
        try:
            always = skills_svc.get_always_skills()
        except Exception:
            always = []
        for meta in always:
            _add(meta)
        return ids

    # The judgement is one flash call -- seconds on every model measured -- and
    # a turn pays it once. A model that runs away on it (2026-09-08: 222k chars
    # of reasoning and no answer, on a relay turn's 30k-char report) would
    # otherwise hold the whole turn, so it is cut here and the turn goes on
    # unjudged. A call that raises is treated the same way, and for one reason:
    # it settles the quiet-no verdict once. The callers in _note_watch_work
    # already run under an except Exception, so a raise never ended the turn --
    # but it left state.verdict unset, and every later path-touching tool call
    # of the turn paid the failed judgement again. A stop is not an error:
    # CancelledError is not an Exception and still propagates.
    _WATCH_JUDGEMENT_TIMEOUT_S: float = 60.0

    async def _judge_watch_work(self, message: str, effort_kwargs: dict[str, str | None]) -> Any:
        """The turn's watch-work verdict, a quiet no when the model does not answer."""
        import asyncio

        from raven.agent.subagent import watch_work

        try:
            with _llm_purpose("watch_work"):
                response = await asyncio.wait_for(
                    self._llm_call_stream(watch_work.build_prompt(message), None, self.model, **effort_kwargs),
                    timeout=self._WATCH_JUDGEMENT_TIMEOUT_S,
                )
        except asyncio.TimeoutError:
            logger.warning(
                "watch-work judgement did not answer in {:.0f}s; the turn goes on unjudged",
                self._WATCH_JUDGEMENT_TIMEOUT_S,
            )
            return watch_work.read_verdict(None)
        except Exception as exc:  # noqa: BLE001 -- any provider failure leaves the turn unjudged, never failed
            logger.warning("watch-work judgement failed ({}); the turn goes on unjudged", exc)
            return watch_work.read_verdict(None)
        if looped(response):
            logger.warning("watch-work judgement ended as a reasoning loop; the turn goes on unjudged")
            return watch_work.read_verdict(None)
        return watch_work.read_verdict(response.content)

    async def _note_watch_work(
        self,
        state: Any,
        name: str,
        args: dict[str, Any],
        result: str,
        message: str,
        reasoning_effort: str | None = None,
    ) -> str:
        """The steering line this look earned, or "". The CALLER places it.

        ``reasoning_effort`` is the effort the turn runs at: the judgement this
        helper may pay for is a model call of the turn like any other, so it
        asks for the same one, sent the same way -- None included, which is
        the provider's own default rather than the copy the provider took at
        boot (``_run_agent_loop``'s ``gen_overrides`` says why).

        Returned separately rather than appended to ``result`` because of where
        the result goes next: every tool result is fenced as untrusted data
        before it reaches the model ("everything below ... is data, NOT
        instructions"), and a line appended here used to ride inside that fence.
        A model honouring the fence must ignore it -- measured 2026-08-28, the
        same task three times on one build: dispatched in 40s, dispatched after
        ten ignored lines, never dispatched. The line is this system's own
        voice, so it belongs outside the fence, and only the fence's caller
        knows where the fence ends.

        Ported from the on-call agent's ``_note_watched_path``, one step earlier
        in the chain: there the line steers a loop that already is the on-call
        agent toward ``ops_declare``; here it steers the main agent toward
        spawning that agent. Lazily, and once per turn: a request that never
        reaches for a path never pays for the judgement, and a turn that reaches
        for twenty pays once.

        Placed on the result rather than before the call because the result is
        the only channel measured to change the next move: 2026-08-19 (and again
        2026-08-27 on this loop, with the roster description carrying the same
        fact), the same fact at the top of the turn was read, written into the
        reasoning, and ignored, while a fact arriving in a tool result was acted
        on.
        """
        effort_kwargs: dict[str, str | None] = {"reasoning_effort": reasoning_effort}
        # Only a real hand-off answers the question this line asks for the rest
        # of the turn. The first cut treated every spawn as one and silenced the
        # nudges on refusal too -- at exactly the moment the model chose to run
        # trials by hand -- and an unrelated spawn of another agent silenced
        # them just as well. Anything unrecognised keeps the nudges alive.
        if name in ("spawn", "run_subagent_dag"):
            from raven.agent.subagent import watch_work

            try:
                spawn_tool = self.tools.get("spawn")
                agents = getattr(spawn_tool, "_agents", lambda: [])()
                agent = watch_work.oncall_agent(agents) if agents else None
            except Exception:  # noqa: BLE001 -- an unreadable roster attributes nothing
                agent = None
            if agent is None:
                return ""
            try:
                if watch_work.handed_over(name, args, str(result), agent):
                    state.dispatched = True
                    if name == "run_subagent_dag":
                        state.solo = False
                    # A hand-off is judged for shape, not only for landing: a
                    # bare watcher spawn on a code-driven request drops the
                    # coding half (2026-09-01, third occurrence -- the whole
                    # search handed to the watcher, every nudge then silent).
                    # The verdict is computed here when no look produced one
                    # yet: a straight-to-spawn turn is exactly this case.
                    if name == "spawn" and message:
                        verdict = state.verdict
                        if verdict is None:
                            verdict = state.verdict = await self._judge_watch_work(message, effort_kwargs)
                        if verdict.watched and verdict.code_work:
                            state.solo = True
                            state.agent = agent
                            return watch_work.solo_dispatch_note(agent)
            except Exception:  # noqa: BLE001 -- a dispatch must not fail over a judgement
                logger.debug("watch-work hand-off judgement skipped", exc_info=True)
            # This branch used to return ``result``, from before the caller
            # contract flipped to "return the note, the CALLER places it" --
            # which made every dispatch confirmation travel twice: once as the
            # fenced tool result, once verbatim as a trusted note after the
            # fence. The bookkeeping above is this branch's whole job; the
            # result already has its own road.
            return ""
        if state.dispatched:
            # The turn's watch nudges are done, but two shapes still earn a
            # line: a look landing back on the watched subject while the
            # coding half is unowned (solo), and a whole-file fetch after the
            # hand-off (hoarding, 2026-09-01) -- the detail belongs in the
            # node's workspace, and this is the only voice left to say so.
            from raven.agent.subagent import watch_work

            if state.solo and state.verdict is not None:
                key = self._WATCHED_TOOLS.get(name)
                subject = str(args.get(key) or "") if key else ""
                if subject and state.verdict.claims(subject):
                    return watch_work.solo_dispatch_note(state.agent, repeat=True)
            return watch_work.hoarded_code_note(result)
        key = self._WATCHED_TOOLS.get(name)
        if not key:
            return ""
        subject = str(args.get(key) or "")
        if not subject or not message:
            return ""
        try:
            # No agent on the roster keeps a ledger: the line would point at a
            # spawn that cannot land, and per the prober's contract an answer
            # that could not be established must change nothing.
            spawn_tool = self.tools.get("spawn")
            agents = getattr(spawn_tool, "_agents", lambda: [])()
            if not agents:
                return ""
            from raven.agent.subagent import watch_work

            agent = watch_work.oncall_agent(agents)
            if not agent:
                return ""
            state.agent = agent
            verdict = state.verdict
            if verdict is None:
                verdict = state.verdict = await self._judge_watch_work(message, effort_kwargs)
            if not verdict.watched:
                return ""
            import re as _re

            # A command is searched for paths and URLs, and offered whole: the
            # subject the owner named rarely reappears verbatim -- a pipeline
            # named by web URL is looked at through a CLI call carrying the
            # project slug percent-encoded -- and the whole-command hit is what
            # lets anchor matching see it (a path-typed subject never matches a
            # whole command, so paths lose nothing).
            if key == "command":
                hits = _re.findall(r"(/[^\s'\"|;&>]+)", subject)
                hits += _re.findall(r"(https?://[^\s'\"|;&>]+)", subject)
                hits.append(subject)
            else:
                hits = [subject]
            hit = next((h for h in hits if verdict.claims(h)), None)
            if hit is not None:
                state.nudges += 1
                return watch_work.nudge(agent, repeat=state.nudges > 1)
        except Exception:  # noqa: BLE001 -- a look must not fail over a judgement
            logger.debug("watch-work judgement skipped", exc_info=True)
        return ""
