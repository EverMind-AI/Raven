// @vitest-environment happy-dom
/* The tasks tab as a Task Board: groups newest first, threads that open in
   place, chips into the task pane, the Completed fold, Unassigned, and the
   flat list a conversation with no groups still gets. */

import { act, cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetTranslator, setTranslator } from '../../i18n/t'
import { setCurrent } from '../../lib/session'
import * as lang from '../../state/lang'
import { resetSources, setSources } from '../../state/sources'
import { installWsPane } from '../../test/wsPaneHarness'
import * as desk from '../desk/store'
import * as store from './store'
import { TasksPanel } from './TasksPage'

import type { TaskBoard, TaskGroup, TaskRow, TasksBoardDelta, TasksSource } from './types'

vi.mock('../transcript/source', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../transcript/source')>()),
  revealTurnAt: vi.fn(() => true),
}))

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const counts = (over: Partial<TaskRow['counts']> = {}) => (
  { total: 0, pending: 0, running: 0, completed: 0, failed: 0, skipped: 0, cancelled: 0, interrupted: 0, exception: 0, not_executed: 0, carried: 0, ...over }
)

const task = (over: Partial<TaskRow> & Pick<TaskRow, 'id' | 'kind' | 'status'>): TaskRow => ({
  task_summary: `summary of ${over.id}`, started_at: 1000, ended_at: null, agent: 'raven-code', handle: null,
  counts: counts(), nodes: [],
  ...over,
})

const NOW = Date.parse('2026-10-29T12:00:00Z')

const group = (id: string, created: number, status: TaskGroup['status'], links: [TaskRow['kind'], string][] = [], titles = [`moved ${id}`], summary = `where ${id} stands`): TaskGroup => ({
  id, title: `Matter ${id}`, summary, status, created_at: created, updated_at: created,
  steps: titles.map((title, i) => ({
    id: `s_${id}_${i}`, turn_at: new Date(created + i * 60_000).toISOString(), turn_id: `t_${id}_${i}`, title,
    summary: `what ${title} moved`, questions: [],
    tasks: i === titles.length - 1 ? links.map(([kind, tid]) => ({ kind, id: tid, summary: `summary of ${tid}` })) : [],
  })),
})

/* The questions the group's latest event asked. */
const asking = (g: TaskGroup, questions: string[]): TaskGroup => ({
  ...g, steps: g.steps.map((s, i) => (i === g.steps.length - 1 ? { ...s, questions } : s)),
})

let rows: TaskRow[] = []
let board: TaskBoard = { version: 1, groups: [], unassigned: [] }
let statusCalls: [string, string, string][] = []
let ignoreCalls: [string, string, string, string][] = []
/* The fixture server's change_seq: every read answers the current value, every
   write's delta takes the next. */
let seq = 0
let tasksSource: TasksSource

/* One write's delta, as the server sends it: the changed group whole, one
   change_seq on. */
const deltaFor = (g: TaskGroup, patch: Partial<TaskGroup> = {}): TasksBoardDelta => ({
  session_key: 's1', change_seq: ++seq, upserted_groups: [{ ...g, ...patch }], removed_groups: [],
})

const source = (): TasksSource => ({
  list: async () => rows,
  one: async () => null,
  stop: async () => true,
  node: async () => ({ dispatch: null, steps: [], answer: null, outputTruncated: false, messages: [] }),
  roster: async () => [],
  board: async () => ({ board, change_seq: seq, lineage: {} }),
  setGroupStatus: async (key, gid, status) => {
    statusCalls.push([key, gid, status])
    board = { ...board, groups: board.groups.map((g) => (g.id === gid ? { ...g, status, updated_at: Date.now() } : g)) }
    const changed = board.groups.find((g) => g.id === gid)
    return deltaFor(changed ?? group(gid, Date.now(), status))
  },
  /* The server's rule, as the board model keeps it: the question leaves its
     step, a group whose latest step then asks nothing goes idle, and its
     updated_at stays, so the card keeps its place. */
  ignoreQuestion: async (key, gid, sid, question) => {
    ignoreCalls.push([key, gid, sid, question])
    board = {
      ...board,
      groups: board.groups.map((g) => {
        if (g.id !== gid) return g
        const steps = g.steps.map((st) => (st.id === sid ? { ...st, questions: st.questions.filter((q) => q !== question) } : st))
        const waits = steps[steps.length - 1]!.questions.length > 0
        return { ...g, steps, status: g.status === 'needs_you' && !waits ? 'idle' : g.status }
      }),
    }
    const changed = board.groups.find((g) => g.id === gid)
    return deltaFor(changed ?? group(gid, Date.now(), 'idle'))
  },
})

const draw = async (): Promise<void> => {
  render(<TasksPanel />)
  await act(async () => { await store.refresh(); await store.refreshBoard() })
}

const $$ = (sel: string): HTMLElement[] => [...document.querySelectorAll<HTMLElement>(sel)]
const groupButtons = (): HTMLButtonElement[] => $$('.tkgroup') as HTMLButtonElement[]

beforeEach(() => {
  rows = []
  board = { version: 1, groups: [], unassigned: [] }
  statusCalls = []
  ignoreCalls = []
  seq = 0
  tasksSource = source()
  store._resetForTests()
  desk._resetForTests()
  installWsPane()
  setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
  setSources({
    tasks: tasksSource,
    workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
  })
  setCurrent('s1')
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
})

afterEach(() => {
  cleanup()
  resetSources()
  resetTranslator()
  lang._resetForTests()
  setCurrent(null)
  vi.useRealTimers()
})

