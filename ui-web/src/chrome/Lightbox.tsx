/* The full-size image over the page (state/lightbox.ts).
 *
 * A portal at the body rather than into a layer of its own: the overlay is one
 * node that belongs to no page, and the body is where it has always been
 * appended -- a wrapper would take the `position: fixed` inset the class
 * carries, and the node would no longer be the body's own child that
 * state/portals.ts files it as.
 *
 * The whole overlay is the close button, which is why the image sits inside
 * one: a click anywhere on it, including on the picture, takes it down.
 */
import { useSyncExternalStore } from 'react'
import { createPortal } from 'react-dom'

import * as lightbox from '../state/lightbox'

import type { JSX } from 'react'

/* The picture grows out of the point it was clicked at. The origin is that
 * point expressed as a share of the picture's own box, measured once the
 * picture has its size: a viewport point means nothing to a box that is
 * centred and may be any size. Clamped into the box, because a click beside
 * the picture would otherwise put the origin outside it. */
function originOf(img: HTMLImageElement, from: { x: number; y: number } | null): string {
  if (!from) return '50% 50%'
  const box = img.getBoundingClientRect()
  if (!box.width || !box.height) return '50% 50%'
  const x = Math.max(0, Math.min(1, (from.x - box.left) / box.width))
  const y = Math.max(0, Math.min(1, (from.y - box.top) / box.height))
  return `${(x * 100).toFixed(1)}% ${(y * 100).toFixed(1)}%`
}

function reveal(img: HTMLImageElement, from: { x: number; y: number } | null): void {
  if (!img.complete || !img.naturalWidth || img.dataset.ready) return
  img.style.transformOrigin = originOf(img, from)
  img.dataset.ready = 'true'
}

export function Lightbox(): JSX.Element | null {
  const shot = useSyncExternalStore(lightbox.subscribe, lightbox.get)
  if (!shot) return null
  return createPortal(
    <button className="lightbox" aria-label={shot.label} onClick={() => lightbox.close()}>
      <img key={shot.src} src={shot.src} alt={shot.alt}
        ref={(el) => { if (el) reveal(el, shot.from) }}
        onLoad={(e) => reveal(e.currentTarget, shot.from)}
        onError={(e) => { e.currentTarget.dataset.ready = 'true' }}
      />
    </button>,
    document.body
  )
}
