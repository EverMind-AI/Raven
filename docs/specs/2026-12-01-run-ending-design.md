# Run Ending: one record of how a delegated run ended -- design

Date: 2026-12-01
Status: phase 1 built. The owner chose the name and the scope on 2026-12-01: the record
is called Run Ending, and only phase 1 is built now.
Base: `origin/main` at `8014bfb6d`

## Problem

A delegated run (a spawn, a direct chat turn, a DAG node attempt, a remote pick-up) ends
in one of many ways. Raven decides which, then keeps only a coarse status and some prose.
The facts that decided it are lost at the layer that saw them, and each reader guesses
them again from text.

Read on `8014bfb6d`:

1. The Background Settle knows why it ended (`why`: `done`, `ceiling`, `deadline`,
   `connection`, `error`, `cancelled`; `raven/acp_client/acp_agent.py:2359-2420`). It
   only logs that value. A run that reached the 3600 s ceiling with work still running
   returns success. The names of the running tasks reach a reader only as the `[raven]`
   notice text appended to the reply.
2. A Stop Reason other than `end_turn` is kept as a notice in the reply text and as a span
   error (`_finished`, `acp_agent.py:2596`). The node verdict receives one transport fact,
   `output_limited` (`raven/agent/subagent/dag_runner.py:4271`).
3. Failures collapse to `failed` plus `str(exc)` (`dag_runner.py:4222`,
   `raven/agent/subagent/manager.py:2130`). These all read `failed`: an agent that is not
   installed, a connection refused before the prompt, a prompt deadline, a connection
   dropped mid-turn, a non-zero CLI exit, and an empty turn. No field says whether the
   task ever reached the agent.
4. One ending is written into four vocabularies, each by its own branch code: the run
   record (`completed`, `failed`, `cancelled`, `aborted`), the instance registry, the span
   attribute `subagent.outcome`, and the DAG node status. The decision is coded three
   times: direct chat `manager.py:1318-1330`, spawn `manager.py:2041-2140`, DAG node
   `dag_runner.py:4222-4240`. The copies already disagree: a safety abort is `aborted` on
   a spawn (`manager.py:2110`) and `failed` on a direct chat turn and on a DAG node.
5. After a restart, a run that was in flight keeps `running` in its record on disk.
   `reconcile_instance_rows` rewrites the row to `interrupted` at read time only
   (`raven/agent/subagent/instances.py:597`).

## Intent

Every delegated run ends with one typed record. The record says how the run ended, what
is known and what is not. The place where the run ends writes it once. Readers that now
guess the ending from text can read the record instead.

## Goals (phase 1)

- One classifier for spawn, direct chat, DAG node attempt and remote pick-up.
- The ending is kept in the run record (`meta.json`) and in the DAG manifest entry of the
  node.
- No status value, no announce text, no DAG decision and no tool result changes.
- A fact that a lane cannot report is absent from the record. It is never written as
  `false` or `0`.

## Non-goals

- A report or mailbox protocol between workers and a coordinator. A backend run is one
  awaited call that returns once. Frames that arrive after it returns already go to the
  Unprompted Turn path.
- Hang detection. The DAG stall notice (`STALL_NOTICE_S`) is not changed.
- A retry policy. Continue, abandon, reassign and replan stay the main agent's decision.
- Any change to the Background Settle rules, its ceiling, or its success with a notice at
  the ceiling (signed off by the owner on 2026-11-25).
- The host's own Turn. `TurnOutcome`, the Silent Turn and `AnswerlessTurnError` cover that.
- In phase 1: any reader of the record. Phases 2 and 3 below are not built.

## Anti-goals

- An ending guessed from silence.
- A new status value on the wire. A new DAG status value breaks readers older than #1206:
  `subagent.list` shows it as a run and the TUI graph throws.
- A classifier that returns an answered kind for an exception it does not know.

## Constraints

- AGENTS.md section 6: Run Ending is a new domain term, defined in `CONTEXT.md`.
- Changes to `spawn`, the `run_subagent_dag` family and its skill need the owner's
  sign-off, one change at a time. Phase 1 touches the bookkeeping in `manager.py` and
  `dag_runner.py`, so it is in that zone.
