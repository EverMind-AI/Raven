// @vitest-environment happy-dom
/* The composer dock as the page root renders it.
 *
 * The shape is pinned by the region golden (src/test/regions.test.ts, which
 * renders page.html's body plus this root) and by both boot goldens, so nothing
 * here re-states it. What is here is what a golden of tags, ids, classes and
 * data-* cannot see: the roles and flags that are not data-*, the elements
 * handed over empty because another writer owns them, that the literals come
 * from the catalogue rather than from a copy in the JSX, the two contracts the
 * field carries -- an IME's Enter, the palette's Escape -- what keeps the bar
 * under the field to one row, and where the three popovers off the bar stand.
 */
// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
import { act } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as composer from '../features/composer/mount'
import * as store from '../features/composer/store'
import * as turn from '../features/composer/turn'
import { resetTranslator, setTranslator } from '../i18n/t'
import * as session from '../lib/session'
import * as confirmStore from '../state/confirm'
import * as ctx from '../state/ctxWindow'
import * as lang from '../state/lang'
import * as mentions from '../state/mentions'
import * as pageStore from '../state/page'
import * as perm from '../state/perm'
import * as plus from '../state/plus'
import { mediaOf } from '../state/session/runtime'
import { setSources } from '../state/sources'
import * as tier from '../state/tier'
import * as wd from '../state/workdir'
import { mountPageRoot } from '../test/pageRoot';

import type { ComposerSource } from '../features/composer/types'

/* React refuses act() outside a test runner it recognizes unless told. */
;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

/* Nothing: the page root renders the chat column, the band and the three
   elements the composer's install() reaches for beside it. */
const MARKUP = ''

let unmount = (): void => {}
let sent: string[] = []

function render(over: Partial<ComposerSource> = {}): void {
  act(() => { unmount() })
  sent = []
  setTranslator((key) => `t:${key}`)
  vi.spyOn(pageStore, 'show').mockImplementation(() => {})
  vi.spyOn(confirmStore, 'ask').mockImplementation((_t, _b, _l, fn) => fn())
  setSources({
    composer: {
      meter: () => '',
      slash: [],
      slashName: (id) => id,
      slashHelp: (id) => id,
      send: (text) => { sent.push(text) },
      stop: () => {},
      ...over,
    } satisfies ComposerSource,
  })
  document.body.innerHTML = MARKUP
  unmount = mountPageRoot()
}

const el = (id: string): HTMLElement => document.getElementById(id) as HTMLElement
/* The wrapper a chip shares with its popover, which is what hides the pair. */
const anchor = (id: string): HTMLElement => el(id).closest('.chrome-anch') as HTMLElement
const dock = (): HTMLElement => document.querySelector('.dock') as HTMLElement
const ta = (): HTMLTextAreaElement => el('ta') as HTMLTextAreaElement

const key = (init: KeyboardEventInit): void => {
  act(() => {
    ta().dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init }))
  })
}

/* The popovers keep their up-or-down and the chips their paint in a store
   rather than on the node (src/state/perm.ts, src/state/plus.ts,
   src/state/workdir.ts, src/state/tier.ts), so all of it outlives a case's
   markup and has to be put back by hand between them. */
beforeEach(() => {
  composer._resetForTests()
  store._resetForTests()
  turn._resetForTests()
  ctx._resetForTests()
  perm._resetForTests()
  tier._resetForTests()
  plus._resetForTests()
  wd._resetForTests()
})

afterEach(() => {
  act(() => { unmount() })
  unmount = () => {}
  composer._resetForTests()
  store._resetForTests()
  turn._resetForTests()
  ctx._resetForTests()
  perm._resetForTests()
  tier._resetForTests()
  plus._resetForTests()
  wd._resetForTests()
  session._resetForTests()
  resetTranslator()
  localStorage.clear()
  document.body.innerHTML = ''
})

