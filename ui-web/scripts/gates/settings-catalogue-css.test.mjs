/* The provider catalogue's two columns, read straight off the settings sheet.
 *
 * The catalogue is a grid whose row is meant to be one screenful, with the
 * vendor list and the detail pane each scrolling inside it. It was sized with a
 * max-height, which a grid's fr row does not resolve against, so the row grew
 * to the list's two thousand pixels and the container clipped it: the list could
 * not scroll past the first screen of vendors and the "pick one" placeholder,
 * centred in a column that tall, sat below the fold. jsdom does no layout, so
 * the component tests could not see any of it; the sheet is where it is pinned.
 */

import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

import { decls, rules } from './css.mjs'

const settingsCss = readFileSync(new URL('../../src/features/settings/styles.css', import.meta.url), 'utf8')

describe('the provider catalogue grid', () => {
  it('bounds its row track with a definite height, which is what lets its columns scroll', () => {
    const tp = decls('.settings-tp', settingsCss)
    expect(tp).toBeTruthy()
    expect(tp.get('height')).toBe('100%')
    expect(decls('.settings-panel[data-section="provider"]', settingsCss).get('height')).toBe('100%')
    expect(tp.get('grid-template-rows')).toMatch(/minmax\(0,\s*1fr\)/)
    expect(tp.get('max-height')).toBeUndefined()
  })

  /* Below 900px the panes stack, and a pure 35% row is eaten by the side's
     own padding and search row on a short viewport, leaving the vendor list
     a couple of pixels tall. The stacked row needs a usable floor. */
  it('keeps the stacked picker row usable on short viewports', () => {
    const rows = rules(/\.settings-tp$/, settingsCss).map(([, body]) => body)
    expect(rows.some(body => /grid-template-rows:minmax\(110px,\s*35%\)/.test(body))).toBe(true)
  })

  it('lets each column scroll on its own inside that row', () => {
    expect(decls('.settings-tp-list', settingsCss).get('overflow-y')).toBe('auto')
    expect(decls('.settings-tp-main', settingsCss).get('overflow-y')).toBe('auto')
  })
})
