// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

/* The folder picker portals to the body, so it stands outside the
 * `.skillsTools-root` scope that defines the --st-* tokens. Its own theme
 * blocks have to carry those tokens, and its layer has to stay under a veil. */
const css = readFileSync(new URL('./styles.css', import.meta.url), 'utf8')

const tokenBlocks = [...css.matchAll(/([^{}]+)\{([^{}]*--st-tray:[^{}]*)\}/g)]
  .map((m) => ({ selector: m[1] ?? '', body: m[2] ?? '' }))

const rule = (selector: string): string => {
  const at = css.indexOf(selector)
  expect(at, selector).toBeGreaterThanOrEqual(0)
  return css.slice(at, css.indexOf('}', at) + 1)
}

describe('the portaled project picker', () => {
  it('carries the --st-* theme tokens in every theme', () => {
    expect(tokenBlocks).toHaveLength(3)
    for (const block of tokenBlocks) {
      expect(block.selector).toContain('.skillsTools-proj-pop')
      expect(block.body).toContain('--st-tray:')
      expect(block.body).toContain('--st-tile-teal-fg:')
    }
  })

  it('sits above the page and under the modal veil', () => {
    expect(rule('.skillsTools-proj-pop {\n  position: absolute')).toContain('z-index: calc(var(--z-veil) - 1)')
  })
})
