"""Pydantic v2 models for the client JSON-RPC contract.

These models are the Python-side mirror of ``rpc-schema/openrpc.json``.
Each public type of the contract has a corresponding
:class:`pydantic.BaseModel`, and each RPC method has a ``<Method>Params`` and
``<Method>Result`` model.

Drift between this module and the OpenRPC schema is caught in CI by
``tests/test_rpc_schema_match.py``.  Any change here MUST be mirrored in the
schema (or vice versa) within the same commit.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator

from raven.spine.message import SOURCE_NAME_RE

# ---------------------------------------------------------------------------
# Re-usable model config.  ``extra="forbid"`` makes Pydantic emit
# ``additionalProperties: false`` in the generated JSON Schema, matching the
# OpenRPC schema's explicit ``additionalProperties: false`` on every object.
# ``defer_build`` builds each model's validator on its first use: a host
# validates only the methods its clients call, and building all of them at
# import held about 6 MiB for the life of the process.
# ---------------------------------------------------------------------------


class _Strict(BaseModel):
    """Base class for all RPC models — forbids extra fields by default."""

    model_config = ConfigDict(extra="forbid", defer_build=True)


# ---------------------------------------------------------------------------
# Public types
# ---------------------------------------------------------------------------


# ``JsonValue`` in JSON Schema is the union of all primitive + container types.
# We use ``Any`` here because the schema declares ``JsonValue`` as a permissive
# any-of-primitives type and the schema-match test pins JsonValue to its OpenRPC
# spec rather than to its Pydantic schema (see ``components/schemas/JsonValue``).
JsonValue = Any


class SessionInfo(_Strict):
    """A single session record as exposed by the RPC layer."""

    session_key: str = Field(..., description="<channel>:<chat_id> composite key.")
    channel: str
    chat_id: str
    created_at: str = Field(..., description="ISO-8601 timestamp.")
    updated_at: str = Field(..., description="ISO-8601 timestamp.")
    message_count: int
    metadata: dict[str, JsonValue]
    has_pending_clarification: bool


class SessionMessage(_Strict):
    """A single message inside a session's history."""

    index: int = Field(..., description="0-based position within session.messages.")
    role: Literal["user", "assistant", "system", "tool"]
    content: str
    timestamp: str = Field(..., description="ISO-8601 timestamp.")
    metadata: dict[str, JsonValue] | None = None


class McpServerInfo(_Strict):
    """Metadata about a configured MCP server."""

    name: str
    transport: Literal["stdio", "sse", "streamableHttp"]
    connected: bool
    tool_count: int


class McpToolInfo(_Strict):
    """Metadata about a single tool exposed by an MCP server."""

    name: str = Field(..., description="Raw tool name (without mcp_<server>_ prefix).")
    description: str
    parameters: dict[str, JsonValue] = Field(..., description="JSON Schema for the tool's input arguments.")


class SkillInfo(_Strict):
    """Metadata about a skill (local or remote)."""

    name: str
    source: Literal["local", "remote"]
    pinned: bool
    description: str
    tags: list[str]


class SubagentRoutePayload(_Strict):
    """One route a row offers to another agent, and whether it can open now."""

    to: str
    image_search_ready: bool | None = Field(
        default=None,
        description=(
            "Whether the route's target can search pictures right now. Null on a route that does not "
            "declare image_search."
        ),
    )


class SubagentRow(_Strict):
    """One row of the /subagents overlay.

    `api_key` is deliberately absent: `has_api_key` is the only thing the UI
    needs, and returning the value - even masked - would put a secret on the
    wire for a screen that never displays it.
    """

    name: str
    preset: str | None
    kind: Literal["builtin", "cli", "openai", "acp"]
    description: str
    enabled: bool
    configured: bool
    machine: str | None = Field(
        default=None,
        description=(
            "The registered machine a row runs on -- an openai row: reaches its endpoint from -- by its id in "
            "the machine registry; null for this computer, and on a server that predates the field."
        ),
    )
    rook: bool = Field(default=False, description="A local CLI sub-agent installed from a Raven Works run.")
    vendored: bool = Field(
        default=False,
        description=(
            "Discovered under the `agents/` product tree rather than written into config: one of "
            "the agent products that ship with this raven, materialized as a row on every table "
            "build. Like `builtin` it leaves `configured` false -- there is no config entry to "
            "delete, and removing it means removing its folder -- but unlike `builtin` it is a "
            "real subprocess with a command, so it is probed and it can be unready (a missing "
            "engine wheel leaves it listed and disabled). The wire name predates the tree's "
            "rename. Absent from a server that predates discovery."
        ),
    )
    building: bool = Field(
        default=False,
        description=(
            "Always false from this server: the fork-era venv build is gone with the venvs, and "
            "`subagents.build` answers that there is nothing to build. Kept for wire "
            "compatibility with clients that predate the product tree. Absent from a server "
            "that predates discovery."
        ),
    )
    stateful: bool = Field(
        default=False,
        description=(
            "Reusing a handle continues this agent's session rather than starting a fresh "
            "one (`agent_meta`). What makes a row direct-chattable at all: `chat` refuses a "
            "stateless agent, so a picker that offers one is offering a refusal. Absent from a "
            "server that predates this, which reads as 'not offered' rather than as an error."
        ),
    )
    builtin: bool = Field(
        default=False,
        description=(
            "A built-in agent: raven's own in-process loop, on the agent table whether or not "
            "config mentions it. Distinct from `configured`, which stays false for one -- not "
            "writing a row is how 'use the package's default' is spelled, so there is nothing "
            "to delete and no transport to connect. It takes no action at all: `subagents.toggle` "
            "answers `config_field_readonly` for it, because an unnamed spawn and a dag node with "
            "no sub-agent both dispatch to this row, so it cannot leave the roster. A client must "
            "not offer a switch, a test or a delete for it."
        ),
    )
    own: bool = Field(
        default=False,
        description=(
            "One of raven's own agents, whichever way this install registered it: the built-in row, a "
            "product discovered under `agents/`, or a config row whose acp handshake named raven (the "
            "shipped installer writes a product as a plain config row). The row a client draws with "
            "raven's own mark, and whose unset model reads as following the main Raven. Absent from a "
            "server that predates it, which reads as 'not raven's'."
        ),
    )
    group: Literal["builtin", "installed", "uninstalled"]
    upgrade_to: str | None = Field(
        default=None,
        description=(
            "The transport this entry's preset has since moved to, or null when it is current. "
            "A configured entry is never rewritten underneath the user, so the mismatch is shown instead."
        ),
    )
    probe_status: Literal["ready", "attention", "missing", "unknown"]
    probe_detail: str
    probe_missing: str | None = Field(
        default=None,
        description=(
            "The executable the availability probe looked for and did not find, on a `missing` row: what to "
            "install. For a preset launched through npx it is `npx`, which Node.js brings -- not the agent's own "
            "installer. Null on every other row, and on a server that predates the field."
        ),
    )
    has_api_key: bool
    needs_auth: bool = Field(
        default=False,
        description=(
            "The agent answered the handshake and then refused to open a session without a credential. "
            "Measured by the capability snapshot, not inferred from probe_status, which reads `attention` "
            "both for this and for an installed agent nothing has verified -- two rows that need opposite "
            "things from the reader. Always false for a kind with no handshake to be refused in."
        ),
    )
    mcps: list[str]
    allow_mcp_secrets: bool
    last_test_ok: bool | None = None
    last_test_detail: str | None = None
    last_test_remedy: "SubagentRemedy | None" = Field(
        default=None,
        description=(
            "What the reader has to do before the last failed test can pass, as data a page renders in its "
            "own language. Absent when no fix is known -- a credential, a provider, a key or a download; "
            "last_test_detail stays the English record either way."
        ),
    )
    last_test_at_ms: int | None = None
    test_running: bool
    model: str | None = Field(
        default=None, description="The model this row sends, or null to use the agent's own default."
    )
    model_choices: list["SubagentModelChoice"] = Field(
        default_factory=list, description="The models this row's agent advertised, empty when it advertised none."
    )
    model_source: Literal["raven", "agent", "fixed"] = Field(
        default="agent",
        description=(
            "What `subagents.update` accepts for `model` on this row, by rule rather than by kind, and "
            "not ownership, which is `own`: 'raven' for the built-in row and for one of raven's own acp "
            "rows whose handshake advertised no menu -- both pick from raven's own provider catalogue; "
            "'agent' for an acp row picking from the choices its handshake advertised (`model_choices`); "
            "'fixed' for an openai row, whose model is a plain config value, and for a cli row, which has "
            "no menu at all. The menu, not the whole vocabulary: one of raven's own acp rows also accepts a "
            "host-qualified id under either rule, since it runs on raven's providers whatever it advertised."
        ),
    )
    effort: str | None = Field(
        default=None,
        description=(
            "The reasoning effort this row sends, or null to use the agent's own. A value from "
            "`effort_choices`; set through the agent's thought_level config option, separately from `model`, "
            "or as a session mode on an agent whose modes are its effort menu."
        ),
    )
    effort_choices: list["SubagentEffortChoice"] = Field(
        default_factory=list,
        description=(
            "The reasoning efforts this row's agent offers on the row's own model: its thought_level option, "
            "or its mode menu when every mode is a reasoning level. Empty when it offers neither. An agent that "
            "packs effort into model ids instead has no such menu."
        ),
    )
    routes: list[SubagentRoutePayload] = Field(
        default_factory=list,
        description=(
            "The routes this row offers to other agents, with the picture-search readiness the router "
            "applies. Empty on a row that offers none."
        ),
    )


class DirectTarget(_Strict):
    """One sub-agent instance a turn is addressed to, instead of the main agent.

    Null everywhere it appears means the main session. The pair is the
    instance's whole identity - the registry is keyed
    ``(session_key, agent, handle)`` and the session is already implied by the
    method that carries this - so nothing else belongs here.
    """

    agent: str
    handle: str


class InstanceRow(_Strict):
    """One sub-agent instance this session has used.

    camelCase field names, unlike every other model here, because a row is a
    registry record verbatim (``raven/agent/subagent/instances.py``) and the
    camelCase spelling is the registry's own. Renaming the fields here would
    make this surface and the record disagree about what an instance is, which
    is the hardest class of bug to find later.

    ``runId`` / ``nodeId`` name the DAG node an instance belongs to. They are on
    a ``dag-node`` row and also on the ordinary row of a stateful node, which is
    what lets one invocation's two rows be reported as one. What a branch decided
    about that node travels the same way: ``selectedRoutes`` / ``routeEvidence``
    are on a decision node's ``dag-node`` row and on the ordinary row a stateful
    node is reported on, and ``reason`` is on the ``dag-node`` row of a node that
    was not executed.

    ``resumable`` is the exception to "verbatim": the registry does not store it,
    because whether a row can be talked to depends on the agent's configured
    backend rather than on anything in the record.

    The camelCase is carried by aliases rather than by the attribute names, so
    the wire keeps the registry's spelling while the Python side stays like
    every other model in this module.
    """

    session_key: str = Field(alias="sessionKey")
    agent: str
    handle: str
    kind: str
    status: str | None = None
    agent_id: str | None = Field(default=None, alias="agentId")
    run_id: str | None = Field(default=None, alias="runId")
    node_id: str | None = Field(default=None, alias="nodeId")
    reason: DagNotExecutedReason | None = Field(
        default=None,
        description="Why the node did not execute. Present only on the dag-node row of a node that was not executed.",
    )
    selected_routes: list[str] | None = Field(
        default=None,
        alias="selectedRoutes",
        description=(
            "The routes a decision node selected. An empty list is a selection that chose nothing, which a "
            "'many' selection may. Present only on the row of a DAG node a branch decided: its dag-node "
            "row, or the ordinary row a stateful node is reported on."
        ),
    )
    route_evidence: str | None = Field(
        default=None,
        alias="routeEvidence",
        description=(
            "The judge's supporting quote for the selection, at most 500 characters. Present only when the "
            "judge gave one, and only on the row of a DAG node a branch decided: its dag-node row, or the "
            "ordinary row a stateful node is reported on."
        ),
    )
    created_at_ms: int | None = Field(default=None, alias="createdAtMs")
    updated_at_ms: int | None = Field(default=None, alias="updatedAtMs")
    resumable: bool | None = None
    title: str | None = Field(
        default=None,
        description=(
            "What this instance was asked, in one line: a spawn's task_summary, or a graph node's "
            "node_summary, or -- for an instance nobody dispatched, one the user created by hand -- "
            "the first line of the message that opened it, taken once so later messages do not "
            "rename it. Null only for work that ran before any of those existed, or when that first "
            "message yielded nothing; a reader falls back to the handle."
        ),
    )
    run_title: str | None = Field(
        default=None,
        alias="runTitle",
        description=(
            "What the graph this instance belongs to was dispatched for. Absent -- not empty -- for an "
            "instance that came from no orchestration, so its presence is what says the row has a source."
        ),
    )
    attempt_agents: list[str] | None = Field(
        default=None,
        alias="attemptAgents",
        description=(
            "The agent of each attempt of this DAG node, in order. Present only on the row of a node that "
            "was reassigned, so its presence is what marks one; a run without a move carries no key."
        ),
    )
    node_instance: str | None = Field(
        default=None,
        alias="nodeInstance",
        description=(
            "The handle of the node's last attempt -- null when that attempt kept no session. Rides beside "
            "attemptAgents because the row's own handle is the node's name, not a session."
        ),
    )
    node_instance_auto: bool | None = Field(
        default=None,
        alias="nodeInstanceAuto",
        description=(
            "Whether the node's current handle was minted for it rather than named by the graph. Present "
            "with attemptAgents; absent on every row of a run that never reassigned a node."
        ),
    )
    turn_started_at_ms: int | None = Field(
        default=None,
        alias="turnStartedAtMs",
        description=(
            "When the turn this instance is answering right now began. Absent when it is answering "
            "none, so presence is what says the instance is working and the number is what says "
            "for how long. Not `updatedAtMs`, which every registry write stamps -- a binding "
            "commit and a graph-origin write move it too, so it dates the row and not the turn."
        ),
    )


class TranscriptToolCall(_Strict):
    id: str
    name: str
    arguments: str = Field(..., description="JSON-encoded arguments; re-serialized when stored as an object.")


class DirectTurn(_Strict):
    """One row of one instance's session.

    Preferred source is the instance's own log, which is written turn by turn and
    holds what the run did on the way -- hence the step fields below and the
    ``tool`` role. A session with no log falls back to its record
    directories, where a turn is a pair of files and flattens to two of these:
    the prompt as ``user`` and the reply as ``assistant``. A turn still running,
    or one that failed, has no reply and yields only the first.

    Every step field is optional because the lane that ran the turn decides
    whether there is one: the cli transport has no per-step visibility at all,
    and absent is not the same as none.
    """

    call_id: str
    role: Literal["user", "assistant", "tool"]
    content: str
    at_ms: int
    prompt_path: str | None = None
    out_path: str | None = None
    reasoning_content: str | None = Field(
        default=None, description="The thought that preceded this turn, where the transport reports one."
    )
    tool_calls: list[TranscriptToolCall] = Field(
        default_factory=list,
        description="What this turn called on the way, matched to a later role='tool' row by id.",
    )
    tool_call_id: str | None = Field(default=None, description="On a role='tool' row, the call it answers.")
    live: bool | None = Field(
        default=None,
        description=(
            "Set on a row from a turn still running, which no record holds yet. Such rows are a "
            "snapshot: the next read replaces them, and the record replaces them once the turn lands."
        ),
    )
    steer: bool | None = Field(
        default=None,
        description=(
            "Set on a user row that was a steer: words merged into a turn already running, not the "
            "prompt that opened one. A reader draws it inside the turn rather than as a new one."
        ),
    )
    interrupted: bool | None = Field(
        default=None,
        description=(
            "Set on a trailing user row whose turn died with its session: nothing is running now and "
            "no reply ever landed. A reader marks the question as interrupted rather than leaving it hanging."
        ),
    )


class TurnUsage(_Strict):
    """Token / cost usage reported at the end of a turn."""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float | None = None
    cost_missing_calls: int = 0
    context_used: int | None = None
    context_max: int | None = None
    context_percent: int | None = None
    context_parts: dict[str, int] | None = Field(
        default=None,
        description=(
            "The window divided: tokens by part, keyed system / reasoning / tools / "
            "tool_calls / conversation / files / memory / skills. The tools key is the tool "
            "prompt, the schemas sent beside the messages, and the card groups it with "
            "tool_calls under a Tools total whose value is their sum. The reasoning is the "
            "model's own thinking, cut out of the conversation. Absent when no breakdown "
            "was measured for this turn."
        ),
    )


class CliResult(_Strict):
    """The result envelope returned by ``cli.dispatch``."""

    stdout: str = Field(..., description="Rich-rendered output with ANSI SGR sequences.")
    stderr: str = Field(..., description="Error / warning output with ANSI SGR sequences.")
    exit_code: int = Field(..., description="CLI command exit code; 0 = success.")
    error_code: int | None = Field(
        default=None,
        description=("Only present for timeout / not-dispatch-compatible cases (mirrors a JSON-RPC error code)."),
    )


class StubResult(_Strict):
    """Shared shape for all hermes-only stub method results (-32012)."""

    error: str = Field(..., description="Human-readable explanation of why this method is not supported in v0.1.")
    hint: str | None = Field(
        default=None,
        description="Optional hint to the user (e.g., 'Press Ctrl+C').",
    )


# ---------------------------------------------------------------------------
# TurnEvent — discriminated union over the 8 streaming event variants.
# ---------------------------------------------------------------------------


class MessageStartPayload(_Strict):
    turn_id: str
    content: str = Field(
        "",
        description=(
            "The message that started the turn. Present so a client that did not send it "
            "can draw the question: the user entry reaches the transcript only at turn end."
        ),
    )
    target: DirectTarget | None = None
    """Which session this event belongs to; null is the main agent.

    Carried on the four events a direct-chat turn can produce
    (``message.start`` / ``token.delta`` / ``message.complete`` / ``error``) --
    it emits exactly one reply and no tool or reasoning output, so no other
    variant needs the tag. A client cannot infer this from its own state: it can
    switch instances mid-turn or reconnect, and an untagged delta painted into
    the main transcript is the failure this prevents."""


class MessageStartEvent(_Strict):
    type: Literal["message.start"]
    payload: MessageStartPayload


class MessageInjectedPayload(_Strict):
    """A message merged into the turn already running on this session.

    ``message.start`` cannot say this: that event opens a turn, and an inject
    opens none -- it joins one. Announced so every window draws the same bubble
    from the same frame, the sender's included: ``turn.send`` answers before the
    text has reached the running turn, and a second window never sees the call
    at all.
    """

    turn_id: str = Field(
        ...,
        description=(
            "The id minted for this text, not the running turn's. It is what the fallback "
            "turn's events carry if the host ends before draining it, which is how a client "
            "tells the two views of one message apart."
        ),
    )
    content: str
    target: DirectTarget | None = None


class MessageInjectedEvent(_Strict):
    type: Literal["message.injected"]
    payload: MessageInjectedPayload


class TurnStartedDelegated(_Strict):
    """Which delegated run re-entered the session, on the live boundary.

    The same identity a stored user entry carries in ``TranscriptDelegated``, so
    a client draws the same row from a replay and from the stream. Declared here
    rather than reused because the two differ in one field: this one carries
    ``content``, the text that re-entered, which the stored entry already has as
    its own ``text``.
    """

    kind: Literal["spawn", "dag", "unprompted"]
    label: str
    agent: str | None = Field(
        default=None,
        description=(
            "The agent that sent it. Set on an unprompted report, which answers no call, so no "
            "spawn call or task row exists to read the sender off."
        ),
    )
    status: Literal["ok", "error", "exception", "notice", "cancelled", "report"]
    run_id: str | None = None
    node_id: str | None = Field(
        None,
        description=(
            "Which node of the run this is about. Present only on a `kind: dag` "
            "node's own report, which concerns one node rather than the whole run."
        ),
    )
    content: str | None = Field(
        None,
        description=(
            "The text that re-entered the session, verbatim; a client shows "
            "the reader-facing part of it by keeping only what sits INSIDE the "
            "untrusted fence, or `output` instead where a node's report carries it."
        ),
    )
    output: str | None = Field(
        None,
        description=(
            "What a dag node itself returned on the attempt its report is about -- its error, "
            "when it raised -- carried for the reader beside the report the model was given. "
            "Set only on a node's own report, and present even when empty: an empty string is "
            "a node that said nothing, an absent one a report about no attempt (a stall notice) "
            "or a server that never sent it."
        ),
    )
    output_truncated: bool | None = Field(
        default=None,
        description=(
            "Whether output is limited to the first 20,000 characters. "
            "Separate from the node's text; absent on older records and reports without output."
        ),
    )


class TurnStartedPayload(_Strict):
    turn_id: str
    delegated: TurnStartedDelegated | None = None
    target: DirectTarget | None = None


class TurnStartedEvent(_Strict):
    """A turn the runtime opened (a delegated result re-entering the
    session) has begun.

    ``turn.send`` owns ``message.start``, and the spine suppresses it for these
    turns -- so this event is the client's only live signal that a new turn
    started. It advances the client's live turn bookkeeping (the workspace
    record's turn number, which the artifact bar reads) and draws nothing: a
    stored delegated user entry advances the same counter on replay, which is
    what keeps the two views in step about which turn a file belongs to.
    """

    type: Literal["turn.started"]
    payload: TurnStartedPayload


class EpisodeStartPayload(_Strict):
    index: int


class EpisodeStartEvent(_Strict):
    type: Literal["episode.start"]
    payload: EpisodeStartPayload


class NoticePayload(_Strict):
    kind: str = Field(
        ...,
        description=(
            "Which runtime decision this reports: `action_blocked`, `llm_retry`, `organ_degraded` or `silent_turn`."
        ),
    )
    detail: str = Field(
        "",
        description=(
            "What `kind` says it is: the blocking tool's own first line, the failed call's error category "
            "(or `empty_reply` / `thinking_only` for the wait before an empty-reply resend or a reasoning "
            "step-down), or the organ that dropped out. For `silent_turn`, what the reply read as the marker had "
            "streamed before it was: a think block the model inlined ahead of it, which goes out as it comes, counted "
            "over the step it was drawn in (its call and a cut answer's continuations, or the wrap-up alone). A "
            "client that drew it takes back exactly that suffix of the step's text, and nothing it drew before. "
            "Empty when the reply showed nothing."
        ),
    )
    transient: bool = Field(
        False,
        description=(
            "True when the turn is still running and the next frame of output replaces this: "
            "draw it as a status, not as a row. False means it stands in for the answer."
        ),
    )
    target: DirectTarget | None = None


class PermissionReviewPayload(_Strict):
    phase: str = Field(..., description="started | ended.")
    tool: str = Field(..., description="The tool name under review.")


class PermissionReviewEvent(_Strict):
    """The smart-mode permission reviewer started or finished looking at one
    tool call. Presentational only: it lets a surface name the pause on the
    running tool row instead of showing an unexplained stall; decisions never
    depend on it.
    """

    type: Literal["permission.review"]
    payload: PermissionReviewPayload


class NoticeEvent(_Strict):
    """Prose the runtime wrote, not the model.

    It must not arrive as `token.delta`: that buffer is the model's voice, so
    the text would render as the answer -- glued to whatever the model narrated
    just before it, carrying the answer's copy and branch actions, and stuck in
    English whatever language the turn was in.
    """

    type: Literal["notice"]
    payload: NoticePayload


class TokenDeltaPayload(_Strict):
    text: str
    target: DirectTarget | None = None


class TokenDeltaEvent(_Strict):
    type: Literal["token.delta"]
    payload: TokenDeltaPayload


class ThinkingDeltaPayload(_Strict):
    text: str


class ThinkingDeltaEvent(_Strict):
    type: Literal["thinking.delta"]
    payload: ThinkingDeltaPayload


class ToolStartPayload(_Strict):
    tool_call_id: str
    name: str
    arguments: dict[str, JsonValue]
    display: str | None = None
    blocking: bool = Field(
        default=False,
        description=(
            "The call is a blocking interaction, so it has no automatic deadline and may emit "
            "nothing for as long as it runs. A client that clocks the event stream for liveness "
            "must suspend that clock while it is in flight, or it declares a sub-agent run dead."
        ),
    )


class ToolStartEvent(_Strict):
    type: Literal["tool.start"]
    payload: ToolStartPayload


class ToolProgressPayload(_Strict):
    tool_call_id: str
    preview: str


class ToolProgressEvent(_Strict):
    type: Literal["tool.progress"]
    payload: ToolProgressPayload


class FileChange(_Strict):
    """One file a tool call wrote, as contents rather than as a rendering of them.

    Beside ``ToolCompletePayload.diff`` rather than instead of it. A client that
    draws its own diff needs the text: a unified diff cannot be turned back into
    the file, its context is limited, and an oversized rewrite is dropped from it
    entirely. The ACP surface needs exactly this shape -- its ``Diff`` content
    block is ``{path, newText, oldText}`` -- so the rendered string cannot serve
    it at all.
    """

    path: str = Field(description="Absolute path of the file that was written.")
    after: str = Field(description="The file's full contents after the write.")
    before: str | None = Field(
        default=None,
        description=(
            "The contents the write replaced. Absent when the file did not exist, so a client "
            "renders a creation differently from a rewrite; an empty string means the file "
            "existed and was empty. This is why the field cannot use a falsy-means-absent "
            "shortcut -- an empty file has the same emptiness."
        ),
    )


class FileRemoval(_Strict):
    """One file a tool call made vanish, with the text it held when known.

    The counterpart of :class:`FileChange`, and it cannot be one: a removal has no
    ``after``, and its ``before`` is not a distinction but a best effort. No tool
    deletes a file as its purpose, so what is reported here was read off the disk
    either side of a shell command, and the content is absent when nothing had
    read it, when it was too large to hold, or when it was not text at all.
    """

    path: str = Field(description="Absolute path of the file that is gone.")
    before: str | None = Field(
        default=None,
        description=(
            "The contents the file held before it went, when they could be captured. Absent "
            "means unknown -- not that the file was empty -- so a client draws the deletion "
            "with whatever it already knew of the file, or with no body at all."
        ),
    )


class FileWritten(_Strict):
    """One file a command left behind, found by listing its working directory.

    Neither a :class:`FileChange` nor a :class:`FileRemoval`: a command reports
    its output and nothing else, so what is known of the file is what two
    listings of the directory said about it -- that it is there, how big it is,
    and whether it was there before. What it changed from is known only when the
    working directory's shadow repo held a copy from just before the command;
    then the change itself rides along as counts and a unified diff. A file's
    text goes out only when the shadow repo's rules would store it: never for a
    file its excludes or the user's .gitignore keep out, even one the repo held a
    copy of before the rule named it. Such a created file carries its counts
    only, and such a rewrite neither.
    """

    path: str = Field(description="Absolute path of the file the command wrote.")
    created: bool = Field(
        description=(
            "Whether the file was new. False means it was there before the command and is "
            "different after, which a client draws as a rewrite rather than an addition."
        )
    )
    size: int = Field(description="The file's size in bytes after the command.")
    lines: int | None = Field(
        default=None,
        description=(
            "Lines in a created file, when it could be counted. Null, not absent: the key is "
            "always sent, and null says the count is unknown -- too large to read, not text, or "
            "a file that already existed, whose old contents the listing never held and whose "
            "change therefore has no number."
        ),
    )
    added: int | None = Field(
        default=None,
        description=(
            "Lines the command added to the file. Absent when the change could not be measured: "
            "not text, too large, or a rewrite whose previous contents were never captured."
        ),
    )
    removed: int | None = Field(
        default=None,
        description="Lines the command removed from the file. Absent exactly when added is.",
    )
    diff: str | None = Field(
        default=None,
        description=(
            "Unified diff of the change, when it was measured and small enough to carry. "
            "Absent past the event's budget even when the counts are present: a partial "
            "diff reads as a smaller change than the one that happened."
        ),
    )


class ToolCompletePayload(_Strict):
    tool_call_id: str
    result_preview: str
    truncated: bool
    ok: bool = True
    """Whether the tool call succeeded, by the emit site's verdict. A client
    that draws a failure row differently needs this; the preview alone cannot
    be classified, because a tool that writes a friendly error message is
    indistinguishable from one that succeeded."""
    metadata: dict[str, JsonValue] | None = None
    diff: str | None = Field(
        default=None,
        description=(
            "Unified diff of what the call changed on disk, when the tool could produce one. "
            "The only record of what a whole-file write replaced: the arguments carry the new "
            "content and nothing else, so a client without this draws an overwrite as all additions."
        ),
    )
    file_change: FileChange | None = None
    file_removed: list[FileRemoval] | None = Field(
        default=None,
        description=(
            "The files this call made vanish. Absent on every call that removed nothing, "
            "which is nearly all of them; nothing else on the wire records a deletion, "
            "since the file a command unlinked is gone by the time anyone can look."
        ),
    )
    file_written: list[FileWritten] | None = Field(
        default=None,
        description=(
            "The files a command left behind, which no tool result names. Absent on every "
            "call that is not a command, and on a command that changed no file."
        ),
    )


class ToolCompleteEvent(_Strict):
    type: Literal["tool.complete"]
    payload: ToolCompletePayload


class MessageCompletePayload(_Strict):
    turn_id: str
    usage: TurnUsage
    target: DirectTarget | None = None
    duration_ms: int | None = Field(
        default=None,
        description=(
            "How long the whole turn took, measured server-side from the moment the runner "
            "picked the turn up to the moment it returned. Sent so a live client does not have "
            "to time the turn with its own clock: a browser stopwatch starts when the events "
            "arrive rather than when the work did, and only exists while that page is open, so "
            "the same turn came out one number live and another after a reload. Absent means "
            "unknown, same rule as reasoning_ms -- fall back to timing it locally, never to zero."
        ),
    )


class MessageCompleteEvent(_Strict):
    type: Literal["message.complete"]
    payload: MessageCompletePayload


class ErrorEventPayload(_Strict):
    code: int
    turn_id: str = Field(
        "",
        description=(
            "The turn this failure belongs to. Empty when the emitter did not know it; "
            "a consumer that correlates a request to a turn must not treat an empty value as its own."
        ),
    )
    message: str
    reason: Literal["cancelled_by_client", "internal"] | None = None
    detail: str | None = None
    full_detail: str | None = Field(
        None,
        description=(
            "The failure's long account beside the bounded detail, for a reader who expands the row: "
            "the runner's own text, credentials scrubbed, capped at 8000 characters. Absent when the "
            "bounded text already is the whole account."
        ),
    )
    usage: TurnUsage | None = Field(
        None,
        description=(
            "What a failed or stopped turn measured, in message.complete's shape: its last reported call, "
            "so a client's context gauge moves on with the turn's stored record. Absent when that call "
            "read no window."
        ),
    )
    target: DirectTarget | None = None
    hint: str | None = Field(
        None,
        description=(
            "What the reader can do about the failure, in the words this surface can act on. "
            "Absent when the failure has no category to advise about."
        ),
    )


class ErrorEvent(_Strict):
    type: Literal["error"]
    payload: ErrorEventPayload


class CronDeliveredPayload(_Strict):
    job_id: str
    name: str
    text: str
    fired_at: str


class CronDeliveredEvent(_Strict):
    type: Literal["cron.delivered"]
    payload: CronDeliveredPayload


class SubagentDeliveredPayload(_Strict):
    kind: Literal["spawn", "dag", "unprompted"]
    label: str = Field(
        ...,
        description="The spawn's display label, the dag's run_id, or `<agent>/<instance>` for an unprompted report.",
    )
    agent: str | None = Field(
        default=None,
        description=(
            "The agent that sent it. Set on an unprompted report, which answers no call, so no "
            "spawn call or task row exists to read the sender off."
        ),
    )
    status: Literal["ok", "error", "exception", "notice", "cancelled", "report"]
    run_id: str | None = Field(default=None, description="Set for kind=dag, so a client can open the run.")
    node_id: str | None = Field(
        default=None,
        description="Set for a dag node's own message, so a client can place it against that row.",
    )
    content: str = Field(
        default="",
        description=(
            "The text that re-entered the session, verbatim. A client shows the "
            "reader-facing part of it by keeping only what sits INSIDE the untrusted "
            "fence, or `output` instead where a node's report carries it -- and a client "
            "replaying this turn later reads the same string from "
            "the stored entry's `text`, so one rule over one input keeps the live view "
            "and the reloaded one from disagreeing about what was delivered."
        ),
    )
    output: str | None = Field(
        default=None,
        description=(
            "What a dag node itself returned on the attempt its report is about -- its error, "
            "when it raised -- carried for the reader beside the report the model was given. "
            "Set only on a node's own report, and present even when empty: an empty string is "
            "a node that said nothing, an absent one a report about no attempt (a stall notice) "
            "or a server that never sent it."
        ),
    )
    output_truncated: bool | None = Field(
        default=None,
        description=(
            "Whether output is limited to the first 20,000 characters. "
            "Separate from the node's text; absent on older records and reports without output."
        ),
    )


