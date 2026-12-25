// @vitest-environment happy-dom
/* The turn nav beside the transcript: one mark per turn, a card naming the turn
 * on hover, and a click that takes the reader to it.
 *
 * Driven through the island's own verbs (mount.ts's ask, the lane store), the
 * way the session pipeline drives it, and read off the DOM. happy-dom has no
 * layout, so where a position matters the case pins the rects it needs and
 * says so; which mark reads as "here" is the pure `readingTurn`, asserted on
 * its own.
 */
import { act, fireEvent } from '@testing-library/react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import catalog from '../../../../i18n/messages.json'
import * as lang from '../../state/lang'
import { hold as holdHost } from '../../state/session/hosts'
import { resetSources, setSources } from '../../state/sources'
import * as mount from './mount'
import { revealTurnAt } from './source'
import * as store from './store'
import * as tail from './tail'
import { TranscriptApp } from './TranscriptApp'
import { readingTurn } from './TurnNav'

import type { Root } from 'react-dom/client'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let root: Root | null = null

const $ = <T extends Element = HTMLElement>(sel: string): T | null => document.querySelector<T>(sel)
const marks = (): HTMLButtonElement[] => [...document.querySelectorAll<HTMLButtonElement>('.transcript-navmark')]
const stage = (): HTMLElement => $('#stage') as HTMLElement
const laneHost = (): HTMLElement => $('#stage > [data-tsl]') as HTMLElement
/* A message catalogue entry in the other language, filled the way t() fills
   it: the expectation is read from the catalogue file rather than spelled
   here. */
const zh = (key: string, n: number): string =>
  String((catalog.ui as Record<string, { zh?: string }>)[key]?.zh).replace('{n}', String(n))

/* The host swap is seen through a MutationObserver, whose records arrive in a
   microtask after the change: let them land inside act so the re-render
   commits. */
async function settle(fn: () => void = () => {}): Promise<void> {
  await act(async () => {
    fn()
    await new Promise((r) => setTimeout(r, 0))
  })
}

beforeEach(async () => {
  setSources({
    transcript: { clean: (t) => String(t ?? '').trim(), okOf: () => true },
    prose: { pathOf: () => null, linkTargetOf: () => null },
  })
  document.body.innerHTML = '<div class="chat">'
    + '<div class="scroll" id="scroll"><div class="col" id="stage"></div></div>'
    + '<div id="turnNav"></div></div>'
  tail._resetForTests()
  root = createRoot($('#turnNav') as HTMLElement)
  /* The domain's root, as src/main.tsx mounts it, rather than the nav alone:
     the language subscription is the root's. */
  await settle(() => root!.render(<TranscriptApp />))
})

afterEach(() => {
  act(() => root?.unmount())
  root = null
  vi.useRealTimers()
  vi.restoreAllMocks()
  resetSources()
  document.body.innerHTML = ''
})

