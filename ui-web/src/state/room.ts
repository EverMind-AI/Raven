/* The room an overlay may occupy on screen, read from the page's own elements.
 *
 * The window, less 16px on each side. Inside the chat column it is also less
 * the bar pinned at the top (`.chat > .top`) and whatever is docked at the
 * bottom -- the composer and the sheets stacked over it, whose top the column
 * publishes as `--lift` (features/composer/store.ts). Inside the workspace
 * panel it is less the panel's own pinned header (`.ws > .ws-top`). Inside a
 * module page it is less the page's own header strip and its visible PageBar
 * (`.page-bar`). Inside a desk pane it is less the pane's header
 * (`.desk-pane > header`), and a standalone file preview is less its header
 * (`.workspace-preview-head`). Modal layers cover the bars, so a trigger
 * inside a veil -- or a measured box while a veil is open -- stays on the
 * window's own bounds.
 *
 * A popover hung off a bar also stays inside the room horizontally: fitPopover
 * caps it to the room width and shifts its inline left edge relative to the
 * anchor or segment it hangs from, and usePopoverFit repeats that on open and
 * resize.
 */

import { useEffect, useLayoutEffect } from 'react'

import type { RefObject } from 'react'

export const OVERLAY_EDGE = 16

export interface Box {
  readonly top: number
  readonly right: number
  readonly bottom: number
  readonly left: number
}

/** A trigger as an element, or the rect the caller measured of it. Only an
 *  Element anchor identifies the control that raised the overlay, so only it
 *  is exempt from a bar it stands in; a Box anchor gets its column's full room. */
export type Anchor = Element | Box

function shown(el: Element | null): el is HTMLElement {
  return !!el && el.getClientRects().length > 0
}

function child(el: HTMLElement, selector: string): HTMLElement | null {
  for (const node of el.children) {
    if (node.matches(selector)) return node as HTMLElement
  }
  return null
}

/* The page regions the room is read from, looked up once per measurement pass. */
export interface Screen {
  readonly chat: HTMLElement | null
  readonly page: HTMLElement | null
  readonly veil: HTMLElement | null
  readonly ws: HTMLElement | null
  readonly bars: readonly HTMLElement[]
  readonly preview: HTMLElement | null
  readonly panes: readonly HTMLElement[]
}

/** Reads the page regions once; callers measuring several anchors reuse it. */
export function screen(): Screen {
  const roots = [...document.querySelectorAll<HTMLElement>(
    '.chat, .ws, .page[data-open="true"], .veil[data-open="true"], .page-bar, .workspace-preview-head, .desk-pane',
  )]
  return {
    chat: roots.find((el) => el.matches('.chat')) ?? null,
    page: roots.find((el) => el.matches('.page[data-open="true"]')) ?? null,
    veil: roots.find((el) => el.matches('.veil[data-open="true"]')) ?? null,
    ws: roots.find((el) => el.matches('.ws')) ?? null,
    bars: roots.filter((el) => el.matches('.page-bar')),
    preview: roots.find((el) => el.matches('.workspace-preview-head')) ?? null,
    panes: roots.filter((el) => el.matches('.desk-pane')),
  }
}

/* A control that stands in the bar itself: its own overlay sits beside it, and
   the bar is not a bar to keep clear of. Only an Element anchor names that
   control; a Box anchor is a measured rect, so the bar still applies to it. */
function inBar(anchor: Anchor | null | undefined, selector: string): boolean {
  return anchor instanceof Element && !!anchor.closest(selector)
}

function belowBar(
  top: number,
  bar: HTMLElement | null,
  anchor: Anchor | null | undefined,
  selector: string,
): number {
  if (!bar || !shown(bar) || inBar(anchor, selector)) return top
  return Math.max(top, bar.getBoundingClientRect().bottom)
}

/* The desk pane a trigger belongs to: the pane itself for a control inside
   it, or the pane whose box holds a measured anchor. */
function paneOf(anchor: Anchor | null | undefined, panes: readonly HTMLElement[]): HTMLElement | null {
  if (anchor instanceof Element) return anchor.closest<HTMLElement>('.desk-pane')
  if (!anchor) return null
  for (const pane of panes) {
    if (!shown(pane)) continue
    const box = pane.getBoundingClientRect()
    if (anchor.top >= box.top && anchor.bottom <= box.bottom + 1
      && anchor.left >= box.left && anchor.right <= box.right + 1) return pane
  }
  return null
}

/* Which column the anchor belongs to: the chat (which has the header and the
   composer), the workspace panel (which has its own pinned header) or a module
   page (which has its own header). Anything else -- the rail, a body-level
   drawer -- keeps the window's own bounds. */
function column(anchor: Anchor | null | undefined, dom: Screen): 'chat' | 'page' | 'ws' | null {
  if (anchor instanceof Element) {
    if (dom.veil || anchor.closest('.veil')) return null
    if (anchor.closest('.page')) return 'page'
    if (anchor.closest('.chat')) return 'chat'
    if (anchor.closest('.ws')) return 'ws'
    return null
  }
  const { chat, page, veil, ws } = dom
  if (!anchor || veil) return null
  if (page) {
    return anchor.left >= page.getBoundingClientRect().left ? 'page' : null
  }
  if (ws && shown(ws)) {
    const box = ws.getBoundingClientRect()
    if (box.width > 0 && anchor.left >= box.left && anchor.right <= box.right + 1) return 'ws'
  }
  if (!chat) return null
  const box = chat.getBoundingClientRect()
  return box.width > 0 && anchor.left >= box.left && anchor.right <= box.right + 1 ? 'chat' : null
}

