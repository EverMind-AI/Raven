"""Lane and worker: the per-conversation serial+cancel execution domain.

A lane runs one turn at a time and is the unit of cancellation. The worker owns
the lifecycle events and is the sole resolver of a turn's terminal future. The
pool and event sink are placeholders filled in by later sub-steps.
"""

import asyncio
import contextlib
import contextvars
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import get_args
from uuid import uuid4

from loguru import logger

from raven.spine.events import RunnerEvent, TurnEnded, TurnEvent, TurnFailed, TurnStarted, bound_failure_text
from raven.spine.runner import Emit, TurnOutcome, TurnRunner
from raven.spine.turn import PROACTIVE_ORIGINS, AnswerlessTurnError, BusyPolicy, Origin, TurnRequest, direct_lane


def describe_failure(exc: BaseException) -> str:
    """The text a failed turn's event carries: the exception's class, and its message when it has one.

    ``str(exc)`` alone was the whole report, and a bare ``TimeoutError`` --
    what a stalled model stream raises -- has an empty one, so the client was
    told ``turn_failed`` and nothing else, and the parent of a sub-agent read
    that as a crash of whatever tool call it saw last.

    An ``AnswerlessTurnError`` is the runner's own wording of the failure and
    is carried as it is -- bounded where it was built, by the layer that knows
    what it cut. A crash's message is bounded here instead: it is arbitrary, and
    this text reaches a chat reply and a cron job record, not only a log.
    """
    text = str(exc).strip()
    name = type(exc).__name__
    if isinstance(exc, AnswerlessTurnError):
        return text or name
    if not text:
        return name
    # Several SDK errors already open with their own class name; a second
    # copy would read as a stutter. Decided here, on the text alone, rather
    # than by the provider layer's own prefix rule: the kernel does not import
    # providers.
    if text.startswith(f"{name}:") or text.startswith(f"{name} ") or text == name:
        return bound_failure_text(text)
    return bound_failure_text(f"{name}: {text}")


def full_detail_of(exc: BaseException) -> str | None:
    """The long account a runner put on ``exc``, for ``TurnFailed.full_detail``.

    Read, never built: the kernel imports no other raven package, so it cannot
    scrub a crash's message itself. A runner that wants the row expandable sets
    a ``full_detail`` string in the exception's instance dictionary; descriptors
    are never called, since a foreign getter can throw or return unsanitized data.
    Absent, blank or non-string values mean no account.
    """
    value = BaseException.__dict__["__dict__"].__get__(exc).get("full_detail")
    return value if isinstance(value, str) and value.strip() else None


def no_output_of(exc: BaseException) -> bool:
    """Whether a runner's ``AnswerlessTurnError`` says the turn's last reply was empty.

    Read off the instance dictionary for the reason ``full_detail_of`` is: a foreign getter can throw,
    and a throw here would leave the turn's failure unfiled. Anything but ``True`` means no.
    """
    if not isinstance(exc, AnswerlessTurnError):
        return False
    return BaseException.__dict__["__dict__"].__get__(exc).get("no_output") is True


def conversation_id(req: TurnRequest) -> str:
    """The lane key a request runs on: its explicit conversation, else
    ``<channel>:<chat_id>``.

    One definition, because two things decide by it -- the scheduler picks the
    lane, and the gateway's submit router picks the spine (a page session's key
    starts with the page prefix). The scheduler is channel-agnostic: a channel
    that keys by a thread or topic (a sub-conversation within a chat) formats
    that key itself and passes it as the explicit conversation; only the
    neutral default is derived here, knowing nothing channel-specific.
    """
    if req.conversation is not None:
        return req.conversation
    return f"{req.source.channel}:{req.source.chat_id}"


def session_key_for(req: TurnRequest) -> str:
    """The original session, independent of an instance's serial lane.

    Older submitters may omit the parent; their known full target suffix is
    sufficient to undo direct_lane without splitting separators inside it.
    """
    lane = conversation_id(req)
    if req.direct_target is None:
        return lane
    if req.parent_session is not None:
        return req.parent_session
    return lane.removesuffix(direct_lane("", *req.direct_target))


EventSink = Callable[[TurnEvent], Awaitable[None]]

# Tuple form (not the union) so a type checker can't flag the guard below as
# unreachable and invite deleting it — it is the only lifecycle-emit enforcement.
_RUNNER_EVENT_TYPES = get_args(RunnerEvent)

