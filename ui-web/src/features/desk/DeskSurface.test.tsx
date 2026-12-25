// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetTranslator, setTranslator } from '../../i18n/t'
import { setCurrent } from '../../lib/session'
import * as confirmStore from '../../state/confirm'
import * as escapeOrder from '../../state/escapeOrder'
import * as pageStore from '../../state/page'
import { resetSources, setSources } from '../../state/sources'
import { installWsPane } from '../../test/wsPaneHarness'
import { SubagentOrbs } from '../composer/SubagentOrbs'
import * as agents from '../subagents/store'
import * as tasksStore from '../tasks/store'
import * as deliveries from '../workspace/deliveries'
import * as workspace from '../workspace/store'
import { DeskFollowToggle, DeskSurface } from './DeskSurface'
import * as desk from './store';

import type { SubagentOrb } from '../composer/store'
import type { InstanceRow } from '../subagents/types'
import type { NodeRecord, TaskNode, TaskRow, TasksSource } from '../tasks/types'
import type { WorkspaceSource, WsChange } from '../workspace/types'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

/* What `subagents.instances()` answers, which is what the launcher reads. */
let agentRows: InstanceRow[] = []
let taskRows: TaskRow[] = []

const taskRow = (id: string): TaskRow => ({
  id, kind: 'spawn', task_summary: id, status: 'running', agent: 'raven', handle: id,
  counts: {
    total: 0, pending: 0, running: 0, completed: 0, failed: 0, skipped: 0, cancelled: 0,
    interrupted: 0, exception: 0, not_executed: 0, carried: 0,
  },
  nodes: [],
})

const stubTasks = (): TasksSource => ({
  list: async () => taskRows, one: async () => null, stop: async () => false,
  node: async () => ({ dispatch: null, steps: [], answer: null, outputTruncated: false, messages: [] }),
  roster: async () => [],
})

function wire(): void {
  setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
  vi.spyOn(pageStore, 'show').mockImplementation(() => {})
  vi.spyOn(confirmStore, 'ask').mockImplementation((_t, _b, _l, fn) => fn())
  const source: WorkspaceSource = {
    shortPath: (p) => p,
    hostPlatform: () => 'mac',
    canBrowse: true,
  }
  setSources({ workspace: source, prose: { pathOf: () => null, linkTargetOf: () => null } })
  /* The viewer reads /file for a text kind; a pending promise keeps it on the
     spinner rather than letting happy-dom dial a socket. */
  vi.stubGlobal('fetch', () => new Promise(() => {}))
  document.body.innerHTML = '<div id="split" data-open="true"></div><aside id="ws"></aside>'
  desk._resetForTests()
  deliveries.restore([])
  workspace.restore({ changes: [], urls: [], file: null, turn: 2, unseen: 0, deliveries: [] })
}

const manifest = (files: Array<Record<string, unknown>>): unknown => ({ raven_delivery: { files } })

beforeEach(wire)

afterEach(() => {
  cleanup()
  act(() => {
    desk._resetForTests()
    deliveries.restore([])
  })
  resetTranslator()
  resetSources()
  vi.unstubAllGlobals()
})

describe('the desk handle', () => {
  /* The reader asked for nothing of the desk to be visible over a fullscreen
     pane, and the handle is the part that would otherwise sit on top of it:
     `#deskHost` is above the fullscreen layer in the z ladder. */
  it('leaves the screen while a pane is fullscreen, and comes back with it', async () => {
    render(<DeskFollowToggle />)
    await act(async () => {
      desk.openDeskFile('/w/a.md')
    })
    expect(document.querySelector('.desk-follow-toggle')).toBeTruthy()

    await act(async () => {
      desk.toggleSolo('file:/w/a.md')
    })
    expect(document.querySelector('.desk-follow-toggle')).toBeNull()

    await act(async () => {
      desk.toggleSolo('file:/w/a.md')
    })
    expect(document.querySelector('.desk-follow-toggle')).toBeTruthy()
  })
})

describe("the header of a graph node's pane", () => {
  beforeEach(() => {
    /* The pane asks the agents seam for the node's record; the header is what
       this is about, so an empty answer is enough. */
    setCurrent('s1')
    setSources({
      subagents: { list: async () => [], instances: async () => ({ rows: [], pendingHandoff: 0 }), node: async () => ({ messages: [] }) },
    })
  })

  afterEach(() => {
    agents.reset()
    setCurrent(null)
  })

  /* Reported against the running page: a node panel headed `create_august_ppt`.
     That is the plan's slug for the node. The run knows a sentence for it --
     `node_summary`, which the graph and the trail both show -- and this header
     read `row.node` before `row.label`, so the slug won whatever arrived. */
  it('reads what the node did before what it is called', async () => {
    render(<DeskSurface />)
    await act(async () => {
      desk.openDeskAgentRecord({
        kind: 'dag', run_id: 'r1', node: 'create_august_ppt', agent: 'Raven-PPT',
        label: 'Build the August deck from the research',
      })
    })
    expect(document.querySelector('.desk-pane header b')?.textContent)
      .toBe('Build the August deck from the research')
  })

  it('falls back to the node id when the run knows no summary', async () => {
    render(<DeskSurface />)
    await act(async () => {
      desk.openDeskAgentRecord({
        kind: 'dag', run_id: 'r1', node: 'create_august_ppt', agent: 'Raven-PPT', label: '',
      })
    })
    expect(document.querySelector('.desk-pane header b')?.textContent).toBe('create_august_ppt')
  })
})