class SubagentDeliveredEvent(_Strict):
    """A delegated run's result re-entered its session here.

    Emitted just after the result is submitted to the main loop, so a client can
    say "this reply is the sub-agent's result coming back" at the exact point in
    the flow where that is true. The turn it opens goes through the spine, which
    emits no ``message.start``, so this event is the only LIVE signal that it
    happened -- and a client replaying the session later reads the same identity
    off the stored user entry's ``delegated`` field. Two readings of one fact,
    which is what keeps a reloaded transcript from drawing the injection as a
    question the user asked.
    """

    type: Literal["subagent.delivered"]
    payload: SubagentDeliveredPayload


SubagentRunStatus = Literal["pending", "running", "completed", "failed", "cancelled"]


class SubagentStatusPayload(_Strict):
    task_id: str = Field(..., description="The manager's short id for this run, stable across its lifecycle.")
    agent: str
    label: str
    status: SubagentRunStatus
    call_id: str | None = Field(
        default=None,
        description=(
            "The spawn record id `subagent.context` reads. Known from `running` onward; a "
            "`pending` run has not opened its record yet, so there is nothing to read."
        ),
    )
    tool_call_id: str | None = Field(
        default=None,
        description=(
            "The spawn tool call that dispatched this run, when the host correlates the two. "
            "What lets a client pin the run onto the tool row that made it, the same way "
            "dag.run_started names its call."
        ),
    )
    instance: str | None = Field(
        default=None,
        description="The addressable handle, when the caller named or minted one.",
    )
    started_at: int | None = None
    ended_at: int | None = None


class SubagentStatusEvent(_Strict):
    """One spawned run's lifecycle transition, as it happens.

    ``subagent.delivered`` marks where a finished result re-entered the
    session; this event is the run itself moving -- queued, started,
    finished -- so a client can render live delegation without polling the
    disk-backed lists. Terminal transitions are not replayed: a client that
    reconnects reconciles against ``subagent.list`` instead.
    """

    type: Literal["subagent.status"]
    payload: SubagentStatusPayload


DagNodeStatus = Literal[
    "pending", "running", "completed", "failed", "skipped", "cancelled", "exception", "not_executed", "carried"
]

DagNotExecutedReason = Literal["when_false", "when_unknown", "upstream_not_executed"]


class _FromAStint(_Strict):
    """The three fields a round of a stint adds to a graph's progress.

    A stint dispatches one ordinary graph a round, so every dag event it causes
    is an ordinary dag event plus these. Absent on the graphs a tool call
    dispatched, which is most of them -- a reader that does not know the fields
    sees exactly what it saw before.
    """

    stint_id: str | None = Field(
        default=None,
        description=(
            "The multi-round run this graph is one round of. Absent on an ordinary graph, "
            "which is every graph a tool call dispatched."
        ),
    )
    round_index: int | None = Field(
        default=None, description="Which round of that run this graph is, counting from one."
    )
    round_budget: int | None = Field(
        default=None,
        description=(
            'Rounds the run may open in all, so a reader can draw "round 3 of 30" without opening '
            "the run. Absent when the dispatcher did not say."
        ),
    )


class DagRunStartedNode(_Strict):
    id: str
    subagent: str
    depends_on: list[str]
    instance: str | None = None
    node_summary: str | None = None
    routes: list[str] | None = Field(
        default=None,
        description=(
            "The route names a decision node chooses between, in declaration order; only the judge sees "
            "their conditions. Absent on a node that decides nothing."
        ),
    )
    select: Literal["one", "many"] | None = Field(
        default=None,
        description=(
            "How many routes the decision node selects: 'one' (exactly one) or 'many' (any number, none included). "
            "Always sent with routes, 'one' where the graph left it unset."
        ),
    )
    when: str | None = Field(
        default=None,
        description=(
            "The guard: this node runs only if the expression holds once its dependencies settle. "
            "Absent on a node with no guard."
        ),
    )


class DagRunStartedPayload(_FromAStint):
    run_id: str
    tool_call_id: str | None = None
    task_summary: str | None = Field(
        default=None,
        description=(
            "What the whole graph was dispatched for, in one line. Absent for a run started before "
            "the field existed. Per-node the equivalent is DagRunStartedNode.node_summary."
        ),
    )
    nodes: list[DagRunStartedNode]


class DagRunStartedEvent(_Strict):
    type: Literal["dag.run_started"]
    payload: DagRunStartedPayload


class DagNodeUpdatedPayload(_FromAStint):
    run_id: str
    tool_call_id: str | None = None
    node: str
    status: DagNodeStatus
    started_at: int | None = None
    ended_at: int | None = None
    reason: DagNotExecutedReason | None = Field(
        default=None,
        description="Why the node did not execute. Sent only with status not_executed.",
    )
    selected_routes: list[str] | None = Field(
        default=None,
        description=(
            "The routes a decision node selected, on the frame that finishes it. An empty list is a selection "
            "that chose nothing, which a 'many' selection may. Absent on every other frame, and when the node "
            "failed to decide."
        ),
    )
    route_evidence: str | None = Field(
        default=None,
        description="The judge's supporting quote for the selection, at most 500 characters. Absent when it gave none.",
    )
    subagent: str | None = Field(
        default=None,
        description=(
            "The agent running the node now. Sent with every frame of a reassigned node from its new "
            "attempt's running update on, so a client that missed the reassignment still learns who has it."
        ),
    )
    instance: str | None = Field(
        default=None,
        description=(
            "The handle that attempt runs on, or null for an agent that keeps no session. A present null "
            "clears the handle a client was showing; an absent key means this frame does not speak for it."
        ),
    )
    instance_auto: bool | None = Field(
        default=None,
        description="Whether that handle was minted for the node rather than named by the graph.",
    )
    attempt_agents: list[str] | None = Field(
        default=None,
        description=(
            "The agent of each attempt of this node, in order, sent on every frame of a reassigned node. "
            "A client uses the length to place a delayed frame in the attempt it belongs to."
        ),
    )


class DagNodeUpdatedEvent(_Strict):
    type: Literal["dag.node_updated"]
    payload: DagNodeUpdatedPayload


class DagRunReplannedPayload(_Strict):
    run_id: str
    tool_call_id: str | None = None
    replan_run_id: str
    from_node: str
    reason: str
    carried: list[str] | None = Field(
        default=None,
        description="The unfinished nodes the replan carried into the successor run, which go on there as they were.",
    )


class DagRunReplannedEvent(_Strict):
    type: Literal["dag.run_replanned"]
    payload: DagRunReplannedPayload


class DagNodeStalledPayload(_Strict):
    """A running node has shown no sign of life for ``quiet_ms``. Information,
    not a state change: the node is still running and nothing is decided."""

    run_id: str
    tool_call_id: str | None = None
    node: str
    quiet_ms: int


class DagNodeStalledEvent(_Strict):
    type: Literal["dag.node_stalled"]
    payload: DagNodeStalledPayload


class DagRunSummary(_Strict):
    total: int | None = None
    completed: int | None = None
    failed: int | None = None
    skipped: int | None = None
    cancelled: int | None = None
    not_executed: int | None = Field(
        default=None,
        description=(
            "Nodes a branch left out. Present only when there is at least one, so a run that never "
            "branches carries the five counts it always did."
        ),
    )
    carried: int | None = Field(
        default=None,
        description=(
            "Nodes a replan carried into its successor. Present only when there is at least one, which "
            "only a sealed run has."
        ),
    )


class DagRunFile(_Strict):
    """One node of a finished run, as the completion frame closes the graph from it.

    The reason and the selection repeat what the node's own frame said: a client
    that settles every node from this list would otherwise overwrite them."""

    node: str
    status: DagNodeStatus
    output_file: str | None = None
    error: str | None = None
    reason: DagNotExecutedReason | None = Field(
        default=None,
        description="Why the node did not execute. Sent only with status not_executed.",
    )
    selected_routes: list[str] | None = Field(
        default=None,
        description=(
            "The routes a decision node selected. An empty list is a selection that chose nothing, which a "
            "'many' selection may. Absent on a node that decides nothing, and on one that failed to decide."
        ),
    )
    route_evidence: str | None = Field(
        default=None,
        description="The judge's supporting quote for the selection, at most 500 characters. Absent when it gave none.",
    )
    subagent: str | None = Field(
        default=None,
        description=(
            "The agent the node's last attempt ran on. Sent only for a node that was reassigned: every "
            "other node's frame already named it, and an unchanged one would only repeat that."
        ),
    )
    instance: str | None = Field(
        default=None,
        description="The handle that attempt ran on, or null when it kept no session. Sent with subagent.",
    )
    instance_auto: bool | None = Field(
        default=None,
        description="Whether that handle was minted for the node rather than named by the graph. Sent with subagent.",
    )
    attempt_agents: list[str] | None = Field(
        default=None,
        description="The agent of each attempt of this node, in order. Present only on a node that was reassigned.",
    )
    carried_into: str | None = Field(
        default=None,
        description="The run that holds this node now. Present only on a carried node, in the sealed record of the run it left.",
    )


class DagRunCompletedPayload(_FromAStint):
    run_id: str
    tool_call_id: str | None = None
    dir: str
    summary: DagRunSummary
    files: list[DagRunFile]


class DagRunCompletedEvent(_Strict):
    type: Literal["dag.run_completed"]
    payload: DagRunCompletedPayload


# ---------------------------------------------------------------------------
# dag.* methods -- a run read back off disk (the events are never replayed)
# ---------------------------------------------------------------------------

# Wider than DagNodeStatus: a snapshot can report ``interrupted``, which the
# server infers for a node the registry still calls running on a run nothing is
# executing. Nothing on the event wire may claim that.
DagSnapshotNodeStatus = Literal[
    "pending",
    "running",
    "completed",
    "failed",
    "skipped",
    "cancelled",
    "interrupted",
    "exception",
    "not_executed",
    "carried",
]


class DagSnapshotNode(_Strict):
    node: str
    subagent: str | None = None
    depends_on: list[str] | None = None
    instance: str | None = None
    instance_auto: bool | None = Field(
        default=None,
        description=(
            "Whether the node's current handle was minted for it rather than named by the graph. Present "
            "only for a node that was reassigned, whose handle may have changed under it."
        ),
    )
    attempt_agents: list[str] | None = Field(
        default=None,
        description=(
            "The agent of each attempt of this node, in order. Present only for a node that was "
            "reassigned; an empty list on every node would claim a move that never happened."
        ),
    )
    status: DagSnapshotNodeStatus
    carried_into: str | None = Field(
        default=None,
        description="The run that holds this node now. Present only on a carried node, in the sealed record of the run it left.",
    )
    started_at: int | None = None
    ended_at: int | None = None
    prompt_file: str | None = None
    output_file: str | None = None
    error: str | None = None
    prompt_template: str | None = None
    node_summary: str | None = None
    inputs: dict[str, Any] | None = Field(
        default=None,
        description=(
            "What this node was handed, per key: a literal string, {file: path}, or {node: id}. "
            "The other half of prompt_template -- a template's {{ inputs.k }} does not say where k came from."
        ),
    )
    reason: DagNotExecutedReason | None = Field(
        default=None,
        description="Why the node did not execute. Present only with status not_executed.",
    )
    selected_routes: list[str] | None = Field(
        default=None,
        description=(
            "The routes a decision node selected. An empty list is a selection that chose nothing, which a "
            "'many' selection may. Absent on a node that decides nothing, on one that has not decided yet, "
            "and on one that failed to decide."
        ),
    )
    route_evidence: str | None = Field(
        default=None,
        description=(
            "The judge's supporting quote for the selection, at most 500 characters. Absent when it gave none."
        ),
    )
    routes: list[str] | None = Field(
        default=None,
        description=(
            "The route names a decision node chooses between, in declaration order; only the judge sees "
            "their conditions. Absent on a node that decides nothing."
        ),
    )
    select: Literal["one", "many"] | None = Field(
        default=None,
        description=(
            "How many routes the decision node selects: 'one' (exactly one) or 'many' (any number, none included). "
            "Always sent with routes, 'one' where the graph left it unset."
        ),
    )
    when: str | None = Field(
        default=None,
        description=(
            "The guard: this node runs only if the expression holds once its dependencies settle. "
            "Absent on a node with no guard."
        ),
    )


class DagTerminalOutput(_Strict):
    node: str
    text: str


class DagRunSnapshot(_Strict):
    run_id: str
    dir: str
    finalized: bool
    task_summary: str | None = Field(
        default=None,
        description=(
            "What the whole graph was dispatched for, in one line. Null for a run written before the "
            "field existed. Per-node the equivalent is DagSnapshotNode.node_summary."
        ),
    )
    files: list[DagSnapshotNode]
    terminal_outputs: list[DagTerminalOutput] | None = None
    summary: DagRunSummary


class DagNodeDetail(_Strict):
    run_id: str
    node: str
    prompt: str | None = None
    prompt_file: str | None = None
    output: str | None = None
    output_file: str | None = None
    output_chars: int
    output_truncated: bool
    status: DagNodeStatus | None = Field(
        default=None,
        description="This node's own last recorded status; null when the run has written no manifest yet.",
    )
    error: str | None = Field(
        default=None,
        description="Why the node failed. A failed node has no output, so without this it reads as unanswered.",
    )
    messages: list["TranscriptMessage"] = Field(
        default_factory=list,
        description=(
            "What the node was asked, what it did on the way where the transport could see it, "
            "and what it answered -- the shape subagent.context returns, so one renderer draws both."
        ),
    )


class DagGetParams(_Strict):
    run_id: str
    session_key: str | None = None


class DagGetResult(_Strict):
    run: DagRunSnapshot


class DagNodeParams(_Strict):
    run_id: str
    node: str
    max_output_chars: int | None = None
    session_key: str | None = Field(
        default=None,
        description=(
            "Which session's run to read, as `dag.get` already takes. The handler has "
            "always read it; a run directory lives inside its session, so a caller that omits "
            "it is asking the server to guess."
        ),
    )


class DagNodeResult(_Strict):
    node: DagNodeDetail


# ---------------------------------------------------------------------------
# tasks.* -- a session's delegated work as tasks, read off disk
# ---------------------------------------------------------------------------

TaskKind = Literal["spawn", "dag"]

TaskStatus = Literal["running", "completed", "failed", "interrupted", "cancelled"]


class TaskCounts(_Strict):
    total: int
    pending: int
    running: int
    completed: int
    failed: int
    skipped: int
    cancelled: int
    interrupted: int
    exception: int = Field(
        ...,
        description=(
            "Nodes suspended on a verdict, waiting for resolve_dag_node. A running row with one of these "
            "is waiting on a decision, not working."
        ),
    )
    not_executed: int = Field(
        ...,
        description=(
            "Nodes a branch left out. They never ran, and an unselected branch does not move the task's "
            "status: a run of completed and not_executed nodes is completed."
        ),
    )
    carried: int = Field(
        ...,
        description=(
            "Nodes a replan carried into the successor run. Only a sealed run has them, and they move no "
            "rung of the task's status: the run reads as the hand-off its replan link says it was."
        ),
    )


class TaskReplan(_Strict):
    """Present only on a run a replan superseded; ``started=false`` means the successor never began."""

    run_id: str
    from_node: str | None = None
    reason: str | None = None
    started: bool
    error: str | None = None
    carried: list[str] | None = Field(
        default=None,
        description="The unfinished nodes the replan carried into the successor run, which go on there as they were.",
    )


class TaskFile(_Strict):
    """One file a node wrote, as the lane that ran it recorded the tool result."""

    path: str
    op: Literal["add", "write", "edit", "delete"]
    add: int
    del_: int = Field(..., alias="del")
    size: int | None = None

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class TaskNode(_Strict):
    """One step of a task: a graph node, or a spawn's single node."""

    node_id: str
    node_summary: str | None = None
    agent: str
    instance: str | None = None
    instance_auto: bool | None = Field(
        default=None,
        description=(
            "Whether the node's current handle was minted for it rather than named by the graph. Present "
            "only for a node that was reassigned, whose handle may have changed under it."
        ),
    )
    attempt_agents: list[str] | None = Field(
        default=None,
        description=(
            "The agent of each attempt of this node, in order. Present only for a node that was "
            "reassigned; an empty list on every node would claim a move that never happened."
        ),
    )
    status: DagSnapshotNodeStatus
    carried_into: str | None = Field(
        default=None,
        description="The run that holds this node now. Present only on a carried node, in the sealed record of the run it left.",
    )
    depends_on: list[str]
    started_at: int | None = None
    ended_at: int | None = None
    error: str | None = Field(default=None, description="Why it failed, capped at 500 characters.")
    tokens_in: int | None = Field(
        default=None, description="Null when the lane cannot report usage -- never zero for that."
    )
    tokens_out: int | None = None
    tool_call_count: int | None = None
    has_output: bool | None = None
    prompt_template: str | None = None
    inputs: dict[str, Any] | None = None
    skills: list[str] | None = None
    mcps: list[str] | None = None
    reason: DagNotExecutedReason | None = Field(
        default=None,
        description="Why the node did not execute. Present only with status not_executed.",
    )
    selected_routes: list[str] | None = Field(
        default=None,
        description=(
            "The routes a decision node selected. An empty list is a selection that chose nothing, which a "
            "'many' selection may. Absent on a node that decides nothing, on one that has not decided yet, "
            "and on one that failed to decide."
        ),
    )
    route_evidence: str | None = Field(
        default=None,
        description=(
            "The judge's supporting quote for the selection, at most 500 characters. Absent when it gave none."
        ),
    )
    routes: list[str] | None = Field(
        default=None,
        description=(
            "The route names a decision node chooses between, in declaration order; only the judge sees "
            "their conditions. Absent on a node that decides nothing."
        ),
    )
    select: Literal["one", "many"] | None = Field(
        default=None,
        description=(
            "How many routes the decision node selects: 'one' (exactly one) or 'many' (any number, none included). "
            "Always sent with routes, 'one' where the graph left it unset."
        ),
    )
    when: str | None = Field(
        default=None,
        description=(
            "The guard: this node runs only if the expression holds once its dependencies settle. "
            "Absent on a node with no guard."
        ),
    )
    files: list[TaskFile]


class TaskRow(_Strict):
    """One unit of delegated work a session started, with its nodes inline."""

    id: str
    kind: TaskKind
    task_summary: str | None = None
    status: TaskStatus
    replan: TaskReplan | None = None
    started_at: int | None = None
    ended_at: int | None = None
    agent: str | None = None
    handle: str | None = None
    counts: TaskCounts
    nodes: list[TaskNode]


class TasksListParams(_Strict):
    session_key: str
    kind: TaskKind | None = None
    id: str | None = None


class TasksListResult(_Strict):
    tasks: list[TaskRow]


TaskGroupStatus = Literal["needs_you", "running", "idle", "completed"]


class TaskLinkRef(_Strict):
    """A Task a Progress Step started, addressed the way ``tasks.list`` addresses it."""

    kind: TaskKind
    id: str
    summary: str


class ProgressStep(_Strict):
    """One turn's advance on one Task Group, keyed by its turn's opening timestamp.

    On a step that left its group ``needs_you``, ``summary`` opens with what the user is asked and
    ``questions`` lists each question about the matter; ``questions`` is empty on every other step.
    """

    id: str
    turn_at: str
    turn_id: str | None = None
    title: str
    summary: str
    questions: list[str]
    tasks: list[TaskLinkRef]


class TaskGroup(_Strict):
    """One matter a session is pushing, with its Progress Steps in time order."""

    id: str
    title: str
    summary: str
    status: TaskGroupStatus
    created_at: int
    updated_at: int
    steps: list[ProgressStep]


class PendingDispatch(_Strict):
    """A dispatch whose turn's board update never landed; the next update places it."""

    handle: str
    summary: str
    turn_at: str
    turn_id: str | None = None


class TaskBoard(_Strict):
    """One host session's Task Board."""

    version: int
    groups: list[TaskGroup]
    unassigned: list[PendingDispatch]


class TasksBoardParams(_Strict):
    session_key: str


TaskBoardCategory = Literal["needs_you", "running", "idle", "completed"]


class TaskBoardCard(_Strict):
    """One Task Group on the Task Board page: where it came from, what it is, and what it needs."""

    session_key: str
    session_title: str
    group_id: str
    title: str
    summary: str
    status: TaskGroupStatus
    created_at: int
    updated_at: int
    category: TaskBoardCategory
    running_since_ms: int | None = None
    events: int
    sub_agents: int


class TasksBoardsParams(_Strict):
    include_completed: bool = False


class TasksBoardsResult(_Strict):
    cards: list[TaskBoardCard]
    completed_count: int
    needs_you_count: int


class TasksBoardResult(_Strict):
    board: TaskBoard
    change_seq: int | None = None
    board_epoch: str | None = None
    lineage: dict[str, str]
    updating: bool = False


class TasksSetGroupStatusParams(_Strict):
    session_key: str
    group_id: str
    status: Literal["completed", "idle"]


class TasksBoardDelta(_Strict):
    """One write's delta: the groups it changed, at the state its ``change_seq`` names."""

    session_key: str
    change_seq: int
    board_epoch: str | None = None
    upserted_groups: list[TaskGroup]
    removed_groups: list[str]
    unassigned: list[PendingDispatch] | None = None
    lineage: dict[str, str] | None = None


class TasksBoardSnapshot(_Strict):
    board: TaskBoard
    lineage: dict[str, str]


class TasksSetGroupStatusResult(RootModel):
    """A delta for an opted-in client, or the full board for an older client."""

    model_config = ConfigDict(defer_build=True)
    root: TasksBoardDelta | TasksBoardSnapshot


class TasksIgnoreQuestionParams(_Strict):
    session_key: str
    group_id: str
    step_id: str
    question: str


class TasksIgnoreQuestionResult(TasksSetGroupStatusResult):
    """A delta for an opted-in client, or the full board for an older client."""


class TasksBoardUpdatedSnapshot(TasksBoardSnapshot):
    session_key: str


class TasksBoardUpdatedEvent(_Strict):
    """A task board write, as a delta or a full snapshot depending on the subscriber."""

    type: Literal["tasks.board_updated"]
    payload: TasksBoardDelta | TasksBoardUpdatedSnapshot


class TasksBoardUpdatingPayload(_Strict):
    session_key: str
    updating: bool


class TasksBoardUpdatingEvent(_Strict):
    """A session's Task Board update started or ended. Not replayed: a client that connects mid-update reads tasks.board."""

    type: Literal["tasks.board_updating"]
    payload: TasksBoardUpdatingPayload


class CronMissedItem(_Strict):
    name: str
    scheduled_at: str
    message: str


class CronMissedPayload(_Strict):
    count: int
    items: list[CronMissedItem]


class MediaItem(_Strict):
    """One file the agent produced as part of its reply, by local path."""

    path: str = Field(description="Absolute path of the file on the machine the agent runs on.")
    mime: str = Field(
        description=(
            "MIME type as declared by the emit site. Every producer declares "
            "application/octet-stream today, so a client that needs the real type should sniff "
            "the extension rather than trust this."
        )
    )
    kind: str = Field(description='Coarse media class; "file" is the only value emitted today.')


class MediaPayload(_Strict):
    items: list[MediaItem] = Field(
        description=(
            "The files, in the order the turn produced them. Never empty: an event with nothing "
            "to deliver is not emitted."
        )
    )


class MediaEvent(_Strict):
    """Files the reply carried, as paths rather than bytes.

    A separate event rather than a field on ``message.complete``: media is emitted
    before the reply text (the loop's own order) and a turn can produce it without
    producing text at all, so hanging it off the completion would reorder it and
    lose the text-free case.

    Paths and not contents because both ends of this wire are on one machine --
    the terminal is a child process, and an ACP client spawns the agent itself.
    A client that is not local cannot use this event, which is the same
    constraint every other path-carrying field on this contract already has.
    """

    type: Literal["media"]
    payload: MediaPayload


class CronMissedEvent(_Strict):
    type: Literal["cron.missed"]
    payload: CronMissedPayload


class SessionTitledPayload(_Strict):
    session_id: str = Field(..., description="Full session_key the title belongs to.")
    title: str = Field(..., description="The generated title, already cleaned and clamped.")


class SessionTitledEvent(_Strict):
    """A session was named by the model that reads its opening message.

    Session-scoped rather than broadcast: one session being named is not
    news to a client watching a different one. Emitted only when the title
    actually changed, so a client can treat it as "replace what you are showing"
    without comparing.

    A client is not required to have asked for this. It arrives on the same
    subscription as the turn it was generated alongside, which is what lets a
    front end park a placeholder where the title goes and fill it in on arrival
    instead of showing a truncated first line and rewriting it a second later.
    """

    type: Literal["session.titled"]
    payload: SessionTitledPayload


class SessionNamingEndedPayload(_Strict):
    session_id: str = Field(..., description="Full session_key whose naming call has finished.")
    reason: Literal["timeout", "error", "no_title", "renamed"] = Field(
        ...,
        description=(
            "Why no title was published. 'timeout' the call outran its budget; 'no_title' it came "
            "back with nothing usable -- the "
            "model answered without calling the naming tool, or the provider failed and "
            "`generate_title` swallowed it (that one logs its cause at debug); 'error' the naming "
            "code itself raised, which is a bug in this seam rather than a model that had nothing "
            "to say; 'renamed' a person named the session while the call was running."
        ),
    )


class SessionNamingEndedEvent(_Strict):
    """The naming call for a session finished without publishing a title.

    The other half of ``session.titled``, and the reason it exists is latency
    rather than information: a client parks a placeholder where the title goes
    when ``turn.send`` answers ``naming: true``, and until this event there was
    no signal for any of the ways that call can end quietly. The only way to
    find out was to wait out a grace period, so a model that answered without
    calling the tool -- which happens, and takes about a second -- cost the
    reader the full wait before the row showed anything.

    Exactly one of ``session.titled`` and this event follows a turn whose
    ``turn.send`` reported ``naming: true``, so a client can stop waiting on
    either. ``reason`` is for the log and the bug report: a reader cannot act on
    the difference, but the person diagnosing "why is there no title" can, and
    the debug lines that used to be the only record are off by default.
    """

    type: Literal["session.naming_ended"]
    payload: SessionNamingEndedPayload


TurnEvent = Annotated[
    Union[
        MessageStartEvent,
        MessageInjectedEvent,
        TurnStartedEvent,
        EpisodeStartEvent,
        NoticeEvent,
        PermissionReviewEvent,
        TokenDeltaEvent,
        ThinkingDeltaEvent,
        ToolStartEvent,
        ToolProgressEvent,
        ToolCompleteEvent,
        MessageCompleteEvent,
        ErrorEvent,
        CronDeliveredEvent,
        SubagentDeliveredEvent,
        SubagentStatusEvent,
        DagRunStartedEvent,
        DagNodeUpdatedEvent,
        DagRunReplannedEvent,
        DagNodeStalledEvent,
        DagRunCompletedEvent,
        CronMissedEvent,
        MediaEvent,
        SessionTitledEvent,
        SessionNamingEndedEvent,
        TasksBoardUpdatedEvent,
        TasksBoardUpdatingEvent,
    ],
    Field(discriminator="type"),
]


# ---------------------------------------------------------------------------
# session.* methods
# ---------------------------------------------------------------------------


class SessionListImported(_Strict):
    """What an Imported Session's row says about the package it came from."""

    kind: str = Field(..., description="'export', 'bugreport' or 'report'.")
    source_name: str = Field(..., description="The file name the package was imported from.")


class SessionListItem(_Strict):
    """One row in the session picker (gatewayTypes.ts SessionListItem)."""

    id: str = Field(..., description="Full session_key: <channel>:<chat_id>.")
    message_count: int
    preview: str = Field(..., description="First user message, used as the untitled-session identity fallback.")
    last_message_preview: str = Field(..., description="Latest non-empty user or assistant message text.")
    source: str | None = None
    started_at: float = Field(..., description="Unix timestamp from created_at.")
    updated_at: float = Field(..., description="Unix timestamp of the latest user or assistant message.")
    title: str
    pinned: bool = Field(default=False, description="User pinned this session to the top of the picker.")
    running: bool = Field(default=False, description="A turn is in flight on this session right now.")
    workdir: str | None = Field(
        default=None,
        description=(
            "The directory this session was pinned to when it was created, absolute; absent for a "
            "session that runs where the policy default puts it. What the rail groups by."
        ),
    )
    imported: SessionListImported | None = Field(
        default=None, description="Present only on an Imported Session's row (source 'imported')."
    )


class SessionListParams(_Strict):
    limit: int | None = Field(default=None, description="Max sessions to return.")
    channels: list[str] | None = Field(
        default=None,
        description=(
            "Session channels to include; defaults to tui. 'imported' adds the Imported Sessions "
            "to a list of live sessions (never to the archived one)."
        ),
    )
    archived: bool | None = Field(
        default=None, description="True lists only archived sessions; absent or false lists the live ones."
    )


class SessionListResult(_Strict):
    sessions: list[SessionListItem]


class SessionSearchParams(_Strict):
    query: str = Field(
        ..., description="Text to find in stored user and assistant messages; matched case-insensitively."
    )
    limit: int | None = Field(default=None, ge=1, le=50, description="Max hits to return; default 20.")
    per_session: int | None = Field(default=None, ge=1, le=10, description="Max hits from one session; default 5.")


class SessionSearchHit(_Strict):
    session_id: str
    message_index: int = Field(..., description="0-based index into the messages session.resume returns.")
    role: str
    at: str | None = Field(default=None, description="Stored timestamp of the message, when it carries one.")
    text: str = Field(..., description="Snippet around the first match in that message.")


class SessionSearchResult(_Strict):
    hits: list[SessionSearchHit]
    scanned: int = Field(..., description="How many sessions were read before the scan stopped.")
    truncated: bool = Field(..., description="True when the hit cap ended the scan; more matches may exist.")


class SessionGetParams(_Strict):
    session_key: str


class SessionGetResult(_Strict):
    session: SessionInfo


class SessionCreateParams(_Strict):
    cols: int | None = Field(default=None, description="Terminal width the client is drawing at.")
    title: str | None = Field(default=None, description="Accepted and ignored; clients set titles via session.title.")
    workdir: str | None = Field(
        default=None,
        description=(
            "Absolute directory this session's turns run in, persisted as the session's workdir override. "
            "How a client attached to a shared gateway keeps its launch directory."
        ),
    )
    knowledge_bases: list[str] | None = Field(
        default=None,
        max_length=32,
        description=(
            "Ids of the knowledge bases this session's turns may search. The reader's choice, not the agent's: the search tool takes a query and never a base, so a model cannot reach material nobody offered it. Empty, or absent, means the tool is not offered at all."
        ),
    )
    harness: str | None = Field(
        default=None,
        description=(
            "Name of a stored Harness to open this session on. A snapshot of it is frozen onto the session, "
            "so the window keeps the Harness it was opened on after the library entry changes."
        ),
    )


class SessionCreateResult(_Strict):
    """The key is minted lazily -- no file is written until the first save."""

    session_id: str
    info: "SessionInitInfo"


class SessionResumeParams(_Strict):
    session_id: str | None = Field(default=None, description="An unknown key falls back to a freshly minted one.")
    cols: int | None = None


class SessionResumeResult(_Strict):
    session_id: str
    info: "SessionInitInfo"
    messages: list["TranscriptMessage"] = Field(
        ...,
        description="Every stored message, not a sliced history: N stored is N on the wire.",
    )


class SessionDeleteParams(_Strict):
    session_id: str = Field(..., description="Full session_key as sent by the UI.")


class SessionDeleteResult(_Strict):
    deleted: str | None = Field(
        default=None,
        description=(
            "The session_id that was deleted (matches the request param); null when no such session file existed."
        ),
    )
    still_on_disk: bool = Field(
        default=False,
        description=(
            "True when a removal was attempted and the session file survived it. A null `deleted` is two "
            "answers -- nothing was there, or the removal failed -- and only the second leaves a session a "
            "client must keep listing, so the two are told apart here rather than guessed at by the caller."
        ),
    )