_DEFAULT_IDLE_TTL = 300.0  # seconds a lane may sit idle before the reaper reclaims it
_SWEEP_INTERVAL = 60.0  # seconds between reaper sweeps
_DEPTH_WARN_THRESHOLD = 50  # warn once when a lane's pending queue reaches this depth
#: Seconds a reported stop waits for the UI to consume its terminal frames.
#: Past this the cancellation has already happened; holding admission longer
#: would leave the conversation closed for a page that is not reading.
_STOP_REPORT_TIMEOUT_S = 5.0


class SchedulerDrainingError(Exception):
    """Raised by submit once shutdown has sealed the scheduler — new turns are
    not accepted while draining.
    """


class _Unbounded:
    """The gate a pool sized 0 hands out: every turn enters at once.

    Shaped like the semaphore it stands in for -- an async context manager the
    lane holds for the turn -- so a lane never learns which kind it was given.
    """

    async def __aenter__(self) -> "_Unbounded":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def locked(self) -> bool:
        return False


def _gate(size: int) -> "asyncio.Semaphore | _Unbounded":
    return asyncio.Semaphore(size) if size > 0 else _Unbounded()


class OriginPools:
    """Per-origin concurrency gates: a USER pool and a system pool for proactive
    origins, sized independently. No global cap (total concurrency is their sum)
    and no borrowing between them, so a user turn never waits on an LLM slot
    behind a proactive task. A pool sized 0 is unbounded: the deployment has
    said it does not want that origin's turns queuing on each other.

    A direct chat is a third pool rather than a third origin: it *is* a USER
    turn, and inventing an origin for it would need a deliberate home in every
    origin switch in the codebase. It is separated because several sub-agents
    answering must not make the user queue to say one sentence to the main agent.

    Both the user and direct pools default to unbounded in ``GatewayConfig``:
    an ACP worker runs each subagent node's prompt as a user turn, so a
    four-turn user pool queued DAG nodes behind it, and direct chats and
    instance wakes had no other bound. A deployment that needs either cap
    sets ``gateway.userPool`` / ``gateway.directPool``.
    """

    def __init__(self, user: int, system: int, direct: int = 0):
        self._user = _gate(user)
        self._system = _gate(system)
        self._direct = _gate(direct)

    def for_request(self, req: TurnRequest) -> "asyncio.Semaphore | _Unbounded":
        """The gate this turn waits on, read from the request rather than the
        origin alone -- a direct chat is a USER turn with its own pool."""
        if req.direct_target is not None:
            return self._direct
        return self._for_origin(req.origin)

    def _for_origin(self, origin: Origin) -> "asyncio.Semaphore | _Unbounded":
        if origin is Origin.USER:
            return self._user
        if origin in PROACTIVE_ORIGINS:
            return self._system
        # fail-loud: a new origin must consciously choose a pool, not be
        # silently funnelled into the system pool by a fallback.
        raise ValueError(f"no pool mapping for origin {origin!r}")


