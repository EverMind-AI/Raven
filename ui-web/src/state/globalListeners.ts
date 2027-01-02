/* Every listener the page holds on the document or the window, in one place.
 *
 * They used to be spread over ten modules, each registering its own from its
 * own install(), and the order they ended up in was an accident of which file
 * main.tsx called first. That order is a
 * contract, not an accident: seven of them are capture-phase and run before the
 * element the reader clicked ever sees the event, and inside one phase the
 * first handler registered runs first. So the popover arbitration closes the
 * two composer popovers only after the menu writer has closed the menu, the
 * chips answer Enter before the Escape chain does, and the link trap reads a
 * click before the transcript can.
 *
 * Hence one function: the sequence below IS the page's listener order, read
 * top to bottom, and src/state/globalListeners.test.ts asserts it call for
 * call. Element-level listeners are not here -- a control's own handler
 * belongs with the control (a component's ref, or the module that draws it) --
 * and neither is anything registered when an overlay opens (each docked sheet
 * adds a keydown of its own, and takes it away again).
 *
 * One line below is not a registration: the hover pill's layer is raised here,
 * beside the listeners that drive it, because the pill's store owns no install
 * of its own and the layer has to stand at the body before the first hover.
 * WHERE it stands among the body's children is state/portals.ts's to decide.
 */

import { onLoad as onPageLoad } from '../app/boot'
import { onVisible as probeOnVisible } from '../app/updates'
import { onResize as reclampPanes } from '../chrome/behaviour/panes'
import { onResize as dropBars, onScroll as barsOnScroll } from '../chrome/behaviour/scrollbars'
import { trap as linkTrap } from '../features/browser/store'
import { fitField, onPageDragEnd, onPageDragStart, parkDraftNow } from '../features/composer/mount'
import { composing } from '../features/composer/store'
import { open as openSettings } from '../features/settings/store'
import { t } from '../i18n/t'
import { isMac } from '../lib/platform'
import { onContextMenu } from './contextMenu'
import * as escapeOrder from './escapeOrder'
import { toggle as toggleFind } from './find'
import { close as closeAtMenu } from './mentions'
import { onPointerDown as menuAway, onResize as menuResize, onScroll as menuScroll } from './menu'
import { close as closeNavFly } from './navfly'
import { close as closePermPopover } from './perm'
import { close as closePlusMenu } from './plus'
import { onClick as chipClick, onKey as chipKey } from './proseChips'
import { get as railOpen, set as setRail } from './rail'
import { clamp as clampSelection } from './selection'
import { close as closeSettings, isOpen as settingsIsOpen } from './settings'
import { onDblClick as shellZoom, onMouseDown as shellDrag } from './shellWindow'
import * as tip from './tooltip'
import * as visibility from './visibility'
import { close as closeWorkdir } from './workdir'

/* The four composer popovers have no close button: a pointer landing outside
   one is one way back out, and Escape is the other (state/escapeOrder.ts).
   Capture, because the row under the pointer may stop the event.

   The rail's More group is a popover standing over the content rather than a row
   in the column, so it goes the way the popovers do: a pointer outside it
   closes it, and the row that raised it is named, so pressing that row again
   is the row's own doing and not this handler's. */
function awayFromPopovers(event: PointerEvent): void {
  const target = event.target as Element
  if (tip.inScrollableTip(target)) return
  if (!target.closest('#permPop') && !target.closest('#permChip')) closePermPopover()
  if (!target.closest('#plusPop') && !target.closest('#plusBtn')) closePlusMenu()
  if (!target.closest('#atPop') && !target.closest('#atBtn')) closeAtMenu()
  /* The folder popover hangs off the "@" button, and pressing that button is a
     pointer outside this one: it raises the menu the row was picked from, so
     the menu the row opened goes. */
  if (!target.closest('#wdPop')) closeWorkdir()
  if (!target.closest('#chrome-navfly') && !target.closest('#navMoreBtn')) closeNavFly()
}

/* Code blocks come and go with every answer, so the click is caught once here
   rather than bound per block. The text comes from the DOM the reader sees. */
