/* A Markdown file read as a document rather than as an answer: the text keeps
 * its own heading levels, gains an outline that follows the reader down the
 * page, and its footnotes and `#anchors` become links inside itself.
 *
 * The markup comes from lib/prose.ts's mdDocument -- a pure string, like every
 * other piece of prose this page draws. What is here is only what a string
 * cannot do: which heading the reader is at, what clicking an anchor does, and
 * the one measurement the layout needs (whether the pane is wide enough for
 * the outline's own column; narrow, the same list is a menu in the header).
 *
 * The layout, the type scale and the two breakpoints are the EverMe file
 * preview's document reader, ported. The breakpoints are measured rather than
 * spelled as media queries: the document lives in a pane, so the window says
 * nothing about the room it has, and the desktop shell runs on a WebKit that
 * predates container queries.
 */

import { LeftToRightListBulletIcon } from '@hugeicons/core-free-icons'
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

import { Icon } from '../../components/Icon'
import { t } from '../../i18n/t'
import { mdDocument } from '../../lib/prose'
import { overlayRoom } from '../../state/room'

import type { JSX, MouseEvent } from 'react'

/** The outline gets its own column from this width up. */
const WIDE = 900
/** Under this width the menu's button keeps only its glyph. */
const TIGHT = 380
const TAB_STOPS = 'a[href], button, input, select, textarea, summary, [contenteditable], [tabindex]'
/* Body-level layers that sit above the outline menu in the page ladder. */
const COVERING = [
  '.veil[data-open="true"]',
  '.menu[data-open="true"]',
  '.detail[data-open="true"]',
  '.mpick[data-open="true"]',
  '.pop.slash[data-open="true"]',
  '.desk-palette:not([data-phase="out"])',
  '.upshade',
  '.lightbox',
].join(', ')

/* The next tab stop after the outline's control in document order, skipping
   the portal list so Tab leaves a non-modal disclosure for the page beside it. */
