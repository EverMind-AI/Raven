// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render } from '@testing-library/react'
// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { I18N, resetTranslator, setTranslator } from '../../i18n/t'
import { setCurrent } from '../../lib/session'
import * as lang from '../../state/lang'
import { resetSources, setSources } from '../../state/sources'
import { get as toastGet } from '../../state/toast'
import { installWsPane } from '../../test/wsPaneHarness'
import * as desk from '../desk/store'
import { stagePaint as realStagePaint } from '../transcript/source'
import * as transcriptStore from '../transcript/store'
import * as workspace from '../workspace/store'
import * as store from './store'
import { TaskPane, TasksPanel } from './TasksPage'

import type { StageOpts, TranscriptSource } from '../transcript/types'
import type { WsChange } from '../workspace/types'
import type { NodeRecord, SubagentRow, TaskNode, TaskRow, TasksSource } from './types'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let rows: TaskRow[] = []
let roster: SubagentRow[] = []
/* A record as the tests write it: the three read-off fields, with the raw
   messages derived from them unless a case spells its own. */
type RecordIn = Omit<NodeRecord, 'messages'> & { messages?: NodeRecord['messages'] }
let record: RecordIn = { dispatch: null, steps: [], answer: null, outputTruncated: false }
function withMessages(r: RecordIn): NodeRecord {
  if (r.messages) return { ...r, messages: r.messages }
  const messages: NodeRecord['messages'] = []
  if (r.dispatch) messages.push({ role: 'user', text: r.dispatch })
  for (const st of r.steps) {
    if (st.kind === 'think') messages.push({ role: 'assistant', reasoning_content: st.text })
    else if (st.kind === 'say') messages.push({ role: 'assistant', text: st.text })
    else if (st.kind === 'console') messages.push({ role: 'console', text: st.text })
    else {
      messages.push({ role: 'assistant', tool_calls: [{ id: st.id, name: st.name, arguments: st.args }] })
      if (st.result != null) messages.push({ role: 'tool', tool_call_id: st.id, text: st.result })
    }
  }
  if (r.answer) messages.push({ role: 'assistant', text: r.answer })
  return { ...r, messages }
}
/* The transcript's painter, stood in for: the context tab hands it the record
   and says how to draw it, and that hand-over is this domain's half. What the
   record then looks like is the transcript's, and is tested there. */
let painted: Array<{ ctx: { status?: string; messages?: Array<{ role?: string; text?: string }> } | null; opts: StageOpts | null | undefined }> = []
const stagePaint: TranscriptSource['stagePaint'] = (box, ctx, opts) => {
  painted.push({ ctx, opts })
  box.textContent = (ctx?.messages ?? []).map((m) => m.text ?? '').filter(Boolean).join(' | ')
}
const recordText = (): string => document.querySelector('.tkrecord')?.textContent ?? ''
let stopped: TaskRow[] = []

const counts = (over: Partial<TaskRow['counts']> = {}) => (
  {
    total: 0, pending: 0, running: 0, completed: 0, failed: 0, skipped: 0, cancelled: 0, interrupted: 0, exception: 0,
    not_executed: 0, carried: 0, ...over,
  }
)

const node = (over: Partial<TaskNode> & Pick<TaskNode, 'node_id' | 'status'>): TaskNode => ({
  agent: 'raven', node_summary: null, instance: null, depends_on: [], started_at: null, ended_at: null,
  error: null, tokens_in: null, tokens_out: null, tool_call_count: null,
  has_output: null, prompt_template: null, files: [],
  ...over,
})

const task = (over: Partial<TaskRow> & Pick<TaskRow, 'id' | 'kind' | 'status'>): TaskRow => ({
  task_summary: 'Cross-check quotes', started_at: 1000, ended_at: null, agent: null, handle: null,
  counts: counts(), nodes: [],
  ...over,
})

const source = (): TasksSource => ({
  list: async () => rows,
  one: async (kind, id) => rows.find((r) => r.kind === kind && r.id === id) || null,
  stop: async (r) => { stopped.push(r); return true },
  node: async () => withMessages(record),
  roster: async () => roster,
})

beforeEach(() => {
  rows = []
  roster = []
  stopped = []
  record = { dispatch: null, steps: [], answer: null, outputTruncated: false }
  painted = []
  store._resetForTests()
  desk._resetForTests()
  installWsPane()
  setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
  setSources({
    tasks: source(),
    workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
    transcript: { clean: (x) => String(x ?? ''), okOf: () => true, stagePaint },
  })
  setCurrent('s1')
})

afterEach(() => {
  cleanup()
  resetSources()
  resetTranslator()
  lang._resetForTests()
  setCurrent(null)
})

/* A tab opened while the gateway restarts gets its first read refused. This
   panel is the one tasks surface with no poll behind it, so it has to ask
   again itself rather than stay blank until the reader closes and reopens it. */
