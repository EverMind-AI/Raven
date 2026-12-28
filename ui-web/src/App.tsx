/* The page. Every region src/page.html used to carry as markup is rendered
 * from here: the shell's two columns, the module page, the dialog
 * shells, the context menu's rows, the notices, the interiors of the sheets
 * that dock above the composer, and the four layers that belong to no page at
 * all.
 *
 * Every element below is a transcription -- tag, id, class, data-*, role, aria
 * and text exactly as page.html spelled them, attributes in the same order --
 * and the goldens under src/test/__golden__/ are what says so. A region big
 * enough to read on its own gets a file under src/chrome/: the rail, the chat
 * column, the composer dock, the workspace pane, the capabilities page.
 *
 * ONE portal, at the body, and the whole tree inside it. React clears a
 * container it is given as a ROOT -- measured: a root at document.body deletes
 * everything the document was served with on its first commit -- so the root in
 * main.tsx is a detached element and this is a portal into the body it renders.
 * A portal appends, which is what puts these regions after the two shells
 * page.html still carries and before the four runtime layers that are appended
 * during install; state/portals.ts is where that body-level order is declared,
 * because two steps of the `--z` ladder are ties decided by it alone.
 *
 * Language. Each region renders its words through t(key), which reads the
 * language the page resolved before its first frame, and its keyed attributes
 * through lang.attr(key), which is absent until a pick lands -- applyI18n wrote
 * those and it ran only on a pick, so a page nobody has picked for carries none
 * of them (state/lang/store.ts). The key a line speaks is the argument to that
 * call and nothing else. The literals with no key (#cfTitle, #cfYes, #setTitle,
 * #title) have nothing to look up: each is owned by whoever writes it
 * afterwards, and a re-render cannot undo that, because React diffs against the
 * props it rendered last rather than against the document.
 *
 * Flags this renders but does not own, for the same reason: `data-open` on the
 * page and the veils, `data-section` on the settings veil, `hidden` on button#railShow, `data-rail` and
 * `data-page` on div.app, `data-open` / `data-full` on #split, `data-open` on
 * #menu. Each is rendered as the value the page is served with and written
 * afterwards by the one store that owns it (state/page.ts, state/rail.ts,
 * state/ws.ts, state/menu.ts) -- which is also what keeps the order those
 * writes land in. #menu's `left` and `top` are that store's too and are not
 * rendered at all: the menu is placed by measuring it after its rows are in it,
 * which is a value no render could carry.
 *
 * Not here, and not later: #splash and #noJs. Both are pre-JavaScript shells --
 * the splash is the literal first frame, painted while this bundle is still
 * being evaluated, and #noJs is what a reader gets when it never runs -- so
 * neither can be something React puts on screen. They stay in page.html and are
 * taken down at boot (app/splash.ts). #onb stays
 * with them because a portal can only append: rendered from here it would land
 * after #noJs instead of between the two.
 */
import { LayoutAlignLeftIcon } from '@hugeicons/core-free-icons'
import { useEffect, useLayoutEffect, useRef, useSyncExternalStore } from 'react'
import { createPortal } from 'react-dom'

import { watchSettingsScrollbars } from './chrome/behaviour/scrollbars'
import { ChatTop } from './chrome/ChatTop'
import { Dock } from './chrome/Dock'
import { FailureBars } from './chrome/FailureBar'
import { Lightbox } from './chrome/Lightbox'
import { PhoneTabs } from './chrome/PhoneTabs'
import { Rail } from './chrome/Rail'
import { SearchDialog } from './chrome/SearchDialog'
import { SheetRack } from './chrome/SheetRack'
import { Tooltip } from './chrome/Tooltip'
import { UpgradeShade } from './chrome/UpgradeShade'
import { WsPane } from './chrome/WsPane'
import { Icon } from './components/Icon'
import { t } from './i18n/t'
import { glide } from './lib/glide'
import * as confirm from './state/confirm'
import * as detail from './state/detail'
import * as lang from './state/lang'
import * as menu from './state/menu'
import { PAGES } from './state/pages'
import * as rail from './state/rail'
import * as settings from './state/settings'
import * as toast from './state/toast'

