// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render } from '@testing-library/react'
// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { MarkdownDocument } from './MarkdownDocument'

/* The outline's shape is the document's own width. The pane is a column of the
   page, so a wide window with a narrow pane must still fold it away -- the
   measurement is stubbed here because happy-dom has no layout. */
const TEXT = '# Title\n\nlead\n\n## One\n\nbody\n\n## Two\n\nmore'

const setWidth = (width: number): (() => void) => {
  const descriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientWidth')
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => width })
  return () => {
    if (descriptor) Object.defineProperty(HTMLElement.prototype, 'clientWidth', descriptor)
    else Reflect.deleteProperty(HTMLElement.prototype, 'clientWidth')
  }
}

afterEach(() => {
  cleanup()
  Reflect.deleteProperty(HTMLElement.prototype, 'clientWidth')
})

describe('a markdown document outline', () => {
  it('draws the column when its own box is wide', () => {
    const restore = setWidth(1200)
    const view = render(<MarkdownDocument text={TEXT} />)
    expect(view.container.querySelector('.workspace-mddoc')?.getAttribute('data-wide')).toBe('1')
    restore()
  })

  it('folds the outline away when its own box is narrow, whatever the window is', () => {
    const restore = setWidth(640)
    const view = render(<MarkdownDocument text={TEXT} />)
    expect(view.container.querySelector('.workspace-mddoc')?.getAttribute('data-wide')).toBeNull()
    expect(view.container.querySelector('.workspace-md-outline')).not.toBeNull()
    /* Without a bar to mount into there is no second copy. */
    expect(view.container.querySelector('.workspace-md-menu')).toBeNull()
    restore()
  })

  it('mounts the fold-away outline into the bar it was given', () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    const view = render(<MarkdownDocument text={TEXT} menuSlot={host} />)
    expect(host.querySelector('.workspace-md-menu')).not.toBeNull()
    expect(view.container.querySelector('.workspace-md-menu')).toBeNull()
    restore()
    host.remove()
  })

  it('keeps the bar empty once the outline has a column of its own', () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(1200)
    render(<MarkdownDocument text={TEXT} menuSlot={host} />)
    expect(host.querySelector('.workspace-md-menu')).toBeNull()
    restore()
    host.remove()
  })

  it('re-measures the outline menu direction when the window resizes', () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      details.getBoundingClientRect = () => new DOMRect(100, 350, 200, 28)
      Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 1000 })
      Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 600 })
      act(() => { details.open = true })
      const pop = document.querySelector<HTMLElement>('.workspace-md-pop')!
      expect(pop.parentElement).toBe(document.body)
      Object.defineProperties(pop, {
        offsetWidth: { configurable: true, value: 216 },
        offsetHeight: { configurable: true, value: 100 },
      })
      act(() => { window.dispatchEvent(new Event('resize')) })
      expect(pop.dataset.flip).toBe('')
      Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 450 })
      act(() => { window.dispatchEvent(new Event('resize')) })
      expect(pop.dataset.flip).toBe('above')
    } finally {
      Reflect.deleteProperty(document.documentElement, 'clientWidth')
      Reflect.deleteProperty(document.documentElement, 'clientHeight')
      restore()
      host.remove()
    }
  })

  it('flips the outline menu against its positioned bar, not the slot inside it', () => {
    const host = document.createElement('header')
    host.className = 'workspace-preview-head'
    host.style.position = 'relative'
    document.body.appendChild(host)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      host.getBoundingClientRect = () => new DOMRect(0, 250, 1000, 52)
      details.getBoundingClientRect = () => new DOMRect(900, 262, 80, 28)
      Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 1000 })
      Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 400 })
      act(() => { details.open = true })
      const pop = document.querySelector<HTMLElement>('.workspace-md-pop')!
      Object.defineProperties(pop, {
        offsetWidth: { configurable: true, value: 216 },
        offsetHeight: { configurable: true, value: 80 },
      })
      act(() => { window.dispatchEvent(new Event('resize')) })
      /* The details' own box (bottom 290) would look like it fits below the
         room's 384px edge; the bar the list is positioned against ends at
         302, so the list would reach 388px and must open above. */
      expect(pop.dataset.flip).toBe('above')
    } finally {
      Reflect.deleteProperty(document.documentElement, 'clientWidth')
      Reflect.deleteProperty(document.documentElement, 'clientHeight')
      restore()
      host.remove()
    }
  })

  it('portals the outline menu out of a clipped desk pane and caps it to the room', () => {
    const pane = document.createElement('section')
    pane.className = 'desk-pane'
    pane.style.overflow = 'hidden'
    const header = document.createElement('header')
    const bar = document.createElement('div')
    bar.className = 'pane-head'
    bar.style.position = 'relative'
    const host = document.createElement('span')
    host.className = 'workspace-md-slot'
    bar.appendChild(host)
    header.appendChild(bar)
    pane.appendChild(header)
    document.body.appendChild(pane)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      /* The bottom pane's header is near the window's foot. */
      bar.getBoundingClientRect = () => new DOMRect(20, 420, 320, 48)
      details.getBoundingClientRect = () => new DOMRect(240, 430, 80, 28)
      Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 360 })
      Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 500 })
      act(() => { details.open = true })
      const pop = document.querySelector<HTMLElement>('.workspace-md-pop')!
      expect(pop.parentElement).toBe(document.body)
      expect(pane.contains(pop)).toBe(false)
      Object.defineProperties(pop, {
        offsetWidth: { configurable: true, value: 216 },
        offsetHeight: { configurable: true, value: 240 },
      })
      act(() => { window.dispatchEvent(new Event('resize')) })
      /* Room: left 16, right 344, top 16, bottom 484. The bar ends at 468, so
         the room below cannot hold the 240px list and it opens above. */
      expect(pop.dataset.flip).toBe('above')
      expect(pop.style.maxHeight).toBe('398px')
      expect(pop.style.top).toBe('174px')
      expect(pop.style.left).toBe('124px')
    } finally {
      Reflect.deleteProperty(document.documentElement, 'clientWidth')
      Reflect.deleteProperty(document.documentElement, 'clientHeight')
      restore()
      pane.remove()
    }
  })

  it('opens below a top workspace bar and caps the list to the room height', () => {
    const host = document.createElement('div')
    host.className = 'fbar'
    host.style.position = 'relative'
    document.body.appendChild(host)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      host.getBoundingClientRect = () => new DOMRect(0, 80, 400, 36)
      details.getBoundingClientRect = () => new DOMRect(300, 84, 80, 28)
      Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 400 })
      Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 300 })
      act(() => { details.open = true })
      const pop = document.querySelector<HTMLElement>('.workspace-md-pop')!
      Object.defineProperties(pop, {
        offsetWidth: { configurable: true, value: 216 },
        offsetHeight: { configurable: true, value: 260 },
      })
      act(() => { window.dispatchEvent(new Event('resize')) })
      /* Above the bar is the workspace header's room and never fits; below
         has 162px, which the list fills and scrolls inside. */
      expect(pop.dataset.flip).toBe('')
      expect(pop.style.maxHeight).toBe('162px')
      expect(pop.style.top).toBe('122px')
      expect(pop.style.left).toBe('168px')
    } finally {
      Reflect.deleteProperty(document.documentElement, 'clientWidth')
      Reflect.deleteProperty(document.documentElement, 'clientHeight')
      restore()
      host.remove()
    }
  })

  it('closes the portal menu on an outside press or a page scroll, not on its own scroll', () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      act(() => { details.open = true })
      const pop = document.querySelector<HTMLElement>('.workspace-md-pop')!
      act(() => { pop.dispatchEvent(new Event('scroll')) })
      expect(details.open).toBe(true)
      act(() => { document.dispatchEvent(new Event('scroll')) })
      expect(details.open).toBe(false)
      expect(document.querySelector('.workspace-md-pop')).toBeNull()

      act(() => { details.open = true })
      expect(document.querySelector('.workspace-md-pop')).not.toBeNull()
      act(() => { fireEvent.pointerDown(document.body) })
      expect(details.open).toBe(false)
      expect(document.querySelector('.workspace-md-pop')).toBeNull()
    } finally {
      restore()
      host.remove()
    }
  })

  it('keeps the outline menu open for a press, focus or scroll on a clipped tooltip', async () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      act(() => { details.open = true })
      const pop = document.querySelector<HTMLElement>('.workspace-md-pop')!
      const anchor = pop.querySelector<HTMLElement>('a')!
      const tip = document.createElement('div')
      tip.className = 'tipp'
      tip.dataset.on = 'true'
      tip.dataset.scroll = 'true'
      tip.tabIndex = 0
      const line = document.createElement('span')
      tip.appendChild(line)
      document.body.appendChild(tip)
      act(() => { fireEvent.pointerDown(line) })
      expect(details.open).toBe(true)
      act(() => { tip.dispatchEvent(new Event('scroll')) })
      expect(details.open).toBe(true)
      act(() => { line.dispatchEvent(new FocusEvent('focusin', { bubbles: true })) })
      expect(details.open).toBe(true)
      anchor.focus()
      act(() => {
        anchor.dispatchEvent(new FocusEvent('focusout', { bubbles: true, relatedTarget: tip }))
      })
      await act(async () => { await Promise.resolve() })
      expect(details.open).toBe(true)
      expect(document.querySelector('.workspace-md-pop')).not.toBeNull()
      act(() => { fireEvent.pointerDown(document.body) })
      expect(details.open).toBe(false)
      expect(document.querySelector('.workspace-md-pop')).toBeNull()
      tip.remove()
    } finally {
      restore()
      host.remove()
    }
  })

  it('leaves Escape aimed at a clipped tooltip to the tooltip while the outline menu stays open', () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      act(() => { details.open = true })
      const tip = document.createElement('div')
      tip.className = 'tipp'
      tip.dataset.on = 'true'
      tip.dataset.scroll = 'true'
      tip.tabIndex = 0
      const line = document.createElement('span')
      tip.appendChild(line)
      document.body.appendChild(tip)
      tip.focus()
      const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
      act(() => { tip.dispatchEvent(esc) })
      expect(esc.defaultPrevented).toBe(false)
      expect(details.open).toBe(true)
      expect(document.querySelector('.workspace-md-pop')).not.toBeNull()
      expect(document.activeElement).toBe(tip)
      tip.remove()
    } finally {
      restore()
      host.remove()
    }
  })

  it('takes the keyboard into the portal menu and returns it on Escape', () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      const summary = host.querySelector<HTMLElement>('summary')!
      act(() => { details.open = true })
      const pop = document.querySelector<HTMLElement>('.workspace-md-pop')!
      const anchors = [...pop.querySelectorAll<HTMLElement>('a')]
      summary.focus()
      fireEvent.keyDown(summary, { key: 'ArrowDown' })
      expect(document.activeElement).toBe(anchors[0])
      fireEvent.keyDown(anchors[0]!, { key: 'ArrowDown' })
      expect(document.activeElement).toBe(anchors[1])
      fireEvent.keyDown(anchors[1]!, { key: 'Escape' })
      expect(details.open).toBe(false)
      expect(document.activeElement).toBe(summary)
      expect(document.querySelector('.workspace-md-pop')).toBeNull()
    } finally {
      restore()
      host.remove()
    }
  })

  it('leaves Escape to a capture listener that already prevented it', () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    const consume = (event: KeyboardEvent): void => { event.preventDefault() }
    document.addEventListener('keydown', consume, true)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      act(() => { details.open = true })
      const pop = document.querySelector<HTMLElement>('.workspace-md-pop')!
      const anchor = pop.querySelector<HTMLElement>('a')!
      anchor.focus()
      const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
      act(() => { anchor.dispatchEvent(esc) })
      expect(esc.defaultPrevented).toBe(true)
      expect(details.open).toBe(true)
      expect(document.querySelector('.workspace-md-pop')).not.toBeNull()
    } finally {
      document.removeEventListener('keydown', consume, true)
      restore()
      host.remove()
    }
  })

  it('tabs out of the open outline menu to the controls beside it and closes', () => {
    const host = document.createElement('div')
    const before = document.createElement('button')
    const after = document.createElement('button')
    document.body.append(before, host, after)
    after.getBoundingClientRect = () => new DOMRect(0, 0, 10, 10)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      const summary = host.querySelector<HTMLElement>('summary')!
      act(() => { details.open = true })
      const pop = document.querySelector<HTMLElement>('.workspace-md-pop')!
      const anchors = [...pop.querySelectorAll<HTMLElement>('a')]
      summary.focus()
      fireEvent.keyDown(summary, { key: 'Tab' })
      expect(document.activeElement).toBe(anchors[0])
      fireEvent.keyDown(anchors[0]!, { key: 'Tab', shiftKey: true })
      expect(details.open).toBe(false)
      expect(document.activeElement).toBe(summary)
      expect(document.querySelector('.workspace-md-pop')).toBeNull()

      act(() => { details.open = true })
      const reopened = document.querySelector<HTMLElement>('.workspace-md-pop')!
      const nextAnchors = [...reopened.querySelectorAll<HTMLElement>('a')]
      const last = nextAnchors[nextAnchors.length - 1]!
      last.focus()
      fireEvent.keyDown(last, { key: 'Tab' })
      expect(details.open).toBe(false)
      expect(document.activeElement).toBe(after)
      expect(document.querySelector('.workspace-md-pop')).toBeNull()
    } finally {
      restore()
      before.remove()
      host.remove()
      after.remove()
    }
  })

  it('closes the open outline menu when focus leaves it for the page', async () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      const summary = host.querySelector<HTMLElement>('summary')!
      act(() => { details.open = true })
      const pop = document.querySelector<HTMLElement>('.workspace-md-pop')!
      const anchors = [...pop.querySelectorAll<HTMLElement>('a')]
      summary.focus()
      fireEvent.keyDown(summary, { key: 'Tab' })
      expect(document.activeElement).toBe(anchors[0])
      const outside = document.createElement('button')
      document.body.appendChild(outside)
      act(() => {
        outside.focus()
        anchors[0]!.dispatchEvent(new FocusEvent('focusout', { bubbles: true, relatedTarget: outside }))
      })
      await act(async () => { await Promise.resolve() })
      expect(details.open).toBe(false)
      expect(document.querySelector('.workspace-md-pop')).toBeNull()
      outside.remove()
    } finally {
      restore()
      host.remove()
    }
  })

  it('closes the outline menu when a real layer opens above it', async () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      const toggled: Array<{
        name: string
        make: () => HTMLElement
        open: (el: HTMLElement) => void
      }> = [
        {
          name: 'veil',
          make: () => { const el = document.createElement('div'); el.className = 'veil'; el.dataset.open = 'false'; return el },
          open: (el) => { el.dataset.open = 'true' },
        },
        {
          name: 'shared menu',
          make: () => { const el = document.createElement('div'); el.className = 'menu'; el.id = 'menu'; el.dataset.open = 'false'; return el },
          open: (el) => { el.dataset.open = 'true' },
        },
        {
          name: 'detail dialog',
          make: () => { const el = document.createElement('aside'); el.className = 'detail'; el.dataset.open = 'false'; return el },
          open: (el) => { el.dataset.open = 'true' },
        },
        {
          name: 'model picker',
          make: () => { const el = document.createElement('div'); el.className = 'mpick'; el.dataset.open = 'false'; return el },
          open: (el) => { el.dataset.open = 'true' },
        },
        {
          name: 'slash palette',
          make: () => { const el = document.createElement('div'); el.className = 'pop slash'; el.id = 'slashPop'; el.dataset.open = 'false'; return el },
          open: (el) => { el.dataset.open = 'true' },
        },
        {
          name: 'desk palette',
          make: () => { const el = document.createElement('div'); el.className = 'desk-palette'; el.dataset.phase = 'out'; return el },
          open: (el) => { el.dataset.phase = 'in' },
        },
      ]
      for (const layer of toggled) {
        const el = layer.make()
        document.body.appendChild(el)
        act(() => { details.open = true })
        expect(document.querySelector('.workspace-md-pop'), layer.name).not.toBeNull()
        await act(async () => {
          layer.open(el)
          await Promise.resolve()
        })
        expect(details.open, layer.name).toBe(false)
        expect(document.querySelector('.workspace-md-pop'), layer.name).toBeNull()
        el.remove()
      }
      const mounted = [
        () => { const el = document.createElement('div'); el.className = 'upshade'; return el },
        () => { const el = document.createElement('button'); el.className = 'lightbox'; return el },
      ]
      for (const make of mounted) {
        act(() => { details.open = true })
        expect(document.querySelector('.workspace-md-pop')).not.toBeNull()
        const el = make()
        await act(async () => {
          document.body.appendChild(el)
          await Promise.resolve()
        })
        expect(details.open).toBe(false)
        expect(document.querySelector('.workspace-md-pop')).toBeNull()
        el.remove()
      }
    } finally {
      restore()
      host.remove()
    }
  })

  it('skips the page-wide covering scan for mutations that cannot open a layer', async () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    const query = vi.spyOn(document, 'querySelector')
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      act(() => { details.open = true })
      expect(document.querySelector('.workspace-md-pop')).not.toBeNull()
      query.mockClear()
      const note = document.createElement('p')
      const other = document.createElement('div')
      await act(async () => {
        document.body.appendChild(note)
        document.body.appendChild(other)
        other.dataset.open = 'true'
        note.textContent = 'streamed text'
        await Promise.resolve()
      })
      expect(details.open).toBe(true)
      expect(document.querySelector('.workspace-md-pop')).not.toBeNull()
      expect(query.mock.calls.filter(([selector]) => typeof selector === 'string' && selector.includes('.desk-palette'))).toEqual([])
    } finally {
      query.mockRestore()
      restore()
      host.remove()
    }
  })

  it('leaves the menu open when an unrelated control loses focus', async () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      act(() => { details.open = true })
      expect(document.querySelector('.workspace-md-pop')).not.toBeNull()
      const outside = document.createElement('input')
      document.body.appendChild(outside)
      act(() => {
        outside.dispatchEvent(new FocusEvent('focusout', { bubbles: true, relatedTarget: document.body }))
      })
      await act(async () => { await Promise.resolve() })
      act(() => {
        outside.dispatchEvent(new FocusEvent('focusout', { bubbles: true }))
      })
      await act(async () => { await Promise.resolve() })
      expect(details.open).toBe(true)
      expect(document.querySelector('.workspace-md-pop')).not.toBeNull()
      outside.remove()
    } finally {
      restore()
      host.remove()
    }
  })

  it('keeps the menu open when the pointer presses blank space inside it', async () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      act(() => { details.open = true })
      const pop = document.querySelector<HTMLElement>('.workspace-md-pop')!
      const anchor = pop.querySelector<HTMLElement>('a')!
      let seen = 0
      pop.addEventListener('focusout', () => { seen += 1 })
      anchor.focus()
      expect(document.activeElement).toBe(anchor)
      act(() => { fireEvent.pointerDown(pop) })
      act(() => { anchor.blur() })
      if (!seen) {
        act(() => {
          anchor.dispatchEvent(new FocusEvent('focusout', { bubbles: true, relatedTarget: null }))
        })
      }
      await act(async () => { await Promise.resolve() })
      expect(document.activeElement).toBe(document.body)
      expect(details.open).toBe(true)
      expect(document.querySelector('.workspace-md-pop')).not.toBeNull()
    } finally {
      restore()
      host.remove()
    }
  })

  it('closes the menu when Tab moves focus back to the page after a blank press inside it', async () => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const restore = setWidth(640)
    try {
      render(<MarkdownDocument text={TEXT} menuSlot={host} />)
      const details = host.querySelector<HTMLDetailsElement>('.workspace-md-menu')!
      act(() => { details.open = true })
      const pop = document.querySelector<HTMLElement>('.workspace-md-pop')!
      const anchor = pop.querySelector<HTMLElement>('a')!
      anchor.focus()
      act(() => { fireEvent.pointerDown(pop) })
      act(() => { anchor.blur() })
      await act(async () => { await Promise.resolve() })
      expect(document.activeElement).toBe(document.body)
      expect(details.open).toBe(true)

      const outside = document.createElement('button')
      document.body.appendChild(outside)
      act(() => { outside.focus() })
      expect(document.activeElement).toBe(outside)
      expect(details.open).toBe(false)
      expect(document.querySelector('.workspace-md-pop')).toBeNull()
      outside.remove()
    } finally {
      restore()
      host.remove()
    }
  })
})

