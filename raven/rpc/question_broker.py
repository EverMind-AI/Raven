"""QuestionBroker — sync↔async ask-user round-trip keyed by conversation_id.

Generalizes :class:`ConfirmBroker` for the ``ask_user`` tool. The difference is
the key: a confirm mints its own ``request_id`` and that is the only handle the
caller has, whereas an ask_user round-trip is answered by an inbound channel
message whose only handle is the conversation_id. So the pending registry is
keyed by conversation_id; an internal request_id is still minted and carried in
the notification so a frontend that prefers to answer by request_id can.

Like ConfirmBroker it is transport-agnostic: constructed with a notification
emit callable (bound to ``RpcServer.send_frame`` in production), and every
fail-safe path (timeout, internal error, connection EOF via :meth:`cancel_all`,
and a surface that reports the question as undeliverable) resolves to the
prompt's ``default`` rather than raising — the agent loop must always get a
string back. A timeout is the one fail-safe that says so in its type
(:class:`TimedOutAnswer`), because the caller that renders the result must not
have to infer it from elapsed time. The one exit that raises is the caller's
own cancellation: a turn that was stopped has no loop left to hand a string to.

A batch answer is a separate concern from a single question's answer: a page
that renders a whole ``ask_user`` batch as one stepped form answers it in one
``clarify.respond``, but the tool loop on the other end still awaits the
batch's questions one at a time. So :meth:`reply` can carry the later
questions' answers alongside the current one, and the broker stashes them; the
loop's later :meth:`await_question` calls for the same conversation and batch
are then answered straight from the stash, with no further ``clarify.request``
round trip.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from loguru import logger

from raven.contracts.asking import TimedOutAnswer

SendFrame = Callable[[dict[str, Any]], Awaitable[None]]

DEFAULT_TIMEOUT_S = 600.0

CLARIFY_REQUEST_METHOD = "clarify.request"
"""The notification carrying a question to whatever surface is bound."""

CLARIFY_CLOSED_METHOD = "clarify.closed"
"""The notification retracting one. Named here beside the request rather than
spelled at each site, because a ``send_frame`` adapter has to tell them apart to
know what it can render."""


class QuestionUndeliverableError(Exception):
    """A ``send_frame`` adapter could not put the question in front of anyone.

    Raised rather than returned so the broker can tell "the surface refused
    it" apart from "nobody has answered yet": an adapter that swallowed the
    drop left the round-trip waiting out its whole budget on a question that
    was never rendered.
    """


@dataclass
class _PendingQuestion:
    future: asyncio.Future
    request_id: str
    default: str
    index: int
    questions: list[str]


@dataclass
class _Stash:
    """Later answers a surface gave while resolving the batch's earlier questions.

    ``questions`` is the batch's question texts (the same list every pending
    question in the batch carries), and ``answers[i]`` is that batch position's
    answer, or ``None`` once a stashed answer has been handed out -- a retry of
    the same question then falls through to a normal round trip rather than
    replaying it.
    """

    questions: list[str]
    answers: list[str | None]


class QuestionBroker:
    """Emits ``clarify.request`` notifications and awaits the answer.

    Keyed by conversation_id: at most one question may be pending per
    conversation, because a single turn is serial and cannot ask twice
    concurrently.
    """

    def __init__(self, send_frame: SendFrame, *, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        self._send_frame = send_frame
        # The budget belongs to the surface, not to the caller: a chat channel
        # and a rendered page wait out a silent user very differently. Callers
        # may still override per question, which is what lets one batch share
        # a single deadline across several round-trips.
        self.default_timeout_s = timeout_s
        self._pending: dict[str, _PendingQuestion] = {}
        # Reverse index request_id -> conversation_id so :meth:`reply` can
        # accept either handle.
        self._by_request: dict[str, str] = {}
        # A surface's answers for a batch's later questions, stashed at the
        # earlier question's reply and consulted by the later await_question
        # calls -- see the module docstring.
        self._stash: dict[str, _Stash] = {}
        # Kept by reference: asyncio holds only a weak reference to a task, and
        # an unrefed one can be collected mid-send.
        self._close_tasks: set[asyncio.Task] = set()

    async def await_question(
        self,
        conversation_id: str,
        *,
        prompt: str,
        choices: list[str] | None = None,
        default: str = "",
        timeout_s: float | None = None,
        header: str = "",
        recommended: str = "",
        multi_select: bool = False,
        index: int = 0,
        total: int = 1,
        batch: list[dict[str, Any]] | None = None,
    ) -> str:
        """Emit a ``clarify.request`` and await the matching answer.

        Returns ``default`` on EOF (:meth:`cancel_all`), an undeliverable
        question, or any internal error, and as a :class:`TimedOutAnswer` when
        this call's own wait times out -- the type says which exit it was, so a
        caller never has to reconstruct the reason from a later clock read.
        Raises only ``CancelledError``, and only when a cancellation of the
        calling task arrives while this wait is pending.

        ``timeout_s`` of ``None`` takes :attr:`default_timeout_s`, and is echoed
        in the notification so a surface can show how long the question
        stands. ``recommended`` is the option label to mark, and
        ``multi_select`` whether more than one may be chosen. ``header``,
        ``index``, ``total`` and ``batch`` describe the question's place in a
        batch so a surface can render the whole set and its progress while
        still collecting one answer at a time.

        Before anything is sent, a stash left by an earlier :meth:`reply` in
        this batch is checked: at ``index == 0`` any stash for this
        conversation is dropped (a new batch, or a lone question, invalidates
        whatever a previous batch left behind); past that, a stash whose
        question text at this index matches ``prompt`` and still holds an
        answer is consumed and returned directly, with no ``clarify.request``
        emitted and no pending question registered. A mismatch on any of
        those counts drops the stash and falls through to the normal round
        trip below.

        A turn is serial, so a second pending question for the same
        conversation is a programming error: we drop the stale one (fail-safe
        to its default) and replace it, logging the overlap.
        """
        batch_questions = [str(entry.get("question", "")) for entry in batch] if batch else [prompt]
        if index == 0:
            self._stash.pop(conversation_id, None)
        else:
            stash = self._stash.get(conversation_id)
            if (
                stash is not None
                and index < len(stash.questions)
                and stash.questions[index] == prompt
                and index < len(stash.answers)
                and stash.answers[index] is not None
            ):
                stashed_answer = stash.answers[index]
                stash.answers[index] = None
                if index == total - 1:
                    self._stash.pop(conversation_id, None)
                return stashed_answer or default
            self._stash.pop(conversation_id, None)

        existing = self._pending.get(conversation_id)
        if existing is not None:
            logger.error(
                "question_broker: overlapping question for conversation {}; fail-safing the stale one",
                conversation_id,
            )
            self._by_request.pop(existing.request_id, None)
            if not existing.future.done():
                existing.future.set_result(existing.default)

        request_id = uuid4().hex
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        self._pending[conversation_id] = _PendingQuestion(
            future=future, request_id=request_id, default=default, index=index, questions=batch_questions
        )
        self._by_request[request_id] = conversation_id
        if timeout_s is None:
            timeout_s = self.default_timeout_s
        task = asyncio.current_task()
        # The count is cumulative: a task that swallowed an earlier cancellation
        # carries it for the rest of its life. Remember where this wait started,
        # so only a cancellation that arrives while it is pending counts as its
        # own; an old count must not turn someone else's cancelled future into
        # the calling task's cancellation.
        cancels_before = task.cancelling() if task is not None else 0
        answered = False
        try:
            # ``clarify.request`` is the ui-tui frontend's existing multi-choice
            # prompt contract ({question, choices, request_id} -> ClarifyPrompt ->
            # clarify.respond); the broker reuses it. conversation_id is carried
            # for the gateway channel route (the frontend ignores extra keys).
            await self._send_frame(
                {
                    "jsonrpc": "2.0",
                    "method": CLARIFY_REQUEST_METHOD,
                    "params": {
                        "conversation_id": conversation_id,
                        "request_id": request_id,
                        "question": prompt,
                        "choices": choices or [],
                        "header": header,
                        "recommended": recommended,
                        "multi_select": multi_select,
                        "timeout_s": timeout_s,
                        "index": index,
                        "total": total,
                        "batch": batch if batch is not None else [{"question": prompt, "header": header}],
                    },
                }
            )
            answer = await asyncio.wait_for(future, timeout_s)
            answered = True
            return answer
        except asyncio.TimeoutError:
            return TimedOutAnswer(default)
        except asyncio.CancelledError:
            # A stopped turn is not an unanswered question. Answered with the
            # default, the cancellation ended here and the turn went on: the
            # model read "the user did not answer" and carried on with its own
            # recommendation -- or asked again -- while the person who pressed
            # stop believed it had stopped. Only a cancellation
            # aimed at this task propagates; the future being cancelled by
            # someone else is still a question that went unanswered.
            if task is not None and task.cancelling() > cancels_before:
                raise
            return default
        except QuestionUndeliverableError as exc:
            # Expected, not exceptional: the conversation has no live surface.
            # warning, not exception, so a routine drop leaves no stack trace.
            logger.warning(
                "question_broker: question for {} is undeliverable ({}); failing safe to the default",
                conversation_id,
                exc,
            )
            return default
        except Exception:  # noqa: BLE001 — fail-safe: the loop needs a string back
            logger.exception("question_broker: await_question failed for {}", conversation_id)
            return default
        finally:
            # Only retract our own entry: an overlapping question may have
            # already replaced it under the same conversation_id.
            current = self._pending.get(conversation_id)
            if current is not None and current.request_id == request_id:
                self._pending.pop(conversation_id, None)
            self._by_request.pop(request_id, None)
            if not answered:
                self._close(conversation_id, request_id)

    def _close(self, conversation_id: str, request_id: str) -> None:
        """Tell the surface a question can no longer be answered.

        Only the unanswered exits need it: a surface that sent an answer has
        already dropped its own prompt, and closing then would race the next
        question's request. Mirrors ``approval.closed``, which exists because a
        frontend timer is best-effort and every backend outcome has to be told.

        Spawned rather than awaited from the ``finally``: one of those exits is a
        cancelled turn, and awaiting while the calling task unwinds a
        cancellation raises ``CancelledError`` again -- costing the notification,
        and on the fail-safe exits the default the agent loop is waiting for.
        """
        frame = {
            "jsonrpc": "2.0",
            "method": CLARIFY_CLOSED_METHOD,
            "params": {"conversation_id": conversation_id, "request_id": request_id},
        }
        try:
            task = asyncio.get_running_loop().create_task(self._send_frame(frame))
        except RuntimeError:
            # No running loop: the process is going down and so is the surface.
            return
        self._close_tasks.add(task)
        task.add_done_callback(self._forget_close)

    def _forget_close(self, task: asyncio.Task) -> None:
        self._close_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning("question_broker: clarify.closed was not delivered: {}", task.exception())

    def pending_count(self) -> int:
        """How many conversations are blocked on a question right now."""
        return len(self._pending)

    def pending_req(self, conversation_id: str) -> str | None:
        """Return the pending request_id for a conversation, else ``None``."""
        pending = self._pending.get(conversation_id)
        return pending.request_id if pending is not None else None

    def reply(self, key: str, answer: str, *, answers: list[str] | None = None, close: bool = False) -> bool:
        """Resolve a pending question by conversation_id OR request_id.

        Idempotent: unknown key / already-resolved → ``False``, and in that
        case ``answers`` is not stashed either -- there is no pending index to
        anchor it to.

        ``answers`` is the surface's whole-batch answers, aligned with the
        pending question's batch; when it reaches past the question just
        answered, the later positions are stashed for this conversation so
        the batch's later :meth:`await_question` calls can consume them
        without another round trip.

        ``close`` is for an answer that did not come from the prompt the
        question drew -- a message typed into the main composer. That prompt
        drops itself only when it is the one answering, so it is sent the same
        ``clarify.closed`` an unanswered question gets; without it the settled
        question stays on screen, still offering choices that go nowhere.
        """
        conversation_id = key if key in self._pending else self._by_request.get(key)
        if conversation_id is None:
            return False
        pending = self._pending.get(conversation_id)
        if pending is None or pending.future.done():
            return False
        pending.future.set_result(answer)
        if close:
            self._close(conversation_id, pending.request_id)
        if answers is not None and len(answers) > pending.index + 1:
            self._stash[conversation_id] = _Stash(questions=list(pending.questions), answers=[str(a) for a in answers])
        return True

    def cancel_all(self) -> None:
        """Fail-safe every pending question to its default (connection EOF)."""
        for pending in list(self._pending.values()):
            if not pending.future.done():
                pending.future.set_result(pending.default)
        self._stash.clear()


class RoutingQuestionBroker:
    """Routes each question to one of two brokers by its conversation key.

    The gateway hosting the page runs two question surfaces over one shared
    AgentLoop: the page renders questions for its own ``tui:*`` sessions, the
    IM channels render everything else. ``AskUserTool.set_broker`` is a single
    process-wide handle, so binding either broker directly is last-write-wins
    and one surface swallows the other's questions. This shim is what gets
    bound instead: ``await_question`` dispatches on the conversation key's
    channel prefix (page sessions are ``tui:<chat_id>``, and a direct-chat
    lane keeps that prefix -- see ``raven.spine.turn.direct_lane``), while
    ``pending_req`` / ``reply`` consult both so an answer resolves wherever
    the question is actually pending.
    """

    def __init__(
        self,
        page: QuestionBroker,
        channel: QuestionBroker,
        *,
        page_prefix: str = "tui:",
        channel_route: Callable[[str], bool | None] | None = None,
    ) -> None:
        self._page = page
        self._channel = channel
        self._page_prefix = page_prefix
        self._channel_route = channel_route

    def _route(self, conversation_id: str) -> QuestionBroker | None:
        if self._channel_route is not None:
            # None refuses an expired turn instead of redirecting its question.
            channel = self._channel_route(conversation_id)
            if channel is None:
                return None
            if channel:
                return self._channel
        return self._page if conversation_id.startswith(self._page_prefix) else self._channel

    def pending_count(self) -> int:
        return self._page.pending_count() + self._channel.pending_count()

    async def await_question(
        self,
        conversation_id: str,
        *,
        prompt: str,
        choices: list[str] | None = None,
        default: str = "",
        timeout_s: float | None = None,
        header: str = "",
        recommended: str = "",
        multi_select: bool = False,
        index: int = 0,
        total: int = 1,
        batch: list[dict[str, Any]] | None = None,
    ) -> str:
        broker = self._route(conversation_id)
        if broker is None:
            return default
        return await broker.await_question(
            conversation_id,
            prompt=prompt,
            choices=choices,
            default=default,
            timeout_s=timeout_s,
            header=header,
            recommended=recommended,
            multi_select=multi_select,
            index=index,
            total=total,
            batch=batch,
        )

    def pending_req(self, conversation_id: str) -> str | None:
        return self._page.pending_req(conversation_id) or self._channel.pending_req(conversation_id)

    def reply(self, key: str, answer: str, *, answers: list[str] | None = None, close: bool = False) -> bool:
        return self._page.reply(key, answer, answers=answers, close=close) or self._channel.reply(
            key, answer, answers=answers, close=close
        )

    def cancel_all(self) -> None:
        self._page.cancel_all()
        self._channel.cancel_all()


__all__ = ["DEFAULT_TIMEOUT_S", "QuestionBroker", "QuestionUndeliverableError", "RoutingQuestionBroker", "SendFrame"]
