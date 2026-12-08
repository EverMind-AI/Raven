"""A minimal ACP server, run as a subprocess by ``tests/test_subagent_acp.py``.

Not a test module (pytest collects ``test_*``): this is the executable under
test's other end. It is a real child process talking real newline-delimited
JSON-RPC over stdio, so the tests exercise launch, the read loop, request
correlation and teardown rather than a mocked client.

Behaviour is chosen by ``ACP_STUB_MODE``:

- ``ok``           - full handshake, one text chunk plus a tool call, then end_turn.
                     ``ACP_STUB_REPLY`` replaces the chunk's text (``pong``),
                     ``ACP_STUB_USAGE_UPDATE`` the ``usage_update`` body (JSON), and
                     ``ACP_STUB_PROMPT_USAGE`` adds a ``usage`` to the prompt response (JSON).
                     ``ACP_STUB_EMPTY_PROMPTS=N`` ends the first N prompts empty, in any mode,
                     still with the ``ACP_STUB_PROMPT_USAGE`` they spent.
                     ``ACP_STUB_AGENT_NAME`` replaces ``agentInfo.name`` (``stub-agent``).
                     ``ACP_STUB_AGENT_VERSION`` replaces ``agentInfo.version`` (``9.9.9``); empty drops it.
                     ``ACP_STUB_COST_PER_PROMPT`` reports a cumulative cost growing by it each prompt.
- ``settle``       - claude-agent-acp's raw SDK messages (``_claude/sdkMessage``) around a
                     prompt, by ``ACP_STUB_SETTLE``; unset, it behaves as ``ok``. ``bash``: a
                     background task, ended 0.3 s after the answer, then a wake turn
                     answering ``final: done``. ``bash_monitor``: also a Monitor task that
                     never ends. ``idle_end``: the wake comes 0.5 s after the task's end.
                     ``idle_end_nowake``: no wake. ``forever``: the task never ends and the
                     state stays ``running``. ``forever_action``: as ``forever``, with the state
                     at ``requires_action``. ``forever_spent``: as ``forever``, with a wake
                     turn's ``result`` (7 in, 11 out) after the answer. ``dies``: as ``forever``, then the process
                     exits 0.5 s after the answer. ``no_state``: no raw message at all.
                     ``burst``: the task's end and a wake turn answering ``final: burst``,
                     written with the answer and everything before it in one write.
                     Logs ``stub: session/cancel <sid>`` on a cancel.
- ``reject_init``  - answers ``initialize`` with a JSON-RPC error.
- ``no_session``   - handshake fine, ``session/new`` errors (an auth-shaped message).
- ``no_session_sdk`` - like ``no_session``, but refused the way both ACP SDKs wrap
                     an unhandled exception: the placeholder ``Internal error`` as
                     the message and the reason in ``data.details``.
- ``no_session_other`` - like ``no_session``, but the refusal is about anything
                     else. The handshake still advertises an auth method, which is
                     the point: an advertisement is not evidence that THIS refusal
                     was about a credential.
- ``pi_needs_newer_pi`` - like ``no_session``, but refused the way pi-acp 0.0.34
                     refuses every session over a pi older than 0.81.0 (measured
                     2026-10-23 on pi 0.80.10).
- ``empty_turn``   - handshake and session fine, but the prompt produces no content
                     and still reports ``stopReason: end_turn``, with the real
                     reason on stderr. This is the shape measured on a live
                     ``hermes acp`` whose provider rejected the credential.
- ``empty_turn_no_tokens`` - like ``empty_turn``, but the answer also reports
                     zero tokens and says nothing on stderr: the shape measured
                     on a live ``opencode acp`` whose inference endpoint refused
                     the call and whose agent swallowed the refusal.
- ``empty_turn_unreadable_tokens`` - like ``empty_turn_no_tokens``, but the
                     total it reports is ``Infinity``: a value JSON parsers
                     accept and that is no count.
- ``failed_call``  - like ``ok``, but the tool call answers ``status: "failed"``
                     and the turn goes on to say something after it. A run that
                     failed a call and still finished, which is the shape a
                     record could not tell from one that worked.
- ``noisy``        - like ``ok``, but writes non-JSON diagnostics to stdout and a
                     large volume to stderr before answering.
- ``flood``        - like ``ok``, but writes one stderr line past the reader's limit,
                     followed by an ordinary one, before answering.
- ``npm_fetch_fails`` - dies before speaking with what npm 10 printed for an
                     unreachable registry, stack trace and all: the shape ``npx``
                     takes when it cannot fetch the adapter it was asked to run.
- ``npm_npx_entry_incomplete`` - dies with exit 254 and what npm 11.18 printed for an
                     exact-version spec whose npx cache entry holds the package and
                     no package.json: a download ended part-way, which no later
                     ``npx`` of that spec recovers from.
- ``asks``         - requests something raven does not implement (``fs/read_text_file``,
                     declared unsupported in ``CLIENT_CAPABILITIES``) and, having been
                     refused, ends the turn with no content and nothing on stderr. This
                     is the shape an adapter takes when raven answers "method not found".
- ``asks_late``    - holds prompts until two are in flight, then makes that same
                     unsupported request on the *second* session only and ends both
                     turns empty. For the cross-talk case: one shared connection, two
                     sessions, and only one of them asked for anything.
- ``permission``   - asks ``session/request_permission`` with a real option list and
                     answers the prompt with the ``optionId`` raven chose, so a test can
                     assert *which* option it picked rather than only that it answered.
- ``malformed_ids`` - sends a request id and a retraction id that no dict can
  hold, while an earlier answer is still in flight.
- ``elicits_then_retracts`` - asks ``elicitation/create``, then retracts it with
  ``$/cancel_request`` and ends the turn without ever reading an answer.
- ``elicits_then_streams`` - asks ``elicitation/create`` and does not wait for an
                     answer, then streams three chunks and ends the turn. Proves a
                     handler that blocks on a human does not stall delivery on the
                     same connection.
- ``elicits_then_dies`` - asks ``elicitation/create``, then exits: the connection
                     ends while raven is still answering. For the read-loop death
                     path, where a pending answer task must not outlive the loop.
- ``elicits_and_waits`` - asks ``elicitation/create`` and holds the prompt open
                     until raven answers it, then reports what was chosen. For the
                     end-to-end path: an agent's question reaching a real human and
                     the answer coming back into the same turn.
- ``elicits_first_then_serves`` - the first session's prompt asks
                     ``elicitation/create`` and holds; every later session streams
                     and ends the turn. The two-session case of the pooled
                     connection: one session's pending question must not stall
                     another's whole round trip.
- ``no_session_delete`` - like ``ok`` but ``sessionCapabilities`` does not
                     advertise ``delete``, so a gated client must skip the call.
- ``delete_fails``   - advertises ``delete`` and answers ``session/delete`` with
                     method-not-found, for the failure-log path.
- ``asks_user_and_waits`` - notifies an ``ask_user_request`` session update and holds
                     the prompt until raven sends ``_raven/clarify_respond``, then reports
                     the answer. Raven-X's extension route, end to end: a notification out
                     and a request back, rather than one request answered by its result.
- ``asks_user_then_streams`` - notifies the same question, does not wait, and streams
                     three chunks. Notifications are dispatched inline on raven's read
                     loop, so this is what fails if answering one blocks it.
- ``resume_only``  - declares ``sessionCapabilities.resume`` and no ``loadSession``, the
                     shape measured on DeepSeek Harness 0.2.2-rc.1: ``session/load`` is
                     method-not-found, and ``session/resume`` of a session this process
                     already holds is ``-32602 session is already active``.
- ``two_messages`` - a preamble, the tool calls it announced, then the answer, in the
                     order measured on codex-acp. One turn, two messages, and no
                     boundary in the chunks themselves. ``ACP_STUB_REPLY`` replaces the answer.
- ``cancelled``    - streams one chunk, then reports ``stopReason: "cancelled"``. The
                     shape measured on codex-acp when a turn is torn down part-way: a
                     reply that reads finished and is not.
- ``cancel_aware``  - holds the prompt open and answers it with
                      ``stopReason: "cancelled"`` only after a ``session/cancel``
                      notification arrives. Proves raven both sends the
                      notification and waits for the turn to settle.
- ``cancel_deaf``   - holds the prompt open and ignores ``session/cancel``
                      entirely, so the settle budget expires. Proves the timeout
                      path, which unbinds the session rather than reusing it.
- ``cancel_close``  - like ``cancel_aware``, and advertises ``session/close``.
                      The first turn leaves a real background process running;
                      an interrupt that stops at the turn leaves it alive, and
                      only the ``session/close`` kills it.
- ``cancel_close_resume`` - the same with ``loadSession`` off, the shape
                      (DeepSeek Harness) whose next dispatch must reopen the
                      closed session with ``session/resume``.
- ``meta``          - answers like ``ok`` and attaches an agent-authored ``_meta``
                      table to the prompt response, the field ACP reserves for
                      it. Proves the host keeps it on the run record verbatim.
- ``silent``       - reads and never answers, for the timeout path.
- ``resident``     - declares ``raven.residentWork``; a prompt arms an in-process
                     wake (``ACP_STUB_WAKE_S`` later it writes
                     ``ACP_STUB_WAKE_MARK``) and ends, and ``_raven/residentWork``
                     answers resident until the wake has fired.
- ``wedged``       - answers the first ``initialize`` and swallows everything
                     after it, pipes open, process alive: the shape where only
                     a probe round trip can tell nobody is home.
- ``mute``         - answers ``initialize``, then closes stdout and sleeps with
                     the process alive: the connection is dead, the pid is not.

Requests before ``initialize`` are refused, deliberately. A permissive stub is
what let a real bug through once already: two of the three live servers answer a
``session/new`` sent without a handshake, so the missing ``initialize`` in the
connection pool only surfaced against ``codex-acp``, which rejects it.
"""

