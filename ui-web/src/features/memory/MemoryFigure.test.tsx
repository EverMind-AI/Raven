// @vitest-environment happy-dom
/* The letter figure's canvas wrapper: when it animates, when it holds still,
   and what it re-reads. happy-dom has no 2D context or layout, so the canvas,
   the frame queue and the media query are stood in for here. */
import { act, cleanup, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as page from '../../state/page'
import * as settingsDialog from '../../state/settings'
import { FigureEngine } from './figure'
import { MemoryFigure } from './MemoryFigure'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const root = document.documentElement
const MEMORY = 'memoryPage'

let queue: Map<number, FrameRequestCallback>
let nextId: number
let fillText: ReturnType<typeof vi.fn>
let clearRect: ReturnType<typeof vi.fn>
let fillStyles: string[]
let reduced: boolean
let motionQueries: Set<() => void>
let inkToken: string

function installContext(): void {
  const ctx = {
    fillText,
    clearRect,
    setTransform: vi.fn(),
    font: '',
    globalAlpha: 1,
    textBaseline: '',
    set fillStyle(v: string) {
      fillStyles.push(v)
    },
    get fillStyle() {
      return fillStyles[fillStyles.length - 1] ?? ''
    },
  }
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(
    (() => ctx) as unknown as HTMLCanvasElement['getContext'],
  )
}

function flush(at = 1000): void {
  const pending = [...queue.values()]
  queue.clear()
  act(() => {
    for (const cb of pending) cb(at)
  })
}

function setPage(id: string | null): void {
  act(() => {
    page.show(id as page.PageId | null)
  })
}

beforeEach(() => {
  queue = new Map()
  nextId = 1
  fillText = vi.fn()
  clearRect = vi.fn()
  fillStyles = []
  reduced = false
  motionQueries = new Set()
  inkToken = '#111111'
  root.removeAttribute('data-motion')
  root.removeAttribute('data-theme')
  installContext()
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
    const id = nextId++
    queue.set(id, cb)
    return id
  })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => {
    queue.delete(id)
  })
  vi.stubGlobal('matchMedia', () => ({
    get matches() {
      return reduced
    },
    addEventListener: (_type: string, fn: () => void) => motionQueries.add(fn),
    removeEventListener: (_type: string, fn: () => void) => motionQueries.delete(fn),
  }))
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      disconnect() {}
      unobserve() {}
    },
  )
  const real = window.getComputedStyle.bind(window)
  vi.spyOn(window, 'getComputedStyle').mockImplementation((el: Element) => {
    const style = real(el)
    return new Proxy(style, {
      get(target, prop) {
        if (prop === 'getPropertyValue') {
          return (name: string) => (name === '--memfig-ink' ? inkToken : '')
        }
        const v = Reflect.get(target, prop)
        return typeof v === 'function' ? v.bind(target) : v
      },
    })
  })
  vi.spyOn(page, 'get').mockImplementation(() => currentPage as page.PageId | null)
  vi.spyOn(page, 'show').mockImplementation((id) => {
    currentPage = id
    for (const fn of listeners) fn()
  })
  vi.spyOn(page, 'subscribe').mockImplementation((fn) => {
    listeners.add(fn)
    return () => listeners.delete(fn)
  })
})

let currentPage: string | null = null
const listeners = new Set<() => void>()

afterEach(() => {
  cleanup()
  settingsDialog._resetForTests()
  currentPage = null
  listeners.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  Object.defineProperty(document, 'hidden', { configurable: true, value: false })
})

function setReduced(next: boolean): void {
  reduced = next
  act(() => {
    for (const fn of [...motionQueries]) fn()
  })
}

function setHidden(hidden: boolean): void {
  Object.defineProperty(document, 'hidden', { configurable: true, value: hidden })
  act(() => {
    document.dispatchEvent(new Event('visibilitychange'))
  })
}

