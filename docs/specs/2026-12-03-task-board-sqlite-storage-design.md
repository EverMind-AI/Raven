# Task Board storage: SQLite, targeted writes and deltas -- design

Status: accepted (owner, 2026-12-03); implementation plan
`docs/plans/2026-12-03-task-board-sqlite-storage.md`. Option "S2" of the 2026-12-03
investigation. Extends `docs/specs/2026-10-29-task-board-design.md` (the board spec) and
`docs/specs/2026-11-01-task-board-page-design.md` (the page spec); where the three
disagree, this one describes the intended change.

## 1. Why

The board spec assumed a small board: `tasks.board` returns "the file as stored", every
write replaces it whole, and the reader's actions take the same path. A conversation kept
for a month breaks that assumption. Measured on the owner's long-lived host conversation
(`tui:20261030_091902_570e6f`, 2026-12-03):

| fact | value |
|---|---|
| `task_board.json` | 3.9 MB, 166 groups, 2,078 steps, 2,846 revisions |
| completed groups | 154 of 166; 1.43 MiB of the 1.48 MiB wire board (94%) |
| `load_board` (read + parse) | 46 ms |
| `copy.deepcopy` in `board.ignore_question` | 44 ms |
| `save_board` (serialize + atomic write) | 59 ms |
| `board_lineage` | 17 ms |
| live `tasks.board` RPC (read-only probe) | 85 ms median, 408 ms max under load |
| baseline `system.hello` round trip | 0.1 ms |
| every other board in the home | 1.5-8 KB |

One Ignore click (~200 ms server-side, all synchronous on the gateway event loop) rewrites
the whole board, then ships the whole board twice -- once as `tasks.board_updated`, once as
the RPC response. The browser parses two ~1.48 MiB frames (about 16 ms each) and commits two
synchronous React renders. The question does not leave the panel until all of it finishes,
so the click reads as a stall rather than a miss.

The fix is not to change what a board read contains. The owner ruled on 2026-12-03 that
`tasks.board` keeps returning the whole board (the panel's Completed fold must open
instantly, and the whole board is read once per open, not per action). The fix is to stop
making every *write* and every *event* pay for the whole board:

- store the board as rows, so a write changes only what it touches;
- send a write's changed groups as a delta, so a click ships a group, not the history;
- let the client apply the reader's action on the click frame.

## 2. Terms

- **Whole board**: what `tasks.board` answers today -- every group with every step.
- **Delta**: the groups one write changed, as full `TaskGroup`s, plus the ids it removed,
  and the small fields that may have changed.
- **change_seq**: the sequence in the board database, incremented by every write
  transaction. It orders deltas, collapses an event and the matching RPC response into one
  client update, and contributes to the Task Board page's cache stamp.
- **board_epoch**: the identity stored when a SQLite board is initialized. A replacement
  database gets a new identity, and a whole read establishes its starting sequence.

## 3. Goals

1. A reader action (Ignore a question, Mark completed, Reopen) completes in <= 10 ms
   server-side at p50 and <= 30 ms at p95 on a board of the measured shape, and blocks the
   event loop for at most one short transaction (measured: 0.03 ms with WAL
   `synchronous=NORMAL`, 3 ms with `FULL`, worst 8.6 ms).
2. A write changes only the rows it touches. No whole-board load, deepcopy or serialize on
   the reader's path.
3. An event carries a delta. The initiating RPC returns the same delta; the client applies
   one and discards the other by `change_seq`.
4. The client applies an Ignore optimistically: the X leaves on the click frame. A refusal
   reloads the board.
5. `tasks.board` keeps its current shape and always returns the whole board. A whole read
   gains `change_seq`; it is asked on open, on reconnect, and when a delta is missed.
6. Storage survives restart, branch/fork, delete, undo, the Task Board page's scan, and a
   page reload with no agent loop up.
7. Migration from `task_board.json` is lazy, one-way, and loses nothing.

## 4. Non-goals

- No partial or panel-shaped board read. `tasks.board` stays whole; a lazy Completed fold
  was considered and rejected by the owner on 2026-12-03.
- No PostgreSQL or server-side database. The board stays a per-session file beside the
  transcript, readable on disk.
- No change to the post-turn update's model call, its instruction, or `apply_update`'s
  validation rules. The model in `raven/agent/task_board/board.py` is untouched.
- No change to `task_board_notes.json` or the Notes feature.
- No global cross-session index database. `tasks.boards` still visits each session, but
  reads group headers and counts instead of whole boards.