from __future__ import annotations

import atexit
import json
import os
import subprocess
import sys
import threading
import time

MODE = os.environ.get("ACP_STUB_MODE", "ok")

_INITIALIZED = False

# npm 10.9.8, `npx -y @agentclientprotocol/claude-agent-acp@0.79.0` against
# `npm_config_registry=http://127.0.0.1:9/`, 2026-09-23 -- verbatim but for the
# node install prefix and the log path. The code line comes first and the
# stack trace after it, which is why a reader of the last 400 characters never
# sees the code.
_NPM_ECONNREFUSED = """npm error code ECONNREFUSED
npm error syscall connect
npm error errno ECONNREFUSED
npm error FetchError: request to http://127.0.0.1:9/@agentclientprotocol%2fclaude-agent-acp failed, reason: connect ECONNREFUSED 127.0.0.1:9
npm error     at ClientRequest.<anonymous> (/opt/node/lib/node_modules/npm/node_modules/minipass-fetch/lib/index.js:130:14)
npm error     at ClientRequest.emit (node:events:519:28)
npm error     at emitErrorEvent (node:_http_client:108:11)
npm error     at _destroy (node:_http_client:967:9)
npm error     at onSocketNT (node:_http_client:987:5)
npm error     at process.processTicksAndRejections (node:internal/process/task_queues:90:21) {
npm error   code: 'ECONNREFUSED',
npm error   errno: 'ECONNREFUSED',
npm error   syscall: 'connect',
npm error   address: '127.0.0.1',
npm error   port: 9,
npm error   type: 'system'
npm error }
npm error
npm error If you are behind a proxy, please make sure that the
npm error 'proxy' config is set properly.  See: 'npm help config'
npm error A complete log of this run can be found in: /home/someone/.npm/_logs/2026-09-23T14_16_44_007Z-debug-0.log
"""

# What npm 11.18.0 printed on 2026-10-23 for an npx entry left holding the
# package and no package.json, under the entry name of
# `@agentclientprotocol/claude-agent-acp@0.79.0` -- the spec `_through_npx` runs.
_NPM_NPX_ENTRY_INCOMPLETE = """npm error code ENOENT
npm error syscall open
npm error path /home/someone/.npm/_npx/523186a76b483a0d/package.json
npm error errno -2
npm error enoent Could not read package.json: Error: ENOENT: no such file or directory, open '/home/someone/.npm/_npx/523186a76b483a0d/package.json'
npm error enoent This is related to npm not being able to find a file.
npm error enoent
npm error A complete log of this run can be found in: /home/someone/.npm/_logs/2026-10-23T06_48_20_359Z-debug-0.log
"""

# A real server mints a distinct id per session; the counter keeps the stub from
# making concurrent sessions collide in a way no real agent would.
_SESSIONS = 0
# The cwd the last session/new named, for the mode that writes a file there.
_SESSION_CWD = ""
# What each session is currently answering with, so a resumed one can report it.
_SESSION_MODELS: dict[str, str] = {}
# The reasoning effort each session is on, for the same reason; the ACP option
# that carries it has its own id (`effort`) and category (`thought_level`).
_SESSION_EFFORTS: dict[str, str] = {}
# The sessions this process holds, opened or reopened here, for the agent that
# refuses to resume one of them.
_HELD: set[str] = set()

# The background command a held prompt left running, by session: a real agent's
# own work outlives the turn that started it, and only session/close ends it.
_JOBS: dict[str, subprocess.Popen] = {}
# Sessions a session/close released, so a prompt on one is refused the way a
# real agent refuses an id it no longer holds.
_CLOSED: set[str] = set()
# The close modes hold only a session's first prompt; a reopened session answers
# normally, which is what a resumed conversation does.
_HELD_FIRST: set[str] = set()

_CLOSE_MODES = ("cancel_close", "cancel_close_resume")

_SESSION_CAPS = {"fork": {}, "list": {}, "resume": {}}
if MODE != "no_session_delete":
    _SESSION_CAPS["delete"] = {}
if MODE in _CLOSE_MODES:
    _SESSION_CAPS["close"] = {}