describe('the pane of a delivered file', () => {
  /* The pane shows the file, and only the file. It used to carry a strip above
     the body naming the delivery -- title, one-line description, kind, size and
     the turn that handed it over -- which is the shelf's job: the shelf is
     where a reader is choosing between products, and by the time one is open
     they are reading it. */
  it('opens as the file, with nothing above it about the delivery', async () => {
    deliveries.record(deliveries.SESSION, 2, manifest([{
      path: '/w/a.md', name: 'a.md', title: 'Comparison', description: 'Three products, one table', size: 1824,
    }]))
    render(<DeskSurface />)
    await act(async () => {
      desk.openDeskFile('/w/a.md')
    })

    const pane = document.querySelector('.desk-pane') as HTMLElement
    expect(pane).toBeTruthy()
    expect(pane.querySelector('header b')?.textContent).toBe('a.md')
    expect(pane.textContent).not.toContain('Comparison')
    expect(pane.textContent).not.toContain('Three products, one table')
    expect(pane.querySelector('.dlv-strip')).toBeNull()
  })

  /* A picture that failed to load says nothing about why. */
  it('probes before marking a picture missing, and believes only a 404', async () => {
    deliveries.record(deliveries.SESSION, 2, manifest([
      { path: '/w/gone.png', name: 'gone.png' },
      { path: '/w/huge.png', name: 'huge.png' },
    ]))
    const asked: string[] = []
    vi.stubGlobal('fetch', (url: string, init?: { method?: string }) => {
      asked.push(`${init?.method || 'GET'} ${url}`)
      return Promise.resolve({ ok: false, status: String(url).includes('gone') ? 404 : 413 })
    })

    await act(async () => {
      await workspace.probeDeliveryMissing('/w/gone.png')
      await workspace.probeDeliveryMissing('/w/huge.png')
    })

    expect(asked.every((a) => a.startsWith('HEAD '))).toBe(true)
    expect(deliveries.byPath('/w/gone.png')?.missing).toBe(true)
    expect(deliveries.byPath('/w/huge.png')?.missing).toBe(false)
  })

  /* 404 is the only status that means the file is gone. */
  it('marks the shelf from a read that 404s, and not from one that is refused', async () => {
    deliveries.record(deliveries.SESSION, 2, manifest([
      { path: '/w/gone.md', name: 'gone.md' },
      { path: '/w/denied.md', name: 'denied.md' },
    ]))
    vi.stubGlobal('fetch', (url: string) =>
      Promise.resolve({ ok: false, status: String(url).includes('gone') ? 404 : 403 }))

    await act(async () => {
      await workspace.loadFileText(workspace.makeFile('/w/gone.md'))
      await workspace.loadFileText(workspace.makeFile('/w/denied.md'))
    })

    expect(deliveries.byPath('/w/gone.md')?.missing).toBe(true)
    expect(deliveries.byPath('/w/denied.md')?.missing).toBe(false)
  })

  /* A document that drew a picture from one URL draws it again from memory for
     the same URL without asking -- the HTML list of available images, which no
     Cache-Control reaches -- so a picture the agent rewrote under the same path
     came back as the one it replaced, whichever door re-opened it. Only a
     browser shows the pixels; pinned here is the mechanism: each open asks
     under a URL of its own, and a repaint of the same open does not. */
  it.each([
    ['/w/out/shot.png', '/file?path=%2Fw%2Fout%2Fshot.png'],
    ['/w/out/logo.svg', '/file?path=%2Fw%2Fout%2Flogo.svg'],
  ])('asks for %s under a URL of its own on every open', async (path, route) => {
    const view = render(<DeskSurface />)
    const src = (): string => document.querySelector('.desk-pane .fview .shot img')?.getAttribute('src') || ''
    await act(async () => { desk.openDeskFile(path) })
    const first = src()
    view.rerender(<DeskSurface />)
    expect(src()).toBe(first)

    await act(async () => { desk.openDeskFile(path) })

    expect(first).toContain(route)
    expect(src()).toContain(route)
    expect(src()).not.toBe(first)
  })

  it.each([false, true])('refreshes every deck page on reopening with a prior delivery: %s', async (delivered) => {
    const path = '/w/out/deck.pptx'
    if (delivered) {
      deliveries.record(deliveries.SESSION, 1, {
        raven_delivery: { files: [{ path, name: 'deck.pptx' }], delivered_at: 1000 },
      })
    }
    const fetch = vi.fn(async () => ({
      ok: true, status: 200, body: { cancel: vi.fn() }, headers: { get: () => '2' },
    }))
    vi.stubGlobal('fetch', fetch)
    const view = render(<DeskSurface />)
    const sources = () => [...document.querySelectorAll('img.workspace-page')].map((img) => img.getAttribute('src'))
    await act(async () => { desk.openDeskFile(path) })
    const first = sources()
    expect(first).toHaveLength(2)
    expect(first[0]).toContain('render=page&p=1')
    expect(first[1]).toContain('render=page&p=2')
    view.rerender(<DeskSurface />)
    expect(sources()).toEqual(first)
    expect(fetch).toHaveBeenCalledTimes(1)

    await act(async () => { desk.openDeskFile(path) })

    expect(sources()).toHaveLength(2)
    sources().forEach((src, index) => { expect(src).not.toBe(first[index]) })
    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it.each(['png', 'svg'])('refreshes an open %s on redelivery without reopening or unrelated refreshes', async (ext) => {
    const path = `/w/out/picture.${ext}`
    const deliver = (at: number, deliveredPath = path) => deliveries.record(deliveries.SESSION, at, {
      raven_delivery: { files: [{ path: deliveredPath }], delivered_at: at },
    })
    deliver(1000)
    render(<DeskSurface />)
    const src = () => document.querySelector('.desk-pane .shot img')?.getAttribute('src')
    await act(async () => { desk.openDeskFile(path) })
    const first = src()

    await act(async () => { deliver(2000) })
    const second = src()
    expect(second).toBeTruthy()
    expect(second).not.toBe(first)

    await act(async () => { deliver(2000) })
    expect(src()).toBe(second)
    await act(async () => { deliver(3000, '/w/out/unrelated.png') })
    expect(src()).toBe(second)
  })

  it('retries a failed picture when a fresh delivery arrives', async () => {
    const path = '/w/out/recovered.png'
    render(<DeskSurface />)
    vi.stubGlobal('fetch', async () => ({ ok: false, status: 404 }))
    await act(async () => { desk.openDeskFile(path) })
    const first = document.querySelector('.desk-pane .shot img')!
    await act(async () => { fireEvent.error(first) })
    expect(document.querySelector('.desk-pane .shot img')).toBeNull()
    expect(document.querySelector('.desk-pane .verr')?.textContent).toBe('gui.ws.file_gone')

    await act(async () => {
      deliveries.record(deliveries.SESSION, 2, {
        raven_delivery: { files: [{ path }], delivered_at: 2000 },
      })
    })

    const fresh = document.querySelector('.desk-pane .shot img')
    expect(fresh).toBeTruthy()
    expect(fresh?.getAttribute('src')).not.toBe(first.getAttribute('src'))
    expect(document.querySelector('.desk-pane .verr')).toBeNull()
  })

  it.each([false, true])('ignores a late picture failure with an existing delivery: %s', async (existing) => {
    const path = '/w/out/replaced.png'
    if (existing) {
      deliveries.record(deliveries.SESSION, 1, {
        raven_delivery: { files: [{ path }], delivered_at: 1000 },
      })
    }
    let refuse: (value: { ok: boolean; status: number }) => void = () => {}
    vi.stubGlobal('fetch', () => new Promise((resolve) => { refuse = resolve }))
    render(<DeskSurface />)
    await act(async () => { desk.openDeskFile(path) })
    const first = document.querySelector('.desk-pane .shot img')!
    await act(async () => { fireEvent.error(first) })
    await act(async () => {
      deliveries.record(deliveries.SESSION, 2, {
        raven_delivery: { files: [{ path }], delivered_at: 2000 },
      })
    })
    await act(async () => { refuse({ ok: false, status: 404 }) })

    const fresh = document.querySelector('.desk-pane .shot img')
    expect(fresh).toBeTruthy()
    expect(fresh?.getAttribute('src')).not.toBe(first.getAttribute('src'))
    expect(document.querySelector('.desk-pane .verr')).toBeNull()
    expect(deliveries.byPath(path)?.missing).toBe(false)
  })

  it.each(['text', 'sniff'])('keeps a replacement delivery present after an earlier %s read returns 404', async (kind) => {
    const path = kind === 'text' ? '/w/out/notes.md' : '/w/out/content.bin'
    const deliver = (at: number) => deliveries.record(deliveries.SESSION, at, {
      raven_delivery: { files: [{ path }], delivered_at: at },
    })
    let answer: (value: { ok: boolean; status: number }) => void = () => {}
    vi.stubGlobal('fetch', () => new Promise((resolve) => { answer = resolve }))
    deliver(1000)
    const file = workspace.makeFile(path)
    const pending = kind === 'text' ? workspace.loadFileText(file) : workspace.sniffFile(file)
    deliver(2000)
    answer({ ok: false, status: 404 })
    await pending
    expect(deliveries.byPath(path)?.when).toBe(2000)
    expect(deliveries.byPath(path)?.missing).toBe(false)
  })

  it.each(['text', 'sniff'])('marks the original %s delivery missing after an unrelated delivery', async (kind) => {
    const path = kind === 'text' ? '/w/out/notes.md' : '/w/out/content.bin'
    deliveries.record(deliveries.SESSION, 1, {
      raven_delivery: { files: [{ path }], delivered_at: 1000 },
    })
    let answer: (value: { ok: boolean; status: number }) => void = () => {}
    vi.stubGlobal('fetch', () => new Promise((resolve) => { answer = resolve }))
    const file = workspace.makeFile(path)
    const pending = kind === 'text' ? workspace.loadFileText(file) : workspace.sniffFile(file)
    deliveries.record(deliveries.SESSION, 2, {
      raven_delivery: { files: [{ path: '/w/out/unrelated.png' }], delivered_at: 2000 },
    })
    answer({ ok: false, status: 404 })
    await pending
    expect(deliveries.byPath(path)?.missing).toBe(true)
    expect(deliveries.byPath('/w/out/unrelated.png')?.missing).toBe(false)
  })

  it('still marks a probed file missing when only another path was delivered', async () => {
    const path = '/w/out/missing.png'
    deliveries.record(deliveries.SESSION, 1, {
      raven_delivery: { files: [{ path }], delivered_at: 1000 },
    })
    let refuse: (value: { ok: boolean; status: number }) => void = () => {}
    vi.stubGlobal('fetch', () => new Promise((resolve) => { refuse = resolve }))
    const pending = workspace.probeDeliveryMissing(path)
    deliveries.record(deliveries.SESSION, 2, {
      raven_delivery: { files: [{ path: '/w/out/other.png' }], delivered_at: 2000 },
    })
    refuse({ ok: false, status: 404 })
    await pending
    expect(deliveries.byPath(path)?.missing).toBe(true)
    expect(deliveries.byPath('/w/out/other.png')?.missing).toBe(false)
  })
})

/* happy-dom lays nothing out, so the geometry the gesture reads is stubbed at
   the one seam it crosses: the grid's rect. Slot arithmetic is pure
   (drag.test.ts); this is the wiring from a pointer to the store. */
describe('dragging a pane by its header', () => {
  /* The rect spy patches Element.prototype; scoped restore so no sibling suite
     inherits an 800x600 world. */
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  const rect = { left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600, x: 0, y: 0, toJSON: () => ({}) } as DOMRect

  const pointer = (type: string, target: EventTarget, x: number, y: number): void => {
    const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y, button: 0 })
    Object.defineProperty(event, 'pointerId', { value: 7 })
    target.dispatchEvent(event)
  }

  const twoPanes = async (): Promise<void> => {
    render(<DeskSurface />)
    await act(async () => {
      desk.openDeskFile('/workspace/a.ts')
      desk.openDeskFile('/workspace/b.ts')
    })
  }

  const ids = (): string[] => desk.get().panes.map((pane) => pane.id)

  it('turns the stack sideways when a pane is dropped at the left edge', async () => {
    await twoPanes()
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(rect)
    const header = document.querySelectorAll('.desk-pane > header')[1] as HTMLElement

    await act(async () => {
      pointer('pointerdown', header, 400, 450)
      pointer('pointermove', window, 100, 450)
    })
    /* Lifted, and the drop indicator shows the slot the drop would take. */
    expect(document.querySelector('.desk-grid')!.getAttribute('data-dragging')).toBe('true')
    expect(document.querySelector('.desk-drop')).toBeTruthy()
    await act(async () => {
      pointer('pointerup', window, 100, 450)
    })

    expect(ids()).toEqual(['file:/workspace/b.ts', 'file:/workspace/a.ts'])
    expect(desk.get().duo).toBe('cols')
    const grid = document.querySelector('.desk-grid') as HTMLElement
    expect(grid.getAttribute('data-duo')).toBe('cols')
    expect(grid.getAttribute('data-dragging')).toBeNull()
    expect(document.querySelector('.desk-drop')).toBeNull()
    /* The pair's seam is now the column split, one divider either way. */
    expect(document.querySelector('.desk-divider.column')).toBeTruthy()
    expect(document.querySelector('.desk-divider.row')).toBeNull()
  })

  it('trades the pair when a pane is dropped on the other one', async () => {
    await twoPanes()
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(rect)
    const header = document.querySelectorAll('.desk-pane > header')[0] as HTMLElement

    await act(async () => {
      pointer('pointerdown', header, 400, 150)
      pointer('pointermove', window, 400, 450)
      pointer('pointerup', window, 400, 450)
    })

    expect(ids()).toEqual(['file:/workspace/b.ts', 'file:/workspace/a.ts'])
    expect(desk.get().duo).toBe('rows')
  })

  it('keeps a short header press as a click', async () => {
    await twoPanes()
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(rect)
    const header = document.querySelectorAll('.desk-pane > header')[0] as HTMLElement

    await act(async () => {
      pointer('pointerdown', header, 400, 150)
      pointer('pointermove', window, 402, 152)
    })
    /* Mid-gesture, which is the only place the slack is observable: a lift that
       happened and settled back leaves the same desk as one that never did. */
    expect(document.querySelector('.desk-grid')!.getAttribute('data-dragging')).toBeNull()
    expect(document.querySelector('.desk-drop')).toBeNull()
    await act(async () => {
      pointer('pointerup', window, 402, 152)
    })

    expect(ids()).toEqual(['file:/workspace/a.ts', 'file:/workspace/b.ts'])
  })

  it('refuses the gesture where the desk shows one pane at a time', async () => {
    /* page.css collapses the grid below 840px: only the active pane is
       displayed and the dividers are gone. A drag there lifted the visible
       pane over a phantom grid and silently rewrote an arrangement the reader
       could not see -- they learned their desk was turned sideways the next
       time they widened the window. The guard reads the CSS's own outcome
       (computed display), which is what this stands in for: happy-dom loads
       no stylesheet, so the collapse is expressed directly. */
    await twoPanes()
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(rect)
    const grid = document.querySelector('.desk-grid') as HTMLElement
    const panes = document.querySelectorAll<HTMLElement>('.desk-pane')
    ;(panes[0] as HTMLElement).style.display = 'none'
    const header = document.querySelectorAll('.desk-pane > header')[1] as HTMLElement

    await act(async () => {
      pointer('pointerdown', header, 400, 450)
      pointer('pointermove', window, 100, 450)
      pointer('pointerup', window, 100, 450)
    })

    expect(grid.getAttribute('data-dragging')).toBeNull()
    expect(ids()).toEqual(['file:/workspace/a.ts', 'file:/workspace/b.ts'])
    expect(desk.get().duo).toBe('rows')
  })

  it('does not let the last drop\'s cleanup strip the lift off a re-grabbed pane', async () => {
    /* settleDrag schedules a per-pane cleanup; grabbed again inside that
       window, the stale timer fired mid-gesture and removed the lift -- the
       pane in hand lost its z-index and painted UNDER the sibling it was being
       dragged across, until yet another drag put the class back. */
    vi.useFakeTimers()
    try {
      await twoPanes()
      vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(rect)
      const headers = (): NodeListOf<HTMLElement> => document.querySelectorAll('.desk-pane > header')

      await act(async () => {
        pointer('pointerdown', headers()[0] as HTMLElement, 400, 150)
        pointer('pointermove', window, 400, 450)
        pointer('pointerup', window, 400, 450)
      })
      /* Re-grab the same pane (now second) ~0ms after the drop, well inside
         the settle window, and hold it lifted while the old timer comes due. */
      await act(async () => {
        pointer('pointerdown', headers()[1] as HTMLElement, 400, 450)
        pointer('pointermove', window, 400, 300)
      })
      const held = document.querySelector('.desk-pane-lift') as HTMLElement
      expect(held).toBeTruthy()
      await act(async () => {
        vi.advanceTimersByTime(1000)
      })

      expect(held.classList.contains('desk-pane-lift')).toBe(true)
      await act(async () => {
        pointer('pointerup', window, 400, 300)
      })
    } finally {
      vi.useRealTimers()
    }
  })

  it('does not lift a pane from a press on a disabled wrapped control in its header', async () => {
    /* The stop button of a running task is wrapped in TipWrap because pointer
       events skip disabled buttons; with the button disabled the press lands
       on the wrapper span, which used to miss the button check and lift the
       pane out from under the reader. */
    setSources({ tasks: { ...stubTasks(), stop: () => new Promise<boolean>(() => {}) } })
    const row: TaskRow = { ...taskRow('t1'), status: 'running' }
    render(<DeskSurface />)
    await act(async () => {
      desk.openDeskTask(row)
      desk.openDeskFile('/workspace/a.ts')
    })
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(rect)
    const before = ids()
    const wrap = document.querySelector('.desk-pane > header .tip-wrap') as HTMLElement
    const stop = wrap.querySelector('button.tkhalt') as HTMLButtonElement
    expect(stop).toBeTruthy()
    await act(async () => { fireEvent.click(stop) })
    expect(stop.disabled).toBe(true)

    await act(async () => {
      pointer('pointerdown', wrap, 400, 150)
      pointer('pointermove', window, 400, 450)
    })
    expect(document.querySelector('.desk-grid')!.getAttribute('data-dragging')).toBeNull()
    expect(document.querySelector('.desk-drop')).toBeNull()
    await act(async () => {
      pointer('pointerup', window, 400, 450)
    })

    expect(ids()).toEqual(before)
    expect(desk.get().duo).toBe('rows')
  })

  it('puts everything back on Escape', async () => {
    await twoPanes()
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(rect)
    const header = document.querySelectorAll('.desk-pane > header')[1] as HTMLElement

    await act(async () => {
      pointer('pointerdown', header, 400, 450)
      pointer('pointermove', window, 100, 450)
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    })

    expect(ids()).toEqual(['file:/workspace/a.ts', 'file:/workspace/b.ts'])
    expect(desk.get().duo).toBe('rows')
    expect(document.querySelector('.desk-grid')!.getAttribute('data-dragging')).toBeNull()
  })
})