describe('the task board', () => {
  it('lists open groups newest first, then a collapsed Completed fold with its count', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle'), group('b', NOW - 1e6, 'needs_you'), group('c', NOW - 2e6, 'completed'), group('d', NOW - 5e5, 'completed')]
    await draw()

    expect(groupButtons().map((b) => b.dataset.group)).toEqual(['b', 'a'])
    const fold = document.querySelector('.tkdonefold') as HTMLButtonElement
    expect(fold.textContent).toContain('gui.tasks.board.completed {"n":2}')
    expect(fold.getAttribute('aria-expanded')).toBe('false')

    fireEvent.click(fold)
    expect(fold.getAttribute('aria-expanded')).toBe('true')
    expect(groupButtons().map((b) => b.dataset.group)).toEqual(['b', 'a', 'd', 'c'])
    expect($$('.tkgroup.tkdone').map((b) => b.dataset.group)).toEqual(['d', 'c'])
  })

  it('puts a just-updated group above one that was updated earlier, even when created earlier', async () => {
    const older = group('b', NOW - 2e6, 'idle')
    const fresh = { ...group('a', NOW - 4e6, 'idle'), updated_at: NOW - 1e6 }
    board.groups = [older, fresh]
    await draw()

    expect(groupButtons().map((b) => b.dataset.group)).toEqual(['a', 'b'])
  })

  it('expands a group in place, aria-expanded true, its steps with no numbers', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle', [], ['found it', 'fixed it']), group('b', NOW - 1e6, 'idle')]
    await draw()
    const a = groupButtons().find((b) => b.dataset.group === 'a')!

    expect(a.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(a)
    expect(a.getAttribute('aria-expanded')).toBe('true')
    const thread = document.getElementById(a.getAttribute('aria-controls')!)!
    expect([...thread.querySelectorAll('.tksteptext')].map((n) => n.textContent)).toEqual(['found it', 'fixed it'])
    expect(thread.textContent).not.toMatch(/\b1\.|\b2\./)
    /* In place: under the card's status line, inside the card. The thread sits
       in the fold that takes its height to zero while the card is closed. */
    expect(a.nextElementSibling?.className).toBe('tkgfoot')
    expect(a.nextElementSibling?.nextElementSibling?.firstElementChild).toBe(thread)
  })

  it('keeps several groups open at once', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle'), group('b', NOW - 1e6, 'idle')]
    await draw()

    groupButtons().forEach((b) => fireEvent.click(b))
    expect(groupButtons().map((b) => b.getAttribute('aria-expanded'))).toEqual(['true', 'true'])
    expect($$('.tkthread')).toHaveLength(2)
  })

  it('opens the task pane from a chip, and leaves a chip with no row inert', async () => {
    rows = [task({ id: 'RUN_A', kind: 'dag', status: 'completed' })]
    board.groups = [group('a', NOW - 3e6, 'idle', [['dag', 'RUN_A'], ['spawn', 'gone_node']])]
    await draw()
    fireEvent.click(groupButtons()[0]!)

    const chips = $$('.tkchip')
    expect(chips).toHaveLength(2)
    expect(chips[1]!.tagName).toBe('SPAN')
    expect(chips[1]!.dataset.gone).toBe('1')
    fireEvent.click(chips[0]!)
    expect(desk.get().panes.some((p) => p.id === 'task:dag:RUN_A')).toBe(true)
  })

  it('shows a running graph s progress, nothing beside the pill for running subagents, else the age of its last step', async () => {
    rows = [
      task({ id: 'RUN_A', kind: 'dag', status: 'running', counts: counts({ total: 4, completed: 2 }) }),
      task({ id: 'n1', kind: 'spawn', status: 'running' }),
      task({ id: 'n2', kind: 'spawn', status: 'running' }),
    ]
    board.groups = [
      group('a', NOW - 3e6, 'idle', [['dag', 'RUN_A']]),
      group('b', NOW - 2e6, 'idle', [['spawn', 'n1'], ['spawn', 'n2']]),
      group('c', NOW - 1e6, 'needs_you'),
    ]
    await draw()
    const meta = (id: string): string | null =>
      groupButtons().find((b) => b.dataset.group === id)!.closest('.tkgcard')!.querySelector('.tkgmeta')?.textContent ?? null

    expect(meta('a')).toBe('gui.tasks.board.dag {"done":2,"total":4}')
    /* The pill already says it runs, and the foot counts its subagents. */
    expect(meta('b')).toBeNull()
    expect(meta('c')).toBeTruthy()
  })

  it('marks a group completed from its thread, and reopens a completed one', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle'), group('z', NOW - 4e6, 'completed')]
    await draw()

    fireEvent.click(groupButtons().find((b) => b.dataset.group === 'a')!)
    await act(async () => { fireEvent.click(document.querySelector('.tkgroupact') as HTMLElement) })
    expect(statusCalls).toEqual([['s1', 'a', 'completed']])
    expect(store.get().board?.groups.find((g) => g.id === 'a')?.status).toBe('completed')

    fireEvent.click(document.querySelector('.tkdonefold') as HTMLElement)
    fireEvent.click(groupButtons().find((b) => b.dataset.group === 'z')!)
    const reopen = document.getElementById('tkthread-z')!.querySelector('.tkgroupact') as HTMLElement
    expect(reopen.textContent).toBe('gui.tasks.board.reopen')
    await act(async () => { fireEvent.click(reopen) })
    expect(statusCalls.at(-1)).toEqual(['s1', 'z', 'idle'])
  })

  it('shows Unassigned only when a row is placed nowhere', async () => {
    rows = [task({ id: 'RUN_A', kind: 'dag', status: 'completed' }), task({ id: 'loose', kind: 'spawn', status: 'completed' })]
    board.groups = [group('a', NOW - 3e6, 'idle', [['dag', 'RUN_A']])]
    await draw()

    const fold = document.querySelector('.tkunassigned') as HTMLButtonElement
    expect(fold.textContent).toContain('gui.tasks.board.unassigned')
    expect(fold.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(fold)
    expect($$('.tklistrow .nm').map((n) => n.textContent)).toEqual(['summary of loose'])
  })

  it('has no Unassigned row when every row is placed', async () => {
    rows = [task({ id: 'RUN_A', kind: 'dag', status: 'completed' })]
    board.groups = [group('a', NOW - 3e6, 'idle', [['dag', 'RUN_A']])]
    await draw()

    expect(document.querySelector('.tkunassigned')).toBeNull()
  })

  it('scrolls the transcript to a step s turn when its text is clicked', async () => {
    const { revealTurnAt } = await import('../transcript/source')
    board.groups = [group('a', NOW - 3e6, 'idle')]
    await draw()
    fireEvent.click(groupButtons()[0]!)

    fireEvent.click(document.querySelector('.tksteptext') as HTMLElement)
    expect(revealTurnAt).toHaveBeenCalledWith(board.groups[0]!.steps[0]!.turn_at, 't_a_0')
  })

  it('shows, under a needs_you group s latest event, that event s summary', async () => {
    board.groups = [group('a', NOW - 3e6, 'needs_you', [], ['asked once', 'asked again'])]
    await draw()
    fireEvent.click(groupButtons()[0]!)

    const steps = $$('.tkstep')
    expect(steps[1]!.querySelector('.tkstepsum')?.textContent).toBe('what asked again moved')
    expect(steps[0]!.querySelector('.tkstepsum')).toBeNull()
    expect(steps.map((s) => s.hasAttribute('data-asks'))).toEqual([false, true])
  })

  it('shows no event summary once the group no longer needs the user', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle')]
    await draw()
    fireEvent.click(groupButtons()[0]!)

    expect(document.querySelector('.tkstepsum')).toBeNull()
    expect(document.querySelector('.tkstep[data-asks]')).toBeNull()
  })

  it('takes the reader to the event s turn from its summary too', async () => {
    const { revealTurnAt } = await import('../transcript/source')
    vi.mocked(revealTurnAt).mockClear()
    board.groups = [group('a', NOW - 3e6, 'needs_you')]
    await draw()
    fireEvent.click(groupButtons()[0]!)

    fireEvent.click(document.querySelector('.tkstepsum') as HTMLElement)
    expect(revealTurnAt).toHaveBeenCalledWith(board.groups[0]!.steps[0]!.turn_at, 't_a_0')
  })

  it('frames, on a needs_you card, the questions its latest event asked -- folded or open', async () => {
    board.groups = [asking(group('a', NOW - 3e6, 'needs_you', [], ['asked once', 'asked again']), ['Which fix?', 'Clear it too?'])]
    await draw()

    const listed = (): (string | null)[] => $$('.tkq .tkqtext').map((q) => q.textContent)
    expect(listed()).toEqual(['Which fix?', 'Clear it too?'])
    fireEvent.click(groupButtons()[0]!)
    expect(listed()).toEqual(['Which fix?', 'Clear it too?'])
  })

  it('frames each question in a box of its own, with an Ignore of its own', async () => {
    board.groups = [asking(group('a', NOW - 3e6, 'needs_you'), ['Which fix?', 'Clear it too?'])]
    await draw()

    expect($$('.tkq').map((q) => [q.querySelector('.tkqtext')?.textContent, q.querySelectorAll('button.tkqignore').length]))
      .toEqual([['Which fix?', 1], ['Clear it too?', 1]])
  })

  it('draws a question s Ignore as an icon button, keeping its accessible name', async () => {
    board.groups = [asking(group('a', NOW - 3e6, 'needs_you'), ['Which fix?'])]
    await draw()

    const label = 'gui.tasks.board.ignore_question {"n":1}'
    const ignore = document.querySelector('.tkq .tkqignore') as HTMLButtonElement
    expect(ignore.textContent).toBe('')
    expect(ignore.querySelector('svg')).not.toBeNull()
    expect(ignore.getAttribute('aria-label')).toBe(label)
    expect(ignore.getAttribute('data-tip')).toBe(label)
  })

  it('draws the whole-group Ignore as the same icon button', async () => {
    board.groups = [group('a', NOW - 3e6, 'needs_you')]
    await draw()

    const ignore = document.querySelector('.tkaskbtn[data-kind="ignore"]') as HTMLButtonElement
    expect(ignore.textContent).toBe('')
    expect(ignore.querySelector('svg')).not.toBeNull()
    expect(ignore.getAttribute('aria-label')).toBe('gui.tasks.board.ignore')
    expect(ignore.getAttribute('data-tip')).toBe('gui.tasks.board.ignore')
  })

  it('an Ignore sets its one question aside, and the answer draft drops it too', async () => {
    board.groups = [asking(group('a', NOW - 3e6, 'needs_you'), ['Which fix?', 'Clear it too?'])]
    await draw()

    await act(async () => { fireEvent.click($$('.tkq')[1]!.querySelector('.tkqignore') as HTMLElement) })
    expect(ignoreCalls).toEqual([['s1', 'a', board.groups[0]!.steps[0]!.id, 'Clear it too?']])
    expect($$('.tkq .tkqtext').map((q) => q.textContent)).toEqual(['Which fix?'])
    expect(store.answerDraft(board.groups[0]!).text).not.toContain('Clear it too?')
  })

  it('setting the last question aside leaves the group idle and the card without questions', async () => {
    board.groups = [asking(group('a', NOW - 3e6, 'needs_you'), ['Which fix?'])]
    await draw()

    await act(async () => { fireEvent.click(document.querySelector('.tkqignore') as HTMLElement) })
    expect(board.groups[0]!.status).toBe('idle')
    expect(document.querySelector('.tkask')).toBeNull()
  })

  /* The click answers itself: the question leaves on the click frame, and the
     write's delta -- or, when the write is refused, the whole read it falls
     back to -- says whether that was right. */
  it('an Ignore removes the question before the RPC answers', async () => {
    let release: (d: TasksBoardDelta) => void = () => {}
    tasksSource.ignoreQuestion = () => new Promise((resolve) => { release = resolve })
    board.groups = [asking(group('a', NOW - 3e6, 'needs_you'), ['Which fix?'])]
    await draw()

    await act(async () => { fireEvent.click(document.querySelector('.tkqignore') as HTMLElement) })
    expect(document.querySelector('.tkq')).toBeNull()
    const g = board.groups[0]!
    await act(async () => {
      release(deltaFor(g, { status: 'idle', steps: g.steps.map((s) => ({ ...s, questions: [] })) }))
    })
    expect(document.querySelector('.tkq')).toBeNull()
  })

  it('a refused Ignore restores the question', async () => {
    let refuse: (e: Error) => void = () => {}
    tasksSource.ignoreQuestion = () => new Promise((_, reject) => { refuse = reject })
    board.groups = [asking(group('a', NOW - 3e6, 'needs_you'), ['Which fix?'])]
    await draw()

    await act(async () => { fireEvent.click(document.querySelector('.tkqignore') as HTMLElement) })
    expect(document.querySelector('.tkq')).toBeNull()
    await act(async () => { refuse(new Error('refused')) })
    expect(document.querySelector('.tkq')).not.toBeNull()
  })

  it('restores a refused Ignore even when all the resync reads fail', async () => {
    tasksSource.ignoreQuestion = async () => { throw new Error('write refused') }
    board.groups = [asking(group('a', NOW - 3e6, 'needs_you'), ['Which fix?'])]
    await draw()

    const read = vi.fn(async () => { throw new Error('read refused') })
    tasksSource.board = read
    await act(async () => { fireEvent.click(document.querySelector('.tkqignore') as HTMLElement) })

    expect(read).toHaveBeenCalledTimes(3)
    expect(document.querySelector('.tkqtext')?.textContent).toBe('Which fix?')
  })

  /* A refused write re-reads the board, but a read that a pushed delta outran
     answers an older change_seq and is dropped (store.refreshBoard) -- one
     attempt would leave the optimistic removal on screen for good. */
  it('a refused Ignore asks again when a push outruns the first board read', async () => {
    let refuse: (e: Error) => void = () => {}
    tasksSource.ignoreQuestion = () => new Promise((_, reject) => { refuse = reject })
    board.groups = [
      asking(group('a', NOW - 3e6, 'needs_you'), ['Which fix?']),
      group('b', NOW - 2e6, 'idle'),
    ]
    await draw()

    /* The first read after the refusal describes the board before the push,
       and the second answers the state the push left. */
    let reads = 0
    tasksSource.board = async () => {
      reads += 1
      return { board, change_seq: reads === 1 ? 0 : 1, lineage: {} }
    }

    await act(async () => { fireEvent.click(document.querySelector('.tkqignore') as HTMLElement) })
    expect(document.querySelector('.tkq')).toBeNull()
    await act(async () => {
      /* A delta about another group lands while the write is in flight, so the
         read started by the refusal is behind it. */
      store.onBoardUpdated({
        session_key: 's1', change_seq: 1, upserted_groups: [board.groups[1]!], removed_groups: [],
      })
      refuse(new Error('refused'))
    })

    expect(reads).toBe(2)
    expect(document.querySelector('.tkq')).not.toBeNull()
  })

  /* Ignore, then Answer on the right: the order the confirm sheet keeps, the
     way ahead last. */
  /* The questions belong to the group's latest progress: folded, they close the
     card under its head; open, they follow the last event, and the row of
     actions -- Mark completed, Ignore, Answer -- closes the card. */
  it('puts the questions at the bottom of the card, after the latest event', async () => {
    board.groups = [asking(group('a', NOW - 3e6, 'needs_you', [], ['asked once', 'asked again']), ['Which fix?'])]
    await draw()

    const card = $$('.tkgcard')[0]!
    /* The folded ask block sits above the thread's fold, which is what holds
       the thread's height at zero until the card opens. */
    expect(card.lastElementChild?.previousElementSibling?.className).toBe('tkask')
    fireEvent.click(groupButtons()[0]!)

    const thread = card.querySelector('.tkthread')!
    expect(card.lastElementChild?.firstElementChild).toBe(thread)
    const latest = [...thread.querySelectorAll('.tkstep')].at(-1)!
    const list = thread.querySelector('.tkasklist')!
    expect(latest.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect([...thread.lastElementChild!.querySelectorAll('button')].map((b) => b.className)).toEqual([
      'tkgroupact', 'tkmove', 'tkaskbtn',
    ])
    expect(card.querySelectorAll('.tkasklist')).toHaveLength(1)
  })

  it('offers Ignore and Answer only while the group needs the user', async () => {
    board.groups = [
      asking(group('a', NOW - 3e6, 'needs_you'), ['Which fix?']),
      asking(group('b', NOW - 4e6, 'idle'), ['Which fix?']),
    ]
    await draw()

    expect($$('.tkgcard').map((c) => [...c.querySelectorAll<HTMLElement>('.tkaskbtn')].map((b) => b.dataset.kind)))
      .toEqual([['answer'], []])
    expect($$('.tkasklist')).toHaveLength(1)
  })

  it('offers both to a needs_you group whose latest event named no question, with no list', async () => {
    board.groups = [group('a', NOW - 3e6, 'needs_you')]
    await draw()

    expect(document.querySelector('.tkasklist')).toBeNull()
    expect($$('.tkaskbtn').map((b) => b.dataset.kind)).toEqual(['ignore', 'answer'])
  })

  it('Answer hands the composer this group s answer draft', async () => {
    const seen: [string, number][] = []
    store.lendAnswer((text, caret) => { seen.push([text, caret]) })
    board.groups = [asking(group('a', NOW - 3e6, 'needs_you'), ['Which fix?'])]
    await draw()

    fireEvent.click(document.querySelector('.tkaskbtn[data-kind="answer"]') as HTMLElement)
    const draft = store.answerDraft(board.groups[0]!)
    expect(seen).toEqual([[draft.text, draft.caret]])
    store.lendAnswer(null)
  })

  it('Answer holds the group as the move-on of the conversation on screen', async () => {
    store.lendAnswer(() => {})
    board.groups = [asking(group('a', NOW - 3e6, 'needs_you'), ['Which fix?'])]
    await draw()

    fireEvent.click(document.querySelector('.tkaskbtn[data-kind="answer"]') as HTMLElement)
    expect(store.moveOnFor('s1')).toEqual({ sessionKey: 's1', groupId: 'a', title: 'Matter a', summary: 'where a stands' })
    store.lendAnswer(null)
  })

  it('a group that asks no question keeps the one Ignore, which sets it idle', async () => {
    board.groups = [group('a', NOW - 3e6, 'needs_you')]
    await draw()

    await act(async () => { fireEvent.click(document.querySelector('.tkaskbtn[data-kind="ignore"]') as HTMLElement) })
    expect(statusCalls.at(-1)).toEqual(['s1', 'a', 'idle'])
    expect(document.querySelector('.tkask')).toBeNull()
  })

  it('carries each group s status on its row', async () => {
    board.groups = (['needs_you', 'running', 'idle'] as const).map((st, i) => group(st, NOW - (i + 1) * 1e6, st))
    await draw()

    expect(groupButtons().map((b) => [b.dataset.group, b.dataset.st])).toEqual([
      ['needs_you', 'needs_you'], ['running', 'running'], ['idle', 'idle'],
    ])
  })

  it('shows the group s summary under its title in plain text, not its last step', async () => {
    board.groups = [group('a', NOW - 1e6, 'idle', [], ['found it', 'fixed it'], 'fix in, the user checks it')]
    await draw()

    const line = groupButtons()[0]!.querySelector('.st')!
    expect(line.textContent).toBe('fix in, the user checks it')
    expect(line.tagName).toBe('SPAN')
  })

  it('draws no second line for a group with no summary yet', async () => {
    board.groups = [group('a', NOW - 1e6, 'idle', [], ['found it'], '')]
    await draw()

    expect(groupButtons()[0]!.querySelector('.st')).toBeNull()
  })

  it('draws a flat row s second line in plain text, not a struck-through s', async () => {
    rows = [task({ id: 'a', kind: 'dag', status: 'completed', ended_at: 61_000 })]
    await draw()

    const line = document.querySelector('.tklistrow .st')!
    expect(line.textContent).not.toBe('')
    expect(line.tagName).toBe('SPAN')
  })

  it('marks each event by the Tasks it started: spinning while one runs, failed when one failed, else done', async () => {
    rows = [
      task({ id: 'n1', kind: 'spawn', status: 'running' }),
      task({ id: 'n2', kind: 'spawn', status: 'completed' }),
      task({ id: 'n3', kind: 'spawn', status: 'failed' }),
    ]
    const g = group('a', NOW - 3e6, 'idle', [], ['dispatched one', 'finished one', 'lost one', 'just talked'])
    const started = [['n1'], ['n2'], ['n3'], []]
    g.steps.forEach((s, i) => { s.tasks = started[i]!.map((id) => ({ kind: 'spawn' as const, id, summary: id })) })
    board.groups = [g]
    await draw()
    fireEvent.click(groupButtons()[0]!)

    const events = $$('.tkstep')
    expect(events.map((e) => e.dataset.st)).toEqual(['run', 'ok', 'error', 'ok'])
    expect(events.map((e) => e.querySelector('.tksr')?.textContent)).toEqual([
      'gui.tasks.running', 'gui.tasks.st_completed', 'gui.tasks.st_failed', 'gui.tasks.st_completed',
    ])

    rows = [{ ...rows[0]!, status: 'completed' }, rows[1]!, rows[2]!]
    await act(async () => { await store.refresh() })
    expect($$('.tkstep')[0]!.dataset.st).toBe('ok')
  })

  it('draws the flat list a conversation with no groups has always had', async () => {
    rows = [task({ id: 'a', kind: 'dag', status: 'running' })]
    await draw()

    expect(groupButtons()).toHaveLength(0)
    expect(document.querySelector('.tkunassigned')).toBeNull()
    expect($$('.tklistrow .nm').map((n) => n.textContent)).toEqual(['summary of a'])
  })
})