class Lane:
    def __init__(
        self,
        runner: TurnRunner,
        pools: OriginPools,
        sink: EventSink,
        conversation_id: str,
        home: contextvars.Context | None = None,
    ):
        self._runner = runner
        self._pools = pools
        self._sink = sink
        self._conversation_id = conversation_id
        # Every task this lane starts begins from a fresh copy of this context,
        # never from its submitter's: a worker created inside a sub-agent's
        # report would otherwise carry that frame's state -- its trace span
        # above all -- into every turn queued behind it.
        self._home = home if home is not None else contextvars.copy_context()
        self._pending: deque[tuple[TurnRequest, asyncio.Future]] = deque()
        self._worker: asyncio.Task | None = None
        self._run_task: asyncio.Task | None = None
        self._running_fut: asyncio.Future | None = None
        self._running_request: TurnRequest | None = None
        self._idle_since: float | None = None  # set when the worker drains; the reaper's clock
        # Whether the running turn's payload has already emitted its own terminal
        # event. Deliberately not "did the payload start": a cancel can land while
        # the payload is parked mid-emit, and that report never arrives, so entering
        # is not evidence of having reported. A lane is serial, so one flag
        # describes the one turn in flight.
        self._payload_reported = False
        # Injects submitted while a turn runs, waiting to be drained (merged) at a
        # tool-loop gap. Once drained, an inject is chained to the running turn
        # inside _run_turn (a per-turn local), not held here.
        self._inject_mailbox: deque[tuple[TurnRequest, asyncio.Future]] = deque()

    def submit(self, req: TurnRequest, policy: BusyPolicy = BusyPolicy.APPEND) -> asyncio.Future:
        # Identity is resolved on the way in, not at run time: a turn can end
        # WITHOUT ever running (cancelled while queued) and still has to name
        # itself on its terminal event, or the consumer holding its slots has
        # nothing to match and never releases them.
        if not req.turn_id:
            req = replace(req, turn_id=uuid4().hex)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._idle_since = None  # active again: reset the reaper's silence clock
        running = self._run_task is not None and not self._run_task.done()
        if policy is BusyPolicy.INTERRUPT and running:
            # Preempt: cancel the running turn (only its task — the worker stays
            # the sole resolver of its future) and jump the interrupter to the
            # front, ahead of any APPEND backlog.
            self._run_task.cancel()
            self._enqueue(req, fut, front=True)
        elif policy is BusyPolicy.INJECT and running:
            # Destined for the running turn: hold it for the runner to drain at a
            # tool-loop gap. If the turn ends without draining it, the worker
            # falls it back to an APPEND turn. The running turn's worker is live,
            # so no (re)start is needed.
            self._inject_mailbox.append((req, fut))
            return fut
        else:
            # APPEND, or INTERRUPT/INJECT on an idle lane (no turn to act on): just
            # queue and run like a normal turn.
            self._enqueue(req, fut)
        if self._worker is None or self._worker.done():
            self._worker = loop.create_task(self._run_worker(), context=self._home.copy())
        return fut

    def _enqueue(self, req: TurnRequest, fut: asyncio.Future, *, front: bool = False) -> None:
        # The single entry for every _pending growth — APPEND (tail), INTERRUPT
        # (front), and the worker's inject fallback — so the depth check sees each
        # +1 and warns exactly once per upward crossing of the threshold (no flag
        # needed). All _pending growth must route through here or the == check can
        # be skipped.
        if front:
            self._pending.appendleft((req, fut))
        else:
            self._pending.append((req, fut))
        if len(self._pending) == _DEPTH_WARN_THRESHOLD:
            logger.warning(
                "lane {} pending queue reached depth {}",
                self._conversation_id,
                _DEPTH_WARN_THRESHOLD,
            )

    async def cancel_turn(self, fut: asyncio.Future) -> None:
        """Cancel one turn (its handle's): drop it if queued, cancel its task if
        running. Idempotent on an already-resolved future. Never resolves the
        running turn's future — the worker stays its sole resolver.

        Async because a queued turn ends here rather than in the worker, and every
        turn that ends emits at least one lifecycle event naming itself -- a
        second can land for the same turn, so every consumer must treat its own
        per-turn release as idempotent. Without even one, a consumer keyed on the
        ending turn's identity never learns this turn is over: it holds whatever
        the turn bound (an active-turn slot that rejects the next send) and no
        later turn can claim ownership to release it, so the conversation stays
        closed until the process restarts.
        """
        if fut.done():
            return
        for i, (req, queued) in enumerate(self._pending):
            if queued is fut:
                del self._pending[i]
                await self._report_queued_cancel(req, fut)
                return
        for i, (_req, pending_inject) in enumerate(self._inject_mailbox):
            if pending_inject is fut:
                # Still in the mailbox (not yet merged): the inject can cancel
                # itself. Once drained/merged it is no longer here, so cancelling
                # its handle is a no-op — it cannot kill the host turn.
                # Silent, unlike the queued branch above: an inject is destined for
                # the running turn and never binds slots of its own, so a terminal
                # event here would only announce an end on the host turn's lane
                # while the host is still going.
                del self._inject_mailbox[i]
                fut.set_result(None)
                return
        if fut is self._running_fut and self._run_task is not None and not self._run_task.done():
            self._run_task.cancel()

    async def _report_queued_cancel(self, req: TurnRequest, fut: asyncio.Future) -> None:
        try:
            await self._sink(
                TurnFailed(
                    error="cancelled",
                    cancelled=True,
                    conversation_id=self._conversation_id,
                    turn_id=req.turn_id or "",
                )
            )
        finally:
            # Release the future only after the sink releases this turn's UI slots.
            fut.set_result(None)

    def cancel_running(self) -> int:
        """Cancel the running turn's task — never its future (the worker stays the
        sole resolver) — returning 1 if there was one to cancel, else 0.
        """
        if self._run_task is not None and not self._run_task.done():
            self._run_task.cancel()
            return 1
        return 0

    def running_future(self) -> asyncio.Future | None:
        """The in-flight turn's terminal future, or None if the lane is idle.
        Shutdown awaits these within its grace window.
        """
        return self._running_fut

    def running_turn(self) -> tuple[str, asyncio.Future] | None:
        """The running turn's id and terminal future while its task can still be
        cancelled, else None -- idle, or between the task ending and the worker
        resolving it, when a cancel could only arrive after the answer.
        """
        req = self._running_request
        if req is None or self._running_fut is None or self._run_task is None or self._run_task.done():
            return None
        return req.turn_id or "", self._running_fut

    def running_session_key(self) -> str | None:
        """The original session key of the running turn, lane suffix undone."""
        req = self._running_request
        return session_key_for(req) if req is not None else None

    def queued_session_keys(self) -> set[str]:
        """Session keys of the turns waiting in this lane's queue."""
        return {session_key_for(req) for req, _fut in self._pending}

    def busy(self) -> bool:
        """Whether a turn is still to run here: the running one while it can
        still be cancelled, one queued, or an inject in the mailbox, which runs
        as a turn of its own if the turn it was meant for ends first.
        """
        return self.running_turn() is not None or bool(self._pending) or bool(self._inject_mailbox)

    def drain_pending(self, *, reports: list[Awaitable[None]] | None = None) -> int:
        """Resolve every not-yet-running turn (queued + mailboxed injects) as
        cancelled and return the count, leaving the running turn untouched.

        Already-drained injects are chained to the running turn and follow its
        fate inside _run_turn — not here, so each future resolves exactly once.

        With reports, detach queued turns now and defer their resolution until
        the caller awaits the reports, releasing their page slots. Without it,
        drain silently for shutdown and gateway lanes that bind no page slots.
        """
        stopped = 0
        while self._pending:
            req, fut = self._pending.popleft()
            if reports is None:
                fut.set_result(None)
            else:
                reports.append(self._report_queued_cancel(req, fut))
            stopped += 1
        while self._inject_mailbox:
            _req, fut = self._inject_mailbox.popleft()
            fut.set_result(None)  # undrained inject: resolve cancelled, no revival
            stopped += 1
        return stopped

    def cancel(self, *, reports: list[Awaitable[None]] | None = None) -> int:
        """/stop: cancel the running turn and drain the queue, resolving every
        waiting future as cancelled; return how many turns were stopped.
        """
        return self.cancel_running() + self.drain_pending(reports=reports)

    def _idle_for(self, now: float) -> float | None:
        """Seconds since the worker drained and the lane went idle, or None while
        it is still active. The reaper reads this to reclaim long-silent lanes.
        """
        if self._idle_since is None:
            return None
        return now - self._idle_since

    async def _run_worker(self) -> None:
        while self._pending:
            req, fut = self._pending.popleft()
            self._running_fut = fut
            self._running_request = req
            # Create the task synchronously (no await before this) so the turn is
            # cancel-visible via _run_task the moment it leaves the queue. Which is
            # also why the flag is armed here: from this line until the payload's
            # own report completes, the turn is cancellable without having named
            # its end.
            self._payload_reported = False
            self._run_task = asyncio.create_task(self._run_turn(req), context=self._home.copy())
            outcome: TurnOutcome | TurnFailed | None = None
            try:
                # The payload's three answers: the outcome of a turn that ran, the
                # report it filed when it failed, None when it was cancelled.
                outcome = await self._run_task
            except asyncio.CancelledError:
                if not self._run_task.cancelled():
                    # The worker itself was cancelled (process shutdown): cascade
                    # to the payload and await its cleanup — its except emits
                    # TurnFailed and its finally resolves any chained inject — so it
                    # leaves no zombie, then re-raise. (Normal shutdown cancels
                    # payloads, not workers; this path is the hard-kill case, a
                    # single cancel.) Re-raising before the compensating emit below
                    # is why the payload has to own its report at all: here the
                    # worker never reaches that emit.
                    # Reachable today only through asyncio.run's own cancel-all sweep
                    # at loop close, not interpreter exit as such -- every current
                    # host is a top-level asyncio.run returning straight to process
                    # exit, so the sweep coincides with any consumer-held turn state
                    # dying with the process. But a consumer may key state in a
                    # module global that outlives a loop: a future host that ran a
                    # Scheduler inside asyncio.run and then kept the process alive
                    # would open this door without a restart.
                    self._run_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await self._run_task
                    raise
                # Payload cancelled without having reported its end -- either the
                # cancel landed in the gap above, before a line of it ran, or it was
                # cancelled again while parked inside its own emit. Compensating here
                # is safe, but for two different reasons depending on which report was
                # interrupted. For a cancelled TurnFailed, the only interruptible
                # stretch of its sink call is the render barrier, which runs BEFORE
                # the consumer releases anything, so an unfinished report there
                # released nothing -- this compensator's own emit is the first. A
                # TurnEnded or a non-cancelled TurnFailed has no such barrier: its
                # sink awaits AFTER releasing (emit_complete, emit_error), so a cancel
                # landing there leaves a real second terminal event reachable; safety
                # there rests instead on every consumer's per-turn release being
                # idempotent -- see _owns_lane's pop of turn_ids/direct_targets,
                # sources.pop in the gateway sink, and make_hub_sink dropping
                # lifecycle events outright. It has to be named regardless: a turn
                # that ends silently leaves a consumer holding slots it can only
                # release against the ending turn's id -- an active-turn slot that
                # then rejects every later send on this lane, with no later turn able
                # to claim ownership and free it.
                if not self._payload_reported:
                    await self._sink(
                        TurnFailed(
                            error="cancelled",
                            cancelled=True,
                            conversation_id=self._conversation_id,
                            turn_id=req.turn_id or "",
                        )
                    )
            finally:
                # Sole resolver: resolve on every exit, including a cancel that
                # lands before the task body (and its handlers) ever runs. (A
                # merged inject is resolved inside _run_turn, not here.)
                fut.set_result(outcome)
                # An inject the turn never drained falls back to a fresh APPEND
                # turn (no message lost); USER injects log the fallback so a
                # silent "why didn't my inject inject" is debuggable.
                while self._inject_mailbox:
                    inject_req, inject_fut = self._inject_mailbox.popleft()
                    if inject_req.origin is Origin.USER:
                        logger.info(
                            "inject fell back to append (not merged): origin={}",
                            inject_req.origin,
                        )
                    self._enqueue(inject_req, inject_fut)
                self._run_task = None
                self._running_fut = None
                self._running_request = None
        # Idle exit: stamp the reaper's silence clock, with no await between the
        # queue check and return — a submit racing the exit must not be lost
        # (lost-wakeup), and the same gap keeps the stamp atomic against submit
        # clearing it.
        self._idle_since = time.monotonic()

    def _make_emit(self, req: TurnRequest) -> Emit:
        async def emit(event: RunnerEvent) -> None:
            if not isinstance(event, _RUNNER_EVENT_TYPES):
                raise TypeError(f"a runner may not emit lifecycle events; got {type(event).__name__}")
            # Stamp the identity the runner leaves unset (only-None, never override):
            # source = the turn's reply address, conversation_id = its lane key (what
            # the hub correlates a stream by).
            if event.source is None:
                event = replace(event, source=req.source)
            if event.conversation_id is None:
                event = replace(event, conversation_id=self._conversation_id)
            await self._sink(event)

        return emit

    async def _run_turn(self, req: TurnRequest) -> TurnOutcome | TurnFailed | None:
        # Resolve the turn's identity here, once, and put it back on the request so
        # the runner and the lifecycle events agree on one value. Minted when the
        # submitter supplied none: a turn the runtime submits onto a busy lane (a
        # sub-agent announce, a runtime-submitted verbatim reply) must still be
        # distinguishable from the client turn queued behind it, or a consumer keyed
        # on a per-lane slot ends the wrong turn.
        # Falsy, not just None: turn_id is a public field and an empty string
        # would otherwise pass through to be stamped, which makes the turn a
        # permanent non-owner of its own slots -- the exact shape the identity
        # carried here exists to rule out. Normally already resolved by submit;
        # this covers a runner driven directly.
        if not req.turn_id:
            req = replace(req, turn_id=uuid4().hex)
        turn_id = req.turn_id
        chained: list[asyncio.Future] = []

        def drain() -> list[TurnRequest]:
            # Read-and-remove the pending injects, chaining each to this turn.
            # Removing them from the mailbox is what keeps a /stop from also
            # resolving them — each future then has a single resolver.
            drained = list(self._inject_mailbox)
            self._inject_mailbox.clear()
            chained.extend(fut for _req, fut in drained)
            return [req for req, _fut in drained]

        outcome: TurnOutcome | None = None
        try:
            async with self._pools.for_request(req):
                await self._sink(
                    TurnStarted(
                        origin=req.origin,
                        delegated=req.delegated,
                        content=req.text,
                        conversation_id=self._conversation_id,
                        turn_id=turn_id,
                    )
                )
                run_start = time.monotonic()
                outcome = await self._runner.run(req, self._make_emit(req), drain)
        except asyncio.CancelledError:
            # Emitted whether or not TurnStarted was: a cancel can land while the
            # turn is past the queue but still waiting on its origin semaphore (the
            # user pool is one slot, so any two user turns overlap there), and a
            # turn that ends without naming itself leaves a consumer holding its
            # slots with nothing to match -- an active-turn slot that rejects every
            # later send, which no later turn can then claim ownership to release.
            # Unpaired is safe for the consumers of this event: the sink emits no
            # wire event for a cancelled turn, and closing a stream that was never
            # opened is a no-op.
            await self._sink(
                TurnFailed(
                    error="cancelled",
                    cancelled=True,
                    conversation_id=self._conversation_id,
                    turn_id=turn_id,
                )
            )
            # Only once the emit has landed. Claiming it before would let a second
            # cancel -- which turn.cancel issues while the slot it is waiting on is
            # still bound -- interrupt the emit above and still tell the worker this
            # turn had reported, leaving the end unnamed for good.
            self._payload_reported = True
            raise
        except Exception as exc:
            # The event carries the exception's class and message, and the long
            # account a runner attached, but never its traceback, so this is the
            # only place the traceback is ever recorded — without it a failed
            # turn leaves no trace on the process side at all.
            logger.opt(exception=exc).error("Turn failed on {}: {}", self._conversation_id, exc)
            # Unpaired with TurnStarted when the failure came from acquiring the pool
            # or from the sink's own TurnStarted call, both of which sit inside the
            # try above ahead of it. Reported anyway, for the reason the cancelled
            # branch is: silence leaves the consumer holding this turn's slots for
            # good, and here it also leaves the client with a turn that never
            # resolves -- this event is what clears it. Both branches reporting
            # unconditionally is what retired the ``started`` flag they used to
            # consult.
            # Handed back as well as emitted: a submitter that only awaits the
            # handle -- cron is the one in tree -- otherwise has to invent a
            # sentence for a failure the turn had already worded.
            facts = BaseException.__dict__["__dict__"].__get__(exc) if isinstance(exc, AnswerlessTurnError) else {}
            failed = TurnFailed(
                error=describe_failure(exc),
                cancelled=False,
                conversation_id=self._conversation_id,
                turn_id=turn_id,
                # The runner worded this one itself, so a consumer may quote it;
                # every other exception here is a crash whose message names
                # hosts and paths.
                reported=isinstance(exc, AnswerlessTurnError),
                full_detail=full_detail_of(exc),
                no_output=no_output_of(exc),
                failure=facts.get("failure"),
                iterations=facts.get("iterations"),
                model=facts.get("model"),
            )
            await self._sink(failed)
            self._payload_reported = True
            return failed
        finally:
            # A drained inject shares this turn's outcome -- None on cancel, and
            # None on failure too, because the local is only ever the runner's own
            # return; resolved here, in the turn that merged it, not by the worker.
            for inject_fut in chained:
                inject_fut.set_result(outcome)
        latency_ms = (time.monotonic() - run_start) * 1000
        await self._sink(
            TurnEnded(
                usage=outcome.usage,
                latency_ms=latency_ms,
                explicit_reply=outcome.explicit_reply,
                conversation_id=self._conversation_id,
                turn_id=turn_id,
            )
        )
        return outcome