/* What the launcher says while the desk is down.
 *
 * Two channels, because the two things it has to report are not the same kind
 * of thing: work still running is a state with no useful count, and things
 * arrived is a count that stops when they are read. So one loops inside the
 * glyph and the other sits on the corner and pops once. */
describe('the collapsed launcher', () => {
  const btn = (): HTMLElement => document.querySelector('.desk-follow-toggle') as HTMLElement
  const count = (): string | null => btn().querySelector('.desk-count')?.textContent ?? null
  const popped = (): boolean => btn().querySelector('.desk-count')?.hasAttribute('data-pop') ?? false
  const deliver = async (...paths: string[]): Promise<void> => {
    await act(async () => {
      deliveries.record(deliveries.SESSION, 1, manifest(paths.map((path) => ({ path, name: path.split('/').pop() }))))
    })
  }

  beforeEach(() => {
    agentRows = []
    taskRows = []
    tasksStore.reset()
    /* The agents store files its lists under the open conversation and drops an
       answer for any other, so the harness has to be in one. */
    setCurrent('s1')
    setSources({
      subagents: { list: async () => [], instances: async () => ({ rows: agentRows, pendingHandoff: 0 }) },
      tasks: stubTasks(),
    })
  })

  afterEach(() => {
    agents.reset()
    setCurrent(null)
  })

  it('says nothing at all when there is nothing to say', async () => {
    render(<DeskFollowToggle />)
    await act(async () => {
      /* Down because the reader put it down. An unstated down with content
         on the desk is what the open fallback lifts, and the launcher only
         exists while the desk is down. */
      desk.set({ paletteOpen: true })
      desk.toggleDesk()
    })

    expect(count()).toBeNull()
    expect(btn().hasAttribute('data-working')).toBe(false)
    expect(btn().getAttribute('aria-label')).toBe('gui.workspace')
  })

  /* The case the count-based version could not report: collapsed on the shelf,
     a file is delivered, and the tab the reader left in front is exactly the
     one that was exempt from being counted. */
  it('counts what lands while the desk is down, including on the tab it was left on', async () => {
    render(<DeskFollowToggle />)
    await act(async () => {
      /* Down because the reader put it down. An unstated down with content
         on the desk is what the open fallback lifts, and the launcher only
         exists while the desk is down. */
      desk.set({ paletteOpen: true, tab: 'deliverables' })
      desk.toggleDesk()
    })

    await deliver('/w/a.md', '/w/b.md')

    expect(count()).toBe('2')
    expect(btn().getAttribute('aria-label')).toContain('gui.ws.unseen_tab')
  })

  /* The bubble is an event, so it plays once and only upward. A number that
     drops is the reader having just read something, and announcing that with
     the same flourish as an arrival is the page reporting news they made. */
  it('pops when the number grows and holds still when it shrinks', async () => {
    render(<DeskFollowToggle />)
    await act(async () => {
      /* Down because the reader put it down. An unstated down with content
         on the desk is what the open fallback lifts, and the launcher only
         exists while the desk is down. */
      desk.set({ paletteOpen: true, tab: 'diff' })
      desk.toggleDesk()
    })

    await deliver('/w/a.md', '/w/b.md')
    expect(count()).toBe('2')
    expect(popped()).toBe(true)

    await act(async () => { desk.readItem('deliverables', '/w/a.md') })
    expect(count()).toBe('1')
    expect(popped()).toBe(false)
  })

  /* Still going is a state, not a count: three running and one running ask the
     same thing of the reader, so this channel carries no number. */
  it('breathes while a delegated run is going, and stops when it ends', async () => {
    render(<DeskFollowToggle />)
    await act(async () => {
      /* Down because the reader put it down. An unstated down with content
         on the desk is what the open fallback lifts, and the launcher only
         exists while the desk is down. */
      desk.set({ paletteOpen: true, tab: 'tasks' })
      desk.toggleDesk()
    })

    agentRows = [{ sessionKey: 's1', agent: 'hermes', handle: 'h1', kind: 'cli', status: 'running' }]
    await act(async () => { await agents.refreshInstances(true) })

    expect(btn().hasAttribute('data-working')).toBe(true)
    expect(btn().getAttribute('aria-label')).toContain('gui.ws.agents_working')

    agentRows = [{ sessionKey: 's1', agent: 'hermes', handle: 'h1', kind: 'cli', status: 'done' }]
    await act(async () => { await agents.refreshInstances(true) })

    expect(btn().hasAttribute('data-working')).toBe(false)
    expect(btn().getAttribute('aria-label')).not.toContain('gui.ws.agents_working')
  })

  /* Both at once, which is the point of them being separate channels. */
  it('carries both signals without either displacing the other', async () => {
    render(<DeskFollowToggle />)
    await act(async () => {
      /* Down because the reader put it down. An unstated down with content
         on the desk is what the open fallback lifts, and the launcher only
         exists while the desk is down. */
      desk.set({ paletteOpen: true, tab: 'diff' })
      desk.toggleDesk()
    })

    agentRows = [{ sessionKey: 's1', agent: 'hermes', handle: 'h1', kind: 'cli', status: 'running' }]
    await act(async () => { await agents.refreshInstances(true) })
    taskRows = [taskRow('t1')]
    await act(async () => { await tasksStore.refresh() })
    await deliver('/w/a.md')

    expect(btn().hasAttribute('data-working')).toBe(true)
    /* The delivery and the task: one unread thing on each of two tabs. The
       running instance is the other signal, and it carries no number -- it is
       what `data-working` says. */
    expect(count()).toBe('2')
    const name = btn().getAttribute('aria-label') || ''
    expect(name).toContain('gui.ws.unseen_tab')
    expect(name).toContain('gui.ws.agents_working')
  })

  /* The strip says it better while it is up: three numbers against three tabs
     rather than one sum on the button that puts them away. */
  it('leaves the counting to the tabs while the palette is up, and keeps the motion', async () => {
    render(<DeskFollowToggle />)
    await act(async () => { desk.set({ paletteOpen: true, tab: 'diff' }) })
    await deliver('/w/a.md')
    agentRows = [{ sessionKey: 's1', agent: 'hermes', handle: 'h1', kind: 'cli', status: 'running' }]
    await act(async () => { await agents.refreshInstances(true) })
    taskRows = [taskRow('t1')]
    await act(async () => { await tasksStore.refresh() })

    expect(count()).toBeNull()
    /* Nothing in the strip reports a run still going, so this one stays. */
    expect(btn().hasAttribute('data-working')).toBe(true)

    await act(async () => {
      /* Down because the reader put it down. An unstated down with content
         on the desk is what the open fallback lifts, and the launcher only
         exists while the desk is down. */
      desk.set({ paletteOpen: true })
      desk.toggleDesk()
    })
    expect(count()).toBe('2')
  })

  /* One number, one home: with another tab up the tasks tab's badge carries
     the running count, so the chip must not repeat it an inch above. On the
     tasks tab itself that badge goes quiet, which is what keeps the chip
     saying it there. */
  it('leaves the running count to the tasks tab\'s badge while another tab is up', async () => {
    render(<DeskFollowToggle />)
    taskRows = [taskRow('t1'), taskRow('t2')]
    await act(async () => { await tasksStore.refresh() })
    const live = (): string => btn().querySelector('.desk-live')?.textContent ?? ''

    expect(live()).toBe('gui.ws.tasks_running_tab {"n":2}')

    await act(async () => { desk.set({ paletteOpen: true, tab: 'diff' }) })
    expect(live()).toBe('')
    expect(btn().getAttribute('aria-label')).not.toContain('gui.ws.tasks_running_tab')

    await act(async () => { desk.set({ tab: 'tasks' }) })
    expect(live()).toBe('gui.ws.tasks_running_tab {"n":2}')
    expect(btn().getAttribute('aria-label')).toContain('gui.ws.tasks_running_tab {"n":2}')
  })

  /* The chip says the session's state with the palette up or down: how many
     tasks still run, in words, and how many groups wait on the reader. */
  it('says how many tasks run, and drops the words when none do', async () => {
    render(<DeskFollowToggle />)
    taskRows = [taskRow('t1'), taskRow('t2')]
    await act(async () => { await tasksStore.refresh() })

    expect(btn().querySelector('.desk-live')?.textContent).toBe('gui.ws.tasks_running_tab {"n":2}')
    expect(btn().getAttribute('aria-label')).toContain('gui.ws.tasks_running_tab {"n":2}')

    taskRows = [{ ...taskRow('t1'), status: 'completed' }, { ...taskRow('t2'), status: 'completed' }]
    await act(async () => { await tasksStore.refresh() })

    expect(btn().querySelector('.desk-live')).toBeNull()
    expect(btn().getAttribute('aria-label')).not.toContain('gui.ws.tasks_running_tab')
  })

  it('counts the groups that wait on the reader, palette up or down', async () => {
    const group = (id: string, status: 'needs_you' | 'idle') => ({
      id, title: id, summary: '', status, created_at: 1, updated_at: 1, steps: [],
    })
    render(<DeskFollowToggle />)
    await act(async () => { desk.set({ paletteOpen: true, tab: 'tasks' }) })
    await act(async () => {
      setSources({
        tasks: {
          ...stubTasks(),
          board: async () => ({ board: { version: 1, groups: [], unassigned: [] }, change_seq: 1, lineage: {} }),
        },
      })
      await tasksStore.refreshBoard()
      tasksStore.onBoardUpdated({
        session_key: 's1', change_seq: 2, removed_groups: [],
        upserted_groups: [group('a', 'needs_you'), group('b', 'idle'), group('c', 'needs_you')],
      })
    })

    expect(btn().querySelector('.desk-ask')?.textContent).toBe('2')
    expect(btn().getAttribute('aria-label')).toContain('gui.ws.needs_you_n {"n":2}')
  })

  /* Nothing of the desk is over a fullscreen pane, so there is nothing there to
     badge either. */
  it('leaves with the rest of the desk when a pane goes fullscreen', async () => {
    render(<DeskFollowToggle />)
    await deliver('/w/a.md')
    await act(async () => {
      desk.openDeskFile('/w/b.md')
      desk.toggleSolo('file:/w/b.md')
    })

    expect(document.querySelector('.desk-follow-toggle')).toBeNull()
  })
})