describe('a focus request from the task board page', () => {
  let scrolled: Element[] = []
  const real = Element.prototype.scrollIntoView

  beforeEach(() => {
    scrolled = []
    Element.prototype.scrollIntoView = function (this: Element) { scrolled.push(this) } as Element['scrollIntoView']
  })

  afterEach(() => {
    Element.prototype.scrollIntoView = real
  })

  const button = (id: string): HTMLButtonElement => groupButtons().find((b) => b.dataset.group === id)!

  it('a focus request expands its group once and clears', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle'), group('b', NOW - 1e6, 'idle')]
    store.requestFocus('s1', 'a')
    await draw()

    expect(button('a').getAttribute('aria-expanded')).toBe('true')
    expect(button('b').getAttribute('aria-expanded')).toBe('false')
    expect(scrolled).toEqual([button('a')])
    expect(store.focusFor('s1')).toBe(null)
  })

  it('a focus request for a group the board lacks is dropped', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle')]
    store.requestFocus('s1', 'gone')
    await draw()

    expect(store.focusFor('s1')).toBe(null)
    expect(button('a').getAttribute('aria-expanded')).toBe('false')
    expect(scrolled).toEqual([])
  })

  it('a focus request on a board with no groups is dropped too', async () => {
    store.requestFocus('s1', 'a')
    await draw()

    expect(store.focusFor('s1')).toBe(null)
  })

  it('a focus request on a completed group opens the Completed fold to it', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle'), group('c', NOW - 2e6, 'completed')]
    store.requestFocus('s1', 'c')
    await draw()

    expect(document.querySelector('.tkdonefold')!.getAttribute('aria-expanded')).toBe('true')
    expect(button('c').getAttribute('aria-expanded')).toBe('true')
    expect(scrolled).toEqual([button('c')])
  })

  it('a focus request for another conversation waits for it', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle')]
    store.requestFocus('s2', 'a')
    await draw()

    expect(button('a').getAttribute('aria-expanded')).toBe('false')
    expect(store.focusFor('s2')).toBe('a')
    expect(store.focusFor('s1')).toBe(null)
  })

  it('a focus request outlives the reset a conversation switch makes', () => {
    store.requestFocus('s2', 'a')
    store.reset()

    expect(store.focusFor('s2')).toBe('a')
    store.clearFocus()
    expect(store.focusFor('s2')).toBe(null)
  })

  it('a request made while the board is already drawn still lands', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle')]
    await draw()
    await act(async () => { store.requestFocus('s1', 'a') })

    expect(button('a').getAttribute('aria-expanded')).toBe('true')
    expect(store.focusFor('s1')).toBe(null)
  })
})

