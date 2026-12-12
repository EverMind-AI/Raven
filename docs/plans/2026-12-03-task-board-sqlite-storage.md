# Task Board SQLite storage and delta updates Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make an Ignore, Mark completed or Reopen on a large Task Board cost a row-sized
write and a one-group event, while `tasks.board` keeps returning the whole board.

**Architecture:** The board moves from one JSON document per session to one SQLite database
per session (WAL). Reader actions run targeted SQL transactions; the post-turn update writes
only the groups it changed; every write announces a delta (`upserted_groups` +
`removed_groups` + `change_seq`) instead of the whole board, and the web client applies it by
`change_seq` and renders the reader's action optimistically.

**Tech Stack:** Python 3.12+ (`sqlite3`, `asyncio.to_thread`), pytest (asyncio auto),
loguru; TypeScript + React (vite/vitest) in `ui-web`; OpenRPC codegen for both UIs; `uv`.

**Spec:** `docs/specs/2026-12-03-task-board-sqlite-storage-design.md`

## Global Constraints

- Worktree: `.claude/worktrees/task_board_sqlite_storage`, branch
  `feat/task_board_sqlite_storage`. Base is confirmed with the owner before cutting
  (AGENTS.md 2.2; default `origin/main`). Never edit the main checkout.
- Tests: `uv run --frozen --all-extras pytest ...`, never bare `pytest`, never `-n` above 2.
- No commit and no push without the owner's word (AGENTS.md 3.4). Every task ends at a green
  checkpoint; the "Checkpoint" step is where a commit would go once authorized.
- The board model's rules and the post-turn instruction do not change. `apply_update`,
  `apply_carry`, `drop_turns`, `ignore_question`, `set_group_status` stay as they are.
- `rpc-schema/openrpc.json` is the contract's single source; `raven/rpc/models.py` mirrors
  it. Never hand-edit `ui-web/src/rpc/generated.ts` or `ui-tui/src/rpc/generated.ts`; run
  `npm run gen --prefix ui-web` and `npm run gen:rpc --prefix ui-tui`.
- All source and comments in English (AGENTS.md 1). Match surrounding comment density; add
  a comment only for a non-obvious "why".
- Test names follow the existing `tests/test_task_board_*.py` and
  `tests/test_rpc_tasks_board.py` files; the CLI change updates
  `tests/test_cli_session_commands.py` (AGENTS.md 5.4).
- One database per session, named `task_board.sqlite`; `task_board.json` is the legacy
  migration source and is never deleted by migration.
- `tasks.board` keeps returning the whole board. No `include_completed` parameter and no
  lazy Completed fold (owner ruling, 2026-12-03).
- The board export verb is `raven sessions board export <id>`; completed groups are not
  capped or archived in this change (owner ruling, 2026-12-03).

## Review Focus

1. A reader action on a session whose board is still only `task_board.json`: the first write
   imports it, the delta names the changed group, and `change_seq` starts at 1 -- not at 2,
   and not re-imported on the next write. Test in Tasks 1 and 3.
2. A delta that arrives with no whole board loaded, or while the first whole read is in
   flight: it is not applied to nothing and not lost; the read answers a state at or after
   it. Test in Task 8.
3. `session.clear` (service reset) and undo keep `change_seq` monotonic. A recreated
   database starting at 1 would be ignored by an open page still holding seq 57. Test in
   Tasks 1, 3 and 7.
4. WAL means the database file's mtime does not move on commit: the Task Board page's cache
   stamp must use `meta.change_seq`, or the page shows a stale card. Test in Task 5.
5. The per-group dirty detector must catch an undo that restores `updated_at` to its
   previous value but removes a step or a revision. Test in Task 1.

---

### Task 0: Worktree, branch and baseline

**Files:** none.

**Interfaces:** none.

- [ ] **Step 1: Confirm the base with the owner and cut the worktree**

Ask which base to cut from; default `origin/main`. Then:

```bash
git fetch origin main
git rev-parse origin/main   # cite this SHA in the report
git worktree add -b feat/task_board_sqlite_storage \
  .claude/worktrees/task_board_sqlite_storage origin/main
```

- [ ] **Step 2: Build the worktree's own environment**

Run inside the worktree:

```bash
uv sync --frozen --all-extras
```

Do not run pytest through the main checkout's venv with `PYTHONPATH` (it makes the node
digest tests import the wrong tree).

- [ ] **Step 3: Record the baseline**

```bash
uv run --frozen --all-extras pytest -q -n 2 \
  tests/test_task_board_store.py tests/test_task_board_runner.py \
  tests/test_task_board_overview.py tests/test_task_board_tool.py \
  tests/test_rpc_tasks_board.py tests/test_cli_session_commands.py
npm test --prefix ui-web -- src/features/tasks/store.board.test.ts \
  src/features/tasks/BoardList.test.tsx src/features/tasks/boards.test.ts
npm run type-check --prefix ui-web
```

Record any pre-existing failure before changing code; do not "fix" an unrelated one.

- [ ] **Step 4: Checkpoint (no commit)**

---

### Task 1: SQLite store -- schema, reads, writes and migration

**Files:**
- Modify: `raven/agent/task_board/store.py` (the whole file)
- Test: `tests/test_task_board_store.py`

**Interfaces:**
- Consumes: `Board`, `TaskGroup`, `ProgressStep`, `TaskLink`, `GroupRevision`, `Pending`,
  `board_to_dict`, `board_from_dict` from `raven/agent/task_board/board.py`.