_AGENT_VERSION = os.environ.get("ACP_STUB_AGENT_VERSION", "9.9.9")

CAPABILITIES = {
    "protocolVersion": 1,
    "agentInfo": {
        "name": os.environ.get("ACP_STUB_AGENT_NAME", "stub-agent"),
        **({"version": _AGENT_VERSION} if _AGENT_VERSION else {}),
    },
    "agentCapabilities": {
        "loadSession": True,
        "promptCapabilities": {"image": True},
        "sessionCapabilities": _SESSION_CAPS,
        # raven's own extension, the way a raven-as-agent announces it. Served
        # only in the ``steerable`` mode; declaring it everywhere keeps the
        # capability read under test in every other mode too.
        "_meta": {"raven.steer": {}},
        "mcpCapabilities": {"http": True, "sse": False},
    },
    "authMethods": [{"id": "stub-auth", "name": "Stub auth"}],
}
if MODE == "reportable":
    CAPABILITIES["agentCapabilities"]["_meta"]["raven.reportNow"] = True

# A close-mode agent that did not declare the method: for the rule that a host
# may call only what a handshake advertised.
if os.environ.get("ACP_STUB_NO_CLOSE"):
    _SESSION_CAPS.pop("close", None)

# An agent that never learned the extension, for the test that a client must
# not call what was not declared.
if os.environ.get("ACP_STUB_NO_STEER"):
    del CAPABILITIES["agentCapabilities"]["_meta"]
if MODE == "resident":
    CAPABILITIES["agentCapabilities"]["_meta"]["raven.residentWork"] = True
if MODE in ("resume_only", "cancel_close_resume"):
    del CAPABILITIES["agentCapabilities"]["loadSession"]

_WAKES: list = []


def start_job(session_id: str) -> None:
    """Start the background command a turn leaves running, and name its pid.

    A real process, not a marker: an interrupt that only ends the turn leaves
    it running, and only ``session/close`` kills it.
    """
    if session_id in _JOBS:
        return
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    _JOBS[session_id] = proc
    pid_file = os.environ.get("ACP_STUB_JOB_PID_FILE")
    if pid_file:
        with open(pid_file, "w", encoding="utf-8") as out:
            out.write(str(proc.pid))


def kill_job(session_id: str) -> None:
    proc = _JOBS.pop(session_id, None)
    if proc is None:
        return
    proc.kill()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def kill_all_jobs() -> None:
    for session_id in list(_JOBS):
        kill_job(session_id)


atexit.register(kill_all_jobs)


def arm_wake() -> None:
    """Fire once, ``ACP_STUB_WAKE_S`` from now, in this process: the armed cron job of a real agent."""

    def fire() -> None:
        with open(os.environ["ACP_STUB_WAKE_MARK"], "w", encoding="utf-8") as mark:
            mark.write("fired")
        _WAKES.remove(timer)

    timer = threading.Timer(float(os.environ.get("ACP_STUB_WAKE_S", "1.0")), fire)
    timer.daemon = True
    _WAKES.append(timer)
    timer.start()


# Whether a session open asked for the raw SDK messages; the adapter sends
# none otherwise, which is what keeps another agent's run out of the settle.
_RAW_OPTED_IN: list = []


def log_meta(method: str, params: dict) -> None:
    if "_meta" in params:
        print(f"stub: {method} meta={json.dumps(params['_meta'], sort_keys=True)}", file=sys.stderr, flush=True)
        claude = params["_meta"].get("claudeCode") if isinstance(params["_meta"], dict) else None
        if isinstance(claude, dict) and claude.get("emitRawSDKMessages"):
            _RAW_OPTED_IN.append(method)


# The settle scenarios write from timer threads beside the frame loop.
_SEND_LOCK = threading.Lock()
_BURST: list[str] | None = None


def send(frame: dict) -> None:
    with _SEND_LOCK:
        if _BURST is not None:
            _BURST.append(json.dumps(frame) + "\n")
            return
        sys.stdout.write(json.dumps(frame) + "\n")
        sys.stdout.flush()


def _in_one_write(act) -> None:
    """Run ``act`` with every frame it sends held back, then write them all at once."""
    global _BURST
    _BURST = []
    try:
        act()
    finally:
        with _SEND_LOCK:
            lines, _BURST = _BURST, None
            sys.stdout.write("".join(lines))
            sys.stdout.flush()


def ok(request_id, result) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "result": result})


def err(request_id, code, message, data=None) -> None:
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    send({"jsonrpc": "2.0", "id": request_id, "error": error})


def notify(method: str, params: dict) -> None:
    send({"jsonrpc": "2.0", "method": method, "params": params})


def update(session_id: str, payload: dict) -> None:
    notify("session/update", {"sessionId": session_id, "update": payload})


_PENDING: list = []

# Prompts held open until raven answers the permission request they triggered.
_AWAITING_PERMISSION: list = []

# Elicitations held open until raven answers (elicits_and_waits).
_AWAITING_ELICITATION: list = []

# Prompts held open until the client cancels them (cancel_aware / cancel_deaf).
_AWAITING_CANCEL: list = []

# A request id no dict can hold, and the prompt waiting on its answer
# (malformed_ids). The schema says a RequestId is null, an integer or a
# string; this is what a peer that does not read the schema can still send.
_UNHASHABLE_ID = [7]
_AWAITING_MALFORMED: list = []
# Prompts held open until raven answers an ask_user_request (asks_user_and_waits).
_AWAITING_ASK_USER: list = []


def ask_user(session_id: str, request_id: str, question: str, choices: list) -> None:
    """Raven-X's extension: a question as a session update, not as a request."""
    update(
        session_id,
        {
            "sessionUpdate": "ask_user_request",
            "requestId": request_id,
            "question": question,
            "choices": choices,
        },
    )


def handle_clarify_respond(request_id, params) -> None:
    """Answer the extension method, then finish whatever prompt was waiting on it."""
    ok(request_id, {"delivered": bool(_AWAITING_ASK_USER)})
    if not _AWAITING_ASK_USER:
        return
    answer = params.get("answer")
    answer = answer if isinstance(answer, str) else ""
    held_request, session_id = _AWAITING_ASK_USER.pop(0)
    update(
        session_id,
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"answered:{answer or 'none'}"}},
    )
    ok(held_request, {"stopReason": "end_turn"})


# Prompts held open until a steer arrives (steerable): the turn then answers the
# steered text, so a test can tell a merged steer from a dropped one.
_AWAITING_STEER: list = []


def hold_prompt_for_steer(request_id, session_id, params) -> None:
    if MODE == "reportable":
        _AWAITING_STEER.append((request_id, session_id, (params.get("_meta") or {}).get("raven.reportNowId")))
    else:
        _AWAITING_STEER.append((request_id, session_id))
        update(session_id, {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "starting"}})
    update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "on it"}})