class SessionMostRecentParams(_Strict):
    pass


class SessionMostRecentResult(_Strict):
    """Response shape per gatewayTypes.ts SessionMostRecentResponse."""

    session_id: str | None = Field(
        default=None,
        description="Full tui:<chat_id> key, or null when no sessions exist.",
    )
    source: str | None = None
    started_at: float | None = None
    title: str | None = None


class SessionTitleParams(_Strict):
    """Params per slash/commands/core.ts,218 — session_id + optional title."""

    session_id: str = Field(..., description="Full session_key.")
    title: str | None = None


class SessionTitleResult(_Strict):
    """Response per gatewayTypes.ts SessionTitleResponse.

    pending=True means the title is held in memory for a lazy (never-saved)
    session and lands with the session's first save.
    """

    title: str | None = None
    session_key: str
    pending: bool


class SessionPinParams(_Strict):
    session_id: str = Field(..., description="Full session_key.")
    pinned: bool = Field(..., description="True pins the session to the top of the picker; False unpins.")


class SessionPinResult(_Strict):
    """pending=True means the flag is held in memory for a lazy (never-saved)
    session and lands with the session's first save — same contract as
    session.title."""

    pinned: bool
    session_key: str
    pending: bool


class SessionArchiveParams(_Strict):
    session_id: str = Field(..., description="Full session_key.")
    archived: bool = Field(..., description="True hides the session from session.list; False restores it.")


class SessionArchiveResult(_Strict):
    archived: bool
    session_key: str
    pending: bool


class SessionClearParams(_Strict):
    """Params for session.clear — wipe messages in place, keep the sid."""

    session_id: str = Field(..., description="Full session_key to clear.")


class SessionClearResult(_Strict):
    session_id: str = Field(..., description="The same session_key (no new id minted).")
    cleared: bool = Field(..., description="True when the in-place wipe ran.")


class SessionUndoParams(_Strict):
    """Params for session.undo — drop the last n turns (default 1)."""

    session_id: str = Field(..., description="Full session_key to undo.")
    n: int = Field(1, description="Trailing turns to drop (role==user boundary).")


class SessionUndoResult(_Strict):
    removed: int = Field(..., description="Messages dropped (0 = nothing to undo).")


class SessionExportParams(_Strict):
    """Params for session.export — render a transcript to a Markdown file."""

    session_id: str | None = Field(
        default=None,
        description="Session id / prefix / full key to export; current session when omitted.",
    )


class SessionExportResult(_Strict):
    exported: bool = Field(..., description="True when a Markdown file was written.")
    path: str | None = Field(..., description="Absolute path of the written file, or null on failure.")
    reason: str | None = Field(
        default=None,
        description="Failure reason when not exported: not_found | ambiguous | write_failed.",
    )
    candidates: list[str] | None = Field(
        default=None,
        description="Candidate full keys when reason is ambiguous.",
    )


class SessionUsageParams(_Strict):
    """Params for session.usage — report on the named session."""

    session_id: str = Field(..., description="Full session_key to report on.")


class SessionUsageResult(_Strict):
    """What one session has spent, its delegations included.

    Token counters are sums over every call recorded under the session's root
    key, so ``total`` is those four added up rather than a provider's own total.
    Cost sums the amounts providers reported and stays None when none of them
    reported one (a plan-billed model), which is a client's cue to draw no cost
    row at all; ``cost_missing_calls`` is how many calls went unpriced, and
    ``cost_status`` says whether the sum is the whole bill or part of it.
    """

    calls: int = Field(..., description="Recorded calls under this session's root.")
    model: str = Field(..., description="The model this session runs on now.")
    input: int = Field(..., description="Fresh input tokens; cache excluded.")
    output: int = Field(..., description="Output tokens.")
    cache_read: int = Field(..., description="Cache-read tokens.")
    cache_write: int = Field(..., description="Cache-write tokens.")
    total: int = Field(..., description="input + output + cache_read + cache_write.")
    cost_usd: float | None = Field(
        default=None,
        description="Sum of provider-reported USD; null when no call reported a price.",
    )
    cost_status: Literal["estimated", "exact"] = Field(
        ...,
        description="exact when every call reported a price; estimated when some did not.",
    )
    cost_missing_calls: int = Field(..., description="Calls with no reported price, left out of cost_usd.")
    context_max: int = Field(..., description="Context window of the session's model; 0 when unknown.")
    context_used: int = Field(
        ...,
        description="Tokens the session's last model call filled the window with; a tiktoken estimate when no call recorded one.",
    )
    context_percent: int = Field(..., description="context_used as a percentage of context_max.")
    context_estimated: bool = Field(..., description="True when context_used is a tiktoken estimate.")
    context_parts: dict[str, int] | None = Field(
        default=None,
        description=(
            "The window divided: tokens by part, keyed system / reasoning / tools / "
            "tool_calls / conversation / files / memory / skills, as the last measured turn "
            "recorded them. The tools key is the tool prompt, the schemas sent beside the "
            "messages, and the card groups it with tool_calls under a Tools total whose value "
            "is their sum. The reasoning is the model's own thinking, cut out of the "
            "conversation. Absent when that turn measured none, or the conversation predates "
            "the record."
        ),
    )


class SessionHistoryParams(_Strict):
    session_key: str
    max_messages: int | None = Field(
        default=None,
        description="Maximum number of messages to return; default 500 to match Session.get_history.",
    )
    before_index: int | None = Field(
        default=None,
        description="Return messages with index < before_index. Used for pagination.",
    )


class SessionHistoryResult(_Strict):
    messages: list[SessionMessage]
    total: int


# ---------------------------------------------------------------------------
# turn.* methods
# ---------------------------------------------------------------------------


class TurnSendParams(_Strict):
    session_key: str
    content: str
    playbook_mode: Literal["off", "task", "persona"] | None = None
    """Optional per-turn override for dynamic Playbook generation."""
    channel: str | None = None
    chat_id: str | None = None
    sender_id: str | None = None
    # Attachment paths, workspace-relative or absolute. The same lane channels
    # already use (``TurnRequest.media``): a vision-capable model gets the
    # picture inlined in the user message, anything else gets a note naming it.
    # Paths rather than bytes -- the caller has already put the file in the
    # workspace, and every file tool is workspace-scoped. Bounded here so a
    # malformed caller is refused at the schema rather than resolving thousands
    # of paths; the renderer caps how many are inlined regardless.
    media: list[str] | None = Field(default=None, max_length=64)
    # Absent means the main agent, which is what every existing caller sends.
    # With it set the turn skips the model entirely and runs one direct-chat
    # turn against that instance (``TurnRequest.direct_target``).
    target: DirectTarget | None = None
    # What to do when the lane already has a turn in flight. Absent refuses
    # with -32003, as every existing caller expects. ``inject`` hands the text
    # to the running turn instead (``BusyPolicy.INJECT``): the loop merges it
    # at its next tool-loop gap, the way a channel's mid-turn message is
    # merged. On an idle lane it is an ordinary send.
    busy: Literal["inject"] | None = None
    # A Task Group the message moves on. Noted on the board before the turn is
    # submitted, so the note and the message arrive together; ignored for a
    # message merged into a running turn or sent to an instance.
    move_on: str | None = None

    @field_validator("channel")
    @classmethod
    def _channel_is_a_token(cls, value: str | None) -> str | None:
        # The channel is written into the system prompt, so a client may not put
        # prose in it: a newline would open a heading of its own there.
        if value and not SOURCE_NAME_RE.fullmatch(value):
            raise ValueError("channel must be a short token such as 'tui' or 'telegram'")
        return value


class TurnSendResult(_Strict):
    turn_id: str
    accepted: bool
    # Whether a session-naming call was started for this turn. It answers a
    # question a client otherwise has no way to ask, and without it the only way
    # to find out was to hold a placeholder until a grace period ran out --
    # which made the shortest openings, the ones refused in microseconds, the
    # slowest to show a name.
    #
    # Read it as what it says, not as "no title is coming": a send arriving
    # while an earlier namer for the same session is still in flight is also
    # declined, and that earlier call's title may still land. Settling early on
    # this is safe because the event overwrites whatever the row shows.
    naming: bool


class TurnSubscribeParams(_Strict):
    session_key: str


class TurnSubscribeResult(_Strict):
    subscription_id: str
    running: bool = Field(
        default=False,
        description="A turn is in flight on this session, and this subscription receives the rest of it.",
    )


class TurnUnsubscribeParams(_Strict):
    subscription_id: str


class TurnUnsubscribeResult(_Strict):
    unsubscribed: bool


class TurnCancelParams(_Strict):
    session_key: str
    # Which lane of the session to cancel. Absent means the main agent, which is
    # what every caller sent while a direct turn was uncancellable. A direct turn
    # runs on its instance's own lane (``direct_lane``), so without this the
    # handler looks up a key nothing was ever registered under and reports
    # "nothing to cancel" for a turn that is plainly running.
    target: DirectTarget | None = None
    # The turn to cancel, by the id its opening frame carried. Present, the
    # cancel reaches the lane's running turn only when that turn has this id,
    # whoever opened it -- the one way to stop a turn the runtime opened (a
    # delegated result re-entering), which binds no handle. Absent, the cancel
    # reaches only what this surface bound: a turn.send turn or a pending inject.
    turn_id: str | None = None


class TurnCancelResult(_Strict):
    cancelled: bool
    # Only on a refusal: whether the lane still has a turn to run -- the one
    # that replaced the turn named, one queued, or a message waiting to run as
    # a turn of its own. A client cannot learn it from the frames in time: the
    # reply goes out as soon as the handler returns, while the frame opening a
    # turn that has just started can still be waiting out the subscription's
    # coalescing window. Absent from an accepted cancel, and from an older
    # server, which is why it is optional.
    busy: bool | None = None


# ---------------------------------------------------------------------------
# mcp.* methods
# ---------------------------------------------------------------------------


class McpListParams(_Strict):
    pass


class McpListResult(_Strict):
    servers: list[McpServerInfo]


class McpTestParams(_Strict):
    server_name: str


class McpTestResult(_Strict):
    ok: bool
    latency_ms: float
    error: str | None = None


class McpToolsParams(_Strict):
    server_name: str


class McpToolsResult(_Strict):
    tools: list[McpToolInfo]


# ---------------------------------------------------------------------------
# skill.* methods
# ---------------------------------------------------------------------------


class SkillListParams(_Strict):
    source: Literal["local", "remote", "all"] | None = Field(
        default=None,
        description="Filter by skill source; default 'all'.",
    )


class SkillListResult(_Strict):
    skills: list[SkillInfo]


class SkillPinParams(_Strict):
    skill_name: str


class SkillPinResult(_Strict):
    pinned: bool


class SkillUnpinParams(_Strict):
    skill_name: str


class SkillUnpinResult(_Strict):
    unpinned: bool


# ---------------------------------------------------------------------------
# model.* methods
# ---------------------------------------------------------------------------


class ModelLabel(_Strict):
    """How a model reads to a person, for the ids in ``models``.

    Present only for models the registry knows something about; one released
    since the bundled files, or served by a local deployment, has no entry and
    the picker shows its id.

    The tags are drawn as icons. An empty list means "nothing published", not
    "cannot": a surface that renders absence as a denial would tell a person a
    model has no tools when all that is missing is a catalogue row.
    """

    label: str
    description: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    input_modalities: list[str] = Field(default_factory=list)
    output_modalities: list[str] = Field(default_factory=list)
    #: The words a provider's ``model_overlay.reasoningEfforts`` declares for
    #: this model; the picker's effort row reads the live answer instead, and
    #: this carries what the label itself can state.
    reasoning_efforts: list[str] = Field(default_factory=list)
    #: The bucket a model list files this model under, from what it writes
    #: (``registry_data.kind_of``): a model that reads images is still text.
    kind: Literal["text", "image", "audio", "video", "embedding", "reranker"]
    #: Tokens the model reads in one request. Resolved from the tables that also
    #: route, never from the display registry -- a window sizes trimming, so the
    #: number a picker shows has to be the number a request is sized with. None
    #: where no such table names the model.
    context_window: int | None = None


class ModelOptionPlatform(_Strict):
    """One address a provider serves from, offered as a choice rather than typed.

    ``signup_url`` is per platform because the accounts are: a key from the CNY
    storefront does not work against the international one, so a single "get a
    key" link beside the field would send half the readers to the wrong signup.
    """

    label: str
    api_base: str
    signup_url: str


class ModelOptionProvider(_Strict):
    """One provider row in the ``/model`` picker."""

    slug: str
    name: str
    homepage: str | None = None
    key_url: str | None = None
    #: The vendor's own model index. Distinct from ``homepage`` on purpose: the
    #: question a settings page asks is "which model do I put here", and a
    #: marketing front page does not answer it.
    docs: str | None = None
    authenticated: bool
    #: Whether a key is already stored for this provider, so the picker can say
    #: that an empty key field means "keep the saved one" instead of refusing
    #: the submission: a non-empty ``api_key_list`` entry, a named
    #: ``api_key_env`` variable, or the flat ``api_key``, on a section with no
    #: ``endpoints`` -- endpoint keys are not keepable through the flat field.
    #: ``authenticated`` cannot answer it: a provider with a key and no address
    #: is not authenticated, and that is exactly the section whose only repair
    #: is the address.
    has_key: bool = False
    is_current: bool
    auth_type: str
    key_env: str | None = None
    api_base: str | None = None
    default_api_base: str | None = None
    models: list[str]
    #: Only what the provider's config section lists. ``models`` above is the
    #: picker's offer -- config plus a curated shortlist plus a catalogue -- so
    #: a page managing the list has to read this one or it shows models nobody
    #: added.
    configured_models: list[str] = Field(default_factory=list)
    #: Whether to draw a key field. False for an OAuth flow and for a local
    #: deployment reached by address alone; true for the local servers that can
    #: be put behind a token, which the registry declares rather than each
    #: surface matching on the slug.
    accepts_api_key: bool = True
    protocols: dict[str, str] = Field(default_factory=dict)
    protocol_overrides: dict[str, str] = Field(default_factory=dict)
    model_labels: dict[str, ModelLabel] | None = None
    #: Custom request headers by name, each value redacted.
    extra_headers: dict[str, str] = Field(default_factory=dict)
    total_models: int
    needs_api_base: bool
    #: The registry's ``is_gateway``: resells other vendors' models under
    #: vendor/model ids. The catalogue's filter reads it; no client can derive
    #: it from a slug.
    gateway: bool = False
    #: The registry's ``image_api``: the image tool can run on this provider's
    #: address and key. The roles card offers the image role these providers.
    image_api: bool = False
    #: The registry's ``video_api``, the same answer for the video tool.
    video_api: bool = False
    #: Every model-id prefix that names this provider: its own name plus the
    #: ones it used to answer to (``ProviderSpec.route_names``). A client
    #: comparing two spellings of one model has to strip any of them, the way
    #: ``providers/wire.py``'s ``merge_key`` does, and that spec says to compare
    #: against this set rather than rebuild it -- so it travels rather than
    #: being mirrored per surface.
    route_names: list[str] = Field(default_factory=list)
    #: Addresses to pick between, empty for the providers that have only one.
    #: A row that states these is drawn with the list in place of a host field.
    platforms: list[ModelOptionPlatform] = Field(default_factory=list)
    warning: str


class ModelOptionsParams(_Strict):
    session_id: str | None = None
    include_providers: bool = True


class ModelOptionsResult(_Strict):
    model: str
    provider: str
    providers: list[ModelOptionProvider]
    oauth_completed_attempts: dict[str, str] = Field(
        default_factory=dict, description="Latest successful device sign-in attempt by provider slug."
    )


class ModelSetProtocolParams(_Strict):
    slug: str
    model: str
    protocol: Literal["auto", "chat", "responses", "anthropic"]


class ModelSetProtocolResult(_Strict):
    provider: ModelOptionProvider


class ModelSaveKeyParams(_Strict):
    slug: str
    # Empty keeps a key the section already holds or names (``api_key``,
    # ``api_key_list``, ``api_key_env``) -- the address-only save -- or means
    # no key at all for a local deployment; a submission with nothing to keep
    # is refused on this field.
    api_key: str = ""
    api_base: str | None = None
    session_id: str | None = None


class ModelSaveKeyResult(_Strict):
    provider: ModelOptionProvider


class ModelDisconnectParams(_Strict):
    slug: str
    session_id: str | None = None


class ModelDisconnectResult(_Strict):
    disconnected: bool


class ModelCheckKeyParams(_Strict):
    """Ask the vendor about a credential before it is stored."""

    slug: str
    # The key a form holds; empty for a local deployment, which is reached by
    # address and has no key.
    api_key: str = ""
    api_base: str | None = None


class ModelCheckKeyResult(_Strict):
    """What the vendor said about the credential, and whether that refuses it.

    ``refused`` is the one verdict that holds a key back from being stored: the
    vendor itself answered this key with 401, or named it invalid. Every other
    answer -- a catalogue that checks no keys, a vendor that cannot be reached,
    a code nobody mapped -- is reported here and leaves the key worth storing.
    """

    ok: bool
    status: str = Field(
        description=(
            "The probe's word: `valid`, `invalid_key`, `key_unchecked`, `no_credits`, `rate_limited`, "
            "`network_error`, `proxy_unreachable`, `certificate_untrusted`, `no_probe_endpoint`, "
            "`not_configured`, `unknown_provider`, `oauth_token_missing`, `http_NNN`; `unknown` when the probe "
            "gave no word."
        )
    )
    http_status: int | None = Field(None, description="The HTTP status the probe met, when it met one.")
    models_count: int | None = Field(None, description="How many models the vendor listed, when it listed any.")
    error: str | None = Field(None, description="What went wrong, when something did.")
    refused: bool = Field(
        description=(
            "The vendor itself refused this key -- answered it with 401, or named it invalid -- so storing it "
            "would store a key that cannot work. Every other answer leaves the key worth storing."
        )
    )


class ModelRevealKeyParams(_Strict):
    slug: str


class ModelRevealKeyResult(_Strict):
    api_key: str | None = Field(
        None,
        description=(
            "The key saved in the provider's own section -- the one `model.save_key` writes -- or null when none "
            "is saved there, or when an endpoints list or key list replaces it and requests do not carry it. A key "
            "the provider takes from the environment is not read back."
        ),
    )


class ModelFetchModelsParams(_Strict):
    """Ask a provider what it serves right now."""

    slug: str
    # Also confirm the stored key is what the vendor accepted, for a vendor
    # whose catalogue answers without looking at keys. Costs a request or two.
    verify: bool = False


class ModelCandidate(_Strict):
    """One model a provider reports, as the picker draws it.

    ``added`` is about this provider's configured list, not about the vendor:
    the same model offered by two gateways is added to each separately.
    """

    id: str
    label: str
    kind: str
    added: bool
    #: ``live`` when the vendor named it just now, ``registry`` when only the
    #: bundled catalogue does. A row is not less real for being the second: it
    #: is how a provider lists at all before a key is entered.
    source: str = "registry"
    description: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    input_modalities: list[str] = Field(default_factory=list)
    output_modalities: list[str] = Field(default_factory=list)
    context_window: int | None = None


class ModelFetchModelsResult(_Strict):
    """What the vendor answered, or why it did not.

    ``status`` is ``ok`` when the vendor answered, and otherwise says why it did
    not -- ``not_configured`` for a provider with no credential yet, which is the
    ordinary state of one being set up. Either way the models are the bundled
    catalogue unioned with whatever the vendor named, so a failure to reach it
    costs currency, not the list.
    """

    models: list[ModelCandidate]
    status: str
    error: str | None = None
    refused: bool = Field(
        default=False,
        description=(
            "With `verify`: the vendor itself refused the stored key -- answered it with 401, or named it invalid. "
            "`invalid_key` alone is broader (a 403 maps to it too, and a 403 can mean a region, a plan or a proxy), "
            "so a surface that says a key was rejected reads this, not the status."
        ),
    )


class ModelAddModelParams(_Strict):
    """Add a model to a provider's list, with what the person stated about it.

    The tags are optional and are display only: they give a model no catalogue
    carries the icon row every other model has. Names outside the published
    vocabulary are refused rather than stored -- a surface draws one icon per
    name and has nothing to draw for a name it has never heard of.

    ``reasoning_efforts`` is not display data: it is this model's declaration
    for the per-session effort picker, and the server validates it against
    the effort ladder. ``None`` leaves a stored declaration alone; ``[]`` clears
    it.
    """

    slug: str
    model: str
    label: str | None = None
    description: str | None = Field(
        default=None, description="One line about the model; an empty string clears it, as it does for label."
    )
    capabilities: list[str] | None = None
    input_modalities: list[str] | None = None
    output_modalities: list[str] | None = None
    reasoning_efforts: list[str] | None = None
    session_id: str | None = None


class ModelAddModelResult(_Strict):
    provider: ModelOptionProvider


class ModelAddModelsParams(_Strict):
    slug: str
    models: list[str]
    session_id: str | None = None


class ModelAddModelsResult(_Strict):
    provider: ModelOptionProvider


class ModelSetFieldsParams(_Strict):
    slug: str
    fields: dict[str, JsonValue] = Field(
        ...,
        description="api_base, deployment, api_version, and extra_headers as a patch {name: value | null}.",
    )


class ModelOauthLoginParams(_Strict):
    slug: str
    session_id: str | None = None


class ModelOauthLoginResult(_Strict):
    verification_uri: str
    user_code: str
    expires_in: int = Field(..., description="Seconds the code stays valid; the gateway polls until then.")
    attempt_id: str | None = Field(
        default=None, description="Appears in oauth_completed_attempts once sign-in succeeds."
    )


class ModelSetFieldsResult(_Strict):
    previous: dict[str, JsonValue] = Field(..., description="Previous values, header values redacted.")


class ModelRemoveModelParams(_Strict):
    slug: str
    model: str
    session_id: str | None = None


class ModelRemoveModelResult(_Strict):
    provider: ModelOptionProvider


class ProviderEndpointInfo(_Strict):
    """One of a provider section's endpoints, as the picker shows it."""

    label: str
    api_key: str = Field(..., description="Redacted for display: `****set****` or `(empty)`.")
    api_base: str | None = None
    extra_headers: dict[str, str] | None = None


class ModelEndpointsParams(_Strict):
    slug: str
    session_id: str | None = None


class ModelEndpointsResult(_Strict):
    endpoints: list[ProviderEndpointInfo]


class ModelAddEndpointParams(_Strict):
    slug: str
    label: str = Field(..., description="Idempotency key: an existing entry with this label is replaced wholesale.")
    api_key: str = ""
    api_base: str | None = None
    session_id: str | None = None


class ModelAddEndpointResult(_Strict):
    endpoints: list[ProviderEndpointInfo]


class ModelRemoveEndpointParams(_Strict):
    slug: str
    label: str
    session_id: str | None = None


class ModelRemoveEndpointResult(_Strict):
    endpoints: list[ProviderEndpointInfo]


# ---------------------------------------------------------------------------
# config.* methods
# ---------------------------------------------------------------------------


class ConfigGetParams(_Strict):
    keys: list[str] | None = Field(
        default=None,
        description=("If omitted, return all whitelisted fields. Unknown keys are silently dropped."),
    )
    # With a session, ``permissions.mode`` answers the mode that session
    # runs in; without one, the default a new session starts on.
    session_id: str | None = None


class ConfigGetResult(_Strict):
    config: dict[str, JsonValue]


class ConfigSetParams(_Strict):
    key: str
    value: JsonValue
    # Scope extras for the two keys with a per-session reading, ``model``
    # and ``permissions.mode``: this session, the default a new one starts
    # on, or -- for ``model`` alone -- both at once.
    session_id: str | None = None
    provider: str | None = None
    scope: Literal["session", "default", "both"] | None = None


class ConfigUnsetParams(_Strict):
    key: str


class ConfigUnsetResult(_Strict):
    # ``removed`` is False when nothing was stored -- not an error: the state
    # the caller asked for is the state they have.
    removed: bool
    previous: JsonValue = Field(...)
    default: JsonValue = Field(...)


class ConfigSetResult(_Strict):
    applied: bool
    # ``previous`` is a *required* field whose value may legitimately be
    # ``null``.  We type it as ``JsonValue`` (``Any``) because ``JsonValue``
    # already includes ``null``; the schema's redundant ``oneOf: [JsonValue,
    # null]`` collapses to the same canonical "any" form.
    previous: JsonValue = Field(...)
    # Present on a model switch: what was applied, and where it reached.
    value: str | None = None
    scope: Literal["session", "default", "both"] | None = None
    session_id: str | None = None
    # Does the asking session now run this model? A default-scoped switch
    # moves the sessions that never chose one, so scope alone cannot answer it
    # and a client that guesses shows a model the session is not on.
    applies_to_session: bool | None = None
    needs_restart: bool | None = Field(
        default=None,
        description=(
            "True when the write landed in a process that has no agent loop: the config is right "
            "and this gateway still cannot run a turn on it, because the wiring a turn needs is "
            "assembled once at stack build."
        ),
    )


# ---------------------------------------------------------------------------
# system.* methods
# ---------------------------------------------------------------------------


class SystemHelloParams(_Strict):
    client_version: str
    client_capabilities: list[str] | None = None
    surface: str | None = Field(
        default=None,
        description=(
            "Which front end this connection is ('tui', 'page', 'shell'). Recorded per connection "
            "for tracing only; session keys and channels are unaffected."
        ),
    )


class SystemHelloSession(_Strict):
    default_channel: str = Field(
        ...,
        description="The channel this dispatcher's turns run on; the terminal and the served page share one.",
    )
    default_session_key: str


class SystemHelloResult(_Strict):
    server_version: str
    server_capabilities: list[str]
    session: SystemHelloSession
    platform: Literal["mac", "windows", "linux"] = Field(
        default="linux",
        description="The gateway host's OS family, so a client can word host-side actions (Finder vs Explorer).",
    )


class SystemPingParams(_Strict):
    pass


class SystemPingResult(_Strict):
    pong: Literal[True]
    server_time_ms: float


class SystemVersionParams(_Strict):
    check: bool = Field(
        default=False,
        description=(
            "Fetch the latest release now instead of answering from the daily cache. "
            "For the explicit check button: a person who just asked deserves a live answer."
        ),
    )


class SystemVersionResult(_Strict):
    server_version: str
    schema_version: str = Field(..., description="OpenRPC info.version mirrored back to client.")
    raven_version: str


class SystemLogsParams(_Strict):
    lines: int = Field(
        default=20,
        ge=1,
        le=80,
        description="How many trailing lines to return; out-of-range values are clamped, not rejected.",
    )


class SystemLogsResult(_Strict):
    path: str = Field(
        ...,
        description="Absolute path of the file this host's log sink writes, so the reader knows where the rest lives; empty when the host logs to no file.",
    )
    text: str = Field(
        ...,
        description="The trailing lines joined with newlines; empty when the host logs to no file or its file is absent or unreadable.",
    )


# ---------------------------------------------------------------------------
# cli.dispatch
# ---------------------------------------------------------------------------


class CliDispatchParams(_Strict):
    argv: list[str] = Field(..., description="Pre-tokenized argv (TUI side has already shlex-split).")
    width: int = Field(
        ...,
        ge=20,
        le=500,
        description="Ink container width in cells; required for Rich Console wrapping.",
    )
    timeout_s: float | None = Field(
        default=None,
        description="Override the default 30s timeout for long-running commands.",
    )


CliDispatchResult = CliResult


# ---------------------------------------------------------------------------
# setup.status / reload.mcp
# ---------------------------------------------------------------------------


class SetupStatusParams(_Strict):
    pass


class SetupStatusResult(_Strict):
    provider_configured: bool


class ReloadMcpParams(_Strict):
    """``confirm`` skips the confirmation gate for this call, and only this one.

    There is deliberately no "and stop asking": storing that needs a settings
    section this config does not have, and the flag that used to claim it
    (``always``) was never persisted -- the TUI announced it had been while the
    server logged that it had not.
    """

    session_id: str | None = None
    confirm: bool | None = None


class ReloadMcpResult(_Strict):
    """Every branch fills all five fields.

    ``status`` is what the caller acts on -- hermes ``ops.ts`` picks its line
    from it -- so a branch that omitted it would leave that client reading
    undefined and printing the fall-through text for a reload that failed. That
    was the shipped behaviour while this method was a stub: it never sent a
    status at all.
    """

    ok: bool
    status: Literal["reloaded", "noop", "confirm_required"]
    message: str
    reloaded: int
    tools_changed: bool


# ---------------------------------------------------------------------------
# import.* -- the onboarding wizard's data-sync step, over the cold-start
# importer raven.importer already runs for the CLI.
# ---------------------------------------------------------------------------


class ImportScanParams(_Strict):
    pass


class ImportPlatformScan(_Strict):
    platform: str
    scannable: bool
    memory_files: int
    conversations: int
    estimated_size: int
    # Skills are directories, not message sources: counted here because a
    # platform can have only these to import, and the run still installs them.
    skills: int


class ImportScanResult(_Strict):
    ready: bool
    reason: str
    platforms: list[ImportPlatformScan]


class ImportRunParams(_Strict):
    platforms: list[str]
    tier: Literal["memory_files", "full"]


class ImportRunResult(_Strict):
    started: bool
    total: int
    detail: str


class ImportStatusParams(_Strict):
    pass


class ImportPlatformCounts(_Strict):
    total: int
    submitted: int
    failed: int


class ImportPhase(_Strict):
    kind: Literal["profile", "skills"]
    current: int
    total: int


class ImportCurrentSource(_Strict):
    platform: str
    source_key: str
    sent: int
    total: int


class ImportPhases(_Strict):
    status: Literal["pending", "done", "failed", "cancelled"]
    errors: list[str]


class ImportStatusResult(_Strict):
    running: bool
    total: int
    submitted: int
    failed: int
    by_platform: dict[str, ImportPlatformCounts]
    # The post-import phase in flight, when one is: the message pass reports
    # through the counts above, the profile mirror and skill install through this.
    phase: ImportPhase | None = None
    # The source the message pass is on and how many of its messages have
    # landed; the per-source counts stand still through a large source.
    current: ImportCurrentSource | None = None
    # How the last run's phases stand on disk. The counts above are settled
    # before the phases begin, so without this a run the gateway lost during
    # them, or one whose phase failed, would read as finished.
    phases: ImportPhases | None = None
    # The last run's own request, so a client that finds it stopped short can
    # start the same one again without having remembered what was asked.
    tier: Literal["memory_files", "full"] | None = None
    platforms: list[str] = []


class ImportStopParams(_Strict):
    pass


class ImportStopResult(_Strict):
    stopped: bool


# ---------------------------------------------------------------------------
# commands.catalog (dynamic Typer-reflection slash catalog)
# ---------------------------------------------------------------------------


class CommandsCatalogParams(_Strict):
    pass


class CommandsCatalogResponse(_Strict):
    """Slash-command catalog reflected from raven.cli.commands.app.

    Shape consumed by ui-tui createSlashHandler.ts (alias / prefix-1 /
    multi-match) and createGatewayEventHandler.ts (gating on non-empty
    pairs). The server emits alias=canonical 1:1; TS-side prefix-1-match handles
    partials.
    """

    canon: dict[str, str] = Field(
        ...,
        description=(
            "alias (with leading /) -> canonical mapping. Group + subcommand space-separated (e.g. '/channels status')."
        ),
    )
    pairs: list[tuple[str, str]] = Field(
        ...,
        description=("Ordered (alias, canonical) tuples. Empty pairs -> TS degrades catalog setup; gating field."),
    )
    sub: dict[str, list[str]] = Field(..., description="group -> [subcommand]; blacklisted entries filtered out.")
    categories: list[str] = Field(
        ...,
        description="'(top-level)' first then alphabetical group names.",
    )
    skill_count: int = Field(
        ...,
        ge=0,
        description="Total skill count via skill_forge.store; 0 + warning if DB missing.",
    )
    warning: str | None = Field(
        default=None,
        description="Optional warning pushed to TUI activity strip.",
    )


# ---------------------------------------------------------------------------
# hermes-only stubs (10 methods, all share StubResult)
# ---------------------------------------------------------------------------


class VoiceToggleParams(_Strict):
    action: str | None = None


VoiceToggleResult = StubResult


