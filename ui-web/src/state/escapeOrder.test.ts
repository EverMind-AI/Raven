// @vitest-environment happy-dom
/* The order Escape closes things in.
 *
 * The order was a fourteen-branch if chain in the page's chrome, and this file
 * asserted it against that chain's source text, so that stage C11 could change
 * what is asserted without
 * touching the expectation. C11 has: the order is the ordered table in
 * src/state/escapeOrder.ts -- a table, not a stack, because each entry answers
 * "am I open" when Escape arrives, so "the last one opened closes first" never
 * happens, which is what the chain did too.
 *
 * The array below is that expectation, plus the desk's own layer added after
 * C11 (features/desk/store.ts's registered `desk.escapeOpen()`, for its own
 * fullscreen -> node -> pane -> collapse retreat) and the export wizard's
 * dialog (#exportVeil). What is asserted against
 * it is now the table, every entry's own predicate and action against a
 * fixture page, and all hundred and seventeen ordered pairs of layers. The capture-phase
 * handlers the open sheets register run before the table. An approval
 * consumes Escape after denying, leaving the running turn alone until a later
 * Escape: that is pinned here with the real sheets.
 */
// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import { open as openConfirm, openApproval } from '../features/composer/approve'
import * as turn from '../features/composer/turn'
import * as desk from '../features/desk/store'
import * as extAgents from '../features/extAgents/store'
import * as trajectoryDetails from '../features/trajectory/detailStore'
import { resetTranslator, setTranslator } from '../i18n/t'
import { _resetForTests as sessionReset, setCurrent } from '../lib/session'
import * as escapeOrder from './escapeOrder'
import * as find from './find'
import { installEscapeOrder } from './globalListeners'
import * as mentions from './mentions'
import * as navfly from './navfly'
import * as page from './page'
import * as perm from './perm'
import * as plus from './plus'
import * as rail from './rail'
import * as settingsDialog from './settings'
import * as sheets from './sheetRack'
import { resetSources, sources } from './sources'
import * as workdir from './workdir'

import type { ComposerSource } from '../features/composer/types'

/* The layers, in the order Escape reaches them. Each item is the text the chain
   tests to decide whether that layer is on screen -- a selector for the fourteen
   elements, the predicate's own name for the four that have no element of
   their own to look at.

   The composer bar's three sit next to last: every layer above them covers the
   bar, and the turn below them is the last resort. */
const LAYER_IDS = [
  '.lightbox',
  '#findVeil',
  '#veil',
  '#exportVeil',
  '#detail',
  'setIsOpen()',
  '#chrome-navfly',
  'railOverlay',
  '#extAgentsPage',
  '#connectionsPage',
  '#skillsToolsPage',
  '#knowledgePage',
  '#memoryPage',
  '#tasksBoardPage',
  '#harnessPage',
  'desk.escapeOpen()',
  '#permPop',
  '#plusPop',
  '#atPop',
  '#wdPop',
  'trajectory.escapeOpen()',
  'turn.busy()',
] as const

const source = (path: string): string => readFileSync(path, 'utf8') as string

/* Every element the table reads or clicks, in a page shaped like the real one:
   the carriers of data-open, the three cancel buttons the three sheets are
   answered through, the new-task button Cmd+N clicks, and the rail's three pieces the
   two rail shortcuts write. */
const PAGE = [
  '<div class="app" data-rail="on">',
  '<button id="newBtn"></button>',
  '<div class="chrome-navfly" id="chrome-navfly" data-open="false"></div>',
  '<div class="find" id="findBox" hidden><input id="sfind"></div>',
  '<div class="chat"><div class="dock"><div class="sheets" id="sheetRack"></div>',
  '<div class="dock-in"><textarea id="ta"></textarea>',
  '<div class="pop" id="permPop" data-open="false"></div>',
  '<div class="pop" id="plusPop" data-open="false"></div>',
  '<div class="pop" id="atPop" data-open="false"></div>',
  '<div class="pop" id="wdPop" data-open="false"></div></div></div>',
  '<div class="trajectory-details"><button id="trajFocus"></button></div></div>',
  '<section class="page" id="extAgentsPage" data-open="false"></section>',
  '<section class="page" id="connectionsPage" data-open="false"></section>',
  '<section class="page" id="skillsToolsPage" data-open="false"></section>',
  '<section class="page" id="knowledgePage" data-open="false"></section>',
  '<section class="page" id="memoryPage" data-open="false"></section>',
  '<section class="page" id="harnessPage" data-open="false"></section>',
  '<section class="page" id="tasksBoardPage" data-open="false"></section>',
  '<aside class="detail" id="detail" data-open="false"><div class="body" id="dBody"></div></aside>',
  '<div class="veil setveil" id="setVeil" data-open="false"><div id="setModal"></div></div>',
  '<div class="veil" id="exportVeil" data-open="false"><button id="exportClose"></button></div>',
  '<div class="veil" id="findVeil" data-open="false"><input id="sfind"></div>',
  '<div class="veil" id="veil" data-open="false"><button id="cfNo"></button></div>',
  '</div>',
  '<button id="railShow"></button>',
].join('')

