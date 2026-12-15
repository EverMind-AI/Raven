import { createRoot } from 'react-dom/client'

import { AttTray, QueueList, SlashList, TurnLive } from './ComposerPage'
import * as history from './history'
import * as store from './store'
import './styles.css'
import { open as openTemplates } from './templates'
export * as turn from './turn'

import type { QueuedMessage } from './types'
import type { Root } from 'react-dom/client'

/* The composer island's face: the roots over the dock's containers, the
 * dock's own event wiring, and the verbs the page's own machinery calls --
 * the session pipeline and its runtime, the boot, the language repaint, the
 * update watch and the rail's leave.
 *
 * The roots are created on the first paint rather than at bundle time: this
 * script is assembled AHEAD of the page script (ui-web/build.py), so the
 * composer source does not exist yet when it evaluates. install() therefore
 * only registers listeners -- every handler reads the seams lazily, by which
 * time the page has published them.
 */

let roots: Root[] = []
let liveHost: HTMLElement | null = null

/* The tail row rides the end of #stage, which the transcript island owns a
 * lane host in and the session modules still wipe and park wholesale
 * (state/session/registry.ts, state/session/runtime.ts). So it gets a host of
 * its own, one `display: contents` element appended after the transcript's,
 * and the host is only attached while the row has something to say: a live
 * host turn, or delegated work still running after that turn ended. The row
 * used to be appended and removed the same way.
 *
 * Moved only when something new landed after it: re-inserting a node restarts
 * its CSS animation, so an unconditional append would make the glyph stutter
 * four times a second.
 */
function syncLiveHost(): void {
  const host = liveHost
  if (!host) return
  if (!store.liveVisible()) {
    host.remove()
    return
  }
  const stage = document.getElementById('stage')
  if (!stage) return
  if (stage.lastElementChild !== host) stage.appendChild(host)
}

function ensure(): void {
  if (roots.length) return
  const queued = document.getElementById('queued')
  const slashList = document.getElementById('slashList')
  const ta = store.field()
  if (!queued || !slashList || !ta) return
  /* The tray's container is not in the markup: it only exists once something
     is staged, and it belongs above the field inside the card. */
  let atts = document.getElementById('atts')
  if (!atts) {
    atts = document.createElement('div')
    atts.className = 'atts'
    atts.id = 'atts'
    atts.hidden = true
    const dock = ta.closest('.dock-in')
    if (dock) dock.insertBefore(atts, dock.querySelector('.field'))
  }
  liveHost = document.createElement('div')
  liveHost.dataset.cvl = '1'
  liveHost.style.display = 'contents'
  const qr = createRoot(queued)
  const ar = createRoot(atts)
  const sr = createRoot(slashList)
  const lr = createRoot(liveHost)
  qr.render(<QueueList />)
  ar.render(<AttTray />)
  sr.render(<SlashList />)
  lr.render(<TurnLive afterPaint={syncLiveHost} />)
  roots = [qr, ar, sr, lr]
  store.subscribe(syncLiveHost)
}

/* ── the verbs the page's own machinery calls ─────────────────────────── */

export function goPaint(): void {
  ensure()
  store.goPaint()
}

export function drawQueue(): void {
  ensure()
  store.drawQueue()
}

export const queuePush = (text: string, moveOn?: string): void => store.queuePush(text, moveOn)
export const say = (text: string): void => store.say(text)
export const queueShift = (): QueuedMessage | undefined => store.queueShift()
export const queueClear = (): void => store.queueClear()
export const queueSnapshot = (): QueuedMessage[] => store.queueSnapshot()
export const queueRestore = (items: QueuedMessage[]): void => store.queueRestore(items)
export const parkDraft = (): void => store.parkDraft()
export const loadDraft = (id: string | null): void => store.loadDraft(id)
export const dropDraft = (id: string | null): void => store.dropDraft(id)
export const claimDraft = (id: string | null): void => store.claimDraft(id)

export function drawMeter(): void {
  ensure()
  store.drawMeter()
}

/* The field's height cap is a share of the window, so it is recomputed on a
   resize -- registered with the page's other window listeners
   (state/globalListeners.ts), which is also the one caller that passes it an
   event it ignores. */
export function fitField(): void {
  ensure()
  store.fitField()
}

