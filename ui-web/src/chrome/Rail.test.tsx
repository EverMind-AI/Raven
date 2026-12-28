// @vitest-environment happy-dom
/* The rail as the page root renders it.
 *
 * The shape is pinned by the region golden (src/test/regions.test.ts, which
 * renders page.html's body plus this root) and by both boot goldens, so nothing
 * here re-states it. What is here is what a golden of tags, ids, classes and
 * data-* cannot see: the roles and flags that are not data-*, the elements
 * handed over empty, which row opens what, and that the literals come from the
 * catalogue rather than from a copy in the JSX.
 */
// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
import { act } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as imported from '../features/imported/store'
import * as railStore from '../features/rail/store'
import * as settings from '../features/settings/store'
import * as skillsTools from '../features/skillsTools/store'
import * as boards from '../features/tasks/boards'
import { t } from '../i18n/t'
import * as hub from '../state/hub'
import * as lang from '../state/lang'
import * as page from '../state/page'
import * as railState from '../state/rail'
import { resetSources, setSources } from '../state/sources'
import { mountPageRoot } from '../test/pageRoot'

import type { MemorySource } from '../features/memory/types'

/* React refuses act() outside a test runner it recognizes unless told. */
;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

/* The two openers the rows call, kept real apart from the one verb each: the
   modules around them answer for names this file never touches (the Escape
   chain's closers live beside those openers). */
const opened = { list: [] as string[] }
const note = (name: string) => async () => {
  opened.list.push(name)
}
vi.spyOn(hub, 'open').mockImplementation(note('hub'))
vi.spyOn(skillsTools, 'open').mockImplementation(note('skillsTools'))
vi.spyOn(settings, 'open').mockImplementation(note('settings'))

/* Nothing: the page root renders the grid, the column and the collapse's twin,
   so a case gets all three by mounting it. */
const MARKUP = ''

let unmount = (): void => {}

function render(): void {
  unmount()
  document.body.innerHTML = MARKUP
  unmount = mountPageRoot()
}

const el = (id: string): HTMLElement => document.getElementById(id) as HTMLElement
const rail = (): HTMLElement => document.querySelector('.rail') as HTMLElement
const source = (rel: string): string => readFileSync(`src/${rel}`, 'utf8') as string

beforeEach(() => {
  opened.list.length = 0
})

afterEach(() => {
  unmount()
  unmount = () => {}
  delete document.documentElement.dataset.rail
  document.body.innerHTML = ''
})

