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

function mount(): HTMLElement {
  document.body.innerHTML = `<div class="app"><div class="main"></div>${PAGES.map((p) => `<section class="page" id="${p.id}"><div class="work"></div></section>`).join('')}</div>`
  render(<PhoneTabs />)
  return document.querySelector('.main') as HTMLElement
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
    const main = mount()
    act(() => scrollTo(main, 0))
    act(() => scrollTo(main, 60))
    expect(tabs().dataset.folded).toBe('true')
    expect(current()).toBeTruthy()

    /* The fold just changed: an upward scroll waits out the 320ms hold. */
    act(() => scrollTo(main, 20))
    expect(tabs().dataset.folded).toBe('true')
    await new Promise((resolve) => setTimeout(resolve, 340))
    expect(tabs().dataset.folded).toBe('false')
  })

  it('leaves the fold when the open page is one the strip does not carry', () => {
    const main = mount()
    act(() => scrollTo(main, 0))
    act(() => scrollTo(main, 60))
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
    const main = mount()
    act(() => scrollTo(main, 0))
    act(() => scrollTo(main, 60))
    expect(tabs().dataset.folded).toBe('true')

    /* The fold just changed, so the next ask waits out the 320ms hold. */
    act(() => scrollTo(main, 40))
    expect(tabs().dataset.folded).toBe('true')
    act(() => scrollTo(main, 100))

    act(() => {
      page.show('knowledgePage')
    })
    await new Promise((resolve) => setTimeout(resolve, 360))

    expect(tabs().dataset.folded).toBe('false')
  })
})
