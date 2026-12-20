// @vitest-environment happy-dom
/* The registry's session switch: what a round trip is allowed to paint once
 * the reader has moved on, and when the new-task screen comes down.
 *
 * Driven through the real switch rather than through assertions about its
 * source, because the defect this pins is a matter of ordering between two
 * in-flight opens -- nothing about the text of either function says which of
 * them wins.
 */

import { afterEach, describe, expect, it, vi } from 'vitest'

import { fakeGateway, loadPart } from '../../../scripts/module-harness.mjs'
/* The real reducer, so a case can say "busy and stoppable" rather than naming
   the event that happens to produce it today. */
import { reduce } from '../../features/composer/turn'

import type { TurnEvent, TurnSnapshot } from '../../features/composer/turn'
import type { SessRow } from '../../features/rail/types'

type Registry = typeof import('./registry')
type Wiring = typeof import('../../app/install')

interface Row { id: string; title?: string; status?: string | null }
interface Staged { model: unknown; tier: string | null; perm: string | null }

interface Listed { id: string; title?: string; message_count?: number; running?: boolean }

async function harness(
  { rows, deferSubscribe, subscribeRunning, realResidency, listed, modelOptions }: {
    rows?: Row[]; deferSubscribe?: boolean; subscribeRunning?: boolean
    realResidency?: boolean; listed?: () => Listed[]
    modelOptions?: (key: string) => Promise<unknown>
  } = {},
) {
  const calls: unknown[][] = []
  /* What the context store was told, kept in the fake's own numbers so a case
     can ask what percentage the ring and the popover would read off it. */
  const ring = { used: 0, max: 0 }
  /* The queue snapshot the island's stores hold, so a case can move it across
     a switch the way the page does. */
  const queueNow: Array<{ text: string; moveOn?: string }> = []
  /* The engine coming free after a reload, which the reconnect asks about. */
  const drainSpy = vi.fn()
  const IDLE: TurnSnapshot = { phase: 'idle', cancellable: false, resume: null }
  /* Where the island's turn machine has been driven to, read off the traffic
     the switch put through it rather than off the machine itself: the fake
     below is what stands in for it here, and the switch asks it whether the
     turn is still busy. A restore replaces the state outright, which is how a
     conversation coming back off a park gets its phase again -- so it has to
     count here too, or a test cannot tell an idle machine from one holding a
     turn it was handed back. */
  const machine = (): TurnSnapshot => calls
    .filter((c) => c[0] === 'turnDispatch' || c[0] === 'turnRestore')
    .reduce(
      (state, c) => (c[0] === 'turnRestore' ? c[1] as TurnSnapshot : reduce(state, c[1] as TurnEvent)),
      IDLE,
    )
  document.body.innerHTML = '<h1 id="title"></h1><div id="stage"></div><div id="flash"></div>'
  const boxes: Record<string, HTMLElement | null | undefined> = {}
  for (const id of ['#title', '#stage', '#flash']) boxes[id] = document.getElementById(id.slice(1))
  /* The top-bar editor stands IN PLACE OF h1#title, so while it is open that id
     resolves to nothing; committing puts the heading back and writes the typed
     name onto the row the editor captured when it opened. */
  const editor = { commit: () => {} }
  /* The live row's clock anchor, which is composer island state: the switch
     writes it and nothing here paints, so it is recorded rather than drawn. */
  const anchor = { ms: 0 }
  const spare = new Map<string, HTMLElement>()
  const $ = (selector: string): HTMLElement | null => {
    if (selector in boxes || selector === '#title') return boxes[selector] || null
    /* Everything install() wires that this file is not about. */
    if (!spare.has(selector)) spare.set(selector, document.createElement('div'))
    return spare.get(selector) as HTMLElement
  }
  let current: string | null = null
  const state: { fresh: string | null } = { fresh: '1' }
  const pending: Array<{ id: string; res: (v: unknown) => void; rej: (e: unknown) => void }> = []
  const subs: Array<{ id: string; res: () => void }> = []
  /* The seam the registry reaches its own switch through: sessionOpen is
     sources.rail.open, which the boot installs as the switch. Bound
     through this holder rather than stubbed, so the reconnect drives the real
     function. */
  const api: { switchTo?: Registry['switchTo'] } = {}
  /* The registry is imported first and the module that wires it after, which
     is the order that keeps one module graph: the fakes are installed around
     the modules the first import reaches, and one it did not is loaded
     afterwards without them. */
  await loadPart(async () => { await import('./registry'); return import('../../app/install') }, {
    fakes: {
      'src/state/page': { show: () => {} },
      /* Only the grid write is stood in for: the pane's reset runs for real,
         because the key it forwards to the registered resets is what this file
         checks -- a stand-in swallowed it. */
      'src/state/ws': { setOpen: () => {} },
      'src/state/session/conversation': {
        pitch: () => { state.fresh = '1'; calls.push(['pitch']) },
        unpitch: () => { state.fresh = null; calls.push(['unpitch']) },
        readOnly: (on: boolean) => calls.push(['readOnly', on]),
        noteRow: (label: string, _detail: string, opts?: { quiet?: boolean }) => calls.push(['noteRow', label, !!opts?.quiet]),
      },
      'src/features/rail/store': {
        markNew: () => {},
        draw: () => calls.push(['sessionDraw']),
        /* What the heading held when the editor was ended, so the order is
           assertable: ending it has to come before anything reads or writes
           h1#title, and while one is open that id resolves to nothing. */
        endRename: () => {
          calls.push(['endRename', boxes['#title'] ? boxes['#title']!.textContent : null])
          editor.commit()
        },
      },
      'src/state/session/rows': {
        sess: (id: string) => (rows || []).find((r) => r.id === id),
        open: (s: Row) => api.switchTo!(s as SessRow),
        /* In place, so a case that drives a list answer reads the rows it
           produced back through the same array `sess` and `rows` answer from. */
        replace: (next: Row[]) => { if (rows) rows.splice(0, rows.length, ...next) },
        rows: () => rows || [],
      },
      'src/features/composer/mount': {
        drawMeter: () => {},
        goPaint: () => calls.push(['goPaint']),
        loadDraft: (id: string) => calls.push(['loadDraft', id]),
        parkDraft: () => {},
        queueClear: () => { queueNow.length = 0 },
        queueRestore: (next: Array<{ text: string; moveOn?: string }>) => {
          queueNow.length = 0
          queueNow.push(...next)
          calls.push(['queueRestore', next])
        },
        queueSnapshot: () => [...queueNow],
        queueShift: () => undefined,
        liveAnchor: () => anchor.ms,
        setLiveAnchor: (ms: number) => { anchor.ms = ms; calls.push(['setLiveAnchor', ms]) },
        turn: {
          dispatch: (event: TurnEvent) => calls.push(['turnDispatch', event]),
          busy: () => machine().phase !== 'idle', snapshot: () => machine(),
          restore: (phase: TurnSnapshot) => calls.push(['turnRestore', phase]),
          reduce: (phase: unknown) => phase,
        },
      },
      'src/i18n/t': { t: (key: string) => key },
      'src/lib/dom': { $ },
      'src/lib/session': { current: () => current, setCurrent: (id: string | null) => { current = id; calls.push(['sessionSet', id]) } },
      'src/features/rail/title': { plainTitle: (s: unknown) => String(s) },
      'src/state/toast': { show: (text: string) => calls.push(['toast', text]) },
      'src/state/ctxWindow': {
        set: (used: number, max?: number) => {
          calls.push(['setCtx', used])
          ring.used = used
          if (typeof max === 'number' && max > 0) ring.max = max
        },
        clear: () => {
          calls.push(['clearCtx'])
          ring.used = 0
          ring.max = 0
        },
      },
      'src/state/banner': { draw: () => {} },
      'src/state/tier': { load: (sid?: string | null, gen?: number) => calls.push(['loadTier', sid, gen]) },
      'src/state/effort': { load: (sid?: string | null, gen?: number) => calls.push(['loadEffort', sid, gen]) },
      'src/state/perm': { setFromConfig: () => {} },
      'src/features/workspace/record': { wsOnHistory: () => {} },
      'src/features/transcript/source': {
        renderHistory: (messages: Array<{ text: string }>) => {
          state.fresh = null
          calls.push(['renderHistory', messages[0], messages])
        },
      },
      /* The real one where a case is about what leaving does to the runtime:
         the stubs below record that the switch called them and nothing else,
         which is exactly the half of the switch a re-open has to survive. */
      ...(realResidency ? {} : {
        'src/state/session/residency': {
          park: () => calls.push(['parkTurn']),
          resume: () => calls.push(['restoreTurn']),
        },
      }),
      'src/features/workspace/source': { wsSetRoot: (root: string) => calls.push(['wsSetRoot', root]) },
      /* The picker's own store: what a reopened conversation hands it is the
         whole of what is under test here. */
      'src/state/mentions': {
        adopt: (ids: readonly string[]) => calls.push(['adoptBases', [...ids].join(',')]),
        clearStaged: () => calls.push(['clearStagedBases', '']),
        staged: () => [],
      },
      /* The streaming buffer the turn state resets through. */
      'src/features/transcript/mount': {
        nudge: () => {},
        stopStream: () => {},
        killStatus: () => {},
        status: (text: string) => calls.push(['showStatus', text]),
      },
      'src/features/workspace/store': { loadDeliveries: (id: string) => calls.push(['loadDeliveries', id]) },
      'src/state/session/resume': {
        resume: (id: string) => calls.push(['viewResume', id]),
        refreshDag: (id: string) => calls.push(['viewRefreshDag', id]),
      },
      /* Only the engine-free question is stood in for here: what `drain` does
         is the runtime's own, and the reconnect's trigger is what this file
         can see. */
      'src/state/session/runtime': { drain: drainSpy },
    },
  })
  const registry = (await import('./registry')) as Registry
  api.switchTo = registry.switchTo
  /* What the pane's reset hands a domain registered through it: the key of the
     conversation being opened, which is how a domain tells a same-conversation
     reopen from a real switch. The same module the registry reached, so the
     registration lands in the reset the switch spends. */
  const resetKeys: Array<string | null | undefined> = []
  const ws = await import('../ws')
  ws.onReset('registry-probe', (key) => { resetKeys.push(key) })
  const { absorb } = await import('../../rpc/capabilities')
  absorb(['model.options.selection_only'])
  await fakeGateway((method: string, params: Record<string, string> = {}) => {
    calls.push(['rpc', method, params || {}])
    if (method === 'model.options' && modelOptions && 'include_providers' in params) {
      return modelOptions(params.session_id!)
    }
    if (method === 'session.resume') {
      return new Promise((res, rej) => pending.push({ id: params.session_id!, res, rej }))
    }
    if (method === 'session.list') return Promise.resolve({ sessions: listed ? listed() : [] })
    if (method === 'turn.subscribe') {
      const answer = { subscription_id: `sub:${params.session_key}`, running: !!subscribeRunning }
      if (!deferSubscribe) return Promise.resolve(answer)
      return new Promise((res) => subs.push({ id: params.session_key!, res: () => res(answer) }))
    }
    /* The model and permission refreshes a switch starts are the real ones
       here, and an empty envelope is a valid answer to both. */
    return Promise.resolve({})
  })
  const wiring = (await import('../../app/install')) as Wiring
  const { setSources } = await import('../sources')
  setSources({ composer: { slash: [] }, rail: {}, transcript: {} } as never)
  const { staging } = await import('./staging')
  const connection = await import('../../app/connection')
  wiring.installActions()
  /* The four page-level names the switch used to keep, as the conversations
     that keep them now: the subscription whose frames paint the stage is the
     one on the conversation being shown, the two books are that same field
     read either way round, and the staged picks belong to the draft. */
  const sub = (key: string | null) => registry.get(key)?.subscriptionId ?? null
  const env = {
    live: {
      get subId() { return sub(current) },
      set subId(id: string | null) { registry.record(current, id) },
    },
    subBySession: new Proxy({} as Record<string, string>, {
      get: (_t, key: string) => sub(key),
      set: (_t, key: string, id: string) => { registry.record(key, id); return true },
    }),
    subSession: new Proxy({} as Record<string, string>, {
      get: (_t, id: string) => registry.bySubscription(id),
    }),
    parkedTurns: { set: (key: string, _pk: unknown) => { registry.ensure(key).events = [] } },
    get staged() { return staging() as Staged },
    sessionCurrent: () => current,
    sessionSet: (id: string | null) => { current = id; calls.push(['sessionSet', id]) },
    sess: (id: string) => (rows || []).find((r) => r.id === id),
  }
  const asked = (method: string) => calls.filter((c) => c[0] === 'rpc' && c[1] === method).map((c) => c[2])
  return {
    turnState: machine,
    liveAnchor: () => anchor.ms,
    startedAt: (key: string) => registry.get(key)?.startedAt,
    subscribe: registry.subscribe,
    refreshList: registry.refreshList,
    startDraft: registry.switchToDraft,
    openLiveSession: (row: Row) => registry.switchTo(row as SessRow),
    reopen: (row: Row) => registry.replay(row as SessRow),
    /* The handler app/connection.ts runs once the transport says the socket
       is back. Registered by installActions(), one registrar today. */
    onReconnect: [...(connection.reconnectHandlers as Set<() => Promise<void>>)][0]!,
    calls,
    env,
    state,
    asked,
    drainSpy,
    resetKeys: () => [...resetKeys],
    queue: () => [...queueNow],
    setQueue: (next: Array<{ text: string; moveOn?: string }>) => {
      queueNow.length = 0
      queueNow.push(...next)
    },
    /** The percentage the ring and the popover read, clamped as the store does. */
    ringPct: () => (ring.max > 0 ? Math.min(100, Math.max(0, Math.round((100 * ring.used) / ring.max))) : 0),
    title: () => (boxes['#title'] ? boxes['#title']!.textContent : null),
    openEditor: (typed: string) => {
      const heading = boxes['#title']
      const captured = (rows || []).find((r) => r.id === current)
      delete boxes['#title']
      editor.commit = () => {
        boxes['#title'] = heading
        if (captured) captured.title = typed
        editor.commit = () => {}
      }
    },
    settle: (id: string, payload?: unknown) => {
      const found = pending.find((p) => p.id === id)
      if (!found) throw new Error(`no session.resume is in flight for ${id}`)
      pending.splice(pending.indexOf(found), 1)
      found.res(payload || { session_id: id, messages: [{ text: id }], info: {} })
      return new Promise((r) => setTimeout(r, 0))
    },
    fail: (id: string, error?: Error) => {
      const found = pending.find((p) => p.id === id)
      if (!found) throw new Error(`no session.resume is in flight for ${id}`)
      pending.splice(pending.indexOf(found), 1)
      found.rej(error || new Error('gone'))
      return new Promise((r) => setTimeout(r, 0))
    },
    settleSub: (id: string) => {
      const found = subs.find((p) => p.id === id)
      if (!found) throw new Error(`no turn.subscribe is in flight for ${id}`)
      subs.splice(subs.indexOf(found), 1)
      found.res()
      return new Promise((r) => setTimeout(r, 0))
    },
    inFlight: () => pending.map((p) => p.id),
    /* What a rail click does: the row moves the session pointer and THEN asks
       for the conversation (features/rail/RailPage.tsx). Every switch a reader
       makes has this shape, and the pointer moving first is what lets a late
       answer tell that it is no longer the page. */
    click: (row: Row) => { env.sessionSet(row.id); return registry.switchTo(row as SessRow) },
  }
}

