/* The hover pill: which control is being pointed at or focused, and where its
 * label goes.
 *
 * One element for the whole window, because a pill drawn inside the control's
 * own parent was clipped by every panel edge it reached and covered by the
 * composer's glass -- a single layer outranks all of that, and the placer
 * keeps it inside the room the window leaves (state/room) instead of relying
 * on overflow.
 *
 * Placement prefers above (below for `.tipdn`), flips when the preferred side
 * would leave the room, and clamps inside it. It is measured, so the text
 * has to be on screen before the box is: the label is committed, then the pill
 * is raised, then it is measured and moved -- the order the writer had, and the
 * reason the commit below is synchronous.
 *
 * The layer itself comes from state/portals.ts, which is where the order of
 * everything standing at the body is declared: `.tipp` shares its `--z` step
 * with the update shade, so its place among the body's children is the whole
 * of which one covers the other.
 */
import * as portals from './portals'
import { roomOf, screen, visibleBounds } from './room'
import { makeStore } from './store'

import type { Box, Screen } from './room'

export interface Tip {
  /** The layer the pill is drawn in, once it stands at the body. */
  readonly host: HTMLElement | null
  /** The label of the control last pointed at or focused, or null before the first one. */
  readonly text: string | null
}

const store = makeStore<Tip>({ host: null, text: null })

/* The two claims the pill answers to, kept apart: a pointer crossing the page
   is not the reader leaving a control it focused, and a Tab is not the pointer
   arriving. `byPointer` says which one spoke last, so a Tab brings its control's
   label even under a resting pointer, and moving the pointer back wins again.
   Held rather than derived because `pointerover` fires for every descendant as
   well, and a pill that re-placed itself on each of those would jump while the
   pointer moved inside one button. */
let pointed: HTMLElement | null = null
let focused: HTMLElement | null = null
/* `focused` is the element carrying `data-tip`; when a wrapper such as
   TipWrap or a labelled row owns the label, that element cannot take focus.
   This is the element that actually received focus, for returning focus and
   measuring Tab order. */
let focusControl: HTMLElement | null = null
let byPointer = true
/* Focus the pointer raised -- the control was already pointed at when focus
   arrived -- belongs to that pointer visit; keyboard focus has no pointer to
   leave, so it stays. */
let focusFromPointer = false
let frame = 0
let leaveTimer: ReturnType<typeof setTimeout> | null = null
let pointerAt: { x: number; y: number } | null = null
let anchored = false
/* The control the standing pill was last placed for, so a move between two
   controls with the same label still starts the new one at the top. */
let shownEl: HTMLElement | null = null

export const { get, set, subscribe } = store

/* Whether an event belongs to the pill itself: a clipped wrapped label is a
   scroll region, so pointer and scroll events that land on it belong to the
   label rather than to the page underneath. */
function inPill(target: EventTarget | null): boolean {
  const host = get().host
  return !!host && target instanceof Node && host.contains(target)
}

/* Layers that answer Escape themselves while they are up: the hover pill, the
   document outline menu and its fold button, and the waterfall turn tip.
   Capture-phase sheet handlers leave key events aimed at them for the layer's
   own handling; a closed outline menu's summary and a lowered pill own no key
   handling. */
const SELF_ANSWERED = '.tipp[data-on="true"], .workspace-md-pop, .workspace-md-menu[open], .trajectory-wf-tip'

/** Whether a key event is aimed at a layer that owns its own Escape. Capture-
 *  phase sheet handlers leave these for the layer's own Escape and Tab
 *  handling. */
export function inPillLayer(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest(SELF_ANSWERED) !== null
}

export function inScrollableTip(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest('.tipp[data-on="true"][data-scroll="true"]') !== null
}

function clearLeave(): void {
  if (leaveTimer === null) return
  clearTimeout(leaveTimer)
  leaveTimer = null
}

function clearFocus(): void {
  focused = null
  focusControl = null
  focusFromPointer = false
}

/* A clipped wrapped pill can be entered and scrolled, so leaving the control
   waits briefly before dropping the pointer claim; entering the pill cancels
   the wait and keeps the label up. */
