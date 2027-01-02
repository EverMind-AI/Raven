/* The tasks store's half of the Task Board: reading it for the conversation on
   screen, the live event, ordering, and which Tasks a step or nothing places. */

import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { resetTranslator, setTranslator } from '../../i18n/t'
import { setCurrent } from '../../lib/session'
import { resetSources, setSources } from '../../state/sources'
import * as store from './store'

import type { TaskBoard, TaskGroup, TaskRow, TasksBoardResult, TasksBoardDelta, TasksSource } from './types'

const group = (id: string, created: number, status: TaskGroup['status'] = 'idle', tasks: TaskGroup['steps'][number]['tasks'] = [], updated = created): TaskGroup => ({
  id, title: `Matter ${id}`, summary: `where ${id} stands`, status, created_at: created, updated_at: updated,
  steps: [{ id: `s_${id}`, turn_at: '2026-10-29T10:02:13', turn_id: null, title: `step of ${id}`, summary: `what ${id} moved`, questions: [], tasks }],
})

const board = (groups: TaskGroup[]): TaskBoard => ({ version: 1, groups, unassigned: [] })

const answer = (groups: TaskGroup[], seq: number, lineage: Record<string, string> = {}): TasksBoardResult =>
  ({ board: board(groups), change_seq: seq, lineage })

const delta = (
  seq: number,
  upserted: TaskGroup[],
  removed: string[] = [],
  extra: Partial<TasksBoardDelta> = {},
): TasksBoardDelta =>
  ({ session_key: 's1', change_seq: seq, upserted_groups: upserted, removed_groups: removed, ...extra })

const settle = async (): Promise<void> => {
  for (let i = 0; i < 4; i += 1) await new Promise((r) => setTimeout(r, 0))
}

const row = (kind: TaskRow['kind'], id: string): TaskRow => ({
  id, kind, task_summary: id, status: 'running', started_at: null, ended_at: null, agent: null, handle: null,
  counts: { total: 0, pending: 0, running: 0, completed: 0, failed: 0, skipped: 0, cancelled: 0, interrupted: 0, exception: 0, not_executed: 0, carried: 0 },
  nodes: [],
})

let answers: Record<string, TasksBoardResult> = {}
let asked: string[] = []

const source: TasksSource = {
  list: async () => [],
  one: async () => null,
  stop: async () => true,
  node: async () => ({ dispatch: null, steps: [], answer: null, outputTruncated: false, messages: [] }),
  roster: async () => [],
  board: async (key) => { asked.push(key); return answers[key] ?? answer([], 0) },
}

/* A board read the test releases by hand, so a delta or a second read can land
   while it is out. */
function held(): { release: (b: TasksBoardResult) => void } {
  const gate = { release: (_b: TasksBoardResult): void => {} }
  source.board = (key) => {
    asked.push(key)
    return new Promise((resolve) => { gate.release = (b) => resolve(b) })
  }
  return gate
}

beforeEach(() => {
  answers = {}
  asked = []
  store._resetForTests()
  source.board = async (key) => { asked.push(key); return answers[key] ?? answer([], 0) }
  setSources({ tasks: source })
  setCurrent('s1')
})

afterEach(() => {
  resetSources()
  setCurrent(null)
})

it('keeps a legacy board event ahead of an older unsequenced read', async () => {
  const gate = held()
  const read = store.refreshBoard()
  const updated = board([group('updated', 1)])
  expect(store.onBoardUpdated({ session_key: 's1', board: updated, lineage: { run: 'origin' } })).toBe(true)
  gate.release({ board: board([group('old', 0)]), lineage: {} })

  expect(await read).toBe(false)
  expect(store.get().board).toEqual(updated)
  expect(store.get().lineage).toEqual({ run: 'origin' })
})

describe('refreshBoard', () => {
  it('reads the board of the conversation on screen', async () => {
    answers.s1 = answer([group('g_1', 1)], 1, { RUN_B: 'RUN_A' })
    await store.refreshBoard()
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_1'])
    expect(store.get().lineage).toEqual({ RUN_B: 'RUN_A' })
    expect(store.get().boardLoaded).toBe(true)
  })

  it('drops a board answer that lands after the reader switched conversation', async () => {
    const gate = held()
    const pending = store.refreshBoard()
    setCurrent('s2')
    gate.release(answer([group('g_old', 1)], 1))
    await pending
    expect(store.get().board).toBeNull()
  })

  it('starts the conversation arrived at at its own change_seq', async () => {
    answers.s1 = answer([group('g_1', 1)], 7)
    await store.refreshBoard()
    store.reset()
    setCurrent('s2')
    answers.s2 = answer([group('g_2', 1)], 1)
    await store.refreshBoard()
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_2'])
  })
})