function copyCodeBlock(event: MouseEvent): void {
  const target = event.target as Element | null
  const button = target?.closest ? target.closest<HTMLElement>('.cbcp') : null
  if (!button) return
  const pre = button.closest('.cblk')?.querySelector('pre')
  if (!pre) return
  if (navigator.clipboard) navigator.clipboard.writeText(pre.textContent ?? '')
  button.classList.add('ok')
  button.dataset.tip = t('gui.code.copied')
  button.setAttribute('aria-label', t('gui.code.copied'))
  setTimeout(() => {
    button.classList.remove('ok')
    button.dataset.tip = t('gui.code.copy')
    button.setAttribute('aria-label', t('gui.code.copy'))
  }, 1500)
}

/* The Escape order (state/escapeOrder.ts) and the four shortcuts that have
   always shared its handler. They share it because splitting them would add a
   registration, and the sequence above is what this file is for. */
function onEscapeOrder(e: KeyboardEvent): void {
  /* Escape ends an open composition; it must not also close a panel or halt
     the running turn behind the reader's back. The guard is the composer
     field's own, which is where the page's other Enter handlers ask it. */
  if (composing(e)) return
  const inField = /INPUT|TEXTAREA/.test(document.activeElement?.tagName ?? '')
  if (e.key === 'Escape' && escapeOrder.dispatch()) return
  if ((e.metaKey || e.ctrlKey) && (e.key.toLowerCase() === 'k' || e.key.toLowerCase() === 'f')) {
    e.preventDefault(); toggleFind(true, e.target instanceof HTMLElement ? e.target : null)
  }
  if ((e.metaKey || e.ctrlKey) && e.key === '\\') {
    e.preventDefault(); setRail(!railOpen())
  }
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'n' && !inField) {
    e.preventDefault(); document.getElementById('newBtn')?.click()
  }
}

/* The platform's own way into settings, the same door the rail's foot row
   opens. A second keydown rather than a branch of the one above, because that
   is how many listeners the page has always had. */
function onSettingsKey(e: KeyboardEvent): void {
  if (e.key !== ',' || !(isMac() ? e.metaKey : e.ctrlKey)) return
  e.preventDefault()
  if (settingsIsOpen()) { closeSettings(); return }
  void openSettings()
}

/* Its own entry point, because the order table it reads has a gate of its own
   that installs this listener and nothing else (state/escapeOrder.test.ts). The
   page reaches it through installGlobalListeners below, which is the only
   caller that may run. */
export function installEscapeOrder(): void {
  document.addEventListener('keydown', onEscapeOrder)
}

/* The code-block copy control alone. A surface that draws prose without the
   rest of the page -- the file preview window -- boots none of the listeners
   below, and its listings still carry the button. */
export function installCodeCopy(): void {
  document.addEventListener('click', copyCodeBlock)
}

/* A link whose label hides its address carries the destination on the hover
   pill; a touch screen has no hover, so the first tap raises the pill, and a
   second tap on the same link within a few seconds follows it. Registered
   before the link trap: stopping the event here keeps the trap from opening
   the destination on the previewing tap. */
function previewLinkOnTouch(event: MouseEvent): void {
  if (!matchMedia('(hover: none)').matches) return
  const target = event.target as Element | null
  const anchor = target?.closest ? target.closest<HTMLAnchorElement>('a[data-tip][href]') : null
  if (!anchor) return
  const shownAt = Number(anchor.dataset.tipShown ?? 0)
  if (Date.now() - shownAt < 4000) {
    delete anchor.dataset.tipShown
    return
  }
  event.preventDefault()
  event.stopImmediatePropagation()
  anchor.dataset.tipShown = String(Date.now())
  if (!anchor.hasAttribute('tabindex')) anchor.setAttribute('tabindex', '-1')
  anchor.focus()
}

