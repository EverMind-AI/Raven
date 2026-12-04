// @vitest-environment happy-dom
/* What the context panel says about the window.
 *
 * The panel is the ring's other half: the same numbers, said as an analysis.
 * So the first thing it has to get right is not to disagree with the ring --
 * the headline is the ring's own number, and the parts under it are what the
 * loop measured on the request it sent.
 */
import { act, cleanup, fireEvent, render } from '@testing-library/react'
// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
import { afterEach, describe, expect, it } from 'vitest'

import { resetTranslator, setCode, t } from '../i18n/t'
import * as ctx from '../state/ctxWindow'
import { CtxChip } from './CtxChip'
import { CtxPopover } from './CtxPopover'

const mount = (): void => {
  render(
    <>
      <CtxChip />
      <CtxPopover />
    </>,
    { container: document.body.appendChild(document.createElement('div')) },
  )
}

const panel = (): HTMLElement => document.getElementById('ctxPop') as HTMLElement
const chip = (): HTMLButtonElement => document.getElementById('ctxChip') as HTMLButtonElement
const text = (sel: string): string => panel().querySelector(sel)?.textContent ?? ''

afterEach(() => {
  cleanup()
  ctx._resetForTests()
  resetTranslator()
  setCode('en')
  document.body.innerHTML = ''
})