describe('onBoardUpdated', () => {
  it('applies the delta of the open conversation only', async () => {
    answers.s1 = answer([group('g_base', 1)], 1)
    await store.refreshBoard()
    store.onBoardUpdated(delta(2, [group('g_other', 2)], [], { session_key: 's2' }))
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_base'])
    store.onBoardUpdated(delta(2, [group('g_mine', 2)]))
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_base', 'g_mine'])
  })
})

describe('applying deltas', () => {
  it('applies a contiguous delta and ignores the duplicate answer', async () => {
    answers.s1 = answer([group('g_1', 1)], 1)
    await store.refreshBoard()
    store.onBoardUpdated(delta(2, [{ ...group('g_1', 1), title: 'Renamed' }]))
    expect(store.get().board?.groups[0]?.title).toBe('Renamed')
    store.applyDelta(delta(2, [group('g_duplicate', 2)]))
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_1'])
  })

  it('does not apply a delta that skips a seq', async () => {
    answers.s1 = answer([group('g_1', 1)], 1)
    await store.refreshBoard()
    asked = []
    store.onBoardUpdated(delta(3, [group('g_skip', 2)]))
    await settle()
    expect(asked).toEqual(['s1'])
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_1'])
  })

  it('drops a whole read older than a seen delta', async () => {
    answers.s1 = answer([group('g_1', 1)], 1)
    await store.refreshBoard()
    const gate = held()
    const readAgain = store.refreshBoard()
    store.onBoardUpdated(delta(2, [group('g_new', 2)]))
    gate.release(answer([group('g_old', 1)], 1))
    await expect(readAgain).resolves.toBe(false)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_1', 'g_new'])
  })

  it.each([1, 4])('replaces the old board on a rebuild at sequence %s', async (seq) => {
    answers.s1 = { ...answer([group('g_old', 1)], 3), board_epoch: 'old' }
    await store.refreshBoard()
    const gate = held()
    const oldRead = store.refreshBoard()

    const rebuilt = { ...answer([], seq), board_epoch: 'rebuilt' }
    source.board = async () => rebuilt
    store.onBoardUpdated(delta(seq, [], [], { board_epoch: 'rebuilt', unassigned: [], lineage: {} }))
    await settle()
    expect(store.get().board?.groups).toEqual([])

    store.onBoardUpdated(delta(seq + 1, [group('g_new', 2)], [], { board_epoch: 'rebuilt' }))
    store.onBoardUpdated(delta(99, [group('g_old', 1)], [], { board_epoch: 'old' }))
    gate.release({ ...answer([group('g_old', 1)], 3), board_epoch: 'old' })
    await expect(oldRead).resolves.toBe(false)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_new'])
  })

  it('starts one whole read when duplicate epoch-change deltas arrive before it settles', async () => {
    answers.s1 = answer([group('g_legacy', 1)], 0)
    await store.refreshBoard()
    asked = []
    const gate = held()

    const migrated = delta(1, [group('g_migrated', 1)], [], { board_epoch: 'e1' })
    store.onBoardUpdated(migrated)
    store.onBoardUpdated(migrated)
    expect(asked).toEqual(['s1'])

    store.onBoardUpdated(delta(2, [group('g_newer', 1)], [], { board_epoch: 'e1' }))
    expect(asked).toEqual(['s1', 's1'])

    gate.release({ ...answer([group('g_newer', 1)], 2), board_epoch: 'e1' })
    await settle()
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_newer'])
  })

  it('allows a fresh resync read after a previous resync read fails', async () => {
    answers.s1 = answer([group('g_legacy', 1)], 0)
    await store.refreshBoard()
    asked = []
    source.board = async (key) => { asked.push(key); throw new Error('temporary read failure') }

    const migrated = delta(1, [group('g_migrated', 1)], [], { board_epoch: 'e1' })
    store.onBoardUpdated(migrated)
    await settle()
    expect(asked).toEqual(['s1'])

    source.board = async (key) => { asked.push(key); return { ...answer([group('g_migrated', 1)], 1), board_epoch: 'e1' } }
    store.onBoardUpdated(migrated)
    await settle()
    expect(asked).toEqual(['s1', 's1'])
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_migrated'])
  })

  it('drops a delayed snapshot after another read fails and a newer delta arrives', async () => {
    answers.s1 = answer([group('g_base', 1)], 4)
    await store.refreshBoard()
    const gate = held()
    const delayed = store.refreshBoard()
    source.board = async () => { throw new Error('board temporarily unavailable') }
    await expect(store.refreshBoard()).resolves.toBe(false)

    store.onBoardUpdated(delta(5, [group('g_next', 2)], ['g_base']))
    gate.release(answers.s1)
    await expect(delayed).resolves.toBe(false)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_next'])
  })

  it('drops removed groups and replaces unassigned and lineage only when carried', async () => {
    const pending = { handle: 'h1', summary: 'Review', turn_at: '2026-12-03T10:00:00', turn_id: null }
    answers.s1 = answer([group('g_1', 1), group('g_2', 2)], 1)
    await store.refreshBoard()
    store.onBoardUpdated({ ...delta(2, [], ['g_2']), unassigned: [pending], lineage: { RUN_B: 'RUN_A' } })
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_1'])
    expect(store.get().board?.unassigned).toEqual([pending])
    expect(store.get().lineage).toEqual({ RUN_B: 'RUN_A' })
    store.onBoardUpdated(delta(3, [group('g_3', 3)]))
    expect(store.get().board?.unassigned).toEqual([pending])
    expect(store.get().lineage).toEqual({ RUN_B: 'RUN_A' })
  })

  it('starts the counters over when the test seam resets the store', async () => {
    answers.s1 = answer([group('g_1', 1)], 4)
    await store.refreshBoard()
    store._resetForTests()
    answers.s1 = answer([], 0)
    await store.refreshBoard()
    store.onBoardUpdated(delta(1, [group('g_new', 2)]))
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_new'])
  })

  it('a delta before the first whole read asks for the board instead of applying', () => {
    held()
    store.onBoardUpdated(delta(1, [group('g_1', 1)]))
    expect(asked).toEqual(['s1'])
    expect(store.get().board).toBeNull()
  })

  it('does not advance appliedSeq on a no-op delta ahead of the board, and lets the real delta apply', async () => {
    const g1 = group('g_1', 1, 'needs_you')
    g1.steps[0] = { ...g1.steps[0]!, questions: ['Q1?'] }
    answers.s1 = answer([g1], 4)
    await store.refreshBoard()
    asked = []

    store.onBoardUpdated(delta(5, [], []))
    expect(asked).toEqual(['s1'])

    const g1Idle = { ...g1, status: 'idle' as const, steps: [{ ...g1.steps[0]!, questions: [] }] }
    store.onBoardUpdated(delta(5, [g1Idle, group('g_2', 2)]))
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_1', 'g_2'])
    expect(store.get().board?.groups[0]?.status).toBe('idle')

    asked = []
    store.onBoardUpdated(delta(5, [], []))
    expect(asked).toEqual([])

    store.onBoardUpdated({ ...delta(6, [], ['g_1', 'g_2']), lineage: {} })
    expect(asked).toEqual([])
    expect(store.get().board?.groups).toEqual([])
  })
})