import type { Page as ModulePageRow } from './state/pages'
import type { JSX, KeyboardEvent, MouseEvent } from 'react'

function onScrim(close: () => void): (event: MouseEvent) => void {
  return event => {
    if (event.target === event.currentTarget) close()
  }
}

/* Cancelling is what the scrim and the Escape chain both do, and the chain does
   it by clicking #cfNo -- which reaches this through the button's onClick. */
const cancel = (): void => confirm.answer(false)

/* The yes button's look per tone: a notice's one button is the plain one, so
   nothing on the sheet reads as a consequence. */
const YES_CLASS: Record<confirm.ConfirmTone, string> = { danger: 'btn bad', primary: 'btn key', notice: 'btn' }

/* The confirm dialog. The question is state/confirm.ts's: the asker hands it a
   title, a body and a label for the yes button, and until something asks, the
   three literals the page was served with stand. */
function ConfirmSheet(): JSX.Element {
  const s = useSyncExternalStore(confirm.subscribe, confirm.get)
  useSyncExternalStore(lang.subscribe, lang.get)
  return (
    <div className="veil" id="veil" onClick={onScrim(cancel)} data-open="false">
      <div className="sheet" role="dialog" aria-modal="true" aria-labelledby="cfTitle">
        <header id="cfTitle">{s.title ?? 'Confirm'}</header>
        <div className="body" id="cfBody">{s.body}</div>
        <footer>
          <button className="btn" id="cfNo" hidden={s.tone === 'notice'} onClick={cancel}>{t('gui.cancel')}</button>
          {/* Only while a question offers a second way ahead, so the sheet the
              page is served with is the one it always was. */}
          {s.alt !== null ? (
            <button className="btn" id="cfAlt" onClick={() => confirm.answerAlt()}>{s.alt}</button>
          ) : null}
          <button className={YES_CLASS[s.tone]} id="cfYes" onClick={() => confirm.answer(true)}>{s.label ?? 'Confirm'}</button>
        </footer>
      </div>
    </div>
  )
}

/* The shared detail drawer. #dBody renders empty on purpose: state/detail.ts
   keeps one host per owner under it and each island renders its card into its
   own, so React must not own that child list.

   The title is the store's. It is the served em-dash until a card claims the
   header, and every card blanks it -- an empty <b> is what turns the header row
   into a floating close control (`.detail header:has(b:empty)`, page.css:3592),
   so the emptiness is load-bearing and no card ever puts the dash back. */
function DetailPanel(): JSX.Element {
  const s = useSyncExternalStore(detail.subscribe, detail.get)
  useSyncExternalStore(lang.subscribe, lang.get)
  const panel = useRef<HTMLDivElement>(null)
  const body = useRef<HTMLDivElement>(null)
  /* The agents' settings-list sheets are as tall as their content, and it
     moves while it is read -- a test fails and a note arrives, a description
     grows a line, a member the family picker connected leaves its list -- so
     the panel glides to the new height (lib/glide.ts). The agents owner only:
     its machine sheets are fixed boxes and never change height, and the other
     owners' cards are ones nobody has asked to move. A fresh open, or another
     owner's card, starts at its own height; another sheet opened over this
     one glides like any other change. */
  useEffect(() => {
    if (!panel.current || !body.current) return
    const g = glide(panel.current, body.current, () => {
      const d = detail.get()
      return d.open && d.owner === 'extAgents'
    })
    /* Settled on an open, not on a close: a connect in the family picker
       drops its row and then closes the drawer, and settling there cut the
       glide the dropped row had started into a jump at the top of the fade. */
    let seen = detail.get()
    const off = detail.subscribe(() => {
      const d = detail.get()
      if (d.gen !== seen.gen || (d.open && !seen.open) || d.owner !== seen.owner) g.settle()
      seen = d
    })
    return () => {
      off()
      g.stop()
    }
  }, [])
  return (
    <aside
      className="detail"
      id="detail" onClick={onScrim(detail.close)}
      data-open="false"
      data-owner={s.owner ?? undefined}
      role="dialog"
      aria-modal="true"
      aria-label={lang.attr('gui.cap_detail')}
    >
      <div className="dpanel" ref={panel}>
        <header>
          <b id="dTitle">{s.title ?? '—'}</b>
          <button className="dx" id="dClose" aria-label={t('gui.close')} onClick={() => detail.close()}>
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" /></svg>
          </button>
        </header>
        <div className="body" id="dBody" ref={body} />
      </div>
    </aside>
  )
}

