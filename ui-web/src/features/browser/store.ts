import { t } from '../../i18n/t'
import { open as openUrl } from '../../lib/openUrl'
import { ds } from '../../state/sources'
import { sources } from '../../state/sources'
import { pane } from '../../state/wsPane'

import type { BrowserReply, BrowserSource, BrowserTabRow, ChromiumSource, FrameHead } from './types'

/* Page state, outside React on purpose: the panel drives this view imperatively
 * (state/ws.ts mounts and unmounts it per redraw, frames land from the
 * transport, the transcript's link trap opens pages), so the state lives in a
 * plain store those callers can reach, and the component subscribes.
 *
 * The paint/watch/poll machinery keeps the shape the page's own browser object
 * had before this module, field for field, so the two could be diffed.
 */

export interface BrowserState {
  /* -32601 from any browser.* call: the server does not have the surface at
     all, as opposed to `avail === false` (has it, cannot use it right now). */
  absent: boolean
  avail: boolean | null
  reason: string
  started: boolean
  headful: boolean
  url: string
  title: string
  err: string
  /* A key, a piece of text or a tab action the page refused: a note beside
     the live view, not `err`, which draws a failed navigation over the whole
     stage. */
  inputNote: string
  loading: boolean
  canBack: boolean
  canFwd: boolean
  tabs: BrowserTabRow[]
  vp: [number, number]
  /* Whether a frame has ever landed on the stage: gates the waiting note. */
  hasFrame: boolean
}

const initial: BrowserState = {
  absent: false,
  avail: null,
  reason: '',
  started: false,
  headful: false,
  url: '',
  title: '',
  err: '',
  inputNote: '',
  loading: false,
  canBack: false,
  canFwd: false,
  tabs: [],
  vp: [1280, 800],
  hasFrame: false,
}

let state: BrowserState = { ...initial }
const listeners = new Set<() => void>()

export const get = (): BrowserState => state

export function subscribe(l: () => void): () => void {
  listeners.add(l)
  return () => listeners.delete(l)
}

/* patch() mutates without notifying -- the writes a later repaint picks up;
   set() notifies when a field actually moved, which is the repaint. Frames with
   unchanged metadata must cause no render at all. */
function patch(p: Partial<BrowserState>): void {
  state = { ...state, ...p }
  barSync()
}

function set(p: Partial<BrowserState>): void {
  let moved = false
  for (const k of Object.keys(p) as Array<keyof BrowserState>) {
    if (state[k] !== p[k]) {
      moved = true
      break
    }
  }
  state = { ...state, ...p }
  barSync()
  if (moved) for (const l of listeners) l()
}

let busy = false
let noWatch = false
let watching = false
let keepT: ReturnType<typeof setInterval> | null = null
let pollT: ReturnType<typeof setInterval> | null = null
let tabT: ReturnType<typeof setInterval> | null = null
let tabsBusy = false
let lastTried = ''
let lastBlob: Blob | null = null
let frameQ: Blob | null = null
let painting = false
const noFav = new Set<string>()

let host: HTMLElement | null = null
let canvasEl: HTMLCanvasElement | null = null
let stageEl: HTMLElement | null = null
let urlEl: HTMLInputElement | null = null

export const source = (): BrowserSource => ds('browser')
const chromium = (): ChromiumSource => source() as ChromiumSource

export function setHost(el: HTMLElement): void {
  host = el
}
export const hostEl = (): HTMLElement | null => host

export function setCanvas(el: HTMLCanvasElement | null): void {
  canvasEl = el
  if (el) {
    el.width = state.vp[0]
    el.height = state.vp[1]
  }
}
export const canvas = (): HTMLCanvasElement | null => canvasEl

export function setStage(el: HTMLElement | null): void {
  stageEl = el
}

export function setUrlEl(el: HTMLInputElement | null): void {
  urlEl = el
}
export const urlInput = (): HTMLInputElement | null => urlEl

/* The bar is uncontrolled, so React never rewrites its value and a state write
   that moves `url` only reaches the screen through this node. Every write goes
   through patch/set, so syncing there covers all of them -- as three call sites
   at the ends of the frame and poll paths did not: a close, an unstarted tabs
   reply and a shape-changed poll each set `url` and returned before one.
   Skipped while the bar has focus: a frame arriving mid-edit must not take the
   address out from under the reader. */
function barSync(): void {
  const bar = urlEl
  if (bar && document.activeElement !== bar && bar.value !== state.url) bar.value = state.url
}

export const noFavHas = (origin: string): boolean => noFav.has(origin)
export const noFavAdd = (origin: string): void => {
  noFav.add(origin)
}

export function showing(): boolean {
  const shown = pane().view()
  return shown.open && shown.tab === 'browser'
}

