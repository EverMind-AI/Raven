// @vitest-environment happy-dom
/* The desktop shell's own way back from a gateway that is gone.
 *
 * The transport's rejoin loop is tuned for a browser tab and waits twenty
 * minutes before it calls the drop an auth failure. The shell owns the gateway
 * process, so after a minute with nothing answering /health it asks the shell
 * to redo the launch handshake instead. These cases pin that decision, the
 * probe that keeps a restarting gateway from triggering it, and the browser
 * tab that must not send anything.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { onConnectionState } from './connection'
import * as updates from './updates'

vi.mock('./updates', () => ({
  distMoved: vi.fn(async () => false),
  upgradeInFlight: vi.fn(() => false),
  upgradeKind: vi.fn(() => null),
  upMarkClear: vi.fn(),
  upMarkRead: vi.fn(() => null),
}))

const post = vi.fn()
let ua = ''

Object.defineProperty(navigator, 'userAgent', { configurable: true, get: () => ua })

function asShell(on: boolean): void {
  ua = on ? 'Mozilla/5.0 (Macintosh) RavenShell/1.0' : 'Mozilla/5.0 (Macintosh)'
  ;(window as unknown as { webkit?: unknown }).webkit = on
    ? { messageHandlers: { raven: { postMessage: post } } }
    : undefined
}

beforeEach(() => {
  vi.useFakeTimers()
  post.mockReset()
  ua = ''
  vi.mocked(updates.upgradeInFlight).mockReturnValue(false)
  vi.mocked(updates.upgradeKind).mockReturnValue(null)
  vi.mocked(updates.upMarkRead).mockReturnValue(null)
})

afterEach(async () => {
  await onConnectionState('closed')
  vi.clearAllTimers()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  delete (window as unknown as { webkit?: unknown }).webkit
})

describe('a shell page whose gateway stays gone', () => {
  it('asks the shell to relaunch once /health confirms nothing is listening', async () => {
    const fetchMock = vi.fn(() => Promise.reject(new Error('refused')))
    vi.stubGlobal('fetch', fetchMock)
    asShell(true)

    await onConnectionState('reconnecting', { attempt: 1 })
    await vi.advanceTimersByTimeAsync(60_000)

    expect(fetchMock).toHaveBeenCalledWith('/health', expect.objectContaining({ cache: 'no-store' }))
    expect(post).toHaveBeenCalledWith({ type: 'reauth' })
  })

  it('leaves a gateway that answers /health to the transport', async () => {
    const fetchMock = vi.fn(() => Promise.resolve({ ok: true }))
    vi.stubGlobal('fetch', fetchMock)
    asShell(true)

    await onConnectionState('reconnecting', { attempt: 1 })
    await vi.advanceTimersByTimeAsync(60_000)

    expect(fetchMock).toHaveBeenCalled()
    expect(post).not.toHaveBeenCalled()
  })

  it('does nothing in a browser tab', async () => {
    const fetchMock = vi.fn(() => Promise.reject(new Error('refused')))
    vi.stubGlobal('fetch', fetchMock)
    asShell(false)

    await onConnectionState('reconnecting', { attempt: 1 })
    await vi.advanceTimersByTimeAsync(60_000)

    expect(fetchMock).not.toHaveBeenCalled()
    expect(post).not.toHaveBeenCalled()
  })

  it('disarms when the socket comes back first', async () => {
    const fetchMock = vi.fn(() => Promise.reject(new Error('refused')))
    vi.stubGlobal('fetch', fetchMock)
    asShell(true)

    await onConnectionState('reconnecting', { attempt: 1 })
    await onConnectionState('reconnected')
    await vi.advanceTimersByTimeAsync(60_000)

    expect(fetchMock).not.toHaveBeenCalled()
    expect(post).not.toHaveBeenCalled()
  })

  /* An advertised update is a rail notice, not a running upgrade: the reader
     may still stop the gateway, and the relaunch must not be skipped for it. */
  it('still relaunches when an update is only advertised', async () => {
    const fetchMock = vi.fn(() => Promise.reject(new Error('refused')))
    vi.stubGlobal('fetch', fetchMock)
    vi.mocked(updates.upgradeKind).mockReturnValue('ver')
    asShell(true)

    await onConnectionState('reconnecting', { attempt: 1 })
    await vi.advanceTimersByTimeAsync(60_000)

    expect(fetchMock).toHaveBeenCalled()
    expect(post).toHaveBeenCalledWith({ type: 'reauth' })
  })

  /* A started upgrade leaves the marker and owns its own reload; the timer
     must not race that watcher. */
  it('leaves a running upgrade to its watcher', async () => {
    const fetchMock = vi.fn(() => Promise.reject(new Error('refused')))
    vi.stubGlobal('fetch', fetchMock)
    vi.mocked(updates.upMarkRead).mockReturnValue({ to: '1.2.3', t0: Date.now() })
    asShell(true)

    await onConnectionState('reconnecting', { attempt: 1 })
    await vi.advanceTimersByTimeAsync(60_000)

    expect(fetchMock).not.toHaveBeenCalled()
    expect(post).not.toHaveBeenCalled()
  })

  it('leaves a running watcher alone after its persisted mark expires', async () => {
    const fetchMock = vi.fn(() => Promise.reject(new Error('refused')))
    vi.stubGlobal('fetch', fetchMock)
    vi.mocked(updates.upMarkRead).mockReturnValue(null)
    vi.mocked(updates.upgradeInFlight).mockReturnValue(true)
    asShell(true)

    await onConnectionState('reconnecting', { attempt: 1 })
    await vi.advanceTimersByTimeAsync(60_000)

    expect(fetchMock).not.toHaveBeenCalled()
    expect(post).not.toHaveBeenCalled()
  })
})