const SETTINGS_TAB_STOPS = 'button, a[href], input, select, textarea, [contenteditable], [tabindex]'

function keepSettingsFocus(event: KeyboardEvent<HTMLDivElement>): void {
  if (event.key !== 'Tab' || event.defaultPrevented) return
  const stops = [...event.currentTarget.querySelectorAll<HTMLElement>(SETTINGS_TAB_STOPS)]
    .filter(element => element.tabIndex >= 0 && !element.matches(':disabled') &&
      element.getClientRects().length > 0 && getComputedStyle(element).visibility === 'visible')
  const first = stops[0]
  const last = stops[stops.length - 1]
  if (!first || !last) return
  if (event.shiftKey ? event.target !== first : event.target !== last) return
  event.preventDefault()
  const next = event.shiftKey ? last : first
  next.focus()
}

function SettingsModal(): JSX.Element {
  useSyncExternalStore(lang.subscribe, lang.get)
  const open = useSyncExternalStore(settings.subscribeOpen, settings.isOpen)
  const veil = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (open && veil.current) return watchSettingsScrollbars(veil.current)
  }, [open])
  return (
    <div ref={veil} className="veil setveil" id="setVeil" onClick={onScrim(settings.close)} data-open="false" data-section="usage">
      <div
        className="smodal"
        id="setModal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="settingsHeading"
        onKeyDown={keepSettingsFocus}
      >
        <header className="shd">
          <div className="ttl">
            <h3 id="setTitle">Settings</h3>
            <h3 id="settingsHeading" className="chrome-settings-title">{t('gui.page.set')}</h3>
            <p className="sub" id="setSub" />
          </div>
          <button
            id="setClose"
            type="button"
            aria-label={t('gui.close')}
            onClick={settings.close}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" /></svg>
          </button>
        </header>
        <nav className="snav" id="snav" aria-label={t('gui.settings.nav.sections')}>
          <div className="brandrow">
            <span className="wm">{t('gui.page.set')}</span>
          </div>
          <div className="snavlist" id="snavList" />
        </nav>
        <div className="sbody">
          <div className="spanels" id="spanels" />
          {/* The section another domain's island fills. Beside #spanels
              rather than inside it, because a React root in the settings
              island's own tree would be unmounted the moment the reader picked
              another section; the stylesheet shows whichever one `data-section`
              above names (features/settings/store.ts's HOSTED). */}
          <div className="spanels" id="cronBody" data-for="cron" />
        </div>
      </div>
    </div>
  )
}

/* The export wizard's dialog (features/export/): the frame only -- the veil and
   the box -- with #exportBody for the island to draw the wizard into. The
   island raises the veil and owns the close button, which is what Escape
   clicks (state/escapeOrder.ts). A click on the scrim does nothing: the
   wizard holds the reader's choices and may hold a running job, and losing
   both to a stray click costs more than one way fewer to close it. */
function ExportVeil(): JSX.Element {
  useSyncExternalStore(lang.subscribe, lang.get)
  return (
    <div className="veil" id="exportVeil" data-open="false">
      <div
        className="chrome-export-modal"
        id="exportModal"
        role="dialog"
        aria-modal="true"
        aria-label={lang.attr('gui.export.dialog')}
        tabIndex={-1}
      >
        <div className="chrome-export-body" id="exportBody" />
      </div>
    </div>
  )
}

