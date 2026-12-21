// @vitest-environment happy-dom
/* The page's wiring, for the two things import-direction's ratchet pushed
 * onto this seam rather than onto a direct import: the tasks domain's
 * openByNode and its five live-event consumers (state/session/stages.ts used
 * to import features/tasks/store.ts directly for these), and the session
 * pointer's own reload (features/tasks/store.ts's writes are guarded by the
 * session key, so something has to ask again once it changes). The folder
 * menu also has to redraw after a new handshake changes the picker it offers.
 */

import { act } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { fakeGateway, loadPart, looseQuery } from '../../scripts/module-harness.mjs'

import type { TaskRow } from '../features/tasks/types'
import type { Sources } from '../state/sources'

type Install = typeof import('./install')
type Session = typeof import('../lib/session')

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

async function harness(fakes: Record<string, Record<string, unknown>> = {}) {
  const wiring = await loadPart(() => import('./install'), {
    fakes: { 'src/lib/dom': { $: looseQuery() },
      'src/features/extAgents/store': { resumeInstallations: async () => {} }, ...fakes },
  }) as Install
  await fakeGateway(() => Promise.resolve({}))
  return wiring
}

describe('the tasks seam installSources grows', () => {
  it('carries openByNode and the five live consumers as functions', async () => {
    const wiring = await harness()
    const { setSources, sources } = await import('../state/sources')
    setSources({ composer: { slash: [] } } as unknown as Partial<Sources>)

    wiring.installSources()

    const tasks = sources.tasks as Sources['tasks']
    expect(typeof tasks.openByNode).toBe('function')
    expect(typeof tasks.onRunStarted).toBe('function')
    expect(typeof tasks.onNodeUpdated).toBe('function')
    expect(typeof tasks.onRunCompleted).toBe('function')
    expect(typeof tasks.onRunReplanned).toBe('function')
    expect(typeof tasks.onSubagentStatus).toBe('function')
  })

  /* The card's task cell and the delivered row both read this verb off the
     seam, so a page that forgot to put it there would draw two doors that open
     nothing -- and neither renderer test can see the wiring. The task pane's
     context tab reads `stagePaint` the same way: a page that forgot it draws a
     record as an empty box. */
  it('puts the run opener and the record painter on the transcript seam', async () => {
    const wiring = await harness()
    const { setSources, sources } = await import('../state/sources')
    setSources({ composer: { slash: [] } } as unknown as Partial<Sources>)

    wiring.installSources()

    expect(typeof sources.transcript!.openDagRun).toBe('function')
    expect(typeof sources.transcript!.stagePaint).toBe('function')
  })

  it('opens the desk task a spawn node id resolves to, and answers false otherwise', async () => {
    const opened: TaskRow[] = []
    const wiring = await harness({
      'src/features/desk/store': {
        openDeskTask: (r: TaskRow) => opened.push(r),
        openDeskTaskNode: () => {},
      },
    })
    const { setSources, sources } = await import('../state/sources')
    setSources({ composer: { slash: [] } } as unknown as Partial<Sources>)
    const row = { kind: 'spawn', id: 'node-9' } as TaskRow

    wiring.installSources()
    const { set: setTasks } = await import('../features/tasks/store')
    setTasks({
      rows: [row], loaded: true, nodes: {}, tabByPane: {}, nodeVersions: {},
      board: null, lineage: {}, boardLoaded: false, boardUpdating: false, focus: null, moveOn: null,
    })

    const found = sources.tasks!.openByNode!('node-9')
    const missing = sources.tasks!.openByNode!('no-such-node')

    expect(found).toBe(true)
    expect(missing).toBe(false)
    expect(opened).toEqual([row])
  })

  it('opens the task pane at the node ref the waiting row orb names', async () => {
    const opened: TaskRow[] = []
    const nodes: string[] = []
    const wiring = await harness({
      'src/features/desk/store': {
        openDeskTask: () => {},
        openDeskTaskNode: (r: TaskRow, nodeId: string) => { opened.push(r); nodes.push(nodeId) },
      },
    })
    const { setSources, sources } = await import('../state/sources')
    setSources({ composer: { slash: [] } } as unknown as Partial<Sources>)
    const row = { kind: 'dag', id: 'run-1' } as TaskRow

    wiring.installSources()
    const { set: setTasks } = await import('../features/tasks/store')
    setTasks({
      rows: [row], loaded: true, nodes: {}, tabByPane: {}, nodeVersions: {},
      board: null, lineage: {}, boardLoaded: false, boardUpdating: false, focus: null, moveOn: null,
    })

    expect(sources.tasks!.openNode!({ kind: 'dag', rowId: 'run-1', nodeId: 'b' })).toBe(true)
    expect(sources.tasks!.openNode!({ kind: 'dag', rowId: 'missing', nodeId: 'b' })).toBe(false)

    expect(opened).toEqual([row])
    expect(nodes).toEqual(['b'])
  })
})