const painted = (calls: unknown[][]) =>
  calls.filter((c) => c[0] === 'renderHistory').map((c) => (c[1] as { text: string } | undefined)?.text)

/** Each transcript the switch painted, whole: what a re-open read back off disk. */
const bundles = (calls: unknown[][]) =>
  calls.filter((c) => c[0] === 'renderHistory')
    .map((c) => (c[2] as Array<{ text: string }>).map((m) => m.text))

afterEach(() => { vi.useRealTimers() })

describe('the live session switch', () => {
  it('keeps the visible chip with each streaming conversation during rapid rail clicks', async () => {
    const reads: string[] = []
    const h = await harness({
      realResidency: true, subscribeRunning: true,
      modelOptions: async key => {
        reads.push(key)
        return { model: 'vendor/model-' + key, provider: 'vendor', providers: [] }
      },
    })
    const { createElement } = await import('react')
    const { createRoot } = await import('react-dom/client')
    const { flushSync } = await import('react-dom')
    const { ModelChip } = await import('../../chrome/ModelChip')
    const root = createRoot(document.body.appendChild(document.createElement('div')))
    flushSync(() => root.render(createElement(ModelChip)))
    const label = () => document.getElementById('modelName')!.textContent
    const chip = document.getElementById('modelChip') as HTMLButtonElement
    try {
      for (const id of ['a', 'b']) {
        const opening = h.click({ id })
        await h.settle(id, { info: { running: true } })
        await opening
        expect(label()).toBe('model-' + id)
      }
      for (let i = 0; i < 40; i += 1) {
        const id = i % 2 ? 'b' : 'a'
        let opening!: Promise<void>
        flushSync(() => { opening = h.click({ id }) })
        expect(label()).toBe('model-' + id)
        expect(chip.closest('[data-tip]')?.getAttribute('data-tip')).toBe('vendor/model-' + id)
        expect(chip.disabled).toBe(false)
        await opening
        expect(h.turnState().phase).toBe('streaming')
      }
      expect(reads).toEqual(['a', 'b'])
      expect(h.asked('config.set')).toEqual([])
      const { reset, state } = await import('./runtime')
      reset(state())
      expect(reads).toEqual(['a', 'b', 'b'])
    } finally {
      root.unmount()
    }
  })

  it('reads a fresh model on a rapid return between two streaming sessions', async () => {
    const reads: Array<{ key: string; resolve: (v: unknown) => void }> = []
    const h = await harness({
      realResidency: true, subscribeRunning: true,
      modelOptions: key => new Promise(resolve => reads.push({ key, resolve })),
    })
    const model = await import('../../features/model/store')
    const a = h.click({ id: 'a' })
    await h.settle('a', { info: { running: true } })
    await a
    const b = h.click({ id: 'b' })
    await h.settle('b', { info: { running: true } })
    await b
    reads[1]!.resolve({ model: 'model-b', provider: 'p-b' })
    await vi.waitFor(() => expect(model.current()).toBe('model-b'))
    await h.click({ id: 'a' })
    expect(h.turnState().phase).toBe('streaming')
    expect(reads.map(r => r.key)).toEqual(['a', 'b', 'a'])
    expect(model.current()).toBe('')
    expect(model.currentProvider()).toBe('')
    reads[2]!.resolve({ model: 'model-a', provider: 'p-a' })
    await vi.waitFor(() => expect(model.current()).toBe('model-a'))
    reads[0]!.resolve({ model: 'stale', provider: 'p-old' })
    await new Promise(resolve => setTimeout(resolve, 0))
    expect([model.current(), model.currentProvider()]).toEqual(['model-a', 'p-a'])
    expect(h.asked('config.set')).toEqual([])
  })

  it('paints one conversation when one is opened', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')

    expect(painted(h.calls)).toEqual(['a'])
    expect(h.env.sessionCurrent()).toBe('a')
    expect(h.title()).toBe('Alpha')
    expect(h.env.live.subId).toBe('sub:a')
    expect(h.calls).toContainEqual(['viewResume', 'a'])
  })

  /* The key the switch hands the pane's reset reaches every domain registered
     through it, and it is the whole of how the tasks panel tells a
     same-conversation reopen from a real switch. Dropping `s.id` at the call
     site left that reopen deadlocked -- and the harness mocked the call away,
     so it could not notice. */
  it('hands the registered resets the conversation being opened', async () => {
    const h = await harness({ rows: [{ id: 'a' }, { id: 'b' }] })

    h.openLiveSession({ id: 'b', title: 'Bravo' })

    expect(h.resetKeys()).toEqual(['b'])
    await h.settle('b')
  })

  it('takes up the bases a reopened conversation was pointed at', async () => {
    /* Without this the picker draws a conversation with bases attached as
       attached to none, and the reader's next tick writes that emptiness
       back -- a selection lost by opening it. */
    const h = await harness()
    h.click({ id: 'a', title: 'A' })
    await h.settle('a', { session_id: 'a', messages: [], info: { knowledge_bases: ['kb-b', 'kb-a'] } })

    expect(h.calls).toContainEqual(['adoptBases', 'kb-b,kb-a'])
  })

  it('takes up nothing for a conversation pointed at nothing', async () => {
    const h = await harness()
    h.click({ id: 'a', title: 'A' })
    await h.settle('a', { session_id: 'a', messages: [], info: {} })

    /* Said as emptiness rather than left unsaid: a conversation pointed at
       nothing has to clear what the last one was pointed at. */
    expect(h.calls).toContainEqual(['adoptBases', ''])
  })

  it('puts the stop button back on a conversation whose turn is still running', async () => {
    /* Both answers agree the turn is running: the resume arms the machine and
       the subscription that confirms it will carry the rest of the turn. */
    const h = await harness({ rows: [{ id: 'a' }], subscribeRunning: true })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a', { session_id: 'a', messages: [{ text: 'a' }], info: { running: true } })

    /* Everything a live turn owes the reader hangs off this: the stop button,
       a send that queues instead of being refused, and the deltas still to
       come opening a step of their own. */
    expect(h.turnState()).toMatchObject({ phase: 'streaming', cancellable: true })
    expect(h.calls).toContainEqual(['goPaint'])
    expect(h.asked('session.resume')).toHaveLength(1)
  })

  /* The clock on the composer's live row, which is anchored on its first paint
     and defaults that anchor to now. A reload of a running turn is the one
     opening that has no first paint to be anchored by, so the turn read "0s"
     again at every reload -- of a turn the reader had been watching for ten
     minutes. The bundle carries the age the server measured, so the stamp on
     the question below is the one thing this branch must NOT read: it is a
     server wall clock with no offset on it, and parsing it here in the
     reader's zone dates the turn by the distance between the two.
     Only `Date` is faked -- the harness settles on a real timer. */
  it('anchors a resumed turn to the elapsed the server measured', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(1_700_000_600_000)
    const h = await harness({ rows: [{ id: 'a' }], subscribeRunning: true })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a', {
      session_id: 'a',
      messages: [
        { role: 'user', text: 'first', timestamp: '2026-09-22T09:00:00' },
        { role: 'assistant', text: 'answered' },
        { role: 'user', text: 'running', timestamp: '2026-09-22T10:00:00' },
      ],
      info: { running: true, running_ms: 600_000 },
    })

    expect(h.liveAnchor()).toBe(1_700_000_000_000)
    /* The fold header's own elapsed, which reads the runtime rather than the
       row: the two must not disagree about when the same turn began. */
    expect(h.startedAt('a')).toBe(1_700_000_000_000)
  })

  it('leaves the clock where it was when the bundle carries no elapsed', async () => {
    const h = await harness({ rows: [{ id: 'a' }], subscribeRunning: true })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a', {
      session_id: 'a',
      messages: [{ role: 'user', text: 'running', timestamp: '2026-09-22T10:00:00' }],
      info: { running: true },
    })

    expect(h.calls.filter((c) => c[0] === 'setLiveAnchor')).toEqual([])
    expect(h.liveAnchor()).toBe(0)
  })

  /* The gap between the two round trips. The resume is read before the
     subscription exists, so a turn that ends in between takes its completion to
     nobody: the buffer the gateway would have replayed is dropped with it, and
     the machine armed by the resume waits for an event that no longer exists --
     the stop button stayed up for the life of the tab. The subscription's own
     answer is the one that cannot be stale, and a `false` there means the whole
     conversation has to be read back off disk: the transcript painted from the
     resume is missing the answer for exactly the same reason. */
  it('opens the conversation again when the turn ended between resume and subscribe', async () => {
    const h = await harness({ rows: [{ id: 'a' }], subscribeRunning: false })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a', { session_id: 'a', messages: [{ text: 'a' }], info: { running: true } })
    expect(h.inFlight()).toEqual(['a'])
    await h.settle('a', { session_id: 'a', messages: [{ text: 'a+answer' }], info: { running: false } })

    expect(h.asked('session.resume')).toHaveLength(2)
    expect(painted(h.calls)).toEqual(['a', 'a+answer'])
    expect(h.turnState().phase).toBe('idle')
  })

  /* The same disagreement, against the residency module the page actually runs.
     The case above passes over a `park` that only records the call, and what
     breaks the re-open is what the real one DOES on the way out: with the
     machine still armed it files the turn on the runtime and leaves
     `rt.events` an empty array, which is truthy -- so the second pass skips
     the turn-state reset and takes the kept-turn branch, which hands the
     streaming phase back and never reads the conversation off disk. That is
     the state the re-open exists to escape, and on the page it is a stop button
     over a finished answer for the life of the tab. */
  it('reads the conversation back off disk when the real residency runs the re-open', async () => {
    const h = await harness({ rows: [{ id: 'a' }], subscribeRunning: false, realResidency: true })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a', {
      session_id: 'a',
      messages: [{ text: 'run the long thing' }],
      info: { running: true, running_ms: 40_000 },
    })
    expect(h.inFlight()).toEqual(['a'])
    /* What the stop left on disk while the two round trips were in the air --
       and `running` still true on the way back, because the gateway drops the
       replay buffer at the error frame and clears its active-turn slot only
       when the worker has unwound. The subscription already said otherwise,
       and that is the answer that cannot be stale. */
    await h.settle('a', {
      session_id: 'a',
      messages: [
        { text: 'run the long thing' },
        { text: 'I had started to' },
        { text: 'stopped by the user, what was said is kept' },
      ],
      info: { running: true },
    })

    expect(h.asked('session.resume')).toHaveLength(2)
    expect(bundles(h.calls)[1]).toEqual([
      'run the long thing', 'I had started to', 'stopped by the user, what was said is kept',
    ])
    expect(h.turnState()).toMatchObject({ phase: 'idle', cancellable: false })
    expect(h.liveAnchor()).toBe(0)
  })

  /* A refusal can land after its turn folded, leaving the queue holding a
     message while the machine is idle. The queue is the reader's typing, not
     turn state: an idle park used to return before it saved anything, and the
     switch's queue clear then took the only copy. */
  it('keeps an idle conversation queue across a switch', async () => {
    const h = await harness({ rows: [{ id: 'a', title: 'Alpha' }, { id: 'b', title: 'Beta' }], realResidency: true })
    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a', { session_id: 'a', messages: [], info: { running: false } })
    h.setQueue([{ text: 'queued', moveOn: 'g_1' }])

    h.openLiveSession({ id: 'b', title: 'Beta' })
    await h.settle('b', { session_id: 'b', messages: [], info: { running: false } })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    expect(h.queue()).toEqual([{ text: 'queued', moveOn: 'g_1' }])
    await h.settle('a', { session_id: 'a', messages: [], info: { running: false } })
  })

  it('leaves a conversation alone when only the subscription reports the turn', async () => {
    /* Nothing was missed: the reader arrived while the turn was between its
       start and this page, and the replay the subscription is handed opens it
       with a message.start of its own. */
    const h = await harness({ rows: [{ id: 'a' }], subscribeRunning: true })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a', { session_id: 'a', messages: [{ text: 'a' }], info: { running: false } })

    expect(h.asked('session.resume')).toHaveLength(1)
    expect(h.turnState().phase).toBe('idle')
  })

  it('leaves a conversation that is not answering idle', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a', { session_id: 'a', messages: [{ text: 'a' }], info: { running: false } })

    expect(h.turnState().phase).toBe('idle')
  })

  it('drops the answer to an open the reader has already left', async () => {
    const h = await harness({ rows: [{ id: 'a' }, { id: 'b' }] })

    h.click({ id: 'a', title: 'Alpha' })
    h.click({ id: 'b', title: 'Bravo' })
    await h.settle('b')
    await h.settle('a')

    /* Only B's transcript, and only B's -- the defect appended A's messages to
       the lane B had just built, so the reader saw two conversations welded
       together under B's title. */
    expect(painted(h.calls)).toEqual(['b'])
    expect(h.env.sessionCurrent()).toBe('b')
    expect(h.title()).toBe('Bravo')
    expect(h.env.live.subId).toBe('sub:b')
    expect(h.calls.filter((c) => c[0] === 'viewResume')).toEqual([['viewResume', 'b']])
    expect(h.calls.filter((c) => c[0] === 'setCtx')).toHaveLength(1)
  })

  /* The title editor stands IN PLACE OF h1#title, so while one is open that id
     resolves to nothing -- and both switch paths write the heading, while the
     reconnect that reloads the open conversation used to READ it. With an
     editor up that read threw, which left the input in the top bar for the
     life of the tab and the conversation never reloaded, never re-subscribed
     and never told the reader it was back.

     Ordering is the whole point, so the stub records what the heading held at
     the moment it was ended: the name being left behind, never the one being
     written. */
  it('clears the tab landing note when asked for a new task', async () => {
    sessionStorage.setItem(
      'raven.gui.view.open',
      JSON.stringify({ v: 1, s: { _: { at: 1, d: { id: 's2' } } } }),
    )
    const h = await harness({ rows: [{ id: 's2' }] })

    h.startDraft()

    expect(sessionStorage.getItem('raven.gui.view.open')).toBeNull()
  })

  it('ends an open title editor before either path reaches the heading', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    expect(h.calls).toContainEqual(['endRename', ''])
    expect(h.title()).toBe('Alpha')

    h.startDraft()
    expect(h.calls).toContainEqual(['endRename', 'Alpha'])
    expect(h.title()).toBe('gui.new_task')
  })

  /* The reconnect is the one caller that builds a DETACHED { id, title } for
     the switch; every other one hands over the live row, whose title the
     commit mutates in place. So it is the only one that can read a title, have
     the editor commit a different one underneath it, and then paint the value it
     captured -- which is what happened, because the teardown lives inside the
     switch and ran after the lookup here.

     Driven through the real reconnect handler rather than the switch: the
     ordering is between the two, so a test that calls the inner one cannot see
     it. */
  it('paints the title the editor committed, not the one it read first', async () => {
    const h = await harness({ rows: [{ id: 'a', title: 'Alpha' }] })
    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    expect(h.title()).toBe('Alpha')

    h.openEditor('reconciliation audit')
    expect(h.title()).toBe(null)

    const reconnected = h.onReconnect()
    /* system.hello is awaited before the reload, so let that microtask land or
       there is no session.resume in flight yet. */
    await new Promise((r) => setTimeout(r, 0))
    await h.settle('a')
    await reconnected

    expect(h.calls).toContainEqual(['endRename', null])
    expect(h.title()).toBe('reconciliation audit')
    expect(h.env.sess('a')!.title).toBe('reconciliation audit')
  })

  /* A reconnect reloads the conversation and keeps the queue (an idle park and
     the switch both carry it now); the message waited for the engine, and the
     socket coming back to an idle conversation is the moment it is free. */
  it('drains the queue once a reconnect has reloaded an idle conversation', async () => {
    const h = await harness({ rows: [{ id: 'a', title: 'Alpha' }] })
    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a', { session_id: 'a', messages: [], info: { running: false } })
    h.drainSpy.mockClear()

    const reconnected = h.onReconnect()
    await new Promise((r) => setTimeout(r, 0))
    await h.settle('a', { session_id: 'a', messages: [], info: { running: false } })
    await reconnected

    expect(h.drainSpy).toHaveBeenCalled()
  })

  /* A turn the server still has is not the queue's to jump ahead of: the
     message waits for that turn's end, which is what drains it. */
  it('leaves the queue to a turn the reconnect finds still running', async () => {
    const h = await harness({ rows: [{ id: 'a', title: 'Alpha' }] })
    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a', { session_id: 'a', messages: [], info: { running: false } })
    h.drainSpy.mockClear()

    const reconnected = h.onReconnect()
    await new Promise((r) => setTimeout(r, 0))
    await h.settle('a', { session_id: 'a', messages: [], info: { running: true } })
    await reconnected

    expect(h.drainSpy).not.toHaveBeenCalled()
  })

  it('drops the answer to an open the reader left for a new task', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })

    h.click({ id: 'a', title: 'Alpha' })
    h.startDraft()
    await h.settle('a')

    expect(painted(h.calls)).toEqual([])
    expect(h.env.sessionCurrent()).toBe(null)
    expect(h.title()).toBe('gui.new_task')
    expect(h.state.fresh).toBe('1')
  })

  it('stays quiet when an open the reader left is the one that fails', async () => {
    const h = await harness({ rows: [{ id: 'a' }, { id: 'b' }] })

    h.click({ id: 'a', title: 'Alpha' })
    h.click({ id: 'b', title: 'Bravo' })
    await h.settle('b')
    await h.fail('a')

    expect(h.calls.filter((c) => c[0] === 'toast')).toEqual([])
    expect(painted(h.calls)).toEqual(['b'])
    expect(h.state.fresh).toBe(null)
  })

  it('still reports a failure on the open the reader is waiting for', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.fail('a')

    expect(h.calls.filter((c) => c[0] === 'toast')).toHaveLength(1)
    expect(h.state.fresh).toBe('1')
  })

  /* The tasks panel marks the conversation a switch is leaving, and the mark
     lifts when the pointer moves. A switch opened from the Task Board page
     does not move the pointer first, so a `session.resume` that fails leaves
     the mark on the conversation still on screen: the failure has to spend it
     itself, or that conversation can neither be read nor updated again. */
  it('spends the tasks panel\'s leaving mark when an open from the board page fails', async () => {
    const h = await harness({ rows: [{ id: 'a' }, { id: 'b' }] })
    const tasks = await import('../../features/tasks/store')
    const ws = await import('../ws')
    ws.onReset('tasks', tasks.reset)
    ws.onSettle('tasks', tasks.settleSwitch)

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    expect(h.env.sessionCurrent()).toBe('a')

    /* openCard: no pointer move, the switch marks `a` as leaving. */
    h.openLiveSession({ id: 'b', title: 'Bravo' })
    expect(h.resetKeys()).toEqual(['a', 'b'])
    await h.fail('b')

    expect(h.env.sessionCurrent()).toBe('a')
    expect(h.calls.filter((c) => c[0] === 'toast')).toHaveLength(1)
    /* `a` is still the conversation on screen, so its board must read again. */
    const { setSources } = await import('../sources')
    setSources({
      tasks: { board: async () => ({ board: { version: 1, groups: [], unassigned: [] }, change_seq: 1, lineage: {} }) },
    } as never)
    await expect(tasks.refreshBoard()).resolves.toBe(true)
    expect(tasks.get().boardLoaded).toBe(true)
  })

  it('leaves the new-task screen when the switch starts, not when it lands', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })

    h.openLiveSession({ id: 'a', title: 'Alpha' })

    /* Still waiting on session.resume here. The empty state drives a whole
       layout -- wordmark, crew, a composer 81px above the dock -- so holding it
       across the round trip left it on screen over an empty stage and then
       dropped everything into place at once. */
    expect(h.inFlight()).toEqual(['a'])
    expect(h.state.fresh).toBe(null)
  })

  it('gives the new-task screen back when the reader asks for one', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })

    h.startDraft()

    expect(h.state.fresh).toBe('1')
  })

  /* The popover's parts describe one conversation's window, and a reopened
     conversation's usage carries none: a report without parts keeps the last
     ones, so leaving the conversation is what has to drop them, or the popover
     draws the conversation left behind as the composition of the one opened. */
  it('drops the window\'s parts when another conversation is opened', async () => {
    const h = await harness({ rows: [{ id: 'a' }, { id: 'b' }] })
    h.click({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    const mark = h.calls.length

    h.click({ id: 'b', title: 'Bravo' })
    await h.settle('b')

    const after = h.calls.slice(mark).map((c) => c[0])
    expect(after).toContain('clearCtx')
    expect(after.indexOf('clearCtx')).toBeLessThan(after.indexOf('setCtx'))
  })

  it('drops them for a conversation that kept its turn, which reads no usage back', async () => {
    const h = await harness({ rows: [{ id: 'a' }, { id: 'b' }] })
    h.click({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    h.env.subBySession.b = 'sub:b'
    h.env.parkedTurns.set('b', { nodes: [] })
    const mark = h.calls.length

    await h.click({ id: 'b', title: 'Bravo' })

    expect(h.calls.slice(mark)).toContainEqual(['restoreTurn'])
    expect(h.calls.slice(mark)).toContainEqual(['clearCtx'])
    expect(h.calls.slice(mark).filter((c) => c[0] === 'setCtx')).toEqual([])
  })

  it('drops them for a new task', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })
    h.click({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    const mark = h.calls.length

    h.startDraft()

    expect(h.calls.slice(mark)).toContainEqual(['clearCtx'])
  })

  /* A new task has measured nothing, so the ring must not go on saying the
     conversation left behind's fill. Its parts were the visible half of that
     leak; the percentage is the other half, and it is read off used/max, which
     `switchToDraft` never touched. */
  it('takes the ring back to zero for a new task', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })
    h.click({ id: 'a', title: 'Alpha' })
    await h.settle('a', {
      session_id: 'a',
      messages: [{ text: 'a' }],
      info: { usage: { context_used: 176_000, context_max: 200_000 } },
    })
    expect(h.ringPct()).toBe(88)

    h.startDraft()

    expect(h.ringPct()).toBe(0)
  })

  /* The reconnect reopens the conversation already on screen: its parts are
     still that conversation's, and dropping them would leave the popover
     saying nothing is known until the next turn. */
  it('keeps them when the reconnect reopens the conversation they describe', async () => {
    const h = await harness({ rows: [{ id: 'a', title: 'Alpha' }] })
    h.click({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    const mark = h.calls.length

    const reconnected = h.onReconnect()
    await new Promise((r) => setTimeout(r, 0))
    await h.settle('a')
    await reconnected

    expect(h.calls.slice(mark).map((c) => c[0])).toContain('setCtx')
    expect(h.calls.slice(mark)).not.toContainEqual(['clearCtx'])
  })

  it('takes the visible stream back with a parked turn, without a round trip', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })
    h.env.subBySession.a = 'sub:a'
    h.env.parkedTurns.set('a', { nodes: [] })

    /* Awaited, where the tests above settle a round trip instead: this path
       makes none, but it does claim the stream behind an await, and the graph
       re-read lands on the far side of it. */
    await h.click({ id: 'a', title: 'Alpha' })

    /* The parked path never reads the transcript back -- the streaming copy is
       the DOM it kept -- so it claims the stream it already has rather than
       subscribing again. */
    expect(h.calls).toContainEqual(['restoreTurn'])
    expect(h.env.live.subId).toBe('sub:a')
    expect(h.asked('turn.subscribe')).toEqual([])
    expect(h.inFlight()).toEqual([])
    /* The graph half of the replay and not the desk half. A parked turn buffers
       the events it misses only while it is busy, and a graph outlives the turn
       that started it, so the sheet on screen is stale and has to be re-read --
       while the windows never left the page and replaying their opens would give
       the reader each one twice. */
    expect(h.calls).toContainEqual(['viewRefreshDag', 'a'])
    expect(h.calls.filter((c) => c[0] === 'viewResume')).toEqual([])
  })

  it('replays over a kept lane when a search hit asks for a fresh history read', async () => {
    const h = await harness({ rows: [{ id: 'a', title: 'Alpha' }] })
    h.env.subBySession.a = 'sub:a'
    h.env.parkedTurns.set('a', {})

    const reopened = h.reopen({ id: 'a', title: 'Alpha' })
    await h.settle('a', { session_id: 'a', messages: [{ text: 'stored answer' }], info: {} })
    await reopened

    expect(h.asked('session.resume')).toHaveLength(1)
    expect(painted(h.calls)).toEqual(['stored answer'])
    expect(h.calls).not.toContainEqual(['restoreTurn'])
  })

  it('does not put a left conversation\'s windows back when its subscription lands late', async () => {
    const h = await harness({ rows: [{ id: 'a' }, { id: 'b' }], deferSubscribe: true })

    h.click({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    /* A is drawn and waiting on turn.subscribe. This is the second round trip
       in the same switch, and the reader can leave from here too -- the desk
       replay behind viewResume opens a file window synchronously, so it lands
       on whichever desk is on screen. */
    h.click({ id: 'b', title: 'Bravo' })
    await h.settleSub('a')

    expect(h.calls.filter((c) => c[0] === 'viewResume')).toEqual([])
    expect(h.env.live.subId).toBe(null)
  })

  it('leaves the visible stream alone when a subscription lands too late', async () => {
    const h = await harness({ rows: [{ id: 'a' }, { id: 'b' }] })
    h.env.sessionSet('b')
    h.env.live.subId = 'sub:b'

    await h.subscribe('a')

    /* The id is recorded so the parked buffer can still find A's events
       (the event handler reads subSession), but the visible routing stays with
       the conversation on screen. */
    expect(h.env.subBySession.a).toBe('sub:a')
    expect(h.env.subSession['sub:a']).toBe('a')
    expect(h.env.live.subId).toBe('sub:b')
  })

  it('takes the visible stream for the conversation that is on screen', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })
    h.env.sessionSet('a')

    await h.subscribe('a')

    expect(h.env.live.subId).toBe('sub:a')
  })

  it('binds a replacement session to its own stream without adopting the old queue', async () => {
    const h = await harness({ realResidency: true })
    const registry = await import('./registry')
    registry.ensure('old').queue = [{ text: 'only for old' }]
    h.click({ id: 'old' })
    await h.settle('old', { session_id: 'fresh', info: {}, messages: [] })
    expect(h.env.sessionCurrent()).toBe('fresh')
    expect(h.asked('model.options')).toContainEqual({ session_id: 'fresh', include_providers: false })
    expect(registry.viewRuntime()).toBe(registry.bySubscriptionRuntime('sub:fresh'))
    expect(h.queue()).toEqual([])
    expect(h.drainSpy).not.toHaveBeenCalled()
  })

  it('shares the subscription when a reader returns before it answers', async () => {
    const h = await harness({ realResidency: true, deferSubscribe: true, subscribeRunning: true })
    const first = h.click({ id: 'a' })
    await h.settle('a', { info: { running: true } })
    h.click({ id: 'b' })
    const back = h.click({ id: 'a' })
    expect(h.asked('turn.subscribe')).toEqual([{ session_key: 'a' }])
    await h.settleSub('a')
    await Promise.all([first, back])
    expect(h.env.live.subId).toBe('sub:a')
    expect(h.turnState().phase).toBe('streaming')
  })

  it.each([true, false])('recovers a missed end when returning before subscribe answers (%s)', async (early) => {
    const h = await harness({ realResidency: true, deferSubscribe: true, subscribeRunning: false })
    h.click({ id: 'a' })
    await h.settle('a', { info: { running: true } })
    h.setQueue([{ text: 'follow up' }])
    h.click({ id: 'b' })
    if (early) h.click({ id: 'a' })
    await h.settleSub('a')
    if (!early) {
      expect(h.env.sessionCurrent()).toBe('b')
      expect(h.inFlight()).toEqual(['b'])
      h.click({ id: 'a' })
    }
    expect(h.inFlight()).toContain('a')
    await h.settle('a', { info: { running: false }, messages: [{ text: 'answer' }] })
    expect(painted(h.calls)).toEqual(['answer'])
    expect(h.turnState().phase).toBe('idle')
    expect(h.queue()).toEqual([{ text: 'follow up' }])
    expect(h.drainSpy).toHaveBeenCalledOnce()
  })

  it('discards a subscription that was forgotten while registering', async () => {
    const h = await harness({ deferSubscribe: true })
    const pending = h.subscribe('a')
    const registry = await import('./registry')
    registry.forget('a')
    await h.settleSub('a')
    await pending
    expect(registry.bySubscription('sub:a')).toBeUndefined()
    expect(h.asked('turn.unsubscribe')).toEqual([{ subscription_id: 'sub:a' }])
  })

  it.each([true, false])('rebuilds an overflowing background stream (finished: %s)', async (finished) => {
    const rows = [{ id: 'a' }, { id: 'b' }]
    const h = await harness({ rows, realResidency: true, subscribeRunning: true, listed: () => rows })
    const { stream } = await import('./pipeline')
    const registry = await import('./registry')
    h.click({ id: 'a' })
    await h.settle('a', { info: { running: true } })
    h.setQueue([{ text: 'follow up' }])
    h.click({ id: 'b' })
    await h.settle('b', { info: { running: true } })
    const delta = { subscription_id: 'sub:a', event: { type: 'token.delta', payload: { text: 'x' } } }
    for (let i = 0; i < 4000; i++) stream(delta)
    stream(finished ? { subscription_id: 'sub:a', event: { type: 'message.complete' } } : delta)
    expect(registry.get('a')?.events?.length ?? 0).toBeLessThanOrEqual(4000)
    expect(h.turnState().phase).toBe('streaming')
    h.click({ id: 'a' })
    expect(h.inFlight()).toEqual(['a'])
    await h.settle('a', { info: { running: true }, messages: [{ text: 'restored' }] })
    expect(painted(h.calls)).toEqual(['restored'])
    expect(h.turnState().phase).toBe(finished ? 'idle' : 'streaming')
    expect(h.drainSpy).toHaveBeenCalledTimes(finished ? 1 : 0)
    expect(h.queue()).toEqual([{ text: 'follow up' }])
    if (!finished) {
      expect(h.asked('turn.unsubscribe')).toContainEqual({ subscription_id: 'sub:a' })
      expect(h.asked('turn.subscribe')).toHaveLength(3)
    }
  })

  it('reuses a subscription the session already has', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })
    h.env.sessionSet('a')
    await h.subscribe('a')
    /* Nothing to release: the subscription whose frames paint the stage is not
       a second field any more, it is the conversation's own. */

    await h.subscribe('a')

    expect(h.env.live.subId).toBe('sub:a')
    expect(h.asked('turn.subscribe')).toHaveLength(1)
  })

  it('reads the default back when a conversation is left for a new task', async () => {
    /* The other half of the pair: a draft runs the configured default, so
       startDraft has to re-read it or the chip keeps the model of the
       conversation just left. A null session omits the field, which is how the
       default answers. */
    const h = await harness({ rows: [{ id: 'a' }] })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    h.startDraft()

    expect(h.asked('model.options')).toEqual([
      { session_id: 'a', include_providers: false }, { session_id: 'a' },
      { include_providers: false }, {},
    ])
  })

  it('drops a tier staged for a draft that was abandoned', async () => {
    /* The pick was for the conversation the reader was writing, and they left it
       without sending. Kept, it is spent by whichever conversation is sent next
       -- an invisible choice crossing from one conversation to another. Reset on
       both paths out of a draft, exactly where the staged model is. */
    const h = await harness({ rows: [{ id: 'a' }] })

    h.env.staged.tier = 'max'
    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    expect(h.env.staged.tier).toBeNull()

    h.env.staged.tier = 'max'
    h.startDraft()
    expect(h.env.staged.tier).toBeNull()
  })

  it('re-reads the tier when the same conversation is reopened', async () => {
    /* The reconnect path reopens the CURRENT id, and the tier used to be read
       from `session.onChange` -- which `setCurrent` never fires for an id that
       has not changed. The loop holds session policies in memory with no
       persistence, so a gateway restart puts every session back on the
       catalogue default while the chip went on naming the tier from before. */
    const h = await harness({ rows: [{ id: 'a' }] })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')

    expect(h.calls.filter((c) => c[0] === 'loadTier')).toHaveLength(2)
  })

  it('reads the tier back when a conversation is left for a new task', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    h.startDraft()

    const reads = h.calls.filter((c) => c[0] === 'loadTier')
    expect(reads).toHaveLength(2)
    /* Keyed to no conversation at all, under the switch to the draft: a draft
       runs the catalogue default, which is what the handler answers for a key
       it has never seen. */
    expect(reads[1]![1]).toBeNull()
    expect(typeof reads[1]![2]).toBe('number')
  })

  it('reads the tier of the conversation being opened, under its switch, before the current session moves over', async () => {
    /* The tier source builds its request from the key it is given. A read of
       "the current conversation" here would be of the one being LEFT -- the
       current session is switched over only after these reads -- and its
       reply painted the new view: open B from A and the picker's mode row
       showed A's rung, and a pick of that very rung on B was taken as already
       in force. */
    const h = await harness({ rows: [{ id: 'a' }, { id: 'b' }] })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    h.openLiveSession({ id: 'b', title: 'Beta' })
    await h.settle('b')

    const reads = h.calls.filter((c) => c[0] === 'loadTier')
    expect(reads.map((c) => c[1])).toEqual(['a', 'b'])
    expect(reads.every((c) => typeof c[2] === 'number')).toBe(true)
    const marks = h.calls
      .map((c) => (c[0] === 'loadTier' || c[0] === 'sessionSet' ? `${String(c[0])}:${String(c[1])}` : null))
      .filter((m): m is string => m !== null)
    expect(marks.indexOf('loadTier:b')).toBeLessThan(marks.indexOf('sessionSet:b'))
  })

  it('reads the effort of the conversation being opened, under its switch, before the current session moves over', async () => {
    /* The effort source builds its request from the key it is given. A read of
       "the current conversation" here would be of the one being LEFT -- the
       current session is switched over only after these reads -- and its reply
       painted the new view: open B from A and the picker's effort row showed
       A's, and a pick of that very rung on B was taken as already in force. */
    const h = await harness({ rows: [{ id: 'a' }, { id: 'b' }] })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    h.openLiveSession({ id: 'b', title: 'Beta' })
    await h.settle('b')

    const reads = h.calls.filter((c) => c[0] === 'loadEffort')
    expect(reads.map((c) => c[1])).toEqual(['a', 'b'])
    expect(reads.every((c) => typeof c[2] === 'number')).toBe(true)
    const marks = h.calls
      .map((c) => (c[0] === 'loadEffort' || c[0] === 'sessionSet' ? `${String(c[0])}:${String(c[1])}` : null))
      .filter((m): m is string => m !== null)
    expect(marks.indexOf('loadEffort:b')).toBeLessThan(marks.indexOf('sessionSet:b'))
  })

  it('reads the default effort back when a conversation is left for a new task', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    h.startDraft()

    const reads = h.calls.filter((c) => c[0] === 'loadEffort')
    expect(reads).toHaveLength(2)
    expect(reads[1]![1]).toBeNull()
    expect(typeof reads[1]![2]).toBe('number')
  })

  it('holds a staged permission mode to the tier\'s rules: reset on both paths, re-read per open', async () => {
    const h = await harness({ rows: [{ id: 'a' }] })

    h.env.staged.perm = 'full'
    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    expect(h.env.staged.perm).toBeNull()
    h.env.staged.perm = 'full'
    h.startDraft()
    expect(h.env.staged.perm).toBeNull()

    /* Keyed to the opened id, then to no id at all: a draft runs the default. */
    expect(h.asked('config.get').map((p) => (p as { session_id?: string }).session_id ?? null)).toEqual(['a', null])
  })

  /* A `run` badge that came off `session.list`, on a conversation this page
     holds no subscription for: a second tab, a cron run, a turn that started
     before the reload. No frame of it reaches this page, and the two callers of
     `refreshList` are both about a conversation this page IS subscribed to --
     so the badge sat there for the life of the tab over a conversation that had
     finished answering minutes earlier. */
  it('keeps asking for the list while a conversation nobody here subscribes to is answering', async () => {
    const server = { running: true }
    const h = await harness({
      rows: [],
      listed: () => [{ id: 'b', title: 'Bravo', message_count: 1, running: server.running }],
    })
    vi.useFakeTimers()

    await h.refreshList()
    expect(h.env.sess('b')!.status).toBe('run')
    expect(h.asked('session.list')).toHaveLength(1)

    await vi.advanceTimersByTimeAsync(5000)
    expect(h.asked('session.list')).toHaveLength(2)

    server.running = false
    await vi.advanceTimersByTimeAsync(5000)
    expect(h.asked('session.list')).toHaveLength(3)
    expect(h.env.sess('b')!.status).toBeNull()

    /* And then it stops: nothing is answering, so there is nothing to wait for
       and no reason to ask the gateway for the rest of the tab's life. */
    await vi.advanceTimersByTimeAsync(30_000)
    expect(h.asked('session.list')).toHaveLength(3)
  })

  it('refreshes the model for the conversation being opened, not the one left behind', async () => {
    /* The model is per conversation now. Opening B after A must re-read B's
       binding, or the chip keeps claiming A's model over a conversation that
       runs its own. Keyed to the opened id, so it holds even before the session
       pointer moves over. */
    const h = await harness({ rows: [{ id: 'a' }, { id: 'b' }] })

    h.openLiveSession({ id: 'a', title: 'Alpha' })
    await h.settle('a')
    h.openLiveSession({ id: 'b', title: 'Beta' })
    await h.settle('b')

    expect(h.asked('model.options')).toEqual([
      { session_id: 'a', include_providers: false }, { session_id: 'a' },
      { session_id: 'b', include_providers: false }, { session_id: 'b' },
    ])
  })
})