function interactivePill(): boolean {
  const host = get().host
  return !!host && host.dataset.scroll === 'true' && host.dataset.on === 'true'
}

function dropPointer(): void {
  pointed = null
  byPointer = true
  if (!focused) { lower(); return }
  if (frame) return
  frame = requestAnimationFrame(() => {
    frame = 0
    place()
  })
}

/* Synchronous, because the caller measures what it just wrote: the pill's own
   height decides whether the label goes above or below. */

/** Raises the layer, where the body's declared order files it. */
export function mount(): void {
  set({ host: portals.host('tip'), text: get().text })
}

/* A control whose label the pill can still show: on the page, and still
   carrying one. A slot holding anything else has to let go. */
function usable(el: HTMLElement | null): el is HTMLElement {
  return !!el && el.isConnected && !!el.dataset.tip
}

/* Whether the page shows any of a control: inside the window and inside every
   ancestor that clips it. A link scrolled out of the transcript's `.scroll` is
   still inside the window, and a pill pinned to the edge for a control nobody
   can see is worse than no pill. */
function onScreen(el: HTMLElement, bounds: Box): boolean {
  const r = el.getBoundingClientRect()
  let top = Math.max(r.top, bounds.top)
  let bottom = Math.min(r.bottom, bounds.bottom)
  let left = Math.max(r.left, bounds.left)
  let right = Math.min(r.right, bounds.right)
  if (bottom <= top || right <= left) return false
  for (let node = el.parentElement; node; node = node.parentElement) {
    const style = getComputedStyle(node)
    const clips = (value: string): boolean =>
      value === 'auto' || value === 'scroll' || value === 'hidden' || value === 'clip'
    if (!clips(style.overflowY) && !clips(style.overflowX)) continue
    const a = node.getBoundingClientRect()
    if (!a.width && !a.height) continue
    if (clips(style.overflowY)) { top = Math.max(top, a.top); bottom = Math.min(bottom, a.bottom) }
    if (clips(style.overflowX)) { left = Math.max(left, a.left); right = Math.min(right, a.right) }
    if (bottom <= top || right <= left) return false
  }
  return true
}

/* The control the pill is about: whichever claim spoke last, falling back to
   the other when the first has scrolled out of sight. The bounds measured for
   it are returned so placement reuses the same pass. */
function shownWithBounds(dom: Screen): { el: HTMLElement; bounds: Box } | null {
  if (!usable(focused)) { focused = null; focusControl = null }
  if (!usable(pointed)) pointed = null
  const first = byPointer ? pointed ?? focused : focused ?? pointed
  if (!first) return null
  const bounds = visibleBounds(first, dom)
  if (onScreen(first, bounds)) return { el: first, bounds }
  const other = first === pointed ? focused : pointed
  if (!other) return null
  const otherBounds = visibleBounds(other, dom)
  return onScreen(other, otherBounds) ? { el: other, bounds: otherBounds } : null
}

function shown(): HTMLElement | null {
  return shownWithBounds(screen())?.el ?? null
}

