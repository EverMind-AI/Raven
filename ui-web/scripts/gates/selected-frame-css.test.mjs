/* Selection frames use the one focus token, composite pills distinguish
 * their clear action, and the active listbox option remains visible in forced colors.
 *
 * happy-dom applies no stylesheet, so these paint and cascade contracts live in
 * the sheets themselves. The broad retired-token check keeps later selected
 * states from drifting back to --warm after this migration.
 */

import { readFileSync, readdirSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

import { decls, rules } from './css.mjs'

const source = (path) => {
  try {
    return readFileSync(new URL(`../../src/${path}`, import.meta.url), 'utf8')
  } catch {
    return undefined
  }
}

const PAGE = source('styles/page.css')
const KNOWLEDGE = source('features/knowledge/styles.css')
const SETTINGS = source('features/settings/styles.css')
const SKILLS_TOOLS = source('features/skillsTools/styles.css')
const TRAJECTORY = source('features/trajectory/styles.css')
const TRANSCRIPT = source('features/transcript/styles.css')
const COMPOSER = source('features/composer/styles.css')

const FRAME_CASES = [
  {
    name: 'the current permission badge',
    sheet: PAGE,
    selector: '#permPop .prow[aria-checked="true"] .chrome-perm-badge',
    property: 'box-shadow',
    expected: 'inset 0 0 0 1px color-mix(in oklab, var(--focus-warm) 45%, transparent)',
  },
  {
    name: 'the selected hub tab underline',
    sheet: PAGE,
    selector: '.hub-head-tab[aria-selected="true"]::after',
    property: 'background',
    expected: 'var(--focus-warm)',
  },
  {
    name: 'the current progress step',
    sheet: PAGE,
    selector: '.pstep.cur .ic',
    property: 'border-color',
    expected: 'var(--focus-warm)',
  },
  {
    name: 'the current progress step dot',
    sheet: PAGE,
    selector: '.pstep.cur .ic::after',
    property: 'background',
    expected: 'var(--focus-warm)',
  },
  {
    name: 'a picked board node',
    sheet: PAGE,
    selector: '.pbnode[data-picked]',
    property: 'outline',
    expected: '2px solid var(--focus-warm)',
  },
  {
    name: 'a picked board node ring',
    sheet: PAGE,
    selector: '.pbnode[data-picked]',
    property: 'outline-offset',
    expected: '-2px',
  },
  {
    name: 'the selected knowledge chunk',
    sheet: KNOWLEDGE,
    selector: '.knowledge-chunk.knowledge-cur',
    property: 'border-color',
    expected: 'var(--focus-warm)',
  },
  {
    name: 'the selected trajectory tab',
    sheet: TRAJECTORY,
    selector: '.trajectory-tab-on, .trajectory-tab-on:hover',
    property: 'border-bottom-color',
    expected: 'var(--focus-warm)',
  },
  {
    name: 'the current transcript mark',
    sheet: TRANSCRIPT,
    selector: '.transcript-navmark[aria-current="true"] > i',
    property: 'background',
    expected: 'var(--focus-warm)',
  },
  {
    name: 'the current settings tag',
    sheet: SETTINGS,
    selector: '.settings-ftag.settings-cur',
    property: 'border-color',
    expected: 'color-mix(in srgb, var(--focus-warm) 40%, transparent)',
  },
  {
    name: 'a chosen composer step',
    sheet: COMPOSER,
    selector: '.cp-ask .cp-step.cp-on',
    property: 'border-color',
    expected: 'var(--focus-warm)',
  },
  {
    name: 'a chosen composer option',
    sheet: COMPOSER,
    selector: '.cp-ask .opt.cp-on',
    property: 'box-shadow',
    expected: 'inset 0 0 0 1px var(--focus-warm)',
  },
  {
    name: 'a chosen composer checkbox',
    sheet: COMPOSER,
    selector: '.cp-ask .opt.cp-on .cp-box',
    property: 'border-color',
    expected: 'var(--focus-warm)',
  },
]

const STATE_FRAME =
  /aria-selected=["']true|aria-current=["']true|aria-pressed=["']true|aria-checked=["']true|data-picked|(^|[\s.])cp-on([\s.:[,\]$]|$)|knowledge-cur|settings-cur|trajectory-tab-on|(^|[\s.])cur([\s.:[,\]$]|$)/
const FRAME_DECL = /^(?:border(?:-[a-z-]+)?|outline(?:-[a-z-]+)?|box-shadow):/

const allSheets = () => {
  const featureSheets = readdirSync(new URL('../../src/features', import.meta.url), { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .map((entry) => [`features/${entry.name}/styles.css`, source(`features/${entry.name}/styles.css`)])
    .filter(([, text]) => text !== undefined)
  return [['styles/page.css', PAGE], ...featureSheets]
}

describe('selected frames', () => {
  for (const frame of FRAME_CASES) {
    it(`${frame.name} uses the focus token`, () => {
      expect(decls(frame.selector, frame.sheet)?.get(frame.property)).toBe(frame.expected)
    })
  }

  it('keeps future selected frames off the retired warm token', () => {
    const offenders = []
    for (const [path, sheet] of allSheets()) {
      for (const [selector, body] of rules(null, sheet)) {
        if (!STATE_FRAME.test(selector)) continue
        for (const declaration of body.split(';').map((part) => part.trim())) {
          if (FRAME_DECL.test(declaration) && declaration.includes('var(--warm)')) {
            offenders.push(`${path}: ${selector} { ${declaration} }`)
          }
        }
      }
    }
    expect(offenders, offenders.join('\n')).toEqual([])
  })
})

describe('composite focus frames', () => {
  for (const pill of [
    { name: 'settings model', sheet: SETTINGS, selector: '.settings-mpill', picker: '.settings-pm', clear: '.settings-px' },
    {
      name: 'skills and tools model',
      sheet: SKILLS_TOOLS,
      selector: '.skillsTools-mpill',
      picker: '.skillsTools-mpill-btn',
      clear: '.skillsTools-mpill-x',
    },
  ]) {
    it(`draws the ${pill.name} picker focus on the pill edge`, () => {
      expect(decls(`${pill.selector} ${pill.picker}:focus-visible`, pill.sheet)?.get('outline')).toBe('none')
      const owner = decls(`${pill.selector}:has(:focus-visible)`, pill.sheet)
      expect(owner?.get('outline')).toBe('2px solid var(--focus-warm)')
      expect(owner?.get('outline-offset')).toBe('-1px')
      expect(owner?.get('border-color')).toBe('transparent')
    })

    it(`draws a distinct inset focus outline on the ${pill.name} clear action`, () => {
      expect(decls(`${pill.selector} :focus-visible`, pill.sheet)?.get('outline')).toBeUndefined()
      const clear = decls(`${pill.selector} ${pill.clear}:focus-visible`, pill.sheet)
      expect(clear?.get('outline')).toBe('2px solid var(--focus-warm)')
      expect(clear?.get('outline-offset')).toBe('-4px')
    })
  }

  it('draws the active listbox option with an outline that survives forced colors', () => {
    const active = decls('.select-opt[data-active="true"]')
    expect(active?.get('outline')).toBe('2px solid var(--focus-warm)')
    expect(active?.get('outline-offset')).toBe('-2px')
    expect(active?.get('box-shadow')).toBeUndefined()
  })
})
