/* Service worker: the page is network-first with a cached fallback, the
 * fingerprinted assets are cache-first, and nothing else is touched.
 *
 * `__BUILD__` is replaced by ui-web/build.py with a digest of the built page,
 * so every rebuild gets a new cache name and the activate step drops the old
 * one. The page is the one file assembled per build, so a cached copy of "/"
 * always belongs to exactly one build.
 *
 * Never cached: anything outside this origin, any non-GET request, the websocket
 * (never seen here), and any request under / file routes the server answers as
 * API or content -- only navigations and /assets/ are intercepted.
 */
const VERSION = '__BUILD__'
const CACHE = 'raven-' + VERSION
const PAGE = '/'
const ASSETS = '/assets/'
const PAGE_TIMEOUT_MS = 4000

self.addEventListener('install', () => {
  self.skipWaiting()
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys()
      await Promise.all(
        keys
          .filter((key) => key.startsWith('raven-') && key !== CACHE)
          .map((key) => caches.delete(key)),
      )
      await self.clients.claim()
    })(),
  )
})

function withTimeout(promise, ms) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('timeout')), ms)
    promise.then(
      (value) => {
        clearTimeout(timer)
        resolve(value)
      },
      (error) => {
        clearTimeout(timer)
        reject(error)
      },
    )
  })
}

async function networkFirstPage(request) {
  const cache = await caches.open(CACHE)
  try {
    const response = await withTimeout(fetch(request), PAGE_TIMEOUT_MS)
    if (response && response.ok) {
      cache.put(PAGE, response.clone()).catch(() => {})
    }
    return response
  } catch (error) {
    const cached = await cache.match(PAGE)
    if (cached) return cached
    throw error
  }
}

async function cacheFirstAsset(request) {
  const cache = await caches.open(CACHE)
  const cached = await cache.match(request)
  if (cached) return cached
  const response = await fetch(request)
  if (response && response.ok) {
    cache.put(request, response.clone()).catch(() => {})
  }
  return response
}

self.addEventListener('fetch', (event) => {
  const request = event.request
  if (request.method !== 'GET') return
  const url = new URL(request.url)
  if (url.origin !== self.location.origin) return
  if (request.mode === 'navigate') {
    /* Only the app page is cached under "/": another page served at a path of
       its own (the sign-in page at /auth) is left entirely to the network. */
    if (url.pathname !== PAGE) return
    event.respondWith(networkFirstPage(request))
    return
  }
  if (url.pathname.startsWith(ASSETS) && !request.headers.has('range')) {
    event.respondWith(cacheFirstAsset(request))
  }
})