describe('a first read the gateway refuses', () => {
  it('asks again until the rows land, without the tab being reopened', async () => {
    vi.useFakeTimers()
    try {
      let refusals = 1
      setSources({
        tasks: {
          ...source(),
          list: async () => {
            if (refusals > 0) {
              refusals -= 1
              throw new Error('not connected')
            }
            return [task({ id: 'a', kind: 'spawn', status: 'completed', task_summary: null })]
          },
        },
        workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
        transcript: { clean: (x) => String(x ?? ''), okOf: () => true, stagePaint },
      })
      /* The board's own read is not the subject: land it first so the refused
         read this case is about is the rows' alone. */
      store.set({ ...store.get(), boardLoaded: true, board: { version: 1, groups: [], unassigned: [] } })

      render(<TasksPanel />)
      await act(async () => {})
      expect(document.querySelector('.sarow.task')).toBeNull()

      await act(async () => { vi.advanceTimersByTime(10_000); await Promise.resolve(); await Promise.resolve() })
      expect(document.querySelector('.sarow.task .nm')?.textContent).toBe('a')
      /* And it stops asking: nothing is left scheduled once both landed. */
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('the tasks list', () => {
  const draw = async (): Promise<void> => {
    render(<TasksPanel />)
    await act(async () => { await store.refresh() })
  }

  it('groups running and settled under a bare heading, with no count on it', async () => {
    rows = [
      task({ id: 'a', kind: 'dag', status: 'running' }),
      task({ id: 'b', kind: 'spawn', status: 'running' }),
      task({ id: 'c', kind: 'dag', status: 'completed' }),
    ]
    await draw()
    expect([...document.querySelectorAll('.wsgrp')].map((g) => g.textContent))
      .toEqual(['gui.tasks.running', 'gui.tasks.settled'])
  })

  it('shows the summary, or the id when there is none, and the error tag on a failure', async () => {
    rows = [task({ id: 'a', kind: 'dag', status: 'failed', task_summary: null })]
    await draw()
    expect(document.querySelector('.sarow.task .nm')?.textContent).toBe('a')
    expect(document.querySelector('.sarow.task .tkerr')?.textContent).toBe('error')
  })

  /* The row's dot and the pane's own status word already read an interrupted
     run as the same "error" state a failure is (`tdotState`, `stepLine`'s
     `interrupted` branch); the tag beside the name is the one place that used
     to draw it only for `failed`, so a stopped run showed a clay dot with no
     word next to it. */
  it('shows the error tag on an interrupted run too, not only a failed one', async () => {
    rows = [task({ id: 'a', kind: 'dag', status: 'interrupted' })]
    await draw()
    expect(document.querySelector('.sarow.task .tkerr')?.textContent).toBe('error')
  })

  /* The row is the prototype's: dot, name and its tags, second line. A playbook
     run is told apart only by its node ids, which the executor prefixes with
     the playbook's name; that name is not a fact the list needs -- a slug
     beside the name reads as a node id, and the row is not the place to
     explain it. */
  it('draws a playbook run like any other row, with no source chip beside the name', async () => {
    rows = [task({
      id: 'a', kind: 'dag', status: 'completed',
      nodes: [node({ node_id: 'nightly-checks-a1b2c3-setup', status: 'completed' })],
    })]
    await draw()
    expect(document.querySelectorAll('.sarow.task .tline > *').length).toBe(1)
    expect(document.querySelector('.sarow.task')?.textContent).not.toContain('nightly-checks')
  })

  /* The list holds three shapes of work and the tag tells one apart: a graph
     of several steps. A spawn is a single node by construction, and a dag the
     model composed with one node draws exactly like it, so tagging either
     would name a difference the reader cannot see. */
  it('tags a graph of several nodes, and neither a spawn nor a one-node run', async () => {
    rows = [
      task({
        id: 'g', kind: 'dag', status: 'running',
        nodes: [node({ node_id: 'a', status: 'completed' }), node({ node_id: 'b', status: 'running' })],
      }),
      task({ id: 's', kind: 'spawn', status: 'running', nodes: [node({ node_id: 's', status: 'running' })] }),
      task({ id: 'one', kind: 'dag', status: 'running', nodes: [node({ node_id: 'only', status: 'running' })] }),
    ]
    await draw()
    const tagged = [...document.querySelectorAll('.sarow.task')]
      .filter((r) => r.querySelector('.tkgraph'))
      .map((r) => r.querySelector('.nm')?.textContent)
    expect(tagged).toEqual(['Cross-check quotes'])
    expect(document.querySelectorAll('.tkgraph')).toHaveLength(1)
    expect(document.querySelector('.tkgraph')?.textContent).toBe('gui.tasks.graph_tag')
  })

  /* Both tags ride the name's line, so they share its baseline whatever fonts the
     reader has, and the graph tag comes last so it ends every row it is on. Only a
     browser shows the pixels; this checks the container and the order. */
  it('sets the error tag on the name line, before the graph tag', async () => {
    rows = [task({
      id: 'g', kind: 'dag', status: 'failed',
      nodes: [node({ node_id: 'a', status: 'completed' }), node({ node_id: 'b', status: 'failed' })],
    })]
    await draw()
    expect([...document.querySelectorAll('.sarow.task .tline > *')].map((e) => e.className))
      .toEqual(['nm', 'tkerr', 'tkgraph'])
  })

  /* A failed spawn has no graph tag, so its error tag would take the row's end, where
     the graph tags stand, unless the graph tag's place is kept for it, unseen: the same
     word, so the same width, and the domain's stylesheet hides it. */
  it('keeps the graph tag\'s place on a failed row without one while the list shows a graph', async () => {
    rows = [
      task({
        id: 'g', kind: 'dag', status: 'running',
        nodes: [node({ node_id: 'a', status: 'completed' }), node({ node_id: 'b', status: 'running' })],
      }),
      task({
        id: 's', kind: 'spawn', status: 'failed', task_summary: 'Scan dependencies',
        nodes: [node({ node_id: 's', status: 'failed' })],
      }),
    ]
    await draw()
    const spawn = [...document.querySelectorAll('.sarow.task')]
      .find((r) => r.querySelector('.nm')?.textContent === 'Scan dependencies')
    expect([...spawn!.querySelectorAll('.tline > *')].map((e) => e.className))
      .toEqual(['nm', 'tkerr', 'tkgraph tkslot'])
    const slot = spawn!.querySelector('.tkslot')!
    expect(slot.getAttribute('aria-hidden')).toBe('true')
    expect(slot.textContent).toBe(document.querySelector('.tkgraph:not(.tkslot)')?.textContent)
    expect(document.querySelectorAll('.tkgraph:not(.tkslot)')).toHaveLength(1)
    const sheet = document.createElement('style')
    sheet.textContent = readFileSync('src/features/tasks/styles.css', 'utf8') as string
    document.head.append(sheet)
    try {
      expect(getComputedStyle(slot).visibility).toBe('hidden')
    } finally {
      sheet.remove()
    }
  })

  it('keeps no such place when no row in the list is a graph', async () => {
    rows = [task({ id: 's', kind: 'spawn', status: 'failed', nodes: [node({ node_id: 's', status: 'failed' })] })]
    await draw()
    expect([...document.querySelectorAll('.sarow.task .tline > *')].map((e) => e.className))
      .toEqual(['nm', 'tkerr'])
  })

  it('counts products across every node, not per task', async () => {
    rows = [task({
      id: 'a', kind: 'dag', status: 'completed',
      nodes: [
        node({ node_id: 'n1', status: 'completed', files: [{ path: '/w/a.md', op: 'write', add: 1, del: 0 }] }),
        node({ node_id: 'n2', status: 'completed', files: [{ path: '/w/b.md', op: 'write', add: 1, del: 0 }] }),
      ],
    })]
    await draw()
    expect(document.querySelector('.sarow.task .st')?.textContent).toContain('gui.tasks.files_n {"n":2}')
  })

  it('renders no rows and does not crash when the store holds none', async () => {
    await draw()
    expect(document.querySelectorAll('.sarow.task')).toHaveLength(0)
  })

  it('opens a row as a desk pane keyed by (kind, id)', async () => {
    rows = [task({ id: 'a', kind: 'dag', status: 'running' })]
    await draw()
    await act(async () => { (document.querySelector('.sarow.task') as HTMLElement).click() })
    const panes = desk.get().panes
    expect(panes).toHaveLength(1)
    expect(panes[0]!.id).toBe('task:dag:a')
  })

  it('offers no stop on a running row: stopping is rare, and lives in the task pane', async () => {
    rows = [task({ id: 'a', kind: 'spawn', status: 'running' }), task({ id: 'b', kind: 'dag', status: 'running' })]
    await draw()
    expect(document.querySelectorAll('.sarow.task')).toHaveLength(2)
    expect(document.querySelectorAll('.tklistrow button[aria-label]')).toHaveLength(0)
    expect(document.querySelector('.tkhalt')).toBeNull()
  })

  it('disables stop while pending, reports failure and allows a retry', async () => {
    const running = task({ id: 'a', kind: 'spawn', status: 'running' })
    rows = [running]
    let rejectStop = (_error: Error): void => {}
    const stopRequest = vi.fn(() => new Promise<boolean>((_resolve, reject) => { rejectStop = reject }))
    setSources({ tasks: { ...source(), stop: stopRequest } })
    const toasts = document.createElement('div')
    toasts.id = 'toasts'
    document.body.append(toasts)
    await act(async () => { await store.refresh() })
    render(<TaskPane task={running} />)
    const stop = document.querySelector<HTMLButtonElement>('.pane-head .tkhalt[aria-label="gui.stop"]')
    expect(stop).not.toBeNull()
    act(() => { stop!.click() })
    expect(stop!.disabled).toBe(true)
    act(() => { stop!.click() })
    expect(stopRequest).toHaveBeenCalledTimes(1)
    await act(async () => { rejectStop(new Error('Connection lost')) })
    expect(stop!.disabled).toBe(false)
    expect(toastGet().some((n) => n.text.includes('Connection lost'))).toBe(true)
    expect(store.byKey('spawn', 'a')?.status).toBe('running')
    stopRequest.mockResolvedValueOnce(true)
    rows = [{ ...running, status: 'cancelled' }]
    await act(async () => { stop!.click() })
    expect(stopRequest).toHaveBeenCalledTimes(2)
    expect(store.byKey('spawn', 'a')?.status).toBe('cancelled')
    expect(document.querySelector('.tkhalt')).toBeNull()
    toasts.remove()
  })
})

describe('a task pane', () => {
  it('shows the status word, the ticking duration and a stop action while running', () => {
    render(<TaskPane task={task({ id: 'a', kind: 'dag', status: 'running', started_at: Date.now() - 5000 })} />)
    expect(document.querySelector('.tkmeta')?.textContent?.split(' \u00b7 ')[0]).toBe('gui.tasks.running')
    expect(document.querySelector('.tkhalt')).not.toBeNull()
  })

  it('has no stop action once the task has settled', () => {
    render(<TaskPane task={task({ id: 'a', kind: 'dag', status: 'completed' })} />)
    expect(document.querySelector('.tkhalt')).toBeNull()
    expect(document.querySelector('.tkmeta')?.textContent?.split(' \u00b7 ')[0]).toBe('gui.tasks.st_completed')
  })

  /* The header's last fact says how far the steps got, read off the row's counts. A node a branch
     left out never ran, so "all done" over a total that counts it would say the run did what it
     did not: the line names what ran and what did not. */
  describe('its step line', () => {
    const facts = (row: TaskRow): string[] => {
      render(<TaskPane task={row} />)
      return (document.querySelector('.tkmeta')?.textContent ?? '').split(' \u00b7 ')
    }

    it('names what a branch left out beside what ran, on a completed task', () => {
      const row = task({
        id: 'a', kind: 'dag', status: 'completed', counts: counts({ total: 6, completed: 3, not_executed: 3 }),
      })
      expect(facts(row)).toEqual([
        'gui.tasks.st_completed', 'gui.tasks.step_done {"n":3}', 'gui.tasks.step_not_executed {"n":3}',
      ])
    })

    it('counts what a sealed run carried into its successor', () => {
      const row = task({
        id: 'a', kind: 'dag', status: 'cancelled', counts: counts({ total: 3, failed: 1, carried: 2 }),
      })
      expect(facts(row)).toEqual(['gui.tasks.st_cancelled', 'gui.tasks.step_failed {"n":1}', 'gui.tasks.step_carried {"n":2}'])
    })

    it('still says all done on a completed task nothing was left out of', () => {
      const row = task({ id: 'a', kind: 'dag', status: 'completed', counts: counts({ total: 3, completed: 3 }) })
      expect(facts(row)).toEqual(['gui.tasks.st_completed', 'gui.tasks.step_all_done {"n":3}'])
    })

    it.each(['failed', 'cancelled'] as const)('lists the part after the skipped one on a %s task', (status) => {
      const row = task({
        id: 'a', kind: 'dag', status,
        counts: counts({ total: 6, completed: 2, failed: 1, skipped: 1, not_executed: 2 }),
      })
      expect(facts(row)).toEqual([
        `gui.tasks.st_${status}`, 'gui.tasks.step_done {"n":2}', 'gui.tasks.step_failed {"n":1}',
        'gui.tasks.step_skipped {"n":1}', 'gui.tasks.step_not_executed {"n":2}',
      ])
    })

    it('lists a failed task as it always did when nothing was left out', () => {
      const row = task({
        id: 'a', kind: 'dag', status: 'failed', counts: counts({ total: 4, completed: 2, failed: 1, skipped: 1 }),
      })
      expect(facts(row)).toEqual([
        'gui.tasks.st_failed', 'gui.tasks.step_done {"n":2}', 'gui.tasks.step_failed {"n":1}',
        'gui.tasks.step_skipped {"n":1}',
      ])
    })

    it('leaves the running line as it was, whatever has been left out', () => {
      const row = task({
        id: 'a', kind: 'dag', status: 'running', started_at: Date.now() - 5000,
        counts: counts({ total: 5, completed: 2, running: 1, pending: 1, not_executed: 1 }),
      })
      expect(facts(row).at(-1)).toBe('gui.tasks.step {"i":3,"n":5}')
    })
  })

  it('stop dispatches by kind: a dag calls subagent.interrupt through the source', async () => {
    const running = task({ id: 'r1', kind: 'dag', status: 'running' })
    rows = [{ ...running, status: 'cancelled' }]
    render(<TaskPane task={running} />)
    await act(async () => { (document.querySelector('.tkhalt') as HTMLElement).click() })
    expect(stopped).toEqual([running])
  })

  it('says the request landed before the reconciled row does', async () => {
    /* A slow reconcile must not be the reader's only sign the click worked --
       the toast fires on the click itself, not once `store.stop` resolves.
       (No <Toasts/> is mounted in this harness, so the notice is read off the
       store `show` writes to rather than off a rendered element.) */
    let release = (): void => {}
    const running = task({ id: 'r1', kind: 'dag', status: 'running' })
    rows = [running]
    setSources({
      tasks: {
        ...source(),
        stop: async (r) => { await new Promise<void>((res) => { release = res }); stopped.push(r); return true },
      },
      workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
    })
    document.body.insertAdjacentHTML('afterbegin', '<div id="toasts"></div>')
    render(<TaskPane task={running} />)
    act(() => { (document.querySelector('.tkhalt') as HTMLElement).click() })
    expect(toastGet().some((n) => n.text === 'gui.tasks.stop_requested')).toBe(true)
    await act(async () => { release(); await Promise.resolve() })
  })

  it('names the failed node in the why banner, and links to it', async () => {
    const bad = node({ node_id: 'fetch_comex', status: 'failed', node_summary: 'Fetch the futures quote', error: 'HTTP 429' })
    const failed = task({ id: 'a', kind: 'dag', status: 'failed', nodes: [bad] })
    render(<TaskPane task={failed} full />)
    expect(document.querySelector('.tkwhy p')?.textContent).toBe('HTTP 429')
    /* The name sits in its own `<b>`, set apart from the "stuck at: " prefix
       rather than folded into one interpolated sentence. */
    expect(document.querySelector('.tkwhyat b')?.textContent).toBe('Fetch the futures quote')
    expect(document.querySelector('.tkwhyat')?.textContent).toBe('gui.tasks.why_atFetch the futures quote')
    /* The whole banner is the control now, not just the name inside it. */
    expect(document.querySelector('.tkwhy')?.getAttribute('role')).toBe('button')

    await act(async () => { (document.querySelector('.tkwhyat') as HTMLElement).click() })
    expect(document.querySelector('.pane-head-title')?.textContent).toBe('Fetch the futures quote')
    /* The id is a hover away once the summary has the text: a dependency and
       the run dir key on it, and nothing else on the pane spells it out. */
    const title = document.querySelector('.pane-head-title') as HTMLElement
    expect(title.getAttribute('data-tip')).toBe('fetch_comex')
    expect(title.hasAttribute('aria-description')).toBe(false)
    const describedBy = title.getAttribute('aria-describedby')
    expect(describedBy).toBeTruthy()
    expect(document.getElementById(describedBy!)?.textContent).toBe('fetch_comex')
  })

  it('gives the fixed sentence for an interrupted run, not a node error', () => {
    const failed = task({ id: 'a', kind: 'dag', status: 'interrupted', nodes: [node({ node_id: 'n1', status: 'interrupted' })] })
    render(<TaskPane task={failed} />)
    expect(document.querySelector('.tkwhy')?.textContent).toContain('gui.tasks.why_interrupted')
  })

  it('draws no why banner for a settled, non-failing task', () => {
    render(<TaskPane task={task({ id: 'a', kind: 'dag', status: 'completed' })} />)
    expect(document.querySelector('.tkwhy')).toBeNull()
  })

  it('follows the store row rather than the snapshot the pane opened with', async () => {
    const running = task({ id: 'a', kind: 'dag', status: 'running' })
    store.set((prev) => ({ ...prev, rows: [running], loaded: true }))
    render(<TaskPane task={running} />)
    expect(document.querySelector('.tkhalt')).not.toBeNull()
    expect(document.querySelector('.tkmeta')?.textContent?.split(' \u00b7 ')[0]).toBe('gui.tasks.running')

    await act(async () => {
      store.set((prev) => ({ ...prev, rows: [{ ...running, status: 'completed' }] }))
    })

    expect(document.querySelector('.tkhalt')).toBeNull()
    expect(document.querySelector('.tkmeta')?.textContent?.split(' \u00b7 ')[0]).toBe('gui.tasks.st_completed')
  })

  it('falls back to the opening snapshot while the store holds no row for it yet', () => {
    const running = task({ id: 'a', kind: 'dag', status: 'running' })
    render(<TaskPane task={running} />)
    expect(document.querySelector('.tkhalt')).not.toBeNull()
  })

  describe('a replan banner', () => {
    it('names the successor and opens it on the desk', async () => {
      const successor = task({ id: 'r2', kind: 'dag', status: 'running' })
      const superseded = task({
        id: 'r1', kind: 'dag', status: 'cancelled',
        replan: { run_id: 'r2', from_node: 'n1', reason: 'needed a retry', started: true },
      })
      store.set((prev) => ({ ...prev, rows: [successor, superseded], loaded: true }))
      render(<TaskPane task={superseded} />)

      expect(document.querySelector('.tkwhy p')?.textContent).toBe('gui.tasks.replan_superseded')
      expect(document.querySelector('.tkwhyat')?.textContent).toBe('gui.tasks.replan_at {"id":"r2"}')

      await act(async () => { (document.querySelector('.tkwhyat') as HTMLElement).click() })
      expect(desk.get().panes.map((p) => p.id)).toEqual(['task:dag:r2'])
    })

    it('just names the id when the successor never turns up in the store', () => {
      const superseded = task({
        id: 'r1', kind: 'dag', status: 'cancelled',
        replan: { run_id: 'r2', from_node: 'n1', reason: 'needed a retry', started: true },
      })
      render(<TaskPane task={superseded} />)
      expect(document.querySelector('.tkwhyat')).toBeNull()
      expect(document.querySelector('.tkwhy')?.textContent).toContain('r2')
    })

    it('prefers replan.error over a node error when the replan never started', () => {
      const failed = task({
        id: 'r1', kind: 'dag', status: 'failed',
        replan: { run_id: 'r2', from_node: 'n1', reason: 'x', started: false, error: 'no capacity for a retry' },
        nodes: [node({ node_id: 'n1', status: 'failed', error: 'HTTP 500' })],
      })
      render(<TaskPane task={failed} />)
      expect(document.querySelector('.tkwhy p')?.textContent).toBe('no capacity for a retry')
      expect(document.querySelector('.tkwhyat')).not.toBeNull()
    })
  })

  describe('output chips', () => {
    beforeEach(() => { workspace.reset() })

    it('opens a written file through the workspace opener', () => {
      const opened: string[] = []
      setSources({
        tasks: source(),
        workspace: { shortPath: (p) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: (p) => opened.push(p) },
      })
      const withFile = task({
        id: 'a', kind: 'dag', status: 'completed',
        nodes: [node({ node_id: 'n1', status: 'completed', files: [{ path: '/w/out.pptx', op: 'write', add: 0, del: 0, size: 2048 }] })],
      })
      render(<TaskPane task={withFile} />)
      act(() => { (document.querySelector('.tkchips .wchip') as HTMLElement).click() })
      expect(opened).toEqual(['/w/out.pptx'])
    })

    it('builds the diff from the node record and opens it as a desk pane', async () => {
      record = {
        dispatch: 'go', outputTruncated: false, answer: null,
        steps: [{
          kind: 'tool', id: 'c1', name: 'write_file',
          args: JSON.stringify({ path: '/w/a.py', content: 'one\ntwo\n' }), result: 'ok', ok: true,
        }],
      }
      const withDiff = task({
        id: 'a', kind: 'dag', status: 'completed',
        nodes: [node({ node_id: 'n1', status: 'completed', files: [{ path: '/w/a.py', op: 'edit', add: 2, del: 0 }] })],
      })
      render(<TaskPane task={withDiff} />)
      await act(async () => { (document.querySelector('.tkchips .wchip') as HTMLElement).click() })
      const panes = desk.get().panes
      expect(panes).toHaveLength(1)
      expect(panes[0]!.kind).toBe('diff')
      expect((panes[0]! as { change: WsChange }).change.hunks[0]).toMatchObject({ add: 2, del: 0 })
    })

    /* A removed file has nothing left to open, so its chip opens the patch the
       way an edit's does -- and says only what went: a `+0` beside it would be
       a number about a file that is not there. */
    it('opens a removed file as a diff and counts only what it took out', async () => {
      record = {
        dispatch: 'go', outputTruncated: false, answer: null,
        steps: [{
          kind: 'tool', id: 'c1', name: 'write_file',
          args: JSON.stringify({ path: '/w/dead.py', content: 'one\ntwo\n' }), result: 'ok', ok: true,
        }],
      }
      const withGone = task({
        id: 'a', kind: 'dag', status: 'completed',
        nodes: [node({ node_id: 'n1', status: 'completed',
          files: [{ path: '/w/dead.py', op: 'delete', add: 0, del: 2, size: null }] })],
      })
      render(<TaskPane task={withGone} />)
      const chip = document.querySelector('.tkchips .wchip') as HTMLElement
      expect(chip.querySelector('.tkdstat')?.textContent).toBe('\u22122')

      await act(async () => { chip.click() })
      const panes = desk.get().panes
      expect(panes).toHaveLength(1)
      expect((panes[0]! as { change: WsChange }).change.kind).toBe('delete')
      expect((panes[0]! as { change: WsChange }).change.hunks.at(-1)).toMatchObject({ add: 0, del: 2 })
    })

    /* A file with no text in it has no patch to build: the hunks would come
       back empty and the pane would open onto nothing, so the chip opens the
       file itself, the way a written file's chip already does. */
    it('opens an edited picture as the file, not as an empty diff', () => {
      const opened: string[] = []
      setSources({
        tasks: source(),
        workspace: { shortPath: (p) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: (p) => opened.push(p) },
      })
      const withPicture = task({
        id: 'a', kind: 'dag', status: 'completed',
        nodes: [node({ node_id: 'n1', status: 'completed',
          files: [{ path: '/w/out/chart.png', op: 'edit', add: 0, del: 0, size: 512 }] })],
      })
      render(<TaskPane task={withPicture} />)
      act(() => { (document.querySelector('.tkchips .wchip') as HTMLElement).click() })

      expect(opened).toEqual(['/w/out/chart.png'])
      expect(desk.get().panes).toHaveLength(0)
    })

    /* And a picture the run removed draws no chip at all: there is no patch to
       build and no file left to open, so the chip could only lead somewhere
       empty. */
    it('draws no chip for a removed picture', () => {
      const withGone = task({
        id: 'a', kind: 'dag', status: 'completed',
        nodes: [node({ node_id: 'n1', status: 'completed',
          files: [{ path: '/w/out/old.png', op: 'delete', add: 0, del: 0, size: null }] })],
      })
      render(<TaskPane task={withGone} />)
      expect(document.querySelector('.tkchips')).toBeNull()
    })

    describe('folding a long strip', () => {
      const manyFiles = (n: number): TaskRow => task({
        id: 'a', kind: 'dag', status: 'completed',
        nodes: [node({
          node_id: 'n1', status: 'completed',
          files: Array.from({ length: n }, (_, i) => ({ path: `/w/f${i}.png`, op: 'write' as const, add: 0, del: 0, size: 1024 })),
        })],
      })
      /* happy-dom lays nothing out, so the strip is 300px wide and every file
         chip 100px, three to a line -- and the +N chip 40px. */
      let rect: ReturnType<typeof vi.spyOn>
      beforeEach(() => {
        rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
          const w = this.classList.contains('tkstrip') ? 300
            : this.classList.contains('tkfold') ? 40
              : this.classList.contains('tkover') || this.classList.contains('wchip') ? 100 : 0
          return { width: w, height: 29, top: 0, left: 0, right: w, bottom: 29, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
        })
      })
      afterEach(() => { rect.mockRestore() })

      const visible = (): Element[] => Array.from(document.querySelectorAll('.tkstrip > .wchip:not(.tkfold)'))

      it('keeps every chip when two lines hold them, with no +N chip to click', () => {
        render(<TaskPane task={manyFiles(6)} />)
        expect(visible()).toHaveLength(6)
        const more = document.querySelector('.tkfold') as HTMLElement
        expect(more.classList.contains('tkover')).toBe(true)
        expect(more.tabIndex).toBe(-1)
      })

      it('folds to two lines and leaves the last slot to a +N chip', () => {
        render(<TaskPane task={manyFiles(8)} />)
        expect(visible()).toHaveLength(5)
        expect(document.querySelectorAll('.tkstrip > .tkover')).toHaveLength(3)
        const more = document.querySelector('.tkfold') as HTMLElement
        expect(more.textContent).toBe('+3')
        expect(more.getAttribute('aria-label')).toBe('gui.tasks.files_more {"n":3}')
      })

      it('unfolds into a box capped at six lines, and folds back from outside it', () => {
        render(<TaskPane task={manyFiles(40)} />)
        act(() => { (document.querySelector('.tkfold') as HTMLElement).click() })
        expect(visible()).toHaveLength(40)
        expect(document.querySelector('.tkfold')).toBeNull()
        expect(document.querySelector('.tkchips')?.hasAttribute('data-open')).toBe(true)
        const strip = document.querySelector('.tkstrip') as HTMLElement
        expect(strip.style.getPropertyValue('--tkopen-h')).toBe(`${29 * 6}px`)
        const less = document.querySelector('.tkchips .tkless') as HTMLElement
        expect(less.parentElement).not.toBe(strip)

        act(() => { less.click() })
        expect(visible()).toHaveLength(5)
        expect(document.querySelector('.tkless')).toBeNull()
      })

      it('keeps a folding strip out of the tab order until its fold finishes', async () => {
        render(<TaskPane task={manyFiles(40)} />)
        act(() => { (document.querySelector('.tkfold') as HTMLElement).click() })
        const strip = document.querySelector('.tkstrip') as HTMLElement
        const settle: Array<() => void> = []
        strip.getAnimations = (() => {
          let done!: () => void
          const finished = new Promise<void>((resolve) => { done = resolve })
          settle.push(done)
          return [{ transitionProperty: 'max-height', finished }] as unknown as Animation[]
        }) as Element['getAnimations']
        expect(strip.hasAttribute('inert')).toBe(false)

        act(() => { (document.querySelector('.tkchips .tkless') as HTMLElement).click() })
        expect(strip.hasAttribute('inert'), 'the folding strip leaves the tab order').toBe(true)

        await act(async () => { settle[0]!() })
        expect(strip.hasAttribute('inert')).toBe(false)
      })
    })

    it('draws no chip strip for a task that left nothing behind', () => {
      render(<TaskPane task={task({ id: 'a', kind: 'dag', status: 'completed' })} />)
      expect(document.querySelector('.tkchips')).toBeNull()
    })
  })
})

describe('the board', () => {
  it('draws the prototype\'s own runtime card inside each node', () => {
    const withNode = task({
      id: 'a', kind: 'dag', status: 'running',
      nodes: [node({
        node_id: 'n1', status: 'running', node_summary: 'scan the feed',
        started_at: Date.now() - 4000, tool_call_count: 3,
      })],
    })
    render(<TaskPane task={withNode} full />)
    expect(document.querySelector('.daggraph .nd .tkrunl1')?.textContent).toBe('scan the feed')
    expect(document.querySelector('.daggraph .nd .tkrunag')?.textContent).toBe('raven')
    expect(document.querySelector('.daggraph .nd .tkrunchip')?.textContent).toBe('gui.tasks.tools_n {"n":3}')
    const fit = document.querySelector('.gzpct')!
    expect(fit.getAttribute('data-tip')).toBe('gui.dag.zoom_fit')
    expect(fit.getAttribute('aria-description')).toBe('gui.dag.zoom_fit')
  })

  /* happy-dom reports every element as zero-width, so the viewport size has to
     be supplied by hand -- same as PlaybooksPage.test.tsx's own board tests,
     which read from the same Board.tsx. */
  function withPort(w: number, h: number): () => void {
    const own = {
      w: Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientWidth'),
      h: Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight'),
    }
    Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => w })
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get: () => h })
    return () => {
      if (own.w) Object.defineProperty(HTMLElement.prototype, 'clientWidth', own.w)
      if (own.h) Object.defineProperty(HTMLElement.prototype, 'clientHeight', own.h)
    }
  }

  const chain = (n: number): TaskNode[] =>
    Array.from({ length: n }, (_, i) =>
      node({ node_id: `n${i}`, status: 'pending', depends_on: i ? [`n${i - 1}`] : [] }))

  it('leaves EDGE of ground on the axis that binds the fit, so a lane label just above the top node is not clipped by the stage', async () => {
    /* A straight chain running top to bottom makes height, not width, the
       binding axis -- the one a lane's own label pokes 20px above (11px lane
       inset + 9px label overhang), and the one the prototype's own EDGE*2
       margin is for. */
    const restore = withPort(300, 300)
    try {
      const tall = task({ id: 'a', kind: 'dag', status: 'running', nodes: chain(5) })
      render(<TaskPane task={tall} full />)
      await act(async () => {})
      const m = /translate\((-?[\d.]+)px, (-?[\d.]+)px\) scale\(([\d.]+)\)/
        .exec((document.querySelector('.gview') as HTMLElement).style.transform)
      expect(m).toBeTruthy()
      /* height*z lands 28px short of the port on the binding axis, so the
         centred offset is exactly EDGE (14) on each side -- not 0, which is
         what clipped the label before the margin came off the ratio. */
      expect(Number(m![2])).toBeCloseTo(14, 5)
    } finally {
      restore()
    }
  })
})