class BrowserManageParams(_Strict):
    action: str | None = None
    url: str | None = None


BrowserManageResult = StubResult


class SpawnTreeSaveParams(_Strict):
    name: str | None = None


SpawnTreeSaveResult = StubResult


class SpawnTreeListParams(_Strict):
    pass


SpawnTreeListResult = StubResult


class SpawnTreeLoadParams(_Strict):
    name: str | None = None


SpawnTreeLoadResult = StubResult


class ProcessStopParams(_Strict):
    pass


ProcessStopResult = StubResult


class RollbackListParams(_Strict):
    pass


RollbackListResult = StubResult


class RollbackDiffParams(_Strict):
    id: str | None = None


RollbackDiffResult = StubResult


class RollbackRestoreParams(_Strict):
    id: str | None = None


RollbackRestoreResult = StubResult


class ToolsConfigureParams(_Strict):
    pass


ToolsConfigureResult = StubResult


# ---------------------------------------------------------------------------
# subagent.* -- the background calls one session handed off
#
# Singular, and directly above the plural `subagents.*` that configures which
# external agents exist, because the two names are one keystroke apart and mean
# different things. These two read the on-disk record the delegation paths leave
# in the session's own directory -- a `spawn` call, and every node of a graph run.
# The graph is still read through `dag.*`, which has the structure this flat list
# does not; the list's job is "which agents worked on this session", and
# answering it with only half of them was worse than a little duplication.
# ---------------------------------------------------------------------------


class SubagentCall(_Strict):
    """One handed-off unit of work, as a row in the panel that lists them."""

    id: str = Field(
        ...,
        description=(
            "A spawn's call id, or '<run_id>/<node>' for a graph node. Opaque to a client: a spawn row is "
            "opened through subagent.context and a dag row through dag.node, which is what `kind` is for."
        ),
    )
    kind: str = Field(
        default="spawn",
        description="spawn | dag. Which of the two delegation paths made this, and so how it is opened.",
    )
    run_id: str | None = Field(default=None, description="dag rows only: the graph run this node belongs to.")
    node: str | None = Field(default=None, description="dag rows only: the node's id inside that run.")
    label: str = Field(..., description="What it was asked, in short. The prompt's first line when unlabelled.")
    status: str = Field(
        ...,
        description=(
            "run | ok | error | cancelled | queued | skipped. An aborted call reads as error: it answered, "
            "but not with the work. A spawn record with no readable status is derived from its files -- an "
            "answer on disk means it ended. `queued` and `skipped` only occur for graph nodes."
        ),
    )
    agent: str | None = Field(default=None, description="The external agent that ran it, or null for a raven subagent.")
    instance: str | None = Field(default=None, description="The handle sharing one stateful agent session, if any.")
    instance_auto: bool | None = Field(
        default=None,
        description=(
            "dag rows only: whether the node's current handle was minted for it rather than named by the "
            "graph. Present only for a node that was reassigned."
        ),
    )
    attempt_agents: list[str] | None = Field(
        default=None,
        description="dag rows only: the agent of each attempt of the node, in order. Present only after a reassignment.",
    )
    started_at: str | None = Field(default=None, description="ISO 8601; the record stores epoch millis.")
    ended_at: str | None = Field(default=None, description="Absent while it is still running.")
    message_count: int = Field(..., description="What was asked, plus the answer once there is one.")
    tokens: int | None = Field(
        default=None,
        description=(
            "Input plus output tokens this run spent. Null, not zero, when the transport that ran it cannot "
            "report usage -- the cli lane never can, and a zero there would be a claim about the agent."
        ),
    )
    tool_call_count: int | None = Field(
        default=None,
        description="How many tools it called. Null where the transport has no per-step visibility.",
    )


class SubagentListParams(_Strict):
    session_id: str | None = Field(
        default=None,
        description=(
            "Whose calls to list. Absent or unknown is an empty list, not an error: the record lives inside "
            "one session's directory, so there is no cross-session listing to give."
        ),
    )


class SubagentListResult(_Strict):
    items: list[SubagentCall] = Field(..., description="Newest first.")


class SubagentContextParams(_Strict):
    id: str = Field(..., description="The call id from subagent.list.")
    session_id: str = Field(
        ...,
        description="Required with the id: a call is addressed by session and call, never by call alone.",
    )


class SubagentContextResult(_Strict):
    """The same wire shape ``session.resume`` returns, so one renderer draws both."""

    id: str
    messages: list["TranscriptMessage"] = Field(
        ...,
        description=(
            "What was asked, the run's own recorded turns where the transport could see them "
            "(acp records thoughts, tool calls and results; cli cannot), and what came back."
        ),
    )
    status: str | None = None
    label: str | None = None
    agent: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    tool_calls: list[str] = Field(
        default_factory=list,
        description=(
            "What it did between the question and the answer, in order. Empty where the transport that ran it "
            "has no per-step visibility -- which is a property of the transport, not a quiet run."
        ),
    )
    tokens: int | None = Field(default=None, description="Input plus output; null when usage was not reported.")
    tokens_in: int | None = None
    tokens_out: int | None = None
    thought_chars: int = Field(
        default=0,
        description="How much reasoning it emitted, where the transport reports it separately from the answer.",
    )


# ---------------------------------------------------------------------------
# subagents.* methods
# ---------------------------------------------------------------------------


class SubagentsListParams(_Strict):
    probe: bool = Field(
        default=True,
        description="False skips the network availability probe; rows report probe_status='unknown'.",
    )
    refresh_login_env: bool = Field(
        default=False,
        description=(
            "True takes the login shell's environment again before listing, so an agent installed since the "
            "gateway started (its installer added a PATH line to the shell rc) is found without a restart. It "
            "also replaces the environment spawns read. Costs one login-shell run; sent by an explicit recheck."
        ),
    )


class SubagentsListResult(_Strict):
    rows: list[SubagentRow]


class SubagentsPresetsParams(_Strict):
    pass


class PresetChoice(_Strict):
    """One preset as the machines tab's connect form offers it: what it is, and where an entry of it already runs."""

    preset: str
    name: str
    kind: Literal["acp", "cli"]
    description: str
    connected_here: bool
    """Whether an entry of this preset runs on this computer; one on a machine is a second entry, not a conflict."""
    on_machines: list[str]
    """The registered machines (ids) a connected entry of this preset runs on."""
    off_on_machines: list[PresetOffEntry]
    """The machines where an entry of this preset exists but is switched off, with that entry's name: it still holds the machine for the add, and is what the form offers to switch back on."""


class PresetOffEntry(_Strict):
    machine: str
    name: str


class SubagentsPresetsResult(_Strict):
    presets: list[PresetChoice]


class SubagentsAddParams(_Strict):
    preset: str
    name: str | None = Field(
        default=None,
        description=(
            "The row's name; without one it defaults to the preset's shipped name, or <preset>@<machine>. "
            "An add under that default is refused when this computer, or the named machine, already holds "
            "the preset; give a name to add a second entry on purpose."
        ),
    )
    description: str | None = None
    model: str | None = Field(
        default=None,
        description="A model the agent itself lists, used for the readiness ping and stored on the row.",
    )
    lend_key: str | None = Field(
        default=None,
        description=(
            "A Raven provider (e.g. openrouter) whose key the agent is started with, read from Raven's config at "
            "each start; refused unless the preset reads a key for it and Raven holds one."
        ),
    )
    machine: str | None = Field(
        default=None,
        description=(
            "A registered machine, by its id in the machine registry: an acp or cli preset's command is started "
            "there by the machine's Raven node and signed in there; an openai preset's endpoint is reached from "
            "that machine through an ssh tunnel. The row's name defaults to <preset>@<machine>, and under that default a "
            "preset the machine already has is refused, naming the entry there (give `name` to add a second one on "
            "purpose). Refused for a built-in agent, and unless the machine is registered and usable."
        ),
    )
    remote_cwd: str | None = Field(
        default=None,
        description=(
            "Where on `machine` an acp or cli agent works (`~/raven-work` when unset); ignored without `machine`, "
            "refused with an openai preset, which has no working directory there."
        ),
    )
    api_key: str | None = None
    mcps: list[str] | None = None
    allow_mcp_secrets: bool | None = None
    force: bool = Field(
        default=False,
        description="Skip the readiness ping that adding an enabled local preset normally requires. Operator escape hatch, no UI affordance.",
    )


class SubagentsAddResult(_Strict):
    added: bool
    name: str


class SubagentsUpdateParams(_Strict):
    name: str
    new_name: str | None = None
    description: str | None = None
    api_key: str | None = None
    mcps: list[str] | None = None
    allow_mcp_secrets: bool | None = None
    lend_keys: list[str] | None = Field(
        default=None,
        description="The Raven providers whose key an acp agent is started with; [] lends none.",
    )
    model: str | None = Field(
        default=None,
        description=(
            "A model from the row's `model_choices`. On an acp row the move re-measures the effort menu on the "
            "new model, and a stored `effort` that menu does not offer is dropped; it is kept when the read fails."
        ),
    )
    provider: str | None = Field(
        default=None,
        description=(
            "The provider whose credential serves `model`, for the built-in row: the id is stored naming it, "
            "the way `config.set model` stores the host's. Ignored for an acp row, whose values are the "
            "agent's own."
        ),
    )
    clear_model: bool = Field(
        default=False,
        description="Drop the row's own model, reverting to the agent's default. Wins over `model` when both are sent.",
    )
    effort: str | None = Field(
        default=None,
        description=(
            "A reasoning effort from the row's `effort_choices`, sent on every turn through the agent's "
            "thought_level option, or as a session mode on an agent whose modes are its effort menu, where an "
            "instance's own mode override takes its place. Refused when the row's menu does not offer it. Sent "
            "with a model move, it is judged on the new model's menu, and refused when that menu could not be read."
        ),
    )
    clear_effort: bool = Field(
        default=False,
        description="Drop the row's own effort, reverting to the agent's default. Wins over `effort` when both are sent.",
    )


class SubagentsUpdateResult(_Strict):
    updated: bool
    name: str


class SubagentsRemoveParams(_Strict):
    name: str


class SubagentsRemoveResult(_Strict):
    removed: bool


class SubagentsToggleParams(_Strict):
    name: str
    enabled: bool
    force: bool = Field(
        default=False,
        description="Skip the readiness ping that enabling normally requires. Operator escape hatch, no UI affordance.",
    )


class SubagentsToggleResult(_Strict):
    enabled: bool


class SubagentsBuildParams(_Strict):
    name: str


class SubagentsBuildResult(_Strict):
    building: bool
    """True once the build is under way, including when one was already running."""
    detail: str
    """Why nothing new was started, or "" when this call started it."""


class SubagentsProbeParams(_Strict):
    pass


class SubagentsProbeResult(_Strict):
    rows: list[SubagentRow]


class SubagentsTestParams(_Strict):
    name: str
    source: Literal["config", "preset", "vendored"] = "config"


class SubagentsTestResult(_Strict):
    ok: bool
    detail: str
    elapsed_ms: int
    reply: str | None = None
    cancelled: bool = False


class SubagentsTestCancelParams(_Strict):
    name: str


class SubagentsTestCancelResult(_Strict):
    cancelled: bool


class SubagentsRefreshModelsParams(_Strict):
    name: str
    source: Literal["config", "preset", "vendored"] = "config"
    force: bool = Field(
        False,
        description=(
            "Read the agent's handshake even when its menu was just read. A reader that pressed refresh "
            "after changing the menu in the agent itself means it; an automatic read on opening a picker "
            "does not, and skips a handshake for a menu already read moments ago."
        ),
    )


class SubagentsRefreshModelsResult(_Strict):
    ok: bool = Field(
        ...,
        description="Whether the handshake answered and reported the menu. False leaves the recorded menu in place.",
    )
    detail: str = Field("", description="Why the menu could not be read, when it could not.")
    models: list["SubagentModelChoice"] = Field(
        ...,
        description=(
            "The menu now recorded for the agent, which is the previous one when this read failed. Each "
            "choice is the agent's own id, name and group, exactly as ``subagents.list`` sends them."
        ),
    )
    effort_choices: list["SubagentEffortChoice"] = Field(
        default_factory=list,
        description=(
            "The effort menu recorded by the same read, in ``subagents.list``'s shape. A model-specific "
            "menu (OpenCode 1.19.4) moves with the model, so it is sent beside the models rather than left "
            "for a later listing."
        ),
    )


# ---------------------------------------------------------------------------
# machines.* methods -- the Agent Hub's machines tab over the machine registry
# (raven/ops/connections.py). A row carries what a machine is and how its link
# and node are doing, never the way onto it: no address, no account, no key.
# ---------------------------------------------------------------------------


class MachineInstall(_Strict):
    """The last node install asked for from the page: in flight, or how it ended."""

    running: bool
    ok: bool | None = None
    detail: str


class MachineRow(_Strict):
    id: str
    name: str
    transport: Literal["ssh", "local"]
    state: Literal["connected", "idle", "lost", "off", "error"]
    detail: str
    agents: int
    node_version: str | None = None
    """Live while a link is up, else as recorded at the last install or contact; None when none is known."""
    node_current: bool
    """Whether that node is this Raven's own code, which a dispatch there needs."""
    auth: Literal["key", "password"] | None = None
    """How this computer logs in to an ssh row: with the key whose path the row carries, or with the password kept
    here for it. Absent for a local row."""
    install: MachineInstall
    paths: list[str]
    problems: list[str]
    agents_here: list[str]
    """The connected agent entries that run on the machine, by name; what tells a reader the next step is on the agents side."""
    agents_off_here: list[str]
    """The agent entries on the machine that are switched off, by name: they still hold the machine for the add, so the card says so instead of counting them nowhere."""


class MachinesListParams(_Strict):
    refresh: bool = False
    id: str | None = None


class MachinesListResult(_Strict):
    rows: list[MachineRow]


class MachinesAddParams(_Strict):
    id: str
    name: str
    host: str
    port: int | None = None
    user: str
    auth: Literal["key", "password"] | None = Field(
        default=None,
        description=(
            "How Raven logs in: `key` (the default; `key` names the private key's path) or `password` (`password` "
            "is kept here and used on every connection; such a row gets no ssh alias)."
        ),
    )
    key: str | None = Field(
        default=None,
        description="Path to the private key on this computer; the path is stored, never the key. Required with auth `key`.",
    )
    password: str | None = Field(
        default=None,
        description=(
            "The account's password, with auth `password`: kept on this computer for Raven's own logins, readable by "
            "the owner alone and used on every connection; never in the registry, a log or an answer. Not offered on "
            "Windows."
        ),
    )
    paths: list[str] | None = None


class MachinesAddResult(_Strict):
    ok: bool
    detail: str
    reason: Literal[
        "",
        "unreachable",
        "login",
        "prompt",
        "hostkey",
        "timeout",
        "nossh",
        "platform",
        "duplicate",
        "invalid",
        "registry",
    ]
    row: MachineRow | None = None


class MachinesInstallNodeParams(_Strict):
    id: str
    node_dir: str | None = None


class MachinesInstallNodeResult(_Strict):
    started: bool
    detail: str


class MachinesDoctorParams(_Strict):
    pass


class MachineProblem(_Strict):
    id: str
    blocking: bool
    detail: str


class MachinesDoctorResult(_Strict):
    problems: list[MachineProblem]


class MachinesRemoveParams(_Strict):
    id: str
    force: bool = False


class MachinesRemoveResult(_Strict):
    removed: bool
    detail: str
    agents: list[str]


class MachinesLocalKeysParams(_Strict):
    pass


class MachinesLocalKeysResult(_Strict):
    keys: list[str]
    """Private keys on this computer the register form proposes, as `~/.ssh/<name>` paths, ssh's own defaults first."""


# ---------------------------------------------------------------------------
# subagents.instance* methods
#
# A different noun from the ``subagents.*`` group above: that one is about which
# sub-agents are configured, this one about the instances a session has actually
# talked to -- which is what the direct-chat surface addresses.
# ---------------------------------------------------------------------------


class SubagentsInstancesParams(_Strict):
    session_key: str


class SubagentsInstancesResult(_Strict):
    instances: list[InstanceRow]
    pending_handoff_count: int = Field(
        description=(
            "Direct-chat turns, and instances the user created, that this session has not yet "
            "reported to its main agent. Display only; the runtime owns the list and clears it "
            "on the next main-agent turn."
        ),
    )


class SubagentsInstanceCreateParams(_Strict):
    session_key: str
    agent: str = Field(
        description=(
            "Which sub-agent to instantiate. Must be enabled and stateful: a direct chat is a "
            "continuation, and against a stateless agent every turn would start over."
        ),
    )


class SubagentsInstanceCreateResult(_Strict):
    instance: InstanceRow


class SubagentsInstanceHistoryParams(_Strict):
    session_key: str
    agent: str
    handle: str


class SubagentsInstanceHistoryResult(_Strict):
    turns: list[DirectTurn]


class SubagentsInstanceForgetParams(_Strict):
    session_key: str
    agent: str
    handle: str


class SubagentsInstanceForgetResult(_Strict):
    removed: bool


class SubagentsInstanceSteerParams(_Strict):
    session_key: str
    agent: str
    handle: str
    text: str


class SubagentsInstanceSteerResult(_Strict):
    # ``injected``: merged into the turn the instance is running. ``no_turn``:
    # nothing is running, nothing was started, the caller keeps the text.
    # ``unsupported``: the run's transport cannot take text mid-turn.
    status: Literal["injected", "no_turn", "unsupported"]


class SubagentMode(_Strict):
    """One operating profile an agent offers, as its probe measured it."""

    id: str
    name: str = ""
    description: str = ""


class SubagentsInstanceSetModeParams(_Strict):
    session_key: str
    agent: str
    handle: str
    mode: str | None = Field(None, description="The mode id to switch to. Omit it to report without changing.")
    clear: bool = Field(
        False,
        description=(
            "Drop this instance's override. The session's tier is then what the next dispatch runs at, "
            "clamped to what the agent offers; the agent's own default runs only where there is no tier "
            "to inherit. Ignored when mode is given."
        ),
    )


class SubagentsInstanceSetModeResult(_Strict):
    mode: str | None = Field(None, description="This instance's own override, or null when it has none.")
    inherited: str | None = Field(
        None,
        description=(
            "What a dispatch runs at when there is no override: this session's tier, clamped to what "
            "the agent offers. Null when nothing is inherited and the agent's own default is what runs."
        ),
    )
    available_modes: list[SubagentMode] = Field(
        default_factory=list,
        alias="availableModes",
        description="Everything this agent offers, so one reply is enough to draw the control.",
    )


class SubagentRemedy(_Strict):
    """What fixes a refused connect or test, as the page draws it."""

    kind: Literal[
        "sign_in",
        "setup",
        "api_key",
        "download",
        "model",
        "billing",
        "quota",
        "network",
        "silent",
        "upgrade",
        "exited",
        "runtime",
        "plan",
        "config",
    ] = Field(
        ...,
        description=(
            "sign_in: sign in through a browser from a terminal. setup: run the agent's own interactive "
            "setup from a terminal. api_key: the row is an endpoint and a key, fixed in the page. download: "
            "npx could not fetch the agent -- fixed in the network, the npm registry or the proxy; `command` is "
            "the preset's launch command, which fetches it from a terminal with no time limit, sent only when the "
            "row's command is the preset's word for word. model: the agent's model provider does not serve the "
            "model it is set to use (HTTP 404 -- withdrawn from a free tier, or not found), or the account's plan "
            "does not include it. billing: the provider refused for want of credit (402). quota: the provider is "
            "rate-limiting it or its quota is spent (429, or a plan's usage limit). For these three `command` "
            "opens the agent and `then` is what to type in it to switch model, "
            "when known. network: the provider could not be reached; `command`, when sent, prints the cause in a "
            "terminal. silent: the agent outlasted the wait without a word, which is how it retries a provider "
            "that keeps refusing it; `command` prints the reason in a terminal. upgrade: the agent is too old to "
            "know the flag that starts it in ACP mode, or never finishes its handshake; `command` upgrades it. "
            "exited: the agent quit on starting, and what it said is in the detail. runtime: the agent quit on "
            "starting because the Node.js it was launched with is older than its package declares; `needs` is "
            "that floor, `found` the version launched, and `command` upgrades that Node.js when its installer is "
            "recognisable. plan: the agent is signed in, but the account's plan does not include it or its "
            "membership cannot be verified; `command`, when sent, is the page that sells one. config: the agent "
            "cannot read its own config file; `command` says where it is wrong."
        ),
    )
    command: str | None = Field(None, description="The command that makes the fix on this machine, when one is known.")
    then: str | None = Field(
        None,
        description=(
            "What to type once `command` is running, for an agent whose fix is a step inside it rather than "
            "the command itself. Sent only beside `command`."
        ),
    )
    needs: str | None = Field(
        None, description="For runtime: the Node.js version the agent's package declares it needs, e.g. 22."
    )
    found: str | None = Field(
        None, description="For runtime: the Node.js version the agent was launched with, e.g. 18.20.8."
    )


class SubagentModelChoice(_Strict):
    """One model an agent offers, as its own handshake advertised it."""

    value: str = Field(..., description="The id the agent takes back.")
    name: str = Field("", description="What the agent asked to be shown, usually far shorter than the value.")
    group: str = Field("", description="The agent's own bucketing, a provider typically. Empty when it offered none.")


class SubagentEffortChoice(_Strict):
    """One reasoning effort an agent offers, from its thought_level config option."""

    value: str = Field(..., description="The value the agent takes back, e.g. low, high or max.")
    name: str = Field("", description="What the agent asked to be shown, usually the same word.")


class SubagentsInstanceSetModelParams(_Strict):
    session_key: str
    agent: str
    handle: str
    model: str | None = Field(
        None,
        description=(
            "The opaque provider-qualified id the agent offered. Never a display name: the two differ and "
            "the agent takes only the id back. Omit it to report without changing."
        ),
    )
    clear: bool = Field(
        False,
        description=(
            "Drop this instance's override, returning it to the agent's own model. Ignored when model is given."
        ),
    )


class SubagentsInstanceSetModelResult(_Strict):
    model: str | None = Field(
        None, description="This instance's override, or null when it follows the agent's own model."
    )
    available_models: list[SubagentModelChoice] = Field(
        default_factory=list,
        alias="availableModels",
        description="Everything this agent offers, so one reply is enough to draw the control.",
    )


class SessionSetKnowledgeParams(_Strict):
    session_id: str
    knowledge_bases: list[str] | None = Field(
        default=None,
        max_length=32,
        description=(
            "Ids of the knowledge bases this session's turns may search. The reader's choice, not the agent's: the search tool takes a query and never a base, so a model cannot reach material nobody offered it. Empty, or absent, means the tool is not offered at all."
        ),
    )


class SessionSetKnowledgeResult(_Strict):
    """The selection as it now stands.

    Replaced rather than added to: the picker sends what is ticked, and a call
    that added would have no way to say that something was unticked.
    """

    knowledge_bases: list[str]


class SessionSetHarnessParams(_Strict):
    session_key: str
    harness: str | None = Field(
        None,
        description="A stored Harness name to bind. Null unbinds. Omit the key entirely to report without changing.",
    )


class SessionSetHarnessResult(_Strict):
    session_key: str
    harness: str | None = Field(None, description="The Harness now bound to this session.")


class SessionSetModeParams(_Strict):
    session_key: str
    mode: str | None = Field(None, description="The tier id to switch to. Omit it to report without changing.")
    clear: bool = Field(
        False,
        description="Drop the override and go back to the configured default. Wins over mode when both are given.",
    )


class SessionSetModeResult(_Strict):
    mode: str | None = Field(None, description="The tier now in force.")
    available_modes: list[SubagentMode] = Field(
        default_factory=list,
        alias="availableModes",
        description="Every tier this build offers, so one reply is enough to draw the control.",
    )


class SessionSetEffortParams(_Strict):
    session_key: str
    effort: str | None = Field(
        None,
        description="The reasoning effort this session's own model calls run at, one of the words in options. "
        "Omit it to report without changing.",
    )
    clear: bool = Field(
        False,
        description="Drop the session's own pick and follow the default again. Wins over effort when both are given.",
    )
    model: str | None = Field(
        None,
        description="The model to answer for when the caller has no session yet (a draft). "
        "Omit for a session's own model.",
    )


class SessionSetEffortResult(_Strict):
    session_key: str
    effort: str | None = Field(
        None,
        description="The session's own pick as this model takes it: the word where the model declares it, else "
        "the highest word it declares below it, else its lowest declared word when the pick sits below the "
        "whole ladder, which is what the next turn runs at; null only when the model declares no level, and "
        "the turn runs at default.",
    )
    default: str | None = Field(
        None,
        description="What the session runs at with no pick of its own: its mode's effort where the catalogue sets "
        "one, else agents.defaults.reasoningEffort, else null for the provider's own default. Bounded by the "
        "model the way the turn bounds it; a model declaring no level leaves it as it stands.",
    )
    options: list[str] = Field(default_factory=list, description="The words this model accepts, least first.")


# ---------------------------------------------------------------------------
# Method registry — used by tests/test_rpc_schema_match.py to walk every
# method and compare its Pydantic Params/Result models against the OpenRPC
# schema.  Keys MUST match the ``method.name`` strings in openrpc.json.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# skillhub.* methods
# ---------------------------------------------------------------------------


class SkillhubSearchParams(_Strict):
    query: str = Field("", description="Natural-language search; empty browses the hub.")
    category: str = Field("", description="Category enum, e.g. DEV / TESTING / DOC-PROC.")
    tags: str = Field("", description="Comma-separated tags, intersected.")
    min_score: float | None = Field(None, ge=0.0, le=1.0)
    page: int = Field(1, ge=1)
    limit: int = Field(24, ge=1, le=50)


class SkillhubDetailParams(_Strict):
    id: str = Field(..., description="Hub UUID or dataset skill_id.")


class SkillhubInstallParams(_Strict):
    id: str


class SkillhubRemoveParams(_Strict):
    name: str = Field(..., description="Installed skill directory name.")


# ---------------------------------------------------------------------------
# plughub.* / plug.* — the plugin market
# ---------------------------------------------------------------------------


class McpSnapshot(_Strict):
    """One server's live connection state, as `MCPConnectionManager` reports it.

    Every mutating `plug.*` call answers with this, and the gateway broadcasts the
    same shape as an `mcp.status` notification, so a client renders one state
    machine rather than two.
    """

    name: str
    transport: str = Field(..., description="stdio | sse | streamableHttp, or 'unknown'.")
    state: Literal["disconnected", "connecting", "connected", "auth_required", "error"]
    connected: bool
    tool_count: int
    error: str | None = None
    enabled: bool
    auth_url: str | None = Field(
        None,
        description=(
            "The authorization URL this server is parked on, when it is. Carried on the pull "
            "because the `oauth.pending` notification that also carries it is dropped when no "
            "client is attached, which is every connect started at assembly time."
        ),
    )
    auth: Literal["none", "apikey", "oauth"] | None = Field(
        default=None, description="How the server authenticates (ext.list rows only)."
    )
    credentialed: bool | None = Field(
        default=None, description="Whether it holds the credential that mode needs (ext.list rows only)."
    )


class PlughubCatalogItem(_Strict):
    """The card-sized projection of a catalogue entry."""

    id: str
    version: str = ""
    name: str
    summary: str
    category: str
    verified: bool
    publisher: str
    risk_tier: int
    auth_mode: Literal["none", "apikey", "oauth"]
    transport: str | None = Field(default=None, description="None when the entry contributes no MCP server.")
    tool_preview_count: int
    skill_count: int
    kinds: list[str] = Field(..., description="Which contribution kinds the entry carries: mcp, skill, python.")
    installed: bool


class PlughubSearchParams(_Strict):
    q: str = ""
    category: str = ""


class PlughubSearchResult(_Strict):
    items: list[PlughubCatalogItem]
    categories: list[str]


class PlughubDetailParams(_Strict):
    id: str


class PlughubDetailResult(_Strict):
    # The raw catalogue entry, whose shape the catalogue owns (contributes[],
    # auth.fields[], tools_preview[], i18n name/summary objects). Typing it here
    # would put a second, weaker definition of the catalogue format in the
    # contract, and the first client to trust it over catalog.json would be wrong.
    item: dict[str, Any]
    installed: bool


class PlugInstallParams(_Strict):
    id: str
    form: dict[str, str] = Field(default_factory=dict, description="Values for the entry's auth.fields, by key.")


class PlugLedger(_Strict):
    """What the install actually landed, which is what uninstall replays."""

    catalog_id: str
    pieces: list[dict[str, Any]] = Field(
        ..., description="One entry per landed piece: {kind: 'mcp', server} or {kind: 'skill', name, skillhub_id}."
    )


class PlugInstallResult(_Strict):
    installed: bool = Field(..., description="False while an auth flow is still open; see `pending`.")
    pending: bool = Field(
        ..., description="True when the browser round-trip has not settled inside the connect window."
    )
    ledger: PlugLedger
    mcp: McpSnapshot | None = Field(default=None, description="None when no agent loop is running.")


class PlugRemoveParams(_Strict):
    name: str


class PlugRemoveResult(_Strict):
    removed: bool
    origin: Literal["market", "manual"] = Field(
        ..., description="'market' when a ledger drove the removal, 'manual' for a hand-written server."
    )


class PlugToggleParams(_Strict):
    name: str
    enabled: bool


class PlugToggleResult(_Strict):
    name: str
    enabled: bool
    mcp: McpSnapshot | None = None


class PlugAuthParams(_Strict):
    name: str


class PlugAuthResult(_Strict):
    name: str
    mcp: McpSnapshot | None = None


class PlugRetryParams(_Strict):
    name: str


class PlugRetryResult(_Strict):
    name: str
    mcp: McpSnapshot | None = None


class PlugRevokeParams(_Strict):
    name: str


class PlugRevokeResult(_Strict):
    name: str
    mcp: McpSnapshot | None = None


class PlugConfigureParams(_Strict):
    name: str
    form: dict[str, str] = Field(
        default_factory=dict, description="The catalog form's credential fields; an empty value clears one."
    )


class PlugConfigureResult(_Strict):
    name: str
    mcp: McpSnapshot | None = None


# ---------------------------------------------------------------------------
# agent_plugins.* -- Agent Plugin packages (Agent Plugins 1.0)
# ---------------------------------------------------------------------------


class AgentPluginServerRow(_Strict):
    name: str = Field(..., description="Composed server name, '<package>__<server>'.")
    state: str = Field(
        ...,
        description="The connection manager's state, or 'off' when the running process does not run this server.",
    )
    error: str | None = None


class AgentPluginMcpRow(_Strict):
    servers: list[AgentPluginServerRow]
    allowed: bool = Field(..., description="Named in agentPlugins.mcpPackages.")
    live: bool = Field(
        ...,
        description="The running process started this package's servers. Differs from allowed until the next start.",
    )
    problems: list[str]


class AgentPluginRow(_Strict):
    name: str
    version: str
    description: str
    source: str = Field(..., description="The package root on the host's disk.")
    notes: list[str]
    skills: list[str] = Field(..., description="The usable skills the package holds.")
    skills_imported: bool = Field(..., description="A verified import of this package stands in the workspace.")
    problems: list[str] = Field(..., description="Skills the package holds that cannot be used, with the reason.")
    mcp: AgentPluginMcpRow


class AgentPluginProblem(_Strict):
    path: str
    reason: str


class AgentPluginsListParams(_Strict):
    pass


class AgentPluginsListResult(_Strict):
    packages: list[AgentPluginRow]
    problems: list[AgentPluginProblem] = Field(..., description="Configured paths that hold no usable package.")


class AgentPluginsSetMcpParams(_Strict):
    name: str
    enabled: bool


class AgentPluginsSetMcpResult(_Strict):
    name: str
    enabled: bool
    changed: bool = Field(..., description="False when the package was already in the asked state.")


# ---------------------------------------------------------------------------
# skillhub.* results (the params models are above)
# ---------------------------------------------------------------------------


class SkillhubItem(_Strict):
    id: str
    skill_id: str
    name: str
    description: str
    source: str
    source_url: str
    category: str
    quality_score: float
    install_count: int
    github_star: int
    license: str
    tags: list[str]
    installed: bool
    installed_name: str = Field(..., description="The local directory name when installed, else empty.")


class SkillhubSearchResult(_Strict):
    items: list[SkillhubItem]
    total: int
    page: int
    limit: int
    base_url: str


class SkillhubSubscores(_Strict):
    utility: int
    robustness: int
    safety: int
    flags: list[str]


