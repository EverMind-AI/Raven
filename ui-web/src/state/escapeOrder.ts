/* What Escape takes back, and in which order.
 *
 * Eleven layers can be on screen at once, and one key closes one of them.
 * Which one was a fourteen-branch if chain in the page's chrome: a list of
 * selectors read top to bottom, each branch returning so the ones below it
 * never ran.
 *
 * It is an ordered table here, and a table rather than a stack on purpose. A
 * stack would close whatever was raised last, and the chain's order is not
 * that order: the channel dialog opens over the entries page and closes first,
 * but the shared drawer opens over the dialog and closes second -- the comment
 * beside branch three said so in as many words. Each entry answers "am I open"
 * when the key arrives, so nothing here remembers a sequence.
 *
 * `id` is the text the chain tested, which is what the gate on this order
 * compares against (escapeOrder.test.ts): a selector for the seven layers with
 * an element, the predicate's own name for the three without one. `isOpen` is
 * that same test -- the attribute for the seven, because that is what the chain
 * read and what the four islands and three stores that raise them write, and
 * the module's own answer for the settings dialog, which has been a flag in
 * state/settings.ts since C4, for the desk, and for the running turn.
 *
 * The capture-phase handlers each open sheet registers run before this table.
 * Approval and credential cards consume Escape after denying or skipping:
 * answering a card leaves the turn running, just as its button does. Once the
 * card is answered, a later Escape reaches this table's normal close order.
 */

import { busy as turnBusy } from '../features/composer/turn'
import * as extAgents from '../features/extAgents/store'
import * as detail from './detail'
import * as find from './find'
import { close as closeImage, isOpen as imageOpen } from './lightbox'
import * as mentions from './mentions'
import * as navfly from './navfly'
import * as page from './page'
import { byEscape } from './pages'
import * as perm from './perm'
import * as plus from './plus'
import * as settingsDialog from './settings'
import { ds } from './sources'
import * as workdir from './workdir'

import type { PageId } from './pages'

export type EscapeLayer = {
  /** The text the chain tested for this layer. */
  readonly id: string
  /** Asked afresh on every key, never cached. */
  isOpen(): boolean
  /** Exactly what the chain's branch did. */
  close(): void
}

/* The flag every page, veil and drawer is shown by, read off the element the
   way the chain read it. A layer whose markup is not in the document is not on
   screen, which is the one place this is laxer than the chain: that read threw
   instead, ending the key. */
const flagged = (id: string) => (): boolean => document.getElementById(id)?.dataset.open === 'true'

/* Two layers are taken back by pressing their own cancel button rather than by
   a verb: the button is the one path that runs the dialog's answer, and the
   sheet that owns it is another root's (state/confirm.ts, the cron island). */
const cancels = (id: string) => (): void => { document.getElementById(id)?.click() }

/* What each page's own close is. Keyed by PageId rather than listed, so a new
   module page is a compile error here rather than a page Escape cannot take
   back -- which was one of the six registrations a new page could miss in
   silence. The verb is the domain's; the order is the table's. */
const CLOSERS: Record<PageId, () => void> = {
  extAgentsPage: () => extAgents.close(),
  connectionsPage: () => page.show(null),
  skillsToolsPage: () => page.show(null),
  /* The generic close rather than the domain's own verb. `close()` there IS
     `page.show(null)`, and reaching for it would put an upward edge into this
     file that scripts/gates/import-direction.test.mjs refuses -- rightly: a
     page with nothing to tear down has no verb of its own to call. */
  knowledgePage: () => page.show(null),
  memoryPage: () => page.show(null),
  tasksBoardPage: () => page.show(null),
}

/* The five layers Escape reaches before any page. Two of them are raised from
   inside the settings dialog now -- the shared drawer -- which is why it
   stands above it: the dialog's own layer is in BELOW, so one Escape takes
   back what a section raised and a second takes back the dialog. */
const ABOVE: readonly EscapeLayer[] = [
  { id: '.lightbox', isOpen: imageOpen, close: closeImage },
  /* Over every other dialog: the reader raised it to find something, and the
     first Escape should give back what they raised. */
  { id: '#findVeil', isOpen: flagged('findVeil'), close: () => find.toggle(false) },
  { id: '#veil', isOpen: flagged('veil'), close: cancels('cfNo') },
  /* Under the confirm sheet, which it raises before stopping an export, and
     over the details pane it covers. Its own close button is the cancel. */
  { id: '#exportVeil', isOpen: flagged('exportVeil'), close: cancels('exportClose') },
  { id: '#detail', isOpen: flagged('detail'), close: detail.close },
  /* The rail's More group: a popover standing over the content. It comes before
     the pages because it is over them -- --z-rail-fly 25 against --z-page 24 --
     and a reader who opened a popover over a page means to take it back
     first. */
  { id: '#chrome-navfly', isOpen: flagged('chrome-navfly'), close: () => navfly.close() },
]