describe('the turn nav', () => {
  it('draws nothing for a single turn, then one mark per turn', async () => {
    await settle(() => { mount.ask('first question') })
    expect($('.transcript-nav')).toBeNull()
    await settle(() => { mount.ask('second question') })
    expect(marks()).toHaveLength(2)
    await settle(() => { mount.ask('third question') })
    expect(marks()).toHaveLength(3)
  })

  it('scrolls a strip too long for its band without a scrollbar beside it', async () => {
    /* The overlay scrollbar (src/chrome/behaviour/scrollbars.ts) draws a thumb
       for every scroller unless it declares it wants none; the strip is its
       own indicator of where the reader is, so it declares. */
    await settle(() => {
      mount.ask('first question')
      mount.ask('second question')
    })
    expect($('.transcript-navlist')?.dataset.thumb).toBe('none')
  })

  it('keeps the mark being read centred in a strip too long for its band', async () => {
    await settle(() => {
      for (const n of [1, 2, 3, 4, 5, 6]) mount.ask(`question ${n}`)
    })
    /* The strip's geometry, which happy-dom does not lay out: 10px marks
       under 12px of fade, a 40px window over 84px of marks. */
    const list = $('.transcript-navlist') as HTMLElement
    Object.defineProperty(list, 'clientHeight', { configurable: true, value: 40 })
    Object.defineProperty(list, 'scrollHeight', { configurable: true, value: 84 })
    Object.defineProperty(list, 'scrollTop', { configurable: true, writable: true, value: 0 })
    marks().forEach((m, i) => {
      Object.defineProperty(m, 'offsetTop', { configurable: true, value: 12 + i * 10 })
      Object.defineProperty(m, 'offsetHeight', { configurable: true, value: 10 })
    })
    const scroll = $('#scroll') as HTMLElement
    vi.spyOn(scroll, 'getBoundingClientRect').mockReturnValue({ top: 0, height: 1000 } as DOMRect)
    Object.defineProperty(scroll, 'scrollHeight', { configurable: true, value: 9000 })
    Object.defineProperty(scroll, 'clientHeight', { configurable: true, value: 1000 })
    const tops = [-900, -700, -500, 100, 800, 1500]
    stage().querySelectorAll<HTMLElement>('[data-ask]').forEach((el, i) => {
      vi.spyOn(el, 'getBoundingClientRect').mockImplementation(() => ({ top: tops[i] }) as DOMRect)
    })

    await settle(() => { scroll.dispatchEvent(new Event('scroll')) })
    await settle()
    expect(marks()[3]!.getAttribute('aria-current')).toBe('true')
    /* The fourth mark's centre (12 + 30 + 5 = 47) on the window's (20). */
    expect(list.scrollTop).toBe(27)

    /* Near either end the strip stops at its edge rather than centring past it. */
    tops.splice(0, 6, -900, -700, -500, -300, -100, 100)
    await settle(() => { scroll.dispatchEvent(new Event('scroll')) })
    await settle()
    expect(marks()[5]!.getAttribute('aria-current')).toBe('true')
    /* Its centre would want 47; the strip ends at 84 - 40. */
    expect(list.scrollTop).toBe(44)
  })

  it('opens no mark for a message merged into the turn that was running', async () => {
    await settle(() => {
      mount.ask('first question')
      mount.ask('and also this', null, { midTurn: true })
      mount.ask('second question')
    })
    expect(marks()).toHaveLength(2)
    expect(marks().map((m) => m.getAttribute('aria-label'))).toEqual([
      'Turn 1: first question',
      'Turn 2: second question',
    ])
  })

  it('says which turn, how long ago and what was asked while the pointer is on its mark', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    const t0 = new Date('2026-10-26T08:00:00Z').getTime()
    vi.setSystemTime(t0)
    await settle(() => { mount.ask('how do I fix these problems?') })
    vi.setSystemTime(t0 + 5 * 60_000)
    await settle(() => { mount.ask('now push it') })
    vi.setSystemTime(t0 + 65 * 60_000)

    expect($('.transcript-navtip')).toBeNull()
    act(() => { fireEvent.mouseEnter(marks()[0]!) })
    expect($('.transcript-navwhen')?.textContent).toBe('Turn 1 · 1h ago')
    expect($('.transcript-navsaid')?.textContent).toBe('how do I fix these problems?')

    act(() => { fireEvent.mouseLeave(marks()[0]!) })
    expect($('.transcript-navtip')).toBeNull()

    /* The keyboard reaches the same card: a mark is a button. */
    act(() => { fireEvent.focus(marks()[1]!) })
    expect($('.transcript-navwhen')?.textContent).toBe('Turn 2 · 1h ago')
    expect($('.transcript-navsaid')?.textContent).toBe('now push it')
  })

  it('keeps its card inside the band when a resize or a band change moves the mark', async () => {
    await settle(() => {
      mount.ask('first question')
      mount.ask('second question')
    })
    const nav = $('.transcript-nav') as HTMLElement
    const mark = marks()[1]!
    let navTop = 100
    let band = 40
    let markTop = 130
    Object.defineProperty(nav, 'clientHeight', { configurable: true, get: () => band })
    nav.getBoundingClientRect = () => ({
      top: navTop, bottom: navTop + band, left: 900, right: 920, width: 20, height: band,
      x: 900, y: navTop, toJSON: () => ({}),
    }) as DOMRect
    mark.getBoundingClientRect = () => ({
      top: markTop, bottom: markTop + 10, left: 900, right: 914, width: 14, height: 10,
      x: 900, y: markTop, toJSON: () => ({}),
    }) as DOMRect
    const observers: Array<{ fire: () => void }> = []
    vi.stubGlobal('ResizeObserver', class {
      private readonly entry: { fire: () => void }
      constructor(callback: () => void) {
        const entry = { fire: () => callback() }
        this.entry = entry
        observers.push(entry)
      }
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {
        const at = observers.indexOf(this.entry)
        if (at >= 0) observers.splice(at, 1)
      }
    })
    try {
      act(() => { fireEvent.mouseEnter(mark) })
      const tip = $('.transcript-navtip') as HTMLElement
      expect(tip).not.toBeNull()
      Object.defineProperty(tip, 'offsetHeight', { configurable: true, value: 20 })
      act(() => { window.dispatchEvent(new Event('resize')) })
      expect(tip.style.top).toBe('30px')

      /* The window resize moved the mark up: clamped to half the card's height. */
      markTop = 105
      act(() => { window.dispatchEvent(new Event('resize')) })
      expect(tip.style.top).toBe('10px')

      /* A shorter band from the composer moving up is reported by its observer. */
      band = 24
      navTop = 120
      markTop = 150
      act(() => { for (const observer of [...observers]) observer.fire() })
      expect(tip.style.top).toBe('14px')
      expect(observers.length).toBeGreaterThan(0)

      act(() => { fireEvent.mouseLeave(mark) })
      expect($('.transcript-navtip')).toBeNull()
      expect(observers).toHaveLength(0)
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('caps its card to the band when the card is taller than the band', async () => {
    await settle(() => {
      mount.ask('first question')
      mount.ask('second question')
    })
    const nav = $('.transcript-nav') as HTMLElement
    const mark = marks()[1]!
    Object.defineProperty(nav, 'clientHeight', { configurable: true, value: 24 })
    nav.getBoundingClientRect = () => ({
      top: 100, bottom: 124, left: 900, right: 920, width: 20, height: 24,
      x: 900, y: 100, toJSON: () => ({}),
    }) as DOMRect
    mark.getBoundingClientRect = () => ({
      top: 125, bottom: 135, left: 900, right: 914, width: 14, height: 10,
      x: 900, y: 125, toJSON: () => ({}),
    }) as DOMRect
    act(() => { fireEvent.mouseEnter(mark) })
    const tip = $('.transcript-navtip') as HTMLElement
    Object.defineProperty(tip, 'offsetHeight', { configurable: true, value: 80 })
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(tip.style.maxHeight).toBe('24px')
    expect(tip.style.top).toBe('12px')
    /* Top and bottom sit on the band edges, so none of the card spills below. */
    expect(parseFloat(tip.style.top) - 24 / 2).toBe(0)
    expect(parseFloat(tip.style.top) + 24 / 2).toBe(24)
    act(() => { fireEvent.mouseLeave(mark) })
  })

  it('clamps its card inside the 16px room at a 320px window', async () => {
    Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 320 })
    try {
      await settle(() => {
        mount.ask('first question')
        mount.ask('second question')
      })
      const nav = $('.transcript-nav') as HTMLElement
      const mark = marks()[1]!
      Object.defineProperty(nav, 'clientHeight', { configurable: true, value: 40 })
      nav.getBoundingClientRect = () => ({
        top: 100, bottom: 140, left: 284, right: 306, width: 22, height: 40,
        x: 284, y: 100, toJSON: () => ({}),
      }) as DOMRect
      mark.getBoundingClientRect = () => ({
        top: 130, bottom: 140, left: 284, right: 298, width: 14, height: 10,
        x: 284, y: 130, toJSON: () => ({}),
      }) as DOMRect
      act(() => { fireEvent.mouseEnter(mark) })
      const tip = $('.transcript-navtip') as HTMLElement
      Object.defineProperty(tip, 'offsetWidth', { configurable: true, value: 280 })
      Object.defineProperty(tip, 'offsetHeight', { configurable: true, value: 20 })
      act(() => { window.dispatchEvent(new Event('resize')) })
      expect(tip.style.getPropertyValue('--nav-tip-room')).toBe('288px')
      const left = 284 + parseFloat(tip.style.left)
      expect(left).toBe(16)
      expect(left + 280).toBeLessThanOrEqual(320 - 16)
      act(() => { fireEvent.mouseLeave(mark) })
    } finally {
      Reflect.deleteProperty(document.documentElement, 'clientWidth')
    }
  })

  it('follows its mark when the strip scrolls under the card', async () => {
    await settle(() => {
      mount.ask('first question')
      mount.ask('second question')
    })
    const nav = $('.transcript-nav') as HTMLElement
    const list = $('.transcript-navlist') as HTMLElement
    const mark = marks()[1]!
    let markTop = 130
    Object.defineProperty(nav, 'clientHeight', { configurable: true, get: () => 40 })
    nav.getBoundingClientRect = () => ({
      top: 100, bottom: 140, left: 900, right: 920, width: 20, height: 40,
      x: 900, y: 100, toJSON: () => ({}),
    }) as DOMRect
    mark.getBoundingClientRect = () => ({
      top: markTop, bottom: markTop + 10, left: 900, right: 914, width: 14, height: 10,
      x: 900, y: markTop, toJSON: () => ({}),
    }) as DOMRect
    const listen = vi.spyOn(list, 'addEventListener')
    const unlisten = vi.spyOn(list, 'removeEventListener')
    act(() => { fireEvent.mouseEnter(mark) })
    const tip = $('.transcript-navtip') as HTMLElement
    Object.defineProperty(tip, 'offsetHeight', { configurable: true, value: 20 })
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(tip.style.top).toBe('30px')
    expect(listen).toHaveBeenCalledWith('scroll', expect.any(Function), { passive: true })

    /* The strip scrolled under the pointer: the mark's box moved, its size did
       not, and no observer reports a position. */
    markTop = 115
    act(() => { list.dispatchEvent(new Event('scroll')) })
    expect(tip.style.top).toBe('20px')

    act(() => { fireEvent.mouseLeave(mark) })
    expect(unlisten).toHaveBeenCalledWith('scroll', expect.any(Function))
  })

  it('leaves the time off a turn whose entry carried no usable stamp', async () => {
    await settle(() => {
      mount.ask('restored without a stamp', '10-23 16:13')
      mount.ask('live one')
    })
    act(() => { fireEvent.mouseEnter(marks()[0]!) })
    expect($('.transcript-navwhen')?.textContent).toBe('Turn 1')
  })

  it('says its words in the language the reader picks', async () => {
    await settle(() => {
      mount.ask('first question')
      mount.ask('second question')
    })
    expect(marks()[0]!.getAttribute('aria-label')).toBe('Turn 1: first question')
    try {
      act(() => { lang.set('zh') })
      expect(zh('gui.transcript.nav_turn', 1)).not.toBe('Turn 1')
      expect(marks()[0]!.getAttribute('aria-label')).toBe(`${zh('gui.transcript.nav_turn', 1)}: first question`)
      act(() => { fireEvent.mouseEnter(marks()[1]!) })
      expect($('.transcript-navwhen')?.textContent?.startsWith(zh('gui.transcript.nav_turn', 2))).toBe(true)
    } finally {
      act(() => { lang.set('en') })
    }
    expect(marks()[0]!.getAttribute('aria-label')).toBe('Turn 1: first question')
  })

  it('names what opened a turn nobody typed', async () => {
    await settle(() => {
      mount.ask('first question')
      store.askAuto(mount.mainLane(), 'heartbeat', '')
    })
    act(() => { fireEvent.mouseEnter(marks()[1]!) })
    expect($('.transcript-navsaid')?.textContent).toBe('Heartbeat')
  })

  it('takes the reader to the turn and stops following the tail', async () => {
    await settle(() => {
      mount.ask('first question')
      mount.ask('second question')
    })
    const scroll = $('#scroll') as HTMLElement
    const turns = [...stage().querySelectorAll<HTMLElement>('[data-ask]')]
    expect(turns).toHaveLength(2)
    /* Layout the case needs and happy-dom cannot give: the scroller starts
       52px down the window and is 900px into the transcript, and the first
       question sits 300px above the scroller's top edge. */
    vi.spyOn(scroll, 'getBoundingClientRect').mockReturnValue({ top: 52, height: 600 } as DOMRect)
    vi.spyOn(turns[0]!, 'getBoundingClientRect').mockReturnValue({ top: -248 } as DOMRect)
    scroll.scrollTop = 900
    const to = vi.spyOn(scroll, 'scrollTo').mockImplementation(() => {})
    expect(tail.isStuck()).toBe(true)

    act(() => { fireEvent.click(marks()[0]!) })

    expect(to).toHaveBeenCalledTimes(1)
    /* 900 + (-248 - 52), less the lead that keeps the question off the edge. */
    expect((to.mock.calls[0]![0] as ScrollToOptions).top).toBe(900 - 300 - 16)
    expect(tail.isStuck()).toBe(false)
  })

  /* The header floats over the scroller (page.css, .top), so the scroller's
     own top edge is behind the frost: a click has to land the question under
     the band, or the reader is sent to something they cannot see. */
  it('puts the question under the frosted header, not at the scroller edge', async () => {
    await settle(() => {
      mount.ask('first question')
      mount.ask('second question')
    })
    const scroll = $('#scroll') as HTMLElement
    const top = document.createElement('div')
    top.className = 'top'
    Object.defineProperty(top, 'offsetHeight', { configurable: true, value: 52 })
    ;(scroll.parentElement as HTMLElement).append(top)
    const turns = [...stage().querySelectorAll<HTMLElement>('[data-ask]')]
    vi.spyOn(scroll, 'getBoundingClientRect').mockReturnValue({ top: 0, height: 600 } as DOMRect)
    vi.spyOn(turns[0]!, 'getBoundingClientRect').mockReturnValue({ top: -300 } as DOMRect)
    scroll.scrollTop = 900
    const to = vi.spyOn(scroll, 'scrollTo').mockImplementation(() => {})

    act(() => { fireEvent.click(marks()[0]!) })

    /* 900 + (-300 - 0), less the band and the lead. */
    expect((to.mock.calls[0]![0] as ScrollToOptions).top).toBe(900 - 300 - 52 - 16)
  })

  it('marks the turn being read as the reader scrolls', async () => {
    await settle(() => {
      mount.ask('first question')
      mount.ask('second question')
      mount.ask('third question')
    })
    const scroll = $('#scroll') as HTMLElement
    const turns = [...stage().querySelectorAll<HTMLElement>('[data-ask]')]
    vi.spyOn(scroll, 'getBoundingClientRect').mockReturnValue({ top: 0, height: 1000 } as DOMRect)
    Object.defineProperty(scroll, 'scrollHeight', { configurable: true, value: 5000 })
    Object.defineProperty(scroll, 'clientHeight', { configurable: true, value: 1000 })
    const tops = [-1500, 200, 1400]
    turns.forEach((el, i) => {
      vi.spyOn(el, 'getBoundingClientRect').mockImplementation(() => ({ top: tops[i] }) as DOMRect)
    })

    await settle(() => { scroll.dispatchEvent(new Event('scroll')) })
    await settle()
    expect(marks().map((m) => m.getAttribute('aria-current'))).toEqual([null, 'true', null])

    tops.splice(0, 3, -2600, -900, 300)
    await settle(() => { scroll.dispatchEvent(new Event('scroll')) })
    await settle()
    expect(marks().map((m) => m.getAttribute('aria-current'))).toEqual([null, null, 'true'])
  })

  /* The header floats over the scroller (page.css, .chat > .top), so the
     reading line is a fraction of the height the header leaves visible, not of
     the scroller's whole box: it has to stay where it was before the header
     left the flow. */
  it('keeps the reading line below the floating header, not on the scroller box', async () => {
    await settle(() => {
      mount.ask('first question')
      mount.ask('second question')
      mount.ask('third question')
    })
    const scroll = $('#scroll') as HTMLElement
    const top = document.createElement('div')
    top.className = 'top'
    Object.defineProperty(top, 'offsetHeight', { configurable: true, value: 52 })
    ;(scroll.parentElement as HTMLElement).append(top)
    const turns = [...stage().querySelectorAll<HTMLElement>('[data-ask]')]
    vi.spyOn(scroll, 'getBoundingClientRect').mockReturnValue({ top: 0, height: 1000 } as DOMRect)
    Object.defineProperty(scroll, 'scrollHeight', { configurable: true, value: 5000 })
    Object.defineProperty(scroll, 'clientHeight', { configurable: true, value: 1000 })
    /* 370 sits between the scroller-box line (350) and the band-relative one
       (52 + (1000 - 52) * 0.35 = 383.8), so only the band-relative reading
       counts the second turn as reached. */
    const tops = [-1500, 370, 1400]
    turns.forEach((el, i) => {
      vi.spyOn(el, 'getBoundingClientRect').mockImplementation(() => ({ top: tops[i] }) as DOMRect)
    })

    await settle(() => { scroll.dispatchEvent(new Event('scroll')) })
    await settle()
    expect(marks().map((m) => m.getAttribute('aria-current'))).toEqual([null, 'true', null])
  })

  it('follows the conversation on the stage, not one held off it', async () => {
    await settle(() => {
      mount.ask('first question')
      mount.ask('second question')
    })
    expect(marks()).toHaveLength(2)

    /* Leaving a conversation mid-turn takes its host off the stage and files it
       (state/session/residency.ts); its lane is still alive, and must not be
       what the nav draws for the conversation that replaces it. */
    const host = laneHost()
    holdHost(host)
    await settle(() => { host.remove() })
    expect($('.transcript-nav')).toBeNull()

    await settle(() => {
      mount.ask('another conversation')
      mount.ask('its second turn')
      mount.ask('its third turn')
    })
    expect(marks()).toHaveLength(3)

    /* Coming back puts the held host back, and the nav with it. */
    await settle(() => {
      laneHost().remove()
      stage().appendChild(host)
    })
    expect(marks()).toHaveLength(2)
  })

  it('goes when the stage is wiped for a new conversation', async () => {
    await settle(() => {
      mount.ask('first question')
      mount.ask('second question')
    })
    expect(marks()).toHaveLength(2)
    await settle(() => { stage().innerHTML = '' })
    expect($('.transcript-nav')).toBeNull()
  })

  it('marks a turn the model chose not to answer by its question, live and after a reload', async () => {
    /* A silent turn has its question and one quiet line, and no answer block:
       the mark is the question's, so it needs nothing the answer would carry. */
    await settle(() => {
      mount.ask('anything new?')
      const st = mount.step()
      st.sayDelta('Checking the logs.')
      st.seal()
      st.dropReply('')
      mount.note('Raven chose not to reply.', '', { quiet: true })
      mount.finishTurn(null, [st], '3s', true)
      mount.ask('and now?')
    })
    expect($('.answer')).toBeNull()
    expect(marks().map((m) => m.getAttribute('aria-label'))).toEqual(['Turn 1: anything new?', 'Turn 2: and now?'])
    act(() => { fireEvent.mouseEnter(marks()[0]!) })
    expect($('.transcript-navsaid')?.textContent).toBe('anything new?')

    await settle(() => { stage().innerHTML = '' })
    const t0 = Date.now() - 60_000
    await settle(() => {
      mount.history([
        { role: 'user', text: 'anything new?', timestamp: new Date(t0).toISOString() },
        { role: 'assistant', text: '[SILENT]', silent: true, timestamp: new Date(t0 + 5_000).toISOString() },
        { role: 'user', text: 'and now?', timestamp: new Date(t0 + 20_000).toISOString() },
        { role: 'assistant', text: 'Still nothing.', timestamp: new Date(t0 + 25_000).toISOString() },
      ])
    })
    expect(marks().map((m) => m.getAttribute('aria-label'))).toEqual(['Turn 1: anything new?', 'Turn 2: and now?'])
    expect(document.body.textContent).not.toContain('[SILENT]')
  })
})