- Produces (used by Tasks 2, 3, 5, 6, 7):
  - `BOARD_DB_FILENAME = "task_board.sqlite"`
  - `LEGACY_BOARD_FILENAME = "task_board.json"` (renamed from `BOARD_FILENAME`; update every
    importer: `raven/agent/task_board/overview.py`, `tests/test_task_board_store.py`,
    `tests/test_task_board_tool.py`, `tests/test_task_board_files.py`,
    `tests/test_task_board_runner.py`, `tests/test_task_board_turn.py`,
    `tests/test_acp_methods.py`, `tests/test_rpc_tasks_board.py`,
    `tests/test_cli_session_commands.py`)
  - `@dataclass(frozen=True) class WriteResult: change_seq: int; upserted: tuple[str, ...];
    removed: tuple[str, ...]; unassigned_changed: bool`
  - `load_board(session_dir: Path) -> Board`
  - `load_board_with_seq(session_dir: Path) -> tuple[Board, int]`
  - `save_board(session_dir: Path, board: Board, *, previous: Board | None = None) -> WriteResult`
  - `read_change_seq(session_dir: Path) -> int`
  - `copy_board(src: Path, dst: Path) -> None` (signature unchanged)

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_task_board_store.py` (reuse `_one_group` and add two local helpers:
`_write_legacy(path, board)` writes `board_to_dict(board, revisions=True)` to
`LEGACY_BOARD_FILENAME` with `indent=1`; `_two_groups()` returns
`Board([_one_group().groups[0], TaskGroup("g_b", "Fix bug B", "second", "idle", 1, 1)], [])`.
Add `copy`, `sqlite3`, `GroupRevision`, `BOARD_DB_FILENAME`, `LEGACY_BOARD_FILENAME`,
`WriteResult`, `load_board_with_seq` and `store` to the imports):

```python
def test_the_board_round_trips_through_sqlite(tmp_path):
    board = _one_group(status="needs_you")
    save_board(tmp_path, board)
    assert (tmp_path / BOARD_DB_FILENAME).is_file()
    assert not (tmp_path / LEGACY_BOARD_FILENAME).exists()
    assert board_to_dict(load_board(tmp_path), revisions=True) == board_to_dict(board, revisions=True)
    assert load_board_with_seq(tmp_path)[1] == 1

def test_a_legacy_board_reads_and_starts_at_seq_zero(tmp_path):
    board = _one_group(status="needs_you")
    _write_legacy(tmp_path, board)
    assert board_to_dict(load_board(tmp_path), revisions=True) == board_to_dict(board, revisions=True)
    assert load_board_with_seq(tmp_path)[1] == 0
    assert not (tmp_path / BOARD_DB_FILENAME).exists()

def test_the_first_write_imports_the_legacy_board_and_bumps_once(tmp_path):
    before = _one_group(status="needs_you")
    _write_legacy(tmp_path, before)
    gid = before.groups[0].id
    after = copy.deepcopy(before)
    after.groups[0].title = "Renamed"
    after.groups[0].updated_at = 20
    result = save_board(tmp_path, after, previous=before)
    assert result == WriteResult(1, (gid,), (), False)
    assert (tmp_path / LEGACY_BOARD_FILENAME).is_file()   # the snapshot stays
    assert load_board(tmp_path).groups[0].title == "Renamed"
    assert load_board_with_seq(tmp_path)[1] == 1

def test_save_board_with_previous_rewrites_only_changed_groups(tmp_path):
    two = _two_groups()          # helper: one board with g_a and g_b
    save_board(tmp_path, two)
    with sqlite3.connect(tmp_path / BOARD_DB_FILENAME) as conn:
        conn.execute("UPDATE grp SET title = 'canary' WHERE id = 'g_a'")
    after = copy.deepcopy(two)
    after.groups[1].updated_at = 30
    after.groups[1].steps.append(ProgressStep("s_new", "T2", None, "later", "more", [], []))
    result = save_board(tmp_path, after, previous=two)
    assert result.upserted == ("g_b",)
    assert load_board(tmp_path).groups[0].title == "canary"   # untouched row survived
    assert load_board(tmp_path).groups[1].steps[-1].id == "s_new"

def test_a_restored_updated_at_does_not_hide_an_undo(tmp_path):
    before = _one_group(status="needs_you")
    save_board(tmp_path, before)   # first write; seq == 1
    gid = before.groups[0].id
    with sqlite3.connect(tmp_path / BOARD_DB_FILENAME) as conn:
        conn.execute("UPDATE grp SET title = 'canary' WHERE id = ?", (gid,))
    with_revision = copy.deepcopy(before)
    with_revision.groups[0].revisions.append(GroupRevision("T1", {"title": "x"}, {"title": "y"}))
    # `previous` is the board WITH the revision; `before` is the restored one. The two
    # have the same updated_at and step ids, so only the revision count marks the change.
    result = save_board(tmp_path, before, previous=with_revision)
    assert result.upserted == (gid,)
    assert load_board(tmp_path).groups[0].title == "Fix bug A"   # the canary was rewritten

def test_reset_board_removes_the_database_and_sidecars(tmp_path):
    save_board(tmp_path, _one_group())
    reset_board(tmp_path)
    assert not (tmp_path / BOARD_DB_FILENAME).exists()
    assert not (tmp_path / f"{BOARD_DB_FILENAME}-wal").exists()
    assert not (tmp_path / f"{BOARD_DB_FILENAME}-shm").exists()

