/* The one context menu shared by rows and action buttons across the page.
 *
 * What is here is the menu's state -- which host it was raised in, and the rows
 * it was raised with -- plus the two things that are not rendering: the flag and
 * the position on the host element, and the pointerdown that closes it from
 * anywhere on the document. The rows themselves are rendered by <ContextMenu/>
 * (src/App.tsx) into div#menu, a standing host that root renders.
 *
 * `show` still commits synchronously, because the position is measured from the
 * menu AFTER its rows are in it: the position below keeps the last row and the
 * right edge inside the room, and a menu measured before it had rows would be
 * placed as if it were empty.
 *
 * The host is the element found when the menu was raised, and the row that is
 * picked closes THAT element -- not whatever #menu answers with later. A test
 * pins the difference, and the reason it is worth pinning is that the menu
 * outlives the host in exactly one case: a page region redrawn under an open
 * menu leaves the rows the reader is pointing at in a detached host, and
 * closing the new one instead would leave those rows on screen.
 */

import { overlayRoom } from './room'
import { makeStore } from './store'
import { inScrollableTip } from './tooltip'

import type { Box } from './room'

export interface MenuItem {
  label: string
  fn: () => void
  bad?: boolean
  /* A menu of exclusive choices, one of which is in force: the rows carry
     `aria-checked` and the one in force is ticked. Absent on an ordinary row,
     which is an action rather than a choice. */
  on?: boolean
}

export interface MenuState {
  /** The host the menu was last raised in, or null while it never has been. */
  readonly host: HTMLElement | null
  readonly items: readonly (MenuItem | '-')[]
  readonly trigger: HTMLElement | null
}

/** A menu anchored to a trigger element: its box is read now and re-read on
 *  every resize, and its place in the page sets the room's column (or the
 *  window, inside an open veil). `rect` is the box measured at the call, kept
 *  while the trigger has no layout of its own. */
export interface TriggerAnchor {
  readonly trigger: Element
  readonly rect?: Box
}

type MenuAnchor = Box | Element | TriggerAnchor

const isTriggerAnchor = (anchor: MenuAnchor): anchor is TriggerAnchor =>
  !(anchor instanceof Element) && 'trigger' in anchor

function anchorBox(anchor: TriggerAnchor): Box | null {
  const live = anchor.trigger.getBoundingClientRect()
  if (live.width > 0 || live.height > 0) return live
  return anchor.rect ?? (anchor.trigger.isConnected ? live : null)
}

function roomAnchor(anchor?: MenuAnchor): Element | Box | null {
  if (!anchor) return null
  return isTriggerAnchor(anchor) ? anchor.trigger : anchor
}

/* The menu's resting gap from the row it hangs off, and from the room's edge.
   The edge itself is the room's (state/room). Callers that name the point a
   trigger-anchored menu grows from pass the same gap. */
export const MENU_GAP = 8

const host = (): HTMLElement | null => document.getElementById('menu')

const store = makeStore<MenuState>({ host: null, items: [], trigger: null })

/** The rows to render, and where; `set` is what raises them. */
export const { get, set, subscribe, _resetForTests } = store

/* How to place the open menu again -- on a window resize -- without reopening
   it. Null while it is down. */
let placing: (() => void) | null = null

function dismiss(menu: HTMLElement, restoreFocus: boolean): void {
  menu.dataset.open = 'false'
  placing = null
  const { trigger } = get()
  trigger?.setAttribute('aria-expanded', 'false')
  if (restoreFocus) trigger?.focus({ preventScroll: true })
  /* After the restore: inert would blur a row inside the menu before the
     trigger could take the focus back. */
  menu.setAttribute('inert', '')
}

export function close(restoreFocus = false): void {
  const menu = host()
  if (menu?.dataset.open === 'true') dismiss(menu, restoreFocus)
}

/* Where the menu lands: inside the room, below its anchor when it fits and
   above it when it does not (or at the point it was raised, for a pointer
   menu). Capping the box to the room is what lets a menu taller than the space
   scroll inside itself instead of running past the window. */
function settle(
  menu: HTMLElement,
  x: number,
  y: number,
  anchor?: MenuAnchor,
): { left: number; top: number; width: number; height: number } {
  const room = overlayRoom(roomAnchor(anchor))
  menu.style.maxWidth = `${Math.max(0, room.right - room.left)}px`
  menu.style.maxHeight = `${Math.max(0, room.bottom - room.top)}px`
  /* The entrance scales the menu, so the live rect is smaller than the box it
     settles at; the offset sizes are the untransformed box, the way
     positionAnchored measures below. */
  const width = menu.offsetWidth || menu.getBoundingClientRect().width
  const height = menu.offsetHeight || menu.getBoundingClientRect().height
  let left = x
  let top = y
  const box = anchor === undefined ? null
    : isTriggerAnchor(anchor) ? anchorBox(anchor)
      : anchor instanceof Element ? null : anchor
  if (box) {
    const below = box.bottom + MENU_GAP
    const above = box.top - MENU_GAP - height
    const fitsBelow = below + height <= room.bottom
    const fitsAbove = above >= room.top
    top = fitsBelow ? below : fitsAbove ? above : below
    left = box.left
  }
  left = Math.max(room.left, Math.min(left, Math.max(room.left, room.right - width)))
  top = Math.max(room.top, Math.min(top, Math.max(room.top, room.bottom - height)))
  menu.style.left = `${left}px`
  menu.style.top = `${top}px`
  return { left, top, width, height }
}

