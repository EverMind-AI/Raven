import { Loading03Icon } from '@hugeicons/core-free-icons'

import { SEND, SEND_PX, SEND_STROKE } from '../../components/Ico'
import { t } from '../../i18n/t'
import * as attachmentCache from '../../lib/attachmentCache'
import { readMessage } from '../../lib/attachments'
import { formatDuration } from '../../lib/duration'
import { readingImported } from '../../lib/imported'
import { IMG_EXT } from '../../lib/pictureExt'
import { excerpt, quotedMessage, validSelection, withQuote } from '../../lib/quote'
import { current as currentSession } from '../../lib/session'
import { draw as plusDraw } from '../../state/plus'
import { ds } from '../../state/sources'
import { makeStore } from '../../state/store'
import { show as toast } from '../../state/toast'
import { note as transcriptNote, shownLane } from '../transcript/mount'
import * as tail from '../transcript/tail'
import * as history from './history'
import * as turn from './turn'
import { previousUserTop } from './userjump'

import type { Quote } from '../../lib/quote'
import type { AnswerData, Lane } from '../transcript/types'
import type { Attachment, ComposerSource, QueuedMessage, SlashCmd, TemplateRow } from './types'

/* Plain external store, same shape as the other islands: the dock is driven
 * by callers that are not React. The turn machine advances the phase, the
 * queue drains into `send` and a session switch swaps in that conversation's
 * own draft and tray -- all of it state/session's (pipeline, runtime, registry,
 * residency, stages) -- so the state lives here where those can reach it and
 * the views subscribe.
 *
 * The live phase and the queue are composer state: every path that changes,
 * parks, or restores them goes through this island, so their ownership and
 * rendering cannot diverge.
 */

/* One running subagent as the waiting row draws it: a mark and a name, plus
   the task node its conversation pane is opened at.
   `preset`/`own` are AgentMark's own props, resolved by the page's wiring
   from the subagents roster. */
export interface SubagentOrb {
  key: string
  name: string
  preset: string | null
  own: boolean
  startedAt: number | null
  kind: 'spawn' | 'dag'
  rowId: string
  nodeId: string
}

export interface ComposerState {
  /* The open conversation's tray, mirrored for the views: what is staged
     belongs to `trays`, keyed like the text draft. */
  atts: Attachment[]
  quote: { original: string; note: Quote } | null
  queue: QueuedMessage[]
  /* The queue row being edited, by index, or null. The text itself stays in
     the uncontrolled input until it is committed, exactly as before: a store
     write per keystroke would repaint the row the reader is typing in. */
  editing: number | null
  slashOpen: boolean
  slashRows: SlashCmd[]
  slashSel: number
  /* The live turn row: shown while the page is busy, its clock anchored at
     `liveT0` and ticking through `tick`. */
  live: boolean
  tick: number
  /* How many delegated runs are still live, and the subagents among them
     that are running right now, pushed in by app/install.ts from the tasks
     store. Kept as plain data here rather than importing the sibling store:
     the page's wiring owns the one edge between the two domains. The count
     decides whether the waiting row shows; the orbs only say who is at work,
     so a graph between two waves keeps the row with no orb in it. */
  subagentRuns: number
  subagentOrbs: SubagentOrb[]
  /* Bumped by every paint asked for through features/composer/mount.tsx. The
     views read the page's own arrays through the source, so one counter is the
     whole subscription. */
  v: number
}

const initial: ComposerState = {
  atts: [], quote: null, queue: [], editing: null, slashOpen: false, slashRows: [], slashSel: 0,
  live: false, tick: 0, subagentRuns: 0, subagentOrbs: [], v: 0,
}

const store = makeStore<ComposerState>({ ...initial })

export const { get, subscribe } = store

/** A patch, merged into the page's state, with the version bumped. */
export function set(p: Partial<ComposerState>): void {
  store.set((prev) => ({ ...prev, ...p, v: prev.v + 1 }))
}

export const source = (): ComposerSource => ds('composer')

const el = <T extends HTMLElement>(id: string): T | null => document.getElementById(id) as T | null

export const durText = formatDuration

/* ── the field ────────────────────────────────────────────────────────── */

export const field = (): HTMLTextAreaElement | null => el<HTMLTextAreaElement>('ta')

const DRAFT_KEY = 'raven.gui.drafts'
const DRAFT_MAX = 30
let draftOwner: string | null = null
let draftTick: ReturnType<typeof setTimeout> | null = null

interface Draft {
  t: string
  at: number
}

type Drafts = Record<string, Draft>

function draftsRead(): Drafts {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(DRAFT_KEY) || 'null')
    return value && typeof value === 'object' ? value as Drafts : {}
  } catch {
    return {}
  }
}

function draftsWrite(all: Drafts): void {
  const keys = Object.keys(all)
  if (keys.length > DRAFT_MAX) {
    keys.sort((a, b) => (all[a]?.at || 0) - (all[b]?.at || 0))
      .slice(0, keys.length - DRAFT_MAX)
      .forEach((key) => delete all[key])
  }
  try {
    localStorage.setItem(DRAFT_KEY, JSON.stringify(all))
  } catch {
    /* Storage may be unavailable in private mode or over quota. */
  }
}

/* What the unsent belongs to: the open conversation, or 'new' while the first
   message has no session yet. The text draft and the tray share it, so a
   switch moves both. */
const ownerKey = (): string => draftOwner || currentSession() || 'new'

export function parkDraft(): void {
  const key = ownerKey()
  const text = field()?.value || ''
  const all = draftsRead()
  if (text.trim()) all[key] = { t: text, at: Date.now() }
  else delete all[key]
  draftsWrite(all)
}

export function loadDraft(id: string | null): void {
  const next = id || 'new'
  /* Only a real chat switch clears the quote; a same-chat reopen keeps it. */
  if (next !== ownerKey() && get().quote) trayPaint(get().atts, null)
  draftOwner = next
  /* A browse belongs to the conversation it started in: the text captured as
     its draft must not be written into another conversation's field. */
  history.reset()
  /* A switch starts a new transcript: the direction the last scroll took says
     nothing about where this one opens. */
  jumpReset()
  /* Above the guard: the tray is swapped even on the paths that run before the
     field is mounted, or the files of the conversation left behind stay on
     screen and ride the next message out. */
  traySet(draftOwner, trayOf(draftOwner))
  const ta = field()
  if (!ta) return
  ta.value = draftsRead()[draftOwner]?.t || ''
  fitField()
  goPaint()
}

