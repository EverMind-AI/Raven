// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

/* The settings-list sheets paint their fields on --paper. In the dark theme
 * --line and --line-soft sit within 1.15:1 of that ground, so every field in
 * one has to take the --extAgents-edge token the sheet defines per theme; a
 * field left on the plain line token reads as no field at all there.
 */
const css = readFileSync(new URL('./styles.css', import.meta.url), 'utf8')

const rule = (selector: string): string => {
  const at = css.indexOf(selector)
  expect(at, selector).toBeGreaterThanOrEqual(0)
  return css.slice(at, css.indexOf('}', at) + 1)
}

describe('the settings-list field edges', () => {
  it('frames the good-at textarea with the theme edge token', () => {
    expect(rule('.extAgents-sheet-agent .extAgents-fld > textarea {')).toContain('border-color: var(--extAgents-edge)')
  })

  it('frames the key input with the theme edge token', () => {
    expect(rule(':where(.extAgents-sheet-list) .extAgents-fld .keyfield input {')).toContain(
      'border-color: var(--extAgents-edge)',
    )
  })

  it('defines the edge token for the dark theme', () => {
    expect(rule(':root[data-theme="dark"] .extAgents-sheet-list {')).toContain('--extAgents-edge:')
  })
})