/* A click draws itself before its write answers. The patch is the same rule
   the server applies, so the delta that follows changes nothing visible -- but
   it must not touch the counters that decide whether that delta applies. */
describe('an action drawn before its write answers', () => {
  it('sets aside one question, idling a needs_you group only once its latest step asks nothing', async () => {
    const g = group('a', 1, 'needs_you')
    g.steps[0] = { ...g.steps[0]!, questions: ['Which fix?', 'Which fix?', 'Clear it too?'] }
    answers.s1 = answer([g], 1)
    await store.refreshBoard()

    store.applyIgnoreLocally('a', 's_a', 'Which fix?')
    const once = store.get().board!.groups[0]!
    expect(once.steps[0]!.questions).toEqual(['Which fix?', 'Clear it too?'])
    expect(once.status).toBe('needs_you')
    expect(once.updated_at).toBe(1)

    store.applyIgnoreLocally('a', 's_a', 'Which fix?')
    store.applyIgnoreLocally('a', 's_a', 'Clear it too?')
    expect(store.get().board!.groups[0]!.status).toBe('idle')
  })

  /* Setting a question aside is the reader putting it down, not the matter
     moving on: a card that rose to the top for it would lose the reader's place. */
  it('leaves a set-aside group where it stands in the order', async () => {
    const older = group('a', 1, 'needs_you')
    older.steps[0] = { ...older.steps[0]!, questions: ['Which fix?'] }
    answers.s1 = answer([older, group('b', 2, 'idle')], 1)
    await store.refreshBoard()
    expect(store.openGroups(store.get().board!).map((g) => g.id)).toEqual(['b', 'a'])

    store.applyIgnoreLocally('a', 's_a', 'Which fix?')

    expect(store.get().board!.groups.find((g) => g.id === 'a')!.updated_at).toBe(1)
    expect(store.openGroups(store.get().board!).map((g) => g.id)).toEqual(['b', 'a'])
  })

  it('withdraws only the refused edit and leaves an authoritative update intact', async () => {
    const g = group('a', 1, 'needs_you')
    g.steps[0] = { ...g.steps[0]!, questions: ['Which fix?', 'Clear it too?'] }
    answers.s1 = answer([g], 1)
    await store.refreshBoard()

    const withdrawFirst = store.applyIgnoreLocally('a', 's_a', 'Which fix?')
    const withdrawSecond = store.applyIgnoreLocally('a', 's_a', 'Clear it too?')
    withdrawFirst()
    expect(store.get().board!.groups[0]!.steps[0]!.questions).toEqual(['Which fix?'])

    const completed = { ...g, status: 'completed' as const, updated_at: 101 }
    store.onBoardUpdated(delta(2, [completed]))
    withdrawSecond()
    expect(store.get().board!.groups[0]).toEqual(completed)
  })

  it('keeps a second pending optimistic edit intact when the first edit s delta lands', async () => {
    const g = group('a', 1, 'needs_you')
    g.steps[0] = { ...g.steps[0]!, questions: ['Which fix?', 'Clear it too?'] }
    answers.s1 = answer([g], 1)
    await store.refreshBoard()

    const withdrawFirst = store.applyIgnoreLocally('a', 's_a', 'Which fix?')
    const withdrawSecond = store.applyIgnoreLocally('a', 's_a', 'Clear it too?')

    const afterFirst = { ...g, updated_at: 101, steps: [{ ...g.steps[0]!, questions: ['Clear it too?'] }] }
    withdrawFirst()
    store.onBoardUpdated(delta(2, [afterFirst]))
    expect(store.get().board!.groups[0]!.steps[0]!.questions).toEqual([])
    expect(store.get().board!.groups[0]!.status).toBe('idle')

    const afterSecond = { ...g, status: 'idle' as const, updated_at: 102, steps: [{ ...g.steps[0]!, questions: [] }] }
    withdrawSecond()
    store.onBoardUpdated(delta(3, [afterSecond]))
    expect(store.get().board!.groups[0]).toEqual(afterSecond)
  })

  it('leaves the change_seq counters where they were, so the write s delta still applies', async () => {
    answers.s1 = answer([group('g_1', 1)], 1)
    await store.refreshBoard()
    asked = []

    store.applyStatusLocally('g_1', 'completed', 99)
    store.onBoardUpdated(delta(2, [group('g_new', 2)]))

    expect(asked).toEqual([])
    expect(store.get().board?.groups.map((x) => [x.id, x.status]))
      .toEqual([['g_1', 'completed'], ['g_new', 'idle']])
  })

  it('does not double-remove a duplicate question when the WS delta beats the RPC answer', async () => {
    const g = group('a', 1, 'needs_you')
    g.steps[0] = { ...g.steps[0]!, questions: ['Same?', 'Same?'] }
    answers.s1 = answer([g], 1)
    await store.refreshBoard()

    const withdraw = store.applyIgnoreLocally('a', 's_a', 'Same?')
    expect(store.get().board!.groups[0]!.steps[0]!.questions).toEqual(['Same?'])
    expect(store.get().board!.groups[0]!.status).toBe('needs_you')

    const serverAfterOne = {
      ...g,
      updated_at: 100,
      steps: [{ ...g.steps[0]!, questions: ['Same?'] }],
    }
    store.onBoardUpdated(delta(2, [serverAfterOne]))
    expect(store.get().board!.groups[0]!.steps[0]!.questions).toEqual(['Same?'])
    expect(store.get().board!.groups[0]!.status).toBe('needs_you')

    withdraw()
    expect(store.get().board!.groups[0]!.steps[0]!.questions).toEqual(['Same?'])
    expect(store.get().board!.groups[0]!.status).toBe('needs_you')

    const three = { ...g, steps: [{ ...g.steps[0]!, questions: ['Same?', 'Same?', 'Same?'] }] }
    answers.s1 = answer([three], 3)
    await store.refreshBoard()
    const withdrawFirst = store.applyIgnoreLocally('a', 's_a', 'Same?')
    const withdrawSecond = store.applyIgnoreLocally('a', 's_a', 'Same?')
    expect(store.get().board!.groups[0]!.steps[0]!.questions).toEqual(['Same?'])

    store.onBoardUpdated(delta(4, [{ ...three, updated_at: 103, steps: [{ ...three.steps[0]!, questions: ['Same?', 'Same?'] }] }]))
    expect(store.get().board!.groups[0]!.steps[0]!.questions).toEqual(['Same?'])
    expect(store.get().board!.groups[0]!.status).toBe('needs_you')

    withdrawFirst()
    store.onBoardUpdated(delta(5, [{ ...three, updated_at: 104, steps: [{ ...three.steps[0]!, questions: ['Same?'] }] }]))
    withdrawSecond()
    expect(store.get().board!.groups[0]!.steps[0]!.questions).toEqual(['Same?'])
    expect(store.get().board!.groups[0]!.status).toBe('needs_you')
  })

  /* The withdrawal rebuilds the group from what the board held when the edit
     was made. A whole read that replaced the board since then is the
     authoritative state, and the edit it was made against is gone with the
     board it was made on: restoring it would paint a group the server no longer
     has. */
  it('leaves the board a whole read replaced alone when the edit it withdraws is refused', async () => {
    const g = group('g_1', 1, 'needs_you')
    answers.s1 = answer([g], 1)
    await store.refreshBoard()

    const withdraw = store.applyStatusLocally('g_1', 'completed', 99)
    expect(store.get().board!.groups[0]!.status).toBe('completed')

    /* The read the refusal asked for answers, and the server renamed the group. */
    answers.s1 = answer([{ ...g, title: 'Server renamed', updated_at: 500 }], 2)
    await store.refreshBoard()
    expect(store.get().board!.groups[0]!.title).toBe('Server renamed')

    withdraw()

    expect(store.get().board!.groups[0]!.title).toBe('Server renamed')
    expect(store.get().board!.groups[0]!.updated_at).toBe(500)
    expect(store.get().board!.groups[0]!.status).toBe('needs_you')
  })
})