/* What each layer's close lands on. Every island verb the table reaches is one
   export of one store, stood in for one name at a time -- so the rest of that
   store answers as it really does, and a close that reaches past its own verb
   is visible. */
const spies = {
  extAgentsClose: vi.fn(),
  pageShow: vi.fn(),
  navflyClose: vi.fn(),
  permClose: vi.fn(),
  plusClose: vi.fn(),
  atClose: vi.fn(),
  wdClose: vi.fn(),
  stop: vi.fn(),
}

/* Which button was pressed on the sheets that are answered by a click. */
let cancelled: string[] = []

const flag = (id: string) => (): void => { document.getElementById(id)!.dataset.open = 'true' }
const lowered = (id: string) => (): boolean => document.getElementById(id)!.dataset.open === 'false'
const called = (spy: { mock: { calls: unknown[] } }) => (): boolean => spy.mock.calls.length > 0

/* One entry per layer: how it gets on screen, and how to tell its own close
   ran -- the effect of that close and nothing wider, so that "the layer below
   was left alone" means the layer below, not a flag some other close also
   lowers. */
const LAYERS: Record<string, { up: () => void; taken: () => boolean }> = {
  '.lightbox': {
    up: () => {
      const box = document.createElement('button')
      box.className = 'lightbox'
      document.body.appendChild(box)
    },
    taken: () => !document.querySelector('.lightbox'),
  },
  /* The dialog writes `data-open` from the store, and nothing renders while
     this file drives the table, so the store is what answers both ways. */
  '#findVeil': { up: () => { find.set({ open: true }); flag('findVeil')() }, taken: () => !find.get().open },
  '#veil': { up: flag('veil'), taken: () => cancelled.includes('cfNo') },
  '#exportVeil': { up: flag('exportVeil'), taken: () => cancelled.includes('exportClose') },
  '#detail': { up: flag('detail'), taken: lowered('detail') },
  /* The rail's More group: a panel over the content, whose own close is the
     store's verb, the way the composer bar's four are. */
  'setIsOpen()': { up: () => settingsDialog.open(), taken: () => !settingsDialog.isOpen() },
  '#chrome-navfly': { up: flag('chrome-navfly'), taken: called(spies.navflyClose) },
  railOverlay: {
    up: () => {
      vi.spyOn(rail, 'stands').mockReturnValue(false)
      rail.set(true)
    },
    taken: () => !rail.get(),
  },
  '#extAgentsPage': { up: flag('extAgentsPage'), taken: called(spies.extAgentsClose) },
  '#connectionsPage': { up: flag('connectionsPage'), taken: called(spies.pageShow) },
  '#skillsToolsPage': { up: flag('skillsToolsPage'), taken: called(spies.pageShow) },
  /* Closed by `page.show(null)` rather than by a verb of the domain's -- the
     same generic close connections has, because the import-direction gate
     pins the upward edges and will not take a new one; the task board stops
     its poll off the page switch, so it has no verb to call either. The four
     pages therefore answer by the same spy, which is why PAIRS below leaves
     their pairs out. */
  '#knowledgePage': { up: flag('knowledgePage'), taken: called(spies.pageShow) },
  '#memoryPage': { up: flag('memoryPage'), taken: called(spies.pageShow) },
  '#tasksBoardPage': { up: flag('tasksBoardPage'), taken: called(spies.pageShow) },
  '#harnessPage': { up: flag('harnessPage'), taken: called(spies.pageShow) },
  /* Its four-rung retreat (fullscreen -> node -> pane -> collapse) is
     store.test.ts's to prove; this fixture only needs one rung on screen and
     gone -- the emptiest one, the palette itself, since it takes no pane to
     raise. */
  'desk.escapeOpen()': {
    up: () => desk.set({ paletteOpen: true }),
    taken: () => !desk.get().paletteOpen,
  },
  /* The four on the composer bar. Their flag is the component's to write from
     the store, and nothing renders in this fixture, so the flag goes up by hand
     and what says the close ran is the store verb the table calls. */
  '#permPop': { up: flag('permPop'), taken: called(spies.permClose) },
  '#plusPop': { up: flag('plusPop'), taken: called(spies.plusClose) },
  '#atPop': { up: flag('atPop'), taken: called(spies.atClose) },
  '#wdPop': { up: flag('wdPop'), taken: called(spies.wdClose) },
  /* Open AND holding the focus: the pane answers closed to a key pressed
     anywhere else, which escapeOrder.test's own case below pins. */
  'trajectory.escapeOpen()': {
    up: () => {
      trajectoryDetails.set({ ...trajectoryDetails.get(), open: true })
      document.getElementById('trajFocus')!.focus()
    },
    taken: () => !trajectoryDetails.get().open,
  },
  'turn.busy()': { up: () => turn.dispatch({ type: 'send' }), taken: called(spies.stop) },
}

