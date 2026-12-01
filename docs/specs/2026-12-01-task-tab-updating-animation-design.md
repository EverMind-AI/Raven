# Task tab updating animation -- design

Status: proposed (2026-12-01). Mirrors the `updating` affordance of EverMe's task panel
(`apps/web/src/features/agent-chat/shell/detail-panel.tsx`).

## Why

The desk palette's Tasks tab is where a reader watches a conversation's Task Board between
turns. A post-turn update is a model call that starts when the host turn answers and can run
for several seconds; until it lands, the tab draws the board from before the turn. A reader
cannot tell "nothing moved" from "still being written". EverMe answers this with a small
spinner in its Tasks tab for as long as its board reports `updating`; Raven has no such signal.

The same tab also sorts groups by `created_at`, so a group that just moved does not rise to the
top the way the Task Board page's cards do (`updated_at`). The two surfaces read the same
board and should agree on which matter is freshest.

## Goals

- While a post-turn update for the open conversation is queued or running, the desk palette's
  Tasks tab shows a small four-point star turning slowly and breathing in place of its glyph.
  The label stays, the tab keeps its width, `aria-busy` marks it busy, and its tooltip says
  `Updating...`.
- The state is truthful across: an update that fails, an update that writes nothing, two
  updates queued back to back, and a reader who reloads the page mid-update.
- The desk palette's group list orders open and completed groups by `updated_at`, newest first.

## Non-goals

