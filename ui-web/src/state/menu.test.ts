// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'

import { mountPageRoot } from '../test/pageRoot'
import { close, MENU_GAP, onPointerDown, onResize, onScroll, show, showAnchored } from './menu'

/* The rows render from src/App.tsx into whichever host the menu was raised in,
   so the page's own root has to be standing for any of them to appear. It is
   mounted once, as the page mounts it once, and finds its host per menu. */
mountPageRoot()

function box(el: HTMLElement, r: { top: number; left: number; width: number; height: number }): void {
  const rect = { ...r, right: r.left + r.width, bottom: r.top + r.height, x: r.left, y: r.top, toJSON: () => ({}) }
  el.getBoundingClientRect = () => rect as DOMRect
  el.getClientRects = () => [rect as unknown as DOMRect] as unknown as DOMRectList
}

afterEach(() => {
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('the menu writer', () => {
  it('draws actions and separators in order, preserving the dangerous class', () => {
    document.body.innerHTML = '<div class="menu" id="menu"></div>'
    show(20, 30, [{ label: 'Open', fn: () => {} }, '-', { label: 'Delete', bad: true, fn: () => {} }])
    expect(document.getElementById('menu')!.innerHTML).toBe(
      '<button>Open</button><hr><button class="bad">Delete</button>'
    )
    expect(document.getElementById('menu')!.dataset.open).toBe('true')
    expect(document.getElementById('menu')!.hasAttribute('inert')).toBe(false)
  })

  it('clamps the lower edge to the viewport and invokes one picked action', () => {
    document.body.innerHTML = '<div id="menu"></div>'
    const menu = document.getElementById('menu')!
    vi.spyOn(menu, 'getBoundingClientRect').mockReturnValue({
      x: 0,
      y: 0,
      width: 80,
      height: 60,
      top: 0,
      right: 80,
      bottom: 60,
      left: 0,
      toJSON: () => ({})
    })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 200 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 150 })
    const calls: string[] = []
    show(190, 140, [{ label: 'Pick', fn: () => calls.push('pick') }])
    expect(menu.style.left).toBe('104px')
    expect(menu.style.top).toBe('74px')
    ;(menu.querySelector('button') as HTMLButtonElement).click()
    expect(calls).toEqual(['pick'])
    expect(menu.dataset.open).toBe('false')
    expect(menu.hasAttribute('inert')).toBe(true)
  })

  it('places the menu by its settled size while the entrance is scaled', () => {
    document.body.innerHTML = '<div id="menu"></div>'
    const menu = document.getElementById('menu')!
    /* The entrance starts scaled down, so the live rect is smaller than the
       box the menu settles at. */
    vi.spyOn(menu, 'getBoundingClientRect').mockReturnValue({
      x: 0,
      y: 0,
      width: 60,
      height: 40,
      top: 0,
      right: 60,
      bottom: 40,
      left: 0,
      toJSON: () => ({})
    })
    Object.defineProperties(menu, { offsetWidth: { value: 80 }, offsetHeight: { value: 55 } })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 200 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 150 })
    show(190, 140, [{ label: 'Pick', fn: () => {} }])
    expect(menu.style.left).toBe('104px')
    expect(menu.style.top).toBe('79px')
  })

  it('aligns to the toolbar and opens above a trigger near the lower edge', () => {
    document.body.innerHTML = '<div id="menu"></div><div id="toolbar"><button id="trigger">More</button></div>'
    const menu = document.getElementById('menu')!
    const toolbar = document.getElementById('toolbar')!
    const trigger = document.getElementById('trigger')!
    vi.spyOn(toolbar, 'getBoundingClientRect').mockReturnValue(new DOMRect(130, 100, 55, 28))
    vi.spyOn(trigger, 'getBoundingClientRect').mockReturnValue(new DOMRect(150, 100, 31, 28))
    Object.defineProperties(menu, { offsetWidth: { value: 80 }, offsetHeight: { value: 50 } })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 200 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 150 })

    showAnchored(trigger, [{ label: 'Action', fn: () => {} }], toolbar)
    expect(menu.style.left).toBe('104px')
    expect(menu.style.top).toBe('42px')
    expect(trigger.getAttribute('aria-expanded')).toBe('true')
    expect(document.activeElement).toBe(menu.firstElementChild)
    expect(menu.hasAttribute('inert')).toBe(false)

    close(true)
    expect(trigger.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(trigger)
    expect(menu.hasAttribute('inert')).toBe(true)
  })

  /* Scrolling closes the menu, but the keyboard focus it took from the trigger
     has to go back somewhere: hiding the menu with `inert` would blur the row. */
  it('returns focus to the trigger when a scroll closes an anchored menu', () => {
    document.body.innerHTML = '<div id="menu"></div><button id="trigger">More</button>'
    const menu = document.getElementById('menu')!
    const trigger = document.getElementById('trigger')!
    vi.spyOn(menu, 'getBoundingClientRect').mockReturnValue(new DOMRect(120, 100, 80, 55))
    Object.defineProperties(menu, { offsetWidth: { value: 80 }, offsetHeight: { value: 55 } })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 200 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 150 })
    showAnchored(trigger, [{ label: 'Action', fn: () => {} }])
    expect(document.activeElement).toBe(menu.firstElementChild)

    onScroll({ target: document } as unknown as Event)
    expect(menu.dataset.open).toBe('false')
    expect(menu.hasAttribute('inert')).toBe(true)
    expect(trigger.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(trigger)
  })

  it('leaves focus where it was when a scroll closes a menu that does not hold it', () => {
    document.body.innerHTML = '<div id="menu"></div><button id="trigger">More</button><input id="elsewhere">'
    const menu = document.getElementById('menu')!
    const trigger = document.getElementById('trigger')!
    const elsewhere = document.getElementById('elsewhere') as HTMLInputElement
    vi.spyOn(menu, 'getBoundingClientRect').mockReturnValue(new DOMRect(120, 100, 80, 55))
    Object.defineProperties(menu, { offsetWidth: { value: 80 }, offsetHeight: { value: 55 } })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 200 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 150 })
    showAnchored(trigger, [{ label: 'Action', fn: () => {} }])
    elsewhere.focus()
    expect(document.activeElement).toBe(elsewhere)

    onScroll({ target: document } as unknown as Event)
    expect(menu.dataset.open).toBe('false')
    expect(document.activeElement).toBe(elsewhere)
  })

  /* A pointer menu grows out of the point it was raised at. An anchored menu
     has no such point, and the shared host must not carry the previous one. */
  it('does not carry a pointer origin into an anchored open', () => {
    document.body.innerHTML = '<div id="menu"></div><button id="trigger">More</button>'
    const menu = document.getElementById('menu')!
    const trigger = document.getElementById('trigger')!
    vi.spyOn(menu, 'getBoundingClientRect').mockReturnValue(new DOMRect(120, 100, 80, 55))
    Object.defineProperties(menu, { offsetWidth: { value: 80 }, offsetHeight: { value: 55 } })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 200 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 150 })

    show(190, 140, [{ label: 'Pick', fn: () => {} }])
    expect(menu.style.getPropertyValue('--menu-origin')).not.toBe('')
    expect(menu.style.getPropertyValue('--menu-dx')).not.toBe('')
    expect(menu.style.getPropertyValue('--menu-dy')).not.toBe('')

    showAnchored(trigger, [{ label: 'Pick', fn: () => {} }])
    expect(menu.style.getPropertyValue('--menu-origin')).toBe('')
    expect(menu.style.getPropertyValue('--menu-dx')).toBe('')
    expect(menu.style.getPropertyValue('--menu-dy')).toBe('')
  })

  it('closes the menu that owns an action if the standing host is replaced', () => {
    document.body.innerHTML = '<div id="menu"></div>'
    const first = document.getElementById('menu')!
    show(0, 0, [{ label: 'Pick', fn: () => {} }])
    const button = first.querySelector('button') as HTMLButtonElement
    first.remove()
    document.body.innerHTML = '<div id="menu" data-open="true"></div>'
    button.click()
    expect(first.dataset.open).toBe('false')
    expect(document.getElementById('menu')!.dataset.open).toBe('true')
  })

  /* The menu comes down before the action runs, not after: an action whose own
     job is to raise the next menu would otherwise have it closed underneath it,
     in the same host. */
  it('closes before the action runs, so an action may raise the next menu', () => {
    document.body.innerHTML = '<div id="menu"></div>'
    const menu = document.getElementById('menu')!
    show(0, 0, [{ label: 'More', fn: () => show(5, 5, [{ label: 'Inner', fn: () => {} }]) }])
    ;(menu.querySelector('button') as HTMLButtonElement).click()
    expect(menu.dataset.open).toBe('true')
    expect(menu.innerHTML).toBe('<button>Inner</button>')
  })

  it('closes on an outside pointer and stays open for a pointer inside', () => {
    document.body.innerHTML =
      '<div id="menu" data-open="true"><button>Here</button></div><button id="away">Away</button>'
    document.addEventListener('pointerdown', onPointerDown, true)
    document.querySelector('#menu button')!.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))
    expect(document.getElementById('menu')!.dataset.open).toBe('true')
    document.getElementById('away')!.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))
    expect(document.getElementById('menu')!.dataset.open).toBe('false')
  })

  it('closes explicitly and tolerates a page without the menu host', () => {
    expect(() => close()).not.toThrow()
    expect(() => show(0, 0, [])).not.toThrow()
  })

  it('flips above its anchor when the room below is short, and shifts into the room', () => {
    document.body.innerHTML = '<div id="menu"></div>'
    const menu = document.getElementById('menu')!
    Object.defineProperties(menu, { offsetWidth: { value: 80 }, offsetHeight: { value: 50 } })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 200 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 150 })
    const anchor = new DOMRect(150, 90, 30, 20)
    show(anchor.left, anchor.bottom + 8, [{ label: 'Pick', fn: () => {} }], anchor)
    expect(menu.style.left).toBe('104px')
    expect(menu.style.top).toBe('32px')
  })

  it('takes the menu down when the page scrolls, but not on a scroll inside it', () => {
    document.body.innerHTML = '<div id="menu"></div>'
    const menu = document.getElementById('menu')!
    show(20, 30, [{ label: 'Pick', fn: () => {} }])
    onScroll({ target: menu } as unknown as Event)
    expect(menu.dataset.open).toBe('true')
    onScroll({ target: document } as unknown as Event)
    expect(menu.dataset.open).toBe('false')
  })

  it('leaves the menu standing for a scroll or press on a clipped tooltip', () => {
    document.body.innerHTML = '<div id="menu"></div>'
    const menu = document.getElementById('menu')!
    show(20, 30, [{ label: 'Pick', fn: () => {} }])
    const tip = document.createElement('div')
    tip.className = 'tipp'
    tip.dataset.on = 'true'
    tip.dataset.scroll = 'true'
    const line = document.createElement('span')
    tip.appendChild(line)
    document.body.appendChild(tip)
    onScroll({ target: tip } as unknown as Event)
    expect(menu.dataset.open).toBe('true')
    document.addEventListener('pointerdown', onPointerDown, true)
    try {
      line.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))
      expect(menu.dataset.open).toBe('true')
      document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))
      expect(menu.dataset.open).toBe('false')
    } finally {
      document.removeEventListener('pointerdown', onPointerDown, true)
    }
  })

  it('places the menu again when the window resizes', () => {
    document.body.innerHTML = '<div id="menu"></div>'
    const menu = document.getElementById('menu')!
    Object.defineProperties(menu, { offsetWidth: { value: 80 }, offsetHeight: { value: 50 } })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 400 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 300 })
    const anchor = new DOMRect(100, 200, 30, 20)
    show(anchor.left, anchor.bottom + 8, [{ label: 'Pick', fn: () => {} }], anchor)
    expect(menu.style.top).toBe('228px')
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 240 })
    onResize()
    expect(menu.style.top).toBe('142px')
  })

  it('keeps a menu anchored in the chat header from being pushed below it', () => {
    document.body.innerHTML =
      '<div id="menu"></div><div class="chat"><div class="top"><button id="more"></button></div></div>'
    const menu = document.getElementById('menu')!
    const chat = document.querySelector('.chat') as HTMLElement
    const top = document.querySelector('.top') as HTMLElement
    const trigger = document.getElementById('more') as HTMLElement
    box(chat, { top: 0, left: 0, width: 1000, height: 800 })
    box(top, { top: 0, left: 0, width: 1000, height: 52 })
    box(trigger, { top: 12, left: 900, width: 28, height: 28 })
    Object.defineProperties(menu, { offsetWidth: { value: 80 }, offsetHeight: { value: 50 } })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1000 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 800 })
    showAnchored(trigger, [{ label: 'Export', fn: () => {} }])
    expect(menu.style.left).toBe('848px')
    expect(menu.style.top).toBe('48px')
  })

  it('keeps a menu anchored in the dock from being flipped above by the lift', () => {
    document.body.innerHTML =
      '<div id="menu"></div><div class="chat"><div class="top"></div>' +
      '<div class="dock"><button id="inDock"></button></div></div>'
    const menu = document.getElementById('menu')!
    const chat = document.querySelector('.chat') as HTMLElement
    const top = document.querySelector('.top') as HTMLElement
    const dock = document.querySelector('.dock') as HTMLElement
    const trigger = document.getElementById('inDock') as HTMLElement
    box(chat, { top: 0, left: 0, width: 1000, height: 800 })
    box(top, { top: 0, left: 0, width: 1000, height: 52 })
    box(dock, { top: 550, left: 0, width: 1000, height: 250 })
    chat.style.setProperty('--lift', '150px')
    box(trigger, { top: 560, left: 900, width: 28, height: 28 })
    Object.defineProperties(menu, { offsetWidth: { value: 80 }, offsetHeight: { value: 80 } })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1000 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 800 })
    showAnchored(trigger, [{ label: 'Action', fn: () => {} }])
    expect(menu.style.top).toBe('596px')
  })

  it('re-reads an anchored trigger when the window resizes', () => {
    document.body.innerHTML = '<div id="menu"></div><button id="trigger">More</button>'
    const menu = document.getElementById('menu')!
    const trigger = document.getElementById('trigger') as HTMLElement
    let rect = new DOMRect(100, 200, 30, 20)
    trigger.getBoundingClientRect = () => rect
    Object.defineProperties(menu, { offsetWidth: { value: 80 }, offsetHeight: { value: 50 } })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 400 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 300 })
    show(rect.left, rect.bottom + MENU_GAP, [{ label: 'Pick', fn: () => {} }], { trigger, rect })
    expect(menu.style.left).toBe('100px')
    expect(menu.style.top).toBe('228px')
    rect = new DOMRect(150, 100, 30, 20)
    onResize()
    expect(menu.style.left).toBe('150px')
    expect(menu.style.top).toBe('128px')
  })

  it('grows an anchored menu from the trigger point when the room clamps it', () => {
    document.body.innerHTML = '<div id="menu"></div><button id="trigger">More</button>'
    const menu = document.getElementById('menu')!
    const trigger = document.getElementById('trigger') as HTMLElement
    trigger.getBoundingClientRect = () => new DOMRect(100, 150, 30, 20)
    Object.defineProperties(menu, { offsetWidth: { value: 80 }, offsetHeight: { value: 200 } })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 400 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 300 })
    const at = trigger.getBoundingClientRect()
    show(at.left, at.bottom + MENU_GAP, [{ label: 'Pick', fn: () => {} }], { trigger, rect: at })
    expect(menu.style.left).toBe('100px')
    expect(menu.style.top).toBe('84px')
    expect(menu.style.getPropertyValue('--menu-origin')).toBe('0px 94px')
  })

  it('anchors a menu raised inside an open veil to the window, not the chat behind it', () => {
    document.body.innerHTML =
      '<div id="menu"></div><div class="chat"><div class="top"></div></div>' +
      '<div class="veil setveil" data-open="true"><button id="filter"></button></div>'
    const menu = document.getElementById('menu')!
    const chat = document.querySelector('.chat') as HTMLElement
    const top = document.querySelector('.top') as HTMLElement
    const trigger = document.getElementById('filter') as HTMLElement
    box(chat, { top: 0, left: 0, width: 1000, height: 800 })
    box(top, { top: 0, left: 0, width: 1000, height: 52 })
    chat.style.setProperty('--lift', '146px')
    const rect = new DOMRect(300, 400, 32, 32)
    trigger.getBoundingClientRect = () => rect
    Object.defineProperties(menu, { offsetWidth: { value: 120 }, offsetHeight: { value: 300 } })
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1000 })
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 800 })
    show(rect.left, rect.bottom + MENU_GAP, [{ label: 'All', fn: () => {} }], { trigger, rect })
    expect(menu.style.top).toBe('440px')
  })
})
