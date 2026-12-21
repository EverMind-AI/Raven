/* Where a panel opened from a settings row lands, and how the composer's
 * popovers stay inside a narrow room along the horizontal axis.
 *
 * The composer's own popovers -- the "+" menu, the workspace, the permission
 * modes, the context card and the slash palette -- still hang off the bar
 * with the stylesheet (`.chrome-anch`, `.chrome-seg` and `.pop` in page.css),
 * but the bar's side padding can put a fixed-width menu past the room on a
 * narrow window. `fitPopover` measures that edge case against the room without
 * changing the vertical anchor; `usePopoverFit` runs it on open and resize.
 * The model picker opened from the composer chip measures its own chip
 * (features/model/ModelPicker.tsx). The one dialog placement remains
 * `anchorRow`, which serves `components/ModelPicker`, whose last caller is
 * the agents page.
 */

import { useEffect, useLayoutEffect } from 'react'

import { overlayRoom } from '../state/room'

import type { RefObject } from 'react'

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

/* The settings dialog, which is the box a panel opened from a settings row has
   to stay inside. `.smodal` is `position: relative` and wears a transform only
   while its entrance or exit runs -- not once it has settled. The dialog is
   the box the width is measured against, and while it animates it is also the
   containing block a `position: fixed` child resolves against. Measuring the
   landing spot below is right in whichever state the panel opens in; the
   arrangement is the one page.css records for the add-model drawer. */
/* Two boxes, not one. The settings dialog is where this started; the agents
   page opens the same picker from a detail sheet of its own (`.dpanel`), and a
   panel that only knew about `.smodal` fell through to the window and ran off
   the card's right edge. What the box decides is the WIDTH -- how far right the
   panel may reach. Vertically it is a floating layer and the window is its
   bound, which is what `anchorRow` says. */
const DIALOG = '.smodal, .dpanel'

/* How far a panel may reach, in viewport coordinates: the dialog it opened
   inside, else the window. */
function bounds(anchor: Element): { top: number; left: number; right: number; bottom: number } {
  const dialog = anchor.closest(DIALOG)
  if (dialog) {
    const r = dialog.getBoundingClientRect()
    return { top: r.top, left: r.left, right: r.right, bottom: r.bottom }
  }
  return { top: 0, left: 0, right: document.documentElement.clientWidth, bottom: document.documentElement.clientHeight }
}

/* Anchor a panel under a row, the way the prototype's own picker places itself
 * (`openPicker`'s `place`).
 *
 * Three rules, and they are not symmetric:
 *
 * - **Width** runs from the anchor's left edge to 20px inside the box it opened
 *   in, capped at 560 and floored at 320. So a panel never crosses the card's
 *   right edge and never gets so narrow that a model id has nowhere to go.
 * - **Downward first, and short rather than flipped.** A 400px panel that flips
 *   above a field halfway down a card covers the card it belongs to -- the
 *   reader loses the thing they opened it from. So it hangs below and gives up
 *   height to the shelf it has; only a shelf too shallow to read (under 65% of
 *   the full height) and a roomier ceiling send it up.
 * - **Vertically it is measured against the window, not the box.** The panel is
 *   a floating layer over everything, like the prototype's, so a card's bottom
 *   edge is not a wall -- clamping to it is what forced the flip.
 *
 * Fixed rather than absolute because the row may live inside a scroller
 * (`.spanels`, `overflow-y: auto`), which clips an absolutely positioned child:
 * a 400px popover opened from a row in the lower half lost up to 333 of those
 * pixels. A fixed child leaves the scroller instead -- the dialog is its
 * containing block while that dialog animates, the window once it settles --
 * so the scroller has nothing to clip either way.
 *
 * The origin is measured rather than assumed. Which element a fixed box
 * resolves against depends on an ancestor having a transform, and `.smodal`
 * wears one only while it enters or leaves; reading where `top: 0` actually
 * lands keeps the arithmetic right in whichever state it is read.
 */
/* The panel's full height, and the shelf below which it would rather go up. */
const TALL = 400
const SHALLOW = 0.65

/* Where `top: 0; left: 0` lands. The panel's own entrance is running on the
 * frame this is read, and a rect taken through that scale and shift folds the
 * frame's correction into the inline offsets below, which outlive the
 * animation; `!important` is what takes the animation's transform out of the
 * reading -- author-important outranks the animation origin, so only the sample
 * changes and the panel still animates from its first frame. The dialog's own
 * transform is deliberately left in: while the dialog's entrance runs it is
 * what makes a fixed box resolve against the card rather than the window. */
function parkedAt(pop: HTMLElement): { top: number; left: number } {
  pop.style.setProperty('transform', 'none', 'important')
  const rect = pop.getBoundingClientRect()
  pop.style.removeProperty('transform')
  return { top: rect.top, left: rect.left }
}

export function anchorRow(pop: HTMLElement, anchor: HTMLElement): void {
  const at = anchor.getBoundingClientRect()
  const box = bounds(anchor)
  const vw = document.documentElement.clientWidth
  const vh = document.documentElement.clientHeight
  pop.style.position = 'fixed'
  pop.style.right = 'auto'
  pop.style.bottom = 'auto'
  pop.style.top = '0'
  pop.style.left = '0'
  const origin = parkedAt(pop)
  const w = Math.max(320, Math.min(560, box.right - 20 - at.left))
  const below = vh - at.bottom - 14
  const above = at.top - 14
  const down = below >= TALL * SHALLOW || below >= above
  const h = Math.min(TALL, Math.max(160, down ? below : above))
  pop.style.width = `${w}px`
  pop.style.height = `${h}px`
  pop.style.left = `${Math.max(8, Math.min(at.left, vw - w - 12)) - origin.left}px`
  pop.style.top = `${(down ? at.bottom + 6 : at.top - 6 - h) - origin.top}px`
  /* Which side of the row it ended up on, so the entrance comes from that
     side: a panel flipped above its row opens downward from its own top.
     Written on the first placement only. A later resize that flips the panel
     would swap `animation-name` in page.css and replay the entrance under a
     reader who is already choosing; after it has run, the side only fed
     `transform-origin`, which no longer applies. */
  if (!pop.dataset.side) pop.dataset.side = down ? 'below' : 'above'
  /* Over the panel it hangs off, and under nothing else in the dialog: the same
     step page.css gives the add-model drawer. */
  pop.style.zIndex = '3'
}