class SkillhubDetailResult(SkillhubItem):
    files: list[str]
    skill_md: str
    body_tokens: int
    subscores: SkillhubSubscores


class SkillhubInstallResult(_Strict):
    name: str
    path: str
    files: list[str]
    skipped: list[str] = Field(..., description="Members the suffix/size policy refused, so the gap is visible.")
    replaced: bool
    size_bytes: int
    install_count: int


class SkillhubRemoveResult(_Strict):
    removed: bool
    name: str


# ---------------------------------------------------------------------------
# The session init bundle.
#
# ``session.create`` / ``session.resume`` / ``session.compress`` all hand back
# the same three pieces: the id, the banner ``info``, and the transcript. The
# models live here rather than beside the session methods above because
# ``compress`` returns them too, and one definition is what makes a client able
# to redraw from any of the three.
# ---------------------------------------------------------------------------


class SessionUsage(_Strict):
    """``info.usage`` — the boot baseline, refreshed by each turn's completion.

    Distinct from :class:`TurnUsage`, which is the per-turn event payload:
    this one carries the context-window fill a banner draws, and its counters
    are named for the session rather than for one LLM call.
    """

    input: int
    output: int
    cost_usd: float
    calls: int
    context_max: int
    context_used: int
    context_percent: int
    context_estimated: bool | None = Field(
        default=None,
        description="True when context_used is a tiktoken estimate of a resumed transcript, not a measurement.",
    )
    context_parts: dict[str, int] | None = Field(
        default=None,
        description=(
            "The window divided: tokens by part, keyed system / reasoning / tools / "
            "tool_calls / conversation / files / memory / skills, as the last measured turn "
            "recorded them. The tools key is the tool prompt, the schemas sent beside the "
            "messages, and the card groups it with tool_calls under a Tools total whose value "
            "is their sum. The reasoning is the model's own thinking, cut out of the "
            "conversation. Absent when that turn measured none, or the conversation predates "
            "the record."
        ),
    )


class SessionInitInfo(_Strict):
    """The banner bundle: which model, which tools and skills, how full."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    model: str
    model_id: str
    provider: str
    context_window: int
    lazy: bool = Field(..., description="True when no agent loop was running, so tools/skills are empty.")
    skills: dict[str, list[str]] = Field(..., description="Skill names grouped by source.")
    tools: dict[str, list[str]] = Field(..., description="Tool names in a single 'builtin' bucket.")
    usage: SessionUsage
    version: str
    cwd: str
    #: Ids of the knowledge bases this session's turns may search, as it was
    #: left. Beside ``cwd`` and for the same reason: a reader reopening a
    #: session has to see what it is pointed at, or the picker draws it
    #: as pointed at nothing.
    knowledge_bases: list[str] = Field(default_factory=list)
    mcp_servers: list[JsonValue]
    harness: str | None = Field(default=None, description="The Harness this session is bound to, if any.")
    update_available: bool | None = None
    update_command: str | None = Field(default=None, description="The command that would install the newer release.")
    config_notices: list[str] | None = Field(
        default=None,
        description=(
            "What a config migration changed on the user's behalf during this boot. "
            "Drained, so only the first session of a launch carries them."
        ),
    )
    endpoint: str | None = Field(
        default=None,
        description="Which of a multi-endpoint provider's endpoints this session is on; null for single-endpoint ones.",
    )
    title: str | None = Field(
        default=None,
        description=(
            "The resumed session's name, when it has one. Absent on a fresh session, which has "
            "nothing to name yet. Carried on the bundle rather than fetched separately because a "
            "client resuming a session is already being told what it is resuming."
        ),
    )
    running: bool = Field(default=False, description="A turn is in flight on this session right now.")
    reasoning_effort: str | None = Field(
        default=None,
        description=(
            "The reasoning effort this session's own model calls run at: its own pick, else its mode's, else "
            "agents.defaults.reasoningEffort, then bounded by the model, which is what the next turn sends; null "
            "when no place names a word and the provider's own default stands. A word the model declares runs as "
            "named; one it does not runs at the highest word it declares below it, or at its lowest declared word "
            "when the word sits below the whole ladder; a model declaring no level leaves the word as it stands."
        ),
    )
    read_only: bool | None = Field(
        default=None,
        description="True for an Imported Session, which nothing can change; absent on every other session.",
    )
    running_ms: int | None = Field(
        default=None,
        description=(
            "How long the turn in flight has been running, in milliseconds, measured on the server; "
            "null when nothing is running or the question carries no readable stamp. The elapsed "
            "rather than the stamp it was measured from: that stamp is a server wall clock, and a "
            "client in another timezone reading it against its own clock gets the offset between "
            "the two back as the turn's age."
        ),
    )


class TranscriptTurnEnded(_Strict):
    """Why a turn's transcript stops where it does."""

    status: str = Field(..., description="'cancelled' (a person stopped it) or 'failed'.")
    reason: str | None = None
    full_detail: str | None = Field(
        None,
        description=(
            "The failure's long account beside the bounded reason, for a reader who expands the row: "
            "the runner's own text, credentials scrubbed, capped at 8000 characters. Absent when the "
            "bounded text already is the whole account."
        ),
    )


class TranscriptNotice(_Strict):
    """Marks an assistant entry the runtime wrote rather than the model."""

    kind: str = Field(..., description="Which runtime decision this reports; `action_blocked` today.")
    detail: str | None = None


class TranscriptDelegated(_Strict):
    """Which delegated run re-entered the session at this entry.

    The same identity ``subagent.delivered`` carries, so a replayed transcript
    and a live stream draw the same row from the same fields.
    """

    kind: Literal["spawn", "dag", "unprompted"]
    label: str
    agent: str | None = Field(
        default=None,
        description=(
            "The agent that sent it. Set on an unprompted report, which answers no call, so no "
            "spawn call or task row exists to read the sender off."
        ),
    )
    status: Literal["ok", "error", "exception", "notice", "cancelled", "report"]
    run_id: str | None = Field(default=None, description="Set for kind=dag, so a client can open the run.")
    node_id: str | None = Field(
        default=None,
        description="Set for a dag node's own message, so a client can place it against that row.",
    )
    output: str | None = Field(
        default=None,
        description=(
            "What a dag node itself returned on the attempt its report is about -- its error, "
            "when it raised -- carried for the reader beside the report the model was given. "
            "Set only on a node's own report, and present even when empty: an empty string is "
            "a node that said nothing, an absent one a report about no attempt (a stall notice) "
            "or a server that never sent it."
        ),
    )
    output_truncated: bool | None = Field(
        default=None,
        description=(
            "Whether output is limited to the first 20,000 characters. "
            "Separate from the node's text; absent on older records and reports without output."
        ),
    )


class TranscriptFileRemoval(_Strict):
    """One file a stored tool call made vanish, on its role='tool' entry.

    The line count and not the body: the text of a removed file is what the live
    event carries, while a reloaded page needs to know the file went and how big
    the hole is. Nothing else in a stored transcript records a deletion.
    """

    path: str
    del_: int = Field(..., alias="del", description="Lines the file held when it went; 0 when unknown.")


class TranscriptMessage(_Strict):
    """One stored message in wire form: ``content`` renamed to ``text``."""

    role: str
    text: str | None = None
    context: JsonValue = None
    name: str | None = None
    tool_call_id: str | None = None
    dag_run_id: str | None = Field(
        default=None,
        description=(
            "The run a run_subagent_dag call started, so a resumed transcript can fetch its graph "
            "through dag.get. Absent on every other tool, and on a graph that was rejected before "
            "it ran."
        ),
    )
    spawn_task_id: str | None = Field(
        default=None,
        description=(
            "The task id a spawn call's result names, so a resumed transcript can find the run's "
            "record through subagent.list. Absent on every other tool, and on a spawn that was "
            "refused before it ran."
        ),
    )
    timestamp: str | None = None
    reasoning_content: str | None = None
    reasoning_ms: int | None = Field(
        default=None,
        description=(
            "How long the thought on this assistant entry took, measured server-side from the "
            "first reasoning delta to the first answer token or tool call. Absent means unknown "
            "(an unstreamed call, or a session written before it was recorded) -- render the bare "
            "header, never a zero."
        ),
    )
    tool_calls: list[TranscriptToolCall] | None = None
    duration_ms: int | None = Field(
        default=None,
        description=(
            "How long the call this role='tool' entry answers ran, dispatch to result. "
            "Absent means unknown, same rule as reasoning_ms."
        ),
    )
    diff: str | None = Field(
        default=None,
        description="A file tool's unified diff of the change it made, on its role='tool' entry.",
    )
    file_removed: list[TranscriptFileRemoval] | None = Field(
        default=None,
        description="The files that call made vanish, on its role='tool' entry. Absent when it removed none.",
    )
    file_written: list[FileWritten] | None = Field(
        default=None,
        description=(
            "The files a stored command left behind, on its role='tool' entry. The same shape "
            "the live event carried: a size and a line count are what a reloaded page needs, so "
            "unlike a removal there is nothing to reduce."
        ),
    )
    turn_ended: TranscriptTurnEnded | None = Field(
        default=None,
        description="Present on the closing entry of a turn that was cancelled or died: why the transcript stops.",
    )
    notice: TranscriptNotice | None = Field(
        default=None,
        description=(
            "Present on an assistant entry the runtime wrote. The model reads `text`, "
            "but a reader must not: render the notice, or a reload attributes runtime "
            "prose to the model that a live view showed as its own row."
        ),
    )
    origin: str | None = Field(
        default=None,
        description=(
            "Present on the user entry of a turn the runtime opened, naming what opened "
            "it (`subagent`, `cron`, `sentinel`, `heartbeat`). Absent means a person "
            "typed it. Same rule as `notice`, one role over: the model reads `text`, a "
            "reader must not -- a sub-agent's announce carries an untrusted fence, an "
            "instance handle and an instruction not to repeat either to the user, and a "
            "cron reminder carries how to word the reply."
        ),
    )
    delegated: TranscriptDelegated | None = Field(
        default=None,
        description=(
            "Present on a USER entry the runtime wrote: a delegated run's result "
            "re-entering the session. Same rule as `notice` and for the same "
            "reason -- the model reads `text`, a reader must not. Render the delivery "
            "row a live client draws from `subagent.delivered`, and take the readable "
            "body from inside the untrusted fence in `text`, or from `delegated.output` "
            "where a node's report carries it; drawing `text` as prose "
            "attributes to the user a question they never asked, fence markers "
            "included. `origin` names who opened the turn; this says which run came back."
        ),
    )
    mid_turn: bool | None = Field(
        default=None,
        description=(
            "Set on a user entry merged into a turn already running, not the prompt that "
            "opened one. A reader draws it INSIDE the turn: no new turn number, no fold "
            "closed over the narration above it, and the text before it is still that "
            "turn's narration rather than its answer."
        ),
    )
    silent: bool | None = Field(
        default=None,
        description=(
            "Set on an assistant entry whose text, the model's last word in its turn, is its silence "
            "marker (from a turn the runtime opened, possibly with a note around it), not an "
            "answer. A reader draws one muted line and never treats `text` as the answer. A turn "
            "the message tool had already answered can still carry it: that reply reached the "
            "reader, and a reload draws the muted line after it. Distinct from `notice`, which "
            "marks a row the runtime wrote; this row is the model's own."
        ),
    )
    replied_via_tool: bool | None = Field(
        default=None,
        description=(
            "Set on one assistant entry of a turn whose reader got its reply from a tool: a same-target "
            "message-tool send that went out (a cross-target send is queued for another surface and does not set "
            "it) or a file delivery. A send that failed does not set it. The entry "
            "is the turn's last assistant entry with text or tool calls, not counting a notice the runtime files "
            "after the turn: the `silent` marker's entry when the turn ends on one, and otherwise, when its last "
            "reply had no text, the last entry that made a tool call, which need not be the call that sent the "
            "message. Such a turn answered whatever it ends on, and is not a Silent Turn."
        ),
    )


class SessionCloseParams(_Strict):
    session_id: str | None = Field(default=None, description="Absent or unknown is a no-op.")


class SessionCloseResult(_Strict):
    ok: bool


class SessionBranchParams(_Strict):
    session_id: str | None = None
    name: str | None = Field(default=None, description="Title for the child session.")


class SessionBranchResult(_Strict):
    """``session_id`` is null when the source was unknown or empty, which the
    caller treats as a no-op rather than an error."""

    session_id: str | None = None
    title: str | None = None
    message_count: int | None = None


class SessionCompressSummary(_Strict):
    headline: str
    noop: bool = Field(..., description="True when nothing moved, including when the context engine owns compaction.")
    note: str | None = None
    token_line: str | None = None


class SessionCompressParams(_Strict):
    session_id: str
    focus_topic: str | None = None


class SessionCompressResult(_Strict):
    """The three redraw fields ride along only when something was archived: a
    caller that just dropped half the transcript is looking at messages that no
    longer exist."""

    before_messages: int
    after_messages: int
    before_tokens: int
    after_tokens: int
    removed: int
    summary: SessionCompressSummary
    info: SessionInitInfo | None = None
    messages: list[TranscriptMessage] | None = None
    usage: SessionUsage | None = None


class SessionStatusParams(_Strict):
    session_id: str | None = None


class SessionStatusResult(_Strict):
    output: str = Field(..., description="Rich-rendered `raven status` output with ANSI SGR sequences.")


# ---------------------------------------------------------------------------
# The console surface: ext.list / cron.* / settings.* / channels.status / fs.*
# ---------------------------------------------------------------------------


class ExtSkillRow(_Strict):
    name: str
    description: str
    source: str
    always: bool
    hub: bool = Field(..., description="Installed from the skill hub, so skillhub.remove can uninstall it.")
    hub_id: str
    blocked: bool = Field(
        ...,
        description=(
            "On skillForge.blocklist, so retrieval and injection skip it. The row is still listed here "
            "because this is the surface a person turns it back on from."
        ),
    )


class ExtPluginRow(_Strict):
    id: str
    display_name: str
    version: str
    enabled: bool
    bundled: bool


class ToolSetupNeed(_Strict):
    setting: str = Field(..., description="Dotted config key that unlocks the tool.")
    env: str | None = Field(default=None, description="Environment variable accepted instead.")


class ExtToolRow(_Strict):
    name: str
    description: str
    enabled: bool
    mcp_server: str | None = Field(default=None, description="Owning MCP server, or null for a built-in tool.")
    needs: ToolSetupNeed | None = Field(
        default=None,
        description=(
            "Set when the tool exists but is withheld for want of a key. The model cannot call it; "
            "the row is here so the page can offer the field instead of the tool simply being absent."
        ),
    )
    builtin: bool | None = Field(
        default=None,
        description=(
            "True for a tool whose off switch the loop would not honour: the two tool-search "
            "meta-tools, and the MCP resource and prompt meta-tools the loop registers and "
            "withdraws on its own. Not the schema-hidden set: hidden from the schema and withheld "
            "from the model are different mechanisms, and the DAG controls answer to the switch."
        ),
    )


class ExtListParams(_Strict):
    pass


class ExtListResult(_Strict):
    skills: list[ExtSkillRow]
    plugins: list[ExtPluginRow]
    tools: list[ExtToolRow]
    mcp: list[McpSnapshot] = Field(
        ...,
        description="Live connections, plus configured servers not yet connected, reported as disconnected.",
    )


class CronJobInfo(_Strict):
    id: str
    name: str
    enabled: bool
    kind: Literal["at", "every", "cron"]
    expr: str | None = None
    every_ms: int | None = None
    at_ms: int | None = None
    tz: str | None = None
    message: str
    next_run_at_ms: int | None = None
    last_run_at_ms: int | None = None
    last_status: Literal["ok", "error", "skipped"] | None = None
    last_error: str | None = None


class CronListParams(_Strict):
    pass


class CronListResult(_Strict):
    jobs: list[CronJobInfo] = Field(..., description="Disabled jobs included.")


class CronSaveParams(_Strict):
    """One shape for all three schedule kinds; which optional field is required
    follows from ``kind``."""

    kind: Literal["at", "every", "cron"]
    name: str
    message: str
    expr: str | None = None
    every_seconds: int | None = None
    at_iso: str | None = None
    tz: str | None = None
    id: str | None = Field(
        default=None,
        description="Editing an existing job: the id is kept so its run history does not orphan.",
    )


class CronSaveResult(_Strict):
    job: CronJobInfo
    outcome: Literal["created", "updated", "skipped"] = Field(
        description=(
            "How the request landed: 'created' stored a new job, 'updated' edited the returned "
            "existing job in place, 'skipped' wrote nothing and returned the matching existing "
            "job (identical message, fire still ahead); the returned job's stored schedule stays "
            "in effect."
        ),
    )


class CronDeleteParams(_Strict):
    id: str


class CronDeleteResult(_Strict):
    deleted: bool


class CronSetEnabledParams(_Strict):
    id: str
    enabled: bool


class CronSetEnabledResult(_Strict):
    enabled: bool


class CronRunNowParams(_Strict):
    id: str


class CronRunNowResult(_Strict):
    ok: bool


class CronRun(_Strict):
    at_ms: int | None = None
    ok: bool
    preview: str


class CronRunsParams(_Strict):
    id: str


class CronRunsResult(_Strict):
    runs: list[CronRun] = Field(..., description="Newest first, capped at 50.")
    session_id: str = Field(..., description="The cron:<id> session the history is derived from.")


class SettingsGetParams(_Strict):
    pass


class PictureSearchStatus(_Strict):
    """What the Settings page shows about the deck engine's picture search."""

    vendor: str = Field(
        ...,
        description=(
            "The picture vendor the deck engine would use now, or an empty string when none resolves. "
            "Answered from effective credentials -- the config file, the vendor's environment variable, "
            "and the deck lane's own .env -- so it agrees with what ppt_image_search would do."
        ),
    )
    ready: bool
    fallback: bool = Field(
        ...,
        description=(
            "True when the deck could not use the selected search vendor and a keyed fallback vendor "
            "answers instead, so the page can say deck generation will fall back to it. A deck pinned "
            "to its own vendor is not a fallback."
        ),
    )
    reason: Literal["ok", "fallback_no_key", "no_surface", "not_ready"] = Field(
        default="not_ready",
        description=(
            "Why `vendor` is the picture vendor: `ok` when the deck searches on the vendor it is "
            "configured to use (the selected search vendor, or the deck's own pin), `fallback_no_key` "
            "when the selected vendor has a picture surface but no key the deck can use (an "
            "environment-only host key does not reach the deck lane), `no_surface` when the selected "
            "vendor has no picture surface for decks, `not_ready` when no vendor resolves. Absent on "
            "gateways older than this field, hence the default."
        ),
    )


class SettingsGetResult(_Strict):
    settings: dict[str, JsonValue] = Field(..., description="Raw config.json with secret-looking values masked.")
    config_path: str
    raven_version: str
    skill_hub_on: bool = Field(
        ...,
        description=(
            "Whether conversational Skill Hub retrieval is on, read the way the runtime reads the config: "
            "enabled=false turns it off, and the default is on."
        ),
    )
    project_skills_on: bool = Field(
        default=True,
        description=(
            "Whether project-scoped .agents/skills discovery is on, read the way the runtime reads the config: "
            "enabled=false turns it off, and the default is on."
        ),
    )
    picture_search: PictureSearchStatus = Field(
        ...,
        description=(
            "The deck engine's picture search as the runtime would resolve it now: the vendor it would "
            "use and whether a key resolves, environment and product-folder credentials included."
        ),
    )


class SettingsSetParams(_Strict):
    key: str = Field(..., description="Dotted path; only whitelisted keys are writable through this method.")
    value: JsonValue


class SettingsSetResult(_Strict):
    applied: bool
    previous: JsonValue
    warning: str | None = None


class ApiUsageTotals(_Strict):
    calls: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cost_usd: float | None = None
    input_missing_calls: int = 0
    output_missing_calls: int = 0
    cost_missing_calls: int
    cache_read_missing_calls: int
    cache_write_missing_calls: int
    legacy_cost_calls: int


class ApiUsageModel(ApiUsageTotals):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    model: str


class LlmUsage(_Strict):
    total: ApiUsageTotals
    models: list[ApiUsageModel] = Field(..., description="Most expensive first.")


class ToolUsageCount(_Strict):
    name: str
    count: int


class ToolUsage(_Strict):
    total: int
    counts: list[ToolUsageCount] = Field(..., description="Most called first.")


class SettingsUsageParams(_Strict):
    session_key: str | None = None
    days: int | None = Field(default=None, description="Window to scan; 30 by default, capped at 90.")
    from_: str | None = Field(
        default=None, alias="from", description="First day (YYYY-MM-DD), inclusive; clamped to 90 days back."
    )
    to: str | None = Field(default=None, description="Last day (YYYY-MM-DD), inclusive; today when absent.")


class DailyUsage(ApiUsageTotals):
    date: str


class SettingsUsageResult(_Strict):
    session_key: str | None = None
    sessions: list[str] = Field(default_factory=list)
    session_titles: dict[str, str] = Field(default_factory=dict)
    days: int
    from_: str = Field(alias="from")
    to: str
    daily: list[DailyUsage] = Field(..., description="One entry per day of the range, zeros for days without a file.")
    llm: LlmUsage
    tools: ToolUsage


class EverosSection(_Strict):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    model: str = Field(..., description="Empty when nothing is pinned for this role.")
    provider: str = Field(..., description="The vendor serving `model`. Empty when nothing is pinned.")
    api_key_set: bool = Field(
        ...,
        description=(
            "Whether that provider has a usable credential -- the same question the memory "
            "gate answers, so the card and the gate cannot disagree. No key ever goes on the wire."
        ),
    )
    env_managed: bool = Field(
        default=False,
        description=(
            "The endpoint came from exported EVEROS_<ROLE>__* variables, which outrank raven. "
            "The slot is read-only: raven cannot edit a shell."
        ),
    )
    follows_main: bool = Field(
        default=False,
        description=(
            "Nothing is pinned and the role runs on the main chat model, which it follows when that "
            "changes. Only the memory LLM does this."
        ),
    )


class SettingsEverosParams(_Strict):
    pass


class SettingsEverosResult(_Strict):
    sections: dict[str, EverosSection]
    config_path: str
    owned: bool = Field(
        default=True,
        description=(
            "Whether raven manages this EverOS root. False makes the role slots read-only: "
            "raven neither writes that install's config nor starts or stops its server."
        ),
    )
    supports: dict[str, list[str]] = Field(
        default_factory=dict,
        description=(
            "Which roles each vendor can serve, so a slot does not offer a provider that "
            "cannot do the job. Keyed by provider name."
        ),
    )
    required: list[str] = Field(
        default_factory=list,
        description=(
            "Roles that cannot be cleared, so the page knows which slots get a clear "
            "control. Sent rather than mirrored: a mirrored copy drew one on a slot whose "
            "clear the write refuses."
        ),
    )
    available: bool = Field(
        description="Whether this install has an EverOS to configure at all. False leaves sections empty and note set.",
    )
    note: str | None = Field(
        default=None,
        description=(
            "Why this page has nothing to show, when that is not a failure: the memory "
            "plugin is not installed, or it is installed but is not what memory.backend "
            "names. Null when the store was actually consulted."
        ),
    )
    reason: str | None = Field(
        default=None,
        description=(
            "Why available is false, when the page should draw none of the role slots: "
            "'other_backend' means memory.backend names a backend that does not read "
            "EverOS's roles. Absent when the plugin is merely not installed, which keeps "
            "the slots drawn with their not-installed note."
        ),
    )


class SettingsEverosCloudParams(_Strict):
    pass


class SettingsEverosCloudResult(_Strict):
    available: bool = Field(description="Whether the everos-cloud-memory distribution is installed.")
    selected: bool = Field(description="Whether memory.backend names everos-cloud; the card is drawn only then.")
    api_key_set: bool = Field(description="Whether a key resolves, from the file or the environment.")
    key_source: str | None = Field(default=None, description="'file' or 'env' when a key resolves; null otherwise.")
    base_url: str = Field(default="", description="The cloud address in force: the slice's base_url or the default.")
    status: str | None = Field(
        default=None,
        description="The health probe's verdict when selected: 'ok', 'degraded' or 'missing'; null when not probed.",
    )
    hint: str | None = Field(default=None, description="What a person should look at, in the backend's own words.")


class SettingsEverosSetParams(_Strict):
    section: str = Field(description="Which EverOS role: llm, embedding, rerank or multimodal.")
    model: str | None = Field(default=None, description="Model id, as the provider names it.")
    provider: str | None = Field(
        default=None,
        description=(
            "Which configured provider serves `model`. Its address and key are what the "
            "call goes out on, resolved at spawn time rather than copied -- so rotating "
            "a key is one edit in the provider and every role serving on it follows."
        ),
    )
    protocol: str | None = Field(
        default=None,
        description=(
            "Rerank only, and only for a self-hosted endpoint: which request shape EverOS "
            "must post (`deepinfra` / `vllm` / `dashscope`). A curated vendor's shape comes "
            "from the vendor table and this is ignored; somebody's own server is the one "
            "case nothing but the operator can answer."
        ),
    )
    clear: bool | None = Field(default=None, description="Drop the role; refused for llm and embedding.")


class SettingsEverosSetResult(_Strict):
    applied: bool
    warning: str | None = None


class ChannelField(_Strict):
    key: str
    label: str
    required: bool
    secret: bool
    set: bool = Field(..., description="Whether a value is stored; the value itself never rides the wire.")


class ChannelStatusRow(_Strict):
    name: str
    enabled: bool
    configured: bool
    missing: list[str] = Field(..., description="Required fields still empty.")
    fields: list[ChannelField] = Field(
        default_factory=list,
        description="Every field the channel takes, so a client can render its configure form.",
    )
    running: bool | None = Field(
        default=None,
        description="Whether the adapter is up, read from the live gateway. Null when no gateway answered.",
    )
    connected: bool | None = Field(
        default=None,
        description=(
            "Whether the account is paired. Only the QR-login channels report this; null means the "
            "channel does not report a pairing and must not be drawn as disconnected."
        ),
    )
    qr_login: bool | None = Field(
        default=None,
        description="Whether this channel signs in by scanning a code.",
    )
    error: str | None = Field(
        default=None,
        description=(
            "Why this channel's field read failed, when it did. A row that cannot describe itself is "
            "marked here and reads as unconfigured, rather than drawn as a channel needing nothing."
        ),
    )
    cannot_start: bool = Field(
        default=False,
        description=(
            "Whether an enabled channel cannot start because its dependency is missing. The probe "
            "builds it the way the gateway does, so false covers both a channel that can start and "
            "one whose build failed for a reason other than a missing dependency."
        ),
    )
    cannot_start_reason: str | None = Field(
        default=None,
        description="Why it cannot start, when it cannot, with the remedy in the probe's own words.",
    )


class ChannelsStatusParams(_Strict):
    pass


class ChannelsStatusResult(_Strict):
    channels: list[ChannelStatusRow]
    gateway_running: bool


class ChannelsQrParams(_Strict):
    name: str


class ChannelsQrResult(_Strict):
    qr: str | None = Field(default=None, description="The scan code as a PNG data URI, or null when there is none.")
    qr_text: str | None = Field(
        default=None,
        description="The raw scan payload, sent only when the server could not rasterise it.",
    )
    connected: bool = Field(..., description="Whether the account is paired; true ends the client's polling.")
    running: bool


class ChannelsConfigureParams(_Strict):
    name: str
    fields: dict[str, JsonValue] = Field(
        default_factory=dict, description="Field-path -> value patch; blank strings are skipped, never written."
    )
    enabled: bool | None = Field(
        default=None,
        description="Connect or disconnect the channel; omitted leaves its current state alone.",
    )


class ChannelsConfigureResult(_Strict):
    applied: bool
    outcome: str | None = Field(
        default=None,
        description=(
            "What the gateway did with the switch: started | already | stopped | absent | disabled | "
            "deny_all | missing_dep | bad_config | unknown | no_manager, or 'unreachable' when no gateway "
            "answered. Null when the write carried no switch."
        ),
    )
    detail: str | None = Field(
        default=None,
        description="What to do about an outcome that is not a start, when there is something to say.",
    )


class FsEntry(_Strict):
    name: str
    dir: bool
    size: int = Field(..., description="Zero for a directory.")


class FsListParams(_Strict):
    path: str | None = Field(default=None, description="Root-relative; the root when omitted.")
    session: str | None = Field(
        default=None,
        description="Session key whose working directory roots the listing; the policy default when omitted.",
    )


class FsListResult(_Strict):
    root: str = Field(..., description="Absolute working directory the listing is rooted at.")
    path: str
    entries: list[FsEntry] = Field(..., description="Directories first, dotfiles omitted, capped at 500.")


class FsDirsParams(_Strict):
    path: str | None = Field(
        default=None,
        description="Absolute directory to list the subdirectories of; the user's home directory when omitted.",
    )


class FsDirEntry(_Strict):
    name: str
    path: str = Field(..., description="Absolute.")
    ok: bool = Field(
        ...,
        description="True when a session may be pinned here; false inside the agent's own data (see raven.agent.workdir).",
    )


class FsDirsResult(_Strict):
    path: str = Field(..., description="The directory listed, resolved.")
    parent: str | None = Field(..., description="One level up; null at the filesystem root.")
    home: str = Field(..., description="The user's home directory, where the browser starts.")
    ok: bool = Field(..., description="Whether the listed directory itself may be a session's working directory.")
    roots: list[FsDirEntry] = Field(
        default_factory=list,
        description=(
            "The filesystem roots, listed only while the directory listed is one: a root has no parent, "
            "so on a host with several (Windows drives) they are reachable no other way. Every drive is "
            "listed, the one the browser stands on included, each judged as a folder row is."
        ),
    )
    entries: list[FsDirEntry] = Field(
        ..., description="Subdirectories only, dotfiles omitted, sorted by name; at most the first 500 found."
    )


class FsPickDirParams(_Strict):
    pass


class FsPickDirResult(_Strict):
    path: str | None = Field(
        None, description="The folder chosen, absolute and resolved; absent when the dialog was dismissed."
    )
    ok: bool = Field(
        ...,
        description="Whether a session may be pinned to the chosen folder (see raven.agent.workdir); false with no path.",
    )


class FsReadParams(_Strict):
    path: str
    max_bytes: int | None = None
    session: str | None = None


class FsReadResult(_Strict):
    content: str = Field(..., description="Decoded as UTF-8 with replacement, so binary never fails the call.")
    truncated: bool
    size: int = Field(..., description="Size on disk, which exceeds len(content) when truncated.")


class FsUploadParams(_Strict):
    name: str
    content_b64: str
    session: str | None = Field(
        None, description="An existing session key, or a channel prefix such as tui: for a draft."
    )
    workdir: str | None = Field(
        None, description="A draft's selected working directory, used only to avoid attachment name collisions."
    )


class FsUploadResult(_Strict):
    path: str = Field(
        ...,
        description=(
            "The file relative to agent home (uploads/<name>). turn.send looks for a relative path under the "
            "session's own working directory first, so a same-named file there answers for it; uploads "
            "never return bytes."
        ),
    )
    abs_path: str = Field(
        ...,
        description=(
            "The file the upload wrote, and the path to hand turn.send: it names the upload whatever the "
            "session's own directory holds."
        ),
    )
    size: int


class DeckTemplatesListParams(_Strict):
    covers: bool = Field(True, description="False lists the names alone, without rendering a cover for each.")


class DeckTemplateRow(_Strict):
    name: str = Field(..., description="The template's stem, which deck.templates.pick takes.")
    label: str = Field(..., description="The stem as words, for the picker's caption.")
    size: int
    cover: str | None = Field(
        None, description="The first page as a JPEG data URL, or null where this host cannot render one."
    )


class DeckTemplatesListResult(_Strict):
    templates: list[DeckTemplateRow]
    available: bool = Field(
        ..., description="False when the deck engine is not installed here; the picker then stays hidden."
    )
    pending: bool = Field(
        False, description="True while a cover is still being drawn in the background; ask again for it."
    )


class DeckTemplatesPagesParams(_Strict):
    name: str = Field(..., description="A row's name from deck.templates.list.")


class DeckTemplatesPagesResult(_Strict):
    pages: list[str] = Field(
        ..., description="Every page as a JPEG data URL, in order; empty where this host cannot render."
    )


