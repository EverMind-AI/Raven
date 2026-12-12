// @vitest-environment happy-dom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import { SB_HIDE, SB_MIN, SB_PAD, hide, install, onResize, onScroll, show, sync, watchSettingsScrollbars } from './scrollbars'

/* A scroller is only its geometry as far as this module is concerned, and
   happy-dom lays nothing out, so the numbers are stated. Defaults: a 200px
   viewport over 1000px of content, its box at 10,5. */
interface Geom {
  clientHeight: number
  scrollHeight: number
  clientWidth: number
  scrollWidth: number
  top: number
  left: number
}

function scroller(over: Partial<Geom> = {}, tag = 'div'): HTMLElement {
  const g: Geom = { clientHeight: 200, scrollHeight: 1000, clientWidth: 300, scrollWidth: 300, top: 10, left: 5, ...over }
  const el = document.createElement(tag)
  document.body.appendChild(el)
  for (const k of ['clientHeight', 'scrollHeight', 'clientWidth', 'scrollWidth'] as const) {
    Object.defineProperty(el, k, { value: g[k], configurable: true })
  }
  el.getBoundingClientRect = () =>
    ({
      top: g.top,
      left: g.left,
      bottom: g.top + g.clientHeight,
      right: g.left + g.clientWidth,
      width: g.clientWidth,
      height: g.clientHeight,
      x: g.left,
      y: g.top,
      toJSON: () => ({}),
    }) as DOMRect
  return el
}

const thumbs = (): HTMLElement[] => [...document.querySelectorAll<HTMLElement>('.sbars > .sbar')]
const vert = (): HTMLElement | undefined => thumbs().find((t) => t.dataset.axis === 'v')
const px = (t: HTMLElement, prop: 'top' | 'left' | 'height' | 'width'): number => parseFloat(t.style[prop])

beforeAll(() => {
  /* The layer, then the two listeners the page registers for this module
     (src/state/globalListeners.ts) -- both are the document's and the
     window's for the page's life, so they go on once for the file. */
  install()
  document.addEventListener('scroll', onScroll, true)
  window.addEventListener('resize', onResize)
})
beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  /* Leave the layer alone -- it is installed once, as in the page -- but take
     every scroller and thumb down between tests. */
  for (const t of thumbs()) t.remove()
  for (const n of [...document.body.children]) if (!n.classList.contains('sbars')) n.remove()
})