- The Task Board page gets no indicator; its cards already sort by `updated_at`.
- No gold wash on changed cards (EverMe's `board-wash`). This change is the in-progress
  affordance only.
- The reader's own actions (`tasks.set_group_status`, `tasks.ignore_question`) do not raise
  the flag: they answer in one round trip.
- The ACP and TUI surfaces draw nothing for the new event.
- No change to when the post-turn update runs.

## Anti-goals

- A spinner driven by a client-side read in flight: local reads finish in tens of milliseconds,
  so it would flicker or never be seen, and it would not cover the model call at all.
- A spinner guessed from `message.complete`: silent turns, failed turns, and updates that
  write nothing would leave it lying, or hanging until a timeout.

## Approaches considered

A. **Server signal (chosen).** `TaskBoardService` counts in-flight post-turn updates per
   session and announces `tasks.board_updating` on the 0->1 and 1->0 edges; `tasks.board`
   carries the same flag for a reader arriving mid-update. Exact at every edge; costs one
   event in the RPC contract.
B. **Client-side request-in-flight.** No contract change, but the visible lifetime is a disk
   read, not the update, so it fails the goal.
C. **Client-side turn heuristic** (`message.complete` until `tasks.board_updated` or a
   timeout). No contract change, and wrong in both directions: turns that never start an
   update raise it, updates that write nothing never clear it.

## The wire

New turn event, routed like `tasks.board_updated` (same `SubscriptionEmitter`, per session):

```json
{"type": "tasks.board_updating", "payload": {"session_key": "web:...", "updating": true}}
```

- `updating: true` is announced when the first post-turn update for a session starts, before
  it waits on the update queue; `false` when the last one ends, whatever the outcome.
- It is announced after `message.complete`, so the turn replay buffer is already gone and the
  event is not replayed. A client that connects mid-update learns the state from `tasks.board`.
- `TasksBoardResult` gains an optional `updating: boolean` (default `false`), so a gateway
  that does not send it reads as "not updating". The two reader-action results
  (`TasksSetGroupStatusResult`, `TasksIgnoreQuestionResult`) do not carry it.

Contract bookkeeping:

- `rpc-schema/openrpc.json`: add `TasksBoardUpdatingPayload` and `TasksBoardUpdatingEvent`,
  add the event to `TurnEvent.oneOf` and its discriminator mapping, and add `updating` to the
  `tasks.board` result schema (optional, default false).
- `raven/rpc/models.py`: the two new models, the union entry, and `TasksBoardResult.updating:
  bool = False`.
- Regenerate `ui-web/src/rpc/generated.ts` and `ui-tui/src/rpc/generated.ts`.
- `raven/acp/updates.py`: name the event in `UNSERVED_EVENT_TYPES` only, exactly as
  `tasks.board_updated` is. The two sets are disjoint by test, and ACP draws no task board.
- `ui-tui/src/app/chatStream.ts`: a named no-op case, like `tasks.board_updated`.

## Server

`raven/agent/task_board/service.py` owns the count:

- `_updating: dict[str, int]`; `updating(session_key) -> bool`.
- `begin_update(session_key)`: increments, and on 0->1 announces true.
- `end_update(session_key)`: decrements, and on 1->0 announces false; never below zero.
- The announcement goes through the same `_sink` as `write`, with the same guard: no sink, no
  problem; a sink that raises is logged and never fails the update.

`raven/agent/task_board/runner.py`:

- `run_post_turn` becomes a thin wrapper: `try: await service.begin_update(session_key);
  return await _run_post_turn(...) finally: await service.end_update(session_key)`.
  `begin_update` mutates the count synchronously before its one await, and the `finally`
  covers a cancellation during the announcement. The existing body moves to `_run_post_turn`
  with its docstring unchanged.
- The park path for failed or stopped turns does not raise the flag.

`raven/rpc/methods/tasks.py`:

- `_board_answer(..., updating: bool | None = None)` adds the field only when it is given,
  because the reader-action results use the same helper and their models forbid extra keys.
- `tasks_board` passes `service.updating(session_key)` when an agent loop is up; no loop means
  `false`. Its early "no session" answer includes `updating: false`.
- The two reader-action handlers keep passing no flag.

## Client (ui-web)

- `features/tasks/store.ts`: `boardUpdating: boolean` (initial false, cleared by `reset()`);
  `onBoardUpdating(p)` sets it only when `p.session_key === sessionCurrent()` and bumps a
  module-level `updateEpoch`; `boardUpdating()` selector. `refreshBoard` captures the epoch
  when it asks and adopts `got.updating ?? false` only if no `tasks.board_updating` event
  landed since. A read asked before an event must not overwrite it in either direction (a
  stale `false` could hide a running update; a stale `true` could outlive one). The board's
  own `boardAsked`/`boardShown` guard is unchanged and still decides which answer is shown.
- `features/tasks/types.ts`: `TasksBoardUpdatingPayload` alias; `TasksSource.onBoardUpdating?`.
- `state/session/stages.ts`: `arm('tasks.board_updating', ...)` and the `BY_TYPE` switch case.
- `app/install.ts`: wire `onBoardUpdating` into the tasks source seam.
- `features/desk/DeskPalette.tsx` (`DeskTabs`): while `tab === 'tasks'` and the store says
  updating, render `<svg className="desk-star" viewBox="0 0 24 24" aria-hidden="true">` with
  the four-point path in place of `DeskIcon`; keep the label; set `aria-busy` and
  `title={`${label} · ${t('gui.tasks.updating')}`}`. `DeskPalette` already subscribes to the
  tasks store, so no new subscription is needed.
- `styles/page.css`: `.desk-star` is a 15px `fill: currentColor` glyph with two animations,
  `desk-star-turn 3.2s linear infinite` and `desk-star-breathe 1.6s ease-in-out infinite`
  (opacity 0.45 -> 1 -> 0.45). Under `prefers-reduced-motion: reduce` both are off and the
  star stands solid at full opacity.
- `i18n/messages.json`: `gui.tasks.updating` = `Updating...` / `正在更新…`; regenerate the TUI
  message table (`npm run gen:i18n --prefix ui-tui`).

The star sits where the glyph sits, so the tab's width and the labels beside it do not move;
on the selected tab it inherits the inverted ink, on another tab the muted text colour.

## Sorting

`store.ts`'s `newestFirst` becomes `b.updated_at - a.updated_at`; `openGroups` and
`completedGroups` both use it. The BoardList module comment and its ordering test change from
"created" to "updated".

## Testing

- `tests/test_task_board_runner.py`: the sink sees `true` before the model call and `false`
  after; a call that raises still ends with `false`; two overlapping `run_post_turn` calls
  announce one `true` and one `false`. The existing exact-event-list assertion becomes the
  three-event sequence.
- `tests/test_rpc_tasks_board.py`: `tasks.board` answers `updating: true` while the service
  counter is up and false otherwise; the reader actions do not gain the key.
- `ui-web/src/features/tasks/store.board.test.ts`: the event sets and clears the flag; another
  session's event is ignored; `reset()` clears it; a board read adopts the field; a read asked
  before an event does not overwrite it in either direction (stale false over a running
  update, stale true after it ended); ordering is by `updated_at`.
- `ui-web/src/features/desk/DeskPalette.test.tsx`: the Tasks tab renders `.desk-star` and
  `aria-busy` while updating, and the glyph when not.
- Regeneration drift gates: `cd ui-web && npm run gen:check`, and the TUI's own gen check.

## Compatibility

- New gateway with an old client: the event and the field are ignored.
- Old gateway with a new client: no event, and `updating` is absent, so it reads false; the
  tab keeps its ordinary glyph. No capability predicate is needed.
- A reader who reloads while an update runs sees the star from `tasks.board`; a reconnect
  re-reads the board, so a missed `false` heals on the next read or session switch.

## What is left to the builder

Nothing behavioral. The plan sequences the contract, the server, the client, and the
regenerations, and pins the test files above.