describe('the dock', () => {
  it('keeps the starter prompts after the composer card', () => {
    render()
    expect(Array.from(dock().children).map((child) => child.id || child.className)).toEqual([
      'sheetRack',
      'dock-in',
      'chrome-quick-tasks',
    ])
  })

  /* The live row stays pinned above the input while the transcript scrolls:
     its host is inserted into the dock before the card, not into #stage. */
  it('pins the live row in the dock above the card, never inside the scroller', () => {
    render()
    act(() => { composer.goPaint() })
    const card = dock().querySelector(':scope > .dock-in') as HTMLElement
    const quick = dock().querySelector(':scope > .chrome-quick-tasks') as HTMLElement
    expect(quick).not.toBeNull()
    expect(Array.from(dock().children)).toEqual([el('sheetRack'), card, quick])

    act(() => { turn.dispatch({ type: 'stream', cancellable: true }) })
    act(() => { store.drawTurnLive() })
    const host = dock().querySelector(':scope > [data-cvl]') as HTMLElement
    expect(host).not.toBeNull()
    expect(host.nextElementSibling).toBe(card)
    expect(el('stage').querySelector('[data-cvl]')).toBeNull()
    expect(document.querySelector('.turnlive')).not.toBeNull()

    act(() => { store.drawTurnLive() })
    expect(dock().querySelector(':scope > [data-cvl]')).toBe(host)

    act(() => { store.setSubagentWork(1, []) })
    act(() => { turn.dispatch({ type: 'idle' }) })
    act(() => { store.drawTurnLive() })
    expect(dock().querySelector(':scope > [data-cvl]')).toBe(host)
    expect(document.querySelector('.turnlive')!.hasAttribute('data-waiting')).toBe(true)

    act(() => { store.setSubagentWork(0, []) })
    expect(dock().querySelector(':scope > [data-cvl]')).toBeNull()
    expect(document.querySelector('.turnlive')).toBeNull()
    expect(Array.from(dock().children)).toEqual([el('sheetRack'), card, quick])
  })

  it('appends each starter to the draft without sending, and focuses the editable field', () => {
    render()
    composer.install()
    const buttons = dock().querySelectorAll<HTMLButtonElement>('.chrome-quick-tasks button')
    expect(buttons).toHaveLength(4)
    for (const [i, button] of buttons.entries()) {
      const draft = ['', 'My draft', 'My draft\n', 'Second draft'][i]!
      ta().value = draft
      act(() => button.click())
      expect(ta().value).toBe(draft ? draft.trimEnd() + '\n' + button.title : button.title)
      expect(document.activeElement).toBe(ta())
      expect(ta().selectionStart).toBe(ta().value.length)
      expect((el('go') as HTMLButtonElement).disabled).toBe(false)
    }
    expect(sent).toEqual([])
  })

  it('leaves the draft alone when the field is disabled, read-only or showing an imported session', () => {
    render()
    composer.install()
    const button = dock().querySelector<HTMLButtonElement>('.chrome-quick-tasks button')!
    const input = vi.fn()
    ta().addEventListener('input', input)
    const cases: Array<[string, () => void, () => void]> = [
      ['disabled', () => { ta().disabled = true }, () => { ta().disabled = false }],
      ['read-only', () => { ta().readOnly = true }, () => { ta().readOnly = false }],
      ['imported', () => { session.setCurrent('imported:' + 'a'.repeat(32)) }, () => { session.setCurrent(null) }],
    ]
    for (const [label, arm, disarm] of cases) {
      ta().value = 'Keep this draft'
      arm()
      act(() => button.click())
      expect(ta().value, label).toBe('Keep this draft')
      expect(input, label).not.toHaveBeenCalled()
      expect(document.activeElement, label).not.toBe(ta())
      disarm()
    }
  })

  it('renders every id the chrome, the islands and the writers reach for, once each', () => {
    render()
    for (const id of [
      'sheetRack', 'queued', 'ta',
      'plusBtn', 'atBtn', 'permChip', 'permName', 'envChip', 'envName', 'meter', 'ctxChip',
      'modelChip', 'modelName', 'go',
      'slashPop', 'slashList', 'plusPop', 'wdPop', 'permPop', 'wdTag',
    ]) {
      expect(document.querySelectorAll(`#${id}`), id).toHaveLength(1)
    }
  })

  /* What the goldens drop: they record tag, id, class and data-*, so a deleted
     role, a deleted flag or a blanked literal all pass them. */
  it('keeps the roles, the flags and the served states that are not data-*', () => {
    render()
    expect(el('slashPop').getAttribute('role')).toBe('listbox')
    expect(el('permPop').getAttribute('role')).toBe('dialog')
    expect(el('plusPop').getAttribute('role')).toBe('dialog')
    expect(el('wdPop').getAttribute('role')).toBe('dialog')
    expect(el('wdPop').dataset.view).toBe('menu')
    expect(el('plusBtn').getAttribute('aria-haspopup')).toBe('true')
    expect(el('atBtn').getAttribute('aria-haspopup')).toBe('true')
    expect(el('permChip').getAttribute('aria-haspopup')).toBe('true')
    expect(el('permChip').getAttribute('aria-expanded')).toBe('false')
    expect(el('modelChip').getAttribute('aria-haspopup')).toBe('true')
    expect(el('composerGrip').getAttribute('role')).toBe('separator')
    expect(el('composerGrip').getAttribute('aria-orientation')).toBe('horizontal')
    expect(ta().getAttribute('rows')).toBe('1')
    expect(ta().placeholder).not.toBe('')
    /* Four things the page is served hidden or disabled: the "+" waits for the
       composer's first repaint to say what it can offer, and the title tag for
       a conversation. The page is served on a draft. */
    expect(el('envChip').hidden).toBe(true)
    expect(anchor('plusBtn').hidden).toBe(true)
    expect(el('wdTag').hidden).toBe(true)
    expect(el('ctxChip').hidden).toBe(true)
    expect((el('go') as HTMLButtonElement).disabled).toBe(true)
  })

  /* The warning class and the order it lands in. It was a classList.toggle, so
     `risk` came after `chip` and the pair reads `class="chip risk"` everywhere a
     golden or a stylesheet records it; <PermChip/> renders the whole attribute
     now, and this is what says the string did not change with the writer. */
  it('paints the permission chip in the warning colour, after its own class', () => {
    render()
    expect(el('permChip').className).toBe('chip')
    perm.setFromConfig('full')
    expect(el('permChip').className).toBe('chip risk')
    expect(el('permChip').getAttribute('aria-label')).toBe('t:gui.perm.title: t:gui.perm.full')
  })

  /* The bar shows the permission as its glyph alone, so the mode's name has to
     reach a sighted reader some other way than the label it hides: the hover
     pill says it. Served with none, like the ring, so the boot golden holds. */
  it('names the permission mode in its hover pill once a mode is drawn', () => {
    render()
    expect(el('permChip').dataset.tip).toBe(undefined)
    perm.setFromConfig('full')
    expect(el('permChip').dataset.tip).toBe('t:gui.perm.full')
  })

  /* The pill stands just above the chip, which is where an open popover ends:
     it would sit on the list's last line. Each chip in the segment drops its
     label while its popover is up, and the pill (state/tooltip.ts) goes down
     with the attribute it watches. The accessible name stays. */
  it('drops the hover pill of a segment chip while its popover is up', () => {
    render()
    perm.setFromConfig('full')
    ctx.set(68_000, 100_000)
    act(() => { el('permChip').click() })
    expect(el('permChip').dataset.tip).toBe(undefined)
    expect(el('permChip').getAttribute('aria-label')).toBe('t:gui.perm.title: t:gui.perm.full')
    act(() => { el('permChip').click() })
    expect(el('permChip').dataset.tip).toBe('t:gui.perm.full')
    act(() => { el('ctxChip').click() })
    expect(el('ctxChip').dataset.tip).toBe(undefined)
    expect(el('ctxChip').getAttribute('aria-label')).toBe('t:gui.ctx.tip')
    act(() => { el('ctxChip').click() })
    expect(el('ctxChip').dataset.tip).toBe('t:gui.ctx.tip')
  })

  /* What runs the session -- the permission, the model, the context window --
     is one segment beside the send button, apart from the "+" and the "@",
     which are about the message being written. */
  it('groups the permission, the model and the context into one segment beside send', () => {
    render()
    const kids = (n: Element): string[] => Array.from(n.children).map((c) =>
      c.id || (c.firstElementChild as Element | null)?.id || c.className)
    const bar = document.querySelector('.dock-in > .under') as Element
    expect(kids(bar)).toEqual(['plusBtn', 'atBtn', 'envChip', 'meter', 'chrome-seg', 'go'])
    expect(kids(bar.querySelector(':scope > .chrome-seg') as Element)).toEqual(['permChip', 'modelChip', 'ctxChip'])
  })

  /* The "+" is the same two rows in a draft and in a conversation: a file or a
     deck template can go with any message. The composer's repaint is what tells
     it which of the two the page can honour. */
  it('offers the same two rows on a draft and in a conversation', () => {
    render({ upload: async () => ({ path: '/u/x', size: 1 }), templates: { list: async () => ({ templates: [], available: false }), pick: async () => ({ path: '/u/t', size: 1 }), pages: async () => ({ pages: [] }) } })
    act(() => { composer.goPaint() })
    expect(anchor('plusBtn').hidden).toBe(false)
    act(() => { el('plusBtn').click() })
    expect(el('plusPop').dataset.open).toBe('true')
    expect(el('plusBtn').getAttribute('aria-expanded')).toBe('true')
    expect([...el('plusPop').querySelectorAll('.prow .nm')].map((n) => n.textContent))
      .toEqual(['t:gui.plus.upload', 't:gui.plus.template'])
    act(() => { el('plusBtn').click() })
    expect(el('plusPop').dataset.open).toBe('false')

    session.setCurrent('s1')
    act(() => { composer.goPaint() })
    expect(anchor('plusBtn').hidden).toBe(false)
    act(() => { el('plusBtn').click() })
    expect([...el('plusPop').querySelectorAll('.prow .nm')].map((n) => n.textContent))
      .toEqual(['t:gui.plus.upload', 't:gui.plus.template'])
  })

  it('hides the "+" where neither row can be honoured, and offers only the row that can', () => {
    render()
    act(() => { composer.goPaint() })
    expect(anchor('plusBtn').hidden).toBe(true)
    expect(el('plusPop').dataset.open).toBe('false')
    render({ templates: { list: async () => ({ templates: [], available: false }), pick: async () => ({ path: '/u/t', size: 1 }), pages: async () => ({ pages: [] }) } })
    act(() => { composer.goPaint() })
    expect(anchor('plusBtn').hidden).toBe(false)
    act(() => { el('plusBtn').click() })
    expect([...el('plusPop').querySelectorAll('.prow .nm')].map((n) => n.textContent)).toEqual(['t:gui.plus.template'])
  })

  /* The folder is a draft's to choose, from the "@" menu's row; the popover it
     is chosen from hangs off that button. A conversation cannot change its
     folder, so the row is not offered and the tag beside the title says which
     folder it is. */
  it('chooses the folder from the at menu on a draft, and says it beside the title in a conversation', () => {
    render()
    act(() => { wd.draw() })
    expect(el('wdTag').hidden).toBe(true)
    act(() => { wd.pick('/w/thesis') })
    act(() => { el('atBtn').click() })
    act(() => {
      ;[...el('atPop').querySelectorAll<HTMLElement>('.prow')]
        .find((row) => row.textContent?.includes('t:gui.at.folder'))!
        .click()
    })
    expect(el('wdPop').dataset.open).toBe('true')
    /* Under the same anchor as the button that raised it, which is what the
       stylesheet hangs it off. */
    expect(el('wdPop').closest('.chrome-anch')).toBe(anchor('atBtn'))

    setSources({
      rail: {
        snapshot: () => ({ rows: [{ id: 's1', title: 's1', workdir: '/w/thesis', persisted: true }], cur: 's1', busy: false }),
        replace: () => {},
        open: () => {},
      },
    })
    session.setCurrent('s1')
    act(() => { wd.draw() })
    expect(el('wdTag').hidden).toBe(false)
    expect(el('wdTag').textContent).toBe('thesis')
    expect(el('wdTag').dataset.tip).toBe('/w/thesis')
  })

  it('keeps the folder path as a description on a recent folder row', () => {
    setSources({
      rail: {
        snapshot: () => ({ rows: [{ id: 's1', title: 's1', workdir: '/w/thesis', persisted: true }], cur: null, busy: false }),
        replace: () => {},
        open: () => {},
      },
    })
    render()
    act(() => { wd.open() })
    const recent = [...el('wdPop').querySelectorAll<HTMLButtonElement>('.prow')]
      .find((row) => row.querySelector('.nm')?.textContent === 'thesis')!
    expect(recent.dataset.tip).toBe('/w/thesis')
    expect(recent.getAttribute('aria-description')).toBe('/w/thesis')
  })

  /* The context ring is served with neither attribute, which is why the store
     carries them as nullable: a data-tip at boot would move what the region
     goldens record. */
  it('draws the ring only once a window is known', () => {
    render()
    expect(el('ctxChip').dataset.tip).toBe(undefined)
    expect(el('ctxChip').getAttribute('aria-label')).toBe(null)
    expect(el('ctxChip').querySelector('.fg')!.getAttribute('stroke-dashoffset')).toBe(null)
    expect(el('ctxChip').querySelector('.chrome-ctx-num')).toBe(null)
    ctx.set(100_000, 200_000)
    expect(el('ctxChip').hidden).toBe(false)
    expect(el('ctxChip').dataset.tip).toBe('t:gui.ctx.tip')
    expect(el('ctxChip').getAttribute('aria-label')).toBe('t:gui.ctx.tip')
    expect(Number(el('ctxChip').querySelector('.fg')!.getAttribute('stroke-dashoffset'))).toBeCloseTo(47.75 / 2, 5)
  })

  /* A ring alone read as a loading spinner, so the chip says its fill as a
     number beside it -- the store's own rounding, the one the popover shows. */
  it('says the fill as a number beside the ring', () => {
    render()
    ctx.set(68_000, 100_000)
    expect(el('ctxChip').querySelector('.chrome-ctx-num')?.textContent).toBe('68%')
    ctx.set(250_000, 100_000)
    expect(el('ctxChip').querySelector('.chrome-ctx-num')?.textContent).toBe('100%')
  })

  /* Empty as served. The sheet rack, the composer's own three roots and the two
     popover stores are what fill them -- shared ground for the first three,
     since React owning those would tear down what the other side put there, and
     page.css reads `.dock .sheets:has(> *)` off the rack, so an empty rack has
     to have no children at all. The two lists and the tier heading are filled
     from a store instead, which is why each has to render nothing rather than
     an empty string until there is something to say. */
  it('hands the rack, the queue, the palette and the two lists over empty', () => {
    render()
    for (const id of ['sheetRack', 'queued', 'slashList', 'plusPop', 'wdPop', 'permPop', 'meter']) {
      expect(el(id).childNodes, id).toHaveLength(0)
    }
    expect(document.querySelectorAll('#sheetRack > *')).toHaveLength(0)
    expect(el('go').childNodes).toHaveLength(0)
  })

  it('renders a literal in every element that carried one', () => {
    render()
    for (const sel of ['#permName', '#envName', '#modelName', '#slashPop .lab']) {
      expect(document.querySelector(sel)?.textContent, sel).not.toBe('')
    }
  })

  /* One click in the band is another module's: the send button belongs to the
     composer store. A React onClick beside it would not replace it -- it would
     run BESIDE the imperative handler, and both would fire on one press. React
     leaves an empty onclick on every element it takes a click of (the trap that
     makes clicks fire on iOS), so a bare .onclick is what says the element is
     still the other writer's, and that trap is what says the buttons are this
     tree's (src/chrome/PlusMenu.tsx, src/chrome/AtMenu.tsx,
     src/chrome/WorkdirChip.tsx, src/chrome/PermChip.tsx,
     src/chrome/ModelChip.tsx). The model chip's enabled tip wrapper takes a
     click of its own too (src/components/TipWrap.tsx), to stop a press that
     came through the disabled chip from reaching a row behind. */
  it('takes the chips, and leaves the send button to the module that owns it', () => {
    render()
    expect(el('go').onclick).toBe(null)
    const OWN = ['plusBtn', 'atBtn', 'permChip', 'ctxChip', 'modelChip']
    for (const id of OWN) expect(typeof el(id).onclick, id).toBe('function')
    const tipWrap = el('modelChip').parentElement
    expect(tipWrap?.matches('span.tip-wrap'), 'model chip tip wrapper').toBe(true)
    expect(typeof tipWrap?.onclick, 'tip-wrap').toBe('function')
    const wrappers = [...dock().querySelectorAll('span.tip-wrap')]
    expect(wrappers).toHaveLength(1)
    expect(wrappers[0]).toBe(tipWrap)
    for (const node of dock().querySelectorAll('*')) {
      if (OWN.includes(node.id) || node.matches('.chrome-quick-tasks > button') || node === tipWrap) continue
      expect((node as HTMLElement).onclick, node.id || node.className).toBe(null)
    }
    /* And the one the composer does bind, once it has: the id it reaches for is
       the one this renders. */
    composer.install()
    expect(el('go').onclick).not.toBe(null)
  })

  /* The tray is not in the markup: it exists only once something is staged, and
     the composer inserts it before .field. The boot goldens have it at that
     position, so the card's own children have to leave room for it there. */
  it('takes the attachment tray between the queue and the field', () => {
    render()
    composer.install()
    act(() => { composer.drawQueue() })
    const box = el('atts')
    expect(box.hidden).toBe(true)
    expect(Array.from(document.querySelector('.dock-in')!.children).map((c) => c.id || c.className)).toEqual([
      'composerGrip', 'queued', 'atts', 'field', 'under', 'slashPop',
    ])
  })
})