/* happy-dom has no layout, so the rules that make the fold-away button and its
   menu readable are pinned as written. */
describe('a markdown document outline, in the reader chrome', () => {
  const css = (): string => readFileSync('src/features/workspace/styles.css', 'utf8') as string
  const rule = (selector: string): string =>
    (css().match(new RegExp(`${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} \\{([\\s\\S]*?)\\}`)) as RegExpMatchArray)[1] as string

  it('matches the pane header tab pair, not the bar it was ported from', () => {
    const summary = rule('.workspace-md-menu summary')
    expect(summary).toMatch(/height: 28px/)
    expect(summary).toMatch(/border-radius: 8px/)
    expect(summary).not.toMatch(/min-height: 32px/)
  })

  it('opens a menu with a menu width rather than the button it hangs from', () => {
    const pop = rule('.workspace-md-pop')
    expect(pop).toMatch(/width: 216px/)
    expect(pop).toMatch(/max-width: calc\(100vw - 32px\)/)
    expect(pop).toMatch(/max-height: calc\(100vh - 32px\)/)
    expect(pop).toMatch(/overflow: auto/)
    expect(pop).not.toMatch(/calc\(100% - 28px\)/)
  })

  /* The list lives at the body and is placed from its bar's rect; happy-dom
     has no layout, so the fixed layer is pinned as written and the geometry is
     measured in the tests above. */
  it('lays the menu as a fixed body layer instead of inside the slot', () => {
    const pop = rule('.workspace-md-pop')
    expect(pop).toMatch(/position: fixed/)
    expect(pop).toMatch(/z-index: calc\(var\(--z-takeover\) \+ 1\)/)
    expect(pop).not.toMatch(/inset-block-start/)
    expect(pop).not.toMatch(/inset-inline-end/)
    expect(rule('.workspace-md-slot')).not.toMatch(/position: relative/)
  })

  it('keeps the portal menu above an expanded workspace', () => {
    const pop = rule('.workspace-md-pop')
    const page = readFileSync('src/styles/page.css', 'utf8') as string
    expect(pop).toMatch(/z-index: calc\(var\(--z-takeover\) \+ 1\)/)
    expect(page).toMatch(/\.split\[data-full="true"\] \.ws \{[^}]*z-index: var\(--z-takeover\)/)
  })

  it('positions every header the menu mounts into', () => {
    expect(css()).toMatch(/\.workspace-preview-head \{[^}]*position: relative/)
    const page = readFileSync('src/styles/page.css', 'utf8') as string
    expect(page).toMatch(/\.fbar \{[^}]*position: relative/)
    expect(page).toMatch(/\.pane-head \{[^}]*position: relative/)
  })

  /* Chromium grows an open <details> by 8px whatever its content is positioned
     as, and the header centres its items: unpinned, the button rode up 4px on
     every open. The menu itself is out of flow and needs no taller box. */
  it('does not move the button when the menu opens', () => {
    expect(rule('.workspace-md-menu')).toMatch(/height: 28px/)
  })

  /* The document's reading cap is a column's cap, and a pane that owns the
     whole window has no column beside it to leave blank. */
  it('fills a fullscreen pane and a page of its own, keeping its padding', () => {
    expect(css()).toMatch(/\[data-solo="true"\] \.workspace-mddoc \{[^}]*width: 100%; margin-inline: 0;/)
    expect(css()).toMatch(/html\[data-preview\] \.workspace-mddoc \{[^}]*width: 100%; margin-inline: 0;/)
  })
})
