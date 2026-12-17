/* The composer's drag-over highlight.
 *
 * Dragging a file over the composer lights the card with an amber hairline and
 * a warm tint. Both have to paint on the card itself, whose 20px radius clips
 * them. A background on the bare `.field` instead paints a square inside the
 * rounded card: square corners spill past the card's outline at the top and the
 * tint stops in a hard edge above the action bar, reading as a white rectangle
 * in the light theme. happy-dom has no layout or paint, so this is read from
 * the stylesheet.
 */

import { describe, expect, it } from 'vitest'

import { decls } from './css.mjs'

const BACKGROUNDS = ['background', 'background-color', 'background-image']

const paint = (map) => BACKGROUNDS.map((name) => map?.get(name)).filter(Boolean).join(' ')

describe('the composer\'s drag-over highlight', () => {
  it('paints the drop tint on the card so its rounded corners clip it', () => {
    const card = decls('.dock-in:has(.field.drop)')
    expect(card, 'the card must own the drop state').not.toBeNull()
    expect(paint(card), 'tint the card itself, which carries the 20px radius').toMatch(/var\(--amber\)/)

    const field = decls('.field.drop')
    expect(paint(field), 'a box on the bare .field is square inside the rounded card').toBe('')
  })

  it('keeps the amber ring on the card and the card rounded', () => {
    const card = decls('.dock-in:has(.field.drop)')
    expect(card.get('box-shadow')).toMatch(/0 0 0 1px var\(--amber\)/)
    expect(decls('.dock-in').get('border-radius')).toBe('20px')
  })
})