const gone = (e: unknown): boolean =>
  Boolean(e) && typeof e === 'object' && (e as { code?: number }).code === -32601

const detail = (e: unknown): string =>
  ((e as { data?: { detail?: string } })?.data?.detail) || (e as Error)?.message || String(e)

/* Which tab a strip row is. The index alone cannot answer: closing the active
   tab moves its neighbour into the same slot, and a same-url neighbour leaves
   both the index and the url unchanged. The driver's id stays with the page,
   so it is the whole answer when the server sends one; an older server sends
   none, and then the row's position and url are all there is. */
const tabIdentity = (tab: BrowserTabRow | undefined): string => {
  if (!tab) return ''
  return tab.id !== undefined ? `id:${tab.id}` : `row:${tab.index}:${tab.url}`
}

function b64Blob(b64: string): Blob {
  const s = atob(b64)
  const u = new Uint8Array(s.length)
  for (let i = 0; i < s.length; i++) u[i] = s.charCodeAt(i)
  return new Blob([u], { type: 'image/jpeg' })
}

/* Decode-and-draw with backpressure: while one frame is in createImageBitmap,
   arrivals overwrite frameQ instead of queueing, so after a decode stall the
   stage shows the page as it is now -- never a replay of where it has been. */
async function paint(blob: Blob): Promise<void> {
  frameQ = blob
  lastBlob = blob
  if (painting) return
  painting = true
  while (frameQ) {
    const b = frameQ
    frameQ = null
    try {
      const bmp = await createImageBitmap(b)
      const cv = canvasEl
      if (cv) {
        if (cv.width !== bmp.width || cv.height !== bmp.height) {
          cv.width = bmp.width
          cv.height = bmp.height
        }
        cv.getContext('2d')!.drawImage(bmp, 0, 0)
        if (!state.hasFrame) set({ hasFrame: true })
      }
      bmp.close()
    } catch {
      /* a torn frame; the next paint replaces it */
    }
  }
  painting = false
}

/* Repaints a rebuilt stage without waiting for a frame. */
export function repaintLast(): void {
  if (lastBlob) void paint(lastBlob)
}

export function onFrame(head: FrameHead, blob: Blob | null): void {
  if (frameMeta(head) && blob) void paint(blob)
}

function frameMeta(head: FrameHead): boolean {
  const navved = Boolean(head.url) && head.url !== state.url
  const p: Partial<BrowserState> = { avail: true, started: true }
  if (head.vw) patch({ vp: [head.vw, head.vh || state.vp[1]] })
  if (head.url) p.url = head.url
  if (navved) p.inputNote = ''
  let stopped = false
  if (typeof head.loading === 'boolean' && head.loading !== state.loading) {
    p.loading = head.loading
    stopped = !head.loading
  }
  /* Hidden: the facts are kept, the repaint is not -- the next draw reads
     them, which is where the metadata handler has always returned early. */
  if (!showing()) {
    patch(p)
    return false
  }
  set(p)
  if (stopped) void tabsSync()
  if (navved) void tabsSync()
  return true
}

function stateIn(r: BrowserReply): void {
  const p: Partial<BrowserState> = {}
  if (typeof r.loading === 'boolean') p.loading = r.loading
  if (typeof r.can_back === 'boolean') p.canBack = r.can_back
  if (typeof r.can_forward === 'boolean') p.canFwd = r.can_forward
  set(p)
}

/* Legacy pull path. Still used for: the first "is a browser even possible"
   ask, the idle wait for a page the agent might open, and the whole view on
   a server whose browser surface has no watch. */
export async function poll(force: boolean): Promise<void> {
  if (busy || state.absent) return
  /* The poll cancels its own timer once the panel stops showing, so a page
     left open behind a closed panel is not being screenshotted every second. */
  if (!force && !showing()) {
    tick(false)
    return
  }
  busy = true
  try {
    const r = await chromium().frame({ quality: 70 })
    const wasStarted = state.started
    const wasHeadful = state.headful
    const p: Partial<BrowserState> = {
      absent: false,
      avail: r.available !== false,
      reason: r.reason || r.error || '',
      started: !!r.started,
      headful: !!r.headful,
      url: r.url || '',
      title: r.title || '',
    }
    if (!r.started) {
      lastBlob = null
      p.hasFrame = false
    }
    if ((r.url || '') !== state.url) p.inputNote = ''
    set(p)
    /* Repaint-only-on-shape-change is the render diff now, but the frame and
       chrome below still belong to the unchanged-shape path alone. */
    if (wasStarted !== state.started || wasHeadful !== state.headful) return
    if (r.jpeg) void paint(b64Blob(r.jpeg))
    stateIn(r)
  } catch (e) {
    /* A server without the surface is not a failed screenshot: say so once
       and stop asking -- `absent` is the gate at the top of this function. */
    if (gone(e)) set({ absent: true, avail: false, reason: t('gui.br.absent'), err: '' })
    else set({ err: detail(e) })
  } finally {
    busy = false
  }
}

