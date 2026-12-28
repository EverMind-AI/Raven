// @vitest-environment happy-dom
/* The phone tab bar: folding on scroll, and leaving the fold when the page on
 * screen is one the strip does not carry.
 *
 * A folded bar stands on the current tab; a page without a tab in the strip
 * (Knowledge) has nothing to stand on, so the bar must come back out of the
 * fold there, dropping any flip still waiting on the hold window. */
import { act, cleanup, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import * as page from '../state/page'
import { PAGES } from '../state/pages'
import { PhoneTabs } from './PhoneTabs'

const tabs = (): HTMLElement => document.getElementById('chromeTabs') as HTMLElement
const current = (): Element | null => tabs().querySelector('[aria-current="page"]')

function scrollTo(main: HTMLElement, top: number): void {
  main.scrollTop = top
  main.dispatchEvent(new Event('scroll'))
}

function mount(): { scroll: HTMLElement; memoryWork: HTMLElement; ta: HTMLTextAreaElement; detail: HTMLElement } {
  document.body.innerHTML = `
    <div class="app">
      <div class="main">
        <div class="chat">
          <div class="scroll" id="scroll"></div>
          <div class="dtl"><div class="bd"></div></div>
          <div class="dock"><div class="dock-in"><textarea id="ta"></textarea></div></div>
        </div>
      </div>
      ${PAGES.map((p) => `<section class="page" id="${p.id}"><div class="work"></div></section>`).join('')}
    </div>`
  render(<PhoneTabs />)
  return {
    scroll: document.getElementById('scroll') as HTMLElement,
    memoryWork: document.querySelector('#memoryPage .work') as HTMLElement,
    ta: document.getElementById('ta') as HTMLTextAreaElement,
    detail: document.querySelector('.dtl .bd') as HTMLElement,
  }
}

beforeEach(() => {
  page._resetForTests()
  Object.defineProperty(window, 'innerHeight', { configurable: true, value: 900 })
})

afterEach(() => {
  cleanup()
  document.body.innerHTML = ''
})

describe('the phone tab bar', () => {
  it('folds on a downward scroll and opens on an upward one after the hold', async () => {
    const { scroll } = mount()
    act(() => scrollTo(scroll, 0))
    act(() => scrollTo(scroll, 60))
    expect(tabs().dataset.folded).toBe('true')
    expect(current()).toBeTruthy()

    /* The fold just changed: an upward scroll waits out the 320ms hold. */
    act(() => scrollTo(scroll, 20))
    expect(tabs().dataset.folded).toBe('true')
    await new Promise((resolve) => setTimeout(resolve, 340))
    expect(tabs().dataset.folded).toBe('false')
  })

  it('follows the page scrollers and ignores nested boxes inside them', () => {
    const { scroll, ta, detail } = mount()
    for (const inner of [ta, detail]) {
      act(() => scrollTo(inner, 0))
      act(() => scrollTo(inner, 60))
      expect(tabs().dataset.folded).toBe('false')
    }

    act(() => scrollTo(scroll, 0))
    act(() => scrollTo(scroll, 60))
    expect(tabs().dataset.folded).toBe('true')
  })

  it('scrolls the visible view to the top when its tab is tapped again', () => {
    const { scroll, memoryWork } = mount()
    const calls: string[] = []
    scroll.scrollTo = (() => { calls.push('scroll') }) as typeof scroll.scrollTo
    memoryWork.scrollTo = (() => { calls.push('memory') }) as typeof memoryWork.scrollTo

    act(() => scrollTo(scroll, 0))
    act(() => scrollTo(scroll, 5))
    act(() => {
      page.show('memoryPage')
    })
    act(() => scrollTo(memoryWork, 0))
    act(() => scrollTo(memoryWork, 5))
    act(() => {
      page.show(null)
    })
    act(() => {
      ;(document.querySelector('.chrome-tab') as HTMLButtonElement).click()
    })

    expect(calls).toEqual(['scroll'])
  })

  it('leaves the fold when the open page is one the strip does not carry', () => {
    const { scroll } = mount()
    act(() => scrollTo(scroll, 0))
    act(() => scrollTo(scroll, 60))
    expect(tabs().dataset.folded).toBe('true')

    act(() => {
      page.show('knowledgePage')
    })

    expect(tabs().dataset.empty).toBe('true')
    expect(current()).toBeNull()
    expect(tabs().dataset.folded).toBe('false')

    act(() => {
      ;(document.querySelector('.chrome-tab') as HTMLButtonElement).click()
    })
    expect(page.get()).toBeNull()
  })

  it('drops a pending fold when the view leaves while the hold is running', async () => {
    const { scroll } = mount()
    act(() => scrollTo(scroll, 0))
    act(() => scrollTo(scroll, 60))
    expect(tabs().dataset.folded).toBe('true')

    /* The fold just changed, so the next ask waits out the 320ms hold. */
    act(() => scrollTo(scroll, 40))
    expect(tabs().dataset.folded).toBe('true')
    act(() => scrollTo(scroll, 100))

    act(() => {
      page.show('knowledgePage')
    })
    await new Promise((resolve) => setTimeout(resolve, 360))

    expect(tabs().dataset.folded).toBe('false')
  })
})
