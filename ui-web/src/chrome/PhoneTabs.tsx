/* The phone tab bar: the five main views at the foot of a narrow window.
 *
 * The rail already carries every row; on a phone it is a drawer opened from
 * the top-left corner, out of the thumb's reach. This strip repeats the five
 * destinations a reader moves between most -- the conversation, Connectors,
 * Skills & Tools, Memory and the Task Board -- along the bottom edge, and
 * folds to a capsule on the current view while the page is scrolled down. It
 * opens on the first upward scroll, near the top, or on a tap.
 *
 * One writer of the fold: the scroll listener below watches the page
 * scrollers only (`#scroll` for the conversation, `.page > .work` for a module
 * page), holds each change a little longer than its animation so a flick
 * cannot flip it back and forth, and leaves the bar alone while it carries
 * keyboard focus. The stylesheet draws the fold (styles/page.css, "phone tab
 * bar"); this file only says which state.
 */

import { BrainIcon, BubbleChatIcon, KanbanIcon, Wrench01Icon } from '@hugeicons/core-free-icons'
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react'

import { AgentsGlyph, Icon } from '../components/Icon'
import { open as openMemory } from '../features/memory/store'
import { open as openSkillsTools } from '../features/skillsTools/store'
import * as boards from '../features/tasks/boards'
import { t } from '../i18n/t'
import * as hub from '../state/hub'
import * as lang from '../state/lang'
import * as page from '../state/page'

import type { PageId } from '../state/pages'
import type { CSSProperties, JSX } from 'react'

interface Tab {
  readonly id: string
  readonly key: string
  readonly pages: readonly PageId[]
  readonly icon: JSX.Element
  readonly open: () => void
}

const TABS: readonly Tab[] = [
  {
    id: 'chat',
    key: 'gui.nav.chat',
    pages: [],
    icon: <Icon icon={BubbleChatIcon} />,
    open: () => page.show(null),
  },
  {
    id: 'connections',
    key: 'gui.nav.hub',
    pages: ['extAgentsPage', 'connectionsPage'],
    icon: <AgentsGlyph />,
    open: () => hub.open(),
  },
  {
    id: 'skills',
    key: 'gui.nav.skills_tools',
    pages: ['skillsToolsPage'],
    icon: <Icon icon={Wrench01Icon} />,
    open: () => void openSkillsTools(),
  },
  {
    id: 'memory',
    key: 'gui.nav.mem',
    pages: ['memoryPage'],
    icon: <Icon icon={BrainIcon} />,
    open: () => openMemory(),
  },
  {
    id: 'tasks',
    key: 'gui.nav.tasks_board',
    pages: ['tasksBoardPage'],
    icon: <Icon icon={KanbanIcon} />,
    open: () => boards.openBoards(),
  },
]

const FOLD_AFTER = 8
const HOLD_MS = 320
const TOP_ZONE = 48

