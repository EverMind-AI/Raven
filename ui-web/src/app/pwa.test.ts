// @vitest-environment happy-dom
/* The status-bar colour: the explicit theme setting overrides the system
 * scheme, and a system-scheme change is followed while no theme is pinned. */
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { installThemeColor, syncThemeColor } from './pwa'

function prefersDark(dark: boolean): void {
  window.matchMedia = ((q: string) =>
    ({
      matches: dark && q.includes('dark'),
      media: q,
      addEventListener: () => {},
      removeEventListener: () => {},
    }) as unknown as MediaQueryList) as typeof window.matchMedia
}

const metas = (): HTMLMetaElement[] =>
  Array.from(document.head.querySelectorAll('meta[name="theme-color"]')) as HTMLMetaElement[]

/* What a browser picks: the first entry whose media query is absent or true. */
function activeColor(): string | null {
  const hit = metas().find((m) => {
    const media = m.getAttribute('media')
    return !media || window.matchMedia(media).matches
  })
  return hit?.getAttribute('content') ?? null
}

beforeEach(() => {
  document.head.innerHTML =
    '<meta name="theme-color" content="#ffffff" media="(prefers-color-scheme: light)" />' +
    '<meta name="theme-color" content="#1a1713" media="(prefers-color-scheme: dark)" />'
  delete document.documentElement.dataset.theme
  prefersDark(false)
})

afterEach(() => {
  delete document.documentElement.dataset.theme
  document.head.innerHTML = ''
})

describe('the status-bar colour', () => {
  it('keeps the light bar when the app pins light on a dark system', () => {
    prefersDark(true)
    document.documentElement.dataset.theme = 'light'
    installThemeColor()
    expect(activeColor()).toBe('#ffffff')
  })

  it('takes the dark bar when the reader picked dark on a light system', () => {
    prefersDark(false)
    document.documentElement.dataset.theme = 'dark'
    installThemeColor()
    expect(activeColor()).toBe('#1a1713')
  })

  it('follows the system scheme while no theme is pinned', () => {
    prefersDark(true)
    installThemeColor()
    expect(activeColor()).toBe('#1a1713')
  })

  it('follows a data-theme change after install and a direct sync', async () => {
    prefersDark(false)
    document.documentElement.dataset.theme = 'light'
    installThemeColor()
    expect(activeColor()).toBe('#ffffff')

    document.documentElement.dataset.theme = 'dark'
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(activeColor()).toBe('#1a1713')

    document.documentElement.dataset.theme = 'light'
    syncThemeColor()
    expect(activeColor()).toBe('#ffffff')
  })
})