function nextTabStop(from: HTMLElement, popup: HTMLElement | null): HTMLElement | null {
  const stops = [...document.querySelectorAll<HTMLElement>(TAB_STOPS)].filter((el) => {
    if (popup && (el === popup || popup.contains(el))) return false
    if (el.tabIndex < 0 || el.matches(':disabled') || el.closest('[inert]')) return false
    const style = getComputedStyle(el)
    if (style.display === 'none' || style.visibility === 'hidden') return false
    const rect = el.getBoundingClientRect()
    return el.getClientRects().length > 0 || rect.width > 0 || rect.height > 0
  })
  return stops.find((el) => !!(from.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) ?? null
}

/** The nearest ancestor that scrolls, or null when the window owns the scroll
 *  (a page of its own, as a file preview window is). */
function scrollParent(node: HTMLElement): HTMLElement | null {
  for (let parent = node.parentElement; parent; parent = parent.parentElement) {
    if (/(auto|scroll)/.test(getComputedStyle(parent).overflowY)) return parent
  }
  return null
}

/* The box the outline menu is laid against: the nearest positioned ancestor
   of its <details> slot, which is the bar holding the slot. */
function menuAnchor(details: HTMLDetailsElement): DOMRect {
  for (let node = details.parentElement; node; node = node.parentElement) {
    const position = node.style.position || getComputedStyle(node).position
    if (position && position !== 'static') return node.getBoundingClientRect()
  }
  return details.getBoundingClientRect()
}

/* The list lives at the body rather than inside the bar, so a pane's overflow
   clip cannot cut it and the room's height can cap it. It opens below the bar,
   flips above when that side is short, and gives up height to the side it
   opens on so every entry stays reachable inside the scroll box. */
function placePop(details: HTMLDetailsElement, pop: HTMLElement): void {
  const r = menuAnchor(details)
  const room = overlayRoom(details)
  const roomWidth = Math.max(0, room.right - room.left)
  const roomHeight = Math.max(0, room.bottom - room.top)
  pop.style.maxWidth = `${roomWidth}px`
  pop.style.maxHeight = `${roomHeight}px`
  const width = pop.offsetWidth || Math.min(216, roomWidth)
  const natural = pop.offsetHeight || 0
  const below = r.bottom + 6
  const aboveEnd = r.top - 6
  const spaceBelow = Math.max(0, room.bottom - below)
  const spaceAbove = Math.max(0, aboveEnd - room.top)
  const fitsBelow = natural <= spaceBelow
  const fitsAbove = natural <= spaceAbove
  const above = !fitsBelow && (fitsAbove || spaceAbove > spaceBelow)
  const maxHeight = Math.max(0, above ? spaceAbove : spaceBelow)
  pop.style.maxHeight = `${maxHeight}px`
  const height = Math.min(pop.offsetHeight || natural, maxHeight)
  const preferred = above ? aboveEnd - height : below
  const top = Math.max(room.top, Math.min(preferred, Math.max(room.top, room.bottom - height)))
  const left = Math.max(room.left, Math.min(r.right - width, Math.max(room.left, room.right - width)))
  pop.dataset.flip = above ? 'above' : ''
  pop.style.left = `${left}px`
  pop.style.top = `${top}px`
}

export function MarkdownDocument({ text, menuSlot }: {
  text: string
  /** The header box the fold-away outline mounts into, when the bar has one. */
  menuSlot?: HTMLElement | null
}): JSX.Element {
  const footnotes = t('gui.ws.footnotes')
  const doc = useMemo(() => mdDocument(text, 'mdoc', footnotes), [text, footnotes])
  const frame = useRef<HTMLDivElement>(null)
  const article = useRef<HTMLElement>(null)
  const compact = useRef<HTMLDetailsElement>(null)
  const popup = useRef<HTMLDivElement>(null)
  const [active, setActive] = useState('')
  const [menuOpen, setMenuOpen] = useState(false)
  const menuId = `workspace-md-pop-${useId().replace(/[^\w-]/g, '')}`
  const [wide, setWide] = useState(false)
  const [tight, setTight] = useState(false)

  useEffect(() => {
    if (!menuSlot || wide || doc.headings.length === 0) setMenuOpen(false)
  }, [menuSlot, wide, doc])

  /* A window resize can move the room under an open outline menu; measure it
     again rather than leaving the placement chosen when it opened. */
  useLayoutEffect(() => {
    if (!menuOpen || wide || !menuSlot) return
    const details = compact.current
    const pop = popup.current
    if (!details || !pop) return
    const place = (): void => placePop(details, pop)
    place()
    window.addEventListener('resize', place)
    return () => window.removeEventListener('resize', place)
  }, [menuOpen, doc, tight, menuSlot, wide])

  useEffect(() => {
    if (!menuOpen || wide || !menuSlot) return
    const details = compact.current
    if (!details) return
    const close = (restoreFocus = false): void => {
      if (restoreFocus) details.querySelector<HTMLElement>('summary')?.focus({ preventScroll: true })
      details.open = false
      setMenuOpen(false)
    }
    let pressed: Node | null = null
    const onPointer = (event: PointerEvent): void => {
      const target = event.target as Node | null
      pressed = target
      if (target && (details.contains(target) || popup.current?.contains(target))) return
      close()
    }
    const onKey = (event: KeyboardEvent): void => {
      if (event.key !== 'Escape' || event.defaultPrevented) return
      event.preventDefault()
      event.stopPropagation()
      close(true)
    }
    const onScroll = (event: Event): void => {
      const target = event.target as Node | null
      if (target && popup.current?.contains(target)) return
      close()
    }
    const onFocusIn = (event: FocusEvent): void => {
      const target = event.target as Node | null
      if (target && (details.contains(target) || popup.current?.contains(target))) return
      if (details.open) close()
    }
    const onFocusOut = (event: FocusEvent): void => {
      const source = event.target as Node | null
      if (!source || (!details.contains(source) && !popup.current?.contains(source))) return
      const next = event.relatedTarget as Node | null
      if (next && (details.contains(next) || popup.current?.contains(next))) { pressed = null; return }
      if (next) { close(); return }
      queueMicrotask(() => {
        const pressedInside = pressed !== null && (details.contains(pressed) || !!popup.current?.contains(pressed))
        pressed = null
        if (pressedInside) return
        const active = document.activeElement
        if (active && (details.contains(active) || popup.current?.contains(active))) return
        if (details.open) close()
      })
    }
    const coveringOpen = (): boolean => !!document.querySelector(COVERING)
    const opensCovering = (record: MutationRecord): boolean => {
      if (record.type === 'attributes') {
        const target = record.target
        return target instanceof Element && target.matches(COVERING)
      }
      for (const node of record.addedNodes) {
        if (!(node instanceof Element)) continue
        if (node.matches(COVERING) || node.querySelector(COVERING)) return true
      }
      return false
    }
    const observer = typeof MutationObserver === 'function'
      ? new MutationObserver((records) => {
        if (details.open && (records.some(opensCovering) || coveringOpen())) close()
      })
      : null
    observer?.observe(document.body, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ['data-open', 'data-phase'],
    })
    if (coveringOpen()) close()
    document.addEventListener('pointerdown', onPointer, true)
    document.addEventListener('keydown', onKey, true)
    document.addEventListener('scroll', onScroll, true)
    document.addEventListener('focusin', onFocusIn, true)
    document.addEventListener('focusout', onFocusOut, true)
    return () => {
      observer?.disconnect()
      document.removeEventListener('pointerdown', onPointer, true)
      document.removeEventListener('keydown', onKey, true)
      document.removeEventListener('scroll', onScroll, true)
      document.removeEventListener('focusin', onFocusIn, true)
      document.removeEventListener('focusout', onFocusOut, true)
    }
  }, [menuOpen, wide, menuSlot])

  useEffect(() => {
    const root = frame.current
    if (!root) return
    /* The two container-relative lengths the reader is set in: the gap
       between the outline and the text, and the title's size, both 4.1% of
       the box they sit in. */
    const read = (): void => {
      const width = root.clientWidth
      setWide(width >= WIDE)
      setTight(width <= TIGHT)
      const share = Math.round(width * 0.041)
      root.style.setProperty('--md-gap', `${Math.min(64, Math.max(32, share))}px`)
      root.style.setProperty('--md-h1', `${Math.min(54, Math.max(43, share))}px`)
    }
    read()
    if (typeof ResizeObserver === 'undefined') return
    const watcher = new ResizeObserver(read)
    watcher.observe(root)
    return () => watcher.disconnect()
  }, [])

  useEffect(() => {
    const root = article.current
    if (!root) return
    const items = Array.from(root.querySelectorAll<HTMLElement>('[data-mh]'), (element) => element.id)
    if (!items.length) return
    const scroller = scrollParent(root)
    const boundaryOf = (): number => (scroller?.getBoundingClientRect().top ?? 0) + 68
    let frame = 0
    const update = (): void => {
      frame = 0
      const boundary = boundaryOf()
      let current = items[0]!
      for (const id of items) {
        const element = root.ownerDocument.getElementById(id)
        if (!element) continue
        if (element.getBoundingClientRect().top <= boundary) current = id
        else break
      }
      setActive(current)
    }
    const schedule = (): void => {
      if (!frame) frame = requestAnimationFrame(update)
    }
    update()
    const target: EventTarget = scroller ?? window
    target.addEventListener('scroll', schedule, { passive: true })
    const watcher = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(schedule)
    watcher?.observe(root)
    return () => {
      target.removeEventListener('scroll', schedule)
      watcher?.disconnect()
      cancelAnimationFrame(frame)
    }
  }, [doc])

  function jump(event: MouseEvent, id: string): void {
    if (event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
    const target = document.getElementById(id)
    if (!target || !article.current?.contains(target)) return
    event.preventDefault()
    if (compact.current) {
      compact.current.open = false
      setMenuOpen(false)
    }
    target.scrollIntoView?.()
    target.focus({ preventScroll: true })
  }

  function closeMenu(next?: HTMLElement | null): void {
    if (compact.current) compact.current.open = false
    setMenuOpen(false)
    next?.focus({ preventScroll: true })
  }

  const outline = t('gui.ws.outline')
  const sectionLevel = doc.headings.reduce((min, heading) => Math.min(min, heading.level), 6)
  const links = (where: string): JSX.Element => (
    <nav className="workspace-md-links" aria-label={outline}>
      {doc.headings.map((heading) => (
        <a
          key={`${where}:${heading.id}`}
          href={`#${heading.id}`}
          aria-current={heading.id === active ? 'location' : undefined}
          className={heading.level > sectionLevel ? 'workspace-md-nested' : undefined}
          onClick={(event) => jump(event, heading.id)}
        >
          {heading.label}
        </a>
      ))}
    </nav>
  )

  return (
    <div
      ref={frame}
      className="workspace-mddoc"
      data-outline={doc.headings.length > 0 ? '1' : undefined}
      data-wide={wide ? '1' : undefined}
      data-tight={tight ? '1' : undefined}
    >
      {doc.headings.length > 0 ? (
        <aside className="workspace-md-outline">
          <div className="workspace-md-outline-title">
            <Icon icon={LeftToRightListBulletIcon} size={14} />
            {outline}
          </div>
          {links('wide')}
        </aside>
      ) : null}
      <article
        ref={article}
        className="prose workspace-md-body"
        onClick={(event) => {
          const href = (event.target instanceof Element ? event.target.closest('a') : null)?.getAttribute('href')
          if (href?.startsWith('#')) jump(event, href.slice(1))
        }}
        dangerouslySetInnerHTML={{ __html: doc.html }}
      />
      {menuSlot && !wide && doc.headings.length > 0
        ? createPortal(
          <details
            className="workspace-md-menu"
            ref={compact}
            data-tight={tight ? '1' : undefined}
            onToggle={(event) => setMenuOpen(event.currentTarget.open)}
          >
            <summary
              aria-controls={menuOpen ? menuId : undefined}
              onKeyDown={(event) => {
                if (!compact.current?.open) return
                if (event.key === 'Tab' && event.shiftKey) {
                  compact.current.open = false
                  setMenuOpen(false)
                  return
                }
                if (event.key !== 'ArrowDown' && !(event.key === 'Tab' && !event.shiftKey)) return
                const first = popup.current?.querySelector<HTMLElement>('a')
                if (!first) return
                event.preventDefault()
                first.focus()
              }}
            >
              <Icon icon={LeftToRightListBulletIcon} size={15} />
              <span>{outline}</span>
            </summary>
          </details>,
          menuSlot,
        )
        : null}
      {menuSlot && !wide && doc.headings.length > 0 && menuOpen
        ? createPortal(
          <div
            id={menuId}
            ref={popup}
            className="workspace-md-pop"
            onKeyDown={(event) => {
              const anchors = [...(popup.current?.querySelectorAll<HTMLElement>('a') ?? [])]
              const at = anchors.indexOf(document.activeElement as HTMLElement)
              if (at < 0) return
              if (event.key === 'Tab') {
                const last = anchors.length - 1
                if (event.shiftKey && at === 0) {
                  event.preventDefault()
                  closeMenu(compact.current?.querySelector<HTMLElement>('summary') ?? null)
                  return
                }
                if (!event.shiftKey && at === last) {
                  event.preventDefault()
                  const summary = compact.current?.querySelector<HTMLElement>('summary') ?? null
                  const next = summary ? nextTabStop(summary, popup.current) : null
                  closeMenu(next ?? summary)
                  return
                }
              }
              if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
              event.preventDefault()
              const next = event.key === 'ArrowDown' ? Math.min(anchors.length - 1, at + 1) : Math.max(0, at - 1)
              anchors[next]?.focus()
            }}
          >
            {links('menu')}
          </div>,
          document.body,
        )
        : null}
    </div>
  )
}