describe('a docked pane', () => {
  const twoNodes = (): TaskRow => task({
    id: 'a', kind: 'dag', status: 'running',
    nodes: [node({ node_id: 'n1', status: 'completed' }), node({ node_id: 'n2', status: 'running', depends_on: ['n1'] })],
  })

  it('keeps the board mounted under a picked node, rather than tearing it down and losing the reader\'s pan', () => {
    const row = twoNodes()
    render(<TaskPane task={row} />)
    /* The board is drawn (no node picked yet). */
    expect(document.querySelector('.daggraph')).not.toBeNull()
    fireEvent.click(document.querySelectorAll('.daggraph .nd')[0] as Element)
    /* CSS -- not this component tree -- decides which of the two shows in a
       docked pane; both stay mounted so the graph the reader panned is still
       there, at the same pan, once they back out. */
    expect(document.querySelector('.daggraph')).not.toBeNull()
    expect(document.querySelector('.tkcard')).not.toBeNull()
  })

  it('collapses the fullscreen grid to one column, with no placeholder, while nothing is picked', () => {
    render(<TaskPane task={twoNodes()} full />)
    expect(document.querySelector('.tkview')?.getAttribute('data-detail')).toBe('false')
    expect(document.querySelector('.tkpick')).toBeNull()
    expect(document.querySelector('.daggraph')).not.toBeNull()
  })
})