/* An IME sends its keystrokes as keydown too, so while a composition is open
   Enter belongs to the input method. The field stays uncontrolled with native
   listeners for exactly this: React's onKeyDown would see the same flags, but a
   component owning the value would write over the candidate mid-composition. */
describe('the field while an IME is composing', () => {
  it('leaves an Enter with isComposing to the input method', () => {
    render()
    composer.install()
    ta().value = 'a half-typed line'
    key({ key: 'Enter', isComposing: true })
    expect(sent).toEqual([])
    expect(ta().value).toBe('a half-typed line')
  })

  it('leaves an Enter spelled as keyCode 229 to it as well', () => {
    render()
    composer.install()
    ta().value = 'a half-typed line'
    key({ key: 'Enter', keyCode: 229 })
    expect(sent).toEqual([])
    expect(ta().value).toBe('a half-typed line')
  })

  it('still sends on a plain Enter', () => {
    render()
    composer.install()
    ta().value = 'a finished line'
    key({ key: 'Enter' })
    expect(sent).toEqual(['a finished line'])
    expect(ta().value).toBe('')
  })
})

/* The palette's Escape is stopped at the field, because the document owns
   Escape too and dismissing a menu must not fall through to "interrupt the
   running turn". */
describe('the field while the slash palette is open', () => {
  it('closes the palette on Escape and does not let it reach the document', () => {
    render({ slash: [{ id: 'gui.clear', fn: () => {} }] })
    composer.install()
    let reached = 0
    const sentinel = (): void => { reached += 1 }
    document.addEventListener('keydown', sentinel)
    try {
      ta().value = '/'
      act(() => { ta().dispatchEvent(new Event('input')) })
      expect(store.slashIsOpen()).toBe(true)
      key({ key: 'Escape' })
      expect(store.slashIsOpen()).toBe(false)
      expect(el('slashPop').dataset.open).toBe('false')
      expect(reached).toBe(0)
      /* Not stopped when the palette is shut: that Escape is the document's, and
         the terminal branch of its chain is what halts a running turn. */
      key({ key: 'Escape' })
      expect(reached).toBe(1)
    } finally {
      document.removeEventListener('keydown', sentinel)
    }
  })
})