describe('the context panel', () => {
  it('opens when the ring is clicked, and closes when it is clicked again', () => {
    mount()
    act(() => { ctx.set(100_000, 200_000) })
    expect(panel().dataset.open).toBe('false')
    act(() => { chip().click() })
    expect(panel().dataset.open).toBe('true')
    expect(chip().getAttribute('aria-expanded')).toBe('true')
    act(() => { chip().click() })
    expect(panel().dataset.open).toBe('false')
  })

  it('closes when a click lands outside it', () => {
    mount()
    act(() => { ctx.set(100_000, 200_000) })
    act(() => { chip().click() })
    expect(panel().dataset.open).toBe('true')
    act(() => { fireEvent.pointerDown(document.body) })
    expect(panel().dataset.open).toBe('false')
  })

  it('says how full the window is, in the ring\'s own numbers', () => {
    mount()
    act(() => { ctx.set(175_600, 200_000) })
    expect(text('.chrome-ctx-used')).toBe('175.6K')
    expect(text('.chrome-ctx-of')).toBe('of 200K tokens')
    expect(text('.chrome-ctx-pct')).toBe('88%')
    expect(text('.chrome-ctx-left')).toBe('24.4K left')
  })

  /* The store clamps: a turn that reports more than the window fills the ring
     and the card with the same sentence, rather than one saying 100% and the
     other saying 200%. */
  it('cannot say more than full, however much the turn reports', () => {
    mount()
    act(() => { ctx.set(400_000, 200_000) })
    expect(text('.chrome-ctx-pct')).toBe('100%')
    expect(text('.chrome-ctx-left')).toBe('0 left')
    expect(chip().dataset.tip).toBe('Context 400k/200k 100%')
  })

  it('lists the parts the turn divided, the tool parts under the Tools total', () => {
    mount()
    act(() => {
      ctx.set(175_600, 200_000, {
        system: 4_200,
        reasoning: 3_000,
        tools: 12_800,
        tool_calls: 40_900,
        conversation: 108_600,
        files: 0,
        memory: 2_100,
        skills: 3_300,
      })
    })
    const rows = Array.from(panel().querySelectorAll('.chrome-ctx-row'))
    expect(rows.map((r) => r.querySelector('.chrome-ctx-name')?.textContent)).toEqual([
      'System prompt',
      'Tools',
      'Tool prompt',
      'Tool calls',
      'Reasoning',
      'Messages',
      'Files',
      'Memory',
      'Skills',
    ])
    /* The parent is the two children's sum (12.8K + 40.9K), not a third
       measurement: the rows still add up to the window. */
    expect(rows.map((r) => r.querySelector('.chrome-ctx-num')?.textContent)).toEqual([
      '4.2K',
      '53.7K',
      '12.8K',
      '40.9K',
      '3K',
      '108.6K',
      '0',
      '2.1K',
      '3.3K',
    ])
    /* Seven top-level rows, the two tool rows indented under the second. */
    expect(panel().querySelectorAll('.chrome-ctx-row-group')).toHaveLength(1)
    expect(rows[1]!.classList.contains('chrome-ctx-row-group')).toBe(true)
    expect(panel().querySelectorAll('.chrome-ctx-row-sub')).toHaveLength(2)
    expect(rows.slice(2, 4).every((r) => r.classList.contains('chrome-ctx-row-sub'))).toBe(true)
    /* One colour for the whole group: the parent and its two children all
       wear the tools swatch, and no child is given a hue of its own. */
    const dots = Array.from(panel().querySelectorAll('.chrome-ctx-dot'))
    const toolsDots = dots.filter((d) => d.getAttribute('data-swatch') === 'tools')
    expect(toolsDots).toHaveLength(3)
    expect(toolsDots.some((d) => d.getAttribute('data-group') !== null)).toBe(false)
    expect(rows[1]!.querySelector('.chrome-ctx-dot')?.getAttribute('data-part')).toBe(null)
    expect(rows[2]!.querySelector('.chrome-ctx-dot')?.getAttribute('data-part')).toBe('tools')
    /* The reasoning is a top-level row with a swatch of its own, below the
       whole group and above the talk. */
    expect(rows[4]!.querySelector('.chrome-ctx-dot')?.getAttribute('data-swatch')).toBe('reasoning')
    /* The rows are the loop's local estimate, not the headline's provider
       count: the card has to say so where the rows are. */
    expect(text('.chrome-ctx-note')).toBe(t('gui.ctx.estimate'))
  })

  it('renders a breakdown stored before the split with Tools equal to the tool prompt', () => {
    mount()
    act(() => {
      ctx.set(100_000, 200_000, {
        system: 10_000,
        tools: 30_000,
        conversation: 40_000,
        files: 4_000,
        memory: 10_000,
        skills: 6_000,
      })
    })
    const rows = Array.from(panel().querySelectorAll('.chrome-ctx-row'))
    expect(rows.map((r) => r.querySelector('.chrome-ctx-name')?.textContent)).toEqual([
      'System prompt',
      'Tools',
      'Tool prompt',
      'Tool calls',
      'Reasoning',
      'Messages',
      'Files',
      'Memory',
      'Skills',
    ])
    /* Neither the traffic row nor the reasoning was in the record, so the
       parent is the tool prompt alone and those rows read zero. */
    expect(rows.map((r) => r.querySelector('.chrome-ctx-num')?.textContent)).toEqual([
      '10K',
      '30K',
      '30K',
      '0',
      '0',
      '40K',
      '4K',
      '10K',
      '6K',
    ])
  })

  it('names the Tools parent and the tool prompt in both languages', () => {
    const names = (): string[] =>
      Array.from(panel().querySelectorAll('.chrome-ctx-name')).map((n) => n.textContent ?? '')
    const set = (): void => {
      act(() => { ctx.set(100_000, 200_000, { system: 10_000, tools: 30_000, conversation: 40_000 }) })
    }
    const en = {
      parent: t('gui.ctx.part.tools'),
      prompt: t('gui.ctx.part.tool_prompt'),
      reasoning: t('gui.ctx.part.reasoning'),
    }
    mount()
    set()
    expect(names()[4]).toBe(en.reasoning)
    expect(names()[1]).toBe(en.parent)
    expect(names()[2]).toBe(en.prompt)
    cleanup()
    setCode('zh')
    mount()
    set()
    expect(names()[4]).toBe(t('gui.ctx.part.reasoning'))
    expect(names()[1]).toBe(t('gui.ctx.part.tools'))
    expect(names()[2]).toBe(t('gui.ctx.part.tool_prompt'))
    expect(names()[4]).not.toBe(en.reasoning)
    expect(names()[1]).not.toBe(en.parent)
    expect(names()[2]).not.toBe(en.prompt)
  })

  it('says the rows are an estimate in the page\'s language', () => {
    const en = t('gui.ctx.estimate')
    setCode('zh')
    mount()
    act(() => {
      ctx.set(100_000, 200_000, {
        system: 10_000,
        tools: 10_000,
        conversation: 10_000,
        files: 10_000,
        memory: 10_000,
        skills: 10_000,
      })
    })
    expect(text('.chrome-ctx-note')).toBe(t('gui.ctx.estimate'))
    expect(text('.chrome-ctx-note')).not.toBe(en)
  })

  it('says so when no turn has divided the window', () => {
    mount()
    act(() => { ctx.set(100_000, 200_000) })
    expect(panel().querySelector('.chrome-ctx-none')?.textContent).toBeTruthy()
    expect(panel().querySelector('.chrome-ctx-rows')).toBe(null)
    /* Nothing divided, so there is no estimate to qualify. */
    expect(panel().querySelector('.chrome-ctx-note')).toBe(null)
  })

  it('draws the fill as cells, coloured by the part they belong to', () => {
    mount()
    act(() => {
      ctx.set(200_000, 200_000, {
        system: 50_000,
        tools: 50_000,
        conversation: 60_000,
        files: 0,
        memory: 25_000,
        skills: 15_000,
      })
    })
    const cells = Array.from(panel().querySelectorAll('.chrome-ctx-cell'))
    expect(cells).toHaveLength(112)
    expect(cells.filter((c) => c.getAttribute('data-part') === 'system')).toHaveLength(28)
    expect(cells.filter((c) => c.getAttribute('data-part') === 'tools')).toHaveLength(28)
    expect(cells.filter((c) => c.getAttribute('data-part') === 'conversation')).toHaveLength(34)
    expect(cells.filter((c) => c.getAttribute('data-part') === 'memory')).toHaveLength(14)
    expect(cells.filter((c) => c.getAttribute('data-part') === 'skills')).toHaveLength(8)
    expect(cells.filter((c) => c.getAttribute('data-swatch') === 'tools')).toHaveLength(28)
  })

  it('paints the traffic cells by their own counts in the one Tools colour', () => {
    mount()
    act(() => {
      ctx.set(200_000, 200_000, {
        tools: 12_500,
        tool_calls: 37_500,
        conversation: 150_000,
      })
    })
    const cells = Array.from(panel().querySelectorAll('.chrome-ctx-cell'))
    /* The schemas and the traffic keep their own cell counts (7 and 21): the
       proportions are still the tokens', only the colour is the group's. */
    expect(cells.filter((c) => c.getAttribute('data-part') === 'tools')).toHaveLength(7)
    expect(cells.filter((c) => c.getAttribute('data-part') === 'tool_calls')).toHaveLength(21)
    expect(cells.filter((c) => c.getAttribute('data-swatch') === 'tools')).toHaveLength(28)
    expect(cells.every((c) => c.getAttribute('data-swatch') !== 'tool_calls')).toBe(true)
  })

  /* The reasoning row is the one right before the talk: a thought sits between
     the tools that used it and the messages it answered. */
  it('lists the reasoning before the messages', () => {
    mount()
    act(() => {
      ctx.set(175_600, 200_000, {
        system: 4_200,
        reasoning: 3_000,
        tools: 12_800,
        tool_calls: 40_900,
        conversation: 108_600,
      })
    })
    const names = Array.from(panel().querySelectorAll('.chrome-ctx-name')).map((n) => n.textContent ?? '')
    const reasoning = names.indexOf(t('gui.ctx.part.reasoning'))
    expect(reasoning).toBeGreaterThan(names.indexOf(t('gui.ctx.part.tool_calls')))
    expect(reasoning).toBeLessThan(names.indexOf(t('gui.ctx.part.conversation')))
  })

  /* The parent is marked by the indent of its children, not by its type. The
     stylesheet is read in, so the weight under test is the one the page
     ships. */
  it('gives the Tools parent an ordinary row\'s weight', () => {
    mount()
    act(() => {
      ctx.set(175_600, 200_000, { system: 4_200, tools: 12_800, tool_calls: 40_900, conversation: 108_600 })
    })
    const sheet = document.createElement('style')
    sheet.textContent = readFileSync('src/styles/page.css', 'utf8') as string
    document.head.append(sheet)
    try {
      const rows = Array.from(panel().querySelectorAll('.chrome-ctx-row'))
      const parent = rows.find((r) => r.classList.contains('chrome-ctx-row-group')) as Element
      expect(parent).toBeTruthy()
      /* No bold, read off the page's own rules rather than a copy of them. */
      expect(getComputedStyle(parent).fontWeight).not.toBe('600')
      expect(sheet.textContent).not.toMatch(/\.chrome-ctx-row-group[^}]*font-weight:\s*(600|bold)/)
    } finally {
      sheet.remove()
    }
  })

  /* The swatch is a flat colour, not the tri-colour gradient: the stylesheet
     is read in rather than copied, so the rule under test is the one the page
     actually ships. */
  it('gives the Tools group one flat swatch in the stylesheet', () => {
    mount()
    act(() => {
      ctx.set(175_600, 200_000, { system: 4_200, tools: 12_800, tool_calls: 40_900 })
    })
    const sheet = document.createElement('style')
    sheet.textContent = readFileSync('src/styles/page.css', 'utf8') as string
    document.head.append(sheet)
    try {
      const dots = Array.from(panel().querySelectorAll('.chrome-ctx-dot'))
        .filter((d) => d.getAttribute('data-swatch') === 'tools')
      expect(dots).toHaveLength(3)
      expect(new Set(dots.map((d) => getComputedStyle(d).backgroundColor)).size).toBe(1)
      expect(getComputedStyle(dots[0] as Element).backgroundImage).not.toMatch(/gradient/)
    } finally {
      sheet.remove()
    }
  })

  /* The catalogue's zh words, read rather than copied: the source stays English,
     and the en strings taken first make the case show the zh column was read. */
  it('answers in the language the page is in', () => {
    const en = { title: t('gui.ctx.title'), left: t('gui.ctx.left', { n: '100K' }) }
    setCode('zh')
    mount()
    act(() => { ctx.set(100_000, 200_000) })
    expect(text('.chrome-ctx-title')).toBe(t('gui.ctx.title'))
    expect(text('.chrome-ctx-title')).not.toBe(en.title)
    expect(text('.chrome-ctx-left')).toBe(t('gui.ctx.left', { n: '100K' }))
    expect(text('.chrome-ctx-left')).not.toBe(en.left)
  })
})
