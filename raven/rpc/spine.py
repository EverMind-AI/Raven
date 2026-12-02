"""Spine wiring for the RPC turn path: the runner (a RpcTurnRunner driving
the agent loop's native run_turn with stream=True), the outlet that maps each
spine event to its wire event (token.delta / thinking.delta / tool.*), and the
sink that fires ``message.complete`` / ``error`` after the render barrier.

A client runs turns through spine (submit -> lane -> run_turn -> hub -> outlet).
All of token/reasoning/tool/Text flow through the hub to the RpcOutlet, so they
share one per-outlet FIFO. spine never imports rpc; rpc imports spine.

Why ``message.complete`` is fired from the sink (not from a stream-close): it is
an unconditional per-turn signal — the front-end clears its turn slot on it, so a
turn that streams nothing (empty reply, tool-only) must still emit it or the UI
wedges. The completion names the turn that ended, taken from the event: a turn the
runtime submits onto a busy lane must not be reported under the id of the client
turn queued behind it. The sink awaits ``wait_idle`` first so it lands after the
turn's last ``token.delta``; an empty turn never built a queue, so the barrier
returns at once. This is the REPL's ``result() -> wait_idle`` render barrier moved
into the sink.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from raven.agent.spine_runner import AgentTurnRunner
from raven.agent.tools.message import MessageTool
from raven.contracts.asking import ApprovalResponder, CredentialAsker, SupportsDirectAsk
from raven.permissions import start_permission_turn
from raven.providers.base import parse_llm_error
from raven.providers.error_hints import provider_error_hint
from raven.rpc.subscriptions import SubscriptionEmitter
from raven.spine import (
    TRANSIENT_NOTICE_KINDS,
    Deliverable,
    EpisodeStart,
    MediaOut,
    Notice,
    NoticeKind,
    Origin,
    OriginPools,
    Reasoning,
    Scheduler,
    Text,
    ToolEvent,
    ToolPhase,
    TurnEnded,
    TurnFailed,
    TurnOutcome,
    TurnRequest,
    TurnStarted,
    conversation_id,
    direct_lane,
    session_key_for,
)
from raven.spine.delivery import Capabilities, DeliveryHub
from raven.spine.events import TurnEvent
from raven.spine.runner import Drain, Emit
from raven.spine.turn import session_of

_TURN_FAILED_CODE = -32099


def _turn_failure_hint(error: str) -> str:
    """What a reader of a failed turn can do about it, when the failure has a
    category.

    A crash carries none, and gets no advice rather than a guess. The wording is
    the TUI's: the `/model` picker, where the provider's key can be set, or a
    saved one replaced after the provider is disconnected -- not a terminal
    where a command can be run.
    """
    parsed = parse_llm_error(error)
    if parsed is None:
        return ""
    category, provider, _detail = parsed
    return provider_error_hint(category, provider, surface="tui")


# ``run_subagent_dag`` progress event -> wire event. A name missing from this map
# is dropped rather than forwarded: the same sink shape serves the page,
# which is free to grow events this protocol has no variant for.
_DAG_WIRE_EVENT = {
    "dag_run_started": "dag.run_started",
    "dag_node_updated": "dag.node_updated",
    "dag_run_replanned": "dag.run_replanned",
    "dag_node_stalled": "dag.node_stalled",
    "dag_run_completed": "dag.run_completed",
}


def _present(source: dict, keys: tuple[str, ...]) -> dict:
    """The given keys that carry a value, so no wire payload ships a null for an
    optional field the client types as absent."""
    return {key: source[key] for key in keys if source.get(key) is not None}


def _present_exact(source: dict, keys: tuple[str, ...]) -> dict:
    """The given keys the source set at all, null included.

    For the fields whose presence is the message: a reassigned node's
    ``instance`` is null when its current attempt keeps no session, and dropping
    that for looking empty would leave a client showing a handle the node left.
    """
    return {key: source[key] for key in keys if key in source}


def _dag_payload(name: str, payload: dict) -> dict:
    """One progress event's wire payload."""
    common = {"run_id": payload.get("run_id"), **_present(payload, ("tool_call_id",))}
    if name == "dag_run_started":
        nodes = [
            {
                "id": node.get("id"),
                "subagent": node.get("subagent"),
                "depends_on": list(node.get("depends_on") or []),
                **_present(node, ("instance", "node_summary", "routes", "select", "when")),
            }
            for node in payload.get("nodes") or []
        ]
        # The line the whole graph was dispatched with. Dropped here until now,
        # which left the sheet above the composer titled by the generic word on
        # every live run -- and correctly titled only after a reload, because
        # `dag.get` carries it and this event did not.
        return {**common, **_present(payload, ("task_summary",)), "nodes": nodes}
    if name == "dag_node_updated":
        return {
            **common,
            "node": payload.get("node"),
            "status": payload.get("status"),
            **_present(payload, ("started_at", "ended_at", "reason", "selected_routes", "route_evidence")),
            # Who runs the node now, and every agent that tried it. The runner
            # sets these only once the node has been reassigned, so no frame of
            # an ordinary run grows a key.
            **_present_exact(payload, ("subagent", "instance", "instance_auto", "attempt_agents")),
        }
    if name == "dag_run_replanned":
        return {
            **common,
            "replan_run_id": payload.get("replan_run_id"),
            "from_node": payload.get("from_node"),
            "reason": payload.get("reason"),
            **_present(payload, ("carried",)),
        }
    if name == "dag_node_stalled":
        # Information, not a node status: the node stays `running` and no
        # `dag.node_updated` accompanies this. The notice also announces, but
        # this frame is what the panel hears while the run is still going.
        return {**common, "node": payload.get("node"), "quiet_ms": int(payload.get("quiet_ms") or 0)}
    # dag_run_completed. ``terminal_outputs`` is deliberately dropped: every sink
    # node's full text is already in the tool result, and repeating it here would
    # put an unbounded blob on a progress frame.
    #
    # The ``or []`` on ``files`` is load-bearing, not defensive: a run that ends
    # without a manifest -- collapsed or stopped -- carries no ``files`` key at
    # all, and the consumer maps over this field unguarded (``fromCompletion``,
    # ui-tui/src/domain/dagRun.ts). Coercing here is what turns that ending into
    # a closed graph rather than a crash, so the field must always be sent.
    manifest = payload.get("manifest") or {}
    files = [
        {
            "node": entry.get("node"),
            "status": entry.get("status"),
            **_present(entry, ("output_file", "error", "reason", "selected_routes", "route_evidence", "carried_into")),
            # The runner stamps the agent, handle and flag on every file; only a
            # node it reassigned has more to say than its own start frame did,
            # and only that one is allowed to grow the payload.
            **(
                _present_exact(entry, ("subagent", "instance", "instance_auto", "attempt_agents"))
                if "attempt_agents" in entry
                else {}
            ),
        }
        for entry in manifest.get("files") or []
    ]
    return {**common, "dir": manifest.get("dir", ""), "summary": manifest.get("summary") or {}, "files": files}