export function tick(on: boolean): void {
  if (pollT) {
    clearInterval(pollT)
    pollT = null
  }
  if (on) pollT = setInterval(() => void poll(false), 900)
}

export async function watch(on: boolean): Promise<void> {
  if (noWatch) {
    tick(on && showing())
    return
  }
  if (!on) {
    if (keepT) {
      clearInterval(keepT)
      keepT = null
    }
    if (watching) {
      watching = false
      chromium()
        .watch({ on: false })
        .catch(() => {})
    }
    tabTick(false)
    return
  }
  const r = stageEl && stageEl.getBoundingClientRect()
  const p: { on: boolean; quality: number; width?: number; height?: number } = { on: true, quality: 70 }
  if (r && r.width > 50 && r.height > 50) {
    p.width = Math.round(r.width)
    p.height = Math.round(r.height)
  }
  try {
    const res = await chromium().watch(p)
    watching = !!res.watching
    if (res.vw) patch({ vp: [res.vw, res.vh || state.vp[1]] })
    tick(false)
  } catch (e) {
    if (gone(e)) {
      noWatch = true
      tick(true)
      return
    }
    set({ err: (e as Error).message || String(e) })
  }
  /* Renewing with an unchanged size is a heartbeat, not a restart -- the
     server only reopens the screencast when the size or quality moved. */
  if (!keepT) {
    keepT = setInterval(() => {
      if (showing() && state.started) void watch(true)
      else void watch(false)
    }, 10000)
  }
}

export async function tabsSync(): Promise<void> {
  if (!showing() || !state.started || state.headful || tabsBusy) return
  tabsBusy = true
  try {
    const r = await chromium().tabs({ action: 'list' })
    const tabs = r.tabs || []
    if (JSON.stringify(tabs) !== JSON.stringify(state.tabs)) {
      const p: Partial<BrowserState> = { tabs }
      /* Another active tab is another page even when both hold the same url,
         and the agent can switch it without going through tabsAct: the note
         describes only the page it was refused on. Compared by the tab's own
         identity, because closing the active tab moves a neighbour into its
         slot without moving the index. A first listing has no previous active
         row to compare, so it is the strip learning its identity, not a page
         change. */
      const active = tabs.find((tab) => tab.active)
      const wasActive = state.tabs.find((tab) => tab.active)
      if (active && wasActive && tabIdentity(active) !== tabIdentity(wasActive)) {
        p.inputNote = ''
      }
      set(p)
    }
  } catch {
    /* no browser.tabs here: the strip just stays empty */
  }
  tabsBusy = false
}

export async function tabsAct(action: string, extra: { index?: number } = {}): Promise<void> {
  try {
    const r = await chromium().tabs({ action, ...extra })
    /* browser.tabs answers ok:false for a tab action the driver refused. That
       is not a stopped browser: keep the panel on the page it already shows,
       and say why beside it. `err` would draw the failed-navigation card over
       the whole stage and offer a retry that re-opens the last url, which is
       not what was refused. A page-level refusal on a successful action stays
       ok:true and is not this note. */
    if (r.ok === false) {
      /* An unavailable browser is not a refused tab action: there is no page
         left for the note to describe, so the stale view folds away the way
         poll folds it and the panel's unavailable note carries the reason. */
      if (r.available === false) {
        lastBlob = null
        set({
          avail: false,
          reason: r.error || '',
          started: false,
          url: '',
          tabs: [],
          hasFrame: false,
          inputNote: '',
        })
        return
      }
      if (r.error) set({ inputNote: r.error })
      return
    }
    const tabs = r.tabs || []
    if (!r.started) {
      lastBlob = null
      set({ started: false, url: '', tabs, hasFrame: false, inputNote: '' })
      return
    }
    const p: Partial<BrowserState> = { tabs }
    if (r.url !== undefined) p.url = r.url || state.url
    if (typeof r.loading === 'boolean') p.loading = r.loading
    if (typeof r.can_back === 'boolean') p.canBack = r.can_back
    if (typeof r.can_forward === 'boolean') p.canFwd = r.can_forward
    /* Another tab is another page even when both hold the same url, so a note
       about the page the reader just left must not travel with the switch. */
    const moved = p.url !== undefined && p.url !== state.url
    const closedActive =
      action === 'close' && state.tabs.some((tab) => tab.index === extra.index && tab.active)
    if (moved || closedActive || action === 'new' || action === 'activate') p.inputNote = ''
    set(p)
    if (action === 'new' && urlEl) {
      urlEl.focus()
      urlEl.select()
    }
    void watch(true)
    /* A static page repaints nothing after a tab switch, so the stream has no
       frame to push -- pull one so the stage shows the tab we just went to. */
    if (action === 'activate' || action === 'new') void poll(true)
  } catch (e) {
    set({ err: (e as Error).message || String(e) })
  }
}