describe('the board updating flag', () => {
  it('follows the updating events of the conversation on screen', () => {
    store.onBoardUpdating({ session_key: 's1', updating: true })
    expect(store.boardUpdating()).toBe(true)
    store.onBoardUpdating({ session_key: 's2', updating: false })
    expect(store.boardUpdating()).toBe(true)
    store.onBoardUpdating({ session_key: 's1', updating: false })
    expect(store.boardUpdating()).toBe(false)
  })

  it('adopts the flag from a board read asked after the last event', async () => {
    answers.s1 = { ...answer([], 1), updating: true }
    await store.refreshBoard()
    expect(store.boardUpdating()).toBe(true)
  })

  it('does not let a read asked before the start event clear the flag', async () => {
    const gate = held()
    const read = store.refreshBoard()
    store.onBoardUpdating({ session_key: 's1', updating: true })
    gate.release({ ...answer([], 1), updating: false })
    await read
    expect(store.boardUpdating()).toBe(true)
  })

  it('does not let a read asked before the end event raise the flag again', async () => {
    store.onBoardUpdating({ session_key: 's1', updating: true })
    const gate = held()
    const read = store.refreshBoard()
    store.onBoardUpdating({ session_key: 's1', updating: false })
    gate.release({ ...answer([], 1), updating: true })
    await read
    expect(store.boardUpdating()).toBe(false)
  })

  it('clears the flag when the conversation resets', () => {
    store.onBoardUpdating({ session_key: 's1', updating: true })
    store.reset()
    expect(store.boardUpdating()).toBe(false)
  })
})

