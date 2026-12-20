// @vitest-environment happy-dom
import { act, render } from '@testing-library/react'
// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
import { afterEach, describe, expect, it } from 'vitest'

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
      const pop = host.querySelector<HTMLElement>('.workspace-md-pop')!
      details.getBoundingClientRect = () => new DOMRect(100, 350, 200, 28)
      Object.defineProperties(pop, { offsetHeight: { value: 100 } })
      Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 1000 })
      Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 600 })
      act(() => { details.open = true })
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
      const pop = host.querySelector<HTMLElement>('.workspace-md-pop')!
      host.getBoundingClientRect = () => new DOMRect(0, 250, 1000, 52)
      details.getBoundingClientRect = () => new DOMRect(900, 262, 80, 28)
      Object.defineProperties(pop, { offsetHeight: { value: 80 } })
      Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 1000 })
      Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 400 })
      act(() => { details.open = true })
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
    expect(pop).toMatch(/max-width: 100%/)
    expect(pop).not.toMatch(/calc\(100% - 28px\)/)
  })

  /* The slot around the button sits close to the bar's end at narrow widths,
     so the menu is laid against the header instead: both edges of that box
     are bounds it cannot leave. happy-dom has no layout, so the anchor is
     pinned as written; the geometry is measured in the browser. */
  it('lays the menu against the header, not the button slot', () => {
    const pop = rule('.workspace-md-pop')
    expect(pop).toMatch(/inset-inline-end: 0/)
    expect(pop).not.toMatch(/inset-inline-start: 0/)
    expect(pop).toMatch(/inset-block-start: calc\(100% \+ 6px\)/)
    expect(rule('.workspace-md-slot')).not.toMatch(/position: relative/)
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