export function PhoneTabs(): JSX.Element {
  useSyncExternalStore(lang.subscribe, lang.get)
  const at = useSyncExternalStore(page.subscribe, page.get)
  const [folded, setFolded] = useState(false)

  /* Which tab the open page lights, or null on a page the strip does not carry
     (Knowledge waits behind the rail's More group). */
  const active = TABS.find((tab) => (at === null ? tab.id === 'chat' : tab.pages.includes(at))) ?? null
  const activeId = active?.id ?? null
  const activeRef = useRef<string | null>(activeId)
  activeRef.current = activeId
  const atRef = useRef<PageId | null>(at)
  atRef.current = at

  const foldedRef = useRef(false)
  const focusedRef = useRef(false)
  const scrollerRef = useRef<HTMLElement | null>(null)
  const scrollersRef = useRef(new Map<string | null, HTMLElement>())
  const lastTopRef = useRef(0)
  const accRef = useRef(0)
  const lastChangeRef = useRef(-1e9)
  const timerRef = useRef<number | null>(null)
  const pendingRef = useRef<boolean | null>(null)

  const foldNow = useCallback((next: boolean): void => {
    if (next && (focusedRef.current || activeRef.current === null)) return
    foldedRef.current = next
    lastChangeRef.current = performance.now()
    setFolded(next)
  }, [])

  const requestFold = useCallback((next: boolean): void => {
    if (next === foldedRef.current) {
      pendingRef.current = null
      return
    }
    const wait = HOLD_MS - (performance.now() - lastChangeRef.current)
    if (wait > 0) {
      pendingRef.current = next
      if (timerRef.current === null) {
        timerRef.current = window.setTimeout(() => {
          timerRef.current = null
          const want = pendingRef.current
          pendingRef.current = null
          if (want !== null) foldNow(want)
        }, wait)
      }
      return
    }
    foldNow(next)
  }, [foldNow])

  /* A folded bar stands on the current tab; a page the strip does not carry
     (Knowledge) has none, so the bar comes out of the fold there and drops any
     flip still waiting on the hold window. */
  useLayoutEffect(() => {
    if (activeId !== null) return
    pendingRef.current = null
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current)
      timerRef.current = null
    }
    if (foldedRef.current) foldNow(false)
  }, [activeId, foldNow])

  /* Each view's scroller is remembered as its scroll events arrive, and the
     scroller the tap-to-top spends is the open view's own: switching views
     points it at what is on screen rather than the one left behind. */
  useLayoutEffect(() => {
    const el = scrollersRef.current.get(at) ?? null
    scrollerRef.current = el
    lastTopRef.current = el?.scrollTop ?? 0
    accRef.current = 0
  }, [at])

  useEffect(() => {
    const onScroll = (event: Event): void => {
      const el = event.target
      if (!(el instanceof HTMLElement)) return
      if (!el.matches('#scroll, .page > .work')) return
      const view = el.closest('.page')?.id ?? null
      scrollersRef.current.set(view, el)
      if (view !== atRef.current) return
      const top = el.scrollTop
      if (el !== scrollerRef.current) {
        scrollerRef.current = el
        lastTopRef.current = top
        accRef.current = 0
        return
      }
      const delta = top - lastTopRef.current
      lastTopRef.current = top
      if (Math.abs(delta) > window.innerHeight) {
        accRef.current = 0
        return
      }
      if (top < 0) return
      if (delta > 0) {
        accRef.current = Math.max(0, accRef.current) + delta
        if (accRef.current >= FOLD_AFTER) {
          accRef.current = 0
          requestFold(true)
        }
      } else if (delta < 0) {
        accRef.current = Math.min(0, accRef.current) + delta
        if (accRef.current <= -FOLD_AFTER || top <= TOP_ZONE) {
          accRef.current = 0
          requestFold(false)
        }
      }
    }
    document.addEventListener('scroll', onScroll, true)
    return () => {
      document.removeEventListener('scroll', onScroll, true)
      if (timerRef.current !== null) window.clearTimeout(timerRef.current)
    }
  }, [requestFold])

  const scrollTop = (): void => {
    const el = scrollerRef.current
    if (!el || !el.isConnected) return
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
      || document.documentElement.dataset.motion === 'off'
    el.scrollTo({ top: 0, behavior: reduce ? 'auto' : 'smooth' })
  }

  const pick = (tab: Tab, current: boolean): void => {
    if (foldedRef.current) {
      requestFold(false)
      return
    }
    if (current) {
      scrollTop()
      return
    }
    tab.open()
  }

  const index = active ? TABS.indexOf(active) : 0
  const style = { '--chrome-tab-i': String(index) } as CSSProperties

  return (
    <nav
      className="chrome-tabs"
      id="chromeTabs"
      aria-label={t('gui.nav.tabs')}
      data-folded={folded ? 'true' : 'false'}
      data-empty={active ? 'false' : 'true'}
      style={style}
      onFocus={() => {
        focusedRef.current = true
      }}
      onBlur={(event) => {
        focusedRef.current = event.currentTarget.contains(event.relatedTarget as Node | null)
      }}
    >
      <span className="chrome-tab-ind" aria-hidden="true" />
      {TABS.map((tab) => {
        const current = tab.id === activeId
        return (
          <button
            key={tab.id}
            type="button"
            className="chrome-tab"
            aria-current={current ? 'page' : undefined}
            onClick={() => pick(tab, current)}
          >
            <span className="chrome-tab-ico">{tab.icon}</span>
            <span className="chrome-tab-lb">{t(tab.key)}</span>
          </button>
        )
      })}
    </nav>
  )
}