/* The draft debounce can still be in flight when the tab goes away. */
export function parkDraftNow(): void {
  store.parkDraftNow()
}

export function dockLift(): void {
  store.dockLift()
}

/* The history is ambient -- one shared file, one read per page -- so it is
   loaded beside the boot rather than per conversation. Called once the socket
   has been asked to connect, where a call made during the handshake is held
   until the open instead of failing as "not connected" (rpc/wsTransport.ts). */
export function initHistory(): void {
  void history.init()
}

export const liveAnchor = (): number => store.liveAnchor()

export function setLiveAnchor(ms: number): void {
  store.setLiveAnchor(ms)
}

/* ── the dock's wiring ────────────────────────────────────────────────── */

let picker: HTMLInputElement | null = null

/* The two verbs the "+" menu runs (src/chrome/PlusMenu.tsx): the file input
   and the template sheet are this island's, so the menu asks rather than
   reaching for either. */
export function pickFiles(): void {
  ensure()
  store.pickFiles(openPicker)
}

export function pickTemplate(): void {
  ensure()
  openTemplates()
}

function openPicker(): void {
  if (!picker) {
    picker = document.createElement('input')
    picker.type = 'file'
    picker.multiple = true
    picker.style.display = 'none'
    picker.onchange = () => {
      if (picker && picker.files) store.addFiles(picker.files)
      if (picker) picker.value = ''
    }
    document.body.appendChild(picker)
  }
  picker.click()
}

/* The `text/uri-list` the drag in flight carried when it began in this
   document, or '' while no drag that began here is under way. */
let pageDrag = ''

/* The files a `text/uri-list` names by this origin's own /file route. */
function filesIn(list: string): Array<{ path: string; url: string }> {
  const out: Array<{ path: string; url: string }> = []
  for (const line of list.split(/\r?\n/)) {
    const uri = line.trim()
    if (!uri || uri.startsWith('#')) continue
    let url: URL
    try {
      url = new URL(uri, location.href)
    } catch {
      continue
    }
    const path = url.searchParams.get('path')
    if (url.origin === location.origin && url.pathname === '/file' && path) out.push({ path, url: url.href })
  }
  return out
}

/* A picture dragged out of the transcript carries its file's address, but
   anything dragged in from elsewhere can name one of these addresses just as
   well -- so a dropped file is taken at its word only when the drag that began
   in this document carried it from its start. Matched by path rather than by
   the address as written, which the platform's own drag plumbing may respell
   on the way through. */
function pageFiles(list: string, carried: string): Array<{ path: string; url: string }> {
  const own = new Set(filesIn(carried).map((f) => f.path))
  return filesIn(list).filter((f) => own.has(f.path))
}

let wired = false

/* The document's dragstart and dragend, registered with its other listeners
 * (state/globalListeners): what a drag carries is read from the drag that
 * began in this document, wherever in it that was. */
export function onPageDragStart(e: DragEvent): void {
  pageDrag = e.dataTransfer?.getData('text/uri-list') || ''
}

export function onPageDragEnd(): void {
  pageDrag = ''
}