describe('a pane headed by an instance', () => {
  beforeEach(() => {
    agentRows = []
    taskRows = []
    tasksStore.reset()
    setCurrent('s1')
    setSources({
      subagents: { list: async () => [], instances: async () => ({ rows: agentRows, pendingHandoff: 0 }) },
      tasks: stubTasks(),
    })
  })

  afterEach(() => {
    agents.reset()
    setCurrent(null)
  })

  it('follows the instance list, so a name that arrives late still lands', async () => {
    /* An instance the reader started themselves has no name until its first
       message does. The pane opens before that, and it used to be headed by the
       snapshot the desk stored on the way in -- so it kept the handle forever
       while the composer, which re-reads the list, had already started
       addressing it by name. */
    const row: InstanceRow = { sessionKey: 's1', agent: 'raven', handle: 'raven-f4f31a', kind: 'cli', status: 'running' }
    agentRows = [row]
    render(<DeskSurface />)
    await act(async () => { await agents.refreshInstances(true) })
    await act(async () => { desk.openDeskAgent(row) })

    expect(document.querySelector('.desk-pane header b')?.textContent).toBe('raven-f4f31a')

    agentRows = [{ ...row, title: '用一句话说明为什么天空是蓝色的' }]
    await act(async () => { await agents.refreshInstances(true) })

    expect(document.querySelector('.desk-pane header b')?.textContent).toBe('用一句话说明为什么天空是蓝色的')
  })

  it('keeps its heading when the list drops the row', async () => {
    /* A forgotten instance's window must not lose its name. */
    const row: InstanceRow = { sessionKey: 's1', agent: 'raven', handle: 'h9', kind: 'cli', status: 'done', title: '做一版 PPT' }
    agentRows = [row]
    render(<DeskSurface />)
    await act(async () => { await agents.refreshInstances(true) })
    await act(async () => { desk.openDeskAgent(row) })
    expect(document.querySelector('.desk-pane header b')?.textContent).toBe('做一版 PPT')

    agentRows = []
    taskRows = []
    tasksStore.reset()
    await act(async () => { await agents.refreshInstances(true) })

    expect(document.querySelector('.desk-pane header b')?.textContent).toBe('做一版 PPT')
  })
})

