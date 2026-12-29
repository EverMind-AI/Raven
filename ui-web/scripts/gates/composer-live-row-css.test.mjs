/* Where the live turn row sits above the composer.
 *
 * TurnLive mounts inside the dock, directly above the composer card, so it
 * stays pinned over the transcript regardless of the scroller's offset. The
 * stylesheet owns its placement: the same column width as the card, centred,
 * with a gap under it, and no per-state margin that would make the waiting row
 * jump when the host turn ends. The dock passes pointer events through to the
 * page, so the row takes them back for its own controls.
 */

import { describe, expect, it } from 'vitest'

import { decls } from './css.mjs'

describe('the live turn row above the composer', () => {
  it('centres the row on the composer column with a gap under it', () => {
    const row = decls('.turnlive')
    expect(row).not.toBeNull()
    expect(row.get('max-width')).toBe('var(--col)')
    const margin = row.get('margin')
    expect(margin).toMatch(/^0 auto \d+px$/)
    expect(parseInt(margin.split(/\s+/).pop(), 10)).toBeGreaterThan(0)
  })

  it('gives the waiting state no margin of its own, so the row stays put', () => {
    expect(decls('.turnlive[data-waiting]')).toBeNull()
  })

  it('takes pointer events for its controls inside the click-through dock', () => {
    expect(decls('.turnlive').get('pointer-events')).toBe('auto')
  })
})