def test_copy_board_copies_a_database_that_is_open(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    save_board(src, _one_group())
    conn = sqlite3.connect(src / BOARD_DB_FILENAME)   # a reader holding it open
    try:
        copy_board(src, dst)
    finally:
        conn.close()
    assert board_to_dict(load_board(dst), revisions=True) == board_to_dict(load_board(src), revisions=True)

def test_a_reader_never_creates_the_database(tmp_path):
    assert load_board(tmp_path).groups == []
    assert not (tmp_path / BOARD_DB_FILENAME).exists()
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
uv run --frozen --all-extras pytest -q tests/test_task_board_store.py -k "sqlite or legacy or rewrites_only or restored_updated or reset_board_removes or copies_a_database or reader_never"
```

Expected: FAIL (`BOARD_DB_FILENAME` / `WriteResult` not importable).

- [ ] **Step 3: Implement the store**

In `raven/agent/task_board/store.py`:

- Schema exactly as the spec's 7.1 (tables `meta`, `grp`, `step`, `q`, `link`, `rev`,
  `unassigned`; indexes `grp_status`, `step_group`, `link_step`, `rev_group`).
- `_connect_ro(path)`: `sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)`
  with `row_factory = sqlite3.Row`.
- `_open_writer(session_dir)`: connect read-write, set `journal_mode=WAL`,
  `synchronous=NORMAL`, `busy_timeout=5000`, create the schema if `meta` lacks
  `schema_version`, and call `_import_legacy_once`:
  - when `LEGACY_BOARD_FILENAME` exists, `meta.imported` is absent, and `grp` is empty:
    insert every row of `board_from_dict(json.loads(...))`, set `meta.imported=1`, commit.
  - the import never bumps `change_seq`; `meta.change_seq` starts at 0.
- `load_board`: if the database file exists, read it; otherwise read the legacy JSON (or
  an empty board). Never write.
- `load_board_with_seq`: same, returning 0 for JSON.
- `save_board(previous=None)`: full rewrite of every table in one `BEGIN IMMEDIATE`, bump
  `change_seq`, commit. With `previous`: compute
  `view(g) = board_to_dict(Board([g], []))["groups"][0]`; a group is dirty when its view
  differs from the previous group's view, when its step id tuple differs, or when its
  revision count differs. Removed ids are `previous` ids absent from `board`. A dirty group
  is deleted and re-inserted (its `grp`/`step`/`q`/`link`/`rev` rows); `unassigned` is
  rewritten only when `board.unassigned != previous.unassigned`; bump `change_seq` in the
  same transaction.
- `read_change_seq`: `meta.change_seq` when the database exists, else 0; read-only.
- `copy_board`: if the source database exists, `src_conn.backup(dst_conn)` after removing
  the destination database and its sidecars; else copy a legacy JSON if present.
- `reset_board`: `files.remove` the database, `-wal`, `-shm`, and the legacy JSON.
- Keep `remove_embeddings` unchanged.
- Keep the module docstring's Windows note accurate for the new files.

- [ ] **Step 4: Run the store tests to verify they pass**

```bash
uv run --frozen --all-extras pytest -q tests/test_task_board_store.py
```

Expected: PASS. Update the pre-existing file-store tests that assert
`[BOARD_FILENAME]` after `save_board` to assert `[BOARD_DB_FILENAME]`, and the
unreadable-JSON tests to keep writing the legacy file.

- [ ] **Step 5: Checkpoint (no commit)**

---

### Task 2: Targeted reader verbs, `load_group` and the scan summary

**Files:**
- Modify: `raven/agent/task_board/store.py`
- Test: `tests/test_task_board_store.py`

**Interfaces:**
- Consumes: Task 1's connection helpers and `WriteResult`.
- Produces (used by Tasks 3, 5):
  - `ignore_question(session_dir: Path, group_id: str, step_id: str, question: str, *, now_ms: int) -> WriteResult`
    -- raises `KeyError` for an unknown group or step; a question the step no longer lists
    changes nothing and returns `upserted=()` with the current seq.
  - `set_group_status(session_dir: Path, group_id: str, status: str, *, now_ms: int) -> WriteResult`
    -- raises `KeyError` for an unknown group; `status` must be `completed` or `idle`.
  - `load_group(session_dir: Path, group_id: str) -> TaskGroup | None`
  - `@dataclass(frozen=True) class ScanGroup: id; title; summary; status; created_at;
    updated_at; events: int; links: tuple[tuple[str, str], ...]`
  - `@dataclass(frozen=True) class ScanBoard: groups: tuple[ScanGroup, ...];
    dag_runs: tuple[str, ...]` -- `dag_runs` is sorted and deduped.
  - `scan_board(session_dir: Path) -> ScanBoard | None` -- `None` for an empty board.
  - `board_stamp(session_dir: Path) -> tuple[str, int]` -- `("db", change_seq)` or
    `("json", mtime_ns)`.

- [ ] **Step 1: Write the failing tests**

```python
def test_ignore_question_rows_match_the_pure_function(tmp_path):
    board = _one_group(status="needs_you")          # ASKED has two questions
    save_board(tmp_path, board)
    gid, sid = board.groups[0].id, board.groups[0].steps[0].id
    expected = ignore_question(copy.deepcopy(board), gid, sid, "Which fix should I apply?", now_ms=99)
    result = store.ignore_question(tmp_path, gid, sid, "Which fix should I apply?", now_ms=99)
    assert result.upserted == (gid,)
    assert board_to_dict(load_board(tmp_path)) == board_to_dict(expected)

def test_ignoring_the_last_question_puts_the_group_idle(tmp_path):
    # set aside both questions, compare with two calls to the pure function

def test_set_group_status_rows_match_the_pure_function(tmp_path):
    # compare `store.set_group_status` with `set_group_status(board, gid, "completed", now_ms=9)`

def test_an_unknown_group_or_step_raises_key_error(tmp_path):
    # both verbs raise KeyError, and the database is unchanged

def test_a_no_op_ignore_keeps_the_change_seq(tmp_path):
    # ignoring an absent question returns upserted=() and the same change_seq

def test_load_group_reads_one_group(tmp_path):
    # equals the matching group of load_board

