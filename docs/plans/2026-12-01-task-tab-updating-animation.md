# Task tab updating animation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The desk palette's Tasks tab shows a four-point star while a post-turn Task Board
update is queued or running, and the tab's groups are ordered by `updated_at`.

**Architecture:** `TaskBoardService` counts in-flight post-turn updates per session and
announces `tasks.board_updating` on the 0->1 and 1->0 edges; `tasks.board` carries the same
flag for a reader arriving mid-update. The ui-web tasks store merges that event with board
reads under an epoch guard, and `DeskTabs` swaps its glyph for the star while the flag is up.

**Tech Stack:** Python 3.12, pytest, OpenRPC codegen, React + TypeScript, vitest, CSS
animations.

**Spec:** `docs/specs/2026-12-01-task-tab-updating-animation-design.md`

## Global Constraints

- Branch `feat/task_tab_updating_animation`, cut from the latest `origin/main` **after the
  owner confirms the base** (AGENTS 2.2); work in `.worktrees/task_tab_updating_animation`,
  never in the main checkout.
- No commit and no push without the owner's explicit word (AGENTS 3.4). Each task ends at a
  green checkpoint; the suggested commit message is recorded for when the word comes.
- `uv` only. Tests run as `uv run --frozen --all-extras pytest ...`; never bare `pytest`; keep
  CPU light (no `-n` above 2).
- Source is English everywhere. The only CJK added is the `zh` column of
  `i18n/messages.json` (the file already carries CJK; the carrier pass allows it).
- `tasks.board_updating` goes into `UNSERVED_EVENT_TYPES` only. `KNOWN_EVENT_TYPES` and
  `UNSERVED_EVENT_TYPES` are disjoint by test.
- The client must keep the existing `boardAsked`/`boardShown` ordering; the new `updateEpoch`
  guard only decides whether a board answer may write `boardUpdating`.
- No goldens change: the star is conditional on the flag, and the restored glyph is the same
  element.

## Review Focus

1. Two post-turn updates overlap (a second turn ends while the first update is in its model
   call): the flag must stay up until the last one ends, not drop at the first `end`.
2. An update fails, or writes nothing: the flag still comes down in `finally`; no hang.
3. A reader reloads mid-update: `tasks.board` answers `updating: true` and the store adopts
   it when no event landed after the read was asked.
4. A board read crosses an event: a stale answer must not clear a running update, nor raise
   one that has ended.
5. A session switch: another conversation's event is ignored and `reset()` clears the flag.

---

### Task 0: Baseline and worktree

**Files:** none.

**Interfaces:**
- Consumes: nothing.
- Produces: a worktree on `feat/task_tab_updating_animation` with a green baseline.

- [ ] **Step 1: Ask the owner for the base, then cut the worktree**

Ask: "cut `feat/task_tab_updating_animation` from `origin/main`?" Only after the owner says
yes:

```bash
git fetch origin main
git worktree add .worktrees/task_tab_updating_animation -b feat/task_tab_updating_animation origin/main
cd .worktrees/task_tab_updating_animation
```