describe('attachment destination context', () => {
  it.each(['upload', 'template'])('passes the current draft or session directory on each %s', async (kind) => {
    let session: string | null = null
    let workdir: string | null = '/projects/pinned'
    const wiring = await harness({
      'src/lib/session': { current: () => session, onChange: () => {} },
      'src/state/workdir': { staged: () => workdir },
    })
    const { setSources, sources } = await import('../state/sources')
    setSources({ composer: { slash: [] } } as unknown as Partial<Sources>)
    wiring.installSources()
    const calls: Array<{ method: string; params: unknown }> = []
    await fakeGateway(async (method: string, params: unknown) => {
      calls.push({ method, params })
      return { path: 'uploads/amber.pptx', abs_path: '/home/uploads/amber.pptx', size: 1 }
    })
    const attach = () => kind === 'upload'
      ? sources.composer!.upload!({ name: 'amber.pptx', content_b64: 'eA==' })
      : sources.composer!.templates!.pick('amber')

    await attach()
    workdir = null
    await attach()
    session = 'tui:created'
    workdir = '/projects/stale-draft'
    await attach()

    const method = kind === 'upload' ? 'fs.upload' : 'deck.templates.pick'
    const payload = kind === 'upload' ? { name: 'amber.pptx', content_b64: 'eA==' } : { name: 'amber' }
    expect(calls).toEqual([
      { method, params: { ...payload, session: 'tui:', workdir: '/projects/pinned' } },
      { method, params: { ...payload, session: 'tui:' } },
      { method, params: { ...payload, session: 'tui:created' } },
    ])
  })
})

describe('the session-pointer reload (installActions)', () => {
  it('asks the seam for the conversation arrived at, not only when nothing has loaded yet', async () => {
    const wiring = await harness()
    const { setSources } = await import('../state/sources')
    const asked: Array<string | null> = []
    setSources({
      composer: { slash: [] },
      tasks: {
        list: async (key: string) => { asked.push(key); return [] },
        one: async () => null,
        stop: async () => false,
        node: async () => ({ dispatch: null, steps: [], answer: null, outputTruncated: false }),
        roster: async () => [],
      },
    } as unknown as Partial<Sources>)

    wiring.installActions()
    const { setCurrent, _resetForTests } = await import('../lib/session') as Session
    setCurrent('s1')
    /* refresh() awaits src.list before patching; give its promise a turn. */
    await Promise.resolve()
    await Promise.resolve()

    expect(asked).toContain('s1')
    _resetForTests()
  })

  /* The composer's waiting row reads a count and a list of orbs, not the
     tasks store: this is the edge that keeps the two domain graphs apart, so
     it has to carry both a run that starts and the reset that empties the
     rows on a switch. */
  it('pushes the running delegated count and its orbs into the composer, and clears both on a reset', async () => {
    const wiring = await harness()
    const { setSources } = await import('../state/sources')
    setSources({ composer: { slash: [] } } as unknown as Partial<Sources>)

    wiring.installPushes()
    const tasks = await import('../features/tasks/store')
    const composer = await import('../features/composer/store')
    const running = {
      kind: 'spawn', id: 'a', status: 'running', agent: 'Codex',
      nodes: [{ node_id: 'n', agent: 'Codex', status: 'running', started_at: 1, depends_on: [], files: [] }],
    } as unknown as TaskRow

    act(() => tasks.set({ ...tasks.get(), rows: [running], loaded: true }))
    expect(composer.get().subagentRuns).toBe(1)
    expect(composer.get().subagentOrbs.map((o) => o.key)).toEqual(['a'])

    act(() => tasks.reset())
    expect(composer.get().subagentRuns).toBe(0)
    expect(composer.get().subagentOrbs).toEqual([])
  })

  /* The roster is read by the subagents page, which may never have opened:
     the tail row asks for it once orbs need a mark, and repaints when it lands. */
  it('repaints marks when the roster lands', async () => {
    const wiring = await harness()
    const { setSources } = await import('../state/sources')
    const roster = vi.fn(() => Promise.resolve([{ name: 'Codex', preset: 'codex' }]))
    setSources({ composer: { slash: [] }, subagents: { roster } } as unknown as Partial<Sources>)

    wiring.installPushes()
    const tasks = await import('../features/tasks/store')
    const composer = await import('../features/composer/store')
    const running = {
      kind: 'spawn', id: 'a', status: 'running', agent: 'Codex',
      nodes: [{ node_id: 'n', agent: 'Codex', status: 'running', started_at: 1, depends_on: [], files: [] }],
    } as unknown as TaskRow

    act(() => tasks.set({ ...tasks.get(), rows: [running], loaded: true }))
    expect(composer.get().subagentOrbs[0]?.preset).toBe(null)
    expect(roster).toHaveBeenCalledTimes(1)

    await vi.waitFor(() => expect(composer.get().subagentOrbs[0]?.preset).toBe('codex'))
    expect(roster).toHaveBeenCalledTimes(1)
  })
})