/** What the reader can actually see of the page: the window less the bars that
 * stay on screen. No inset, so a visibility check can use it as it stands.
 * Only an Element anchor is exempt from the bar it stands in; a Box anchor
 * always keeps the bar insets. */
export function visibleBounds(anchor?: Anchor | null, dom: Screen = screen()): Box {
  /* clientWidth excludes the scrollbar, which is what an overlay has to stay
     inside; happy-dom reports 0 for it, and falls back to the window there. */
  const vw = document.documentElement.clientWidth || window.innerWidth
  const vh = document.documentElement.clientHeight || window.innerHeight
  let top = 0
  let bottom = vh
  const col = column(anchor, dom)
  if (col === 'chat') {
    const chat = dom.chat
    if (chat && shown(chat)) {
      const head = child(chat, '.top')
      if (head && shown(head) && !inBar(anchor, '.chat > .top')) top = Math.max(top, head.getBoundingClientRect().bottom)
      const lift = Number.parseFloat(getComputedStyle(chat).getPropertyValue('--lift'))
      if (Number.isFinite(lift) && lift > 0 && !inBar(anchor, '.dock')) {
        bottom = Math.min(bottom, chat.getBoundingClientRect().bottom - lift)
      }
    }
  } else if (col === 'page') {
    const page = anchor instanceof Element
      ? anchor.closest<HTMLElement>('.page')
      : dom.page
    if (page) {
      top = belowBar(top, child(page, 'header'), anchor, '.page > header')
      for (const bar of dom.bars) {
        if (bar.closest('.page') !== page) continue
        top = belowBar(top, bar, anchor, '.page-bar')
      }
    }
  } else if (col === 'ws') {
    const ws = anchor instanceof Element
      ? anchor.closest<HTMLElement>('.ws')
      : dom.ws
    if (ws && shown(ws)) {
      top = belowBar(top, child(ws, '.ws-top'), anchor, '.ws > .ws-top')
    }
  }
  const veiled = !!dom.veil || (anchor instanceof Element && !!anchor.closest('.veil'))
  if (!veiled) {
    top = belowBar(top, dom.preview, anchor, '.workspace-preview-head')
    const pane = paneOf(anchor, dom.panes)
    if (pane) top = belowBar(top, child(pane, 'header'), anchor, '.desk-pane > header')
  }
  return { top, bottom, left: 0, right: vw }
}

/** The box an overlay is allowed to sit in: the visible bounds less the edge. */
export function roomOf(b: Box): Box {
  return {
    top: b.top + OVERLAY_EDGE,
    bottom: Math.max(b.top + OVERLAY_EDGE, b.bottom - OVERLAY_EDGE),
    left: OVERLAY_EDGE,
    right: Math.max(OVERLAY_EDGE, b.right - OVERLAY_EDGE),
  }
}

/** The box an overlay is allowed to sit in: visibleBounds() less the edge. */
export function overlayRoom(anchor?: Anchor | null): Box {
  return roomOf(visibleBounds(anchor))
}

/** Which edge of its containing block a composer popover lines up with. */
export type PopoverAlign = 'start' | 'end'

/* Cap the popover to the room between the window's edges and shift it inside.
 * The stylesheet still owns its vertical side: the popover keeps its CSS
 * bottom offset and the height cap above the docked chrome. */
export function fitPopover(pop: HTMLElement, align: PopoverAlign = 'start'): void {
  const anchor = pop.parentElement
  if (!anchor) return
  const block = anchor.classList.contains('chrome-anch') && anchor.parentElement?.classList.contains('chrome-seg')
    ? anchor.parentElement
    : anchor
  const room = overlayRoom(pop)
  const roomWidth = Math.max(0, room.right - room.left)
  pop.style.maxWidth = `${roomWidth}px`
  const rect = pop.getBoundingClientRect()
  const width = Math.max(0, Math.min(pop.offsetWidth || rect.width, roomWidth))
  const blockBox = block.getBoundingClientRect()
  const blockLeft = blockBox.left + block.clientLeft
  const blockRight = blockLeft + (block.clientWidth || blockBox.width)
  const natural = align === 'end' ? blockRight - width : blockLeft
  const left = Math.max(room.left, Math.min(natural, Math.max(room.left, room.right - width)))
  pop.style.left = `${left - blockLeft}px`
  pop.style.right = 'auto'
}

/** Keep a mounted popover fitted to the room while it is open. */
export function usePopoverFit(
  ref: RefObject<HTMLElement | null>,
  open: boolean,
  align: PopoverAlign = 'start',
  version?: unknown,
): void {
  useLayoutEffect(() => {
    if (open && ref.current) fitPopover(ref.current, align)
  }, [open, align, version, ref])
  useEffect(() => {
    if (!open) return
    const onResize = (): void => {
      if (ref.current) fitPopover(ref.current, align)
    }
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [open, align, ref])
}