describe("a task pane's header icon", () => {
  beforeEach(() => {
    taskRows = []
    tasksStore.reset()
    setCurrent('s1')
    setSources({ tasks: stubTasks() })
  })

  afterEach(() => { setCurrent(null) })

  /* The robot mark, not the two-box graph mark the tab wears: a task pane is
     a delegated run, the same as a live agent conversation's pane, and the
     header should say so rather than repeat the tab it opened from. */
  it('wears the agent glyph, not the tab\'s own graph glyph', async () => {
    const row = taskRow('t1')
    taskRows = [row]
    render(<DeskSurface />)
    await act(async () => { desk.openDeskTask(row) })

    const icon = document.querySelector('.desk-pane header svg')
    expect(icon?.innerHTML).toContain('M9 12h.01M15 12h.01M12 7V4M9 18v2M15 18v2')
    expect(icon?.innerHTML).not.toContain('M7 11.5v4a2 2 0 0 0 2 2h4.5')
  })
})

/* The pane's header is the one place a pane is named: the content portals
   what it knows into it, and draws no bar of its own under it. */
describe('a pane named once, in its header', () => {
  const node = (over: Partial<TaskNode> & Pick<TaskNode, 'node_id' | 'status'>): TaskNode => ({
    agent: 'raven', node_summary: null, instance: null, depends_on: [], started_at: null, ended_at: null,
    error: null, tokens_in: null, tokens_out: null, tool_call_count: null,
    has_output: null, prompt_template: null, files: [],
    ...over,
  })

  beforeEach(() => {
    taskRows = []
    tasksStore.reset()
    setCurrent('s1')
    setSources({ tasks: stubTasks() })
  })

  afterEach(() => { setCurrent(null) })

  const titles = (): string[] => [...document.querySelectorAll('.desk-pane .pane-head-title')].map((b) => b.textContent || '')

  it('heads a file with its base name and folder, with no path bar in the body', async () => {
    render(<DeskSurface />)
    await act(async () => { desk.openDeskFile('/w/docs/a.md') })
    const pane = document.querySelector('.desk-pane') as HTMLElement
    expect(titles()).toEqual(['a.md'])
    expect(pane.querySelector('header .pane-head-meta')?.textContent).toBe('/w/docs/')
    expect(pane.querySelector('header [aria-label="gui.ws.reveal_finder"]')).toBeTruthy()
    expect(pane.querySelector('.desk-pane-body .fbar')).toBeNull()
  })

  it('heads a change with its name, folder and counts, with no path bar in the body', async () => {
    render(<DeskSurface />)
    await act(async () => {
      desk.openDeskDiff({ key: 'k', dir: 'src/', name: 'x.ts', kind: 'edit', add: 3, del: 1, turn: 2, open: false,
        hunks: [{ rows: [['add', 'y', null, 1]] }] as WsChange['hunks'] })
    })
    const pane = document.querySelector('.desk-pane') as HTMLElement
    expect(titles()).toEqual(['x.ts'])
    expect(pane.querySelector('header .pane-head-meta')?.textContent).toBe('src/+3 −1')
    expect(pane.querySelector('.desk-pane-body .fbar')).toBeNull()
  })

  it('reads a picked node as a step of its task, and backs out by the crumb', async () => {
    const row = { ...taskRow('t1'), kind: 'dag' as const, task_summary: 'Ship the release',
      nodes: [
        node({ node_id: 'survey', status: 'completed' }),
        node({ node_id: 'draft', node_summary: 'Draft the notes', status: 'completed' }),
      ] }
    taskRows = [row]
    render(<DeskSurface />)
    await act(async () => { desk.openDeskTask(row) })
    expect(titles()).toEqual(['Ship the release'])
    await act(async () => { tasksStore.pickNode('task:dag:t1', 'draft') })

    const head = document.querySelector('.desk-pane > header') as HTMLElement
    expect(titles()).toEqual(['Draft the notes'])
    expect(head.querySelector('.pane-head-crumb')?.textContent).toBe('Ship the release')
    expect(head.querySelector('.pane-head-back')).toBeTruthy()
    expect(head.querySelector('.pane-head-glyph')).toBeNull()
    expect(head.querySelectorAll('.pane-head-seg [role="tab"]')).toHaveLength(2)
    expect(document.querySelector('.desk-pane-body .tkcard')?.textContent).not.toContain('Draft the notes')

    await act(async () => { (head.querySelector('.pane-head-crumb') as HTMLElement).click() })
    expect(titles()).toEqual(['Ship the release'])
    expect(head.querySelector('.pane-head-crumb')).toBeNull()
  })

  it('names a single spawn once, not as its task and again as its one node', async () => {
    const row = { ...taskRow('t2'), task_summary: 'Rewrite the report',
      nodes: [node({ node_id: 't2', node_summary: 'Rewrite the report', status: 'running' })] }
    taskRows = [row]
    render(<DeskSurface />)
    await act(async () => {
      desk.openDeskTask(row)
      tasksStore.pickNode('task:spawn:t2', 't2')
    })
    const head = document.querySelector('.desk-pane > header') as HTMLElement
    expect(head.textContent?.split('Rewrite the report')).toHaveLength(2)
    expect(head.querySelector('.pane-head-crumb')).toBeNull()
    expect(head.querySelector('.pane-head-back')).toBeTruthy()
  })

  it('offers stop on a running node, for the whole run on a graph, and not on a finished one', async () => {
    const row = { ...taskRow('t3'), kind: 'dag' as const, nodes: [
      node({ node_id: 'a', status: 'completed' }),
      node({ node_id: 'b', status: 'running' }),
    ] }
    taskRows = [row]
    render(<DeskSurface />)
    await act(async () => { desk.openDeskTask(row) })
    const head = document.querySelector('.desk-pane > header') as HTMLElement
    expect(head.querySelector('.tkhalt')?.getAttribute('aria-label')).toBe('gui.tasks.stop_title')

    await act(async () => { tasksStore.pickNode('task:dag:t3', 'b') })
    expect(head.querySelector('.tkhalt')?.getAttribute('aria-label')).toBe('gui.tasks.stop_title')
    await act(async () => { tasksStore.pickNode('task:dag:t3', 'a') })
    expect(head.querySelector('.tkhalt')).toBeNull()
  })

  it('moves the pane when the press lands on the title the content drew', async () => {
    render(<DeskSurface />)
    await act(async () => {
      desk.openDeskFile('/workspace/a.ts')
      desk.openDeskFile('/workspace/b.ts')
    })
    const rect = { left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(rect)
    const pointer = (type: string, target: EventTarget, x: number, y: number): void => {
      const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y, button: 0 })
      Object.defineProperty(event, 'pointerId', { value: 7 })
      target.dispatchEvent(event)
    }
    const title = document.querySelectorAll('.desk-pane .pane-head-title')[0] as HTMLElement
    await act(async () => {
      pointer('pointerdown', title, 400, 150)
      pointer('pointermove', window, 400, 450)
    })
    expect(document.querySelector('.desk-grid')!.getAttribute('data-dragging')).toBe('true')
    await act(async () => { pointer('pointerup', window, 400, 450) })
    expect(desk.get().panes.map((pane) => pane.id)).toEqual(['file:/workspace/b.ts', 'file:/workspace/a.ts'])
    vi.restoreAllMocks()
  })
})


