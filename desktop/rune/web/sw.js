/* Service worker for the Rune web bundle. The page and every bundle asset
 * are network-first with a cached fallback, so a refresh always asks the
 * gateway for the current build and only an offline load reuses a copy.
 *
 * `__BUILD__` is replaced by web_bundle.py with a digest of the built bundle,
 * so every rebuild gets a new cache name and the activate step drops the old
 * one. The gateway answers these files with Cache-Control: no-cache, so the
 * browser revalidates both the worker and the assets it requests.
 */
const VERSION = '__BUILD__'
const CACHE = 'raven-rune-' + VERSION
const PAGE = '/'
const PAGE_TIMEOUT_MS = 4000

self.addEventListener('install', (event) => {
  event.waitUntil(self.skipWaiting())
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

async function networkFirst(request, cacheKey, timeoutMs) {
  const cache = await caches.open(CACHE)
  try {
    const pending = fetch(request)
    const response = timeoutMs ? await withTimeout(pending, timeoutMs) : await pending
    if (response && response.ok) {
      cache.put(cacheKey, response.clone()).catch(() => {})
    }
    return response
  } catch (error) {
    const cached = await cache.match(cacheKey)
    if (cached) return cached
    throw error
  }
}

function isBundleAsset(url) {
  return (
    url.pathname === '/app.js' ||
    url.pathname === '/app_bg.wasm' ||
    url.pathname === '/manifest.webmanifest' ||
    url.pathname.startsWith('/pwa/') ||
    url.pathname.startsWith('/snippets/') ||
    /^\/[^/]+\.(?:ttf|woff2?)$/.test(url.pathname)
  )
}

self.addEventListener('fetch', (event) => {
  const request = event.request
  if (request.method !== 'GET') return
  const url = new URL(request.url)
  if (url.origin !== self.location.origin) return
  if (request.mode === 'navigate') {
    if (url.pathname !== PAGE) return
    event.respondWith(networkFirst(request, PAGE, PAGE_TIMEOUT_MS))
    return
  }
  if (isBundleAsset(url)) {
    event.respondWith(networkFirst(request, request, 0))
  }
})
