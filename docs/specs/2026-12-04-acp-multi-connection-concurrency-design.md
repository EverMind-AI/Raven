# ACP: more than one connection per agent

Status: proposal. Nothing here is implemented.

## The problem

Every ACP agent in a Raven process is served by exactly one connection per
`(binding, event loop)`. That connection carries every session of that agent,
and the agent's frame loop reads one frame at a time. So while one
`session/prompt` runs, every other request on the connection waits, including
the ones that only need to open or configure a session.

Two symptoms follow, and they are the same defect seen from two sides.

| Symptom | What the caller sees |
|---|---|
| A control request behind a long turn | `session/new` or `session/load` waits out `readyTimeoutMs` (120s in the shipped presets) and then fails as `AcpBusyError`, although the agent was working the whole time |
| N tasks on one agent | The tasks run strictly one after another; the Nth starts after N-1 turns have finished, with no deadline and no signal |

Measured on 2026-12-04 against `tests/acp_stub_server.py` (a real child process,
one blocking frame loop, the same shape as `claude-agent-acp` and `codex-acp`):

- Four concurrent dispatches, 50s turns, dispatched 1.5s apart: completions at
  52.5s, 101.0s, 149.5s and 198.0s. All succeeded; nothing timed out.
- Four concurrent dispatches, 130s turns: the first completed at 132.9s, and
  the opens behind it died at exactly 120.0s each.

## What is true today

- `raven/acp_client/pool.py` keys a connection on `(binding, loop)` and keeps
  one per key. The docstring states the reason: ACP sessions live *inside* a
  connection, so sharing the connection is what makes two sessions of one agent
  possible at all.
- `raven/agent/subagent/presets.py` sets `readyTimeoutMs: 120000` for
  Claude Code and Codex. `raven/acp_client/acp_agent.py` turns that into
  `budget` and uses it both for `initialize` and for every `session/*` control
  request.
- There is no admission control in front of a connection. `spawn` has only a
  30-per-hour rate limit; the DAG's `max_concurrency` bounds dispatch, not the
  connection.
- The only lock is `_Connection.session_lock`, which serialises turns on one
  *session id* because `session/update` frames carry no request correlation.

## What was done instead

`_wait_out_a_turn` waits for the turn in flight before sending a control
request, so the queue is no longer charged to the budget that bounds the
agent's answer. The queue has its own ceiling (`_QUEUE_TIMEOUT_S`) and logs at
both ends, and a queued turn logs when it starts waiting. That fixes the false
failure and makes the wait legible; it does not increase throughput.

## Proposal A: a pool of connections per slot

Widen the pool key from `(binding, loop)` to `(binding, loop, lane)`, with
`lane` in `range(width)` and `width` defaulting to 1. A dispatch takes the lane
with the fewest turns in flight (round-robin on a tie). Each lane is a separate
adapter process with its own sessions, MCP endpoints, journal and idle reaper.

### What has to change

1. **Session affinity.** A session id is minted by one process and is
   meaningless to another, so `InstanceRegistry` must record the lane beside
   the session id, and a resumed session must route to that lane. A lane that
   has died therefore loses the ability to resume its sessions through a
   different lane; the existing "reopen failed, start a fresh session" path
   already covers that, at the cost of the conversation.
2. **Routing.** `AcpAgentBackend.run` currently acquires by name. It must
   acquire a lane, and carry that lane through the open, the settle and the
   prompt.
3. **Retirement.** `drop(name)` must drop every lane. `_reap_gone_loops` and
   the idle check already iterate connections under a name, so they need the
   lane only for bookkeeping, not for behaviour.
4. **`_SESSION_STATE`.** Already keyed per pool slot; the slot key gains the
   lane.
5. **Cost accounting.** Already booked per turn from the prompt response, so a
   second process adds no new accounting path. Token and cost totals stay
   correct because they are read per turn, not per process.
6. **Remote agents.** A machine-hosted agent is started by that machine's Raven
   node; `NodePool.open_channel` must learn to open more than one channel, or
   this proposal applies to local agents only at first.

### Cost

- Memory and startup: one adapter process per lane. Node-based adapters are
  the expensive ones; the figure has to be measured per preset before a default
  above 1 ships.
- No extra downloads: `npx_fetch.ensure_fetched` already dedupes per command.
- No extra config: the width is a per-agent number; `1` keeps today's
  behaviour exactly.

### Risk

The dangerous part is session affinity, not the extra process. A run that
resumes on the wrong lane does not fail loudly; it opens a *fresh* session and
answers with no history, which reads as the agent forgetting the conversation.
The mitigation is to treat a lane mismatch as "cannot resume" explicitly rather
than letting `session/load` fail into the fresh-session path, and to test the
mismatch case directly.

## Proposal B: admission control on one connection

Keep one connection and put a gate in front of it: a per-slot semaphore of
width `W` bounding turns in flight, a queue with a position the caller can
report, and a retryable `AcpBusyError` when the queue is full. This is much
smaller than A and gives the operator a truthful answer ("queued, position 3")
instead of a 120s silence, but it cannot increase throughput: the agent still
runs one turn at a time.

## Recommendation

B first, because it is a policy layer on the existing structure and pays for
itself in legibility. A afterwards, behind a per-agent width that defaults to
1, once the memory cost per preset is measured. A and B are independent; B does
not become wasted work when A lands, because a queue still needs a bound and a
position when the pool is wider than one.

## Testing plan

- A stub-server test per proposal: width 2 must run two turns concurrently
  (wall clock < 2x one turn), and a resumed handle must land on its own lane.
- A regression test that a lane mismatch starts a fresh session and says so,
  rather than silently resuming into an empty conversation.
- The queue-position test is cheap: two dispatches, assert the second reports a
  position and that the first still completes.