function writeOrigin(
  menu: HTMLElement,
  x: number,
  y: number,
  box: { left: number; top: number; width: number; height: number },
): void {
  /* The menu grows out of the point it was raised at, so the origin is that
     point inside the menu and the entrance starts a little back toward it.
     Clamped to the menu's own box: a point clamped to the window edge can sit
     outside the menu, and an origin outside the box would scale it off-screen. */
  const ox = Math.max(0, Math.min(box.width, x - box.left))
  const oy = Math.max(0, Math.min(box.height, y - box.top))
  const dx = Math.max(-1, Math.min(1, (ox - box.width / 2) / (box.width / 2 || 1)))
  const dy = Math.max(-1, Math.min(1, (oy - box.height / 2) / (box.height / 2 || 1)))
  menu.style.setProperty('--menu-origin', `${ox}px ${oy}px`)
  menu.style.setProperty('--menu-dx', `${dx * 6}px`)
  menu.style.setProperty('--menu-dy', `${dy * 6}px`)
}

/* `anchor` is the trigger's box when the caller has one: the menu hangs GAP
   below it, flips above when the below side has no room, and shifts into the
   room along the other axis. An Element names the surface a pointer menu was
   raised in: the menu stays at (x, y), and its room comes from that surface's
   column so it clears the header and the dock. A TriggerAnchor names the
   trigger element beside its box, so the room comes from the element's own
   column (or the window inside a veil) and the box is re-read on resize.
   Without any the menu opens at the point (x, y) within the window. */
export function show(x: number, y: number, items: Array<MenuItem | '-'>, anchor?: MenuAnchor): void {
  const menu = host()
  if (!menu) return
  close()
  set({ host: menu, items, trigger: null })
  menu.removeAttribute('inert')
  menu.dataset.open = 'true'
  writeOrigin(menu, x, y, settle(menu, x, y, anchor))
  placing = () => { writeOrigin(menu, x, y, settle(menu, x, y, anchor)) }
}

export function showAnchored(trigger: HTMLElement, items: Array<MenuItem | '-'>, alignTo = trigger): void {
  const menu = host()
  if (!menu) return
  close()
  menu.removeAttribute('inert')
  /* `show` writes its entrance origin and offset onto this shared host. An
     anchored open has no pointer, so the previous menu's values are dropped
     and the stylesheet's anchored defaults apply. */
  menu.style.removeProperty('--menu-origin')
  menu.style.removeProperty('--menu-dx')
  menu.style.removeProperty('--menu-dy')
  menu.dataset.open = 'true'
  trigger.setAttribute('aria-expanded', 'true')
  set({ host: menu, items, trigger })
  positionAnchored(menu, trigger, alignTo)
  placing = () => positionAnchored(menu, trigger, alignTo)
  const first = [...menu.children].find(child => child instanceof HTMLButtonElement)
  first?.focus({ preventScroll: true })
}

export function toggleAnchored(trigger: HTMLElement, items: Array<MenuItem | '-'>, alignTo = trigger): void {
  const current = get()
  if (current.trigger === trigger && current.host?.dataset.open === 'true') close(true)
  else showAnchored(trigger, items, alignTo)
}

function positionAnchored(menu: HTMLElement, trigger: HTMLElement, alignTo: HTMLElement): void {
  const anchor = trigger.getBoundingClientRect()
  const room = overlayRoom(trigger)
  menu.style.maxWidth = `${Math.max(0, room.right - room.left)}px`
  menu.style.maxHeight = `${Math.max(0, room.bottom - room.top)}px`
  const width = menu.offsetWidth
  const height = menu.offsetHeight
  const stop = alignTo.getBoundingClientRect().right
  const { top, bottom } = anchor
  const below = bottom + MENU_GAP
  const above = top - MENU_GAP - height
  const fitsBelow = below + height <= room.bottom
  const fitsAbove = above >= room.top
  const chosen = fitsBelow ? below : fitsAbove ? above : below
  menu.style.left = `${Math.max(room.left, Math.min(stop - width, room.right - width))}px`
  menu.style.top = `${Math.max(room.top, Math.min(chosen, Math.max(room.top, room.bottom - height)))}px`
}

/* A window resize re-places the menu still standing, rather than closing it. */
export function onResize(): void {
  const menu = get().host
  if (menu?.dataset.open === 'true') placing?.()
}

/* The page scrolling under an open menu takes it down -- the rows point at a
   trigger that has moved away. A scroll inside the menu itself, or inside a
   clipped tooltip that is deliberately a scroll region, is the reader reading
   and leaves it up. */
export function onScroll(event: Event): void {
  const menu = get().host
  if (!menu || menu.dataset.open !== 'true') return
  const target = event.target
  if (target instanceof Node && menu.contains(target)) return
  if (inScrollableTip(target)) return
  /* happy-dom, the test DOM, matches :focus and :has but not :focus-within. */
  close(menu.matches(':has(:focus)'))
}

/* A picked row: the menu it was raised in comes down, then the action runs.
   The rows are left in the markup, the way the old handler left them -- the
   next menu replaces them, and nothing reads them while the flag is false. */
export function pick(item: MenuItem): void {
  const raised = get().host
  if (raised) dismiss(raised, true)
  item.fn()
}

/* A pointer outside the menu closes it. Registered in the capture phase with
   the page's other document listeners (state/globalListeners.ts): the row the
   pointer landed on may stop the event, and the menu still has to come down. */
export function onPointerDown(event: PointerEvent): void {
  const target = event.target as Element | null
  if (inScrollableTip(target)) return
  if (!target?.closest('#menu') && !get().trigger?.contains(target)) close()
}