/* A read answers with the board as it stood when it was asked. A delta, or a read
   that has seen a newer change_seq, describes a later state, and stands. */
describe('reads in flight', () => {
  it('keeps the newer read whichever lands last', async () => {
    const first = held()
    const older = store.refreshBoard()
    const second = held()
    const newer = store.refreshBoard()
    second.release(answer([group('g_new', 2)], 2))
    await newer
    first.release(answer([group('g_old', 1)], 1))
    await older
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_new'])
  })

  it('drops a read the conversation switch reset the store under', async () => {
    /* The switch resets this store before it moves the pointer, so the read's own
       session guard still passes when the answer lands. */
    const gate = held()
    const pending = store.refreshBoard()
    store.reset()
    gate.release(answer([group('g_old', 1)], 1))
    await expect(pending).resolves.toBe(false)
    expect(store.get().board).toBeNull()
    expect(store.get().boardLoaded).toBe(false)
  })
})

/* The switch resets the store before it moves the pointer; until the pointer
   moves, the panel's own reads, deltas and updating events are still addressed
   to the conversation being left. */
describe('a switch in flight', () => {
  it('drops a read the panel asks for the leaving conversation after the reset', async () => {
    store.reset()
    answers.s1 = answer([group('g_old', 1)], 7)
    await expect(store.refreshBoard()).resolves.toBe(false)
    expect(store.get().board).toBeNull()
    expect(store.get().boardLoaded).toBe(false)
  })

  it('ignores a delta and an updating event for the leaving conversation', async () => {
    store.reset()
    store.onBoardUpdated(delta(5, [group('g_old', 1)]))
    store.onBoardUpdating({ session_key: 's1', updating: true })
    expect(store.get().board).toBeNull()
    expect(store.boardUpdating()).toBe(false)
    setCurrent('s2')
    answers.s2 = answer([group('g_new', 1)], 1)
    await expect(store.refreshBoard()).resolves.toBe(true)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_new'])
  })

  it('reads the conversation arrived at once the pointer moves', async () => {
    store.reset()
    setCurrent('s2')
    answers.s2 = answer([group('g_2', 1)], 1)
    await expect(store.refreshBoard()).resolves.toBe(true)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_2'])
  })

  it('reads the same conversation again after a same-session reopen', async () => {
    store.reset('s1')
    answers.s1 = answer([group('g_1', 1)], 1)
    await expect(store.refreshBoard()).resolves.toBe(true)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_1'])
  })

  it('still refuses the leaving conversation when the switch names another one', async () => {
    store.reset('s2')
    answers.s1 = answer([group('g_old', 1)], 7)
    await expect(store.refreshBoard()).resolves.toBe(false)
    expect(store.get().board).toBeNull()
    setCurrent('s2')
    answers.s2 = answer([group('g_new', 1)], 1)
    await expect(store.refreshBoard()).resolves.toBe(true)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_new'])
  })
})