describe('the node panel', () => {
  const pick = (task: TaskRow, i = 0): { unmount: () => void } => {
    const r = render(<TaskPane task={task} full />)
    fireEvent.click(document.querySelectorAll('.daggraph .nd')[i] as Element)
    return r
  }

  it('opens on the order tab for a step that has not run, on context for one that has', () => {
    const withNodes = task({
      id: 'a', kind: 'dag', status: 'running',
      nodes: [
        node({ node_id: 'n1', status: 'completed' }),
        node({ node_id: 'n2', status: 'pending', depends_on: ['n1'] }),
      ],
    })
    pick(withNodes, 1)
    expect(document.querySelector('.pane-head-seg button[aria-selected="true"]')?.textContent).toBe('gui.tasks.tab_order')
    cleanup()
    pick(withNodes, 0)
    expect(document.querySelector('.pane-head-seg button[aria-selected="true"]')?.textContent).toBe('gui.tasks.tab_context')
  })

  it('warns when the assigned agent is not on this roster, and links to add it', () => {
    roster = [{ name: 'raven', kind: 'builtin', description: '', enabled: true, configured: true, group: 'builtin', probe_status: 'ready', probe_detail: '', has_api_key: false, mcps: [], allow_mcp_secrets: false, test_running: false }]
    const withMissing = task({
      id: 'a', kind: 'dag', status: 'running',
      nodes: [node({ node_id: 'n1', status: 'pending', agent: 'Raven-Ghost' })],
    })
    pick(withMissing)
    act(() => { (document.querySelectorAll('.pane-head-seg button')[1] as HTMLElement).click() })
    expect(document.querySelector('.tkagent.tkmiss')?.textContent).toBe('Raven-Ghost')
    expect(document.querySelector('.tkfix')?.textContent).toBe('gui.tasks.agent_missing')
  })

  it('reads skills and mcps as absent, not as empty, when the tool takes no such parameter', () => {
    const spawnRow = task({
      id: 'a', kind: 'spawn', status: 'completed',
      nodes: [node({ node_id: 'a', status: 'completed', agent: 'raven' })],
    })
    pick(spawnRow)
    act(() => { (document.querySelectorAll('.pane-head-seg button')[1] as HTMLElement).click() })
    expect(document.querySelectorAll('.tkfield .tkfv')[1]?.textContent).toBe('gui.tasks.skills_none')
    expect(document.querySelectorAll('.tkfield .tkfv')[2]?.textContent).toBe('gui.tasks.mcps_none')
  })

  it('highlights placeholders in the template for a step that has not been dispatched', () => {
    const pending = task({
      id: 'a', kind: 'dag', status: 'running',
      nodes: [node({ node_id: 'n1', status: 'pending', prompt_template: 'Use {{ inputs.week }} and {{ n0.output }}.' })],
    })
    pick(pending)
    act(() => { (document.querySelectorAll('.pane-head-seg button')[1] as HTMLElement).click() })
    expect([...document.querySelectorAll('.tkph')].map((m) => m.textContent)).toEqual(['{{ inputs.week }}', '{{ n0.output }}'])
  })

  it('hands a node that ran to the transcript\'s painter, opening with its dispatch', async () => {
    record = { dispatch: 'the rendered prompt', steps: [], answer: 'the answer', outputTruncated: false }
    const done = task({
      id: 'a', kind: 'dag', status: 'completed',
      nodes: [node({ node_id: 'n1', status: 'completed', started_at: 1000, ended_at: 2000 })],
    })
    pick(done)
    await act(async () => {})
    const last = painted[painted.length - 1]
    expect(last?.ctx?.messages?.map((m) => m.text)).toEqual(['the rendered prompt', 'the answer'])
    expect(last?.ctx?.status).toBe('completed')
    /* Drawn as the conversation draws a turn: the dispatch as the bubble
       nobody typed, the settled work folded behind its one line. */
    expect(last?.opts).toMatchObject({ dispatch: true, shut: true, key: 'dag:a:n1' })
    expect(recordText()).toBe('the rendered prompt | the answer')
  })

  it('paints a node still going as running, so its last line is held and the work glyph shows', async () => {
    record = { dispatch: 'the rendered prompt', steps: [], answer: 'still writ', outputTruncated: false }
    const running = task({
      id: 'a', kind: 'dag', status: 'running',
      nodes: [node({ node_id: 'n1', status: 'running', started_at: 1000 })],
    })
    pick(running)
    await act(async () => {})
    expect(painted[painted.length - 1]?.ctx?.status).toBe('run')
  })

  /* A cli-channel node writes no transcript while it runs: the server hands back
     a console tail in its place, which the conversation's renderer has no row
     for. Without the sentence the tab is a dispatch and a working glyph, which
     reads as a node that has done nothing. */
  it('says a node on the cli channel keeps no live transcript, and only while it does', async () => {
    record = { dispatch: 'the rendered prompt', steps: [{ kind: 'console', text: 'cli output' }], answer: null, outputTruncated: false }
    const running = task({
      id: 'a', kind: 'dag', status: 'running',
      nodes: [node({ node_id: 'n1', status: 'running', started_at: 1000 })],
    })
    pick(running)
    await act(async () => {})
    expect(document.querySelector('.tkctx .tkconsole')?.textContent).toBe('gui.tasks.ctx_console')
    expect(painted[painted.length - 1]?.ctx?.messages?.map((m) => m.role)).toEqual(['user', 'console'])

    cleanup()
    record = { dispatch: 'the rendered prompt', steps: [], answer: 'the answer', outputTruncated: false }
    pick(task({ id: 'a', kind: 'dag', status: 'completed', nodes: [node({ node_id: 'n1', status: 'completed' })] }))
    await act(async () => {})
    expect(document.querySelector('.tkconsole')).toBeNull()
  })

  it('says a step has not started rather than drawing an empty context', () => {
    const pending = task({
      id: 'a', kind: 'dag', status: 'running', nodes: [node({ node_id: 'n1', status: 'pending' })],
    })
    pick(pending)
    /* A step that has not run opens on the order tab by default; asking for
       the context tab explicitly is what this assertion is about. */
    act(() => { (document.querySelectorAll('.pane-head-seg button')[0] as HTMLElement).click() })
    expect(document.querySelector('.tkempty')?.textContent).toBe('gui.tasks.ctx_none')
    expect(painted).toEqual([])
  })

  it('footer names the run id for a dag and the call id for a spawn, each with a copy button', () => {
    const dagRow = task({ id: 'run-123', kind: 'dag', status: 'completed', nodes: [node({ node_id: 'n1', status: 'completed' })] })
    pick(dagRow)
    act(() => { (document.querySelectorAll('.pane-head-seg button')[1] as HTMLElement).click() })
    expect(document.querySelector('.tkspecid span')?.textContent).toBe('gui.tasks.run_label')
    expect(document.querySelector('.tkspecid b')?.textContent).toBe('run-123')
  })

  it('subtitle is the agent, the status word and the duration when the lane reported no usage', () => {
    const done = task({
      id: 'a', kind: 'dag', status: 'completed',
      nodes: [node({
        node_id: 'n1', status: 'completed', started_at: 1000, ended_at: 2000,
        tokens_in: null, tokens_out: null, tool_call_count: 14,
      })],
    })
    pick(done)
    expect(document.querySelector('.pane-head-meta')?.textContent).toBe('raven · gui.tasks.node_st_completed · 1s')
  })

  /* A settled node: every lane writes its usage into the record when the run
     finishes, so that is the shape the server sends the fragment on. */
  it('subtitle adds the token total, grouped by thousands, when the lane reported usage', () => {
    const done = task({
      id: 'a', kind: 'spawn', status: 'completed',
      nodes: [node({ node_id: 'n1', status: 'completed', started_at: 1000, ended_at: 111_000, tokens_in: 4000, tokens_out: 910 })],
    })
    pick(done)
    expect(document.querySelector('.pane-head-meta')?.textContent).toBe('raven · gui.tasks.node_st_completed · 1m 50s · gui.tasks.tokens_n {"n":"4,910"}')
  })

  it('subtitle counts usage a lane reported on one side only', () => {
    const done = task({
      id: 'a', kind: 'spawn', status: 'completed',
      nodes: [node({ node_id: 'n1', status: 'completed', started_at: 1000, ended_at: 2000, tokens_in: 500, tokens_out: null })],
    })
    pick(done)
    expect(document.querySelector('.pane-head-meta')?.textContent).toBe('raven · gui.tasks.node_st_completed · 1s · gui.tasks.tokens_n {"n":"500"}')
  })

  it('leads with the agent, without the handle', () => {
    const done = task({
      id: 'a', kind: 'dag', status: 'completed',
      nodes: [node({ node_id: 'n1', status: 'completed', agent: 'coder', instance: 'x1' })],
    })
    pick(done)
    const meta = document.querySelector('.pane-head-meta')?.textContent ?? ''
    expect(meta.split(' \u00b7 ')[0]).toBe('coder')
    expect(meta).not.toContain('x1')
  })

  /* A node a branch left out says so, and its detail says why; a decision node shows what it
     selected after its status and the judge's evidence in its detail; a guarded node shows its
     guard. A node carrying none of those fields is drawn exactly as it was. */
  describe('a branching run', () => {
    const run = (nodes: TaskNode[]): TaskRow => task({ id: 'a', kind: 'dag', status: 'completed', nodes })
    const decider = (over: Partial<TaskNode> = {}): TaskNode => node({
      node_id: 'triage', status: 'completed', started_at: 1000, ended_at: 2000, routes: ['question', 'bug'], select: 'one', ...over,
    })
    const left = (over: Partial<TaskNode> = {}): TaskNode => node({
      node_id: 'fix', status: 'not_executed', depends_on: ['triage'], ...over,
    })
    const meta = (): string | null | undefined => document.querySelector('.pane-head-meta')?.textContent
    const facts = (): Array<[string | null | undefined, string | null | undefined]> =>
      [...document.querySelectorAll('.tkbranch .tkfield')]
        .map((f): [string | null | undefined, string | null | undefined] =>
          [f.querySelector('.tkfk')?.textContent, f.querySelector('.tkfv')?.textContent])

    it('draws a node a branch left out with its own word and no clock', () => {
      pick(run([decider(), left({ reason: 'when_false' })]), 1)
      expect(meta()).toBe('raven · gui.tasks.node_st_not_executed')
    })

    it.each([
      ['when_false', 'gui.tasks.node_reason_when_false'],
      ['when_unknown', 'gui.tasks.node_reason_when_unknown'],
      ['upstream_not_executed', 'gui.tasks.node_reason_upstream'],
    ] as const)('says why it was left out in words: %s', (reason, word) => {
      pick(run([decider(), left({ reason })]), 1)
      expect(facts()).toEqual([['gui.tasks.node_reason', word]])
    })

    /* A reason this build has never heard of reads as no reason -- and so does a name `Object.prototype`
       happens to own, which a plain lookup resolves to a function and draws as a row. */
    it.each(['constructor', '__proto__', 'toString', 'a_reason_added_later'])(
      'reads an unknown reason as no reason: %s',
      (reason) => {
        pick(run([decider(), left({ reason: reason as TaskNode['reason'] })]), 1)
        expect(document.querySelector('.tkbranch')).toBeNull()
        expect(meta()).toBe('raven · gui.tasks.node_st_not_executed')
      },
    )

    /* A run still going takes a left-out node's reason from its registry row, a best-effort write that
       can be dropped, so it can hand the task pane that node with no reason. The pane says what it knows
       and invents nothing. */
    it('says only that it was not executed when no reason came with it', () => {
      pick(run([decider(), left()]), 1)
      expect(meta()).toBe('raven · gui.tasks.node_st_not_executed')
      expect(document.querySelector('.tkbranch')).toBeNull()
      expect(document.body.textContent).not.toContain('gui.tasks.node_reason')
      expect(document.querySelector('.tkempty')?.textContent).toBe('gui.tasks.ctx_not_executed')
    })

    /* A node's own frame never clears a field it does not carry, so a reason a node was left out
       with outlives that status if the node is ever run after all. */
    it('shows no reason on a node that is no longer left out', () => {
      pick(run([decider(), left({ status: 'completed', reason: 'when_false' })]), 1)
      expect(document.querySelector('.tkbranch')).toBeNull()
    })

    it('never asks for a record of a node that never ran', async () => {
      let asked = 0
      setSources({ tasks: { ...source(), node: async () => { asked += 1; return withMessages(record) } } })
      pick(run([decider(), left({ reason: 'when_false' })]), 1)
      await act(async () => {})
      expect(asked).toBe(0)
      expect(document.querySelector('.tkempty')?.textContent).toBe('gui.tasks.ctx_not_executed')
    })

    it('puts the reason where the reader is, on either tab', () => {
      pick(run([decider(), left({ reason: 'when_false' })]), 1)
      act(() => { (document.querySelectorAll('.pane-head-seg button')[1] as HTMLElement).click() })
      expect(facts()).toEqual([['gui.tasks.node_reason', 'gui.tasks.node_reason_when_false']])
    })

    it('shows what a decision selected after its status', () => {
      pick(run([decider({ selected_routes: ['question'] })]))
      expect(meta()).toBe('raven · gui.tasks.node_st_completed → question · 1s')
    })

    it('shows an empty selection as none, which is a decision and not a blank', () => {
      pick(run([decider({ selected_routes: [] })]))
      expect(meta()).toBe('raven · gui.tasks.node_st_completed → gui.tasks.node_sel_none · 1s')
    })

    it('shows no selection for a decision that has not decided', () => {
      pick(run([decider({ status: 'running', ended_at: null })]))
      expect(meta()).not.toContain('→')
      cleanup()
      pick(run([decider()]))
      expect(meta()).toBe('raven · gui.tasks.node_st_completed · 1s')
    })

    it("shows a decision's route evidence in full in its detail", () => {
      const evidence = `${'a'.repeat(249)} ${'b'.repeat(250)}`
      pick(run([decider({ selected_routes: ['question'], route_evidence: evidence })]))
      expect(facts()).toEqual([['gui.tasks.node_evidence', evidence]])
      expect(evidence).toHaveLength(500)
    })

    it('shows no evidence for a decision that gave none', () => {
      pick(run([decider({ selected_routes: ['question'] })]))
      expect(document.querySelector('.tkbranch')).toBeNull()
    })

    it("shows a guarded node's guard in its detail", () => {
      pick(run([decider(), node({
        node_id: 'answer', status: 'completed', depends_on: ['triage'], when: 'triage.question and not triage.bug',
      })]), 1)
      expect(facts()).toEqual([['gui.tasks.node_guard', 'triage.question and not triage.bug']])
      expect(document.querySelector('.tkbranch .tkguard')?.textContent).toBe('triage.question and not triage.bug')
    })

    it('shows the reason, then the guard, then the evidence, when a node has all three', () => {
      pick(run([decider(), left({
        reason: 'when_false', when: 'triage.bug', selected_routes: [], route_evidence: 'nothing matched',
      })]), 1)
      expect(facts().map(([label]) => label))
        .toEqual(['gui.tasks.node_reason', 'gui.tasks.node_guard', 'gui.tasks.node_evidence'])
    })

    it('draws a node with none of these fields exactly as it always did', () => {
      pick(run([node({ node_id: 'n1', status: 'completed', started_at: 1000, ended_at: 2000 })]))
      expect(meta()).toBe('raven · gui.tasks.node_st_completed · 1s')
      expect(document.querySelector('.tkbranch')).toBeNull()
      expect(document.querySelector('.tkbody')?.firstElementChild?.classList.contains('tkbranch')).toBe(false)
    })

    /* Presence reaches the board too: a selection that chose nothing draws "none", and one that has
       not decided draws no selection at all. */
    it('draws an empty selection on the board as none, and no selection before a decision is made', () => {
      render(<TaskPane task={run([
        decider({ selected_routes: [] }),
        decider({ node_id: 'later', status: 'running', ended_at: null, depends_on: ['triage'] }),
      ])} full />)
      expect(document.querySelector('.daggraph .nd[data-node="triage"] .tkrunsel')?.textContent)
        .toBe('\u2192 gui.tasks.node_sel_none')
      expect(document.querySelector('.daggraph .nd[data-node="later"] .tkrunsel')).toBeNull()
    })

    /* The work order of a step the run left out says it was not executed, where a step still waiting
       to go out says it has not been dispatched yet -- which is not what happened to this one. A
       skipped step keeps the words it always had. */
    describe('its work order', () => {
      const order = (row: TaskRow): void => {
        pick(row, 1)
        act(() => { (document.querySelectorAll('.pane-head-seg button')[1] as HTMLElement).click() })
      }
      const words = (): string => document.body.textContent ?? ''

      it('says a left-out step was not executed, under its template', () => {
        order(run([decider(), left({ prompt_template: 'Fix {{ triage.output }}.' })]))
        expect(document.querySelector('.tknote')?.textContent).toBe('gui.tasks.ctx_not_executed')
        expect(words()).not.toContain('gui.tasks.instruction_note')
      })

      it('says a left-out step was not executed, where its instruction would be', () => {
        order(run([decider(), left()]))
        const field = [...document.querySelectorAll('.tkfield')].find((f) => f.querySelector('.tkfk')?.textContent === 'gui.tasks.instruction')
        expect(field?.querySelector('.tkfv')?.textContent).toBe('gui.tasks.ctx_not_executed')
        expect(words()).not.toContain('gui.tasks.instruction_pending')
      })

      it('leaves a skipped step with its own words', () => {
        order(run([decider(), left({ status: 'skipped', prompt_template: 'Fix {{ triage.output }}.' })]))
        expect(document.querySelector('.tknote')?.textContent).toBe('gui.tasks.instruction_note')
        expect(words()).not.toContain('gui.tasks.ctx_not_executed')
        cleanup()
        order(run([decider(), left({ status: 'skipped' })]))
        expect(words()).toContain('gui.tasks.instruction_pending')
        expect(words()).not.toContain('gui.tasks.ctx_not_executed')
      })
    })

    it('draws the board with the left-out node muted and the selection on its decision', () => {
      render(<TaskPane task={run([decider({ selected_routes: ['question'] }), left({ reason: 'when_false' })])} full />)
      expect(document.querySelector('.daggraph .nd[data-st="not_executed"] .tkrun > .tkrunrt')?.textContent)
        .toBe('gui.tasks.node_st_not_executed')
      expect(document.querySelector('.daggraph .nd[data-node="triage"] .tkrunsel')?.textContent).toBe('→ question')
      expect(document.querySelector('.daggraph .nd[data-node="fix"] .tkrunsel')).toBeNull()
    })
  })

  /* The words themselves, from the message catalogue rather than echoed back: the keys above prove which
     word goes where, and these prove what the words are, in both languages. */
  describe('the words a branch adds', () => {
    const keys = [
      'gui.tasks.node_st_not_executed', 'gui.tasks.node_reason_when_false', 'gui.tasks.node_reason_when_unknown',
      'gui.tasks.node_reason_upstream', 'gui.tasks.node_reason', 'gui.tasks.node_guard', 'gui.tasks.node_evidence',
      'gui.tasks.node_sel_none', 'gui.tasks.ctx_not_executed', 'gui.deleg.dag_not_executed',
      'gui.tasks.step_not_executed',
    ]

    it('reads in English as the words of the message catalogue', () => {
      expect(I18N.ui['gui.tasks.node_st_not_executed']?.en).toBe('Not executed')
      expect(I18N.ui['gui.tasks.node_reason_when_false']?.en).toBe('Not selected')
      expect(I18N.ui['gui.tasks.node_reason_when_unknown']?.en).toBe('Selection missing')
      expect(I18N.ui['gui.tasks.node_reason_upstream']?.en).toBe('Upstream not executed')
      expect(I18N.ui['gui.tasks.node_sel_none']?.en).toBe('(none)')
      expect(I18N.ui['gui.deleg.dag_not_executed']?.en).toBe('{n} not executed')
      expect(I18N.ui['gui.tasks.step_not_executed']?.en).toBe('{n} not executed')
    })

    it('has both languages, and an English that is only English', () => {
      for (const key of keys) {
        const entry = I18N.ui[key]
        expect(entry?.en, key).toBeTruthy()
        expect(entry?.zh, key).toMatch(/\p{Script=Han}/u)
        expect(entry?.en, key).not.toMatch(/\p{Script=Han}/u)
      }
      for (const key of ['gui.deleg.dag_not_executed', 'gui.tasks.step_not_executed']) {
        expect(I18N.ui[key]?.zh, key).toContain('{n}')
      }
    })
  })

  describe('a cross-run dependency', () => {
    it('names a depends_on id that belongs to another task, in mono', () => {
      const withExternal = task({
        id: 'a', kind: 'dag', status: 'running',
        nodes: [node({ node_id: 'n1', status: 'pending', depends_on: ['other-run-node'] })],
      })
      pick(withExternal)
      expect(document.querySelector('.tknote')?.textContent)
        .toBe('gui.tasks.depends_on_pre other-run-node gui.tasks.depends_on_post')
      expect(document.querySelector('.tknote .mono')?.textContent).toBe('other-run-node')
    })

    it('reads one out of an {node} input as well as out of depends_on', () => {
      const withExternalInput = task({
        id: 'a', kind: 'dag', status: 'running',
        nodes: [node({ node_id: 'n1', status: 'pending', inputs: { source: { node: 'other-run-node' } } })],
      })
      pick(withExternalInput)
      expect(document.querySelector('.tknote .mono')?.textContent).toBe('other-run-node')
    })

    it('says nothing for a depends_on id that belongs to this same task', () => {
      const internal = task({
        id: 'a', kind: 'dag', status: 'running',
        nodes: [
          node({ node_id: 'n1', status: 'completed' }),
          node({ node_id: 'n2', status: 'pending', depends_on: ['n1'] }),
        ],
      })
      pick(internal, 1)
      expect(document.querySelector('.tknote')).toBeNull()
    })
  })

  describe('a running node\'s record', () => {
    it('is re-read on a live node_updated event, so its steps and answer keep arriving', async () => {
      const calls: string[] = []
      record = { dispatch: 'go', steps: [], answer: null, outputTruncated: false }
      setSources({
        tasks: {
          ...source(),
          node: async () => { calls.push('fetch'); return withMessages(record) },
        },
        workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
      })
      const running = task({
        id: 'r1', kind: 'dag', status: 'running', nodes: [node({ node_id: 'n1', status: 'running' })],
      })
      pick(running)
      await act(async () => {})
      expect(calls).toEqual(['fetch'])

      record = { dispatch: 'go', steps: [], answer: 'the answer', outputTruncated: false }
      await act(async () => { store.onNodeUpdated({ run_id: 'r1', node: 'n1', status: 'running', tool_call_id: 'c1' }) })
      expect(calls).toEqual(['fetch', 'fetch'])
      expect(recordText()).toContain('the answer')
    })

    it('keeps the last record on screen while refetching, rather than flashing blank', async () => {
      let calls = 0
      let resolveSecond: ((r: NodeRecord) => void) | null = null
      setSources({
        tasks: {
          ...source(),
          node: async () => {
            calls += 1
            if (calls === 1) return withMessages({ dispatch: 'go', steps: [], answer: 'first answer', outputTruncated: false })
            return new Promise((res) => { resolveSecond = res })
          },
        },
        workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
      })
      const running = task({
        id: 'r1', kind: 'dag', status: 'running', nodes: [node({ node_id: 'n1', status: 'running' })],
      })
      pick(running)
      await act(async () => {})
      expect(recordText()).toContain('first answer')

      act(() => { store.onNodeUpdated({ run_id: 'r1', node: 'n1', status: 'running', tool_call_id: 'c2' }) })
      /* Still showing the old answer while the second fetch is in flight. */
      expect(calls).toBe(2)
      expect(recordText()).toContain('first answer')
      await act(async () => { resolveSecond?.(withMessages({ dispatch: 'go', steps: [], answer: 'second answer', outputTruncated: false })) })
      expect(recordText()).toContain('second answer')
    })

    /* No lane sends a per-step event -- `subagent.status` moves on pending,
       running and the terminal word only, and `dag.node_updated` marks a dag
       node's transitions -- so a running node's record is re-read on a beat,
       the transcript's spawn card's own cadence, rather than left at whatever
       the first read saw. */
    it("a running spawn's record is re-read on a beat, so its steps keep arriving", async () => {
      vi.useFakeTimers()
      try {
        const calls: string[] = []
        record = { dispatch: 'go', steps: [], answer: null, outputTruncated: false }
        setSources({
          tasks: { ...source(), node: async () => { calls.push('fetch'); return withMessages(record) } },
          workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
        })
        const running = task({
          id: 's1', kind: 'spawn', status: 'running', nodes: [node({ node_id: 's1', status: 'running' })],
        })
        pick(running)
        await act(async () => {})
        expect(calls).toEqual(['fetch'])

        record = { dispatch: 'go', steps: [{ kind: 'say', text: 'first step' }], answer: null, outputTruncated: false }
        await act(async () => { vi.advanceTimersByTime(1000) })
        expect(calls).toEqual(['fetch', 'fetch'])
        expect(recordText()).toContain('first step')

        await act(async () => { vi.advanceTimersByTime(1000) })
        expect(calls).toEqual(['fetch', 'fetch', 'fetch'])
      } finally {
        vi.useRealTimers()
      }
    })

    it('skips a beat while a read is still out, rather than stacking reads', async () => {
      vi.useFakeTimers()
      try {
        let calls = 0
        setSources({
          tasks: { ...source(), node: () => { calls += 1; return new Promise<NodeRecord>(() => {}) } },
          workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
        })
        const running = task({
          id: 's1', kind: 'spawn', status: 'running', nodes: [node({ node_id: 's1', status: 'running' })],
        })
        pick(running)
        await act(async () => {})
        expect(calls).toBe(1)
        await act(async () => { vi.advanceTimersByTime(3000) })
        expect(calls).toBe(1)
      } finally {
        vi.useRealTimers()
      }
    })

    /* The dag lane too: its frames mark a node's transitions only, so a node
       opened as it started used to freeze at its dispatch until it settled. */
    it("a running dag node's record is re-read on the beat as well, so its steps keep arriving", async () => {
      vi.useFakeTimers()
      try {
        const calls: string[] = []
        record = { dispatch: 'go', steps: [], answer: null, outputTruncated: false }
        setSources({
          tasks: { ...source(), node: async () => { calls.push('fetch'); return withMessages(record) } },
          workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
        })
        const running = task({
          id: 'r1', kind: 'dag', status: 'running', nodes: [node({ node_id: 'n1', status: 'running' })],
        })
        pick(running)
        await act(async () => {})
        expect(calls).toEqual(['fetch'])

        record = { dispatch: 'go', steps: [{ kind: 'say', text: 'first step' }], answer: null, outputTruncated: false }
        await act(async () => { vi.advanceTimersByTime(1000) })
        expect(calls).toEqual(['fetch', 'fetch'])
        expect(recordText()).toContain('first step')

        await act(async () => { vi.advanceTimersByTime(1000) })
        expect(calls).toEqual(['fetch', 'fetch', 'fetch'])
      } finally {
        vi.useRealTimers()
      }
    })

    it("stops a dag node's beat once its terminal frame lands, after the one read that frame earns", async () => {
      vi.useFakeTimers()
      try {
        const calls: string[] = []
        record = { dispatch: 'go', steps: [], answer: null, outputTruncated: false }
        setSources({
          tasks: { ...source(), node: async () => { calls.push('fetch'); return withMessages(record) } },
          workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
        })
        const running = task({
          id: 'r1', kind: 'dag', status: 'running', nodes: [node({ node_id: 'n1', status: 'running', started_at: 1000 })],
        })
        rows = [running]
        store.set((prev) => ({ ...prev, rows: [running], loaded: true }))
        pick(running)
        await act(async () => {})
        await act(async () => { vi.advanceTimersByTime(1000) })
        expect(calls).toEqual(['fetch', 'fetch'])

        record = { dispatch: 'go', steps: [], answer: 'the answer', outputTruncated: false }
        rows = [{
          ...running, status: 'completed',
          nodes: [node({ node_id: 'n1', status: 'completed', started_at: 1000, ended_at: 2000 })],
        }]
        await act(async () => {
          store.onNodeUpdated({ run_id: 'r1', node: 'n1', status: 'completed', started_at: 1000, ended_at: 2000 })
        })
        /* The frame itself earns a read (the status key and the version bump
           each re-run the effect); what matters here is that nothing follows. */
        const onSettle = calls.length
        expect(onSettle).toBeGreaterThan(2)
        expect(recordText()).toContain('the answer')

        /* Settled: the beat has nothing left to follow. */
        await act(async () => { vi.advanceTimersByTime(3000) })
        expect(calls.length).toBe(onSettle)
      } finally {
        vi.useRealTimers()
      }
    })

    it('is re-read once when the spawn settles, so the answer lands without reopening the node, and the beat stops', async () => {
      vi.useFakeTimers()
      try {
        const calls: string[] = []
        record = { dispatch: 'go', steps: [], answer: null, outputTruncated: false }
        setSources({
          tasks: { ...source(), node: async () => { calls.push('fetch'); return withMessages(record) } },
          workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
        })
        const running = task({
          id: 's1', kind: 'spawn', status: 'running', agent: 'raven', handle: 'h1',
          nodes: [node({ node_id: 's1', status: 'running', instance: 'h1', started_at: 1000 })],
        })
        store.set((prev) => ({ ...prev, rows: [running], loaded: true }))
        pick(running)
        await act(async () => {})
        expect(calls).toEqual(['fetch'])

        record = { dispatch: 'go', steps: [], answer: 'the answer', outputTruncated: false }
        await act(async () => {
          store.onSubagentStatus({ task_id: 't1', call_id: 's1', agent: 'raven', label: 'x', status: 'completed', ended_at: 2000 })
        })
        expect(calls).toEqual(['fetch', 'fetch'])
        expect(recordText()).toContain('the answer')
        expect(document.querySelector('.pane-head-meta')?.textContent).toBe('raven · gui.tasks.node_st_completed · 1s')

        /* Settled: the beat has nothing left to follow. */
        await act(async () => { vi.advanceTimersByTime(3000) })
        expect(calls).toEqual(['fetch', 'fetch'])
      } finally {
        vi.useRealTimers()
      }
    })

    it('stops the beat when the node panel closes', async () => {
      vi.useFakeTimers()
      try {
        const calls: string[] = []
        setSources({
          tasks: { ...source(), node: async () => { calls.push('fetch'); return withMessages(record) } },
          workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
        })
        const running = task({
          id: 's1', kind: 'spawn', status: 'running', nodes: [node({ node_id: 's1', status: 'running' })],
        })
        const mounted = pick(running)
        await act(async () => {})
        await act(async () => { vi.advanceTimersByTime(1000) })
        expect(calls).toEqual(['fetch', 'fetch'])
        mounted.unmount()
        await act(async () => { vi.advanceTimersByTime(3000) })
        expect(calls).toEqual(['fetch', 'fetch'])
      } finally {
        vi.useRealTimers()
      }
    })

    /* The row rides the same beat: a running node's usage grows on the
       server with no frame to carry it, so the subtitle's token total is
       read again with the record. */
    it("re-reads a running spawn's row on the beat, so its usage reaches the subtitle", async () => {
      vi.useFakeTimers()
      try {
        const running = task({
          id: 's1', kind: 'spawn', status: 'running', nodes: [node({ node_id: 's1', status: 'running', started_at: 1000 })],
        })
        rows = [running]
        store.set((prev) => ({ ...prev, rows: [running], loaded: true }))
        pick(running)
        await act(async () => {})
        expect(document.querySelector('.pane-head-meta')?.textContent).not.toContain('gui.tasks.tokens_n')

        rows = [{ ...running, nodes: [node({ node_id: 's1', status: 'running', started_at: 1000, tokens_in: 1200, tokens_out: 34 })] }]
        await act(async () => { vi.advanceTimersByTime(1000) })
        expect(document.querySelector('.pane-head-meta')?.textContent).toContain('gui.tasks.tokens_n {"n":"1,234"}')
      } finally {
        vi.useRealTimers()
      }
    })

    it("re-reads a running dag node's row on node_updated, so its usage reaches the subtitle", async () => {
      const running = task({
        id: 'r1', kind: 'dag', status: 'running', nodes: [node({ node_id: 'n1', status: 'running', started_at: 1000 })],
      })
      rows = [running]
      store.set((prev) => ({ ...prev, rows: [running], loaded: true }))
      pick(running)
      await act(async () => {})
      expect(document.querySelector('.pane-head-meta')?.textContent).not.toContain('gui.tasks.tokens_n')

      rows = [{ ...running, nodes: [node({ node_id: 'n1', status: 'running', started_at: 1000, tokens_in: 4000, tokens_out: 910 })] }]
      await act(async () => { store.onNodeUpdated({ run_id: 'r1', node: 'n1', status: 'running', tool_call_id: 'c1' }) })
      expect(document.querySelector('.pane-head-meta')?.textContent).toContain('gui.tasks.tokens_n {"n":"4,910"}')
    })

    it('keeps one row read out at a time across node_updated frames', async () => {
      let reads = 0
      let release: ((r: TaskRow | null) => void) | null = null
      const running = task({
        id: 'r1', kind: 'dag', status: 'running', nodes: [node({ node_id: 'n1', status: 'running' })],
      })
      setSources({
        tasks: { ...source(), one: () => { reads += 1; return new Promise((res) => { release = res }) } },
        workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
      })
      store.set((prev) => ({ ...prev, rows: [running], loaded: true }))
      pick(running)
      await act(async () => {})
      expect(reads).toBe(1)
      await act(async () => { store.onNodeUpdated({ run_id: 'r1', node: 'n1', status: 'running', tool_call_id: 'c1' }) })
      await act(async () => { store.onNodeUpdated({ run_id: 'r1', node: 'n1', status: 'running', tool_call_id: 'c2' }) })
      /* Two frames while the first row read is still out: no second read. */
      expect(reads).toBe(1)
      await act(async () => { release?.(null) })
      await act(async () => { store.onNodeUpdated({ run_id: 'r1', node: 'n1', status: 'running', tool_call_id: 'c3' }) })
      expect(reads).toBe(2)
    })

    /* The node's own terminal frame brings its final usage while a sibling
       keeps the run going -- and a row read that was out when the frame
       landed is the older copy, dropped rather than put over the frame. */
    it("shows a settled dag node's final usage while a sibling still runs, over a stale read that was out", async () => {
      let reads = 0
      let release: ((r: TaskRow | null) => void) | null = null
      const before = task({
        id: 'r1', kind: 'dag', status: 'running',
        nodes: [node({ node_id: 'n1', status: 'running', started_at: 1000 }), node({ node_id: 'n2', status: 'pending' })],
      })
      const after = task({
        id: 'r1', kind: 'dag', status: 'running',
        nodes: [
          node({ node_id: 'n1', status: 'completed', started_at: 1000, ended_at: 2000, tokens_in: 4000, tokens_out: 910 }),
          node({ node_id: 'n2', status: 'running', started_at: 2000 }),
        ],
      })
      setSources({
        tasks: {
          ...source(),
          one: () => {
            reads += 1
            /* The first read (the panel's, on open) hangs; the frame's own
               reconcile, which comes second, answers the settled row. */
            if (reads === 1) return new Promise((res) => { release = res })
            return Promise.resolve(after)
          },
        },
        workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
      })
      store.set((prev) => ({ ...prev, rows: [before], loaded: true }))
      pick(before)
      await act(async () => {})
      expect(reads).toBe(1)

      await act(async () => { store.onNodeUpdated({ run_id: 'r1', node: 'n1', status: 'completed', ended_at: 2000 }) })
      expect(reads).toBe(2)
      expect(document.querySelector('.pane-head-meta')?.textContent).toBe('raven · gui.tasks.node_st_completed · 1s · gui.tasks.tokens_n {"n":"4,910"}')

      /* The stale read lands now, still saying n1 runs with no usage. */
      await act(async () => { release?.(before) })
      expect(document.querySelector('.pane-head-meta')?.textContent).toBe('raven · gui.tasks.node_st_completed · 1s · gui.tasks.tokens_n {"n":"4,910"}')
      expect(store.byKey('dag', 'r1')?.status).toBe('running')
    })
  })

  describe('the context tab while the record is loading or failed', () => {
    it('says it is reading rather than showing nothing, for the length of the fetch', async () => {
      let release: ((r: NodeRecord) => void) | null = null
      setSources({
        tasks: { ...source(), node: () => new Promise((res) => { release = res }) },
        workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
      })
      const running = task({
        id: 'r1', kind: 'dag', status: 'running', nodes: [node({ node_id: 'n1', status: 'running' })],
      })
      pick(running)
      expect(document.querySelector('.tkempty')?.textContent).toBe('gui.tasks.ctx_loading')
      await act(async () => { release?.(withMessages({ dispatch: 'go', steps: [], answer: null, outputTruncated: false })) })
      expect(document.querySelector('.tkempty')).toBeNull()
    })

    it('offers a retry rather than staying blank when the fetch fails', async () => {
      let attempts = 0
      setSources({
        tasks: {
          ...source(),
          node: async () => {
            attempts += 1
            if (attempts === 1) throw new Error('gateway refused')
            return withMessages({ dispatch: 'go', steps: [], answer: 'the answer', outputTruncated: false })
          },
        },
        workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
      })
      const running = task({
        id: 'r1', kind: 'dag', status: 'running', nodes: [node({ node_id: 'n1', status: 'running' })],
      })
      pick(running)
      await act(async () => {})
      expect(document.querySelector('.tkretry')).not.toBeNull()
      await act(async () => { (document.querySelector('.tkretry') as HTMLElement).click() })
      expect(recordText()).toContain('the answer')
    })
  })

  describe('a failed node with no error of its own', () => {
    it('falls back to a sibling node\'s error rather than the bare fallback sentence', async () => {
      record = { dispatch: 'go', steps: [], answer: null, outputTruncated: false }
      const failed = task({
        id: 'a', kind: 'dag', status: 'failed',
        nodes: [
          node({ node_id: 'n1', status: 'failed', error: null }),
          node({ node_id: 'n2', status: 'failed', error: 'HTTP 500 from upstream' }),
        ],
      })
      pick(failed)
      await act(async () => {})
      expect(document.querySelector('.tkerrb')?.textContent).toBe('HTTP 500 from upstream')
    })
  })

  describe('the work order tab during the fetch', () => {
    it('never claims a dispatched node was not dispatched while its record is still loading', async () => {
      let release: ((r: NodeRecord) => void) | null = null
      setSources({
        tasks: { ...source(), node: () => new Promise((res) => { release = res }) },
        workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
      })
      const running = task({
        id: 'r1', kind: 'dag', status: 'running',
        nodes: [node({ node_id: 'n1', status: 'running', prompt_template: 'Use {{ inputs.week }}.' })],
      })
      pick(running)
      act(() => { (document.querySelectorAll('.pane-head-seg button')[1] as HTMLElement).click() })
      const instructionField = [...document.querySelectorAll('.tkfield')]
        .find((f) => f.querySelector('.tkfk')?.textContent === 'gui.tasks.instruction')
      expect(instructionField?.querySelector('.tkfv')?.textContent).toBe('gui.tasks.instruction_loading')
      expect(document.querySelector('.tknote')).toBeNull()
      await act(async () => { release?.(withMessages({ dispatch: 'the rendered prompt', steps: [], answer: null, outputTruncated: false })) })
      expect(document.querySelector('.tkpv')?.textContent).toBe('the rendered prompt')
    })
  })

  /* Each node is its own record under its own key, so nothing the reader
     opened on one is carried onto the next: the painter starts the box over. */
  describe('a node switch', () => {
    it('paints the next node under a key of its own', async () => {
      record = { dispatch: 'go', steps: [{ kind: 'think', text: 'first, check the dates' }], answer: null, outputTruncated: false }
      const withTwo = task({
        id: 'a', kind: 'dag', status: 'completed',
        nodes: [
          node({ node_id: 'n1', status: 'completed' }),
          node({ node_id: 'n2', status: 'completed' }),
        ],
      })
      pick(withTwo, 0)
      await act(async () => {})
      fireEvent.click(document.querySelectorAll('.daggraph .nd')[1] as Element)
      await act(async () => {})
      expect([...new Set(painted.map((p) => p.opts?.key))]).toEqual(['dag:a:n1', 'dag:a:n2'])
    })
  })

  /* Running, the record is painted as a turn still going -- its work in view,
     its last line held. The moment the node settles it is painted settled,
     which is what folds the work behind its one line. */
  describe('a node watched from running to done', () => {
    it('is repainted settled once the node is', async () => {
      record = { dispatch: 'go', steps: [{ kind: 'say', text: 'partial' }], answer: null, outputTruncated: false }
      const running = task({
        id: 'a', kind: 'dag', status: 'running', nodes: [node({ node_id: 'n1', status: 'running' })],
      })
      pick(running)
      await act(async () => {})
      expect(painted[painted.length - 1]?.ctx?.status).toBe('run')

      await act(async () => {
        store.set((prev) => ({
          ...prev,
          rows: [{
            ...running, status: 'completed',
            nodes: [{ ...running.nodes[0]!, status: 'completed', ended_at: 2000, started_at: 1000 }],
          }],
        }))
      })
      expect(painted[painted.length - 1]?.ctx?.status).toBe('completed')
      expect(painted[painted.length - 1]?.opts?.shut).toBe(true)
    })
  })

  describe('a node of a stateful agent with a live handle', () => {
    it('offers nowhere to write back to it', async () => {
      roster = [{
        name: 'raven', kind: 'builtin', description: '', enabled: true, configured: true, group: 'builtin',
        probe_status: 'ready', probe_detail: '', has_api_key: false, mcps: [], allow_mcp_secrets: false,
        test_running: false, stateful: true,
      }]
      const withInstance = task({
        id: 'a', kind: 'dag', status: 'completed',
        nodes: [node({ node_id: 'n1', status: 'completed', agent: 'raven', instance: 'x1' })],
      })
      pick(withInstance)
      await act(async () => {})
      expect(document.querySelector('.tkcard')).not.toBeNull()
      expect(document.querySelector('.tkdock')).toBeNull()
      expect(document.querySelector('.tkcard input')).toBeNull()
    })
  })
})