function place(): void {
  anchored = false
  const measured = shownWithBounds(screen())
  if (!measured) { lower(); return }
  const { el, bounds } = measured
  const text = el.dataset.tip
  if (!text) { lower(); return }
  const r = el.getBoundingClientRect()
  const room = roomOf(bounds)
  /* The store notifies synchronously (state/store.ts), and a scroll can call
     this many times; only a changed label is a write. */
  const state = get()
  const labelChanged = state.text !== text
  const targetChanged = el !== shownEl
  shownEl = el
  if (labelChanged) set({ host: state.host, text })
  const pill = get().host
  if (!pill) return
  if (labelChanged || targetChanged) pill.scrollTop = 0
  /* A label that is a sentence wraps to a fixed width instead of running the
     window's; the control says so with `data-tip-wrap`. Before the measure
     below, since wrapping is what decides the pill's height. */
  let wrap = el.hasAttribute('data-tip-wrap')
  pill.dataset.wrap = wrap ? 'true' : 'false'
  /* A label that is a card rather than a pill: the cost chart's hover card,
     which says so with `data-tip-card`. */
  pill.dataset.card = el.hasAttribute('data-tip-card') ? 'true' : 'false'
  /* A label that keeps its own line breaks, marked with `data-tip-lines`:
     a title and the file it came from must not fold into one clipped line. */
  pill.dataset.lines = el.hasAttribute('data-tip-lines') ? 'true' : 'false'
  /* Raised by focus rather than the pointer: a reader who cannot hover has no
     other way to read past the pill's edge, so this one may wrap and carry the
     whole label (page.css `.tipp[data-focus]`). A pointer on the same control
     uses the pointer form, which wraps only when its content overflows. */
  pill.dataset.focus = el === focused && pointed !== el ? 'true' : 'false'
  /* Capped to the room on both axes before measuring: a label wider than the
     room would be clamped at the left edge and overflow the right one, and one
     taller than the room would overflow the bottom after the top clamp. */
  const roomWidth = Math.max(0, room.right - room.left)
  const roomHeight = Math.max(0, room.bottom - room.top)
  pill.style.setProperty('--tip-room', `${roomWidth}px`)
  pill.style.setProperty('--tip-height', `${roomHeight}px`)
  /* The pill still wears its entrance -- `scale(.97)` and a few pixels toward
     the control -- until `data-on` flips below, so a rect sampled now is the
     first frame rather than the box that settles, which lands a label a few
     pixels off near an edge. Both properties are taken out of the sample the
     way lib/popover.ts's `parkedAt` takes the panel's entrance out of its own;
     the reflow after they go back is what lets the entrance run from there. */
  pill.style.setProperty('transition', 'none')
  pill.style.setProperty('transform', 'none')
  let tr = pill.getBoundingClientRect()
  /* A long path, url or model id cut by the room's width would end in an
     ellipsis with no other way to read it on a pointer hover; wrap it once
     the measured content overflows the pill. */
  if (!wrap && pill.scrollWidth > tr.width + 1) {
    wrap = true
    pill.dataset.wrap = 'true'
    tr = pill.getBoundingClientRect()
  }
  /* A label taller than the room scrolls instead of being cut off; it also
     takes the pointer and keyboard focus so its tail stays reachable. */
  const clipped = tr.height > roomHeight + 0.5 || pill.scrollHeight > pill.clientHeight + 1
  pill.dataset.scroll = clipped ? 'true' : 'false'
  if (clipped) pill.tabIndex = 0
  else {
    pill.removeAttribute('tabindex')
    pill.scrollTop = 0
  }
  const height = Math.min(tr.height, roomHeight)
  const below = el.classList.contains('tipdn')
  /* A full-height seam or a full-width row is much larger than its label, so
     centring on that box would pin the pill to the window edge instead of the
     pointer; it follows the pointer while the pointer is on it. */
  anchored = pointed === el && pointerAt !== null && (
    (r.width > tr.width + 32 && r.width > tr.width * 1.15)
    || (r.height > tr.height + 24 && r.height > tr.height * 1.15)
  )
  const at = anchored && pointerAt
    ? { top: pointerAt.y, bottom: pointerAt.y, left: pointerAt.x, right: pointerAt.x, width: 0, height: 0 }
    : r
  /* Prefer the side the control asks for (above, or below for `.tipdn`), flip
     to the other when that side has no room in the room, and otherwise clamp
     inside it. */
  const preferred = below ? at.bottom + 5 : at.top - height - 5
  const other = below ? at.top - height - 5 : at.bottom + 5
  const fits = (t: number): boolean => t >= room.top && t + height <= room.bottom
  let top = fits(preferred) ? preferred : fits(other) ? other : preferred
  top = Math.max(room.top, Math.min(top, Math.max(room.top, room.bottom - height)))
  /* The pill comes from the side of the control it sits on, so the entrance
     has to know which side that ended up being -- the flip above can put a
     label under a control that asked for it over. A pill above its control
     starts lower and grows from its own bottom edge; one below starts higher
     and grows from its top. Written before the transition comes back, so the
     offset is part of the frame the entrance starts from. */
  const under = top >= at.bottom
  pill.style.setProperty('--tip-offset', under ? '-4px' : '4px')
  pill.style.setProperty('--tip-origin', under ? '0%' : '100%')
  pill.style.left = `${Math.max(room.left, Math.min(at.left + at.width / 2 - tr.width / 2, Math.max(room.left, room.right - tr.width)))}px`
  pill.style.top = `${top}px`
  pill.style.removeProperty('transform')
  pill.style.removeProperty('transition')
  /* Removing the overrides and flipping `data-on` in one task would present
     `transform: none` on both sides of the change and the entrance would never
     start; this read commits the restored entrance as the before-change style
     first. */
  pill.getBoundingClientRect()
  pill.dataset.on = 'true'
}

