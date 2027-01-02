// @vitest-environment happy-dom
/* The hover pill: the label the pointer earns, in the one layer that holds it.
 *
 * Placement is measured, so every case here fixes the boxes it measures --
 * happy-dom gives an unstyled element a zero rect, and a pill placed from
 * zeroes would clamp to the corner and prove nothing about the flip.
 */
import { cleanup, render } from '@testing-library/react'
// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { TipWrap } from '../components/TipWrap'
import * as escapeOrder from '../state/escapeOrder'
import { installEscapeOrder } from '../state/globalListeners'
import { _resetForTests as resetLayers } from '../state/portals'
import { _resetForTests as resetTip, blur, focus, follow, hide, keyboard, mount, move, watch } from '../state/tooltip'
import { Tooltip } from './Tooltip'

const pill = (): HTMLElement => document.querySelector('.tipp') as HTMLElement

/* A box where the page would have one. `height` is what decides whether the
   label goes above or below, so it is the number every case turns on. */
function box(el: HTMLElement, at: { top: number; left: number; height?: number; width?: number }): HTMLElement {
  const rect = {
    top: at.top, left: at.left, height: at.height ?? 20, width: at.width ?? 60,
    bottom: at.top + (at.height ?? 20), right: at.left + (at.width ?? 60), x: at.left, y: at.top,
  }
  el.getBoundingClientRect = (): DOMRect => ({ ...rect, toJSON: () => ({}) }) as DOMRect
  return el
}

function control(tip: string, at: { top: number; left: number }, className = ''): HTMLElement {
  const el = document.createElement('button')
  if (className) el.className = className
  el.dataset.tip = tip
  document.body.appendChild(el)
  return box(el, at)
}

/* The page's arrangement: one component drawing into the layer the store
   raises, and the one document listener that drives it
   (state/globalListeners.ts). */
function setup(): void {
  /* A viewport, which the placer clamps and flips against. happy-dom reports
     zero for both, and a pill placed against a zero-height window would flip
     every time -- so the case would pass whatever the rule said. */
  for (const [prop, value] of [['clientWidth', 1200], ['clientHeight', 800]] as const) {
    Object.defineProperty(document.documentElement, prop, { configurable: true, value })
  }
  render(<Tooltip />)
  mount()
  document.addEventListener('pointerover', follow)
  document.addEventListener('pointermove', move)
  document.addEventListener('focusin', focus)
  document.addEventListener('focusout', blur)
  document.addEventListener('keydown', keyboard)
  document.addEventListener('scroll', hide, true)
}