def test_scan_board_matches_a_whole_load(tmp_path):
    board = _one_group(status="needs_you")          # its step places SPAWN, asks two
    save_board(tmp_path, board)
    summary = store.scan_board(tmp_path)
    assert [(g.id, g.title, g.status, g.events) for g in summary.groups] == [
        (g.id, g.title, g.status, len(g.steps)) for g in board.groups
    ]
    assert {link for g in summary.groups for link in g.links} == {
        (t.kind, t.id) for g in board.groups for s in g.steps for t in s.tasks
    }
    assert summary.dag_runs == tuple(sorted(
        {t.id for g in board.groups for s in g.steps for t in s.tasks if t.kind == "dag"}
    ))

def test_scan_board_reads_a_legacy_session(tmp_path):
    # _write_legacy then scan_board returns the same summary

def test_reader_verbs_never_create_the_database(tmp_path):
    # calling scan_board / load_group on an empty dir leaves no task_board.sqlite
```

Use `from raven.agent.task_board import store` and the existing pure-function imports.

- [ ] **Step 2: Run the tests to verify they fail**

```bash
uv run --frozen --all-extras pytest -q tests/test_task_board_store.py -k "rows_match or last_question or unknown_group or no_op_ignore or load_group or scan_board or reader_verbs"
```

Expected: FAIL (functions do not exist).

- [ ] **Step 3: Implement the verbs and the scan**

- `ignore_question`: one `BEGIN IMMEDIATE`: select the group's status and the step's
  questions ordered by `ord`; raise `KeyError` if either is absent; if the question is not
  in the list, roll back with no bump; otherwise delete the first matching row, renumber
  the remaining `ord`s, and when the group is `needs_you` and its latest step (by `ord`)
  now has no questions, set `status='idle'`; set `updated_at=now_ms`; bump `change_seq`;
  commit; return `WriteResult(seq, (group_id,), (), False)`.
- `set_group_status`: same shape, `UPDATE grp SET status=?, updated_at=?`.
- `load_group`: one query for `grp`, its `step`s, then `q` and `link` rows per step; build
  the dataclasses in order.
- `scan_board`: one query for `grp`, one `SELECT group_id, COUNT(*) FROM step GROUP BY
  group_id`, one `SELECT step.group_id, link.kind, link.id FROM step JOIN link ...`, one
  `SELECT DISTINCT id FROM link WHERE kind='dag'`; dedupe links per group. Legacy fallback
  adapts `load_board`.
- `board_stamp` as above; it must not create the database.

- [ ] **Step 4: Run the tests to verify they pass**

```bash
uv run --frozen --all-extras pytest -q tests/test_task_board_store.py
```

- [ ] **Step 5: Checkpoint (no commit)**

---

### Task 3: The service emits deltas and writes per group

**Files:**
- Modify: `raven/agent/task_board/service.py`
- Test: `tests/test_rpc_tasks_board.py`

**Interfaces:**
- Consumes: Tasks 1-2's store functions; `board_to_dict`, `Board` from `board.py`.
- Produces (used by Tasks 4 and 6):
  - `TaskBoardService.write(session_key: str, board: Board, *, previous: Board | None = None) -> dict[str, Any]`
    -- writes, builds and announces the delta, returns it.
  - `TaskBoardService.ignore_question(session_key: str, group_id: str, step_id: str, question: str) -> dict[str, Any]`
  - `TaskBoardService.set_status(session_key: str, group_id: str, status: str) -> dict[str, Any]`
  - The delta shape (same keys everywhere):
    `{session_key, change_seq, upserted_groups, removed_groups, unassigned?, lineage?}`.
    `upserted_groups` are full `TaskGroup` dicts built with
    `board_to_dict(Board(upserted, []))["groups"]`; `unassigned` uses
    `board_to_dict(Board([], board.unassigned))["unassigned"]`.

- [ ] **Step 1: Write the failing tests**

The handlers still return whole boards until Task 6, so these tests drive the **service**
directly (`loop.task_board`). Extract the asking board from the existing
`test_ignore_question_writes_and_emits_the_event` into a `_asking_board()` helper in the
same file (an `apply_update` step with `status="needs_you"` and
`questions=["Which fix?", "Clear the session too?"]`).

In `tests/test_rpc_tasks_board.py`:

```python
async def test_an_ignore_answers_and_announces_the_same_delta(workspace):
    loop = _Loop(workspace)
    board = _asking_board()                       # the helper from the existing ignore test
    save_board(_dir(workspace), board)
    gid = board.groups[0].id
    sid = board.groups[0].steps[-1].id

    answer = await loop.task_board.ignore_question(KEY, gid, sid, "Which fix?")

    assert set(answer) == {"session_key", "change_seq", "upserted_groups", "removed_groups"}
    assert answer["session_key"] == KEY and answer["change_seq"] == 1
    assert [g["id"] for g in answer["upserted_groups"]] == [gid]
    assert answer["removed_groups"] == []
    event = loop.heard[0]["payload"]
    assert event["change_seq"] == answer["change_seq"]
    assert "board" not in event
    assert event["upserted_groups"] == answer["upserted_groups"]
    assert load_board(_dir(workspace)).groups[0].steps[-1].questions == ["Clear the session too?"]

async def test_ignoring_a_question_the_step_no_longer_lists_announces_nothing(workspace):
    # first ignore writes + announces; the second returns upserted_groups == [] with the same
    # change_seq, and loop.heard still holds exactly one tasks.board_updated

async def test_set_status_answers_a_delta(workspace):
    # status completed: one upserted group, change_seq 1, no whole board in the event

async def test_reset_keeps_the_change_seq_moving(workspace):
    # write once (seq 1), service.reset(KEY); the announced delta removes the group and its
    # change_seq is 2; the database file still exists