describe('readingTurn', () => {
  it('is the last question at or above the reading line', () => {
    expect(readingTurn([-500, 120, 900], 300, false)).toBe(1)
    expect(readingTurn([-500, -20, 299], 300, false)).toBe(2)
  })

  it('is the first turn while every question is still below the line', () => {
    expect(readingTurn([400, 900], 300, false)).toBe(0)
  })

  it('is the last turn once the reader is at the tail', () => {
    expect(readingTurn([-900, -400, 700], 300, true)).toBe(2)
  })

  it('is no turn when there are none', () => {
    expect(readingTurn([], 300, false)).toBe(-1)
  })
})

describe('revealTurnAt', () => {
  /* A step on the task board names its turn by the timestamp the session log
     stores on the turn's opening message. A turn asked on this page carries the
     browser's clock instead, so the nearest opening question is the match,
     within five minutes either way. */
  it('scrolls to the opening question nearest that time', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-10-29T10:00:00Z'))
    await settle(() => { mount.ask('first question') })
    vi.setSystemTime(new Date('2026-10-29T11:00:00Z'))
    await settle(() => { mount.ask('second question') })
    const scroll = $('#scroll') as HTMLElement
    const moved: number[] = []
    scroll.scrollTo = ((opts: ScrollToOptions) => { moved.push(Number(opts.top)) }) as typeof scroll.scrollTo

    expect(revealTurnAt('2026-10-29T11:00:30Z')).toBe(true)
    expect(moved).toHaveLength(1)
  })

  /* What a task board event opens is what Raven said in that turn: the reply
     the turn ended on, rather than the question that opened it. happy-dom has
     no layout, so the rows are pinned where a tall transcript would put them. */
  const pin = (el: Element, top: number): void => {
    (el as HTMLElement).getBoundingClientRect = () => ({ top }) as DOMRect
  }

  it('scrolls to the reply the named turn ended on', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-10-29T10:00:00Z'))
    await settle(() => { mount.ask('first question'); mount.answer('first reply'); mount.answer('first reply, continued') })
    vi.setSystemTime(new Date('2026-10-29T11:00:00Z'))
    await settle(() => { mount.ask('second question'); mount.answer('second reply') })
    const scroll = $('#scroll') as HTMLElement
    const moved: number[] = []
    scroll.scrollTo = ((opts: ScrollToOptions) => { moved.push(Number(opts.top)) }) as typeof scroll.scrollTo
    pin(scroll, 0)
    stage().querySelectorAll('[data-ask]').forEach((el, i) => pin(el, [100, 3100][i]!))
    stage().querySelectorAll('[data-answer]').forEach((el, i) => pin(el, [600, 1200, 3600][i]!))

    expect(revealTurnAt('2026-10-29T10:00:30Z')).toBe(true)
    expect(revealTurnAt('2026-10-29T11:00:30Z')).toBe(true)
    expect(moved).toEqual([1200 - 16, 3600 - 16])
  })

  it('looks past a message merged into the running turn for its reply', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-10-29T10:00:00Z'))
    await settle(() => {
      mount.ask('first question')
      mount.ask('and one more thing', null, { midTurn: true })
      mount.answer('the reply to both')
    })
    const scroll = $('#scroll') as HTMLElement
    const moved: number[] = []
    scroll.scrollTo = ((opts: ScrollToOptions) => { moved.push(Number(opts.top)) }) as typeof scroll.scrollTo
    pin(scroll, 0)
    stage().querySelectorAll('[data-ask]').forEach((el, i) => pin(el, [100, 400][i]!))
    stage().querySelectorAll('[data-answer]').forEach((el) => pin(el, 900))

    expect(revealTurnAt('2026-10-29T10:00:30Z')).toBe(true)
    expect(moved).toEqual([900 - 16])
  })

  it('scrolls to the question while the named turn has no reply', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-10-29T10:00:00Z'))
    await settle(() => { mount.ask('first question'); mount.answer('first reply') })
    vi.setSystemTime(new Date('2026-10-29T11:00:00Z'))
    await settle(() => { mount.ask('second question') })
    const scroll = $('#scroll') as HTMLElement
    const moved: number[] = []
    scroll.scrollTo = ((opts: ScrollToOptions) => { moved.push(Number(opts.top)) }) as typeof scroll.scrollTo
    pin(scroll, 0)
    stage().querySelectorAll('[data-ask]').forEach((el, i) => pin(el, 100 + i * 1000))
    stage().querySelectorAll('[data-answer]').forEach((el, i) => pin(el, 600 + i * 1000))

    expect(revealTurnAt('2026-10-29T11:00:30Z')).toBe(true)
    expect(moved).toEqual([1100 - 16])
  })

  /* A delegated result re-entering opens a turn with no question typed: its
     delivered row is where that turn begins, and a step keyed by it names it. */
  it('finds a turn a delivered result opened, and scrolls to its reply', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-10-29T10:00:00Z'))
    await settle(() => { mount.ask('first question'); mount.answer('first reply') })
    vi.setSystemTime(new Date('2026-10-29T10:30:00Z'))
    await settle(() => {
      mount.delivered({ label: 'the search', isDag: false, open: () => {} })
      mount.answer('what the search found')
    })
    const scroll = $('#scroll') as HTMLElement
    const moved: number[] = []
    scroll.scrollTo = ((opts: ScrollToOptions) => { moved.push(Number(opts.top)) }) as typeof scroll.scrollTo
    pin(scroll, 0)
    stage().querySelectorAll('[data-ask]').forEach((el) => pin(el, 100))
    stage().querySelectorAll('[data-delivered]').forEach((el) => pin(el, 2100))
    stage().querySelectorAll('[data-answer]').forEach((el, i) => pin(el, [600, 2600][i]!))

    expect(revealTurnAt('2026-10-29T10:30:05Z')).toBe(true)
    expect(revealTurnAt('2026-10-29T10:00:05Z')).toBe(true)
    expect(moved).toEqual([2600 - 16, 600 - 16])
  })

  it('scrolls to the delivered row while the turn it opened has no reply', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-10-29T10:00:00Z'))
    await settle(() => { mount.ask('first question'); mount.answer('first reply') })
    vi.setSystemTime(new Date('2026-10-29T10:30:00Z'))
    await settle(() => { mount.delivered({ label: 'the search', isDag: false, open: () => {} }) })
    const scroll = $('#scroll') as HTMLElement
    const moved: number[] = []
    scroll.scrollTo = ((opts: ScrollToOptions) => { moved.push(Number(opts.top)) }) as typeof scroll.scrollTo
    pin(scroll, 0)
    stage().querySelectorAll('[data-ask]').forEach((el) => pin(el, 100))
    stage().querySelectorAll('[data-delivered]').forEach((el) => pin(el, 2100))
    stage().querySelectorAll('[data-answer]').forEach((el) => pin(el, 600))

    expect(revealTurnAt('2026-10-29T10:30:05Z')).toBe(true)
    expect(moved).toEqual([2100 - 16])
  })

  it('finds a delivered result s turn in a conversation read back from history', async () => {
    await settle(() => {
      mount.history([
        { role: 'user', text: 'find the PRs', timestamp: '2026-10-30T09:28:33.706973' },
        { role: 'assistant', text: 'Sent a subagent to look.', timestamp: '2026-10-30T09:29:11.896748' },
        {
          role: 'user', text: 'the subagent s report', timestamp: '2026-10-30T09:34:50.345450',
          delegated: { kind: 'spawn', label: 'find the PRs', status: 'ok', node_id: 'n1' },
        },
        { role: 'assistant', text: 'Four PRs set the effort.', timestamp: '2026-10-30T09:35:01.840139' },
      ])
    })
    const scroll = $('#scroll') as HTMLElement
    const moved: number[] = []
    scroll.scrollTo = ((opts: ScrollToOptions) => { moved.push(Number(opts.top)) }) as typeof scroll.scrollTo
    pin(scroll, 0)
    stage().querySelectorAll('[data-ask]').forEach((el) => pin(el, 100))
    stage().querySelectorAll('[data-delivered]').forEach((el) => pin(el, 2100))
    stage().querySelectorAll('[data-answer]').forEach((el, i) => pin(el, [600, 2600][i]!))

    expect(revealTurnAt('2026-10-30T09:34:50.345450')).toBe(true)
    expect(moved).toEqual([2600 - 16])
  })

  it('answers false for a time no opening question is near', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-10-29T10:00:00Z'))
    await settle(() => { mount.ask('first question') })

    expect(revealTurnAt('2026-10-29T15:00:00Z')).toBe(false)
    expect(revealTurnAt('not a time')).toBe(false)
  })

  /* A step's time is the server's clock with no zone, read here as this
     browser's; a turn asked on this page carries the browser's own clock. Across
     zones the two sit hours apart, so a turn drawn live is found by the id its
     opening frame named. */
  it('finds a turn asked on this page by its id, however far the step time sits', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-10-29T10:00:00Z'))
    await settle(() => { mount.tagTurn(mount.ask('first question'), 't-1'); mount.answer('first reply') })
    vi.setSystemTime(new Date('2026-10-29T10:01:00Z'))
    await settle(() => { mount.tagTurn(mount.ask('second question'), 't-2'); mount.answer('second reply') })
    const scroll = $('#scroll') as HTMLElement
    const moved: number[] = []
    scroll.scrollTo = ((opts: ScrollToOptions) => { moved.push(Number(opts.top)) }) as typeof scroll.scrollTo
    pin(scroll, 0)
    stage().querySelectorAll('[data-ask]').forEach((el, i) => pin(el, [100, 3100][i]!))
    stage().querySelectorAll('[data-answer]').forEach((el, i) => pin(el, [600, 3600][i]!))

    expect(revealTurnAt('2026-10-29T18:00:30', 't-1')).toBe(true)
    expect(revealTurnAt('2026-10-29T10:00:00Z', 't-2')).toBe(true)
    expect(moved).toEqual([600 - 16, 3600 - 16])
  })

  it('finds a delivered result s turn by its id', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-10-29T10:00:00Z'))
    await settle(() => {
      mount.delivered({ label: 'the search', isDag: false, open: () => {}, turnId: 't-d' })
      mount.answer('what the search found')
    })
    const scroll = $('#scroll') as HTMLElement
    const moved: number[] = []
    scroll.scrollTo = ((opts: ScrollToOptions) => { moved.push(Number(opts.top)) }) as typeof scroll.scrollTo
    pin(scroll, 0)
    stage().querySelectorAll('[data-delivered]').forEach((el) => pin(el, 2100))
    stage().querySelectorAll('[data-answer]').forEach((el) => pin(el, 2600))

    expect(revealTurnAt('2026-10-29T18:00:05', 't-d')).toBe(true)
    expect(moved).toEqual([2600 - 16])
  })

  /* An opening that carries another turn's id is not the one named, however
     near its time: two turns a minute apart are both within reach. */
  it('never takes a turn tagged with another id for the one named', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-10-29T10:00:00Z'))
    await settle(() => { mount.tagTurn(mount.ask('first question'), 't-1'); mount.answer('first reply') })

    expect(revealTurnAt('2026-10-29T10:00:30Z', 't-other')).toBe(false)
  })

  it('still matches an untagged opening by time when the step names an id', async () => {
    await settle(() => {
      mount.history([
        { role: 'user', text: 'find the PRs', timestamp: '2026-10-30T09:28:33.706973' },
        { role: 'assistant', text: 'Looked.', timestamp: '2026-10-30T09:29:11.896748' },
      ])
    })
    const scroll = $('#scroll') as HTMLElement
    const moved: number[] = []
    scroll.scrollTo = ((opts: ScrollToOptions) => { moved.push(Number(opts.top)) }) as typeof scroll.scrollTo
    pin(scroll, 0)
    stage().querySelectorAll('[data-ask]').forEach((el) => pin(el, 100))
    stage().querySelectorAll('[data-answer]').forEach((el) => pin(el, 600))

    expect(revealTurnAt('2026-10-30T09:28:33.706973', 't-from-history')).toBe(true)
    expect(moved).toEqual([600 - 16])
  })
})

