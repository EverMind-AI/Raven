# Raven Runtime

The Python agent runtime: receives messages from chat channels, runs the agent loop
against LLM providers, and hosts the feature engines (context, memory, proactive, eval)
plus the TokenWise efficiency layer.

## Language

### Agent Core

**Session**:
The ordered, append-only record of turns for one conversation, identified by a
session key (`channel:chat_id`). Identity lives in the `chat_id` slot: a TUI/CLI
session mints an opaque, sortable `chat_id` (`%Y%m%d_%H%M%S_xxxxxx`), so one surface
can hold many sessions while the `session_key={channel}:{chat_id}` invariant is
unchanged. Channel is a dimension (key prefix + store subdirectory + metadata
field), not part of the user-facing identity.

A session's `metadata["model"]`, when present, is the model its turns run on; it
outranks the router and falls back to `agents.defaults.model` when absent.

**Session id** (user-facing term only):
The bare `chat_id` value shown to and accepted from users (the channel prefix is
stripped for display, re-prepended to form the session key). Presentation term; in
code the value lives in the `chat_id` field and the composite is the `session_key`.

**Telegram project link**:
An opt-in mapping of one Telegram private chat and sender to an existing page
session key (`gateway/linked_chat.py`). The page scheduler serializes both
surfaces' turns; the source still determines where replies and questions go.
It leaves both stored transcripts in place and does not broadcast background
output. See [configuration and limits](docs/telegram-project-link.md).

**Model binding**:
A model id together with the provider whose credential serves it, as one value
(`raven/providers/binding.py`). The pairing is the point: a model id alone does
not say which key reaches it, and updating one half is how one vendor's key ends
up on another vendor's endpoint. A turn resolves its binding once at `run_turn`
entry and holds it in a context var for the whole turn tree, so everything under
that turn -- the loop, the context engine's LLM-backed segments, the
consolidator, and any task the turn detaches -- reads the same
pair. _Avoid_: "the current model" / "the active provider" for this; both name
one half.

**Session binding**:
The model binding one conversation runs on. Sessions that never switched have no
entry and resolve to the **default binding**; a switch writes only that
session's entry, so it moves no other conversation and does not change what a
new one starts on. Stored on the session record so it survives a restart.

**Default binding**:
What a session with no binding of its own runs on: `agents.defaults` from config,
verbatim. Changed by a `scope="default"` switch, which leaves sessions that
already chose their own model where they are.

**Provider pool**:
The one place a model id is resolved to the credential that serves it
(`raven/providers/pool.py`), caching a provider per (vendor, model) and dropping
the cache when the credentials behind it change. Also what turns a **subsystem
pin** into a pair. Constructing a `ModelBinding` from an already-resolved pair
happens in several places; deciding *which* provider a model id pairs with
happens only here.

**Subsystem pin**:
A model configured for one subsystem rather than for the conversation, as a
model and the provider serving it (`sessionTitle.model` +
`sessionTitle.provider`). Both
halves because an id alone is ambiguous the moment a gateway is configured:
`openrouter` + `anthropic/claude-haiku-4-5` and `anthropic` +
`claude-haiku-4-5` are both valid and name different credentials. With the
provider set nothing is derived, and a named vendor without usable credentials
is reported and dropped -- the subsystem then follows the conversation's model,
because a bare pinned id sent on the conversation's key is exactly the
mis-pairing above. With the provider unset the pin still binds: a configured
gateway takes it (it serves whatever id it is handed, under its own
credential), and only without one is the vendor guessed from the id. Unset out
of the box -- no subsystem ships a vendor default.

**Turn**:
One complete agent reaction: from an inbound message entering the agent loop to the
agent's final response, including every LLM call and tool execution in between.
Sentinel nudges and cron firings each start a turn of their own; a confirm
round-trip pauses a turn, it does not end it.
_Avoid_: calling a single LLM round-trip a turn

**Iteration**:
One LLM call plus the tool executions that follow it, inside a turn.

**Agent Loop** (`agent/loop/`):
The turn orchestration engine: receives a `TurnRequest` from the Spine, assembles context,
drives the LLM + tool-execution iterations, consolidates memory, and emits `Deliverable`
events via the Spine `emit` callback. Exposed to the Spine via `AgentTurnRunner`.
_Avoid_: calling a single LLM call the "agent loop" — the loop spans all Iterations of one turn.

**Turn synthesis policy** (`agent/loop/_shared.py:TurnSynthesisPolicy`):
Product guidance for the tool-free reply when a Turn stops at its iteration or time
budget or on a repeating tool call. A product may request one buffered format repair
and format the static fallback; a Turn without this policy keeps the Agent Loop's
generic wrap-up. A Turn that stops while a cut answer still waits for its continuation
asks for no such reply: it ends on what streamed (**Empty-Response Recovery**).

**Harness Modules** (`agent/harness/`, paper `contracts/harness.py`):
The four generation-scoped strategy roles the Agent Loop delegates to without giving up its
Turn state machine: **Memory** assembles the window the model sees, **Planning** may prepare
turn guidance, **Capability** picks the tool definitions one Iteration exposes, and **Action**
produces one model response. The default set preserves what the loop did inline: Memory wraps
this generation's Context Engine and adds the turn decisions that were the shell's (which
history slice is a candidate, how much window the prompt may occupy, and how a transcript is
made to fit again mid-turn), Planning passes
messages through, Capability reports `ToolRegistry.get_definitions`, and Action dispatches the
one streaming-or-retrying call.
A role's methods come in two kinds, told apart by their names: a plain one produces the
turn's material itself (`assemble`, `select`, `decide`, `shrink`), while an `ask_`-prefixed one
produces nothing of its own and exists to put a question to this turn's Agent Participants and
merge what they answer (`ask_intake`, `ask_advice`, `ask_review`, `ask_salvage`, `ask_judge`,
`ask_system_addendum`, `ask_archive`, `ask_select_tools`). Replacing a role therefore means two
different things: a new way to produce, or a new rule for adjudicating what the products say.
Frozen per Session: the tool array is the prompt-cache prefix, so the set a session
assembles with does not move between its model calls or between its turns. It is
captured on the session's first assembly and recaptured only at a refresh point -- a
new session, a Prompt Baseline refresh after compaction, a `/clear`, or a release.
Availability is judged at each refresh point: a tool the operator's switches have off,
or whose credential or selected base is missing, does not enter the array then. A switch
flipped after capture changes availability, not the array, and is reported in the
runtime context; the next refresh re-judges it. The report has both directions: a tool in
the array that is switched off gets an unavailable line, and a tool the capture excluded
whose switch is put back is announced as usable with its definition copied from the
array's own JSON -- the call already runs, because dispatch reads the live switches, but
the model was never shown a schema it can now send. Which notes stand is read from the
log, not kept beside it: at every assembly the registry is handed the subjects the
replayed log's runtime-context blocks still hold, read back the way the engine reads
them when it decides what to send. A refresh therefore retires a notice only when its
array carries the subject or its switch is back on: a name the new array drops because
its switch is still off keeps the unavailable line while the log holds one. The same
read makes every lifecycle agree with the log -- a compaction keeps the log and its
notes, a restart or a reopen after a release replays the stored log and speaks for what
it holds, a log id adopted from another writer together with this copy's unsaved turns
speaks for those turns, and a `/clear`, an empty log, speaks for nothing, so a tool off
at its capture gets no notice, as in a new session. A tool that leaves the registry
altogether while the log holds a note about it (a plugin removed, a runtime binding
declined at a restart) is in no switch's reason, so a fourth lane reports it as no
longer loaded, its calls answered as not available; if it is loaded again outside the
array it is announced with its schema like a switch put back on. A key missing from the
runtime context therefore means its condition was resolved, never that a refresh, a
restart, a release or an unload left it unspoken for. Per-turn restrictions (a
dispatch's charter, the turn freeze) are not availability and are not reported here. The
per-server MCP notice follows the same rules, keyed by the server, and reports a server
the log or the array still names as no longer loaded even when no MCP manager exists (MCP
closed, or none configured after a restart). A call to a withheld tool the
session holds a schema for is refused with the reason, and the refusal says whether this
conversation's tool list still carries it: only a name in the frozen array stays in the
list. A tool the turn's own `plugin` call connects is admitted to `offers` (reachable
through `tool_call`) and joins the array at the next refresh.

**Harness Curator** (`experimental/curator/`):
Experimental generation of a worker's Harness from its task, the materials handed to it and
feedback. The `harness/` contracts supply one host-owned `Declaration` for model schemas, grants
and artifact checks; a `Candidate` carries both baseline and contract identity. `generation/`
runs bounded understand, select, design, implement and repair stages with read-only source
queries. `raven_adapter/` inspects actual assembly, binds generated code through native sockets
and records execution in a persistent worker process; its `targets/` owns native authoring
entries. `harness/strategies/` defines the four host-independent strategy protocols
(`MemoryStrategy`, `PlanningStrategy`, `CapabilityStrategy`, `ActionStrategy`), each bound by its
`<facet>.strategy` target. `workflow.improve` delivers contracts, current code and execution
evidence to generation, validates and installs a revision, and records its feedback association;
`workflow.propose` keeps a checked candidate without activation. A worker with child Harnesses is
curated by `composition/`: a root candidate, then one candidate per managed child against the
root's node requirements, checked and activated together. Children run through
`raven_adapter/hosting/acp.py` on the native ACP/RPC turn pipeline; a `Child` in
`raven_adapter/deployment.py` holds a host-provided baseline, its active artifact, authoring
grants and prior plan.
`experimental/analyst/` turns a round's `Signal`s and execution records into `Feedback`: a
decision plus behavior requirements stated in observable terms, never a mechanism. `experimental/iteration/`
is the generic loop: `Trial`s run the worker (a conversation, a dataset, a simulation), `Evaluator`s
measure the sessions into `Signal`s (text, per-item results, metrics, their own satisfied verdict), the
analyst decides, and only a `curate` decision reaches `workflow.improve`.
_Avoid_: conflating this experiment with the context engine's history strategy; calling the analyst an
evaluator, which names the source of a `Signal`.

**Window Shrink** (`agent/window/`, paper `contracts/harness.py:MemoryModule.shrink`):
How a Turn's transcript is made to fit again after it is assembled. The Memory role is
asked under a **WindowPressure** -- `PROACTIVE` (the last billed reading crossed the
compaction trigger), `STANDING` (the standing image window, every iteration), `OVERFLOW`
(the provider refused the request as too long), `TOOL_IMAGES_REFUSED` (the endpoint
refused a picture inside a tool result), `IMAGES_TOO_LARGE` (the request's pictures
outgrew their byte budget) -- and answers with a **ShrinkResult**: the message list to go
on with, and whether anything was given up. **WindowState** is the turn's own bookkeeping
the shell carries between those calls: the standing image window's width, the last billed
context size, and the retry budgets that bound how many elisions, head summaries and
picture withdrawals one turn may pay for. The policy is Memory's; the mechanism -- noticing
the refusal, re-entering the Iteration, bounding the retries -- stays with the Agent Loop,
which is why `agent/window/` holds only the pure pieces both sides read.
_Avoid_: treating the four as four architecture layers — they are L3 strategy roles the L2
shell calls. And saying Action owns the loop: the shell keeps iteration accounting, hook
phases, tool execution and approval, the three in-turn recoveries, persistence and event
order. A replacement loop may name its own roles, which is why the paper is factory-loop tier.

**Image Ref** (`utils/image_store.py`, field `_image_refs`):
The index-and-URL record filed beside an inline picture's `[image]` placeholder when a
message is saved. The exact data URI is archived in that private field, so the next
turn's replay sends the same bytes, character for character, while the display content
keeps the placeholder. Replay expands a picture only when the receiving model can see it
(and, for a tool result, the transport can carry one); the image window may withdraw
pictures from earlier turns when their byte budget is crossed, while the current
question's picture stays. A malformed reference falls back to the placeholder.
_Avoid_: calling the schema's `content` a copy of the model's picture — the display form
keeps `[image]`, and the private refs hold the bytes.

**Worker Table** (`agent/subagent/delegate.py`, generated by `playbook/agent_generator.py`):
The workers one Turn may dispatch to, written for that Turn before it starts when
`playbooks.agentHarness` is `generate`. Each row is a label, the roster agent behind it, and
a brief; two labels may name one agent with different briefs, which is how a single question
gets a worker per subject without registering an agent per pair. The label reaches the model
as a live enum on `spawn`, `run_subagent_dag`, and `resolve_dag_node`, and resolves to the
agent during DAG preflight or before a spawn dispatch, because a label resolves to no backend.
The brief travels as a preamble on the task a worker is given. A `reassign` deliberately
names a roster agent rather than a label: the move takes the node out of this table, and
the node keeps the Charter of the role it was submitted under (see **Charter**). A stored
Playbook's private DAG
tool never consults this turn-scoped table: its graph already names roster agents and carries
its own authored prompts, so a coincidentally equal worker label cannot rewrite it. When a
completed run is saved as a Playbook, a worker-labelled node that finished on another agent
keeps its role by gaining a derived delegate row named `<label>--reassign-<n>`, one per
(role, finishing agent) pair; that row exists only in the saved Harness, and the turn-scoped
table it came from is untouched.
_Avoid_: reading the table itself as a permission. It decides who the dispatching model may
hand work to; what a dispatched worker may then do is its Charter's business, applied in the
worker's own process. And reading it as configuring the main agent: it does not. The main
agent keeps every tool it had and decides for itself who to hand work to.

**Charter** (`agent/subagent/charter.py`, gated by `agent/subagent/charter_code.py`):
What one dispatched Turn may see and do, written by the Worker Table row that dispatched it:
a prompt appended to the worker's identity, the tools the job calls for, declarative checks
judged before each tool call, an optional judge as code, and a deadline. It reaches a
`kind: acp` worker as `_meta["raven.playbook"]` and is staged for that session's next Turn;
the one `kind: builtin` row has no wire, so its backend opens the scope itself.
_Avoid_: applying it as given. Every field is an intersection with what this install already
allows -- a charter may take a tool away and may not hand one back, may shorten a deadline
and may not lengthen one -- which is what makes it safe to accept from another process. And
reading a refused judge as a refusal: source the gate rejects is dropped with a log line, and
a judge that raises has said nothing, so the declarative rules beside it still apply.
A reassigned node keeps the Charter of the role it was submitted under, even when the move
names a roster agent the table does not carry: the role, not the agent, is what the Charter
was authored for, and its structured fields are enforced by the Raven transports only, the
same as they already are for the role itself.

**Turn Runner**:
The behavioural `Protocol` seam between Spine and an agent implementation:
`async run(req, emit, drain) → TurnOutcome`. Spine never imports the agent side; the agent
supplies `AgentTurnRunner` (wraps `AgentLoop`). Gateway and TUI variants also exist.
_Avoid_: conflating with Agent Loop — Turn Runner is the Protocol; Agent Loop is one implementation.

**Agent Hook** (`contracts/loop_hooks.py`; implementations in `agent/hook/`):
The turn-loop extension point: an `AgentHook` ABC with six async phases
(`before_user_inbound`, `before_iteration`, `before_execute_tools`, `after_iteration`,
`terminal_answerless`, `after_send`), all fired by the loop. A decision may pass through,
short-circuit, modify outbound content, or roll the iteration back and re-sample (with
injected messages and generation overrides for that one call); `before_iteration` may also
withhold tools for the iteration, the iteration phases may leave the model a harness note
(`append_note` -- on the last message, or as a message of its own after a tool round, since
a tool result is fenced as untrusted input), and `before_user_inbound` may rewrite the inbound text
(`modified_content`, chained through `inbound_content`). `after_send` also fires on a **Silent
Turn**, with `outbound_content` None (hook surface version 6). Multiple hooks chain via `CompositeHook`; the EvalEngine
wires three concrete implementations. It remains the loop's *timing* contract and stays open to
any hook: what changed is that the bundled agents no longer write their product logic here, but
as an Agent Participant seated in this chain.
_Avoid_: "callback" or "middleware" — neither captures the phase-specific, chain-aware semantics.

**Agent Participant** (`contracts/participant.py`, seated by `agent/hook/participant.py`):
What a bundled agent judges, written as verbs rather than as phases: `intake`, `select_tools`,
`advise`, `system_addendum`, `review`, `salvage`, `judge`, `outbound`, `archive`. Each is asked
about one step of a Turn, answered against a read-only `StepView` whose `phase` says which of
the six moments is asking, and answered in plain data -- a string, a narrower list of tool
definitions, a mapping built by `Intake`, `Accept`, `Resample` or `End` -- never a write into the loop's own state and
never an instance of a host class, so a judgement compiled from a dispatch's own source can
answer the same verbs a plugin does. The step such a function is handed is the StepView as
plain data, with a normalized `response.tool_calls` projected to `id`/`name`/`arguments`
mappings and nothing of the provider's private fields. Three invariants hold for every participant whatever its
origin: it is shown facts it cannot write, it answers with data the host interprets, and an
answer that raises or does not parse counts as silence rather than as a refusal. The host builds
one per Turn from a `ParticipantFactory`, so what a participant has already done this turn is an
attribute that dies with the turn. `ParticipantHook` seats one in the Agent Hook chain and
renders its answers as the `HookDecision` the composite already merges, which is why the phases,
their order and the rollback mechanism are unchanged by it. Eight of the nine verbs are composed
by a Harness Module rather than by the seat -- Memory asks `intake`, `system_addendum` and
`archive`, Planning asks `advise`, Capability asks `select_tools`, Action asks `review`,
`salvage` and `judge` -- so replacing a role replaces what a participant's judgement does. Two
verbs are exceptions and each says so on its own docstring. `outbound` has no role at all: no
role owns the turn's delivered reply, so the seat applies it directly and it is the one verb a
generated participant cannot be handed. `judge` has a role but no seat: the party that asks it is
`ToolRegistry.execute`, which is not the hook chain and holds no handle on this turn's
participants, so today the only participant in that list is the dispatch's own `checks` and
`code`. A plugin refuses a call from `review` instead.
_Avoid_: reading it as a replacement for Agent Hook. The phases say *when* the loop asks; a
participant says *what this agent judges*, and a third-party hook needs neither. Unrelated to
raven-code's **Coding Conduct** prompts, which are a different thing with a similar name.

**Session Mode** (`acp/modes.py`; declared under `acp.modes` in config):
A named per-session operating profile a client switches over ACP `session/set_mode`; every
session response carries the `SessionModeState`. A mode's own three knobs are the iteration
cap the loop enforces, the reasoning effort its model calls run at (`reasoningEffort`,
passed as an explicit argument on every call of the turn; unset inherits the connection's
own), and an `overlay` the loop hands the hook chain as `ctx.metadata["mode_overlay"]`
without interpreting -- an agent's own hooks read their own knobs from it. The shipped
built-in catalogue (see **Session Tier**) leaves all three knobs at their defaults on all
three of its modes; a deployment that declares its own catalogue is what actually moves
them -- `raven-code` declares `medium`/`high`/`max` on the host's own ladder, each moving
the effort alone. Session state, not transcript state; a switch lands on the session's
next turn.
_Avoid_: re-spelling a mode as a `session/set_config_option` entry -- modes are first-class in
the stable schema.

**Session Tier** (`medium`/`high`/`max`; `TIER_LADDER` in `config/schema.py`):
What the shipped built-in Session Mode catalogue moves in place of an iteration cap or an
overlay: a session's current mode id (`session_policy(key).mode`, falling through to the
catalogue's default) is offered to every sub-agent that session dispatches whose handshake
advertised a mode menu, as the effort level to run it at. An agent that advertises no modes
is offered no tier and runs on its own default (`TierDecline.NO_SHARED_RUNG`), and its
instances take no mode override: `subagents.instance.set_mode` refuses, naming the empty
menu. The Mira adapter is such an agent: it advertises its effort rungs as a
`thought_level` config option rather than as session modes, so once its capability snapshot
is measured the tier does not reach a Mira agent, and a Mira turn runs on the
**Row Effort**, else on Mira's own default. `clamp_tier` (`agent/subagent/mode_tiers.py`) is the clamp that lands
it on one sub-agent: the nearest rung at or below on that agent's own probed menu, or
`None` -- leave the agent on its own default -- in three cases. A tier outside the ladder
(another vocabulary, "nearest" undefined); a menu sharing no rung with it at all; and a menu
carrying a rung the ladder cannot rank at the point where raising the effort is the only
move left, since the cheapest rung the ladder can *see* may not be the cheapest the agent
has. An agent that converges on the ladder plus an id of its own still clamps on the real
overlap, and an exact hit is honoured in any vocabulary that spells the rung the same way.
Two things outrank it. A person's standing override on a named instance
(`subagents.instance.set_mode`), which `resolve_mode` sends in its place; and, on an agent
whose mode menu is its effort menu, the **Row Effort**, sent in its place on the same
channel -- the tier goes out only when there is none, or when the agent refuses it. Of those two the instance override ranks first. There is no per-dispatch mode -- the model composing a
`spawn` cannot know what the operator chose, so `resolve_mode` takes no such argument and
the spawn schema offers none.
The three built-in descriptions are `raven.i18n` message ids resolved in
`build_mode_catalogue`, not where they are declared: a pydantic `default_factory` runs
before an entrance calls `set_language`, so declaring them translated would bake in
English. A catalogue a deployment declared is passed through untouched --
`AcpConfig.uses_builtin_modes` is the line between the rows raven owns and the rows it
merely carries.
_Avoid_: assuming a deployment's own Session Mode catalogue carries a tier too --
`clamp_tier` only ever recognizes `TIER_LADDER`'s three names, so a renamed catalogue is
exactly what it declines to guess at.
_Avoid_: putting the scope of the control on the rungs. Each row says only what
distinguishes it; that raven's own effort is unchanged is stated once by whichever surface
draws the control.

**Row Effort** (`effort` on an acp entry in `subagents.agents[]`; `SubagentManager.session_effort_for`):
The reasoning effort an operator sets on one acp row, sent to every session that row's
dispatches open; a spawn, a direct chat and a DAG node all resolve it through
`session_effort_for`. It travels on the channel the agent advertises effort on: its
`thought_level` config option (OpenCode 1.19.4, the Mira adapter), or, on an agent whose
mode menu is made only of level names with at least one besides `default` and `none` (Pi,
Grok, Kimi, DSH; `mode_efforts`), `session/set_mode`, where it is sent in place of the
**Session Tier** and so outranks it. On that
shared channel a person's standing mode override on a named instance outranks the Row
Effort in turn, and the row's value is withheld for that instance; on a `thought_level`
agent the two are separate channels and both are sent. The menu it is picked from is the
one the probe measured on the row's own model (`verify_agent` puts the row's model on its
throwaway session first), and moving a row to another model re-measures it there
(`subagents.update`): a stored Row Effort that menu lacks is dropped, and kept when the
read fails, since nothing measured then says otherwise. The menu a live session reports
after a model switch belongs to that session and never rewrites the row's, but it decides
what that session is sent: an instance moved to a model whose menu lacks the Row Effort is
not sent it. A cleared Row Effort sends the session back to what it would otherwise be on,
from a record held per agent, parent binding and event loop (`_SESSION_STATE`) for as long as an
instance can resume that session -- across the pool closing the idle agent and reloading
the session in a new process, though not across a Raven restart.

For a Raven model binding, the measured menu is restricted by the selected
Provider model's declared reasoning levels. A refused or unavailable bound effort
fails explicitly; native Agent behavior is unchanged. Clearing also preserves an
explicit empty provider default rather than treating it as an unknown baseline.

