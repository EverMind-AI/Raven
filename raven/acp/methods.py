"""The ACP methods raven answers, and how each maps onto an existing RPC call.

Every handler here goes through ``Dispatcher.dispatch`` rather than importing the
handler it wants. That is deliberate: ``turn.send`` / ``turn.cancel`` /
``turn.subscribe`` / ``fs.upload`` are already assembled, already validated
against their pydantic models, and already carry the guards (model availability,
one turn per lane, the upload size limit) that a second call path would have to
grow its own copy of. The cost is one dict round trip per call, against a turn
that takes seconds.

Two rules run through the whole file:

* **Tolerant inbound.** Unknown params are ignored, a wrongly-typed
  ``protocolVersion`` is read for intent, and an unknown method is *answered*
  rather than dropped. The spec asks for this, and the failure it prevents is the
  worst one available: a client left waiting on a promise nothing will resolve.
* **A prompt is never answered with a JSON-RPC error.** Whatever happens to the
  turn -- refused before it started, failed halfway, cancelled -- the client gets
  a ``stopReason``, with the explanation as message content. Measured on
  codex-acp from the other direction: an error in reply to a turn-shaped request
  makes clients tear down the whole turn.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import mimetypes
import os
import time
from collections.abc import Callable
from itertools import count
from typing import Any
from urllib.parse import urlparse
from urllib.request import url2pathname
from uuid import uuid4

from loguru import logger

from raven.acp import protocol
from raven.acp.capabilities import ClientCapabilities, initialize_result
from raven.acp.config_options import MODEL_OPTION_ID, model_option, set_model
from raven.acp.modes import SessionModes, build_session_modes
from raven.acp.replay import replay
from raven.acp.updates import AcpSession, TurnAlreadyRunningError, UpdateTranslator
from raven.agent import turn_report
from raven.agent.tools import background_exec
from raven.config import load_config
from raven.config.schema import DEFAULT_MAX_BACKGROUND_HOLD_SECONDS
from raven.home import is_subagent_process
from raven.providers.usage import reported_cost
from raven.security import redact
from raven.session.manager import BUDGET_STOP_TURN_AT, OUTPUT_LIMIT_TURN_AT
from raven.spine.turn import TurnReport

# Methods in the stable manifest that raven does not serve yet. Answered with
# method-not-found, which is the same answer an unknown name gets -- the
# distinction is kept here only so a reader can see the difference between "not
# in the protocol" and "not built yet".
UNIMPLEMENTED_METHODS = frozenset(
    {
        "logout",
    }
)

AVAILABLE_COMMANDS: tuple[tuple[str, str], ...] = (
    (
        "playbook",
        "Run a stored orchestration (playbook library) for a reusable procedure, or list the library.",
    ),
    ("cron", "Schedule a recurring task for raven, or show the scheduled jobs."),
    ("sentinel", "Inspect proactive observations and scheduled nudges."),
    ("sessions", "List, resume, fork, export or delete sessions."),
    ("tracing", "Open the local tracing dashboard or compact audit artifacts."),
)
"""The command menu an editor shows for this agent.

A deliberate white-list, not a reflection of the Typer app: the CLI surface
includes verbs whose meaning is internal to a terminal (`acp`, `gateway`
plumbing) or that a command panel has no business offering as a quick action,
and reflecting it would put those in front of a reader and drift with every new
verb. These five are the user-facing actions raven can start or inspect from a
conversation; each is announced once per session as
``available_commands_update``."""

# Notifications that are safe to receive and correct to ignore. ``$/cancel_request``
# is protocol-level and explicitly optional: the spec says a receiver MAY act on
# it, and a request it would have cancelled is answered -32800 by whoever owns
# that request rather than here.
IGNORED_NOTIFICATIONS = frozenset({protocol.CANCEL_REQUEST_METHOD})


# Keys the internal dispatcher attaches that must not leave the process. The
# traceback tail is twelve lines of absolute paths -- and sometimes of argument
# values -- which is diagnostic on a log line and a disclosure in an editor's
# transcript. The reason string beside it is kept, because it is what a client
# can actually show.
_PRIVATE_ERROR_KEYS = frozenset({"traceback_tail", "traceback", "stack"})


def sanitise_error_data(data: Any) -> Any:
    """What may leave the process from an internal error's ``data``.

    Two removals, both measured. The traceback tail goes because every internal
    dispatcher error carries one and it names the filesystem it ran on. Whatever
    survives is then run through the redaction table, because an exception message
    routinely quotes the argument that caused it -- and for ``exec`` that argument
    is a command line.
    """
    if not isinstance(data, dict):
        return redact.redact_value(data)
    kept = {key: value for key, value in data.items() if key not in _PRIVATE_ERROR_KEYS}
    return redact.redact_value(kept) or None


#: The ``metadata["observers"]`` entry a turn's hooks fill for the ACP client.
#: The loop files the observers stash onto the turn's last substantive
#: assistant message (loop_hooks paper); whatever sits under this key there is
#: answered back as the prompt response's ``_meta``, the field the ACP schema
#: reserves for an agent's own metadata.
ACP_META_OBSERVER = "acp_meta"

#: The one ``acp_meta`` key this layer acts on instead of passing along
#: (loop_hooks paper, ``metadata``): a turn that ended normally but says the
#: agent's work goes on -- it armed a wake that will run a later turn on this
#: session. The prompt that carried it is held open until a later turn ends
#: without the key, so a client that reads ``end_turn`` as "finished" (a DAG
#: judging its node) is not told so while the agent is still on the job.
HOLD_TURN_META = "raven.holdTurn"

#: How often a held prompt asks whether its background work is gone.
BACKGROUND_POLL_S = 2.0
#: The longest a prompt may stay held for background work when the turn named
#: no deadline of its own. ACP sessions carry no wall clock by default, so
#: without this a command that never exits would hold the prompt -- and the
#: heartbeat meant to keep the wait observable -- for the life of the process.
#: Half an hour is long enough for the builds and downloads that adopt work,
#: and short enough that a wedged command cannot own a prompt forever. The
#: schema default is the one source; this is the fallback a caller that injects
#: no config gets.
MAX_BACKGROUND_HOLD_S = float(DEFAULT_MAX_BACKGROUND_HOLD_SECONDS)
#: How often a held prompt says it is alive, as a ``tool_call_update`` on the
#: one call that stands for the wait. Well inside the ten minutes raven's own
#: client gives a running node before it reports a stall.
HOLD_HEARTBEAT_S = 60.0


class AcpMethodError(Exception):
    """A JSON-RPC error to answer one request with."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def _engine_workspace() -> str | None:
    """The workspace path this process's workdir gate answers for, if it can be read.

    Read through the same ``load_config`` the gate itself reads
    (``_validated_cwd``), so the value a parent is told is the one the session
    will be held to. None when the config cannot be read: the handshake must
    not fail, and a client that gets no answer keeps the route it had.
    """
    from raven.config import load_config

    try:
        return str(load_config().workspace_path)
    except Exception:  # noqa: BLE001 - a handshake must not fail over this
        logger.debug("acp: could not read the engine workspace for the handshake", exc_info=True)
        return None