setTranslator((key) => key)

beforeAll(() => {
  /* Once for the file: the listener is the document's, and rebuilding the body
     between cases does not take it off. */
  installEscapeOrder()
})

beforeEach(() => {
  document.body.innerHTML = PAGE
  cancelled = []
  document.getElementById('cfNo')!.onclick = () => { cancelled.push('cfNo') }
  document.getElementById('exportClose')!.onclick = () => { cancelled.push('exportClose') }
  for (const spy of Object.values(spies)) spy.mockClear()
  /* Each layer's own close, stood in for one export at a time: what is under
     test is which one the key reaches, not what any of them does. */
  vi.spyOn(extAgents, 'close').mockImplementation(spies.extAgentsClose)
  vi.spyOn(page, 'show').mockImplementation(spies.pageShow)
  vi.spyOn(navfly, 'close').mockImplementation(spies.navflyClose)
  vi.spyOn(perm, 'close').mockImplementation(spies.permClose)
  vi.spyOn(plus, 'close').mockImplementation(spies.plusClose)
  vi.spyOn(mentions, 'close').mockImplementation(spies.atClose)
  vi.spyOn(workdir, 'close').mockImplementation(spies.wdClose)
  sources.composer = { stop: spies.stop } as unknown as ComposerSource
  settingsDialog.close()
  rail._resetForTests()
  /* The row's flag outlives a case now that it is a store's rather than the
     box's `hidden` -- the same zeroing find.test.ts's harness needed. */
  find.toggle(false)
  turn._resetForTests()
  sessionReset()
  setCurrent('a')
  sheets._resetForTests()
  desk._resetForTests()
  trajectoryDetails._resetForTests()
})

afterEach(() => {
  vi.restoreAllMocks()
  resetSources()
  resetTranslator()
  sessionReset()
  desk._resetForTests()
  document.body.innerHTML = ''
})

afterAll(() => {
  turn._resetForTests()
})

const key = (k: string, over: Partial<KeyboardEventInit> = {}): KeyboardEvent => {
  const e = new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true, ...over })
  document.dispatchEvent(e)
  return e
}