describe('the turn nav over a lane window', () => {
  /* Fifty turns a minute apart, of which the stage mounts the last twenty. */
  const T0 = Date.parse('2026-10-29T10:00:00Z')
  const fifty = (): Array<{ role: string; text: string; timestamp: string }> =>
    Array.from({ length: 50 }, (_, i) => [
      { role: 'user', text: `question ${i + 1}`, timestamp: new Date(T0 + i * 60_000).toISOString() },
      { role: 'assistant', text: `reply ${i + 1}`, timestamp: new Date(T0 + i * 60_000 + 1000).toISOString() },
    ]).flat()
  const mounted = (): HTMLElement[] => [...stage().querySelectorAll<HTMLElement>('[data-ask]')]

  beforeEach(() => {
    vi.stubGlobal('IntersectionObserver', class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
      takeRecords(): [] { return [] }
    })
  })
  afterEach(() => { vi.unstubAllGlobals() })

  it('draws a mark for every turn, mounted or not', async () => {
    await settle(() => { mount.history(fifty()) })
    expect(mounted()).toHaveLength(20)
    expect(marks()).toHaveLength(50)
  })

  it('mounts a turn above the window before taking the reader to it', async () => {
    await settle(() => { mount.history(fifty()) })
    const scroll = $('#scroll') as HTMLElement
    const to = vi.spyOn(scroll, 'scrollTo').mockImplementation(() => {})

    act(() => { fireEvent.click(marks()[0]!) })

    expect(mounted()[0]!.querySelector('.msg.me')?.textContent).toBe('question 1')
    /* Only the turns from the one landed on: a jump to the first turn does not
       mount the whole conversation. */
    expect(mounted()).toHaveLength(20)
    expect(to).toHaveBeenCalledTimes(1)
    /* Instant: a glide that starts at the tail is still "at the end" on its
       first frame, which reads as the reader following the tail again. */
    expect((to.mock.calls[0]![0] as ScrollToOptions).behavior).toBe('instant')
  })

  it('lands a turn it just mounted where the row comes to rest', async () => {
    await settle(() => { mount.history(fifty()) })
    const scroll = $('#scroll') as HTMLElement
    const to = vi.spyOn(scroll, 'scrollTo').mockImplementation(() => {})
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      return { top: this.dataset.ask ? 503 : 0 } as DOMRect
    })
    /* The entrance animation (page.css's `.in`) still holds the fresh row 3px
       below where it lands, and its box carries that until the animation ends. */
    const real = window.getComputedStyle.bind(window)
    vi.spyOn(window, 'getComputedStyle').mockImplementation((el, pseudo) => (
      (el as HTMLElement).dataset?.ask ? ({ transform: 'matrix(1, 0, 0, 1, 0, 3)' } as CSSStyleDeclaration) : real(el, pseudo)))

    act(() => { fireEvent.click(marks()[0]!) })

    expect((to.mock.calls[0]![0] as ScrollToOptions).top).toBe(500 - 16)
  })

  it('glides to a turn the window already holds, as it always has', async () => {
    await settle(() => { mount.history(fifty()) })
    const scroll = $('#scroll') as HTMLElement
    const to = vi.spyOn(scroll, 'scrollTo').mockImplementation(() => {})

    act(() => { fireEvent.click(marks()[45]!) })

    expect(to).toHaveBeenCalledTimes(1)
    expect((to.mock.calls[0]![0] as ScrollToOptions).behavior).toBeUndefined()
  })

  it('reads a turn above the window as passed, not ahead', async () => {
    await settle(() => { mount.history(fifty()) })
    const scroll = $('#scroll') as HTMLElement
    vi.spyOn(scroll, 'getBoundingClientRect').mockReturnValue({ top: 0, height: 1000 } as DOMRect)
    Object.defineProperty(scroll, 'scrollHeight', { configurable: true, value: 9000 })
    Object.defineProperty(scroll, 'clientHeight', { configurable: true, value: 1000 })
    /* Every mounted question below the reading line: the reader is in the last
       turn the window keeps hidden. */
    mounted().forEach((el, i) => {
      vi.spyOn(el, 'getBoundingClientRect').mockReturnValue({ top: 2000 + i * 500 } as DOMRect)
    })

    await settle(() => { scroll.dispatchEvent(new Event('scroll')) })
    await settle()
    expect(marks()[29]!.getAttribute('aria-current')).toBe('true')
  })

  it('does not read the end of a window short of the tail as the last turn', async () => {
    await settle(() => { mount.history(fifty()) })
    vi.spyOn(($('#scroll') as HTMLElement), 'scrollTo').mockImplementation(() => {})
    act(() => { fireEvent.click(marks()[0]!) })
    const scroll = $('#scroll') as HTMLElement
    vi.spyOn(scroll, 'getBoundingClientRect').mockReturnValue({ top: 0, height: 1000 } as DOMRect)
    Object.defineProperty(scroll, 'scrollHeight', { configurable: true, value: 9000 })
    Object.defineProperty(scroll, 'clientHeight', { configurable: true, value: 1000 })
    scroll.scrollTop = 8000
    /* At the bottom of the twenty turns the jump mounted, every one of them
       scrolled past the line. */
    mounted().forEach((el, i) => {
      vi.spyOn(el, 'getBoundingClientRect').mockReturnValue({ top: -3000 + i * 100 } as DOMRect)
    })

    await settle(() => { scroll.dispatchEvent(new Event('scroll')) })
    await settle()
    expect(marks()[19]!.getAttribute('aria-current')).toBe('true')
  })

  it('mounts the turn a task board step names before scrolling to its reply', async () => {
    await settle(() => { mount.history(fifty()) })
    const scroll = $('#scroll') as HTMLElement
    const moved: number[] = []
    const how: Array<ScrollBehavior | undefined> = []
    scroll.scrollTo = ((opts: ScrollToOptions) => { moved.push(Number(opts.top)); how.push(opts.behavior) }) as typeof scroll.scrollTo
    /* Pinned on the prototype, since the rows only exist once the turn mounts:
       a reply sits at 600 and a question at 100, so where the scroll lands
       says which one it found. */
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      return { top: this.id === 'scroll' ? 0 : this.dataset.answer ? 600 : 100 } as DOMRect
    })

    expect(revealTurnAt(new Date(T0 + 2 * 60_000 + 30_000).toISOString())).toBe(true)
    expect(moved).toEqual([600 - 16])
    expect(how).toEqual(['instant'])
    expect(mounted()[0]!.querySelector('.msg.me')?.textContent).toBe('question 3')
  })
})