describe('the rail', () => {
  it('renders the column with its children in order', () => {
    render()
    expect(Array.from(rail().children).map((child) => child.id || child.className)).toEqual([
      'railtop',
      'rail-nav',
      'list',
      'rail-foot',
      'railGrip',
    ])
  })

  it('renders every id the chrome, the islands and the writers reach for, once each', () => {
    render()
    for (const id of [
      'railBtn', 'findBtn',
      'newBtn', 'agentsBtn', 'skillsToolsBtn', 'importedBtn',
      'sfind', 'sclr', 'list',
      'upnote', 'importRow', 'meBtn', 'railGrip',
    ]) {
      expect(document.querySelectorAll(`#${id}`), id).toHaveLength(1)
    }
  })

  /* What the goldens drop: they record tag, id, class and data-*, so a deleted
     role, a deleted flag or a blanked literal all pass them. */
  it('keeps the roles, the flags and the served states that are not data-*', () => {
    render()
    expect(el('railBtn').getAttribute('aria-expanded')).toBe('true')
    expect(el('findBtn').getAttribute('aria-expanded')).toBe('false')
    expect(el('railGrip').getAttribute('role')).toBe('separator')
    expect(el('railGrip').getAttribute('aria-orientation')).toBe('vertical')
    expect((el('sfind') as HTMLInputElement).placeholder).not.toBe('')
    /* Two things the page is served closed or empty. */
    expect(el('sclr').hidden).toBe(true)
    expect(el('upnote').hidden).toBe(true)
    for (const svg of rail().querySelectorAll('svg')) {
      expect(svg.getAttribute('aria-hidden')).toBe('true')
    }
  })

  /* Shared ground, and values nothing has answered yet: the rail island roots
     itself in #list, so React must not own that child list; and the
     aria-current over the nav buttons is written from outside React
     (features/rail/store.ts), which is why none of them carries one here. */
  it('hands the list over empty', () => {
    render()
    expect(el('list').childNodes).toHaveLength(0)
    for (const id of ['newBtn', 'agentsBtn']) {
      expect(el(id).getAttribute('aria-current'), id).toBe(null)
    }
  })

  it('imports a conversation from the row the More group holds, and says which file is on its way', () => {
    const pick = vi.spyOn(imported, 'pick').mockImplementation(() => {})
    render()
    const nav = document.querySelector('nav.rail-nav') as HTMLElement
    /* The group's row is the strip's last, and the knowledge and import rows
       are inside the panel that row opens rather than in the strip itself. */
    expect(Array.from(nav.children).map((b) => b.id || b.className)).toEqual([
      'newBtn', 'agentsBtn', 'skillsToolsBtn', 'memoryBtn', 'boardsBtn', 'chrome-navfly-anch',
    ])
    const button = el('importedBtn') as HTMLButtonElement
    const idle = button.textContent
    expect(idle).not.toBe('')
    expect(button.disabled).toBe(false)
    button.click()
    expect(pick).toHaveBeenCalledTimes(1)
    act(() => imported.set({ busy: 'trip.tar.gz' }))
    expect(button.disabled).toBe(true)
    expect(button.getAttribute('aria-busy')).toBe('true')
    expect(button.textContent).toContain('trip.tar.gz')
    act(() => imported.set({ busy: null }))
    expect(button.disabled).toBe(false)
    expect(button.getAttribute('aria-busy')).toBe(null)
    expect(button.textContent).toBe(idle)
    pick.mockRestore()
  })

  it('renders a literal in every element that carried one', () => {
    render()
    for (const sel of ['#newBtn span', '#agentsBtn span', '#upnote .t', '#upnote .rl', '.me .who .n']) {
      expect(document.querySelector(sel)?.textContent, sel).not.toBe('')
    }
  })

  it('collapses from its own toggle, and opens the search row from the other', () => {
    render()
    act(() => {
      el('railBtn').click()
    })
    expect(document.querySelector<HTMLElement>('.app')!.dataset.rail).toBe('off')
    expect(el('railShow').hidden).toBe(false)
    act(() => {
      el('findBtn').click()
    })
    expect(el('findVeil').dataset.open).toBe('true')
    expect(el('findBtn').getAttribute('aria-expanded')).toBe('true')
  })

  /* Every row, not just one: a row wired to the wrong opener, or to none at
     all, is invisible to a test that clicks a single one. */
  it('opens the page each row names', () => {
    render()
    for (const id of ['agentsBtn', 'skillsToolsBtn', 'meBtn']) {
      act(() => {
        el(id).click()
      })
    }
    expect(opened.list).toEqual(['hub', 'skillsTools', 'settings'])
  })

  it('opens the memory page from its row, and orders the row before the task board', () => {
    render()
    const nav = document.querySelector('nav.rail-nav') as HTMLElement
    const ids = Array.from(nav.children).map((b) => b.id)
    expect(ids.indexOf('memoryBtn')).toBeGreaterThan(ids.indexOf('skillsToolsBtn'))
    expect(ids.indexOf('memoryBtn')).toBe(ids.indexOf('boardsBtn') - 1)
    setSources({
      memory: {
        stats: async () => null,
        list: async () => ({ items: [], total: 0 }),
      } as unknown as MemorySource,
    })
    page.onShow('markNav', railStore.markNew)
    act(() => {
      el('memoryBtn').click()
    })
    expect(page.get()).toBe('memoryPage')
    expect(el('memoryBtn').getAttribute('aria-current')).toBe('true')
  })

  /* A React onClick leaves no trace on the element -- the root delegates every
     click -- so the count that matters is over the source. The new-task row's
     action belongs to the session rather than to the chrome that carries it, so
     app/install.ts's installActions() binds it by id. */
  it('leaves the new-task row exactly one handler, in the module that owns the action', () => {
    render()
    /* React leaves an empty onclick on every element it takes a click of (the
       trap that makes clicks fire on iOS), so the row it does NOT is bare --
       and a second handler here would run beside the imperative one rather
       than replace it. */
    expect(el('newBtn').onclick).toBe(null)
    expect(el('agentsBtn').onclick).not.toBe(null)
    const wiring = source('app/install.ts')
    expect([...wiring.matchAll(/\$\('#newBtn'\)!?\.onclick/g)]).toHaveLength(1)
    const tag = /<button[^>]*id="newBtn"[^>]*>/.exec(source('chrome/Rail.tsx'))
    expect(tag?.[0]).not.toMatch(/onClick/)
  })
})