/** Where the reader is left when a running node's record is read again.
 *
 * happy-dom lays nothing out, so the geometry is defined rather than measured
 * -- which is the point: what these assert is the number the panel wrote to
 * `scrollTop`, and the number it did NOT write. The same shape the thought
 * box's own cases use (features/transcript/TranscriptPage.test.tsx).
 */
describe('a node record still being written', () => {
  const sized = (el: HTMLElement, scrollHeight: number, clientHeight: number): void => {
    Object.defineProperty(el, 'scrollHeight', { value: scrollHeight, configurable: true })
    Object.defineProperty(el, 'clientHeight', { value: clientHeight, configurable: true })
  }
  const body = (): HTMLElement => document.querySelector('.tkbody') as HTMLElement

  /* A reader moving the box: the press that did it, the scroll it caused, and
     letting go. All three, because only a gesture makes the scroll theirs and
     a press is theirs until it is released. */
  const reader = (top: number): void => {
    body().dispatchEvent(new Event('pointerdown'))
    body().scrollTop = top
    body().dispatchEvent(new Event('scroll'))
    window.dispatchEvent(new Event('pointerup'))
  }

  /* What the browser does on its own: a scroll with no gesture behind it. */
  const browser = (top: number): void => {
    body().scrollTop = top
    body().dispatchEvent(new Event('scroll'))
  }

  /* A running node open on its context tab, with its first read already in. */
  const opened = async (over: Partial<NodeRecord> = {}): Promise<void> => {
    const running = task({
      id: 'r1', kind: 'dag', status: 'running', nodes: [node({ node_id: 'n1', status: 'running' })],
    })
    rows = [running]
    record = { dispatch: 'count the files', steps: [], answer: 'first', outputTruncated: false, ...over }
    store.set((prev) => ({ ...prev, rows: [running], loaded: true }))
    render(<TaskPane task={running} full />)
    fireEvent.click(document.querySelectorAll('.daggraph .nd')[0] as Element)
    await act(async () => {})
  }

  /* The live frame the pane re-reads on, carrying more of the answer. */
  const readAgain = async (answer: string): Promise<void> => {
    record = { ...record, answer }
    await act(async () => { store.onNodeUpdated({ run_id: 'r1', node: 'n1', status: 'running', tool_call_id: 'c1' }) })
  }

  it('keeps a reader who dragged to the end there, read after read', async () => {
    /* The bug. The record is re-read every second and re-rendered whole, and
       a paint that passes through a shorter box leaves the browser's clamped
       `scrollTop` behind -- so a reader parked at the end was dropped a block
       above it and had to drag back down, every single time. */
    await opened()
    sized(body(), 5090, 687)
    act(() => { reader(4403) })

    await readAgain('second')
    expect(body().scrollTop).toBe(5090)

    sized(body(), 6200, 687)
    await readAgain('third')
    expect(body().scrollTop).toBe(6200)
  })

  it('is not talked out of following by a scroll the reader did not make', async () => {
    /* Measured in Safari against a running node: the browser moved the offset
       up by itself -- 48px, 146px, and once 1,025px -- with the content the
       same height on both sides of the move and nothing in this code writing
       to it. Each of those fired a `scroll`, and reading one as the reader
       walking away ended the follow for good: the pane sat 152px short of the
       end and stayed there. A reader who has not touched the box has not
       changed their mind about where they want to be. */
    await opened()
    sized(body(), 5090, 687)
    act(() => { reader(4403) })
    /* Their hand is off the box -- the nudges landed seconds after the drag. */
    await act(async () => { await new Promise((done) => setTimeout(done, 200)) })

    act(() => { browser(3378) })
    await readAgain('second')

    expect(body().scrollTop).toBe(5090)
  })

  it('is not talked out of following by a press that scrolled nothing', async () => {
    /* A gesture arms the scrolls that follow it, and only the scrolling
       stopping disarms it again -- so a gesture that never scrolls has to
       disarm on its own. A press on a fold inside the box, or a key the page
       handles, is a gesture with no scroll after it; left armed, the next
       move the browser makes by itself reads as the reader walking away, and
       the follow ends for good, the defect this whole hook exists for. */
    await opened()
    sized(body(), 5090, 687)
    act(() => { reader(4403) })
    await act(async () => { await new Promise((done) => setTimeout(done, 200)) })

    act(() => {
      body().dispatchEvent(new Event('pointerdown'))
      window.dispatchEvent(new Event('pointerup'))
    })
    await act(async () => { await new Promise((done) => setTimeout(done, 200)) })

    act(() => { browser(3378) })
    await readAgain('second')

    expect(body().scrollTop).toBe(5090)
  })

  it('is not talked out of following by a long press that scrolled nothing', async () => {
    /* Held past the settle, the press's own deadline has already come and
       gone while it was held, so it is letting go that has to start the
       count -- or the gesture stays armed for good. */
    await opened()
    sized(body(), 5090, 687)
    act(() => { reader(4403) })
    await act(async () => { await new Promise((done) => setTimeout(done, 200)) })

    act(() => { body().dispatchEvent(new Event('pointerdown')) })
    await act(async () => { await new Promise((done) => setTimeout(done, 400)) })
    act(() => { window.dispatchEvent(new Event('pointerup')) })
    await act(async () => { await new Promise((done) => setTimeout(done, 200)) })

    act(() => { browser(3378) })
    await readAgain('second')

    expect(body().scrollTop).toBe(5090)
  })

  it('is not talked out of following by a key that scrolled nothing', async () => {
    await opened()
    sized(body(), 5090, 687)
    act(() => { reader(4403) })
    await act(async () => { await new Promise((done) => setTimeout(done, 200)) })

    act(() => { body().dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true })) })
    await act(async () => { await new Promise((done) => setTimeout(done, 200)) })

    act(() => { browser(3378) })
    await readAgain('second')

    expect(body().scrollTop).toBe(5090)
  })

  it('still lets a reader scroll away with a gesture that does scroll', async () => {
    /* The other half: disarming a gesture that scrolled nothing must not
       disarm one that is scrolling. A wheel starts, its scroll follows inside
       the settle window, and that is the reader leaving. */
    await opened()
    sized(body(), 5090, 687)
    act(() => { reader(4403) })
    await act(async () => { await new Promise((done) => setTimeout(done, 200)) })

    act(() => {
      body().dispatchEvent(new Event('wheel'))
      body().scrollTop = 900
      body().dispatchEvent(new Event('scroll'))
    })
    await readAgain('second')

    expect(body().scrollTop).toBe(900)
  })

  it('lets a reader drag away after holding the bar still', async () => {
    /* The press is what makes a drag the reader's. Timed from the press
       alone, a bar held still for longer than the settle would disarm before
       the drag began, and every scroll of the drag would then be answered as
       the browser's -- the reader pinned to the end, unable to leave it. */
    await opened()
    sized(body(), 5090, 687)
    act(() => { reader(4403) })
    await act(async () => { await new Promise((done) => setTimeout(done, 200)) })

    act(() => { body().dispatchEvent(new Event('pointerdown')) })
    await act(async () => { await new Promise((done) => setTimeout(done, 400)) })
    act(() => {
      body().scrollTop = 900
      body().dispatchEvent(new Event('scroll'))
      window.dispatchEvent(new Event('pointerup'))
    })
    await readAgain('second')

    expect(body().scrollTop).toBe(900)
  })

  it('puts a reader back the moment the browser moves them', async () => {
    /* Measured in Safari against a running node: the content is 172px shorter
       for an instant inside a paint, the browser clamps `scrollTop` to the end
       that implies -- 2,728 where the end is 2,900 -- and the height coming
       back leaves the offset there. Both heights read the same on either side
       of the move, so nothing reports a resize; the move is the only evidence
       there is. It repeated every few seconds, which on screen is a pane that
       will not stay at the end. Answered without waiting for the next read,
       because the next read can be seconds away. */
    await opened()
    sized(body(), 4077, 1177)
    act(() => { reader(2900) })
    await act(async () => { await new Promise((done) => setTimeout(done, 200)) })

    act(() => { browser(2728) })

    expect(body().scrollTop).toBe(4077)
  })

  it('holds the end through a paint that empties the box', async () => {
    /* What Safari actually does, measured: a paint takes the content down to
       the height of the viewport -- the record gone for an instant -- and the
       browser clamps the offset to 0 against it. The content comes back and
       the offset does not: nothing scrolled, so no event fires, and both
       heights read the same either side of it, so no observer reports
       anything. The reader ended up at the top of a record whose end they had
       been reading, and every few seconds it happened again. */
    await opened()
    sized(body(), 3711, 1177)
    act(() => { reader(2534) })
    await act(async () => { await new Promise((done) => setTimeout(done, 200)) })

    /* The collapse, the clamp it implies, and the content coming back --
       none of it announced. */
    sized(body(), 1177, 1177)
    act(() => { body().scrollTop = 0 })
    sized(body(), 3711, 1177)
    await act(async () => { await new Promise((done) => requestAnimationFrame(() => done(undefined))) })

    expect(body().scrollTop).toBe(3711)
  })

  it('leaves a reader who scrolled up where they are', async () => {
    /* The thing a naive fix breaks: they are reading the step above, and the
       next read is not an invitation to go anywhere. */
    await opened()
    sized(body(), 5090, 687)
    act(() => { reader(900) })

    await readAgain('second')
    expect(body().scrollTop).toBe(900)
  })

  it('opens a record at its beginning rather than its end', async () => {
    /* Following is something the reader asks for by going there. A record
       opened and never scrolled is one to read from the top, including the
       one read that lands right after it opens. */
    await opened()
    sized(body(), 5090, 687)

    await readAgain('second')
    expect(body().scrollTop).toBe(0)
  })

  it('stops following when the reader turns to the work order', async () => {
    /* Another tab is a different thing to read, not a continuation: carrying
       the end over would open the order somewhere down its middle. */
    await opened()
    sized(body(), 5090, 687)
    act(() => { reader(4403) })

    fireEvent.click(document.querySelectorAll('.pane-head-seg button')[1] as Element)
    await readAgain('second')
    expect(body().scrollTop).toBe(4403)
  })
})