- No change to the transcript or session storage.

## 5. Anti-goals

- A storage swap that leaves the click path loading or rewriting the whole board.
- A delta protocol that can drift from the board: client state must always be recoverable
  by one whole read.
- Losing revisions or undo semantics.
- A migration that silently drops a board on downgrade.

## 6. Approaches considered

| option | what it does | click, server | click, client | cost |
|---|---|---|---|---|
| S1 | SQLite only; wire untouched | ~60 ms (still builds and sends the whole board twice) | 2 x 1.48 MiB + 2 renders | medium |
| **S2** | SQLite + targeted writes + delta events + optimistic client | ~3-10 ms | one small delta; X moves on click | medium-high |
| S3 | keep JSON; split completed groups into a second file; compact save; optimistic client | ~40-80 ms (hot board still read/written whole) | one whole read per action | low |
| S2a | S2 plus a panel-shaped `tasks.board(include_completed=false)` and a lazy Completed fold | same as S2 | panel open ~90 KB, fold waits once | rejected (owner, 2026-12-03) |

S1 is a half fix: the server stops rewriting history but still pays to ship it. S3 is the
cheapest month-one patch, but the board is still one document and every write still
serializes it; it buys time rather than changing the shape. S2 is chosen because it makes
the click path row-shaped while leaving the read surface the owner asked to keep. S2a's
payload saving is real (1.48 MiB -> ~90 KB per open) but it moves the Completed fold's
content behind a second read; the owner chose the instant fold and the whole board.

## 7. Storage

### 7.1 File and schema

One database per session, beside the transcript: `<session_dir>/task_board.sqlite`, with
WAL journaling. `PRAGMA journal_mode=WAL` (persistent), `synchronous=NORMAL` (the current
JSON path does not fsync either), `busy_timeout=5000`. Readers open read-only
(`mode=ro` URI, the pattern `hybrid.py` already uses) and never create the file.

```sql
CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
-- schema_version, board_version, change_seq, board_epoch

CREATE TABLE grp (
  id TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT NOT NULL,
  status TEXT NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE TABLE step (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
  group_id TEXT NOT NULL, turn_at TEXT NOT NULL, turn_id TEXT,
  title TEXT NOT NULL, summary TEXT NOT NULL, ord INTEGER NOT NULL
);
CREATE TABLE q (
  step_id TEXT NOT NULL, ord INTEGER NOT NULL, text TEXT NOT NULL,
  PRIMARY KEY (step_id, ord)
);
CREATE TABLE link (
  step_id TEXT NOT NULL, ord INTEGER NOT NULL, kind TEXT NOT NULL,
  id TEXT NOT NULL, summary TEXT NOT NULL, PRIMARY KEY (step_id, ord)
);
CREATE TABLE rev (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL,
  turn_at TEXT NOT NULL, before TEXT NOT NULL, after TEXT NOT NULL,
  questions TEXT NOT NULL
);
CREATE TABLE unassigned (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, handle TEXT NOT NULL UNIQUE,
  summary TEXT NOT NULL, turn_at TEXT NOT NULL, turn_id TEXT
);
CREATE INDEX grp_status ON grp (status, updated_at DESC);
CREATE INDEX step_group ON step (group_id, ord);
CREATE INDEX link_step ON link (step_id, ord);
CREATE INDEX rev_group ON rev (group_id, turn_at);
```

`rev.before`, `rev.after` and `rev.questions` are JSON text: the shapes `GroupRevision`
already carries, not queried by the application. Step order is `step.ord`; questions and
links keep their list order in `ord`.

### 7.2 The store seam

`load_board(session_dir) -> Board` and `save_board(session_dir, board, *, previous: Board |
None = None)` keep their names and the model's types. Callers do not rebuild a Board from
rows; the store does.

- `load_board` reads every table in four or five ordered queries and constructs the
  dataclasses. It never creates the database. On a synthetic 166-group, 2,040-step fixture
  it measured 27-46 ms p50, while the legacy JSON read of the same fixture measured ~21 ms;
  the whole read is off the click path (once per open, on a worker thread), and the click
  budget is the targeted write (0.47-0.77 ms p50, p95 <= 1.01 ms measured).
