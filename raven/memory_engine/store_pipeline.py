"""Off-turn delivery of finished turns to the plugin :class:`MemoryBackend`.

The turn hands a slice over and returns; everything after that -- ordering,
retries, bounds, and what shutdown does with whatever is left -- lives here.
Indexing latency belongs to this module, not to the user's input box.

The per-session deques here are not Lanes (CONTEXT.md reserves that word for
the spine's scheduling domains): nothing in this module schedules a turn.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from typing import Any, NamedTuple

from loguru import logger

from raven.observability import semconv
from raven.tracing import trace

# How many turns' worth of unindexed writes one session may hold before the
# oldest is dropped. Bounded because a slow memory service must not be able to
# grow a backlog behind a fast typist.
MAX_QUEUED: int = 64
# Ceiling on unindexed writes across every session, and on how many of them may
# be on the wire at once. Per-session bounds alone are not a bound: a gateway
# fielding N chats multiplies them, so a slow backend became N concurrent
# requests and N times the extraction fan-out. The concurrency figure is the
# global in-flight cap this pipeline replaced, kept at its old value.
MAX_TOTAL_QUEUED: int = 256
MAX_CONCURRENCY: int = 4
# One record gets this much wall-clock time across every attempt and backoff.
# A backend timeout is a per-call limit, so applying it afresh on each retry
# let five attempts hold a session's queue for more than five times as long.
RECORD_TIMEOUT_S: float = 360.0
# How long ``drain`` waits on workers it has already cancelled, after their own
# budget ran out. Short because nothing is riding on it: the writes are lost
# either way and are counted below regardless, so this only buys the tidy
# collection of a worker that was about to stop anyway.
_LEFTOVER_COLLECT_S: float = 1.0
# Backoff between retries of one record. Retries are serial per session, so a
# long tail here blocks that session's later writes -- the total must stay well
# under a conversation's natural gap.
BACKOFF_S: tuple[float, ...] = (2.0, 5.0, 15.0, 30.0)


class _RecordBudgetExhaustedError(Exception):
    """The record's shared wall-clock budget was already spent by its start.

    A class of its own so the handler can tell a deadline *this* module owns
    from one a backend raised for its own per-call limit. Both arrive as
    ``TimeoutError`` otherwise, and the second -- a third-party backend's own
    timeout, with a traceback worth reading -- was reported as the first with
    that traceback dropped.
    """


def _budget_reason() -> str:
    """The one wording for "the record's own 360s was spent"."""
    return f"backend.store exceeded the {RECORD_TIMEOUT_S:g}s record budget"


def _what_happens_next(delay: float | None, remaining: float) -> str:
    """The tail of a failure log: whether this record still has an attempt left.

    The failure line is printed from inside the handler, before the loop decides
    to retry, so it used to promise "plugin-side indexing will be retried" on
    the last attempt too -- and the give-up warning followed it on the same
    record, one line later, with nothing retried. A log that says both is worse
    than either alone: the reader cannot tell which of the two happened.

    ``delay`` is None on the last iteration of the attempt list, and a spent
    record budget ends the loop even when a backoff is left, so both mean no
    further attempt. The two branches say the same thing the give-up line does,
    rather than a second, different account of it.
    """
    if delay is None or remaining <= 0:
        return "no further attempt will be made"
    return "plugin-side indexing will be retried"


class _Record(NamedTuple):
    """One queued turn plus the trace context it was enqueued under.

    The worker outlives the turn that spawned it, so the contextvars snapshot
    it was forked with names the wrong turn from the second record onwards --
    each record has to carry its own. ``backend`` is bound the same way: the
    turn was produced against that backend, and a live switch between enqueue
    and the write must not move it to the other store.
    """

    messages: list[dict]
    trace_ctx: Any
    backend: Any


class DrainOutcome(NamedTuple):
    """What a teardown drain leaves behind, split by whether its fate is known.

    ``lost`` will never be indexed: shed at admission, given up on after every
    retry, or still queued when the budget ran out. Every one of those was
    refused or never offered, so the loss is observed rather than inferred.

    ``in_flight`` was inside the backend call when the drain cancelled its
    worker, and how far it got is not observable from here: the request may
    have been transmitted and be finishing at the service, or the cancellation
    may have unwound it before anything left. Both happen. An EverOS extraction
    was measured landing 34-48s after the drain gave up, which is the first
    case; a backend that persists only after an await, cancelled mid-await, is
    the second and writes nothing.

    They are reported apart because they are different claims, not because one
    is success. Counting ``in_flight`` as lost told the user a turn was gone
    while it was being indexed; counting it as landed tells them it is safe
    when it may not be. Callers must say neither.
    """

    lost: int
    in_flight: int


class StorePipeline:
    """Per-session serial delivery of turns to a :class:`MemoryBackend`.

    Serial per session because the EverOS write is an append followed by a
    flush: running one session's turns concurrently lets a later turn's flush
    overtake an earlier turn's append, and the extraction then reads a
    conversation with a hole in it.

    ``on_ok`` / ``on_failure`` are the host's health signals. They fire once
    per record, never once per retry -- the alarm behind them counts turns
    whose write failed, and a record burning its retries is still one turn.
    """

    def __init__(
        self,
        get_backend: Callable[[], Any | None],
        *,
        on_ok: Callable[[], None],
        on_failure: Callable[[str], None],
    ) -> None:
        self._get_backend = get_backend
        self._on_ok = on_ok
        self._on_failure = on_failure
        self._queues: dict[str, deque[_Record]] = {}
        self._workers: dict[str, asyncio.Task] = {}
        self._stopping = asyncio.Event()
        # The record a worker has taken off its queue but not finished. It is
        # in neither the queue nor the completed count, so without this a
        # teardown that times out under-reports what it lost by one per worker.
        self._active: dict[str, _Record] = {}
        self._slots = asyncio.Semaphore(MAX_CONCURRENCY)
        # Sessions whose record is inside the backend call right now. ``drain``
        # reads this before it cancels anything: the cancellation unwinds that
        # call, and the unwinding clears the very marks it needs to count.
        self._in_flight: set[str] = set()
        self._dropped = 0

    @property
    def dropped(self) -> int:
        """Turns that will never be indexed: given up on, shed, or abandoned."""
        return self._dropped

    def _outstanding(self) -> int:
        """Turns admitted and not yet settled.

        Counts records a worker has taken but not finished, not just the ones
        still in a deque. A worker pops before it waits for a concurrency slot,
        so a queue-only count reads zero exactly when the backlog is at its
        worst: N sessions each hand their record to a worker that then parks on
        the semaphore, and the ceiling never fires.
        """
        return sum(len(q) for q in self._queues.values()) + len(self._active)

    def _records_for(self, backend: Any) -> int:
        """Queued or in-flight records bound to ``backend`` (not yet settled)."""
        queued = sum(1 for q in self._queues.values() for record in q if record.backend is backend)
        return queued + sum(1 for record in self._active.values() if record.backend is backend)

    async def settle_backend(self, backend: Any, *, timeout: float | None = None) -> bool:
        """Wait until no record bound to ``backend`` is queued or in flight.

        A replaced backend may only be stopped after this returns True (or
        after the records finish on their own): its worker is still writing
        turns that were produced against it, and ``stop`` closes the HTTP
        client under them. A finite ``timeout`` answers False and leaves the
        records to drain in their own time; ``None`` waits for them, for a
        caller with nothing else to do.

        Polled rather than event-driven: the wait is a switch's, not a hot
        path, and a signal would need a per-backend condition whose registry
        outlives the backend it names -- the same stale-entry problem the
        rebind exists to avoid.
        """
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while self._records_for(backend):
            if deadline is None:
                await asyncio.sleep(0.05)
                continue
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            await asyncio.sleep(min(0.05, remaining))
        return True

    def _shed(self, reason: str) -> None:
        self._dropped += 1
        self._on_failure(reason)
        logger.warning("backend.store shed an unindexed turn: {}", reason)

    def enqueue(self, session_key: str, messages_slice: list[dict]) -> None:
        """Take a finished turn. Synchronous by contract -- never awaits the backend.

        At most one turn is shed per call. The two ceilings are checked as
        alternatives, not in sequence: when a session is at its own limit the
        ``deque`` evicts on append, and that eviction already frees a global
        slot, so taking the global branch as well would cost two stored turns
        to admit one.
        """
        backend = self._get_backend()
        if backend is None:
            return
        if not messages_slice:
            return
        # Admission runs before the session key is retained. Creating the
        # deque first left one behind on every refusal, and refused traffic is
        # exactly the high-cardinality kind: a wedged backend plus a thousand
        # new chats left a thousand empty entries that nothing prunes and that
        # every later scan walks.
        q = self._queues.get(session_key)
        if q is not None and len(q) == q.maxlen:
            # The append below evicts this queue's oldest. That is this call's
            # one victim.
            self._shed(f"session {session_key} is at its queue limit of {MAX_QUEUED}")
        elif self._outstanding() >= MAX_TOTAL_QUEUED:
            if q is None:
                # A session never seen before costs a queue and a worker on top
                # of the record, so admitting one at the ceiling bounds records
                # while leaving the rest unbounded -- a burst of new chats in a
                # single loop iteration allocated a task apiece before any of
                # them could run. It also starves whoever is already here:
                # replacement means the newest arrival always wins.
                self._shed(
                    f"the write backlog is at its global ceiling of {MAX_TOTAL_QUEUED}; "
                    "refusing a turn from a session not already being served"
                )
                return
            # Shed from whichever session is furthest behind rather than from
            # this one: the backlog belongs to the queue that grew it.
            longest = max(self._queues.values(), key=len)
            if longest:
                longest.popleft()
                self._shed(f"the write backlog is at its global ceiling of {MAX_TOTAL_QUEUED}")
            else:
                # Every outstanding turn is already being written, so there is
                # nothing evictable. Refusing the newcomer is the only way to
                # hold the ceiling; growing past it is what the ceiling exists
                # to prevent.
                self._shed(
                    f"the write backlog is at its global ceiling of {MAX_TOTAL_QUEUED} "
                    "with every outstanding turn already in flight"
                )
                return
        if q is None:
            q = self._queues[session_key] = deque(maxlen=MAX_QUEUED)
        q.append(_Record(messages_slice, trace.current(), backend))
        if session_key not in self._workers:
            self._workers[session_key] = asyncio.create_task(self._worker(session_key))

    async def _worker(self, session_key: str) -> None:
        """Drain one session's records in order.

        No await point separates the ``while`` test from the ``finally``, and
        ``enqueue`` is synchronous, so a record can never be stranded by
        arriving while this worker is on its way out. The queue prune in the
        ``finally`` depends on that too: an edit that inserts an await there
        would lose records rather than merely delay them.
        """
        q = self._queues[session_key]
        try:
            while q:
                record = q.popleft()
                self._active[session_key] = record
                announced = False
                record_deadline = asyncio.get_running_loop().time() + RECORD_TIMEOUT_S
                # How many times this record actually reached ``store()``.
                # Counted rather than read off ``attempt``: an iteration the
                # budget cancelled before the call is an enumeration step but
                # not a try, and reporting it as one told the user about a call
                # that never happened.
                calls = 0
                for attempt, delay in enumerate((*BACKOFF_S, None)):
                    landed = False
                    reason = "the backend reported the write did not land"
                    # ``asyncio.timeout`` surfaces our own deadline as the same
                    # TimeoutError a backend raises for its own per-call limit,
                    # so the handler asks the timer which clock fired rather
                    # than trusting the exception type.
                    budget: asyncio.Timeout | None = None
                    try:
                        remaining = record_deadline - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            raise _RecordBudgetExhaustedError
                        async with asyncio.timeout(remaining) as budget:
                            # The slot covers the request only. Holding it across
                            # a backoff would let one wedged session starve every
                            # other one out of the global budget.
                            async with self._slots:
                                with trace.use_context(record.trace_ctx):
                                    self._in_flight.add(session_key)
                                    try:
                                        remaining = record_deadline - asyncio.get_running_loop().time()
                                        if remaining <= 0:
                                            raise _RecordBudgetExhaustedError
                                        calls += 1
                                        landed = await self._store_once(
                                            session_key,
                                            record.messages,
                                            record.backend,
                                            attempt=attempt,
                                            timeout_s=remaining,
                                        )
                                    finally:
                                        self._in_flight.discard(session_key)
                    except _RecordBudgetExhaustedError:
                        reason = _budget_reason()
                    except TimeoutError:
                        if budget is not None and budget.expired():
                            # The record's own deadline, not the backend's: the
                            # call was still outstanding when the 360s ran out.
                            reason = _budget_reason()
                        else:
                            # The backend gave up on its own per-call limit.
                            # That is a failure of its own with its own
                            # traceback, and calling it the record budget hid
                            # both.
                            reason = (
                                "the backend timed out on its own call limit before the "
                                f"{RECORD_TIMEOUT_S:g}s record budget was spent"
                            )
                            logger.exception(
                                "backend.store raised TimeoutError on its own limit for session "
                                "{}; turn data preserved in session log; {}",
                                session_key,
                                _what_happens_next(
                                    delay,
                                    record_deadline - asyncio.get_running_loop().time(),
                                ),
                            )
                    except Exception as e:  # noqa: BLE001 - the turn must survive a failed index
                        reason = str(e)
                        logger.exception(
                            "backend.store failed for session {}; turn data preserved in session log; {}",
                            session_key,
                            _what_happens_next(
                                delay,
                                record_deadline - asyncio.get_running_loop().time(),
                            ),
                        )
                    if landed:
                        self._on_ok()
                        break
                    if not announced:
                        self._on_failure(reason)
                        announced = True
                    if delay is None:
                        self._dropped += 1
                        logger.warning(
                            "backend.store gave up on a turn for session {} after {} attempts; "
                            "the turn stays in the session log but is not indexed",
                            session_key,
                            calls,
                        )
                        break
                    remaining = record_deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        self._dropped += 1
                        logger.warning(
                            "backend.store gave up on a turn for session {} after {} attempts "
                            "because its {}s record budget was exhausted; the turn stays in the "
                            "session log but is not indexed",
                            session_key,
                            calls,
                            RECORD_TIMEOUT_S,
                        )
                        break
                    try:
                        await asyncio.wait_for(self._stopping.wait(), timeout=min(delay, remaining))
                    except asyncio.TimeoutError:
                        continue
                    self._dropped += 1
                    break
                # Reached only when the record is settled -- landed, given up
                # on, or abandoned at shutdown. A cancelled worker leaves its
                # entry behind on purpose, so the drain can count it.
                self._active.pop(session_key, None)
        finally:
            self._workers.pop(session_key, None)
            if not q:
                self._queues.pop(session_key, None)

    @trace.instrument("memory.store", extract=semconv.memory_store)
    async def _store_once(
        self,
        session_key: str,
        messages_slice: list[dict],
        backend: Any,
        *,
        attempt: int,
        timeout_s: float,
    ) -> bool:
        """One attempt at one write, kept separate as the ``memory.store`` span
        boundary: a span per attempt, rather than one span covering a record's
        retries and the backoff waits between them.

        ``backend`` is the one captured when the record was enqueued, not
        whatever the loop serves now: a live switch must not retry an old
        turn's write against the new store.

        EverOS uses ``attempt == 0`` to advance its flush cadence and stamp
        rows without a timestamp. A retry reuses that state so the backend
        handles it as the same record.

        ``timeout_s`` is what's left after waiting for a concurrency slot and
        any earlier calls and backoffs. A backend can cap its own call timeout
        so it can report its own failure before the outer deadline cancels the
        call. When time or attempts run out, the worker gives up on indexing
        the turn and leaves it in the session log.
        """
        # Only an explicit False is a failure: a backend that returns nothing
        # never claimed the write was lost.
        return (
            await backend.store(
                session_key,
                messages_slice,
                metadata={"attempt": attempt, "timeout_s": timeout_s},
            )
            is not False
        )

    async def drain(self, timeout: float) -> DrainOutcome:
        """Settle what is outstanding and report what is left behind.

        Retries are cut short first: a worker parked in a backoff is doing
        nothing, and would otherwise spend the whole budget asleep while the
        user waits on a quit they already asked for.
        """
        self._stopping.set()
        workers = {t for t in self._workers.values() if not t.done()}
        if workers:
            await asyncio.wait(workers, timeout=timeout)
        # A worker still running here is inside a request that outlived the
        # budget. Cancel and collect it rather than leaving it: the caller
        # closes the backend's HTTP client next, and a request still in flight
        # against a closed client fails as a transport error nobody reads.
        leftover = {t for t in self._workers.values() if not t.done()}
        # Counted before the collect below, not merely before ``cancel``: the
        # cancellation only unwinds the backend call once this coroutine yields,
        # and the ``finally`` it unwinds through clears exactly these marks. A
        # count taken after that await reads zero for every record in flight.
        in_flight = len(self._in_flight)
        for task in leftover:
            task.cancel()
        if leftover:
            # Bounded like the wait above, and for the same reason: `cancel`
            # only schedules the cancellation, so a store that suppresses it
            # would hold this gather -- and the host teardown awaiting this
            # drain -- for as long as its own request runs. Collecting the
            # results is worth a moment; waiting out a worker that will not
            # stop is the hang this whole path is built to avoid.
            done, _ = await asyncio.wait(leftover, timeout=_LEFTOVER_COLLECT_S)
            for task in done:
                if not task.cancelled():
                    task.exception()
        # Anything still queued, plus whatever each cancelled worker had
        # already taken off its queue, was never going to be written -- except
        # the records that were inside the backend call, whose fate this side
        # cannot see. Those are held out of the count rather than reported as
        # written: an unobserved outcome is not a loss, and it is not a win.
        abandoned = sum(len(q) for q in self._queues.values()) + len(self._active)
        if abandoned:
            self._dropped += max(0, abandoned - in_flight)
            self._active.clear()
        return DrainOutcome(lost=self._dropped, in_flight=in_flight)