/* A switch that never lands leaves the pointer where it was, so the mark the
   reset put on the conversation still on screen has nothing to lift it: the
   switch tells the store the mark is spent, and the conversation the reader is
   still looking at reads and updates again. */
describe('a switch that failed', () => {
  it('reads the conversation still on screen again', async () => {
    store.reset('s2')
    store.settleSwitch()
    answers.s1 = answer([group('g_1', 1)], 7)
    await expect(store.refreshBoard()).resolves.toBe(true)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_1'])
  })

  it('applies a delta and an updating event for the conversation still on screen', async () => {
    answers.s1 = answer([group('g_1', 1)], 7)
    await store.refreshBoard()
    store.reset('s2')
    store.settleSwitch()
    /* The reset emptied the board and the counters with it, so the delta that
       arrives for the conversation still on screen is a gap: it must ask for a
       read rather than be dropped, and the event must land. */
    store.onBoardUpdated(delta(8, [group('g_2', 1)]))
    store.onBoardUpdating({ session_key: 's1', updating: true })
    expect(store.boardUpdating()).toBe(true)
    await settle()
    expect(asked).toEqual(['s1', 's1'])
    answers.s1 = answer([group('g_1', 1), group('g_2', 1)], 8)
    await expect(store.refreshBoard()).resolves.toBe(true)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_1', 'g_2'])
  })

  it('keeps refusing a conversation the pointer has moved to', async () => {
    store.reset('s2')
    setCurrent('s2')
    store.settleSwitch()
    answers.s1 = answer([group('g_old', 1)], 7)
    answers.s2 = answer([group('g_new', 1)], 1)
    await expect(store.refreshBoard()).resolves.toBe(true)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_new'])
  })

  it('leaves a same-session reopen readable without being told', async () => {
    store.reset('s1')
    store.settleSwitch()
    answers.s1 = answer([group('g_1', 1)], 1)
    await expect(store.refreshBoard()).resolves.toBe(true)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_1'])
  })
})