- `save_board` with `previous=None` (migration, import, tests) replaces every row in one
  transaction. With `previous` (the post-turn update and the undo fallback), it writes only
  the groups that changed: a group is dirty when its serialized group view, its step id
  sequence, or its revision list changed. The service compares the two in-memory boards group by
  group with a small view comparison (no whole-board serialization). Written per dirty
  group: delete its `grp`/`step`/`q`/`link`/`rev` rows and re-insert them, in one
  transaction; `unassigned` is rewritten whole only when it changed. Measured: 4-7 ms for
  the largest group (60 steps, 114 revisions), against 60 ms for a full row rewrite and
  59 ms for the current JSON save.
- Reader actions get targeted verbs that do not load a Board at all:
  - `ignore_question(session_dir, group_id, step_id, question)` -- remove the
    first matching question, and when the group is `needs_you` and its latest step now asks
    nothing, set `idle`; `updated_at` stays, so the card keeps its place in the order.
  - `set_group_status(session_dir, group_id, status, *, now_ms)` -- set the status and
    `updated_at`.
  Both run in `BEGIN IMMEDIATE` and bump `change_seq`. They must match
  `board.ignore_question` / `board.set_group_status` exactly; a property test runs both
  against the same fixture and asserts equal boards (section 12).
- `reset_board` removes `task_board.sqlite`, `-wal` and `-shm`, and the legacy
  `task_board.json`; the existing Windows retry (`files._held_off`) covers a reader still
  holding the file.
- `copy_board` uses `sqlite3.Connection.backup()` once the SQLite schema is committed.
  During the first migration or after it rolls back, it copies the legacy JSON.

### 7.3 Migration

- A writer (`save_board` or a targeted verb) that finds no schema creates it and, when a
  legacy `task_board.json` is there, imports it -- all in one `BEGIN IMMEDIATE`
  transaction. The import leaves `change_seq` at 0, because it is not a write any client
  saw; the first real write bumps it to 1. The JSON file is left untouched as the
  pre-migration snapshot. A reader that races the import sees no schema and falls back to
  the JSON, so it never adopts an empty board at seq 0.
- A reader with no SQLite schema reads the JSON, as today. Readers never import.
- A JSON file that does not parse is set aside under `.unreadable-<ms>-<id>` and the import
  starts from an empty board, as today. Duplicate group IDs, step IDs, or pending handles
  in a legacy JSON are deduplicated (keeping the first occurrence) both when it is read and
  during import, so what a caller holds is what SQLite's uniqueness constraints can take
  and the write that follows the import does not meet one. A JSON file that cannot be opened at all is left
  where it is and the first write is refused: importing an empty board over it would
  shadow it for every later read. The write rolls back the schema and leaves the
  uninitialized database file in place for the next writer to retry safely.
- When a direct writer (`save_board`, `ignore_question`, `set_group_status`) opens a
  `task_board.sqlite` that SQLite reads as no database at all, or one holding tables this
  build cannot complete (a `meta` table with no `schema_version`, a dropped table), it sets
  the file aside under `.unreadable-<ms>-<id>` and starts a fresh database; `save_board`
  skips re-importing any stale legacy JSON and writes the caller's full board. Readers and
  read-then-write paths (`load_board`, `run_post_turn`, `park_dispatches`) refuse a
  schema-mismatched database, and one they cannot open, with `OSError` rather than silently
  resetting it. A row this build's schema cannot use -- a step of no group, a revision that
  does not parse, a `change_seq` or `board_version` that is not a number -- is left out
  instead, as a question or a link of no step already was, so one damaged row does not
  freeze the session's board; a `change_seq` that is unreadable or missing restarts at 0
  on the next write under a new `board_epoch`, so every client reads the board whole again.
- `load_board` prefers SQLite when both exist.

### 7.4 Concurrency and durability

- One writer per session remains the service's `asyncio.Lock`. SQLite adds cross-process
  safety for the CLI (fork, delete) and the undo fallback: `BEGIN IMMEDIATE` plus
  `busy_timeout`. Schema creation and the legacy import share one transaction, so two
  first writers serialize instead of colliding on a table or on `grp.id`; the WAL switch
  itself is retried briefly, since it can report SQLITE_BUSY before the busy timeout
  applies. After the import, delta writes decide whether a board has been initialized
  inside the write transaction. An already committed change to a different group survives.
  A `previous` that no longer names the groups the database holds was read before another
  writer committed: that write replaces the whole board, so what it announces and what the
  database holds agree.