/* A node handed to another agent mid-run. The pane keeps naming the agent that
   runs it now, and says which agents tried it before -- in the detail block, not
   on any always-visible list. */
describe('the pane of a reassigned node', () => {
  const pick = (task: TaskRow, i = 0): void => {
    render(<TaskPane task={task} full />)
    fireEvent.click(document.querySelectorAll('.daggraph .nd')[i] as Element)
  }
  const moved = (over: Partial<TaskNode> = {}): TaskRow => task({
    id: 'a', kind: 'dag', status: 'running',
    nodes: [node({
      node_id: 'fix', status: 'running', started_at: 1000, agent: 'beta', instance: 'fix-minted',
      attempt_agents: ['alpha', 'alpha', 'beta'], ...over,
    })],
  })

  it('names the agent running it now in the header, and the history in its detail', () => {
    pick(moved())

    expect(document.querySelector('.pane-head-meta')?.textContent).toContain('beta')
    const facts = [...document.querySelectorAll('.tkbranch .tkfield')]
      .map((f) => [f.querySelector('.tkfk')?.textContent, f.querySelector('.tkfv')?.textContent])
    expect(facts).toEqual([['gui.tasks.node_attempts', 'alpha x2 -> beta']])
  })

  it('draws no attempt line for a node that never moved', () => {
    pick(task({
      id: 'a', kind: 'dag', status: 'running',
      nodes: [node({ node_id: 'fix', status: 'running', started_at: 1000, agent: 'alpha' })],
    }))

    expect(document.querySelector('.tkbranch')).toBeNull()
    expect(document.body.textContent).not.toContain('gui.tasks.node_attempts')
  })

  it('says nothing for an empty history', () => {
    pick(moved({ attempt_agents: [] }))

    expect(document.querySelector('.tkbranch')).toBeNull()
  })

  it('keeps the sequence and its label in the shared catalogue, translated', () => {
    const entry = I18N.ui['gui.tasks.node_attempts']
    expect(entry?.en).toBe('Attempts')
    expect(entry?.zh).toBeTruthy()
    expect(entry?.zh).not.toBe(entry?.en)
  })
})