class DeckTemplatesPickParams(_Strict):
    name: str = Field(..., description="A row's name from deck.templates.list.")
    session: str | None = Field(
        None, description="An existing session key, or a channel prefix such as tui: for a draft."
    )
    workdir: str | None = Field(
        None, description="A draft's selected working directory, used only to avoid attachment name collisions."
    )


class FsRevealParams(_Strict):
    path: str | None = Field(
        None, description="Absolute, or relative to the session's working directory. Give this or `place`."
    )
    place: Literal["config", "workspace"] | None = Field(
        None,
        description=(
            "One of raven's own locations, resolved by the gateway rather than sent: the config file"
            " (shown selected) or agent home (opened). Give this or `path`."
        ),
    )
    session: str | None = None


class FsRevealResult(_Strict):
    ok: Literal[True]


class DeliverablesListParams(_Strict):
    session_key: str = Field(..., description="Full session_key. An empty or unknown key answers with an empty list.")


class DeliverableEntry(_Strict):
    path: str
    name: str
    title: str | None = Field(None, description="What the agent called the file; empty when it named none.")
    description: str | None = None
    size: int
    media_type: str
    download_path: str = Field(..., description="Token URL on the gateway; never a path.")
    created_at: str = Field(..., description="ISO-8601, when the file was first delivered.")
    missing: bool = Field(..., description="The registry has it, the filesystem no longer does.")


class DeliverablesListResult(_Strict):
    files: list[DeliverableEntry] = Field(..., description="Oldest first, one entry per delivered path.")


class FsOpenParams(_Strict):
    path: str = Field(..., description="Absolute, or relative to the session's working directory.")
    app: str | None = Field(
        default=None,
        description=(
            "Which installed application to hand the file to. Absent means the host's own default. "
            "A NAME, not a path or a command line: the server rejects anything with a separator, a "
            "shell character or a leading dash, and never runs it through a shell."
        ),
    )
    session: str | None = None


class FsOpenResult(_Strict):
    ok: Literal[True]
    app: str | None = Field(
        default=None,
        description="The application asked for, echoed back; absent when the host default was used.",
    )


# ---------------------------------------------------------------------------
# memory.* — the EverOS long-term memory browser
# ---------------------------------------------------------------------------


MemoryKind = Literal["episode", "profile", "agent_case", "agent_skill"]


class MemoryStatsParams(_Strict):
    pass


class MemoryStatsResult(_Strict):
    """``ok`` is false when a kind could not be counted; the counts stay zero
    rather than the call failing, so the page opens with EverOS down."""

    ok: bool
    base_url: str
    episodes: int
    profiles: int
    agent_cases: int
    agent_skills: int
    note: str | None = Field(
        default=None,
        description=(
            "Why this page has nothing to show, when that is not a failure: the memory "
            "plugin is not installed, or it is installed but is not what memory.backend "
            "names. Null when the store was actually consulted."
        ),
    )
    backend: str | None = Field(
        default=None,
        description=(
            "memory.backend as the file names it at read time; null when backend-driven "
            "memory is off. The Memory page marks this name's segment as the selected one."
        ),
    )
    available_backends: list[str] = Field(
        default_factory=list,
        description=(
            "The EverOS backends this install can select: the plugin is importable and not "
            "in plugins.disabled, in a stable order -- 'everos' for the local server, "
            "'everos-cloud' for the hosted one. The Memory page draws one segment per name, "
            "disabled for the names this list omits."
        ),
    )
    cloud_key_set: bool = Field(
        default=False,
        description=(
            "Whether the hosted backend has an API key on file (or in EVEROS_CLOUD_API_KEY). "
            "The Memory page draws its key-entry panel in place of the store when the cloud "
            "backend is selected and this is false."
        ),
    )
    local_running: bool = Field(
        default=False,
        description=(
            "Whether the local EverOS server answers where the local backend reads. The Memory page "
            "draws its start panel when the local backend is selected and this is false."
        ),
    )
    local_startable: bool = Field(
        default=True,
        description=(
            "Whether the plugin starts the local EverOS server when it is not running: false for "
            "a root the user manages, which Raven reads and never starts. The Memory page offers no "
            "Start button there, only the step that is the user's own."
        ),
    )


class MemoryItem(_Strict):
    """One row, projected card-sized. ``kind`` decides which optional fields
    carry a value: the four memory types share only ``id`` and ``kind``."""

    id: str
    kind: MemoryKind
    score: float | None = Field(default=None, description="Present on search hits only.")
    session_id: str | None = None
    timestamp: str | None = None
    subject: str | None = None
    summary: str | None = None
    body: str | None = None
    profile_data: dict[str, JsonValue] | None = None
    key_insight: str | None = None
    quality_score: float | None = None
    confidence: float | None = None
    maturity_score: float | None = None


class MemoryListParams(_Strict):
    kind: MemoryKind
    page: int | None = None
    page_size: int | None = Field(default=None, description="Capped at 100.")
    q: str | None = Field(default=None, description="Non-empty switches to search, which returns one page.")


class MemoryListResult(_Strict):
    items: list[MemoryItem]
    total: int
    page: int
    page_size: int
    note: str | None = Field(
        default=None,
        description=(
            "Why this page has nothing to show, when that is not a failure: the memory "
            "plugin is not installed, or it is installed but is not what memory.backend "
            "names. Null when the store was actually consulted."
        ),
    )


class MemoryStartLocalParams(_Strict):
    pass


class MemoryStartLocalResult(_Strict):
    ok: bool
    running: bool
    base_url: str
    detail: str | None = Field(
        None,
        description=(
            "Why the server is not answering: what the local backend said while it started, or the "
            "probe's verdict; when state is queued, when it starts."
        ),
    )
    state: Literal["applied", "queued", "closed"] | None = Field(
        None,
        description=(
            "How the start reached the running loop, which starts the server through the local backend: "
            "applied (started now), queued (a turn is running; it starts when that turn ends), or closed "
            "(the agent is shutting down). Null when nothing was attempted."
        ),
    )


class MemorySwitchStatusParams(_Strict):
    pass


class MemorySwitchStatusResult(_Strict):
    active: bool = Field(
        ...,
        description=("Whether a turn is in flight and a live switch would wait for it to finish."),
    )
    turns: int = Field(
        ...,
        description="How many turns are in flight; zero when the switch can apply at once.",
    )


class MemoryApplyRuntimeParams(_Strict):
    pass


class MemoryApplyRuntimeResult(_Strict):
    ok: bool
    backend: str | None = Field(
        None,
        description="memory.backend the running loop uses now, or once the running turn ends when state is queued.",
    )
    detail: str | None = Field(
        None,
        description="Why the loop could not be pointed at that backend; when state is queued, when it will be.",
    )
    state: Literal["applied", "queued", "closed"] | None = Field(
        None,
        description=(
            "applied: the loop serves the backend now. queued: a turn is running and the loop reaches it "
            "when that turn ends. closed: the agent is shutting down and the next start applies it."
        ),
    )


# ---------------------------------------------------------------------------
# The round-trip answer sinks, slash routing, and the rest
# ---------------------------------------------------------------------------


class ApprovalRespondParams(_Strict):
    """Both identities travel so a delayed answer cannot resolve a newer request
    that happens to show the same command."""

    approval_id: str
    choice: str = Field(..., description="allow | allow_session | allow_always | deny | deny_stop.")
    feedback: str | None = Field(
        default=None, description="Optional sentence attached to a refusal, relayed to the model."
    )
    pattern: str | None = Field(
        default=None,
        description="With allow_always: the exec prefix rule to persist, as the human confirmed or edited it.",
    )
    session_id: str | None = None
    conversation_id: str | None = Field(default=None, description="Compatibility spelling of session_id.")


class ApprovalRespondResult(_Strict):
    ok: bool = Field(..., description="False for an unknown, expired or mis-bound request; the caller fails closed.")


class ApprovalRevokeParams(_Strict):
    """Take back the exec allow rule one approval answer wrote."""

    approval_id: str = Field(..., description="The answered request whose grant to take back.")


class ApprovalRevokeResult(_Strict):
    ok: bool = Field(
        ...,
        description="False when that answer wrote no rule of its own, the undo came twice, or the file could not be written.",
    )


class ApprovalPendingParams(_Strict):
    """The approval requests still waiting for an answer, for a page that lost its sheets."""

    session_id: str | None = Field(default=None, description="One session's requests; every session's when absent.")
    conversation_id: str | None = Field(default=None, description="Compatibility spelling of session_id.")


class ApprovalPendingResult(_Strict):
    requests: list[dict[str, Any]] = Field(
        ..., description="Each open request's approval.request params, exactly as they were first sent."
    )


class CredentialSubmitParams(_Strict):
    """The value the user typed into a credential card. Written by the host, never echoed."""

    request_id: str
    value: str = Field(..., description="The credential as typed. Not logged, not returned, not kept once written.")
    session_id: str | None = None
    conversation_id: str | None = Field(default=None, description="Compatibility spelling of session_id.")


class CredentialSubmitResult(_Strict):
    ok: bool = Field(..., description="True once the value is written; the waiting tool then resumes.")
    error: str | None = Field(
        default=None, description="Why it was not written, for the card to show; the request stays open."
    )


class CredentialSkipParams(_Strict):
    request_id: str
    session_id: str | None = None
    conversation_id: str | None = Field(default=None, description="Compatibility spelling of session_id.")


class CredentialSkipResult(_Strict):
    ok: bool = Field(..., description="False for an unknown, answered or mis-bound request.")


class CredentialPendingParams(_Strict):
    """The credential cards still open, for a page that lost them."""

    session_id: str | None = Field(default=None, description="One session's requests; every session's when absent.")
    conversation_id: str | None = Field(default=None, description="Compatibility spelling of session_id.")


class CredentialPendingResult(_Strict):
    requests: list[dict[str, Any]] = Field(
        ..., description="Each open request's credential.request params, exactly as they were first sent."
    )


class ClarifyRespondParams(_Strict):
    answer: str
    request_id: str | None = None
    conversation_id: str | None = None
    answers: list[str] | None = Field(
        default=None,
        description=(
            "The whole batch's answers, aligned with the request's `batch`, from a surface that "
            "collected them as one form; entries after the pending question's index answer the "
            "later questions without another round trip."
        ),
    )


class ClarifyRespondResult(_Strict):
    ok: bool


class ConfirmRespondParams(_Strict):
    request_id: str
    answer: bool


class ConfirmRespondResult(_Strict):
    ok: bool


class CompleteSlashParams(_Strict):
    word: str | None = None
    session_id: str | None = None


class CompleteSlashResult(_Strict):
    """The provider is a no-op that exists to stop the client's
    completion-unavailable toast, so ``items`` is always empty and its element
    type is whatever a real provider would later return."""

    items: list[JsonValue]
    replace_from: int


class CompletePathParams(_Strict):
    word: str | None = None


class CompletePathResult(_Strict):
    items: list[JsonValue]


class SlashExecParams(_Strict):
    command: str = Field(..., description="The slash text without its leading slash; shlex-split into argv.")
    session_id: str | None = None


class SlashExecResult(_Strict):
    """Never an error frame: an unknown verb, a blacklisted one, a timeout and a
    non-zero exit all arrive here, because the client's error branch falls
    through to a method that does not exist."""

    output: str
    warning: str | None = None


class TerminalResizeParams(_Strict):
    cols: int | None = None
    rows: int | None = None
    session_id: str | None = Field(default=None, description="Sent by the client; the handler does not read it.")


class TerminalResizeResult(_Strict):
    ok: bool


class SystemUpgradeParams(_Strict):
    pass


class SystemUpgradeResult(_Strict):
    """Returned once the detached helper owns the install. The shutdown is
    scheduled a beat later so this reply reaches the client first."""

    status: str
    from_version: str
    to_version: str
    relaunch: bool = Field(..., description="Whether the helper will start `raven serve` again on the same port.")


# ---------------------------------------------------------------------------
# The remaining hermes-only stubs (-32012). Params are what ui-tui sends, which
# is the only reason to describe a call that cannot succeed: the client is
# typed against this contract whether the method works or not.
# ---------------------------------------------------------------------------


class VoiceRecordParams(_Strict):
    action: str | None = None
    session_id: str | None = None


class SessionSaveParams(_Strict):
    session_id: str | None = None


class SessionSteerParams(_Strict):
    session_id: str | None = None
    text: str | None = None


class SkillsReloadParams(_Strict):
    pass


class ReloadEnvParams(_Strict):
    pass


class SudoRespondParams(_Strict):
    request_id: str | None = None
    password: str | None = None


class SecretRespondParams(_Strict):
    request_id: str | None = None
    value: str | None = None


class ImageAttachParams(_Strict):
    path: str | None = None
    session_id: str | None = None


class PromptSubmitParams(_Strict):
    session_id: str | None = None
    text: str | None = None


class PromptBackgroundParams(_Strict):
    session_id: str | None = None
    text: str | None = None


# ---------------------------------------------------------------------------
# browser.* -- the shared page
#
# Every one of these answers `ok` plus some subset of the driver's page state,
# because the handlers spread it in rather than projecting. The subset differs
# by how far the call got: a browser that was never started reports whether it
# *could* be (`available` / `reason`) and nothing about a page, and a call that
# failed reports `error` instead of a new state. So one optional-heavy base is
# the honest description; a model per call would claim distinctions the handlers
# do not make.
# ---------------------------------------------------------------------------


class BrowserPageState(_Strict):
    ok: bool
    url: str | None = None
    title: str | None = None
    started: bool | None = None
    headful: bool | None = None
    available: bool | None = Field(default=None, description="False when playwright or its Chromium is missing.")
    reason: str | None = Field(default=None, description="Why a browser cannot be started, when it cannot.")
    loading: bool | None = None
    can_back: bool | None = None
    can_forward: bool | None = None
    tab_count: int | None = None
    error: str | None = Field(
        default=None,
        description="A refused navigation or a failed action; the call still answers rather than raising.",
    )


class BrowserStateParams(_Strict):
    pass


class BrowserStateResult(BrowserPageState):
    pass


class BrowserOpenParams(_Strict):
    url: str | None = Field(
        default=None,
        description="http or https only; a bare host is completed to https. Other schemes are refused.",
    )
    action: str | None = Field(default=None, description="back | forward | reload | stop, instead of a url.")


class BrowserOpenResult(BrowserPageState):
    pass


class BrowserTab(_Strict):
    # Stays with the page when a tab below it closes and its index moves, so a
    # client can tell "same tab, new position" from "another tab took the slot".
    # Absent on servers that predate it.
    id: int | None = None
    index: int
    url: str
    title: str
    active: bool
    # Per tab, because the page-level flag can only speak for the active one --
    # and a background tab still loading is exactly what the tab strip is for.
    loading: bool | None = None


class BrowserTabsParams(_Strict):
    action: str | None = Field(default=None, description="list (default) | new | activate | close.")
    index: int | None = None
    url: str | None = Field(default=None, description="Navigate a freshly opened tab in the same call.")


class BrowserTabsResult(BrowserPageState):
    tabs: list[BrowserTab] | None = None


class BrowserFrameParams(_Strict):
    quality: int | None = Field(default=None, description="JPEG quality; 55 by default.")


class BrowserFrameResult(BrowserPageState):
    jpeg: str | None = Field(default=None, description="Base64 JPEG of the page, absent when nothing is started.")


class BrowserReadParams(_Strict):
    pass


class BrowserRef(_Strict):
    """One actionable element, with the id a click can be aimed at."""

    ref: str
    role: str
    name: str
    x: int
    y: int
    href: str | None = None
    value: str | None = Field(default=None, description="Never present for a password field.")
    disabled: bool | None = None


class BrowserConsoleLine(_Strict):
    type: str
    text: str


class BrowserReadResult(BrowserPageState):
    text: str | None = Field(default=None, description="Page text, capped.")
    refs: list[BrowserRef] | None = None
    console: list[BrowserConsoleLine] | None = None


class BrowserInputParams(_Strict):
    kind: str = Field(
        ...,
        description="click | text | key | scroll, or the raw stream kinds move/down/up/wheel/keydown/keyup.",
    )
    ref: str | None = None
    x: float | None = None
    y: float | None = None
    dx: float | None = None
    dy: float | None = None
    button: str | None = None
    count: int | None = None
    key: str | None = None
    text: str | None = None


class BrowserInputResult(BrowserPageState):
    pass


class BrowserModeParams(_Strict):
    headful: bool = Field(..., description="True pops the page into a real window; false folds it back.")


class BrowserModeResult(BrowserPageState):
    pass


class BrowserCloseParams(_Strict):
    pass


class BrowserCloseResult(BrowserPageState):
    pass


class BrowserWatchParams(_Strict):
    on: bool
    width: int | None = None
    height: int | None = None
    quality: int | None = None


class BrowserWatchResult(BrowserPageState):
    watching: bool | None = None
    vw: int | None = None
    vh: int | None = None


class KnowledgeStatusParams(_Strict):
    pass


class KnowledgeStatusResult(_Strict):
    """Whether a base can be created, and with which model.

    ``model`` is empty exactly when ``configured`` is false. No credential is
    reported: the key's presence *is* the flag."""

    configured: bool
    model: str
    #: Who serves that model. The two together are what a picker selects with:
    #: a model id names no credential, so half the pin cannot be preselected.
    provider: str = ""
    #: Filename extensions some registered parser can index, each with its
    #: leading dot. What a surface that walks a folder filters by; it moves
    #: with the optional extras installed, so it is reported rather than
    #: written down twice.
    extensions: list[str] = Field(default_factory=list)


class KnowledgeBase(_Strict):
    """One base as the list view needs it.

    ``embedding_model`` and ``dimensions`` are the base's own, recorded when it
    was created rather than read from today's config -- a base outlives a change
    to what the operator has configured, and the page has to be able to show the
    mismatch."""

    id: str
    name: str
    description: str
    embedding_model: str
    #: Which account that model is reached through. Empty means the configured
    #: endpoint -- what every base built before the pair was recorded says.
    embedding_provider: str = ""
    dimensions: int
    created_at: str
    updated_at: str
    documents: int
    #: How many pieces the base holds. Not how many documents are in it: one
    #: that failed, one still queued and one in a base with no model all count
    #: as documents and hold nothing.
    chunks: int = 0
    #: At most this many chunks come back from one search of this base. A
    #: property of the base rather than of each call: how much context this
    #: material is worth is a fact about the material.
    top_k: int = 6
    #: Split on the structure a parser found -- headings, slides, pages --
    #: rather than on length alone.
    smart_chunking: bool = True
    #: Where a plain split may cut, when smart chunking is off.
    separator: str = "\n\n"
    #: Tokens of the prose around a table or a figure to carry into the chunk
    #: that holds it. Zero is off.
    table_context_size: int = 64
    image_context_size: int = 64
    #: Empty when the base's model can be reached; otherwise why not. Answered
    #: from what is recorded rather than by calling the endpoint.
    embedding_reach: str = ""
    #: What a chunk is aimed at, and how much of the previous one each carries.
    chunk_size: int = 2048
    chunk_overlap: int = 215
    #: Which pre-processing a file goes through on the way in. Empty is
    #: "don't use", the only setting there is so far.
    file_processing: str = ""
    #: Kept at the head of the list. A property of the base rather than of the
    #: browser looking at it: pinning says something about the base, not about
    #: this machine.
    pinned: bool = False
    #: Marked by the reader, and the whole of what the starred tab shows. Not
    #: the same fact as ``pinned``, which is about order.
    starred: bool = False


class KnowledgeBasesListParams(_Strict):
    pass


class KnowledgeBasesListResult(_Strict):
    bases: list[KnowledgeBase]


class KnowledgeDocument(_Strict):
    """One uploaded document and where its indexing got to.

    ``error`` is empty unless ``status`` is ``failed``; a row carries the reason
    with it so a reader does not have to go looking for why nothing is
    searchable."""

    id: str
    base_id: str
    source: str
    media_type: str
    size: int
    status: str
    chunk_count: int
    error: str
    #: What the parse could not do, on a document that was indexed anyway --
    #: pictures no model could read, most often. Not a second ``error``: this
    #: row is searchable, and the line says which part of the file is not in
    #: the index. Empty when there was nothing to report.
    warning: str = ""
    created_at: str
    updated_at: str
    #: Which kind of data source this arrived through: ``file``, ``note`` or
    #: ``url``. A folder is not one of them -- the browser walks it and sends
    #: the files, so each lands here as a file.
    #: Which folder of its base it is filed under. Empty is Root.
    folder_id: str = ""
    origin: str = "file"
    #: What the origin points back at: a url document's page. Empty otherwise.
    origin_ref: str = ""


class KnowledgeBasesCreateParams(_Strict):
    name: str
    description: str | None = None
    #: Whether the base is searched by vector. False is a base that keeps its
    #: documents and is never embedded -- the choice a surface offers as
    #: "Disabled".
    embedding: bool = True
    #: The model to build the base on, and who serves it. Omitted, the base is
    #: built on the configured pin; a surface that offers a picker sends the
    #: pair it picked, because a model id alone names no credential.
    embedding_model: str | None = None
    embedding_provider: str | None = None


class KnowledgeBasesCreateResult(_Strict):
    base: KnowledgeBase


class KnowledgeBasesRenameParams(_Strict):
    """Either field may be omitted; the one left out is untouched."""

    base_id: str
    name: str | None = None
    description: str | None = None


class KnowledgeBasesRenameResult(_Strict):
    base: KnowledgeBase


class KnowledgeBasesSettingsParams(_Strict):
    """Every field is optional; the ones left out are untouched.

    ``embedding_model`` is the one field that is not a setting: the collection
    is sized to the model's width and holds vectors that model made, so sending
    it rebuilds the base -- the collection is made again and every document
    goes back to the queue. Empty turns embedding off."""

    base_id: str
    top_k: int | None = None
    smart_chunking: bool | None = None
    separator: str | None = None
    table_context_size: int | None = None
    image_context_size: int | None = None
    #: Where this base's model is reached. Sent alone, it only moves the
    #: address the same model is called at, which costs nothing.
    embedding_provider: str | None = None
    pinned: bool | None = None
    starred: bool | None = None
    #: The model itself. Sent, the base is rebuilt onto it; empty turns
    #: embedding off. Every document is requeued either way.
    embedding_model: str | None = None
    chunk_size: int | None = None
    chunk_overlap: int | None = None
    file_processing: str | None = None


class KnowledgeBasesSettingsResult(_Strict):
    base: KnowledgeBase


class KnowledgeBasesDeleteParams(_Strict):
    base_id: str


class KnowledgeBasesDeleteResult(_Strict):
    """False for a base that was not there: a second delete from a stale page
    reached the outcome its caller wanted."""

    removed: bool


class KnowledgeDocumentsListParams(_Strict):
    base_id: str


class KnowledgeDocumentsMoveResult(_Strict):
    document: KnowledgeDocument


class KnowledgeDocumentsListResult(_Strict):
    documents: list[KnowledgeDocument]


class KnowledgeHit(_Strict):
    """One search hit. ``score`` runs one direction whatever found it -- higher
    is nearer -- and ``retrieval`` says what it is."""

    score: float
    #: How this hit was found: ``vector`` for a cosine similarity in 0..1,
    #: ``keyword`` for a BM25 score on the index's own unbounded scale. The two
    #: are not comparable by value, and a surface that labels both "similarity"
    #: is stating something false about each.
    retrieval: Literal["vector", "keyword"] = "vector"
    document_id: str
    text: str
    #: Which piece of its document this was, and of how many. A chunk read on
    #: its own says nothing about where in the document it came from.
    chunk_index: int = 0
    total_chunks: int = 0
    #: What the chunk was parsed from, so a hit can be read without the
    #: document list beside it.
    source: str = ""


class KnowledgeDocumentsAddParams(_Strict):
    """``path`` is what ``fs.upload`` answered -- a workspace path such as
    ``uploads/handbook.md``, resolved through the filesystem tools' own policy
    rather than opened as given."""

    base_id: str
    path: str


class KnowledgeDocumentsAddResult(_Strict):
    document: KnowledgeDocument


class KnowledgeDocumentsAddNoteParams(_Strict):
    """``title`` may be empty; the note is then named from its first line."""

    base_id: str
    title: str | None = None
    text: str


class KnowledgeDocumentsAddNoteResult(_Strict):
    document: KnowledgeDocument


class KnowledgeDocumentsUpdateNoteParams(_Strict):
    """Only a note can be rewritten: every other origin is a copy of something
    the reader holds elsewhere."""

    document_id: str
    title: str | None = None
    text: str


class KnowledgeDocumentsUpdateNoteResult(_Strict):
    document: KnowledgeDocument


class KnowledgeDocumentsAddUrlParams(_Strict):
    """The gateway reads the page; a browser cannot fetch a third-party site on
    the reader's behalf, and the bytes have to reach this process anyway."""

    base_id: str
    url: str


class KnowledgeDocumentsAddUrlResult(_Strict):
    document: KnowledgeDocument


class KnowledgeDocumentsIndexParams(_Strict):
    document_id: str


class KnowledgeDocumentsIndexResult(_Strict):
    document: KnowledgeDocument


class KnowledgeChunkPart(_Strict):
    """One piece of a chunk that merged several, and where it came from.

    The naive strategy merges across section boundaries, so a chunk can hold
    two pages, two headings and two sections. The flattened fields on the chunk
    can only carry the first of each, which is why this exists: without it a
    merged chunk reads as a chunk of its first section, and the half that came
    from elsewhere is attributed to a place it was never written.
    """

    #: Where this piece sits in the chunk's own text.
    char_start: int
    char_end: int
    layout_type: str = ""
    page_number: int | None = None
    heading_path: list[str] = Field(default_factory=list)
    #: Which section of the document this piece was cut from. The section
    #: identity: a heading path is not one, because two same-named children of
    #: a parent share it. Absent when the parser recorded none.
    section_ordinal: int | None = None


class KnowledgeFolder(_Strict):
    """One folder inside a knowledge base.

    One level deep. Root is not one of these but the absence of one, so a
    document with no folder is in Root and nothing had to be written to put
    every pre-folder document somewhere sensible.
    """

    id: str
    base_id: str
    name: str
    created_at: str
    #: How many documents are filed under it.
    documents: int


class KnowledgeFoldersListParams(_Strict):
    base_id: str


class KnowledgeFoldersListResult(_Strict):
    folders: list[KnowledgeFolder] = Field(default_factory=list)


class KnowledgeFoldersCreateParams(_Strict):
    base_id: str
    name: str


class KnowledgeFoldersCreateResult(_Strict):
    folder: KnowledgeFolder


class KnowledgeFoldersRenameParams(_Strict):
    folder_id: str
    name: str


class KnowledgeFoldersRenameResult(_Strict):
    folder: KnowledgeFolder


class KnowledgeFoldersDeleteParams(_Strict):
    folder_id: str


class KnowledgeFoldersDeleteResult(_Strict):
    #: How many documents returned to Root.
    moved: int


class KnowledgeDocumentsMoveParams(_Strict):
    document_id: str
    #: Empty is Root.
    folder_id: str | None = None


class KnowledgeChunkRegion(_Strict):
    """One place on a page that a chunk was cut from.

    Points (1/72 inch) with the origin at the top left, which is the frame
    every parser here records positions in, so a viewer scales by the page it
    is drawing and nothing converts twice.
    """

    page_number: int
    x0: float
    top: float
    x1: float
    bottom: float


class KnowledgeChunk(_Strict):
    """One indexed piece of a document, as the search sees it.

    Positional fields are optional because only some formats have them: a
    parser reports a page and a box for a document laid out on pages, and
    nothing for a text file that has no such thing. Absent means the format
    does not know, never that the value is zero.
    """

    #: Where the piece sits in its document, and how many there are. This is
    #: the reading order: the chunker numbers pieces as it walks the sections
    #: the parser produced, so the sequence is the document's own.
    chunk_index: int
    total_chunks: int
    text: str
    #: What the region is, as the source file marked it -- a heading, a table,
    #: a figure caption. Empty when the parser had nothing to go on.
    layout_type: str = ""
    #: The 1-based page the piece starts on, for a format that has pages.
    page_number: int | None = None
    #: The 1-based page it ends on. Equal to ``page_number`` unless the piece
    #: runs over a page boundary, which it can whenever it merged.
    page_end: int | None = None
    #: The heading path the piece sits under, outermost first. The path of the
    #: section it *starts* in when it merged several; each part carries its own.
    heading_path: list[str] = Field(default_factory=list)
    #: Where each piece of a merged chunk came from. Empty for a chunk that
    #: merged nothing -- the fields above already say where that one is -- so a
    #: non-empty list is itself the statement that this chunk crossed a
    #: boundary.
    parts: list[KnowledgeChunkPart] = Field(default_factory=list)
    #: What addresses this piece. Derived from its text, so it survives a
    #: rebuild of the same document. Empty on rows written before ids existed:
    #: readable, but not actionable until the document is reindexed.
    chunk_id: str = ""
    #: Whether this piece may be retrieved at all. Disabled is not a ranking
    #: penalty -- it is never searched and never reaches the agent.
    enabled: bool = True
    #: Whether a person wrote this piece rather than a parser cutting it.
    manual: bool = False
    #: Whether a picture of the region this piece was cut from is stored for
    #: it, at ``/knowledge/crop?document=<id>&chunk=<chunk_id>``. False for a
    #: format with no pages, for a piece a person wrote, and for one whose
    #: parser knew the page but not the position on it.
    has_crop: bool = False
    #: Every place on a page this piece was cut from, in reading order, for a
    #: viewer that draws where it came from. A chunk that merged several pieces
    #: reports each one's region, so this can cross a page boundary.
    regions: list[KnowledgeChunkRegion] = Field(default_factory=list)


class KnowledgeDocumentsChunksParams(_Strict):
    document_id: str
    page: int | None = None
    page_size: int | None = None
    available: bool | None = None
    query: str | None = None


class KnowledgeDocumentsChunksResult(_Strict):
    """A document's chunks in reading order.

    Empty is an ordinary answer, not an error: a document that failed, one
    still queued, and one in a base with no embedding model all have nothing
    indexed to show.
    """

    chunks: list[KnowledgeChunk]
    total: int


class KnowledgePage(_Strict):
    """One page of a document, as the reader's side draws it."""

    #: 1-based, and the number a chunk's region names.
    number: int
    #: Points. What a region's x coordinates are a fraction of.
    width: float
    #: Points. What a region's y coordinates are a fraction of.
    height: float


class KnowledgeDocumentsPagesParams(_Strict):
    document_id: str


class KnowledgeDocumentsPagesResult(_Strict):
    """Every page of one document, numbered and measured.

    Empty for everything that is not pages -- a text file, a note, a format
    that cannot be rendered. Not a failure: the page frames the file instead.
    """

    pages: list[KnowledgePage]


class KnowledgeChunksSwitchParams(_Strict):
    document_id: str
    chunk_ids: list[str]
    enabled: bool


class KnowledgeChunksSwitchResult(_Strict):
    changed: int


class KnowledgeChunksDeleteParams(_Strict):
    document_id: str
    chunk_ids: list[str]


class KnowledgeChunksDeleteResult(_Strict):
    remaining: int


class KnowledgeChunksCreateParams(_Strict):
    document_id: str
    text: str


class KnowledgeChunksCreateResult(_Strict):
    chunk: KnowledgeChunk


class KnowledgeChunksUpdateParams(_Strict):
    document_id: str
    chunk_id: str
    text: str


class KnowledgeChunksUpdateResult(_Strict):
    chunk: KnowledgeChunk


class KnowledgeDocumentsDeleteParams(_Strict):
    document_id: str


class KnowledgeDocumentsDeleteResult(_Strict):
    removed: bool = Field(
        description=(
            "False when there was no such document, which is not an error: two clicks on one row answer the same way."
        )
    )


class KnowledgeSearchParams(_Strict):
    base_ids: list[str]
    query: str
    top_k: int | None = None


class KnowledgeFallback(_Strict):
    """One base that answered by words, and why its vectors were out of reach."""

    base_id: str
    reason: str


class KnowledgeSearchResult(_Strict):
    """The hits, and what each half of the search cost.

    Timed apart because they answer different questions: embedding is a round
    trip to the configured endpoint, and ``search_ms`` is the index doing its
    job. A surface reporting one number as the search time wants the second."""

    hits: list[KnowledgeHit]
    #: The bases that answered by words rather than by meaning, each with the
    #: reason its vectors could not be reached. Empty on an ordinary search.
    #: Carried because an unreachable endpoint otherwise produces a normal
    #: looking result set on a different scale, with nothing saying so.
    by_keyword: list[KnowledgeFallback] = Field(default_factory=list)
    search_ms: float = 0.0
    embed_ms: float = 0.0