async def test_a_reader_action_does_not_load_the_whole_board(workspace, monkeypatch):
    import raven.agent.task_board.service as service_module

    loop = _Loop(workspace)
    board = _asking_board()
    save_board(_dir(workspace), board)
    gid, sid = board.groups[0].id, board.groups[0].steps[-1].id

    def boom(*_args, **_kwargs):
        raise AssertionError("a reader action read the whole board")

    monkeypatch.setattr(service_module, "load_board", boom)
    await loop.task_board.ignore_question(KEY, gid, sid, "Which fix?")
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
uv run --frozen --all-extras pytest -q tests/test_rpc_tasks_board.py -k "delta or no_longer_lists or reset_keeps"
```

Expected: FAIL (answer has `board`, no `change_seq`).

- [ ] **Step 3: Implement**

- Replace `write`'s body: `result = save_board(dir, board, previous=previous)`; build the
  delta; call a new `_announce_board(payload)` that owns the existing sink try/except.
  Every `write` includes `lineage` (it is the post-turn/undo/reset path, not a click).
- `ignore_question`: hold `self.lock`; `result = store.ignore_question(...)`; if
  `result.upserted`, load the group with `load_group` and build the delta (no `lineage`);
  add the note as today; announce only when `result.upserted`; return the delta either way
  (`upserted_groups=[]`, current seq for a no-op). `KeyError` propagates.
- `set_status`: validate `status` against `READER_STATUSES` first (same error); load the
  group first for the needs_you -> idle note; call `store.set_group_status`; build the delta;
  add the note; announce; return.
- `reset`: keep the lock, `save_notes([])`, `remove_embeddings`, then
  `await self.write(session_key, Board([], []), previous=self.load(session_key))` -- do
  **not** call `reset_board` (that deletes the file and restarts `change_seq` at 1). After
  the write, remove the legacy `task_board.json` if it is still there, so a later session
  delete cannot resurrect the pre-migration snapshot as that conversation's board.
- `drop_turns`: `await self.write(session_key, kept, previous=board)`.

- [ ] **Step 4: Run the tests**

```bash
uv run --frozen --all-extras pytest -q tests/test_rpc_tasks_board.py tests/test_task_board_tool.py
```

Update the existing whole-board assertions in these files to the delta shape. `tasks_board`
still returns the whole board, so its tests keep working once the handler follows in Task 6;
until then fix only the event/result assertions this task changes.

- [ ] **Step 5: Checkpoint (no commit)**

---

### Task 4: The runner passes the pre-update board

**Files:**
- Modify: `raven/agent/task_board/runner.py` (the three `service.write` call sites)
- Test: `tests/test_task_board_runner.py`

**Interfaces:**
- Consumes: `TaskBoardService.write(..., previous=...)` from Task 3.
- Produces: post-turn events carry only the groups the update touched.

- [ ] **Step 1: Write the failing test**

In `tests/test_task_board_runner.py`:

```python
async def test_an_accepted_update_announces_only_the_touched_group(tmp_path):
    service = _service(tmp_path)
    heard = []
    async def sink(conversation, event): heard.append(event)
    service.set_sink(sink)
    await _run(service, Scripted(GOOD))
    payload = next(e["payload"] for e in heard if e["type"] == "tasks.board_updated")
    assert payload["change_seq"] == 1
    assert [g["title"] for g in payload["upserted_groups"]] == ["Fix bug A"]
    assert payload["removed_groups"] == []
    assert "board" not in payload
```

- [ ] **Step 2: Run it to verify it fails**

```bash
uv run --frozen --all-extras pytest -q tests/test_task_board_runner.py -k "touched_group"
```

Expected: FAIL (`board` is present / `upserted_groups` is missing).

- [ ] **Step 3: Implement**

At `_run_post_turn`'s accepted path, the parked path and `park_dispatches`, pass
`previous=board` to `service.write`. No other behavior changes.

- [ ] **Step 4: Run the runner tests**

```bash
uv run --frozen --all-extras pytest -q tests/test_task_board_runner.py
```

- [ ] **Step 5: Checkpoint (no commit)**

---

### Task 5: The Task Board page reads headers, not whole boards

**Files:**
- Modify: `raven/agent/task_board/overview.py`
- Test: `tests/test_task_board_overview.py`

**Interfaces:**
- Consumes: `store.scan_board`, `store.board_stamp` from Task 2; `descendants` from
  `raven/agent/task_board/lineage.py`.
- Produces: `overview.Session` with `groups: tuple[ScanGroup, ...]` and
  `dag_runs: tuple[str, ...]`; `scan`/`answer` signatures unchanged.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_write_invalidates_the_scan_cache_although_the_db_mtime_does_not(tmp_path, monkeypatch):
    session_dir = _session(tmp_path, "a", _group("g_a", "idle"))
    reads = []
    original = overview._read_session
    def counting(*args, **kwargs):
        reads.append(args[0]); return original(*args, **kwargs)
    monkeypatch.setattr(overview, "_read_session", counting)
    scan(tmp_path)
    save_board(session_dir, Board([_group("g_a", "idle", updated=99)], []))
    scan(tmp_path)
    assert len(reads) == 2

def test_a_legacy_only_session_still_appears(tmp_path):
    # add a local _write_legacy(path, board) helper (same as the store test's); _session
    # writes task_board.json through it; scan() finds the session and its card

def test_the_header_scan_answers_the_same_cards_as_a_whole_board(tmp_path):
    # build two sessions, one with a linked dag and lineage; compare answer(scan(...)) with
    # the cards derived from load_board directly (a small local reference builder)
```

Update `_session` and any test that reads `Session.groups[i].steps` to the summary shape
(`events`, `links`).

- [ ] **Step 2: Run to verify failure**

```bash
uv run --frozen --all-extras pytest -q tests/test_task_board_overview.py -k "invalidates or legacy_only or header_scan"
```

- [ ] **Step 3: Implement**