/* Execution failures are said in words on the task surfaces. The warning
   colour stays for the stop control, diff deletions, and the data-read errors
   that ask the reader to look (`.tkerrb` / `.tkberr`). A token cannot be
   observed in happy-dom, so the stylesheet is what these read. */
describe('the task surfaces\' failure colour', () => {
  const rule = (head: string): string => {
    const css = readFileSync('src/features/tasks/styles.css', 'utf8')
    const at = css.indexOf(head)
    expect(at, head).toBeGreaterThanOrEqual(0)
    return css.slice(at, css.indexOf('}', at) + 1)
  }

  it('paints a failed task or step with the neutral tokens', () => {
    for (const sel of [
      '.tkmeta[data-st="error"] .dot {', '.tkwhy {', '.tkretry {',
      '.tkfork .nd[data-st="failed"] .tkrunrt {',
      '.tkstep[data-st="error"] .tkmark {',
    ]) {
      expect(rule(sel), sel).not.toMatch(/--(?:clay|chat-danger)/)
    }
    /* The banner still has its own surface; only the alarm colour is gone. */
    expect(rule('.tkwhy {')).toContain('var(--surface)')
  })

  it('keeps the data-read failures in the system warning colour', () => {
    /* `.tkerrb` is a node record that could not be read; `.tkberr` is the
       Tasks page failing to refresh. Neither is an execution outcome, so both
       keep the original clay treatment. */
    expect(rule('.tkerrb {')).toMatch(/color:\s*var\(--clay\)/)
    expect(rule('.tkerrb {')).toContain('color-mix(in oklab, var(--clay) 8%, var(--paper))')
    expect(rule('.tkberr {')).toMatch(/color:\s*var\(--clay\)/)
  })

  it('keeps the destructive stop and the diff deletion count in the warning colour', () => {
    expect(rule('.tkhalt:hover:not(:disabled) {')).toContain('--clay')
    expect(rule('.tkchips .del {')).toContain('--clay')
  })
})
/* The seam end to end: this domain and the real transcript painter in one
   tree. The cases above stand in for the painter, which is the right test for
   what this domain hands it; none of them can see the hand-over itself being
   wrong -- the shape passed, the key, the microtask that lands the paint. */
