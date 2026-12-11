/* The hover pill: which control is being pointed at or focused, and where its
 * label goes.
 *
 * One element for the whole window, because a pill drawn inside the control's
 * own parent was clipped by every panel edge it reached and covered by the
 * composer's glass -- a single layer outranks all of that, and the placer
 * clamps it to the viewport instead of relying on overflow.
 *
 * Placement prefers above (below for `.tipdn`), flips when the preferred side
 * would leave the window, and clamps either way. It is measured, so the text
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
import { makeStore } from './store'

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
let byPointer = true
let frame = 0

export const { get, set, subscribe } = store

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

/* The control the pill is about: whichever claim spoke last, falling back to
   the other when it has nothing to show. */
function shown(): HTMLElement | null {
  if (!usable(focused)) focused = null
  if (!usable(pointed)) pointed = null
  return byPointer ? pointed ?? focused : focused ?? pointed
}

function place(): void {
  const el = shown()
  if (!el) { lower(); return }
  const text = el.dataset.tip
  if (!text) { lower(); return }
  const vw = document.documentElement.clientWidth
  const vh = document.documentElement.clientHeight
  const r = el.getBoundingClientRect()
  /* A focused control can scroll out of the window; a pill pinned to the edge
     for a control nobody can see is worse than no pill. */
  if (r.bottom <= 0 || r.right <= 0 || r.top >= vh || r.left >= vw) { lower(); return }
  /* The store notifies synchronously (state/store.ts), and a scroll can call
     this many times; only a changed label is a write. */
  const state = get()
  if (state.text !== text) set({ host: state.host, text })
  const pill = get().host
  if (!pill) return
  /* A label that is a sentence wraps to a fixed width instead of running the
     window's; the control says so with `data-tip-wrap`. Before the measure
     below, since wrapping is what decides the pill's height. */
  pill.dataset.wrap = el.hasAttribute('data-tip-wrap') ? 'true' : 'false'
  /* A label that is a card rather than a pill: the cost chart's hover card,
     which says so with `data-tip-card`. */
  pill.dataset.card = el.hasAttribute('data-tip-card') ? 'true' : 'false'
  /* Raised by focus rather than the pointer: a reader who cannot hover has no
     other way to read past the pill's edge, so this one may wrap and carry the
     whole label (page.css `.tipp[data-focus]`). A pointer on the same control
     keeps the one-line pill. */
  pill.dataset.focus = el === focused && pointed !== el ? 'true' : 'false'
  /* The pill still wears its entrance -- `scale(.97)` and a few pixels toward
     the control -- until `data-on` flips below, so a rect sampled now is the
     first frame rather than the box that settles, which lands a label a few
     pixels off near an edge. Both properties are taken out of the sample the
     way lib/popover.ts's `parkedAt` takes the panel's entrance out of its own;
     the reflow after they go back is what lets the entrance run from there. */
  pill.style.setProperty('transition', 'none')
  pill.style.setProperty('transform', 'none')
  const tr = pill.getBoundingClientRect()
  const below = el.classList.contains('tipdn')
  let top = below ? r.bottom + 5 : r.top - tr.height - 5
  if (top < 4) top = r.bottom + 5
  if (top + tr.height > vh - 4) top = r.top - tr.height - 5
  /* The pill comes from the side of the control it sits on, so the entrance
     has to know which side that ended up being -- the flip above can put a
     label under a control that asked for it over. A pill above its control
     starts lower and grows from its own bottom edge; one below starts higher
     and grows from its top. Written before the transition comes back, so the
     offset is part of the frame the entrance starts from. */
  const under = top >= r.bottom
  pill.style.setProperty('--tip-offset', under ? '-4px' : '4px')
  pill.style.setProperty('--tip-origin', under ? '0%' : '100%')
  pill.style.left = `${Math.max(4, Math.min(vw - tr.width - 4, r.left + r.width / 2 - tr.width / 2))}px`
  pill.style.top = `${Math.max(4, top)}px`
  pill.style.removeProperty('transform')
  pill.style.removeProperty('transition')
  /* Removing the overrides and flipping `data-on` in one task would present
     `transform: none` on both sides of the change and the entrance would never
     start; this read commits the restored entrance as the before-change style
     first. */
  pill.getBoundingClientRect()
  pill.dataset.on = 'true'
}

/* The label is left where it was: nothing reads it while the pill is down, and
   clearing it would make the next hover of the same control rewrite text that
   had not changed. */
function lower(): void {
  const pill = get().host
  if (pill) pill.dataset.on = 'false'
}

/** The pointer's claim on the label ends -- it left the control, or the page
 * scrolled under it. A focused control keeps its label while it is on screen;
 * scroll re-places it on one frame, because a scroll can fire many events per
 * frame and each placement measures the pill. */
export function hide(): void {
  pointed = null
  byPointer = true
  if (!focused) { lower(); return }
  if (frame) return
  frame = requestAnimationFrame(() => {
    frame = 0
    place()
  })
}

function tipTarget(target: EventTarget | null): HTMLElement | null {
  const el = target as Element | null
  return el?.closest ? el.closest<HTMLElement>('[data-tip]') : null
}

/** The pointer entering anything: the pill follows whatever declares a label,
 * and lets go of the label it left. */
export function follow(event: Event): void {
  const next = tipTarget(event.target)
  if (next === pointed && byPointer) return
  pointed = next
  byPointer = true
  place()
}

/* Focus reaches the same control through focusin/focusout, which bubble to the
   document the way pointerover does. Every focus counts, not only the
   keyboard's: a control focused by a click keeps its label after the pointer
   leaves, until focus moves. A control taking focus speaks for the pill;
   landing where there is no label says nothing about the pointer's claim,
   which stands. */
export function focus(event: Event): void {
  const next = tipTarget(event.target)
  if (next === focused) return
  focused = next
  byPointer = false
  place()
}

/* Leaving focus clears the focus claim only when the control losing it is the
   one holding it; a pointer still resting there keeps its label. */
export function blur(event: Event): void {
  const target = event.target as Element | null
  if (!focused || !target || !focused.contains(target)) return
  focused = null
  place()
}

/* A control that rewrites its own label while the pill is about it -- the copy
   button's "copied" flash -- keeps the visible pill in step. The observer also
   watches childList: a focused control removed from the page gets no bubbling
   focusout at the document, so its claim has to be dropped here. */
export function watch(): void {
  new MutationObserver((records) => {
    if (focused && !focused.isConnected) { focused = null; place(); return }
    if (records.some((record) => record.type === 'attributes') && (focused || pointed)) place()
  }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['data-tip'] })
}

/** Test seam only: the layer and the pointed-at control outlive a test. */
export function _resetForTests(): void {
  if (frame) { cancelAnimationFrame(frame); frame = 0 }
  pointed = null
  focused = null
  byPointer = true
  store._resetForTests()
}