describe('opening a running subagent from its waiting-row orb', () => {
  const node = (over: Partial<TaskNode> & Pick<TaskNode, 'node_id' | 'status'>): TaskNode => ({
    agent: 'raven', node_summary: null, instance: null, depends_on: [], started_at: 1000, ended_at: null,
    error: null, tokens_in: null, tokens_out: null, tool_call_count: null,
    has_output: null, prompt_template: null, files: [],
    ...over,
  })
  const record = (word: string): NodeRecord => ({
    dispatch: `dispatch ${word}`,
    steps: [{ kind: 'say', text: word }],
    answer: `answer ${word}`,
    outputTruncated: false,
    messages: [{ role: 'user', text: `dispatch ${word}` }, { role: 'assistant', text: `answer ${word}` }],
  })
  const records: Record<string, NodeRecord> = {
    'spawn-1': record('spawn'),
    draft: record('draft'),
    render: record('render'),
  }
  const rows = new Map<string, TaskRow>()
  const orbs: SubagentOrb[] = [
    { key: 'spawn-1', name: 'Raven-Code', preset: null, own: true, startedAt: 1000, kind: 'spawn', rowId: 'spawn-1', nodeId: 'spawn-1' },
    { key: 'run-1:draft', name: 'Codex', preset: 'codex', own: false, startedAt: 1000, kind: 'dag', rowId: 'run-1', nodeId: 'draft' },
    { key: 'run-1:render', name: 'Raven-PPT', preset: null, own: true, startedAt: 1000, kind: 'dag', rowId: 'run-1', nodeId: 'render' },
  ]
  const settle = async (): Promise<void> => {
    await Promise.resolve()
    await Promise.resolve()
    await new Promise((resolve) => setTimeout(resolve, 0))
  }
  const orbButton = (key: string): HTMLButtonElement => document.querySelector<HTMLButtonElement>(`.cp-orb[data-key="${key}"]`)!
  const activePane = (): HTMLElement | null => document.querySelector<HTMLElement>('.desk-pane[data-active="true"]')
  const title = (): string | undefined => activePane()?.querySelector('.pane-head-title')?.textContent ?? undefined
  const meta = (): string => activePane()?.querySelector('.pane-head-meta')?.textContent ?? ''
  const recordText = (): string => activePane()?.querySelector('.tkrecord')?.textContent ?? ''

  beforeEach(() => {
    installWsPane()
    tasksStore.reset()
    rows.clear()
    rows.set('spawn:spawn-1', {
      ...taskRow('spawn-1'), task_summary: 'Clear the stale build cache', status: 'running', agent: 'Raven-Code',
      nodes: [node({ node_id: 'spawn-1', agent: 'Raven-Code', node_summary: 'Clear the stale build cache', status: 'running' })],
    })
    rows.set('dag:run-1', {
      ...taskRow('run-1'), kind: 'dag', task_summary: 'Ship the release', status: 'running', agent: null,
      nodes: [
        node({ node_id: 'draft', agent: 'Codex', node_summary: 'Draft the notes', status: 'running' }),
        node({ node_id: 'render', agent: 'Raven-PPT', node_summary: 'Render the deck', status: 'completed', ended_at: 2000 }),
      ],
    })
    setSources({
      tasks: {
        ...stubTasks(),
        node: async (_row, picked) => records[picked.node_id]!,
        openNode: (ref) => {
          const found = rows.get(`${ref.kind}:${ref.rowId}`)
          if (!found) return false
          desk.openDeskTaskNode(found, ref.nodeId)
          return true
        },
      },
      transcript: {
        clean: (x: unknown) => String(x ?? ''),
        okOf: () => true,
        stagePaint: (box, ctx) => {
          box.textContent = ((ctx?.messages ?? []) as Array<{ text?: string }>).map((m) => m.text ?? '').join(' | ')
        },
      },
    })
    const rectOf = (left: number, right: number) =>
      ({ left, right, width: right - left, top: 0, bottom: 20, height: 20, x: left, y: 0, toJSON: () => ({}) })
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      return (this.classList.contains('cp-orbs') ? rectOf(0, 0) : rectOf(0, 600)) as DOMRect
    })
    vi.stubGlobal('ResizeObserver', class { observe(): void {} disconnect(): void {} })
  })

  it('opens the task pane at the node each orb names, showing that agent and its record', async () => {
    render(<><SubagentOrbs orbs={orbs} /><DeskSurface /></>)

    await act(async () => { fireEvent.click(orbButton('spawn-1')); await settle() })
    expect(title()).toBe('Clear the stale build cache')
    expect(meta()).toContain('Raven-Code')
    expect(meta()).toContain('gui.tasks.node_st_running')
    expect(recordText()).toContain('answer spawn')

    await act(async () => { fireEvent.click(orbButton('run-1:draft')); await settle() })
    expect(title()).toBe('Draft the notes')
    expect(meta()).toContain('Codex')
    expect(recordText()).toContain('answer draft')
    expect(recordText()).not.toContain('answer render')

    await act(async () => { fireEvent.click(orbButton('run-1:render')); await settle() })
    expect(title()).toBe('Render the deck')
    expect(meta()).toContain('Raven-PPT')
    expect(meta()).toContain('gui.tasks.node_st_completed')
    expect(recordText()).toContain('answer render')
    expect(recordText()).not.toContain('answer draft')
  })

  it('closes the opened pane with its close button, and Escape retreats node then pane', async () => {
    render(<><SubagentOrbs orbs={orbs} /><DeskSurface /></>)

    await act(async () => { fireEvent.click(orbButton('run-1:draft')); await settle() })
    expect(document.querySelectorAll('.desk-pane')).toHaveLength(1)
    await act(async () => { fireEvent.click(activePane()!.querySelector('.desk-pane-close')!) })
    expect(document.querySelectorAll('.desk-pane')).toHaveLength(0)

    await act(async () => { fireEvent.click(orbButton('run-1:draft')); await settle() })
    expect(title()).toBe('Draft the notes')
    expect(escapeOrder.dispatch()).toBe(true)
    expect(document.querySelectorAll('.desk-pane')).toHaveLength(1)
    expect(title()).toBe('Ship the release')
    expect(escapeOrder.dispatch()).toBe(true)
    expect(document.querySelectorAll('.desk-pane')).toHaveLength(0)
  })
})