/* Last in the file on purpose: applying a language is module state for
   everything after it. The claim is that every keyed word here is the
   catalogue's rather than the literal the markup was served with -- the
   stand-in translator answers `t:<key>`, so a served word on screen would be
   visible at once -- and that a pick and a remount both leave it that way. */
describe('the dock once a language is applied', () => {
  it('renders the keyed words from the catalogue, before and after a pick', () => {
    const KEYED = ['#slashPop .lab']
    const words = (): string[] => KEYED.map((sel) => document.querySelector(sel)?.textContent ?? '')
    const hint = (): string => ta().placeholder
    const asked = ['t:gui.session_commands']
    render()
    expect(words()).toEqual(asked)
    expect(hint()).toBe('t:gui.composer_ph')
    act(() => { lang.set('zh') })
    expect(words()).toEqual(asked)
    /* A remount over fresh markup: the band would render its own literals again
       if it did not read the catalogue itself. */
    render()
    expect(words()).toEqual(asked)
    expect(hint()).toBe('t:gui.composer_ph')
  })

  /* The three chips carry no key: each is owned by whoever fills it afterwards,
     so a flip must leave the served word alone here and let that owner replace
     it. Two of the three read their own store rather than the language, so the
     flip does not reach them either -- the boot's list and the language
     repaint's list are what call their draw. */
  it('leaves the three unkeyed chip labels to their writers', () => {
    render()
    const labels = (): string[] => ['#permName', '#envName', '#modelName']
      .map((sel) => document.querySelector(sel)?.textContent ?? '')
    const served = labels()
    act(() => { lang.set('en') })
    expect(labels()).toEqual(served)
    for (const sel of ['#permName', '#envName', '#modelName']) {
      for (const name of document.querySelector(sel)!.getAttributeNames()) {
        expect(name, sel).not.toMatch(/^data-i18n/)
      }
    }
  })
})