- `_read_session`: `summary = store.scan_board(session_dir)`; `None` or no groups -> skip;
  `lineage = descendants(session_dir, summary.dag_runs)`; build `Session`.
- `scan`: glob both `task_board.sqlite` and `task_board.json`, dedupe by session dir with the
  database winning; stamp `(store.board_stamp(session_dir), registry mtime, transcript
  mtime)`.
- `_runs`: `group.links` in place of the step walk; `answer`: `events=group.events`.

- [ ] **Step 4: Run the tests**

```bash
uv run --frozen --all-extras pytest -q tests/test_task_board_overview.py tests/test_rpc_tasks_board.py -k "boards or overview or header or cache"
```

- [ ] **Step 5: Checkpoint (no commit)**

---

### Task 6: The wire contract -- `change_seq` and the delta results

**Files:**
- Modify: `raven/rpc/models.py`, `rpc-schema/openrpc.json`, `raven/rpc/methods/tasks.py`
- Regenerate: `ui-web/src/rpc/generated.ts`, `ui-tui/src/rpc/generated.ts`
- Test: `tests/test_rpc_tasks_board.py`, `tests/test_rpc_schema_match.py`,
  `tests/test_rpc_contract_shapes.py`

**Interfaces:**
- Consumes: the service deltas (Task 3) and `load_board_with_seq` (Task 1).
- Produces:
  - `TasksBoardResult` gains `change_seq: int` (required).
  - `TasksIgnoreQuestionResult`, `TasksSetGroupStatusResult` and
    `TasksBoardUpdatedPayload` are the delta shape:
    `{session_key, change_seq, upserted_groups: TaskGroup[], removed_groups: string[],
    unassigned?: PendingDispatch[], lineage?: {string: string}}`.
    The openrpc result schemas are inline objects (the UI codegen does not resolve a
    root-level `$ref` for method results); the payload component is its own object.
  - `tasks.board` returns whole board + lineage + updating + change_seq; the handler runs
    `load_board_with_seq` and `board_lineage` in `asyncio.to_thread`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_tasks_board_answers_the_change_seq(workspace):
    save_board(_dir(workspace), _board())          # seq 1
    answer = await tasks_board({"session_key": KEY}, agent_loop_factory=lambda: _Loop(workspace))
    assert answer["change_seq"] == 1
    assert answer["board"]["groups"][0]["title"] == "Fix bug A"

async def test_an_empty_conversation_answers_seq_zero(workspace):
    assert (await tasks_board({"session_key": "web:none"}, agent_loop_factory=lambda: _Loop(workspace)))["change_seq"] == 0
```

And assert `TasksIgnoreQuestionResult.model_validate(answer)` on a real handler answer.

- [ ] **Step 2: Run to verify failure**

```bash
uv run --frozen --all-extras pytest -q tests/test_rpc_tasks_board.py -k "change_seq"
```

- [ ] **Step 3: Implement the contract and handlers**

- `models.py`: add `change_seq` to `TasksBoardResult`; define the delta fields on the three
  result models (a shared base class is fine, mirroring the inline schemas).
- `openrpc.json`: add `change_seq` to `TasksBoardResult` (required); replace `board`/`lineage`
  in the three delta shapes; keep `result.name` values as they are; update the method
  descriptions that say "announces the write as tasks.board_updated".
- `tasks.py`: `tasks_board` uses `load_board_with_seq` and `board_lineage` in
  `asyncio.to_thread`; `_board_answer` gains `change_seq`; `tasks_ignore_question` and
  `tasks_set_group_status` return the service's delta unchanged.
- Run `npm run gen --prefix ui-web` and `npm run gen:rpc --prefix ui-tui`.

- [ ] **Step 4: Run the contract gates**

```bash
uv run --frozen --all-extras pytest -q tests/test_rpc_tasks_board.py \
  tests/test_rpc_schema_match.py tests/test_rpc_contract_shapes.py
npm run gen:check --prefix ui-web
npm run lint:rpc --prefix ui-tui
```

- [ ] **Step 5: Checkpoint (no commit)**

---

### Task 7: Undo, clear, delete and the board export verb

**Files:**
- Modify: `raven/rpc/methods/session.py` (the undo fallback), `raven/cli/session_commands.py`
- Test: `tests/test_rpc_tasks_board.py`, `tests/test_cli_session_commands.py`

**Interfaces:**
- Consumes: `save_board(..., previous=)` (Task 1); `service.reset` (Task 3).
- Produces: `raven sessions board export <id> [-o PATH]`; clear keeps the database and its
  `change_seq`; delete removes the files.

- [ ] **Step 1: Write the failing tests**

```python
def test_undo_without_a_loop_writes_only_the_undone_group(tmp_path, ...):
    # save a two-group board; set g_a's title to 'canary' in the DB; run session_undo's
    # fallback (agent_loop_factory=None); assert g_a is still 'canary'

def test_clear_keeps_the_database_and_the_seq(tmp_path, ...):
    # service.reset(): the DB file still exists, change_seq increases, the board is empty

def test_board_export_prints_the_board_json(tmp_path, ...):
    # CliRunner on session_app: "board export <key>" prints parseable JSON with the title

def test_board_export_writes_the_output_file(tmp_path, ...):
    # -o path: the file parses; stdout is a confirmation

def test_board_export_refuses_an_unknown_session(tmp_path, ...):
    # exit code 1

def test_fork_carries_the_sqlite_board(tmp_path, ...):
    # session fork: the child's task_board.sqlite reads the same board as the parent's

def test_delete_removes_the_sqlite_board_and_sidecars(tmp_path, ...):
    # session delete: no task_board.sqlite / -wal / -shm left in the session dir