export function install(): void {
  if (wired) return
  const ta = store.field()
  if (!ta) return
  wired = true

  ta.addEventListener('input', () => {
    ensure()
    store.fieldInput()
  })
  ta.addEventListener('keydown', (e) => {
    ensure()
    store.fieldKeydown(e)
  })
  ta.addEventListener('blur', () => setTimeout(() => store.closeSlash(), 120))
  ta.addEventListener('paste', (e) => {
    if (!store.canAttach()) return
    const dt = (e as ClipboardEvent).clipboardData
    const files = dt ? [...dt.files] : []
    if (!files.length) return
    e.preventDefault()
    ensure()
    store.addFiles(files)
  })

  const go = document.getElementById('go')
  if (go) {
    go.onclick = () => {
      ensure()
      store.goClick()
    }
  }
  const grip = document.getElementById('composerGrip')
  if (grip) store.gripDrag(grip)
  /* The drop target exists only where a dropped file has somewhere to go: the
     demo canvas offers no upload, so it must not light up the field either. */
  const fieldBox = ta.closest('.field')
  if (fieldBox) {
    let depth = 0
    const over = (e: Event): void => { if (store.canAttach()) e.preventDefault() }
    fieldBox.addEventListener('dragenter', (e) => {
      if (!store.canAttach()) return
      over(e)
      depth += 1
      fieldBox.classList.add('drop')
    })
    fieldBox.addEventListener('dragover', over)
    fieldBox.addEventListener('dragleave', () => {
      depth -= 1
      if (depth <= 0) fieldBox.classList.remove('drop')
    })
    fieldBox.addEventListener('drop', (e) => {
      if (!store.canAttach()) return
      e.preventDefault()
      depth = 0
      fieldBox.classList.remove('drop')
      const carried = pageDrag
      pageDrag = ''
      const dt = (e as DragEvent).dataTransfer
      if (!dt) return
      /* Before the files: Chrome on macOS hands the same picture over as a File
         too, and the address is what keeps it from going up a second time. */
      const refs = pageFiles(dt.getData('text/uri-list'), carried)
      if (refs.length) {
        ensure()
        store.addPaths(refs)
        return
      }
      if (!dt.files.length) return
      ensure()
      store.addFiles(dt.files)
    })
  }

  const pill = document.getElementById('backpill')
  if (pill) pill.onclick = () => store.pillClick()
  const prev = document.getElementById('toppill')
  if (prev) prev.onclick = () => store.topClick()
  const sc = document.getElementById('scroll')
  if (sc) {
    sc.addEventListener('wheel', (e) => store.wheeled((e as WheelEvent).deltaY < 0), { passive: true })
    sc.addEventListener('scroll', () => store.scrolled())
  }
  /* Which pill is up is geometry, so both sizes matter: the scrollport's (a
     resized window) and the transcript's (a conversation arriving after the
     open, before any scroll). Without this a page opened at the top offered no
     way down until the reader touched the wheel. */
  if (sc && typeof ResizeObserver === 'function') {
    const jump = new ResizeObserver(() => store.pillPaint())
    jump.observe(sc)
    const stage = document.getElementById('stage')
    if (stage) jump.observe(stage)
  }

  const dock = document.querySelector('.dock')
  if (!dock) return
  /* Catches every reason the dock changes height -- typing, a pasted blob,
     queued rows, staged attachments -- without a call at each site. */
  if (typeof ResizeObserver === 'function') new ResizeObserver(() => store.dockLift()).observe(dock)
  /* A popover above the composer is absolutely positioned, so opening one never
     resizes the dock and the observer above never fires: without this the pill
     would ignore the popover, and worse, keep whatever offset it was last
     given. Safe against a loop -- dockLift writes to .chat, outside .dock. */
  if (typeof MutationObserver === 'function') {
    new MutationObserver((records) => { if (dockChanged(records, store.field())) store.dockLift() }).observe(dock, {
      subtree: true, childList: true, attributes: true, attributeOldValue: true,
      attributeFilter: ['data-open', 'hidden', 'style', 'class'],
    })
  }
  /* A closing popover keeps its box until the exit transition lands -- it is
     hidden with `visibility`, which flips only at the end -- so the lift taken
     when it closed still counts it. Measure again once the transition is over,
     or the tail keeps the popover's height reserved until the next dock write. */
  dock.addEventListener('transitionend', (e) => {
    if (e.target instanceof Element && e.target.closest('.pop')) store.dockLift()
  })
}

/* Whether a batch of records changed anything docked. A write of the value an
   attribute already had is a record too, and the send button's class is
   written on every keystroke; each attribute is compared from its first old
   value in the batch, so one written twice and back where it started is no
   change. The field's height is the field's to lift (store.fitField). */
export function dockChanged(records: MutationRecord[], ta: Element | null): boolean {
  const before = new Map<Element, Map<string, string | null>>()
  for (const r of records) {
    if (r.type === 'childList') return true
    const node = r.target as Element
    if (!r.attributeName || (node === ta && r.attributeName === 'style')) continue
    const seen = before.get(node) ?? new Map<string, string | null>()
    before.set(node, seen)
    if (!seen.has(r.attributeName)) seen.set(r.attributeName, r.oldValue)
  }
  for (const [node, seen] of before) {
    for (const [name, was] of seen) if (node.getAttribute(name) !== was) return true
  }
  return false
}

/* Test seam only: the roots and the listeners survive between tests. */
export function _resetForTests(): void {
  roots = []
  liveHost = null
  wired = false
  picker = null
  pageDrag = ''
}