describe('a read that fails', () => {
  const down = async (): Promise<TasksBoardResult> => { throw new Error('gateway down') }

  it('settles, and the board is read again on the next change to the Tasks', async () => {
    store._resetForTests()
    source.board = down
    await expect(store.refreshBoard()).resolves.toBe(false)
    expect(store.get().boardLoaded).toBe(false)

    answers.s1 = answer([group('g_1', 1)], 1)
    source.board = async (key) => { asked.push(key); return answers[key]! }
    store.set({ ...store.get(), rows: [row('spawn', 'n1')] })
    await store.noticeUnplaced()
    expect(asked).toEqual(['s1'])
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_1'])
  })

  it('does not count a row as rechecked when the read for it failed', async () => {
    store._resetForTests()
    answers.s1 = answer([], 1)
    await store.refreshBoard()
    store.set({ ...store.get(), rows: [row('dag', 'RUN_LATE')] })
    source.board = down
    await store.noticeUnplaced()

    source.board = async (key) => { asked.push(key); return answers[key]! }
    asked = []
    await store.noticeUnplaced()
    expect(asked).toEqual(['s1'])
  })

  it('takes a lower sequence from a replacement database after a failed read', async () => {
    answers.s1 = { ...answer([group('g_old', 1)], 57), board_epoch: 'old' }
    await expect(store.refreshBoard()).resolves.toBe(true)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_old'])

    source.board = down
    await expect(store.refreshBoard()).resolves.toBe(false)

    /* The server's board was recreated while it could not be read. */
    answers.s1 = { ...answer([group('g_new', 1)], 1), board_epoch: 'rebuilt' }
    source.board = async (key) => { asked.push(key); return answers[key]! }
    await expect(store.refreshBoard()).resolves.toBe(true)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_new'])

    /* And a delta for the new state lands. */
    store.onBoardUpdated(delta(2, [group('g_newer', 1)], [], { board_epoch: 'rebuilt' }))
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_new', 'g_newer'])
  })

  it('still drops a read older than a delta seen since the last good read', async () => {
    answers.s1 = answer([group('g_new', 1)], 5)
    await expect(store.refreshBoard()).resolves.toBe(true)
    store.onBoardUpdated(delta(6, [group('g_newer', 1)]))

    /* A read that was already out when the delta landed describes the board
       before it: no failure happened, so the floor stands. */
    const gate = held()
    const pending = store.refreshBoard()
    store.onBoardUpdated(delta(7, [group('g_newest', 1)]))
    gate.release(answer([group('g_stale', 1)], 6))
    await expect(pending).resolves.toBe(false)
    expect(store.get().board?.groups.map((g) => g.id)).toEqual(['g_new', 'g_newer', 'g_newest'])
  })
})

describe('ordering', () => {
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
})

describe('groups that need the reader', () => {
  it('counts the groups of the board on screen that wait on the reader', async () => {
    expect(store.needingYou()).toBe(0)
    answers.s1 = answer(
      [group('a', 1, 'needs_you'), group('b', 2, 'idle'), group('c', 3, 'needs_you'), group('d', 4, 'completed')],
      1,
    )
    await store.refreshBoard()
    expect(store.needingYou()).toBe(2)
  })
})

describe('placement', () => {
  const placed = board([group('g_1', 1, 'idle', [{ kind: 'dag', id: 'RUN_A', summary: 'Review' }])])

  it('links a step to its rows, each descendant after the run it continues', () => {
    const rows = [row('dag', 'RUN_B'), row('dag', 'RUN_A'), row('spawn', 'other')]
    const linked = store.linkedRows(placed.groups[0]!.steps[0]!, rows, { RUN_B: 'RUN_A' })
    expect(linked.map((l) => [l.link.id, l.row?.id ?? null])).toEqual([['RUN_A', 'RUN_A'], ['RUN_B', 'RUN_B']])
  })

  it('keeps a link whose row is gone, with no row', () => {
    const linked = store.linkedRows(placed.groups[0]!.steps[0]!, [], {})
    expect(linked).toEqual([{ link: { kind: 'dag', id: 'RUN_A', summary: 'Review' }, row: null }])
  })

  it('counts a lineage-placed row as placed and leaves the rest unplaced', () => {
    const rows = [row('dag', 'RUN_A'), row('dag', 'RUN_B'), row('spawn', 'loose')]
    expect(store.unplacedRows(rows, placed, { RUN_B: 'RUN_A' }).map((r) => r.id)).toEqual(['loose'])
  })

  it('treats every row as unplaced when there is no board', () => {
    const rows = [row('dag', 'RUN_A'), row('spawn', 'loose')]
    expect(store.unplacedRows(rows, null, {}).map((r) => r.id)).toEqual(['RUN_A', 'loose'])
  })
})

describe('a new run nothing places', () => {
  it('re-reads the board once when the tasks list gains a dag row nothing places', async () => {
    answers.s1 = { board: placed(), change_seq: 1, lineage: {} }
    await store.refreshBoard()
    asked = []
    store.set({ ...store.get(), rows: [row('dag', 'RUN_A'), row('dag', 'RUN_NEW')] })
    await store.noticeUnplaced()
    await store.noticeUnplaced()
    expect(asked).toEqual(['s1'])
  })

  function placed(): TaskBoard {
    return board([group('g_1', 1, 'idle', [{ kind: 'dag', id: 'RUN_A', summary: 'Review' }])])
  }
})

/* The draft Answer puts in the composer: the group named, each question its
   latest event asked with a slot under it, the cursor in the first slot. */