function dropDraftText(key: string): void {
  const all = draftsRead()
  delete all[key]
  draftsWrite(all)
}

/* The conversation itself is gone -- this is the rail's delete -- so its tray
   goes with its text. Through the writer rather than the map, because the one
   deleted may be the conversation on screen. */
export function dropDraft(id: string | null): void {
  const key = id || 'new'
  dropDraftText(key)
  traySet(key, [])
}

export function claimDraft(id: string | null): void {
  if (draftOwner !== 'new') return
  const key = id || currentSession() || 'new'
  const staged = trays.get('new')
  if (staged) {
    trays.delete('new')
    trays.set(key, staged)
  }
  draftOwner = key
}

export function touchDraft(): void {
  if (draftTick) clearTimeout(draftTick)
  draftTick = setTimeout(parkDraft, 250)
}

/* Consuming the draft this conversation owns -- a send, a slash command -- takes
   the text only: what is staged has not been handed to anyone yet, and a command
   that compresses or clears the history is not the reader saying to throw the
   files away. `fireSend` empties the tray itself, through `takeAtts`, because
   the message it builds is where those files went. */
export function dropOwnedDraft(): void {
  if (draftTick) clearTimeout(draftTick)
  draftTick = null
  history.reset()
  dropDraftText(draftOwner || 'new')
}

/* A file on its own is a message -- "look at this" is what dropping it already
   said -- so an empty field with something attached must still be sendable. */
export const hasAtts = (): boolean => get().atts.length > 0

/* From the shared constants, not from its own copy of them: a sub-agent's
   composer renders the same arrow through `SendGlyph`, and the two drifted into
   different sizes and stroke weights while each held its own numbers. */
export const ICON_SEND = `<svg width="${SEND_PX}" height="${SEND_PX}" viewBox="0 0 24 24" fill="none"`
  + ` stroke="currentColor" stroke-width="${SEND_STROKE}" aria-hidden="true"><path d="${SEND}"/></svg>`
const ICON_STOP = '<svg width="10" height="10" viewBox="0 0 10 10" fill="currentColor" aria-hidden="true">'
  + '<rect width="10" height="10" rx="2"/></svg>'
/* The turn has been sent and nothing has come back yet: the design's spinner
   (HugeIcons loading-03), turning in place of the stop square. */
const ICON_SENDING = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"'
  + ' stroke-width="1.5" stroke-linecap="round" aria-hidden="true">'
  + Loading03Icon.map(([, a]) => `<path d="${(a as { d: string }).d}"/>`).join('') + '</svg>'

/* Which icon each button draws now. Every keystroke paints the button, and
   rewriting the same icon is a change inside the dock, which the dock's
   observer answers by measuring the page (mount.tsx); keyed by element so a
   remounted button starts over. */
const drawnIcon = new WeakMap<HTMLElement, string>()

function drawIcon(b: HTMLElement, svg: string): void {
  if (drawnIcon.get(b) === svg) return
  b.innerHTML = svg
  drawnIcon.set(b, svg)
}

/* The send/stop button. Written imperatively rather than rendered: it is one
   static element in page.html that half the page reaches by id, and the whole
   of its get() is four attributes. */
export function goPaint(): void {
  /* The "+" button rides this paint because it has no moment of its own: the
     dock is wired before the composer source exists (src/main.tsx installs the
     dock, then boots), and this is the repaint every state change and the boot
     itself ask for. */
  plusDraw()
  const ta = field()
  if (ta) ta.placeholder = placeholder()
  const b = el<HTMLButtonElement>('go')
  if (!b) return
  if (turn.busy() && turn.cancellable()) {
    const sending = turn.phase() === 'sending'
    b.disabled = false
    b.classList.add('halt')
    b.dataset.state = sending ? 'sending' : 'stop'
    drawIcon(b, sending ? ICON_SENDING : ICON_STOP)
    b.setAttribute('aria-label', t('gui.stop'))
    return
  }
  b.disabled = !(ta && ta.value.trim()) && !hasAtts()
  b.classList.remove('halt')
  delete b.dataset.state
  drawIcon(b, ICON_SEND)
  b.setAttribute('aria-label', t('gui.send'))
}

/* What the empty field says: what the reader can ask for on a draft, and what
   they can say next once the session exists. */
function placeholder(): string {
  if (currentSession() === null) return t('gui.composer_ph')
  return t('gui.composer.ph_session')
}

/* The field may take half the visual viewport, computed when asked rather than
   stored, so a resized window moves the cap with it. The visual viewport is
   also the one a soft keyboard shrinks -- iOS Safari leaves the window's own
   height and its resize event alone -- and `innerHeight` is the fallback for a
   browser that does not implement it. The stylesheet sets no cap of its own,
   so there is still no second number to keep in step. */
const fieldCeiling = (): number =>
  Math.round((window.visualViewport?.height ?? window.innerHeight) * 0.5)

/* The floor is today's resting height, which is the CSS min-height: read back
   rather than repeated, so the two cannot drift. */
const fieldFloor = (e: HTMLTextAreaElement): number => parseFloat(getComputedStyle(e).minHeight) || 52

/* The height a drag (or an arrow key) gave the field, or null while the
   content still decides it. Nothing renders from it directly, which is why it
   is module state rather than a store key. */
let manualHeight: number | null = null

function fieldBounds(e: HTMLTextAreaElement): { max: number; min: number } {
  const min = fieldFloor(e)
  return { max: Math.max(min, fieldCeiling()), min }
}

/* A textarea cannot size itself to its content, so the height is set here.
   The box is reset to auto before `scrollHeight` is read, because a box taller
   than its content reports the box rather than the content. A dragged height is
   the field's height, not a cap on the content: a short draft, an emptied field
   and a sent message all leave it where the reader put it, and a longer draft
   scrolls inside it. It is still re-clamped on every pass, so a window that
   shrank pulls the field back under the smaller ceiling instead of leaving it
   taller than half of one. This reads `manualHeight` and never writes it, so a
   keyboard that clamps the field for its duration gives the height back when
   it closes. */