/* The desk's own retreat -- fullscreen, then the picked node, then the open
   pane, then the desk itself -- filled at `features/desk/store.ts`'s own
   module evaluation rather than imported here: `state/` may not reach into
   `features/` at runtime, the same reason `state/settings.ts`'s `onOpen` is a
   slot rather than an import of `features/settings/store.ts`. Absent (a test
   that never loads the desk) answers closed, like every other unfilled slot
   in this table. */
let deskLayer: EscapeLayer | null = null

/** Registers the desk's own layer. features/desk/store.ts calls this at its
    own module evaluation. */
export function onDeskEscape(layer: EscapeLayer): void {
  deskLayer = layer
}

/* The trajectory details pane's own layer, registered the same way by
   features/trajectory/detailStore.ts. It answers open only while the pane holds
   the focus, so an Escape meant for a sheet or a popover above it is never
   spent on the pane, and one pressed in the composer never closes it. */
let trajectoryLayer: EscapeLayer | null = null

/** Registers the trajectory pane's layer. features/trajectory/detailStore.ts calls this at its own module evaluation. */
export function onTrajectoryEscape(layer: EscapeLayer): void {
  trajectoryLayer = layer
}

/* Back to the value this module starts at, before anything has registered.
   Nothing calls it today -- a test wanting the desk's own layer back would
   have to re-trigger features/desk/store.ts's module evaluation, which
   nothing here can force -- so this is the reset seam for a module holding
   one, the way every other module-level `let` on this page carries one. */
export function _resetForTests(): void {
  deskLayer = null
  trajectoryLayer = null
}

/* And what lies beneath every page: the settings dialog, which is a flag rather
   than an element, the desk's own retreat, the composer bar's three popovers,
   and the running turn. */
const BELOW: readonly EscapeLayer[] = [
  { id: 'setIsOpen()', isOpen: settingsDialog.isOpen, close: settingsDialog.close },
  {
    id: 'desk.escapeOpen()',
    isOpen: () => deskLayer?.isOpen() ?? false,
    close: () => deskLayer?.close(),
  },
  /* The composer bar's four, which have no close button of their own. They sit
     under everything above because every one of those covers the bar: --z-pop is
     15, beneath --z-page 24, --z-detail 26, --z-desk 34, --z-veil 40 and
     --z-lightbox 95. They sit above the turn because a popover standing over a
     running turn is what the reader means to take back, not the work behind it.
     Read by the flag the component writes, closed through the store it writes
     it from. */
  { id: '#permPop', isOpen: flagged('permPop'), close: () => perm.close() },
  { id: '#plusPop', isOpen: flagged('plusPop'), close: () => plus.close() },
  { id: '#atPop', isOpen: flagged('atPop'), close: () => mentions.close() },
  { id: '#wdPop', isOpen: flagged('wdPop'), close: () => workdir.close() },
  /* The trajectory details pane, under the three popovers (they stand over
     it) and above the turn: a reader whose focus is in the pane means to
     close the pane, not stop the work behind it. */
  {
    id: 'trajectory.escapeOpen()',
    isOpen: () => trajectoryLayer?.isOpen() ?? false,
    close: () => trajectoryLayer?.close(),
  },
  /* The last resort: with nothing on screen to take back, Escape interrupts
     the running turn. */
  { id: 'turn.busy()', isOpen: turnBusy, close: () => ds('composer').stop() },
]

/** The eighteen, in the order Escape reaches them. */
export const ESCAPE_ORDER: readonly EscapeLayer[] = [
  ...ABOVE,
  ...byEscape().map((page) => ({
    id: `#${page.id}`,
    isOpen: flagged(page.id),
    close: CLOSERS[page.id],
  })),
  ...BELOW,
]

/** Closes the first layer that is open. Whether one was is the answer. */
export function dispatch(): boolean {
  for (const layer of ESCAPE_ORDER) {
    if (!layer.isOpen()) continue
    layer.close()
    return true
  }
  return false
}
