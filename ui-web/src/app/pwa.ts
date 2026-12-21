/* Progressive-web-app wiring: the status-bar colour and the service worker
 * behind the page served at `/`. The worker registers only over http(s) and
 * only after the page has loaded so it never competes with the first frame; a
 * page opened from disk or a browser without service workers is left as it
 * was. */

const THEME_LIGHT = '#ffffff'
const THEME_DARK = '#1a1713'

/* The status-bar colour: the explicit theme setting when one is pinned,
 * otherwise the system scheme the two media metas already follow. */
function themeColor(): string {
  const pinned = document.documentElement.dataset.theme
  if (pinned === 'light') return THEME_LIGHT
  if (pinned === 'dark') return THEME_DARK
  return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? THEME_DARK : THEME_LIGHT
}

function themeMetas(): HTMLMetaElement[] {
  return Array.from(document.head.children).filter(
    (el) => el.tagName === 'META' && el.getAttribute('name') === 'theme-color',
  ) as HTMLMetaElement[]
}

/** Writes the resolved colour onto the first theme-color meta and lifts its
 * media query, so the entry the browser picks follows the theme on screen. */
export function syncThemeColor(): void {
  const first = themeMetas()[0]
  if (!first) return
  first.setAttribute('content', themeColor())
  first.removeAttribute('media')
}

/** Keeps the status-bar colour in step with `data-theme` (written by
 * state/look.ts) and with system scheme changes while the theme is not pinned. */
export function installThemeColor(): void {
  syncThemeColor()
  if (typeof MutationObserver !== 'undefined') {
    new MutationObserver(syncThemeColor).observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme'],
    })
  }
  window.matchMedia?.('(prefers-color-scheme: dark)').addEventListener?.('change', syncThemeColor)
}

/** Registers `/sw.js`; a refused registration leaves the page working as before. */
export function installServiceWorker(): void {
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return
  if (location.protocol !== 'http:' && location.protocol !== 'https:') return
  const register = (): void => {
    navigator.serviceWorker.register('/sw.js').catch(() => {
      /* Offline reload stays unavailable; nothing else depends on the worker. */
    })
  }
  if (document.readyState === 'complete') register()
  else window.addEventListener('load', register, { once: true })
}
