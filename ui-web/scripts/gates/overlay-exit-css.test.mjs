/* The overlay exits: a close leaves rather than cuts, and the keyboard leaves with it.
 *
 * page.css keeps a closing overlay in the layout for --exit so its opacity and
 * transform can play out; `visibility` flips at the end of that delay. That is
 * also a window in which the overlay is still visible, so the components write
 * `inert` at logical close (the vitest cases beside each one pin that). This
 * gate owns the stylesheet side: the delay exists for the visual exit, and both
 * motion-off modes zero it so the window is gone there. The animation delay is
 * zeroed too: a staggered entrance holds its first frame while it waits, which
 * is motion the setting has switched off.
 */

import { describe, expect, it } from 'vitest'

import { css, decls } from './css.mjs'

const FAMILIES = ['.chrome-navfly', '.pop', '.veil', '.menu']

const REDUCED = /@media \(prefers-reduced-motion: reduce\) \{\s*\* \{[^}]*animation-delay: 0s !important[^}]*transition-delay: 0s !important/
const OFF = /:root\[data-motion="off"\] \* \{[^}]*animation-delay: 0s !important[^}]*transition-delay: 0s !important/

describe('the overlay exits', () => {
  it('keeps the visual exit: visibility flips at the end of --exit', () => {
    for (const family of FAMILIES) {
      const body = decls(family)
      expect(body, `${family} is missing from page.css`).toBeTruthy()
      expect(body.get('transition')).toContain('visibility 0s linear var(--exit)')
    }
  })

  it('zeroes the delay when motion is reduced or off', () => {
    expect(css).toMatch(REDUCED)
    expect(css).toMatch(OFF)
  })
})