# ── playbooks.* — the stored library, read-only ────────────────────────────


class PlaybookNodeShape(_Strict):
    """Just enough of one step to draw the graph: which step it is, and what it
    waits for.

    The library page draws a concept diagram per card, so the list has to carry
    the shape; carrying the prompts and per-node config the detail view needs
    would be the whole library shipped on page open."""

    id: str
    depends_on: list[str]


class PlaybookWorkerShape(_Strict):
    """One durable Harness alias and the registered agent behind it."""

    label: str
    agent: str


class PlaybookWorker(PlaybookWorkerShape):
    """The full worker detail; its brief is the durable per-job instruction."""

    brief: str


class PlaybookRow(_Strict):
    """One playbook as the library list needs it.

    ``error`` is empty unless the file would not parse, in which case it carries
    the reason and ``nodes`` is empty -- one unreadable file in a directory of
    user-edited text must not take the page down with it. ``disabled`` lives in
    config rather than in the file, because the file is the distribution unit and
    the switch is local to this machine."""

    name: str
    description: str
    task_summary: str
    schema_version: int
    artifact_kind: Literal["legacy", "workflow", "harness", "composite"]
    coordinator: bool = Field(
        default=False,
        description="True when the Harness carries a coordinator seat, which is what makes it a Persona.",
    )
    coordinator_brief: str | None = Field(
        None,
        description=(
            "What the main Raven is in this Persona's words, empty when the Harness carries no coordinator seat."
        ),
    )
    workers: list[PlaybookWorkerShape]
    mode: Literal["dag", "prompt", "stint"]
    confirm: bool
    origin: str
    disabled: bool
    nodes: list[PlaybookNodeShape]
    error: str


class PlaybookParam(_Strict):
    """One runtime input. ``description`` is the sentence the caller is asked
    when the value is missing, so a form built from this uses it as the label."""

    type: str
    required: bool
    default: Any = None
    enum: list[str] | None = None
    description: str


class PlaybookMcpServer(_Strict):
    """One MCP server the playbook itself carries, as the file declares it.

    Shown so a reader can tell a portable carried server from a host server of
    the same name -- a node's ``mcps`` entry is only a name, and the two resolve
    to different processes.

    ``env`` and ``headers`` are the declarations, not resolved values: a carried
    server references a credential through ``{{ params.X }}`` and the run
    supplies it, so what the file holds is the reference and that is what this
    reports. Nothing here is ever a secret's value.
    """

    type: Literal["stdio", "sse", "streamableHttp"] | None = None
    """The transport the file declares, or ``None`` for the runtime to detect
    from ``command`` / ``url``. Reported rather than collapsed into a guess: an
    ``sse`` server presented as generic http is a different protocol."""
    command: str = ""
    args: list[str] = Field(default_factory=list)
    url: str = ""
    env: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    tool_timeout: int = 30
    enabled: bool = True
    """False is a server the run will not dial. Without it a disabled definition
    reads as launchable, which is the opposite of what it does."""
    auth: Literal["none", "apikey", "oauth"] = "none"
    has_oauth_config: bool = False
    """Whether the file declares OAuth endpoints of its own, not what they are:
    a client id or a registration endpoint is the deployment's business and the
    reader only needs to know the server carries one."""


class PlaybookNode(_Strict):
    """One step, whole.

    ``subagent`` / ``node_summary`` / ``prompt_template`` may be empty: those
    three are the fields an author may leave blank for the caller to fill at run
    time. ``skills`` / ``mcps`` are three-state -- null means the author said
    nothing, ``[]`` means the author wrote an empty list, and a list names what
    to consider. ``routes`` / ``select`` / ``when`` declare a branch and are
    absent unless the author wrote them."""

    id: str
    subagent: str
    node_summary: str
    prompt_template: str
    depends_on: list[str]
    skills: list[str] | None = None
    mcps: list[str] | None = None
    instance: str
    inputs: dict[str, Any]
    routes: dict[str, str] | None = Field(
        default=None,
        description=(
            "Makes this node a decision node: route name -> the condition, in plain words, under which its "
            "answer selects that route. Kept whole, because re-running the graph judges against the conditions."
        ),
    )
    select: Literal["one", "many"] | None = Field(
        default=None,
        description="How many routes the decision node selects, as the author wrote it. Absent means 'one'.",
    )
    when: str | None = Field(
        default=None,
        description="The guard, as the author wrote it: this node runs only if it holds once its dependencies settle.",
    )


class PlaybookRole(_Strict):
    """One role of a ``mode: stint`` playbook: who plays it, what it waits on,
    and the paths it is judged against. ``terminal`` marks a role nothing else
    waits on -- the only kind whose output the plan reads when deciding whether
    to open another round, and so the only kind that can end one early."""

    label: str
    agent: str
    node_summary: str
    depends_on: list[str]
    owns: list[str]
    appends: list[str]
    reads: list[str]
    enforce_read: Literal["soft", "hard"]
    enforce_write: Literal["soft", "hard"]
    journal_section: str
    verify_after: list[str]
    max_handbacks: int
    terminal: bool


class PlaybookCheck(_Strict):
    """One objective check a round may run. ``run`` is a real shell command,
    which is why a playbook that declares any must be approved before it
    starts."""

    name: str
    run: str
    timeout_sec: float
    needs_display: bool


class PlaybookCarried(_Strict):
    """A file rounds hand to each other. ``append`` marks the journal: the one
    that may only grow, and the one a window of ``recent_rounds`` is read back
    from."""

    path: str
    append: bool
    recent_rounds: int
    max_chars: int


class PlaybookStint(_Strict):
    """What ``mode: stint`` adds to a playbook, and what a person approving one
    has to be able to read: who runs, what each may write, which commands run,
    and when it stops. Absent on every other mode."""

    roles: list[PlaybookRole]
    carried: list[PlaybookCarried]
    checks: list[PlaybookCheck]
    max_rounds: int
    until: str
    report: Literal["round", "end"]


class PlaybookDetail(_Strict):
    """One whole playbook: its identity, its runtime inputs, and the shape it
    runs as -- the graph (``mode: dag``), the assembly guidance a model turns
    into one (``mode: prompt``), or the roles and stopping rules of a
    multi-round run (``mode: stint``, under ``stint``). ``path`` is the file
    this was read from.

    ``version`` is the spec format version the file declares, not a revision of
    the playbook's content."""

    name: str
    description: str
    task_summary: str
    version: int
    schema_version: int
    artifact_kind: Literal["legacy", "workflow", "harness", "composite"]
    coordinator: bool = Field(
        default=False,
        description="True when the Harness carries a coordinator seat, which is what makes it a Persona.",
    )
    coordinator_brief: str | None = Field(
        None,
        description=(
            "What the main Raven is in this Persona's words, empty when the Harness carries no coordinator seat."
        ),
    )
    workers: list[PlaybookWorker]
    mode: Literal["dag", "prompt", "stint"]
    confirm: bool
    origin: str
    disabled: bool
    path: str
    keywords: list[str]
    params: dict[str, PlaybookParam]
    nodes: list[PlaybookNode]
    prompts: str
    mcp_servers: dict[str, PlaybookMcpServer] = Field(default_factory=dict)
    """The servers this playbook ships, keyed by the name a node's ``mcps`` uses.

    Empty for a playbook that names only servers the host configures, which is
    most of them."""
    stint: PlaybookStint | None = None
    """Present only on ``mode: stint``. Absent rather than empty: an empty one
    reads as a plan with no roles, no checks and a budget of zero, which is
    three statements about a plan that does not exist."""


class PlaybooksListParams(_Strict):
    pass


class PlaybooksListResult(_Strict):
    playbooks: list[PlaybookRow]


class PlaybooksGetParams(_Strict):
    name: str


class StintRoundRow(_Strict):
    """One round of a plan, as the list needs it."""

    index: int
    run_id: str
    attempt: int
    status: str
    checks: list[str]
    """``<name>=<status>`` per check the round ran, in the order they ran."""
    violations: list[str]


class StintQuestionRow(_Strict):
    """Something a round asked a person, and what came back."""

    round: int
    role: str
    text: str
    answer: str


class StintRow(_Strict):
    """One multi-round run, as the list needs it.

    ``live`` rather than a status string alone, because "is anything still
    happening here" is the question a list is read for and ``interrupted`` is a
    live plan with nobody advancing it.
    """

    stint_id: str
    playbook: str
    round_index: int
    max_rounds: int
    status: str
    live: bool
    unfinished: bool
    """Not over: running, interrupted or paused. What `stop` acts on."""
    stop_reason: str
    workdir: str
    branch: str
    started_at_ms: int
    ended_at_ms: int
    open_questions: int


class StintDetail(_Strict):
    """One stint, whole: every round it ran and everything it is waiting on."""

    stint: StintRow
    rounds: list[StintRoundRow]
    questions: list[StintQuestionRow]


class PlaybooksStintsListParams(_Strict):
    pass


class PlaybooksStintsListResult(_Strict):
    stints: list[StintRow]


class PlaybooksStintsGetParams(_Strict):
    stint_id: str


class PlaybooksStintsStopParams(_Strict):
    stint_id: str
    now: bool | None = None
    """Cut the round in flight short instead of letting it finish."""


class PlaybooksStintsPauseParams(_Strict):
    stint_id: str


class PlaybooksStintsResumeParams(_Strict):
    stint_id: str


class PlaybooksStintsExtendParams(_Strict):
    stint_id: str
    rounds: int


class StintTakeUp(StintDetail):
    """A stint after a verb that opened a round in this process, with what the driver said.

    The detail alone would not say whether a round started: a resume that found
    every role finished, or a stint something else is still working, answers
    with a sentence and no round, and the sentence is the answer.
    """

    reply: str


class PlaybooksStintsAnswerParams(_Strict):
    stint_id: str
    question: int
    text: str


class PlaybookCredentialParam(_Strict):
    """One ``secret`` param of a playbook and whether this machine holds a value for it. Never the value."""

    name: str
    set: bool
    description: str


class PlaybookCredentialServer(_Strict):
    """One server the playbook carries, as the credentials tab needs it."""

    name: str
    auth: Literal["none", "apikey", "oauth"]
    enabled: bool
    authorized: bool
    """For an ``oauth`` server: whether this machine holds tokens under the playbook's scope."""
    shadows_host: bool
    """The same name exists in the host's ``tools.mcpServers``; the carried
    definition wins for this playbook's runs, and its credentials are its own."""


class PlaybooksCredentialsGetParams(_Strict):
    name: str


class PlaybooksCredentialsGetResult(_Strict):
    params: list[PlaybookCredentialParam]
    servers: list[PlaybookCredentialServer]


class PlaybooksCredentialsSetParams(_Strict):
    name: str
    param: str
    value: str


class PlaybooksCredentialsClearParams(_Strict):
    name: str
    param: str


class PlaybooksOauthAuthorizeParams(_Strict):
    name: str
    server: str


class PlaybooksOauthAuthorizeResult(_Strict):
    server: str
    state: str
    auth_url: str | None = None
    error: str | None = None


class PlaybooksOauthClearParams(_Strict):
    name: str
    server: str


class PlaybooksSetEnabledParams(_Strict):
    name: str
    enabled: bool = Field(
        ...,
        description="The state wanted. true takes the name off the deny list, false puts it on.",
    )


class PlaybooksSetEnabledResult(_Strict):
    # Required, every field: the handler answers all of them on every success,
    # so a default here would advertise a shape the server never sends and
    # leave both generated clients typing them optional.
    name: str
    enabled: bool = Field(..., description="The state now in force.")
    changed: bool = Field(
        ...,
        description=(
            "False when it was already in that state, so a caller can tell 'you did that' from "
            "'it was already so' without a second read."
        ),
    )


class PlaybooksValidateParams(_Strict):
    name: str


class PlaybooksValidateResult(_Strict):
    name: str
    ok: bool = Field(..., description="True when errors is empty.")
    errors: list[str] = Field(
        ...,
        description=("Every finding, in the order the validator reports them. Empty when the playbook is sound."),
    )
    path: str = Field(..., description="The file the findings refer to.")


class PlaybooksDraftParams(_Strict):
    session_key: str = Field(
        ...,
        description=("The session whose generated Persona this is. A draft belongs to the session that asked for it."),
    )


class PlaybooksDraftResult(_Strict):
    draft: PlaybookRow | None = Field(
        None,
        description="The unsaved Persona, in the row shape the library answers, with origin 'draft'.",
    )


class PlaybooksDraftSaveParams(_Strict):
    session_key: str
    name: str | None = Field(
        None,
        description=(
            "The name to keep it under. Kebab-case, because the name resolves a directory under the "
            "library root. Omitted keeps the generated one."
        ),
    )


class PlaybooksDraftSaveResult(_Strict):
    name: str = Field(..., description="The name it was saved under, which a collision may have suffixed.")


class PlaybooksDraftDiscardParams(_Strict):
    session_key: str


class PlaybooksDraftDiscardResult(_Strict):
    discarded: bool


class PlaybooksDeleteParams(_Strict):
    name: str


class PlaybooksDeleteResult(_Strict):
    name: str
    deleted: bool
    uncovered_builtin: bool = Field(
        ...,
        description=(
            "True when a user playbook was shadowing a builtin of the same name, so the name is still "
            "in the library and now resolves to the builtin."
        ),
    )


class PlaybooksCreateParams(_Strict):
    name: str
    workflow: str = Field(
        ...,
        description=(
            "The whole procedure in plain language: steps in order, what each produces and "
            "consumes, per-run parameters, trigger phrases, and any MCP server a step needs. "
            "The generator sees only this text."
        ),
    )
    skills: list[str] | None = None


class PlaybooksCreateResult(_Strict):
    name: str
    created: bool = Field(
        ...,
        description=(
            "Whether a playbook now exists. False only when the generation failed, in which case `errors` says why."
        ),
    )
    path: str = Field(..., description="Where the file landed; empty when nothing was created.")
    notes: list[str] = Field(
        ...,
        description=(
            "The composer's own open questions -- assumptions it made and gaps it could not "
            "close. Written into the file's prose for review and returned here so a client need "
            "not read the file back."
        ),
    )
    errors: list[str] = Field(
        ...,
        description=("Why the composer could not produce a valid playbook. Non-empty exactly when `created` is false."),
    )
    adopted: bool = Field(
        ...,
        description=(
            "Whether the live library loaded the new file, so it is usable in this process without a restart."
        ),
    )


class PlaybooksRunParams(_Strict):
    name: str
    session_key: str = Field(
        ...,
        description=(
            "The session this run reports to, as its own `channel:chat_id`. Required because a "
            "run's progress and completion announce are addressed to a session, and an RPC call "
            "is an origin nothing else sets one for."
        ),
    )
    params: dict[str, JsonValue] | None = None
    fills: dict[str, JsonValue] | None = None
    confirmed: bool | None = Field(
        None,
        description=(
            "The caller's statement that it already put this run to the user, so the graph-level gate "
            "does not ask a second time. Send it only when a person actually saw the run and agreed."
        ),
    )


class PlaybooksRunResult(_Strict):
    name: str
    kind: Literal["dag", "guidance", "gaps", "questions"] = Field(
        ...,
        description=(
            "`dag`: dispatched, `reply` is the receipt. `guidance`: prompt-mode composition "
            "instructions. `gaps`: nothing was dispatched and `reply` names what is missing. "
            "`questions`: it cannot proceed and `reply` says why."
        ),
    )
    reply: str = Field(
        ...,
        description=(
            "The executor's own answer, verbatim. For a dispatched graph this is the receipt the run id is read out of."
        ),
    )


class OkResult(_Strict):
    ok: bool


class PlaybooksGetResult(_Strict):
    playbook: PlaybookDetail


# ---------------------------------------------------------------------------
# Terminal dialect: the methods the TUI drives that arrived with handlers only
# ---------------------------------------------------------------------------


class ClipboardPasteParams(_Strict):
    pass


class ClipboardPasteResult(_Strict):
    attached: bool
    message: str | None = None
    width: int | None = None
    height: int | None = None
    token_estimate: int | None = None


class CommandDispatchParams(_Strict):
    name: str
    arg: str | None = None


class CommandDispatchResult(_Strict):
    type: str = Field(..., description="`exec` (a shell-style command ran) or `skill` (the name resolved to a skill).")
    output: str | None = None
    name: str | None = None
    message: str | None = None


class DelegationStatusParams(_Strict):
    pass


class DelegationStatusResult(_Strict):
    max_concurrent_children: int
    max_spawn_depth: int
    paused: bool


class DelegationPauseParams(_Strict):
    paused: bool


class DelegationPauseResult(_Strict):
    paused: bool


class InputDetectDropParams(_Strict):
    text: str


class InputDetectDropResult(_Strict):
    matched: bool
    name: str | None = None
    text: str | None = Field(default=None, description="The resolved absolute path when matched.")
    is_image: bool | None = None
    width: int | None = None
    height: int | None = None
    token_estimate: int | None = None


class InputHistoryListParams(_Strict):
    limit: int | None = Field(default=None, description="How many of the newest entries to return; capped at 1000.")


class InputHistoryListResult(_Strict):
    entries: list[str]


class InputHistoryAppendParams(_Strict):
    text: str


class InputHistoryAppendResult(_Strict):
    ok: bool
    appended: bool = Field(..., description="False when the text was blank or repeated the newest entry.")


class SessionInterruptParams(_Strict):
    session_id: str


class SessionInterruptResult(_Strict):
    ok: bool


class ShellExecParams(_Strict):
    command: str


class ShellExecResult(_Strict):
    code: int
    stdout: str
    stderr: str


class ProjectSkillRow(_Strict):
    """One project skill `project_list` found under the chosen folder."""

    name: str
    description: str = ""
    source: str = "project"
    path: str = ""
    always: bool = False
    hub: bool = False
    hub_id: str = ""
    blocked: bool = False


class SkillListRow(_Strict):
    """One `list` row: the skill's name, source and live block state."""

    name: str
    source: str
    blocked: bool


class SkillsManageParams(_Strict):
    action: str = Field(
        ...,
        description="One of list, inspect, search, browse, install, open, block, unblock, project_list.",
    )
    query: str | None = None
    page: int | None = None
    file: str | None = Field(default=None, description="`open`: a file name relative to the skill's directory.")
    project_dir: str | None = Field(
        default=None,
        description="`project_list` / `inspect` / `open`: project directory to discover `.agents/skills` from.",
    )
    include_rows: bool = Field(
        default=False,
        description="`list`: also return `rows`, the per-skill block state; without it the answer stays inside the previously published shape.",
    )


class SkillsManageResult(_Strict):
    skills: dict[str, list[str]] | None = Field(
        default=None,
        description="`list`: skill names grouped by source; the only `list` field unless the request passes `include_rows`.",
    )
    rows: dict[str, list[SkillListRow]] | None = Field(
        default=None,
        description="`list`: rows with name, source and blocked status grouped by source; sent only when the request passes `include_rows`.",
    )
    info: dict[str, JsonValue] | None = Field(
        default=None, description="`inspect`: one skill's metadata, {} when unknown."
    )
    results: list[dict[str, JsonValue]] | None = Field(default=None, description="`search`: matches.")
    items: list[dict[str, JsonValue]] | None = Field(default=None, description="`browse`: one page of the hub.")
    page: int | None = None
    total: int | None = None
    total_pages: int | None = None
    installed: bool | None = Field(default=None, description="`install`.")
    opened: bool | None = Field(default=None, description="`open`.")
    name: str | None = None
    blocked: bool | None = Field(default=None, description="`block`/`unblock`: the state that was written.")
    blocklist: list[str] | None = Field(default=None, description="`block`/`unblock`: the list after the write.")
    project_dir: str | None = Field(default=None, description="`project_list`: resolved project directory.")
    project_skills_enabled: bool | None = Field(
        default=None, description="`project_list`: whether `skillForge.projectSkills.enabled` is currently on."
    )
    project_skills: list[ProjectSkillRow] | None = Field(
        default=None, description="`project_list`: discovered project skill rows."
    )


class SubagentInterruptParams(_Strict):
    subagent_id: str


class SubagentInterruptResult(_Strict):
    found: bool
    subagent_id: str


class SubagentCancelSessionParams(_Strict):
    session_key: str


class SubagentCancelSessionResult(_Strict):
    cancelled: int
    session_key: str


class SubagentCancelInstanceParams(_Strict):
    session_key: str | None = Field(default=None, description="Session lane; omitted addresses the default lane.")
    agent: str
    handle: str


class SubagentCancelInstanceResult(_Strict):
    found: bool
    session_key: str
    agent: str
    handle: str


# ---------------------------------------------------------------------------
# trajectory.* -- the Web trajectory view's read surface
# ---------------------------------------------------------------------------

TrajectoryPhase = Literal["scanning", "ready", "failed"]
TrajectoryStatus = Literal["running", "ok", "error", "cancelled", "unknown"]
TrajectoryTimingBasis = Literal["zero", "span_full", "shared", "not_recorded", "unknown"]
TrajectoryOrigin = Literal["main", "subagent"]
TrajectoryAvailability = Literal[
    "available", "empty", "not_recorded", "missing", "truncated", "unreadable", "unsupported"
]
TrajectoryRenderer = Literal["text", "json", "messages", "key_values", "items", "references"]


class _StrictParams(_Strict):
    """Params models that reject coercion: a string "20" or a bool is not a limit."""

    model_config = ConfigDict(extra="forbid", strict=True)


class TrajectoryStateParams(_StrictParams):
    pass


class TrajectoryStateResult(_Strict):
    enabled: bool
    policy_revision: int
    recording_enabled: bool


class TrajectoryIndexState(_Strict):
    """Where the session index stands; ``scanning`` means an empty list is not yet an answer."""

    phase: TrajectoryPhase
    scanned_bytes: int
    total_bytes: int
    head_truncated: int
    recovering_traces: int
    unresolved_traces: int
    unresolved_dropped: int
    oversized_lines_dropped: int
    preview_pending: int
    failure: str | None = None


class TrajectoryEntry(_Strict):
    """One row of the trajectory view; see raven/trajectory/entries.py."""

    entry_id: str
    revision: int
    kind: str
    span_name: str
    slot: str
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    turn_span_id: str | None = None
    turn_number: int | None = None
    turn_start: bool
    origin: TrajectoryOrigin
    subagent_scope: str | None = None
    opens_subagent_scope: str | None = None
    dispatched_by_subagent_scope: str | None = None
    sort_key: list[JsonValue]
    event_time: str
    preview: str | None = None
    operation_status: TrajectoryStatus
    status_evidence: list[str]
    failure_entry: bool
    integrity: list[str]
    operation_start: str | None = None
    operation_end: str | None = None
    duration_ms: int | None = None
    charged_ms: int | None = None
    timing_basis: TrajectoryTimingBasis
    duration_owner: str | None = None
    meta: dict[str, JsonValue]


class TrajectoryListParams(_StrictParams):
    session_key: str
    cursor: str | None = None
    limit: int = Field(default=200, ge=1, le=500)


class TrajectoryListResult(_Strict):
    epoch: str
    snapshot_revision: int
    entries: list[TrajectoryEntry]
    next_cursor: str | None = None
    index_state: TrajectoryIndexState
    complete: bool


class TrajectoryChangesParams(_StrictParams):
    session_key: str
    epoch: str = Field(min_length=1)
    after_revision: int = Field(ge=0)
    limit: int = Field(default=500, ge=1, le=500)


class TrajectoryRemoved(_Strict):
    entry_id: str
    revision: int
    replaced_by: str | None = None


class TrajectoryChangesResult(_Strict):
    epoch: str
    from_revision: int
    to_revision: int
    upserts: list[TrajectoryEntry]
    removed: list[TrajectoryRemoved]
    has_more: bool
    reset_required: bool
    index_state: TrajectoryIndexState


class TrajectoryDetailParams(_StrictParams):
    session_key: str
    entry_id: str = Field(min_length=1)
    entry_revision: int | None = Field(default=None, ge=0)


class TrajectoryBlockDescriptor(_Strict):
    id: str
    renderer: TrajectoryRenderer
    availability: TrajectoryAvailability
    preview: JsonValue = None
    total_items: int | None = None
    related_operation: str | None = None
    reason: str | None = None


class TrajectoryDetailResult(_Strict):
    session_key: str
    epoch: str
    entry_id: str
    entry_revision: int
    kind: str
    span_name: str
    slot: str
    operation_status: TrajectoryStatus
    status_evidence: list[str]
    failure_entry: bool
    integrity: list[str]
    notes: list[str]
    blocks: list[TrajectoryBlockDescriptor]
    revision_changed: bool
    truncated: bool


class TrajectoryBlockParams(_StrictParams):
    session_key: str
    entry_id: str = Field(min_length=1)
    entry_revision: int = Field(ge=0)
    epoch: str = Field(min_length=1)
    block_id: str = Field(min_length=1)
    cursor: str | None = None


class TrajectoryBlockResult(_Strict):
    entry_id: str
    entry_revision: int
    epoch: str
    block_id: str
    renderer: TrajectoryRenderer
    availability: TrajectoryAvailability
    reason: str | None = None
    data: JsonValue = None
    next_cursor: str | None = None
    total_items: int | None = None
    integrity: list[str]
    truncated: bool


class TrajectoryTurnsParams(_StrictParams):
    session_key: str


class TrajectoryTurn(_Strict):
    """One main-line turn of a session; see raven/trajectory/selection.py."""

    trace_id: str
    number: int
    start: str
    input_preview: str
    in_progress: bool
    stopped_by: str | None = Field(
        None,
        description=(
            "What ended the turn before the model finished on its own: iteration_cap, wall_clock, "
            "stalled_tool, report_now or action_blocked. Absent when nothing did, while the turn is still "
            "running, and when it left the loop by an exception."
        ),
    )
    failure: str | None = Field(
        None,
        description=(
            "What an error turn failed on: a model call's error category, or the kind of reply recovery "
            "could not mend or was switched off for. Absent when the turn did not fail, and when it left "
            "the loop by an exception."
        ),
    )


class TrajectoryTurnsResult(_Strict):
    title: str
    turns: list[TrajectoryTurn]


class TrajectoryExportParams(_StrictParams):
    session_key: str
    trace_ids: list[str]
    file_name: str


class TrajectoryExportResult(_Strict):
    job_id: str


class TrajectoryExportStatusParams(_StrictParams):
    job_id: str


class TrajectoryExportCounts(_Strict):
    spans: int
    artifacts: int
    messages: int


class TrajectoryExportStatusResult(_Strict):
    job_id: str
    state: Literal["running", "done", "failed", "cancelled"]
    phase: Literal["collecting", "writing", "done"]
    file_name: str
    download_url: str | None = None
    size_bytes: int | None = None
    counts: TrajectoryExportCounts | None = None
    error: str | None = None


class TrajectoryExportCancelParams(_StrictParams):
    job_id: str


class TrajectoryExportCancelResult(_Strict):
    ok: bool


class BugReportProblem(_Strict):
    description: str
    expected: str = ""
    actual: str = ""
    severity: Literal["", "low", "medium", "high", "critical"] = ""
    steps: str = ""
    reporter: str = ""


class BugReportProbeParams(_StrictParams):
    pass


class BugReportProbeResult(_Strict):
    reachable: bool
    target: str
    reason: str


class BugReportStartParams(_StrictParams):
    session_key: str
    trace_ids: list[str]
    problem: BugReportProblem


class BugReportStartResult(_Strict):
    report_id: str


class BugReportStatusParams(_StrictParams):
    report_id: str


class BugReportFailure(_Strict):
    message: str
    retryable: bool
    status: int | None = None


class BugReportHistory(_Strict):
    state: Literal["on", "off", "corrupt", "unavailable"]
    auto_kept: int
    auto_redacted: int
    warning: str | None = None


class BugReportSource(_Strict):
    label: str
    count: int


class BugReportItem(_Strict):
    """One Review Item still to decide: the value in full, which is what the reader
    decides on, and its masked sample. A confirmed item, replaced whatever the
    reader says, has no value of its own and shows its replacement."""

    id: str
    kind: Literal["suspected", "confirmed"]
    category: str
    value: str
    masked_sample: str
    count: int
    sources: list[BugReportSource]
    linked: list[str]
    hint: Literal["kept", "redacted"] | None = None


class BugReportSummary(_Strict):
    classification: Literal["clean", "needs_review"]
    warnings: list[str]
    size_bytes: int | None = None
    auto_replaced: int
    kept: int
    redacted: int
    acknowledged: int
    completeness: str


class BugReportReceipt(_Strict):
    receipt_id: str
    duplicate: bool


class BugReportStatusResult(_Strict):
    report_id: str
    bug_report_id: str | None = None
    phase: Literal[
        "collecting", "deciding", "finishing", "ready", "uploading", "uploaded", "upload_failed", "failed", "cancelled"
    ]
    error: BugReportFailure | None = None
    history: BugReportHistory
    items: list[BugReportItem] | None = None
    summary: BugReportSummary | None = None
    receipt: BugReportReceipt | None = None
    record_dir: str | None = None


class BugReportItemParams(_StrictParams):
    report_id: str
    item_id: str


class BugReportContextGroup(_Strict):
    label: str
    text: str
    spans: list[list[int]]
    count: int


class BugReportItemResult(_Strict):
    groups: list[BugReportContextGroup]
    total_groups: int


class BugReportDecision(_Strict):
    item_id: str
    action: Literal["kept", "redacted"]


class BugReportDecideParams(_StrictParams):
    report_id: str
    decisions: list[BugReportDecision]
    acknowledged: list[str]


class BugReportUploadParams(_StrictParams):
    report_id: str
    risk_accepted: bool


class BugReportRetryParams(_StrictParams):
    report_id: str


class BugReportCancelParams(_StrictParams):
    report_id: str


class BugReportOkResult(_Strict):
    ok: bool


# ---------------------------------------------------------------------------
# imported.* -- packages read back in as read-only Imported Sessions
# ---------------------------------------------------------------------------


class ImportedUploadParams(_StrictParams):
    name: str = Field(..., description="The file name the package was picked under; only its last segment is kept.")
    content_b64: str = Field(..., description="The whole package, base64; at most the upload channel's limit decoded.")
    force: bool = Field(
        default=False,
        description="Import a second copy of a package already imported, instead of answering with that one.",
    )


class ImportedUploadResult(_Strict):
    status: str = Field(
        ...,
        description=(
            "'imported', or 'duplicate' when the same bytes were imported before; a duplicate writes "
            "nothing and every other field describes the copy already there."
        ),
    )
    session_key: str = Field(..., description="imported:<id>, the key session.* and trajectory.* take.")
    title: str
    kind: str = Field(..., description="'export', 'bugreport' or 'report'.")
    source_name: str
    imported_at: str = Field(..., description="When it was imported, ISO 8601 in UTC.")


class HarnessListParams(_StrictParams):
    pass


class HarnessDatasetParams(_StrictParams):
    id: str


class HarnessDataset(_Strict):
    id: str
    filename: str
    bytes: int
    development: int
    heldout: int
    ready: bool


class HarnessEvaluationSettings(_Strict):
    concurrency: int = Field(ge=1, le=16)
    task_timeout_s: int = Field(ge=1, le=3600)
    repair_targets_per_round: int = Field(ge=1, le=8)
    retest_interval: int = Field(ge=1, le=50)
    retest_trials: int = Field(ge=1, le=10)


class HarnessStartParams(_StrictParams):
    catalog_dataset: str | None = None
    physics_mcq: bool = False
    evaluation: HarnessEvaluationSettings | None = None
    model: Literal["deepseek", "mixed"] | None = None
    strong_model: str | None = None
    weak_model: str | None = None
    mode: Literal["smoke", "standard"]
    tasks: list[str] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list, max_length=64)
    goal: str = Field("", max_length=16000)
    max_rounds: int | None = Field(None, ge=1, le=50)
    optimization_goal: str = Field("", max_length=4000)
    candidates: int = Field(3, ge=1, le=8)
    tool_iterations: int | None = Field(None, ge=2, le=200)
    train_limit: int = Field(12, ge=1)
    dev_limit: int = Field(6, ge=0)


class HarnessCounts(_Strict):
    train: int
    dev: int


class HarnessEvent(_Strict):
    phase: str
    at: float
    round_index: int | None = None


class HarnessCoachMessage(_Strict):
    id: str
    kind: Literal["question", "direction", "goal"]
    text: str
    reply: str | None = None
    target_round: int | None = None
    read_round: int | None = None