- No new top-level package. The module is `raven/agent/subagent/run_ending.py`.
- `SubagentBackend.run` keeps its signature. Backends report facts through `RunActivity`,
  the repo's channel for facts that do not fit the return value.
- Agent text in the record (`detail`) is kept as the agent wrote it, by the Subagent
  redaction rule.

## Approaches considered

| | Approach | Why not chosen |
|---|---|---|
| **A** | **Typed record beside the existing statuses (chosen)** | - |
| B | Replace the four status vocabularies with the ending kind | Changes values on the wire and breaks older readers. Can follow A once every reader reads the record. |
| C | Typed exceptions only, with no record | A run that returned unsettled or partial does not raise; its facts would still be lost. |
| D | A worker report pipeline (presence store, report mail, stable report ids) | Raven has no worker-to-coordinator mail, and a run returns once, so it needs no sequence fence. |

## Design

### 1. The record

```python
@dataclass(frozen=True)
class RunEnding:
    kind: EndingKind
    cause: str                       # the fact that decided the kind
    delivered: bool | None = None    # did the task reach the agent; None = lane cannot say
    detail: str | None = None        # one line, at most 500 characters
    stop_reason: str | None = None   # the ACP Stop Reason, verbatim
    settle: str | None = None        # how the Background Settle ended; None = no settle ran
    still_running: tuple[str, ...] = ()
    exit_code: int | None = None     # CLI lanes only
    output_limited: bool = False     # True only when the last generation hit the ceiling
```

`cause` adds no new vocabulary. For an exception it is the class name
(`AcpConnectionError`). For a returned reply it is the field that decided the kind:
`end_turn`, `returned`, `stop_reason` or `settle`. Two causes name a route instead:
`host_interrupt` and `picked_up`.

`as_meta()` leaves out every fact that was not reported. `delivered: false` is kept: it
is a fact.

The record carries no time and no copy of `reported_early` or the reply truncation:
`meta.json` already holds `ended_at_ms`, `reported_early` and the truncation keys.

### 2. Kinds

Each kind exists because a reader can do something different for it.

| Kind | When | What a reader can do |
|---|---|---|
| `answered` | The run returned a reply. Its work ended (settle `done`, or no settle). | Judge it. |
| `answered_unsettled` | The run returned a reply, and the settle ended at the ceiling, at the deadline, on a closed connection, or with an error. | Judge it, knowing that work it started may still run. |
| `partial` | The run returned a reply with a Stop Reason other than `end_turn`. | Judge it, knowing that the answer stops before the agent finished. |
| `no_answer` | The agent ended with nothing usable: empty, a failed call with no answer after it, a provider refusal, an error reply. | Continue the same instance with a nudge. |
| `agent_error` | The agent reported a failure: an ACP error response, or a CLI exit with a positive code. | Read the agent's error; often config or sign-in. |
| `not_started` | The task never reached the agent: the agent is missing, the connection was refused, the session did not open, the sandbox did not boot, the run was refused before dispatch. | Fix the agent or reassign. The agent saw nothing of the task. |
| `lost` | The task reached the agent, then the connection went away, or the CLI was killed by a signal, with no answer. | Retry. The transcript may show progress. |
| `timed_out` | A deadline passed with no answer. | Retry with more time, or split the task. |
| `aborted` | A safety decision stopped the operation the agent asked for. | Do not retry the same action. |
| `cancelled` | A person or the host stopped the run. | Nothing; the stop was on purpose. |
| `failed` | An exception the rules do not name. | Read the error. A count above zero is a gap in the classifier. |

`interrupted` is not a kind. A run cut off by a process that died writes nothing, because
the process that would write it is gone; readers keep making the `interrupted` row status
at read time, as before. `handed_off` is not a kind either: a run left on its registered
machine raises before its record is finished, and the next start's pick-up writes its
ending.

### 3. Facts the lanes report

New `RunActivity` fields. Each default means "cannot say". They are not in
`RunActivity.as_meta`; they reach `meta.json` only through the record.

