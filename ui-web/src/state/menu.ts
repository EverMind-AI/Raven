/* The one context menu shared by rows and action buttons across the page.
 *
 * What is here is the menu's state -- which host it was raised in, and the rows
 * it was raised with -- plus the two things that are not rendering: the flag and
 * the position on the host element, and the pointerdown that closes it from
 * anywhere on the document. The rows themselves are rendered by <ContextMenu/>
 * (src/App.tsx) into div#menu, a standing host that root renders.
 *
 * `show` still commits synchronously, because the position is measured from the
 * menu AFTER its rows are in it: the clamps below keep the last row and the
 * right edge inside the viewport, and a menu measured before it had rows would
 * be placed as if it were empty.
 *
 * The host is the element found when the menu was raised, and the row that is
 * picked closes THAT element -- not whatever #menu answers with later. A test
 * pins the difference, and the reason it is worth pinning is that the menu
 * outlives the host in exactly one case: a page region redrawn under an open
 * menu leaves the rows the reader is pointing at in a detached host, and
 * closing the new one instead would leave those rows on screen.
 */

import { makeStore } from './store'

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

const host = (): HTMLElement | null => document.getElementById('menu')

const store = makeStore<MenuState>({ host: null, items: [], trigger: null })

/** The rows to render, and where; `set` is what raises them. */
export const { get, set, subscribe, _resetForTests } = store

function dismiss(menu: HTMLElement, restoreFocus: boolean): void {
  menu.dataset.open = 'false'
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

export function show(x: number, y: number, items: Array<MenuItem | '-'>): void {
  const menu = host()
  if (!menu) return
  close()
  set({ host: menu, items, trigger: null })
  menu.removeAttribute('inert')
  menu.dataset.open = 'true'
  /* The entrance scales the menu, so the live rect is smaller than the box it
     settles at; the offset sizes are the untransformed box, the way
     positionAnchored measures below. */
  const width = menu.offsetWidth || menu.getBoundingClientRect().width
  const height = menu.offsetHeight || menu.getBoundingClientRect().height
  const left = Math.min(x, window.innerWidth - width - 8)
  const top = Math.min(y, window.innerHeight - height - 8)
  menu.style.left = `${left}px`
  menu.style.top = `${top}px`
  /* The menu grows out of the point it was raised at, so the origin is that
     point inside the menu and the entrance starts a little back toward it.
     Clamped to the menu's own box: a point clamped to the window edge can sit
     outside the menu, and an origin outside the box would scale it off-screen. */
  const ox = Math.max(0, Math.min(width, x - left))
  const oy = Math.max(0, Math.min(height, y - top))
  const dx = Math.max(-1, Math.min(1, (ox - width / 2) / (width / 2 || 1)))
  const dy = Math.max(-1, Math.min(1, (oy - height / 2) / (height / 2 || 1)))
  menu.style.setProperty('--menu-origin', `${ox}px ${oy}px`)
  menu.style.setProperty('--menu-dx', `${dx * 6}px`)
  menu.style.setProperty('--menu-dy', `${dy * 6}px`)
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
  const first = [...menu.children].find(child => child instanceof HTMLButtonElement)
  first?.focus({ preventScroll: true })
}

export function toggleAnchored(trigger: HTMLElement, items: Array<MenuItem | '-'>, alignTo = trigger): void {
  const current = get()
  if (current.trigger === trigger && current.host?.dataset.open === 'true') close(true)
  else showAnchored(trigger, items, alignTo)
}

function positionAnchored(menu: HTMLElement, trigger: HTMLElement, alignTo: HTMLElement): void {
  const edge = 8
  const gap = 4
  const width = menu.offsetWidth
  const height = menu.offsetHeight
  const stop = alignTo.getBoundingClientRect().right
  const { top, bottom } = trigger.getBoundingClientRect()
  const below = bottom + gap
  const fitsBelow = below + height <= window.innerHeight - edge
  menu.style.left = `${Math.max(edge, Math.min(stop - width, window.innerWidth - width - edge))}px`
  menu.style.top = `${fitsBelow ? below : Math.max(edge, top - height - gap)}px`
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
  if (!target?.closest('#menu') && !get().trigger?.contains(target)) close()
}