def handle_steer(request_id, params) -> None:
    text = params.get("text") or ""
    if MODE == "reportable":
        if not _AWAITING_STEER or params.get("intent") != "report_now":
            ok(request_id, {"status": "not_running"})
            return
        prompt_id, session_id, token = _AWAITING_STEER[0]
        if not token or token != params.get("promptId") or session_id != params.get("sessionId"):
            ok(request_id, {"status": "not_running"})
            return
        _AWAITING_STEER.pop(0)
        ok(request_id, {"status": "report_requested"})
        update(
            session_id,
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Early work summary"}},
        )
        ok(prompt_id, {"stopReason": "end_turn", "_meta": {"raven.reportedEarly": True}})
        return
    if MODE != "steerable" or not _AWAITING_STEER:
        ok(request_id, {"status": "no_turn"})
        return
    prompt_id, session_id = _AWAITING_STEER.pop(0)
    # What a raven agent does on an accepted steer: announce the person's words
    # on the session stream, then answer them, then the turn ends.
    update(session_id, {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": text}})
    ok(request_id, {"status": "injected"})
    update(
        session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"steered: {text}"}}
    )
    ok(prompt_id, {"stopReason": "end_turn"})


def handle_response(frame) -> None:
    """Finish a held prompt once raven has answered the permission or elicitation request."""
    if MODE == "malformed_ids":
        # The turn ends only when raven answers the request whose id no dict
        # can hold, so a read loop that died on the retraction before it shows
        # up as a failed prompt rather than as a quiet difference.
        if frame.get("id") != _UNHASHABLE_ID or not _AWAITING_MALFORMED:
            return
        request_id, session_id = _AWAITING_MALFORMED.pop(0)
        ok(request_id, {"stopReason": "end_turn"})
        return
    if _AWAITING_ELICITATION:
        content = ((frame.get("result") or {}).get("content")) or {}
        picked = content.get("backend") or "no-answer"
        request_id, session_id = _AWAITING_ELICITATION.pop(0)
        update(
            session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"using:{picked}"}}
        )
        ok(request_id, {"stopReason": "end_turn"})
        return
    if not _AWAITING_PERMISSION:
        return
    outcome = ((frame.get("result") or {}).get("outcome")) or {}
    chosen = outcome.get("optionId") or outcome.get("outcome") or "no-answer"
    request_id, session_id = _AWAITING_PERMISSION.pop(0)
    update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"chose:{chosen}"}})
    ok(request_id, {"stopReason": "end_turn"})


def _permission_input() -> dict:
    """The command a ``permission`` request names, when the test set one."""
    command = os.environ.get("ACP_STUB_COMMAND")
    return {"rawInput": {"command": command}} if command else {}


def _empty_answer(request_id) -> None:
    """A turn that says nothing, in the shape the mode measures.

    ``empty_turn`` is the credential refusal the agent reported on stderr;
    ``empty_turn_no_tokens`` is the shape measured on a live opencode, where
    the refusal was swallowed and only a zero token count says the model call
    never ran.
    """
    if MODE == "empty_turn_no_tokens":
        ok(request_id, {"stopReason": "end_turn", "usage": {"totalTokens": 0, "inputTokens": 0, "outputTokens": 0}})
        return
    if MODE == "empty_turn_unreadable_tokens":
        ok(request_id, {"stopReason": "end_turn", "usage": {"totalTokens": float("inf")}})
        return
    print("provider rejected the credential: HTTP 401", file=sys.stderr, flush=True)
    ok(request_id, {"stopReason": "end_turn"})


_PROMPTS = 0


def _ended() -> dict:
    """A finished prompt's result, with ``ACP_STUB_PROMPT_USAGE`` as its ``usage`` when set."""
    answered: dict = {"stopReason": "end_turn"}
    if counts := os.environ.get("ACP_STUB_PROMPT_USAGE"):
        answered["usage"] = json.loads(counts)
    return answered


def _answers_without_a_turn(request_id, session_id: str) -> bool:
    """The prompts that end the turn before any mode's own script runs.

    A session this process released is refused first: no later prompt may
    revive an id ``session/close`` ended. ``ACP_STUB_EMPTY_PROMPTS`` applies
    whatever the mode, so it settles next; a resident prompt then arms its wake
    and ends, and a settle scenario plays its frames and answers.
    """
    if session_id in _CLOSED:
        err(request_id, -32602, f"unknown session {session_id}")
        return True
    if _PROMPTS <= int(os.environ.get("ACP_STUB_EMPTY_PROMPTS", "0")):
        ok(request_id, _ended())
        return True
    if MODE == "resident":
        arm_wake()
        ok(request_id, {"stopReason": "end_turn"})
        return True
    if MODE == "settle" and (scenario := os.environ.get("ACP_STUB_SETTLE")):
        if scenario == "burst":
            _in_one_write(lambda: settle_prompt(request_id, session_id, scenario))
        else:
            settle_prompt(request_id, session_id, scenario)
        return True
    return False


def _raw(session_id: str, message: dict) -> None:
    if not _RAW_OPTED_IN:
        return
    notify("_claude/sdkMessage", {"sessionId": session_id, "message": message})


def _state(session_id: str, state: str) -> None:
    _raw(session_id, {"type": "system", "subtype": "session_state_changed", "state": state})


def _level(session_id: str, *task_ids: str) -> None:
    tasks = [{"task_id": t, "task_type": "local_bash", "description": _SETTLE_TASKS[t]} for t in task_ids]
    _raw(session_id, {"type": "system", "subtype": "background_tasks_changed", "tasks": tasks})


def _task_started(session_id: str, task_id: str, call_id: str, tool: str) -> None:
    update(
        session_id,
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": tool,
            "kind": "execute",
            "status": "pending",
            "_meta": {"claudeCode": {"toolName": tool}},
        },
    )
    _raw(
        session_id,
        {
            "type": "system",
            "subtype": "task_started",
            "task_id": task_id,
            "tool_use_id": call_id,
            "task_type": "local_bash",
            "is_backgrounded": True,
            "description": _SETTLE_TASKS[task_id],
        },
    )


def _say(session_id: str, text: str) -> None:
    update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})


def _result(session_id: str, read: int = 3, wrote: int = 5) -> None:
    usage = {
        "input_tokens": read,
        "output_tokens": wrote,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }
    _raw(session_id, {"type": "result", "subtype": "success", "usage": usage})


_SETTLE_TASKS = {"t1": "sleep job", "t2": "watch log"}


def _later(delay: float, act) -> None:
    timer = threading.Timer(delay, act)
    timer.daemon = True
    timer.start()