- WAL readers (the page's scan, a reload with no agent loop) see a consistent snapshot
  without blocking the writer.
- Host board writes run on worker threads so SQLite lock contention leaves the event loop
  responsive. The session write lock covers the transaction and delta announcement, even
  when its caller is cancelled. Whole-board RPC reads and the cross-session scan also
  run on worker threads.

### 7.5 The scan cache stamp

`overview.scan` globs board files and stamps each session so unchanged sessions are not
re-read. Two changes:

- Globbing matches both `task_board.sqlite` and the legacy `task_board.json`.
- For SQLite the stamp reads the database identity and `meta.change_seq`. JSON keeps
  the file mtime. With WAL, the main database file's mtime stays the same on commit
  (measured: unchanged after a
  committed write; the `-wal` file moves instead), so the mtime must not be used.

The stamp stays `(board stamp, registry mtime, transcript mtime)`. `tasks.boards` answers
from a header query (group fields, step count, link set, lineage) rather than from a whole
`Board`, so the page's 10 s poll and the badge's 60 s poll no longer load 3.9 MB per scan.

### 7.6 Branch, fork, delete, undo

- `session.branch` and the CLI `session fork` both call `copy_board`: SQLite backup for a
  migrated board, a file copy for a legacy one.
- Session delete calls `reset_board`, which removes the database and its sidecars.
  `session.clear` with a live board service empties the board in place through
  `service.reset`: the database and its `change_seq` stay, so the counter remains
  monotonic. If the database needs replacement, `service.reset` sets aside an unreadable
  non-database file under `.unreadable-<ms>-<id>` before recreating, preserves any
  still-readable `change_seq`, and emits a new `board_epoch` so clients discard stale
  snapshots even when the sequence restarts. A database this build cannot open, or one
  whose `schema_version` it does not know, may be a newer board: it is left where it is
  and the clear is refused with `OSError` rather than unlinking it. A clear with no
  service falls back to `reset_board`.
- `session.undo` without a live loop (today's fallback at `raven/rpc/methods/session.py`)
  keeps `load_board` + `drop_turns` + `save_board(previous=current)`; with `previous` the
  write stays per-group.
- The in-process service path (`drop_turns`) keeps its lock and now emits a delta.

## 8. Wire

All shapes live in `rpc-schema/openrpc.json` (single source of truth), mirrored in
`raven/rpc/models.py`; both UIs regenerate (`ui-web`: `npm run gen`; `ui-tui`:
`npm run gen:rpc`). Only the web page consumes these; the TUI names
`tasks.board_updated`/`tasks.board_updating` and ignores them, but its generated union
must still be regenerated.

### 8.1 Whole reads

`tasks.board(session_key)` keeps its params and returns the whole board with its version:

```
{ board: TaskBoard,          // every group, every step -- unchanged
  change_seq: int,           // new: the state this answer describes
  board_epoch?: str,         // the SQLite database identity, when present
  lineage: {<run_id>: <run_id>},
  updating: bool }
```

- Capture, sidebar boot, reconnect and the Task Board page's unfolded-card read all use it
  unchanged. This is the base state a delta applies to.
- The 1.48 MiB boot payload is accepted by the 2026-12-03 ruling; on the synthetic
  166-group / 2,040-step fixture the SQLite whole-board read measured 27-46 ms p50
  (vs ~21 ms for the legacy JSON read), running off the click path on a worker thread.

### 8.2 Deltas

Clients that declare `task-board-delta-v1` in `system.hello` receive this delta on
`tasks.board_updated`:

```
{ session_key: str,
  change_seq: int,
  board_epoch?: str,
  upserted_groups: TaskGroup[],       // full groups the write touched
  removed_groups: str[],              // ids the write removed (undo, reset)
  unassigned?: PendingDispatch[],     // present only when the pending list changed
  lineage?: {<run_id>: <run_id>} }    // absent = unchanged
```

For clients that declare the capability, `tasks.ignore_question` and
`tasks.set_group_status` also return the delta. Clients that omit it receive the original
whole-board results and events, and `tasks.board` omits the sequence and epoch.
`tasks.board_updating` is unchanged.

`lineage` is omitted on reader actions: an Ignore or a status change cannot add a run, and
recomputing it costs 17 ms on the measured board. The post-turn write, and any write that
changes a step's dag links (undo, reset), include it.

### 8.3 Client application and ordering

The client tracks the sequence it has applied and the highest sequence it has seen within
each database identity. A delta for a different identity triggers a whole read. Once that
read confirms the replacement, late snapshots and deltas from the replaced database are
discarded. A read failure leaves the sequence floor in place.

- Delta with `change_seq <= appliedSeq`: ignore. This collapses the event and the RPC
  response of one click into one render.
- Delta with `change_seq == appliedSeq + 1` and a board loaded: apply. `appliedSeq` moves.
- Delta with a larger gap (`> appliedSeq + 1`) or no board loaded: do not apply; make sure a
  whole read is in flight. The read answers a state at or after the delta.
- A whole read applies only when its sequence is at least the highest seen for that
  identity. If another read adopted a different identity while the request was in flight,
  the client checks the current database again before adopting another replacement.
- A missed frame (reconnect, a rejected subscription) is healed by the next whole read;
  `system.hello`/reconnect already reloads the session.

## 9. Client

### 9.1 The reducer

`store.applyDelta` upserts groups by id, drops `removed_groups`, replaces `unassigned` and
`lineage` when present, and moves `appliedSeq`. `onBoardUpdated` calls it; `refreshBoard`
seeds the state from a whole read. Ordering inside `board.groups` does not matter: the
panel sorts with `openGroups`/`completedGroups`. The board stays whole, so
`completedGroups`, `unplacedRows`, the Completed fold's count and the desk's empty state
keep their current behavior unchanged.

### 9.2 Optimistic Ignore

`setAside` in `BoardList.tsx` applies the board rule locally before the RPC:

- remove the first question equal to the clicked text from that step;
- when the group is `needs_you` and its latest step now asks nothing, set the group `idle`;
- leave the group's `updated_at` alone: the panel orders cards by it, and a card rising
  to the top for a set-aside would lose the reader's place.

Then it sends `tasks.ignore_question`. On success it applies the returned delta. On refusal it
withdraws that action's local edit and calls `refreshBoard()` to reconcile. This also restores
the question if the read fails. Status changes use the same recovery path.

Two clicks in flight are safe: the writes serialize on the server's lock, and the deltas
carry increasing `change_seq`.

### 9.3 The Task Board page

`boards.readThread` keeps asking `tasks.board` for the whole board. The page's own writes
(`boards.ignoreQuestion`, `boards.setGroupStatus`) apply the returned delta to the sidebar
store when the card's conversation is the open one, re-read the card's thread (one whole
read -- the page is not the hot path, and a whole read cannot drift), then `refresh()` the
cards as today (now a header scan). The page's poll is unchanged.

## 10. Files changed

Backend:

- `raven/agent/task_board/store.py` -- the SQLite store, migration, copy/reset, stamp.
- `raven/agent/task_board/service.py` -- targeted reader verbs, per-group write, delta
  construction.
- `raven/agent/task_board/runner.py` -- pass the pre-update board to the write; collect the
  delta for the event.
- `raven/agent/task_board/overview.py` -- header/count scan, change_seq stamp, lineage for
  the cards.
- `raven/rpc/methods/tasks.py` -- `change_seq` on the whole read; delta results.
- `raven/rpc/methods/session.py` -- the undo fallback uses the per-group write.
- `raven/cli/session_commands.py` -- fork/delete through `copy_board`/`reset_board`
  (signatures unchanged).
- `raven/rpc/models.py`, `rpc-schema/openrpc.json` -- the contract.
- `ui-web/src/rpc/generated.ts`, `ui-tui/src/rpc/generated.ts` -- regenerated.

Frontend:

- `ui-web/src/features/tasks/store.ts` -- delta reducer, `change_seq` ordering, optimistic
  apply, and leaving-conversation reset guards.
- `ui-web/src/features/tasks/BoardList.tsx` -- optimistic Ignore and status updates.
- `ui-web/src/features/tasks/boards.ts` -- delta-aware adopt for the page's writes.
- `ui-web/src/state/ws.ts`, `ui-web/src/state/session/registry.ts` -- pass the next
  conversation key to store reset on switch.
- `ui-web/src/rpc/fixtures/tasks.ts`, `ui-web/scripts/fixture-params.mjs` -- offline
  delta fixtures.

Docs:

- This spec; the board spec's "4. Wire surface" gains the delta shapes and a storage
  paragraph; `CONTEXT.md`'s Task Board entry names the new file and keeps the legacy one as
  the migration source.

## 11. Migration and rollback

- The legacy JSON is never deleted by the migration; it is the pre-migration snapshot and
  the fallback for a reader that has not migrated.
- Downgrade: old code reads the JSON, which is stale after the first post-migration write.
  The `raven sessions board export <id>` command writes JSON to stdout or a path
  so a downgrade or a debugging session can restore it. Open question 2.
- Per-session migration is lazy: a conversation's board is imported the first time it is
  written after the upgrade. Sessions never opened cost nothing.

## 12. Tests and acceptance

Deterministic tests (CI):

- `tests/test_task_board_store.py`: dataclass round trip; import from the JSON fixture;
  reader verb vs pure function equivalence over randomized boards; `save_board(previous)`
  touches only dirty groups (a canary row in an untouched group keeps its value);
  `change_seq` monotonic; a read never creates the database; reset removes db/wal/shm;
  copy equals source; two first writers share one schema and import one legacy board; a
  read during the import answers the legacy board; an unreadable legacy file refuses the
  first write and is imported on the retry.
- `tests/test_task_board_overview.py`: a write moves the stamp although the database file's
  mtime does not; a legacy JSON-only session still appears; the header scan equals the
  whole-board read's cards.
- `tests/test_rpc_tasks_board.py`: `change_seq` on the whole read; delta shape; a reader
  action performs no whole-board read (spy on `load_board`).
- `tests/test_cli_session_commands.py`, `tests/test_task_board_tool.py`: fork/delete/undo.
- `ui-web`: reducer ordering by `change_seq` (contiguous apply, stale drop, gap triggers a
  read, a read older than a seen delta is discarded); optimistic Ignore and rollback; the
  page's writes apply a delta; existing BoardList/TasksPage cases unchanged.
- Contract gates: `tests/test_rpc_schema_match.py`, `tests/test_rpc_contract_shapes.py`,
  `npm run gen:check`, `npm run lint:rpc`.

Budgets, asserted on a synthetic fixture of the measured shape (166 groups, 154 completed):

- a typical delta <= 64 KB (one changed group; the largest group in the fixture is the
  worst case);
- the Ignore handler performs no whole-board read and one write transaction;
- `tasks.boards` warm scan of the six-session home <= 100 ms (a benchmark, generous bound;
  the structural assertion above is the real guard).

Timings recorded here (200 ms -> ~3-10 ms; 59 ms save -> 4-7 ms per group) are from the
2026-12-03 probes and should be re-measured after implementation, not asserted tightly in
CI. On the synthetic fixture above, the whole read measured 27-46 ms p50 (the legacy JSON
read of the same fixture ~21 ms), and the click delta measured 5,699 B typical and 27,257 B
worst (both budgets met).

Manual acceptance:

- On a conversation with a large board, clicking a question's X removes it on the click
  frame; a forced RPC refusal restores it.
- The Completed fold still opens instantly, with no extra read.
- Reload with no agent loop shows the board; branch/fork carries it; delete removes it;
  undo of a turn puts the step back.

## 13. Risks

- **Migration data safety.** Mitigated by the import transaction, the untouched JSON
  snapshot, and the export verb (open question 2).
- **Contract compatibility.** The page declares its delta capability on boot and reconnect.
  A gateway that predates deltas still supplies the whole board, and the page can apply it.
  A client that does not declare delta support keeps the original wire format.
- **Reducer drift.** Mitigated by `change_seq`, whole-read healing, and the store/pure
  equivalence tests.
- **A delta arriving before the first whole read.** Handled by the ordering rules: it is
  not applied, and the read that follows answers a state at or after it.
- **Shared-filesystem WAL.** The measured fsync is 3 ms on the owner's disk, but vePFS has
  stalled before; `busy_timeout` and a copy/restore test cover the failure mode. A network
  filesystem that breaks POSIX locking would surface as a `database is locked` refusal, not
  silent corruption.
- **Windows file removal.** A reader may hold the database open; reset keeps the existing
  retry helper.
- **Scan stamp.** Reading `change_seq` per session adds one indexed lookup per scan; a wrong
  stamp only costs a re-read, never a wrong card.

## 14. Decisions (owner, 2026-12-03)

1. Ship `raven sessions board export <id>` for downgrade and debugging: yes.
2. Cap or archive completed groups in this change: no. Once writes are row-shaped and
   events are deltas, board size no longer matters to the click; a cap needs its own
   product decision (the page, recall and undo all read completed history).
3. One database per session: yes. Branch/fork/delete stay file operations, and the board
   travels with its transcript.