/* The bar under the field keeps to one row at every width the document allows.
 *
 * That is the stylesheet's to hold, not the markup's. A flex row that may wrap
 * picks its breaks from its items' whole widths before any of them shrinks, so
 * a second line is the only answer such a row has to a narrow column -- and the
 * send button, last in the row, is what lands on it. So the row never wraps,
 * and the items whose width is their text give instead: the folder, the mode,
 * the model and the meter.
 *
 * happy-dom lays nothing out, so these cases read what page.css cascades onto
 * the bar as rendered: the mechanism, not the geometry. Only a browser can show
 * the row itself.
 */
describe('the bar under the field', () => {
  let sheet: HTMLStyleElement | null = null

  function styled(): void {
    render()
    sheet = document.createElement('style')
    sheet.textContent = readFileSync('src/styles/page.css', 'utf8') as string
    document.head.append(sheet)
  }

  afterEach(() => {
    sheet?.remove()
    sheet = null
  })

  const style = (n: Element): CSSStyleDeclaration => getComputedStyle(n)
  const bar = (): Element => document.querySelector('.dock-in > .under') as Element
  const seg = (): HTMLElement => document.querySelector('.dock-in > .under > .chrome-seg') as HTMLElement

  /* Every box from a label up to the bar: each is as wide as the label until
     it is told it may be less. */
  function upTo(id: string): Element[] {
    const out: Element[] = []
    for (let n: Element | null = el(id); n && n !== bar(); n = n.parentElement) out.push(n)
    return out
  }

  it('never wraps', () => {
    styled()
    expect(style(bar()).flexWrap).not.toBe('wrap')
  })

  it('lets every box between a label and the bar give, and ends the label in an ellipsis', () => {
    styled()
    for (const id of ['modelName', 'meter']) {
      for (const n of upTo(id)) {
        const at = `${id} at ${n.id || n.className}`
        expect(style(n).minWidth, at).toMatch(/^0(px)?$/)
        expect(style(n).flexShrink, at).not.toBe('0')
      }
      const label = style(el(id))
      expect([label.overflow, label.textOverflow, label.whiteSpace], id).toEqual(['hidden', 'ellipsis', 'nowrap'])
    }
  })

  /* Shrinking in proportion to width takes the most pixels from the widest box,
     and a chip is mostly its icon and its padding: a short model name beside a
     long folder went to nothing, and its caret out of the chip. So each takes an
     equal share of what the fixed controls leave and never more than its own
     width -- a short name stays whole while a long one gives. */
  it('shares what the controls leave equally, each at most its own width', () => {
    styled()
    for (const n of [seg(), el('meter')]) {
      const at = n.id || n.className
      expect([style(n).flexGrow, style(n).maxWidth], at).toEqual(['1', 'max-content'])
      expect(style(n).flexBasis, at).toMatch(/^0(px|%)?$/)
    }
  })

  it('keeps the controls that are not text at their own size', () => {
    styled()
    for (const n of [el('plusBtn'), el('permChip'), el('ctxChip'), el('go')]) expect(style(n).flexShrink, n.id).toBe('0')
    for (const n of [anchor('permChip'), anchor('ctxChip')]) {
      expect(style(n).flexShrink, (n.firstElementChild as Element).id).toBe('0')
    }
    expect(style(anchor('plusBtn')).minWidth).not.toMatch(/^0/)
  })

  /* In the segment the permission is its glyph: the name is the hover pill's
     and the accessible name's, and stays in the tree for the store to write. */
  it('shows the permission as its glyph alone', () => {
    styled()
    expect(style(el('permName')).display).toBe('none')
  })

  /* A chip's hover and open ground fills its section of the segment and
     nothing else: flat where a hairline divides it from its neighbour,
     rounded only where it meets the segment's own rounded end. A pill of its
     own read as a box floating between two straight dividers. Read in the open
     state, which shares the hover rules and which happy-dom can set. */
  it('shapes each chip\'s ground to its section of the segment', () => {
    styled()
    perm.setFromConfig('full')
    ctx.set(68_000, 100_000)
    const corners = (id: string): [string, string, string, string] => {
      const c = style(el(id))
      return [c.borderTopLeftRadius, c.borderTopRightRadius, c.borderBottomRightRadius, c.borderBottomLeftRadius]
    }
    const ROUND = '999px'
    const FLAT = /^0(px)?$/
    for (const id of ['permChip', 'modelChip', 'ctxChip']) {
      el(id).setAttribute('aria-expanded', 'true')
      const [tl, tr, br, bl] = corners(id)
      const left = id === 'permChip'
      const right = id === 'ctxChip'
      expect([tl, bl].every((r) => (left ? r === ROUND : FLAT.test(r))), `${id} left ${tl} ${bl}`).toBe(true)
      expect([tr, br].every((r) => (right ? r === ROUND : FLAT.test(r))), `${id} right ${tr} ${br}`).toBe(true)
      el(id).setAttribute('aria-expanded', 'false')
    }
    /* No horizontal inset: a section's ground reaches the segment's edge. */
    expect([style(seg()).paddingLeft, style(seg()).paddingRight].every((p) => /^0(px)?$/.test(p))).toBe(true)
  })

  /* Before a window is known the ring is hidden, and the model is the last
     section: it takes the right-hand rounding. */
  it('rounds the model\'s right end while the ring is hidden', () => {
    styled()
    expect(el('ctxChip').hidden).toBe(true)
    const c = style(el('modelChip'))
    expect([c.borderTopRightRadius, c.borderBottomRightRadius]).toEqual(['999px', '999px'])
    expect(c.borderTopLeftRadius).toMatch(/^0(px)?$/)
  })

  /* Both popovers in the segment hang off the segment, not off their own
     chips: the permission chip sits near the card's right edge now, and a list
     hung off its left edge would run out of the card. */
  it('hangs the segment\'s popovers off the segment', () => {
    styled()
    expect(style(seg()).position).toBe('relative')
    for (const id of ['permChip', 'ctxChip']) expect(style(anchor(id)).position, id).toBe('static')
  })
})

/* A queued message is one line of the card, cut short with an ellipsis, its
 * edit and remove at the end of it. The rows are a grid's items, and a grid
 * item is as wide as its text until it is told it may be less: a long message
 * would take its row past the card's edge, and the two buttons with it, out of
 * reach. As above, this reads the mechanism; only a browser shows the row.
 */