| Field | ACP lane | CLI lane |
|---|---|---|
| `delivered` | `False` when `run` starts; `True` when the prompt request is handed to the connection (`heard_sent`) | `False` when `run` starts; `True` once the child process started (this computer) or before the task is sent (a registered machine) |
| `stop_reason` | from the prompt answer | - |
| `settle`, `still_running` | the `why` of `_settle` and, when it is not `done`, `settle.running_tasks()` | - |
| `exit_code` | - | every invocation; the last one stands |

The in-process lanes (the built-in loop and the OpenAI-compatible lane) report nothing in
phase 1. When a DAG attempt fails before `backend.run` is called (`dispatched` false: the
prompt did not render, the sandbox did not boot), the classifier reads `delivered` as false.
A spawn that fails before its backend is called has no run record to write to.

### 4. The classifier

`classify_ending(error, run, *, left, host_interrupted, dispatched, reason)` is a pure
function: no I/O, no clock. `error` is None for a returned reply. Exception classes from
the ACP and CLI lanes are matched by name along the MRO, so the module loads without those
lanes; the tests raise the real classes, so a rename fails them.

Rules for an exception, in order. The first rule that matches decides:

1. `CancelledError`: `cancelled`; the cancel reason is the `detail`.
2. An attempt the host interrupted: `cancelled`, cause `host_interrupt`.
3. `SubagentActionAbortedError`: `aborted`.
4. `delivered` false: `not_started`, whatever was raised.
5. `SubagentNoAnswerError`, `AcpEmptyTurnError` and its subclasses: `no_answer`.
6. `AcpTimeoutError`, `CliAgentTimeoutError`, `TimeoutError`: `timed_out`. Before the exit
   code: a timed-out invocation was killed, and the code on the record is an earlier one's.
7. `AcpRemoteError`: `agent_error`.
8. A negative CLI exit code (killed by a signal): `lost`.
9. A positive CLI exit code: `agent_error`.
10. `AcpConnectionError` with `delivered` true: `lost`.
11. Anything else: `failed`. A connection error with `delivered` unknown lands here.

Rules for a returned reply:

1. A Stop Reason other than `end_turn` or none: `partial`. It outranks rule 2, because a
   cut answer is the fact a judge needs first; the record keeps both facts.
2. A settle that ended `ceiling`, `deadline`, `connection` or `error`: `answered_unsettled`.
   A settle that failed cannot say that the work ended, so the record does not say it.
3. Otherwise: `answered`.

`picked_up_ending(ok, reply)` is the ending of a remote pick-up
(`resume_remote._conclude`): `answered` or `failed`, cause `picked_up`, `delivered` true.
Nothing of the lane's facts survives the restart, and the settle is not resumed.

### 5. Where the record is written

- Spawn: `SpawnRecord.finish(..., ending=...)` in each of the completed, cancelled,
  aborted and failed arms. `finish` lets the first outcome win, so the ending is written
  once. A run left on its machine finishes nothing and writes no ending until its pick-up.
- Direct chat turn: `DirectChatRecord.finish(..., ending=...)` in each of its three arms.
- DAG node attempt: `ending` on the node's entry in `node_activity`, which the manifest
  merges into the node entry. It describes the last attempt, as `error` does. It is not in
  `result.files`, the per-node list that reaches the model in the tool result. A skipped
  node never ran and has none. A run stopped by `/stop` or a shutdown writes no manifest,
  so its cut-off attempts have none either.
- Remote pick-up: `SpawnRecord.finish(..., ending=picked_up_ending(...))`.
- Span: unchanged. `subagent.outcome` keeps its values.

### 6. Correspondence with the statuses written today

Unchanged values, recorded here so a reader can line up the two.

| Kind | Run record (spawn) | Run record (direct chat) | DAG node, before the verdict |
|---|---|---|---|
| `answered`, `answered_unsettled`, `partial` | `completed` | `completed` | `completed` |
| `no_answer`, `agent_error`, `not_started`, `lost`, `timed_out`, `failed` | `failed` | `failed` | `failed` |
| `aborted` | `aborted` | `failed` | `failed` |
| `cancelled` | `cancelled` | `cancelled` | `cancelled` (host interrupt) |