class TurnHandle:
    """Returned by submit; the caller's view of one turn."""

    def __init__(self, lane: Lane, fut: asyncio.Future):
        self._lane = lane
        self._fut = fut

    async def result(self) -> TurnOutcome | TurnFailed | None:
        """How the turn ended, in three: the ``TurnOutcome`` of a turn that ran to
        an answer, the ``TurnFailed`` its lane filed for a turn that failed with a
        name, or None when it was cancelled or never got to run.

        Shielded: the lane's worker is this future's sole resolver, and a waiter
        cancelled mid-await -- a connection closing under the handler waiting
        here -- would otherwise cancel the future itself, so the worker's own
        ``set_result`` raises and it dies with the lane still marked running.
        The waiter is cancelled; the turn and its future are not.
        """
        return await asyncio.shield(self._fut)

    async def cancel(self) -> None:
        await self._lane.cancel_turn(self._fut)


class Scheduler:
    """The single entry: submit a request, get a handle. Routes each request to
    its conversation lane (created on demand), which serialises and gates it.
    """

    def __init__(self, runner: TurnRunner, pools: OriginPools, sink: EventSink):
        self._loop = asyncio.get_running_loop()  # home loop; submit must come from here
        # Home context: every turn starts from a copy of this one, whoever
        # submitted it, so what a host sets for its turns must be set before
        # the scheduler is built.
        self._home = contextvars.copy_context()
        self._runner = runner
        self._pools = pools
        self._sink = sink
        self._lanes: dict[str, Lane] = {}
        self._draining = False
        self._stopping: set[str] = set()
        self._reaper: asyncio.Task | None = None

    def submit(self, req: TurnRequest) -> TurnHandle:
        if asyncio.get_running_loop() is not self._loop:
            # Off-loop (e.g. a channel's ws thread running its own loop) would
            # build the lane on the wrong loop — fail loud, don't bridge silently.
            raise RuntimeError("submit must be called from the scheduler's event loop")
        if self._draining:
            logger.info("submit rejected: scheduler draining (origin={})", req.origin)
            raise SchedulerDrainingError("scheduler is draining; new turns are not accepted")
        policy = self._effective_busy(req)
        conversation_id = self._conversation_id(req)
        if conversation_id in self._stopping:
            raise SchedulerDrainingError("conversation is stopping; new turns are not accepted")
        lane = self._lanes.get(conversation_id)
        if lane is None:
            lane = Lane(self._runner, self._pools, self._sink, conversation_id, self._home)
            self._lanes[conversation_id] = lane
        handle = TurnHandle(lane, lane.submit(req, policy))
        # Lazy-start the reaper alongside the first lane (same pattern as the
        # lane worker); it self-terminates when no lanes remain.
        if self._reaper is None or self._reaper.done():
            self._reaper = self._loop.create_task(self._reap_loop(), context=self._home.copy())
        return handle

    def cancel_conversation(self, conversation_id: str) -> int:
        """/stop: cancel the running turn and drain the queue for a conversation's
        lane, returning how many turns were stopped (0 if no such lane exists).
        The spine-native equivalent of the bus drainer's per-session _handle_stop.
        """
        lane = self._lanes.get(conversation_id)
        return lane.cancel() if lane is not None else 0

    async def cancel_conversation_reported(
        self,
        conversation_id: str,
        *,
        cancel_children: Callable[[], Awaitable[int]] | None = None,
    ) -> int:
        """Stop work before reporting it, holding admission through child cleanup."""
        if conversation_id in self._stopping:
            raise SchedulerDrainingError("conversation is already stopping")
        self._stopping.add(conversation_id)
        try:
            lane = self._lanes.get(conversation_id)
            reports = []
            stopped = 0
            if lane is not None:
                # Cancellation cannot wait behind a blocked UI render barrier.
                stopped += lane.cancel(reports=reports)
                if (running := lane.running_future()) is not None:
                    reports.append(asyncio.shield(running))
            if cancel_children is not None:
                reports.append(cancel_children())
            try:
                results = await asyncio.wait_for(
                    asyncio.gather(*reports, return_exceptions=True), timeout=_STOP_REPORT_TIMEOUT_S
                )
            except TimeoutError:
                # The cancellation landed before this wait; only the UI's
                # acknowledgement is missing. Release the conversation instead
                # of leaving it closed for a page that never reads.
                logger.warning(
                    "stop on {}: delivery did not settle within {}s; releasing admission",
                    conversation_id,
                    _STOP_REPORT_TIMEOUT_S,
                )
                return stopped
            for result in results:
                if isinstance(result, BaseException):
                    raise result
            return stopped + (results[-1] if cancel_children is not None else 0)
        finally:
            self._stopping.remove(conversation_id)

    def running_turn(self, conversation_id: str) -> tuple[str, TurnHandle] | None:
        """The turn running on a conversation's lane, as its id and a handle,
        whoever submitted it; None when nothing there can still be cancelled.

        A handle rather than the lane's future, so a caller reaches the turn
        only through what every submitter gets: ``cancel`` ends the running
        turn and leaves queued work in place, and ``result`` waits without
        being able to cancel the future the worker resolves.
        """
        lane = self._lanes.get(conversation_id)
        running = lane.running_turn() if lane is not None else None
        if running is None:
            return None
        turn_id, fut = running
        return turn_id, TurnHandle(lane, fut)

    def has_inflight(self, conversation_id: str) -> bool:
        """True if a turn is currently running for this conversation's lane.
        The inbound gate uses this to submit a mid-turn message as
        BusyPolicy.INJECT instead of queuing a fresh turn.
        """
        lane = self._lanes.get(conversation_id)
        return lane is not None and lane.running_future() is not None

    def has_session_inflight(self, session_key: str) -> bool:
        """True if any lane of this session holds a turn: running, or queued and
        not yet started by its worker, which lags a submit by one loop tick.
        """
        return any(
            lane.running_session_key() == session_key or session_key in lane.queued_session_keys()
            for lane in self._lanes.values()
        )

    def is_busy(self, conversation_id: str) -> bool:
        """True while a conversation's lane still has a turn to run: one running,
        one queued, or an inject waiting to run as a turn of its own.

        Not ``has_inflight`` at a turn's end: from the moment the running turn
        stops until the worker resolves its future, that still reports the
        finished turn, and this reports only what waits behind it.
        """
        lane = self._lanes.get(conversation_id)
        return lane is not None and lane.busy()

    def has_running(self) -> bool:
        """True if any lane has a turn in flight, whatever its origin. The
        gateway's reload guard asks this: a cron or sentinel turn mid-tool is
        as much in flight as a user's."""
        return any(lane.running_future() is not None for lane in self._lanes.values())

    async def _reap_loop(self) -> None:
        # Self-terminating, like the lane worker: runs while there are lanes to
        # reclaim and exits when none remain; the next submit restarts it.
        while self._lanes:
            await asyncio.sleep(_SWEEP_INTERVAL)
            self._sweep(time.monotonic())

    async def shutdown(self, grace: float) -> None:
        """Drain the scheduler: seal it, cancel unstarted work, let running turns
        finish within grace, then cascade-cancel the stragglers. Every turn's
        future resolves on one of the four exit paths — shutdown resolves the
        unfinished ones as cancelled, so result() never hangs.
        """
        self._draining = True  # phase 1: seal — submit now fails fast
        for lane in self._lanes.values():
            lane.drain_pending()  # phase 2: clear queued + mailboxed work
        # Seal + drain run with no await between them, so unstarted work is
        # resolved atomically before the grace window lets a running turn finish
        # and fall its mailbox back to a fresh turn.
        if self._reaper is not None and not self._reaper.done():
            self._reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reaper  # await the cancellation so shutdown leaves it truly done
        running = [f for lane in self._lanes.values() if (f := lane.running_future()) is not None]
        if running:  # phase 3: grace window for in-flight turns
            await asyncio.wait(running, timeout=grace)
        for lane in self._lanes.values():  # phase 4: cascade-cancel the stragglers
            lane.cancel_running()
        survivors = [fut for fut in running if not fut.done()]
        if survivors:
            await asyncio.wait(survivors)

    def _effective_busy(self, req: TurnRequest) -> BusyPolicy:
        """Resolve the busy policy actually applied. INJECT and INTERRUPT are
        USER-only — a proactive origin must not interrupt or inject into a user's
        turn — so a non-USER request asking for either is demoted to APPEND. The
        demotion is logged with the requested and applied policy so "I asked for
        INTERRUPT, why nothing happened" is debuggable.
        """
        if req.busy is BusyPolicy.APPEND or req.origin is Origin.USER:
            return req.busy
        logger.info(
            "busy policy demoted: origin={} requested={} applied={}",
            req.origin,
            req.busy,
            BusyPolicy.APPEND,
        )
        return BusyPolicy.APPEND

    def _conversation_id(self, req: TurnRequest) -> str:
        return conversation_id(req)

    def _sweep(self, now: float) -> int:
        """Reap lanes idle (worker drained and gone) past _DEFAULT_IDLE_TTL; return
        how many were dropped. Synchronous and await-free, so it cannot interleave
        with the equally synchronous submit: a request can never vanish into a lane
        being reaped — submit runs either wholly before (lane active, skipped) or
        wholly after (a fresh lane is built). The atomicity is structural, not locked.
        """
        reaped = 0
        for conversation_id, lane in list(self._lanes.items()):
            idle = lane._idle_for(now)
            if idle is not None and idle >= _DEFAULT_IDLE_TTL:
                del self._lanes[conversation_id]
                reaped += 1
        return reaped