/* The window's width, as `matchMedia` answers it (happy-dom does no layout):
   an EventTarget carrying `matches`, which is all state/rail.ts reads of it. */
describe('the rail on a window under the fold', () => {
  const real = window.matchMedia
  let narrow = true
  const click = async (id: string): Promise<void> => {
    await act(async () => {
      el(id).click()
    })
  }

  beforeEach(() => {
    narrow = true
    window.matchMedia = ((q: string) =>
      Object.assign(new EventTarget(), { matches: narrow, media: q }) as MediaQueryList) as typeof window.matchMedia
  })

  afterEach(() => {
    window.matchMedia = real
    railState.set(true)
    page.show(null)
  })

  /* The rail lies over the page there (styles/page.css), so a press that goes
     somewhere folds it, the way a drawer closes on the choice made in it. */
  it('folds when a row in it is pressed, and stays for its own controls', async () => {
    render()
    railState.set(true)
    await click('findBtn')
    expect(railState.get()).toBe(true)
    await click('agentsBtn')
    expect(opened.list).toEqual(['hub'])
    expect(railState.get()).toBe(false)
    expect(el('railShow').hidden).toBe(false)
    railState.set(true)
    await click('meBtn')
    expect(opened.list).toEqual(['hub', 'settings'])
    expect(railState.get()).toBe(false)
  })

  /* Under the fold the drawer's scrim is a body-level pseudo-element, so a
     tap on the exposed strip lands on document.body. It closes the drawer
     even while a module page fills the window behind it, and that page
     never takes the tap. */
  it('closes on a tap on the scrim even while a module page is open', async () => {
    render()
    railState.set(true)
    await act(async () => {
      page.show('memoryPage')
    })
    expect(page.get()).toBe('memoryPage')

    await act(async () => {
      document.body.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    })

    expect(railState.get()).toBe(false)
    expect(page.get()).toBe('memoryPage')
    expect(el('railShow').hidden).toBe(false)
  })

  /* The More panel is anchored to the rail rather than part of its row list,
     so its page row is not covered by the fold above: choosing Knowledge is a
     destination, and leaves the way a strip row does -- popover shut, rail
     folded. */
  it('folds when a destination in the More panel is chosen', async () => {
    render()
    railState.set(true)
    await click('navMoreBtn')
    expect(el('chrome-navfly').dataset.open).toBe('true')
    await click('knowledgeBtn')
    expect(page.get()).toBe('knowledgePage')
    expect(el('chrome-navfly').dataset.open).toBe('false')
    expect(railState.get()).toBe(false)
    expect(el('railShow').hidden).toBe(false)
  })

  /* The session rows are the rail island's, rendered into #list by a root of
     its own, so a row is stood in by hand: the press reaches the aside's
     listener the way the island's would. */
  it('folds when a session row in the list is pressed', async () => {
    render()
    railState.set(true)
    const row = document.createElement('div')
    row.className = 'sess'
    const name = document.createElement('span')
    row.append(name)
    el('list').append(row)
    await act(async () => {
      name.click()
    })
    expect(railState.get()).toBe(false)
  })

  /* A session row is a div with the button role that opens on Enter or Space
     in its own handler, and no click follows a key there; its rename box is
     inside the row, and a press or an Enter in it is the name's, not a pick. */
  it('folds when a session row is picked by keyboard, and not from its rename box', async () => {
    render()
    railState.set(true)
    const row = document.createElement('div')
    row.className = 'sess'
    row.setAttribute('role', 'button')
    const box = document.createElement('input')
    box.className = 'ren'
    row.append(box)
    el('list').append(row)
    const key = async (target: Element, key: string): Promise<void> => {
      await act(async () => {
        target.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }))
      })
    }
    await act(async () => {
      box.click()
    })
    await key(box, 'Enter')
    expect(railState.get()).toBe(true)
    await key(row, ' ')
    expect(railState.get()).toBe(false)
    railState.set(true)
    await key(row, 'Enter')
    expect(railState.get()).toBe(false)
    railState.set(true)
    await key(row, 'a')
    expect(railState.get()).toBe(true)
  })

  it('keeps standing beside the page on a window that holds both', async () => {
    narrow = false
    render()
    railState.set(true)
    await click('agentsBtn')
    expect(opened.list).toEqual(['hub'])
    expect(railState.get()).toBe(true)
    const row = document.createElement('div')
    row.className = 'sess'
    el('list').append(row)
    await act(async () => {
      row.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    })
    expect(railState.get()).toBe(true)
  })
})