describe('MemoryFigure', () => {
  it('draws nothing and schedules nothing while another page is open', () => {
    page.show('knowledgePage')
    render(<MemoryFigure shape="helix" />)
    expect(queue.size).toBe(0)
    expect(fillText).not.toHaveBeenCalled()
  })

  it('animates only while the memory page is open and visible', () => {
    setPage(MEMORY)
    render(<MemoryFigure shape="helix" />)
    expect(queue.size).toBe(1)
    flush()
    expect(fillText).toHaveBeenCalled()

    setPage(null)
    expect(queue.size).toBe(0)
    fillText.mockClear()
    flush()
    expect(fillText).not.toHaveBeenCalled()

    setPage(MEMORY)
    expect(queue.size).toBe(1)
    setHidden(true)
    expect(queue.size).toBe(0)
    setHidden(false)
    expect(queue.size).toBe(1)
  })

  it('draws no hidden frame and freezes the animation clock while hidden', () => {
    let live = 1000
    vi.spyOn(performance, 'now').mockImplementation(() => live)
    const frame = vi.spyOn(FigureEngine.prototype, 'frame')
    setPage(MEMORY)
    const view = render(<MemoryFigure shape="helix" />)
    flush(1000)
    expect(frame.mock.calls.at(-1)?.[0]).toBe(1000)
    frame.mockClear()

    live = 1200
    setHidden(true)
    expect(queue.size).toBe(0)
    expect(frame).not.toHaveBeenCalled()

    live = 3000
    const morph = vi.spyOn(FigureEngine.prototype, 'morph')
    view.rerender(<MemoryFigure shape="cube" />)
    expect(morph).toHaveBeenCalledWith('cube', 1200)

    live = 5000
    setHidden(false)
    expect(queue.size).toBe(1)
    flush(5016)
    expect(frame).toHaveBeenCalled()
    expect(frame.mock.calls.at(-1)?.[0]).toBe(1216)
  })

  it('draws one still frame when motion is off', async () => {
    root.dataset.motion = 'off'
    setPage(MEMORY)
    render(<MemoryFigure shape="helix" />)
    expect(fillText).toHaveBeenCalled()
    expect(queue.size).toBe(0)
  })

  it('stops the loop and draws once when motion turns off while running', async () => {
    root.dataset.motion = 'on'
    setPage(MEMORY)
    render(<MemoryFigure shape="helix" />)
    expect(queue.size).toBe(1)
    fillText.mockClear()
    await act(async () => {
      root.dataset.motion = 'off'
      await Promise.resolve()
    })
    expect(queue.size).toBe(0)
    expect(fillText).toHaveBeenCalled()
  })

  it('honours prefers-reduced-motion', () => {
    reduced = true
    setPage(MEMORY)
    render(<MemoryFigure shape="helix" />)
    expect(fillText).toHaveBeenCalled()
    expect(queue.size).toBe(0)
  })

  it('stops the loop and draws one still frame when the system asks for reduced motion while running', () => {
    setPage(MEMORY)
    const view = render(<MemoryFigure shape="helix" />)
    expect(queue.size).toBe(1)
    fillText.mockClear()
    clearRect.mockClear()
    setReduced(true)
    expect(queue.size).toBe(0)
    expect(clearRect).toHaveBeenCalledTimes(1)
    expect(fillText).toHaveBeenCalled()

    setReduced(false)
    expect(queue.size).toBe(1)
    view.unmount()
    expect(motionQueries.size).toBe(0)
  })

  /* The settings dialog layers over the page without changing which page is
     open, and nobody can see a figure under it. */
  it('stops under the settings dialog and resumes without replaying the entry', () => {
    const enter = vi.spyOn(FigureEngine.prototype, 'enter')
    setPage(MEMORY)
    render(<MemoryFigure shape="helix" />)
    expect(queue.size).toBe(1)
    expect(enter).toHaveBeenCalledTimes(1)
    fillText.mockClear()

    act(() => settingsDialog.open())
    expect(queue.size).toBe(0)
    flush()
    expect(fillText).not.toHaveBeenCalled()

    act(() => settingsDialog.close())
    expect(queue.size).toBe(1)
    flush()
    expect(fillText).toHaveBeenCalled()
    expect(enter).toHaveBeenCalledTimes(1)
  })

  it('a still figure draws nothing under the settings dialog and redraws once it closes', () => {
    root.dataset.motion = 'off'
    setPage(MEMORY)
    const view = render(<MemoryFigure shape="helix" />)
    fillText.mockClear()

    act(() => settingsDialog.open())
    view.rerender(<MemoryFigure shape="cube" />)
    expect(fillText).not.toHaveBeenCalled()
    expect(queue.size).toBe(0)

    act(() => settingsDialog.close())
    expect(fillText).toHaveBeenCalled()
    expect(queue.size).toBe(0)
  })

  it('re-forms on a shape change without remounting', () => {
    const morph = vi.spyOn(FigureEngine.prototype, 'morph')
    setPage(MEMORY)
    const view = render(<MemoryFigure shape="helix" />)
    const canvas = view.container.querySelector('canvas')
    view.rerender(<MemoryFigure shape="cube" />)
    expect(view.container.querySelector('canvas')).toBe(canvas)
    expect(morph).toHaveBeenCalledWith('cube', expect.any(Number))
  })

  it('replays the entry when the page reopens', () => {
    const enter = vi.spyOn(FigureEngine.prototype, 'enter')
    setPage(MEMORY)
    render(<MemoryFigure shape="helix" />)
    expect(enter).toHaveBeenCalledTimes(1)
    setPage(null)
    setPage(MEMORY)
    expect(enter).toHaveBeenCalledTimes(2)
  })

  it('a still figure redraws on a shape change', () => {
    root.dataset.motion = 'off'
    setPage(MEMORY)
    const view = render(<MemoryFigure shape="helix" />)
    fillText.mockClear()
    view.rerender(<MemoryFigure shape="cube" />)
    expect(fillText).toHaveBeenCalled()
    expect(queue.size).toBe(0)
  })

  it('re-reads its colours on a theme change', async () => {
    setPage(MEMORY)
    render(<MemoryFigure shape="helix" />)
    flush()
    expect(fillStyles).toContain('#111111')
    inkToken = '#222222'
    await act(async () => {
      root.dataset.theme = 'light'
      await Promise.resolve()
    })
    fillStyles.length = 0
    flush(2000)
    expect(fillStyles).toContain('#222222')
    expect(fillStyles).not.toContain('#111111')
  })

  it('falls back to the spec colours when a token is empty', () => {
    inkToken = ''
    setPage(MEMORY)
    render(<MemoryFigure shape="helix" />)
    flush()
    expect(fillStyles).toContain('#FCF8EB')
  })

  /* The banner drops the figure's column on a narrow page; a canvas with no
     box is a figure nobody can see, and it must not keep the loop running. */
  it('stops while its box has no size, and resumes when it has one again', () => {
    let observed: (() => void) | null = null
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(cb: () => void) {
          observed = cb
        }
        observe() {}
        disconnect() {}
        unobserve() {}
      },
    )
    setPage(MEMORY)
    const view = render(<MemoryFigure shape="helix" />)
    const canvas = view.container.querySelector('canvas') as HTMLCanvasElement
    const box = (w: number, h: number): void => {
      Object.defineProperty(canvas, 'clientWidth', { configurable: true, value: w })
      Object.defineProperty(canvas, 'clientHeight', { configurable: true, value: h })
      act(() => observed!())
    }
    expect(queue.size).toBe(1)

    box(0, 0)
    expect(queue.size).toBe(0)
    fillText.mockClear()
    flush()
    expect(fillText).not.toHaveBeenCalled()

    box(420, 228)
    expect(queue.size).toBe(1)
    flush()
    expect(fillText).toHaveBeenCalled()
  })

  it('tolerates a canvas with no 2d context', () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(
      (() => null) as unknown as HTMLCanvasElement['getContext'],
    )
    setPage(MEMORY)
    const view = render(<MemoryFigure shape="helix" />)
    flush()
    expect(() => view.unmount()).not.toThrow()
  })
})