/** Every document- and window-level listener the page holds. Called once. */
export function installGlobalListeners(): void {
  /* The first tap on a prose link shows where it goes before a second tap
     follows it (touch only; see previewLinkOnTouch). */
  document.addEventListener('click', previewLinkOnTouch, true)
  /* A link in an answer belongs to the reader's own browser, never to the
     workspace chrome -- read before the transcript can act on it. */
  document.addEventListener('click', linkTrap, true)
  /* The dock: a draft the debounce has not parked yet, and a field whose
     height cap is a share of the visual viewport. */
  window.addEventListener('beforeunload', parkDraftNow)
  window.addEventListener('resize', fitField)
  /* A soft keyboard shrinks the visual viewport without a window resize on iOS
     Safari, so the same re-clamp follows it: the cap comes down with the
     keyboard and goes back up when it closes. */
  window.visualViewport?.addEventListener('resize', fitField)
  /* Whether a drag under way began in this document, for the composer's drop
     target: the drag itself can start anywhere in the document, so the
     document is what listens (features/composer/mount.tsx). */
  document.addEventListener('dragstart', onPageDragStart)
  document.addEventListener('dragend', onPageDragEnd)
  /* The overlay scrollbars, which cover a scroller drawn at any time by
     listening in the capture phase rather than per element. */
  document.addEventListener('scroll', barsOnScroll, true)
  window.addEventListener('resize', dropBars)
  /* Both panes re-clamp, or a narrowed window leaves the chat no floor. */
  window.addEventListener('resize', reclampPanes)
  /* The path and artefact chips in an answer, whose nodes are replaced each
     time the prose around them is redrawn -- so the click and the key are the
     document's. */
  document.addEventListener('click', chipClick)
  document.addEventListener('keydown', chipKey)
  /* The context menu closes on a pointer outside it; the two popovers below
     do the same, in that order, because that is the order they were written
     in and neither has ever been observed to depend on the other. */
  document.addEventListener('pointerdown', menuAway, true)
  document.addEventListener('contextmenu', onContextMenu)
  document.addEventListener('pointerdown', awayFromPopovers, true)
  /* The hover pill, whose one layer stands at the body from here on. The
     pointer raises it as it enters, and focus raises it the same way through
     focusin/focusout, which bubble to the document -- every focus, not only
     the keyboard's; a control leaving focus lowers the pill only when it is
     the one the pill is about. */
  tip.mount()
  document.addEventListener('pointerover', tip.follow)
  document.addEventListener('pointermove', tip.move)
  document.addEventListener('focusin', tip.focus)
  document.addEventListener('focusout', tip.blur)
  document.addEventListener('keydown', tip.keyboard)
  tip.watch()
  document.addEventListener('scroll', tip.hide, true)
  /* An open menu closes when the page scrolls under it, and re-places when the
     window resizes; a pill that is up re-places on the same resize. */
  document.addEventListener('scroll', menuScroll, true)
  window.addEventListener('resize', tip.reflow)
  window.addEventListener('resize', menuResize)
  /* The desktop shell's title band: a grab and a double-click on it move and
     zoom the window the page is drawn in. */
  document.addEventListener('mousedown', shellDrag)
  document.addEventListener('dblclick', shellZoom)
  document.addEventListener('selectionchange', clampSelection)
  installCodeCopy()
  installEscapeOrder()
  document.addEventListener('keydown', onSettingsKey)
  /* The loaded page. The splash is the boot sequence's to lift, so what is
     left on this event is the one URL flag that asks for the canned onboarding
     pass (app/boot.ts). */
  window.addEventListener('load', onPageLoad)
  /* A tab coming back to the front is a reason to look for a new build. The
     watcher decides whether there is anything to look for; until it has
     started, this answers nothing (app/updates.ts). */
  document.addEventListener('visibilitychange', probeOnVisible)
  /* The same two moments, spent on the one slot an island may fill
     (state/visibility.ts): a live value an island stopped asking for while
     nobody was looking is asked for again the moment somebody is. */
  document.addEventListener('visibilitychange', visibility.fire)
  window.addEventListener('focus', visibility.fire)
  /* An empty passive touchstart listener is what makes iOS Safari paint the
     :active state while a finger is down on a control. */
  document.addEventListener('touchstart', () => {}, { passive: true })
}