describe('overlay scrollbars', () => {
  it('sizes and places the thumb from the box it floats over', () => {
    const el = scroller()
    show(el)
    const t = vert()
    expect(t).toBeTruthy()
    /* track = 200 - 2*SB_PAD; len = round(track * 200/1000) */
    const track = 200 - SB_PAD * 2
    expect(px(t!, 'height')).toBe(Math.round(track * 0.2))
    /* At the top of the content the thumb sits SB_PAD below the box top, and
       6px wide against its right edge. */
    expect(px(t!, 'top')).toBe(10 + SB_PAD)
    expect(px(t!, 'left')).toBe(305 - 8)
    expect(px(t!, 'width')).toBe(6)
  })

  it('never draws a thumb shorter than SB_MIN, however long the content is', () => {
    const el = scroller({ clientHeight: 100, scrollHeight: 10000 })
    show(el)
    const t = vert()
    /* The proportional length would be 1px. */
    expect(px(t!, 'height')).toBe(SB_MIN)
  })

  it('offsets the thumb by how far down the content stands', () => {
    const el = scroller()
    el.scrollTop = 400
    show(el)
    const track = 200 - SB_PAD * 2
    const len = Math.round(track * 0.2)
    /* 400 of 800 scrollable pixels: half way down the free track. */
    expect(px(vert()!, 'top')).toBe(10 + SB_PAD + Math.round((track - len) * 0.5))
  })

  it('draws no thumb for a scroller with nothing to scroll, or too small to show one', () => {
    show(scroller({ scrollHeight: 200 }))
    expect(thumbs()).toHaveLength(0)
    show(scroller({ clientHeight: 30, scrollHeight: 900 }))
    expect(vert()).toBeUndefined()
  })

  it('draws no thumb over a hidden scroller, and takes a showing one down once it is hidden', () => {
    const parked = scroller()
    parked.style.visibility = 'hidden'
    show(parked)
    expect(thumbs()).toHaveLength(0)
    const el = scroller()
    show(el)
    expect(vert()).toBeTruthy()
    el.style.visibility = 'hidden'
    sync()
    expect(vert()).toBeUndefined()
  })

  it('draws no thumb over a one-line field, however far its text runs', () => {
    /* A text input scrolls itself to the caret, so there is nothing to grab,
       and the bar was laid across the bottom of a box one line tall: 6px of
       thumb inside 27px of field, which is what renaming a long conversation
       looked like. A textarea is a real scroller and keeps its bar. */
    const field = scroller({ clientHeight: 27, clientWidth: 150, scrollWidth: 460 }, 'input')
    show(field)
    expect(thumbs()).toHaveLength(0)

    const area = scroller({ clientHeight: 120, scrollHeight: 900 }, 'textarea')
    show(area)
    expect(vert()).toBeTruthy()
  })

  it('draws no thumb over a scroller that declares it wants none, scrolled from anywhere', () => {
    /* A strip that is its own position indicator -- the transcript's turn
       nav, which scrolls itself to keep the mark being read in view -- would
       wear a thumb that says the same thing a second time. */
    const strip = scroller({ clientHeight: 300, scrollHeight: 900 })
    strip.dataset.thumb = 'none'
    show(strip)
    strip.dispatchEvent(new Event('scroll'))
    expect(thumbs()).toHaveLength(0)

    delete strip.dataset.thumb
    show(strip)
    expect(vert()).toBeTruthy()
  })

  /* page.css lifts the layer over an open lightbox and shows only the thumbs
     marked as its own there (state/lightbox.test.ts reads that half). */
  it('marks the lightbox\'s thumbs as its own, and nobody else\'s', () => {
    show(scroller())
    const box = scroller({}, 'button')
    box.className = 'lightbox'
    show(box)
    expect(thumbs().map((t) => t.dataset.over)).toEqual([undefined, 'lightbox'])
  })

  it('shows the bar, then takes it back after SB_HIDE', () => {
    show(scroller())
    expect(vert()!.dataset.on).toBe('true')
    vi.advanceTimersByTime(SB_HIDE - 1)
    expect(vert()!.dataset.on).toBe('true')
    vi.advanceTimersByTime(1)
    expect(vert()!.dataset.on).toBe('false')
  })

  it('keeps a bar a scroller asked to keep, and places it again on a resize', () => {
    /* The trajectory view's bars: the reader reaches for them long after the
       last scroll, so they are not on a timer. A resize places them from their
       new boxes instead of taking them down with the fading ones. */
    let top = 10
    const el = scroller()
    el.dataset.thumb = 'keep'
    const rect = el.getBoundingClientRect.bind(el)
    el.getBoundingClientRect = () => ({ ...rect(), top, bottom: top + 200 }) as DOMRect
    show(el)
    expect(vert()!.dataset.on).toBe('true')
    vi.advanceTimersByTime(SB_HIDE * 3)
    expect(vert()!.dataset.on).toBe('true')
    top = 60
    window.dispatchEvent(new Event('resize'))
    expect(vert()!.dataset.on).toBe('true')
    expect(px(vert()!, 'top')).toBe(60 + SB_PAD)
  })

  it('restarts the fade on the next scroll rather than stacking two', () => {
    const el = scroller()
    show(el)
    vi.advanceTimersByTime(SB_HIDE - 100)
    show(el)
    vi.advanceTimersByTime(200)
    expect(vert()!.dataset.on).toBe('true')
  })

  it('follows a scroll event from anywhere, without being registered for it', () => {
    const el = scroller()
    el.dispatchEvent(new Event('scroll'))
    expect(vert()!.dataset.on).toBe('true')
  })

  it('puts a showing thumb back where its box moved to', () => {
    let top = 10
    const el = scroller()
    const rect = el.getBoundingClientRect.bind(el)
    el.getBoundingClientRect = () => ({ ...rect(), top, bottom: top + 200 }) as DOMRect
    show(el)
    expect(px(vert()!, 'top')).toBe(10 + SB_PAD)
    top = 60
    sync()
    expect(px(vert()!, 'top')).toBe(60 + SB_PAD)
  })

  it('takes the thumb of a scroller that left the page down', () => {
    const el = scroller()
    show(el)
    expect(thumbs()).toHaveLength(1)
    el.remove()
    sync()
    expect(thumbs()).toHaveLength(0)
  })

  it('takes the thumb down the moment its scroller leaves the page, not when the fade ends', async () => {
    /* The model picker closing: its list goes with the panel, and the thumb,
       parked in its own layer, stayed over the page for the whole of SB_HIDE
       plus its fade. Nothing else scrolls meanwhile, so sync() never runs. */
    const panel = document.createElement('div')
    document.body.appendChild(panel)
    const el = scroller()
    panel.appendChild(el)
    show(el)
    expect(thumbs()).toHaveLength(1)
    panel.remove()
    await Promise.resolve()
    expect(thumbs()).toHaveLength(0)
  })

  it('takes a faded thumb down too when its scroller leaves later', async () => {
    /* The bar faded first and the picker closed after: the thumb was invisible
       but stayed in the layer, one more for every picker opened. */
    const el = scroller()
    show(el)
    vi.advanceTimersByTime(SB_HIDE)
    expect(vert()!.dataset.on).toBe('false')
    el.remove()
    await Promise.resolve()
    expect(thumbs()).toHaveLength(0)
  })

  it('removes a gone scroller\'s thumb when its timer runs, rather than only fading it', () => {
    const el = scroller()
    show(el)
    const t = vert()!
    /* Detached behind the observer's back: the timer is the second line. */
    Object.defineProperty(el, 'isConnected', { value: false, configurable: true })
    vi.advanceTimersByTime(SB_HIDE)
    expect(t.isConnected).toBe(false)
  })

  it('drops everything on demand, timer included', () => {
    const el = scroller()
    show(el)
    hide(el)
    expect(thumbs()).toHaveLength(0)
    /* Nothing left to fire at the old thumb. */
    expect(() => vi.advanceTimersByTime(SB_HIDE * 2)).not.toThrow()
  })

  it('keeps the settings thumb visible only while the pane overflows, without a scroll event', () => {
    let resizeContent = (): void => { throw new Error('ResizeObserver was not installed') }
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { resizeContent = callback }
      observe = vi.fn()
      unobserve = vi.fn()
      disconnect = vi.fn()
    })
    const modal = document.createElement('div')
    modal.id = 'setModal'
    document.body.append(modal)
    const el = scroller({ scrollHeight: 200 })
    el.id = 'spanels'
    el.append(document.createElement('div'))
    modal.append(el)

    const stop = watchSettingsScrollbars(modal)
    try {
      vi.advanceTimersToNextFrame()
      expect(vert()).toBeUndefined()
      Object.defineProperty(el, 'scrollHeight', { value: 500, configurable: true })
      resizeContent()
      vi.advanceTimersToNextFrame()
      expect(vert()?.dataset.over).toBe('settings')
      expect(px(vert()!, 'left')).toBe(305)
      vi.advanceTimersByTime(SB_HIDE * 2)
      expect(vert()?.dataset.on).toBe('true')
      Object.defineProperty(el, 'scrollHeight', { value: 200, configurable: true })
      resizeContent()
      vi.advanceTimersToNextFrame()
      expect(vert()).toBeUndefined()
    } finally {
      stop()
    }
  })

  it('ends a drag when its thumb is removed', () => {
    const el = scroller()
    show(el)
    vert()!.dispatchEvent(new PointerEvent('pointerdown', { clientY: 30, bubbles: true, pointerId: 1 }))
    hide(el)
    expect(vert()).toBeUndefined()
    document.dispatchEvent(new PointerEvent('pointermove', { clientY: 80 }))
    expect(el.scrollTop).toBe(0)
  })

  it('scrolls the element proportionally while the thumb is dragged', () => {
    const el = scroller()
    show(el)
    const t = vert()!
    /* The thumb stands at 12..51 on screen; the grab is taken inside it, and
       a 50px move down the track sends the content 50/157 of its range. */
    t.dispatchEvent(new PointerEvent('pointerdown', { clientY: 30, bubbles: true, pointerId: 1 }))
    expect(t.dataset.drag).toBe('true')
    t.dispatchEvent(new PointerEvent('pointermove', { clientY: 80, bubbles: true, pointerId: 1 }))
    const track = 200 - SB_PAD * 2
    const len = Math.max(SB_MIN, Math.round(track * 0.2))
    expect(el.scrollTop).toBeCloseTo((50 * 800) / (track - len), 5)
    t.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, pointerId: 1 }))
    expect(t.dataset.drag).toBeUndefined()
  })

  it('keeps the grabbed point of the bar under the pointer when the content grows under it', () => {
    /* A message pane measures its rows while the reader scrolls: the content's
       height can change mid-drag. The bar is redrawn shorter, so the mapping
       from the pointer to the content has to be taken again -- a ratio read at
       pointerdown would send the list to where the bar used to point. */
    const el = scroller()
    show(el)
    const t = vert()!
    t.dispatchEvent(new PointerEvent('pointerdown', { clientY: 30, bubbles: true, pointerId: 1 }))
    Object.defineProperty(el, 'scrollHeight', { value: 3000, configurable: true })
    t.dispatchEvent(new PointerEvent('pointermove', { clientY: 80, bubbles: true, pointerId: 1 }))
    const track = 200 - SB_PAD * 2
    /* 200/3000 of the track: the length floor is what keeps it grabbable now. */
    const len = Math.max(SB_MIN, Math.round(track * (200 / 3000)))
    expect(el.scrollTop).toBeCloseTo((50 * (3000 - 200)) / (track - len), 5)
    t.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, pointerId: 1 }))
  })

  it('follows the pointer after it leaves the bar', () => {
    /* The bar is 6px wide. Pointer capture is an optimisation, so the moves
       are heard on the window: a drag that needed the capture would stop the
       moment the pointer stepped off the bar. */
    const el = scroller()
    show(el)
    const t = vert()!
    t.dispatchEvent(new PointerEvent('pointerdown', { clientY: 30, bubbles: true, pointerId: 1 }))
    document.dispatchEvent(new PointerEvent('pointermove', { clientY: 80 }))
    const track = 200 - SB_PAD * 2
    const len = Math.max(SB_MIN, Math.round(track * 0.2))
    expect(el.scrollTop).toBeCloseTo((50 * 800) / (track - len), 5)
    document.dispatchEvent(new PointerEvent('pointerup'))
    expect(t.dataset.drag).toBeUndefined()
  })

  it('holds the bar open for as long as the pointer holds the thumb', () => {
    const el = scroller()
    show(el)
    const t = vert()!
    t.dispatchEvent(new PointerEvent('pointerdown', { clientY: 100, bubbles: true, pointerId: 1 }))
    vi.advanceTimersByTime(SB_HIDE * 2)
    expect(t.dataset.on).toBe('true')
    t.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, pointerId: 1 }))
    vi.advanceTimersByTime(SB_HIDE + 1)
    expect(t.dataset.on).toBe('false')
  })

  it('stops the drag from reaching whatever is under the thumb', () => {
    const el = scroller()
    show(el)
    const seen: string[] = []
    document.addEventListener('pointerdown', () => seen.push('document'))
    vert()!.dispatchEvent(new PointerEvent('pointerdown', { clientY: 100, bubbles: true, pointerId: 1 }))
    expect(seen).toEqual([])
  })

  it('clears the bars on a window resize, where every box moves at once', () => {
    show(scroller())
    expect(thumbs()).toHaveLength(1)
    window.dispatchEvent(new Event('resize'))
    expect(thumbs()).toHaveLength(0)
  })
})