describe('a queued message', () => {
  let sheet: HTMLStyleElement | null = null

  afterEach(() => {
    sheet?.remove()
    sheet = null
  })

  it('gives its row to the card and ends its text in an ellipsis', () => {
    render()
    act(() => {
      store.queuePush('a message long enough to want the whole row, and more than the row has')
      composer.drawQueue()
    })
    sheet = document.createElement('style')
    sheet.textContent = readFileSync('src/styles/page.css', 'utf8') as string
    document.head.append(sheet)

    const row = document.querySelector('#queued .qrow') as HTMLElement
    expect(getComputedStyle(row).minWidth).toMatch(/^0(px)?$/)
    const text = getComputedStyle(row.querySelector('.v') as Element)
    expect([text.overflow, text.textOverflow, text.whiteSpace]).toEqual(['hidden', 'ellipsis', 'nowrap'])
  })
})

/* The three popovers off the bar, and the one thing about them a golden of
 * the band cannot see: where each stands.
 *
 * Each is rendered beside its chip, inside an anchor the two share, and hangs
 * off the bar with the stylesheet: off the chip's top edge, or for the
 * permission modes off the session segment's. Its horizontal edge is clamped
 * to the room by state/room.ts on open and resize, without leaving the
 * anchor (the fixed-coordinate popovers before them left the card for the
 * body because the card's entrance animation re-based their coordinates, and
 * that whole dance is gone with the coordinates).
 *
 * Last in the file because one case applies a language, which is module state
 * for everything after it.
 */
describe('the anchored popovers', () => {
  interface Popover {
    readonly open: () => void
    readonly close: () => void
    readonly isOpen: () => boolean
  }
  /* `toggles` is false for the folder, which is the one popover with no button
     of its own: it is raised from a row of the "@" menu, which shares its
     anchor. Everything else about it is every other popover's. */
  const POPOVERS: ReadonlyArray<{
    name: string
    pop: string
    chip: string
    popover: Popover
    toggles?: boolean
  }> = [
    { name: 'plus', pop: 'plusPop', chip: 'plusBtn', popover: plus },
    { name: 'at', pop: 'atPop', chip: 'atBtn', popover: mentions },
    { name: 'workdir', pop: 'wdPop', chip: 'atBtn', popover: wd, toggles: false },
    { name: 'perm', pop: 'permPop', chip: 'permChip', popover: perm },
  ]

  /* The "+" opens only once the composer source offers it a row, and the
     workspace chip only on a draft with its paint drawn. */
  function ready(): void {
    render({ upload: async () => ({ path: '/u/x', size: 1 }) })
    act(() => { composer.goPaint(); wd.draw() })
  }

  it('stands in its button\'s anchor, in the card, open or closed', () => {
    ready()
    for (const { name, pop, chip, popover } of POPOVERS) {
      /* The anchor its button is in, which is what the stylesheet hangs it
         off. Not the button's immediate sibling: one anchor carries two
         popovers, because one button raises both. */
      expect(el(pop).parentElement, name).toBe(anchor(chip))
      expect(el(pop).parentElement!.className, name).toBe('chrome-anch')
      popover.open()
      expect(el(pop).dataset.open, name).toBe('true')
      expect(el(pop).closest('.dock-in'), name).not.toBeNull()
      expect(el(pop).style.maxWidth, name).not.toBe('')
      popover.close()
      expect(el(pop).parentElement!.className, name).toBe('chrome-anch')
    }
  })

  it('bounds a popover by the room without charging the docked chrome twice', () => {
    const css = readFileSync('src/styles/page.css', 'utf8') as string
    const pop = /^\.pop \{([\s\S]*?)^\}/m.exec(css)?.[1] ?? ''
    expect(pop).toContain('max-height: calc(100dvh - var(--topbar-h, 52px) - 32px)')
    expect(pop).not.toContain('--lift-dock')
  })

  /* A press on the chip has to toggle once. React's delegated click and an
     imperative .onclick both firing would toggle twice and leave the popover shut
     -- which is what the chrome's own `$('#permChip').onclick` did until this
     step moved it into the component. */
  it('takes exactly one handler per chip, so one press toggles once', () => {
    ready()
    for (const { name, chip, popover, toggles } of POPOVERS) {
      if (toggles === false) continue
      act(() => { el(chip).click() })
      expect(popover.isOpen(), name).toBe(true)
      expect(el(chip).getAttribute('aria-expanded'), name).toBe('true')
      act(() => { el(chip).click() })
      expect(popover.isOpen(), name).toBe(false)
      /* The onclick property is React's empty trap, not a second handler:
         calling it is what tells the two apart. */
      const trap = el(chip).onclick!
      trap.call(el(chip), new PointerEvent('click'))
      expect(popover.isOpen(), name).toBe(false)
    }
  })

  /* The rows are React's, in the container React delegates from: a click on
     one reaches its handler, which is the whole reason the popovers stay put. */
  it('takes a click on a row while it stands', () => {
    ready()
    perm.open()
    act(() => { el('permPop').querySelectorAll<HTMLElement>('.prow')[0]!.click() })
    expect(perm.isOpen()).toBe(false)
    expect(perm.current()).toBe('ask')
    wd.open()
    act(() => { [...el('wdPop').querySelectorAll<HTMLElement>('.prow')].find((r) => r.textContent === 't:gui.wd.none')!.click() })
    expect(wd.isOpen()).toBe(false)
  })

  /* The close commit writes data-open=false and inert, and the popover keeps
     the rows it last showed for the stylesheet's exit. The next open reads the
     store again, so the retained rows are not a second source of truth. */
  it('keeps the plus rows it last showed through the close, out of reach at once', () => {
    ready()
    const names = (): (string | null)[] =>
      [...el('plusPop').querySelectorAll('.prow .nm')].map((n) => n.textContent)

    act(() => { el('plusBtn').click() })
    expect(names()).toEqual(['t:gui.plus.upload'])
    expect(el('plusPop').hasAttribute('inert')).toBe(false)

    act(() => { el('plusBtn').click() })
    expect(el('plusPop').dataset.open).toBe('false')
    expect(el('plusPop').hasAttribute('inert')).toBe(true)
    expect(names()).toEqual(['t:gui.plus.upload'])

    act(() => { el('plusBtn').click() })
    expect(el('plusPop').hasAttribute('inert')).toBe(false)
    expect(names()).toEqual(['t:gui.plus.upload'])
  })

  it('keeps the folder rows it last showed through the close, out of reach at once', () => {
    ready()
    const names = (): (string | null)[] =>
      [...el('wdPop').querySelectorAll('.prow .nm')].map((n) => n.textContent)

    act(() => { wd.open() })
    expect(names()).toContain('t:gui.wd.none')
    expect(el('wdPop').hasAttribute('inert')).toBe(false)

    act(() => { wd.close() })
    expect(el('wdPop').dataset.open).toBe('false')
    expect(el('wdPop').hasAttribute('inert')).toBe(true)
    expect(names()).toContain('t:gui.wd.none')

    act(() => { wd.open() })
    expect(el('wdPop').hasAttribute('inert')).toBe(false)
    expect(names()).toContain('t:gui.wd.none')
  })

  it('survives a language applied while it stands', () => {
    ready()
    for (const { popover } of POPOVERS) popover.open()
    const pops = POPOVERS.map(({ pop }) => el(pop))
    /* Not 'en': the describe above leaves that applied, and a flip to the
       language in force cannot move a key that is read off it. */
    expect(() => {
      act(() => { lang.set('zh') })
    }).not.toThrow()
    for (const [i, { name, pop }] of POPOVERS.entries()) {
      expect(el(pop), name).toBe(pops[i])
      expect(el(pop).dataset.open, name).toBe('true')
      expect(document.querySelectorAll(`#${pop}`), name).toHaveLength(1)
    }
  })
})