/* The context menu's rows, in the host they were raised in (state/menu.ts). The
   flag and the position are the store's, because they belong to div#menu, which
   this file renders as an empty region; what is here is the row list the writer
   used to build by hand. */
function menuItems(host: HTMLElement): HTMLButtonElement[] {
  return [...host.children].filter((child): child is HTMLButtonElement => child instanceof HTMLButtonElement)
}

function anchoredMenuKey(event: KeyboardEvent<HTMLButtonElement>): void {
  const host = event.currentTarget.parentElement
  if (!host) return
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    menu.close(true)
    return
  }
  if (event.key === 'Tab') {
    menu.close(true)
    return
  }
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return

  event.preventDefault()
  const items = menuItems(host)
  const index = items.indexOf(event.currentTarget)
  const step = event.key === 'ArrowDown' ? 1 : -1
  const next = event.key === 'Home' ? 0 :
    event.key === 'End' ? items.length - 1 : (index + step + items.length) % items.length
  items[next]?.focus()
}

function ContextMenu(): JSX.Element | null {
  const s = useSyncExternalStore(menu.subscribe, menu.get)
  if (!s.host) return null
  return createPortal(
    s.items.map((item, i) =>
      item === '-' ? (
        <hr key={i} />
      ) : (
        <button
          key={i}
          className={item.bad ? 'bad' : undefined}
          {...(item.on === undefined ? { role: s.trigger ? 'menuitem' : undefined } : { role: 'menuitemradio', 'aria-checked': item.on })}
          onClick={() => menu.pick(item)}
          onKeyDown={s.trigger ? anchoredMenuKey : undefined}
        >
          {item.label}
        </button>
      )
    ),
    s.host
  )
}

/* One notice (state/toast.ts). A notice offering an action carries the button
   that takes it; a plain one is one span, and the difference is what the two
   lifetimes are for. */
function Notice({ t, elementRef }: { t: toast.Toast; elementRef(el: HTMLDivElement | null): void }): JSX.Element {
  return (
    <div className="toast" ref={elementRef}>
      <span className="t">{t.text}</span>
      {t.action ? <button onClick={() => toast.run(t.id)}>{t.action.label}</button> : null}
    </div>
  )
}

/* Each notice into the host it was raised in, oldest first -- a host is
   captured when the notice is raised, the way the writer resolved #toasts per
   call, so a page that replaced the host cannot move a notice already up. */
function Toasts(): JSX.Element {
  const live = useSyncExternalStore(toast.subscribe, toast.get)
  const slots = useRef(new Map<number, HTMLDivElement>())
  const positions = useRef(new Map<number, { top: number; motion?: Animation }>())

  useLayoutEffect(() => {
    const next = new Map<number, { top: number; motion?: Animation }>()
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
      || document.documentElement.dataset.motion === 'off'
    for (const [id, slot] of slots.current) {
      const old = positions.current.get(id)
      const carried = old?.motion ? parseFloat(getComputedStyle(slot).translate.split(' ')[1] ?? '') || 0 : 0
      old?.motion?.cancel()
      // The host is bottom-aligned, so its height is part of each notice's movement.
      const top = slot.offsetTop - (slot.parentElement?.offsetHeight ?? 0)
      const offset = old ? old.top + carried - top : 0
      if (!reduce && Math.abs(offset) >= 0.5 && slot.animate) {
        const { animationDuration, animationTimingFunction } = getComputedStyle(slot)
        const motion = slot.animate([{ translate: `0 ${offset}px` }, { translate: '0 0' }], {
          duration: parseFloat(animationDuration) * 1000,
          easing: animationTimingFunction,
        })
        next.set(id, { top, motion })
      } else {
        next.set(id, { top })
      }
    }
    positions.current = next
  }, [live])

  return <>{live.map((t) => createPortal(
    <Notice t={t} elementRef={(el) => {
      if (el) slots.current.set(t.id, el)
      else slots.current.delete(t.id)
    }} />,
    t.host,
    String(t.id),
  ))}</>
}