/* A clipped pill can hold focus; lowering it must not leave focus on an
   invisible layer. Hand focus back to the control it belongs to, or let it go
   when none is left to take it. */
function returnPillFocus(pill: HTMLElement, owner: HTMLElement | null): void {
  if (!pill.contains(pill.ownerDocument.activeElement)) return
  const fallback = owner && owner.isConnected && !pill.contains(owner)
    ? fallbackControl(owner, null)
    : null
  const back = activeControl() ?? fallback
  if (back && !pill.contains(back) && canFocus(back)) back.focus({ preventScroll: true })
  if (pill.contains(pill.ownerDocument.activeElement)) pill.blur()
}

/* The label is left where it was: nothing reads it while the pill is down, and
   clearing it would make the next hover of the same control rewrite text that
   had not changed. */
function lower(handBack = true): void {
  const owner = shownEl
  shownEl = null
  const pill = get().host
  if (!pill) return
  if (handBack) returnPillFocus(pill, owner)
  pill.dataset.on = 'false'
  pill.dataset.scroll = 'false'
  pill.removeAttribute('tabindex')
  pill.scrollTop = 0
}

/** The pointer's claim on the label ends -- it left the control, or the page
 * scrolled under it. A focused control keeps its label while it is on screen;
 * scroll re-places it on one frame, because a scroll can fire many events per
 * frame and each placement measures the pill. */
export function hide(event?: Event): void {
  if (event && inPill(event.target)) return
  clearLeave()
  dropPointer()
}

/** The window changed size: put a standing pill back where it belongs. */
export function reflow(): void {
  if (pointed || focused) place()
}

function pointerPosition(event: Event): { x: number; y: number } | null {
  const pointer = event as PointerEvent
  if (typeof pointer.clientX !== 'number' || typeof pointer.clientY !== 'number') return null
  if (!Number.isFinite(pointer.clientX) || !Number.isFinite(pointer.clientY)) return null
  return { x: pointer.clientX, y: pointer.clientY }
}

function tipTarget(target: EventTarget | null): HTMLElement | null {
  const el = target as Element | null
  return el?.closest ? el.closest<HTMLElement>('[data-tip]') : null
}

function canFocus(el: HTMLElement): boolean {
  return el.tabIndex >= 0 && !el.matches(':disabled') && !el.closest('[inert]')
}

function editable(target: EventTarget | null): boolean {
  return target instanceof Element
    && !!target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])')
}

const TAB_STOPS = 'a[href], button, input, select, textarea, summary, [contenteditable], [tabindex]'

function firstFocusable(root: HTMLElement): HTMLElement | null {
  for (const child of root.children) {
    if (!(child instanceof HTMLElement)) continue
    if (canFocus(child)) return child
    const nested = firstFocusable(child)
    if (nested) return nested
  }
  return null
}

function focusableAncestor(el: HTMLElement): HTMLElement | null {
  for (let node = el.parentElement; node; node = node.parentElement) {
    if (canFocus(node)) return node
  }
  return null
}