/* Last in the file on purpose: applying a language is module state for
   everything after it. Same claim as the two dialogs': every word here is the
   catalogue's, read at render time, so the rail cannot come back in the
   language before the flip. A re-render alone would not show it: React diffs
   against the props it rendered last, so a value it never changes is a value it
   never writes again, and only a remount asks the component what the text
   is. */
describe('the rail once a language is applied', () => {
  it('renders the applied words when the column is mounted again', () => {
    const KEYED = ['#newBtn span', '#agentsBtn span', '#upnote .t', '#upnote .rl', '.me .who .n']
    const words = (): string[] => KEYED.map((sel) => document.querySelector(sel)?.textContent ?? '')
    const hint = (): string => (el('sfind') as HTMLInputElement).placeholder
    render()
    const served = words()
    const servedHint = hint()
    lang.set('zh')
    const applied = words()
    expect(applied).not.toEqual(served)
    expect(hint()).not.toBe(servedHint)
    const appliedHint = hint()
    /* A remount over fresh markup, which is what the pass over the document
       cannot help with: the column renders its own literals unless it reads the
       catalogue itself. */
    render()
    expect(words()).toEqual(applied)
    expect(hint()).toBe(appliedHint)
  })
})

describe('the task board button', () => {
  let calls = 0
  let needsYou = 3

  beforeEach(() => {
    calls = 0
    needsYou = 3
    boards._resetForTests()
    setSources({
      tasks: {
        list: async () => [],
        one: async () => null,
        stop: async () => true,
        node: async () => ({ dispatch: null, steps: [], answer: null, outputTruncated: false, messages: [] }),
        roster: async () => [],
        boards: async () => {
          calls += 1
          return { cards: [], completed_count: 0, needs_you_count: needsYou }
        },
      },
    })
  })

  afterEach(() => {
    boards._resetForTests()
    page.show(null)
    resetSources()
  })

  it('sits after Memory and before the More group', () => {
    render()
    const ids = Array.from(rail().querySelectorAll('nav button')).map((b) => b.id)
    expect(ids.indexOf('memoryBtn')).toBe(ids.indexOf('skillsToolsBtn') + 1)
    expect(ids.indexOf('boardsBtn')).toBe(ids.indexOf('memoryBtn') + 1)
    expect(ids.indexOf('navMoreBtn')).toBe(ids.indexOf('boardsBtn') + 1)
    expect(ids.indexOf('knowledgeBtn')).toBe(ids.indexOf('navMoreBtn') + 1)
    expect(ids.indexOf('importedBtn')).toBe(ids.indexOf('knowledgeBtn') + 1)
  })

  it('asks for the count once the rail mounts, before the page is ever opened', async () => {
    render()
    await act(async () => {})
    expect(calls).toBe(1)
    expect(el('boardsBtn').querySelector('.chrome-nav-badge')?.textContent).toBe('3')
  })

  it('carries the needs-you count as a badge and hides it at zero', async () => {
    render()
    await act(async () => {
      await boards.refresh()
    })
    const badge = el('boardsBtn').querySelector('.chrome-nav-badge')
    expect(badge?.textContent).toBe('3')
    expect(badge?.getAttribute('aria-label')).toBe(t('gui.tasks.page.badge', { n: 3 }))

    needsYou = 0
    await act(async () => {
      await boards.refresh()
    })
    expect(el('boardsBtn').querySelector('.chrome-nav-badge')).toBeNull()
  })

  it('opens the task board page and starts its poll', async () => {
    render()
    await act(async () => {})
    const before = calls
    await act(async () => {
      el('boardsBtn').click()
    })
    expect(page.get()).toBe('tasksBoardPage')
    expect(calls).toBe(before + 1)
  })
})
