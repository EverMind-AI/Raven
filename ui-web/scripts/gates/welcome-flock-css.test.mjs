/* The welcome flock draws 160px avatar bitmaps; the slot must not upscale them.
 *
 * The centre avatar used to render about 181 CSS px wide (the 1.17fr track of
 * an 800px flock), so the 160px WebP was stretched even at DPR 1. The slot now
 * caps its width at the bitmaps' own size; the cap is read from the assets so
 * raising the artwork later raises the cap instead of leaving it stale.
 * happy-dom applies no stylesheet, so this is pinned off src/styles/page.css.
 */
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

import { decls } from './css.mjs'

const NAMES = ['raven', 'raven-code', 'raven-design', 'raven-oncall', 'raven-research']

const bitmapSize = (name) => {
  const bytes = readFileSync(new URL(`../../src/assets/avatars/${name}.webp`, import.meta.url))
  expect(bytes.subarray(12, 16).toString('latin1'), name).toBe('VP8X')
  return {
    width: 1 + bytes.readUIntLE(24, 3),
    height: 1 + bytes.readUIntLE(27, 3),
  }
}

describe('the welcome flock avatar size', () => {
  it('caps the rendered box at the bitmaps natural size', () => {
    const sizes = NAMES.map(bitmapSize)
    const widest = Math.max(...sizes.map(({ width }) => width))
    const tallest = Math.max(...sizes.map(({ height }) => height))
    expect(widest).toBe(tallest)
    const slot = decls('.chrome-flock .agent-mark')
    expect(slot?.get('max-width')).toBe(`${widest}px`)
    expect(slot?.get('width')).toBe('100%')
    expect(slot?.get('aspect-ratio')).toBe('1')
  })
})