/* A gateway that comes back is a gateway whose process said nothing about the
   runs it lost while it was down: the rows the client kept are the ones it
   last heard, and the store is not reset unless the reconnect happens to
   re-open the conversation with a different id. So the three reads the tasks
   surfaces draw from are asked again here. */
describe('the task lists after a reconnect (installActions)', () => {
  it('re-reads the rows, the open conversation board and the rail badge', async () => {
    let reconnect = (): void => { throw new Error('reconnect callback was not installed') }
    const resumeInstallations = vi.fn(async () => {})
    const wiring = await harness({
      'src/app/connection': { onReconnect: (fn: () => void) => { reconnect = fn } },
      'src/features/extAgents/store': { resumeInstallations },
      'src/features/installed/source': { loadExt: async () => {} },
      'src/features/importSync/store': { refresh: async () => {} },
      'src/state/session/registry': { reconnect: async () => {}, switchToDraft: () => {} },
    })
    const asked: string[] = []
    const { setSources } = await import('../state/sources')
    const { setCurrent, _resetForTests } = await import('../lib/session') as Session
    setCurrent('s1')
    setSources({
      extAgents: {} as Sources['extAgents'],
      composer: {
        slash: [], meter: () => '', slashName: () => '', slashHelp: () => '', send: () => {}, stop: () => {},
      },
      tasks: {
        list: async () => { asked.push('tasks.list'); return [] },
        board: async () => {
          asked.push('tasks.board')
          return { board: { version: 1, groups: [], unassigned: [] }, lineage: {} }
        },
        boards: async () => {
          asked.push('tasks.boards')
          return { cards: [], completed_count: 0, needs_you_count: 0 }
        },
        one: async () => null,
        stop: async () => false,
        node: async () => ({ dispatch: null, steps: [], answer: null, outputTruncated: false }),
        roster: async () => [],
      },
    } as unknown as Partial<Sources>)
    try {
      wiring.installActions()
      await act(async () => {
        reconnect()
        /* afterReconnect awaits the handshake and the session reload before
           the tasks reads: a turn of the microtask queue each. */
        for (let i = 0; i < 20; i += 1) await Promise.resolve()
      })

      expect(resumeInstallations).toHaveBeenCalledTimes(1)
      expect(asked).toContain('tasks.list')
      expect(asked).toContain('tasks.board')
      expect(asked).toContain('tasks.boards')
    } finally {
      _resetForTests()
    }
  })
})