class AcpMethods:
    """Answers inbound ACP frames against an assembled RPC stack.

    ``emit`` writes one finished frame and is used for the notifications a
    handler produces on its way to an answer (the explanation that precedes a
    failed turn's ``stopReason``). Responses travel back through the return
    value instead, so the caller stays in charge of what goes on the wire for a
    given request.
    """

    def __init__(
        self,
        *,
        dispatcher: Any,
        translator: UpdateTranslator,
        emit: Callable[[dict[str, Any]], None],
        agent_loop: Any = None,
        outbound: Any = None,
        questions: Any = None,
        channel: str = "acp",
        modes: "SessionModes | None" = None,
        background_hold_limit_s: float = MAX_BACKGROUND_HOLD_S,
    ) -> None:
        self._dispatcher = dispatcher
        # Resolved from config on first use when not injected, so a test can
        # hand in a catalogue and a live process reads the file it serves.
        self._modes = modes
        self._background_hold_limit_s = background_hold_limit_s
        self._translator = translator
        self._emit = emit
        self._agent_loop = agent_loop
        self._outbound = outbound
        self._questions = questions
        self._channel = channel
        self._ids = count(1)
        self.initialized = False
        self.client = ClientCapabilities()
        self._titles: dict[str, str] = {}
        # One connection manager per session that brought servers, so the
        # connections a session opened are the connections it closes.
        self._session_mcp: dict[str, Any] = {}
        self._report_prompts: dict[str, tuple[str, TurnReport]] = {}

    # -- frame handling ---------------------------------------------------

    async def handle(self, frame: dict[str, Any]) -> dict[str, Any] | None:
        """Answer one inbound frame, or return ``None`` to stay silent.

        The request/notification split is on the *presence* of ``id``, not on its
        truthiness. JSON-RPC says a notification is a frame with no ``id``
        member, so ``{"id": 0, ...}`` and ``{"id": null, ...}`` are requests --
        and a request that goes unanswered because its id happened to be falsy is
        a hang with no diagnostic.
        """
        if "method" not in frame:
            # A response. It belongs to whoever sent the request, which is the
            # outbound broker -- a permission prompt is the agent asking and this
            # is the answer arriving. Unmatched is not an error: a client may
            # answer something it invented, or a request this agent already timed
            # out, and either way there is nothing to say back.
            if self._outbound is not None and not self._outbound.resolve(frame):
                logger.debug("acp: a response arrived for no outstanding request: id={}", frame.get("id"))
            return None
        method = frame.get("method")
        is_request = "id" in frame
        request_id = frame.get("id")

        if not isinstance(method, str):
            if not is_request:
                return None
            return protocol.error_response(request_id, protocol.INVALID_REQUEST, "method must be a string")

        params = frame.get("params")
        if params is not None and not isinstance(params, dict):
            # ACP uses by-name params throughout; a positional array is legal
            # JSON-RPC and unusable here, so say so rather than silently reading
            # it as absent.
            if not is_request:
                return None
            return protocol.error_response(request_id, protocol.INVALID_PARAMS, f"{method} params must be an object")

        try:
            result = await self._route(method, params or {}, is_request=is_request)
        except AcpMethodError as exc:
            if not is_request:
                logger.debug("acp: notification {} failed: {}", method, exc.message)
                return None
            return protocol.error_response(
                request_id, exc.code, redact.redact(exc.message), sanitise_error_data(exc.data)
            )
        except Exception as exc:
            # The connection outlives one bad request. Without this the read loop
            # dies on a handler bug and the client sees the agent vanish
            # mid-turn, which is indistinguishable from a crash.
            logger.exception("acp: {} raised", method)
            if not is_request:
                return None
            return protocol.error_response(
                request_id,
                protocol.INTERNAL_ERROR,
                f"{method} failed",
                {"reason": redact.redact(str(exc)[:400])},
            )
        if not is_request:
            return None
        return protocol.result_response(request_id, result if result is not None else {})

    async def _route(self, method: str, params: dict[str, Any], *, is_request: bool) -> Any:
        if method == "initialize":
            return self._initialize(params)
        if method in IGNORED_NOTIFICATIONS:
            return None
        if not self.initialized:
            # Nothing before the handshake, including session/new: the client's
            # capabilities decide how questions are routed, and a session built
            # without them would have to guess.
            raise AcpMethodError(
                protocol.INVALID_REQUEST,
                "initialize must be called before any other method",
                {"method": method},
            )
        if method == "authenticate":
            # authMethods is empty, which is a statement that none is needed.
            # A client calling this anyway is told what it declared, not given a
            # method-not-found it would read as a version mismatch.
            raise AcpMethodError(
                protocol.INVALID_PARAMS,
                "this agent advertises no authentication methods",
                {"authMethods": []},
            )
        if method == "session/new":
            return await self._session_new(params)
        if method == "session/load":
            return await self._session_load(params)
        if method == "session/resume":
            return await self._session_resume(params)
        if method == "session/list":
            return await self._session_list(params)
        if method == "session/close":
            return await self._session_close(params)
        if method == "session/delete":
            return await self._session_delete(params)
        if method == "session/set_mode":
            return self._session_set_mode(params)
        if method == "session/set_config_option":
            return await self._set_config_option(params)
        if method == "session/prompt":
            return await self._session_prompt(params)
        if method == "session/cancel":
            return await self._session_cancel(params)
        if method == protocol.STEER_METHOD:
            return await self._session_steer(params)
        if method == protocol.RESIDENT_WORK_METHOD:
            return self._resident_work()
        if method in UNIMPLEMENTED_METHODS:
            raise AcpMethodError(protocol.METHOD_NOT_FOUND, f"{method} is not implemented")
        raise AcpMethodError(protocol.METHOD_NOT_FOUND, f"unknown method {method}")

    # -- handlers ---------------------------------------------------------

    def _resident_work(self) -> dict[str, Any]:
        """What this agent holds that runs with nobody asking (``_raven/residentWork``).

        An armed cron job of this agent's partition fires only from this
        process, and a plugin service lives only as long as it does, so a client
        about to close the agent for idleness asks first. Read at the moment of
        asking: a one-shot wake that has fired no longer counts.
        """
        loop = self._agent_loop
        cron = getattr(loop, "cron_service", None)
        jobs = len(cron.armed_jobs()) if cron is not None else 0
        services = len(getattr(loop, "running_plugin_services", ()) or ())
        return {"resident": bool(jobs or services), "cronJobs": jobs, "services": services}

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer the handshake and keep what the client declared.

        Re-initialising is allowed rather than refused. A client that renegotiates
        is unusual, but the state this replaces is only the capability record,
        and refusing would strand a client whose first attempt raced its own
        setup.
        """
        self.client = ClientCapabilities.from_params(params)
        if self._questions is not None:
            # Which route a question takes depends on what the client declared,
            # and the declaration arrives here. Re-initialising is allowed, so
            # this is a set rather than a one-time bind.
            self._questions.set_client(self.client)
        self.initialized = True
        return initialize_result(params, workspace=_engine_workspace())

    async def _session_new(self, params: dict[str, Any]) -> dict[str, Any]:
        """Mint a session pinned to the client's working directory."""
        servers = self._validated_mcp_servers(params)
        cwd = self._validated_cwd(params.get("cwd"))
        session_key = f"{self._channel}:{_new_chat_id()}"
        self._bind_workdir(session_key, cwd)
        subscription_id = await self._subscribe(session_key)
        session = AcpSession(
            session_id=session_key,
            session_key=session_key,
            cwd=cwd,
            subscription_id=subscription_id,
        )
        self._translator.add(session)
        # After the session exists, because the connections are keyed by it, and
        # before the answer goes out, because the client may prompt on it at once.
        await self._adopt_per_session_mcp(session_key, servers)
        logger.info("acp: session {} created at {}", session_key, cwd)
        self._announce_commands(session_key)
        # The ACP sessionId *is* the raven session key. One identity rather than
        # two: session/load and session/list both address raven sessions, and a
        # second id space would need a map that survives a restart to be worth
        # anything.
        result: dict[str, Any] = {"sessionId": session.session_id}
        # Offered at creation so a client can put a model picker in the session
        # menu without a second round trip. Absent rather than empty when there
        # is nothing to offer -- an empty list is a menu that opens onto nothing.
        try:
            # A sub-agent has no picker to fill, and building all provider
            # catalogues here stalls session/new past the host's timeout.
            full_menu = not is_subagent_process()
            options = await self._config_options(session.session_key, include_providers=full_menu)
        except asyncio.CancelledError:
            if not self._translator.closing:
                raise
            # The session exists; optional metadata must not suppress its EOF reply.
            logger.debug("acp: returning {} without model options during shutdown", session.session_id)
            options = []
        if options:
            result["configOptions"] = options
            if not full_menu:
                # One-model stub, not the agent's menu: say so, so a capability probe
                # does not store it over a measured one.
                result["_meta"] = {"raven": {protocol.MENU_UNREAD_META: True}}
        return self._with_modes(result, session.session_id)

    async def _session_load(self, params: dict[str, Any]) -> dict[str, Any]:
        """Reopen a stored session, replaying it as it is loaded.

        Not a getter: the transcript goes out as ``session/update`` notifications
        *before* this returns, so a resumed session is drawn by the same client
        code that draws a live one.

        The existence check is this agent's own, because ``session.resume`` is
        forgiving in a way the protocol is not: an unknown id makes it mint a
        fresh session and answer with that. Comparing the id it returns against
        the one asked for is what turns that into ``-32002``, and the distinction
        matters -- a client silently handed a new session shows a person an empty
        transcript for a conversation that had one.
        """
        servers = self._validated_mcp_servers(params)
        cwd = self._validated_cwd(params.get("cwd"))
        session_id = params.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise AcpMethodError(protocol.INVALID_PARAMS, "sessionId is required", {"field": "sessionId"})

        result = await self._call("session.resume", {"session_id": session_id})
        if result.get("session_id") != session_id:
            raise AcpMethodError(protocol.RESOURCE_NOT_FOUND, "unknown session", {"sessionId": session_id})

        # The working directory comes from the client, not from what was stored:
        # a project moves, and the session's turns have to run where the editor
        # has it open now. Bound before the branch and not inside it, because it
        # is just as true of the second load as of the first -- and it is this
        # metadata, not ``AcpSession.cwd``, that ``WorkdirResolver`` reads when a
        # tool decides where to run.
        self._bind_workdir(session_id, cwd)
        session = self._translator.get(session_id)
        if session is None:
            session = AcpSession(session_id=session_id, session_key=session_id, cwd=cwd)
            # Before the subscription, so nothing is awaited between subscribing
            # and adding: an event in that gap finds no session and is dropped.
            await self._seed_cost(session)
            session.subscription_id = await self._subscribe(session_id)
            self._translator.add(session)
        else:
            # Loading a session this connection already holds. Its stream is
            # already live, so re-subscribing would leave two mappings to one
            # session and double every later frame.
            session.cwd = cwd

        await self._adopt_per_session_mcp(session_id, servers)
        updates = replay(result.get("messages"), session_id=session_id, cwd=cwd)
        for update in updates:
            self._emit(protocol.notification("session/update", {"sessionId": session_id, "update": update}))
        logger.info("acp: replayed {} update(s) for {}", len(updates), session_id)
        self._announce_commands(session_id)
        return self._with_modes({}, session_id)

    async def _seed_cost(self, session: AcpSession) -> None:
        """Start a session opened here from what it had already spent.

        ``usage_update.cost`` is the session's cumulative cost, and turns run
        before this process -- or on another connection -- are part of it. Read
        from ``session.usage``, the account that outlives the process, once per
        session opened rather than per turn: it walks every day of telemetry
        since the session began. Unreadable, the session sends no cost at all; a
        total counted from here would understate it. An answer whose spend is
        not an amount by ``reported_cost`` is unreadable too.
        """
        try:
            spent = await self._call("session.usage", {"session_id": session.session_key})
        except Exception as exc:  # noqa: BLE001 - accounting must not refuse the session
            logger.warning("acp: what session {} had spent could not be read: {}", session.session_id, exc)
            session.cost_known = False
            return
        cost = spent.get("cost_usd") if isinstance(spent, dict) else None
        if cost is None:
            return
        if (amount := reported_cost(cost)) is None:
            logger.warning("acp: what session {} had spent is not an amount: {!r}", session.session_id, cost)
            session.cost_known = False
            return
        session.cost_usd = amount

    async def _session_resume(self, params: dict[str, Any]) -> dict[str, Any]:
        """Reopen a stored session for its own state, without replaying it.

        The distinction is the spec's, and it is the whole of the method:
        ``session/load`` returns the transcript as ``session/update``
        notifications so a client that lost its history can repaint it;
        ``session/resume`` continues a session the client already has, so the
        transcript stays where it is and the session becomes promptable again.
        What both must establish is the same state -- the translator entry, the
        subscription, and the working-directory binding -- and both must refuse
        an unknown id the same way, because ``session.resume`` mints a fresh
        session for one and a client silently handed a new id would prompt an
        empty conversation for one that had history.

        Servers arrive here too -- the field is on all three session requests --
        and are adopted rather than ignored: a resumed session is promptable, so
        a client that offered it servers would otherwise get a turn with none of
        them and nothing said about it.
        """
        servers = self._validated_mcp_servers(params)
        cwd = self._validated_cwd(params.get("cwd"))
        session_id = params.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise AcpMethodError(protocol.INVALID_PARAMS, "sessionId is required", {"field": "sessionId"})

        result = await self._call("session.resume", {"session_id": session_id})
        if result.get("session_id") != session_id:
            raise AcpMethodError(protocol.RESOURCE_NOT_FOUND, "unknown session", {"sessionId": session_id})

        # Same ordering as ``_session_load``, for the same reasons: the workdir
        # comes from the client, and binding it before the branch keeps it true
        # of a session this connection already holds.
        self._bind_workdir(session_id, cwd)
        session = self._translator.get(session_id)
        if session is None:
            session = AcpSession(session_id=session_id, session_key=session_id, cwd=cwd)
            # Before the subscription, so nothing is awaited between subscribing
            # and adding: an event in that gap finds no session and is dropped.
            await self._seed_cost(session)
            session.subscription_id = await self._subscribe(session_id)
            self._translator.add(session)
        else:
            session.cwd = cwd
        await self._adopt_per_session_mcp(session_id, servers)
        logger.info("acp: resumed session {}", session_id)
        self._announce_commands(session_id)
        return self._with_modes({}, session_id)

    async def _session_close(self, params: dict[str, Any]) -> dict[str, Any]:
        """Drop one session from this connection.

        Per the spec: any work still running is cancelled (``session/close`` is
        a cancel plus a resource release), the stream is unbound, and the
        session becomes an unknown id for a later prompt. The stored
        conversation stays -- closing says "I am done with this stream",
        deleting says the conversation is gone.
        """
        session_id = params.get("sessionId")
        session = self._session_for(params) if isinstance(session_id, str) else None
        if session is None:
            raise AcpMethodError(protocol.INVALID_PARAMS, "sessionId is required", {"field": "sessionId"})
        if session.turn is not None:
            with contextlib.suppress(AcpMethodError):
                await self._call("turn.cancel", {"session_key": session.session_key})
        self._translator.release_session(session_id)
        await self._release_per_session_mcp(session.session_key)
        logger.info("acp: closed session {}", session_id)
        return {}

    async def _session_delete(self, params: dict[str, Any]) -> dict[str, Any]:
        """Delete a stored session, and drop it from this connection if held.

        The engine's session manager owns the store, so the removal goes through
        it. ``SessionManager.delete`` returns True only for a session that had a
        file -- a session minted and never prompted lives in the cache alone --
        so existence is judged by ``peek`` before the delete and the deletion
        verdict is "was here, is not now". An unknown id is refused rather than
        silently acknowledged: a client told its delete succeeded may go looking
        for the conversation it was told is gone. For the same reason a store
        that kept the transcript because its cache row could not be erased is
        answered with an error, not with an empty success.

        A running turn is cancelled *before* the store is touched. The cancel
        path drains the turn, and the loop persists a broken-turn marker while
        unwinding -- so deleting the file first and cancelling after lets the
        unwind recreate the conversation the delete just removed, and the
        request reports success against a session that is back on disk.
        """
        session_id = params.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise AcpMethodError(protocol.INVALID_PARAMS, "sessionId is required", {"field": "sessionId"})
        manager = self._session_manager() if self._agent_loop is not None else None
        held = self._translator.get(session_id)
        existed = held is not None
        if manager is not None:
            existed = manager.peek(session_id) is not None or existed
        if not existed:
            raise AcpMethodError(protocol.RESOURCE_NOT_FOUND, "unknown session", {"sessionId": session_id})
        if held is not None:
            if held.turn is not None:
                with contextlib.suppress(AcpMethodError):
                    await self._call("turn.cancel", {"session_key": held.session_key})
            self._translator.release_session(session_id)
        await self._release_per_session_mcp(session_id)
        if manager is not None:
            from raven.agent.task_board.service import remove_unheard

            board = getattr(self._agent_loop, "task_board", None)
            async with board.lock(session_id) if board is not None else contextlib.nullcontext():
                # Found before the transcript goes, as the store finds it for its observers.
                board_dir = manager.session_dir(session_id)
                removed = await asyncio.to_thread(manager.delete, session_id)
                transcript_kept = not removed and manager.exists(session_id)
                remove_unheard(board, session_id, board_dir, transcript_kept=transcript_kept)
                if transcript_kept:
                    raise AcpMethodError(
                        protocol.INTERNAL_ERROR,
                        "the session could not be deleted",
                        {"sessionId": session_id},
                    )
        self._titles.pop(session_id, None)
        logger.info("acp: deleted session {}", session_id)
        return {}

    async def _session_list(self, params: dict[str, Any]) -> dict[str, Any]:
        """The sessions this agent can reopen, newest first.

        Read from the session manager rather than through ``session.list``, for
        one reason: ``SessionInfo.cwd`` is required by the schema and that
        method's wire shape does not carry it -- the directory lives in the
        stored metadata, which its mapper drops. Reaching past it avoids changing
        a shape the terminal client already consumes.

        A session with no recorded working directory is skipped rather than given
        a guessed one. The count is logged: a listing quietly shorter than the
        session directory is the kind of thing nobody notices until they go
        looking for a conversation.
        """
        wanted = params.get("cwd")
        entries = self._stored_sessions()
        out: list[dict[str, Any]] = []
        skipped = 0
        for entry in entries:
            metadata = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
            key, workdir = entry.get("key"), metadata.get("workdir")
            if not isinstance(key, str) or not key or not isinstance(workdir, str) or not workdir:
                skipped += 1
                continue
            if isinstance(wanted, str) and wanted and workdir != wanted:
                continue
            info: dict[str, Any] = {"sessionId": key, "cwd": workdir}
            title = metadata.get("title")
            if isinstance(title, str) and title:
                info["title"] = title
            updated = entry.get("last_user_message_at") or entry.get("updated_at")
            if isinstance(updated, str) and updated:
                info["updatedAt"] = updated
            out.append(info)
        if skipped:
            logger.info("acp: {} stored session(s) have no recorded working directory and were omitted", skipped)
        # No ``nextCursor``: raven's listing is not paginated, so every session
        # that matched is in this response. The field is nullable, and omitting it
        # says "there is no more" rather than "ask again".
        return {"sessions": out}

    def _stored_sessions(self) -> list[dict[str, Any]]:
        """This channel's stored sessions, newest activity first.

        Sorted here because the manager returns them in directory order, and a
        picker that is not ordered by last activity is a picker nobody can find
        anything in. Without an engine there is no shared manager, and a fresh one
        caches nothing -- so the answer is an empty list rather than a listing
        built from an object that is about to be discarded.
        """
        if self._agent_loop is None:
            return []
        from raven.config import load_config
        from raven.session.resolve import manager_for

        try:
            entries = manager_for(self._agent_loop, load_config()).list_sessions(channel=self._channel)
        except Exception:
            logger.exception("acp: listing stored sessions failed")
            return []
        entries = [entry for entry in entries if isinstance(entry, dict)]
        entries.sort(key=lambda e: str(e.get("last_user_message_at") or e.get("updated_at") or ""), reverse=True)
        return entries

    # -- session modes -----------------------------------------------------

    def _session_modes(self) -> SessionModes:
        if self._modes is None:
            self._modes = build_session_modes(load_config())
        return self._modes

    def _session_set_mode(self, params: dict[str, Any]) -> dict[str, Any]:
        """Switch which profile this session's next turn runs on.

        Nothing is interrupted: a switch during a turn leaves that turn on the
        profile it started with and lands on the next one, because the loop
        reads its per-session policy once, at a turn's start. The session is
        looked up first, so an unknown session is -32002 rather than a mode
        error about a session that does not exist. Method-not-found is now only
        for a deployment that turns the catalogue off on purpose (``"modes": {}``):
        declaring nothing no longer earns it, because raven defaults the catalogue
        to its three built-in tiers.
        """
        modes = self._session_modes()
        if not modes.enabled:
            raise AcpMethodError(protocol.METHOD_NOT_FOUND, "session/set_mode: no modes are declared")
        session = self._session_for(params)
        mode_id = params.get("modeId")
        if not isinstance(mode_id, str) or not mode_id:
            raise AcpMethodError(protocol.INVALID_PARAMS, "modeId is required", {"field": "modeId"})
        try:
            modes.set(session.session_id, mode_id)
        except KeyError as exc:
            raise AcpMethodError(
                protocol.INVALID_PARAMS,
                f"unknown mode {mode_id!r}",
                {"field": "modeId", "availableModes": list(modes.ids())},
            ) from exc
        self._apply_mode(session)
        return {}

    def _with_modes(self, result: dict[str, Any], session_id: str) -> dict[str, Any]:
        """Add the session's ``modes`` object to a session response, if any.

        On all three routes in: a client that reconnects to a session it did
        not open has no other way to learn which mode it is in.
        """
        state = self._session_modes().state(session_id)
        if state is not None:
            result["modes"] = state
        return result

    def _apply_mode(self, session: AcpSession) -> None:
        """Hand the session's profile to the loop as its per-session policy.

        The loop is the one that enforces the iteration cap and shows the hooks
        the overlay; this method only says which profile the session is on.
        A loop that has no per-session policy (a test rig) is left alone.
        """
        modes = self._session_modes()
        profile = modes.profile(session.session_id) if modes.enabled else None
        setter = getattr(self._agent_loop, "set_session_policy", None)
        if profile is None or setter is None:
            return
        setter(
            session.session_key,
            max_iterations=profile.max_iterations,
            mode=profile.id,
            mode_overlay=profile.overlay,
            reasoning_effort=profile.reasoning_effort,
        )

    async def _set_config_option(self, params: dict[str, Any]) -> dict[str, Any]:
        """Apply one configuration option and answer with the full current set.

        The response carries every option, not just the one that changed, because
        the schema requires it -- and because applying one can change another's
        current value.

        The runtime's own refusals travel out with their codes intact -- a value
        the runtime will not write comes back as -32011, not as an internal
        error, because flattening it would leave a person retrying a thing that
        will keep failing for a reason nobody told them. A switch attempted
        during a turn is not among them any more: it lands on the session's next
        turn rather than being refused.
        """
        session = self._session_for(params)
        config_id = params.get("configId")
        if config_id != MODEL_OPTION_ID:
            raise AcpMethodError(
                protocol.INVALID_PARAMS,
                f"unknown configuration option {config_id!r}",
                {"field": "configId", "supported": [MODEL_OPTION_ID]},
            )
        try:
            await set_model(self._call, session_id=session.session_key, value=params.get("value"))
        except ValueError as exc:
            raise AcpMethodError(protocol.INVALID_PARAMS, str(exc), {"field": "value"}) from exc
        options = await self._config_options(session.session_key, include_providers=not is_subagent_process())
        return {"configOptions": options}

    async def _config_options(self, session_key: str, *, include_providers: bool = True) -> list[dict[str, Any]]:
        """Every configuration option this agent exposes, currently one.

        Asked for one session: the model option's current value is that
        session's, so the answer to a switch shows the switch rather than the
        configured default the whole process starts on.
        """
        option = await model_option(self._call, session_id=session_key, include_providers=include_providers)
        return [] if option is None else [option]

    async def _session_prompt(self, params: dict[str, Any]) -> dict[str, Any]:
        """Bind negotiated finish control to the lifetime of the ACP prompt."""
        session = self._session_for(params)
        if session.session_id in self._report_prompts:
            raise AcpMethodError(protocol.INVALID_REQUEST, str(TurnAlreadyRunningError(session.session_id)))
        meta = params.get("_meta")
        prompt_token = meta.get(protocol.REPORT_NOW_PROMPT_KEY) if isinstance(meta, dict) else None
        if not isinstance(prompt_token, str) or not 1 <= len(prompt_token) <= 128:
            return await self._run_prompt(session, params)
        report = TurnReport(uuid4().hex)
        self._report_prompts[session.session_id] = (prompt_token, report)
        try:
            return await self._run_prompt(session, params, report)
        finally:
            self._report_prompts.pop(session.session_id, None)

    async def _run_prompt(
        self, session: AcpSession, params: dict[str, Any], report: TurnReport | None = None
    ) -> dict[str, Any]:
        """Run one turn and answer with its stop reason, plus what its hooks filed.

        The answer comes from the translator's future, which the outbound event
        stream resolves -- so every update belonging to this turn is on the wire
        before this returns. A turn whose hooks stashed an ``acp_meta`` observer
        record answers with it as ``_meta``; one that filed nothing answers with
        the stop reason alone.
        """
        text, media, notes = self._read_prompt(params.get("prompt"))
        for note in notes:
            logger.info("acp: prompt content degraded: {}", note)
        if not text.strip() and not media:
            # Nothing to send. Answering end_turn is the honest reading: the
            # client asked for a turn on an empty prompt, and no turn ran.
            return {"stopReason": "end_turn"}

        if session.subscription_id is None:
            # The session's stream was closed out from under it (an overflow), so
            # it is bound to no live subscription. Re-subscribe before the turn
            # runs: a turn whose events have no subscriber left to deliver them is
            # a prompt that never answers.
            await self._rebind_subscription(session)

        sessions = self._session_manager() if self._agent_loop is not None else None
        filed_before = len(sessions.get_or_create(session.session_key).messages) if sessions is not None else 0
        try:
            future = self._translator.begin_turn(session.session_id)
        except TurnAlreadyRunningError as exc:
            raise AcpMethodError(
                protocol.INVALID_REQUEST,
                str(exc),
                {"sessionId": session.session_id},
            ) from exc
        try:
            try:
                if sessions is not None:
                    meta = params.get("_meta")
                    owner = meta.get("raven.usage") if isinstance(meta, dict) else None
                    if isinstance(owner, dict):
                        owner = {
                            k: v
                            for k, v in owner.items()
                            if k in {"root_session_key", "telemetry_dir"} and isinstance(v, str) and v
                        }
                        stored = sessions.get_or_create(session.session_key)
                        stored.metadata["usage_owner"] = owner
                        # The turn reads this off the same manager, so the
                        # in-memory write is what it needs; the patch is for
                        # the record, and no longer manufactures a transcript
                        # for a session that has not had one yet.
                        sessions.append_metadata_patch(session.session_key, {"usage_owner": owner})
                # The charter this dispatch brought, staged for the turn below.
                # Held on the loop rather than in session metadata: it describes
                # one dispatch, and metadata survives the process.
                if self._agent_loop is not None:
                    meta = params.get("_meta")
                    binder = getattr(self._agent_loop, "bind_session_charter", None)
                    if callable(binder) and isinstance(meta, dict):
                        binder(session.session_key, meta.get("raven.playbook"))
                self._apply_mode(session)
                # channel and chat_id are the pair that rebuilds this session key
                # (``<channel>:<chat_id>``). Tools record them as the turn's live
                # route, and a wake scheduled from this turn is later run on
                # exactly that conversation -- so they must name this session,
                # not the "default" chat the turn otherwise gets.
                accepted = await self._send_bound_turn(session, text, media, report)
            except AcpMethodError as exc:
                # The turn never started, so no terminating event is coming and
                # awaiting the future would hang. Say why, then end the turn:
                # the rule is that a prompt is answered with a stopReason, and
                # that holds for a turn that was refused as much as for one that
                # ran.
                self._say(session, f"The turn could not start: {exc.message}")
                return {"stopReason": "end_turn"}
            # Which turn is this prompt's. The stream also carries turns the
            # runtime submitted, and without this their endings answer this
            # request -- the client is told the turn is over before its own turn
            # starts. ``turn.send`` is the only place that knows.
            # Always called, including with an empty id: the translator needs to
            # be told that no id is coming, or it holds every ending waiting for
            # one and the prompt is never answered.
            self._translator.accept_turn(
                session.session_id,
                str(accepted.get("turn_id") or "") if isinstance(accepted, dict) else "",
            )
            stop = await future
        finally:
            self._translator.end_turn(session.session_id)
        meta = self._turn_meta(sessions, session.session_key, filed_before)
        # Before any hold: the first turn is the one that names the session, and
        # a held prompt is exactly the long stretch a session list would
        # otherwise show the placeholder for.
        self._announce_title(session.session_id)
        # A turn that ended with a wake armed has not finished the work it was
        # asked for; the prompt stays open, held, until a later turn on this
        # session -- the wake's, or a steer's -- ends with nothing pending.
        while (
            stop == "end_turn"
            and isinstance(meta, dict)
            and meta.get(HOLD_TURN_META)
            and not (report and report.applied)
        ):
            hold = meta.pop(HOLD_TURN_META)
            filed_before = len(sessions.get_or_create(session.session_key).messages) if sessions is not None else 0
            hold = hold if isinstance(hold, dict) else {}
            stop = await self._hold_turn(session, hold, report) if report else await self._hold_turn(session, hold)
            meta = self._turn_meta(sessions, session.session_key, filed_before)
        if isinstance(meta, dict):
            # Read here, not passed on: the client is told the turn ended, and
            # that is the whole of what the key decided.
            meta.pop(HOLD_TURN_META, None)
        self._announce_title(session.session_id)
        # Asked after the hold loop, never before it: a held prompt spans several
        # turns, and both `stop` and `filed_before` are reassigned per held turn,
        # so this reads the ceiling of the turn that actually ended rather than
        # of the one that armed the wake. Only that last turn's answer is sent.
        result: dict[str, Any] = {"stopReason": self._stop_reason(stop, sessions, session.session_key, filed_before)}
        if report and report.applied and stop == "end_turn":
            meta = {**(meta or {}), protocol.REPORTED_EARLY_KEY: True}
        if report and stop == "cancelled":
            try:
                await background_exec.reap_execution(session.session_key, report.execution_id)
            except TimeoutError:
                logger.error("ACP cancellation could not stop all commands for {}", session.session_id)
        if meta:
            result["_meta"] = meta
        return result

    async def _send_bound_turn(
        self, session: AcpSession, text: str, media: list[str], report: TurnReport | None
    ) -> dict[str, Any]:
        with turn_report.submission(report):
            return await self._call(
                "turn.send",
                {
                    "session_key": session.session_key,
                    "channel": self._channel,
                    "chat_id": _chat_id_of(session.session_key),
                    "content": text,
                    "media": media,
                },
            )

    async def _hold_turn(self, session: AcpSession, hold: dict[str, Any], report: TurnReport | None = None) -> str:
        """Keep the prompt open across the agent's sleep, until its next turn ends.

        The agent is not running: it armed a wake and its turn is over, and the
        wake will run a later turn on this session on its own clock. The client
        sees one tool call standing for the wait, opened here and finished when
        the wait ends, with a heartbeat on it every ``HOLD_HEARTBEAT_S`` -- the
        frame a client clocks liveness by, since the model itself emits nothing
        while it sleeps. The turn slot is reopened with no id to correlate on,
        so whichever turn ends next on this session (the wake's, a steer's)
        answers it; the caller then reads that turn's stash and decides again.
        A cancel resolves the slot ``cancelled`` like any other prompt's.
        """
        future = self._translator.begin_turn(session.session_id)
        self._translator.accept_turn(session.session_id, "")
        call_id = f"hold-{next(self._ids)}"
        why = str(hold.get("why") or "waiting for the agent's next scheduled turn")
        until = hold.get("untilMs")
        if isinstance(until, (int, float)) and until > 0:
            why += time.strftime(" (next look ~%H:%M)", time.localtime(until / 1000))
        self._update(
            session,
            {
                "sessionUpdate": "tool_call",
                "toolCallId": call_id,
                "title": why,
                "kind": "other",
                "status": "in_progress",
                "_meta": {"raven.toolName": "wait_for_wake", "raven.blocking": True},
            },
        )
        beat = asyncio.get_running_loop().create_task(self._heartbeat(session, call_id))
        # A hold for background work has to end by itself: nothing else will
        # run a turn on this session when the command finishes. The watcher
        # starts that closing turn, which is what answers this prompt.
        watcher = None
        if report is not None:
            watcher = asyncio.create_task(self._resume_after_background(session, hold, report))
        elif hold.get("background"):
            watcher = asyncio.create_task(self._resume_after_background(session, hold))
        try:
            stop = await future
            if watcher is not None and stop == "cancelled" and report is None:
                await self._reap_background(session)
            return stop
        finally:
            beat.cancel()
            if watcher is not None:
                watcher.cancel()
            self._translator.end_turn(session.session_id)
            self._update(session, {"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": "completed"})

    async def _reap_background(self, session: AcpSession) -> None:
        from raven.agent.tools import background_exec

        for task in await background_exec.live_records(session_key=session.session_key):
            background_exec.reap(str(task.get("task_id") or ""), data=task)

    async def _resume_after_background(
        self, session: AcpSession, hold: dict[str, Any], report: TurnReport | None = None
    ) -> None:
        """Run the closing turn once this session's background commands are gone.

        Polled rather than event-driven because the registry is process-wide and
        holds no subscribers; two seconds is the same order as the heartbeat the
        client clocks liveness by. The wait has a deadline even when the turn
        named none: ``MAX_BACKGROUND_HOLD_S`` would otherwise let a command that
        never exits hold the prompt forever. At that deadline the rest are
        killed and the closing turn runs anyway. That bounds the wait, not the
        closing turn: it is a turn like any other and ends the way one does,
        by its own limits or the client's cancel.
        """
        until = hold.get("untilMs")
        deadline = (float(until) / 1000.0) if isinstance(until, (int, float)) and until > 0 else None
        cap = time.time() + self._background_hold_limit_s
        if self._background_hold_limit_s > 0 and (deadline is None or deadline > cap):
            deadline = cap
        stopped: set[str] = set()
        # The record is retired as soon as its process exits, so a task can be
        # gone by the first poll or between two of them. Every task the hold
        # named or a poll saw is kept by id, or the closing turn names only the
        # ones that happened to outlive the others.
        named: dict[str, dict[str, Any]] = {}

        def note(tasks: Any) -> None:
            for task in tasks or ():
                if isinstance(task, dict) and task.get("task_id"):
                    named[str(task["task_id"])] = task

        note(hold.get("tasks"))
        if report is not None and not hold.get("background"):
            await report.requested.wait()
        selection = {"execution_id": report.execution_id} if report is not None else {}
        seen = await background_exec.live_records(session_key=session.session_key, **selection)
        while seen and not (report and report.requested.is_set()):
            note(seen)
            if deadline is not None and time.time() >= deadline:
                stopped = {str(task.get("task_id")) for task in seen}
                if report is None:
                    await self._reap_background(session)
                else:
                    try:
                        await background_exec.reap_execution(session.session_key, report.execution_id)
                    except TimeoutError:
                        self._say(session, "The background commands could not be stopped at the deadline.")
                        self._translator.settle_turn(session.session_id, "refusal")
                        return
                break
            if report is None:
                await asyncio.sleep(BACKGROUND_POLL_S)
            else:
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(BACKGROUND_POLL_S):
                        await report.requested.wait()
            seen = await background_exec.live_records(session_key=session.session_key, **selection)
        lines = [
            f"- {task_id}: {t.get('command')} (log: {t.get('log_path')})"
            + (" -- stopped at the wait limit" if task_id in stopped else "")
            for task_id, t in named.items()
        ]
        if stopped:
            lead = (
                "[system] The wait limit was reached, so the background commands still running "
                "were stopped (marked below); any others had finished. Read their logs and continue "
                "the task; report what they changed."
            )
            if os.name == "nt":
                lead += " A child process of a stopped command may still be running on Windows."
        else:
            lead = (
                "[system] The background commands this session started have finished. "
                "Read their logs and continue the task; report what they changed."
            )
        content = lead + "\n" + "\n".join(lines)
        if report is not None:
            if report.stopping or session.turn is None or session.turn.future.done():
                return
            if report.requested.is_set():
                content = turn_report.REPORT_INSTRUCTION
            session.turn.turn_id = None
        try:
            accepted = await self._send_bound_turn(session, content, [], report)
            if report is not None:
                self._translator.accept_turn(session.session_id, str(accepted.get("turn_id") or ""))
        except Exception:
            logger.exception("acp: could not run the closing turn after background work on {}", session.session_key)
            # The held prompt is waiting on a turn that never started, and only
            # a turn ending would answer it. Settle it first so the client gets
            # its stopReason even if telling it why fails too. A report asked
            # for the final answer, so its refusal is the honest reason; a plain
            # hold only has the turn to end.
            self._translator.settle_turn(session.session_id, "refusal" if report is not None else "end_turn")
            if report is None:
                self._say(
                    session,
                    "The closing turn after this session's background work could not be "
                    "started. The commands' logs hold their output; continue from there.",
                )

    async def _heartbeat(self, session: AcpSession, call_id: str) -> None:
        started = time.monotonic()
        while True:
            await asyncio.sleep(HOLD_HEARTBEAT_S)
            self._update(
                session,
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": call_id,
                    "status": "in_progress",
                    "_meta": {"raven.heldS": int(time.monotonic() - started)},
                },
            )

    async def _session_steer(self, params: dict[str, Any]) -> dict[str, Any]:
        """Text for a turn already in flight on the session (``_raven/session/steer``).

        Answers ``injected`` when the text was handed to the session's turn and
        ``no_turn`` when no prompt is open on it -- the statuses raven's own
        client reads. A held prompt counts as open: the agent is asleep between
        its own scheduled turns, and the text runs a turn on the session now
        (an idle lane is an ordinary send; a lane mid-turn merges it at the
        next tool-loop gap, ``turn.send``'s ``busy: inject``). The turn's end
        settles the held slot, and the prompt handler decides again whether the
        wait goes on. The text is shown on the wire as the person's own line,
        which the transcript would otherwise only learn at the turn's end.
        """
        session = self._session_for(params)
        if params.get("intent") == "report_now":
            prompt = self._report_prompts.get(session.session_id)
            turn = session.turn
            if (
                prompt is None
                or prompt[0] != params.get("promptId")
                or turn is None
                or turn.future.done()
                or prompt[1].stopping
            ):
                return {"status": "not_running"}
            prompt[1].requested.set()
            return {"status": "report_requested"}
        text = params.get("text")
        if not isinstance(text, str) or not text.strip():
            raise AcpMethodError(protocol.INVALID_PARAMS, "text must be a non-empty string", {"field": "text"})
        turn = session.turn
        if turn is None or turn.future.done():
            return {"status": "no_turn"}
        self._update(session, {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": text}})
        await self._call(
            "turn.send",
            {
                "session_key": session.session_key,
                "channel": self._channel,
                "chat_id": _chat_id_of(session.session_key),
                "content": text,
                "busy": "inject",
            },
        )
        return {"status": "injected"}

    def _update(self, session: AcpSession, update: dict[str, Any]) -> None:
        """Put one ``session/update`` on the wire for this session."""
        self._emit(protocol.notification("session/update", {"sessionId": session.session_id, "update": update}))

    @staticmethod
    def _turn_meta(sessions: Any, session_key: str, filed_before: int) -> dict[str, Any] | None:
        """What this turn's hooks filed under ``observers[ACP_META_OBSERVER]``.

        Read back from the shared session record rather than carried through
        the turn machinery: the loop files the stash and saves the session
        before the turn's ending reaches the stream, so by the time the
        prompt's future settles the record is there. Only the messages this
        turn appended are read -- an earlier turn's stash must not answer this
        prompt -- and only a non-empty table counts.
        """
        if sessions is None:
            return None
        messages = sessions.get_or_create(session_key).messages
        for message in reversed(messages[filed_before:]):
            if message.get("role") != "assistant":
                continue
            observers = message.get("observers")
            if not isinstance(observers, dict):
                continue
            meta = observers.get(ACP_META_OBSERVER)
            if isinstance(meta, dict) and meta:
                return dict(meta)
        return None

    @staticmethod
    def _stop_reason(stop: Any, sessions: Any, session_key: str, filed_before: int) -> Any:
        """``stop``, refined to the limit that cut this turn short, if one did.

        ``max_turn_requests`` when the turn's own budget ended it (the tool cap,
        the wall clock or a stalled tool) and a wrap-up answered in its place;
        ``max_tokens`` when generation stopped at the output ceiling. The budget
        is read first: it is what ended the turn, and a wrap-up that was then
        cut too does not make the turn any less over budget.

        The protocol already has a word for each, and the schema's own enum
        carries it -- so a turn cut at the output ceiling is reported the way
        every conforming agent reports one, rather than through a private
        ``_meta`` key the client would have to be taught and that no other agent
        would send. It also refuses the alternative: ``_meta`` is the agent's own
        record, which the Response Meta term says the host reads none of.

        Only ``end_turn`` is refined. ``cancelled`` and ``refusal`` say why the
        turn ended and the ceiling does not override them; ``end_turn`` is the
        one value that claims the turn simply finished, which a cut one did not.

        Read off the session, not a message: a turn that spent its whole budget
        reasoning persists no assistant row, so there is nothing to hang it on.
        Scoped by the same index the stash above is -- a slot written before this
        prompt began belongs to an earlier turn and must not answer this one.
        """
        if stop != "end_turn" or sessions is None:
            return stop
        metadata = getattr(sessions.get_or_create(session_key), "metadata", {})
        for key, refined in ((BUDGET_STOP_TURN_AT, "max_turn_requests"), (OUTPUT_LIMIT_TURN_AT, "max_tokens")):
            at = metadata.get(key)
            if isinstance(at, int) and at >= filed_before:
                return refined
        return stop

    async def _session_cancel(self, params: dict[str, Any]) -> None:
        """Cancel the session's turn, and make sure its prompt is answered.

        Order matters and follows the one measured to work: cancel the work
        first, then resolve the pending prompt -- last, so a late event cannot
        settle it with a different reason after the client has been told
        ``cancelled``. Resolving unconditionally rather than only when
        ``turn.cancel`` reports it cancelled something: a cancel that arrives in
        the window between ``begin_turn`` and the scheduler accepting the turn
        finds nothing to cancel, and the prompt still has to be answered.
        """
        session_id = str(params.get("sessionId") or "")
        session = self._translator.get(session_id)
        if session is None:
            # A notification for a session this connection does not have. Not an
            # error to report: notifications have no reply, and a client
            # cancelling a session it already dropped is tidy, not broken.
            logger.debug("acp: session/cancel for unknown session {}", session_id)
            return None
        try:
            if (prompt := self._report_prompts.get(session_id)) is not None:
                prompt[1].stopping = True
            await self._call("turn.cancel", {"session_key": session.session_key})
        finally:
            self._translator.settle_turn(session.session_id, "cancelled")
        return None

    # -- prompt content ---------------------------------------------------

    def _read_prompt(self, blocks: Any) -> tuple[str, list[str], list[str]]:
        """Flatten ACP content blocks into the text and media a turn takes.

        Returns the text, the media paths, and a list of notes about anything
        that was degraded, for the log. One unusable block never fails the
        prompt: a person who attached something odd should get an answer about
        the rest of what they said.
        """
        if not isinstance(blocks, list):
            raise AcpMethodError(protocol.INVALID_PARAMS, "prompt must be an array of content blocks")
        parts: list[str] = []
        media: list[str] = []
        notes: list[str] = []
        for block in blocks:
            if not isinstance(block, dict):
                notes.append("a prompt block was not an object")
                continue
            kind = block.get("type")
            if kind == "text":
                text = block.get("text")
                if isinstance(text, str) and text:
                    parts.append(text)
                continue
            if kind == "resource_link":
                # The block Zed sends for every @-mention of a file, and it is
                # gated by no capability at all -- PromptCapabilities covers only
                # audio and embeddedContext. An agent with no branch for it drops
                # the whole point of the mention.
                parts.append(self._resource_link(block))
                continue
            if kind == "resource":
                rendered, note = self._embedded_resource(block)
                if rendered:
                    parts.append(rendered)
                if note:
                    notes.append(note)
                continue
            if kind == "image":
                path, note = self._store_image_sync(block)
                if path:
                    media.append(path)
                    parts.append(f"[attached image: {path}]")
                if note:
                    notes.append(note)
                continue
            if kind == "audio":
                # promptCapabilities.audio is false, so this should not arrive.
                # Named rather than dropped: a person who spoke deserves to know
                # the words did not get through.
                parts.append("[an audio attachment was sent, which this agent cannot read]")
                notes.append("audio block received despite promptCapabilities.audio=false")
                continue
            notes.append(f"unknown prompt block type {kind!r}")
        return "\n\n".join(parts), media, notes

    @staticmethod
    def _resource_link(block: dict[str, Any]) -> str:
        """One line naming a linked resource, with a usable path when there is one.

        A ``file://`` URI is turned back into a path so the agent's own file
        tools can act on it; anything else is passed through as a URI, which
        ``web_fetch`` can take. Both are named in the prompt rather than read
        here: reading it would make an @-mention a silent file read, and the
        agent's read goes through the tool that reports it.
        """
        uri = block.get("uri")
        name = block.get("name")
        label = name if isinstance(name, str) and name else "resource"
        if not isinstance(uri, str) or not uri:
            return f"[{label}]"
        path = _file_uri_to_path(uri)
        return f"[{label}: {path or uri}]"

    @staticmethod
    def _embedded_resource(block: dict[str, Any]) -> tuple[str, str | None]:
        """Inline an embedded text resource; name a binary one.

        ``embeddedContext`` is declared true on the strength of the text case.
        The blob case has no honest inline form -- base64 in a prompt is tokens
        spent on nothing -- so it is named, and the note says so.
        """
        resource = block.get("resource")
        if not isinstance(resource, dict):
            return "", "an embedded resource block carried no resource"
        uri = resource.get("uri") if isinstance(resource.get("uri"), str) else ""
        text = resource.get("text")
        if isinstance(text, str):
            label = _file_uri_to_path(uri) or uri or "embedded resource"
            return f"[{label}]\n{text}", None
        if "blob" in resource:
            label = _file_uri_to_path(uri) or uri or "embedded resource"
            return f"[binary resource, not inlined: {label}]", f"blob resource {label} was named, not inlined"
        return "", "an embedded resource had neither text nor blob"

    def _store_image_sync(self, block: dict[str, Any]) -> tuple[str | None, str | None]:
        """Decode an image block onto disk, returning a workspace-relative path.

        A path and not bytes because that is what a turn takes: ``turn.send``
        resolves media through the file tools' own policy, and the spelling it
        resolves is ``uploads/<name>`` -- which also survives a deployment with
        ``restrict_to_workspace`` on, where an absolute temp path outside the
        workspace would be dropped without a word.

        Written here rather than through ``fs.upload`` for one reason: this runs
        inside the frame handler and ``fs.upload`` is async, while every caller
        of this is inside a list comprehension over blocks. The size limit and
        the collision suffix are the parts that matter and both are kept.
        """
        raw = block.get("data")
        mime = block.get("mimeType")
        if not isinstance(raw, str) or not raw:
            return None, "an image block carried no data"
        try:
            data = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            return None, "an image block was not valid base64"
        # No "decoded to nothing" branch: with ``validate=True`` the only input
        # that yields empty bytes is the empty string, which the check above
        # already refused. Measured, because an unreachable guard reads as a case
        # somebody has handled.
        if len(data) > MAX_IMAGE_BYTES:
            return None, f"an image of {len(data)} bytes exceeds the {MAX_IMAGE_BYTES} byte limit"
        suffix = mimetypes.guess_extension(mime) if isinstance(mime, str) else None
        try:
            return _write_upload(data, suffix or ".bin"), None
        except Exception as exc:
            # Every failure shape, on purpose, and the same reasoning
            # ``turn.send``'s own attachment resolver uses: an unwritable
            # workspace (OSError), an unreadable config (anything), a name the
            # filesystem refuses. One bad attachment must not cost the turn the
            # rest of the prompt was asking for.
            return None, f"an image could not be written: {exc}"

    # -- plumbing ---------------------------------------------------------

    def _session_for(self, params: dict[str, Any]) -> AcpSession:
        session_id = params.get("sessionId")
        session = self._translator.get(session_id) if isinstance(session_id, str) else None
        if session is None:
            # -32002, the code the spec assigns to a session that does not
            # exist, and not a silent fresh session: a client that reopens a
            # session raven has lost must be told, or it shows a person an empty
            # transcript for a conversation that had one.
            raise AcpMethodError(
                protocol.RESOURCE_NOT_FOUND,
                "unknown session",
                {"sessionId": session_id},
            )
        return session

    def _validated_mcp_servers(self, params: dict[str, Any]) -> dict[str, Any]:
        """The ``mcpServers`` field as raven server configs, dropping what it cannot serve.

        Dropped and logged, never refused. The servers a dispatcher attaches are
        a capability on top of the task, so one this build cannot honour costs the
        session those tools -- it must not cost the session. Answering
        ``session/new`` with ``-32602`` instead fails the whole dispatch over an
        optional attachment, and the sub-agent never runs at all.

        Two ways one is unusable and both are per-entry except the first: no
        registry to scope them in (nothing this build can do with any of them),
        and a stanza that is not a stdio server raven can dial.

        Required by the schema on both ``session/new`` and ``session/load``, and
        an empty array is the normal value.
        """
        entries = params.get("mcpServers")
        if not isinstance(entries, list) or not entries:
            return {}
        if self._per_session_registry() is None:
            logger.warning(
                "acp: dropping {} per-session MCP server(s): no tool registry to scope them in", len(entries)
            )
            return {}
        servers: dict[str, Any] = {}
        for entry in entries:
            try:
                name, config = _acp_mcp_config(entry)
            except AcpMethodError as exc:
                logger.warning("acp: dropping a per-session MCP server: {}", exc)
                continue
            servers[name] = config
        return servers

    async def _adopt_per_session_mcp(self, session_key: str, entries: dict[str, Any]) -> None:
        """Connect the servers a session brought, for that session alone.

        The definitions come from whoever dispatched this agent, and they carry
        no credentials: each one is a stdio stanza pointing at an endpoint that
        dispatcher opened, and the socket's mode is the whole of the boundary. So
        there is nothing here to merge into raven's own config -- these servers
        are connected through a registry this session owns and made visible only
        for its turns (see ``ToolRegistry.bind_session_tools``).

        A server that fails to connect costs this session its tools and nothing
        else. The session is still minted: refusing it would turn one unreachable
        server into a sub-agent that cannot answer at all, and the dispatcher
        already tells the reader which servers were degraded.

        Adopting is a replacement, and an empty set is one of the values it can
        take. ``session/load`` and ``session/resume`` carry the current
        dispatch's server list, not a delta -- so a session reopened with none
        must be left holding none, whatever it held before. Returning early on
        the empty case instead left the previous set bound: the dispatcher had
        already closed that dispatch's endpoints, so the next turn was offered
        tools whose sockets were gone, which fails at the call rather than at
        the offer. ``session/new`` reaches the release with a freshly minted key
        and nothing to reclaim, which is why it needs no branch of its own.
        """
        await self._release_per_session_mcp(session_key)
        if not entries:
            return
        registry = self._per_session_registry()
        if registry is None:
            return
        from raven.agent.tools.registry import ToolRegistry
        from raven.mcp.manager import MCPConnectionManager

        held = ToolRegistry()
        # 45s against the host's 60s session/new budget: a wedged upstream must
        # cost this session one server, not the whole session on the host's clock.
        manager = MCPConnectionManager(held, handshake_timeout=45.0)
        self._session_mcp[session_key] = manager
        try:
            # No executor provider: the endpoint is a unix socket on this host,
            # so the bridge command has to run where that socket is.
            await manager.apply_config(entries)
        except Exception:
            logger.exception("acp: connecting session {}'s MCP servers failed", session_key)
        tools = {name: tool for name in held.names() if (tool := held.get(name)) is not None}
        registry.bind_session_tools(session_key, tools)
        # Read from the connection states, not from the tool count: a server that
        # connected and offers nothing is working, and reporting it as
        # unreachable would send a reader looking for a socket that is fine.
        degraded = sorted(snap["name"] for snap in manager.status() if not snap["connected"])
        if degraded:
            logger.warning("acp: session {} could not reach {}", session_key, ", ".join(degraded))
        logger.info("acp: session {} brought {} MCP tool(s)", session_key, len(tools))

    async def _release_per_session_mcp(self, session_key: str) -> None:
        """Drop one session's MCP servers: hidden first, then disconnected.

        Hidden first because the two failures are not symmetric -- a turn that
        finds a tool whose connection is gone reports a broken tool call, while a
        turn that cannot see the tool asks for something else.

        Idempotent, and called on every path a session leaves this connection by:
        most sessions brought no servers at all.
        """
        registry = self._per_session_registry()
        if registry is not None:
            registry.release_session_tools(session_key)
        manager = self._session_mcp.pop(session_key, None)
        if manager is None:
            return
        try:
            await manager.aclose()
        except Exception:
            logger.exception("acp: closing session {}'s MCP servers failed", session_key)

    def _per_session_registry(self) -> Any:
        """The tool registry a session's servers can be scoped in, or None.

        None says this connection has no agent loop to scope anything in (a
        build that failed, or a stub in a test), which is why the field is
        refused rather than accepted in that state: accepting it would promise
        tools no turn could ever reach.
        """
        tools = getattr(self._agent_loop, "tools", None)
        return tools if hasattr(tools, "bind_session_tools") else None

    def _validated_cwd(self, raw: Any) -> str:
        """The client's working directory, checked the way raven checks its own.

        ``validate_override`` refuses a relative path, agent home, any ancestor
        of it, and the memory / skills / sessions subtrees -- the last because
        the per-turn checkpoint runs ``add -A`` over the working directory, so a
        session rooted at ``~`` would commit provider keys into a shadow git
        repo. Its refusals arrive as ``ValueError``; a bare Python exception is
        not an acceptable handshake failure, so each becomes -32602 with the
        reason attached.
        """
        from raven.agent.workdir import validate_override
        from raven.config import load_config

        if not isinstance(raw, str) or not raw.strip():
            raise AcpMethodError(protocol.INVALID_PARAMS, "cwd is required and must be a string", {"field": "cwd"})
        try:
            return str(validate_override(raw, load_config().workspace_path))
        except ValueError as exc:
            raise AcpMethodError(
                protocol.INVALID_PARAMS, f"cwd is not usable: {exc}", {"field": "cwd", "cwd": raw}
            ) from exc

    def _bind_workdir(self, session_key: str, cwd: str) -> None:
        """Pin the session's turns to ``cwd`` the way ``session.create`` does.

        The same metadata key ``WorkdirResolver`` already honours, set on the
        cached session and persisted with its first save -- as lazy as the mint
        itself, so a client that opens a session and says nothing writes no file.

        It has to be *the engine's* manager. ``manager_for(None, config)`` builds
        a fresh ``SessionManager`` every call and caches nothing, so writing the
        metadata through one would write it into an object discarded on the next
        line -- and the session would silently run in the wrong directory. Without
        an engine there is nothing to pin to, and the turn is going to fail on the
        build error anyway; said out loud rather than dropped, because "the agent
        edited the wrong tree" is not a failure anyone would trace back to here.
        """
        from raven.config import load_config
        from raven.session.resolve import manager_for

        if self._agent_loop is None:
            logger.warning("acp: no engine, so {} cannot be pinned to {}", session_key, cwd)
            return
        manager_for(self._agent_loop, load_config()).get_or_create(session_key).metadata["workdir"] = cwd

    def _session_manager(self) -> Any:
        """The engine's own session manager, or a throwaway one when there is no engine.

        Same caveat as ``_bind_workdir``: without an engine the manager built
        here caches nothing, so a write through it would be lost -- which is why
        the three callers that mutate (bind, delete, title read) each say what
        they need and let the no-engine case fall through to its honest no-op.
        """
        from raven.config import load_config
        from raven.session.resolve import manager_for

        return manager_for(self._agent_loop, load_config())

    def _announce_commands(self, session_id: str) -> None:
        """One ``available_commands_update`` per session, on its own stream.

        Sent on ``session/new``, ``session/load`` and ``session/resume`` so a
        client that switches sessions repaints the menu; never re-sent per turn
        -- the list is static for the life of this connection.
        """
        self._emit(
            protocol.notification(
                "session/update",
                {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "available_commands_update",
                        "availableCommands": [{"name": name, "description": desc} for name, desc in AVAILABLE_COMMANDS],
                    },
                },
            )
        )

    def _announce_title(self, session_id: str) -> None:
        """Emit ``session_info_update`` when a turn set or changed the title.

        The auto-title is derived from the first user message and stored during
        the turn, so this runs after it on every prompt. Read once: a client
        that already has the title is not repainted, and a session whose title
        never changes emits nothing after the first mention.
        """
        if self._agent_loop is None:
            return
        title = self._session_manager().get_or_create(session_id).metadata.get("title")
        if not isinstance(title, str) or not title or self._titles.get(session_id) == title:
            return
        self._titles[session_id] = title
        self._emit(
            protocol.notification(
                "session/update",
                {
                    "sessionId": session_id,
                    "update": {"sessionUpdate": "session_info_update", "title": title},
                },
            )
        )

    async def unsubscribe_all(self) -> None:
        """Close everything this connection opened: its subscriptions, and any per-session MCP.

        The two are swept together because they are reclaimed at the same moment
        and by nobody else -- this is the connection's teardown, called once from
        ``serve``, and a client that closed its window closed no session first.

        The symmetric half of ``_subscribe``, and it is not merely tidy: each
        subscription owns an ``asyncio`` task running a coalesce loop, and
        ``build_rpc_stack``'s teardown does not touch the emitter. Left open, they
        are reported at interpreter exit as "Task was destroyed but it is
        pending!" -- on stderr, which is the stream an ACP client shows to the
        person who just closed a window.

        Failures are swallowed per session rather than allowed to abort the sweep:
        this runs on the way out, and one unclosed subscription must not cost the
        rest of the shutdown.
        """
        for session in self._translator.sessions():
            if session.subscription_id:
                try:
                    await self._call("turn.unsubscribe", {"subscription_id": session.subscription_id})
                except Exception as exc:
                    logger.debug("acp: closing subscription for {} failed: {}", session.session_id, exc)
        for session_key in list(self._session_mcp):
            await self._release_per_session_mcp(session_key)

    async def _subscribe(self, session_key: str) -> str:
        result = await self._call("turn.subscribe", {"session_key": session_key})
        subscription_id = result.get("subscription_id")
        if not isinstance(subscription_id, str) or not subscription_id:
            raise AcpMethodError(protocol.INTERNAL_ERROR, "turn.subscribe returned no subscription")
        return subscription_id

    async def _rebind_subscription(self, session: AcpSession) -> None:
        """Open a fresh subscription for a session whose stream died.

        The emitter closed the old subscription when it overflowed, so the session
        is bound to nothing. This subscribes again and points the translator's
        binding at the new stream.
        """
        subscription_id = await self._subscribe(session.session_key)
        self._translator.bind_subscription(session.session_id, subscription_id)

    async def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Invoke a registered RPC method, raising its error as an ACP error.

        The dispatcher answers with a frame rather than by raising, so the error
        has to be unpacked. Its code is carried through unchanged: -32003 (a turn
        already running) and -32008 (no model available) mean something a client
        can act on, and flattening them to -32603 would throw that away.
        """
        frame = protocol.request(next(self._ids), method, params)
        response = await self._dispatcher.dispatch(frame)
        error = response.get("error") if isinstance(response, dict) else None
        if error:
            raise AcpMethodError(
                int(error.get("code", protocol.INTERNAL_ERROR)),
                str(error.get("message", method + " failed")),
                error.get("data"),
            )
        result = response.get("result") if isinstance(response, dict) else None
        return result if isinstance(result, dict) else {}

    def _say(self, session: AcpSession, text: str) -> None:
        """Put one line of agent message on the wire for this session."""
        self._emit(
            protocol.notification(
                "session/update",
                {
                    "sessionId": session.session_id,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": text},
                    },
                },
            )
        )


# Matches ``fs.upload``'s own ceiling rather than inventing a second one: an
# image pasted into an editor and an image dropped into the web page are the
# same file arriving by two roads.
MAX_IMAGE_BYTES = 20 * 1024 * 1024


def _chat_id_of(session_key: str) -> str:
    """The chat id half of ``<channel>:<chat_id>``; the whole key if it has none."""
    return session_key.split(":", 1)[1] if ":" in session_key else session_key


def _acp_mcp_config(entry: Any) -> tuple[str, Any]:
    """One ACP ``McpServer`` object as a ``(name, MCPServerConfig)`` pair.

    Stdio only, matching what ``mcpCapabilities`` declares: every server a
    dispatcher hands a sub-agent projects to a stdio stanza pointing at a host
    endpoint, whatever the upstream transport is. An http or sse stanza is
    refused rather than connected -- the capability said it would not come, and
    honouring it anyway would put the definition (and its credentials) in a
    sub-agent's process.
    """
    from raven.config.schema import MCPServerConfig

    if not isinstance(entry, dict):
        raise AcpMethodError(
            protocol.INVALID_PARAMS, "each mcpServers entry must be an object", {"field": "mcpServers"}
        )
    name = entry.get("name")
    if not isinstance(name, str) or not name:
        raise AcpMethodError(protocol.INVALID_PARAMS, "an mcpServers entry needs a name", {"field": "mcpServers.name"})
    if entry.get("type") not in (None, "stdio") or entry.get("url"):
        raise AcpMethodError(
            protocol.INVALID_PARAMS,
            "only stdio MCP servers are supported per session; see mcpCapabilities",
            {"field": "mcpServers.type", "name": name},
        )
    command = entry.get("command")
    if not isinstance(command, str) or not command:
        raise AcpMethodError(
            protocol.INVALID_PARAMS,
            "a stdio mcpServers entry needs a command",
            {"field": "mcpServers.command", "name": name},
        )
    args = [str(arg) for arg in entry.get("args") or []]
    return name, MCPServerConfig(
        type="stdio", command=command, args=args, env=_acp_env(entry.get("env"), name), source="acp"
    )


def _acp_env(raw: Any, name: str) -> dict[str, str]:
    """The ``env`` of a stdio stanza, in either shape the wire uses.

    The schema's shape is a list of ``{name, value}`` objects; a mapping is
    accepted too because it says the same thing unambiguously and a client that
    sends one is not wrong about anything a refusal would teach it.
    """
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return {str(key): str(value) for key, value in raw.items()}
    if isinstance(raw, list):
        env: dict[str, str] = {}
        for item in raw:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise AcpMethodError(
                    protocol.INVALID_PARAMS,
                    "each mcpServers env entry must be an object with a name",
                    {"field": "mcpServers.env", "name": name},
                )
            env[item["name"]] = str(item.get("value") or "")
        return env
    raise AcpMethodError(
        protocol.INVALID_PARAMS, "mcpServers env must be a list or an object", {"field": "mcpServers.env", "name": name}
    )


def _new_chat_id() -> str:
    from raven.session.manager import new_chat_id

    return new_chat_id()


def _write_upload(data: bytes, suffix: str) -> str:
    """Store bytes under ``<workspace>/uploads`` and return the relative path."""
    from raven.config import load_config
    from raven.session.manager import new_chat_id

    root = load_config().workspace_path / "uploads"
    root.mkdir(parents=True, exist_ok=True)
    # The minted id rather than a client-supplied name: the block carries no
    # filename, and a name derived from the mime type alone would collide on the
    # second paste.
    target = root / f"acp-{new_chat_id()}{suffix}"
    target.write_bytes(data)
    return f"uploads/{target.name}"


def _file_uri_to_path(uri: str) -> str | None:
    """The filesystem path behind a ``file://`` URI, or ``None``.

    ``url2pathname`` is the platform-aware inverse of ``Path.as_uri()``: it
    percent-decodes the path, and on Windows it turns ``file:///C:/work/a.md``
    into ``C:\\work\\a.md``, where ``unquote`` alone leaves ``/C:/work/a.md`` --
    a path Windows cannot open. A ``localhost`` authority names this machine;
    any other host names somebody else's machine, and turning the URI into a
    local path would point the agent at the wrong file rather than at none.
    """
    if not uri.startswith("file://"):
        return None
    try:
        parsed = urlparse(uri)
    except ValueError:
        # ``urlparse`` raises on a bracketed host that is not a valid IPv6
        # literal. A URI that cannot be parsed is one whose path cannot be
        # trusted, so it is passed through as text rather than guessed at.
        return None
    if parsed.netloc and parsed.netloc.casefold() != "localhost":
        return None
    if not parsed.path:
        return None
    try:
        local = url2pathname(parsed.path)
    except OSError:
        # A malformed Windows spelling raises inside ``url2pathname``; a URI
        # that cannot be converted names no path.
        return None
    if os.name == "nt" and parsed.netloc and local.startswith("\\") and not local.startswith("\\\\"):
        # url2pathname folds the localhost authority away; a root-relative
        # result is the share it named, so the authority stays as the UNC host.
        local = f"\\\\{parsed.netloc}{local}"
    return local or None


__all__ = [
    "IGNORED_NOTIFICATIONS",
    "MAX_IMAGE_BYTES",
    "ACP_META_OBSERVER",
    "UNIMPLEMENTED_METHODS",
    "AcpMethodError",
    "AcpMethods",
]