def make_dag_progress_sink(emitter: SubscriptionEmitter) -> Callable[[str, str, dict], Awaitable[None]]:
    """Map the DAG tool's progress events onto the TUI wire protocol.

    The tool publishes these on its own channel rather than through the delivery
    hub, so they never reach :class:`RpcOutlet` -- without this the TUI has no
    view of a fan-out at all, and its tool result is clamped to 200 chars.
    """

    async def _sink(conversation: str, name: str, payload: dict) -> None:
        wire = _DAG_WIRE_EVENT.get(name)
        if wire is None:
            return
        await emitter.emit(conversation, {"type": wire, "payload": _dag_payload(name, payload)})

    return _sink


class RpcTurnRunner(AgentTurnRunner):
    """Runs a TUI turn through the agent loop's native run_turn (stream=True), so
    token/reasoning/tool/Text all flow through the hub to the RpcOutlet (one
    per-outlet FIFO — no dual path). Two TUI-specific bits the generic runner
    does not carry:

    - it passes its own ``usage_sink`` so the sink can attach the full usage
      (cost / context, richer than the three-field TurnOutcome.usage) to
      ``message.complete``; the rich usage stays TUI-internal, off the wire;
    - it fires the synthetic tool.complete when the turn replied via the
      message tool (the loop's general tool path skips the message tool), so the
      UI records that the agent acted.

    ``live_usages`` holds each streamed turn's usage sink under its turn id from
    the moment the turn starts until the sink sees it end. A turn that ends
    without an answer reports what it measured from there: a failed one on its
    ``error`` event, a stopped one on the error ``turn.cancel`` sends while it
    unwinds. Keyed by turn rather than by lane, because a queued turn shares
    its lane with the turn that is running.

    It sits beside ``usages``, the per-lane copy an answered turn's
    ``message.complete`` reads. Both hold the loop's usage sink, whose window
    reading moves only on a call that read one -- the terms the turn's stored
    reading moves on -- so either end reports the reading its record keeps.
    ``reported_usage`` adds one rule for an error: a turn that read no window
    sends no usage.
    """

    def __init__(
        self,
        agent_loop: Any,
        emitter: SubscriptionEmitter,
        usages: dict[str, dict[str, Any]],
        readback_texts: dict[str, str],
        approval_responder: ApprovalResponder | None = None,
        credential_asker: CredentialAsker | None = None,
        live_usages: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(agent_loop, stream=True)
        self._emitter = emitter
        self._usages = usages
        self._readback_texts = readback_texts
        self._approval_responder = approval_responder
        self._credential_asker = credential_asker
        self._live_usages = live_usages if live_usages is not None else {}

    async def run(self, req: TurnRequest, emit: Emit, drain: Drain) -> TurnOutcome:
        cid = conversation_id(req)
        tools = getattr(self._loop, "tools", None)

        # One gate for approval and ask, rebound per turn inside its task: a USER
        # turn always, a SUBAGENT relay when a surface watches the conversation,
        # any other origin never. Split, a person could pick "continue" and watch
        # the tool that continues be refused as unattended.
        watched = req.origin is Origin.USER or (req.origin is Origin.SUBAGENT and self._emitter.has_subscribers(cid))

        async def _on_review(phase: str, tool_name: str) -> None:
            # The smart-mode reviewer runs inside the tool dispatch, so without
            # this the surface shows an unexplained pause on the running tool.
            await self._emitter.emit(cid, {"type": "permission.review", "payload": {"phase": phase, "tool": tool_name}})

        start_permission_turn(
            self._approval_responder if watched else None,
            conversation_id=cid,
            # A direct chat answers to the permission state of the
            # conversation its lane belongs to, and this entrance
            # knows the turn is direct (see ``PermissionTurn.session``).
            session=session_key_for(req) if req.direct_target else "",
            turn_id=req.turn_id or "",
            on_review=_on_review if watched else None,
            # A direct chat is a person's turn answered by a named instance, and
            # the instance's tools are the ones that will ask -- so the prompt
            # names it, not the main agent.
            origin="subagent" if req.direct_target else req.origin.value,
            origin_name=req.direct_target[0] if req.direct_target else "",
            credentials=self._credential_asker if watched else None,
        )
        # Function-level on purpose: the acp client family is future shelf
        # cargo and must not be named at this module's import time
        # (binding-time debt).
        from raven.acp_client.asker import AskViaTool, start_ask_turn
        from raven.acp_client.resolver import Autofill

        ask_tool = tools.get("ask_user") if tools is not None else None
        # A SUBAGENT relay re-enters the user's own conversation, so whether a
        # human can answer its sub-agents' questions is not about the turn's
        # origin but about whether a surface is watching that conversation.
        interactive = watched and isinstance(ask_tool, SupportsDirectAsk)
        start_ask_turn(
            AskViaTool(ask_tool) if interactive else None,
            Autofill(
                self._loop,
                emit=emit,
                conversation_id=cid,
                config=self._loop.subagent_questions_config,
            )
            if interactive
            else None,
            conversation_id=cid,
        )
        # A CRON turn is not a user turn: it runs non-streaming (one reply, not a
        # token stream) and its reply text is captured for the cron fan-out, which
        # delivers a cron.delivered event to every session (the cron:<job_id>
        # conversation has no subscriber, so its hub deliverables no-op). Mirrors
        # the gateway's GatewayTurnRunner read-back path.
        #
        # Its usage is stashed as any turn's is. A wake runs on the session's own
        # conversation, and its message.complete reports the lane's slot: left to
        # the turn before (one that did not own the lane, so never cleared it),
        # that turn's spend was reported again.
        if req.origin is Origin.CRON:
            text_sink: dict[str, str] = {}
            cron_usage: dict[str, Any] = {}
            try:
                outcome = await self._loop.run_turn(
                    req, emit, drain, stream=False, usage_sink=cron_usage, text_sink=text_sink
                )
            finally:
                # A turn that fails stores nothing and the submitter pops by
                # conversation, so the previous run's text must not be left for
                # it to read back as this run's reply.
                if req.conversation is not None:
                    self._readback_texts.pop(req.conversation, None)
            if req.conversation is not None and (text := text_sink.get("text")) is not None:
                self._readback_texts[req.conversation] = text
            self._usages[cid] = dict(cron_usage)
            return outcome
        usage_sink: dict[str, Any] = {}
        if req.turn_id:
            self._live_usages[req.turn_id] = usage_sink
        outcome = await self._loop.run_turn(req, emit, drain, stream=True, usage_sink=usage_sink)

        # A synthetic tool.complete when the message tool fired (the loop
        # skips it on the general tool path), so the UI records the agent acted —
        # its reply already streamed as token deltas. Emitted before returning, so
        # it lands in the turn's event stream ahead of TurnEnded.
        message_tool = self._loop.tools.get("message")
        if isinstance(message_tool, MessageTool) and message_tool.sent_in_turn:
            turn_id = req.turn_id or ""
            await emit(
                ToolEvent(
                    phase=ToolPhase.COMPLETE,
                    tool_call_id=f"msg-{turn_id}",
                    result_preview="(message sent via tool)",
                )
            )

        self._usages[cid] = dict(usage_sink)
        return outcome


# The notices that describe what the RUNTIME did to the turn, and so reach a
# client that draws every tool call itself. Progress and tool-hint notices exist
# for text-only channels that cannot draw a tool row; forwarding them here would
# narrate the same work twice.
_WIRE_NOTICE_KINDS = frozenset(
    {
        NoticeKind.ACTION_BLOCKED,
        NoticeKind.LLM_RETRY,
        NoticeKind.ORGAN_DEGRADED,
        NoticeKind.SILENT_TURN,
    }
)


class RpcOutlet:
    """A client's send surface. Maps each spine event to its wire event on the
    conversation's subscription: streamed token content via ``send_stream_chunk``
    (-> token.delta), and the discrete deliverables via ``deliver`` (Reasoning ->
    thinking.delta, ToolEvent -> tool.start / tool.complete, a non-streamed Text
    -> a token.delta). The turn's completion (``message.complete``) and failure
    (``error``) are emitted by the sink after the render barrier. A Notice the
    runtime raised about the turn itself (``_WIRE_NOTICE_KINDS``) rides
    ``notice``, stamped ``transient`` so a client knows whether to draw it as a
    status the next output frame replaces or as a row that stays; a MediaOut
    rides ``media``. Progress and tool-hint notices are eaten -- no client shows
    per-turn progress today (a known gap, deferred)."""

    def __init__(
        self,
        channel: str,
        emitter: SubscriptionEmitter,
        direct_targets: dict[str, dict[str, str]] | None = None,
    ) -> None:
        self.name = channel
        self.capabilities = Capabilities(streaming=True)
        self._emitter = emitter
        # conversation -> the sub-agent instance this turn was addressed to.
        # ``turn.send`` binds it, the sink drops it, and it is read here to tag
        # the reply -- a client that switched instances mid-turn or reconnected
        # has no other way to tell which transcript a delta belongs to. Empty
        # when the caller wired none (every turn is then the main agent's).
        self._direct_targets = direct_targets if direct_targets is not None else {}

    async def emit_boundary(
        self,
        conversation_id: str | None,
        turn_id: str,
        delegated: dict[str, Any] | None = None,
        content: str | None = None,
    ) -> None:
        """A turn the runtime opened has begun: the client's live bookkeeping
        boundary, and the delivery row that belongs at this moment.

        ``message.start`` is owned by ``turn.send``, so the spine emits this
        instead for a SUBAGENT turn -- one wire event, one meaning: the turn
        counter advances here, the client enters the busy state (this turn is
        running, so a queued send must wait), and the delivery row is drawn --
        this is the moment the delegated result is actually visible, not the
        moment it was submitted. A stored delegated user entry draws the same
        row on replay, so the two views stay in step."""
        cid = self._subscription(conversation_id)
        if cid:
            payload = {"turn_id": turn_id}
            if delegated:
                payload["delegated"] = {**delegated, **({"content": content} if content else {})}
            payload = self._tagged(payload, cid)
            await self._emitter.emit(cid, {"type": "turn.started", "payload": payload})

    async def emit_start(self, conversation_id: str, turn_id: str, content: str) -> None:
        """Open a turn on the wire that ``turn.send`` could not: an inject the
        host turn never drained, now running as a turn of its own.

        The one exception to ``message.start`` belonging to ``turn.send``: that
        call answered before it knew whether the text would merge or fall back,
        so the boundary is drawn here, at the moment the fallback actually
        starts, with the same shape and tag the ordinary send would have given
        it (raven/rpc/methods/turn.py)."""
        cid = self._subscription(conversation_id)
        if cid:
            payload = self._tagged({"turn_id": turn_id, "content": content}, conversation_id)
            await self._emitter.emit(cid, {"type": "message.start", "payload": payload})

    def _subscription(self, conversation_id: str | None, target: dict[str, str] | None = None) -> str | None:
        """The subscription an event on this lane belongs to.

        A direct chat runs on its own lane so it can be concurrent, but the
        client holds one subscription per *session* and demultiplexes on each
        event's ``target``. Emitting on the lane key instead would reach a
        subscription nobody registered. See ``raven.spine.turn.session_of``.

        A known target supplies the whole suffix, preserving separators in the
        parent. Closing events pass the target captured before slot cleanup.

        An unstamped event passes through untouched: the lane stamps every event
        it routes, so this is only reachable from a caller driving the outlet
        directly.
        """
        if target is None and conversation_id:
            target = self._direct_targets.get(conversation_id)
        if conversation_id and target is not None:
            return conversation_id.removesuffix(direct_lane("", target["agent"], target["handle"]))
        return session_of(conversation_id) if conversation_id else conversation_id

    def _tagged(self, payload: dict[str, Any], conversation_id: str) -> dict[str, Any]:
        """Add the in-flight turn's addressee, or leave the payload untouched.

        Absent rather than null for a main-agent turn: every payload the wire
        already carried keeps its shape, and an untagged frame reads as the main
        conversation's by its own content.
        """
        target = self._direct_targets.get(conversation_id)
        return payload if target is None else {**payload, "target": target}

    async def deliver(self, out: Deliverable) -> None:
        # The lane the event came from; `_subscription` maps it to the client's.
        cid = out.conversation_id
        if isinstance(out, Reasoning):
            if out.content:
                await self._emitter.emit(
                    self._subscription(cid), {"type": "thinking.delta", "payload": {"text": out.content}}
                )
        elif isinstance(out, ToolEvent):
            if out.phase is ToolPhase.START:
                await self._emitter.emit(
                    self._subscription(cid),
                    {
                        "type": "tool.start",
                        "payload": {
                            "tool_call_id": out.tool_call_id,
                            "name": out.name,
                            "arguments": out.arguments or {},
                            "blocking": out.blocking,
                            "display": out.display,
                        },
                    },
                )
            else:
                await self._emitter.emit(
                    self._subscription(cid),
                    {
                        "type": "tool.complete",
                        "payload": {
                            "tool_call_id": out.tool_call_id,
                            "result_preview": out.result_preview,
                            "truncated": out.truncated,
                            "ok": out.ok,
                            "metadata": out.metadata,
                            "diff": out.diff,
                            # Beside the rendered diff for a client that draws its
                            # own. Absent rather than null when a call changed no
                            # file, so every payload the wire already carried keeps
                            # its shape.
                            **({"file_change": out.file_change} if out.file_change else {}),
                            # Same rule, same reason: absent when the call
                            # removed nothing, which is nearly every call.
                            **({"file_removed": out.file_removed} if out.file_removed else {}),
                            # Same rule again: absent when the call wrote
                            # nothing a listing could see, which is every call
                            # that was not a command.
                            **({"file_written": out.file_written} if out.file_written else {}),
                        },
                    },
                )
        elif isinstance(out, Text):
            # A non-streamed reply (clarification / hook short-circuit / empty
            # fallback) rides one token.delta into the same buffer the streamed
            # reply uses, so message.complete finalizes it like any other text.
            if out.content:
                await self._emitter.emit(
                    self._subscription(cid),
                    {"type": "token.delta", "payload": self._tagged({"text": out.content}, cid)},
                )
        elif isinstance(out, Notice):
            if out.kind in _WIRE_NOTICE_KINDS:
                # Tagged like token.delta: a direct chat's turn runs on its own
                # lane, and an untagged notice is read as the main agent's, so a
                # sub-agent's retry was drawn into the main conversation.
                payload = self._tagged(
                    {
                        "kind": out.kind.value,
                        "detail": out.detail or "",
                        "transient": out.kind in TRANSIENT_NOTICE_KINDS,
                    },
                    cid,
                )
                await self._emitter.emit(self._subscription(cid), {"type": "notice", "payload": payload})
        elif isinstance(out, EpisodeStart):
            # Boundary marker; the TUI buckets this model call's reasoning +
            # text + tools into one collapsible episode.
            await self._emitter.emit(
                self._subscription(cid), {"type": "episode.start", "payload": {"index": out.index}}
            )
        elif isinstance(out, MediaOut):
            # Paths, not bytes: both ends of this wire are on one machine (the
            # terminal is a child process; an ACP client spawns the agent itself),
            # and a turn can produce a file large enough that base64 on a
            # line-delimited channel would stall every other event behind it.
            #
            # An empty tuple is not emitted. The contract says the list is never
            # empty, and an event that delivers nothing would still make a client
            # draw an attachment row.
            if out.media:
                await self._emitter.emit(
                    self._subscription(cid),
                    {
                        "type": "media",
                        "payload": {"items": [{"path": m.path, "mime": m.mime, "kind": m.kind} for m in out.media]},
                    },
                )

    async def send_stream_chunk(self, chat_id: str, stream_id: str, delta: str, *, done: bool = False) -> None:
        if done:
            # The front-end has no stream-done event; the turn is finalized by
            # message.complete (emitted by the sink). done=True only lets the hub
            # close its stream state.
            return
        if not delta:
            return
        await self._emitter.emit(
            self._subscription(stream_id), {"type": "token.delta", "payload": self._tagged({"text": delta}, stream_id)}
        )

    async def emit_complete(
        self,
        conversation_id: str,
        turn_id: str,
        usage: dict[str, Any],
        target: dict[str, str] | None = None,
        duration_ms: int | None = None,
    ) -> None:
        # ``target`` is passed in rather than read from the map: the sink drops
        # the turn's slots before finalizing (so the next turn.send cannot race
        # a half-unwound turn), which means by this point the map no longer
        # holds it. It is None for a turn the runtime submitted -- only
        # ``turn.send`` ever binds a target, so such a turn was never addressed
        # to an instance.
        payload: dict[str, Any] = {"turn_id": turn_id, "usage": usage}
        if target is not None:
            payload["target"] = target
        if duration_ms is not None:
            payload["duration_ms"] = duration_ms
        await self._emitter.emit(
            self._subscription(conversation_id, target), {"type": "message.complete", "payload": payload}
        )

    async def emit_error(
        self,
        conversation_id: str,
        code: int,
        message: str,
        reason: str,
        detail: str = "",
        target: dict[str, str] | None = None,
        turn_id: str = "",
        full_detail: str = "",
        usage: dict[str, Any] | None = None,
        hint: str = "",
    ) -> None:
        """A turn's failure, tagged with the turn it belongs to when known.

        ``turn_id`` matters to any consumer that answers a *request* off this
        event. One session's subscription also carries turns the runtime
        submitted, and this lane is shared -- see ``_owns_lane`` -- so a consumer
        with no id to compare has no way to tell a foreign turn's failure from
        its own, and will answer the wrong request. Empty when the caller did not
        know the turn, which a consumer must read as "not mine" rather than as
        "mine".

        ``full_detail`` is the failure's long account beside the bounded
        ``detail``, sent only when the runner had more to say.

        ``usage`` is what the failed turn measured, in ``message.complete``'s
        shape, sent only when it read a window (``reported_usage``).

        ``hint`` is what the reader can do about the failure, in the words this
        surface can act on. Absent when the failure has no category to advise
        about.
        """
        payload: dict[str, Any] = {"code": code, "message": message, "reason": reason}
        if turn_id:
            payload["turn_id"] = turn_id
        if detail:
            payload["detail"] = detail
        if full_detail:
            payload["full_detail"] = full_detail
        if usage:
            payload["usage"] = usage
        if target is not None:
            payload["target"] = target
        if hint:
            payload["hint"] = hint
        await self._emitter.emit(self._subscription(conversation_id, target), {"type": "error", "payload": payload})


def reported_usage(measured: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a turn that ended without an answer measured, for the error that says so.

    Only a usage that read the window is sent. A last call that reported zeros, or
    a sink that holds no reading at all, has nothing to tell the context ring, and
    sent it would draw the ring empty.
    """
    if not measured:
        return None
    used = measured.get("context_used")
    return dict(measured) if isinstance(used, int) and used > 0 else None


def _make_rpc_sink(
    hub: DeliveryHub,
    outlet: RpcOutlet,
    channel: str,
    turn_ids: dict[str, str],
    usages: dict[str, dict[str, Any]],
    direct_targets: dict[str, dict[str, str]],
    on_turn_end: Callable[[str], None] | None,
    on_turn_start: Callable[[str, str], str | None] | None = None,
    live_usages: dict[str, dict[str, Any]] | None = None,
) -> Callable[[TurnEvent], Awaitable[None]]:
    """Adapt the hub into the scheduler's EventSink for the TUI. Deliverables
    route through the hub; a turn's end fires message.complete / error after the
    render barrier (so they land after the last token.delta). ``on_turn_end`` is
    called at each turn exit (before message.complete) so turn.send's active-turn
    slot is cleared before the front-end is told it may submit the next turn.
    ``on_turn_start`` is asked, for each USER turn that starts, whether it is a
    pending ``busy: inject`` fallen back to a turn of its own -- answering the
    injected text -- so this sink can bind the lane to it and open it on the
    wire; ``turn.send`` could not, since it answered before the fallback was
    decided. This sink is build_rpc_spine's alone — the CLI keeps its own
    lifecycle-dropping sink.

    ``live_usages`` is the runner's map of what each turn has measured (see
    ``RpcTurnRunner``); every turn's end takes its entry back."""
    live = live_usages if live_usages is not None else {}

    async def _finish(conversation_id: str) -> None:
        # close_stream clears the hub's per-stream state (so the next turn on this
        # conversation reopens cleanly); wait_idle then blocks until every queued
        # token.delta has been delivered — an empty turn never built a queue, so
        # it returns at once.
        await hub.close_stream(conversation_id)
        await hub.wait_idle(channel)

    def _owns_lane(conversation_id: str, turn_id: str) -> bool:
        """Whether the ending turn is the one ``turn.send`` bound this lane to.

        A lane is serial but its slots are per-lane, so a turn the runtime
        submitted itself (a sub-agent announce, a verbatim delivery) can end
        while a client's turn is still QUEUED behind it on the same lane.
        Releasing the slots there opens the -32003 guard for a second send and
        leaves the queued turn's own end with no binding to report against.
        """
        return bool(turn_id) and turn_ids.get(conversation_id) == turn_id

    def _drop(conversation_id: str, *, owns: bool) -> dict[str, str] | None:
        if not owns:
            return None
        # usages is keyed by lane like turn_ids/direct_targets, so it is gated the
        # same way: a turn cancelled while queued shares this key with whichever
        # turn is actually running, and popping unconditionally would drop that
        # turn's just-written usage before its own TurnEnded reads it.
        usages.pop(conversation_id, None)
        turn_ids.pop(conversation_id, None)
        # Returned rather than only dropped: the turn's closing event still has
        # to name the view it belongs to, and this is where the binding ends.
        # Note the coupling this puts on the caller: the tag now rides ownership,
        # so a turn submitted without the id its lane was bound to completes
        # untagged even when a target is registered for that lane.
        target = direct_targets.pop(conversation_id, None)
        if on_turn_end is not None:
            on_turn_end(conversation_id)
        return target

    async def sink(event: TurnEvent) -> None:
        if isinstance(event, TurnEnded):
            live.pop(event.turn_id, None)
            await _finish(event.conversation_id)
            usage = usages.get(event.conversation_id) or {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            }
            # Read before _drop pops the register.
            owns = _owns_lane(event.conversation_id, event.turn_id)
            target = _drop(event.conversation_id, owns=owns)
            # The ending turn's own id, never the lane slot's current value: the
            # slot may hold a client turn that has not started yet.
            # The scheduler already timed this turn (spine/scheduler.py measures
            # `latency_ms` around the runner call); passing it on is the whole
            # point -- a client that has to time the turn itself is timing when
            # the events reached it, which is a different span and one that does
            # not survive a reload.
            await outlet.emit_complete(event.conversation_id, event.turn_id, usage, target, round(event.latency_ms))
            return
        if isinstance(event, TurnFailed):
            measured = live.pop(event.turn_id, None)
            await _finish(event.conversation_id)
            owns = _owns_lane(event.conversation_id, event.turn_id)
            target = _drop(event.conversation_id, owns=owns)
            # A cancelled turn's error is emitted by turn.cancel, not here, to
            # avoid a double error event.
            if not event.cancelled:
                await outlet.emit_error(
                    event.conversation_id,
                    _TURN_FAILED_CODE,
                    "turn_failed",
                    "internal",
                    event.error or "",
                    target,
                    # The ending turn's own id, for the same reason
                    # ``emit_complete`` above takes it rather than reading the
                    # lane slot: the slot may hold a client turn that has not
                    # started yet.
                    turn_id=event.turn_id,
                    full_detail=event.full_detail or "",
                    usage=reported_usage(measured),
                    hint=_turn_failure_hint(event.error or ""),
                )
            return
        if isinstance(event, TurnStarted):
            if on_turn_start is not None and event.origin is Origin.USER and event.turn_id:
                injected = on_turn_start(event.conversation_id, event.turn_id)
                if injected is not None:
                    # The fallback turn takes the lane's slots the way a sent turn
                    # would have at ``turn.send``: bound here so its end releases
                    # them, and opened on the wire so a client can see and cancel
                    # what is running (reviewed 2026-09-10).
                    turn_ids[event.conversation_id] = event.turn_id
                    await outlet.emit_start(event.conversation_id, event.turn_id, injected)
                    return
            if event.origin is Origin.SUBAGENT and event.delegated:
                # A turn the runtime opened (a delegated result re-entering the
                # conversation) gets NO message.start -- that event belongs to
                # turn.send. The delegated identity is the gate: another
                # SUBAGENT shape -- a deliver_text turn with no delegated identity -- persists
                # only an assistant entry -- no user entry opens this turn on
                # reload, so emitting a live boundary here would advance the
                # workspace counter in a way the stored history does not. But the client's live bookkeeping advances one
                # workspace turn per user message, and a stored delegated entry
                # counts as one on replay; without a live boundary the two stop
                # agreeing, and the files a delegated reaction writes land under
                # its parent's turn. This event is that boundary: it advances
                # the counter without drawing anything.
                await outlet.emit_boundary(event.conversation_id, event.turn_id, event.delegated, event.content)
            return
        await hub.dispatch(event)

    return sink


def build_rpc_spine(
    agent_loop: Any,
    emitter: SubscriptionEmitter,
    *,
    channel: str = "tui",
    on_turn_end: Callable[[str], None] | None = None,
    on_turn_start: Callable[[str, str], str | None] | None = None,
    direct_targets: dict[str, dict[str, str]] | None = None,
    readback_texts: dict[str, str] | None = None,
    approval_responder: ApprovalResponder | None = None,
    credential_asker: CredentialAsker | None = None,
    live_usages: dict[str, dict[str, Any]] | None = None,
    user_pool: int = 1,
    system_pool: int = 1,
    # Unbounded by default: subagent concurrency is capped by
    # agents.defaults.maxConcurrentSubagents, and a second, smaller cap here
    # left a DAG at its configured width with nodes that never started.
    direct_pool: int = 0,
    shutdown_grace: float = 0.0,
    linked_chat: Any = None,
) -> tuple[Scheduler, DeliveryHub, dict[str, str], Callable[[], Awaitable[None]]]:
    """Wire the spine pieces a client turn flows through: a hub with the channel's
    RpcOutlet, and a Scheduler whose runner streams the agent loop and whose sink
    fires message.complete / error after the render barrier. Returns those plus
    the ``turn_ids`` map (turn.send binds lane -> turn_id so the sink can tell
    whether an ending turn is the one holding this lane's client-facing slots; the
    id on ``message.complete`` comes from the turn itself) and a ``teardown`` the
    caller awaits on exit (stop the scheduler, then close the hub's workers).
    ``on_turn_end`` lets turn.send drop its active-turn slot at each turn exit;
    ``on_turn_start`` lets it bind that slot to an inject's fallback turn when
    the spine starts one (see ``_make_rpc_sink``).

    ``direct_targets`` is the direct-chat map (conversation -> the sub-agent
    instance the in-flight turn was addressed to). Pass the same dict
    ``register_turn_methods`` is given, so what ``turn.send`` binds is what the
    outlet and the sink tag their events with; defaults to a private map when no
    client wires one, which reads as "every turn is the main agent's".

    ``readback_texts`` is the cron read-back map (conversation -> reply text): the
    runner stores a CRON turn's reply there so the cron fan-out can deliver it as a
    cron.delivered event. Pass the same dict the cron callback reads; defaults to a
    private map when cron is not wired (e.g. tests).

    ``approval_responder`` is an interactive capability, not a process-wide
    permission. The runner binds it per turn on the same gate the asker uses: a
    USER turn always, a SUBAGENT relay when a surface is watching its
    conversation, and no other origin -- a CRON or otherwise unattended turn is
    refused at the ask tier. ``credential_asker`` is bound on the same terms.

    ``live_usages`` is what each running turn has measured, by turn id (see
    ``RpcTurnRunner``). Pass the same dict ``register_turn_methods`` is given,
    so a stopped turn's cancel can report it; defaults to a private map."""
    hub = DeliveryHub()
    if direct_targets is None:
        direct_targets = {}
    outlet = RpcOutlet(channel, emitter, direct_targets)
    hub.register(outlet)
    turn_ids: dict[str, str] = {}
    usages: dict[str, dict[str, Any]] = {}
    if live_usages is None:
        live_usages = {}
    if readback_texts is None:
        readback_texts = {}
    runner = RpcTurnRunner(
        agent_loop,
        emitter,
        usages,
        readback_texts,
        approval_responder=approval_responder,
        credential_asker=credential_asker,
        live_usages=live_usages,
    )
    sink = _make_rpc_sink(
        hub, outlet, channel, turn_ids, usages, direct_targets, on_turn_end, on_turn_start, live_usages=live_usages
    )
    scheduler = Scheduler(
        linked_chat.wrap_runner(runner, outlet) if linked_chat is not None else runner,
        OriginPools(user=user_pool, system=system_pool, direct=direct_pool),
        linked_chat.wrap_sink(sink, outlet) if linked_chat is not None else sink,
    )

    async def teardown() -> None:
        await scheduler.shutdown(grace=shutdown_grace)
        await hub.aclose()

    return scheduler, hub, turn_ids, teardown