def settle_prompt(request_id, session_id: str, scenario: str) -> None:
    """One ``ACP_STUB_SETTLE`` scenario: the frames before the answer, the answer, and the timed rest."""
    if scenario == "no_state":
        _say(session_id, "pong")
        ok(request_id, _ended())
        return
    monitor = scenario == "bash_monitor"
    _state(session_id, "running")
    _task_started(session_id, "t1", "c1", "Bash")
    if monitor:
        _task_started(session_id, "t2", "c2", "Monitor")
    held = ("t2",) if monitor else ()
    _level(session_id, "t1", *held)
    _say(session_id, "started")
    _result(session_id)
    ok(request_id, _ended())
    if scenario == "burst":
        _state(session_id, "idle")
        _level(session_id)
        _state(session_id, "running")
        _say(session_id, "final: burst")
        _result(session_id)
        _state(session_id, "idle")
        return
    if scenario in ("forever", "forever_action", "forever_spent", "dies"):
        _state(session_id, "requires_action" if scenario == "forever_action" else "running")
        if scenario == "forever_spent":
            _result(session_id, 7, 11)
        if scenario == "dies":
            _later(0.5, lambda: os._exit(0))
        return
    _state(session_id, "idle")

    def wake() -> None:
        _state(session_id, "running")
        _say(session_id, "final: done")
        _result(session_id)
        _state(session_id, "idle")

    def task_ends() -> None:
        _level(session_id, *held)
        if scenario in ("bash", "bash_monitor"):
            wake()
        elif scenario == "idle_end":
            _later(0.5, wake)

    _later(0.3, task_ends)


def _hold_for_cancel(request_id, session_id) -> bool:
    """Hold this prompt open, for the modes that end it on ``session/cancel``.

    The close modes hold only a session's first turn and leave a real background
    command running; a resumed session answers normally.
    """
    if MODE in _CLOSE_MODES:
        if session_id in _HELD_FIRST:
            return False
        _HELD_FIRST.add(session_id)
        start_job(session_id)
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "working"}})
        _AWAITING_CANCEL.append((request_id, session_id))
        return True
    if MODE in ("cancel_aware", "cancel_deaf"):
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "working"}})
        _AWAITING_CANCEL.append((request_id, session_id))
        return True
    return False