/* The way back when the rail is collapsed. It sits out here rather than in the
   chat header because that header opens a stacking context of its own (.top is
   positioned with a z-index), which capped this button below the full-page
   modules no matter how high its own z-index went -- collapsing the rail inside
   Skills / Plugins / Memory then covered the only control that brings it back,
   with no way left to reach another module page.

   Collapsing the rail is the reader's call wherever it fits beside the
   content: it holds the session list, and having it vanish on resize loses
   your place. Under the fold (state/rail.ts, `FOLDS`) it cannot fit, so there
   the boot starts it folded and a shrinking window takes it down. This is the
   twin that brings it back either way; `hidden` is state/rail.ts's, and it
   shows exactly while the rail does not. */
function RailShow(): JSX.Element {
  useSyncExternalStore(lang.subscribe, lang.get)
  return (
    <button
      className="ghost-ic tipdn"
      id="railShow"
      hidden
      data-tip={lang.attr('gui.expand_rail')}
      aria-label={lang.attr('gui.expand_rail')}
      onClick={() => rail.set(true)}
    >
      <Icon icon={LayoutAlignLeftIcon} stroke={1.8} />
    </button>
  )
}

/* A module page: a heading and the empty box its island roots itself in.

   The heading is drawn and then hidden (`.page > header h2{display:none}`,
   src/styles/page.css): the strip stays for breathing room, and each page's
   own hero says the name bigger. It is still the page's
   accessible name through the aria-label above, which is why the two keys can
   differ (the memory page is announced by its hero's phrase). */
function ModulePage({ page }: { readonly page: ModulePageRow }): JSX.Element {
  useSyncExternalStore(lang.subscribe, lang.get)
  /* Both keys are here: a page whose interior is a heading declares both. */
  const aria = page.aria!
  const head = page.head!
  return (
    <section className="page" id={page.id} data-open="false" aria-label={lang.attr(aria)}>
      <header>
        <h2>{t(head)}</h2>
      </header>
      <div className="work">
        <div className="wrap" id={page.bodyId} />
      </div>
    </section>
  )
}

/* The whole body, in the order page.html served it. Every parent transcribed
   here drops the whitespace the markup had between its children, because every
   one of them is a flex or a grid container or has none but block-level
   children (div.app, div.main, #split, .chat, .page, .page > header, .page
   .work and #capsPage's .wrap -- src/styles/page.css:227, 632, 2258, 2276,
   2896, 2911, 2929, 2930): a text node of pure whitespace is not a flex or grid
   item and does not paint between blocks, so dropping it moves no pixel.
   button#railShow's glyph is the same case (`.ghost-ic{display:grid}`,
   page.css:292), and whitespace inside an <svg> never paints at all. */
export function App(): JSX.Element {
  return createPortal(
    <>
      <div className="app">
        <Rail />
        <div className="main">
          <div className="split" id="split">
            {/* The session header belongs to the chat column, not the whole main
                pane: spanning both columns would leave a band of empty header
                above the workspace, which then reads as detached from the top. */}
            <div className="chat">
              <ChatTop />
              <Dock />
            </div>
            {/* the workspace: what the agent is touching right now */}
            <WsPane />
          </div>
        </div>
        <PhoneTabs />
      </div>
      <RailShow />
      {/* The module pages, in the order state/pages.ts declares -- which is
          the order they sit among the body's children, recorded by that
          module's BOOT_BODY_ORDER and by the region goldens. Each is a heading
          and the empty box its island roots itself in. */}
      {PAGES.map((page) => <ModulePage key={page.id} page={page} />)}
      <DetailPanel />
      <SettingsModal />
      <ExportVeil />
      <SearchDialog />
      <ConfirmSheet />
      <div className="menu" id="menu" data-open="false" role="menu" />
      <div className="toasts" id="toasts" aria-live="polite" />
      <ContextMenu />
      <Toasts />
      <SheetRack />
      <Tooltip />
      <Lightbox />
      <UpgradeShade />
      <FailureBars />
    </>,
    document.body
  )
}