```

- [ ] **Step 2: Run to verify failure**

```bash
uv run --frozen --all-extras pytest -q tests/test_cli_session_commands.py -k "board_export"
uv run --frozen --all-extras pytest -q tests/test_rpc_tasks_board.py -k "undo_without or clear_keeps"
```

- [ ] **Step 3: Implement**

- `session_undo`'s no-loop fallback: `save_board(directory, kept, previous=current)`. The
  change check stays as it is.
- `session_commands.py`: `board_app = typer.Typer(help="Inspect a session's Task Board.",
  no_args_is_help=True)`; `session_app.add_typer(board_app, name="board")`; command
  `export` with `id_or_prefix` and `--output/-o`. Resolve with `resolve_session`, load with
  `load_board`, print `json.dumps(board_to_dict(board, revisions=True), ensure_ascii=False,
  indent=1)` raw (`typer.echo`) or write it to the path; a failed resolution exits 1.
- Keep `reset_board` for session delete and for the no-service clear path; `service.reset`
  keeps the file (Task 3).

- [ ] **Step 4: Run the tests**

```bash
uv run --frozen --all-extras pytest -q tests/test_cli_session_commands.py tests/test_rpc_tasks_board.py
```

- [ ] **Step 5: Checkpoint (no commit)**

---

### Task 8: The web store applies deltas by `change_seq`

**Files:**
- Modify: `ui-web/src/features/tasks/store.ts`, `ui-web/src/features/tasks/types.ts`,
  `ui-web/src/features/tasks/source.ts`
- Test: `ui-web/src/features/tasks/store.board.test.ts`

**Interfaces:**
- Consumes: generated `TasksBoardResult.change_seq` and the delta results (Task 6).
- Produces (used by Tasks 9-10):
  - `store.onBoardUpdated(p)` takes the delta.
  - `store.refreshBoard()` adopts a whole read only when `change_seq >= maxSeenSeq`.
  - `store.applyDelta(p)` is exported for the page's own writes.

- [ ] **Step 1: Rewrite the failing tests**

In `store.board.test.ts`, change the fake `board` answers to include `change_seq` and the
`onBoardUpdated` cases to deltas. Add:

```ts
it('applies a contiguous delta and ignores the duplicate answer', () => {
  // whole read seq 1; delta seq 2 upserts g_1 (title 'Renamed'); a second delta seq 2 is a no-op
})
it('does not apply a delta that skips a seq', async () => {
  // read seq 1; delta seq 3; expect a board read (asked again) and the board unchanged
})
it('drops a whole read older than a seen delta', async () => {
  // read seq 1; delta seq 2 applied; a read still in flight returns seq 1 -> dropped
})
it('a delta before the first whole read asks for the board instead of applying', async () => {
  // no board loaded; delta seq 1 -> asked includes the session; board stays null
})
```

- [ ] **Step 2: Run to verify failure**

```bash
npm test --prefix ui-web -- src/features/tasks/store.board.test.ts
```

- [ ] **Step 3: Implement**

- State: add `appliedSeq`/`maxSeenSeq` module counters (reset with `reset()`).
- `refreshBoard`: adopt when `key === sessionCurrent() && seq >= maxSeenSeq`; set both
  counters; keep the `updateEpoch` rule for `boardUpdating`. Remove `boardAsked`/
  `boardShown` for the board.
- `applyDelta`: ignore another session's delta; update `maxSeenSeq`; ignore `<= appliedSeq`;
  with no board or `seq !== appliedSeq + 1`, call `refreshBoard()` and return; otherwise
  upsert groups by id, drop `removed_groups`, replace `unassigned`/`lineage` when present,
  set `appliedSeq`, patch.
- `onBoardUpdated` calls `applyDelta`.
- `source.ignoreQuestion` / `setGroupStatus` return the delta (generated types).

- [ ] **Step 4: Run the tests**

```bash
npm test --prefix ui-web -- src/features/tasks/store.board.test.ts
npm run type-check --prefix ui-web
```

- [ ] **Step 5: Checkpoint (no commit)**

---

### Task 9: Optimistic Ignore and the web fixtures

**Files:**
- Modify: `ui-web/src/features/tasks/BoardList.tsx`,
  `ui-web/src/rpc/fixtures/tasks.ts`
- Test: `ui-web/src/features/tasks/BoardList.test.tsx`,
  `ui-web/src/features/desk/DeskSurface.test.tsx`

**Interfaces:**
- Consumes: `store.applyDelta`, `store.refreshBoard` (Task 8).
- Produces: an Ignore removes the question on the click frame; a refusal reloads the board.

- [ ] **Step 1: Write the failing tests**

- Update the `ignoreQuestion`/`setGroupStatus` fakes to return a delta
  (`{session_key, change_seq: ++seq, upserted_groups: [updatedGroup], removed_groups: []}`)
  instead of `{board, lineage}`.
- Add (the board fake is `asking(group('a', ..., 'needs_you'), ['Which fix?'])`):

```ts
it('an Ignore removes the question before the RPC answers', async () => {
  let release: (d: TasksIgnoreQuestionResult) => void = () => {}
  source.ignoreQuestion = () => new Promise((resolve) => { release = resolve })
  await draw()
  await act(async () => { fireEvent.click(document.querySelector('.tkqignore') as HTMLElement) })
  expect(document.querySelector('.tkq')).toBeNull()          // still unresolved
  await act(async () => { release(deltaFor('a', { status: 'idle', questions: [] })) })
  expect(document.querySelector('.tkq')).toBeNull()
})