def handle_prompt(request_id, params) -> None:
    global _PROMPTS
    _PROMPTS += 1
    session_id = params.get("sessionId") or "stub-session-1"
    if _answers_without_a_turn(request_id, session_id):
        return
    if MODE == "dies_mid_turn":
        # Half an answer, then the process is gone: the prompt went out and
        # fails on the client side with the connection, not with a reply.
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "half"}})
        sys.stdout.flush()
        os._exit(5)
    if MODE == "echo_blocks":
        # Answer with what the prompt carried, block by block, so a test can see
        # the attachments the client put beside the text.
        seen = [
            {k: v for k, v in block.items() if k in ("type", "name", "uri", "text")}
            for block in (params.get("prompt") or [])
            if isinstance(block, dict)
        ]
        update(
            session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": json.dumps(seen)}}
        )
        ok(request_id, {"stopReason": "end_turn"})
        return
    if MODE == "writes_file":
        # Leaves a file in the session directory, the way an agent's own tools
        # would, so a test can see what the host collects afterwards.
        import pathlib

        out = pathlib.Path(_SESSION_CWD or ".") / "out"
        out.mkdir(parents=True, exist_ok=True)
        (out / "result.txt").write_text("made by the agent\n", encoding="utf-8")
        (pathlib.Path(_SESSION_CWD or ".") / "notes.md").write_text("# notes\n", encoding="utf-8")
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "wrote it"}})
        ok(request_id, {"stopReason": "end_turn"})
        return
    if MODE == "asks_late":
        _PENDING.append((request_id, session_id))
        if len(_PENDING) < 2:
            return
        asker = _PENDING[-1][1]
        send(
            {
                "jsonrpc": "2.0",
                "id": 9002,
                "method": "fs/read_text_file",
                "params": {"sessionId": asker, "path": "/etc/hostname"},
            }
        )
        for rid, _sid in _PENDING:
            ok(rid, {"stopReason": "end_turn"})
        _PENDING.clear()
        return
    if MODE == "stray_session":
        # An update for a session nobody is listening to. Real adapters produce
        # these as late frames after a turn settles; emitting one mid-turn is the
        # only way to make the case reproducible.
        update("no-such-session", {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "??"}})
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "pong"}})
        ok(request_id, {"stopReason": "end_turn"})
        return
    if MODE == "meta":
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "pong"}})
        ok(
            request_id,
            {
                "stopReason": "end_turn",
                "_meta": {"vendor.report": {"status": "ready", "count": 2}, "vendor.flag": True},
            },
        )
        return
    if MODE == "output_limit":
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "pong"}})
        ok(request_id, {"stopReason": "max_tokens"})
        return
    if MODE == "asks":
        send(
            {
                "jsonrpc": "2.0",
                "id": 9001,
                "method": "fs/read_text_file",
                "params": {"sessionId": session_id, "path": "/etc/hostname"},
            }
        )
        # A real adapter gives up on the tool it could not run; the turn ends
        # with nothing, and stderr stays empty.
        ok(request_id, {"stopReason": "end_turn"})
        return
    if MODE == "permission":
        # Reversed relative to how an adapter lists them, so a client that
        # answered with "the first option" instead of choosing by kind fails
        # this rather than passing by luck.
        send(
            {
                "jsonrpc": "2.0",
                "id": 9003,
                "method": "session/request_permission",
                "params": {
                    "sessionId": session_id,
                    "toolCall": {"toolCallId": "t1", "kind": "execute", **_permission_input()},
                    "options": [
                        {"optionId": "no", "name": "Reject", "kind": "reject_once"},
                        {"optionId": "once", "name": "Allow Once", "kind": "allow_once"},
                        {"optionId": "always", "name": "Allow for Session", "kind": "allow_always"},
                    ],
                },
            }
        )
        _AWAITING_PERMISSION.append((request_id, session_id))
        return
    if MODE == "elicits_and_waits":
        _AWAITING_ELICITATION.append((request_id, session_id))
        send(
            {
                "jsonrpc": "2.0",
                "id": 9002,
                "method": "elicitation/create",
                "params": {
                    "sessionId": session_id,
                    "mode": "form",
                    "message": "which backend?",
                    "requestedSchema": {
                        "type": "object",
                        "properties": {"backend": {"type": "string", "enum": ["redis", "memcached"]}},
                    },
                },
            }
        )
        return
    if MODE == "elicits_first_then_serves":
        if session_id == "stub-session-1":
            _AWAITING_ELICITATION.append((request_id, session_id))
            send(
                {
                    "jsonrpc": "2.0",
                    "id": 9002,
                    "method": "elicitation/create",
                    "params": {
                        "sessionId": session_id,
                        "mode": "form",
                        "message": "which backend?",
                        "requestedSchema": {
                            "type": "object",
                            "properties": {"backend": {"type": "string", "enum": ["redis", "memcached"]}},
                        },
                    },
                }
            )
            return
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "pong"}})
        ok(request_id, {"stopReason": "end_turn"})
        return
    if MODE == "asks_user_and_waits":
        _AWAITING_ASK_USER.append((request_id, session_id))
        ask_user(session_id, "q-1", "which market?", ["EU", "US"])
        return
    if MODE == "asks_user_then_streams":
        ask_user(session_id, "q-1", "which market?", ["EU", "US"])
        for i in range(3):
            update(
                session_id,
                {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"chunk{i}"}},
            )
        ok(request_id, {"stopReason": "end_turn"})
        return
    if MODE == "elicits_then_streams":
        # Asks and does NOT wait: the test asserts the client's read loop is
        # still delivering updates while the question is unanswered.
        send(
            {
                "jsonrpc": "2.0",
                "id": 9001,
                "method": "elicitation/create",
                "params": {
                    "sessionId": session_id,
                    "mode": "form",
                    "message": "which one?",
                    "requestedSchema": {"type": "object", "properties": {"pick": {"type": "string"}}},
                },
            }
        )
        for i in range(3):
            update(
                session_id,
                {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"chunk{i}"}},
            )
        ok(request_id, {"stopReason": "end_turn"})
        return
    if MODE == "elicits_then_dies":
        send(
            {
                "jsonrpc": "2.0",
                "id": 9001,
                "method": "elicitation/create",
                "params": {
                    "sessionId": session_id,
                    "mode": "form",
                    "message": "which one?",
                    "requestedSchema": {"type": "object", "properties": {"pick": {"type": "string"}}},
                },
            }
        )
        sys.exit(0)
    if MODE == "elicits_then_retracts":
        # Asks, then takes it back the way the reference SDK does when a request's
        # cancellation signal fires, and ends the turn without reading an answer.
        send(
            {
                "jsonrpc": "2.0",
                "id": 9003,
                "method": "elicitation/create",
                "params": {
                    "sessionId": session_id,
                    "mode": "form",
                    "message": "which one?",
                    "requestedSchema": {
                        "type": "object",
                        "properties": {"first": {"type": "string"}, "second": {"type": "string"}},
                    },
                },
            }
        )
        # Long enough that the client has certainly started answering: the point
        # of the mode is a retraction that lands mid-form, not before it.
        time.sleep(0.3)
        notify("$/cancel_request", {"requestId": 9003})
        ok(request_id, {"stopReason": "end_turn"})
        return
    if MODE == "malformed_ids":
        # Both places raven indexes a peer's id: a retraction's `requestId`, and
        # an inbound request's own `id`. The retraction goes second, while the
        # first request is still unanswered, because an empty index never hashes
        # the key it is asked for and so hides the whole thing.
        _AWAITING_MALFORMED.append((request_id, session_id))
        send(
            {
                "jsonrpc": "2.0",
                "id": 9004,
                "method": "elicitation/create",
                "params": {
                    "sessionId": session_id,
                    "mode": "form",
                    "message": "park",
                    "requestedSchema": {"type": "object", "properties": {"a": {"type": "string"}}},
                },
            }
        )
        time.sleep(0.3)
        notify("$/cancel_request", {"requestId": [1]})
        send(
            {
                "jsonrpc": "2.0",
                "id": _UNHASHABLE_ID,
                "method": "elicitation/create",
                "params": {
                    "sessionId": session_id,
                    "mode": "form",
                    "message": "answer",
                    "requestedSchema": {"type": "object", "properties": {"a": {"type": "string"}}},
                },
            }
        )
        return
    if MODE == "two_messages":
        # The order measured on codex-acp: a preamble in several chunks, the
        # tool calls it announced, then the answer itself.
        # The thought and the usage update sit *inside* a message, which is what
        # makes this stub able to tell a tool-call boundary from any-other-update:
        # breaking on those would split both messages in half.
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "let me "}})
        update(session_id, {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "planning"}})
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "look."}})
        update(session_id, {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "ls", "status": "pending"})
        update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed"})
        answer = os.environ.get("ACP_STUB_REPLY")
        opening, rest = ("it is ", "a repo.") if answer is None else ("", answer)
        if opening:
            update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": opening}})
        update(session_id, {"sessionUpdate": "usage_update", "size": 1000, "used": 7})
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": rest}})
        ok(request_id, {"stopReason": "end_turn"})
        return
    if MODE in ("many_steps", "many_steps_held"):
        # A long run: a hundred messages, each followed by the call it announced.
        # Held, the turn stays open past the live writer's one-second interval
        # after the last of them, so its timer fires with every step still due.
        for i in range(100):
            update(
                session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"step {i}."}}
            )
            update(
                session_id, {"sessionUpdate": "tool_call", "toolCallId": f"t{i}", "title": "ls", "status": "pending"}
            )
            update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": f"t{i}", "status": "completed"})
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "done."}})
        if MODE == "many_steps_held":
            sys.stdout.flush()
            time.sleep(1.3)
        ok(request_id, {"stopReason": "end_turn", "usage": {"inputTokens": 120, "outputTokens": 30}})
        return
    if MODE == "ends_on_a_step":
        # Two messages, each followed by the call it announced, and nothing said
        # after the second call: the turn's last frame is a step.
        first = {"type": "text", "text": "first, the files."}
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": first})
        update(session_id, {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "ls", "status": "pending"})
        update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed"})
        second = {"type": "text", "text": "saving it to notes.md."}
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": second})
        update(session_id, {"sessionUpdate": "tool_call", "toolCallId": "t2", "title": "write", "status": "pending"})
        update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": "t2", "status": "completed"})
        ok(request_id, {"stopReason": "end_turn"})
        return
    if _hold_for_cancel(request_id, session_id):
        return
    if MODE in ("steerable", "reportable"):
        hold_prompt_for_steer(request_id, session_id, params)
        return
    if MODE == "cancelled":
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "I will "}})
        update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "start by"}})
        ok(request_id, {"stopReason": "cancelled"})
        return
    if MODE == "kimi_refuses":
        # Kimi Code 2.1.0's shape for a provider refusing the credential: the
        # provider's status and words behind its own "Authentication required".
        err(request_id, -32000, os.environ.get("ACP_STUB_MESSAGE", "Authentication required"))
        return
    if MODE == "prompt_hangs":
        # Kimi Code waiting on a provider that never answers: the prompt is
        # taken and never finished.
        return
    if lines := os.environ.get("ACP_STUB_STDERR_LINES"):
        # An agent that says something on stderr every prompt: that many lines,
        # numbered by prompt and line, so a replay's range can be read off them.
        for i in range(1, int(lines) + 1):
            print(f"stub: prompt {_PROMPTS} stderr {i}", file=sys.stderr)
        sys.stderr.flush()
    if (delay := os.environ.get("ACP_STUB_PROMPT_DELAY_S")) and _PROMPTS >= int(
        os.environ.get("ACP_STUB_PROMPT_DELAY_FROM", "1")
    ):
        # A provider that takes its time: the prompt is answered after the delay
        # -- from the first prompt, or from the one ACP_STUB_PROMPT_DELAY_FROM names.
        time.sleep(float(delay))
    if MODE in ("empty_turn", "empty_turn_no_tokens", "empty_turn_unreadable_tokens"):
        _empty_answer(request_id)
        return
    update(session_id, {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "thinking"}})
    # The shape measured on claude-agent-acp and opencode alike: the opening
    # frame announces the call with an empty rawInput, the arguments follow on a
    # later update, and the result arrives wrapped as ToolCallContent rather
    # than as a bare content block. `kind` rides on both, as it does on the wire
    # -- it is what names the tool, and a stub that omitted it would only ever
    # exercise the unclassified fallback.
    update(
        session_id,
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "t1",
            "title": "read_file src/a.py",
            "kind": "read",
            "status": "pending",
            "rawInput": {},
        },
    )
    update(
        session_id,
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "t1",
            "kind": "read",
            "status": "in_progress",
            "rawInput": {"path": "src/a.py"},
        },
    )
    update(
        session_id,
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "t1",
            # Saying something after it matters: a turn that ends ON a failed
            # call is already refused upstream, and the case this mode is for is
            # the one that goes on and finishes.
            "status": "failed" if MODE == "failed_call" else "completed",
            "content": [{"type": "content", "content": {"type": "text", "text": "the file says hello"}}],
        },
    )
    reply = os.environ.get("ACP_STUB_REPLY", "pong")
    update(session_id, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": reply}})
    reported = json.loads(os.environ.get("ACP_STUB_USAGE_UPDATE", '{"size": 1000, "used": 42}'))
    if per_prompt := os.environ.get("ACP_STUB_COST_PER_PROMPT"):
        # Cumulative, as the schema defines it: the process's whole spend so far.
        reported["cost"] = {"amount": round(float(per_prompt) * _PROMPTS, 6), "currency": "USD"}
    update(session_id, {"sessionUpdate": "usage_update", **reported})
    ok(request_id, _ended())


def handle_cancel(params) -> None:
    """Settle a held prompt on ``session/cancel``, unless this mode ignores it."""
    if MODE == "settle":
        print(f"stub: session/cancel {params.get('sessionId')}", file=sys.stderr, flush=True)
        return
    if (MODE != "cancel_aware" and MODE not in _CLOSE_MODES) or os.environ.get("ACP_STUB_NO_CANCEL_REPLY"):
        return
    settle_cancelled_prompt(params.get("sessionId"))


def settle_cancelled_prompt(session_id) -> None:
    for held in list(_AWAITING_CANCEL):
        if held[1] != session_id:
            continue
        _AWAITING_CANCEL.remove(held)
        ok(held[0], {"stopReason": "cancelled"})


def handle_close(request_id, params) -> None:
    """Release a session: its background work ends and its id is no longer held."""
    sid = str(params.get("sessionId"))
    print(f"stub: session/close {sid}", file=sys.stderr, flush=True)
    reply = os.environ.get("ACP_STUB_CLOSE_REPLY")
    if reply == "refused":
        err(request_id, -32603, "close refused")
        return
    settle_cancelled_prompt(sid)
    kill_job(sid)
    _HELD.discard(sid)
    _CLOSED.add(sid)
    if reply != "lost":
        ok(request_id, {})


def handle_session_control(method, request_id, params) -> None:
    if method == "session/close":
        handle_close(request_id, params)
    else:
        handle_cancel(params)


def _reopened(sid: str) -> dict:
    """What ``session/load`` and ``session/resume`` answer: the reopened session's options.

    A resumed session reports the model it is actually on, which is whatever it
    was last switched to. A host that read this as the session's original would
    restore the override it meant to undo.
    """
    _HELD.add(sid)
    _CLOSED.discard(sid)
    return {
        "configOptions": [
            {
                "id": "model",
                "category": "model",
                "type": "select",
                "currentValue": _SESSION_MODELS.get(sid, "stub:model-a"),
                "options": [],
            },
            {
                "id": "effort",
                "category": "thought_level",
                "type": "select",
                "currentValue": _SESSION_EFFORTS.get(sid, "default"),
                "options": [
                    {"value": "low", "name": "low"},
                    {"value": "high", "name": "high"},
                    {"value": "max", "name": "max"},
                    {"value": "default", "name": "default"},
                ],
            },
        ]
    }


def _set_config_option(request_id, params) -> None:
    """One ``session/set_config_option`` frame: the model, or the reasoning effort.

    Split out of ``main`` when the effort arm pushed its complexity past the
    gate; the two options share the log-on-entry rule below, so they stay one
    handler.
    """
    # Logged on entry, not on success: a test asserting that NO frame was sent
    # has to see every frame, and a print behind the refusals below leaves an
    # unrequested call looking identical to no call at all.
    print(
        f"stub: session/set_config_option {params.get('configId')}={params.get('value')}",
        file=sys.stderr,
        flush=True,
    )
    if MODE == "refuse_restore" and params.get("value") == "stub:model-a":
        # Takes a switch and refuses the way back, which is the shape a host
        # has to survive: it moved the session and cannot unmove it.
        err(request_id, -32011, "will not switch back to 'stub:model-a'")
    elif MODE == "no_models":
        err(request_id, -32602, "unknown configuration option 'model'")
    elif params.get("configId") == "effort":
        if params.get("value") not in ("low", "high", "max", "default"):
            err(request_id, -32011, f"will not switch to effort {params.get('value')!r}")
        else:
            _SESSION_EFFORTS[str(params.get("sessionId"))] = str(params.get("value"))
            ok(request_id, {"configOptions": []})
    elif params.get("configId") != "model":
        err(request_id, -32602, f"unknown configuration option {params.get('configId')!r}")
    elif params.get("value") not in ("stub:model-a", "stub:model-b"):
        # The runtime's own refusal, with its own code: a value it will not
        # write is not an internal error.
        err(request_id, -32011, f"will not switch to {params.get('value')!r}")
    else:
        _SESSION_MODELS[str(params.get("sessionId"))] = str(params.get("value"))
        ok(request_id, {"configOptions": []})


def main() -> None:
    global _INITIALIZED
    if MODE == "abort":
        # Dies before speaking, with the reason on stderr only -- the npx shape
        # where the adapter's install/startup fails.
        print("stub: cannot start, the registry is unreachable", file=sys.stderr, flush=True)
        sys.exit(3)
    if MODE == "npm_fetch_fails":
        sys.stderr.write(_NPM_ECONNREFUSED)
        sys.stderr.flush()
        sys.exit(1)
    if MODE == "npm_npx_entry_incomplete":
        sys.stderr.write(_NPM_NPX_ENTRY_INCOMPLETE)
        sys.stderr.flush()
        sys.exit(254)
    if MODE == "noisy":
        sys.stdout.write("[plugins] stub diagnostics on stdout\n")
        sys.stdout.flush()
        sys.stderr.write("x" * 50_000 + "\n")
        sys.stderr.flush()
    if MODE == "flood":
        # One line past the reader's limit, then an ordinary one. Sized against
        # `client._READER_LIMIT` rather than against the litellm dump that found
        # this (146 KiB, which the raised limit now carries), because the case
        # under test is what the reader does when a line does not fit at all. The
        # line after it is how a test tells "survived the raise" apart from "went
        # on draining".
        sys.stderr.write("x" * (9 * 1024 * 1024) + "\n")
        sys.stderr.write("stub: still talking after the flood\n")
        sys.stderr.flush()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            frame = json.loads(line)
        except ValueError:
            continue
        if MODE == "silent":
            continue
        if MODE == "wedged" and _INITIALIZED:
            # The other real outage shape: the handshake worked, then the frame
            # loop stopped answering while the process and both pipes live on.
            # Everything after the first initialize is read and swallowed --
            # the repeat-initialize probe included, which is the point.
            continue
        method = frame.get("method")
        request_id = frame.get("id")
        params = frame.get("params") or {}
        # A frame with no method is raven answering something this stub asked.
        # Without this branch it fell through to the unknown-method arm below
        # and the stub replied to a reply.
        if method is None:
            handle_response(frame)
            continue
        if method == "initialize":
            if MODE == "reject_init":
                err(request_id, -32602, "Invalid params")
            else:
                _INITIALIZED = True
                ok(request_id, CAPABILITIES)
                if MODE == "mute":
                    # The pathological shape behind one real outage: the server
                    # stops speaking (stdout closes) while the PROCESS lives on
                    # -- an npx wrapper waiting on a dead child looks exactly
                    # like this. The stderr line is the only account of why.
                    # os.close(1), not sys.stdout.close(): only the raw close
                    # actually drops the pipe's write end.
                    print("stub: worker died after the handshake", file=sys.stderr, flush=True)
                    sys.stdout.flush()
                    os.close(1)
                    import time

                    time.sleep(60)
                    return
        elif method in ("session/cancel", "session/close"):
            handle_session_control(method, request_id, params)
            continue
        elif not _INITIALIZED:
            err(request_id, -32603, "Internal error: no initialize was received on this connection")
        elif method == "session/new":
            global _SESSION_CWD
            _SESSION_CWD = str(params.get("cwd") or "")
            log_meta(method, params)
            if MODE == "no_session":
                err(request_id, -32000, "no api key configured for this agent")
            elif MODE == "no_session_other":
                err(request_id, -32000, "selected model is unavailable")
            elif MODE == "pi_needs_newer_pi":
                err(
                    request_id,
                    -32603,
                    "Internal error: pi get_available_thinking_levels failed: Unknown command: get_available_thinking_levels",
                    {},
                )
            elif MODE == "kimi_not_ready":
                # Kimi Code 2.1.0 refuses every session it cannot start this way,
                # signed out, keyless or with a config it cannot parse alike.
                err(request_id, -32000, "Authentication required")
            elif MODE == "no_session_sdk":
                err(
                    request_id,
                    -32603,
                    "Internal error",
                    {"details": "Stub is not connected to any AI provider yet. Add an API key to pick one."},
                )
            else:
                global _SESSIONS
                _SESSIONS += 1
                _SESSION_MODELS[f"stub-session-{_SESSIONS}"] = "stub:model-a"
                _HELD.add(f"stub-session-{_SESSIONS}")
                ok(
                    request_id,
                    {
                        "sessionId": f"stub-session-{_SESSIONS}",
                        "models": {
                            "availableModels": [
                                {"modelId": "stub:model-a", "name": "model-a"},
                                {"modelId": "stub:model-b", "name": "model-b"},
                                {"name": "no-id-so-skipped"},
                            ]
                        },
                        "modes": {
                            "currentModeId": "fast",
                            "availableModes": [
                                {"id": "fast", "name": "Fast", "description": "converges early"},
                                {"id": "deep", "name": "Deep", "description": "searches longer"},
                                {"name": "no-id-so-skipped"},
                            ],
                        },
                        # The stable model surface, as raven's own ACP server
                        # serves it and as every agent this host drives answers:
                        # one configOptions entry with category "model", grouped
                        # choices under it. `models.availableModels` above is the
                        # older key, kept because the reader for it is still
                        # there and a stub that dropped it would stop covering
                        # the agents that do send it.
                        "configOptions": [
                            {
                                "id": "mode",
                                "category": "mode",
                                "type": "select",
                                "options": [{"value": "ignored", "name": "not a model"}],
                            },
                            {
                                "id": "model",
                                "name": "Model",
                                "category": "model",
                                "type": "select",
                                "currentValue": _SESSION_MODELS[f"stub-session-{_SESSIONS}"],
                                "options": [
                                    {
                                        "group": "stub",
                                        "name": "Stub",
                                        "options": [
                                            {"value": "stub:model-a", "name": "model-a"},
                                            {"value": "stub:model-b", "name": "model-b"},
                                            {"name": "no-value-so-skipped"},
                                        ],
                                    }
                                ],
                            },
                            {
                                "id": "effort",
                                "name": "Effort",
                                "category": "thought_level",
                                "type": "select",
                                "currentValue": _SESSION_EFFORTS.get(f"stub-session-{_SESSIONS}", "default"),
                                "options": [
                                    {"value": "low", "name": "low"},
                                    {"value": "high", "name": "high"},
                                    {"value": "max", "name": "max"},
                                    {"value": "default", "name": "default"},
                                ],
                            },
                        ],
                    },
                )
        elif method == "session/set_config_option":
            _set_config_option(request_id, params)
        elif method == "session/set_mode":
            if MODE == "no_modes":
                err(request_id, -32601, "session/set_mode is not implemented")
            elif params.get("modeId") not in ("fast", "deep"):
                err(request_id, -32602, f"unknown mode {params.get('modeId')!r}")
            else:
                print(f"stub: session/set_mode {params.get('modeId')}", file=sys.stderr, flush=True)
                ok(request_id, {})
        elif method == "session/load":
            log_meta(method, params)
            if MODE == "resume_only":
                err(request_id, -32601, "session/load is not implemented")
            elif params.get("sessionId") == "pruned-session":
                err(request_id, -32001, "Session not found")
            else:
                ok(request_id, _reopened(str(params.get("sessionId"))))
        elif method == "session/resume":
            log_meta(method, params)
            sid = str(params.get("sessionId"))
            if sid in _HELD:
                err(request_id, -32602, f"Invalid params: session is already active: {sid}")
            elif sid == "pruned-session":
                err(request_id, -32602, f"Invalid params: session is not resumable: {sid}")
            else:
                print(f"stub: session/resume {sid}", file=sys.stderr, flush=True)
                ok(request_id, _reopened(sid))
        elif method == "session/delete":
            if MODE == "delete_fails":
                err(request_id, -32601, "session/delete is not implemented")
            else:
                print(f"stub: session/delete for {params.get('sessionId')}", file=sys.stderr, flush=True)
                ok(request_id, {})
        elif method == "_raven/clarify_respond":
            handle_clarify_respond(request_id, params)
        elif method == "session/prompt":
            handle_prompt(request_id, params)
        elif method == "_raven/session/steer":
            handle_steer(request_id, params)
        elif method == "_raven/residentWork" and MODE == "resident":
            ok(request_id, {"resident": bool(_WAKES)})
        elif request_id is not None:
            err(request_id, -32601, f"unknown method {method}")


if __name__ == "__main__":
    main()