describe('a scroller inside another scroller', () => {
  /* The settings dialog: a page that scrolls, with a provider rail scrolling
     inside it. Scroll the page and the rail's box moves out of the dialog,
     while the rail's own thumb was still placed from that box -- drawn over
     the dialog's header, outside anything the reader can see there. */
  const clipper = (top: number, height: number): HTMLElement => {
    const el = document.createElement('div')
    el.style.overflowY = 'auto'
    el.getBoundingClientRect = () =>
      ({
        top, bottom: top + height, left: 0, right: 500, width: 500, height,
        x: 0, y: top, toJSON: () => ({}),
      }) as DOMRect
    document.body.appendChild(el)
    return el
  }

  it('clamps the thumb to the part of the scroller that is on screen', () => {
    const outer = clipper(100, 400)
    const inner = scroller({ top: -50, clientHeight: 600, scrollHeight: 3000 })
    outer.appendChild(inner)

    show(inner)
    const t = vert()!
    /* Without this the bar started at -50 + SB_PAD, above the dialog. It now
       sits the same SB_PAD inside the visible slice as an unclipped bar sits
       inside its own box. */
    expect(px(t, 'top')).toBe(100 + SB_PAD)
    expect(px(t, 'top') + px(t, 'height')).toBeLessThanOrEqual(500)
  })

  it('draws no thumb for a scroller scrolled entirely out of its container', () => {
    const outer = clipper(600, 200)
    const inner = scroller({ top: 0, clientHeight: 300, scrollHeight: 3000 })
    outer.appendChild(inner)

    show(inner)
    /* Its box ends at 300 and the container starts at 600: there is nothing of
       it on screen, so a bar would be furniture for an invisible box. */
    expect(vert()).toBeUndefined()
  })

  it('ignores an ancestor that does not clip', () => {
    const plain = document.createElement('div')
    plain.getBoundingClientRect = () =>
      ({ top: 0, bottom: 10, left: 0, right: 10, width: 10, height: 10, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect
    document.body.appendChild(plain)
    const inner = scroller()
    plain.appendChild(inner)

    show(inner)
    /* A positioned box narrower than its overflowing child must not cut a bar
       the page is perfectly happy to show. */
    expect(px(vert()!, 'top')).toBe(10 + SB_PAD)
  })
})