it('a refused Ignore restores the question', async () => {
  source.ignoreQuestion = async () => { throw new Error('refused') }
  await draw()
  await act(async () => { fireEvent.click(document.querySelector('.tkqignore') as HTMLElement) })
  expect(document.querySelector('.tkq')).not.toBeNull()
})
```

Add a `deltaFor(group: TaskGroup, patch: Partial<TaskGroup>): TasksIgnoreQuestionResult`
helper in the test file: `{ session_key: 's1', change_seq: ++seq, upserted_groups: [{ ...group, ...patch }], removed_groups: [] }`.
- Update `DeskSurface.test.tsx`'s `tasksStore.onBoardUpdated({...})` call to a delta.

- [ ] **Step 2: Run to verify failure**

```bash
npm test --prefix ui-web -- src/features/tasks/BoardList.test.tsx src/features/desk/DeskSurface.test.tsx
```

- [ ] **Step 3: Implement**

- `setAside`: apply the local rule to the store first (remove the first matching question;
  `needs_you` with its latest step empty -> `idle`; bump `updated_at`), then await the RPC;
  apply the returned delta via `store.onBoardUpdated`; on rejection call
  `store.refreshBoard()`.
- The group-level Ignore (`setGroupStatus` to `idle`) does the same with the status change.
- `ui-web/src/rpc/fixtures/tasks.ts`: `tasks.board` includes `change_seq` (a fixture counter);
  the two write methods return deltas and bump the counter; keep the offline mutation of
  the fixture board so later reads agree.

- [ ] **Step 4: Run the tests**

```bash
npm test --prefix ui-web -- src/features/tasks/BoardList.test.tsx src/features/desk/DeskSurface.test.tsx src/features/tasks/store.board.test.ts
npm run type-check --prefix ui-web
```

- [ ] **Step 5: Checkpoint (no commit)**

---

### Task 10: The Task Board page applies deltas

**Files:**
- Modify: `ui-web/src/features/tasks/boards.ts`
- Test: `ui-web/src/features/tasks/boards.test.ts`, `ui-web/src/features/tasks/BoardsPage.test.tsx`

**Interfaces:**
- Consumes: the delta results and `tasks.onBoardUpdated` (Tasks 6-8).
- Produces: `boards.ignoreQuestion` / `boards.setGroupStatus` apply the delta to the sidebar
  when it is the open conversation, re-read the card's thread, and refresh the cards.

- [ ] **Step 1: Write the failing tests**

- The fake source's `ignoreQuestion`/`setGroupStatus` return deltas; assert the thread's
  board reflects the change and `tasks` (the sidebar store) was updated when the card's
  session is the current one.
- Keep the existing card-refresh expectation (`tasks.boards` asked again).

- [ ] **Step 2: Run to verify failure**

```bash
npm test --prefix ui-web -- src/features/tasks/boards.test.ts src/features/tasks/BoardsPage.test.tsx
```

- [ ] **Step 3: Implement**

- `adopt(sessionKey, delta)`: `tasks.onBoardUpdated({...delta, session_key: sessionKey})`;
  `await readThread(sessionKey)`; `await refresh()`.
- `readThread` keeps the whole `tasks.board` read (the thread needs steps).

- [ ] **Step 4: Run the tests**

```bash
npm test --prefix ui-web -- src/features/tasks/boards.test.ts src/features/tasks/BoardsPage.test.tsx src/features/desk/DeskSurface.test.tsx
```

- [ ] **Step 5: Checkpoint (no commit)**

---

### Task 11: Docs and the whole-branch gates

**Files:**
- Modify: `CONTEXT.md` (the Task Board entry names `task_board.sqlite`; `task_board.json`
  is the migration source), `docs/specs/2026-10-29-task-board-design.md` (4. Wire surface:
  the delta event/results and `change_seq`; storage paragraph). The spec is already
  `accepted`; do not reopen its decisions.

**Interfaces:** none.

- [ ] **Step 1: Update the docs above**

Keep them short; the spec already carries the detail. `CONTEXT.md` is a terminology map,
not a design doc: name the new file and the legacy source in the existing sentence.

- [ ] **Step 2: Run the full Python gates**

```bash
uv run --frozen --all-extras pytest -q -n 2 \
  tests/test_task_board_store.py tests/test_task_board_runner.py \
  tests/test_task_board_overview.py tests/test_task_board_tool.py \
  tests/test_rpc_tasks_board.py tests/test_rpc_schema_match.py \
  tests/test_rpc_contract_shapes.py tests/test_cli_session_commands.py
uv run --frozen --all-extras --extra dev ruff check raven/agent/task_board raven/rpc raven/cli/session_commands.py tests/test_task_board_store.py tests/test_task_board_overview.py tests/test_rpc_tasks_board.py tests/test_cli_session_commands.py
uv run --frozen --all-extras --extra dev ruff format --check raven/agent/task_board raven/rpc raven/cli/session_commands.py
uv run --frozen --all-extras ty check raven/agent/task_board raven/rpc raven/cli
```

- [ ] **Step 3: Run the UI gates**

```bash
npm run gen:check --prefix ui-web
npm run lint --prefix ui-web
npm run type-check --prefix ui-web
npm test --prefix ui-web -- src/features/tasks src/features/desk
npm run lint --prefix ui-tui
npm run lint:rpc --prefix ui-tui
npm run type-check --prefix ui-tui
```

- [ ] **Step 4: Re-measure the budget on a synthetic fixture**

Build a 166-group fixture (154 completed) in a test-local temp dir, then time:
`store.ignore_question` (one transaction), the whole `load_board_with_seq`, and the delta
JSON size. Record the numbers in the task report; the spec's targets are p50 <= 10 ms for
the handler and a typical delta <= 64 KB. Do not turn wall-clock numbers into CI assertions.

- [ ] **Step 5: Whole-branch review**

Review the whole branch against the spec's Review Focus list and the AGENTS.md rules
(import direction, comment language, test naming). Report findings; no commit, no push.

- [ ] **Step 6: Final checkpoint (no commit unless the owner authorizes)**

Ask the owner to review the report and authorize the commit message, the push and the PR.