export function fitField(): void {
  const e = field()
  if (!e) return
  const was = e.style.height
  if (manualHeight === null) {
    e.style.height = 'auto'
    e.style.height = Math.min(fieldCeiling(), e.scrollHeight) + 'px'
  } else {
    const { max, min } = fieldBounds(e)
    e.style.height = Math.round(Math.max(min, Math.min(manualHeight, max))) + 'px'
  }
  /* Only a height that moved moves what is docked over the field, and the lift
     is a forced layout of the whole page: most keystrokes leave the field as
     tall as it was. Every other change to the dock is the two observers'
     (mount.tsx). */
  if (e.style.height !== was) dockLift()
}

/* A drag step: the field's new height, clamped and written at once so the
   reader sees the drag under the pointer. The write and the lift below happen
   inside the move handler rather than on the next paint, so the transcript's
   reserve and the sheets stacked over the card travel with the pointer instead
   of a frame behind it. */
export function resizeField(px: number): void {
  const e = field()
  if (!e) return
  const { max, min } = fieldBounds(e)
  manualHeight = Math.round(Math.max(min, Math.min(max, px)))
  e.style.height = manualHeight + 'px'
  dockLift()
}

/* How far a press travels before it is a drag, the slop the page's other
   drags allow. A dragged height outlives the gesture, so a click's own jitter
   on the handle must not pin the field at its current height. */
const GRIP_SLOP = 4

/* The seam on the card's top edge: up raises the field, down lowers it, and
   the release leaves it where the pointer let go. The pointer is captured on
   the handle and the move writes the height directly, with no state and no
   re-render, for the reason `resizeField` gives. */
export function gripDrag(el: HTMLElement): void {
  el.tabIndex = 0
  el.addEventListener('pointerdown', (e) => {
    const ta = field()
    if (!ta) return
    e.preventDefault()
    e.stopPropagation()
    const pointerId = e.pointerId
    const startY = e.clientY
    const startH = ta.getBoundingClientRect().height
    el.dataset.drag = 'true'
    el.setPointerCapture(pointerId)
    document.body.style.userSelect = 'none'
    let dragging = false
    const move = (ev: PointerEvent): void => {
      if (ev.pointerId !== pointerId) return
      if (!dragging && Math.abs(ev.clientY - startY) < GRIP_SLOP) return
      dragging = true
      resizeField(startH + startY - ev.clientY)
    }
    const up = (): void => {
      el.removeEventListener('pointermove', move)
      el.removeEventListener('pointerup', up)
      el.removeEventListener('pointercancel', up)
      delete el.dataset.drag
      document.body.style.userSelect = ''
      fitField()
    }
    el.addEventListener('pointermove', move)
    el.addEventListener('pointerup', up)
    el.addEventListener('pointercancel', up)
  })
  /* The handle is a separator, so arrows move it: ten pixels a press, forty
     with Shift, the same step the pane grips take. A press sets the height
     the way a drag does, and the field keeps it the same way. */
  el.addEventListener('keydown', (e) => {
    const ta = field()
    if (!ta) return
    if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return
    e.preventDefault()
    const base = manualHeight ?? ta.getBoundingClientRect().height
    resizeField(base + (e.key === 'ArrowUp' ? (e.shiftKey ? 40 : 10) : -(e.shiftKey ? 40 : 10)))
    fitField()
  })
}

/* Written only on a real change: dockLift also runs per scroll event, and a
   style write there would invalidate layout on every frame of a flick. */
function publish(chat: HTMLElement, name: string, px: number): void {
  const v = px + 'px'
  if (chat.style.getPropertyValue(name) !== v) chat.style.setProperty(name, v)
}

/* Everything docked at the bottom moves: the composer grows with its content,
   queued rows and a clarify sheet stack above it. The pill hangs off .chat, a
   different positioned ancestor, so keeping them apart takes one measured
   number -- the distance from the chat column's bottom edge up to the top of
   the highest docked thing -- published for the CSS to offset against.

   A second number rides with it, `--lift-rest`: the same distance with the
   field at its resting height. The turn nav stands on that one, since it sits
   in the gutter beside the card and has nothing to clear when the field grows
   (features/transcript/styles.css): dragging the field taller moves the
   transcript's edge and leaves the nav's marks where they were.

   A third, `--lift-dock`, is the same distance without an open popover: the
   composer card and any sheets over it, which is what a popover hangs above
   and sizes itself against. The popover cannot use `--lift` for that, because
   an open slash palette is itself counted in `--lift` and would feed its own
   cap. */