describe('answering a group that needs the user', () => {
  beforeEach(() => {
    setTranslator((key, vars) => (key === 'gui.tasks.board.answer_head' ? `On "${vars?.title}":`
      : key === 'gui.tasks.board.answer_slot' ? 'Answer: ' : key))
  })
  afterEach(() => {
    resetTranslator()
    store.lendAnswer(null)
  })

  const asking = (questions: string[][]): TaskGroup => {
    const base = group('a', 1, 'needs_you')
    return { ...base, steps: questions.map((q, i) => ({ ...base.steps[0]!, id: `s_${i}`, questions: q })) }
  }

  it('drafts each question of the latest event with a slot for its answer, the cursor in the first', () => {
    const draft = store.answerDraft(asking([['An older one?'], ['Which fix?', 'Clear it too?']]))

    expect(draft.text).toBe('On "Matter a":\n1. Which fix?\nAnswer: \n2. Clear it too?\nAnswer: ')
    expect(draft.text.slice(0, draft.caret)).toBe('On "Matter a":\n1. Which fix?\nAnswer: ')
  })

  it('drafts the heading alone when the latest event named no question', () => {
    expect(store.answerDraft(group('a', 1, 'needs_you'))).toEqual({ text: 'On "Matter a":\n', caret: 15 })
  })

  it('hands the draft to the verb the composer lends, and does nothing unlent', () => {
    const seen: [string, number][] = []
    const g = asking([['Which fix?']])
    store.answer('s1', g)
    expect(store.moveOnFor('s1')).toBeNull()
    store.lendAnswer((text, caret) => { seen.push([text, caret]) })
    store.answer('s1', g)

    const draft = store.answerDraft(g)
    expect(seen).toEqual([[draft.text, draft.caret]])
  })

  /* The answer is a message about this group, as a Move on's is: its turn is kept
     to the group by the same note. */
  it('holds the group as the move-on of the conversation it answers in', () => {
    store.lendAnswer(() => {})
    store.answer('s1', asking([['Which fix?']]))

    expect(store.moveOnFor('s1')).toEqual({ sessionKey: 's1', groupId: 'a', title: 'Matter a', summary: 'where a stands' })
    store.clearMoveOn()
    store.answer(null, asking([['Which fix?']]))
    expect(store.get().moveOn).toBeNull()
  })
})

/* Move on: the matter the reader's next message is about, picked on a card and
   drawn above the composer until the message about it goes, which carries it to
   the server. */
describe('moving a group on', () => {
  const fix = { id: 'g_1', title: 'Fix bug A', summary: 'Cause found' }

  it('is held for the conversation it was picked in, and survives the switch that opens it', () => {
    store.moveOn('s1', fix)
    expect(store.moveOnFor('s1')).toEqual({ sessionKey: 's1', groupId: 'g_1', title: 'Fix bug A', summary: 'Cause found' })
    expect(store.moveOnFor('s2')).toBeNull()

    store.reset()
    expect(store.moveOnFor('s1')?.groupId).toBe('g_1')
    store.clearMoveOn()
    expect(store.moveOnFor('s1')).toBeNull()
  })

  it('is taken once, by the message about it, and is spent', () => {
    store.moveOn('s1', fix)

    expect(store.takeMoveOn('s2', 'next')).toBeNull()
    expect(store.moveOnFor('s1')?.groupId).toBe('g_1')
    expect(store.takeMoveOn('s1', 'next')?.moveOn).toBe('g_1')
    expect(store.takeMoveOn('s1', 'next')).toBeNull()

    expect(store.moveOnFor('s1')).toBeNull()
  })

  /* The server's note reaches only the turn the message opens; the words stay in
     the conversation after it, so the message names its group itself, with the
     heading Answer's draft opens with. */
  it('names the group at the head of the message it goes with', () => {
    store.moveOn('s1', fix)

    expect(store.takeMoveOn('s1', 'Patch it the way we said')).toEqual({
      text: 'On "Fix bug A":\nPatch it the way we said', moveOn: 'g_1',
    })
  })

  it('leaves a message that already names the group as it was written', () => {
    const answered = 'one more thing\n\nOn "Fix bug A":\n1. Which fix?\nAnswer: the second'
    store.moveOn('s1', fix)

    expect(store.takeMoveOn('s1', answered)).toEqual({ text: answered, moveOn: 'g_1' })
  })

  it('keeps a quote boundary at a blank line when there are no typed words', async () => {
    const { quotedMessage, withQuote } = await import('../../lib/quote')
    const raw = withQuote('', { answer: 1, text: 'First answer' })
    store.moveOn('s1', fix)

    const moved = store.takeMoveOn('s1', raw)
    expect(moved).toEqual({ text: `On "Fix bug A":\n\n${raw}`, moveOn: 'g_1' })
    expect(quotedMessage(moved!.text)).toEqual({ body: 'On "Fix bug A":', quote: { answer: 1, text: 'First answer' } })
  })
})