### 7. Invariants

1. Total: every input gives exactly one kind. An exception the rules do not name gives
   `failed`, never an answered kind.
2. Only a returned reply gives `answered`, `answered_unsettled` or `partial`.
3. `not_started` needs `delivered` false. `lost` from a connection error needs `delivered`
   true. With `delivered` unknown, neither is used.
4. A fact the lane did not report is absent from the record.
5. The record is written once, by the call that finishes the run record.
6. No status value, announce text, DAG decision or tool result changes.

## Later phases (not built)

Phase 2, the DAG (needs the owner's sign-off):

- Verdict: two transport facts join `output_limited`, under its rule (stated outside the
  untrusted fence; they explain a cut and never excuse missing work): a Stop Reason other
  than `end_turn`, and a settle that ended other than `done`, with the tasks still running.
- Exception report: one line before the error text names the kind and the `delivered`
  fact, for example `Ending: not_started (the task never reached the agent).`

Phase 3, the surfaces:

- `task_rows.py` and the DAG reader expose `ending.kind` and `detail`; an additive RPC field.
- A short family for display: `output` (`answered`, `answered_unsettled`, `partial`),
  `no_output` (`no_answer`, `agent_error`, `lost`, `timed_out`, `failed`), `not_run`
  (`not_started`), `stopped` (`aborted`, `cancelled`).
- The span attribute `subagent.ending`, and `delivered` for the in-process lanes.

## Term

Defined in `CONTEXT.md` as **Run Ending**, beside **Background Settle** and **Stop Reason**.

## Tests

- `tests/test_subagent_run_ending.py`: the classifier, one case per kind, the rule order
  (`partial` over `answered_unsettled`; `aborted` before `not_started`; a host interrupt is
  `cancelled`; a timeout is not read as an agent error from an earlier exit code), an
  unknown exception (`failed`), a connection error with unknown delivery (`failed`), and
  what `as_meta` keeps and drops.
- `tests/test_subagent_history.py`: `SpawnRecord.finish` writes `ending`; a second
  `finish` does not change it.
- `tests/test_acp_background_settle.py`: the stub ACP server reports `delivered`,
  `stop_reason` and `settle` for a settled run, the ceiling, the deadline and a lost
  connection; no settle for an adapter that sends no state; `not_started` for an agent
  that cannot be launched.
- `tests/test_subagent_third_party.py`: a CLI's exit code and delivery; a non-zero exit is
  `agent_error`; a CLI that cannot be launched is `not_started`.
- `tests/test_subagent_manager.py` and `tests/test_subagent_direct_chat.py`: each arm keeps
  its status value and records its kind; a run left on its machine records none.
- `tests/test_subagent_dag_core.py`: a three-node run writes `answered`, `lost` and
  `not_started` into the manifest, and none into `result.files`.
- `tests/test_resume_remote.py`: a pick-up records `answered` or `failed` with cause
  `picked_up`.

## Risks and rollback

- `meta.json` and the manifest grow by one small object per run. `detail` is capped; the
  full error stays in `error.md`.
- Nothing reads the record in phase 1, so a wrong kind changes no behaviour. Phase 2 is
  where a wrong kind would change a verdict fact or a report line.
- Rollback: stop passing `ending`. Nothing reads it.

## Decisions

Taken by the owner:

- The name is Run Ending (2026-12-01).
- Only phase 1 is built now (2026-12-01).

Taken by the author, open to the owner:

- A settle that ended with `error` is `answered_unsettled`, not `answered`.
- The span attribute and in-process delivery are left to phase 3.

Open, for later phases:

- `aborted`: make every lane write `aborted` (a status change on the direct chat and DAG
  lanes), or keep today's values.
- `interrupted`: keep it as a read-time value, or add a startup sweep that writes it.
- Exception report: the kind line only, or one more line on what helps for that kind. The
  second is prompt text in the DAG zone and needs a paper-exercise test.
- Whether phase 3 adds the RPC field before a surface asks for it.