export function dockLift(): void {
  const chat = document.querySelector<HTMLElement>('.chat')
  const dock = document.querySelector<HTMLElement>('.dock')
  if (!chat || !dock) return
  /* A dock that is not drawn -- an imported session's column has none --
     lifts nothing. Measured as it is below, its zero box would read as a dock
     the height of the whole column, and the transcript would fade out under it. */
  if (!dock.getClientRects().length) {
    publishLift(chat, 0, 0, 0)
    return
  }
  /* Measured against what the reader SEES, not the dock's box: the dock carries
     padding and an empty hint strip under the field, and offsetting against
     those parks the pill a finger's width above the composer for no reason. */
  let top = dock.getBoundingClientRect().bottom
  let dockTop = top
  let drawn = false
  /* Scoped to the dock on purpose: a clarify sheet lives in the transcript, so
     a global match would anchor the pill to wherever that sheet has scrolled.
     The card itself is included: its border and padding are visual height too,
     and measuring only its children parked the pill 6px into the glass.

     Every direct child counts, rather than a list of classes to keep in step.
     A strip docked above the card was not on the list, so the height it added
     went unmeasured: the chat reserved and faded for the card alone and the
     strip covered the tail of the transcript instead of moving it up. The live
     row sits inside a `display: contents` host (a direct child with no box of
     its own), so it is matched by its own class as well. */
  const boxes = [...dock.children, ...dock.querySelectorAll('.dock-in > *, .sheets > *, .turnlive')]
  boxes.forEach((n) => {
    const r = n.getBoundingClientRect()
    /* A closed popover stays in the layout so its close animation can start from
       wherever the open got to: hidden with `visibility`, not removed, so its box
       is still a box. Counting it reserved its height at the tail while it was
       shut, and the slash palette parked 39px of empty transcript above the card. */
    if (r.height > 0 && getComputedStyle(n).visibility !== 'hidden') {
      drawn = true
      top = Math.min(top, r.top)
      if (!n.classList.contains('pop')) dockTop = Math.min(dockTop, r.top)
    }
  })
  /* Every docked child hidden (the trajectory view leaves only an empty sheet
     rack) draws no box at all; the dock's own zero-height box still sits one
     gutter above the column's bottom, which is not something to lift over. */
  if (!drawn) {
    publishLift(chat, 0, 0, 0)
    return
  }
  const bottom = chat.getBoundingClientRect().bottom
  const lift = bottom - top
  const liftDock = bottom - dockTop
  /* Everything measured above rides on top of the field -- the sheets and the
     chip in flow, the slash popover off the card's top edge -- so the field's
     growth over its floor is exactly how far it pushed the highest of them up.
     A field that is not drawn (the trajectory view hides the card) grew
     nothing. */
  const ta = field()
  const grown = ta ? Math.max(0, ta.getBoundingClientRect().height - fieldFloor(ta)) : 0
  /* All published after every read: a write to .chat between two reads would
     lay the page out a second time. */
  publishLift(chat, Math.round(lift), Math.round(lift - grown), Math.round(liftDock))
}

/* The same three numbers on the root: the toasts host stands at the body,
   outside .chat, and could not inherit the column's own variables. */
function publishLift(chat: HTMLElement, lift: number, rest: number, dock: number): void {
  publish(chat, '--lift', lift)
  publish(chat, '--lift-rest', rest)
  publish(chat, '--lift-dock', dock)
  publish(document.documentElement, '--lift', lift)
  publish(document.documentElement, '--lift-rest', rest)
  publish(document.documentElement, '--lift-dock', dock)
}

/* ── the quick-jump pills ─────────────────────────────────────────────── */

const scroller = (): HTMLElement | null => el('scroll')

/* Where the last scroll went, and the position it started from. Null until the
   reader moves the transcript, so a conversation restored into the middle opens
   with both pills away. */
type Jump = 'down' | 'up'
let jumpDir: Jump | null = null
let jumpTop = 0

function jumpReset(): void {
  jumpDir = null
  jumpTop = 0
}

/* The down pill takes the reader to the newest message; the up pill to the
   question above the content at the top edge. At the two ends the only way left
   is back, so the edge wins over the direction -- scrolling up to the top must
   not leave the up pill pointing nowhere. The up pill is not offered when no
   question sits above that edge: there is nowhere for it to go. */
export function pillPaint(): void {
  const sc = scroller()
  const down = el('backpill')
  const up = el('toppill')
  if (!sc || (!down && !up)) return
  const room = sc.scrollHeight - sc.clientHeight
  const scrollable = room > 4
  const atTop = sc.scrollTop <= 2
  /* The box's end is the conversation's only when the Lane Window reaches the
     tail; a window short of it ends at a turn. */
  const atEnd = tail.atConversationEnd(sc, shownLane()?.winTo ?? 0)
  /* The first paint is the baseline the first scroll is measured from. */
  if (jumpDir === null) jumpTop = sc.scrollTop
  const upWanted = !!up && scrollable && (atEnd || (jumpDir === 'up' && !atTop))
  const target = upWanted ? previousUserTop(sc) : null
  const showDown = !!(down && scrollable && (atTop || (jumpDir === 'down' && !atEnd)))
  const showUp = upWanted && target !== null
  if (down) {
    down.hidden = !showDown
    if (showDown) {
      /* The offset must be current the moment it appears, not from whenever the
         last dock change left it. */
      dockLift()
      down.dataset.tip = t('gui.pill.bottom')
      down.setAttribute('aria-label', t('gui.pill.bottom'))
    }
  }
  if (up) {
    up.hidden = !showUp
    if (showUp) {
      up.dataset.tip = t('gui.pill.prev')
      up.setAttribute('aria-label', t('gui.pill.prev'))
    }
  }
}

export function pillClick(): void {
  tail.setStuck(true)
  tail.down()
  pillPaint()
}

export function topClick(): void {
  const sc = scroller()
  if (!sc) return
  const top = previousUserTop(sc)
  if (top === null) return
  /* Before the scroll: a token landing mid-animation must not haul the reader
     back to the tail. */
  tail.setStuck(false)
  jumpDir = 'up'
  jumpTop = sc.scrollTop
  sc.scrollTo({ top, behavior: 'smooth' })
  pillPaint()
}

export function scrolled(): void {
  const sc = scroller()
  if (!sc) return
  const atEnd = tail.atConversationEnd(sc, shownLane()?.winTo ?? 0)
  if (atEnd) tail.setStuck(true)
  const delta = sc.scrollTop - jumpTop
  if (Math.abs(delta) >= 1) {
    jumpDir = delta > 0 ? 'down' : 'up'
    jumpTop = sc.scrollTop
    /* A reader dragging the scrollbar or pressing Page Up is leaving the tail as
       surely as one turning the wheel, and the next token must not haul them
       back. Off the tail only: content shrinking can clamp scrollTop down while
       the reader is still at the end, which is not them going anywhere. */
    if (delta < 0 && !atEnd) tail.setStuck(false)
  }
  pillPaint()
}

export function wheeled(up: boolean): void {
  const sc = scroller()
  jumpDir = up ? 'up' : 'down'
  if (sc) jumpTop = sc.scrollTop
  if (up) tail.setStuck(false)
  pillPaint()
}

/* ── the queue ────────────────────────────────────────────────────────── */

export const queue = (): QueuedMessage[] => get().queue

export function queuePush(text: string, moveOn?: string): void {
  set({ queue: [...get().queue, moveOn ? { text, moveOn } : { text }], editing: null })
}