describe('the working-directory menu after reconnect', () => {
  it.each([false, true])('updates an open menu when the next gateway has a dialog: %s', async (hasDialog) => {
    let reconnect = (): void => { throw new Error('reconnect callback was not installed') }
    const wiring = await harness({
      'src/app/connection': { onReconnect: (fn: () => void) => { reconnect = fn } },
      'src/features/installed/source': { loadExt: async () => {} },
      'src/features/importSync/store': { refresh: async () => {} },
    })
    const { setSources } = await import('../state/sources')
    const { workspaceSource } = await import('../features/workspace/source')
    const { absorb } = await import('../rpc/capabilities')
    const { FixtureTransport } = await import('../rpc/fixtureTransport')
    const { setGateway } = await import('../rpc/gateway')
    const { setTranslator, resetTranslator } = await import('../i18n/t')
    const { mountPageRoot } = await import('../test/pageRoot')
    const wd = await import('../state/workdir')
    const poll = await import('../features/trajectory/poll')
    const tasks = await import('../features/tasks/store')
    tasks.set({ ...tasks.get(), loaded: true })
    let answerHello = (): void => { throw new Error('handshake was not requested') }
    const transport = new FixtureTransport({
      'system.hello': () => new Promise((resolve) => {
        answerHello = () => resolve({
          server_version: '0.1.0', server_capabilities: hasDialog ? ['folder-dialog-v1'] : [],
          session: { default_channel: 'tui', default_session_key: 'tui:default' },
        })
      }),
      'fs.dirs': { path: '/home/me', parent: '/home', home: '/home/me', ok: true, entries: [] },
      'fs.pick_dir': { path: '/w/chosen', ok: true },
    })
    setGateway(transport)
    setSources({
      composer: { slash: [], meter: () => '', slashName: () => '', slashHelp: () => '', send: () => {}, stop: () => {} },
      workspace: { ...workspaceSource, hostIsLocal: () => true },
      rail: { snapshot: () => ({ rows: [], cur: null, busy: false }), replace: () => {}, open: () => {} },
    })
    setTranslator((key) => key)
    absorb(hasDialog ? [] : ['folder-dialog-v1'])
    let unmount = (): void => {}
    act(() => { unmount = mountPageRoot() })
    try {
      act(() => wiring.installActions())
      act(() => { wd.pick('/w/staged'); wd.open() })
      const before = wd.get()
      const button = (): HTMLButtonElement => document.querySelector('#wdPop .chrome-wd-open')!
      const oldLabel = hasDialog ? 'gui.wd.open_remote' : 'gui.wd.open'
      expect(button().textContent).toBe(oldLabel)

      act(() => reconnect())
      expect(button().textContent).toBe(oldLabel)
      await act(async () => { answerHello(); await Promise.resolve(); await Promise.resolve() })

      expect(button().textContent).toBe(hasDialog ? 'gui.wd.open' : 'gui.wd.open_remote')
      expect(wd.get()).toEqual(before)
      expect(wd.staged()).toBe('/w/staged')
      await act(async () => { button().click(); await Promise.resolve(); await Promise.resolve() })
      expect(transport.calls.filter(({ method }) => method.startsWith('fs.'))).toEqual([
        { method: hasDialog ? 'fs.pick_dir' : 'fs.dirs', params: {} },
      ])
      expect(hasDialog ? wd.staged() : wd.get().listing?.path).toBe(hasDialog ? '/w/chosen' : '/home/me')
    } finally {
      act(() => unmount())
      poll._resetForTests()
      wd._resetForTests()
      setGateway(null)
      resetTranslator()
      document.body.innerHTML = ''
    }
  })
})

/* The wizard's data-sync step and the rail's own click are one verb, so the
   store is following the run either way -- which is what decides whether its
   finished row is drawn (features/importSync/store.ts's `stale`). */
describe('the wizard asks for its import through the rail row (installSources)', () => {
  it('routes startImport to the store, so the run is one this page follows', async () => {
    const wiring = await harness()
    const { ds, setSources } = await import('../state/sources')
    const store = await import('../features/importSync/store')
    const runs: Array<[string[], string]> = []
    setSources({ composer: { slash: [] } } as unknown as Partial<Sources>)

    wiring.installSources()
    setSources({
      importSync: {
        /* Settled with no request on file, so the row is drawn for one reason
           only: this page followed the run. A resumable one would draw on its
           own click and prove nothing. */
        status: async () => ({
          running: false, total: 1, submitted: 1, failed: 0, by_platform: {},
          phase: null, phases: null, tier: null, platforms: [],
        }),
        run: async (platforms: string[], tier: string) => {
          runs.push([platforms, tier])
          return { started: true, total: 1, detail: '' }
        },
        stop: async () => ({ stopped: true }),
      },
    } as unknown as Partial<Sources>)

    await ds('onboard').startImport(['hermes'], 'memory_files')

    expect(runs).toEqual([[['hermes'], 'memory_files']])
    expect(store.view(store.get()).kind).toBe('done')
    store._resetForTests()
  })
})

/* The trajectory pane follows the list through the installer's wiring and
   nothing else: a page that forgot the line would open a pane that never
   changed entry. Driven through `installActions` on purpose, with no call
   into the pane's own install. */