describe('the Escape priority order', () => {
  it('keeps the layers in priority order', () => {
    expect(escapeOrder.ESCAPE_ORDER.map((layer) => layer.id)).toEqual([...LAYER_IDS])
  })

  it('has a fixture for every layer', () => {
    expect(escapeOrder.ESCAPE_ORDER).toHaveLength(LAYER_IDS.length)
    expect(Object.keys(LAYERS)).toEqual([...LAYER_IDS])
  })

  it('reads nothing as open on a page where nothing is', () => {
    expect(escapeOrder.ESCAPE_ORDER.filter((layer) => layer.isOpen())).toEqual([])
    expect(escapeOrder.dispatch()).toBe(false)
  })

  it.each([...LAYER_IDS])('sees %s open and takes it back', (id) => {
    LAYERS[id]!.up()
    expect(escapeOrder.ESCAPE_ORDER.find((layer) => layer.id === id)!.isOpen()).toBe(true)
    expect(escapeOrder.dispatch()).toBe(true)
    expect(LAYERS[id]!.taken()).toBe(true)
  })

  /* The table's whole point: with two layers up, which one goes is the table's
     order and not the order they were raised in. A stack would answer the
     second of each pair. */
  /* Every pair but ten. The five pages with no close verb of their own are
     all taken back by `page.show(null)`, so one spy answers for all five and
     no assertion here can tell which of them the order reached -- the case
     below pins that instead, by the one thing that does differ. Not a state
     the page can be in either way: `page.show` opens one page and clears the
     rest, so two pages are never up at once outside this fixture. */
  const SHARED_CLOSE: ReadonlyArray<readonly [string, string]> = [
    ['#connectionsPage', '#skillsToolsPage'],
    ['#connectionsPage', '#knowledgePage'],
    ['#connectionsPage', '#memoryPage'],
    ['#connectionsPage', '#tasksBoardPage'],
    ['#skillsToolsPage', '#knowledgePage'],
    ['#skillsToolsPage', '#memoryPage'],
    ['#skillsToolsPage', '#tasksBoardPage'],
    ['#knowledgePage', '#memoryPage'],
    ['#knowledgePage', '#tasksBoardPage'],
    ['#memoryPage', '#tasksBoardPage'],
    ['#connectionsPage', '#harnessPage'],
    ['#skillsToolsPage', '#harnessPage'],
    ['#knowledgePage', '#harnessPage'],
    ['#memoryPage', '#harnessPage'],
    ['#tasksBoardPage', '#harnessPage'],
  ]
  const shared = (a: string, b: string): boolean =>
    SHARED_CLOSE.some(([x, y]) => (x === a && y === b) || (x === b && y === a))
  const pairs = LAYER_IDS.flatMap((first, i) =>
    LAYER_IDS.slice(i + 1).filter((second) => !shared(first, second)).map((second) => ({ first, second })))

  it('covers every pair except the fifteen that share a close', () => {
    expect(pairs).toHaveLength(216)
  })

  it('reaches the six pages that share a close in table order', () => {
    const ids = escapeOrder.ESCAPE_ORDER.map((layer) => layer.id)
    expect(ids.indexOf('#connectionsPage')).toBeLessThan(ids.indexOf('#skillsToolsPage'))
    expect(ids.indexOf('#skillsToolsPage')).toBeLessThan(ids.indexOf('#knowledgePage'))
    expect(ids.indexOf('#knowledgePage')).toBeLessThan(ids.indexOf('#memoryPage'))
    expect(ids.indexOf('#memoryPage')).toBeLessThan(ids.indexOf('#tasksBoardPage'))
    expect(ids.indexOf('#tasksBoardPage')).toBeLessThan(ids.indexOf('#harnessPage'))
  })

  it.each(pairs)('takes back $first and leaves $second alone', ({ first, second }) => {
    LAYERS[second]!.up()
    LAYERS[first]!.up()
    expect(escapeOrder.dispatch()).toBe(true)
    expect(LAYERS[first]!.taken()).toBe(true)
    expect(LAYERS[second]!.taken()).toBe(false)
  })
})