describe('the group cards', () => {
  const pill = (id: string): HTMLElement =>
    groupButtons().find((b) => b.dataset.group === id)!.querySelector<HTMLElement>('.tkpill')!

  it('draws each group as a card: its status in front of the title, the summary, then the meta in the foot', async () => {
    board.groups = [group('a', NOW - 1e6, 'needs_you', [], ['asked'], 'two findings so far')]
    await draw()

    const card = document.querySelector<HTMLElement>('.tkboard .tkgcard')!
    const head = card.querySelector<HTMLElement>('.tkgroup')!
    expect([pill('a').dataset.tone, pill('a').textContent]).toEqual(['needs_you', 'gui.tasks.page.col_needs_you'])
    expect(groupButtons()[0]!.hasAttribute('title')).toBe(false)
    expect(head.querySelector('.nm')!.textContent).toBe('Matter a')
    expect(head.querySelector('.st')!.textContent).toBe('two findings so far')
    /* The status leads the title's line, so the reader sees what a group needs
       before reading what it is. */
    const status = head.querySelector('.tkpill')!
    expect(status.compareDocumentPosition(head.querySelector('.nm')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(status.parentElement).toBe(head.querySelector('.nm')!.parentElement)
    expect(card.querySelector('.tkgfoot .tkpill')).toBeNull()
    expect(card.querySelector('.tkgfoot .tkgmeta')!.textContent).not.toBe('')
    expect(card.dataset.cat).toBe('needs_you')
  })

  it('a Task still running makes an open group running, and none makes it idle, whatever the model wrote', async () => {
    rows = [
      task({ id: 'n1', kind: 'spawn', status: 'running' }),
      task({ id: 'n2', kind: 'spawn', status: 'running' }),
      task({ id: 'n3', kind: 'spawn', status: 'completed' }),
    ]
    board.groups = [
      group('a', NOW - 1e6, 'idle', [['spawn', 'n1']]),
      group('w', NOW - 2e6, 'needs_you', [['spawn', 'n2']]),
      group('r', NOW - 3e6, 'running', [['spawn', 'n3']]),
      group('p', NOW - 4e6, 'idle'),
    ]
    await draw()

    expect([pill('a').dataset.tone, pill('a').textContent]).toEqual(['running', 'gui.tasks.page.col_running'])
    expect([pill('w').dataset.tone, pill('w').textContent]).toEqual(['needs_you', 'gui.tasks.page.col_needs_you'])
    expect([pill('r').dataset.tone, pill('r').textContent]).toEqual(['idle', 'gui.tasks.page.col_idle'])
    expect([pill('p').dataset.tone, pill('p').textContent]).toEqual(['idle', 'gui.tasks.page.col_idle'])
  })

  it('a completed group wears the completed pill, and reopening it makes it idle', async () => {
    board.groups = [group('a', NOW - 1e6, 'idle'), group('z', NOW - 2e6, 'completed')]
    await draw()
    fireEvent.click(document.querySelector('.tkdonefold') as HTMLElement)

    expect([pill('z').dataset.tone, pill('z').textContent]).toEqual(['completed', 'gui.tasks.page.col_completed'])
    fireEvent.click(groupButtons().find((b) => b.dataset.group === 'z')!)
    await act(async () => { fireEvent.click(document.getElementById('tkthread-z')!.querySelector('.tkgroupact') as HTMLElement) })
    expect(statusCalls.at(-1)).toEqual(['s1', 'z', 'idle'])
  })

  it('a card counts its events and subagents, and an open one hands Move on to its thread', async () => {
    rows = [
      task({ id: 'RUN_A', kind: 'dag', status: 'completed', counts: counts({ total: 2 }) }),
      task({ id: 'n1', kind: 'spawn', status: 'completed' }),
    ]
    board.groups = [group('a', NOW - 1e6, 'idle', [['dag', 'RUN_A'], ['spawn', 'n1'], ['spawn', 'gone']], ['one', 'two'])]
    await draw()

    const foot = document.querySelector('.tkgcard .tkgfoot')!
    expect(foot.textContent).toContain('gui.tasks.page.events {"n":2}')
    expect(foot.textContent).toContain('gui.tasks.page.sub_agents {"n":4}')

    fireEvent.click(groupButtons()[0]!)
    expect(document.querySelector('.tkgcard .tkgfoot')!.textContent).toContain('gui.tasks.page.events {"n":2}')
    expect(document.querySelector('.tkgcard .tkgfoot .tkmove')).toBeNull()
    expect(document.querySelector('.tkgcard #tkthread-a .tkmove')).not.toBeNull()
  })

  it('moves a group on from its folded foot and from its open thread, without folding or unfolding it', async () => {
    const focus = vi.fn()
    store.lendFocus(focus)
    board.groups = [group('a', NOW - 1e6, 'idle')]
    await draw()

    expect(document.querySelector('.tkgroup .tkgfoot')).toBeNull()
    fireEvent.click(document.querySelector('.tkgcard > .tkgfoot .tkmove') as HTMLElement)
    expect(store.moveOnFor('s1')).toEqual({ sessionKey: 's1', groupId: 'a', title: 'Matter a', summary: 'where a stands' })
    expect(groupButtons()[0]!.getAttribute('aria-expanded')).toBe('false')
    expect(focus).toHaveBeenCalledTimes(1)

    store.clearMoveOn()
    fireEvent.click(groupButtons()[0]!)
    fireEvent.click(document.querySelector('#tkthread-a .tkthreadacts .tkmove') as HTMLElement)
    expect(store.moveOnFor('s1')?.groupId).toBe('a')
    store.lendFocus(null)
  })

  it('counts a Task placed on several events once', async () => {
    rows = [task({ id: 'n1', kind: 'spawn', status: 'completed' })]
    const g = group('a', NOW - 1e6, 'idle', [['spawn', 'n1']], ['sent it', 'checked on it'])
    g.steps[0]!.tasks = [...g.steps[1]!.tasks]
    board.groups = [g]
    await draw()

    expect(document.querySelector('.tkgcard .tkgfoot')!.textContent).toContain('gui.tasks.page.sub_agents {"n":1}')
  })

  it('keeps the thread and its action inside the card, the thread right after the status line', async () => {
    board.groups = [group('a', NOW - 1e6, 'idle')]
    await draw()
    fireEvent.click(groupButtons()[0]!)

    const card = document.querySelector('.tkgcard')!
    const thread = document.getElementById('tkthread-a')!
    expect(card.contains(thread) && card.contains(thread.querySelector('.tkgroupact'))).toBe(true)
    const foot = card.querySelector('.tkgfoot')!
    expect(groupButtons()[0]!.nextElementSibling).toBe(foot)
    expect(foot.nextElementSibling?.firstElementChild).toBe(thread)
  })

  it('names the Task kind apart in a chip and keeps the chip s words', async () => {
    rows = [task({ id: 'n1', kind: 'spawn', status: 'completed', task_summary: 'look' })]
    board.groups = [group('a', NOW - 1e6, 'idle', [['spawn', 'n1']])]
    await draw()
    fireEvent.click(groupButtons()[0]!)

    const chip = document.querySelector('.tkchip')!
    expect(chip.querySelector('.tkchipk')!.textContent).toBe('spawn')
    expect(chip.textContent).toBe('spawn · look')
  })

  it('leaves the flat list of a conversation with no groups as it was', async () => {
    rows = [task({ id: 'n1', kind: 'spawn', status: 'completed' })]
    await draw()

    expect(document.querySelector('.tkboard')).toBeNull()
    expect(document.querySelector('.tkgcard')).toBeNull()
  })
})

describe('cards moving when the board is replaced', () => {
  type Slide = {
    el: HTMLElement
    from: string
    opts: KeyframeAnimationOptions
    cancelled: boolean
    finish(): void
  }

  let slides: Slide[] = []
  const was = {
    animate: Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'animate'),
    offsetTop: Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetTop'),
  }
  const restore = (name: 'animate' | 'offsetTop'): void => {
    const d = was[name]
    if (d) Object.defineProperty(HTMLElement.prototype, name, d)
    else delete (HTMLElement.prototype as unknown as Record<string, unknown>)[name]
  }
  const card = (id: string): HTMLElement =>
    groupButtons().find((b) => b.dataset.group === id)!.closest<HTMLElement>('.tkgcard')!
  const update = async (groups: TaskGroup[]): Promise<void> => {
    board = { ...board, groups }
    const delta = { session_key: 's1', change_seq: ++seq, upserted_groups: groups, removed_groups: [] }
    await act(async () => { store.onBoardUpdated(delta) })
  }

  beforeEach(() => {
    slides = []
    Object.defineProperty(HTMLElement.prototype, 'animate', {
      configurable: true,
      value: function (this: HTMLElement, keyframes: { transform?: string }[], opts: KeyframeAnimationOptions): Animation {
        const heard: Record<string, (() => void)[]> = {}
        const slide: Slide = {
          el: this,
          from: keyframes[0]?.transform ?? '',
          opts,
          cancelled: false,
          finish: () => { for (const fn of heard.finish ?? []) fn() },
        }
        slides.push(slide)
        return {
          addEventListener: (type: string, fn: () => void) => { (heard[type] ||= []).push(fn) },
          /* The browser queues a cancel's event as a task; dispatch it as one,
             so a settle that needs the event early cannot pass here. */
          cancel: () => { slide.cancelled = true; queueMicrotask(() => { for (const fn of heard.cancel ?? []) fn() }) },
        } as unknown as Animation
      },
    })
    /* The column as a browser would lay it out: each moving item sits below the
       ones before it, and an open card is taller than a folded one. */
    Object.defineProperty(HTMLElement.prototype, 'offsetTop', {
      configurable: true,
      get(this: HTMLElement) {
        const items = [...document.querySelectorAll<HTMLElement>('.tkboard [data-slide]')]
        const at = items.indexOf(this)
        return at < 0 ? 0 : items.slice(0, at).reduce((y, el) => y + (el.hasAttribute('data-open') ? 300 : 100), 0)
      },
    })
  })

  afterEach(() => {
    restore('animate')
    restore('offsetTop')
    vi.unstubAllGlobals()
  })

  it('slides a reordered card from where it was to where it is, and lifts it while it rises', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle'), group('b', NOW - 1e6, 'idle')]
    await draw()
    expect(slides).toEqual([])

    /* a was below b; an update makes a the newest, so it rises to the top. */
    await update([{ ...board.groups[0]!, updated_at: NOW }, board.groups[1]!])

    const rising = slides.find((s) => s.el === card('a'))!
    expect(rising.from).toBe('translate(0px, 100px)')
    expect(rising.opts).toMatchObject({ duration: 280, easing: 'ease' })
    expect(card('a').style.zIndex).toBe('2')

    const falling = slides.find((s) => s.el === card('b'))!
    expect(falling.from).toBe('translate(0px, -100px)')
    expect(card('b').style.zIndex).toBe('')

    rising.finish()
    expect(card('a').style.zIndex).toBe('')
  })

  it('cancels a move still in flight and starts the next from the layout', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle'), group('b', NOW - 2e6, 'idle'), group('c', NOW - 1e6, 'idle')]
    await draw() /* order: c, b, a */

    await update([{ ...board.groups[0]!, updated_at: NOW }, board.groups[1]!, board.groups[2]!]) /* a, c, b */
    const first = slides.find((s) => s.el === card('a'))!
    expect(first.from).toBe('translate(0px, 200px)')

    await update([board.groups[0]!, { ...board.groups[1]!, updated_at: NOW + 1 }, board.groups[2]!]) /* b, a, c */
    expect(first.cancelled).toBe(true)
    const second = slides.filter((s) => s.el === card('a')).at(-1)!
    expect(second).not.toBe(first)
    expect(second.from).toBe('translate(0px, -100px)')
    /* Turned back downward: the raise from the first move is already gone,
       not waiting for the cancelled animation's queued event. */
    expect(card('a').style.zIndex).toBe('')
  })

  it('does not animate under less motion, but still measures the move', async () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true }))
    board.groups = [group('a', NOW - 3e6, 'idle'), group('b', NOW - 1e6, 'idle')]
    await draw()

    await update([{ ...board.groups[0]!, updated_at: NOW }, board.groups[1]!])
    expect(slides).toEqual([])
    expect(groupButtons().map((b) => b.dataset.group)).toEqual(['a', 'b'])

    /* The preference goes back to motion: the next move measures from where the
       quiet update left the cards, not from before it. */
    vi.stubGlobal('matchMedia', () => ({ matches: false }))
    await update([board.groups[0]!, { ...board.groups[1]!, updated_at: NOW + 1 }])
    const rising = slides.find((s) => s.el === card('b'))!
    expect(rising.from).toBe('translate(0px, 100px)')
  })

  it('does not animate a local re-layout, only a board replacement', async () => {
    board.groups = [group('a', NOW - 1e6, 'idle'), group('b', NOW - 2e6, 'idle')]
    await draw()
    expect(slides).toEqual([])

    /* Opening a grows its card and pushes b down: a local commit, not an update. */
    fireEvent.click(groupButtons().find((b) => b.dataset.group === 'a')!)
    expect(card('a').dataset.open).toBe('true')
    expect(slides).toEqual([])

    /* The next board update keeps the same order: it must measure from where
       the local commit left the cards, not from before the card grew. */
    await update([board.groups[0]!, board.groups[1]!])
    expect(slides).toEqual([])
  })

  it('does not carry a position across a conversation switch', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle'), group('b', NOW - 1e6, 'idle')]
    await draw()

    /* The next conversation's board, ready before the switch: the panel
       re-reads on reset, so this is what that read finds. */
    board = { version: 1, groups: [group('a', NOW - 1e6, 'idle')], unassigned: [] }
    await act(async () => {
      /* The switch resets the store before it moves the pointer; the read for
         the conversation arrived at follows. */
      store.reset('s2')
      setCurrent('s2')
      await store.refreshBoard()
    })

    expect(groupButtons().map((b) => b.dataset.group)).toEqual(['a'])
    expect(slides).toEqual([])
  })

  it('slides the Completed fold and a group joining it', async () => {
    board.groups = [group('p', NOW - 1e6, 'idle'), group('a', NOW - 2e6, 'idle'), group('z', NOW - 3e6, 'completed')]
    await draw() /* open: p, a */
    fireEvent.click(document.querySelector('.tkdonefold') as HTMLElement)
    expect(slides).toEqual([])

    /* a joins the open fold as its newest group. */
    await update([
      board.groups[0]!,
      { ...board.groups[1]!, status: 'completed', updated_at: NOW },
      board.groups[2]!,
    ])

    const fold = slides.find((s) => s.el === document.querySelector('.tkdonefold'))!
    expect(fold.from).toBe('translate(0px, 100px)')
    const moved = slides.find((s) => s.el === card('a'))!
    expect(moved.from).toBe('translate(0px, -100px)')
  })

  it('keeps the optimistic Ignore and triggers one resync read on first SQLite migration', async () => {
    board.groups = [asking(group('a', NOW - 3e6, 'needs_you'), ['Which fix?'])]
    await draw()

    let boardReads = 0
    let releaseRead: (res: { board: TaskBoard; change_seq: number; board_epoch: string; lineage: Record<string, string> }) => void = () => {}
    tasksSource.board = () => {
      boardReads += 1
      return new Promise((resolve) => { releaseRead = resolve })
    }

    let releaseIgnore: (d: TasksBoardDelta) => void = () => {}
    tasksSource.ignoreQuestion = () => new Promise((resolve) => { releaseIgnore = resolve })

    await act(async () => { fireEvent.click(document.querySelector('.tkqignore') as HTMLElement) })
    expect(document.querySelector('.tkq')).toBeNull()

    const migratedGroup = {
      ...board.groups[0]!,
      status: 'idle' as const,
      steps: board.groups[0]!.steps.map((s) => ({ ...s, questions: [] })),
    }
    const migratedDelta: TasksBoardDelta = {
      session_key: 's1',
      change_seq: 1,
      board_epoch: 'sqlite-1',
      upserted_groups: [migratedGroup],
      removed_groups: [],
    }

    await act(async () => {
      store.onBoardUpdated(migratedDelta)
      releaseIgnore(migratedDelta)
    })

    expect(document.querySelector('.tkq')).toBeNull()
    expect(boardReads).toBe(1)

    await act(async () => {
      releaseRead({
        board: { version: 1, groups: [migratedGroup], unassigned: [] },
        change_seq: 1,
        board_epoch: 'sqlite-1',
        lineage: {},
      })
    })
    expect(document.querySelector('.tkq')).toBeNull()
  })
})