describe('the trajectory pane follows the list (installActions)', () => {
  it('opens on a selection, resets on the next, clears on a session switch, and goes stale on a revision', async () => {
    const wiring = await harness()
    const { setSources } = await import('../state/sources')
    const { absorb } = await import('../rpc/capabilities')
    const { unpitch, _resetFreshForTests } = await import('../state/session/conversation')
    const list = await import('../features/trajectory/store')
    const pane = await import('../features/trajectory/detailStore')
    const entry = (id: string, revision: number) => ({
      entry_id: id, revision, kind: 'tool.output', span_name: 'tool.call', slot: 'tool.output', trace_id: 't', span_id: id,
      parent_span_id: null, turn_span_id: 'turn', turn_number: 1, turn_start: false, origin: 'main' as const, sort_key: [id],
      event_time: '2026-01-01T00:00:00Z', preview: null, operation_status: 'ok' as const, status_evidence: [], failure_entry: false,
      integrity: [], operation_start: null, operation_end: null, duration_ms: null, charged_ms: null,
      timing_basis: 'span_full' as const, duration_owner: null, meta: {},
    })
    const ready = {
      phase: 'ready' as const, scanned_bytes: 0, total_bytes: 0, head_truncated: 0, recovering_traces: 0, unresolved_traces: 0,
      unresolved_dropped: 0, oversized_lines_dropped: 0, preview_pending: 0, failure: null,
    }
    setSources({
      composer: { slash: [] },
      tasks: { list: async () => [], one: async () => null, stop: async () => false, node: async () => ({ dispatch: null, steps: [], answer: null, outputTruncated: false }), roster: async () => [] },
      trajectory: {
        state: async () => ({ enabled: true, policy_revision: 1, recording_enabled: true }),
        list: async () => ({ epoch: 'e1', snapshot_revision: 1, entries: [entry('a', 1), entry('b', 1)], next_cursor: null, index_state: ready, complete: true }),
        changes: async () => { throw new Error('not scripted') },
        detail: async () => { throw new Error('not scripted') },
        block: async () => { throw new Error('not scripted') },
      },
    } as unknown as Partial<Sources>)
    list._resetForTests()
    pane._resetForTests()
    _resetFreshForTests()
    document.body.innerHTML = '<div class="chat"></div>'
    absorb(['trajectory-v1'])

    wiring.installActions()
    const { setCurrent, _resetForTests } = await import('../lib/session') as Session
    unpitch()
    setCurrent('gui:a')
    await list.refreshState()
    list.setView('trajectory')
    await list.load()

    list.select('a', { source: 'click' })
    expect(pane.get().open).toBe(true)
    pane.set({ ...pane.get(), current: { sessionKey: 'gui:a', epoch: 'e1', entryId: 'a', revision: 1 } })
    list.select('b', { source: 'keyboard' })
    expect(pane.get().open).toBe(true)
    expect(pane.get().current).toBeNull()
    pane.set({ ...pane.get(), current: { sessionKey: 'gui:a', epoch: 'e1', entryId: 'b', revision: 1 } })
    list.applyChanges({ epoch: 'e1', from_revision: 1, to_revision: 2, upserts: [entry('b', 2)], removed: [], has_more: false, reset_required: false, index_state: ready })
    expect(pane.get().stale).toBe(true)
    setCurrent('gui:b')
    expect(pane.get().open).toBe(false)
    expect(pane.get().current).toBeNull()
    _resetForTests()
    list._resetForTests()
    pane._resetForTests()
  })
})

describe('the task board badge reads once its seam is on (installPushes)', () => {
  it('asks for the count after the sources install, though the rail asked first and found none', async () => {
    vi.useFakeTimers()
    try {
      const wiring = await loadPart(() => import('./install'), {
        fakes: {
          'src/lib/dom': { $: looseQuery() },
          'src/lib/session': { current: () => 's1' },
          'src/state/session/runtime': { mediaOf: () => ({}) },
          'src/features/transcript/mount': { agentStage: () => {} },
          'src/features/subagents/store': { directEvent: () => {} },
        },
      }) as Install
      const asked: string[] = []
      await fakeGateway((method: string) => {
        asked.push(method)
        return Promise.resolve(method === 'tasks.boards' ? { cards: [], completed_count: 0, needs_you_count: 2 } : {})
      })
      const boards = await import('../features/tasks/boards')
      const { setSources } = await import('../state/sources')

      boards.startBadge()
      expect(asked).not.toContain('tasks.boards')

      setSources({ composer: { slash: [] }, rail: {}, transcript: {} } as unknown as Partial<Sources>)
      wiring.installSources()
      wiring.installPushes()
      await act(async () => {})

      expect(asked.filter((m) => m === 'tasks.boards')).toHaveLength(1)
      expect(boards.get().needsYouCount).toBe(2)
      boards._resetForTests()
    } finally {
      vi.useRealTimers()
    }
  })
})