/* A picture dragged out of the transcript names its file in `text/uri-list`,
   by this origin's own /file route, and the field attaches that file where it
   is rather than reading the picture and sending it up as a second copy. A drag
   is taken at its word only when it began in this document: any site the
   reader drags from can put one of these addresses in the list just as well. */
describe('a drop onto the field', () => {
  /* state/globalListeners registers the two drag listeners with the
     document's other listeners, which this harness does not install; a case
     here registers just those two. */
  beforeEach(() => {
    document.addEventListener('dragstart', composer.onPageDragStart)
    document.addEventListener('dragend', composer.onPageDragEnd)
  })
  afterEach(() => {
    document.removeEventListener('dragstart', composer.onPageDragStart)
    document.removeEventListener('dragend', composer.onPageDragEnd)
  })
  const fileAt = (path: string): string => `${location.origin}/file?path=${encodeURIComponent(path)}&session=s1`
  const carrying = (uris: string[], files: File[] = []): DataTransfer => {
    const dt = new DataTransfer()
    dt.setData('text/uri-list', uris.join('\r\n'))
    for (const file of files) dt.items.add(file)
    return dt
  }
  /* happy-dom builds a drag event as a plain Event, so the transfer goes on by hand. */
  const fire = (type: string, target: Element, dt: DataTransfer): void => {
    const ev = new Event(type, { bubbles: true, cancelable: true })
    Object.defineProperty(ev, 'dataTransfer', { value: dt })
    act(() => { target.dispatchEvent(ev) })
  }
  const field = (): Element => ta().closest('.field') as Element
  /* What a drag starts from: anything in the document, since the document is what listens. */
  const picture = (): Element => document.body.appendChild(document.createElement('img'))
  /* FileReader lands on a macrotask, so an upload starts two turns of the loop after the drop. */
  const settle = async (): Promise<void> => {
    await act(async () => {
      for (let i = 0; i < 4; i += 1) await new Promise((r) => setTimeout(r, 0))
    })
  }
  const staged = (): Array<string | null> => store.get().atts.map((a) => a.path)
  const ready = (): { upload: ReturnType<typeof vi.fn> } => {
    const upload = vi.fn(async (req: { name: string }) => ({ path: `uploads/${req.name}`, size: 4 }))
    render({ upload })
    composer.install()
    return { upload }
  }

  /* Chrome on macOS hands the same picture over as a File named `download` as
     well; the address wins, so nothing goes up twice. */
  it('attaches the file a picture dragged out of this document names, and sends nothing up', async () => {
    const { upload } = ready()
    const dt = carrying([fileAt('uploads/shot.png'), fileAt('/work/out/chart.png')],
      [new File(['x'], 'download', { type: 'image/png' })])
    fire('dragstart', picture(), dt)
    fire('drop', field(), dt)
    await settle()
    expect(upload).not.toHaveBeenCalled()
    expect(staged()).toEqual(['uploads/shot.png', '/work/out/chart.png'])
  })

  it('leaves an address alone when its drag began elsewhere, and uploads what the drop carries', async () => {
    const { upload } = ready()
    fire('drop', field(), carrying([fileAt('/etc/passwd')], [new File(['x'], 'shot.png', { type: 'image/png' })]))
    await settle()
    expect(upload).toHaveBeenCalledTimes(1)
    expect(staged()).toEqual(['uploads/shot.png'])
  })

  it('takes only a file its own drag carried, and only while that drag lasts', async () => {
    const { upload } = ready()
    const shot = carrying([fileAt('uploads/shot.png')])
    fire('dragstart', picture(), carrying([fileAt('uploads/shot.png')]))
    /* Not what the drag carried, and then the drag is spent: a drop ends it. */
    fire('drop', field(), carrying([fileAt('/etc/passwd')]))
    fire('drop', field(), shot)
    fire('dragstart', picture(), shot)
    fire('dragend', picture(), shot)
    fire('drop', field(), shot)
    await settle()
    expect(upload).not.toHaveBeenCalled()
    expect(staged()).toEqual([])
    /* The same drop, from a drag that is still under way, is taken. */
    fire('dragstart', picture(), shot)
    fire('drop', field(), shot)
    expect(staged()).toEqual(['uploads/shot.png'])
  })

  it('takes an address only on this origin and only on the /file route', async () => {
    ready()
    const dt = carrying([
      'http://elsewhere.example/file?path=%2Fetc%2Fpasswd',
      `${location.origin}/files/download?token=t&path=%2Fetc%2Fpasswd`,
      `${location.origin}/file`,
      fileAt('uploads/shot.png'),
    ])
    fire('dragstart', picture(), dt)
    fire('drop', field(), dt)
    await settle()
    expect(staged()).toEqual(['uploads/shot.png'])
  })

  /* The platform's drag plumbing may respell the address on the way through;
     the file it names is what has to match. */
  it('matches the dropped file to the dragged one by its path, not by how the address is spelled', () => {
    ready()
    fire('dragstart', picture(), carrying([`${location.origin}/file?path=uploads%2fshot.png&session=s1`]))
    fire('drop', field(), carrying([`${location.origin}/file?session=s1&path=uploads/shot.png`]))
    expect(staged()).toEqual(['uploads/shot.png'])
  })

  /* `uploads/shot.png` can name two files: what an upload wrote under agent
     home, and a session root's own file, which the workspace pane lists and a
     drag stages by that spelling. An upload staged earlier must not answer for
     the dragged one, so the two are told apart where they are staged. */
  it('hands the turn a dragged file, not an earlier upload of the same name', async () => {
    const upload = vi.fn(async (req: { name: string }) => ({
      path: `uploads/${req.name}`,
      abs_path: `/home/me/.raven/workspace/uploads/${req.name}`,
      size: 4,
    }))
    render({ upload })
    /* The i18n catalogue's own words: the send reads the note back by its heading. */
    resetTranslator()
    composer.install()
    fire('drop', field(), carrying([], [new File(['x'], 'shot.png', { type: 'image/png' })]))
    await settle()
    act(() => { store.fireSend() })
    const dt = carrying([fileAt('uploads/shot.png')])
    fire('dragstart', picture(), dt)
    fire('drop', field(), dt)
    await settle()
    act(() => { store.fireSend() })

    expect(upload).toHaveBeenCalledTimes(1)
    expect(sent.map((text) => mediaOf(text).media)).toEqual([
      ['/home/me/.raven/workspace/uploads/shot.png'],
      ['uploads/shot.png'],
    ])
  })
})

