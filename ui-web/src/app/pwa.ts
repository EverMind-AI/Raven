/* Progressive-web-app wiring: the service worker behind the page served at
 * `/`, registered only over http(s) and only after the page has loaded so it
 * never competes with the first frame. A page opened from disk or a browser
 * without service workers is left as it was. */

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
