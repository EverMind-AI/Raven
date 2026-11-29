// @vitest-environment happy-dom
/* The shared drawer's glide wiring: the panel is content-sized only for an
 * open extAgents card, a new card is settled at its own height instead of
 * gliding from the old one, and a close leaves a running glide alone. The
 * primitive is covered in lib/glide.test.ts; this is the call site.
 */
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { App } from './App'
import { setTranslator } from './i18n/t'
import * as confirmStore from './state/confirm'
import * as detail from './state/detail'
import * as page from './state/page'

const wired = vi.hoisted(() => ({
  installs: [] as Array<{ panel: HTMLElement; content: HTMLElement; live: () => boolean }>,
  settles: 0,
  stops: 0,
}))

vi.mock('./lib/glide', () => ({
  glide: (panel: HTMLElement, content: HTMLElement, live: () => boolean) => {
    wired.installs.push({ panel, content, live })
    return {
      settle: () => {
        wired.settles += 1
      },
      stop: () => {
        wired.stops += 1
      },
    }
  },
}))

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

setTranslator((key) => key)
vi.spyOn(confirmStore, 'ask').mockImplementation(() => {})
vi.spyOn(page, 'navState').mockImplementation(() => ({ pages: [], btnOf: () => undefined }))

function render(): () => void {
  document.body.innerHTML = '<div id="splash"></div><div id="onb" hidden></div><div id="noJs"></div>'
  const root = createRoot(document.createElement('div'))
  act(() => {
    root.render(<App />)
  })
  return () => {
    act(() => root.unmount())
  }
}

beforeEach(() => {
  detail._resetForTests()
  wired.installs.length = 0
  wired.settles = 0
  wired.stops = 0
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('the detail drawer glide wiring', () => {
  it('installs one glide over the drawer, live only for an open extAgents card', () => {
    const unmount = render()
    expect(wired.installs).toHaveLength(1)
    const { panel, content, live } = wired.installs[0]!
    expect(panel.className).toBe('dpanel')
    expect(content.id).toBe('dBody')
    expect(live()).toBe(false)
    act(() => detail.open('memory'))
    expect(live()).toBe(false)
    act(() => detail.open('extAgents'))
    expect(live()).toBe(true)
    unmount()
  })

  it('settles on an open and on an owner change, leaves a close alone, and stops on unmount', () => {
    const unmount = render()
    expect(wired.settles).toBe(0)
    act(() => detail.open('memory'))
    expect(wired.settles).toBe(1)
    act(() => detail.open('extAgents'))
    expect(wired.settles).toBe(2)
    act(() => detail.close())
    expect(wired.settles).toBe(2)
    act(() => detail.open('extAgents'))
    expect(wired.settles).toBe(3)
    unmount()
    expect(wired.stops).toBe(1)
  })
})