describe('fitting composer popovers to a narrow room', () => {
  const box = (el: Element, left: number, top: number, width: number, height: number): void => {
    el.getBoundingClientRect = (): DOMRect => ({
      top, left, width, height, right: left + width, bottom: top + height, x: left, y: top,
      toJSON: () => ({}),
    }) as DOMRect
  }
  afterEach(() => {
    Reflect.deleteProperty(document.documentElement, 'clientWidth')
    Reflect.deleteProperty(document.documentElement, 'clientHeight')
  })
  const viewport = (width: number, height = 800): void => {
    Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: width })
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: height })
  }
  const edges = (pop: HTMLElement, block: HTMLElement, declared: number): { left: number; right: number } => {
    const left = block.getBoundingClientRect().left + parseFloat(pop.style.left)
    const cap = parseFloat(pop.style.maxWidth)
    const width = Math.min(declared, Number.isFinite(cap) ? cap : declared)
    return { left, right: left + width }
  }

  it('clamps the slash palette inside a 360px room and re-clamps it at 320px', () => {
    render({ slash: [{ id: 'gui.clear', fn: () => {} }] })
    const pop = el('slashPop')
    const block = pop.parentElement as HTMLElement
    expect(block.className).toBe('dock-in')
    box(pop, 0, 192, 320, 200)
    viewport(360)
    box(block, 36, 400, 288, 120)

    act(() => { store.drawSlash('/') })
    expect(pop.dataset.open).toBe('true')
    expect(pop.style.maxWidth).toBe('328px')
    expect(pop.style.maxHeight).toBe('376px')
    expect(edges(pop, block, 320)).toEqual({ left: 24, right: 344 })

    viewport(320)
    box(block, 36, 400, 248, 120)
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(pop.style.maxWidth).toBe('288px')
    expect(edges(pop, block, 320)).toEqual({ left: 16, right: 304 })
  })

  it('clamps the folder browser inside a 360px room and re-clamps it at 320px', () => {
    render()
    act(() => { wd.open() })
    const pop = el('wdPop')
    const block = el('atBtn').closest('.chrome-anch') as HTMLElement
    pop.getBoundingClientRect = (): DOMRect => {
      const width = pop.dataset.view === 'menu' ? 200 : 300
      return { top: 0, left: 0, width, height: 200, right: width, bottom: 200, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
    }
    viewport(360)
    box(block, 46, 380, 30, 32)
    act(() => {
      wd.set({
        ...wd.get(),
        view: 'browse',
        listing: { path: '/', home: '/', ok: true, entries: [] },
      })
    })
    expect(pop.dataset.view).toBe('browse')
    expect(pop.style.maxWidth).toBe('328px')
    expect(edges(pop, block, 300)).toEqual({ left: 44, right: 344 })

    viewport(320)
    box(block, 46, 380, 30, 32)
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(pop.style.maxWidth).toBe('288px')
    expect(edges(pop, block, 300)).toEqual({ left: 16, right: 304 })
  })

  it('clamps a right-aligned popover inside a 320px room', () => {
    render()
    const pop = el('permPop')
    const block = el('permChip').closest('.chrome-seg') as HTMLElement
    box(pop, 0, 0, 288, 200)
    viewport(320)
    box(block, 100, 380, 220, 32)
    act(() => { perm.open() })
    expect(pop.dataset.open).toBe('true')
    expect(pop.style.maxWidth).toBe('288px')
    expect(edges(pop, block, 288)).toEqual({ left: 16, right: 304 })
  })

  const tallRoom = (): void => {
    const chat = document.querySelector<HTMLElement>('.chat')!
    const top = chat.querySelector<HTMLElement>(':scope > .top')!
    const card = document.querySelector<HTMLElement>('.dock-in')!
    box(chat, 0, 0, 1000, 800)
    box(top, 0, 0, 1000, 52)
    box(el('sheetRack'), 0, 380, 1000, 60)
    box(card, 0, 440, 1000, 360)
    viewport(1000, 800)
  }

  it('caps a long anchored list from the bottom edge of its own chip', () => {
    render()
    tallRoom()
    const anchor = el('atBtn').closest('.chrome-anch') as HTMLElement
    box(anchor, 46, 740, 30, 32)
    const pop = el('wdPop')
    box(pop, 0, 734 - 900, 300, 900)
    const long = Array.from({ length: 40 }, (_, index) => ({
      name: `dir-${index}`, path: `/dir-${index}`, ok: true,
    }))
    act(() => { wd.open() })
    act(() => {
      wd.set({ ...wd.get(), view: 'browse', listing: { path: '/', home: '/', ok: true, entries: long } })
    })
    expect(pop.querySelectorAll('.chrome-wd-list .prow')).toHaveLength(40)
    /* Room top: 52px bar + 16px edge. The popover hangs 6px above its chip at
       740px, so its floor is 734px, not the 440px card top or the 380px sheets
       top that --lift-dock used to charge as well. */
    expect(pop.style.maxHeight).toBe('666px')
  })

  it('caps the context card from the segment it hangs off, below the stacked sheet', () => {
    render()
    tallRoom()
    const segment = el('permChip').closest('.chrome-seg') as HTMLElement
    box(segment, 620, 700, 240, 32)
    const pop = el('ctxPop')
    box(pop, 0, 692 - 500, 288, 500)
    act(() => { ctx.set(68_000, 100_000) })
    act(() => { el('ctxChip').click() })
    expect(pop.dataset.open).toBe('true')
    expect(pop.style.maxHeight).toBe('624px')
  })
})