export function tabTick(on: boolean): void {
  if (tabT) {
    clearInterval(tabT)
    tabT = null
  }
  if (on) tabT = setInterval(() => void tabsSync(), 2500)
}

export function input(payload: Record<string, unknown>): void {
  /* Clearing waits for a key or text the page took: a pointer or wheel step
     succeeds by merely arriving, and would wipe the note at once. */
  const keys = payload.kind === 'key' || payload.kind === 'text'
  chromium()
    .input(payload)
    /* A busy page answers browser.input as a result, not a rejection, so a key
       that could not be taken needs its reason read out to be shown at all. */
    .then((r) => {
      const res = r as { ok?: boolean; error?: string } | null | undefined
      if (res && res.ok === false && res.error) set({ inputNote: res.error })
      else if (keys) set({ inputNote: '' })
    })
    .catch((e: unknown) => set({ err: (e as Error).message || String(e) }))
  /* Pushed frames show the result on their own; only the poll fallback needs
     to go and look. */
  if (noWatch) setTimeout(() => void poll(true), 350)
}

export async function open(url: string): Promise<void> {
  set({ err: '', inputNote: '' })
  lastTried = url
  try {
    const r = await chromium().open({ url })
    const p: Partial<BrowserState> = { avail: r.available !== false }
    if (r.error) p.err = r.error
    set(p)
    stateIn(r)
  } catch (e) {
    /* A server without the surface is not a failed navigation: say so once,
       stop offering the panel, and let the next link go to the real browser. */
    if (gone(e)) set({ absent: true, avail: false, reason: t('gui.br.absent'), err: '' })
    else set({ err: detail(e) })
  }
  await poll(true)
  void tabsSync()
}

export async function go(action: string): Promise<void> {
  try {
    const r = await chromium().open({ action })
    if (r) {
      set({ err: r.error || '', inputNote: '' })
      stateIn(r)
    }
  } catch {
    /* state poll reports it */
  }
  await poll(true)
  void tabsSync()
}

export function retry(): void {
  set({ err: '' })
  if (lastTried) void open(lastTried)
}

export function dismissErr(): void {
  set({ err: '' })
}

export async function popout(): Promise<void> {
  void watch(false)
  try {
    const r = await chromium().mode({ headful: true })
    /* The relaunch keeps the url but replaces the page under the note. */
    set({ headful: !!r.headful, inputNote: '' })
  } catch {
    /* poll reports it */
  }
}

export async function popin(): Promise<void> {
  try {
    const r = await chromium().mode({ headful: false })
    /* The stage comes back on the relaunched page, not the note's. */
    set({ headful: !!r.headful, inputNote: '' })
  } catch {
    /* poll reports it */
  }
}

export async function closeBrowser(): Promise<void> {
  await chromium().close()
  lastBlob = null
  set({ started: false, url: '', hasFrame: false })
}

/* Leaving the browser view -- another tab, another session, the pane shut --
   must drop the watch; the pane's mount calls this on every repaint that lands
   somewhere else (features/workspace/store.ts). */
export function hidden(): void {
  void watch(false)
  tick(false)
}

/* The island's subscription to the pushed-frame hook. Called once the seam
   exists (the island bundle evaluates before the seam script does). */
export function hook(): void {
  const src = sources.browser
  if (src && src.embedded) src.onFrame = onFrame
}

/* Transcript links belong to the user's browser, never to workspace chrome.
   Registered in the capture phase with the page's other document listeners
   (state/globalListeners.ts), so a click on one is read before the transcript
   can act on it. */
export function trap(e: MouseEvent): void {
  if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return
  const el = e.target as Element | null
  const a = el && el.closest ? (el.closest('#scroll a[href]') as HTMLAnchorElement | null) : null
  if (!a || !/^https?:/i.test(a.href)) return
  e.preventDefault()
  openUrl(a.href)
}

export function installLinkTrap(): void {
  /* Subscribe to pushed frames as soon as the live source exists, so a page
     the agent opens before this view is ever shown is still tracked. */
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => hook())
  else hook()
}

/* Test seam only: module-level timers and flags survive between tests. */
export function _resetForTests(): void {
  watching = false
  if (keepT) {
    clearInterval(keepT)
    keepT = null
  }
  tick(false)
  tabTick(false)
  busy = false
  noWatch = false
  tabsBusy = false
  painting = false
  frameQ = null
  lastBlob = null
  lastTried = ''
  noFav.clear()
  host = null
  canvasEl = null
  stageEl = null
  urlEl = null
  state = { ...initial }
}