export function queueShift(): QueuedMessage | undefined {
  if (!get().queue.length) return undefined
  const [first, ...rest] = get().queue
  set({ queue: rest, editing: null })
  return first
}

export function queueClear(): void {
  set({ queue: [], editing: null })
}

export const queueSnapshot = (): QueuedMessage[] => [...get().queue]

export function queueRestore(items: QueuedMessage[]): void {
  set({ queue: [...items], editing: null })
}

export function drawQueue(): void {
  set({ editing: null })
}

export function editRow(i: number): void {
  set({ editing: i })
}

const attachmentNote = (paths: readonly string[]): string =>
  `${t('gui.att.note')}\n${paths.map((p) => `- ${p}`).join('\n')}`

export function commitRow(i: number, text: string): void {
  const next = [...get().queue]
  const row = next[i]
  if (row && text.trim()) {
    const body = text.trim()
    const reply = quotedMessage(row.text)
    const { atts } = readMessage(row.text)
    let rebuilt = reply ? withQuote(body, reply.quote) : body
    if (atts.length) rebuilt = `${rebuilt}\n\n${attachmentNote(atts)}`
    next[i] = { ...row, text: rebuilt }
  }
  set({ queue: next, editing: null })
}

export function cancelRow(): void {
  set({ editing: null })
}

export function removeRow(i: number): void {
  set({ queue: get().queue.filter((_, n) => n !== i), editing: null })
}

/* ── the meter and the live turn row ──────────────────────────────────── */

/* The strip under the field, plus the two things that follow from a turn
   being alive. The wording is the source's: the demo canvas reports the canned
   run's usage there, live mode leaves it empty and says it in the row instead. */
export function drawMeter(): void {
  const m = el('meter')
  if (m) m.textContent = source().meter()
  drawTurnLive()
  pillPaint()
}

/* ONE row for the whole life of a turn: it appears the moment the message is
   sent, stays pinned above the composer while the transcript streams under it,
   and leaves when the turn lands. One glyph, one clock -- the clock is what
   proves the stream is alive, since an animation on its own keeps dancing over
   a dead socket. */
let liveT0 = 0
let liveTick: ReturnType<typeof setInterval> | null = null

/* The clock's anchor, read and restored by the parked-turn machinery: a turn
   ten minutes in must not read "2s" after a round trip through another
   session. */
export const liveAnchor = (): number => liveT0
export function setLiveAnchor(ms: number): void {
  liveT0 = ms || 0
}

export const liveMs = (): number => (liveT0 ? Date.now() - liveT0 : 0)

/* The tasks store's live count and running subagents, pushed in from the
   page's wiring (app/install.ts) on every change and on a session reset.
   One-directional: the composer never imports the tasks domain, and the two
   graphs stay out of each other's closure. An unchanged push stores nothing,
   so the row does not repaint on every tasks-store tick. */
export function setSubagentWork(runs: number, orbs: SubagentOrb[]): void {
  const s = get()
  if (s.subagentRuns === runs && orbsKey(s.subagentOrbs) === orbsKey(orbs)) return
  set({ subagentRuns: runs, subagentOrbs: orbs })
}

const orbsKey = (orbs: readonly SubagentOrb[]): string =>
  orbs.map((o) => [
    o.key, o.name, o.preset ?? '', o.own ? 1 : 0, o.startedAt ?? '', o.kind, o.rowId, o.nodeId,
  ].join('|')).join('\n')

/* Whether delegated work is still running after the host's turn ended. The
   host has said everything it is going to say, but Raven is not done: the
   composer keeps one row above the input saying what the reader is waiting on.
   Gated on the turn being idle as well -- a host turn that is still streaming
   shows its own row, never this one. */
export const waitingForSubagents = (): boolean => !turn.busy() && get().subagentRuns > 0

/* Whether the dock's live-row host draws anything at all: the live row while
   the host works, the waiting row once only its sub-agents are left. One
   predicate for both readers (the component and the host that mounts it), so
   the row can never be attached and empty or detached and alive. */
export const liveVisible = (): boolean => get().live || waitingForSubagents()

export function drawTurnLive(): void {
  if (!turn.busy()) {
    if (liveTick) {
      clearInterval(liveTick)
      liveTick = null
    }
    liveT0 = 0
    if (get().live) set({ live: false })
    return
  }
  if (!liveT0) liveT0 = Date.now()
  if (!get().live) set({ live: true })
  else set({ tick: get().tick + 1 })
  if (liveTick) return
  liveTick = setInterval(() => {
    if (!turn.busy()) {
      drawTurnLive()
      return
    }
    set({ tick: get().tick + 1 })
  }, 250)
}

/* ── the attachment tray ──────────────────────────────────────────────── */