function fallbackControl(owner: HTMLElement, previous: HTMLElement | null): HTMLElement | null {
  if (canFocus(owner)) return owner
  return firstFocusable(owner)
    ?? focusableAncestor(owner)
    ?? (previous && previous.isConnected && canFocus(previous) ? previous : null)
}

/** The pointer entering anything: the pill follows whatever declares a label,
 * and lets go of the label it left. */
export function follow(event: Event): void {
  if (inPill(event.target)) {
    clearLeave()
    return
  }
  const at = pointerPosition(event)
  if (at) pointerAt = at
  const next = tipTarget(event.target)
  if (next === pointed && byPointer) {
    clearLeave()
    return
  }
  clearLeave()
  if (!next && pointed && byPointer && interactivePill()) {
    leaveTimer = setTimeout(() => {
      leaveTimer = null
      if (!pointed) return
      if (focusFromPointer) clearFocus()
      dropPointer()
    }, 200)
    return
  }
  pointed = next
  byPointer = true
  /* A focus the pointer raised leaves with the pointer: the control did not
     ask to be read without one, and a claim left behind would hang the pill
     over whatever the pointer moved to. */
  if (focusFromPointer && next !== focused) clearFocus()
  place()
}

/** The pointer moving within a control: a pointer-anchored pill follows it,
 * re-placed at most once per frame. */
export function move(event: Event): void {
  if (inPill(event.target)) return
  const at = pointerPosition(event)
  if (!at) return
  pointerAt = at
  if (!anchored || !pointed) return
  if (frame) return
  frame = requestAnimationFrame(() => {
    frame = 0
    place()
  })
}

/* Focus reaches the same control through focusin/focusout, which bubble to the
   document the way pointerover does. Every focus counts, not only the
   keyboard's: a click raises the same claim, and it lasts while the pointer
   stays on the control. A control taking focus speaks for the pill; landing
   where there is no label says nothing about the pointer's claim, which
   stands. */
export function focus(event: Event): void {
  if (inPill(event.target)) {
    clearLeave()
    /* The pill has no label of its own: entering it hands the claim to the
       control whose label it is showing, not to a control focused before. */
    const previous = focusControl
    const owner = shown()
    if (owner) {
      focused = owner
      byPointer = false
      if (!previous?.isConnected || (previous !== owner && !owner.contains(previous))) {
        focusControl = fallbackControl(owner, previous)
      } else {
        focusControl = previous
      }
    } else {
      focusControl = null
    }
    focusFromPointer = false
    place()
    return
  }
  const next = tipTarget(event.target)
  const control = event.target instanceof HTMLElement ? event.target : null
  if (next === focused) {
    focusControl = next ? control : null
    return
  }
  focused = next
  focusControl = next ? control : null
  byPointer = false
  focusFromPointer = !!next && pointed === next
  place()
}

/* Leaving focus clears the focus claim only when the control losing it is the
   one holding it; a pointer still resting there keeps its label. */
export function blur(event: Event): void {
  const target = event.target as Element | null
  if (!target) return
  const to = (event as FocusEvent).relatedTarget
  if (inPill(target)) {
    if (inPill(to)) return
    clearFocus()
    place()
    return
  }
  /* Focus moving into the pill still leaves from the control it came from. */
  if (inPill(to)) {
    if (target instanceof HTMLElement && canFocus(target)) focusControl = target
    return
  }
  if (!focused || !focused.contains(target)) return
  clearFocus()
  place()
}

function tabbable(el: HTMLElement, pill: HTMLElement): boolean {
  if (el === pill || pill.contains(el)) return false
  if (!canFocus(el)) return false
  const style = getComputedStyle(el)
  if (style.display === 'none' || style.visibility === 'hidden') return false
  const rect = el.getBoundingClientRect()
  return el.getClientRects().length > 0 || rect.width > 0 || rect.height > 0
}

function tabStops(pill: HTMLElement): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>(TAB_STOPS)].filter((el) => tabbable(el, pill))
}