afterEach(() => {
  document.removeEventListener('pointerover', follow)
  document.removeEventListener('pointermove', move)
  document.removeEventListener('focusin', focus)
  document.removeEventListener('focusout', blur)
  document.removeEventListener('keydown', keyboard)
  document.removeEventListener('scroll', hide, true)
  cleanup()
  resetTip()
  resetLayers()
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

/* The store reads event.target, which happy-dom only sets while an event is
   being dispatched -- so the cases dispatch for real. */
const point = (el: Element): void => {
  el.dispatchEvent(new Event('pointerover', { bubbles: true }))
}

describe('the hover pill', () => {
  it('takes the label of the control the pointer is on and places it above', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    expect(pill().textContent).toBe('Expand workspace')
    expect(pill().dataset.on).toBe('true')
    /* Above: the control's top, less the pill's own height and the 5px gap. */
    expect(pill().style.top).toBe('171px')
    /* Centred on the control, clamped to the viewport either way. */
    expect(pill().style.left).toBe('60px')
    /* Above the control, so the entrance starts 4px lower and grows from the
       pill's bottom edge, the side facing the control. */
    expect(pill().style.getPropertyValue('--tip-offset')).toBe('4px')
    expect(pill().style.getPropertyValue('--tip-origin')).toBe('100%')
  })

  it('places the label below a control that asks for it', () => {
    setup()
    const btn = control('Expand rail', { top: 200, left: 100 }, 'tipdn')
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    expect(pill().style.top).toBe('225px')
    /* Below the control, so the entrance starts 4px higher and grows from the
       pill's top edge. */
    expect(pill().style.getPropertyValue('--tip-offset')).toBe('-4px')
    expect(pill().style.getPropertyValue('--tip-origin')).toBe('0%')
  })

  it('measures the pill without the entrance it is about to run', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    const rect = pill().getBoundingClientRect.bind(pill())
    const sampled: Array<{ transform: string; transition: string }> = []
    pill().getBoundingClientRect = function (this: HTMLElement): DOMRect {
      sampled.push({
        transform: this.style.getPropertyValue('transform'),
        transition: this.style.getPropertyValue('transition'),
      })
      return rect()
    }

    point(btn)

    /* The first read is the measurement, with the entrance transform and its
       transition taken out; the second is the reflow that commits the restored
       entrance as the before-change style. */
    expect(sampled).toEqual([
      { transform: 'none', transition: 'none' },
      { transform: '', transition: '' },
    ])
    expect(pill().dataset.on).toBe('true')
  })

  it('flips below a control too near the top of the window to fit above', () => {
    setup()
    const btn = control('New session', { top: 10, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    expect(pill().style.top).toBe('35px')
  })

  it('clamps the label to the window rather than letting it hang off', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 2 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    expect(pill().style.left).toBe('16px')
  })

  it('caps a long label to the room between the two edges', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 300 })
    const btn = control('A label wider than the room', { top: 200, left: 280 })
    box(pill(), { top: 0, left: 0, height: 24, width: 268 })
    point(btn)
    expect(pill().style.getPropertyValue('--tip-room')).toBe('268px')
    expect(pill().style.left).toBe('16px')
    /* 16px from the left edge plus the room's 268px ends 16px before the
       window's right edge, not at it. */
    expect(parseFloat(pill().style.left) + 268).toBe(300 - 16)
  })

  it('wraps a pointer label whose measured content overflows the room', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 320 })
    const btn = control('/very/long/workspace/path/that/overflows/the/narrow/room/file.py', { top: 200, left: 100 })
    const tip = pill()
    Object.defineProperty(tip, 'scrollWidth', { configurable: true, get: () => 520 })
    tip.getBoundingClientRect = (): DOMRect => {
      const wrapped = tip.dataset.wrap === 'true'
      const height = wrapped ? 48 : 24
      const width = wrapped ? 240 : 288
      return { top: 0, left: 0, height, width, bottom: height, right: width, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
    }
    point(btn)
    expect(tip.dataset.wrap).toBe('true')
    expect(tip.style.getPropertyValue('--tip-room')).toBe('288px')
    expect(tip.style.top).toBe('147px')
  })

  it('anchors a full-height grip label to the pointer instead of the window top', () => {
    setup()
    const grip = document.createElement('div')
    grip.className = 'grip'
    grip.dataset.tip = 'Resize rail'
    document.body.appendChild(grip)
    box(grip, { top: 0, left: 200, height: 800, width: 6 })
    box(pill(), { top: 0, left: 0, height: 24, width: 120 })
    grip.dispatchEvent(new PointerEvent('pointerover', { bubbles: true, clientX: 203, clientY: 400 }))
    expect(pill().dataset.on).toBe('true')
    expect(pill().style.top).toBe('371px')
    expect(pill().style.left).toBe('143px')
    const frames: FrameRequestCallback[] = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback): number => {
      frames.push(cb)
      return frames.length
    })
    grip.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, clientX: 205, clientY: 500 }))
    expect(frames).toHaveLength(1)
    frames[0]!(0)
    expect(pill().style.top).toBe('471px')
    expect(pill().style.left).toBe('145px')
  })

  it('anchors a full-width row label to the pointer across the row', () => {
    setup()
    const row = document.createElement('button')
    row.className = 'urow'
    row.dataset.tip = 'https://example.com/docs'
    document.body.appendChild(row)
    box(row, { top: 300, left: 40, height: 28, width: 900 })
    box(pill(), { top: 0, left: 0, height: 24, width: 180 })
    row.dispatchEvent(new PointerEvent('pointerover', { bubbles: true, clientX: 720, clientY: 314 }))
    expect(pill().style.left).toBe('630px')
    expect(pill().style.top).toBe('285px')
  })

  it('keeps a pointer-anchored label in place when the pointer crosses into the clipped pill', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const row = document.createElement('button')
    row.className = 'urow'
    row.dataset.tip = 'https://example.com/docs'
    document.body.appendChild(row)
    box(row, { top: 20, left: 40, height: 28, width: 900 })
    box(pill(), { top: 0, left: 0, height: 200, width: 180 })
    row.dispatchEvent(new PointerEvent('pointerover', { bubbles: true, clientX: 720, clientY: 54 }))
    expect(pill().dataset.scroll).toBe('true')
    expect(pill().style.left).toBe('630px')
    expect(pill().style.top).toBe('16px')
    pill().dispatchEvent(new PointerEvent('pointerover', { bubbles: true, clientX: 650, clientY: 60 }))
    pill().focus()
    expect(pill().style.left).toBe('630px')
    expect(pill().style.top).toBe('16px')
  })

  it('keeps a compact control centred on its own box under the pointer', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    btn.dispatchEvent(new PointerEvent('pointerover', { bubbles: true, clientX: 150, clientY: 214 }))
    expect(pill().style.left).toBe('60px')
    expect(pill().style.top).toBe('171px')
  })

  it('shows the label of a disabled control through its enabled wrapper', () => {
    setup()
    const holder = document.createElement('span')
    holder.className = 'tip-wrap'
    holder.dataset.tip = 'Pick a folder'
    const btn = document.createElement('button')
    btn.disabled = true
    holder.appendChild(btn)
    document.body.appendChild(holder)
    box(holder, { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(holder)
    expect(pill().textContent).toBe('Pick a folder')
    expect(pill().dataset.on).toBe('true')
    point(btn)
    expect(pill().dataset.on).toBe('true')
  })

  it('marks the label as a card when the control asks for one', () => {
    setup()
    const btn = control('2026-11-05 · $0.01', { top: 200, left: 100 })
    btn.setAttribute('data-tip-card', '')
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    /* The card is the cost chart's hover card: the same layer, told to wear
       the page's paper and a hairline edge instead of the pill's ink. */
    expect(pill().dataset.card).toBe('true')
  })

  it('leaves the label a pill when no control asks for a card', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    expect(pill().dataset.card).toBe('false')
  })

  it('re-reads a control that rewrites its own label while hovered', () => {
    setup()
    watch()
    const btn = control('Copy', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    expect(pill().textContent).toBe('Copy')
    btn.dataset.tip = 'Copied'
    return new Promise<void>((done) => {
      /* The observer answers in a microtask, which is one turn later than the
         attribute write. */
      queueMicrotask(() => {
        expect(pill().textContent).toBe('Copied')
        done()
      })
    })
  })

  it('goes down on a scroll and leaves the label it had', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    hide()
    expect(pill().dataset.on).toBe('false')
    /* Nothing reads the label while the pill is down, and clearing it would
       rewrite text that had not changed on the next hover of the same
       control. */
    expect(pill().textContent).toBe('Expand workspace')
  })

  it('measures the page regions once for a placement', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    const query = vi.spyOn(document, 'querySelectorAll')
    try {
      point(btn)
      expect(pill().dataset.on).toBe('true')
      const regionReads = query.mock.calls.filter(([selector]) =>
        typeof selector === 'string' && selector.includes('.workspace-preview-head'))
      expect(regionReads).toHaveLength(1)
    } finally {
      query.mockRestore()
    }
  })

  it('goes down when the pointer reaches something with no label', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    const bare = document.createElement('div')
    document.body.appendChild(bare)
    point(bare)
    expect(pill().dataset.on).toBe('false')
  })

  it('shows the label when a link takes focus and hides it when focus leaves', () => {
    setup()
    const link = document.createElement('a')
    link.href = 'https://example.com/a'
    link.textContent = 'Details'
    link.dataset.tip = 'https://example.com/a'
    document.body.appendChild(link)
    box(link, { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    link.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    expect(pill().textContent).toBe('https://example.com/a')
    expect(pill().dataset.on).toBe('true')
    link.dispatchEvent(new FocusEvent('focusout', { bubbles: true }))
    expect(pill().dataset.on).toBe('false')
  })

  it('lets go of a focused control the page removes', () => {
    setup()
    watch()
    const link = document.createElement('a')
    link.href = 'https://example.com/a'
    link.textContent = 'Details'
    link.dataset.tip = 'https://example.com/a'
    document.body.appendChild(link)
    box(link, { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    link.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    expect(pill().dataset.on).toBe('true')
    link.remove()
    return new Promise<void>((done) => {
      /* The observer answers in a microtask, after the removal is recorded. */
      queueMicrotask(() => {
        expect(pill().dataset.on).toBe('false')
        done()
      })
    })
  })

  it('lets go of a pointed-at control the page removes', () => {
    setup()
    watch()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    expect(pill().dataset.on).toBe('true')
    btn.remove()
    return new Promise<void>((done) => {
      /* The observer answers in a microtask, after the removal is recorded. */
      queueMicrotask(() => {
        expect(pill().dataset.on).toBe('false')
        done()
      })
    })
  })

  it('leaves a pointed-at label up when focus lands on a control without one', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    const input = document.createElement('input')
    document.body.appendChild(input)
    input.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    expect(pill().dataset.on).toBe('true')
  })

  it('leaves a pointed-at label up when focus leaves some other control', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    const input = document.createElement('input')
    document.body.appendChild(input)
    input.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    input.dispatchEvent(new FocusEvent('focusout', { bubbles: true }))
    expect(pill().dataset.on).toBe('true')
    expect(pill().textContent).toBe('Expand workspace')
  })

  it('keeps a focus-raised label while the pointer crosses something without one', () => {
    setup()
    const link = document.createElement('a')
    link.href = 'https://example.com/a'
    link.textContent = 'Details'
    link.dataset.tip = 'https://example.com/a'
    document.body.appendChild(link)
    box(link, { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    link.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    const bare = document.createElement('div')
    document.body.appendChild(bare)
    point(bare)
    /* The pointer was never on this label, so leaving it says nothing about
       the reader's focus -- and the label stays the focus claim's, which is
       what lets it wrap for a reader who cannot hover. */
    expect(pill().dataset.on).toBe('true')
    expect(pill().textContent).toBe('https://example.com/a')
    expect(pill().dataset.focus).toBe('true')
  })

  it('keeps a focus-raised label when the page scrolls under it', () => {
    setup()
    const link = document.createElement('a')
    link.href = 'https://example.com/a'
    link.textContent = 'Details'
    link.dataset.tip = 'https://example.com/a'
    document.body.appendChild(link)
    box(link, { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    link.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    hide()
    expect(pill().dataset.on).toBe('true')
    /* Both claims gone: now the label goes down. */
    link.dispatchEvent(new FocusEvent('focusout', { bubbles: true }))
    expect(pill().dataset.on).toBe('false')
  })

  it('goes down when focus lands on a control outside the window', () => {
    setup()
    const link = document.createElement('a')
    link.href = 'https://example.com/out'
    link.textContent = 'Offscreen'
    link.dataset.tip = 'https://example.com/out'
    document.body.appendChild(link)
    box(link, { top: 900, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    link.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    expect(pill().dataset.on).toBe('false')
  })

  it('keeps a visible pointer label when the focused control is off screen', () => {
    setup()
    const link = document.createElement('a')
    link.href = 'https://example.com/out'
    link.textContent = 'Offscreen'
    link.dataset.tip = 'https://example.com/out'
    document.body.appendChild(link)
    box(link, { top: 900, left: 100 })
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    link.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    expect(pill().dataset.on).toBe('false')
    point(btn)
    /* The focus claim has nothing on screen to show, so the pointer's does. */
    expect(pill().dataset.on).toBe('true')
    expect(pill().textContent).toBe('Expand workspace')
  })

  it('treats a control clipped by an inner scroller as off screen', () => {
    setup()
    const pane = document.createElement('div')
    pane.style.overflowY = 'auto'
    box(pane, { top: 100, left: 0, height: 300, width: 500 })
    document.body.appendChild(pane)
    const link = document.createElement('a')
    link.href = 'https://example.com/clipped'
    link.textContent = 'Clipped'
    link.dataset.tip = 'https://example.com/clipped'
    pane.appendChild(link)
    box(link, { top: 20, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    link.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    /* Inside the window, but above the scroller's own top edge. */
    expect(pill().dataset.on).toBe('false')
  })

  it('coalesces the scroll re-placement into one frame', () => {
    setup()
    const link = document.createElement('a')
    link.href = 'https://example.com/a'
    link.textContent = 'Details'
    link.dataset.tip = 'https://example.com/a'
    document.body.appendChild(link)
    box(link, { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    link.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    const queued: FrameRequestCallback[] = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback): number => {
      queued.push(cb)
      return queued.length
    })
    hide()
    hide()
    hide()
    expect(queued).toHaveLength(1)
    queued[0]!(0)
    expect(pill().dataset.on).toBe('true')
  })

  it('lowers the label when a scroll frame finds the focused control off screen', () => {
    setup()
    const link = document.createElement('a')
    link.href = 'https://example.com/gone'
    link.textContent = 'Gone'
    link.dataset.tip = 'https://example.com/gone'
    document.body.appendChild(link)
    box(link, { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    link.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    expect(pill().dataset.on).toBe('true')
    const queued: FrameRequestCallback[] = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback): number => {
      queued.push(cb)
      return queued.length
    })
    hide()
    expect(queued).toHaveLength(1)
    box(link, { top: 900, left: 100 })
    queued[0]!(0)
    /* The scroll only queues the re-placement; the frame is where the
       now off-screen control is noticed and the label goes down. */
    expect(pill().dataset.on).toBe('false')
  })

  it('returns focus to its control when a focused clipped pill is lowered', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const btn = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    btn.setAttribute('data-tip-wrap', '')
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    btn.focus()
    btn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)
    const queued: FrameRequestCallback[] = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback): number => {
      queued.push(cb)
      return queued.length
    })
    hide()
    expect(queued).toHaveLength(1)
    box(btn, { top: 900, left: 100 })
    queued[0]!(0)
    expect(tip.dataset.on).toBe('false')
    expect(document.activeElement).toBe(btn)
    expect(tip.hasAttribute('tabindex')).toBe(false)
  })

  it('blurs a lowered clipped pill when its control became disabled', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const btn = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    btn.setAttribute('data-tip-wrap', '')
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    btn.focus()
    btn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)
    btn.setAttribute('disabled', '')
    const queued: FrameRequestCallback[] = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback): number => {
      queued.push(cb)
      return queued.length
    })
    hide()
    expect(queued).toHaveLength(1)
    box(btn, { top: 900, left: 100 })
    queued[0]!(0)
    expect(tip.dataset.on).toBe('false')
    expect(tip.contains(document.activeElement)).toBe(false)
    expect(document.activeElement).toBe(document.body)
  })

  it('returns Escape from a clipped pill to a focusable ancestor when its control became disabled', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const row = document.createElement('div')
    row.dataset.tip = 'A raw error that runs far past a short window'
    row.setAttribute('data-tip-wrap', '')
    row.tabIndex = 0
    const btn = document.createElement('button')
    row.appendChild(btn)
    document.body.appendChild(row)
    box(row, { top: 10, left: 100 })
    box(btn, { top: 10, left: 100 })
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    btn.focus()
    btn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)
    btn.setAttribute('disabled', '')
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    tip.dispatchEvent(esc)
    expect(esc.defaultPrevented).toBe(true)
    expect(tip.dataset.on).toBe('false')
    expect(document.activeElement).toBe(row)
  })

  it('returns Escape from a clipped pill to a focusable descendant when its control became disabled', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const row = document.createElement('div')
    row.dataset.tip = 'A raw error that runs far past a short window'
    row.setAttribute('data-tip-wrap', '')
    const first = document.createElement('button')
    const second = document.createElement('button')
    row.append(first, second)
    document.body.appendChild(row)
    box(row, { top: 10, left: 100 })
    box(first, { top: 10, left: 100 })
    box(second, { top: 10, left: 140 })
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    first.focus()
    first.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)
    first.disabled = true
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    tip.dispatchEvent(esc)
    expect(esc.defaultPrevented).toBe(true)
    expect(tip.dataset.on).toBe('false')
    expect(document.activeElement).toBe(second)
  })

  it('blurs a clipped pill on Escape when its control became disabled and nothing else can take focus', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const btn = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    btn.setAttribute('data-tip-wrap', '')
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    btn.focus()
    btn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)
    btn.setAttribute('disabled', '')
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    tip.dispatchEvent(esc)
    expect(esc.defaultPrevented).toBe(true)
    expect(tip.dataset.on).toBe('false')
    expect(tip.contains(document.activeElement)).toBe(false)
    expect(document.activeElement).toBe(document.body)
  })

  it('keeps a pointed-at label when focus leaves the control the pointer is on', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    btn.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    btn.dispatchEvent(new FocusEvent('focusout', { bubbles: true }))
    expect(pill().dataset.on).toBe('true')
    expect(pill().textContent).toBe('Expand workspace')
  })

  it('lets a pointer-raised focus claim go when the pointer leaves it', () => {
    setup()
    const btn = control('Copy', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    btn.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    expect(pill().dataset.on).toBe('true')
    const bare = document.createElement('div')
    document.body.appendChild(bare)
    point(bare)
    /* The click focused the control under the pointer; that claim belongs to
       the pointer visit and does not outlive it. */
    expect(pill().dataset.on).toBe('false')
  })

  it('marks a label raised by focus so one without hover can read all of it', () => {
    setup()
    const link = document.createElement('a')
    link.href = 'https://example.com/a'
    link.textContent = 'Details'
    link.dataset.tip = 'https://example.com/a'
    document.body.appendChild(link)
    box(link, { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    link.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    expect(pill().dataset.focus).toBe('true')
    /* A pointer on the same control is the pointer's pill: it drops the
       focus-only wrap unless the measured label overflows the room. */
    point(link)
    expect(pill().dataset.focus).toBe('false')
  })

  it('marks a label that asks for wrapping', () => {
    setup()
    const btn = control('Run the command in a terminal, then restart Raven.', { top: 200, left: 100 })
    btn.setAttribute('data-tip-wrap', '')
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    expect(pill().dataset.wrap).toBe('true')
  })

  it('marks a label that keeps its own line breaks', () => {
    setup()
    const btn = control('a bug report\nbr-1.tar.gz', { top: 200, left: 100 })
    btn.setAttribute('data-tip-lines', '')
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    expect(pill().dataset.lines).toBe('true')
    expect(pill().textContent).toBe('a bug report\nbr-1.tar.gz')
  })

  it('leaves a one-line label on one line', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    point(btn)
    expect(pill().dataset.lines).toBe('false')
  })

  it('styles only marked pills with pre-line breaks', () => {
    const css = readFileSync('src/styles/page.css', 'utf8') as string
    expect(css).toMatch(/\.tipp\[data-lines="true"\][^{]*\{[^}]*white-space:\s*pre-line/)
    expect(css).toMatch(/\.tipp\s*\{[^}]*white-space:\s*nowrap/)
  })

  it('caps every pill style to the room width', () => {
    const css = readFileSync('src/styles/page.css', 'utf8') as string
    expect(css).toContain('max-width: var(--tip-room, calc(100vw - 32px))')
    expect(css).toContain('max-width: min(240px, var(--tip-room, 240px))')
    expect(css).toContain('max-width: min(360px, var(--tip-room, calc(100vw - 32px)))')
    expect(css).toMatch(/\.tipp\[data-wrap="true"\]\s*\{[^}]*overflow-wrap:\s*anywhere/)
  })

  it('caps a tall wrapped label to the room height and keeps it inside the window', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const btn = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    btn.setAttribute('data-tip-wrap', '')
    box(pill(), { top: 0, left: 0, height: 200, width: 140 })
    point(btn)
    expect(pill().dataset.wrap).toBe('true')
    expect(pill().style.getPropertyValue('--tip-height')).toBe('88px')
    expect(pill().style.top).toBe('16px')
    expect(parseFloat(pill().style.top) + 88).toBeLessThanOrEqual(120 - 16)
    expect(pill().dataset.scroll).toBe('true')
    expect(pill().tabIndex).toBe(0)
  })

  it('caps every pill style to the room height and scrolls a wrapped label', () => {
    const css = readFileSync('src/styles/page.css', 'utf8') as string
    expect(css).toContain('max-height: var(--tip-height, calc(100vh - 32px))')
    expect(css).toMatch(/\.tipp\[data-wrap="true"\]\s*\{[^}]*overflow-y:\s*auto/)
    expect(css).toMatch(/\.tipp\[data-scroll="true"\]\[data-on="true"\]\s*\{[^}]*pointer-events:\s*auto/)
    expect(css).toMatch(/\.tipp\[data-scroll="true"\]\[data-on="true"\]\s*\{[^}]*overflow-y:\s*auto/)
    expect(css).toMatch(/\.tipp\[data-scroll="true"\]\[data-on="true"\]\s*\{[^}]*overscroll-behavior:\s*contain/)
  })

  it('lets the pointer cross the gap into a clipped wrapped label and scroll it', () => {
    setup()
    vi.useFakeTimers()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const btn = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    btn.setAttribute('data-tip-wrap', '')
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    point(btn)
    expect(tip.dataset.scroll).toBe('true')
    expect(tip.tabIndex).toBe(0)

    const bare = document.createElement('div')
    document.body.appendChild(bare)
    point(bare)
    point(tip)
    vi.advanceTimersByTime(400)
    expect(tip.dataset.on).toBe('true')

    tip.dispatchEvent(new Event('scroll'))
    expect(tip.dataset.on).toBe('true')

    point(bare)
    vi.advanceTimersByTime(400)
    expect(tip.dataset.on).toBe('false')
  })

  it('keeps a focused clipped wrapped label up until focus leaves it', () => {
    setup()
    vi.useFakeTimers()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const btn = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    btn.setAttribute('data-tip-wrap', '')
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    point(btn)
    point(tip)
    tip.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))

    const bare = document.createElement('div')
    document.body.appendChild(bare)
    point(bare)
    vi.advanceTimersByTime(400)
    expect(tip.dataset.on).toBe('true')

    tip.dispatchEvent(new FocusEvent('focusout', { bubbles: true }))
    expect(tip.dataset.on).toBe('false')
  })

  it('moves keyboard focus from a clipped control into the pill and keeps it up', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const btn = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    btn.setAttribute('data-tip-wrap', '')
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    btn.focus()
    expect(document.activeElement).toBe(btn)
    expect(tip.dataset.on).toBe('true')
    expect(tip.tabIndex).toBe(0)

    const enter = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    btn.dispatchEvent(enter)
    expect(enter.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(tip)
    expect(tip.dataset.on).toBe('true')
    expect(tip.tabIndex).toBe(0)

    tip.scrollTop = 80
    tip.dispatchEvent(new Event('scroll'))
    expect(tip.dataset.on).toBe('true')
    expect(tip.scrollTop).toBe(80)

    const outside = document.createElement('button')
    document.body.appendChild(outside)
    outside.focus()
    expect(tip.dataset.on).toBe('false')
  })

  it('lets ArrowDown enter a clipped pill too', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const btn = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    btn.setAttribute('data-tip-wrap', '')
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    btn.focus()
    const down = new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true })
    btn.dispatchEvent(down)
    expect(down.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(tip)
    expect(tip.dataset.on).toBe('true')
  })

  it('leaves Tab and ArrowDown to editable controls whose label is clipped', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    const fields: HTMLElement[] = [
      document.createElement('input'),
      document.createElement('textarea'),
      document.createElement('select'),
    ]
    const editor = document.createElement('div')
    editor.setAttribute('contenteditable', 'true')
    editor.tabIndex = 0
    fields.push(editor)
    for (const field of fields) {
      field.dataset.tip = 'A raw error that runs far past a short window'
      field.setAttribute('data-tip-wrap', '')
      document.body.appendChild(field)
      box(field, { top: 10, left: 100 })
      field.focus()
      expect(tip.dataset.scroll, field.tagName).toBe('true')
      const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
      field.dispatchEvent(tab)
      expect(tab.defaultPrevented, field.tagName).toBe(false)
      expect(document.activeElement, field.tagName).toBe(field)
      const down = new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true })
      field.dispatchEvent(down)
      expect(down.defaultPrevented, field.tagName).toBe(false)
      expect(document.activeElement, field.tagName).toBe(field)
    }
  })

  it('leaves Tab and ArrowDown to an input inside a clipped labelled row', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const row = document.createElement('div')
    row.dataset.tip = 'A raw error that runs far past a short window'
    row.setAttribute('data-tip-wrap', '')
    const input = document.createElement('input')
    row.appendChild(input)
    document.body.appendChild(row)
    box(row, { top: 10, left: 100 })
    box(input, { top: 10, left: 100 })
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })

    input.focus()
    expect(document.activeElement).toBe(input)
    expect(tip.dataset.scroll).toBe('true')
    const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    input.dispatchEvent(tab)
    expect(tab.defaultPrevented).toBe(false)
    expect(document.activeElement).toBe(input)
    const down = new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true })
    input.dispatchEvent(down)
    expect(down.defaultPrevented).toBe(false)
    expect(document.activeElement).toBe(input)
  })

  it('leaves Tab to the page when the focused label is not clipped', () => {
    setup()
    const btn = control('Expand workspace', { top: 200, left: 100 })
    box(pill(), { top: 0, left: 0, height: 24, width: 140 })
    btn.focus()
    const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    btn.dispatchEvent(tab)
    expect(tab.defaultPrevented).toBe(false)
    expect(document.activeElement).toBe(btn)
    expect(pill().dataset.on).toBe('true')
  })

  it('closes a clipped pill on Escape and returns focus to its control', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const btn = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    btn.setAttribute('data-tip-wrap', '')
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    btn.focus()
    btn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)

    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    tip.dispatchEvent(esc)
    expect(esc.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(btn)
    expect(tip.dataset.on).toBe('false')
    expect(tip.dataset.scroll).toBe('false')
    expect(tip.hasAttribute('tabindex')).toBe(false)
  })

  it('moves Tab and Shift+Tab out of a clipped pill to the neighbouring tab stops', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const before = document.createElement('button')
    document.body.appendChild(before)
    box(before, { top: 10, left: 10 })
    const btn = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    btn.setAttribute('data-tip-wrap', '')
    const after = document.createElement('button')
    document.body.appendChild(after)
    box(after, { top: 10, left: 200 })
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })

    btn.focus()
    btn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)
    const forward = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    tip.dispatchEvent(forward)
    expect(forward.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(after)
    expect(tip.dataset.on).toBe('false')

    btn.focus()
    btn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)
    const backward = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true })
    tip.dispatchEvent(backward)
    expect(backward.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(before)
    expect(tip.dataset.on).toBe('false')
  })

  it('closes a clipped pill at the first tab stop instead of wrapping Shift+Tab', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const owner = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    owner.setAttribute('data-tip-wrap', '')
    const after = document.createElement('button')
    document.body.appendChild(after)
    box(after, { top: 10, left: 200 })
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })

    owner.focus()
    owner.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)
    const backward = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true })
    tip.dispatchEvent(backward)
    expect(backward.defaultPrevented).toBe(false)
    expect(document.activeElement).toBe(owner)
    expect(tip.dataset.on).toBe('false')
  })

  it('closes a clipped pill at the last tab stop instead of wrapping Tab', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const before = document.createElement('button')
    document.body.appendChild(before)
    box(before, { top: 10, left: 10 })
    const owner = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    owner.setAttribute('data-tip-wrap', '')
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })

    owner.focus()
    owner.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)
    const forward = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    tip.dispatchEvent(forward)
    expect(forward.defaultPrevented).toBe(false)
    expect(document.activeElement).toBe(owner)
    expect(tip.dataset.on).toBe('false')
  })

  it('returns Escape and Tab to the pointer-raised pill owner, not the previously focused control', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const first = control('First tooltip', { top: 10, left: 10 })
    const owner = control('A raw error that runs far past a short window', { top: 10, left: 100 })
    owner.setAttribute('data-tip-wrap', '')
    const after = document.createElement('button')
    document.body.appendChild(after)
    box(after, { top: 10, left: 200 })
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })

    first.focus()
    expect(document.activeElement).toBe(first)
    point(owner)
    expect(tip.dataset.scroll).toBe('true')
    tip.focus()
    expect(document.activeElement).toBe(tip)
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    tip.dispatchEvent(esc)
    expect(esc.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(owner)

    first.focus()
    point(owner)
    tip.focus()
    expect(document.activeElement).toBe(tip)
    const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    tip.dispatchEvent(tab)
    expect(tab.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(after)
  })

  it('returns Escape and Tab to the previously focused control under a non-focusable pointer owner', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const first = document.createElement('button')
    document.body.appendChild(first)
    box(first, { top: 10, left: 10 })
    const owner = document.createElement('div')
    owner.dataset.tip = 'A raw error that runs far past a short window'
    owner.setAttribute('data-tip-wrap', '')
    document.body.appendChild(owner)
    box(owner, { top: 10, left: 100 })
    const after = document.createElement('button')
    document.body.appendChild(after)
    box(after, { top: 10, left: 200 })
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })

    first.focus()
    point(owner)
    expect(tip.dataset.scroll).toBe('true')
    tip.focus()
    expect(document.activeElement).toBe(tip)
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    tip.dispatchEvent(esc)
    expect(esc.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(first)
    expect(tip.dataset.on).toBe('false')

    first.focus()
    point(owner)
    tip.focus()
    expect(document.activeElement).toBe(tip)
    const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    tip.dispatchEvent(tab)
    expect(tab.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(after)
    expect(tip.dataset.on).toBe('false')
  })

  it('closes a clipped TipWrap pill on Escape and restores the control inside it', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    render(
      <TipWrap tip="A raw error that runs far past a short window" wrap>
        <button type="button">Replay</button>
      </TipWrap>,
    )
    const holder = document.querySelector('.tip-wrap') as HTMLElement
    const btn = holder.querySelector('button') as HTMLElement
    box(holder, { top: 10, left: 100 })
    box(btn, { top: 10, left: 100 })
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })

    btn.focus()
    expect(document.activeElement).toBe(btn)
    expect(tip.dataset.on).toBe('true')
    expect(tip.dataset.scroll).toBe('true')
    expect(tip.tabIndex).toBe(0)

    btn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)

    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    tip.dispatchEvent(esc)
    expect(esc.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(btn)
    expect(tip.dataset.on).toBe('false')
    expect(tip.hasAttribute('tabindex')).toBe(false)
  })

  it('moves Tab and Shift+Tab out of a clipped TipWrap pill to the stops beside its control', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const before = document.createElement('button')
    document.body.appendChild(before)
    box(before, { top: 10, left: 10 })
    render(
      <TipWrap tip="A raw error that runs far past a short window" wrap>
        <button type="button">Replay</button>
      </TipWrap>,
    )
    const holder = document.querySelector('.tip-wrap') as HTMLElement
    const btn = holder.querySelector('button') as HTMLElement
    box(holder, { top: 10, left: 100 })
    box(btn, { top: 10, left: 100 })
    const after = document.createElement('button')
    document.body.appendChild(after)
    box(after, { top: 10, left: 200 })
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })

    btn.focus()
    btn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)
    const forward = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    tip.dispatchEvent(forward)
    expect(forward.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(after)
    expect(tip.dataset.on).toBe('false')

    btn.focus()
    btn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)
    const backward = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true })
    tip.dispatchEvent(backward)
    expect(backward.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(before)
    expect(tip.dataset.on).toBe('false')
  })

  it('closes a clipped ancestor data-tip pill on Escape and restores its focused control', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const note = document.createElement('div')
    note.className = 'tnote in'
    note.dataset.tip = 'A raw error that runs far past a short window'
    note.setAttribute('data-tip-wrap', '')
    const more = document.createElement('button')
    more.type = 'button'
    more.textContent = 'Expand'
    note.appendChild(more)
    document.body.appendChild(note)
    box(note, { top: 10, left: 100 })
    box(more, { top: 10, left: 100 })
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })

    more.focus()
    expect(tip.dataset.scroll).toBe('true')
    more.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
    expect(document.activeElement).toBe(tip)

    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    tip.dispatchEvent(esc)
    expect(esc.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(more)
    expect(tip.dataset.on).toBe('false')
  })

  it('lets go of a focused wrapper label when the control inside it is removed', () => {
    setup()
    watch()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const holder = document.createElement('span')
    holder.className = 'tip-wrap'
    holder.dataset.tip = 'A raw error that runs far past a short window'
    holder.setAttribute('data-tip-wrap', '')
    const btn = document.createElement('button')
    btn.type = 'button'
    holder.appendChild(btn)
    document.body.appendChild(holder)
    box(holder, { top: 10, left: 100 })
    box(btn, { top: 10, left: 100 })
    box(pill(), { top: 0, left: 0, height: 200, width: 140 })

    btn.focus()
    expect(pill().dataset.on).toBe('true')
    btn.remove()
    return new Promise<void>((done) => {
      queueMicrotask(() => {
        expect(pill().dataset.on).toBe('false')
        done()
      })
    })
  })

  it('starts the next clipped label at the top after the last one was scrolled', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const first = control('First raw error that runs far past a short window', { top: 10, left: 100 })
    first.setAttribute('data-tip-wrap', '')
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    point(first)
    expect(tip.dataset.scroll).toBe('true')
    tip.scrollTop = 90
    expect(tip.scrollTop).toBe(90)

    const second = control('Second raw error that runs far past a short window', { top: 10, left: 100 })
    second.setAttribute('data-tip-wrap', '')
    point(second)
    expect(tip.textContent).toBe('Second raw error that runs far past a short window')
    expect(tip.dataset.scroll).toBe('true')
    expect(tip.scrollTop).toBe(0)
  })

  it('starts a same-label clipped pill at the top when the control changes', () => {
    setup()
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
    const text = 'Same raw error that runs far past a short window'
    const first = control(text, { top: 10, left: 100 })
    first.setAttribute('data-tip-wrap', '')
    const tip = pill()
    box(tip, { top: 0, left: 0, height: 200, width: 140 })
    point(first)
    expect(tip.dataset.scroll).toBe('true')
    tip.scrollTop = 90
    expect(tip.scrollTop).toBe(90)

    const second = control(text, { top: 10, left: 100 })
    second.setAttribute('data-tip-wrap', '')
    point(second)
    expect(tip.textContent).toBe(text)
    expect(tip.dataset.scroll).toBe('true')
    expect(tip.scrollTop).toBe(0)
  })

  it('keeps Escape inside a clipped pill from reaching the escape order', () => {
    setup()
    const dispatch = vi.spyOn(escapeOrder, 'dispatch')
    const reached = vi.fn()
    installEscapeOrder()
    try {
      Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 120 })
      const btn = control('A raw error that runs far past a short window', { top: 10, left: 100 })
      btn.setAttribute('data-tip-wrap', '')
      const tip = pill()
      box(tip, { top: 0, left: 0, height: 200, width: 140 })
      btn.focus()
      btn.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
      expect(document.activeElement).toBe(tip)
      document.addEventListener('keydown', reached)

      const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
      tip.dispatchEvent(esc)
      expect(esc.defaultPrevented).toBe(true)
      expect(dispatch).not.toHaveBeenCalled()
      expect(reached).not.toHaveBeenCalled()
      expect(document.activeElement).toBe(btn)
    } finally {
      dispatch.mockRestore()
      document.removeEventListener('keydown', reached)
    }
  })
})