A fresh worktree has no `node_modules`. Link `ui-web/node_modules` and `ui-tui/node_modules`
from the main checkout (the repo's worktree convention) or run `npm ci` in each before the
baseline -- otherwise every `npm test` fails for the wrong reason.

The spec and this plan live in the main checkout's untracked tree. Copy them in so they travel
with the branch:

```bash
mkdir -p docs/specs docs/plans
cp ../../docs/specs/2026-12-01-task-tab-updating-animation-design.md docs/specs/
cp ../../docs/plans/2026-12-01-task-tab-updating-animation.md docs/plans/
```

- [ ] **Step 2: Run the baseline suites**

Run:

```bash
uv run --frozen --all-extras pytest tests/test_task_board_runner.py tests/test_rpc_tasks_board.py tests/test_rpc_schema_match.py tests/test_acp_updates.py -x
cd ui-web && npm test -- src/features/tasks/store.board.test.ts src/features/tasks/BoardList.test.tsx src/features/desk/DeskPalette.test.tsx
```

Expected: PASS on every suite.

---

### Task 1: The wire, and the client's updating flag

**Files:**
- Modify: `rpc-schema/openrpc.json` (components, `TurnEvent.oneOf`, discriminator, `tasks.board` result)
- Modify: `raven/rpc/models.py` (two models, union entry, `TasksBoardResult.updating`)
- Modify: `raven/acp/updates.py` (`UNSERVED_EVENT_TYPES`)
- Modify (generated): `ui-web/src/rpc/generated.ts`, `ui-tui/src/rpc/generated.ts`
- Modify: `ui-tui/src/app/chatStream.ts` (named no-op case)
- Modify: `ui-web/src/state/session/stages.ts` (`arm` + `stageOf` case)
- Modify: `ui-web/scripts/gates/pipeline-coverage.test.mjs` (closed-world count 26 -> 27)
- Modify: `ui-web/src/features/tasks/types.ts` (payload alias, source method)
- Modify: `ui-web/src/features/tasks/store.ts` (`boardUpdating`, `updateEpoch`, handler, selector, read adoption)
- Modify: `ui-web/src/app/install.ts` (wire the source method)
- Test: `ui-web/src/features/tasks/store.board.test.ts`

**Interfaces:**
- Produces:
  - `TasksBoardUpdatingPayload = { session_key: string; updating: boolean }` (generated).
  - `TasksBoardResult.updating?: boolean` (generated; absent means false).
  - `TasksSource.onBoardUpdating?: (p: TasksBoardUpdatingPayload) => void`.
  - `store.onBoardUpdating(p: TasksBoardUpdatingPayload): void` and
    `store.boardUpdating(): boolean`.

- [ ] **Step 1: Write the failing store tests**

Add to `store.board.test.ts`, inside a new `describe('the board updating flag', ...)`:

```ts
it('follows the updating events of the conversation on screen', () => {
  store.onBoardUpdating({ session_key: 's1', updating: true })
  expect(store.boardUpdating()).toBe(true)
  store.onBoardUpdating({ session_key: 's2', updating: false })
  expect(store.boardUpdating()).toBe(true)
  store.onBoardUpdating({ session_key: 's1', updating: false })
  expect(store.boardUpdating()).toBe(false)
})

it('adopts the flag from a board read asked after the last event', async () => {
  answers.s1 = { board: board([]), lineage: {}, updating: true }
  await store.refreshBoard()
  expect(store.boardUpdating()).toBe(true)
})

it('does not let a read asked before the start event clear the flag', async () => {
  let release: (v: TasksBoardResult) => void = () => {}
  source.board = () => new Promise<TasksBoardResult>((resolve) => { release = resolve })
  const read = store.refreshBoard()
  store.onBoardUpdating({ session_key: 's1', updating: true })
  release({ board: board([]), lineage: {}, updating: false })
  await read
  expect(store.boardUpdating()).toBe(true)
})

it('does not let a read asked before the end event raise the flag again', async () => {
  store.onBoardUpdating({ session_key: 's1', updating: true })
  let release: (v: TasksBoardResult) => void = () => {}
  source.board = () => new Promise<TasksBoardResult>((resolve) => { release = resolve })
  const read = store.refreshBoard()
  store.onBoardUpdating({ session_key: 's1', updating: false })
  release({ board: board([]), lineage: {}, updating: true })
  await read
  expect(store.boardUpdating()).toBe(false)
})

it('clears the flag when the conversation resets', () => {
  store.onBoardUpdating({ session_key: 's1', updating: true })
  store.reset()
  expect(store.boardUpdating()).toBe(false)
})
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd ui-web && npm test -- src/features/tasks/store.board.test.ts`
Expected: FAIL -- `store.onBoardUpdating` / `store.boardUpdating` are not functions.

- [ ] **Step 3: Add the contract**

In `rpc-schema/openrpc.json`, add two component schemas (keep the file's sorted-key style):

```json
"TasksBoardUpdatingPayload": {
  "additionalProperties": false,
  "description": "Whether a post-turn Task Board update is queued or running for one conversation.",
  "properties": {
    "session_key": {"type": "string"},
    "updating": {"type": "boolean"}
  },
  "required": ["session_key", "updating"],
  "type": "object"
},
"TasksBoardUpdatingEvent": {
  "additionalProperties": false,
  "description": "A session's Task Board update started or ended. Not replayed: a client that connects mid-update reads tasks.board.",
  "properties": {
    "type": {"const": "tasks.board_updating", "type": "string"},
    "payload": {"$ref": "#/components/schemas/TasksBoardUpdatingPayload"}
  },
  "required": ["type", "payload"],
  "type": "object"
}
```

Add `{"$ref": "#/components/schemas/TasksBoardUpdatingEvent"}` to `TurnEvent.oneOf` and
`"tasks.board_updating": "#/components/schemas/TasksBoardUpdatingEvent"` to the discriminator
mapping.

In the `tasks.board` result schema, add this property (leave `required` as `["board",
"lineage"]`):

```json
"updating": {
  "default": false,
  "description": "Whether a post-turn update for this conversation is queued or running.",
  "type": "boolean"
}
```

- [ ] **Step 4: Mirror the contract in Python**

In `raven/rpc/models.py`, after `TasksBoardUpdatedEvent`:

```python
class TasksBoardUpdatingPayload(_Strict):
    session_key: str
    updating: bool


class TasksBoardUpdatingEvent(_Strict):
    """A session's Task Board update started or ended. Not replayed: a client that connects mid-update reads tasks.board."""

    type: Literal["tasks.board_updating"]
    payload: TasksBoardUpdatingPayload
```

Add `TasksBoardUpdatingEvent` to the `TurnEvent` `Annotated` union, and add
`updating: bool = False` to `TasksBoardResult`.

- [ ] **Step 5: Regenerate the clients and add the no-op consumers**

Run `npm run gen --prefix ui-web` and `npm run gen:rpc --prefix ui-tui`.

In `raven/acp/updates.py`, add `"tasks.board_updating"` to `UNSERVED_EVENT_TYPES` only, beside
`"tasks.board_updated"`.

In `ui-tui/src/app/chatStream.ts`, add beside the `tasks.board_updated` case:

```ts
    case 'tasks.board_updating':
      // The host's task board is the web page's tasks tab; the terminal draws
      // none. Named for the same reason `turn.started` is.
      return
```

In `ui-web/scripts/gates/pipeline-coverage.test.mjs`, change
`expect(contract.length).toBe(26)` to `.toBe(27)`.

In `ui-web/src/state/session/stages.ts`, add after the `tasks.board_updated` arm:

```ts
  /* The host's post-turn Task Board update starting or ending: the desk's
     Tasks tab marks the update for as long as it runs. */
  arm('tasks.board_updating', (_rt, p) => { sources.tasks?.onBoardUpdating?.(p) }),
```

and add `case 'tasks.board_updating':` to the `stageOf` switch beside `case
'tasks.board_updated':`.

- [ ] **Step 6: Implement the client seam and the store**

In `ui-web/src/features/tasks/types.ts`, import `TasksBoardUpdatingEvent` and add:

```ts
export type TasksBoardUpdatingPayload = TasksBoardUpdatingEvent['payload']
```

and to `TasksSource`:

```ts
  onBoardUpdating?: (p: TasksBoardUpdatingPayload) => void
```

In `ui-web/src/features/tasks/store.ts`:

```ts
interface TasksState {
  /* ...existing fields... */
  boardUpdating: boolean
}
```

initial: `boardUpdating: false` (the `initial` object and therefore `reset()` carry it).

Module-level, beside `boardAsked`/`boardShown`:

```ts
/* Every tasks.board_updating event moves this; a board read remembers it when it
   asks and adopts the answer only if no event landed in between, so a stale
   answer cannot overwrite a newer event. */
let updateEpoch = 0
```

Handler and selector:

```ts
export function onBoardUpdating(p: TasksBoardUpdatingPayload): void {
  if (p.session_key !== sessionCurrent()) return
  updateEpoch += 1
  patch({ boardUpdating: p.updating })
}

export const boardUpdating = (): boolean => store.get().boardUpdating
```

In `refreshBoard`, capture `const epoch = updateEpoch` before `src.board(key)`, and after
`showBoard(n, got.board, got.lineage)` add:

```ts
    if (epoch === updateEpoch) patch({ boardUpdating: got.updating ?? false })
```

inside the existing `key === sessionCurrent() && n > boardShown` block.

In `ui-web/src/app/install.ts`, add `onBoardUpdating` to the tasks-store import list and to
the source object's overrides:

```ts
    onBoardUpdating: (p) => { onBoardUpdating(p) },
```

- [ ] **Step 7: Run the store tests to verify they pass**

Run: `cd ui-web && npm test -- src/features/tasks/store.board.test.ts`
Expected: PASS.

- [ ] **Step 8: Run the wire gates**

Run:

```bash
uv run --frozen --all-extras pytest tests/test_rpc_schema_match.py tests/test_acp_updates.py -x
npm run gen:check --prefix ui-web
npm run lint:rpc --prefix ui-tui
npm run type-check --prefix ui-web
npm run type-check --prefix ui-tui
```

Expected: PASS on all. `test_rpc_schema_match` checks the TurnEvent variant set and
discriminator; `test_acp_updates` checks the disjoint sets and that unserved events translate
to nothing.

- [ ] **Step 9: Checkpoint**

Report the green result to the owner. Suggested commit message when the owner says commit:
`feat(tasks): announce task board updates on the wire`.

---

### Task 2: The server announces the update

**Files:**
- Modify: `raven/agent/task_board/service.py`
- Modify: `raven/agent/task_board/runner.py`
- Modify: `raven/rpc/methods/tasks.py`
- Create: `tests/test_task_board_service.py`
- Test: `tests/test_task_board_runner.py`, `tests/test_rpc_tasks_board.py`

**Interfaces:**
- Consumes: `TasksBoardResult.updating` from Task 1.
- Produces:
  - `TaskBoardService.updating(session_key: str) -> bool`
  - `TaskBoardService.begin_update(session_key: str) -> None` (async)
  - `TaskBoardService.end_update(session_key: str) -> None` (async)
  - `tasks.board` answers carry `updating: bool`.

- [ ] **Step 1: Write the failing service tests**

Create `tests/test_task_board_service.py`:

```python
"""The Task Board service's in-flight update count and the event it announces."""

from __future__ import annotations

from raven.agent.task_board.service import TaskBoardService
from raven.session.manager import SessionManager

KEY = "web:alpha"


def _service(tmp_path) -> TaskBoardService:
    return TaskBoardService(SessionManager(tmp_path), now_ms=lambda: 1)


async def test_the_first_begin_and_the_last_end_announce(tmp_path):
    service = _service(tmp_path)
    heard: list[tuple[str, dict]] = []

    async def sink(conversation: str, event: dict) -> None:
        heard.append((conversation, event))

    service.set_sink(sink)

    await service.begin_update(KEY)
    await service.begin_update(KEY)
    assert service.updating(KEY)
    assert [e["payload"]["updating"] for _, e in heard] == [True]

    await service.end_update(KEY)
    assert service.updating(KEY)
    assert [e["payload"]["updating"] for _, e in heard] == [True]

    await service.end_update(KEY)
    assert not service.updating(KEY)
    assert [e["payload"]["updating"] for _, e in heard] == [True, False]
    assert all(c == KEY for c, _ in heard)
    assert heard[0][1]["type"] == "tasks.board_updating"


async def test_an_end_without_a_begin_announces_nothing(tmp_path):
    service = _service(tmp_path)
    heard: list[dict] = []

    async def sink(_conversation: str, event: dict) -> None:
        heard.append(event)

    service.set_sink(sink)
    await service.end_update(KEY)
    assert not service.updating(KEY)
    assert heard == []


async def test_a_sink_that_raises_never_fails_the_update(tmp_path):
    service = _service(tmp_path)

    async def sink(_conversation: str, _event: dict) -> None:
        raise RuntimeError("down")

    service.set_sink(sink)
    await service.begin_update(KEY)
    await service.end_update(KEY)
    assert not service.updating(KEY)


async def test_no_sink_is_not_a_failure(tmp_path):
    service = _service(tmp_path)
    await service.begin_update(KEY)
    await service.end_update(KEY)
    assert not service.updating(KEY)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --frozen --all-extras pytest tests/test_task_board_service.py -x`
Expected: FAIL -- `TaskBoardService` has no `begin_update`.

- [ ] **Step 3: Implement the count and the announcement**

In `raven/agent/task_board/service.py`, add `self._updating: dict[str, int] = {}` to
`__init__` and three methods:

- `updating(session_key: str) -> bool`: the stored count is greater than zero.
- `async begin_update(session_key: str) -> None`: increment the count **synchronously, before
  any await**; when it becomes 1, await `_announce_updating(session_key, True)`.
- `async end_update(session_key: str) -> None`: a count above 1 just decrements; a count of 1
  pops the entry and awaits `_announce_updating(session_key, False)`; a count of 0 is ignored.
- `async _announce_updating(session_key: str, updating: bool) -> None`: mirror `write`'s sink
  guard -- no sink returns; a sink exception is caught and logged
  (`"Task board updating state for {} could not be announced"`), never raised. The frame is
  `{"type": "tasks.board_updating", "payload": {"session_key": session_key, "updating":
  updating}}`.

The synchronous mutation is what keeps the count balanced when the announcement is cancelled;
the caller's `finally` still runs `end_update`.

- [ ] **Step 4: Run the service tests to verify they pass**

Run: `uv run --frozen --all-extras pytest tests/test_task_board_service.py -x`
Expected: PASS.

- [ ] **Step 5: Write the failing runner test changes**

In `tests/test_task_board_runner.py`:

Change `test_an_accepted_update_is_written_and_announced` to expect the three-event sequence
and the flag values:

```python
    assert [e["type"] for e in heard] == [
        "tasks.board_updating", "tasks.board_updated", "tasks.board_updating",
    ]
    assert [e["payload"]["updating"] for e in heard if e["type"] == "tasks.board_updating"] == [True, False]
```

Add a failure-path test:

```python
async def test_a_failed_update_still_lowers_the_flag(tmp_path):
    service = _service(tmp_path)
    heard = []

    async def sink(conversation, event):
        heard.append(event)

    service.set_sink(sink)
    await _run(service, Scripted(RuntimeError("boom")))

    assert service.updating(KEY) is False
    assert heard[-1]["type"] == "tasks.board_updating"
    assert heard[-1]["payload"]["updating"] is False
```

In `test_nothing_dispatched_and_an_empty_update_writes_nothing`, give the service a sink and
assert the run still brackets the flag: the updating payloads are `[True, False]`, the board
event is absent, and `service.updating(KEY) is False` after the run.

Add an overlap test:

```python
async def test_two_updates_queued_back_to_back_keep_the_flag_up(tmp_path):
    service = _service(tmp_path)
    heard = []

    async def sink(conversation, event):
        heard.append(event)

    service.set_sink(sink)
    gate = asyncio.Event()
    entered = asyncio.Event()

    class Blocking:
        def __init__(self):
            self.calls = 0

        async def __call__(self, rows):
            self.calls += 1
            if self.calls == 1:
                entered.set()
                await gate.wait()
            return GOOD

    call = Blocking()
    first = asyncio.create_task(_run(service, call))
    await entered.wait()
    second = asyncio.create_task(_run(service, call))
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(first, second)

    assert [
        e["payload"]["updating"] for e in heard if e["type"] == "tasks.board_updating"
    ] == [True, False]
```

- [ ] **Step 6: Run the runner tests to verify they fail**

Run: `uv run --frozen --all-extras pytest tests/test_task_board_runner.py -x`
Expected: FAIL -- the event list has no `tasks.board_updating` yet.

- [ ] **Step 7: Wrap `run_post_turn`**

In `raven/agent/task_board/runner.py`, rename the existing `run_post_turn` definition to
`_run_post_turn` (signature and body unchanged) and give it a one-line docstring: "The update
itself; `run_post_turn` brackets it with the updating announcement." Add above it:

```python
async def run_post_turn(
    service: TaskBoardService,
    *,
    session_key: str,
    **rest: Any,
) -> Board | None:
    """<move the existing run_post_turn docstring here verbatim>"""
    try:
        await service.begin_update(session_key)
        return await _run_post_turn(service, session_key=session_key, **rest)
    finally:
        await service.end_update(session_key)
```

- [ ] **Step 8: Run the runner tests to verify they pass**

Run: `uv run --frozen --all-extras pytest tests/test_task_board_runner.py -x`
Expected: PASS.

- [ ] **Step 9: Write the failing RPC tests**

In `tests/test_rpc_tasks_board.py`:

Update `test_an_unknown_session_has_an_empty_board` to expect
`{"board": {"version": 1, "groups": [], "unassigned": []}, "lineage": {}, "updating": False}`.

Add:

```python
async def test_the_board_says_when_an_update_is_running(workspace):
    loop = _Loop(workspace)
    save_board(_dir(workspace), _board())
    await loop.task_board.begin_update(KEY)

    answer = await tasks_board({"session_key": KEY}, agent_loop_factory=lambda: loop)
    assert answer["updating"] is True
    TasksBoardResult.model_validate(answer)

    await loop.task_board.end_update(KEY)
    answer = await tasks_board({"session_key": KEY}, agent_loop_factory=lambda: loop)
    assert answer["updating"] is False
```

In `test_ignore_question_writes_and_emits_the_event` and
`test_set_group_status_writes_and_emits_the_event`, add `assert "updating" not in answer`.

- [ ] **Step 10: Run the RPC tests to verify they fail**

Run: `uv run --frozen --all-extras pytest tests/test_rpc_tasks_board.py -x`
Expected: FAIL -- the answers carry no `updating`.

- [ ] **Step 11: Implement the `tasks.board` field**

In `raven/rpc/methods/tasks.py`:

```python
def _board_answer(session_dir: Path, board: Board, updating: bool | None = None) -> dict[str, Any]:
    answer: dict[str, Any] = {"board": board_to_dict(board), "lineage": board_lineage(session_dir, board)}
    if updating is not None:
        answer["updating"] = updating
    return answer
```

In `tasks_board`, make the early empty answer include `"updating": False`, and on the normal
path:

```python
    loop = _safe_invoke_factory(agent_loop_factory)
    service = getattr(loop, "task_board", None) if loop is not None else None
    updating = service.updating(session_key) if service is not None else False
    return _board_answer(session_dir, load_board(session_dir), updating)
```

Leave `tasks_set_group_status` and `tasks_ignore_question` calling `_board_answer(...)` with
no third argument.

- [ ] **Step 12: Run the RPC tests to verify they pass**

Run: `uv run --frozen --all-extras pytest tests/test_rpc_tasks_board.py -x`
Expected: PASS.

- [ ] **Step 13: Lint and check the touched Python**

Run:

```bash
uv run --frozen --python 3.12 --extra dev ruff check raven/agent/task_board/service.py raven/agent/task_board/runner.py raven/rpc/methods/tasks.py tests/test_task_board_service.py tests/test_task_board_runner.py tests/test_rpc_tasks_board.py
uv run --frozen --python 3.12 --extra dev ruff format --check raven/agent/task_board/service.py raven/agent/task_board/runner.py raven/rpc/methods/tasks.py tests/test_task_board_service.py tests/test_task_board_runner.py tests/test_rpc_tasks_board.py
uv run --frozen --python 3.12 --all-extras ty check raven
```

Expected: PASS.

- [ ] **Step 14: Checkpoint**

Report the green result. Suggested commit message: `feat(tasks): report a running task board
update through the board read`.

---

### Task 3: The star in the Tasks tab

**Files:**
- Modify: `ui-web/src/features/desk/DeskPalette.tsx` (`DeskTabs`)
- Modify: `ui-web/src/styles/page.css` (the star's animations)
- Modify: `i18n/messages.json` (`gui.tasks.updating`)
- Modify (generated): `ui-tui/src/i18n/messages.generated.ts`
- Test: `ui-web/src/features/desk/DeskPalette.test.tsx`

**Interfaces:**
- Consumes: `store.boardUpdating()` and `store.onBoardUpdating(...)` from Task 1; a
  `tasks.board` answer carrying `updating` from Task 2.
- Produces: the rendered `.desk-star` and its `aria-busy` tab state.

- [ ] **Step 1: Write the failing palette tests**

In `DeskPalette.test.tsx`, inside `describe('the tasks tab of a conversation with a board')`,
extend the `holding` helper with an optional flag:

```ts
  const holding = (groups: TaskGroup[], updating = false): void => {
    sources.tasks!.board = async () => ({ board: { version: 1, groups, unassigned: [] }, lineage: {}, updating })
  }
```

Add:

```ts
  it('turns the tasks glyph into the updating star, and back', async () => {
    holding([waiting])
    render(<DeskPalette />)
    await act(async () => { desk.set({ paletteOpen: true, tab: 'deliverables' }) })
    const btn = tabButton('tasks')!

    await act(async () => { tasksStore.onBoardUpdating({ session_key: 's1', updating: true }) })
    expect(btn.querySelector('.desk-star')).not.toBeNull()
    expect(btn.getAttribute('aria-busy')).toBe('true')
    expect(btn.getAttribute('title')).toContain('gui.tasks.updating')

    await act(async () => { tasksStore.onBoardUpdating({ session_key: 's1', updating: false }) })
    expect(btn.querySelector('.desk-star')).toBeNull()
    expect(btn.getAttribute('aria-busy')).toBeNull()
    expect(btn.querySelector('svg')).not.toBeNull()
  })

  it('shows the star from a board that answers an update is running', async () => {
    holding([waiting], true)
    await tasksTab()
    expect(tabButton('tasks')!.querySelector('.desk-star')).not.toBeNull()
  })
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd ui-web && npm test -- src/features/desk/DeskPalette.test.tsx`
Expected: FAIL -- no `.desk-star` is rendered.

- [ ] **Step 3: Implement the tab**

In `DeskPalette.tsx`'s `DeskTabs`, inside the map, add:

```tsx
        const busy = tab === 'tasks' && tasksStore.boardUpdating()
```

On the existing button, add `aria-busy={busy || undefined}` and
`title={busy ? `${label} · ${t('gui.tasks.updating')}` : label}`; replace the
`<DeskIcon kind={tab} />` child with:

```tsx
            {busy ? (
              <svg className="desk-star" viewBox="0 0 24 24" aria-hidden="true">
                <path d="M12 2.6c.7 5 4.4 8.7 9.4 9.4-5 .7-8.7 4.4-9.4 9.4-.7-5-4.4-8.7-9.4-9.4 5-.7 8.7-4.4 9.4-9.4z" />
              </svg>
            ) : (
              <DeskIcon kind={tab} />
            )}
```

The label, count bubble and click handler stay as they are.

- [ ] **Step 4: Add the star's styles**

In `ui-web/src/styles/page.css`, after `.desk-tabs button .lb`:

```css
/* The Tasks tab while its board is being written: a four-point star in the
   glyph's box, turning slowly and breathing. It sits where the icon sits, so
   the tab keeps its width and nothing beside it moves. */
.desk-tabs .desk-star { width: 15px; height: 15px; flex: none; fill: currentColor;
  transform-origin: 50% 50%;
  animation: desk-star-turn 3.2s linear infinite, desk-star-breathe 1.6s ease-in-out infinite; }
@keyframes desk-star-turn { to { transform: rotate(360deg); } }
@keyframes desk-star-breathe { 0%, 100% { opacity: .45; } 50% { opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .desk-tabs .desk-star { animation: none; opacity: 1; } }
```

- [ ] **Step 5: Add the copy and regenerate the TUI table**

In `i18n/messages.json`, after `"gui.tasks.settled"`:

```json
"gui.tasks.updating": {"en": "Updating...", "zh": "正在更新…"},
```

Run `npm run gen:i18n --prefix ui-tui` and commit the regenerated
`ui-tui/src/i18n/messages.generated.ts`.

- [ ] **Step 6: Run the palette tests to verify they pass**

Run: `cd ui-web && npm test -- src/features/desk/DeskPalette.test.tsx`
Expected: PASS.

- [ ] **Step 7: Run the UI and i18n gates**

Run:

```bash
npm run type-check --prefix ui-web
npm run lint --prefix ui-web
npm run lint:i18n --prefix ui-tui
npm run type-check --prefix ui-tui
make check-source-language
```

Expected: PASS. If `check-source-language` compares against a base revision, run it from the
worktree on the branch.

- [ ] **Step 8: Checkpoint**

Report the green result. Suggested commit message: `feat(ui-web): mark a running task board
update on the desk's Tasks tab`.

---

### Task 4: Order groups by their latest update

**Files:**
- Modify: `ui-web/src/features/tasks/store.ts` (`newestFirst`)
- Test: `ui-web/src/features/tasks/store.board.test.ts`, `ui-web/src/features/tasks/BoardList.test.tsx`

**Interfaces:**
- Consumes: nothing.
- Produces: `openGroups` / `completedGroups` returning `updated_at`-descending groups.

- [ ] **Step 1: Update the failing ordering tests**

In `store.board.test.ts`, give the `group` helper an optional `updated` argument:

```ts
const group = (id: string, created: number, status: TaskGroup['status'] = 'idle', tasks: TaskGroup['steps'][number]['tasks'] = [], updated = created): TaskGroup => ({
  id, title: `Matter ${id}`, summary: `where ${id} stands`, status, created_at: created, updated_at: updated,
  steps: [...],
})
```

Replace the ordering test:

```ts
  it('orders open and completed groups by updated_at, newest first', () => {
    const b = board([
      group('a', 1, 'idle', [], 6),
      group('b', 3, 'completed', [], 8),
      group('c', 2, 'needs_you', [], 5),
      group('d', 4, 'completed', [], 7),
    ])
    expect(store.openGroups(b).map((g) => g.id)).toEqual(['a', 'c'])
    expect(store.completedGroups(b).map((g) => g.id)).toEqual(['b', 'd'])
  })
```

In `BoardList.test.tsx`, add:

```ts
  it('puts a just-updated group above one that was updated earlier, even when created earlier', async () => {
    const older = group('b', NOW - 2e6, 'idle')
    const fresh = { ...group('a', NOW - 4e6, 'idle'), updated_at: NOW - 1e6 }
    board.groups = [older, fresh]
    await draw()

    expect(groupButtons().map((b) => b.dataset.group)).toEqual(['a', 'b'])
  })
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd ui-web && npm test -- src/features/tasks/store.board.test.ts src/features/tasks/BoardList.test.tsx`
Expected: FAIL -- the order still follows `created_at`.

- [ ] **Step 3: Implement the comparator**

In `store.ts`:

```ts
const newestFirst = (a: TaskGroup, b: TaskGroup): number => b.updated_at - a.updated_at
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd ui-web && npm test -- src/features/tasks/store.board.test.ts src/features/tasks/BoardList.test.tsx`
Expected: PASS.

- [ ] **Step 5: Checkpoint**

Report the green result. Suggested commit message: `feat(ui-web): order task groups by their
latest update`.

---

### Task 5: Whole-branch gate

**Files:** none.

**Interfaces:**
- Consumes: all tasks.
- Produces: one green run over the whole change.

- [ ] **Step 1: Run the server suites**

Run:

```bash
uv run --frozen --all-extras pytest tests/test_task_board_service.py tests/test_task_board_runner.py tests/test_rpc_tasks_board.py tests/test_rpc_schema_match.py tests/test_acp_updates.py -x
```

Expected: PASS.

- [ ] **Step 2: Run the UI suites**

Run:

```bash
cd ui-web && npm test -- src/features/tasks/store.board.test.ts src/features/tasks/BoardList.test.tsx src/features/desk/DeskPalette.test.tsx
```

Expected: PASS.

- [ ] **Step 3: Run the lint and drift gates**

Run:

```bash
make lint-ui
make lint-tui
make check-source-language
```

Expected: PASS. If `make lint-ui` runs the whole vitest suite, stop it if it flakes on an
unrelated file and rerun the touched suites; do not leave a failure unexplained.

- [ ] **Step 4: Review the diff against the spec**

Re-read `docs/specs/2026-12-01-task-tab-updating-animation-design.md` section by section and
confirm each goal has a test or a rendered behavior behind it. Report any gap to the owner
before proposing a commit.

- [ ] **Step 5: Checkpoint**

Report the whole-branch result. Commits and the PR wait for the owner's explicit word
(AGENTS 3.4, 3.7).