function leavePill(target: HTMLElement | null, suppressTargetLabel: boolean): void {
  const pill = get().host
  clearFocus()
  pointed = null
  byPointer = true
  lower(false)
  if (target && target.isConnected && canFocus(target)) target.focus({ preventScroll: true })
  if (pill && pill.contains(pill.ownerDocument.activeElement)) pill.blur()
  if (!target) return
  if (suppressTargetLabel) {
    clearFocus()
    pointed = null
    byPointer = true
    lower(false)
  }
}

function activeControl(): HTMLElement | null {
  if (focusControl && focusControl.isConnected && canFocus(focusControl)) return focusControl
  if (focused && focused.isConnected) {
    const fallback = fallbackControl(focused, null)
    if (fallback) return fallback
  }
  if (focusControl && focusControl.isConnected) {
    const ancestor = focusableAncestor(focusControl)
    if (ancestor) return ancestor
  }
  return null
}

/* A clipped label is a scroll region the keyboard can reach: from the focused
   control that owns it, Tab or ArrowDown moves focus into the pill so its tail
   stays readable, and the blur that causes keeps the label because focus only
   moved into the pill. Editable controls keep their own Tab and ArrowDown.
   Escape closes the pill and returns to the control; Tab and Shift+Tab leave
   for the neighbouring tab stops, and at the document's ends they close the
   pill and hand the boundary back to the browser. Escape is stopped here so
   the page's Escape order never closes a panel or halts the turn behind the
   tooltip. */
export function keyboard(event: KeyboardEvent): void {
  if (event.defaultPrevented || event.isComposing) return
  const pill = get().host
  if (!pill) return
  if (inPill(event.target)) {
    if (event.altKey || event.ctrlKey || event.metaKey) return
    if (event.key === 'Escape') {
      event.preventDefault()
      event.stopImmediatePropagation()
      leavePill(activeControl(), true)
      return
    }
    if (event.key !== 'Tab') return
    const control = activeControl()
    const stops = tabStops(pill)
    const at = control ? stops.indexOf(control) : -1
    let target: HTMLElement | null = control
    if (stops.length) {
      if (at >= 0) {
        const step = event.shiftKey ? -1 : 1
        target = stops[at + step] ?? null
        if (!target) {
          leavePill(control, true)
          return
        }
      } else {
        target = (event.shiftKey ? stops[stops.length - 1] : stops[0]) ?? control
      }
    }
    event.preventDefault()
    leavePill(target, target === null || target === control)
    return
  }
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  if (event.key !== 'Tab' && event.key !== 'ArrowDown') return
  if (pill.dataset.on !== 'true' || pill.dataset.scroll !== 'true') return
  const el = focused
  if (!el || !(event.target instanceof Node) || !el.contains(event.target)) return
  if (editable(event.target)) return
  if (shown() !== el) return
  event.preventDefault()
  if (event.target instanceof HTMLElement) focusControl = event.target
  pill.focus({ preventScroll: true })
}

/* A control that rewrites its own label while the pill is about it -- the copy
   button's "copied" flash -- keeps the visible pill in step. The observer also
   watches childList: a control removed from the page gets no bubbling focusout
   at the document, and a pointed-at one no pointerover, so a claim whose
   control is gone has to be dropped here. */
export function watch(): void {
  new MutationObserver((records) => {
    let gone = false
    if ((focused && !focused.isConnected) || (focusControl && !focusControl.isConnected)) {
      clearFocus()
      gone = true
    }
    if (pointed && !pointed.isConnected) { pointed = null; gone = true }
    if (gone) { place(); return }
    if (records.some((record) => record.type === 'attributes') && (focused || pointed)) place()
  }).observe(document.documentElement, { subtree: true, childList: true, attributes: true, attributeFilter: ['data-tip'] })
}

/** Test seam only: the layer and the pointed-at control outlive a test. */
export function _resetForTests(): void {
  if (frame) { cancelAnimationFrame(frame); frame = 0 }
  clearLeave()
  pointed = null
  focused = null
  focusControl = null
  byPointer = true
  focusFromPointer = false
  pointerAt = null
  anchored = false
  shownEl = null
  store._resetForTests()
}