describe('the context tab with the real transcript painter', () => {
  it('paints a settled record through the conversation renderer', async () => {
    record = {
      dispatch: 'the rendered prompt', steps: [], answer: 'the answer', outputTruncated: false,
      messages: [
        { role: 'user', text: 'the rendered prompt' },
        { role: 'assistant', reasoning_content: 'think', text: 'reading', tool_calls: [{ id: 'c1', name: 'read_file', arguments: '{}' }] },
        { role: 'tool', tool_call_id: 'c1', text: 'ok' },
        { role: 'assistant', text: 'the answer' },
      ],
    }
    transcriptStore._resetForTests()
    setSources({
      tasks: source(),
      workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
      prose: { pathOf: () => null, linkTargetOf: () => null },
      transcript: {
        clean: (x: unknown) => String(x ?? ''), okOf: () => true, spawnList: async () => [],
        stagePaint: realStagePaint,
      } as never,
    })
    const done = task({
      id: 'a', kind: 'dag', status: 'completed',
      nodes: [node({ node_id: 'n1', status: 'completed', started_at: 1000, ended_at: 2000 })],
    })
    render(<TaskPane task={done} full />)
    fireEvent.click(document.querySelectorAll('.daggraph .nd')[0] as Element)
    await act(async () => {})
    const box = document.querySelector('.tkrecord') as HTMLElement
    const bubble = box.querySelector('.msg.me[data-auto]') as HTMLElement
    expect(bubble.textContent).toContain('the rendered prompt')
    expect(bubble.querySelector('.transcript-auto')?.textContent).toBe('gui.deleg.by_dispatch')
    expect(box.querySelector('.tfh .lb')?.textContent).toBe('gui.fold.steps')
    expect(box.querySelector('.tfh .tm')?.textContent).toBe('1s')
    expect(box.querySelector('.answer')?.textContent).toContain('the answer')
  })

  /* A node still going: the fold says so and counts from the node's own start.
     The node carries epoch milliseconds, not the ISO string a spawn record
     holds, so this also pins the unit conversion at the seam. */
  it('clocks a running record from the node\'s own start', async () => {
    record = {
      dispatch: 'the rendered prompt', steps: [], answer: null, outputTruncated: false,
      messages: [
        { role: 'user', text: 'the rendered prompt' },
        { role: 'assistant', reasoning_content: 'think', tool_calls: [{ id: 'c1', name: 'read_file', arguments: '{}' }] },
        { role: 'tool', tool_call_id: 'c1', text: 'ok' },
      ],
    }
    transcriptStore._resetForTests()
    setSources({
      tasks: source(),
      workspace: { shortPath: (p: string) => p, hostPlatform: () => 'mac', canBrowse: false, openPath: () => {} },
      prose: { pathOf: () => null, linkTargetOf: () => null },
      transcript: {
        clean: (x: unknown) => String(x ?? ''), okOf: () => true, spawnList: async () => [],
        stagePaint: realStagePaint,
      } as never,
    })
    const running = task({
      id: 'a', kind: 'dag', status: 'running',
      nodes: [node({ node_id: 'n1', status: 'running', started_at: Date.now() - 5_500 })],
    })
    render(<TaskPane task={running} full />)
    fireEvent.click(document.querySelectorAll('.daggraph .nd')[0] as Element)
    await act(async () => {})
    const box = document.querySelector('.tkrecord') as HTMLElement
    expect(box.querySelector('.tfh .lb')?.textContent).toBe('gui.deleg.st_run')
    expect(box.querySelector('.tfh .tm')?.textContent).toBe('5s')
  })
})