export const fmtSize = (n: number | null): string => (n === null ? ''
  : n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB`
  : n >= 1024 ? `${Math.round(n / 1024)} KB` : `${n} B`)

/* The tray's own container is the root React draws into, so its hidden flag is
   set here rather than rendered. */
function trayPaint(atts: Attachment[], quote = get().quote): void {
  const box = el('atts')
  if (box) box.hidden = !atts.length && !quote
  set({ atts, quote })
}

export function quoteAnswer(lane: Lane, source: AnswerData, selection?: string): void {
  const ta = field()
  if (!ta || ta.disabled || ta.readOnly || readingImported() || !lane.main || lane !== shownLane()) return
  const answer = lane.segs.filter(seg => seg.kind === 'answer').indexOf(source) + 1
  if (!answer || source.shown != null || !source.text.trim()) return
  if (selection !== undefined && !validSelection(selection)) return
  const note: Quote = selection === undefined
    ? { answer, text: excerpt(source.text) }
    : { answer, text: selection.trim(), selected: true }
  trayPaint(get().atts, { original: source.text, note })
  ta.focus()
}

export function removeQuote(): void {
  trayPaint(get().atts, null)
  field()?.focus()
}

/* One tray per conversation, filed under the draft's key: a file staged in one
   conversation is as unsent as the text typed next to it, and must not leave
   with another's message. Not persisted, unlike the text: a screenshot's data
   URL blows the storage quota on its own, and an upload still in flight means
   nothing after a reload. */
const trays = new Map<string, Attachment[]>()

const trayOf = (key: string): Attachment[] => trays.get(key) || []

/* The only writer. An upload that lands after the reader has moved on writes
   the tray it was staged in, and only the open one is painted. */
function traySet(key: string, next: Attachment[]): void {
  if (next.length) trays.set(key, next)
  else trays.delete(key)
  if (key !== ownerKey()) return
  /* Empty replacing empty is not a change: every rail click would otherwise
     repaint the dock of conversations that never staged a file. */
  if (!next.length && !get().atts.length) return
  trayPaint(next)
}

export function removeAtt(i: number): void {
  const atts = get().atts.slice()
  atts.splice(i, 1)
  traySet(ownerKey(), atts)
  goPaint()
}

/* How many staged files are still on their way up. A message must not leave
   carrying a path the server has not written yet. */
export const attsPending = (): number => get().atts.filter((a) => a.uploading).length

/* Hand the staged paths to whoever is sending, and clear the tray: the message
   itself is the record of what was handed over from here on. */
export function takeAtts(): string[] {
  const paths = get().atts.map((a) => String(a.path || '')).filter(Boolean)
  traySet(ownerKey(), [])
  goPaint()
  return paths
}

const failDetail = (e: unknown): string => {
  const o = e as { data?: { detail?: string }; message?: string }
  return (o && o.data && o.data.detail) || (o && o.message) || String(e)
}

/* Where a failed upload is reported: the transcript of the conversation it was
   staged in, or a toast once the reader has moved on -- a note written then
   would land in whatever conversation is open instead of that one. */
function sayFailed(owner: string, label: string, e: unknown): void {
  const detail = failDetail(e)
  if (owner === ownerKey()) transcriptNote(label, detail)
  else toast(`${label} · ${detail}`)
}

/* Whether files can be staged at all. False on the demo canvas, which has
   nowhere to put the bytes -- so it does not offer a drop target either. */
export function canAttach(): boolean {
  try {
    return !!source().upload
  } catch {
    return false
  }
}

/* Whether a deck template can be picked here: the live page installs the
   picker's calls, the demo canvas does not. */
export function canPickTemplate(): boolean {
  try {
    return !!source().templates
  } catch {
    return false
  }
}

/* A picked template is staged like a file that is still uploading -- the
   server is copying it under uploads -- and becomes an ordinary attachment
   once the path lands, named like an upload by the file the server wrote.
   The cover rides as the chip's picture, so the tray shows which template was
   picked rather than a file name. */
export function addTemplate(row: TemplateRow): void {
  const api = source().templates
  if (!api) return
  /* Captured once, so what the pick lands in is the conversation it was picked
     for however long the copy takes. */
  const owner = ownerKey()
  const entry: Attachment = { name: `${row.name}.pptx`, size: row.size, uploading: true, path: null, url: row.cover || null }
  traySet(owner, trayOf(owner).concat([entry]))
  goPaint()
  api.pick(row.name)
    .then((r) => {
      entry.path = r.abs_path || r.path
      entry.size = r.size
      entry.uploading = false
      if (entry.url) attachmentCache.set(entry.path, entry.url)
      traySet(owner, trayOf(owner).slice())
      goPaint()
    })
    .catch((e: unknown) => {
      traySet(owner, trayOf(owner).filter((a) => a !== entry))
      goPaint()
      sayFailed(owner, t('gui.tpl.fail', { name: row.label }), e)
    })
}

/* The picture types, each with the extension a file of that type goes up under
   when its own name spells no picture. Once the file is uploaded, its name is
   all that is left of its type, so the extension must be one the sent bubble
   draws as a picture -- a member of the shared table (lib/pictureExt). */
const PICTURE_EXT: Record<string, string> = {
  'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif', 'image/webp': 'webp',
  'image/bmp': 'bmp', 'image/avif': 'avif', 'image/svg+xml': 'svg',
  'image/x-icon': 'ico', 'image/vnd.microsoft.icon': 'ico',
}
/* By what name draws as a picture here: the shared image table, plus svg,
   which the viewer's fileKind gives its own kind. */
const PICTURE_NAMES = new Set([...IMG_EXT, 'svg'])

const namesPicture = (name: string): boolean => {
  const dot = name.lastIndexOf('.')
  return dot >= 0 && PICTURE_NAMES.has(name.slice(dot + 1).toLowerCase())
}

/* Chrome on macOS hands an image dragged in from another site as a File named
   `download`, the name its drop code falls back to, with the format in `type`
   alone. Everything past the upload -- the sent bubble, the file route, the
   reloaded history -- tells a picture by its extension, so the name is given
   the one its type says. */
function uploadName(file: File): string {
  const ext = PICTURE_EXT[file.type]
  return !ext || namesPicture(file.name) ? file.name : `${file.name}.${ext}`
}

/* A file already on show, attached where it is: a picture dragged out of the
   transcript names the file it was drawn from, and that path is handed over
   instead of the same bytes going up again as a second copy. `url` is the
   address the file is served at, which is what the chip draws a picture from. */
export function addPaths(refs: ReadonlyArray<{ path: string; url: string }>): void {
  const owner = ownerKey()
  const staged = refs.map(({ path, url }): Attachment => {
    const name = path.split(/[\\/]/).pop() || path
    return { name, size: null, uploading: false, path, url: namesPicture(name) ? url : null }
  })
  traySet(owner, trayOf(owner).concat(staged))
  goPaint()
}

/* Files are uploaded into <workspace>/uploads and handed to the agent as
   paths: every file tool is already workspace-scoped, so a path is all it
   needs. Bytes never ride inside the message.

   The path staged is the file the upload wrote (`abs_path`), not the short
   `uploads/<name>` the server answers as well: a session root can hold an
   `uploads/<name>` of its own, which the workspace pane lists and a drag stages
   by that very spelling, so only the absolute one says which of the two was
   meant. */
export function addFiles(files: ArrayLike<File>): void {
  const up = source().upload
  if (!up) return
  /* Captured once, before the read and the round trip: an upload that lands or
     fails after the reader has switched conversations belongs to the tray it
     was staged in, and a failure must clear the chip there rather than leave a
     ghost that refuses that conversation every later send. */
  const owner = ownerKey()
  Array.from(files).forEach((file) => {
    const name = uploadName(file)
    const entry: Attachment = { name, size: file.size, uploading: true, path: null, url: null }
    traySet(owner, trayOf(owner).concat([entry]))
    goPaint()
    const drop = (): void => {
      traySet(owner, trayOf(owner).filter((a) => a !== entry))
      goPaint()
    }
    const reader = new FileReader()
    reader.onload = () => {
      const dataUrl = String(reader.result)
      const b64 = dataUrl.split(',')[1] || ''
      /* Keep the bytes for display only: an image renders as itself in the
         composer, and once uploaded, keyed by path, in the sent bubble. */
      if (/^image\//.test(file.type || '')) entry.url = dataUrl
      up({ name, content_b64: b64 })
        .then((r) => {
          entry.path = r.abs_path || r.path
          entry.size = r.size
          entry.uploading = false
          if (entry.url) attachmentCache.set(entry.path, entry.url)
          traySet(owner, trayOf(owner).slice())
          goPaint()
        })
        .catch((e: unknown) => {
          drop()
          sayFailed(owner, t('gui.att.fail', { name }), e)
        })
    }
    reader.onerror = drop
    reader.readAsDataURL(file)
  })
}

/* ── the slash palette ────────────────────────────────────────────────── */

export const slashCmd = (x: SlashCmd): string => '/' + source().slashName(x.id)
export const slashDesc = (x: SlashCmd): string => source().slashHelp(x.id)

function popOpen(on: boolean): void {
  const pop = el('slashPop')
  if (!pop) return
  pop.dataset.open = String(on)
  /* `inert` in the same write as the flag: the rows outlive the close for the
     exit transition, and until then they must already be out of the tab order
     (the same commit the plus, workdir and permission popovers make). */
  if (on) pop.removeAttribute('inert')
  else pop.setAttribute('inert', '')
}

export const slashIsOpen = (): boolean => get().slashOpen

/* The palette is still on screen for `.pop`'s exit transition after `data-open`
   goes false, and clearing the rows in the same task left that frame an empty
   shell. The transition's own length decides how long they outlive the flag,
   because the dev motion panel's `--speed` scales it; 150ms is page.css's
   `--exit` at 1x and stays the fallback when no transition is readable. */
const SLASH_EXIT_MS = 150
let slashExit: ReturnType<typeof setTimeout> | null = null

function timeMs(value: string): number {
  const n = Number.parseFloat(value)
  if (!Number.isFinite(n)) return 0
  return value.trim().endsWith('ms') ? n : n * 1000
}

function slashExitMs(pop: HTMLElement): number {
  const css = getComputedStyle(pop)
  const durations = (css.transitionDuration || '').split(',').map(timeMs)
  const delays = (css.transitionDelay || '').split(',').map(timeMs)
  let longest = 0
  durations.forEach((duration, i) => {
    const total = duration + (delays[i % delays.length] || 0)
    if (total > longest) longest = total
  })
  return longest || SLASH_EXIT_MS
}

export function drawSlash(term: string): void {
  const q = term.slice(1).toLowerCase()
  const rows = source().slash.filter((x) => (!x.when || x.when())
    && (!q || x.id.includes(q) || source().slashName(x.id).toLowerCase().includes(q)
      || slashDesc(x).toLowerCase().includes(q)))
  if (!rows.length) {
    closeSlash()
    return
  }
  if (slashExit) { clearTimeout(slashExit); slashExit = null }
  popOpen(true)
  set({ slashRows: rows, slashSel: 0, slashOpen: true })
}

export function closeSlash(): void {
  popOpen(false)
  if (!get().slashOpen) return
  set({ slashOpen: false })
  if (slashExit) clearTimeout(slashExit)
  const pop = el('slashPop')
  slashExit = setTimeout(() => {
    slashExit = null
    set({ slashRows: [] })
  }, pop ? slashExitMs(pop) : SLASH_EXIT_MS)
}

export function moveSlash(d: number): void {
  const n = get().slashRows.length
  if (!n) return
  set({ slashSel: (get().slashSel + d + n) % n })
}

export function runSlash(x: SlashCmd | undefined): void {
  if (!x) return
  if (get().quote) { toast(t('gui.composer.quote_command')); return }
  closeSlash()
  const ta = field()
  if (ta) {
    /* The TUI records the command line like any other submitted text; a
       recalled slash command is still a thing the reader typed. Record the
       command that ran, not the prefix in the field: "/c" selected down to
       gui.compress executes "/compress", and history must replay that. */
    history.append(slashCmd(x))
    ta.value = ''
  }
  fitField()
  dropOwnedDraft()
  goPaint()
  x.fn()
}

export const slashSelected = (): SlashCmd | undefined => get().slashRows[get().slashSel]

/* ── sending ──────────────────────────────────────────────────────────── */

export function fireSend(): void {
  if (readingImported()) return
  const ta = field()
  const v = ta ? ta.value.trim() : ''
  if (!v && !hasAtts()) return
  const quote = get().quote
  /* Same grammar as ui-tui/src/domain/slash.ts: a command's name ends at
     whitespace or the end, so a path like /tmp/results.txt is ordinary text. */
  if (quote && /^\/[^\s/]*(?:\s|$)/.test(v)) { toast(t('gui.composer.quote_command')); return }
  if (quote) {
    /* A same-chat reload rebuilds the lane from disk, so the staged source
       instance can be replaced while the answer itself is unchanged. */
    const answer = shownLane()?.segs.filter(seg => seg.kind === 'answer')[quote.note.answer - 1]
    if (!answer || answer.text.trim() !== quote.original.trim()) {
      toast(t('gui.composer.missing'))
      return
    }
  }
  if (source().beforeSend?.()) return
  /* The tray is this island's, and so is what becomes of a staged file when the
     message leaves: the note is what the reader's own bubble renders from and
     what survives into session history. */
  const pending = attsPending()
  if (pending) {
    /* Before the field is cleared, which is a change: the page layer ran this
       same check AFTER this function had already emptied the textarea, so a
       send refused for a still-uploading file took the typed message with it. */
    transcriptNote(t('gui.att.pending'), t('gui.att.pending_body', { n: pending }))
    return
  }
  /* What the reader typed, not the generated "Files for you" block below:
     recalling an attachment-only message should not replay a file note. */
  history.append(v)
  let text = quote ? withQuote(v, quote.note) : v
  if (quote) trayPaint(get().atts, null)
  const staged = takeAtts()
  if (staged.length) {
    /* Handing over a file with nothing typed is a message in itself, so the note
       leads on its own rather than trailing a blank line -- which is what this
       plain concatenation gives, because `v` is already trimmed above. The line
       this replaces branched on `text.trim()` and picked between two strings
       that are equal for every input that can reach here; it made sense while
       the page layer received the raw field value, and stopped when the island
       started trimming before the hand-off. */
    text = `${text}\n\n${attachmentNote(staged)}`
  }
  if (ta) ta.value = ''
  fitField()
  dropOwnedDraft()
  source().send(text)
  goPaint()
}

/* A sentence sent on the reader's behalf from outside the field -- the note
   typed after a refused approval. Same door the field's Enter uses, so a busy
   turn queues it and an idle one sends it. */
export function say(text: string): void {
  const v = text.trim()
  if (v) source().send(v)
}

export function goClick(): void {
  if (turn.busy() && turn.cancellable()) source().stop()
  /* A busy turn that cannot be cancelled is still a live turn: the Send
     action stays functional and QUEUES the message, exactly what Enter does
     and what the button says it does. An inert click that neither sends nor
     queues would be a lie the label makes. */
  else fireSend()
}

/* Whether the file picker has anywhere to put the bytes. The demo canvas says
   so rather than opening a picker whose upload would go nowhere. */
export function pickFiles(open: () => void): void {
  if (source().upload) {
    open()
    return
  }
  const hint = source().pickHint
  if (hint) toast(hint)
}

/* ── the field's own keyboard and input ───────────────────────────────── */

/* An IME sends its keystrokes as keydown too, so while a composition is open
   Enter belongs to the input method: it commits the candidate being typed
   (letters included, which is how CJK users type Latin). keyCode 229 is the
   older spelling some IMEs still send instead of isComposing. */
export const composing = (e: { isComposing?: boolean; keyCode?: number }): boolean =>
  !!(e.isComposing || e.keyCode === 229)

export function parkDraftNow(): void {
  parkDraft()
}

export function appendPrompt(text: string): void {
  const ta = field()
  if (!ta || ta.disabled || ta.readOnly || readingImported()) return
  const separator = ta.value && !ta.value.endsWith('\n') ? '\n' : ''
  ta.setRangeText(separator + text, ta.value.length, ta.value.length, 'end')
  fieldInput()
  ta.focus()
}

export function fieldInput(): void {
  fitField()
  goPaint()
  const ta = field()
  const v = ta ? ta.value : ''
  /* A recalled entry stops being navigation state the moment it is edited;
     the edited text becomes the draft `down` past the newest entry restores. */
  history.detachEdited(v)
  if (v.startsWith('/') && !v.includes(' ')) drawSlash(v)
  else closeSlash()
  touchDraft()
}

/* A history recall writes the field directly: it is uncontrolled, so a store
   write would repaint the box mid-keystroke. The caret lands at the end like
   the TUI's `setInput`, which is also what makes an arrow walk a recalled
   multi-line entry line by line before leaving it. */
function writeHistory(value: string): void {
  const ta = field()
  if (!ta) return
  ta.value = value
  ta.setSelectionRange(value.length, value.length)
  fitField()
  goPaint()
  /* A recall bypasses fieldInput, so the palette would not reopen on its own.
     A recalled slash command must reopen it: otherwise Enter falls through to
     fireSend and sends "/clear" to the model as prompt text. */
  if (value.startsWith('/') && !value.includes(' ')) drawSlash(value)
  else closeSlash()
}

export function fieldKeydown(e: KeyboardEvent): void {
  /* the whole handler, not just Enter: arrows and Tab drive the candidate list
     while an IME is composing */
  if (composing(e)) return
  if (get().slashOpen) {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      moveSlash(1)
      return
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault()
      moveSlash(-1)
      return
    }
    if (e.key === 'Enter' || e.key === 'Tab') {
      e.preventDefault()
      runSlash(slashSelected())
      return
    }
    /* stopPropagation: the document handler also owns Escape, and dismissing
       the menu must not fall through to "interrupt the running turn" */
    if (e.key === 'Escape') {
      e.preventDefault()
      e.stopPropagation()
      closeSlash()
      return
    }
  }
  if (get().quote && (e.key === 'Escape' || (e.key === 'Backspace' && !e.repeat && !field()?.value))) {
    e.preventDefault()
    e.stopPropagation()
    removeQuote()
    return
  }
  /* History comes after the slash menu and before Enter, and only for a plain
     arrow: Shift is selecting text, Ctrl/Alt are the platform's own caret
     moves, and a selection is never navigation state. */
  if ((e.key === 'ArrowUp' || e.key === 'ArrowDown') && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
    const ta = field()
    if (ta && get().editing === null && ta.selectionStart === ta.selectionEnd) {
      const caret = ta.selectionStart
      const up = e.key === 'ArrowUp'
      /* The logical line, not the visual one: a long line the textarea wrapped
         still counts as one line, as it does in the TUI. */
      const edge = up ? !ta.value.slice(0, caret).includes('\n') : !ta.value.slice(caret).includes('\n')
      if (edge) {
        const next = history.navigate(up ? -1 : 1, ta.value)
        if (next !== null) {
          e.preventDefault()
          writeHistory(next)
          return
        }
      }
    }
  }
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    fireSend()
  }
}

/* Test seam only: module state survives between tests. */
export function _resetForTests(): void {
  if (liveTick) clearInterval(liveTick)
  if (draftTick) clearTimeout(draftTick)
  if (slashExit) clearTimeout(slashExit)
  liveTick = null
  liveT0 = 0
  draftOwner = null
  draftTick = null
  slashExit = null
  manualHeight = null
  jumpReset()
  trays.clear()
  history._resetForTests()
  store.set({ ...initial })
}