describe('the one listener that reads the order', () => {
  it('takes back the first open layer on Escape', () => {
    LAYERS['#extAgentsPage']!.up()
    key('Escape')
    expect(spies.extAgentsClose).toHaveBeenCalledTimes(1)
  })

  /* Escape ends a composition; it must not also close a panel behind the
     reader's back. Both spellings, because older input methods send the
     keyCode instead of the flag. */
  it('leaves an input method alone mid-composition', () => {
    LAYERS['#extAgentsPage']!.up()
    key('Escape', { isComposing: true })
    key('Escape', { keyCode: 229 })
    expect(spies.extAgentsClose).not.toHaveBeenCalled()
    key('Escape')
    expect(spies.extAgentsClose).toHaveBeenCalledTimes(1)
  })

  it('does nothing visible when nothing is open', () => {
    const e = key('Escape')
    expect(e.defaultPrevented).toBe(false)
    expect(spies.stop).not.toHaveBeenCalled()
  })

  /* The dialog's `data-open` is <SearchDialog/>'s to render off this flag, so
     the flag is what the shortcut is read by. Cmd+F stays as an alias for
     readers who used it while the search was a row in the rail. */
  it('opens the search dialog on Cmd+K and on Cmd+F', () => {
    for (const k of ['k', 'f']) {
      const e = key(k, { metaKey: true })
      expect(e.defaultPrevented).toBe(true)
      expect(find.get().open).toBe(true)
      find.toggle(false)
    }
  })

  it('folds and unfolds the rail on Cmd+backslash', () => {
    key('\\', { metaKey: true })
    expect(document.querySelector<HTMLElement>('.app')!.dataset.rail).toBe('off')
    const e = key('\\', { metaKey: true })
    expect(e.defaultPrevented).toBe(true)
    expect(document.querySelector<HTMLElement>('.app')!.dataset.rail).toBe('on')
  })

  it('starts a new task on Cmd+N, but not from inside a field', () => {
    const clicks: string[] = []
    document.getElementById('newBtn')!.onclick = () => { clicks.push('newBtn') }
    const e = key('n', { metaKey: true })
    expect(e.defaultPrevented).toBe(true)
    expect(clicks).toEqual(['newBtn'])
    document.getElementById('ta')!.focus()
    const inside = key('n', { metaKey: true })
    expect(inside.defaultPrevented).toBe(false)
    expect(clicks).toEqual(['newBtn'])
  })

  it('is a bubble-phase listener, after the sheets\' capture-phase handlers', () => {
    /* Each sheet gets to answer before the page reads the key. */
    const capture = /document\.addEventListener\('keydown', onKey, true\)/g
    expect(source('src/features/composer/approve.ts').match(capture) ?? []).toHaveLength(2)
    expect(source('src/features/composer/clarify.ts').match(capture) ?? []).toHaveLength(1)
    expect(source('src/features/composer/credential.ts').match(capture) ?? []).toHaveLength(1)
    /* And every keydown the page installs is bubble-phase, this one included:
       a third argument would show up in one of the matches below. Sorted,
       because what the three are registered in is declared in one place and
       asserted by the case above, not by where they sit in this text. */
    const listener = source('src/state/globalListeners.ts')
    expect(listener).toMatch(/document\.addEventListener\('keydown', onEscapeOrder\)\n/)
    expect([...listener.matchAll(/addEventListener\('keydown'([^)]*)\)/g)].map((m) => m[1]).sort())
      .toEqual([', chipKey', ', onEscapeOrder', ', onSettingsKey'])
  })

  /* And bubbling is what lets a field keep the key: the search dialog stops
     Escape on its own field so that dismissing it does not also take a page
     down behind it (src/chrome/SearchDialog.tsx, pinned by
     src/chrome/SearchDialog.test.tsx). A capture-phase listener would have read
     the key before the field ever saw it. */

  it.each(['shell.exec', 'file.write', 'mcp.call', 'config.change', 'unknown'])(
    'Escape denies %s approval and leaves stopping to the next Escape', (kind) => {
      const said: string[] = []
      openApproval({ approvalId: '1', command: 'rm -rf build/', description: 'shell', kind },
        { onChoice: (choice: string) => { said.push(choice) } }, 'a')
      turn.dispatch({ type: 'send' })
      key('Escape')
      expect(said).toEqual(['deny'])
      expect(spies.stop).not.toHaveBeenCalled()
      expect(turn.busy()).toBe(true)
      key('Escape')
      expect(said).toEqual(['deny'])
      expect(spies.stop).toHaveBeenCalledTimes(1)
    })

  it('denies a confirmation on Escape without stopping the running turn', () => {
    const denied = vi.fn()
    openConfirm('Confirm this action', vi.fn(), denied, 'a')
    turn.dispatch({ type: 'send' })
    key('Escape')
    expect(denied).toHaveBeenCalledTimes(1)
    expect(spies.stop).not.toHaveBeenCalled()
    key('Escape')
    expect(denied).toHaveBeenCalledTimes(1)
    expect(spies.stop).toHaveBeenCalledTimes(1)
  })

  it('keeps the normal close priority after an approval is denied', () => {
    const said: string[] = []
    openApproval({ approvalId: '1', command: 'rm -rf build/', description: 'shell' },
      { onChoice: (choice: string) => { said.push(choice) } }, 'a')
    turn.dispatch({ type: 'send' })
    LAYERS['desk.escapeOpen()']!.up()

    key('Escape')
    expect(said).toEqual(['deny'])
    expect(desk.get().paletteOpen).toBe(true)
    expect(spies.stop).not.toHaveBeenCalled()
    key('Escape')
    expect(desk.get().paletteOpen).toBe(false)
    expect(spies.stop).not.toHaveBeenCalled()
    key('Escape')
    expect(spies.stop).toHaveBeenCalledTimes(1)
  })

  it('lets a parked approval leave Escape to the active conversation', () => {
    const said: string[] = []
    const approval = openApproval({ approvalId: '1', command: 'rm -rf build/', description: 'shell' },
      { onChoice: (choice: string) => { said.push(choice) } }, 'b')
    try {
      turn.dispatch({ type: 'send' })
      key('Escape')
      expect(said).toEqual([])
      expect(spies.stop).toHaveBeenCalledTimes(1)
    } finally {
      approval.close()
    }
  })
})
