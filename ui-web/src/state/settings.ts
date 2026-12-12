/* The settings dialog's page-wide state: whether it is up, and the section it
 * opens on.
 *
 * Two slots rather than one module each, because they have the same two sides:
 * a page-wide writer sets the section and THEN opens the dialog, and the
 * island reads both on every draw.
 *
 * Settings is a dialog, not a place: it layers over whatever you were reading
 * rather than replacing it, which is why the rail still marks the row you came
 * from every time it opens or shuts.
 *
 * Three verbs (setIsOpen / openSet / closeSet) used to do this by reading and
 * writing one attribute on div#setVeil. The attribute is still written -- the
 * container is
 * rendered with the flag the page is served with, the CSS shows the
 * dialog from it, and the Escape chain asks this module rather than the
 * element -- but the answer to "is it open" is the flag here, so there is one
 * place that knows and one place that writes.
 */

import { markNew as markNewCurrent } from '../features/rail/store'
import { makeStore } from './store'

/* Which section the settings dialog opens on.
 *
 * Not in the settings island's own store, because the two writers are not the
 * island: a caller sets it and THEN opens the dialog (the slash command's
 * "manage models"), and the page serves it seeded. The island reads it on every
 * draw and writes it when a reader picks a section, so the slot has to be
 * somewhere both sides can reach -- which used to mean window.sTab.
 *
 * `general` is the section a first open lands on: the dialog's front page,
 * the one whose name says so. `null` is "nothing has asked for a section", which is what a reset
 * test starts from; the island then shows the tab its own state holds. `open`
 * below never touches it.
 */
export const settingsTab: { id: string | null } = { id: 'general' }

/* What opens the dialog once a section is picked, filled by the page's wiring
   (src/app/install.ts) with the island's own open -- which draws, raises the
   veil and reloads. A slot rather than an import: schedules are another
   domain's section of this dialog and open it through `openSection` below,
   so an import from here would put the settings island in their closure.
   Unfilled it falls through to `open`, which is a dialog on whatever the
   island last drew: enough for a test that registered nothing. */
let opener: (() => void) | null = null

/** Registers what raises the dialog for `openSection`. */
export function onOpen(fn: () => void): void {
  opener = fn
}

/* What a section leaves behind: the new-job sheet the schedules section raises
   over the dialog. Left alone it survives a section pick and a close, and
   comes back over whatever the reader opens next, still on the entry it was
   left on -- which is what these slots take back. What a slot may NOT do is throw work away: the
   schedules one parks its sheet rather than closing it, because the link a
   reader follows out of that form is inside the form (features/cron/store.ts).
   Each is registered by the domain that owns it, at its own module evaluation,
   because state/ does not import an island; unfilled, a leave asks nothing. */
const SLOTS = ['parkCronSheet'] as const

/** One of the sheets a section leaves behind. */
export type LeaveSlot = (typeof SLOTS)[number]

const slots = new Map<LeaveSlot, () => void>()

/** Registers what a section change or a close spends on an island. */
export function onLeave(name: LeaveSlot, fn: () => void): void {
  slots.set(name, fn)
}

/** Spends all of them: the island's own section pick calls this. */
export function leaveSection(): void {
  for (const name of SLOTS) slots.get(name)?.()
}

/* What arriving at a section asks of the domain that fills it. The schedules
   section is another domain's island (features/settings/store.ts's HOSTED)
   and holds rows it has to fetch, which nothing else on this page asks for.
   Keyed by section id rather than a fixed list, so a section with nothing to
   load registers nothing and arriving at it asks nothing. */
const enters = new Map<string, () => void>()

/** Registers what a domain does when the dialog arrives at its section. */
export function onEnter(id: string, fn: () => void): void {
  enters.set(id, fn)
}

/** Spends it: the island's own section pick calls this too. */
export function enterSection(id: string): void {
  enters.get(id)?.()
}

/* What re-reads the dialog when another page writes config by another door.
   The memory page's source switch changes the `settings.everos` answer in the
   settings island's snapshot -- which EverOS role rows the Model settings
   section draws -- so the island registers the reload here and the writer
   spends it, rather than the two islands importing each other
   (scripts/gates/import-direction). The island reloads only while the dialog
   is up, and opening it reloads anyway (features/settings/store.ts).
   A signal store rather than a bare listener set: state/store.ts owns the
   notify, and the value this one carries is only the bump. */
const refreshes = makeStore(0)

/** Registers what re-reads the dialog after a write it did not make itself. */
export function onRefresh(fn: () => void): () => void {
  return refreshes.subscribe(fn)
}

/** Spends it: a section calls this after writing a setting the island caches. */
export function requestRefresh(): void {
  refreshes.set((n) => n + 1)
}

/** Opens the dialog on one section, for the domains that are one. */
export function openSection(id: string): void {
  if (settingsTab.id !== id) leaveSection()
  settingsTab.id = id
  enterSection(id)
  if (opener) opener()
  else open()
}

const visibility = makeStore(false)
let invoker: HTMLElement | null = null

export const isOpen = visibility.get
export const subscribeOpen = visibility.subscribe

const element = (id: string): HTMLElement | null => document.getElementById(id)

/* What runs after every open and close, the flag already written. The dialog
   layers over a page without changing which page is open, so whatever draws
   on that page -- the memory page's figure loop -- asks here whether anybody
   can see it. A signal store for the same reason as `refreshes` above. */
const toggles = makeStore(0)

/** Registers what runs after the dialog opens or closes. */
export function onToggle(fn: () => void): () => void {
  return toggles.subscribe(fn)
}

const notify = (): void => {
  toggles.set((n) => n + 1)
}

/* One writer for the flag on the container. */
function paint(): void {
  const el = element('setVeil')
  if (!el) return
  el.dataset.open = String(isOpen())
  /* The close keeps the veil in the layout for its exit; inert takes its
     controls out of the tab order for that window. */
  if (isOpen()) el.removeAttribute('inert')
  else el.setAttribute('inert', '')
}

export function open(trigger?: HTMLElement): void {
  if (!isOpen()) {
    const active = trigger ?? document.activeElement
    invoker = active instanceof HTMLElement && active.tagName !== 'BODY' ? active : null
  }
  visibility.set(true)
  paint()
  markNewCurrent()
  element('setClose')?.focus({ preventScroll: true })
  notify()
}

/** Closing leaves the dialog's contents alone; the island keeps its section. */
export function close(): void {
  const wasOpen = isOpen()
  visibility.set(false)
  paint()
  leaveSection()
  markNewCurrent()
  notify()
  if (!wasOpen) return

  const previous = invoker
  invoker = null
  if (previous?.closest('.app[data-rail="off"] .rail')) {
    element('railShow')?.focus({ preventScroll: true })
  } else if (previous?.isConnected) {
    previous.focus({ preventScroll: true })
  }
}

/* Test seam only: whether the dialog stands open, and which pane it opened on,
   are the module's. */
export function _resetForTests(): void {
  visibility._resetForTests()
  invoker = null
  settingsTab.id = 'general'
  opener = null
  slots.clear()
  enters.clear()
  refreshes._resetForTests()
  toggles._resetForTests()
}