**Session Reasoning Effort** (`agent/session_effort.py`; `session.set_effort` over RPC, `/effort` in
the TUI, the effort row of the WebUI's model picker):
The reasoning effort one session picked for its own model calls, kept on the session's
metadata beside `model` (`reasoning_effort`; null once cleared, since a metadata patch sets
keys and never removes one) rather than on the loop's in-memory policy, so it outlives the
gateway and a resumed conversation runs at what it was left at, and a fork carries it with
the model (`FORK_CARRIES` in `session/manager.py`). `_run_agent_loop` is handed
it by the turn entrance that holds the record, the way the model is, and ranks it: the
configured `agents.defaults.reasoningEffort` underneath, a Session Mode's own
`reasoningEffort` over that, this pick over both, a hook's rollback override on top. The
ranking is `session_effort.in_force`, one rule with one home: the turn runs at it
(`session_reasoning_effort` on the loop) and `session.info` / `session.set_effort` report
it, and the turn sends the word in force on every call, None included, so a default cleared
on a running gateway lands on its next turn -- the provider's own copy of the key, frozen at
boot, is never consulted. The pick's words are the levels the conversation's model declares
(`providers/effort_levels.py`: the route row's own `reasoning_effort_levels`, else its
per-level flags, else the vendor row's `reasoning_effort_levels`, else the flags inherited
from that row, else the serving provider's `ProviderSpec.reasoning_efforts`, else the flags'
defaults, with a provider's `model_overlay.reasoningEfforts` over all of them; the serving
provider is the config's route for the model, not the id's prefix, and a row filed under
another provider than that section is skipped); `session.set_effort` offers and validates
exactly those, a model that declares none has no row, and a stored pick the current model
does not declare runs, at the turn and in `session.info`, at the highest level that model
declares below it (`session_effort.downgrade`, the rule a fallback hop already runs the
primary's word through) and is dropped only when it declares nothing at or below; the mode's
word or the configured default then runs, since those two are not narrowed by the model.
The install-wide `agents.defaults.reasoningEffort` keeps `REASONING_EFFORTS`
(`config/schema.py`), shared with the console's checker and the agent's own `raven_config`
door -- a key that is clearable on both (null is the provider's own default) and that the
settings page draws, when unset, as a rung of its own rather than as `low`. Lands on the
next turn, like a tier;
reaches no sub-agent, unlike one -- a sub-agent is still told the configured default
(`RAVEN_PARENT_REASONING_EFFORT`), and the TUI's `/effort` is refused inside a direct chat
with an instance, since the pick is the main conversation's and an instance has none.
_Avoid_: reading the pick off `SessionPolicy`. A mode switch replaces the whole policy and a
restart empties it; the record is the pick's one home, and the policy carries only the
mode's own effort.

**Subagent** (`agent/subagent/`):
A background agent task spawned by `SubagentManager`. Runs with its own tool set; its result
re-enters the session as a `SUBAGENT`-origin `TurnRequest` via Spine submit. Bounded by
`max_concurrent` (default 8) and a per-session hourly rate limit, both shared with the
nodes of a DAG run — every sub-agent dispatch draws on the one allowance.
Content received from another agent keeps that agent's redaction policy: Raven does not
replace token-shaped text or values matching its own configured credentials in replies,
questions, permission requests, errors, transcripts, or run records. `Tool.agent_output`
marks tools that return agent content; the admitted tool spec and `ToolOutput` carry that
fact through `tool_call`, context assembly, live ACP updates and stored-session replay.
Untrusted-content fencing and output limits
still apply. The ACP journal protects Raven's outgoing credentials without rewriting
incoming frames or stderr.
_Avoid_: conflating with a Turn — a Subagent lives outside the main turn and re-enters via Spine.

**Agent installation recipe** (`agent/subagent/installer.py`):
A declared local third-party distribution candidate, identified by preset provenance.
It records its package or native installer source, candidate version, executable,
runtime intervals and outstanding platform checks. Candidate platforms are not a
claim of successful installation. `subagents.list` carries a separate `installation`
status; its nullable `prepared` and `operation` do not change the availability probe,
credentials, Model configuration or Agent table. `subagents.install` strictly accepts
only the canonical preset identifier. `InstallationService` executes only accepted
preset/OS/architecture/variant tuples. The production service limits execution to
64 measured preparation successes across four host profiles. A standalone service
defaults to no targets. Windows x64 Kiro is eligible for installation even though
its separate ACP initialization check failed in the isolated profile.
Linux variants include the exact libc name/version. Native variants also include
the selected publisher digest, so acceptance cannot spread to another ABI or payload.
Managed npm executables are appended to the captured local launch PATH without
replacing an explicit entry PATH. Installation receipts verify package identity,
version and executable, independently of connectivity. `utils/install_process.py`
owns the resource lock in a detached worker and, on POSIX, hands that lock to the
actual installer too. An npx waiter can leave without releasing a live downloader's
lock. A missing npm cache override uses the platform default only after npm
confirms it for installation. Standard npx cache identities use the actual launch directory. Readiness
requires package/bin evidence and a free resource. The mirror prefix prepares its
manifest, chooses reuse/update and publishes completion inside that worker lock.
Conflicting managed versions are refused again inside the critical section.
The Windows raw native route shares the managed npm-prefix resource and publishes
an independent regular-file alias. Its fixed generation marker, authoritative
alias identity and bounded journal distinguish recoverable interrupted publication
from unknown ownership. The derived PATH receipt is not authority and cannot make
an incomplete native target prepared.
Matching package identity/version permits repair of an incomplete entry. Mirror
updates and managed repairs are tainted before mutation and clear that taint only
after validated success publication; a previous receipt cannot bless failed writes.
Web host ownership prevents a retiring generation from closing another
generation's service. Remote machines, Raven's own agents, Mira routes
and MiroThinker are excluded from this local installation surface.

**Native installation generation** (`utils/native_install.py`):
A pinned native payload extracted into a new private `generations/g-<uuid>` directory.
The installer publishes `current` and a validated ownership record before exposing
its command link, and never mutates that generation in place. Same-pin repairs use
a new generation; older published generations remain available to potential readers.
This is artifact state, not a persistent operation queue or a reader lease. A changed
entry is treated as a possible user/self-update and is not silently downgraded.


**Sub-agent role** (`RAVEN_SUBAGENT` → `agent/subagent/role.py`):
What a raven process knows about why it was started. The host sets it on every child it
launches, beside the `RAVEN_HOME` it already sends, and a process that reads it as set
registers none of the tools that hand work to a further agent (`spawn`, `run_subagent_dag`,
the three graph controls) and builds no playbook funnel, so `load_playbook` and
`create_playbook` unregister themselves. The `## Delegation` block and the DAG orchestration
guide follow the tools out on their own, both being conditional on a live dispatch path; the
**Host role** section is withheld on the role itself as well as on the tools.
`WITHHELD_FROM_SUBAGENT` is the specification; the gates enforce it by not building, and the
tests hold the two in agreement. A config `env` entry outranks the host's, which is how one
agent is handed back a full registry.
A role may carry a **sub-agent name** (`RAVEN_SUBAGENT_NAME`, read by `subagent_name()` in
`raven/agent/subagent/role.py`): the roster row the process serves as, written by
`raven acp --as-subagent <name>`, which also forces the role on so a named child can never
hold `spawn`. Only a package seed name is accepted as a role name; the read resolves the
value against the same vocabulary too, so a name written into the environment by another
process reads as unnamed instead of as text in the prompt. The `--as-subagent` flag alone
also accepts an agent product name under `agents/` (manifest name or folder slug): that is
a launcher handoff, not a named role -- `raven acp` replaces itself with the product's own
launcher, leaving the environment untouched, and refuses `--config` beside it because the
product renders its own config. `RAVEN_SUBAGENT_NAME` names a built-in role only. The acp
redeclaration of `Raven-General`
does not accept a configured command on this computer: it runs this raven's generated
`raven acp --as-subagent Raven-General`. On a registered machine, the row's command is what
that machine's node runs, so it is preserved rather than replaced by a local path; the name
reaches that child through `RAVEN_SUBAGENT_NAME` in the row's `env`, and the row's blank
description names that machine's own config. The name changes the identity line to
"You are <name>, a sub-agent working for Raven." and answers `agentInfo.title` with it;
`agentInfo.name` stays `raven`, the family marker raven's client reads. The host never adds
the name to `subagent_role_env()`: the products under `agents/` run with the role and no
name, and their prompt faces are pinned.
It is a property of the *process*, and one pooled acp connection serves every call to an
agent, so the same process answers a dispatched DAG node and a person's direct chat and
cannot tell them apart. Withholding is correct on both lanes; anything written into the
`## Sub-agent` prompt section is bounded by it, and may not claim who is reading or that no
turn follows. Nor may it deny later execution outright: an acp process is wired with a cron
service, so `cron` is registered and a fired job does run later on the session that armed it.
_Avoid_: reading it as the same thing as `IN_SUBAGENT_RUN` — that `ContextVar` says a
*task* is a sub-agent run inside this process and cannot cross a process boundary; this says
the whole process is one, and is the only form that survives an exec.

**Agent table** (`subagents.agents[]` in config → `agent/subagent/registry.py`):
The one list of agents raven can dispatch to, materialized once per process as an
`AgentRegistry` that `spawn`, `run_subagent_dag` and the playbook generator all read.
A row is a name plus a `kind` (`builtin` / `cli` / `acp` / `openai`) plus that kind's
connection fields; the `kind` set is closed -- a new kind is a new backend module plus a
branch in `agent/subagent/backends/__init__.py:build_third_party_backend`, and no plugin
door for subagent kinds exists (recorded, not promised); `AgentCaps` and `Injectable` are *derived* from it, and are what a
consumer branches on so that nothing has to switch on the transport. A declaration a row
carries (`owns`, `owns_watched_work`) is read once here, where the schema resolves every
spelling it has ever accepted, and travels on the row and its `AgentMeta`; a consumer that
re-opened config or a folder manifest for itself would be a second reader free to disagree
with the table being dispatched against.
Three sources compose it, weakest first: **Discovered agent** rows found on the
filesystem, then `builtin` package seeds, then config. `builtin` rows are package seeds
(`agent/subagent/builtin_agents.py`): they exist whether or not config mentions them, and a
config row of the same name is a field-level override -- of every field but `enabled`,
which the merge discards, so a seed row cannot be taken off the roster at all. An unnamed
`spawn` and a DAG node with no `subagent` both dispatch to the generic seed,
`Raven-General` -- named apart from the host, so a prompt or an approval can no longer mistake
one for the other. A name a seed used to answer to resolves to it (`LEGACY_AGENT_ALIASES`;
`raven` and `Raven` -> `Raven-General`), so stored instance rows, instance logs, direct-chat
records and dag nodes written before a rename still find their agent -- exact match first,
and the roster never offers an alias back. Instance records, handle locks and live indexes
use the current name, including when a request carries an alias. Existing message state
and instance logs are read from the most recently written store across those names; a
chat directory without saved messages cannot hide one with resumable state. Equal
timestamps prefer the current name, then the most recent former name. No files are moved.
Read under the
older key `thirdParty` too; the write path emits `agents`.
_Avoid_: "third-party registry" — the table holds raven's own agents as well, which is the
point of it: `spawn` and a DAG node pick from one roster, so an agent reachable from one
entry point and not the other is no longer a state that exists.

**Discovered agent** (`agent/subagent/vendored_agents.py`):
An agent row discovered under the `agents/` tree rather than written anywhere — a
folder holding a launcher (`run.py`) over the installed raven plus a `subagent.json`
manifest: the five shipped agents, and any folder `raven agents new` scaffolds
(`agents/BUILDING.md` is the from-zero guide). Materialized as a row on every
table build, so a folder that is deleted stops being an agent and a manifest
that changes is picked up without a stored copy to contradict it. The tree resolves through `agents_root()` — the raven home
(`~/.raven/agents`, installed out of the wheel so an agent's `.env` survives upgrades),
then beside the package in a checkout, then the wheel's own `raven/agents`. Readiness
(the launcher files its command names on disk, and its manifest-declared engine wheel
importable where raven runs) decides `enabled`, not whether the row exists: an unready
folder is listed and disabled with the reason on the row, because a name the dispatching
model can pick and then fail on is worse than no name, and hiding it would also hide
"present, not set up" from the operations view. A missing credential is deliberately not
a readiness reason: the launcher inherits the host's provider block, so readiness asks
about the folder, not about a token. Switching one on is the layer where a credential
does count — `subagents.toggle` sends one real prompt through the row's own backend
before it writes the flag, and refuses the enable in the agent's own words when nothing
answers (`force: true` is the operator's override). The two layers therefore ask
different questions: readiness decides how the row is listed and spends nothing, the
switch spends one call on that agent's quota before it writes a yes. Neither validates
retroactively — a folder that ships enabled stays on the roster unpinged — because the
gate is on the act that turns an agent on, and not on membership. Three acts qualify.
The switch. An add that writes a preset in already enabled: `subagents.add` proves a
pinged kind the same way and stores nothing when it does not answer, so a preset cannot
arrive on the roster unproved either. And a `subagents.update` that changes the key or
the model of a row that is already on — that is a connect nobody gated, since the row
goes on serving dispatches with something nothing has tried — so it is asked the same
question, and only when one of those two fields actually moved; every other field the
call can write is presentation or policy, and a row that is off is left to the switch.
Every kind but `builtin` is pinged, that one being this process, with no backend to
reach.
Not deletable through config — removing one means removing its folder, or setting
`"enabled": false` in its own `subagent.json`. Switched off it stays one: the row
`subagents.toggle` writes carries only the switch, so it is neither a definition nor a
config entry to delete. An edit stores the folder's entry with the change as an
override, a switched-off one staying off, and removing an override that is off leaves
the switch behind. On the RPC wire the row source is still spelled `vendored`;
renaming that is a schema change.
_Avoid_: "product" / "product agent" — the retired category word (the ruling keeps
*agent* for the thing, *harness* for the mechanism it rides, *subagent* for the
protocol seat); code-level `product_*` spellings stay as API surface, prose does not
follow them; "vendored agent" — the retired fork-tree (`subagents/`) meaning, whose rows
carried venv and credential readiness; "third-party agent" — these are raven's own
agents, and nobody registered them; "builtin" — that is the in-process row, which has
no subprocess and no launcher.

**Machine** (`raven/ops/connections.py`):
A compute host the owner registered — with `raven ops connection add`, or,
since 2026-09-23, with the `ops_connection_add` tool an agent drives from the
owner's answers in conversation. The registry is the path `RAVEN_CONNECTIONS`
points at; else, for a sub-agent, the one in the raven home the host hands it,
and for any other instance the one beside its active config, falling back to
the home, where a first registration lands. An on-call-style agent runs
its work outside the dispatching Raven process — on a GPU box, a lab
workstation, another machine entirely — and the host's whole part in that is
keeping the registry and handing it over: a launcher points the agent's
`RAVEN_CONNECTIONS` at the owner's store rather than copying rows into the
agent's own home, and a sub-agent inherits `RAVEN_HOME` so it resolves the
same file. That inheritance is local: an entry that names a `machine` runs in
that machine's login environment and receives no host `RAVEN_HOME` unless the
row declares one itself. Which machine a job lands on, and whether it can run
at all, is settled inside the agent that runs it, with one exception: an agent
entry that names a `machine`, of any kind. An `acp` or `cli` entry is started there by the
machine's **Raven node**, reached over the one ssh link the host keeps to the machine
(`raven/node/client.py`) -- a link that may go and come back while the agent runs on;
an `openai` entry's endpoint is reached from that machine through an ssh tunnel the
host opens for the turn and closes after it (`remote.tunnel`); a `builtin` entry cannot
name one -- Raven's own loop runs here -- and is loaded with a warning and runs here.
The row's key opens that link or tunnel and goes nowhere else, and the ssh line built
from the row stays in memory; the row's user, address and port open it too and also name
every path on the machine that a model, a reply, a record or an RPC result carries, written
the way scp writes one -- `user@host:/abs`, or `scp://user@host:port//abs` off port 22
(`remote.shown`, `raven/acp_client/remote.py`) -- and never by the machine's id.
Its dispatch reads the registry once (`remote.machine`), and the run fails before
anything starts when the id is not registered, is listed twice, cannot be used, or
is this computer; the `spawn` itself has already answered that it started. No other
dispatch reads the registry, so no graph and no spawn is ever refused over the state
of it. The entry names only the machine's id, and the entry's `env` reaches the
agent on the link, never on a command line. Such an entry is added the way any
preset is, with `machine` (and
`remote_cwd`, for an `acp` or `cli` one) on `subagents.add` — from a chat through
`raven_config`, which lists the usable registered machines, or from the Agent
Hub, whose preset sheet picks the machine (*Runs on*) among those with this
Raven's node — refused before anything is spent when
the id is not usable or the preset is a built-in agent, and proved by the same
readiness ping as a local add, run on that machine. That ping, and the
capability record an acp row is measured with once it answers, is one run held
under the entry's name in `subagents._RUNNING`, the map a test's run is held in
(`subagents._run_once`), so `subagents.test_cancel` stops it -- the hub's connect
form counts the seconds, offers Cancel, and stops the run itself after five
minutes with no answer -- and the add, switch or update then refuses with
`cancelled` in its error data and writes nothing; one run per name at a time, a
Test during it refused as a second test is, the row reporting `test_running`
meanwhile.
Registered-machine dispatch, file access and recovery are available without an
environment switch. An entry without `machine` still runs here. Registration,
SSH authentication, file permissions and concurrency limits govern remote work;
listing entries and boot capability backfills do not open machine connections.
The registry itself is kept from the Agent Hub's **Machines** tab as well -- the
hub's third module beside Agents and Channels (`state/hub.ts`), drawn by the agents
island on the page the two share
(`machines.*`, `raven/rpc/methods/machines.py`): list, register (the same probe
as the command; or, with `auth: password`, a password this computer keeps for the machine
under `~/.raven/keys/<id>.password`, the owner's alone, and hands to ssh on every connection
through OpenSSH's askpass hook -- in no row, log, command line or answer,
`connection_add.store_password`, `transport.ssh_env`; the row carries `auth: password` and no
key, gets no ssh alias, no jump host and no shared connection, and is refused on Windows,
whose OpenSSH cannot run Raven's POSIX askpass helper; a password under six characters is
refused, since the scrubber would pass it as ordinary text, one with a line break too, since
ssh would take only its first line, and the id rule is the one owner `connections.password_path`;
the askpass helper answers the registered account's own password prompt (`user@host`, the host as
`ssh -G` resolves it -- the `HostKeyAlias`, else the `HostName` in canonical form -- named by
`transport.ASKPASS_FOR_ENV`; a host that is the id of a `Host` alias Raven keeps for a key machine,
`transport.ALIAS_MARK`, is refused rather than followed when that alias sends ssh to another
`HostName` (`transport.managed_alias_hostnames`), and so is a block that is not the one Raven
writes -- one of its two marks gone, a keyword Raven does not write (`ProxyCommand`, `Include`
...), a missing or second `HostName`, a second pattern on its `Host` line -- at registration in
either order by
`connection_add.alias_collision` and again on connecting; one reader, `transport.resolve_with_ssh`,
serves both this and a key machine's defaults, and a password connection never canonicalizes) and no other, another account's, a second factor's and a one-time
password's included; Oncall's ssh and rsync log in to such a row the same way, at the registry's
address alone, `oncall_flow.transport.password_row`), install the node in the background, doctor,
and remove (`raven ops connection remove`, refused while a connected agent entry names the
machine; a password file kept under the id goes with the row whatever its login,
`connection_add.forget_password`, and a refused registration forgets only its own file write
while no row of the id is listed, `connection_add.forget_unowned_password`;
`connection_add.store_registration_password` atomically replaces the password file and records
its identity under the same file lock used by cleanup, so an overlapping registration's file
survives even while its probe is pending and its password is identical; a registration probe
uses its own temporary 0600 password file under `keys/` (included in held-secret scrubbing),
and `connection_add.write` publishes its password and row under the cleanup lock after
checking duplicates again, so either completion order keeps the successful login usable);
none of it hands the page an address, an account or a key path, and
`node_install` on a row is the node the last install or contact found there,
which is how a listing says a machine has this Raven's node without reaching it.
A row also names the connected agent entries that run on the machine (`agents_here`) and the
switched-off ones apart (`agents_off_here`: they still hold the machine for the add, so the card
says so and the connect form offers them back as *Reconnect*, the agents page's own switch on the
existing entry; both empty when the agents section, or the config file itself, cannot be read --
that is the agents page's to say),
and a machine whose node is up offers the next step from its sheet: connect an agent
on it, chosen from `subagents.presets` -- every preset a node can start, one already
connected on this computer included, since an entry is one preset on one machine --
under the add's default `<preset>@<machine id>`, through the same proved `subagents.add`,
which refuses a preset the machine already has under that default name (the refusal
names the entry there; a named add is a second entry on purpose), so the page and the
chat cannot make one agent on one machine twice between them. The
register form proposes the private keys this computer has (`machines.local_keys`,
`~/.ssh` identities in ssh's order) instead of a placeholder path.
_Avoid_: "host" / "server" / "node" (too broad, no link to the
`ops connection` registry that supplies the rows); "GPU box" (only some are
GPU hosts, and the term covers any registered compute destination);
"connection" (a `connection` in Raven channels is a chat-room binding, and
here the rows name compute destinations with that binding as an
implementation detail).

**Raven node** (`raven/node/`):
The Raven process on a registered **Machine** that owns the agents the host runs there:
a daemon (`python -I -m raven.node --serve --dir <node_dir>`) that the host's relay
starts over ssh when none is up (`--attach`: the relay bridges the ssh session to the
daemon's socket -- under `node_dir/run/`, or in a directory of the user's own under the temp
directory when that path is too long for a socket; either way the relay forwards only to a
socket of the user's -- and leaves with the ssh; the daemon leaves on its
own once idle). It does three things there and nothing else: answers file calls with
Raven's own file tools (`read_file`, `list_dir`, `find`, `grep`, `write_file`, `edit_file`)
fenced to the directories each call names, so a read of 50 lines of a large file moves
those 50 lines, and fetches one file whole (`fs/pull`); starts the `acp` and `cli` agents
whose entries name the machine, each under a task id of the host's, in its own process
group in the machine user's login environment, forwards what they write (an ACP agent's
frames, a CLI agent's output lines) on numbered channels of the connection that holds them
-- a CLI agent's prompt reaches its stdin the other way (`agent/stdin`), which also closes
it -- and keeps those lines and the agent's stderr, each line numbered, in the task's record
(`node_dir/tasks/<task>/`, owner-only like the host's journal), so a connection that goes
leaves the agent running and the next
one takes it over from the frame and the stderr line the host last read (`agent/attach`; a
cli pick-up, which read none of it, gets the stderr from its first line -- a session id or a
failure a CLI agent says only there is not lost with a link -- and an acp pick-up from the
line its run record kept as the prompt went out, so the earlier prompts' lines are not read
again); and answers probes of
the machine and of an agent's command. It holds no conversation, calls no model and opens
no network port. It runs exactly the host's code, checked by protocol and digest at every
connection (`raven/node/bundle.py`); `raven ops connection install-node` puts it on a
machine, under the row's `node_dir` (`~/.raven-node` when it names none), in a directory
named by the code's version and digest -- its install name, `bundle.install_name()`. The
host keeps at most one live link per machine and watches it with a heartbeat
(`raven/node/client.py`): a link silent for 15 s is lost, the agents on it wait, and the
link is tried again on a backoff for as long as any waits; a link that comes back attaches
each agent again by its task id. A turn running on a machine when this computer stops is
left with the daemon (`remote.leave_agents_running()`), remembered while in flight in
`<raven home>/machines/runs/` (`raven/acp_client/remote_runs.py`), and picked up by the
next start (`raven/agent/subagent/resume_remote.py`): attached from the frame its prompt
went out after, so the turn is read again whole (a cli entry's command from its first line,
its whole output being the reply), its reply read off the machine and announced into the
conversation that asked -- the task quoted as the model wrote it, the record removed only
once the announce was taken. A turn that returned here, or whose prompt went out and failed,
keeps its record the same way until the manager's announce of the reply or the failure was
taken (`remote_runs.forget_dispatch`), so a host that stops between the two reads the outcome
again; a record that is not JSON, or not UTF-8, is set aside once under a name that says so,
and never stops the other records from being read. A daemon killed
outright ends what it leaves behind at its next start (`Daemon.recover`; on Linux the agent
also goes with the daemon, `PR_SET_PDEATHSIG`) and says so on the task's exit (`reason`),
which the host hands on in place of a bare exit code. An MCP server the
host lends an agent there is carried on the same link: the agent runs the install's bridge
(`python -I -m raven.node --mcp`) as a stdio server, the daemon relays its frames as a stream
(`mcp/open`, `mcp/frame`, `mcp/close`; which task a bridge is, the daemon tells by the process
that connected, whose parent chain reaches the agent it started, so no task can claim another's),
and the host pumps them into the endpoint it opened on its own side (`raven/node/bridge.py`,
`NodePool.lend`). The host binds each dispatch's endpoints to the acquired agent's task
and checks that binding against the daemon-authenticated task before connecting, and again
after the connection opens. A bridge's dispatch/server names alone grant no access.
The server's definition and keys stay here. Host endpoints use Unix sockets where
available; otherwise they bind an ephemeral port on `127.0.0.1` and authenticate
with a random per-endpoint token before opening the upstream. Local ACP bridges
and the host's Raven node client use the same transport, including on Windows.
The loopback token stays on the host for a remote dispatch. Only
`--stdio` (tests, a fallback) ties the agents to the connection.
_Avoid_: "node" alone (a DAG node is a `run_subagent_dag` step, and the Machine
entry already rules the bare word out for a computer); "node id" for the install
name (a **Node id** is a delegated task's address); "agent" or "server" (it
answers only the Raven that reaches it, only over ssh).

**Model gateway** (`raven/providers/model_gateway/`, `raven/node/model_gateway.py`):
The execution machine's boundary between an Agent and a model provider. A
**Route plan** (`RoutePlan`) fixes the Machine installation and Host authority,
build, Model binding, endpoint, protocols, operations and revision without
credentials. A **Model grant** (`Grant`) binds that plan and one Host key version
to one dispatch (`dispatch_id`) and its exclusive Agent process (`task`).
`GrantInstall` carries the upstream key only to the gateway. A **Local token**
(`LocalToken`) is the separate credential for that process to call the gateway.
A **Usage event** (`UsageEvent`) records one request attempt for later reporting.
[The control contract](docs/specs/model-gateway.md) enables catalogue sync, grant delivery,
managed dispatch and replay after a separate v7 handshake. The **Local model gateway**
(`LocalModelGateway`, `acp_client/model_gateway.py`) owns the listener,
transport, credentials and pooled OpenCode processes on one event loop.
The **Credential store** (`CredentialStore`, `providers/model_gateway/credentials.py`)
holds active task or connection keys in memory on the execution device.
The **Grant journal** (`GrantJournal`, `providers/model_gateway/storage.py`)
persists public grant metadata per authority and device installation. The
**Usage log** (`UsageLog`, `providers/model_gateway/usage.py`) orders terminal
attempt observations for replay with a cursor independent of Agent results.
_Avoid_: the runtime gateway (`raven/gateway/`), which serves a different protocol.

**Managed dispatch** (`GatewayDispatch`, `acp_client/gateway_dispatch.py`):
One Host dispatch bound to a single remote Agent process, verified workspace
and grant. Its prompt is accepted separately from launch. The Node retains
the result until the Host confirms receipt of both streams and the exit.
The **Host policy** (`HostPolicy`, `agent/subagent/backends/gateway_host.py`)
binds an operator subject to a device catalogue and permitted local tools.

**Route policy** (`RoutePolicy`, `agent/subagent/backends/model_routes.py`):
The Host's authorization and verified capabilities for one Machine, revision
and Agent build. A **Route binding** (`RouteBinding`, `providers/gateway_routes.py`)
identifies the public upstream by provider, stored model, wire model, protocol
and endpoint. The planner intersects the declared **Route capabilities**
(`RouteCapabilities`) of the Agent, model, gateway and policy for that binding.

**Provider key policy** (`ProviderKeyPolicy`, `providers/gateway_keys.py`):
The Host's versioned alias for a provider credential source, scoped to one
subject, specific device installations and stored models. Preparing a Model
grant records an audit event. Only the receiving gateway can confirm delivery.

**By address** (`remote.files_note`, `raven/ops/remote_path.py`):
How a file crosses machines: it does not. A file that comes with a task is named to the
agent on the **Machine** by its address on the computer that sent it, and the agent uses
it where the machine can read it (the same path on a disk both mount, a copy already
there) or says it could not be found and goes on; what a session makes stays on the
machine, named in the reply by address (the scp form), where the file tools read it by
that address and `deliver_files` fetches one file by it on request. Nothing is copied
ahead of a prompt, nothing is brought back unasked, and no two machines are ever told to
share a disk: whether they do shows in whether a path reads there.
_Avoid_: "transfer", "sync", "collect" (nothing moves on its own); "shared disk" as a
registry fact (it is not recorded: a path either reads on a machine or does not).

**Roster** (`format_agent_listing`):
The agent table rendered as the text that closes `spawn`'s tool description — `name [stateful,
local-files, live-progress] (description)`. Rendered once per tool array: the registry lists
`run_subagent_dag` and then `spawn` after every other tool (`ToolRegistry.list_last`), and the
graph tool points at the end of `spawn`'s description instead of repeating it -- it renders the
roster itself only when `spawn` is not on offer, and always lists a turn's worker labels, which
the roster does not carry. The model's only
account of which agents exist, so an agent absent from it cannot be chosen; the `enum` on
the `subagent` parameter constrains the same set. All three capabilities render positive *or*
negative, because "no tag" and "the roster does not say" are indistinguishable otherwise. A
row of any kind that names a **Machine** renders a fourth tag after them, `on machine <id>`:
the one conditional tag, since a local row has nothing to say in that position, and the id
only, never the address.
A row marked `hidden` (an acp manifest field) is enabled and on the table yet off the roster and
the `enum`: the model cannot name it, but a task *routed* to it runs there. `routes` on a row
makes its backend a **Routing entry** (`agent/subagent/backends/routing.py:RoutingBackend`): the
table hands it back for the row, so every caller that resolves a backend by name -- `spawn`, a
DAG node and its retries, a direct chat -- has the implementation picked on `run`, in one place.
It reads the task as the model wrote it (`authored_task` on `SubagentBackend.run`; every lane
hands it over through `optional_keyword`, so only a `run` that declares it or takes `**kwargs`
receives it and a backend typed against the earlier paper keeps running; the rendered `task`
only where a caller has no other text). The order is fixed:
a reused instance handle continues where its transport bound it;
otherwise the manager's classifier (the host's own model) picks between the targets' roster
lines and the entry itself, and any other answer keeps the task on the entry. A fronting row is only as ready as its
targets (readiness kind `route`): a missing, unready or switched-off target disables the row
with the reason on it. A route is admitted the way everything else at a boundary is
(**Admission**): it declares what its target's pipeline spends (`needs`, from the closed
`ROUTE_REQUIREMENTS` vocabulary), a file the dispatch must hand over for the target to have
anything to build on (`needsFile`, a suffix; read off the files the user attached -- a direct
chat's media, or an attachment of the turn that the spawn task names -- and never off the task
text alone, since every deck brief spells the deck's destination like a template), and the
lowest tier it may open at (`minTier`),
and the entry checks only what was declared -- a route declaring none is dispatched as routes
were before the gate, since an empty declaration is verbatim pass-through. The readiness
probe answers for the *routed target's* lane, reading that product folder's own settings
first and falling back to what its launcher would inherit from the host; the host's own
credentials answer for the host loop and are a different question.
Both fields are manifest facts, filled from the folder over a stored row.
_Avoid_: treating it as the table — the roster is the enabled subset, formatted for a prompt.

**Ownership** (`owns`, on a sub-agent's manifest and on any config entry, built-in included):
One clause naming the kind of work an agent owns, completing "`<name>` ...". Every agent
declaring one gets a line in the identity prompt's `## Delegation` section telling the model
not to do that work itself; an install where none declares one renders no section and reads
byte-identically to one without the field. Distinct from `description`, which says what the
agent *can* do and is read when choosing between agents — this says what the main agent must
*stop* doing, and is read before it reaches for a tool. `None` means undeclared and is filled
in for it: from the folder's manifest for a vendored agent, from the package seed for a
built-in override, so a config written before the field existed still gets one. `""` is the
user declaring the agent owns nothing and is never refilled.

Two things never carry ownership. The generic row (`Raven-General`) claims none whatever a config
says, because it carries no capability bias and a line about it would prohibit the agent
reading it from doing its own work. And the section is withheld entirely on a turn holding
no dispatch tool — a hard-subset deploy or a charter narrowing can leave the array without
`spawn` and `run_subagent_dag`, and a prohibition outliving every means of handing the work
over leaves a request with no compliant action at all. A `tools.disabledTools` switch
flipped after capture keeps the schema and reports the tool unavailable in the runtime
context instead; a tool off at the capture point never enters the array, and the next
refresh re-judges it. Only the paths the turn does hold are named.
_Avoid_: putting it in `description` — that copy is spliced into the tool descriptions, where
the model reads it only once it is already choosing an agent.

**Host role** (`## Your role`, `_host_role` in `context_engine/segments/render.py`):
What the host is for, rendered at the top of its identity: the user's agent manager. It sorts
a request into tasks and dispatches each, keeps every task until the user accepts its result,
sends each later message about a task's work -- a question included -- to that task's
instance, and gathers the reports into one answer. A decision it put to the user stays open
until they make it, drop it or defer it, and each reply until then ends by asking about it
again; an offer the user passes over is declined. Any work that needs a tool -- a lookup, a
check or a cleanup as much as anything produced -- goes to the agent whose ownership or
description fits it, to `Raven-General` only when none does; a brief names where things are
rather than carrying facts looked up for it, and a report to check goes back out. The host
answers itself only what needs none of its other tools and belongs to no task, and the first
task-work result of its own in a turn carries a note to hand the rest over
(`work_tool_note`). A report an agent sends back reaches the host and shows folded on the page
(one line in the terminal), so the reply retells it in the host's own words (`RESULT_REPORT_RULE`, said on the spawn and DAG announcements and
in the reply rules). On a turn that dispatches through a
**Worker Table** the same rule names the table's workers instead: the worker whose brief
covers the work, by its label. Work no worker covers is put to the user -- a worker added for
it, or another Harness -- rather than done by the host or sent to an agent outside the enum,
which offers labels alone. A table a call binds mid-turn (`load_playbook`) arrives after the
identity was assembled, so that call's result carries the same rule, after its untrusted
fence. A dispatch receipt (`spawn`, `run_subagent_dag`) and a background DAG run's
announcement carry the open-decision rule the same way, together with the reply rule that
gives each task a reply covers its own heading, since the host writes its closing text right
after reading one. Rendered only in a process that is
not a **Sub-agent role** and on a turn holding a dispatch path -- elsewhere the identity
stays "a helpful AI assistant", byte for byte, except that a named sub-agent's line names
it instead: "You are <name>, a sub-agent working for Raven." The reply rules
(`## How you reply`) say the open-decision rule again, the declined offer included, on every
turn outside a **Sub-agent role**, so a turn without a dispatch path keeps it.
**Ownership** names each
agent's territory; this says what the host itself does and does not do.

**Subagent working directory** (`workspace=` on every backend's `run`):
Where a sub-agent's commands and file tools act: the *session's* working directory, the same
one the dispatching turn's own tools get. Every dispatch supplies it — `spawn` captures
`workdir.current()` at spawn time (the sub-agent outlives the turn whose binding it would
read), a DAG node takes the same, and a Direct Chat resolves `session_workdir` because its
branch returns before `workdir.bind` wraps the turn body. Distinct from **Agent home**
(`SubagentManager.workspace`, `~/.raven/workspace`), which holds raven's memory and skills
and is only the fallback for a dispatch that supplied nothing. An `acp` or `cli` entry that
names a **Machine** is the exception: its session works on that machine, in
`<remoteCwd>/<instance or task id>` (`remoteCwd` defaults to `~/raven-work`), made and
resolved there by the machine's **Raven node** for each dispatch before the session
opens (`session/dir`); this computer's working directory never reaches the machine.
The files that come with the turn are named to the agent by address (`remote.files_note`);
nothing is copied to the machine, and nothing comes back unasked: what the session made
stays there, named in the reply by address.
_Avoid_: treating the fallback as the default — a sub-agent working in Agent home inspects
raven's own memory instead of the user's checkout, and says nothing about having done so.

**Task summary** (`task_summary`, on `spawn`, `run_subagent_dag` and `PlaybookSpec`):
the short title naming what is being dispatched, written before the prompt it titles --
chat-title length, under ten words rather than a sentence.
Only `spawn`'s reaches the user, naming the dispatch in instance handles, sub-agent rows,
spawn records and announcements, and never reaching the sub-agent's own input. The other
two reach the user through the Instance Title and the Run Title below:
`run_subagent_dag`'s becomes `SubAgentDagSpec.task_summary`, persisted into `graph.json`,
and a playbook's flows into that same field once the playbook dispatches. On a playbook it
still sits beside `description`,
which answers a different question: `description` is matched against to decide whether to
run the playbook at all, `task_summary` says what running it dispatches.
_Avoid_: `label` for this on the spawn path — the tool parameter is gone. The wire field
`SubagentCall.label` and the span attribute `subagent.label` (`raven/observability/semconv.py`)
keep the name and are filled from the summary.

**Node summary** (`node_summary`, on `DagNodeSpec`):
the same obligation for one node of a graph, and the node row's subject. Blank survives
parsing so a playbook can leave it for the model to fill, and `validate_and_order` refuses
it before any node runs. It replaces the first-line-of-the-template guess a row used to
make.

**Task** (`tasks.list`, `raven/rpc/methods/tasks.py`; rows built by `raven/agent/subagent/task_rows.py`):
one unit of delegated work a conversation started, as the wire lists it: a `spawn` call, or
a `run_subagent_dag` run (a playbook run is one), each as a run-level row carrying its nodes.
Built from the run dir, the session node registry (`subagents/nodes.json`) and the Instance
Registry, without the live graph tool; the row's status is derived from its nodes'
(`docs/specs/2026-09-18-desk-tasks-list-design.md`). The Task Board's recall reads a linked
Task's status off the same row.
_Avoid_: "task" for a spine `TurnRequest`, an asyncio task, or the `task` text handed to a
sub-agent -- those are a Turn, a coroutine, and a prompt.

**Task Board** (`raven/agent/task_board/`, `<session_dir>/task_board.sqlite`; the legacy
`<session_dir>/task_board.json` is the migration source):
one host session's set of Task Groups, kept by the host model in one extra call after each
completed turn that answered or dispatched work, and read back through the `task_board` tool. That
call sees the system message, the turn's own rows and the board record, not the conversation
before the turn. It answers for each of the turn's Candidate Groups in `matters` and writes a
step on every one the turn moved, whatever opened the turn; nothing it writes is confined to the
group a delegated result or a Move on says the turn is about. Only the Raven host
keeps one; a subagent or product agent never does
(`docs/specs/2026-10-29-task-board-design.md`).
_Avoid_: "task list" (that is `tasks.list`), "todo" (Raven-Code's Checklist).

**Task Group**:
one matter a conversation is pushing, spanning any number of turns -- a bug fix, a release
note. Carries a title (at most 20 words, a CJK character counting as one), a summary of
where the matter stands (asked for at most 50, refused only past 100; any turn may rewrite
it), a status and its Progress Steps. The status is one of four the model sets after each
turn: `needs_you` (the reply asks the user to answer, confirm or decide about it -- an error
only the user can resolve included -- even while a run it started still works),
`running` (a run it started is still working), `idle` (nothing in flight, nothing asked) and
`completed` (finished or dropped; nothing further moves it). Chinese surfaces -- the zh
prompt pack, the conversation -- call it 任务.
_Avoid_: "task" for this in English -- a Task is one delegated unit, and hangs under the step
of each Task Group it advances (a run may advance several);
where a Task Group is 任务, a delegated unit is a 子智能体 or a DAG run.

**Board category** (`raven/agent/task_board/overview.py` `category_of`, `tasks.boards`;
`categoryOf` in `ui-web/src/features/tasks/boards.ts`):
the type a Task Group is shown as, everywhere one is shown -- the Task Board page's columns
and list, the rail badge, the sidebar's tasks tab -- one of *Needs you*, *Running*, *Idle* and
*Completed*, after the status of the same name. `needs_you` and `completed` stand as written.
Between the other two the live runs decide, not the model: a group is *Running* while a Task
it links is one the sidebar's `tasks.list` reads as `running` -- so never a run this gateway
no longer executes -- and *Idle* otherwise. Chinese surfaces: 需要你回答 / 运行中 / 闲置 / 已完成.
_Avoid_: "Waiting on you" and "Stuck" -- *Needs you* is one type for a question and an error
alike; "Archived" for a completed Task Group -- an archived conversation is the rail's, and
its groups are left off the page altogether.

**Progress Step**:
one turn's advance on one Task Group: a title the page shows (at most 20 words) and a
summary of any length that recall reads back, keyed by the timestamp of the message that
opened the turn, with the Tasks that turn placed on it -- a Task a run advanced for several
groups hangs under each of their steps. A turn that
advanced three groups writes three steps. The step that leaves its group `needs_you` opens its
summary with what the user is asked and lists each question about the matter; while the group
waits, the page shows that summary under the step and frames each question in a box of its own
on the card, with an Ignore that sets that one question aside (`tasks.ignore_question`; the
last one set aside leaves the group idle; the host is told at its next turn, as declined, so it
does not ask again), one Answer (a reply drafted in the composer), and Move on; each names the
group the next message is about, in that message's turn; recall reads the
ones still open back to the host. A turn that updates a waiting group without asking anything
new carries those questions onto its step, so the latest step normally holds the whole list;
when that pass gets no answer -- a provider error, three refusals, or a reader's change
meanwhile -- the update stands as written and the earlier step keeps them. Because the page lists them, the host's reply rules stop asking open questions again on every reply for a reader of
the page with the board on (`render.board_on_page`); other channels and the terminal still do, and a turn a run's result opens is read on the surface the turn that dispatched it declared. Chinese surfaces call it 事件. The page marks it running while a Task it started runs, failed when one failed, and
done otherwise; clicking it scrolls the transcript to that turn's reply.
_Avoid_: "subtask" (it records progress, it is not a unit of work), "step" alone (the node
record's steps are another thing).

**Candidate Group** (`raven/agent/task_board/matters.py` `candidates`):
a Task Group a turn's post-turn update has to answer for, whether or not the turn moved it: first
the turn's owners -- every group whose step placed the run whose result opened the turn, or the
one a Move on or an Answer picked -- then every other group the turn's own words name by its id, by the id
of a Task its steps link, or by a title anchor (an issue or PR reference, a code span, a path or
file name, a version, a number of three or more digits). The turn's own words are the user's
message, each message the user sent while it ran, and the reply; a delegated result's body is
not searched. A turn with none is asked and checked as before.
_Avoid_: "scope" and "owning group" for the whole list -- the owners are only its head.

**matters** (the `task_board` update's field; `matters_problems`):
the update's answer for each Candidate Group, `{group, moved, evidence}`: `moved: false` for a
group the turn only mentioned, which gets no step; `moved: true` with `evidence` -- the turn's own
words, quoted -- for one it moved, which gets a step of its own. Every step on an existing group
needs a moved answer, listed or not. Checked in code and refused like any fault, never stored.

**Instance Title** / **Run Title** (`InstanceRow.title` / `InstanceRow.runTitle`):
what one instance was asked, and what the graph it belongs to was asked. Computed by
`subagents.instances` rather than stored, the way `resumable` is and for the same reason:
four front ends draw this list, and a join each of them wrote separately is four chances to
join differently. A node's title is read from its run's `graph.json` (one file per run, not
per row); a spawn's from the Instance Log header, which is already addressed by
`(agent, handle)`. Neither is on the Instance Registry: every writer there rebuilds a record
wholesale, so a copy would be one dropped key away from vanishing. A run title is *absent*
rather than empty when the instance came from no graph, so its presence is what a reader
tests to decide whether to draw a source at all; a missing instance title falls back to the
handle.

Three sources, in precedence: a spawn's `task_summary`, a graph node's `node_summary`, and --
for an instance nobody dispatched, one the reader started themselves -- the first line of the
message that opened it, by `derive_title`, the same rule that names an untitled session. That
third one is taken *once*, when the log is opened, so the opening message names the instance
and later ones do not rename it; the header is written on `open` rather than on the first
completed turn, or a panel would be headed by an id until something finished.
_Avoid_: reading either as the node id or the handle - those are addresses. A playbook
namespaces every node id with its own name and a run tag, which is exactly why they read
badly as titles.

**Tool** (`agent/tools/`):
An agent capability behind a uniform `Tool` ABC (name, parameter schema, async
`execute`). Built-ins: file read/write/edit/list, grep/find, exec, web search/fetch,
message, ask_user, spawn (Subagent), MCP, media generation, skill read/use, and the
plugin market (`plugin`).
_Avoid_: "function" — a Tool is the agent-facing capability, not a Python function.

**Web Vendor** (`config/schema.py`, `WebProvidersConfig`):
Who issues a web credential, as opposed to which tool spends it. Keys live at
`tools.web.providers.<vendor>.apiKey` because one AnySearch, Tavily, Exa, Firecrawl, Keenable,
DeepSeek or Sofya account serves both `web_search` and `web_fetch`; a key held per tool would have to be
pasted twice and could drift into two values for one credential. The pre-vendor leaves
(`tools.web.search.apiKey`, `tools.web.jinaApiKey`) are still read, after the vendor
slot, and only for Serper and Jina. `~/.raven/env` mirrors every vendor key out under
its bare env var. DeepSeek's web endpoints run on the account its chat API uses, so its
web slot is optional: when it is empty, `Config.effective_web_vendor_key` answers with
`providers.deepseek.apiKey` instead of asking for the same key twice.
_Avoid_: "provider" unqualified — that is the LLM Provider in this vocabulary; and
"the web key" — there is one per vendor.

**Web Search Provider** / **Web Fetch Provider** (`agent/tools/web.py`, `SEARCH_PROVIDERS` / `FETCH_PROVIDERS`):
Which interchangeable backend each web tool calls: `tools.web.search.provider` selects
`serper` (default), `anysearch`, `serpapi`, `tavily`, `exa`, `brave`, `firecrawl`, `serply`,
`keenable`, `deepseek` or `sofya`, and `tools.web.fetch.provider` selects `jina` (default), `anysearch`,
`tavily`, `exa`, `firecrawl`, `keenable`, `deepseek` or `sofya`. Every endpoint is a literal in the tool,
so a selection names a vendor and never a URL. `web_search` is registered whatever the config
holds and *withheld* from the offered set while the selected vendor's key does not resolve
(Keenable searches without one and is offered keyless, as Jina reads pages keyless). Whether
its schema is in the session's frozen array is decided at the capture point: a key that
resolved then put it there, and a key pasted after that capture makes it callable again
without a restart -- the runtime context clears the notice -- but only joins the array at the
next refresh. The key is read live from the vendor slot and, for Serper, from the pre-vendor
leaf, in the order `WebToolsConfig.vendor_key`
resolves them, and an empty
slot is a revocation rather than a miss (except for a borrowing vendor, whose empty slot is the
ordinary state and whose LLM provider key answers instead); `web_fetch` is always offered,
falling back to Jina, which reads pages without a key. The two sub-agent launchers inherit the host's selection
differently: the in-process backend (`agent/subagent/backends/raven_loop.py`) takes it and
then declines to *register* `web_search` when no key resolves and the vendor needs one, while
the agent launcher (`agents/raven-research/run.py`, and the retired fork before it -- its
snapshot sits in `tests/fixtures/vendored_fork/`) refuses to start without a search key unless
the vendor needs none, because its gate exits rather than degrading. Most vendors take the key
in a header; SerpApi takes it as a query parameter, so for that one the key travels inside
every request URL and two surfaces have to keep it out -- the error path renders vendor plus
status rather than the exception text, and the persisted log sink redacts a URL-borne
credential (`cli/_log_file.py`), since httpx logs each request at INFO on the success path.
_Avoid_: a per-vendor tool name — the model is always offered `web_search` and
`web_fetch`, whichever vendor answers.

**Picture Search** (`rpc/models.py`, `PictureSearchStatus`; `settings.get`):
The deck engine's picture-search state as the runtime would resolve it now, not
a reading of the Search service picker: `vendor` is the vendor that would answer
(`""` when none resolves), `ready` says a key resolves for it, and `reason`
names why that vendor answers: `ok` when it is the vendor the deck is
configured to use (its folder's own `tools.web.search.provider` where it names
one, else the host's selection the Search service picker shows -- or the
deck's own keyed pin), `fallback_no_key` when that selection has a picture
surface but no key the deck lane can use, `no_surface` when that selection has
none, and `not_ready` when no vendor resolves. The reason is judged against
that selection, not against the lane's rendered one: when the launcher
declines the host's choice (an env-only host key, a lane key for another
vendor) the deck searches on a vendor the picker does not show, and that is a
fallback. `fallback` is derived from it -- true for `fallback_no_key` and
`no_surface` -- so the page can say deck generation will fall back; a deck
pinned to its own vendor stays `ok` and is not a fallback. `reason` is optional
on the wire and defaults to `not_ready`, so an answer from a gateway older than
the field still reads, and the page reads an absent `picture_search` as no note
at all. `settings.get` computes the state through
`picture_search_report` over the same rule the router applies, from the config,
the product folder's own credentials and the vendors' environment variables --
credentials the raw config cannot show. The lane's rendered selection is the
launcher's own inheritance over those inputs, not the raw config's declaration
alone. The offline settings fixture (`ui-web/src/rpc/fixtures/settings.ts`,
`PPT_VENDORS` / `pictureSearchOf`) is its explicit mirror, and the Tools page
keeps the deck vendor set (`PPT_IMAGE_VENDORS` in
`ui-web/src/features/settings/source.ts`) only to word a missing picture tool:
a selected deck vendor lacks a key, any other cannot fill a slide. Both lists
are pinned to `PPT_IMAGE_SEARCH_VENDORS` by
`tests/test_agent_tools_web_providers.py`.
_Avoid_: reading `ready` as "the selected vendor has image search" -- Tavily
answers the host's `image_search` but is not a deck vendor, so this state speaks
of deck pictures, not search availability.

**Deck Picture Vendor** (`plugins-dist/ppt-engine/raven_ppt/plugin/config.py`, `imageSearch.provider`; `agent/subagent/vendored_agents.py`, `product_picture_vendor`):
Which vendor the deck engine's pictures come from. `imageSearch.provider:
"host"` (the shipped value in `agents/raven-ppt/config.json`) is a sentinel, not
a vendor: the deck follows its rendered `tools.web.search.provider` through
`ppt_image_vendor` -- the lane's own selection where its folder names one, the
host's inherited where it does not -- so one of the five vendors with a usable
picture surface answers on its own key, and a selection on any other vendor, or
on one of the five with no key, falls back to Serper. Any other accepted value
pins that vendor, honoured only while its key resolves; without one the host
rule answers instead, so a pin cannot leave the deck advertising a tool whose
every call fails. `product_picture_vendor` reads the same declaration for
routing and returns `"host"` -- the declaration, not the resolved vendor -- so
`picture_search_status` applies the deck's five-vendor set rather than the
host's six-vendor one, and the Agent Hub card and the dispatch cannot disagree.
`product_page_search_vendor` derives that rendered selection for the readiness
probe by running the launcher's own `inherit_web_vendors` over the folder's
config, the host's config and the lane's keys -- the folder's declaration
where it names one, the host's choice where the launch would carry it, and the
schema default otherwise -- so a route cannot open on a vendor the rendered
lane does not search with (an env-only host key is not payable there, and a
deck key for another vendor blocks the host's choice).
_Avoid_: treating `"host"` as a vendor name -- it names the host's selection,
and `ppt_image_vendor` is what turns it into a vendor.

**Tool Registry** (`agent/tools/registry.py`):
The name→`Tool` table the Agent Loop dispatches into: resolves a tool by name and runs
its `execute` under a timeout, returning the string result or a structured error.
Three doors feed it, every one through `register` and its `admit_tool` check: the loop's
own wiring registers the builtin tools (`agent/loop/wiring.py`), the assembly root registers
plugin tools built by `PluginRegistry.build_tool` (`core/plugin_stack.py`), and `mcp_glue`
registers MCP tools per connected server.
_Avoid_: a fourth door -- a tool reaching the table any other way skips admission.

**Checkpoint** (`agent/loop/checkpoint.py`):
A once-per-turn commit of the session workspace into a shadow git repo (separate from the
user's `.git`), so an interrupted or failed turn can be rolled back. One `CheckpointService`
per working directory, cached by `AgentLoop._checkpoint_for()` and keyed on the directory
it covers: the running turn's (`_turn_checkpoint()`), or for an `exec` command and the
session-open warm-up (`_command_shadow()`) the directory a turn is bound to or, with none
bound, the one the command runs in. The same repo also answers what a file an `exec` command rewrote or removed held
before it. `ExecTool` holds it through `command_writes.ShadowTree`,
handed in by the loop, and does the measuring itself: `ExecTool.warm` starts staging the tree
in the background when a session opens on the directory (`session.create` /
`session.resume`, or the first turn where a session opens without either), and every
command stages it afresh inside its own call with `stage_tree`, into a per-process index of
its own (never the index the turn commit reads), waiting up to 120s for the staging itself
(a first use also sets the repo up, before that wait starts); a tree it cannot stage, or not
within that wait, leaves the command to run without a diff. `read_blobs` reads the old
contents back for the command's `file_written` diff and `file_removed` body.
A file's text leaves only where it is *trackable*: `CheckpointService.trackable`, the repo's
own rules (its default excludes and the user's `.gitignore`, `git check-ignore --no-index`),
judged without a tree, so a file the checkpoint would not store has no diff and a removal of
it goes out `withheld`, which nothing else may fill in.
_Avoid_: "shadow git" as the term — Checkpoint is the per-turn snapshot it produces.

**Silence Marker** (`agent/context/silence.py`):
What a model answers with to say a turn has nothing to report: `[SILENT]`, `SILENT`, `NO_REPLY`
or `NO REPLY` (`SILENCE_MARKERS`); `SILENCE_INSTRUCTION` is the two sentences that teach the
bracketed form. The turn's `Origin`, and whether its prompt taught the marker, pick the rule, in one
place (`is_silence`). A turn whose prompt does not end with `SILENCE_INSTRUCTION`
(`teaches_silence`) honours only `[SILENT]` itself with nothing but whitespace around it: a `USER`
turn, one with no origin, and a proactive one that was never taught -- a heartbeat task, a
sub-agent's relayed result, a sentinel notice. There a one-word answer such as `Silent.` or
`No reply.`, or a reply ending on one, is the model's answer, and is delivered. A turn from a
proactive origin (`PROACTIVE_ORIGINS`) whose prompt ends with it -- the cron reminder, a cron wake,
and a sub-agent's unprompted report --
reads the whole set by two rules (`reads_loose_silence`): the strict one (`is_exact_silence`), a reply that is exactly a
marker, with case, edge whitespace and stray edge punctuation forgiven up to `SILENCE_MAX_CHARS`;
and the loose one (`is_loose_silence`): nobody is waiting on such a turn and models wrap the marker
in a note on why they stayed quiet, so a marker alone on the first or last line, or a bracketed
`[SILENT]` opening the reply, is silence too, whatever the length. A turn whose caller waits on its
text (`reply_awaited`: an A2A one-shot turn, which runs as `HEARTBEAT`) takes no rule, and its reply
comes back as written, a marker included.
Only a turn that did not fail can be silent -- one that ran out of budget is, when its wrap-up is
a marker: a failed turn is a failure whatever its last text said, and a reply with no text at all
is not silence but an empty response, which **Empty-Response Recovery** handles.
_Avoid_: "empty reply" for silence — an empty reply is a failure; a Silence Marker is what the
model chose to write.

**Silent Turn** (`agent/loop/turn_path.py`, `agent/loop/recovery.py`, `spine/runner.py`):
A turn whose last reply is a Silence Marker the model chose to write. It ends as a success and
nothing is delivered for it: `_process_message` returns no reply, so a channel sends nothing, and
a surface that streams is shown none of the marker -- the `SilenceGate` holds the start of a reply
while it could still become `[SILENT]` (a reply that opens with anything but whitespace or the
bracket goes out at once), reads past an inline think block the way the loop does (the block streams
as it arrives, and what follows it is held; a closing tag with no block open is debris, as the loop
reads it, and does not end the hold), keeps holding across a stream cut while the reply could
still be the marker, and drops what it held when the loop reads the reply as
a marker (a turn that reads the loose rule, whose marker may close a report, holds the
whole call instead). An exhausted turn's wrap-up is gated and read the same way. The marker row
stays in the history holding the model's whole reply -- the marker, or, under the loose rule,
the note around it -- filed with `silent: true` so a reload does not read it as an answer, and it
carries the turn's Response Meta. The turn reports itself as
`TurnOutcome.silent` and, for a surface drawing it live, as a closing `NoticeKind.SILENT_TURN`
notice. Its detail is what that reply had streamed before it was read as the marker -- at most a
think block the model inlined ahead of it -- counted over the step a reader draws it in (its call and
a cut answer's continuations, or the wrap-up alone; `LoopOutcome.shown`), so a client takes back
exactly that suffix of the step's text and keeps the narration before it. The kernel holds no marker rules -- they live in `agent/context/silence.py` -- and the
spine's `TurnEnded` carries no flag of its own; what the kernel names of silence is the outcome
(`TurnOutcome.silent`), the notice (`NoticeKind.SILENT_TURN`) and which origins are proactive
(`PROACTIVE_ORIGINS`).
The `after_send` hook chain still runs, with
`outbound_content` None: a response modifier is left unasked, so a nudge it would pop stays
queued for the next reply, and the personalizer learns nothing; text a hook composes there is
delivered as the reply, the closing row is filed as that text rather than the marker, and the turn
is then not silent. A turn the message tool has already answered (`MessageTool.sent_in_turn`: a send
that went out, which the tool hands to the turn's own reader whatever chat the call names), or one in
which a tool delivered files the reader now holds, is not a Silent Turn whatever it ends on -- its
answer reached the reader, so no `SILENT_TURN` notice goes out and the turn reports an explicit
reply rather than `TurnOutcome.silent`; a marker it ends on is still filed `silent: true`, so a reload
draws the muted line after the delivered reply where the live view drew none. The turn's last
assistant row with text or tool calls -- the marker's row when it ends on one, else, after an empty
closing reply, which is not stored, its last tool call, not necessarily the send; never a notice the
runtime files after the turn -- carries that live verdict as `replied_via_tool`, and the two
surfaces that read a stored turn -- the ACP replay, which draws it, and the session list, which
orders sessions by it -- read the flag from
one place (`session/turn_shape.py`) rather than guess it from the calls they can see, where a send
that failed would look like an answer. Which turns they take back whole is one rule in the same
module (`TakeBack`), read by both and by the live turn: a turn the runtime opened that ends on a
marker no tool answered goes, the marker's row closing it. Such a turn files no unanswered-question
notice after its marker, so none is left behind as an orphan; a person's Silent Turn, which they
keep, still files it.
Distinct from a `no_output` failure. A Silent Turn is the model saying nothing on purpose, so it
succeeds; `no_output` is what a turn is failed with when its last reply was empty -- no text, no
tool call, no reasoning -- once every retry was spent, or, with recovery switched off, when its
last reply had no text and was not a refusal (`AnswerlessTurnError`). `NO_REPLY` names a marker,
never that failure.
_Avoid_: "empty reply" or "no reply" for a Silent Turn — an empty reply is **Empty-Response
Recovery**'s, and `no_output` its failure; "silent" for a failed turn that happened to say nothing.

**Empty-Response Recovery** (`agent/loop/recovery.py`):
The policy for a model reply that carries no tool call. `reply_kind` reads the reply as one
kind -- text, a Silence Marker, a refusal, a stream cut mid-answer, thinking with no answer, a
reply cut at the output ceiling with nothing in it, one cut at the context window before any
text, nothing right after tools, or nothing --
and `decide` names the move from that kind and what the turn has already spent
(`RecoveryState`), under `RecoveryLimits`. Text completes; a Silence Marker ends the turn as a
**Silent Turn**; a refusal (a `refusal` or `content_filter` finish) outranks the text that came
with it, which is the model's explanation, and is never resent: one switch to a fallback model, then
the turn fails; the fallback's answer opens a step of its own, and the refused words, shown live,
are not stored. A refusal is read off the finish or the OpenAI-shaped `refusal` field, which litellm
moves into `provider_specific_fields`; litellm's stream wrapper drops a chunk that carries only a
refusal, so a refusal an OpenAI-compatible model streams reaches Raven as an empty reply, and is
read as a refusal on the unstreamed resend below. A stream that ended after the reader had seen its
text -- an error, a stall, a terminal error delta, or a clean close without a terminal chunk -- is
CONTINUEd: `stream_llm_call` hands the words back as a reply finished `stream_cut`
(`hand_back_partial`, which only the loop's answering call passes: a sub-agent's dropped stream
still fails its run, and an exhausted turn's wrap-up still falls back to its static line) instead
of failing, unless `llm_retry_after_output` asks for the whole call again. A cut is read before any
marker, so a fragment that happens to spell one is continued rather than taken for silence, and a
stream that had already received a refusal finish keeps it, so the refusal is handled as one rather
than continued. The model is asked to go on, and the parts are joined, up to `MAX_CONTINUATIONS` times,
after which the partial is delivered with `PARTIAL_STREAM_NOTE` as an `interrupted` turn. A
continuation that comes back empty leaves what streamed as the answer, and on a person's turn, which
showed what streamed, so does one that is a marker on its own; a turn that reads the loose rule showed
nothing of it, so there such a marker is read with what came before it, on its own line, as the
reply uncut would be. Either way a continuation inside a think block the cut left open is read only
joined to what came before it. One that comes back as an error, a stream cut off before any new text
included, ends the turn at once on the partial with the note, as `interrupted`, with no wait and no
fallback model, and so does a turn that runs out of iterations or time while a continuation is still
owed, with no wrap-up. One that raises ends on the partial the same way, but not at once: only after
`stream_llm_call` has spent its reconnects and, on a failure it still reads as transient, waited out
`llm_error_retry_delays` (15, 30 and 60 seconds by default), with no retry notice shown.
On each of those exits the reply the turn ends on is the joined parts with their closed think blocks
taken out of the whole
-- a cut can split one -- and a block still unclosed left in as text, read for a Silence Marker by
the turn's rule as a reply with no cut is, and
one that is a marker ends the turn as a **Silent Turn**: nothing of it shown, its row filed
`silent: true`, no note, and the turn `interrupted` only when its budget stopped it. A cut answer
that, joined to what continued it, is nothing but a thought is the reply an uncut stream would have
given, and is read as that one: the thinking-only moves below, then the failure. A clean close
without a terminal chunk is a cut because litellm 1.112 raises `MidStreamFallbackError` when a
stream ends without a terminal `finish_reason`: the words the reader has already seen are continued,
not delivered as an `unknown` whole answer. A backend that never sends a terminal chunk therefore
has every streamed answer continued, and ends `interrupted` on the partial with `PARTIAL_STREAM_NOTE`
once `MAX_CONTINUATIONS` is spent. A route whose chunks never enter litellm's OpenAI chat branch
still ends on the wrapper's made-up `stop`, and its text is delivered as it stands; a body that
names no finish reads `unknown` and is delivered as it stands too. The continuation streams into the
step the cut answer opened, and one that calls a tool files the joined words on that call's row as
they came, inline thought and all, as an uncut call's row is filed. A
reply with only thinking is PREFILLed twice when there is thinking
to re-feed (`has_thinking_to_refeed`: reasoning text that is not blank, or thinking blocks; one
known only by its reasoning-token count, an empty think block or blank reasoning goes straight
on), then STEP_DOWNed: asked again at whichever of `high` and `low` lie below the turn's effort
(an unstated effort is above both), once each a turn and never at `minimal` (Codex refuses it),
the rungs skipped that the wire cannot tell apart (`LLMProvider.reasoning_wire_keys`). A reply
cut at the ceiling with nothing in it is CONTINUEd
with `OUTPUT_LIMIT_CONTINUATION` and a doubling `max_tokens` (held by the loop to the model's own
ceiling, through `send_max_tokens` pinned for the model it goes to, whatever the provider clamps,
and near the window to the room its prompt leaves), the effort untouched, then fails. A reply cut
at the context window before any text (`truncation_reason` `context_window`, which the Anthropic
Messages provider reports for `model_context_window_exceeded`) is a cut whatever it thought, since
re-feeding the thought or thinking less sends the same full window back: the prompt is shrunk as a
refused one is (`WindowPressure.OVERFLOW`) and the reply CONTINUEd with
`CONTEXT_WINDOW_CONTINUATION` and no larger `max_tokens`, and a prompt that cannot shrink ends the
turn at once with `CONTEXT_WINDOW_FAILURE`. Nothing right
after tools is NUDGEd once, then treated as nothing.
An empty reply is RETRYed: the same request resent unchanged, up to `empty_content_max_retries`
times, after a jittered backoff. On a streamed turn the first resend of a plain empty reply (not one
right after tools) asks the same model without streaming, since a stream can come back empty where
the plain call does not -- a dropped refusal, a gateway whose streams fail; it is one of those
resends, its answer is read as any reply and shown through the same sinks and gates a stream's
deltas pass, and later resends stream again. The resends are cut short by two zero-output replies
of one model and finish (`deterministic_empty`), or by a reply whose reported cost reaches
`empty_retry_cost_threshold_usd` (`resend_budget`, one resend). Once those are spent, a fallback
model is tried -- each once, with no resend, prefill or step-down on it, and the switch held for the
rest of the turn -- and then FAIL: status `error`, worded after Hermes per kind, with `no_output`
set when the last reply was empty (not thinking, a refusal or a cut). Resends, step-downs and
switches ask the same step again and bill no iteration; prefills, nudges and continuations are
steps. Recovery switched off completes any reply with text -- a cut stream's as an exhausted one
is, with `PARTIAL_STREAM_NOTE` and status `interrupted` -- and fails a refusal; an empty reply then
ends the turn with no text.
Either way a turn that reaches its end with no text raises `AnswerlessTurnError` rather than
replying -- unless one of its tools already put an answer in front of the reader (the message
tool's `sent_in_turn`, or an inline research answer the turn itself streamed). A turn the message
tool has already answered takes no RETRY, STEP_DOWN or FALLBACK and no FAIL: whatever the instant
moves (PREFILL, NUDGE, CONTINUE) did not mend ends the turn answered, with no text of its own. A
resend or step-down wait is announced as a `NoticeKind.LLM_RETRY` notice, `empty_reply` or
`thinking_only` as its detail, which is how a surface says the runtime is still working.
PREFILL is asked of the provider first (`LLMProvider.supports_assistant_prefill`): the Anthropic
family rejects a trailing assistant message while thinking is on, and through a gateway that
rejection can arrive as a stream that never yields a byte, so a provider that answers no never
gets PREFILL and no request handed to it ends on an assistant message.
_Avoid_: calling the whole mechanism a "nudge" -- nudge is one of its moves; reading FAIL as a
move of its own -- it is the answer given when there is nothing left to try; "retry" for a
step-down or a continuation -- RETRY resends the request untouched, and those change it.

**Model-Error Ladder** (`agent/loop/turn_path.py`, `RecoveryLimits.llm_error_retry_delays`):
The waits the Agent Loop spends on a model call that came back an *error* before it gives the
turn up. The provider's own retries are seconds long and suit a dropped connection; a gateway
serving error pages outlasts them, so a retryable verdict buys one rung of this ladder and the
same ask goes out again — the messages are untouched, so nothing is appended for the failed
call. The wait is announced as a `NoticeKind.LLM_RETRY` notice carrying the error *category*
(Empty-Response Recovery's waits use the same notice), which is how a surface can say the
runtime is still working rather than showing nothing for minutes. A streamed call whose error
comes back as a response with a fallback-worthy verdict goes to the next fallback model before it
waits, because only the plain path walks a model chain inside the provider. Every failure that
arrives without an exception comes back as a response, and so does a raised stall (a first-byte or
idle timeout) or `strip_images` verdict that came before any output; any other error the provider
raises mid-stream is reconnected and waited out on this same ladder inside the stream, then ends
the turn with no fallback model tried. A non-retryable verdict, or a spent ladder, ends the turn.
_Avoid_: "retry" unqualified — Empty-Response Recovery's RETRY resends the same request after a
call that *succeeded* and returned no text; this one answers a call that failed.

**Call Record** (`contracts/llm_provider.py`, `providers/call_record.py`):
What the transport did on one model call, carried on `LLMResponse.call_record` and stored
under `call` in the `llm.output` audit artifact: HTTP status, the backend that served it and
the model it served, each only where the *response* named one (`served_by`, `served_model`
-- a stream names no model at all, because the client library substitutes the request's),
the upstream's generation id, the response headers, and the response body when the call
delivered nothing. Built only by
`providers/call_record.py`, which owns the caps (`MAX_BODY_CHARS`, `MAX_HEADERS`,
`MAX_HEADER_VALUE_CHARS`), replaces the value of any credential-named header, and scrubs
the body. The request half is not in it: `observability/semconv.request_facts` derives the
messages+tools payload's size and a picture count from the messages, on the `llm.input`
side -- the conversation as the provider received it, not the body the client serialized.
_Avoid_: "transport failure" for this — that is the *verdict*
(`providers/transport_failure.py`) reached about a call; a Call Record is the evidence, and
is written for every call whether or not any verdict was reached.

**No-Progress Ladder** (`agent/loop/no_progress.py`):
The three bounded steps `NoProgressGuard` takes against a call that keeps working and keeps
answering the same thing: append a nudge to the working result (`_NO_PROGRESS_THRESHOLD`
identical answers), refuse the call without running it (`_NO_PROGRESS_REFUSE`), then end the
turn (`_NO_PROGRESS_REFUSALS_MAX` chances spent). Keyed on the call *and* its
answer, so a poll whose answer moves is never a repeat; the refusal additionally requires that
nothing else answered anything new in between, which is what keeps a wait loop's identical
`sleep` alive **while the check beside it answers something new** -- a poll answering
byte-identically satisfies neither half, and freezes with the sleep. The freeze is evidence
rather than a verdict: it stores the novelty count that established it, and `check` runs the
pair again once that count has moved, so intervening real work rescues a call the model needs.
Each rescue spends from the same `_NO_PROGRESS_REFUSALS_MAX` budget the refusals spend, so a
turn producing one new answer per `_NO_PROGRESS_REFUSE` repeats is still bounded. The turn is
the largest thing it stops -- it never ends the run.
_Avoid_: "loop break" — that is the sibling guard for a call that keeps *failing*
(`agent/loop/failure_streak.py`), and it counts consecutively where this counts per turn.

**Synthesis**:
The tools-disabled final LLM call the Agent Loop makes when a turn has to stop early — it hit
`max_iterations` (default 40), or the No-Progress Ladder ended it: it summarizes progress and
returns partial results, and the turn ends with status `interrupted`. The prompt names which
reason, because a model told the wrong one summarizes the wrong thing.
_Avoid_: "timeout" — Synthesis is iteration-bounded, not time-bounded.

**Personalizer** (`agent/personalizer/`):
The four-step preference flow wrapped around a turn: classify whether a preference
question is needed, ask it, run the Agent Loop, then post-learn signals from the
finished turn.

**Context Builder** (`agent/context/`):
The bootstrap/identity renderer (`ContextBuilder`) that loads Bootstrap Files and the
runtime-context block, feeding the Context Engine's segments.
_Avoid_: conflating with `ContextAssembler` — Context Builder renders identity pieces;
the Context Engine assembles the whole window.

**Spine** (`spine/`):
The single backbone every turn flows through: one entry
(`Scheduler.submit(TurnRequest) → TurnHandle.result()`) and one exit (`emit(Deliverable)`).
A handle resolves three ways: the `TurnOutcome` of a turn that answered, the `TurnFailed`
its Lane filed for a turn that failed with a name, or `None` when it was cancelled or never
ran (a queued turn drained by a stop, an inject merged into a turn that did not answer).
A `TurnFailed` is `reported` when the runner worded `error` itself (an `AnswerlessTurnError`)
rather than it being whatever a crash carried — in-process only, so a consumer deciding what to
show a stranger can quote a report and refuse to quote a crash.
A `TurnFailed` may also carry `full_detail`, the failure's long account, which the runner builds and
the lane copies off the exception (see **AnswerlessTurnError**).
Per-conversation **Lanes** are the unit of both ordering and cancellation. Deliberately
not a broadcast bus.
_Avoid_: "the bus" — there is no Bus; "queue" for Lane — Lane is a serial+cancel domain.

**Lane**:
The per-conversation serial execution domain inside the Scheduler: runs one turn at a time
and is the unit of cancellation. A stalled Lane never blocks other Lanes. A conversation can
be a *sub*-conversation: a Direct Chat runs on `session#agent/handle`
(`raven.spine.turn.direct_lane`), which is what lets several instances answer at once while
the main agent keeps its own serial lane.
Every task the Scheduler starts for a Lane -- its worker, each turn, and the idle reaper -- begins
from a fresh copy of the Scheduler's home context, the context it was built in; a turn inherits
neither its submitter's context nor the worker's, and what one turn sets never reaches the next.
Whatever a host wants every turn to see (the surface's approval families, for one) must therefore
be set before the Scheduler is built.
_Avoid_: conflating Lane with OriginPools — different dimensions (ordering vs. concurrency).

**TurnRequest**:
The single input to Spine: carries `origin`, `source`, `text`, `media`, and `busy` policy.
Replaces the old `InboundMessage`.
`dispatch_link` is the `(trace_id, span_id)` of the span that dispatched the work a turn reports on,
set only by the submitter announcing a dispatched result; the kernel carries it to the runner
uninterpreted, and the turn's `session.turn` span records it as `trace.dispatched_by_span_id` /
`trace.dispatched_in_trace_id` -- that link and no other: a turn opened inside an active span
(a scheduler built inside one keeps it for every turn) drops the link the root span would take
from it. It is explicit because a turn no longer inherits its submitter's context.

**Deliverable** (= `RunnerEvent`):
The union of all content-type events a runner can emit: `Text | MediaOut | StreamDelta |
Reasoning | Notice | ToolEvent`. Routed to delivery outlets by the `DeliveryHub`.
Replaces the old `OutboundMessage`.
_Avoid_: conflating Deliverable with lifecycle events (`TurnStarted`/`TurnFailed`/`TurnEnded`) —
those are emitted by the Spine worker, not a runner.

**RetryDeliveryError**:
A transient outlet failure carrying a continuation for its unacknowledged work.
The `DeliveryHub` retries that continuation under the original deliverable's retry budget;
acknowledged parts need not be replayed. Defined in `raven/spine/delivery.py`.

**AnswerlessTurnError**:
The exception a runner raises to say the turn it ran ended with no answer and that its message is
already the report a reader should see — the model call the loop gave up on, in the provider's words,
or the loop's when the provider gave none; or a reply that Empty-Response Recovery could not mend
(nothing, only thinking, a cut that stayed cut, a refusal), in Hermes's wording for that kind.
`no_output` marks the turn whose last reply was empty -- no text, no tool call, and no reasoning,
refusal or cut at the output ceiling -- once recovery was spent, or, with recovery off, any last
reply without text but a refusal; the attempts before the last are not covered.
`describe_failure` passes its text through unchanged (it arrives bounded from the layer that built
it), and the `turn_ended` marker that says so is filed before the failure leaves the loop. The marker
is worded twice, for its two readers: `turn_ended.reason` keeps the provider's account for whoever is
diagnosing the failure, while the entry text the model reads back names the failure's category and
endpoint only — a vendor body is not history the model should spend context on or try to answer.
Beside that bounded report a failed turn may carry `full_detail`, the same account at length --
credentials scrubbed, capped at the call record's body ceiling. The runner builds it
(`agent/loop/failure_text.py`), since the kernel imports nothing to scrub with, and sets it on the
exception it lets out; the lane copies it onto `TurnFailed.full_detail`, and it is filed on the
marker as `turn_ended.full_detail`, only when the bounded text left something out.
Both use the base exception's instance storage so a foreign property cannot substitute a value
or disrupt failure reporting. The turn path and runner reuse the same scrubbed account.
_Avoid_: conflating AnswerlessTurnError with `TurnFailed`, the lifecycle event the Spine worker
emits for any exception a runner lets out, this one included.

**Turn End Record** (`agent/loop/turn_path.py`, `agent/loop/_shared.py:LoopOutcome`):
Why a Turn ended the way it did, in names a program can branch on: `status`
(`completed` / `interrupted` / `error`), `stopped_by` and `failure`. `stopped_by` is what
ended the turn before the model finished on its own, when a limit, the host or the runtime
did it: `iteration_cap`, `wall_clock` or `stalled_tool` (each `interrupted`), `report_now`
(the host asked for a final reply and got a synthesized one) or `action_blocked` (a tool's
refusal ended the turn on its continuation question) -- the last two `completed`. An
`interrupted` turn with no `stopped_by` is one whose cut answer's stream died and whose
partial was delivered as it stood. `failure` is set only with `error`: the name of what the
turn failed on -- a model call the loop gave up on, by its category
(`ErrorClassification.category`: `first_byte_timeout`, `rate_limit`, `server`, ...), or a
reply Empty-Response Recovery could not mend, or was switched off and so never tried to
mend, by its `ReplyKind` in lower case (`empty`, `thinking_only`, `truncated`, ...). With
recovery off the loop takes an empty reply at its word, the caller fails the turn on it, and
the record still says `error`. A budget or the host's report request that ends the turn
instead is what gets recorded, by `stopped_by` alone. The same values reach the `LoopOutcome`
its caller reads, the `turn_end` record a terminal hook reads, and -- written once, from the
turn's last attempt -- the `session.turn` span (`turn.stopped_by`, `turn.failure`), so the
Trajectory Entry of that turn carries them in its `meta` and a Main-line Turn's
`trajectory.turns` row carries each one when the turn had it, which is what the export page's
picker says on the row. The span carries the loop's own account. A turn whose loop was
cancelled before it returned, or raised, has none of it: the path it leaves by files the
`turn_ended` marker that alone says how it ended. A turn the loop failed goes the same way
and carries both -- the marker keeps the failure in text, the record in names -- unless a
terminal hook salvaged an answer: that turn is delivered with `failure` still named and no
marker, so the export page says `Failed` beside the reply the hook wrote. A turn cancelled
after its loop returned, as its reply was sent, keeps what the loop recorded and files no
marker.
_Avoid_: reading it as the Stop Reason, which is what Raven reports over ACP for a turn, or
as the `turn_ended` marker, which is filed only when the turn raises before its reply is
saved, and says how it ended in text rather than in names.

**OriginPools**:
Per-origin concurrency gates: a `USER` pool, a `system` pool for proactive origins
(`PROACTIVE_ORIGINS`: `SENTINEL`, `CRON`, `HEARTBEAT`, `SUBAGENT`), and a `direct` pool for Direct
Chats, sized independently with no borrowing. A user turn never waits on a proactive task's LLM slot, and
never waits behind several sub-agents answering. The direct pool is chosen per *request*
rather than per origin - a Direct Chat is a `USER` turn, and an origin of its own would need
a deliberate home in every origin switch in the codebase.

### Proactivity

**Proactive Engine**:
The subsystem that decides when the agent acts unprompted. Contains exactly two
trigger paths: Sentinel (event-driven) and Scheduler (time-driven).

**Sentinel**:
The event-driven attention pipeline inside the Proactive Engine:
attention producers → predictor → trigger policy → executor → feedback.
_Avoid_: using "Sentinel" as the name of the whole proactivity subsystem (stale README usage)

**Scheduler**:
The time-driven trigger path inside the Proactive Engine: cron jobs and heartbeat.
_Avoid_: conflating with Sentinel

**Fire-at-origin**:
The cron ownership rule: a job is claimed and delivered only by the runner that
owns its creation-time channel binding (`payload.channel/to`) — the gateway for
enabled IM channels, an open TUI session for `tui`.
A job whose surface is closed waits (recurring) or lapses (one-shot `at`,
dropped at that runner's next startup); there is no trigger-time re-routing.
_Avoid_: reintroducing fire-time channel selection (the retired
`cron.forward_channels`) — bind the target at creation instead. The `cli`
channel value is retired with the REPL; stored `cli`-bound jobs migrate to
`tui` at load time.

**Fixed-delay interval**:
The scheduling contract for `--every` jobs: the next run is computed from the
moment the previous fire **completed**, not from the moment it was due. A job
that takes 15s to run therefore repeats every `interval + 15s`, and its clock
drifts by design — the property being bought is that a slow run can never
overlap itself or leave a backlog to catch up on.
_Avoid_: calling this fixed-rate, or reading `--every 2m` as a promise to fire
on the two-minute mark; calendar-anchored schedules are what `--cron` is for.

**Predictor**:
The Sentinel pipeline stage that turns signals into predicted user needs (the
proactive side of prediction).
_Avoid_: conflating with the Memory Engine's Foresight — Predictor is the live stage,
Foresight is the stored memory artifact.

### Channels & Front-ends

**Channel**:
A platform adapter (`channels/base.py:ChannelBase` -- inherited for the plumbing,
and satisfying the `Channel` paper: telegram, matrix, discord, ...) that connects
an external chat platform to the Runtime; managed by the ChannelManager in
gateway mode.
_Avoid_: calling the TUI a channel — `channel="tui"` on a message is a routing tag, not a Channel

**TUI**:
The terminal front-end (`ui-tui/`) and the only interactive local front-end; talks to
the Runtime solely via the RPC protocol. Not a Channel.

**CLI**:
The one-shot command-line entry point (`raven <command>`) for operations and
configuration. Not a conversation front-end.
_Avoid_: using "CLI" for the interactive REPL (retiring)

**Routing Profile** (`routing/profiles.py`):
A named quality-versus-cost weighting the model selector scores candidates with:
`RoutingProfile(quality_weight, cost_weight)`, three shipped names in `ROUTING_PROFILES`
(`best` 0.99/0.01, `balanced` 0.50/0.50, `eco` 0.20/0.80); `routing/selector.py` combines
a model's quality score and its cost score by these weights.
_Avoid_: confusing with Routing Tag — the tag names a turn's recipient, the profile weighs models.

**Routing Tag**:
The `channel` field on a `TurnRequest`; names the recipient — a Channel, or the TUI.

**Deliverable**:
An output file the agent hands to the user through the `deliver_files` tool, addressed by an
opaque token in the persisted registry (`deliverables/deliverables.json`) rather than by path.
Web-channel only: the download UI exists only there, and the tool is not registered on any
other surface.
_Avoid_: calling any file the agent wrote a Deliverable - only a `deliver_files` call makes one.

**Delivery Manifest**:
The structured list of Deliverables a single `deliver_files` call produced (name, size, media
type, token), carried on `ToolEvent.metadata` so it reaches the web UI and persists in message
history. Never carries file bytes.

### Token Efficiency

**TokenWise**:
The token-efficiency shelf (L3): a set of independently toggled TokenStrategies, not a
single module.

**TokenStrategy**:
One independently enable-able efficiency measure, implemented as a `TokenStrategy` ABC
with `before_llm_call` (may rewrite messages / tools / model) and `after_llm_call`
(observes usage) hooks; e.g. usage tracking, cache optimization, smart routing.
_Avoid_: bare "Strategy"

**StrategyRegistry**:
The ordered chain that wraps every Provider call, invoking each registered
TokenStrategy's `before_llm_call` / `after_llm_call` hooks in registration order.
`before` errors propagate (a bad request fails fast); `after` errors are logged and
swallowed so telemetry never crashes the turn.

**UsageTracker**:
The shipped TokenStrategy (`"usage_tracker"`) that records each call's UsageSnapshot and
rolls token counts and USD cost up into per-session, per-day, and lifetime aggregates.

**CacheOptimizer**:
The shipped TokenStrategy (`"cache_optimizer"`) that places Anthropic's ≤4 ephemeral
`cache_control` breakpoints adaptively (tools tail + system tail + a rolling message-tail
window). When the compacting History Strategy flags the message its next summary is
expected to end on (`cache_compaction_boundary`, opt-in through `context.cache.compactionBreakpoint`),
that mark takes the rolling window's oldest slot: the summary replays an earlier request as
a byte prefix that stops behind every rolling mark, so it is the only breakpoint the
summary can read back past the system head. A Hermes-faithful `SystemAndTailCacheStrategy`
ships alongside as an A/B reference.

**UsageSnapshot**:
The token/cost accounting unit for a single LLM or built-in image-generation API call: input / output / cache-read /
cache-write / reasoning tokens plus provider-reported USD cost. Missing cache
counters and cost remain unknown, distinct from zero. The tracker persists version-2
records and counts missing values alongside its aggregates; old estimated costs do not
contribute to reported-cost totals. Chat, Responses, and Anthropic adapters interpret
API-returned numeric `usage.cost` as USD regardless of provider or endpoint; compatible
gateways must use that unit. Other monetary fields and SDK estimates are not inferred.
The built-in image tool records each returned generation/edit response before saving
image files, through the runtime UsageTracker. Unreported image input/output tokens
remain null in telemetry and are counted as missing in aggregates.
_Avoid_: the turn-end wire payload is `TurnUsage` (rpc/models.py), not UsageSnapshot.

**Provider**:
An LLM vendor adapter (`providers/`: Anthropic, OpenAI, Gemini, …), shared by the
agent loop and the subsystems it runs on the side.
_Avoid_: conflating provider (vendor) with model (a model name a provider serves)

A Provider is described along four independent axes -- identity, connection, routing,
and what its models can do -- each with its own home. Mixing them in one record is what
left per-model facts nowhere to live and per-provider facts stated in several places at
once. The terms below name the pieces those axes are built from; they are properties of
a model or of a connection, not four synonyms for Provider.

**Model Ref**:
The canonical way a model is written down: `provider/model`, naming whoever serves it.
Usually that is the section it was configured under; where a Provider declares
`skip_prefixes` it may instead be the gateway already named in the id
(`openrouter/z-ai/glm-4.6` stored under `zai` keeps OpenRouter's name, because
OpenRouter is what serves it). Produced by `providers/wire.py::stored_model_id`, which
every surface that persists a choice goes through.
_Avoid_: "model id" for the stored form when the sent form is also in play — say Model
Ref or Wire Model.

**Merge Key**:
The identity of a Model Ref for comparison and de-duplication — the provider and the
vendor's own id, spelling-folded. Two refs naming one model share a Merge Key whatever
spelling either was written in.

**Wire Model**:
The form a Model Ref takes on the request: a LiteLLM route string, an Azure deployment
name, or a Codex slug. Derived, never stored, and derived in one place
(`providers/wire.py::wire_model`).
_Avoid_: treating the stored and sent forms as one string — they differ per provider.

**Auth Method**:
One way of connecting to a Provider: what credential material it needs (as an AND of
OR-groups), how that material is obtained, where it is kept, and how it is verified.
A Provider may declare several and is usable when any one is satisfied.
`providers/auth.py::credential_status` answers "is this Provider usable", and is the
only place that may: seven surfaces once decided it independently and disagreed with
each other on the two configurations that made the rewrite necessary.
_Avoid_: "credential kind" for the whole shape -- that names only the material.

**Auth Shape**:
Which of four ways setting up a Provider goes: a sign-in, an address, a key with an
address, or a key alone (`providers/registry.py::auth_shape`). What the onboarding
wizard and the model picker branch on, and coarser than an **Auth Method**: a shape
says what the user is asked for, a method says what satisfies the connection and
whether it is satisfied.
_Avoid_: deriving it a second time from `is_oauth` / `is_local` / `requires_api_base`
-- that list is already read in two places, which is one more than the Auth Method
entry above says this family may have.

**Model Row**:
One model as a person reads it: a Model Ref plus a label and a description, tagged with
the source that supplied them. Display only — nothing shaping a request reads a Model
Row (`providers/catalog.py`).
_Avoid_: confusing it with what a model can *do*. Whether a request may carry
`cache_control` blocks is a Prompt Cache Breakpoint question, not a Model Row one.

**Model Tags**:
What a model can do, as the closed set of names the pickers draw as icons -- capabilities
plus what it reads and writes (`providers/registry_data.py`, three packaged files).
Display only, like the Model Row that carries them, and specifically not the answer to
"may this request carry an image": that is a Prompt Cache Breakpoint's sibling question,
answered per wire and per model by `capabilities.supports_vision` and `ProviderSpec`.
An absent tag means the registry publishes nothing, never that the model cannot.
_Avoid_: reading a context window off them -- the registry deliberately carries none, and
the window is a Token Rates question because it sizes the next request.

**Model Overlay**:
What a user states about a model no catalogue carries — a label and a description for a
self-hosted deployment. Beats the catalogue for the fields it sets.

**Prompt Cache Breakpoint**:
An Anthropic-shaped `cache_control` marker placed on a request so the prefix before it is
cached. Whether one may be placed is **(wire x model family)**: the wire has to have
somewhere to carry the field (`ProviderSpec.supports_prompt_caching`, a property of the
API being spoken) *and* the model's vendor has to be the one that reads it. A gateway
accepting the field is not the same as its upstream honouring it -- OpenRouter carries it
for every model it fronts and forwards it to vendors that bill the prompt twice.
Decided once, in `providers/prompt_cache.py`, which every marker asks.
_Avoid_: reading LiteLLM's per-model `supports_prompt_caching`, which answers "does this
model cache at all" -- a different question, and the one that produced the doubled bill.

**Token Rates**:
What a model costs per token, and separately how much context it holds. Both are facts
about a Provider's catalogue, so both are resolved in `providers/rates.py` rather than by
whoever is about to report a number. The two are deliberately sourced differently: rates
price a call after it happened, so the ladder may reach a community-maintained catalogue;
a context window sizes trimming and therefore shapes the *next* request, so only the
tables that also route may answer it. The window walks its own ladder
(`effective_context_window`): an explicitly configured value wins outright, then the
model's real window, then the module's documented fallback -- and a gauge that cannot
resolve the real window reports 0 so the UI shows its empty state rather than a number
that is nobody's.
_Avoid_: "pricing" for the resolution -- that names the arithmetic on top
(`token_wise/pricing.py`), which is a different module for a reason.

**Configured provider**:
`agents.defaults.provider`: which vendor's credential serves `agents.defaults.model`.
Said by the user, derived by nothing -- every surface that changes the model writes the
pair, and `config.set model` refuses a model without one. A config predating that rule
carries the empty string until the loader resolves it once and writes the answer down
(`config/loader.py::_migrate_auto_provider`); until then the vendor is derived from the
id, which is the guess the field exists to end.
_Avoid_: "pin" for this -- **Subsystem pin** above is a different thing (a model for one
subsystem, not for the conversation). Also avoid reading it as a provider *signal*: a
name says which section to ask about, never that the section holds credentials.

**Provider Endpoint**:
One url/key/headers group a provider section offers, of possibly several
(`ProviderConfig.endpoints`, resolved through `providers/endpoints.py::provider_endpoints`
whichever spelling the section used -- explicit list, Gemini's `api_key_list`, or the
flat fields). Several endpoints on one section mean several accounts on the same vendor;
`EndpointRotorProvider` spreads and fails over across them.
_Avoid_: two same-sounding neighbors. Routing's `ModelEndpoint` (`RoutingConfig.models`)
keys by *model* and picks a backend per request; a Provider Endpoint keys by *account*
under one provider. And a bare `api_base` is one endpoint's address, not the endpoint --
an endpoint is the whole credential group under a label.

**ResolvingProvider**:
The Provider the gateway is built with (`providers/resolving_provider.py`): it
holds no endpoint of its own and dispatches each call to the vendor adapter that
`Config.get_provider_name(model)` resolves to, memoized per vendor. Lets two
sessions on two vendors run concurrently without swapping a shared adapter. It is
the gateway's entire provider only with routing off or on the `ecoclaw` backend;
with `routing.backend == "knn"`, `build_model_routing` wraps it as
`PerModelProvider(..., fallback=ResolvingProvider)`, so routed model names go to
their configured endpoints and every other model still resolves through it.
_Avoid_: confusing it with ModelRouter / KNNModelRouter, which select a *model*;
this selects the *vendor* for an already-chosen model.

### RPC Protocol

**RPC Protocol**:
The single transport between Runtime and any interactive client (stdio pipe / Unix socket
for the TUI, a WebSocket for `raven serve`), carrying two message kinds: Request/Response
(client → Runtime method calls) and Notification (Runtime → client one-way events).
The rpc surface also hosts the CLI in-process: `cli.dispatch` runs Typer commands,
`commands.catalog` reflects them into the slash catalog, and the console injection
redirects their output — a surface-to-surface dependency the layer rule permits, recorded
here so it is a seat and not a surprise.
_Avoid_: calling it TUI-RPC — the terminal is one of its clients, not its owner; and calling
a Notification "the bus" or "broadcast" — Spine events never cross into a client directly

**Turn Event**:
A typed payload streamed to the TUI over Notifications while a turn runs
(e.g. `cron.delivered`, `confirm.request`).

**Subscription**:
A TUI client's registration to receive turn events for a session.

**Confirm Round-Trip**:
The interaction pattern for destructive operations: one `confirm.request` Notification
out, the turn pauses, one answering Request back.

### Context

**Context Engine** (`context_engine/`):
The layer that assembles each turn's LLM window. One unified engine —
`ContextAssembler` (`context_engine/assembler.py`) — runs an ordered pipeline of
SegmentBuilders in two phases: Phase A builds the system prefix in parallel, Phase B
budgets history serially against that fixed overhead. The historical
`legacy` / `curator` / `default` engine split was collapsed into this one engine;
which builder fills the history slot is the History Strategy.
_Avoid_: calling the history strategy an engine — it is one builder inside the
one engine, and it is the only scheme registered for Segment 6.

**SegmentBuilder**:
A pluggable contributor to the prompt; each builder produces one Segment for a fixed
slot in the pipeline. Builders run in `order`, optionally flagged `needs_prefix` to
defer into Phase B.

**Segment**:
A SegmentBuilder's uniform output: system-slot text, optional history (only the
History Strategy's builder sets this), and metadata merged into the assembled context.
A turn-scoped segment may also declare `items` (the rendered text of each unit it is
made of) and `render` (renders the part from a subset of `items`, in their original
order, `""` for none), so the assembler can drop the items already recalled; a segment
that declares neither is one item, its whole text.

**History Strategy** (`context_engine/history/`):
The scheme that fills the history slot, named by `context.history.strategy` and
resolved through the registry in `context_engine/history/__init__.py`, which is
the only importer of a strategy and refuses an unknown name at startup.
`compacting` hands history over verbatim until the window nears its
trigger, then prunes large tool results to a one-line record and a Source Ref,
drops whole groups behind a fold, and past that writes a History Checkpoint.
It is the only registered strategy; a config still naming the retired
`curator` is migrated to `compacting` once and told so. Each registry entry
declares `owns_compaction` and
`mints_source_refs`, which the host reads before any turn.
_Avoid_: calling it an engine; it is one builder inside the one engine.

**History Checkpoint** (`context_engine/history/compacting/checkpoint.py`):
The user-role message the compacting strategy puts where the history it removed
used to be: either a fold (counts and a ref, no model) or an eight-section
summary (Goal, User Constraints, Decisions, Artifacts, Findings, Open Threads,
Next Step, Pointers) written by the turn's model. Its chain is stored under
`memory/.context/checkpoints/` and restored per Session Revision, so a new
process resumes without compacting again; a later one `supersedes` the earlier.
It carries `_history_checkpoint` in the window so the in-turn head summary never
re-summarises it.
_Avoid_: confusing it with the in-turn head summary (`agent/window`), which is
written mid-turn for the working transcript and is never filed.

**History Window** (`context_engine/history/compacting/window.py`):
The current model-facing history, including the standing History Checkpoint
and the messages retained around it. After a turn's session log is saved,
Raven updates `history_window.sqlite` in the session's metadata directory
with the projected rows, their source ordinals, and the last aligned request
prefix. A later turn loads these rows for the same Session Revision and
projects any new or changed rows against the current budget. The original
JSONL messages still serve transcript readers and Source Refs. A request
prefix saved with compatible system instructions and tools can also be used
for the next summarising call, including after a restart.

**Runtime Context** (`context_engine/runtime_context.py`, `segments/render.py:build_runtime_context`):
The block each turn's user message opens with: the current time, the chat id, and
any tool, agent roster, or session notices. The channel tag and the surface usually hold for the whole
conversation, so they close the system prompt instead, under `# This Conversation`
(`segments/render.py:build_conversation_context`), which writes them only when they are
names (`spine.message.SOURCE_NAME_RE`), and `turn.send` refuses any other channel; that
prompt is shared by every conversation on the same channel and surface, which is why the
chat id stays in the block. A conversation that moves (the heartbeat session picks its
channel per run, a linked chat runs as its own channel inside a page session, two surfaces
can share a session) gets a new prompt at the move. The assembler records the lines on the
message, the session write keeps the user's words in `content` and files the lines beside
them as `runtime_context`, and the history projection, `HistoryTrimmer.history_from_ids`,
joins them back through `replayed_content` the way they were
sent, so a later turn replays the block byte for byte and the provider's cached prefix
still matches through it. The envelope carries only those lines: the scent menu rides the
Turn Scratch, filed and replayed apart from them. Tool notices are sent as changes: a plugin's line goes out when it
differs from what the replayed blocks already say, a plugin no longer noted gets a cleared
line, and a compaction that takes the blocks out has them told again; an overflow reclaim,
which trims the history after the question was built, puts what it took back into the
question's block.

**Prompt Baseline** (`context_engine/prompt_baseline.py`):
A captured input to the prompt prefix. The tool array and the agent roster in
Delegation share a refresh record filed on the user row of a compaction turn.
The next assembly reads that record before building the prefix. Undoing the
turn that filed it can recapture the tool array. Until a refresh,
sources describe live changes through Runtime Context. Context segments may
file a baseline by source name, while the tool registry keeps its captured
array in memory. Dispatch continues to check live availability and turn-level
restrictions. A baseline records the durable compaction generation it was
captured at together with the session revision scope it was captured in, so a
compaction committed before its turn row was filed is recovered on the next
assembly instead of leaving the prefix on the old baseline, and a generation
counted again in a new scope after an undo is not mistaken for one the new
scope already recorded.

**Wire Content** (`context_engine/runtime_context.py`, fields `wire_content` / `wire_after`):
The form a row was sent in, filed beside the display form when the two differ. `content`
keeps what a reader sees (the user's words, the filed picture note); `wire_content` keeps
the body the model received (an attachment note, a hook rewrite, the live wording of a
withdrawn-picture note). `wire_after` keeps the rows sent after a kept row that are not
display rows: the scaffolding a recovery appended (the empty placeholder, the nudge, the
continuation; not a thinking-only prefill, or any assistant scaffolding row that would replay
beside another assistant row, which the request could not carry as sent), and the user
message carrying a tool result's pictures on a transport that cannot put one in
`role="tool"` -- marked `attached_image`, its pictures archived as Image Refs, replayed only
to a model that can see one and with the window's live mark back on it. The tool row whose
notice points at that carrier files `attached_notice`, the offset and count of the notice the
loop wrote; a replay to a model that cannot see pictures rewrites that notice alone, and the
same words anywhere else (a file the tool read, a user's message) replay as sent.
`HistoryTrimmer.history_from_ids` replays them in place without filing them as display
rows, the after-turn view leaves them out, and the token estimator counts both fields. The
provider payload never carries either field directly: the history projection puts the
wire form back into `content`.
_Avoid_: folding the wire form into `content` — readers would show assembly prose or
recovery scaffolding as the user's words, and the replay would lose the bytes the model
was sent.

**Source Ref** (`utils/refs.py`, `session/refs.py`):
A `[[ref store/scope#lo-hi]]` token naming verbatim entries of an append-only
store; for the session log the scope is the Session Revision's
`<log_id>@<generation>`. A rendered ref is a promise that `context_retrieve`
returns the stored original byte for byte, which is why that tool is registered
only beside a strategy that mints refs.
_Avoid_: treating a ref as a citation the model may paraphrase; it is an address.

**Session Revision** (`contracts/context.py`):
The identity of one append-only view of a session log: `log_id` (new on `/new`)
and `generation` (bumped by an undo, or by a save that finds another writer
changed messages this copy had already filed; another writer that only appended
leaves it alone). Saves merge it across processes, taking the most recent
clear's id and the larger generation, so a ref minted before an undo or a `/new`
misses instead of naming a different message.

**Turn Scratch** (`context_engine/scratch.py`):
The tagged block appended to the end of the turn's user message carrying, in this
order, the skill menu (Scent Menu, source `scent`, always, whatever
`context.cache.turnScratch` says) and then each turn-scoped segment, meaning a phase-A
segment whose builder declares `stable = False` (today `# Memory`), by `order`. It is
filed with the turn and replayed byte for byte: `_save_turn` cuts the text the assembler
recorded (`_turn_scratch`) out of `content`, which stays the user's words, and files it
beside them as `turn_scratch`, with `turn_scratch_tail` (what followed it in the sent
body, when non-zero), `turn_scratch_parts` (`[source, length]` per part, in slot order)
and `recalled_items` (the item keys it carried). `HistoryTrimmer.history_from_ids`
puts it back in place through `replayed_content` and sets `_turn_scratch`,
`_turn_scratch_parts` and `_recalled_items` on each rebuilt user row, so readers that
strip by the private key (`turn_question`, the watched-work judge, the after-turn view,
the ppt ledger) see the same mark on history rows as on the envelope. Readers strip the
recorded text, never whatever merely contains the tag; only trajectory replay cuts by
tag, from both sides of a comparison. The slot keeps the system prompt byte-identical
across turns and, because the filed form equals the sent form, the history behind it
reads back too. Growth is bounded at recall: an **item** is the rendered text of one
recalled unit (a skill menu line, a memory section or hit; `Segment.items`), keyed
`sha256(source + "\n" + text)[:16]`, and once the history is built the assembler drops
every item whose key a replayed user row already carries and rebuilds the scratch from
what is left (the history is budgeted against the whole scratch, a ceiling), so what is
sent is what is filed. A part with nothing left, and a
scratch with no part left, is not sent. A key is read from the filed field only, never
from `content`, so text a user pastes counts for nothing; rows filed before the keys
existed carry none and count nothing; what a compaction took out is recalled again. An
in-turn reclaim does not write a lost item back; the next turn sends it again. The
trade-off: recalled text sits in a user-role message rather than the system prompt; its
untrusted-data fence and the scratch tag still say what it is.
`context.cache.turnScratch = false` puts the segments back in the system prompt, leaving
the menu alone in the scratch.
_Avoid_: calling it "injected memory" — it is a slot, and what occupies it is
whatever the builders declared too volatile for the system prompt.

**Prompt Segments**:
The ordered blocks `ContextAssembler` renders into the system prompt, one per
SegmentBuilder: `# Raven` (identity), the Bootstrap Files block, `# Active Skills`
(always-on), and `# Memory` (host `user.md` ⊕ EverOS recall). The history
strategy may append a segment 6 block of its own; the compacting strategy does
not. Under Turn Scratch, `# Memory` rides in the user message instead.
Retrieved skills have no segment: they reach the model as the Scent Menu (see
Skill Discovery). `context.dropSegments` names, by builder name, the host segments an agent does
without — an agent whose bootstrap files carry its own identity drops `identity`.
_Avoid_: treating the system prompt as one opaque blob — each segment has an owner and order.

**Inject Mode**:
How an `always` skill occupies `# Active Skills`, declared per skill as
`inject: full` (default — the whole SKILL.md body) or `inject: description`
(a digest entry: name, description, and the absolute SKILL.md path to read on
demand). Description mode keeps a skill permanently discoverable at a few dozen
tokens; it is the only way to surface an `always` skill cheaply, since being
`always` also excludes it from BM25 routing, so the scent menu and `find_skill`
never name it.
_Avoid_: calling a description-mode entry an "injected skill" — its body never enters the prompt.

**Skill Requirements**:
A skill's optional `requires` block, declaring what its procedure needs before
it is worth showing. `bins` / `env` are process-static and resolved in
`SkillRegistry.check_available`; `tools` is live runtime state (a tool can be
registered or hot-applied at runtime) and is enforced per turn by `ActiveSkillsSegmentBuilder` against the definitions
actually being sent. Every sub-key is optional and every malformed shape
degrades to "nothing declared" — see `requires_list`.
_Avoid_: checking `requires.tools` in the registry — it has no view of the live ToolRegistry.

**Context parts**:
The estimated prompt tokens for one request, divided into eight parts: system
prompt, reasoning, tool prompt, tool traffic, conversation, files, memory and
skills (`raven/agent/window/parts.py`). The provider reports a prompt total.
Reasoning counts the model's thinking carried on assistant history separately
from its conversation text. Which representation it counts follows the
destination: an Anthropic request replays signed thinking and redacted
thinking with data, and a request to any other model sends the plain-text
reasoning. The measurement and the senders read that choice from one place
(`raven/providers/replay.py`).
The card's Tools group has two children. Tool prompt (`tools`) measures the
schemas offered beside the messages. Tool traffic (`tool_calls`) measures the
`tool_use` calls together with their `tool_result` replies. The group displays
the sum of its children.
The files are what the request carries besides talk: the attachment notes the assembler appended, recorded
under `_attachment_notes` on the message that carries them, plus the pictures
sent as `image_url` blocks. The record's scope is that one message, not the
request: a reply that quotes a note, or a second message with the same
`[Attachment: ...]` text and no record, stays conversation. The memory is the
recalled segment, wherever it rides: the turn's scratch, or the system prompt
when `context.cache.turn_scratch` is off. The
skills are every byte the skill subsystem put in the prompt: the always-on
digest in the system prompt, the scent menu in the turn scratch, and the
results of the skill tools
(`find_skill`, `read_skill`, `use_skill`) — including one the model reached by
forwarding through `tool_call`, whose message is named for the tool that
produced it. Skill tool results count once, with the skills. A `SKILL.md` read
through `read_file` or
`exec` is not counted:
the split follows what the skill subsystem wrote, not what a general-purpose
tool happened to read. Carried on the wire as `context_parts` on a turn's
usage, and absent until a turn has measured one. A turn files its breakdown on
the reply that carries its window reading, and a resumed session reads the two
off that same reply -- an older breakdown describes a prompt the newer reading
did not measure.
_Avoid_: "segments" for these — a Segment is a piece the context engine assembles
the prompt from, not a share of the window.
_Avoid_: "tools" for the tool calls or their output — the `tools` key and
the Tool prompt row are the schemas sent beside the messages, while Tools is
the group that adds its two children, Tool prompt and Tool traffic.

**Consolidation**:
The legacy path's lossy distillation: when the prompt outgrows the window, old
messages are summarized into memory notes and leave the live history view; the
originals never return to context.
_Avoid_: summarize, compact -- three neighbours split this ground: a Source Ref
names verbatim messages the window no longer carries, Consolidation distills
across turns into memory notes, Compaction (below) squeezes the live prompt
inside one turn.

**Compaction** (`agents.defaults.compaction`, `config/schema.py:CompactionConfig`):
In-turn transcript compaction for long agentic turns, off by default: without it the
loop's in-turn shrinks are the standing image window (`Memory.shrink` under
`WindowPressure.STANDING`, which retires
pictures the model has already looked at before every call, bounded by
`agents.defaults.imageWindowBudgetBytes`) and the reactive, deterministic elision it has
always run on a provider's overflow error. Enabled, two layers join them on the same usage
readings: a
proactive layer that, once context crosses the trigger, prunes older tool-result bodies
first (deterministic, no LLM call) and only then replaces the transcript head with an LLM
summary while a recent tail stays verbatim; and a reactive completion that lets an
overflow retry with nothing left to elide take the summary path instead of surfacing a
fatal error. Summaries always run on the turn's own model and provider. Compaction
squeezes the live prompt inside one turn and writes no memory notes.
_Avoid_: compact for Consolidation -- that is cross-turn; this is not. Nor
conflate this switch with the always-on compacting History Strategy (above):
this is an opt-in layer inside one turn.

**Pinned**:
A flag on the messages that fetched a skill body the agent cannot re-derive
(`context.pinnedSkillIds`, default the sub-agent DAG guide): the whole tool
exchange is held out of compaction and dropped last by budget trimming. It is
set on the latest fetch per skill id only, so a re-read moves the pin instead of
adding a second copy.
_Avoid_: using "protected" for this -- protected messages are the head of the
session, which ages out after the first compaction; a pinned body survives until
it is fetched again.

### Memory

**EverOS** (`plugins-dist/everos-memory/raven_everos/`):
Raven's default memory-backend plugin (`everos-memory`; ships enabled, works out of
the box). Its own distribution rather than part of the raven wheel, found through the
`raven.plugins` entry-point group. (`plugins-dist/ppt-engine/`,
`plugins-dist/design-engine/` and `plugins-dist/everos-cloud-memory/` ship the same way --
the group's other distributed members: a deck-building toolchain, a visual-design
engine, and the hosted memory backend below.) Provides dual-track semantic recall — the user track (episodes/profiles,
injected into the `# Memory` segment) and the agent track (skills/cases, one of
SkillForge's four sources at RRF weight 0.9). The name refers to the external package
[EverMind-AI/EverOS](https://github.com/EverMind-AI/EverOS); the in-tree code is only an
adapter. The same plugin also contributes the `understand_media` multimodal-parsing tool.

**EverOS Cloud** (`plugins-dist/everos-cloud-memory/raven_everos_cloud/`):
The hosted EverOS at `https://api.evermind.ai`, reached with a Bearer key from
`https://everos.evermind.ai`, and the second memory-backend plugin (distribution
`everos-cloud-memory`, backend name `everos-cloud`). Speaks the same
`/api/v2/memory/{add,flush,get,search}` as the local server; the plugin depends on
`raven` and `httpx` only and never imports the `everos` package. Flushes only on an
**explicit end** and at `stop()`; every add is `mode: "agent"`.

**EverMe** (`everme-memory`, backend name `everme`):
An optional memory plugin installed by `evercli plugin install raven`.
The Memory page uses its client for profile and search results and for
paginated episodes and cases by Raven session id. EverMe scopes these
reads to the installation's agent token. Its `agent_id` in
`plugins.config["everme-memory"]` identifies that installation, independently
of the Raven owner ids. The client follows the device's local or cloud route.

**cloud slice**:
`plugins.config["everos-cloud-memory"]`: `api_key` and an optional `base_url`. Holds no
identity -- the **owner id** is the host's.

**owner id**:
`memory.userId` / `memory.agentId` from the host's `memory` block, handed to every
backend through `ServiceLocator`. On the wire it is the `user_id` or `agent_id` of a
search and the `sender_id` of a stored user message. The same two values on two
machines sharing one cloud key name one memory.
_Avoid_: owner identity (the older wording in `raven/contracts/plugin_surface.py`).

**memory backend chooser** (`cli/onboard_commands.py:_choose_memory_backend`):
The `raven onboard` question asked only when more than one memory plugin is
installed: which backend's screen to run. Off writes `memory.backend = null`; a
dismissed question exits the wizard and writes nothing.

**explicit end**:
A `store` call whose caller says the conversation is over: `metadata["flush"]` (the
sub-agent **Memory record** handoff; a convention of the `MemoryBackend` contract) or
`metadata["is_final"]` (the importer's last batch). The only two store-time reasons the
cloud backend calls `/flush`.

**EverOS role**:
One of the four models EverOS talks to: `llm` (reads each conversation and extracts
what matters), `embedding` (what recall matches meaning with), `rerank` (sharpens
recall ordering) and `multimodal` (what `understand_media` parses with). Named as a
set because every surface reasons about all four at once -- the settings slots, the
wizard, the spawn environment, the migration.

**role pin**:
What raven records for a role: a model id and the **provider** serving it, never a
credential. The address and key are resolved from that provider at the moment the
call goes out, so rotating a key is one edit and every role on that provider
follows. Two homes, one reader (`role_pin`): `embedding`'s pin is raven's own
top-level `embedding` block, because a knowledge base embeds with it too and must
keep working when the memory plugin is not the configured backend; the other three
live in the plugin's `plugins.config["everos-memory"]` slice.
_Avoid_: "role block" and "role section" -- `[llm]` and friends in `everos.toml` are
sections, and raven does not write them.

**rerank protocol**:
EverOS's `rerank.provider` field: which client implementation it builds, i.e. the
shape of the request. `deepinfra` posts to `{base}/{model}`, `vllm` to
`{base}/rerank`. Derived from the vendor table for a vendor raven knows, and
recorded on the role only for a self-hosted endpoint no table can answer for.
_Avoid_: calling it a provider -- raven's `provider` names a vendor, and the two
meanings sharing one word is how reranking came to be configured against the wrong
endpoint.

**Memory Engine face** (`memory_engine/__init__.py`):
The one address the rest of the tree reaches memory machinery by: `MemoryStore`,
`MemoryConsolidator`, the attention and behaviors parsers, the skill catalog,
sources and router, the store pipeline. Names resolve lazily, so
importing the face costs nothing until one is used, and `tests/test_memory_engine_face.py`
keeps every consumer on it -- the modules underneath are the engine's to rearrange.
_Avoid_: importing `memory_engine.consolidate.consolidator` (or any other submodule)
from outside the engine.

**SkillForge** (`memory_engine/skill_forge/`):
A skill retrieval subsystem — it fuses candidates from four sources
(local BM25-indexed files, self-evolved skills recalled from the pluggable `MemoryBackend`
— typically the EverOS plugin — remote skills from the Skill Hub, and the project's own
skills under `.agents/skills`) via weighted RRF, and offers them to the agent through the
Scent Menu and the skill tools (see Skill Discovery and Project skill).
Skill distillation/evolution is handled by the local extraction pipeline
(`skillForge.extraction`), not by SkillForge itself — that pipeline distils skills out of
finished turns into the workspace cache, calls no service and needs no memory plugin;
`skillForge.everos` is the retired spelling, migrated on load. There is no feedback-driven evolution or
versioning, and the retirement knobs (`retire_confidence`, `retirement_idle_days`) are
unwired config placeholders, not active behavior. The name is retained; it is now a live
module under the Memory Engine, not the old top-level husk.

**Skill Discovery** (`context_engine/scent.py`, `agent/tools/skill_hub.py`):
How retrieved skills reach the model, and there is one way. A per-turn **Scent Menu**
opens the Turn Scratch, and a line the replayed history already carries is not shown
again: on a *fat* turn (rule-judged — length, function-word
residue, character-bigram novelty against the recent user window), one
`SkillForgeRouter.select` renders a few `qualified_id: description` lines, and the
model fetches bodies itself through `find_skill` (intent-bearing search over the
same router) and `read_skill`. A local id reads from the registry; a memory-backend id
(an evolved skill or a case from the agent track) has no file, so the router holds the
hits it returned and `read_skill` / `use_skill` serve that hit's text, verbatim, until a
restart or a memory switch drops it, after which `find_skill` puts it back. A
`project/<name>` id is not read from those held hits: it resolves per turn against the
project's own `.agents/skills` (see Project skill). The system prefix carries only the
`always` skills (`# Active Skills`), and no model call is spent choosing skills. The push
pipeline (an LLM query rewriter and gate, selected bodies in the prompt) and its
`skillForge.discovery` / `llmGate*` / `rewrite*` / `injectionMode` settings were
retired 2026-11-13; the config loader drops those keys from older files. A built-in
(raven-loop) sub-agent is shown agent home's skills as a directory instead and reads one
with its own `read_skill`, the same registry route, so a run fenced by
`restrictToWorkspace` still reaches a builtin skill whose file sits inside the package.
_Avoid_: calling the Scent Menu a segment — it is advisory tail-of-sequence data
(wrapped untrusted), never part of the system prompt; and conflating `find_skill`
(search, returns ids + descriptions) with `read_skill` (body fetch by id).

**Project skill** (`memory_engine/skill_forge/project_skills.py`):
A skill the repository itself carries: a flat `<name>/SKILL.md` under a `.agents/skills`
directory found by walking from the running turn's working directory to the nearest
ancestor holding a `.git` entry, inclusive (the working directory alone when it has none),
the nearest directory winning a name collision. The `project` router source offers each as
`project/<name>`, and `read_skill` / `use_skill` resolve that id against the turn's own
project at read time — never from the router's held hits, which may belong to another
session's project. Neither the user's home nor agent home is a project directory, and home
is a ceiling: a working directory under home reaches no git root and no `.agents/skills`
above it, while a working directory outside home keeps a shared ancestor as its own git
root. Agent home and its ancestors are excluded unconditionally, so a checkout that
contains agent home is never the boundary and its `.agents/skills` are not collected --
the trade that keeps `<RAVEN_HOME>/config.json` unreachable; a symlink counts only when
its resolved target stays inside the git root; a deeper `SKILL.md` is not a project skill.
Project skills are never `always`-injected: `always` and `inject` frontmatter are ignored,
and the system prefix carries none of them. The index is per project — a process-wide
cache keyed by the resolved directory tuple and its git-root boundary, rebuilt when a
fingerprint of the directories
changes — and the leader agent is the only one that reads it: a process launched as a
sub-agent mounts no project source and its tools answer `project/` with "not available to
this agent". The switch is `skillForge.projectSkills.enabled`, default on, read live: off
stops the next search and the next `project/` resolution, and a shape the loader refuses
reads off too.
_Avoid_: "workspace skill" — that is agent home's `skills/` layer, read by the local
source and a different directory.

**Skill Hub** (`skill_hub/`):
A remote OpenAPI skill marketplace, configured via `skillForge.router.hub` (`endpoint` /
`enabled` / `api_key` / `timeout_s` / `min_safety`). `enabled` is the only switch and defaults
to on; `endpoint` defaults to the shared catalog and may name an internal one, and
`RAVEN_SKILLHUB_URL` overrides both for this source and the SkillHub page. A legacy explicit
`endpoint: null` is migrated to `enabled: false`. Onboarding records the opt-in and says what
that sends; the settings page's Skill Hub switch is `enabled`, drawn from `settings.get`'s
answer rather than the raw file. Either direction applies on the next search -- the loop always
holds the client, so nothing waits for a reload. While on, text from the conversation (a turn's
message, or a `find_skill` query) is sent as the catalog query.
`SkillHubClient` offers
progressive disclosure — `search()` (metadata-only discovery), `get()` (skill body),
`install()` (download + safe extract); during routing `HubSkillSource` feeds metadata-only
candidates into the weighted RRF (weight 0.85, below Local 0.96 and Everos 0.9), and the
`read_skill` / `use_skill` tools do on-demand body fetch / script materialization. Replaces
the retired "Mass" source.

**PlugHub** (`market/`, package renamed from `plughub/`; wire names and RPC group keep the `plughub` spelling):
The plugin marketplace: a catalogue of installable integrations (`catalog.json`), and the
transactional installer that lands one. A catalogue entry contributes pieces -- an MCP
server, credentials, a skill -- and `install` lands them all or none. Distinct from **Skill
Hub**, which is a remote marketplace for skills alone.
_Avoid_: "market" on its own for either one -- both surfaces are called that in prose, and
the RPC groups (`plughub.*` vs `skillhub.*`) are separate.

**`plugin` tool** (`agent/tools/plughub.py`):
PlugHub's agent-facing surface: `find` / `connect` / `authorize` / `list` / `remove`, over the
same `market/connect.py` transaction the panel's `plug.*` RPC drives, called in-process. It
installs catalogue entries only and accepts no credentials, so an entry that needs an API key
is reported by field name rather than installed; an OAuth connect returns the authorization
URL as soon as the flow mints it instead of waiting for the click, and opens no page -- the
host running a turn is not necessarily the machine the person who asked is sitting at.
_Avoid_: reading its name as the **Plugin** term below -- that is a `raven-plugin.toml`
component under `plugin/`, which this tool neither sees nor installs. The two vocabularies
meet only in the word.

**Ledger**:
One JSON file per PlugHub-installed plugin (`plugins/<catalog_id>.json`), recording the
exact pieces a transaction landed so uninstall replays them in reverse rather than
guessing. It is also the provenance oracle: a config entry **with** a ledger came from the
market, **without** one was written by hand -- which is what decides whether removing it
replays pieces or just deletes a config stanza.
_Avoid_: "manifest" -- that is the plugin's own declaration; a ledger is the record of one
install of it.

**Playbook** (`raven/playbook/`):
A stored, reusable orchestration for a family of tasks: one `playbook.md` per
directory under a playbook root, in three regions — a two-field frontmatter
(`name` / `description`), a human-readable body, and one fenced
`yaml playbook-spec` block holding every machine field. Being under a root is
what makes it a playbook, so no marker field can disagree with where the file
sits — one directory, one file, no sidecar and no lifecycle fields. The library
is two such roots layered: `raven/playbook/builtin/` is the release layer — read-only,
resolved at that path and absent until a release adds a playbook there; the layer is
what lets a release carry a playbook, not a bundled catalogue — while `<agent_home>/playbooks/` (override:
`playbooks.dir`) is
where both creation entries — `raven playbook create` and the `create_playbook`
tool — land their result, usable on arrival (`playbooks.disabled` holds one
back, and is read live); a user directory reusing a
builtin's name shadows it, with a load warning. A generator's open questions and
assumptions go into the body (its `## Open questions` section) for a human to
read; whether a playbook is offered on this machine is config (the
`playbooks.disabled` deny list — absent means on; disabling takes it out of what
the model is shown, and `raven playbook run` still resolves it), because the file
is the distribution unit and local state must not travel with it.

Schema v2 separates three concepts. A reusable artifact contains a **Harness**, a
**Workflow**, or both: the Harness is the durable worker table bound into a turn;
the Workflow is the validated DAG compiled from one accepted successful run.
A **Run Record** is the per-execution evidence and metadata kept separately from
the reusable artifact; it is neither discoverable nor loaded as a Playbook.
Schema v1 remains supported through the `dag` and `prompt` modes below.

The two modes differ in where the graph comes from, and therefore in who acts on
a load: `dag` ships it as `nodes`, which the engine fills and dispatches through
`SubAgentDagTool.execute` — the same entry a model-composed graph takes, so one
validation, one scheduler, one billing path. `prompt` ships assembly guidance as
`prompts` and the *caller* composes: in a conversation the model gets the filled
guidance and submits its own `run_subagent_dag` call, while the CLI, having no
model in the room, composes with one call of its own. `mode` is the author's
statement of how completely they specified the procedure, and is deliberately not
in the tool signature.

**Discovery has one path today.** The main model chooses `load_playbook`
alongside `spawn` and `run_subagent_dag`. When
`playbooks.agentHarness=generate`, one pre-turn setup-model call receives the
ranked saved candidates, but its tool takes no `selectedPlaybook`: it mints a
Harness or declines, and `HarnessResolution.selected_playbook` is a record
field no producer fills. A second path -- that call selecting a direct match,
binding the saved durable Harness before the main turn and annotating
`load_playbook` -- was described here before anything implemented it; the
annotation machinery it named has been removed rather than left reading as
shipped. If it returns, the constraint it was written under still holds: a
selection annotates, it never executes the stored Workflow, and the main model
must call `load_playbook` to run one. Either way the resolver is an LLM
decision, not a passive keyword matcher and not an auto-run path.
`match.keywords` on v2 and `triggers.keywords` on v1 rank what is described
when the library exceeds `playbooks.router.topK`; the `name` enum still covers
the whole library. What the caller may supply is bounded to declared parameters
and fills, and a fill aimed at a field the Playbook already wrote is refused, so
a Playbook can be completed but never edited.
_Avoid_: calling `triggers.keywords` a trigger — a keyword makes a playbook
visible, never run. And avoid describing `confirm` as a playbook-level gate: it is
`SubAgentDagSpec.confirm`, a graph-level parameter the playbook's value is
injected into, which is what let the passive funnel be deleted without the gate
going with it.
_Avoid_: calling it a Skill or a SKILL.md — a playbook has its own root, its own
file name and its own loader, and is not indexed by `skill_local`. Also avoid
conflating it with a sub-agent DAG run (`run_subagent_dag` executes one graph a
model just wrote; a playbook stores one for reuse).

**SkillPolicy** (`skill_hub/policy.py`):
The safety decision every Hub skill path consults, at two strengths.
`refusal_for_detail()` is the install strength, taken before any
`SkillHubClient.install()` by the segment builder's post-gate hydrate and the `use_skill`
tool. It checks, in order: the operator blocklist
(`skillForge.blocklist`, matched case-insensitively against name / slug / native id), the
`min_safety` bar against the *detail*-level `score_safety` (the catalog payload omits the
score; a missing or malformed score passes), and an external home-dotdir lint over the
skill body. `~/.raven` is allowed, and so is a generic root such as `~/.config` on its own
or `~/.config/raven` under it; a dotdir naming another product refuses the install and is
reported down to the segment that names it (`~/.config/openclaw`).
`refusal_for_read()` is the read strength, taken by `read_skill`: blocklist and safety bar
only. A read installs nothing and returns the body wrapped as untrusted data, and the
scent menu advertises hub candidates on those same two checks — linting the read as well
would put ids in front of the model that no call can resolve. The lint still runs on that
path, as a note above the body naming the flagged paths. A hub
candidate whose detail fetch fails is unvetted and dropped — it never reaches `install()`.
Every install that passes is appended to a JSONL audit trail
(`<workspace>/skills/hub/installs.jsonl`, `skill_hub/audit.py`).
`install_skip_reason()` is the separate operator-consent gate over the bundle download
itself (`skillForge.autoInstall`: `auto` / `prompt` / `off`), consulted by both call sites
right before `install()`, after all safety vetting. A consent decline is a **skip**, not a
refusal: the already-vetted skill body still injects (and `read_skill` still works), only
the on-disk bundle is withheld. Alongside the JSONL trail, a passing install stamps a
one-time `.install-meta.json` into the skill directory (`write_install_meta`, first
install wins) — the O(1) provenance source behind `raven skill list`'s Installed column.
_Avoid_: calling an autoInstall skip a "refusal" or "block" — refusals are safety verdicts
on the skill; a skip is withheld operator consent for the download.

**Episode**:
A distilled event note the Consolidation step writes to `episodes.md`.

**Profile**:
The user-profile sections in `user.md`, refreshed when their tags run hot.

**Foresight**:
A prediction the Memory Engine derives about the user's likely future behavior
(each carries prediction / time-window / confidence), written by the consolidator.
_Avoid_: conflating with the Proactive Engine's Predictor — Foresight is the stored
memory artifact; the Predictor is the live proactive stage.

**Consolidator** (`memory_engine/consolidate/`):
The Memory Engine component (`MemoryConsolidator`) that performs Consolidation --
under session-token pressure it annotates evicted message chunks into Episodes,
refreshes hot Profile sections, and (opt-in) emits Foresight. The single context
engine declares `owns_compaction`, so a turn does not call it for token pressure;
`/new` still archives an unconsolidated session through it.
_Avoid_: conflating with the history strategy -- the strategy builds and
compacts the context window itself; the Consolidator is what writes long-term
memory.

### Knowledge

**Knowledge Base** (`knowledge/`):
A named set of documents a user uploaded, indexed for retrieval in a turn. Records
the embedding model and vector width it was built with, because those are facts
about the base rather than about today's config.
_Avoid_: conflating with Memory — Memory is what the agent learned from its own
turns; a Knowledge Base is material a person handed it.

**Document Origin**:
Which kind of data source a document in a Knowledge Base arrived through --
`file` (uploaded), `note` (typed into the page) or `url` (a web page the gateway
read). A note and a captured page are both stored as markdown blobs beside the
uploads, so the origin is what tells three rows of `.md` apart, and it is what
decides whether a document can be edited in place: only a note can, because
every other origin is a copy of something the reader holds elsewhere.
_Avoid_: reading a folder as a fourth origin -- the browser walks a picked or
dropped directory itself, so each of its files arrives as `file`.

**Section**:
One parsed region of a source document, before chunking — a heading and the text
under it, a page, a slide. A parser produces Sections and never splits them.

**Reading Order**:
A Section's 0-based place in the file it was parsed from, recorded by every
parser in `Section.metadata`. The only record of a document's order that
survives indexing: search returns hits by score, and a Section's text does not
say where it came from.

**Layout Type**:
What a parsed region is, as the source file marks it -- `title`, `heading`,
`text`, `list_item`, `table`, `figure`, `caption`, `quote`, `code`, `toc`,
`header`, `footer`, `footnote`. Read off the format's own markup (a Word style,
a PDF layout model), never guessed from the text.
_Avoid_: inferring one from shape -- a short line is not therefore a heading.

**Element Span**:
One paragraph, table or figure inside a Section, recorded with the character
range it occupies in the Section text plus its page and box. What lets a hit in
the middle of a long Section resolve to the place in the file it came from,
without making every paragraph its own Section (which would make every
paragraph its own Chunk).

**Chunk**:
One embeddable piece of a Section, carrying its place in its own document
(`chunk_index` / `total_chunks`) and the Section it came from. A Chunk never spans
two Sections, which is what keeps the structure a parser found from being averaged
away before anything is retrieved.

**Collection**:
The vector store's container for one Knowledge Base's Chunks, named for the base's
id. Sized to the embedding width at creation.

**Stale Base**:
A Knowledge Base whose recorded embedding model or width no longer matches the
configured one. Refused rather than searched: its vectors answer to the old model,
so a query embedded with the new one lands somewhere unrelated in the same space.
Moving the endpoint or rotating the key does not make a base stale.

### Plugins

**Plugin** (`plugins/`):
A component declared by a `raven-plugin.toml` manifest (`[plugin]`: `id`, `version`, optional
`bundled`). It contributes capabilities via
`[[plugin.contributes.<kind>]]` arrays — currently `memory_backends`, `tools`, `hooks`, `services`, `tool_gates`, `session_observers` and `onboard` —
each naming a `factory` (`module:callable`). The host passes the user's
`plugins.config["<id>"]` dict verbatim to the factory as `PluginContext.config`. A `hooks`
contribution returns an `AgentHook` the assembly root appends to the loop's chain: it is how
agent code steers the turn loop from a plugin directory (`<home>/plugins`, `./.raven/plugins`
beside an agent folder, a root named in `plugins.dirs`, or an entry point) instead of a fork. A factory
may decline by returning `None` (a clean opt-out, logged, never fatal), and a contributed tool
that needs what only the assembled loop owns declares `bind_runtime(handles)` and receives the
frozen `RuntimeHandles` grants once the loop finishes assembling -- the register-first,
bind-later idiom `ask_user` has always used for its broker, as a first-class contribution shape;
a binder may raise `BindDeclinedError` to be taken off the table quietly, the late-bound twin of a
factory returning `None`. The wheel carries its own shelf of such plugins,
`raven/plugins/bundled/` (origin `bundled`, shadowed by nothing): the playbook entry tools
(`load_playbook` / `create_playbook`) live there and bind the loop-assembled
`RuntimeHandles.playbook_runtime` funnel, so the loop keeps one dispatch gate, one quota and
one announce path while the tools ride the plugin contract.

**Agent Plugin Package** (`agent_plugins/`):
A directory whose root holds a `plugin.json` that validates against the Agent Plugins 1.0.0
manifest schema, with optional `skills/` and `mcp.json` components -- the portable package
format of Agent Plugins 1.0 (`https://agent-plugins.org/specification`). It contributes skills
and MCP servers, not code loaded into the host process: a package's `mcp.json` server is a
separate process. It is not a **Plugin** (the kernel kind, which ships Python factories in
`raven-plugin.toml` and runs inside the host), and it is seated inner (see Layer Seats): it
imports `config`, `security`, `skill_hub` and `utils`, and no surface. The loader imports
a package's skills into the workspace skill tree under `<workspace>/skills/<package name>/`,
one directory per package, so the pool mints one source label per package rather than one
per skill; the copy is recorded in the **package ledger** (`<home>/agent-plugins.json`,
version 2), one record per workspace, and that record is what makes removal safe: the
package root and every skill root carry an **install marker** (`.raven-install.json`, a
random token minted by the host at install time), and a directory is deletable only while
its marker still matches the recorded token
-- so a same-named user directory, whether in another workspace sharing the home or
standing where an install was moved away from, is never claimed. Records written by ledger
version 1 load as unverified legacy records that grant nothing; a fresh verified import of
the same name supersedes one. An imported skill carries no unconditional-injection flag: `always`
is dropped from the copy, so a third-party package cannot put text into every turn. A package
may also carry `mcp.json`, and those servers are composed under the package's own names
(`<package>__<server>`) with the package root as their working directory and `PLUGIN_ROOT` /
`PLUGIN_DATA` in their environment; they start only for a package named in
`agentPlugins.mcpPackages`, because a server entry is a process on the operator's machine.
_Avoid_: "portable plugin", "third-party plugin", "plugin package" unqualified, "Agent
Plugin" unqualified.

**Plugin Registry** (`plugins/registry.py`):
The `PluginRegistry` discovers manifests, activates those not in `plugins.disabled`,
resolves each `module:callable` factory by dynamic import, and registers
contributions into per-kind tables — deduping plugins by `id` and contributions by `name`
(on collision the plugin activated first keeps the name). Activation is per plugin: one
whose factory will not import or whose name collides is rolled back whole and recorded as
a `PluginActivationFailure` (`activation_failures()`), and every other plugin still
activates; `build_plugin_registry` says each one to the host's notifier. A product
launcher's render inherits the host's `plugins.disabled`, except its own engine plugin
(`product_render.inherit_plugin_opt_outs`). `build_memory_backend()` / `build_tool()`
construct a contribution with a fresh `PluginContext`.

**Service** (`raven/contracts/services.py`):
A plugin's background-service contribution (the `services` kind): a resident host runs it
and owns it, for watching that outlives any turn (an event poller pulling keyed wakes
forward, a queue drainer). A dumb loop on the B side of the seam: it consumes its
`PluginContext` and, when it declares `bind_runtime`, the late-bound `RuntimeHandles`
grants -- and never mutates the host's assembly.

**ToolGate** (`raven/contracts/tool_gate.py`):
A plugin's per-call tool-adjudication contribution (the `tool_gates` kind). Gates are cast
over the tool registry at assembly and fixed for the generation; `adjudicate` runs after
parameters are validated and before dispatch. A non-None verdict replaces that one call's
result (the call does not execute), None waves it through, and a gate that raises refuses
the call it was adjudicating -- failing open would make its bugs silent permission grants.
Gates run in lexicographic (name, contributing plugin id) order; the first non-None
verdict wins.

**SessionObserver** (`raven/contracts/session_events.py`):
A plugin's session-retirement contribution (the `session_observers` kind): the session
store calls `on_session_deleted` synchronously after it has acted on a delete, from
whichever host surface asked. The store notifies and never waits -- an observer that
raises is logged and skipped; no veto, no repair. One that declares `session_dir` is also
handed the session's metadata directory as the store found it before the transcript went.
For a plugin keeping per-session state outside the session store (an allocation ledger, a
provisioned directory).

**Visual Domain Selector** (`plugins-dist/design-engine/raven_design/selector.py`, hook seat `raven_design/plugin/hook.py`):
The design engine's per-turn domain router, seated on the `hooks` kind
(`before_user_inbound`): one LLM call per user turn compares the query against
the full bodies of the fifteen packaged domain Skills and appends a two-tier
card block (preferred and alternative Skill ids, bodies read on demand via
`read_skill`) below a separator on the model's view of the inbound -- the
session record keeps the user's own words on every turn outcome. The call
rides the conversation's own binding; `plugins.config["design-engine"]
.visualDomainSelector.enabled` is the off switch, and a selection failure
degrades to the full description catalog for that turn.

**Admission** (`config/admission.py`, `plugins/registry.py:_admit`, `agent/tools/registry.py:admit_tool`):
The declare-check-dispense pattern at a boundary: the owner declares its authored members
(a manifest's `config_schema`, a tool's four authored members and its optional
`configured()` availability declaration), the door checks the declaration once at entry,
and dispenses a frozen result (an admitted config slice, a `ToolSpec`) that the machinery
reads afterwards. An empty declaration keeps verbatim
pass-through. Failures name the owner and the key at the door, not deep inside a turn.

**Config-with-cargo** (`channels/contract.py:ChannelSpec.config_schema`, `raven-plugin.toml [plugin.config_schema]`):
A cargo declares the config keys only it consumes -- types, defaults, secrecy,
requiredness, choices, nested `fields`, and `settable = true` on the few fields
the settings page may write over RPC (a key, never an endpoint) -- next to the code that consumes them. The
declaration is the only truth: the door
dispenses from it, the writer (`config/update_channels.py`) validates through the same
door, and the declaration guard (`tests/test_channels_config_declaration.py`) pins the
door's own contract.
_Avoid_: "schema" alone — the config file's JSON and the cargo declaration are
different artifacts.

**Channel Socket** (`config/schema.py:ChannelSocket`):
The host-side view of one channel section: `enabled`, `allow_from`, `workspace` --
what the host plugs every channel into, uniform across adapters. `ChannelsConfig` is
dynamic: any discovered adapter answers a socket view whether or not the file has its
section (sticky access, so mutation persists), and sections indistinguishable from the
default socket are dropped at serialization to keep the file sparse.
_Avoid_: "channel config class" (the twelve central classes are retired); cargo fields
read through the dispensed view, never by name on the socket.

**Generation** (`core/runtime.py`, gateway):
One assembled `RavenRuntime` serving turns -- a frozen dataclass: after construction a
generation is sealed. What FREEZE seals is member IDENTITY -- which objects the
generation is made of; a member's own data plane stays its own business, and four
declared doors reconcile it mid-generation after the durable truth is written
(the agents table via `apply_agents`, the MCP server set via `apply_mcp_config`, the
default binding via `set_default_binding`, the memory backend via
`rebind_memory_backend` -- criterion and roster on the `RavenRuntime` paper, operators
pinned by the door-roster guard in `tests/test_core_runtime_swap.py`). The memory
backend is the one member the loop owns rather than the runtime: the door replaces it
in place after the turn boundary, `RavenRuntime.backend` reads it through, and the loop
retires the backend it replaced while the generation's disposal stops the one serving.
Every other change is generation N+1, never an in-place mutation
(the composition phases COLLECT / ADMIT / BIND / START / FREEZE; `build_runtime` maps
its steps to them). A config change swaps generations at a turn
boundary: BUILD N+1 comes first (a candidate that fails to assemble leaves N serving),
SWAP re-runs the gateway's generation wiring (spine, sinks, sentinel attach), DISPOSE
retires N in a pinned order (`RavenRuntime.dispose`). Process-lifetime transports --
channels, cron, the sentinel runner, the control plane, health -- survive the swap. One
swap at a time (`SwapCoordinator`: the slot is held from BUILD until right before the new
loop runs, and accepted swaps are rate-limited). Honest timing: the serving loop stops
within ~1s of the request; in-flight turns get `gateway.shutdown_grace` and are then
cancelled. Triggers: `gateway.reload` on the Control Plane (cross-platform) and SIGHUP
(POSIX alias of `reload --force`; a signal has no reply channel).
_Avoid_: "hot reload" (`reload.mcp` is a tool-set reconcile inside one generation, and a
preference edit taking effect is the Live preference lane below -- neither swaps a generation);
"restart" (the `/restart` control command, a whole-process execv).

**Live preference** (`config/live.py`):
The pull lane for config that may change its answer while a generation serves: one file,
re-parsed only when its bytes change, keeping the last good answer through a torn write.
The module is the roster -- every key this lane serves has a named reader there (both file
spellings), and machinery on this lane asks the reader, never the file by key: `disabled_tool_names`,
`disabled_playbook_names`, `exec_extra_deny_patterns`, `web_search_key`,
`media_tool_config`, `mcp_server_configs` (feeding the turn-boundary reconcile),
`routing_profile`, `default_model`, `cron_default_timezone` (captured by each new
cron-expression job, local time when unset; existing jobs retain their stored zone). The boundary is the module docstring's rule: anything
whose change implies WORK rather than a different answer (constructing a provider,
an MCP handshake, moving a workspace) keeps its apply path -- a door, the pool's
fingerprint cache, or the generation swap. Timing is asymmetric by design: a revocation
binds the next read (a tightened deny pattern gates the very next tool call), while an
addition to the model's tool array is held until a session refresh -- `ToolRegistry` freezes
the array on the session's first assembly and recaptures it only at a new session, a
compaction, a `/clear`, or a release, because the array is the prompt-cache prefix.
`ToolRegistry.turn_scope` still freezes registry membership and the withheld set at turn
entry, so a mid-turn arrival cannot change what `offers` or `execute` admits. The turn's own
`plugin` call is the one admission: `ToolRegistry.admit_to_this_turn` lets the tools it
connected reach `tool_call` from the next model call, without moving the array.
_Avoid_: reading `config.json` keys ad hoc outside this module; treating a live
preference as a door (doors reconcile members after a durable write; this lane never
touches member identity).

**Self-configuration surface** (`config/self_surface.py`, tool `raven_config`):
The catalog of settings the agent may read and change about itself: each entry is a
dotted `config.json` path, its value kind, the writer that owns it (the catalog's own
validated raw writer, or a settings-page RPC lent by the entrance), and its effect --
next turn (a Live preference reader), immediate (a door, or a writer that applies), a
Generation reload, a whole-process restart, the memory server's restart, or inert. The
effect is a claim about the runtime, pinned against the schema and the Live preference
roster by `tests/test_config_self_surface.py`. Every mutating call of the tool asks
(`permissions.rules.self_config_tier`); in a turn someone is at, an allow rule, full
access, or smart mode's reviewer (never for a setting the catalog marks sensitive) lets
it through, and a grant for the session never does. Secrets are reported as set / not
set and never carried through a call; the user types one on a credential card. A
**lent key** is a Raven provider key a sub-agent is started with (`lendKeys` on its row):
the row names the provider, and each start reads the key into the variable the preset
reads it from (`presets.LENDABLE_KEYS`), so it never passes through the model.
A third-party local ACP row can instead select one **Raven model reference**
(`ravenModel`: provider plus Model Ref). It is exclusive with the row's native
`model` choice. The host resolves the existing provider connection at launch and
adapts it into private process settings; credentials are never part of the stored
reference or the ACP pool's public session identity. An unsupported connection or
an agent that does not acknowledge the selected model is refused before prompting.

_Avoid_: "config tool" for the catalog (the tool is one reader of it; the permission
gate is another); editing `config.json` with file tools as a way to configure Raven.

**Wire Schema** (`rpc-schema/openrpc.json` at repo root):
The hand-maintained OpenRPC contract for the terminal dialect every interactive client
speaks (TUI, the served page, ACP). Cross-language neutral ground, machine-read by both
frontends' codegen scripts, the Python match guards, CI and a pre-commit drift hook --
which is why it lives at the root and not inside any one consumer (moved up from
`ui-tui/` by ce526ad5: a shared contract is not named after one of its clients). The
gateway control plane has no OpenRPC document: its only client is another raven process.
_Avoid_: treating it as a paper -- papers describe Python seams; this is a wire artifact
consumed as cargo by tooling in two languages.

**Control Plane** (`rpc/control.py` server, `gateway/live_probe.py` client):
The gateway daemon's window for other raven processes: runtime facts only it can answer
(`gateway.channels.live`, `.qr`, `gateway.status`) and host commands only it can execute
(`gateway.channels.start`, `gateway.reload`, `gateway.shutdown`). Loopback WebSocket,
per-boot token as the first frame, endpoint published in the gateway lock (0600);
process-lifetime with the dispatcher registered once -- nothing on it depends on the
generation. The charter is the whole vocabulary, pinned by `tests/test_rpc_control.py`;
never on it: turn or chat streams, config writes. The server sits on the surface side
because the daemon package is inner and may not import `raven.rpc`.
_Avoid_: "web channel" / `web_rpc` (retired: the ui-webui dialect this grew out of).

**Kernel** (`spine/` + `contracts/` + `tracing/` + `home.py`):
The shippable core: the L0 spine, the L1 papers, tracing (whose only import-time edge
into the kernel is the paper's instrument decorator), and the address resolver they all
need. Machine-enforced by the "the kernel stands alone" import-linter contract in
pyproject.toml, which carries no exceptions; the raven-core wheel is this set as a build
artifact: `make build-core` runs scripts/build_core_wheel.py, whose roster is read from
that same contract, and tests/integration/test_kernel_wheel_smoke.py proves the wheel
stands alone in a clean venv.

**Home** (`home.py`):
Where raven keeps everything: `RAVEN_HOME` or `~/.raven`, and the config file inside it,
with an override a second instance can set. Kernel rather than config, because the kernel
has to find its own settings -- a core that could not locate `config.json` without the
config shelf would not be the closure the wheel claims -- and because the answer steers
the installer, the node runtime lookup, the trace directory, the cron store and the serve
state file alike. `config/loader.py` re-exports all three names, so every existing caller
reads them where it always did.
_Avoid_: resolving `RAVEN_HOME` again anywhere else -- that is how two directories become
the answer to one question.

**PathPolicy** (`contracts/path_policy.py`):
The disk-layout paper: the home rule's vocabulary (`HOME_ENV_VAR`,
`DEFAULT_HOME_DIRNAME`, `CONFIG_FILENAME`) and the workspace default sentinel,
declared once so neither the tree nor the vendored launchers (which re-derive
them by hand) drift. Constants only, deliberately: path-escape checking is the
tools' security boundary, and a callable protocol joins when a consumer types
against it.
_Avoid_: hardcoding `~/.raven`, `config.json` or the workspace sentinel string
outside this paper and its implementers.

**Historical Plans** (`docs/plans/`):
An archive, not a promise: a plan describes the tree as it stood on its own
date, and holding one to today's layout would make it lie about that date. A
runnable snippet inside one is therefore not a public seam -- the public surface
the shipped agents pin is read out of `agents/*/install.py` and the charter by
`tests/test_external_consumer_surface.py`, and the living-doc pointer guard
deliberately skips this directory.
_Avoid_: updating an old plan to match a rename -- fix the living document that
cites it instead, or leave it as the record it is.

**Span Vocabulary** (`observability/`):
What a raven span means -- the attribute extractors, and the usage block they report --
as against the machinery that opens and closes one, which is kernel. The split is what
lets the kernel stand alone: deciding that an LLM span carries its routing backend means
splitting a model id (`providers/registry.py`), and putting a number on a usage block
means pricing tokens (`token_wise/pricing.py`), so a kernel that held the vocabulary
would reach into two shelves for it. An instrumented site passes its extractor as an
argument (`@trace.instrument("llm.call", extract=semconv.llm_call)`), so the extractor
travels with the caller and the kernel never names one.
_Avoid_: "telemetry" for either half -- it names neither the machinery nor the meaning.

**Layer Seats** (pyproject.toml `[tool.importlinter]` + `tests/test_l4_entrances.py`):
Where every package sits, as the machine enforces it. Inner (may not import a surface):
the shelves and engines the contract lists as sources (`tracing` among them -- a kernel
member, seated inner here as well so every package appears in one roster), `config` and
`utils` and `i18n` (cross-cutting leaves), `agent_plugins` (the portable package loader: it
imports `config`, `security`, `skill_hub` and `utils`, and no surface), `mcp`, `playbook`, `knowledge`, `skill_hub`, `trajectory`,
`permissions` (the gate the registry consults; its turn context is bound by entrances),
`eval_engine` and `proactive_engine` (L3 shelf members -- proactive_engine originates
turns through its schedulers and sentinel but is an engine the loop and the assembly root
consume, not a transport), and `core` (the L2 assembly root). `templates` is packaged data
and takes no seat. Surfaces: `cli`, `rpc`, `acp` (an entrance: Raven serving as an
agent for another host) and `a2a` (the same entrance for a peer agent, over
Agent2Agent rather than ACP). `browser`, `importer` and `node` (the **Raven node**)
are seated inner (feature libraries consumed by surfaces, importing none themselves --
the edge is watched by the contract now, not by a ruling note). `evolver` is not a seat at all: it left the
package for the repo-level `evolver/` tool (outside the wheel) that drives raven as a library,
and a fifth import-linter contract keeps the runtime from importing it back. `agents/` is the
same kind of non-seat: repo-level agent definitions (the A/B pilots whose A side is the
retired `subagents/` fork record) that consume installed raven over `raven acp`, with a sixth contract keeping
the runtime out of them — the wheel carries the tree as data (`raven/agents`, mapped by
`hatch_build.py`) for the roster's file-level discovery, which imports nothing from it;
the directory name is provisional by ruling. One ruled edge: `trajectory` (L3)
reaches `config.admission` for the door vocabulary and builds a loop by hand for replay --
legal, because it is a harness over recorded runs, not an entrance. One package holds two
seats: in `agent/`, `agent/loop` is the L2 harness shell every entrance runs, and its
siblings -- `tools`, `subagent`, `context`, `hook`, `personalizer`, `workdir`,
`harness`, `window`, `task_board` -- are L3 cargo the loop consumes; the "cargo does not import the loop shell"
import-linter contract keeps the two seats apart in the shared directory, which is why
the package is not split physically (ruled 2026-08-30). The one exception the target
tree always named: the ACP client family -- the client, the `acp_agent` backend that
speaks it, and the `acp_dialects` that translate other vendors' tool records -- moved
out to the top-level `acp_client/` shelf (2026-08-31), which joined the inner-layers
seat list and stays under the cargo contract.
`acp_client/` is named for its side of ACP (Raven driving somebody else's agent);
`acp/` is the other side, the entrance. `a2a_client/` and `a2a/` split on the
same line for the same reason, and `a2a_client` is seated inner beside
`acp_client`.

**Surfaces law** (ruled 2026-08-31; `a2a` joined 2026-09-15):
The four entrances relate asymmetrically. A SERVED surface (`rpc`, `acp`, `a2a`)
never imports the launcher or a sibling surface's insides -- import-linter
contracts pin `{rpc, acp, a2a} -x-> cli` and `rpc -x-> acp` with zero
exceptions, and "inner layers know no surface" names all four. Naming every
surface in that contract is load-bearing rather than tidy: a contract can only
break on an edge it names, so an unseated surface is not a watched one no matter
what the run reports.
The LAUNCHER direction (`cli -> rpc/acp/a2a`) is sanctioned by the existing axiom
that an entrance brings its own transport-side wiring: the cli is the entrance
that assembles and hosts the others. What a served surface genuinely needs
from the cli arrives by registration (`rpc/cli_socket.py` carries the console
feature's command table; `rpc/serve_control.py` is owned by the reading side
and armed by the host). Two directed edges remain, and each is pinned to the one
module built for hosting, by a roster guard in `tests/test_l4_entrances.py`
rather than by an `ignore_imports` entry: acp hosting an rpc stack over its
translator reaches `raven.rpc.bootstrap` only, and the ws gateway mounting the
A2A face reaches `raven.a2a.gate` only.

**Updates** (`updates/`):
The install's own lifecycle as an inner feature library (the browser/importer
pattern): release lookup and version keys, the upgrade plan and detached
handoff (`upgrade`), the startup update nudge (`update_notice`), the beta
channel pointer (`beta_channel`), and the install-integrity record
(`install_guard`). Consumed by the cli (which keeps only the `raven upgrade`
typer shell) and by `rpc.methods.system` -- the largest chunk of the
rpc-imports-cli edges retired by moving it inward (2026-08-31).

**Assembly Root** (`core/`):
The package that composes a running agent out of parts: one `*_stack` builder per assembly
concern, and `runtime.build_runtime` as the one door every entrance assembles through --
an entrance brings its transport-side wiring (`TurnPolicy`, `HostWiring`) and takes back a
`RavenRuntime`; deriving a cargo bundle by hand in an entrance is the regression
`test_cli_agent_loop_parity.py` exists to catch. One deliberate bypass: `trajectory/replay.py`
builds a loop by hand against a recorded run (fake provider, replaced registry) and drives it
directly; it is a replay harness, not an entrance, and `test_cli_agent_loop_wiring.py` lists it.

**Paper** (`contracts/`):
A declared shape the layers hold each other to -- the shapes a shelf implements against,
the asking capabilities a tool types against (`contracts/asking.py`). The turn contract is
not a paper: it is spine's (`spine/turn.py`).
Papers export declared members only and
import no machinery -- the stdlib, pydantic, the other papers and the spine, nothing else
(`TYPE_CHECKING` blocks exempt). Two promise tiers, stamped per module via `__tier__`:
`contract` (frozen for every loop) and `factory_loop` (versioned with the factory loop).
Both rules are enforced by `tests/test_contracts_two_tier_ledger.py`.
The contract tier is versioned: `CONTRACTS_VERSION` (`contracts/__init__.py`) moves
whenever a contract-tier paper's declared surface changes shape (never for prose);
the surface digest pinned in the same test file makes a silent change a red gate.

### Security & Access

**AUTH** (`auth/`):
Authentication & authorization primitives (e.g. allowlist). Classified as a
cross-cutting mechanism: a leaf consumed by inner layers and cargo, never the
other way (enforced by the layer contracts in `pyproject.toml`).

**Security** (`security/`):
The address vocabulary (`hosts.py`: what a host string denotes, in every
spelling) that the outbound policy (`network.py`: default-deny fetchability, the
guarded per-hop fetch), the URL trust rules (`urls.py`: what a hub endpoint or a
hub-supplied download may name -- judged on the string, answered by raising) and
the browser's navigation policy all read; and prompt-injection fences
(`trust.py`). Both hubs read `urls.py`: PlugHub through `market/vetting.py`,
which keeps only the catalogue-entry half, and the Skill Hub client directly.
A cross-cutting
mechanism and a member of the channels' shared-services shelf -- cargo may
depend on it (dingtalk and qq do). Same leaf rule as `auth`.

**Permission Gate** (`permissions/`):
The decision waterfall `ToolRegistry.execute` consults before dispatching any
tool call: the builtin unconditional deny list (catastrophe-class commands
only, a recursive delete of the root or home tree among them), then the
user's tiers and exec prefix rules from `permissions` in config, then the
permission mode's reading of the ask tier. A command family a surface declares
(none by default; the ACP editor declares deletion and the external-effect
families) does not decide -- it names the prompt the human reads when the call
lands on one, and is recorded on the call's tool.call span as
`permission.family` whichever way the tiers then decide. Answers with the `Decision` vocabulary from
`contracts/permissions.py`; the turn's asking capability is bound through
`permissions/turn.py` by the entrance. Distinct from a plugin's Tool Gate
(`contracts/tool_gate.py`): the gate is platform authority, runs first, can
wait on a human, and answers with a full ToolResult.
_Avoid_: "tool gate" for this -- that name is the plugin paper's.

**Runtime approval** (`permissions/runtime.py`):
Asking about an action a tool finds while its body runs, not before dispatch:
`PermissionGate.authorize_runtime`, reached through `current_gate()`, which the
registry binds for the length of the tool body. It follows the gate's own order
(this turn's earlier answers, the conversation's grants, the mode, the smart-mode
reviewer, the person) and answers with a `RuntimeAnswer`: once, session, always,
deny, deny and stop, lapsed (asked, nobody answered) or unattended. A person
deciding stops the tool's deadline, which the registry runs under
`asyncio.timeout` for this reason. The first such action is a Network denial.
_Avoid_: "re-check" or "second gate" -- it is the one gate, asked later.

**Network denial** (`sandbox/denials.py`):
One connection an OpenShell sandbox's network policy refused, read from the
gateway's OCSF log over the time a command (or, for a long-lived MCP server, a
call) ran: the program, the host, the port and the reason (`NetworkDenial`). The
log names the sandbox, not the command, so a denial in that window may be
another process's in the same sandbox. A DNS refusal names only the host.
Carried on `ExecResult.denials` and settled by `permissions/sandbox_network.py`.
_Avoid_: "network error" -- a denial is the policy's decision, and the command
sees only a failed connect.

**Network grant** (`sandbox/network_policy.py`, `permissions/network_grants.py`):
A person's yes to one program reaching one host and port, compiled into a named
rule (`raven_grant_<hash>`) of the sandboxes it reaches: "once" in the refused
sandbox until it stops, "this session" in every sandbox of the conversation
until Raven restarts (the `GrantRegistry`, keyed by the conversation's
`session_key`; the main agent's shared sandbox runs under every conversation's),
"always" as a `permissions.network` rule. A deny rule naming the same target
leaves a session grant out of the policy the conversation's sandboxes compile;
what the refused sandbox was granted directly, once or for the session, stays
there until it stops. Distinct from a session grant in
`permissions/session.py`, which remembers the action's keys so the gate does not
ask again; a network grant is what makes the sandbox let the connection through.

**Credential scope**:
Which credential store an MCP server's secrets are read from and written to.
`None` is the host's own -- `<credentials>/mcp/<server>.json` for OAuth tokens,
`tools.mcpServers` for everything else. A playbook that carries its own servers
passes `playbooks/<playbook>` (`raven.playbook.credentials.credential_scope`),
so its tokens land in `<credentials>/playbooks/<playbook>/mcp/<server>.json` and
its `secret` params in `params.json` beside them, both 0600. It travels as
`scope=` on `credentials_path` / `FileTokenStorage` / `provider_for` /
`has_stored_tokens` / `delete_credentials`, as `credential_scope` on
`MCPConnectionManager` (a name, or a callable answering per server when one
manager dials host and carried servers side by side), and as `scope` on
`McpServerView` / `GrantedServer` / `MissingServer` so a grant hands the bridge
endpoint the scope its upstream was dialled under. Exists because a carried
server may shadow a host server of the same name: keyed by name alone, a
carried `sentry` would read and overwrite the host's `sentry.json`.
_Avoid_: "OAuth scope" for this. That is the permission list an authorization
server grants (`oauth.scopes`, `scopes_supported` in `mcp/oauth.py`) and is a
different axis entirely -- a credential scope says *where the token is kept*, an
OAuth scope says *what the token may do*.

**Permission Mode**:
How the gate reads the ask tier, and only the ask tier: `ask` prompts a human
for everything in it, `smart` has an LLM reviewer (`permissions/judge.py`,
fail-closed onto escalation, every review recorded on the tool.call trace span) allow or escalate, `full`
runs it without prompting. The unconditional deny list and user deny rules hold in every
mode.
Stored at `permissions.mode` in config, the default every conversation starts
on; a conversation can run in a mode of its own (`config.set` with its
`session_id`), kept the way its model is kept: in memory by
`permissions/session.py` and on the conversation's record
(`metadata["permissions_mode"]`), so a restart does not undo it. The gate
reads both live per tool call, the conversation's own first. A direct chat with
an instance *is* that conversation: it runs on the instance's lane, and the
entrance that knows the turn is direct hands the conversation over
(`PermissionTurn.session`), so the conversation's mode governs it as it governs
the main agent's turns.
The request carries the original key in `TurnRequest.parent_session`; the RPC,
Gateway and one-shot entrances read it through `session_key_for`. A parent key
such as `cli:issue#42` stays intact even when the instance handle also contains
`#`. Requests from older internal callers can remove their known complete target
suffix instead; splitting on the first separator is not a permission-scope rule.

**Tier**:
One tool call's standing with the gate: `allow` runs, `ask` needs a human (as
the mode reads it), `deny` is refused. Resolved from the user's
`permissions.tools` node -- a tool name to a tier, or for `exec` a table of
command prefix patterns where specific matches resolve strictest-wins and `*`
is the fallback -- with read-only tools defaulting to allow and everything
else, unknown tools included, to ask. `exec` is the one tool whose default
reads its argument: a command whose every segment only reads (`ls`, `cat`,
`git status`; no redirection, no command substitution, no wrapper) defaults to
allow, and every other command asks. `plugin` defaults by action: `find` and
`list` allow, the actions that connect or remove something ask. A grant from the approval prompt outlasts
the click two ways. `allow_session` remembers the still-asking parts of the
action on the conversation (`permissions/session.py`: for `exec` one key per
segment no rule covers, with the machine and the directory it runs in; for a
file tool its path), and a later call whose every such part was granted runs
without asking. A direct chat with an instance is that conversation here too:
a grant given while talking to one instance covers the conversation's other
turns, and a grant made in the conversation covers its direct chats. `allow_always` writes the prefix rule the human confirmed --
suggested by the gate, validated the same way, and editable before it is sent
on the terminal while the page sends the suggestion as it stands -- into
`permissions.tools.exec`,
which the gate reads live, and adds no session grant beside it: the rule alone
carries the grant, so taking it back (`approval.revoke`) means being asked
again, and the session grant is the fallback only when the rule could not be
written. One tool defaults to allow without being
a read: `deliver_files`, whose recipient is the user themself and which is the
only route a finished file has to them, so asking there loses the file rather
than guarding it. A user rule still outranks the default in both directions.

**Templates** (`templates/`):
Packaged data assets, zero Python: read as package data (`utils/workspace.py`)
and shipped by the wheel, the per-language prompt templates under
`templates/prompts/<language>/` among them. An asset directory, not a code
package -- it takes no layer assignment.

**I18n** (`i18n/`):
User-facing text in the user's language. `t(text, **arguments)` translates by
the English source text (gettext style, so a message id is the message), `t_in`
does the same in a language the content rather than the UI decides, and
`prompt(name)` loads a model-facing template from `templates/prompts/`. The
Chinese catalog is `zh.py`; `zh_lexicon.py` holds Chinese language *data* an
engine consults (cue words, punctuation classes, the legacy attention headers),
which is not translation. The language is process state a host sets: the
onboarding wizard from its first screen, every other entrance from
`config.language`. A cross-cutting leaf, seated inner: `tests/test_i18n_boundary.py`
keeps Chinese literals out of every other module.
_Avoid_: calling `zh_lexicon` a catalog -- one is what raven says, the other is
what raven recognises.

**Browser** (`browser/`):
Browser automation (`driver.py`) and its outbound policy (`policy.py`). One Chromium
per process, reached from two sides: the panel's `browser.*` RPC (the reader's hands)
and the model's `browser_*` tools (`agent/tools/browser.py`). A tool call names an
**owner** -- the sub-agent run in flight, else the conversation -- and the driver binds
each owner to a tab, so concurrent agents work in separate tabs and an owner's act
brings its tab to the front of the panel. Calls with no owner are the reader's and are
stamped as a **touch**, which the owner's readbacks report until the owner acts again.
_Avoid_: calling the owner a session -- a sub-agent run inside one conversation is a
second owner, and that distinction is what keeps it off its parent's tab.

### Execution & Evaluation

**SandBox** (`sandbox/`):
Isolated command execution: one OpenShell sandbox per executor on a local gateway, or direct host
execution when disabled; owns sandbox lifecycle, mounts, and the egress policy.

**EvalEngine** (`eval_engine/`):
The L3 evaluation engine: task judging and cognitive coordination, implemented as three
`AgentHook` instances (`BeforeIterationHook`, `AfterIterationHook`, `ToolAuditHook`).
Buildable (`core/eval_stack.py`) but unwired today: no production path constructs an
EvalEngine or passes its hooks to the loop -- activation is a pending ruling, and this
entry says so rather than describing wiring that does not exist.

**EvalJudge** (`eval_engine/judge/`):
The single-call LLM judge behind the EvalEngine's task-completion check: it compares the
turn's original user goal against the final response and returns a JudgeVerdict. Any error
path returns `unknown`, so the judge can never crash the Agent Loop.
_Avoid_: "task judge" as a class name — the class is `EvalJudge`.

**JudgeVerdict**:
The three-state outcome an EvalJudge returns: `completed` (goal addressed), `failed`
(visible error / missed objective), or `unknown` (indeterminate). The `AfterIterationHook`
writes completed/failed (never unknown) into `HISTORY.md`.

### Stint (a playbook that takes many rounds)

**Stint** (`mode: stint`):
A playbook's third mode. It declares roles rather than nodes, and the driver compiles one
sub-agent graph per round, so a run of thirty rounds is thirty graphs on the shared dispatch
path rather than one long process. Entrance `raven playbook run <name>`; design doc
`docs/specs/2026-09-17-playbook-rounds-design.md`.

**Stint record** (`raven/stint/record.py`):
One multi-round run: an id, a checkout of its own, and a record on disk. `RUNNING`, `PAUSED`,
`STOPPED`, `FINISHED` or `INTERRUPTED`; *unfinished* is anything but `FINISHED` and `STOPPED`,
*live* is `RUNNING` or `INTERRUPTED`. The record is what lets any process take a plan up again,
so nothing depends on the process that started it still being alive.

**Round**:
One pass of every role, in dependency order. Each role opens a fresh conversation, so what one
round learned reaches the next only by being written down.

**Role** (`roles[]`):
A named seat in a round -- `as` names it, `name` says which roster entry plays it. The model,
the tools and the servers come from that roster row, never from the playbook, so a playbook
somebody hands you cannot overrule your own settings.

**Journal** (`memory[]` with `append: true`):
The append-only file the roles hand over through. Only the most recent rounds reach a prompt
(`recentRounds`, `maxChars`); the rest is in the commit log.

**Ownership** (`owns` / `appends`, `raven/stint/ownership.py`):
What a role may write, what it may only add to, and everything else, which it may not touch.
One path has one owner. Declared in the playbook, rendered into the role's prompt, measured by
the role's own checks, and undone afterwards -- three layers, because a prompt is not a fence.
Nothing refuses a write before it lands: a charter narrows a role's tools only where the
playbook declares one, and `owns` is not turned into a charter.

**Violation** (`violations/`):
A write outside a role's paths, found by comparing the stage's own commits and worktree against
what the role declared. The change is reverted and the file it wrote is kept as evidence.

**Check** (`verify[]`, `raven/stint/verify.py`):
A real command -- a build, a test run -- that a role's work is measured by before any model
judges it. The one signal in a round that is not a model's opinion.

**Handback** (`maxHandbacks`):
A failed check returned to the role that caused it, with the failure text, up to a budget.
Once that budget is spent the round moves on with the failure on the record rather than failing
the node: a failed node skips every role downstream, and a failed build is exactly what the reviewer
downstream has to see. The record carries it to the next round's prompt and to a person reading the stint.

**Backlog** (`.stint/backlog.json`):
The one structured thing the roles share: cards moving through a state machine, one transition
per role. `raven playbook stint task` is how a person or a role moves one.


### Trajectory

**Attempt**:
One task try, possibly spanning several turns — the stable address of a trajectory.
At read time an attempt id equals the trace id unless an Attempt Definition in
`attempts.json` groups several traces under one minted id, so every trace is
addressable as an attempt. Legacy logs may carry a span-level `attempt.id`
attribute, which read paths keep resolving; new spans never carry it
(`attempt.id` is a reserved attribute key stripped by `raven/tracing/spans.py`).
_Avoid_: "run id" / "task id" — neither is bound to span records.

**Main-line Turn** (`raven/trajectory/selection.py`):
A `session.turn` root recorded under a session's key that no other trace dispatched
(it carries no `trace.dispatched_in_trace_id`). It is the unit the web page's
export and bug report select by; selecting one brings along every trace it
dispatched -- sub-agents, their own sub-agents, follow-up turns reporting back --
resolved through those links. A main-line turn counts as in progress only when it
is the session's latest, its record is still only a checkpoint, and the session is
answering right now; a checkpoint left behind by a process that died is selectable.
A turn reporting a dispatched result carries that link whenever this process knows the span
that dispatched the work: the `subagent.run` of a spawn that started, the spawning call of one
cancelled before it started, the `subagent.run` of the DAG node attempt that sent a node's report,
and for a graph's result the span the DAG was dispatched under. A report with no such span --
a run picked up after a restart, a graph dispatched outside any span -- carries none and is
therefore main-line, as is an unprompted report from an external agent. A turn never inherits a
link from earlier work in its session.
_Avoid_: selecting a dispatched trace as a turn of its own.

**Turn Trace Mark** (`raven/agent/loop/turn_path.py`):
The `trace_id` stored on a turn's opening user message while tracing is on, naming
the trace of that turn's `session.turn` span. Cutting a session record down to
selected turns uses it to find each turn's messages; messages written before the
mark existed are matched by the turn's input text inside the turn's time window,
only where the record's order leaves one possible turn, and a turn that cannot be
matched with certainty keeps its trajectory only. The mark never reaches
a model request (history is read through field whitelists).

**Attempt Definition** (`raven/trajectory/store.py`):
The mutable sidecar record in `attempts.json` (trace state dir) mapping a minted
`att-*` id to its member trace ids plus the historical ids it absorbed (`aliases`),
so attempt grouping stays editable while span logs stay append-only. `merge_attempts`
creates one (absorbing prior definitions and legacy groups into `aliases`, migrating
member pins up); `split_attempt` deletes one (migrating its pin down to the members,
merged verdicts do not transfer). A legacy attempt (span-attribute grouping) can be
merged but not split. Read paths resolve definition, alias, or member to the
definition id; verdicts/pins recorded under absorbed ids stay visible through it.
_Avoid_: "attempt group" — the canonical term is Attempt Definition.

**Trajectory Verdict** (`raven/trajectory/verdict.py`):
The task-outcome label for one Attempt: `pass` / `fail` (agent failure) / `infra`
(environment or harness crash, excluded from diagnosis), plus the judging `source`.
Appended to `verdicts.jsonl` beside the trace logs by whoever can judge; deliberately
outside tracing — `status.code` says whether code crashed, a verdict says whether the
task succeeded.
_Avoid_: confusing with JudgeVerdict (the EvalEngine's completed/failed/unknown).

**Trajectory Pin** (`raven/trajectory/store.py`):
The retention promise for an Attempt or trace id, recorded in `pins.json` in the trace
state dir: pinned ids are corpus, not diagnostics — purge tooling must never delete
their spans or the artifacts those spans reference, nor anything those artifacts
reference in turn. An `audit.artifact.v2` shell holds no messages of its own, so
deleting a Message Blob it addresses destroys the pinned trajectory while leaving
the artifact file in place.

**Trajectory Bundle** (`raven/trajectory/bundle.py`):
The self-contained offline directory `collect_bundle` / `raven trajectory save` packs
for one Attempt: `manifest.json` + `spans.jsonl` (artifact references rewritten to
bundle-relative paths) + `artifacts/` + the session's conversation record + its
verdicts. An `audit.artifact.v2` artifact is resolved on the way in, so a bundle
depends on no Message Blob and reads on a machine that has none; a blob that is gone
becomes a labelled placeholder at its own index and its sha1 is listed under the
manifest's `missing_messages`. Bundling declares the trajectory corpus, so the id is
auto-pinned.
_Avoid_: "archive" — that names the tracing store's rotated-log directory.

**Trajectory Export** (`raven/trajectory/export.py`):
The `tar.gz` the web page's "Export" downloads for chosen Main-line Turns of one
session: `<export-id>/export.json` (`schema: "raven_trajectory_export"` plus a
`format_version`, the selected turns and dispatched traces, counts, and what is
missing) + `spans.jsonl` + the session record cut to those turns + `artifacts/` at
their store-relative paths + the Message Blobs their v2 shells reference. It is the
input contract `web-traj-import` reads, so its layout and manifest change only with
the version. Unlike a Trajectory Bundle it is selected by turn rather than by
Attempt, keeps v2 shells as shells, carries only the selected turns' messages and
pins nothing; unlike a Bug Report Package its content is neither redacted nor
trimmed, and it travels only from the local gateway to the browser, fetched by a
one-hour token (`raven/trajectory/export_jobs.py`).
_Avoid_: calling it a bundle or a report.

**Imported Session** (`raven/trajectory/imported.py`, `raven/trajectory/imported_package.py`):
A Trajectory Export, Bug Report Package or Trajectory Report read back in and kept
as a read-only session, addressed as `imported:<id>` (32 lowercase hex). Each
lives in its own `<raven home>/imports/<id>/`: `meta.json` (`schema:
"raven_imported_conversation"`, the kind, the source file name and sha256, the
title, where it came from), `package/` (the package as unpacked, a report's inner
bundle expanded in place), `state/` (a trace store the trajectory index and detail
layer read unchanged: the span log copied, every artifact pointer rewritten
relative to `state/` or set to null when the package does not carry the file, and a
bundle's v1 model inputs split back into v2 shells so a long session reads
whole) and `session.jsonl` when the package carried a session record. Every layer
of the archive is walked once under one shared byte and member budget
(`package_check.walk_archive`); an import is built in `imports/.staging/` and
renamed into place whole. It never enters the SessionManager or
`<workspace>/sessions/`, so no session picker, sweep or delivery target can see it.
_Avoid_: "import" alone — that is the cold-start import of another tool's memory
(`raven/importer/`, `import.*`); "archive" — session archiving and the tracing
store's rotated logs.

**Message Blob** (`raven/tracing/artifact_v2.py`):
One model-input message stored once, at
`<state_dir>/logs/audit-artifacts/_messages/<sha1[:2]>/<sha1>.json`, addressed by the
sha1 of `json.dumps(message, ensure_ascii=False, default=str)` — key order
preserved, since sorting would make resolution hand back a reordered copy. Beside
`_blobs/` and never inside it: `raven.tracing.compact` sweeps a blob whose link count
is 1, and a Message Blob's is permanently 1 because a shell references it from its
JSON text rather than by hard link. `compact` names the three content stores
(`_blobs/`, `_messages/`, `_message_packs/`) in `_CONTENT_STORES` and walks none
of them as an artifact tree -- their layout is
indistinguishable from `<kind>/<day>/<file>`, so a store left in the walk is rehashed
whole on every run and hard-linked into `_blobs/`, breaking this boundary. Its
reclaim path is Message Pack: `raven tracing pack-messages` moves the files into
packs; until that runs, growth is bounded only by use.
_Avoid_: storing one under `_blobs/` — that directory holds whole-artifact
payloads, and `compact` sweeps any member of it whose link count is 1.

**Message Pack** (`raven/tracing/message_pack.py`):
Message Blobs concatenated into multi-megabyte zstd frames under
`_message_packs/<uuid>.pack.zst`, with `index.json` mapping each sha1 to
`(pack, plaintext offset, length)`. A migration, not a writer change:
`raven tracing pack-messages` writes the packs, replaces the index atomically, and
only then deletes the message files, so a never-packed store, a half-packed one,
and a crash at any step all leave every address readable (a reader that finds no
file reads its slice). The index travels with an imported store and is untrusted:
a pack name is a generated basename and the range fields are non-negative
integers, validated before any path is built. A reader keeps at most 32 MB of
decompressed packs; a larger pack is streamed per read.
_Avoid_: "archive" — that names the rotated-log directory; a pack is not a
whole-store backup.

**Artifact Shell** (`raven/observability/semconv.py`):
An `llm.input` artifact in `audit.artifact.v2` form: the call's identity plus one
`{"$msg": "<sha1>"}` reference per message, with `systemPrompt` and `prompt` aliasing
their own element rather than restating its text. Resolving a shell reproduces the v1
payload exactly, which is the invariant the format rests on. The envelope is a dict so
a reader ignoring `artifactFormat` fails loudly instead of rendering a sha1 as prompt
text, and so one shell can mix references with a message inlined because its blob
could not be written.

**Trajectory Redaction** (`raven/trajectory/redact.py`):
The three-layer sanitization `redact_bundle` applies to a **copy** of a Trajectory
Bundle (the original is never modified): exact replacement of known secret values
(secret-typed config fields + credential-shaped env vars, stable
`[REDACTED:<source>]` placeholders, JSON-escaped spellings included), regex fallback
for common credential shapes, and a residual scan that flags high-entropy leftovers
for human review without rewriting. Non-UTF-8 files are excluded from the copy.
_Avoid_: "masking"/"anonymization" — redaction removes credentials, it does not
de-identify the user.

**Trajectory Report** (`raven/trajectory/report.py`):
The shippable form of a trajectory produced by `raven trajectory report`: the
redacted copy of its Bundle plus `redaction.json` (per-layer replacement counts,
residual findings, binary policy) packed into a `.tar.gz`, delivered through the
pluggable `Uploader` protocol (v1 backend: `local` — the tarball itself, nothing
is sent anywhere). A Bug Report Package embeds a copy of one in this same format.
_Avoid_: calling the unredacted Bundle a "report" — only the redacted tarball leaves
the machine.

**Bug Report Record** (`raven/trajectory/bugreport.py`):
The machine-local lifecycle record of one filed problem (`record.json` under
`<trace-state>/bugreports/<report-id>/`): the frozen attempt/member-trace
association, problem fields, status (`draft`/`local_ready`/`failed`), snapshot
digests, and the local package path. Never exported, so absolute paths are
allowed inside it.
_Avoid_: "bug report" for the shippable artifact — that is the Bug Report
Package; the Record never leaves the machine.

**Bug Report Package** (`raven/trajectory/bugreport.py`):
The only bug-report artifact allowed to leave the machine:
`<report-id>.tar.gz`, holding a canonical `bugreport.json` (redacted +
path-sanitized problem metadata, merged redaction summary with
`risk_accepted`, environment, content manifest) plus an embedded Trajectory
Report. Its entire content is frozen under the report's `snapshot/export/`
before the user confirms, so a packaging retry reuses the approved bytes and
never re-collects. A report the web page files for chosen turns carries a
synthetic attempt, `sel-<12 hex>` of the selected trace ids, whose
`member_traces` are those turns and every trace they dispatched; the receiver
reads it like any other.
_Avoid_: confusing it with the Trajectory Report it embeds — the Package wraps
one and adds the problem metadata envelope.

**Review Item** (`raven/trajectory/review.py`):
One decision the user must make before a Bug Report Package may ship, built by
`build_review_items` from the merged redaction signals: a *suspected* item per
residual-finding token value (adjudicated by value across every file it appears
in — keep as-is, or replace with `[REDACTED:user-confirmed]`), or the
*confirmed sensitive* item for a private-key pattern hit (content already
replaced; the user acknowledges the risk rather than choosing content). Items
whose token values contain one another are linked and must share one decision.
_Avoid_: "finding" for the decision unit — a finding is the residual scan's
raw signal; an item may merge several findings of the same value.

**User Decision** (`raven/trajectory/review.py`, `raven/trajectory/bugreport.py`):
The recorded outcome of one Review Item — `acknowledged`, `kept`, or
`redacted` — carried in the `user_decisions` array of `bugreport.json` and
`record.json` (item id, category, semantic sources with counts, masked
sample, action) so the recipient can see what a human kept, replaced, or
acknowledged. `apply_review_decisions` guarantees the array matches the
delivered bytes: replaced values are verified gone in every spelling variant
and kept values verified untouched before the export freezes.

**Redaction History** (`raven/trajectory/redaction_history.py`):
The machine-local record of the user's Review Item decisions (`kept` or
`redacted`), kept in `<raven home>/redaction_history.json` (mode 0600) and
keyed by the sha256 of the token value: only the hash and a masked sample are
stored, never the plaintext. `resolve` decides a suspected item -- or a whole
linked group -- from it only when every member has a recorded, agreeing
decision; confirmed-sensitive items are never decided from history. Each human
decision gets a fresh revision, and a replay is counted only against the
revision it read, so a stale replay never overrides a newer human answer or
revives a forgotten record. An unreadable file reads as empty and is backed
up, never overwritten in place, before the next save. The bug report review
(`report-bug` and the browser's "Report a bug") replays it before asking and
records the human decisions once the decision set is valid; decisions made by
the blanket `--keep-findings` / `--redact-findings` flags are neither replayed
over nor recorded, `--review-all` asks again, and
`RAVEN_BUGREPORT_REDACTION_HISTORY=off` disables it. The web page's bug report
records every value it showed with the final decision, source `web` -- the
default "keep" and the bulk buttons included -- because the page puts each
value in front of the reader; that differs from the CLI's blanket flags on
purpose.
_Avoid_: "memory" (the agent memory engine), "cache" (it is an authoritative
record, never evicted automatically).

**Report Session** (`raven/trajectory/report_session.py`):
One web bug report in progress, held in the gateway's memory between the page's
requests: the preparation, the Review Items with their plain values, what the
Redaction History decided, and the phase (`collecting`, `deciding`, `finishing`,
`ready`, `uploading`, `uploaded`, `upload_failed`, `failed`, `cancelled`). It lives
from `bugreport.start` until the report fails, is uploaded, is cancelled, sits
idle for thirty minutes, or the gateway stops. At most two are held at once, each
until its worker thread has cleaned up and exited; a failed or uploaded one then
drops its plain values and leaves only its last status, readable for ten minutes.
The worker checks for a cancel after every step and starts nothing further, so a
report cancelled while it was packaging is never sent. Cancelling or failing
before the report landed removes its staging, after it landed the Bug Report
Record stays for `raven trajectory upload-bug-report`. While it waits on the
decisions, its status carries each remaining value in full beside its masked
sample, since the value is what the reader decides on (a private key, replaced
whatever the reader says, is carried only as its replacement); the contexts a
decision needs come one item at a time. No other phase carries a value.
_Avoid_: calling it the record -- the Bug Report Record is the file that lands on
disk.

**Bug Report Receiver** (`raven/trajectory/receiver.py`):
The standalone HTTP service that takes Bug Report Packages in: it validates each
upload with `package_check.inspect_package` (streaming, never extracting), lands
the original bytes under `<save_dir>/<UTC date>/<report-id>.tar.gz` beside an
Upload Receipt sidecar, and answers idempotently by report id — the same bytes
again return the stored receipt, different bytes are refused. It takes only
uploads that answer its Upload Challenge, a shallow gate against HTTP clients
that are not Raven that identifies nobody; it serves no listing or download,
and who can reach it is still the network's job. `GET /v1/hello` names the
service and its protocol so a client can check, before a report starts, that
its URL leads to a receiver. The sidecar is written before the package is
moved into place, so a package in a date directory is always a committed one.
_Avoid_: "upload server" or "uploader backend" — it is not an `Uploader`
implementation for Trajectory Reports; it is the far end a Bug Report Package
is sent to.

**Upload Receipt** (`raven/trajectory/receiver.py`):
The Receiver's confirmation that one Bug Report Package was received:
`receipt_id`, `report_id`, `sha256`, `size_bytes`, `received_at`, plus
`duplicate` in the HTTP response. The server keeps it — with the remote address
and a triage digest of `bugreport.json` — as the `<report-id>.json` sidecar
next to the package, and the client records `receipt_id` in
`record.json.upload.receipt`. A sidecar that is missing or fails its contract
is rebuilt from the package: the package is the source of truth, the receipt
is derived from it.
_Avoid_: "receipt" for the sidecar file — the sidecar carries the receipt plus
server-side context; the receipt is what the client gets back.

**Upload Challenge** (`raven/trajectory/receiver_auth.py`):
The string a Bug Report Receiver hands out on `POST /v1/challenge` before an
upload, together with the client's answer to it. The receiver seals each
challenge with a key held only in its process memory, so it stores none and a
restart retires them all; a challenge carries the second it was issued, lives
`challenge_ttl` seconds (300 by default) and is not consumed. The client
answers with an HMAC, under a constant built into Raven, of the challenge with
the package's report id, sha256 and size, and sends both back as
`X-Raven-Challenge` / `X-Raven-Response`; the receiver checks them from the
headers alone and refuses with 401 before reading the body. The constant is
published with the source: the gate keeps out clients that do not know the
exchange, not anyone who has read the code.
_Avoid_: "token", "credential" or "authentication" — it identifies nobody and
nothing about it needs to be kept secret.

**Trajectory Replay** (`raven/trajectory/replay.py`):
Mock re-run of the harness against a Trajectory Bundle (`raven trajectory replay`):
recorded model replies (`llm.output`) and tool results (`tool.output`) are fed back
in recording order through a `ReplayProvider` and a `ReplayToolRegistry` while the
live agent-loop code runs for real. No real tool ever executes, and the replay run
emits no spans (tracing is disabled for its duration).
_Avoid_: confusing with a real re-run against live models/tools — that is evolver
evaluation, not replay.

**Replay Divergence** (`raven/trajectory/replay.py`):
The point where the live harness's request stops matching the recording — the
expected outcome once a bug is fixed, not an error. Detected per model call
(model id, message roles/contents, tool-call names+arguments, offered tool names,
under nonce/timestamp/cache-control normalization) and per tool call (name +
arguments). Policy `strict` halts at the first divergence; `warn` reports and
keeps feeding by order. Each divergence carries the structured `expected`/`actual`
values of its field, and the replay report captures every live request
(`llm_requests`/`tool_requests`) for programmatic assertions.

**Trajectory Cassette** (`raven/trajectory/cassette.py`):
The committable form of a Trajectory Bundle, produced by `minimize_bundle` /
`raven trajectory minimize`: same directory layout, but shrunk to the exact
surface `load_recording` consumes (consumed spans/artifacts/fields only,
system-prompt content replaced by a placeholder, the session record sliced to
the pre-attempt history) and passed through Trajectory Redaction. Payloads are
never truncated — a field is kept whole or dropped whole.
_Avoid_: "minimized bundle" as a distinct term — a cassette *is* a bundle to
the replay layer.

**Trajectory Regression Case** (`raven/trajectory/regression.py`, `tests/trajectories/`):
One directory pinning a fixed harness bug into CI: a Trajectory Cassette
(`cassette/`), an expectation file (`expect.yaml`) declaring where the
replay's first Replay Divergence must land and what the live side must do
there (message contains/not-contains/equals, tool name/params checks), and a
metadata file (`case.yaml`) carrying the human contract — `issue`, `owner`,
`why`, and `re_record` are required non-blank, `risk`/`created_from` are
optional, and `reviewed_residuals` lists per-token human sign-offs on
residual-scan findings (full-token sha256 plus a reason; nothing is exempted
automatically). Scaffolded by `raven trajectory regression init` (minimize
into staging, interactive residual review, atomic publish — the result is a
draft until the metadata TODOs are filled) and gated statically by
`raven trajectory regression validate` (both schemas, cassette completeness
down to the replay contract, residual review coverage, a 256 KiB / 1 MiB size
budget). Discovered and run by `tests/test_trajectory_regressions.py`, whose
hand-raised `MIN_COMMITTED_CASES` floor keeps the suite from passing
vacuously; the CI `trajectory` job runs the replays and `validate --all`.
Asserting "divergence at the expected call, live value = fixed behavior" is
the normal shape — zero divergence is the special case guarding faithful
reproduction.

**Conversation Record** (`raven/trajectory/conversation.py`):
One labeled conversation event (`User input`, `LLM input`, `Tool output`, …)
rebuilt from an Attempt's span snapshot by `attempt_conversation` — the data
layer behind the browser's full-conversation preview. Records sort by event
time (inputs at span start, outputs at span end, ties broken by nesting depth
from `parentSpanId`), carry full artifact content with span previews only as
fallback, and spell out every degradation in `degraded` — an ERROR span or an
unreadable expected payload always yields a record.
_Avoid_: confusing with the session's conversation history — a Conversation
Record derives from trace spans, not from session messages.

**Sub-agent Run Span** (`raven/observability/semconv.py`, `raven/agent/subagent/manager.py`,
`raven/agent/subagent/dag_runner.py`):
The `subagent.run` span of one sub-agent run, opened by `SubagentManager._run_subagent` under
the tool call that dispatched the run, in that call's trace, so the run's own model and tool
calls nest under it. It is written when it opens -- its attributes and an in-progress
checkpoint, as a turn's root is -- and again when it closes; both records share the span id
and the same attributes: `subagent.task_id`, `subagent.task` (a 300-character preview),
`subagent.label` (the Task summary), `subagent.origin_session`, `subagent.agent` (the
canonical agent name), `subagent.instance` (the instance name, absent when the run has
none), `subagent.handle` (the instance name, else the task id), `subagent.dispatch` (`spawn`,
or `dag` for a graph node's attempt, below) and `subagent.in_progress` (`true` in the
checkpoint, `false` when it closes). The closing record also carries `subagent.outcome`:
`completed`, `failed`, `aborted` (stopped on a terminal safety decision), `cancelled`, or
`handed_off` (the process stopped and the run goes on on its registered machine). It is set
beside the run record's own outcome and, like it, the first decision stands; a run that
closes by cancellation or by an escaping exception before any branch decided reads
`cancelled` or `failed`. A run cancelled before its task first ran records no span. Records
written before these attributes existed carry only the first four and no outcome. The
trajectory projection reads the run's entry status from them: `running` while the record is
the checkpoint (evidence `subagent_in_progress`), `error` for `failed` / `aborted`
(`subagent_failed` / `subagent_aborted`, the entry being the span's failure entry),
`cancelled` (`subagent_cancelled`), `unknown` for `handed_off` (`subagent_handed_off`), and
the span status otherwise.
A DAG node gets one such span per attempt, opened by `dag_runner._attempt_node` once the
attempt holds a concurrency slot and closed after its terminal status event -- the time
queued for the slot is outside it, where a spawned run's span includes its wait at the
gate. Its parent is the span active where the graph was dispatched (the `run_subagent_dag` or
`resolve_dag_node` tool call); a graph dispatched outside any span -- a stint round resumed or
swept outside a turn -- roots each attempt in a trace of its own. A node continued, or sent its judge's own follow-up, runs
again under a new span; a node never executed (its branch not selected, skipped behind a
failed dependency, or still queued when the run stopped) has none. Its `subagent.task` is
the node's prompt template, `subagent.label` the node summary (else the node id),
`subagent.task_id` the node id, and it adds `subagent.dag_run_id`, `subagent.node_id` and
`subagent.attempt` (the node's attempt number, from 1 -- not a trajectory **Attempt**). Its
outcome is `completed`, `failed`, `exception` (waiting on the main agent's decision),
`continued` (judged not accomplished and sent its judge's follow-up, so the node runs
again) or `cancelled`; for `failed`, `exception` and `continued` the span status is `ERROR`
with the reason as its message, never empty, so the trajectory shows the entry as `error`
(evidence `span_error`). A report an attempt sends -- its exception report or a stall notice,
including one a blocking run injects only once released -- starts a turn whose dispatch link
(`trace.dispatched_by_span_id`) names that attempt's span; the graph's result names the span
that dispatched the graph. A graph dispatched outside any span reports with no link at all,
its attempts' reports included, so those turns stay main-line (**Main-line Turn**).
_Avoid_: reading a spawned run's `status.code` as its result -- the run reports its own
failures and returns, so that span is `OK` whatever the outcome.

**Sub-agent Scope** (`raven/trajectory/entries.py`, `_span_scopes`):
The part of a session's trajectory one sub-agent boundary owns, named by that boundary span's
`trace_id:span_id`. A boundary is a **run** -- a Sub-agent Run Span (`subagent.run`), so a
spawned run or one attempt of a DAG node -- or a **graph**: a `tool.call` whose `tool.name` is
`run_subagent_dag` or `resolve_dag_node`, which owns a graph's steps where no node span holds
them (records written before node spans existed) and, for `resolve_dag_node`, the round a
replan it chose started under it. An entry belongs to the nearest boundary above its span in
its own trace, its own span not counted; a boundary's own entries look only for a run above,
so a node's entry and a graph's call stay where the graph was dispatched, and so does the
permission reviewer's `llm.call` (`llm.purpose` `permission_judge`), which the gate records
under the call it reviews; a graph's scope holds only what its rounds produced. A dispatched
agent cannot dispatch again, so scopes do not nest past one run, and since a spawned run's steps
share the trace of the turn that spawned it and run alongside later turns, the scope is read
from span ancestry alone, never from time. Three Trajectory Entry fields carry it:
`subagent_scope`, the scope the entry belongs to (null for the main session);
`opens_subagent_scope`, on a boundary's own entries, the scope it opens -- always for a run,
for a graph only while at least one entry belongs to its scope (a graph whose rounds all ran
in node spans opens nothing); and `dispatched_by_subagent_scope`, on the root entries of a
dispatched `session.turn` trace, the scope that dispatched it -- the dispatching span itself
when it is a boundary, else that span's own scope, null when the span is unknown, in the
main session, or a graph scope no entry belongs to (a graph's result, once its nodes have
spans). The dispatched turn itself -- a report injected back -- belongs to the main session,
as does a trace linked in from another session. A step whose parent is not on record yet
has no scope until the parent arrives, when the index reprojects it under a new revision;
a boundary trimmed to a skeleton loses its entries, so its scope has no entry to open it
while its descendants keep the scope id (the skeleton keeps the span's name and `tool.name`,
so it still counts as a boundary). These fields are the input the trajectory view's
agent rows are built from -- the waterfall's one row per agent, keyed by scope.
_Avoid_: "Lane" -- the scheduler's term; "sub-agent trace" -- a spawned run's steps live in the
spawning turn's trace; `origin` for the boundary -- it says only whether a trace was dispatched.

**Trajectory Entry** (`raven/trajectory/entries.py`):
One row of the trajectory view, projected by `project_entries` from a logical
span (`traceId + spanId`, checkpoints merged last-write-wins, an in-progress
snapshot -- a turn's or a Sub-agent Run Span's -- never overriding a terminal record,
nor the skeleton the index keeps of a trimmed one) at a stable slot (`llm.input`,
`tool.output`, `artifact:<key>`, `summary`, `error`, …). Its id is
`trace:span:slot` — never a sequence number, array index or text hash — so it
survives re-reads, late inputs and checkpoint upgrades. It names the Sub-agent Scope it
belongs to, opens or was dispatched by (`subagent_scope`, `opens_subagent_scope`,
`dispatched_by_subagent_scope`), apart from `origin`, which says only whether its trace was
dispatched from another (`subagent`) or not (`main`). It carries the owning
operation's status (`running` / `ok` / `error` / `cancelled` / `unknown`) with the
evidence codes that produced it, data-integrity codes kept separate from status,
and the span's clock with a Timing Owner; an in-progress snapshot's entries have no
duration and are `running` unless the snapshot already records an error. A base span that expands to nothing
gets a `summary` entry; a failed span with no completion slot gets an `error`
entry, so exactly one entry per failed span is the `failure_entry`. A turn
opens with `user.input` (slot `turn.input`) and closes with `turn.end` (slot
`turn.output`): the turn's end is the Timing Owner of the whole turn, its event
time is the turn's end, and its content is the text the turn delivered, which
may be empty. Its `meta` carries what the projection derives from the cached
records around it: for a model input the Message Delta (`delta` ∈ `first` /
`continued` / `independent` / `unknown`, `new_from`, `echo_at`,
`message_count`) and the LLM Purpose (`purpose`); and `hidden` for a row the
list need not show — `redundant_reply`, a turn's end that repeats the turn's
last model output in the main session word for word (a sub-agent's outputs, though
they belong to the turn that dispatched it and may come after its end, are never
compared); `empty_reply`, a turn's end of a turn that
finished `ok` whose recorded content was read and is null or blank;
`empty_internal`, an outer-only summary that recorded nothing. A hidden row
stays in the index and keeps its clock. While the recorder writes the turn's
end as `{"content": null}` (`semconv.turn` reads `.content` off the tuple the
turn returns), every ok turn end it records is `empty_reply` and
`redundant_reply` cannot fire; the latter takes effect once that is fixed.
A `subagent.run` entry's `meta` names the run: `label` and `task_id`, and `agent`,
`instance`, `handle`, `dispatch`, `outcome`, `dag_run_id`, `node_id` and `attempt` each only
when recorded with a value; these keys feed the trajectory view's agent rows alongside
the Sub-agent Scope fields -- the waterfall's one row per agent, keyed by scope.
Every entry of a turn's own span (`user.input`, `turn.marker`, `turn.end`; the marker
stands in when the span has no input record) carries the Turn End Record's
`stopped_by` and `failure` in its `meta`, each only when the turn had one.
_Avoid_: calling a Conversation Record an entry — that is the CLI's text
projection, without identity, structured status or timing.

**Message Delta** (`raven/trajectory/entries.py`, `_apply_delta`):
What one model input adds to the conversation before it, proven rather than
assumed: an earlier input of the same chain (the main session, or one Sub-agent
Scope) with a compatible LLM Purpose counts as the predecessor only when its
message sequence — the content addresses of a v2 artifact's messages — is an
ordered prefix of this one; then `new_from = len(prefix)`, one more when the
message right after the prefix is an assistant one — the predecessor's own
output written back into the history, already a row of its own (`echo_at`
names it; the role of a referenced message is learnt by a bounded read, and
until then the prefix alone counts). A turn reported back belongs to the main
session, so its inputs continue the main agent's history; a sub-agent's inputs
find a predecessor only within their own scope, so they neither take the main
session's candidate places nor leave its inputs `unknown`. The chain's first
input is `first` (all new); an input no candidate precedes is `independent`
(all new); an input whose own or whose candidates' messages are not read yet is
`unknown`, decided again when they are. Computed at projection time from the
preview cache, so a predecessor read later changes the row under a new
revision. The row's preview is the first message that is not a system one of
what the input brought and has text — the whole list for `first` and
`independent`, the added messages for `continued`; the prompt stands while
`unknown` or when nothing was added — read straight from an inline payload, or
fetched for a referenced one with bounded reads the index queues
(`_schedule_preview_repairs`): each opens one message and records its role and
the start of its text, the probes kept being the scan window and the echo's
place, a failed read being terminal.
_Avoid_: calling two inputs of one trace a conversation because they share a
turn — the watch-work judgement shares the turn and nothing else.

**Timing Owner** (`raven/trajectory/entries.py`):
The single Trajectory Entry charged a logical span's whole `end - start`
duration (`charged_ms`, `timing_basis="span_full"`): the output slot when there
is one, else the `error` entry, else the span's single event or last artifact
slot, else its `summary`. Inputs and turn markers are charged zero
(`"zero"`), `llm.thinking` is `"not_recorded"` (no independent timing exists in
the record), other artifact slots of the same span are `"shared"`, and a span
without a trustworthy end time charges `None` (`"unknown"`, never zero). A span's
time is therefore counted at most once, while parent and child spans each keep
their own, so a sum of charged time is the work done, not wall-clock time. The
details pane shows the charge; the waterfall draws each span's real extent
(`operation_start` to `operation_end`) instead, since it shows who was busy when.
_Avoid_: reading `tool.duration_ms` or usage fields as the owner's charge — they
are diagnostics, not the span clock.

**LLM Purpose** (`raven/observability/purpose.py`):
The caller's own name for why a model call is made — `main` for the agent
loop's action call and for its wrap-up when the iterations run out (the turn's
own conversation plus one instruction), `watch_work`, `title`,
`permission_judge`, `memory_extract`, `dag_verdict`, `playbook` —
set with `with purpose(name):` around a provider call that records an
`llm.call` span (`chat_with_retry` or the loop's streaming call; a bare
`chat()` records none, so a label there would never land) and read by that
span's extractor into the `llm.purpose` attribute. A call made under no label
records nothing: absent means "not said", never "main". The trajectory
projection reads an absent label as unknown rather than as a side question: it
is compatible with any label when continuity is proven, and counts as the
turn's own output when the turn's end is compared with it.
_Avoid_: reading `llm.invocation_source` as the purpose — that is the nearest
enclosing span's name (`session.turn` for every call of a turn), not the
caller's intent.

### Workspace & Onboarding

**Agent home** (`get_workspace_path()`, `raven/config/paths.py`):
The per-agent filesystem tree (default `~/.raven/workspace`) holding the agent's and user's
memory (`MemoryStore`'s `user_memory/`), skills, session transcripts and their metadata
directories (`SessionManager`'s `sessions/<group>/`), the Skill Hub cache (`skills/hub/`), and the Workspace Template seed. Seeded by
`sync_workspace_templates()`. Exactly one per agent, never per session. Set by `--home` or
`agents.defaults.workspace`.
_Avoid_: "workspace" unqualified — this term used to cover both agent-wide and per-session
storage; it now names only the agent-wide tree, so an unqualified "workspace" should be
Agent home or Session workspace, whichever is meant.

**Agent state root** (`raven/config/product_render.py:product_state_root`):
Where an agent served over ACP keeps its WORK -- repos, instance buckets, flow stores,
rendered configs -- never in the agent's own folder: default
`<raven home>/workspace/subagent_sessions/<agent>`, overridden by the agent's own
state-root variable (the `raven-` prefix drops, dashes become underscores, the rest
upper-cases: `raven-code` answers to `CODE_STATE_ROOT`). The engine's own Agent home is
deliberately NOT here -- it goes through the Agent ACP home (below). Work where the
work is, the home in the data directory.

**Agent ACP home** (`raven/config/product_render.py:product_acp_home`):
The engine's own Agent home for an agent served over ACP -- never inside the host's
Agent home. The host hands a session's working directory to whatever it dispatches to,
and a raven engine refuses a working directory that CONTAINS its own home (the per-turn
checkpoint runs `add -A` over the working directory and would commit its config and
provider tokens into a shadow repository) -- so homing an engine under the host Agent
home made every dispatch fail while capability probing still passed. Default
`<raven home>/subagent_sessions/<agent>/acp`, checked against the CONFIGURED host
Agent home (`agents.defaults.workspace`); when the default lands inside it, the engine
is homed beside the host home instead, tagged per instance. A placement must also be
creatable, and a refusal names the agent's `*_ACP_HOME` override variable, which wins
outright. The Agent state root is untouched by all of this.

**Subagent history** (`raven/agent/subagent/history.py`):
The per-session audit trail of every delegation to a Subagent, inside that session's
metadata directory at
`<agent home>/sessions/<group>/<chat_id>/subagents/`, holding `mas_dag/<run_id>/` (one per
`run_subagent_dag` run, holding only that run's own `graph.json` and `manifest.json`) and
`nodes/` (every node's own artifacts, from either delegation surface, flat and keyed by node
id alone rather than by the run or call that produced them: `<node>.prompt.md`,
`<node>.out.md`, `<node>.error.md`, `<node>.meta.json`, `<node>.memory.json`,
`<node>.transcript.jsonl`, plus `.attempt-<n>` variants of the prompt, output, and
transcript archiving a continued node's earlier tries). A spawn writes there too and owns no
directory of its own; only Direct Chat still keeps one per call. Both spawn and
DAG record what `SubagentBackend.run()` returned, so both are already truncated to the
sub-agent's `max_output_chars` — not raw stdout. Failed and cancelled calls are recorded
too. Lives beside the session transcript rather than in the Session workspace: it has the
transcript's lifetime, while a working directory can be repointed at any project on disk.
`sessions/` is a protected subtree, so no working directory can be aimed at it and no tool
write can reach the history. Append-only: no expiry, no size cap, reclaimed only by
deleting the session.
DAG runs dominate its volume — a node's rendered `prompt.md` inlines each dependency's full
output, so a chain stores the same text once per hop.
`nodes/`'s flat, id-keyed naming is what makes a **Node id** addressable (below): a
node's files resolve straight from its id, with no run lookup in between. `nodes.json`
(sibling to `mas_dag/` and `nodes/`) is the node registry that keeps ids unique instead --
it carries every claimed id, whether a run or a spawn claimed it (`kind`), the outcome once
it ends, and whether an output file was actually written (`has_output`, which a `completed`
status does not promise). No reader locating a node's own files consults it; what it answers
is whether an id is taken and whether it may be read. Reads and writes are serialized per
root within a process (`_store.index_guard`); two processes sharing one session still race.
_Avoid_: `.ravenx_dag/` — the previous location, a naming residue from the RavenX port; it
sat in whatever directory the run happened to use and had no `spawn` counterpart.
_Avoid_: `spawn/<call_id>/` — the tree a spawn owned before it joined this namespace, and
`call_id`, the minted stamp that named it. A spawn's id is the model's `node_id` now, and
the wire field still spelled `call_id` carries it.

**Memory record** (`raven/agent/subagent_memory.py`):
What one Subagent wrote into everos during one call, written beside that call's own
`prompt.md` / `out.md` inside Subagent history: `<node>.memory.json` for anything with a node
id, which is every `spawn` call and every DAG node, and `memory.json` for a Direct Chat turn,
which still owns a directory. Holds the sub-agent's name, a
`status`, its `instance` handle when the call had one, and a list of `{type, text}` items -- `episode` (its `subject` and `episode`) and
`agent_case` (its `task_intent`, `approach` and `key_insight`), joined with ` - ` and
uncapped. Never everos's `summary`, which is a 200-character prefix of `episode` cut
mid-word; it is the fallback only when `episode` is absent. Its reader is another
sub-agent asking what this one did, so it carries text and nothing else; identity, session
id and item ids are logged, not recorded. `status` distinguishes three outcomes: `settled`
(everos returned memories and the result stopped growing), `pending` (nothing was found
within the poll budget, which may mean the sub-agent wrote nothing or that extraction had
not finished), `unavailable` (everos could not be read, or -- for a `trace`-sourced record --
the conversation could not be written to it in the first place).

`source` says where the memories came from: `agent` for a sub-agent that runs
everos and wrote them itself, `trace` for one that does not, whose conversation
the host handed to everos to extract from. A reader weighing a record should
know which it is holding.

Produced only for an agent whose
config declares an everos identity; the
join key is `<sessionPrefix><instance agent id>`, the id the host mints and the fork
passes on to its own Raven. A `trace`-sourced record keys on `trace:<agent>:<call_id>`
instead (`trace_session_id`), its own namespace, not a session-prefixed instance id.
For an `agent`-sourced record, attribution is per *instance*, not per call: a
memory everos extracts late can appear in two consecutive records. A `trace`-sourced
record does not share this ambiguity -- its key is already per-call by construction. Unlike the Handoff Block below, this
file is NOT raven-minted: its `text` is an everos LLM summary of the sub-agent's own output,
and the spec names another sub-agent as its eventual reader. Nothing reads it today, so a
channel that carries its `text` does not exist, but whichever one is built must run that text
through `wrap_untrusted` (`raven/security/trust.py`) before it reaches another sub-agent's
prompt, the same as any other sub-agent-controlled content. Passing a path, as the DAG block
below does, does not need wrapping: the path is raven-minted, only the file's contents are not.
A DAG node is told where its upstream records are: every node whose sub-agent can open
local paths gets an `## Upstream memory records` block appended to its rendered prompt,
listing each transitive upstream's node id and the absolute path of its record. Paths only --
nothing injects a record's text. A node that was not executed gets no line: it never ran, so
it has no record to point at. Suppressed entirely for a sub-agent the roster tags
[no-local-files], gated the same as a `_path` placeholder (Prompt template, below). The
listed files usually do not exist yet when the node starts, because the record is written by a
fire-and-forget poller after the upstream finished while the runner starts the next wave
immediately; the block therefore tells the node to proceed without a missing or `pending`
record rather than wait for it.
_Avoid_: "memory trace" -- an earlier name for the recorder, from a draft where it also
captured the call's time window.

**Prompt template** (`raven/agent/subagent/prompt_placeholders.py`):
The `{{ ... }}` grammar a dispatched sub-agent's prompt may carry, shared by `spawn` and
`run_subagent_dag`. Six shapes: `inputs.<k>` / `inputs.<k>.path` read a per-call input as
text or as a path, `<node>.output` / `<node>.output_path` read another node's result the
same two ways, and `ref:<path>` / `ref_path:<path>` do it for an arbitrary file -- the bare
form always injects content, the `_path` form always injects a location. `output` and
`output_path` name a node by the id it ran under, and both surfaces resolve them against the
same flat node root, so a spawn may name a graph's node and a graph may name a spawn's. The
id must already be readable: a node that failed, was skipped, was cancelled, was not
executed or is still running is refused with which of those it was, rather than handed the
leftover file a bare path would resolve to. A `{{ ... }}` body
matching none of the six is not a mistyped placeholder -- it is ordinary text, carried
through untouched, so template syntax from another system (Jinja, Vue, Handlebars) can sit
in a prompt with no escape form needed. A body that does match a shape still fails
downstream on a bad key, path, or node id, so a typo inside a placeholder is still caught.
A `_path` shape aimed at a sub-agent the roster tags [no-local-files] is refused before
dispatch -- the content forms still work, since those hand over text rather than a location
a remote backend cannot open -- by one gate shared across both surfaces
(`check_path_placeholders`, `raven/agent/subagent/prompt_capabilities.py`), which takes
already-parsed placeholders rather than a raw template, so a grammar error is the parse
step's own to raise and never something this gate catches and re-labels as a capability
refusal.

**Reference roots** (`check_confined`, `raven/agent/subagent/prompt_paths.py`):
The directories a content or path reference may resolve into: the session's working
directory, and its Subagent history above (`<session_dir>/subagents/`), so a later call in
the same conversation can name an earlier spawn's own output file, or a DAG run's own
files, by path. A relative reference resolves against the working directory; either root
may also be named absolute. `@nodes/<node_id>...` is a third, narrower address -- this
session's own node artifacts alone, checked lexically against that one prefix rather than
against these roots -- reaching a node's own prompt file too, which the short
`{{ <node_id>.output }}` form cannot. A reference resolves by the host's path rules, so on
Windows a backslash separates and a drive anchors; the lexical checks -- on `@nodes/`, and on
a reference checked without roots -- refuse what would escape under POSIX or Windows rules
alike, so they answer the same on every host.
Stops at Subagent history rather than at Agent home on purpose. Agent home also holds user
memory, installed skills, and every *other* conversation's transcript and sub-agent history,
already off limits to a working directory (`workdir.py`'s `_PROTECTED_SUBTREES`) -- and a
template is LLM-authored and auto-run, so a root spanning Agent home would let a `ref`
(exempt from the capability gate above, since it hands over content rather than a path a
remote backend would have to open) inline another conversation's history, or the user's own
memory, into a sub-agent's prompt. Containment is decided on where the reference lands on
disk rather than on how it is spelled: both the resolved path and each root go through
`realpath`, so a symlink inside a root that points outside every one of them is refused
rather than followed, and a root reached through a symlink still contains its own files. The
comparison keeps the case `realpath` gives each existing component rather than folding it,
so two directories differing only in case, which a case-sensitive Windows directory can
hold, stay two. The error names the path the author wrote, never the physical one, which
could describe a directory they were not entitled to learn about.

**The fence rule** (`raven/agent/subagent/prompt_render.py`, `dag_render.py`):
What a resolved reference's content gets on the way into a prompt, decided by the kind of
reference rather than by where the file turned out to sit. A content-form file reference --
`ref`, or a file-shaped `inputs.<k>` entry -- is wrapped with `wrap_untrusted`
(`source="file"`, `raven/security/trust.py`). Another node's output -- `output`, or a
node-shaped `inputs.<k>` entry, both `run_subagent_dag` only -- is wrapped with
`source="subagent"`. Neither is the dispatching model's own words: a file may hold whatever
a run fetched or a checkout brought in, and a node's output is sub-agent-authored by
construction. A literal `inputs.<k>` string is not fenced, because the author typed it into
the call, and neither is any `_path` form or the `## Upstream memory records` block -- those
carry a raven-minted path rather than content. Neither is the sentence that stands in for a
node that was not executed: that is the runner's own words, so it is written unfenced too,
and an upstream that writes the same sentence into its own output has it land inside a
nonce-tagged fence, where it reads as data.
This rule replaces one that keyed on location: a read whose resolved path landed under
Subagent history was fenced, and every other read was not. That left the contents of a file
in the working directory reaching a prompt bare, which is the wrong way round -- a checkout
someone put in the working directory is precisely where text that must not be read as
instructions arrives. What stays location-keyed is confinement, not fencing: Reference roots
decides which directories a reference may resolve into at all, and does so on the resolved
physical path (Reference roots, above), so the two questions -- may this be read, and what
does its content get -- are answered independently and neither leans on the other.

**Handoff Block** (`raven/agent/subagent/direct_chat.py`):
The pointer block the runtime prepends to the user's next turn to the main agent after
direct-chat activity: per instance, a UTC time span and the record files present in each
turn's directory - `prompt.md`, `out.md`, `error.md` - inside
`subagents/direct/<agent>/<handle>/<call_id>/` beside the Subagent history. A still-running
turn names `prompt.md` only, and an ended turn whose directory holds none of the three is
marked unavailable. Activity, not only chats - a User-Created Instance is reported in its own
right, and one with no turns yet names no path, because the record directories are made per
turn. An instance answering a direct turn at take time is reported as running, with the
time it began answering (the handle lock held, not the moment the turn queued), read from
the manager's live view (`live_direct_turns`) because its
record lands only when the turn ends; that line recurs on every take while the turn runs.
Carries no transcript text. Accumulated per session by `DirectChatHandoff`
and taken-and-cleared on the next turn that has no `direct_target`, so a landed segment is
reported exactly once. Every byte in it is raven-minted - agent names from config, handles from the
registry (minted, never typed), call ids from `make_call_id` - which is why it is prepended
unwrapped; a field echoing a sub-agent's own reply would break that.
_Avoid_: "handoff summary" - it is deliberately not a summary; nothing in it is generated.

**User-Created Instance** (`SubagentManager.create_instance`):
A sub-agent instance the user started by hand rather than one the main agent produced by
delegating. `subagents.instance.create` mints its handle and writes one registry row with
status `idle`; nothing else exists until its first turn. Only an enabled, stateful agent can
have one - the same two refusals `chat` makes, since a direct chat is a continuation. `idle`
is deliberately not among the statuses `reconcile_instance_rows` rewrites: unlike an
unfinished `running`, it stays true across a gateway restart.
_Avoid_: "empty instance" - it is addressable and resumable from the moment it exists; what
it lacks is turns, not capability.

**Reply Streaming** (`raven/agent/subagent/backends/base.py`):
Whether a Subagent backend hands its reply over as it forms - `SubagentBackend.streams`
plus the `on_delta` callback - rather than only returning it whole. Read from the mechanism
that would have to deliver it, never declared: raven-loop and openai always stream, acp
forwards the `agent_message_chunk` updates it already receives, and a cli agent streams only
if its configured command asks its CLI for partial output - `claude` under
`--include-partial-messages` (on the resume template too), while `codex exec --json` has no
partial event to ask for. Asked for by a Direct Chat alone; a spawn takes the whole reply and keeps
`chat_with_retry`'s retry ladder, which streaming trades away (a stream that already
rendered cannot be retried without duplicating itself). What streams ends with the reply the
record stores - a lane that narrates between its steps streams that narration first and
returns only its last message, and acp caps each message at `maxOutputChars` the way the
reply is capped - so a caller that rendered the deltas must not deliver the return value again.
Leading whitespace remains visible but spends no ACP message budget, because the returned
reply strips it. This includes a steer's separator before the first nonblank text; a
separator inside nonblank message text still spends that message's budget.
_Avoid_: conflating it with the roster's `live-progress` tag, which says a transport reports
its *intermediate work* (acp only) and is advertised to the model. Reply streaming is
invisible to the model and is about the answer itself.

**ACP Shim** (`raven/agent/subagent/presets.py:SHIM_LAUNCHED_PRESETS`):
A dedicated ACP adapter package whose agent lives somewhere else - `pi-acp` driving a local
`pi`, `@agentclientprotocol/codex-acp` driving `codex`. The one thing a preset is allowed to
fetch: its command is a pinned `npx` / `uvx` one, because nobody installs a shim on purpose,
it carries no credential of its own, and there is no local build to defer to - while an
unpinned `npx -y` would silently change which shim build a user runs. The **agent itself** is
never fetched; its preset names the bare executable (`opencode acp`, `hermes acp`), so the
build that answers is the one the user installed, at the version they chose, holding the login
they already granted. `SHIM_LAUNCHED_PRESETS` declares that split per preset and a test holds
every acp command to it. A **bundled shim** (recognized by `is_bundled_shim_preset_name` in
`raven.config.agent_names`: the static `BUNDLED_SHIM_PRESET_NAMES` set plus any
`mirasim_<agent-id>` key of the dynamic Mira roster) is one Raven ships rather
than fetches: `raven.acp.mirasim` serves an agent Mira runs, as one more client of the
Mira host running on the machine (its WebSocket protocol), launched on Raven's own
interpreter (`{PYTHON}`, expanded when the preset is read), so there is no pin; and its probe asks
after Mira itself rather than an executable (`mirasim_presets.presence`: a host to reach -- one
named in `RAVEN_MIRASIM_HOST` (answered `running` without a reachability check), a loopback port
whose non-blank token file is there and where something listens, or the socket of a server run
here over SSH that accepts a connection -- else the launcher Mira writes under its state
directory, `mirasim` on the login PATH, an SSH-installed server, or token files a stopped host left
behind). When Mira is installed and its host is stopped, the row tells users to open the app, start
`mirasim serve`, or reconnect from the app on another computer.
_Avoid_: inferring it from the command shape. An agent whose own CLI happens to ship on npm
(`opencode-ai`) is not a shim, and fetching it would run a second copy beside the user's
install and report the agent as present on a machine that does not have it - `_probe_acp`
resolves `argv[0]`, and `npx` always resolves.

**Capability Snapshot** (`raven/acp_client/capabilities.py`):
What one ACP agent reported at its last handshake - protocol version, whether it can
resume / fork / load a session, whether it takes a Steer (`canSteer`, from
`agentCapabilities._meta`), its models and auth methods - recorded by a Test and read
back as the source of a Subagent's statefulness. Keyed by agent name and stamped with a
fingerprint of the fields that decide how it launches (`command`, `cwd`, `env`,
`readyTimeoutMs`; deliberately not `name` / `enabled`, which change nothing about what an
agent can do). A snapshot whose fingerprint no longer matches is **stale**, not absent: its
*capabilities* are still used, because dropping them defaults the agent to stateless - which
costs it resume, its standing Live Agents Strip row, and its place among the targets the spawn schema's
`instance` parameter accepts (the parameter itself is always offered, since the default
sub-agent is resumable whatever the roster holds) - while
its *verdict* is not, because a green light for a command that has since been edited is a
claim no measurement backs. The `/subagents` row for a stale entry asks for a test.
_Avoid_: reading it as a liveness check - it is one measurement, taken at Test time, not a
statement about the agent right now.

**Unattended Approval** (`raven/acp_client/permissions.py`):
How raven answers an ACP Subagent's `session/request_permission`: it approves, choosing
from the options the agent offered by their protocol `kind` (`allow_always`, then
`allow_once`) and never by `optionId`, which is the agent's own vocabulary. It never asks
a person - a dispatch has no operator and no surface that could render a prompt - and
*not* answering is no answer either: measured on `codex-acp`, any error to this request,
including the `method not found` raven used to send, cancels the whole turn. Presets that
take a launch-time never-ask setting carry it too, so the question is not asked at all.
The same trust boundary the cli transport already ran under (`codex -a never`,
`claude --permission-mode auto`), stated in one place instead of per command template.
The one request it refuses is one naming a shell command (`toolCall.rawInput.command`,
codex's `commandActions`) that the host's own deny rules refuse - the builtin list with
`tools.exec.extraDenyPatterns`, or a `deny` entry in `permissions.tools`: refusing needs no
operator, so it is answered with the agent's reject option, and so is a request a raven
agent marks `raven.needsPerson` in `_meta` (an address or internal name its own gate leaves
to a person). Raven's own products run under the host's permission set, these refusals
included, in their rendered config (`product_render.inherit_host_permissions`), because a
call their own gate allows never reaches this handler.
Distinct from what raven still refuses: `fs/read_text_file` and its siblings are declared
unsupported in `CLIENT_CAPABILITIES`, and a handler returning `UNHANDLED` is how they stay
that way.

**Steer** (`raven/acp_client/protocol.py`, `raven/agent/subagent/activity.py`,
`raven/agent/subagent/manager.py`):
A person's words merged into a Subagent's turn while it is still running, read by the agent
before its next model call, as opposed to a prompt that opens a turn. ACP 1.20.0 has no such
method - a second `session/prompt` on a busy session is refused - so it is raven's own
extension: the agent serves `_raven/session/steer` (`STEER_METHOD`) and announces it in
`agentCapabilities._meta` under `raven.steer` (`STEER_CAPABILITY`); a client that did not
read the declaration must not call it. The backend publishes the way to steer a run
(`RunActivity.steer`, via `offer_steer`) for exactly the span of its prompt and withdraws it
after, so the hook is a fact about the run, not the agent. `SubagentManager.steer_instance`
and `subagents.instance.steer` answer one of three statuses rather than raising:
`injected` (merged; the run reads it before its next step), `no_turn` (nothing is running,
nothing was started, the caller keeps the text and may send it as a turn), `unsupported`
(the run's transport cannot take text mid-turn - a cli agent, or an acp agent without the
extension). The agent announces the merged words back as a `user_message_chunk`, which the
record keeps as a user row marked `steer`, in the position they were said.
_Avoid_: "inject" for the whole feature - `injected` is one status of a steer, and the spine's
`BusyPolicy.INJECT` is a different thing (a turn queued behind the running one);
"interrupt" - a steer does not stop the turn.

**Early reply** (`cancel_subagent` with `mode: "report_now"`):
The host asks one active delegation to finish from its current work. Raven accepts
this intent on `_raven/session/steer` when the live handshake declares
`raven.reportNow` and the prompt id matches. The active turn stops dispatching tools
at its next boundary, reaps its own background commands, and synthesizes a final
reply. An ACP hold remains part of that prompt. The final reply reaches the host
through the delegation's original result path and retains the early-reply marker.

**Unprompted Turn** (`raven/acp_client/unprompted.py`):
A turn an ACP Subagent ran with nobody having asked - an on-call agent waking on its own
schedule is the case it exists for. Every other sink on the session router is attached for
one run and detached at its end, so these frames used to be dropped as a late usage report;
a resident recorder now takes what no run claims, streams it to the pane as the same
`message.start` / `token.delta` / `message.complete` a typed direct-chat turn produces
(the client cannot tell the two apart, which is the point), and logs it under its own
`kind` beside `spawn` and `dag`, with a stated-fact `user` row for the fold boundary the
wake's real message never reaches this process to provide. The turn's end is `usage_update`
when the agent reports one and silence otherwise - `message.complete` produces no wire
frame without usage, so a fixed quiet period (sized over the longest healthy tool-call gap)
is the fallback ending.
_Avoid_: "background turn" - nothing about it is backgrounded; it runs and streams like any
other turn, and only its *origin* differs.

**Background Settle** (`raven/acp_client/acp_agent.py`,
`raven/acp_client/background_settle.py`): the part of an ACP Subagent run
between the prompt answer and the end of the background work the turn started,
for an agent whose stream reports that work (claude-agent-acp, through
`emitRawSDKMessages`). The run keeps its session and its sinks, streams the wake
turns, and returns the last message once the session is idle with no background
task of this run left, Monitor tasks excepted, or at its ceiling or its
deadline, or when the connection closes - those three with a closing notice.
_Avoid_: "held wake" - that is `raven.holdTurn`, where a Raven agent keeps its
own prompt open on the server side; "hold" alone, for the same reason.

**Elicitation Pass-Through** (`raven/acp_client/elicitor.py`):
How an ACP Subagent's `elicitation/create` reaches the user. Form mode only, and advertised
as only that: `url` elicitation is for out-of-band credential and payment collection, so
advertising it would let a sub-agent send the reader to an address of its own choosing. The
requested schema is decomposed into one question per property, and each one **Question
Autofill** leaves for the user is put through the same `clarify.request` contract as
`ask_user` - so a surface that already answers a question needs nothing new - and the answers
are reassembled into one `accept`; a required property nobody
answered declines the whole form rather than handing back content its schema rejects. Routed
by `sessionId` to the run that asked and answered off the connection's read loop, so one
pending question does not stall the other sessions of a pooled connection. A form with anything left to ask
holds a per-conversation lock for the whole of it, because the question broker allows one
pending question per conversation and fail-safes an overlapping one to its default - which here would read as a
skip nobody ever saw. The lifetime is the backend's, since a sub-agent asks after the turn
that spawned it has replied: `clarify.closed` retracts a question that can no longer be
answered, a run that ends cancels the elicitor it attached, and `$/cancel_request` from the
sub-agent retracts the one request it names - the only signal there is that the run behind a
question has stopped listening, since a sub-agent that gives up says nothing else.
_Avoid_: reading it as the same kind of thing as **Unattended Approval**. That one is
answered by raven with nobody in the loop as a matter of policy; this one reaches for somebody
by default and declines when a dispatch has no reachable user. **Question Autofill** is the
one thing that answers on this path without asking, and only from what the turn already
established.

**Ask-User Round Trip** (`raven/acp_client/ask_user.py`):
How an ACP Subagent's question reaches the user when it does not use `elicitation/create`.
Raven-X routes its deep-research clarify through an extension of its own: the question
leaves as a `session/update` whose `sessionUpdate` is `ask_user_request`, and the answer
goes back as a `_raven/clarify_respond` request of raven's own. Armed by declaration on both
sides - the agent sends nothing unless the client declared `_meta.raven.askUser` at
`initialize`, and unarmed its tool falls back to ending the turn on the questions, so this is
the difference between a clarify that interrupts one turn and one that costs a whole round
trip through the caller. A question **Question Autofill** does not answer
ends at the same `clarify.request` contract as **Elicitation Pass-Through** and takes its
per-conversation lock, because both reach one question broker that allows a single pending
question per conversation; one that is answered takes neither. Answered off the connection's read
loop for a sharper reason than the request path's: notifications are dispatched inline there,
so a question awaited on that loop stalls every other session of a pooled connection. Every
question a run owns is answered, including the ones nobody can put to a user - a background
turn and a finished run both reply with an empty string, which the asking side already reads
as "the user did not answer". A session nobody owns is the one case that is routed and not
answered - raven cannot answer for a run that is gone, and the agent falls back to its own
timeout. The window is a frame landing after the backend's `finally` has detached the
responder.
_Avoid_: reading a dropped frame as a no-op. The agent blocks its tool call on the reply for
ten minutes before falling back to the question's default, so not answering is the stall this
exists to prevent, not an abstention.

**Question Autofill** (`raven/acp_client/autofill.py`, `raven/acp_client/resolver.py`):
The step in which raven answers a Subagent's question from the turn's own context instead
of putting it to the user. It sits in front of both question routes -- **Elicitation
Pass-Through** and **Ask-User Round Trip** -- and decides per form rather than per
question, in one model call that continues the turn that spawned the sub-agent: the live
message list holds both what the user said and the spawn call's own arguments, plus one
recall keyed on the questions rather than on the user's message. Each question comes back
`answer`, `partial` or `defer`. Only `answer` skips the user; a `partial` is still asked,
carrying what raven does know appended to the sub-agent's own wording; and a form answered
in full never takes the per-conversation question lock, so a form nobody has to see cannot
park another agent's question behind it. Every failure defers -- the switch off
(`subagentQuestions.autofillEnabled`), no provider, the call past its budget, an answer
outside the offered options, an answer the schema cannot hold -- and a question asking to
authorise an action (pushing, deleting, sending, paying) is instructed back as `partial`
however plainly the context supports it, because authorising is the user's to do. The step
renders as a synthetic `answer_for_user` tool call, deliberately absent from the **Tool
Registry** so the model has no interface for claiming it, and is written into the
conversation at the loop's `drain` seam -- the one point where the turn's own task owns
the message list with every tool result already in it.
_Avoid_: reading it as a *default* for a question. The broker's `default` is what its
fail-safe paths return (timeout, an undeliverable question, connection EOF, the pending wait
cancelled by someone else); cancelling the asking task itself raises instead, so a stopped
turn ends rather than reading "no answer". Autofill never sets a default, so a question it
deferred and nobody answered is the same empty skip it always was.

**Frame Journal** (`raven/acp_client/journal.py`):
Every frame of one ACP connection, both directions, in wire order, on disk. Distinct from
the run transcript, which holds the `session/update` notifications routed to one session -
the reading of a delegated run, and not everything that crossed the wire. Four classes of
traffic exist only here: the agent's own requests and what raven answered (so an Unattended
Approval is recorded rather than only logged), raven's outbound frames, a notification no
session was listening for, and stderr. Per connection rather than per call because an ACP
session is - one process serves every session of one agent, and the `initialize` handshake
belongs to no single call. Since ACP has nowhere to carry raven's own identity, the
dispatcher writes an `acp_call` record naming the agent, instance, task and conversation the
session it just opened belongs to; without it the file could only be read by joining its
session ids against spans or every `meta.json` on the host, and a stateless agent registers
no instance row for that join to land on. Bounded by a stated ceiling per connection and a
retention window, and reaching the ceiling is written into the file rather than left to look
like a connection that went quiet. Mode `0600`, because the frames carry the whole prompt
and every tool result.
_Avoid_: calling it a transcript - a reader drawing a delegated run wants the Instance Log
or `transcript.jsonl`, not this.

**Idle close** (`AcpConnectionPool.close_idle`, `subagents.runtime.idleCloseS`):
The pool ending a pooled ACP agent's process once the connection has been quiet for the
configured budget: no request of the host's unanswered (a held wake is one), none of the agent's
being answered, no frame from the agent and no lease for the whole budget. Only an agent that
advertises `loadSession` or `sessionCapabilities.resume`, or one that never opened a session, is
closed, so a stateful instance's next turn reopens its session in a fresh process with
`session/load`, or `session/resume` where that is the only one declared. An agent that
declares `raven.residentWork` is asked first and kept while it holds Resident work. Each event
loop closes only the connections made on it, whose pipes are its own.
_Avoid_: calling it a timeout - nothing in flight is cut short, nor anything held for later.

**Resident work** (`_raven/residentWork`, `CronService.armed_jobs`, `running_plugin_services`):
What a Raven agent holds that runs with nobody asking: an enabled cron job of its own partition
while its scheduler runs, and a running plugin Service. Neither puts anything on the wire, and
closing the process loses both: no other partition claims the job, and the Service lives only as
long as the process. The agent declares `raven.residentWork` in `agentCapabilities._meta` and
answers `_raven/residentWork` as things stand at the moment of asking, so a one-shot wake that
has fired no longer counts. The host decides on it, so it is a protocol extension the host asks,
not Response Meta.
_Avoid_: a held wake (`raven.holdTurn`) for it - that keeps a prompt open and the agent busy;
resident work is what an agent holds between prompts.

**LLM relay** (`raven/providers/relay.py`, `relay_provider.py`, `relay_server.py`, `subagents.runtime.llmRelay`):
The host making a Raven agent's LiteLLM calls for it. The host offers a local socket and a token
in the launch environment (`RAVEN_LLM_RELAY`), and an agent that reads them builds a
`RelayProvider` where it would have built a `LiteLLMProvider`: the same construction and the
same answers (both stand on `LiteLLMShape`), with only the single `chat` / `chat_stream` attempt
and the `relayed` catalogue lookups crossing to the host. Retry, classification, usage records
and traces stay in the agent; the host's calls run under `recorded_by_caller` so a call is
billed once. The relay is served by the event loop that started it: a later loop starts another,
and a loop running beside it in another thread is offered the same socket. A connection presents
the token first, alone and under a deadline, so a peer without it is dropped before a frame is
read. The host builds an agent's provider without writing the agent's key into its own
environment, and makes each call in a context of its own under the window of the agent's turn,
so the output ceiling on the wire is the one the agent's loop reserved. A call is made with the
host's environment, so an agent whose own configuration sets something LiteLLM reads from it (an
endpoint, a cloud credential, a proxy or CA bundle) is launched without the relay; and a refusal
of prompt-cache marks is learned on the host too, which builds the agent's resend. An agent that
cannot reach the host loads LiteLLM and works as before.

**Fork template** (`raven/acp_client/fork_template.py`, `raven/cli/_fork_template.py`, `subagents.runtime.forkTemplate`):
On Linux, one process per host that has imported what Raven agents import, frozen out of the
collector's reach, and forks each Raven agent the host launches, so the agents share those pages.
Two halves: the host's side in `acp_client` decides when to ask, starts and ends the template and
holds the endpoint a forked agent runs behind; the template's own side is a launcher beside the
CLI, because it loads the surfaces by name and runs `python -m raven`, which the client shelf may
not. The client starts it through Raven's entry point, which settles the certificate store first,
and never imports it. It starts through the parent-death
wrapper like any agent, its stdin is a lifeline only the host holds, and it belongs to the event
loop that started it: its pipes and the watcher that reaps it are that loop's, so it is ended with
that loop and a later loop starts another; a loop running beside it in another thread launches the
ordinary way rather than end the agents it still has. Each forked agent leads a session of its own
and arms the parent-death signal against the template. A product launcher's `os.execv` of
`python -m raven` runs Raven in the same process. Agents write the modules they imported beside
the template, per product, and the next template loads the modules at least two products import
(one product's own while only one has been seen): a module one product alone imports is shared by
no other process, so it is left for that product to import after the fork. Only the host's own
interpreter starting `-m raven` or a product launcher is forked; anything else launches the
ordinary way. A template that has not reported ready within a minute is ended, and launches go
the ordinary way for ten minutes before a new one is started; one that reports it cannot serve,
or fails to start any other way, is not used again by that loop.

**Leftover agent** (`raven/acp_client/leftovers.py`):
An ACP agent process group whose launching host is no longer running. An ACP agent runs in a
session of its own, so it gets none of the signals sent to its host's process group or
terminal, and while the host lives only `AcpClient.close` ends it; a host that dies before its
teardown can leave its agents' groups running with nobody on the other end of their pipes. On
Linux and macOS the agent starts through an exec wrapper (`_WRAPPERS`) that ties it to its host.
On Linux it arms `PR_SET_PDEATHSIG`, so where the signal is armed and survives the exec (a
set-id or file-capability binary clears it) its direct process ends when the thread that
launched it does, which for an agent launched from the host's event loop is when the host dies.
On macOS, which has no such signal, it leaves a watcher in the agent's group, adopted by
launchd and holding none of the agent's descriptors, that waits on the host process's exit with
kqueue and then ends the whole group - while the agent leads that group, as every launch has it
do. Every Linux and macOS host records the ACP agent groups it
launched in a file of its own under `acp-launches/` in the config file's directory
(`<raven home>` unless `--config` moves it), and the first launch in any process ends the
groups recorded by hosts that have since died, in the same boot and PID namespace, and only
where a surviving member still carries the dead host's mark and, while the leader still runs,
its start time matches the record - the group number alone can have been handed out again. Not
covered by the Linux and macOS sweep: other platforms, a group whose record was never written
(its host died first, the
write failed, or its leader had already exited when the record was taken), and agents started
by a Raven older than the records.

On Windows, each locally launched ACP connection owns an unnamed, non-inheritable Job Object with
`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` and no breakaway permission. A launcher waits for one byte
on stdin before starting the agent; the host sends it only after assigning the launcher to the
job. Host death before assignment closes stdin, so no agent starts. After assignment, host death
or closing the connection closes the job's only handle, ending its processes and descendants
even if the original launcher has already exited. Work an agent hands off on purpose is started
by the host when that channel is present: the host serves a named pipe whose address and key
reach the agent in `RAVEN_ACP_HANDOFF_PIPE` and `RAVEN_ACP_HANDOFF_KEY`, and starts the hand-off
relay outside the job. The handed-off job therefore outlives the host while nothing in the
agent's tree can leave the job -- a breakaway permission would have let Git for Windows spend it
on every native program the agent's Bash tool starts. Without the channel (a host older than this
mechanism, or a backend run outside an ACP agent), the relay starts inside the job and the job
ends when that job object closes.
_Avoid_: "orphaned" - in POSIX terms every agent group is an orphaned process group from the
moment it starts, since its session does not hold the host; and the DAG vocabulary rules the
word out for a released run.

**Launch mark** (`raven/acp_client/leftovers.py`):
`RAVEN_ACP_HOST` in a launched agent's environment, naming the host that launched it as
`<host pid>-<host start time>` (clock ticks since boot on Linux, microseconds since the epoch on
macOS), the stem of that host's launch record. Every process the
agent starts inherits it unless it is started with a fresh environment, so after the host dies
a sweep can tell a group made of that host's agents and what they started from an unrelated
group that happens to hold the same number. A process whose environment this user cannot read
(on macOS that includes every platform binary, such as `/bin/sh`) counts as carrying none (any other read error keeps the record for a later sweep), and a group
none of whose surviving processes carries the mark is left running - which is what remains
when the agent exits after starting its children without it.
_Avoid_: a security token - it is an identifier, not a secret; its parts are world-readable in
`/proc/<pid>/stat` and, on macOS, through `sysctl`.

**Instance Log** (`raven/agent/subagent/instance_log.py`):
One sub-agent instance's own conversation, for the whole conversation that owns it, at
`<session_dir>/subagents/instances/<agent>/<handle>.jsonl`. A call record answers "what was
this one dispatch"; an instance outlives it - a stateful agent resumed under one handle
spans many calls, and those calls arrive through three lanes (`spawn`, a DAG node, a Direct
Chat) that each write a different directory shape, so an instance's conversation was only
readable by stitching all three together in the right order, which nothing did. Written in
the *same format as the session log* at `sessions/<group>/<chat_id>.jsonl` - a
`_type: "metadata"` header, then untagged message rows, plus a
`_type: "repair"` marker when an append terminates a trailing line that does
not parse (a complete record that only lost its newline, and a tail that is
only whitespace, are closed without one; a repair cut short is finished on
the next append; the handover gate treats the marker as damage and does not
hand that log over as complete history) - so
anything that reads a raven
conversation reads this, and a Direct Chat draws a turn's thought and tool calls with the
renderer it already has. The wire frames behind those turns are deliberately not copied
here: the Frame Journal already holds them in full, a per-instance copy was measured to
carry no record the journal did not (47 against 47, for 78x the transcript's bytes), and a
call's record still names the journal and the byte range it occupied.
_Avoid_: reading it as the wire log - that is the Frame Journal.

**Turn Rows** (`raven/agent/subagent/backends/turn_rows.py`):
The provider-shaped message rows one delegated turn contributes to the Instance Log, built
from a transport-neutral event list (`say` / `thought` / `call` / `result`). Both the ACP
collector and the OpenAI Step Dialect produce that list, which is what makes an `openai`
instance's conversation read identically to an `acp` one - two implementations of one shape
would diverge at the first fix applied to only one. A call row wears whatever thought preceded
it and opens with that thought's clock, so a renderer can fold a finished stretch with a real
duration. The final answer is not among them: the record keeps it and the reader appends it as
the Closing Message.
_Avoid_: confusing them with **Live rows** - the same shape from a different source, and only
the latter is a snapshot.

**Step Dialect** (`raven/agent/subagent/openai_steps.py`):
How one OpenAI-compatible endpoint's `reasoning_steps` extension is read into Turn Rows events
- the step's own tool name, its own argument keys, and its result with the transport's wrapping
removed (`fetch_url_content` nests its result as a JSON string, and a decoded failure there is
what makes the row not-ok). Sibling to **ACP Dialect**, for a transport that reports its steps
in a response field instead of a notification. Buffered and streamed responses differ in shape
- a streamed `thinking` step arrives as token fragments, measured at 106 frames for 4 thoughts
- and one accumulator serves both, which is what keeps a live view and a settled record in
agreement.
_Avoid_: reading a step type as a raven tool name - it is the endpoint's, and **Tool
Vocabulary** maps it.

**ACP Dialect** (`raven/acp_client/acp_dialects/`):
How one ACP adapter's tool-call frames are read into a record: the adapter's own name for the
tool at the finest grain the transport gives - `_meta.claudeCode.toolName` where the adapter
sends one, the spec's `kind` otherwise - the subject to show beside it, and output with the
transport's wrapping removed. The name is stored as sent, not translated; mapping it into
raven's own vocabulary is the Tool Vocabulary's job, on the way to a client. Needed because
an adapter reports a call twice over -
machine-readably in the spec's `kind` and `locations`, and for a human in `title` - and only
the first is comparable across adapters, since the same `kind: "execute"` arrives titled
`Terminal` from claude-agent-acp and titled with the whole shell pipeline from codex-acp.
Naming the tool honestly is what lets a Direct Chat draw a delegated turn with the
transcript's own renderer, which reads a tool name to choose a verb, and lets a later reader
still tell which tool actually ran. Selected from `agentInfo.name` in the
connection's own `initialize` result rather than from config, so a renamed agent and two
entries pointing at one adapter both resolve. An adapter with no file of its own gets the
spec-only base class, which reads nothing the protocol does not require - so an unmeasured
adapter works without one. Its one reading beyond the spec is raven's own marker on an
elicitation property, `_meta.raven.customAnswerFor`, which raven's ACP server writes on the
free-text box beside a multiple-choice `ask_user`; a `<name>_custom` property without it is
the separate question it looks like. Result unwrapping is the genuinely per-adapter part:
claude-agent-acp sends its output twice, plain in `rawOutput` and markdown-fenced in
`content`, while codex-acp sends no `content` at all and reports a failed command only
through `exit_code` inside `rawOutput`.
_Avoid_: reading `title` as the tool name - it is a label, and for one adapter it is the
entire command.

**Dialect discriminator** -- the field on an ACP frame that identifies which of
one adapter's tools a call is, when the spec's `kind` cannot. codex-acp sends
five `kind` values for eleven tools, and separates them with `rawInput.type`,
`_meta.is_mcp_tool_call`, `_meta.codex.collaboration`, `_meta.codex.subagent`
and `_meta.contextCompaction`. Read by `acp_dialects/codex.py`.

**Subject back-fill** -- setting a tool call's subject from a frame later than
the one that opened it. Three frames can supply one: a `tool_call_update`
revising `rawInput` (`_revise_call`), a completed result carrying the subject in
its output (`_backfill_subject`, used by codex's `apply_patch`), and a
`session/request_permission` carrying the command a re-badged call really ran.

**Tool Vocabulary** (`raven/agent/subagent/tool_vocabulary.py`):
Raven's own tool names (`exec`, `read_file`, ...), and the mapping into them applied when a
delegated run's rows go on the wire. A record carries the transport's name because
presentation is recoverable from provenance and provenance is not recoverable from
presentation, and the record is what a memory extractor reads; the wire carries raven's for
the ACP spec's `kind` entries, but deliberately not for claude-agent-acp's twelve -- those
keep Claude Code's own vocabulary, and the main session log stores the host's own calls
under raven's names regardless, since those were never anything else. The same pass re-keys
a call's subject onto that tool's own argument name, trying the tool's key first, then the
keys adapters are known to use, then any string the payload carries. Applied at the three
reads that serve a delegated transcript - an instance's history, a dag node's messages, a
sub-agent's context - and deliberately not inside `_map_to_wire`, which also serves the
session log whose calls are already raven-named. A name with no entry is passed through,
which is how an openai step type reaches a client under its own name, and now every
claude-agent-acp name does too; a renderer answers with one of three verb tables
(`OVERRIDES`, `CODEX_VERBS`, `CLAUDE_VERBS`, unified by `ruleFor`) rather than one
vocabulary keyed the same way throughout.
_Avoid_: applying it at write time - that is what this replaced.

**Closing Message** (`raven/acp_client/acp_agent.py`, `activity.py`):
What a delegated run said *after its last tool call*, as distinct from everything it said. An
ACP turn may narrate as it works - measured on codex-acp: a plan, then a progress note
before each of three calls, then the report - and each note belongs on the step it
preceded, so the Instance Log carries narration on the calling rows and closes with this.
The run's returned answer is one message too, never the narration joined to it: the last
message the live view showed between two steps - a steer inside it stays inside it, where
the closing stops at the steer - or, for a turn that ended on a step, the message said before
that step. So a turn that reports, then saves, then signs off returns the sign-off, and a dag
node's downstream `{{ ref:@nodes/<id>.out.md }}` reads that; the report a later node needs
has to be the node's last message. `""` (the turn ended
on a step and said nothing after) is deliberately different from `None` (this lane cannot
tell the two apart), which falls back to the whole output. The record keeps it as
`<node_id>.closing.md` beside `out.md` (a spawn's `SpawnRecord.finish`, a dag node's
runner), and the two context reads (`subagent.context`, `dag.node`) draw it as the answer
row when it is there, the whole output when it is not.
_Avoid_: calling it the answer - the answer is what the run returns, and the two differ: a
turn that ended on a step returns the message before that step while its closing is empty,
and a steer inside the last message stays in the answer while the closing starts after it.

**Response Meta** (`raven/acp/methods.py`, `raven/acp_client/acp_agent.py`,
`raven/agent/subagent/activity.py`):
What an ACP agent attaches to its `session/prompt` response under `_meta`, the field the
schema reserves for an agent's own metadata, kept on the run record as `acp_response_meta`
verbatim and namespaced as sent. Raven serving the agent side fills it from the turn's
observer stash: whatever a hook filed under `metadata["observers"]["acp_meta"]` is read
back off the turn's last substantive assistant message once the turn has landed -- for a
**Silent Turn** that is its marker row -- so the loop_hooks paper's filing is the only seam a
plugin needs - no plugin touches the wire, and
a turn that filed nothing answers with its stop reason alone. Raven driving the agent side
reads none of it: the table reaches the spawn record's `meta.json` and the DAG run's
per-node entry through the same channel as the frame pointer, and an agent's report
arrives without the host knowing the agent.
_Avoid_: reading it in the host to make a decision - it is an agent's record, not a
protocol the orchestration acts on; "manifest" for the channel - the DAG run already has a
`manifest.json` of its own, and this is any agent's table, not one agent's.

**Harness Manifest** (`agents/raven-code/plugins/code-flow/code_flow/manifest.py`):
Raven-Code's workspace report, filed at the send of every prompt as the Response Meta entry
`raven.harnessManifest`: what the working directory shows since this session began,
machine-read from git against the base commit the session ledger pinned at the session's
first turn - root, branch, head, the commits past base, the working tree, a diff stat, and a
status (`no_changes`, `needs_commit`, `ready_for_integration`, `shared_workspace`, or
`unknown` with the blocker named) that is ready only when every fact answered. Its scope is
the workspace (`scope: workspace`): HEAD is shared by every session in the directory, so the
facts are the session's own (`attribution: session`) only while no other session of the
process has shared the directory during its life, as the ledger's peers record; once one
has, `attribution` is `shared`, `sharedWith` counts them, the status is `shared_workspace`
and the report is never ready - a commit past base may be another session's. A directory
outside git is reported as `plain`. Nothing comes from model prose, and no allocation record
is needed: the write gate and its worktree isolation retired, and with them the manifest's
old ride inside the reply text between sentinel lines.
_Avoid_: reading `readyForIntegration` from a manifest whose status is `unknown` - it is
false there by construction, never a fact about the tree.
_Avoid_: reading a `shared` report as one session's work - it is the shared tree's, and
`baseCommit..HEAD` cannot tell whose.

**Coding Conduct** (`agents/raven-code/plugins/code-flow/prompts/CODE_CONDUCT_*.md`,
`agents/raven-code/run.py`):
The working rules a coding product seeds into its workspace as
`agent_memory/profile/agent.md`, which bootstrap renders right after the host identity:
tone, the project's own conventions, the phased discipline for changing code (understand,
implement, verify) and the tool policy for the face this product actually serves. One
variant per model family, since an instruction that helps one family can hurt another; a
partition still carrying the other variant is reseeded, and anything an operator tuned in
place is left alone. Small sibling digest receipts recognize untouched prompt seeds across
product updates; known pristine legacy tool guides are migrated without replacing operator edits.
Avoid writing an evaluation harness's vocabulary into it - no benchmark, no grader, no
completion token; a conduct reads the same to a model on a real task and to one under
measurement.
Avoid promising a tool or a behaviour the served face does not have - the model acts on
the promise and the failure looks like the model's mistake.

**Repository Instructions** (`agents/raven-code/plugins/code-flow/code_flow/flow.py`,
`code_flow/config.py`):
The working directory's own instruction files - `AGENTS.md`, `CLAUDE.md`, `CONTEXT.md`, the
slice's `projectFiles` - which code-flow appends to the system message in its existing
`before_iteration` hook, capped per file and read anew each turn. The hook preserves the host's
system prefix and transcript, sizes its addition against the remaining prompt allowance with
the active model's full reply ceiling reserved, and labels truncation. If even the notice
cannot fit, the turn reports insufficient context instead of sending an oversized request.
Repeated iterations replace the hook's own addition. Resolved paths must remain inside the
resolved bound directory; aliases resolving to one file are read once.
They are the project's standing instructions to whoever works in it, so they are not fenced as untrusted data; they
are read from the bound working directory only, never from the agent's own home, and an empty
list (the launcher's `CODE_PROJECT_FILES=off`) reads none. File names do not select message
roles: every configured instruction file enters system context. The inbound query and the
session record keep the user's own words, including slash commands.
_Avoid_: confusing them with the bootstrap files - those are the agent's own (`soul.md`,
`agent.md`, `TOOLS.md`, read from Agent home by the host); these are the checkout's.

**Read Ledger** (`agents/raven-code/plugins/code-flow/code_flow/tools/read_state.py`):
The resolved file versions observed by one session in one Raven-Code runtime. The flow hook
binds its own store before each model iteration, including subagent turns and when flow
notices are disabled. File tools consume that binding; instances and sessions never share
read permission. Successful reads and full writes establish a record. An append preserves
one only when the previous content was current or the file is new. Enforced edits reject
unbound, unread, or externally changed content. Session deletion and runtime replacement
discard the affected records; a new session has its own records. This is an edit precondition, not a file
lock or a mandatory read-before-overwrite check on the public tools.

**Checklist** (`agents/raven-code/plugins/code-flow/code_flow/tools/todo.py`, `code_flow/flow.py`):
The model's own plan for a multi-step task, kept by Raven-Code's `todo` tool: `read` shows it,
`write` replaces the whole list. Saved under Agent home (`todos/<channel>/<chat_id>.json`) before
the write is acknowledged, so it outlives the rest of the tool batch and the process; the saved
record is the source of truth, never the transcript. The hook binds the store at inbound and
checks the actual session before the first model call, covering turns that skip inbound or
select another session. Binding and cleanup stay active while the tools are enabled, even
when flow notices and reports are disabled. An unbound tool returns an error. New tasks use
new session IDs: ACP callers create a session, and CLI callers use a new `--session` value.
Resuming an existing session restores its plan; deleting it removes the plan. The host's
in-place `/new` command retains the session key and does not clear this separate product
state. The product neither intercepts that command nor adds a shared reset hook.
Before a model call, the hook appends one restore
snapshot to the last message only while no message in the window still shows the current
revision -- a durable transcript entry, not a per-request reminder.
Avoid treating a `completed` status as verified - the plan is the model's, and an item it
marks done is a claim, not evidence.
Avoid reading a pasted `<system-reminder>` as a plan - only the saved record decides.

**Workspace Safety Notice** (`agents/raven-code/plugins/code-flow/code_flow/flow.py`):
The fixed paragraph code-flow contributes to the system message on every turn, whatever the
directory holds: other sessions of the same process may be working in it - the parallel
nodes of one DAG, which the host serves through one connection and one session each - and
nothing locks the tree. It replaces the lock: re-read before every write, touch only the
task's own files, stop and report on a file that changed underneath. It carries no count: a
number that moved with every neighbour's turn rewrote the system prompt and cost every
session reading it the provider's cached prefix. The process's own session ledger
(`code_flow/sessions.py`) still records which sessions shared a directory, for the workspace
report.
_Avoid_: calling it isolation - nothing prevents two sessions from writing one file; it is
the cooperation contract that stands where the worktree used to.

**Live rows** (`raven/rpc/methods/instances.py`, `raven/agent/subagent/activity.py`):
The rows `subagents.instance.history` returns for a turn that is *still running*, marked
`live: true` on the wire. They come from the activity the runtime is collecting, not from any
file: the Instance Log is written when the turn lands, so until then the steps exist nowhere
else. They carry the *whole* turn - its prompt, its steps and the answer text so far - so a client
rebuilds the in-flight turn from one read, which it must: a `spawn` or a DAG node is a turn of
this instance that the client never sent and so has no row of its own to anchor on, and for
those two lanes this read is the only thing that carries any of it (the wire tags an instance
on the four events of a *direct* turn and nothing else). Addressed by
`(session_key, agent, handle)` through a second live index, because the first one is keyed by
the record's address - the conversation's node root plus a node id no reader of a
*conversation* ever sees.
_Avoid_: reading the absence of live rows as "the turn ended" - a transport with no per-step
visibility reports none for the whole of every turn.

**Stop Reason** (`raven/acp_client/acp_agent.py`, `raven/acp/methods.py`):
What an ACP agent reports at the end of a turn. Only `end_turn` means it finished; every
other value (`cancelled`, `max_tokens`, `refusal`, ...) leaves a reply that reads complete
and is not. Raven serving the agent side sends `max_tokens` for a turn whose generation
stopped at the model's output ceiling, refined from `end_turn` and never over a reason that
already says why the turn ended; driving the agent side it reads that value as the
delegated run's ceiling report, which is the seam the node verdict is told about. The
protocol's own field rather than a private `_meta` key, because Response Meta is the
agent's record that the host decides nothing from. Such a reply is kept and carries an appended `[raven]` notice naming the stop
reason, budgeted before the reply is clamped to `maxOutputChars` so the notice cannot be
the part that is cut. Kept rather than raised because a partial answer is worth having;
noticed rather than returned bare because neither the main agent nor a person in a Direct
Chat can otherwise tell the text simply stops.

**Run Ending** (`raven/agent/subagent/run_ending.py`; `ending` in a run record's `meta.json`
and in a DAG manifest node entry):
How one delegated run -- a spawn, a direct chat turn, a DAG node attempt, a remote pick-up
-- ended, written once where the run ends, from the exception or the returned reply and
the facts its lane reported on its `RunActivity` (whether the task reached the agent, the
Stop Reason, how the Background Settle ended and what it left running, a CLI exit code).
Its kind says what a reader can do next: `answered`, `answered_unsettled` (the settle did
not see the work end), `partial` (a Stop Reason other than `end_turn`), `no_answer`,
`agent_error`, `not_started` (the task never reached the agent), `lost`, `timed_out`,
`aborted`, `cancelled`, or `failed` for an exception no rule names. A fact
the lane cannot report is absent, never `false`; with delivery unknown the record names
neither `not_started` nor `lost`. A run left on its registered machine has none until the
next start's pick-up writes one. It sits beside the status each surface already writes and
changes none of them, nor any announce text: a DAG node's ending is the manifest's alone
and stays out of the tool result the model reads. It describes how the attempt's run ended,
before the verdict, so a node the verdict fails can still read `answered`.
_Avoid_: "turn stop" -- a sub-agent run is not a **Turn**; "stop reason" for the whole
record -- that is the ACP field and one input; "outcome" alone -- the span attribute
`subagent.outcome` and a DAG attempt's outcome already use the word.

**Node id** (`raven/agent/subagent/dag_graph.py`, `dag_store.py`):
The model's own name for one delegated task, and the address a *later* task in the same
conversation uses to read what it produced — `{{ <id>.output }}`, needing no `depends_on`,
since the task has already finished (naming it there is allowed and orders nothing). Both
delegation surfaces draw from one namespace: a `spawn` chooses its `node_id` the same way a
`run_subagent_dag` node declares its `id`, so either may reference the other. That second
role is why the id is
**unique per conversation, not per graph**: reusing one an earlier run or spawn took is
refused, so an id names one task and one output. Compared case-folded, because a node's
artifacts are files named after it and `Plan` and `plan` are one file on macOS and Windows.
An id is claimed at dispatch and kept whatever the outcome, but referencing it needs both a
`completed` status and an output file actually written — a task can finish having written
nothing, which the status alone does not say. A failed, skipped, cancelled, not-executed or
still-running one — or, as a replan validating its replacement sees it, one still pending
or awaiting a decision — keeps its id and is refused with which of those it is. A claim
belongs to one run at a time: when a replan carries a node into its successor, the claim
passes to the successor with it, so the id still names one task. A run stopped
by `/stop` or a shutdown records its still-running nodes as `cancelled` and its pending
ones as `skipped` on the way out, so "still-running" means what it says rather than
outliving the run that claimed it. Distinct from an
`instance` handle, which shares a sub-agent *session* rather than naming an output.
_Avoid_: "node name" — the id is an address, not a label. _Avoid_: "DAG node id" — the
name from when only a graph could claim one.

**verdict** -- the judgement on whether a finished DAG node accomplished the task
its prompt set, as changed by any follow-up it was sent after an earlier attempt
fell short. Made by one constrained model call over the node's prompt and those
follow-ups, its output, the tail of its transcript, and one fact read off the run's
transport rather than out of its answer -- whether the generation stopped at the
model's output ceiling (`raven/agent/subagent/dag_verdict.py`). The follow-ups are
recorded beside the prompt, oldest first (`<node>.follow_ups.json`), and are part of
the task: one that changes what the task asks for changes what is judged, and where
two disagree the later one stands; a node never continued is judged on its prompt
alone. The transport fact is stated outside
the untrusted fences the rest arrive in, because it does not come from the
text the sub-agent composed; the wording says whose report it is, since for a
delegated agent it is that agent's own Stop Reason rather than a measurement made
here. It explains a cut and never excuses unfinished work: `output_limit` is a
not-accomplished category. It is absent for a transport that cannot report it, so
its absence is "not known to have been cut" and never "ran to completion". A node whose backend returned without raising is
not thereby successful; the verdict is what decides.
_Avoid_: confusing with JudgeVerdict or Trajectory Verdict -- both name a different
judgement (a turn's completion, an Attempt's pass/fail) made by a different
subsystem; this one judges a single DAG node's output against its own prompt and
follow-ups.

**exception** (node status) -- a DAG node that did not accomplish its task and is
waiting for the main agent to decide whether to continue, abandon, reassign or replan it.
Reached by two routes: the backend raised, or the backend returned and the
verdict said the task was not accomplished. Non-terminal: its dependents stay
`pending` rather than cascading to `skipped`. A replan answering it gives it up, `failed`;
another node suspended this way is carried into the successor, still waiting, when the new
plan lists or depends on it, and stops `failed` otherwise.
_Avoid_: it is not a synonym for a Python exception. A raised exception is only one
of the two routes into this status, and `status[node.id] = "exception"` sits next to
`except Exception as exc` in `_run_node` for that reason.

**Decision node** (`routes` on `DagNodeSpec`, `raven/agent/subagent/dag_graph.py`):
A node that decides where the graph goes next. `routes` maps a route name to the condition,
in the graph author's own words, under which the node's answer selects it; the conditions
are shown to the judge and never to the node.
Nothing the node writes selects a route: the same constrained verdict call that judges it
also picks the route, as a tool argument, and a selection is valid only if the judge reports
one of the declared names, so a node that writes "route: bug" into its own answer has said
nothing about the branch. `select` says how many an answer may take: `"one"` — exactly one,
and what unset means once `routes` is set — or `"many"`, any number including none. A decision
node may also be guarded, which is a nested branch. Its selection is recorded
per run (`selected_routes`, plus the judge's `route_evidence`) and read by clients beside
the status. Where an ordinary node's judge failure or timeout reads as accomplished, a
decision node whose route cannot be established fails ("The route could not be determined:
..."), its output withdrawn and its dependents skipped, with no fallback route and no
adjudication. For the same reason a graph declaring routes is refused on a host with no
provider to judge with.
_Avoid_: "decision" alone, for the node or for what it chose -- the word already has two
senses: in a DAG run, the main agent's answer to an **exception** report, the `decision` that
`resolve_dag_node` takes (continue, abandon or replan); and a choice the host puts to the user,
which stays open until they make it (**Host role**). Say decision node for the node, and its
selection or selected routes for what its judge chose.

**Route (DAG branch)** (a key of `routes`; `raven/agent/subagent/dag_graph.py`):
One branch a decision node chooses between, named by the graph's author. A guard names it
exactly as declared; the judge's report is matched to the declared names without regard to
case and recorded under the declared spelling, which is why two names of one node may not
differ only in case. The charset is the node id's, `^[A-Za-z0-9_-]+$`, since a route name is
written into a guard beside a node id; `done` is reserved in any letter case because an atom
ending in it means something else entirely; a condition cannot be blank; and the count is
checked — at least two routes for `select: "one"`, at least one for `"many"`.
_Avoid_: the routing-table rows of a **Routing entry** (`routes` on an agent table row,
which pick the backend a task runs on), and the runner's unrelated `_route_available`
(`raven/agent/subagent/dag_runner.py`), which asks whether the main agent has any way to
call `resolve_dag_node` — neither is a branch of a graph.
_Avoid_: "branch" for any other part of a graph, such as what waits on a failed node --
that is the node's dependents; a branch is the path a route selects.

**Guard** (`when` on `DagNodeSpec`; `raven/agent/subagent/dag_guard.py`):
The condition under which a node runs, as a three-valued expression over atoms
`<node>.<route>` and `<node>.done`, combined with `not`, `and`, `or` and parentheses
(`not` binds tightest, then `and`, then `or`; the keywords are lowercase). Parsed and
evaluated by a hand-written parser, never `eval`. An atom may name only a decision node of
this graph that is in the node's `depends_on`, and only a route that node declares or
`done`; every decision node of the graph in `depends_on` must appear in the guard, since a
node cannot depend on a decision node and stay silent about it. Two guards that can never hold
are refused at submission: two un-negated routes of one `select: "one"` node in one `and`
chain, and `not <node>.done`. These checks preserve surrounding negation and disjunction:
an impossible arm does not reject an `or` whose other arm can hold. The runner reads a guard
once every dependency has settled,
and a dependency that failed or was skipped skips the node first, whatever the guard says.
Unknown is a value and not false: a route of a decision node that was never executed is
unknown, so `not` over it does not hold. A blank or unset `when` is no guard.
_Avoid_: the agent loop's guards (`NoProgressGuard`, the failure streak), which stop a call
that keeps repeating; a Guard is a DAG node's run condition, read against what the decision
nodes chose.

**Not executed** (`not_executed`, `raven/agent/subagent/dag_runner.py`):
A terminal node status for a node a branch left out: it was never dispatched, never took a
concurrency slot, and wrote no output — no prompt file, no output file, no memory record.
Distinct from `skipped`, which says something went wrong and poisons its dependents; a
`not_executed` dependency poisons nothing, so a merge node with one input left out is not
stopped by it and reads the fixed sentence in its place. Three reasons, recorded beside the
status and read back as `reason`: `when_false` (the guard is false — the branch was not
selected), `when_unknown` (the guard is unknown — a decision node it names never chose), and
`upstream_not_executed` (every dependency this node has in the graph was left out, which is
decided before the guard and is why `<node>.done`, true whatever the decision node chose, cannot
revive a node with no input left on that path). Terminal in every reader: it is never
rewritten to `interrupted`, a replan and a stop leave it as it is, and a later run naming
one is refused with "its branch was not selected, so it wrote no output" — the id stays
claimed. The run's tally counts it only when there is one, so a run without branches tallies
exactly as before.
_Avoid_: "skipped" for it -- `skipped` is the status of a node that never ran because
something went wrong before it (a dependency failed, was abandoned or was itself skipped, or
the run was stopped), and it skips that node's dependents in turn. A node a branch left out
is not executed, and nothing went wrong.

**Carried** (`carried`, `raven/agent/subagent/dag_carry.py`, `dag_runner.py`):
The status a node reads in the sealed record of a run a replan replaced, when the replan
carried it into the successor run: it was unfinished, and the new plan listed it or depended
on it. Its entry names that run in `carried_into`, and the node goes on there untouched -- a
running attempt keeps running, a suspended one keeps waiting -- under the same id, whose claim
passed to the successor with it. Only a sealed record has one: no live run holds a carried
node, and no `dag.node_updated` frame says it. Terminal in that record, never rewritten to
`interrupted`; the run that holds the node now has its outcome. The tally counts it only when
there is one, as `not_executed` is counted.
_Avoid_: "moved" -- a reassign moves a node between agents, inside one run; and "migrated".

**replan** (adjudication decision; `raven/agent/subagent/dag_adjudication.py`,
`dag_carry.py`) -- the answer to an exception report that replaces the plan instead of the
node: the agent hands `resolve_dag_node` a new node list, and a successor run starts from it
at once, inside the same scheduler. The new plan includes every node it lists and every
unfinished node of the old run an included node depends on; those are **carried** into the
successor -- a running one keeps running -- and every other unfinished node stops with the old
run, whose record is then sealed. Chained rather than spliced -- the successor is a separate
run with its own id and dir, and the old run's `graph.json` carries a reserved `replan` key
naming it and what it carried. A finished node of the old run is read by reference
(`depends_on` plus `{{ <id>.output }}`), never listed. The answered node is given up, and its
work is redone under a new id; a node not yet started may be redefined by listing it with
changes. The runner commits a replan whole or refuses it whole, at the top of a scheduling
pass, and charges it there.
_Avoid_: "reorchestrate" -- orchestration is what the main agent does with graphs generally;
this names one decision about one graph.

**reassign** (adjudication decision; `raven/agent/subagent/dag_adjudication.py`) -- the answer
to an exception report that changes who runs the node next instead of what it is: the main
agent names another enabled roster agent and a message, and the next attempt of the node runs
there. It keeps the node's id, its task, its dependencies and its dependents, and the run is
neither stopped nor replaced; only the agent and its session change. It spends one
continuation as `continue` does, and the attempt budget is not reset. A node on an `instance`
takes the run's other unfinished nodes on that instance with it, and a shared instance
requires a `[stateful]` target. The new agent's first prompt is a **Handover**. A stint round
cannot be reassigned: its roles are the compiled role table's.
_Avoid_: "retry on another agent" -- that names the effect, not the decision; and "replan",
which replaces the graph rather than the agent.

**Handover** (`raven/agent/subagent/dag_handover.py`) -- the text that seeds a reassigned
node's new agent: the earlier turns of the source conversation as plain `User:` / `Assistant:`
text inside a `<handover>` block, a fixed sentence saying the conversation continues, then the
message that attempt would otherwise dispatch with -- the main agent's reassign message for
the node it answered, or a moved sibling's own prompt when that sibling dispatches first.
Drawn from the old agent's Instance Log when the node's last attempt ran on a handle and that
log proves it holds every archived attempt of the node; otherwise from the node's own attempt
archives, with a notice when a recorded instance history was expected but could not be used.
For a moved instance group the turns are the instance's whole conversation, and whichever
moved node dispatches first plants them. It carries visible text only -- no tool calls, no
tool output and none of the old agent's private context -- and a `[failed]` row, which holds
the verdict or the error, is left out, so the main agent states what went wrong in its
message. Carried text is escaped so it can neither open a turn of its own nor close the block
early; that escape is a framing guard, not a sanitizer for instructions inside the text.
Each carried answer is also wrapped with `wrap_untrusted` (`source="subagent"`), and a
handover carried inside an earlier user row is fenced the same way, because both are
sub-agent output by construction (the fence rule below); the task, the person's and the
main agent's words, and the raven-minted trailer stay unfenced. A steer row is fenced
too: the collector records one for any user chunk that differs from the prompt, including
a chunk the agent process or a remote host emitted, so its provenance is not the person's
word by construction.
_Avoid_: "handoff" -- the **Handoff Block** (`raven/agent/subagent/direct_chat.py`) is the
raven-minted pointer block in the main agent's next turn after Direct Chat activity, and it
carries no transcript text.

**Working directory** (`raven/agent/workdir.py`):
The directory a turn reads and writes files in — shared by the session's leader `AgentLoop`
and every Subagent it spawns, and resolved per turn by `WorkdirResolver.resolve()`.
`raven tui` and `raven agent` use the process launch directory, so the agent works in the
checkout you started it from (Workdir policy `LAUNCH_DIR`); intermediate artifacts it
produces there go under that directory's `.raven/` (the shadow-git repo lives at
`.raven/shadow.git`). `raven gateway` gives each channel one directory (Workdir policy
`PER_CHANNEL`), set by `channels.<name>.workspace`, defaulting to `<agent home>/../tmp/<channel>`, i.e. `~/.raven/tmp/<channel>`.
Overridable per invocation via `--workspace`/`-w` (the working directory itself on
tui/agent, the root the per-channel defaults hang off on gateway), or per running gateway
session from the web UI, persisted in `Session.metadata["workdir"]` and taking effect on
the next turn. An override must be absolute, and may be neither Agent home, nor one of its
memory/skills/transcript subtrees, nor any directory containing Agent home. Each distinct
working directory grows its own shadow-git repository once a checkpoint runs there; they
are reclaimed only by deleting those directories.
_Avoid_: "session workspace" — the gateway's unit is the channel, not the conversation.
_Avoid_: confusing with Agent home — when `restrict_to_workspace` fences tools, it admits
both roots, but they stay two different directories with different lifetimes.

**Project slug** (`project_slug()`, `raven/utils/paths.py`):
A launch directory flattened into one filesystem-safe segment, following the convention
Claude Code uses for `~/.claude/projects/`: every run of non-alphanumeric characters becomes
a single `-` (per character, not per run), and past 200 characters the slug is truncated with
a base36 hash of the whole path appended. `/srv/work/my_app` is `-srv-work-my-app`. Groups a
project's sessions on `raven tui` / `raven agent`, where it is the `<group>` directory under
`sessions/`. Neither reversible nor collision-free — `/srv/a_b` and `/srv/a/b` slug the same,
as they do in the reference. The project's identity is therefore carried by
`Session.metadata["project_dir"]`, not by the directory name.

**Workdir policy** (`WorkdirPolicy`, `raven/agent/workdir.py`):
Which default a `WorkdirResolver` falls back to when a session has no explicit override:
`LAUNCH_DIR` or `PER_CHANNEL`. Fixed per entrypoint (tui/agent vs. gateway), not user-facing.

**Workspace Template** (`templates/`):
The bundled markdown seed files copied into Agent home by `sync_workspace_templates()`
(idempotent — fills only missing files, so user edits win), with one exception: `SOUL.md`
is the host's voice as well as a template. The sync keeps the product text it last wrote in
`.soul.md.template` and applies a line-level three-way merge: a conflict with an operator edit
leaves every section the product hunk touches as the operator has it, including a heading
rename, and names them in the notice; a product hunk that spans several sections is left whole,
so those sections stay as the operator has them too. Product hunks that no conflict touches
follow the new release. A copy is attributed to the product by the base record, an exact shipped text,
a `.soul.md.generated.sha256` receipt naming it, a shipped text it starts with, or a
`SequenceMatcher` ratio of at least 0.6 against one. A copy that none of those attributes is
left alone and named; a generated product prompt whose receipt names a text no shipped template
carries is another product's and is left alone silently. The historical texts under
`templates/legacy/` give the first merge a base, so a release that changes `SOUL.md` copies the
outgoing text there; `scripts/check_soul_legacy.py` fails a change that does not. The
operator's own lines may also live in `soul.local.md` beside it; the sync records the block it
appended and withdraws that block on the next sync while the block is still at the end of the
file, so editing or deleting `soul.local.md` takes effect. The set is `SOUL.md` (agent persona), `AGENTS.md`
(agent operating instructions), `USER.md` (user profile), `HEARTBEAT.md` (periodic-task
list read by the heartbeat Scheduler), `TOOLS.md` (tool-usage notes), `memory/MEMORY.md`
(legacy memory seed). On the L4 layout these map under `agent_memory/profile/` (soul.md,
agent.md) and `user_memory/profile/` (user.md); `HEARTBEAT.md` / `TOOLS.md` stay at the
Agent home root.

**Onboarding** (`raven onboard` → `run_wizard`):
The first-run wizard (LLM provider → sandbox → channel → EverOS memory → web access → sub-agents → cold-start import) that also seeds
Agent home via `sync_workspace_templates()`; gated at startup by `ensure_configured_or_onboard()`. The web page has its own
four-step wizard (model → search → agents → data sync, `ui-web/src/features/onboard/`) that opens when `setup.status` reports no
provider; its data-sync step drives the same cold-start import over `import.*` (`raven/rpc/methods/import_sync.py`).

**Bootstrap Files**:
The identity files concatenated into every prompt — `soul.md` + `agent.md` + `TOOLS.md` —
rendered by the Context Builder / bootstrap segment.
_Avoid_: lumping `user.md` in — the user profile enters via the `# Memory` segment, not bootstrap.

### Usage attribution

`UsageSnapshot.session_key` identifies the session that made a model or image call.
`root_session_key` identifies the owning top-level session; ACP prompts carry it in `_meta.raven.usage` with the shared usage-log directory.
The receiving session persists this ownership and binds it for each turn;
connection-pool bindings remain independent of task identity. A missing owner remains unassigned and is
included only in global usage totals. Each call is persisted once, with both keys.