describe('an imported session', () => {
  const KEY = 'imported:' + 'a'.repeat(32)

  it('lays the column out read-only before it is asked for, and back for any other', async () => {
    const h = await harness({ rows: [{ id: KEY }, { id: 'b' }] })
    h.openLiveSession({ id: KEY, title: 'Imported' })
    const resumeAt = h.calls.findIndex((c) => c[0] === 'rpc' && c[1] === 'session.resume')
    const readOnlyAt = h.calls.findIndex((c) => c[0] === 'readOnly' && c[1] === true)
    expect(readOnlyAt).toBeGreaterThanOrEqual(0)
    expect(readOnlyAt).toBeLessThan(resumeAt)
    await h.settle(KEY)
    h.openLiveSession({ id: 'b', title: 'Beta' })
    expect(h.calls.filter((c) => c[0] === 'readOnly').at(-1)).toEqual(['readOnly', false])
    await h.settle('b')
    h.startDraft()
    expect(h.calls.filter((c) => c[0] === 'readOnly').at(-1)).toEqual(['readOnly', false])
  })

  it('says it carries no record instead of showing the empty state', async () => {
    const h = await harness({ rows: [{ id: KEY }] })
    h.openLiveSession({ id: KEY, title: 'Imported' })
    const before = h.calls.length
    await h.settle(KEY, { session_id: KEY, messages: [], info: { read_only: true } })
    const after = h.calls.slice(before)
    expect(after.filter((c) => c[0] === 'pitch')).toEqual([])
    const notes = after.filter((c) => c[0] === 'noteRow')
    expect(notes).toHaveLength(1)
    expect(notes[0]![2]).toBe(true)
    expect(h.state.fresh).toBeNull()
  })

  it('leaves an empty ordinary conversation in the empty state', async () => {
    const h = await harness({ rows: [{ id: 'b' }] })
    h.openLiveSession({ id: 'b', title: 'Beta' })
    const before = h.calls.length
    await h.settle('b', { session_id: 'b', messages: [], info: {} })
    const after = h.calls.slice(before)
    expect(after.filter((c) => c[0] === 'pitch')).toHaveLength(1)
    expect(after.filter((c) => c[0] === 'noteRow')).toEqual([])
  })
})