class HarnessCoachResult(_Strict):
    messages: list[HarnessCoachMessage]
    next_round: int | None = None


class HarnessCoachSendParams(_StrictParams):
    expected_round: int | None = Field(None, ge=1, le=50)
    id: str
    request_id: str = Field(min_length=1, max_length=100)
    kind: Literal["question", "direction", "goal"]
    text: str = Field(min_length=1, max_length=4000)


class HarnessTryParams(_StrictParams):
    id: str


class HarnessChatOpenResult(_Strict):
    id: str
    title: str


class HarnessInstallResult(_Strict):
    name: str


class HarnessJobResult(_Strict):
    id: str


class HarnessLaunchResult(HarnessJobResult):
    chat: HarnessChatOpenResult | None = None


class HarnessTrial(_Strict):
    task: str
    passed: bool


class HarnessExample(_Strict):
    task: str
    before: str | None = None
    after: str | None = None
    result: str


class HarnessRoundReport(_Strict):
    optimization_goal: str | None = None
    compared_candidate: str | None = None
    index: int
    outcome: str
    candidates: int
    version: str
    before: float | None = None
    after: float | None = None
    heldout: float | None = None
    reason: str | None = None
    finished: float | None = None
    duration: float | None = None
    examples: list[HarnessExample]


class HarnessEstimate(_Strict):
    low: int
    high: int
    basis: str


class HarnessBatch(_Strict):
    name: str
    completed: int
    total: int
    round: int
    updated: float


class HarnessGoalPreviewParams(_StrictParams):
    model: str
    task: str = Field(max_length=16000)
    goal: str = Field(max_length=4000)
    files: list[str] = Field(default_factory=list, max_length=64)


class HarnessGoalPreviewResult(_Strict):
    goal: str


class HarnessSampleParams(_StrictParams):
    id: str
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    round_index: int = Field(ge=1, le=50)
    task: str = Field("", max_length=16000)
    files: list[str] = Field(default_factory=list, max_length=64)
    compare: bool = False


class HarnessSample(_Strict):
    id: str
    phase: str
    created: float
    round_index: int
    version: str
    task: str
    files: list[str]
    compare: bool
    model: str
    output: str | None = None
    baseline: str | None = None
    output_error: str | None = None
    baseline_error: str | None = None
    error: str | None = None


class HarnessInspectResult(_Strict):
    samples: list[HarnessSample] = Field(default_factory=list)
    rounds: list[HarnessRoundReport]
    eta: HarnessEstimate | None = None
    command: str | None = None
    stop_after: int | None = None
    batch: HarnessBatch | None = None


class HarnessControlParams(_StrictParams):
    id: str
    action: Literal["pause", "resume", "stop", "after_round", "undo_after"]


class HarnessForkParams(_StrictParams):
    id: str
    round_index: int = Field(ge=1)
    max_rounds: int = Field(ge=1, le=50)
    optimization_goal: str = Field("", max_length=4000)


class HarnessRoundScore(_Strict):
    round_index: int
    score: float


class HarnessProgress(_Strict):
    round_scores: list[HarnessRoundScore] = Field(default_factory=list)
    updated: float | None = None
    stage: str | None = None
    round_index: int | None = None
    baseline_trials: int | None = None
    baseline_valid: int | None = None
    baseline_score: float | None = None
    pool_size: int | None = None
    missing_dependency: str | None = None


class HarnessRun(_Strict):
    catalog_dataset: str | None = None
    physics_mcq: bool = False
    evaluation: HarnessEvaluationSettings | None = None
    controls: bool = False
    parent_run: str | None = None
    parent_round: int | None = None
    parent_version: str | None = None
    attempt_name: str | None = None
    previous_attempt: str | None = None
    coach_enabled: bool = False
    optimization_goal: str | None = None
    tool_iterations: int | None = None
    candidates: int | None = None
    timeline: list[HarnessEvent] = Field(default_factory=list)
    progress: HarnessProgress | None = None
    attempt_started: float | None = None
    id: str
    phase: str
    model: str
    strong_model: str
    weak_model: str
    mode: str
    train: list[str]
    dev: list[str]
    created: float
    finished: float | None = None
    base: str | None = None
    selected: str | None = None
    baseline: float | None = None
    valid: int | None = None
    score: float | None = None
    heldout: float | None = None
    changed: list[str] | None = None
    sha256: str | None = None
    installed_agent: str | None = None
    dataset: str | None = None
    files: list[str] | None = None
    goal: str | None = None
    output: str | None = None
    max_rounds: int | None = None
    rounds: int | None = None
    trial: HarnessTrial | None = None
    error: str | None = None


class HarnessListResult(_Strict):
    catalog: list[HarnessDataset] = Field(default_factory=list)
    available: HarnessCounts | None = None
    setup: str
    models: list[str]
    runs: list[HarnessRun]


METHOD_MODELS: dict[str, tuple[type[BaseModel], type[BaseModel]]] = {
    # knowledge.* -- bases and their documents, served by the in-process engine
    "knowledge.status": (KnowledgeStatusParams, KnowledgeStatusResult),
    "knowledge.bases.list": (KnowledgeBasesListParams, KnowledgeBasesListResult),
    "knowledge.bases.create": (KnowledgeBasesCreateParams, KnowledgeBasesCreateResult),
    "knowledge.bases.rename": (KnowledgeBasesRenameParams, KnowledgeBasesRenameResult),
    "knowledge.bases.settings": (KnowledgeBasesSettingsParams, KnowledgeBasesSettingsResult),
    "knowledge.bases.delete": (KnowledgeBasesDeleteParams, KnowledgeBasesDeleteResult),
    "knowledge.documents.list": (KnowledgeDocumentsListParams, KnowledgeDocumentsListResult),
    "knowledge.documents.add": (KnowledgeDocumentsAddParams, KnowledgeDocumentsAddResult),
    "knowledge.documents.add_note": (KnowledgeDocumentsAddNoteParams, KnowledgeDocumentsAddNoteResult),
    "knowledge.documents.update_note": (
        KnowledgeDocumentsUpdateNoteParams,
        KnowledgeDocumentsUpdateNoteResult,
    ),
    "knowledge.documents.add_url": (KnowledgeDocumentsAddUrlParams, KnowledgeDocumentsAddUrlResult),
    "knowledge.documents.index": (KnowledgeDocumentsIndexParams, KnowledgeDocumentsIndexResult),
    "knowledge.documents.move": (KnowledgeDocumentsMoveParams, KnowledgeDocumentsMoveResult),
    "knowledge.folders.list": (KnowledgeFoldersListParams, KnowledgeFoldersListResult),
    "knowledge.folders.create": (KnowledgeFoldersCreateParams, KnowledgeFoldersCreateResult),
    "knowledge.folders.rename": (KnowledgeFoldersRenameParams, KnowledgeFoldersRenameResult),
    "knowledge.folders.delete": (KnowledgeFoldersDeleteParams, KnowledgeFoldersDeleteResult),
    "knowledge.documents.delete": (KnowledgeDocumentsDeleteParams, KnowledgeDocumentsDeleteResult),
    "knowledge.documents.chunks": (KnowledgeDocumentsChunksParams, KnowledgeDocumentsChunksResult),
    "knowledge.documents.pages": (KnowledgeDocumentsPagesParams, KnowledgeDocumentsPagesResult),
    "knowledge.chunks.switch": (KnowledgeChunksSwitchParams, KnowledgeChunksSwitchResult),
    "knowledge.chunks.delete": (KnowledgeChunksDeleteParams, KnowledgeChunksDeleteResult),
    "knowledge.chunks.create": (KnowledgeChunksCreateParams, KnowledgeChunksCreateResult),
    "knowledge.chunks.update": (KnowledgeChunksUpdateParams, KnowledgeChunksUpdateResult),
    "knowledge.search": (KnowledgeSearchParams, KnowledgeSearchResult),
    # playbooks.* -- the stored library, read-only
    "playbooks.list": (PlaybooksListParams, PlaybooksListResult),
    "playbooks.get": (PlaybooksGetParams, PlaybooksGetResult),
    "playbooks.credentials.get": (PlaybooksCredentialsGetParams, PlaybooksCredentialsGetResult),
    "playbooks.credentials.set": (PlaybooksCredentialsSetParams, OkResult),
    "playbooks.credentials.clear": (PlaybooksCredentialsClearParams, OkResult),
    "playbooks.oauth.authorize": (PlaybooksOauthAuthorizeParams, PlaybooksOauthAuthorizeResult),
    "playbooks.oauth.clear": (PlaybooksOauthClearParams, OkResult),
    "playbooks.set_enabled": (PlaybooksSetEnabledParams, PlaybooksSetEnabledResult),
    "playbooks.validate": (PlaybooksValidateParams, PlaybooksValidateResult),
    "playbooks.delete": (PlaybooksDeleteParams, PlaybooksDeleteResult),
    "playbooks.draft": (PlaybooksDraftParams, PlaybooksDraftResult),
    "playbooks.draft_save": (PlaybooksDraftSaveParams, PlaybooksDraftSaveResult),
    "playbooks.draft_discard": (PlaybooksDraftDiscardParams, PlaybooksDraftDiscardResult),
    "playbooks.run": (PlaybooksRunParams, PlaybooksRunResult),
    "playbooks.create": (PlaybooksCreateParams, PlaybooksCreateResult),
    # playbooks.stints.* -- the multi-round runs a `mode: stint` playbook started
    "playbooks.stints.list": (PlaybooksStintsListParams, PlaybooksStintsListResult),
    "playbooks.stints.get": (PlaybooksStintsGetParams, StintDetail),
    "playbooks.stints.stop": (PlaybooksStintsStopParams, StintDetail),
    "playbooks.stints.pause": (PlaybooksStintsPauseParams, StintDetail),
    "playbooks.stints.resume": (PlaybooksStintsResumeParams, StintTakeUp),
    "playbooks.stints.extend": (PlaybooksStintsExtendParams, StintTakeUp),
    "playbooks.stints.answer": (PlaybooksStintsAnswerParams, StintDetail),
    # plughub.* / plug.* / skillhub.* — the market
    "plughub.search": (PlughubSearchParams, PlughubSearchResult),
    "plughub.detail": (PlughubDetailParams, PlughubDetailResult),
    "plug.install": (PlugInstallParams, PlugInstallResult),
    "plug.remove": (PlugRemoveParams, PlugRemoveResult),
    "plug.toggle": (PlugToggleParams, PlugToggleResult),
    "plug.auth": (PlugAuthParams, PlugAuthResult),
    "plug.retry": (PlugRetryParams, PlugRetryResult),
    "plug.revoke": (PlugRevokeParams, PlugRevokeResult),
    "plug.configure": (PlugConfigureParams, PlugConfigureResult),
    "agent_plugins.list": (AgentPluginsListParams, AgentPluginsListResult),
    "agent_plugins.set_mcp": (AgentPluginsSetMcpParams, AgentPluginsSetMcpResult),
    "skillhub.search": (SkillhubSearchParams, SkillhubSearchResult),
    "skillhub.detail": (SkillhubDetailParams, SkillhubDetailResult),
    "skillhub.install": (SkillhubInstallParams, SkillhubInstallResult),
    "skillhub.remove": (SkillhubRemoveParams, SkillhubRemoveResult),
    # session.*
    "session.list": (SessionListParams, SessionListResult),
    "session.search": (SessionSearchParams, SessionSearchResult),
    "session.get": (SessionGetParams, SessionGetResult),
    "session.create": (SessionCreateParams, SessionCreateResult),
    "session.resume": (SessionResumeParams, SessionResumeResult),
    "session.delete": (SessionDeleteParams, SessionDeleteResult),
    "session.most_recent": (SessionMostRecentParams, SessionMostRecentResult),
    "session.title": (SessionTitleParams, SessionTitleResult),
    "session.pin": (SessionPinParams, SessionPinResult),
    "session.archive": (SessionArchiveParams, SessionArchiveResult),
    "session.clear": (SessionClearParams, SessionClearResult),
    "session.undo": (SessionUndoParams, SessionUndoResult),
    "session.export": (SessionExportParams, SessionExportResult),
    "session.history": (SessionHistoryParams, SessionHistoryResult),
    "session.close": (SessionCloseParams, SessionCloseResult),
    "session.branch": (SessionBranchParams, SessionBranchResult),
    "session.compress": (SessionCompressParams, SessionCompressResult),
    "session.usage": (SessionUsageParams, SessionUsageResult),
    "session.status": (SessionStatusParams, SessionStatusResult),
    "session.set_knowledge": (SessionSetKnowledgeParams, SessionSetKnowledgeResult),
    "session.set_harness": (SessionSetHarnessParams, SessionSetHarnessResult),
    "session.set_mode": (SessionSetModeParams, SessionSetModeResult),
    "session.set_effort": (SessionSetEffortParams, SessionSetEffortResult),
    # ext.list / cron.* / settings.* / channels.status / fs.* -- the console
    "ext.list": (ExtListParams, ExtListResult),
    "cron.list": (CronListParams, CronListResult),
    "cron.save": (CronSaveParams, CronSaveResult),
    "cron.delete": (CronDeleteParams, CronDeleteResult),
    "cron.set_enabled": (CronSetEnabledParams, CronSetEnabledResult),
    "cron.run_now": (CronRunNowParams, CronRunNowResult),
    "cron.runs": (CronRunsParams, CronRunsResult),
    "settings.get": (SettingsGetParams, SettingsGetResult),
    "settings.set": (SettingsSetParams, SettingsSetResult),
    "settings.usage": (SettingsUsageParams, SettingsUsageResult),
    "settings.everos": (SettingsEverosParams, SettingsEverosResult),
    "settings.everosSet": (SettingsEverosSetParams, SettingsEverosSetResult),
    "settings.everos_set": (SettingsEverosSetParams, SettingsEverosSetResult),
    "settings.everosCloud": (SettingsEverosCloudParams, SettingsEverosCloudResult),
    "clipboard.paste": (ClipboardPasteParams, ClipboardPasteResult),
    "command.dispatch": (CommandDispatchParams, CommandDispatchResult),
    "delegation.status": (DelegationStatusParams, DelegationStatusResult),
    "delegation.pause": (DelegationPauseParams, DelegationPauseResult),
    "input.detect_drop": (InputDetectDropParams, InputDetectDropResult),
    "input.history.list": (InputHistoryListParams, InputHistoryListResult),
    "input.history.append": (InputHistoryAppendParams, InputHistoryAppendResult),
    "session.interrupt": (SessionInterruptParams, SessionInterruptResult),
    "shell.exec": (ShellExecParams, ShellExecResult),
    "skills.manage": (SkillsManageParams, SkillsManageResult),
    "subagent.interrupt": (SubagentInterruptParams, SubagentInterruptResult),
    "subagent.cancel_session": (SubagentCancelSessionParams, SubagentCancelSessionResult),
    "subagent.cancel_instance": (SubagentCancelInstanceParams, SubagentCancelInstanceResult),
    "channels.status": (ChannelsStatusParams, ChannelsStatusResult),
    "channels.configure": (ChannelsConfigureParams, ChannelsConfigureResult),
    "channels.qr": (ChannelsQrParams, ChannelsQrResult),
    "fs.list": (FsListParams, FsListResult),
    "fs.dirs": (FsDirsParams, FsDirsResult),
    "fs.pick_dir": (FsPickDirParams, FsPickDirResult),
    "fs.read": (FsReadParams, FsReadResult),
    "fs.upload": (FsUploadParams, FsUploadResult),
    "deck.templates.list": (DeckTemplatesListParams, DeckTemplatesListResult),
    "deck.templates.pages": (DeckTemplatesPagesParams, DeckTemplatesPagesResult),
    # The upload's own result: a picked template sits under uploads as an attachment would.
    "deck.templates.pick": (DeckTemplatesPickParams, FsUploadResult),
    "fs.reveal": (FsRevealParams, FsRevealResult),
    "fs.open": (FsOpenParams, FsOpenResult),
    "deliverables.list": (DeliverablesListParams, DeliverablesListResult),
    # memory.*
    "memory.stats": (MemoryStatsParams, MemoryStatsResult),
    "memory.list": (MemoryListParams, MemoryListResult),
    "memory.startLocal": (MemoryStartLocalParams, MemoryStartLocalResult),
    "memory.switchStatus": (MemorySwitchStatusParams, MemorySwitchStatusResult),
    "memory.applyRuntime": (MemoryApplyRuntimeParams, MemoryApplyRuntimeResult),
    # trajectory.* -- the Web trajectory view
    "trajectory.state": (TrajectoryStateParams, TrajectoryStateResult),
    "trajectory.list": (TrajectoryListParams, TrajectoryListResult),
    "trajectory.changes": (TrajectoryChangesParams, TrajectoryChangesResult),
    "trajectory.detail": (TrajectoryDetailParams, TrajectoryDetailResult),
    "trajectory.block": (TrajectoryBlockParams, TrajectoryBlockResult),
    "harness.dataset.download": (HarnessDatasetParams, HarnessDataset),
    "harness.list": (HarnessListParams, HarnessListResult),
    "harness.start": (HarnessStartParams, HarnessLaunchResult),
    "harness.goal.preview": (HarnessGoalPreviewParams, HarnessGoalPreviewResult),
    "harness.sample.start": (HarnessSampleParams, HarnessJobResult),
    "harness.run.inspect": (HarnessTryParams, HarnessInspectResult),
    "harness.run.control": (HarnessControlParams, HarnessJobResult),
    "harness.run.fork": (HarnessForkParams, HarnessLaunchResult),
    "harness.chat.open": (HarnessTryParams, HarnessChatOpenResult),
    "harness.coach.read": (HarnessTryParams, HarnessCoachResult),
    "harness.coach.send": (HarnessCoachSendParams, HarnessCoachResult),
    "harness.try": (HarnessTryParams, HarnessJobResult),
    "harness.install": (HarnessTryParams, HarnessInstallResult),
    "trajectory.turns": (TrajectoryTurnsParams, TrajectoryTurnsResult),
    "trajectory.export": (TrajectoryExportParams, TrajectoryExportResult),
    "trajectory.export_status": (TrajectoryExportStatusParams, TrajectoryExportStatusResult),
    "trajectory.export_cancel": (TrajectoryExportCancelParams, TrajectoryExportCancelResult),
    # bugreport.* -- the web page's bug report, held as a Report Session
    "bugreport.probe": (BugReportProbeParams, BugReportProbeResult),
    "bugreport.start": (BugReportStartParams, BugReportStartResult),
    "bugreport.status": (BugReportStatusParams, BugReportStatusResult),
    "bugreport.item": (BugReportItemParams, BugReportItemResult),
    "bugreport.decide": (BugReportDecideParams, BugReportOkResult),
    "bugreport.upload": (BugReportUploadParams, BugReportOkResult),
    "bugreport.retry_upload": (BugReportRetryParams, BugReportOkResult),
    "bugreport.cancel": (BugReportCancelParams, BugReportOkResult),
    "imported.upload": (ImportedUploadParams, ImportedUploadResult),
    # the round-trip answer sinks
    "approval.respond": (ApprovalRespondParams, ApprovalRespondResult),
    "approval.revoke": (ApprovalRevokeParams, ApprovalRevokeResult),
    "approval.pending": (ApprovalPendingParams, ApprovalPendingResult),
    "credential.submit": (CredentialSubmitParams, CredentialSubmitResult),
    "credential.skip": (CredentialSkipParams, CredentialSkipResult),
    "credential.pending": (CredentialPendingParams, CredentialPendingResult),
    "clarify.respond": (ClarifyRespondParams, ClarifyRespondResult),
    "confirm.respond": (ConfirmRespondParams, ConfirmRespondResult),
    # slash routing and completion
    "slash.exec": (SlashExecParams, SlashExecResult),
    "complete.slash": (CompleteSlashParams, CompleteSlashResult),
    "complete.path": (CompletePathParams, CompletePathResult),
    "terminal.resize": (TerminalResizeParams, TerminalResizeResult),
    # turn.*
    "turn.send": (TurnSendParams, TurnSendResult),
    "turn.subscribe": (TurnSubscribeParams, TurnSubscribeResult),
    "turn.unsubscribe": (TurnUnsubscribeParams, TurnUnsubscribeResult),
    "turn.cancel": (TurnCancelParams, TurnCancelResult),
    # mcp.*
    "mcp.list": (McpListParams, McpListResult),
    "mcp.test": (McpTestParams, McpTestResult),
    "mcp.tools": (McpToolsParams, McpToolsResult),
    # skill.*
    "skill.list": (SkillListParams, SkillListResult),
    "skill.pin": (SkillPinParams, SkillPinResult),
    "skill.unpin": (SkillUnpinParams, SkillUnpinResult),
    # model.*
    "model.options": (ModelOptionsParams, ModelOptionsResult),
    "model.set_protocol": (ModelSetProtocolParams, ModelSetProtocolResult),
    "model.save_key": (ModelSaveKeyParams, ModelSaveKeyResult),
    "model.disconnect": (ModelDisconnectParams, ModelDisconnectResult),
    "model.reveal_key": (ModelRevealKeyParams, ModelRevealKeyResult),
    "model.check_key": (ModelCheckKeyParams, ModelCheckKeyResult),
    "model.add_model": (ModelAddModelParams, ModelAddModelResult),
    "model.add_models": (ModelAddModelsParams, ModelAddModelsResult),
    "model.set_fields": (ModelSetFieldsParams, ModelSetFieldsResult),
    "model.oauth_login": (ModelOauthLoginParams, ModelOauthLoginResult),
    "model.fetch_models": (ModelFetchModelsParams, ModelFetchModelsResult),
    "model.remove_model": (ModelRemoveModelParams, ModelRemoveModelResult),
    "model.endpoints": (ModelEndpointsParams, ModelEndpointsResult),
    "model.add_endpoint": (ModelAddEndpointParams, ModelAddEndpointResult),
    "model.remove_endpoint": (ModelRemoveEndpointParams, ModelRemoveEndpointResult),
    # config.*
    "config.get": (ConfigGetParams, ConfigGetResult),
    "config.set": (ConfigSetParams, ConfigSetResult),
    "config.unset": (ConfigUnsetParams, ConfigUnsetResult),
    # subagent.* -- handed-off calls (singular; not the plural below)
    "subagent.list": (SubagentListParams, SubagentListResult),
    "subagent.context": (SubagentContextParams, SubagentContextResult),
    # subagents.*
    "subagents.list": (SubagentsListParams, SubagentsListResult),
    "subagents.presets": (SubagentsPresetsParams, SubagentsPresetsResult),
    "subagents.add": (SubagentsAddParams, SubagentsAddResult),
    "subagents.update": (SubagentsUpdateParams, SubagentsUpdateResult),
    "subagents.remove": (SubagentsRemoveParams, SubagentsRemoveResult),
    "subagents.build": (SubagentsBuildParams, SubagentsBuildResult),
    "subagents.toggle": (SubagentsToggleParams, SubagentsToggleResult),
    "subagents.probe": (SubagentsProbeParams, SubagentsProbeResult),
    "subagents.test": (SubagentsTestParams, SubagentsTestResult),
    "subagents.test_cancel": (SubagentsTestCancelParams, SubagentsTestCancelResult),
    "subagents.refresh_models": (SubagentsRefreshModelsParams, SubagentsRefreshModelsResult),
    "machines.list": (MachinesListParams, MachinesListResult),
    "machines.add": (MachinesAddParams, MachinesAddResult),
    "machines.install_node": (MachinesInstallNodeParams, MachinesInstallNodeResult),
    "machines.doctor": (MachinesDoctorParams, MachinesDoctorResult),
    "machines.remove": (MachinesRemoveParams, MachinesRemoveResult),
    "machines.local_keys": (MachinesLocalKeysParams, MachinesLocalKeysResult),
    # subagents.instance*
    "subagents.instances": (SubagentsInstancesParams, SubagentsInstancesResult),
    "subagents.instance.create": (SubagentsInstanceCreateParams, SubagentsInstanceCreateResult),
    "subagents.instance.history": (SubagentsInstanceHistoryParams, SubagentsInstanceHistoryResult),
    "subagents.instance.forget": (SubagentsInstanceForgetParams, SubagentsInstanceForgetResult),
    "subagents.instance.steer": (SubagentsInstanceSteerParams, SubagentsInstanceSteerResult),
    "subagents.instance.set_mode": (SubagentsInstanceSetModeParams, SubagentsInstanceSetModeResult),
    "subagents.instance.set_model": (SubagentsInstanceSetModelParams, SubagentsInstanceSetModelResult),
    # system.*
    "system.hello": (SystemHelloParams, SystemHelloResult),
    "system.logs": (SystemLogsParams, SystemLogsResult),
    "system.ping": (SystemPingParams, SystemPingResult),
    "system.version": (SystemVersionParams, SystemVersionResult),
    "system.upgrade": (SystemUpgradeParams, SystemUpgradeResult),
    # cli.* / setup.* / reload.* / commands.*
    "cli.dispatch": (CliDispatchParams, CliResult),
    "setup.status": (SetupStatusParams, SetupStatusResult),
    "reload.mcp": (ReloadMcpParams, ReloadMcpResult),
    "commands.catalog": (CommandsCatalogParams, CommandsCatalogResponse),
    # import.* -- the onboarding wizard's data-sync step
    "import.scan": (ImportScanParams, ImportScanResult),
    "import.run": (ImportRunParams, ImportRunResult),
    "import.status": (ImportStatusParams, ImportStatusResult),
    "import.stop": (ImportStopParams, ImportStopResult),
    # hermes-only stubs
    "voice.toggle": (VoiceToggleParams, StubResult),
    "browser.manage": (BrowserManageParams, StubResult),
    "spawn_tree.save": (SpawnTreeSaveParams, StubResult),
    "spawn_tree.list": (SpawnTreeListParams, StubResult),
    "spawn_tree.load": (SpawnTreeLoadParams, StubResult),
    "process.stop": (ProcessStopParams, StubResult),
    "rollback.list": (RollbackListParams, StubResult),
    "rollback.diff": (RollbackDiffParams, StubResult),
    "rollback.restore": (RollbackRestoreParams, StubResult),
    "tools.configure": (ToolsConfigureParams, StubResult),
    "voice.record": (VoiceRecordParams, StubResult),
    "session.save": (SessionSaveParams, StubResult),
    "session.steer": (SessionSteerParams, StubResult),
    "skills.reload": (SkillsReloadParams, StubResult),
    "reload.env": (ReloadEnvParams, StubResult),
    "sudo.respond": (SudoRespondParams, StubResult),
    "secret.respond": (SecretRespondParams, StubResult),
    "image.attach": (ImageAttachParams, StubResult),
    "prompt.submit": (PromptSubmitParams, StubResult),
    "prompt.background": (PromptBackgroundParams, StubResult),
    # browser.* -- the shared page
    "browser.state": (BrowserStateParams, BrowserStateResult),
    "browser.open": (BrowserOpenParams, BrowserOpenResult),
    "browser.tabs": (BrowserTabsParams, BrowserTabsResult),
    "browser.frame": (BrowserFrameParams, BrowserFrameResult),
    "browser.read": (BrowserReadParams, BrowserReadResult),
    "browser.input": (BrowserInputParams, BrowserInputResult),
    "browser.mode": (BrowserModeParams, BrowserModeResult),
    "browser.close": (BrowserCloseParams, BrowserCloseResult),
    "browser.watch": (BrowserWatchParams, BrowserWatchResult),
    # dag.*
    "dag.get": (DagGetParams, DagGetResult),
    "dag.node": (DagNodeParams, DagNodeResult),
    "tasks.list": (TasksListParams, TasksListResult),
    "tasks.board": (TasksBoardParams, TasksBoardResult),
    "tasks.boards": (TasksBoardsParams, TasksBoardsResult),
    "tasks.set_group_status": (TasksSetGroupStatusParams, TasksSetGroupStatusResult),
    "tasks.ignore_question": (TasksIgnoreQuestionParams, TasksIgnoreQuestionResult),
}

__all__ = [
    # public types
    "SessionInfo",
    "SessionListItem",
    "SessionMessage",
    "McpServerInfo",
    "McpToolInfo",
    "SkillInfo",
    "SubagentRow",
    "DirectTarget",
    "InstanceRow",
    "DirectTurn",
    "ModelOptionProvider",
    "ProviderEndpointInfo",
    "TurnUsage",
    "CliResult",
    "StubResult",
    "CommandsCatalogResponse",
    "ConfigUnsetParams",
    "ConfigUnsetResult",
    "TurnEvent",
    "SessionMostRecentParams",
    "SessionMostRecentResult",
    "SessionTitleParams",
    "SessionTitleResult",
    "SessionArchiveParams",
    "SessionArchiveResult",
    "SessionClearParams",
    "SessionClearResult",
    "SessionUndoParams",
    "SessionUndoResult",
    "SessionExportParams",
    "SessionExportResult",
    "SessionUsageParams",
    "SessionUsageResult",
    "MessageStartEvent",
    "SessionNamingEndedEvent",
    "SessionNamingEndedPayload",
    "SessionTitledEvent",
    "SessionTitledPayload",
    "EpisodeStartEvent",
    "NoticeEvent",
    "NoticePayload",
    "TokenDeltaEvent",
    "ThinkingDeltaEvent",
    "ToolStartEvent",
    "ToolProgressEvent",
    "ToolCompleteEvent",
    "FileChange",
    "MessageCompleteEvent",
    "ErrorEvent",
    "CronDeliveredEvent",
    "CronDeliveredPayload",
    "DagRunStartedEvent",
    "DagRunStartedPayload",
    "DagNodeUpdatedEvent",
    "DagNodeUpdatedPayload",
    "DagRunReplannedEvent",
    "DagRunReplannedPayload",
    "DagRunCompletedEvent",
    "DagRunCompletedPayload",
    "DagGetParams",
    "DagGetResult",
    "DagNodeParams",
    "DagNodeResult",
    "DagRunSnapshot",
    "DagNodeDetail",
    # market
    "McpSnapshot",
    "PlugAuthParams",
    "PlugAuthResult",
    "PlugInstallParams",
    "PlugInstallResult",
    "PlugLedger",
    "PlugRemoveParams",
    "PlugRemoveResult",
    "PlugToggleParams",
    "PlugToggleResult",
    "AgentPluginServerRow",
    "AgentPluginMcpRow",
    "AgentPluginRow",
    "AgentPluginProblem",
    "AgentPluginsListParams",
    "AgentPluginsListResult",
    "AgentPluginsSetMcpParams",
    "AgentPluginsSetMcpResult",
    "PlughubCatalogItem",
    "PlughubDetailParams",
    "PlughubDetailResult",
    "PlughubSearchParams",
    "PlughubSearchResult",
    # skillhub
    "SkillhubDetailParams",
    "SkillhubInstallParams",
    "SkillhubDetailResult",
    "SkillhubInstallResult",
    "SkillhubItem",
    "SkillhubRemoveParams",
    "SkillhubRemoveResult",
    "SkillhubSearchParams",
    "SkillhubSearchResult",
    "SkillhubSubscores",
    "CronMissedEvent",
    "MediaEvent",
    "MediaItem",
    "MediaPayload",
    "CronMissedItem",
    "CronMissedPayload",
    # playbooks
    "PlaybookCarried",
    "PlaybookCheck",
    "PlaybookDetail",
    "PlaybookRole",
    "PlaybookStint",
    "PlaybookNode",
    "PlaybookNodeShape",
    "PlaybookWorker",
    "PlaybookWorkerShape",
    "PlaybookParam",
    "PlaybookRow",
    "PlaybooksGetParams",
    "PlaybooksGetResult",
    "PlaybooksListParams",
    "PlaybooksListResult",
    # trajectory
    "TrajectoryAvailability",
    "TrajectoryBlockDescriptor",
    "TrajectoryBlockParams",
    "TrajectoryBlockResult",
    "TrajectoryChangesParams",
    "TrajectoryChangesResult",
    "TrajectoryDetailParams",
    "TrajectoryDetailResult",
    "TrajectoryEntry",
    "TrajectoryIndexState",
    "TrajectoryListParams",
    "TrajectoryListResult",
    "TrajectoryOrigin",
    "TrajectoryPhase",
    "TrajectoryRemoved",
    "TrajectoryRenderer",
    "TrajectoryStateParams",
    "TrajectoryStateResult",
    "TrajectoryStatus",
    "TrajectoryTimingBasis",
    # registry
    "METHOD_MODELS",
]
