// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { setTranslator } from '../../i18n/t'
import * as confirmStore from '../../state/confirm'
import * as lang from '../../state/lang'
import * as pageStore from '../../state/page'
import { resetSources, setSources } from '../../state/sources'
import { domSnapshot } from '../../test/domSnapshot'
import { installWsPane } from '../../test/wsPaneHarness'
import { BrowserApp } from './BrowserPage'
import * as store from './store';

import type { BrowserSource, ChromiumSource, LinksSource, UrlRow } from './types'

/* React refuses act() outside a test runner it recognizes unless told. */
;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const shellCalls: Array<[string, unknown]> = []

/* The island runs against the same two seams production wires up: a stand-in
   translator on setTranslator (it returns its key, so tests assert catalogue
   keys, not translations) and a source on sources.browser. */
function wire(source: BrowserSource, language: 'en' | 'zh' = 'en'): void {
  shellCalls.length = 0
  /* Which search engine a prose query goes to is the page's language, and the
     store is what holds it (state/lang/store.ts). */
  lang.set(language)
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: (text: string) => { shellCalls.push(['copy', text]); return Promise.resolve() } },
  })
  setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
  vi.spyOn(pageStore, 'show').mockImplementation(() => {})
  vi.spyOn(confirmStore, 'ask').mockImplementation((_t, _b, _l, fn) => fn())
  /* The browser view, standing open: the island only reads frames and tabs
     while its own view is the one on screen. */
  installWsPane({
    view: () => ({ tab: 'browser', open: true, picked: true }),
    show: (tab) => { shellCalls.push(['showWorkspace', tab]) },
  })
  setSources({ browser: source })
  document.body.innerHTML = '<div class="ws-body" id="wsBody"></div>'
}

function links(urls: UrlRow[]): { source: LinksSource; opened: string[] } {
  const opened: string[] = []
  const source: LinksSource = {
    embedded: false,
    urls: () => urls,
    openUrl: (u) => opened.push(u),
  }
  wire(source)
  return { source, opened }
}

function chromium(over: Partial<ChromiumSource> = {}): { source: ChromiumSource; calls: Array<[string, unknown]> } {
  const calls: Array<[string, unknown]> = []
  const source: ChromiumSource = {
    embedded: true,
    urls: () => [],
    frame: async () => ({ started: false }),
    open: async (p) => {
      calls.push(['open', p])
      return {}
    },
    watch: async (p) => {
      calls.push(['watch', p])
      return { watching: !!p.on }
    },
    mode: async () => ({}),
    close: async () => {
      calls.push(['close', null])
    },
    tabs: async (p) => {
      calls.push(['tabs', p])
      return { started: true, tabs: [] }
    },
    input: async (p) => {
      calls.push(['input', p])
    },
    onFrame: null,
    ...over,
  }
  wire(source)
  return { source, calls }
}

function mount() {
  const box = document.getElementById('wsBody')!
  store.setHost(box)
  return render(<BrowserApp />, { container: box })
}

afterEach(() => {
  cleanup()
  store._resetForTests()
  /* The language is module state as well, and a case that picked one must not
     be visible to the next. */
  lang._resetForTests()
  vi.restoreAllMocks()
  resetSources()
})

describe('browser island, links shape (the fixture source)', () => {
  it('shows one row per fetched url, kind and stamp included', () => {
    links([
      { url: 'https://api.example.com/docs', kind: 'fetch', at: 'just now' },
      { url: 'rate limits', kind: 'search', at: 'earlier' },
    ])
    mount()
    expect(screen.getByText('api.example.com/docs')).toBeTruthy()
    expect(screen.getByText('gui.ws.web_fetched · just now')).toBeTruthy()
    expect(screen.getByText('gui.ws.web_searched · earlier')).toBeTruthy()
  })

  it('shows the empty note when the agent has fetched nothing', () => {
    links([])
    mount()
    expect(screen.getByText('gui.ws.no_web')).toBeTruthy()
  })

  it('opens a row through the source, and offers open/copy on right-click', () => {
    const { opened } = links([{ url: 'https://a.example/x', kind: 'fetch', at: 'now' }])
    mount()
    const row = document.querySelector('[data-tip="https://a.example/x"]') as HTMLButtonElement & { _ctx?: () => Array<{ fn: () => void }> }
    act(() => row.click())
    expect(opened).toEqual(['https://a.example/x'])
    const items = row._ctx!()
    expect(items).toHaveLength(2)
    items[1]!.fn()
    expect(shellCalls).toContainEqual(['copy', 'https://a.example/x'])
  })

  it('keeps its rendered shape', () => {
    links([
      { url: 'https://api.example.com/docs', kind: 'fetch', at: 'just now' },
      { url: 'rate limits', kind: 'search', at: 'earlier' },
    ])
    mount()
    screen.getByText('api.example.com/docs')
    expect(domSnapshot(document.getElementById('wsBody')!)).toMatchSnapshot()
  })
})

describe('browser island, embedded shape (the rpc source)', () => {
  /* Every other test here calls store.onFrame directly, which is what a pushed
     frame ends up doing -- but only once hook() has put that handler on the
     source. Nothing asserted the wiring, so cutting it left the island deaf to
     the live layer with the suite green. */
  it('subscribes to pushed frames, and only when the source is embedded', () => {
    const { source } = chromium()
    expect(source.onFrame).toBeNull()
    store.hook()
    expect(source.onFrame).toBe(store.onFrame)

    const { source: plain } = links([])
    store.hook()
    expect((plain as { onFrame?: unknown }).onFrame).toBeUndefined()
  })

  it('says the surface is absent on -32601 and stops asking', async () => {
    chromium({
      frame: async () => {
        throw { code: -32601 }
      },
    })
    mount()
    expect(await screen.findByText('gui.br.absent_h')).toBeTruthy()
  })

  it('shows the unavailable note and the server-computed fix when there is no chromium', async () => {
    chromium({
      frame: async () => ({ available: false, reason: 'Chromium is not installed. Run: /srv/venv/bin/python -m playwright install chromium' }),
    })
    mount()
    expect(await screen.findByText('gui.br.unavail')).toBeTruthy()
    expect(screen.getByText('gui.br.unavail_w')).toBeTruthy()
    expect(
      await screen.findByText('Chromium is not installed. Run: /srv/venv/bin/python -m playwright install chromium'),
    ).toBeTruthy()
  })

  it('idles on the fetched links and opens one through browser.open', async () => {
    const { calls } = chromium({ urls: () => [{ url: 'https://raven.dev/spec', kind: 'fetch', at: 'now' }] })
    mount()
    expect(await screen.findByText('gui.br.idle')).toBeTruthy()
    const row = document.querySelector<HTMLElement>('[data-tip="https://raven.dev/spec"]')!
    await act(async () => row.click())
    expect(calls).toContainEqual(['open', { url: 'https://raven.dev/spec' }])
  })

  it('draws the stage, the tab strip and a watch lease once a page runs', async () => {
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a', title: 'Example' }),
      tabs: async () => ({
        started: true,
        tabs: [{ index: 0, url: 'https://example.com/a', title: 'Example', active: true }],
      }),
    })
    mount()
    expect(await screen.findByText('Example')).toBeTruthy()
    const box = document.getElementById('wsBody')!
    expect(box.querySelector('.bstage canvas.shot')).toBeTruthy()
    expect(box.querySelector('.btabs .btab[aria-current="true"]')).toBeTruthy()
    expect(box.dataset.view).toBe('web')
    expect(box.querySelector('.bbar input.url')).toBeTruthy()
  })

  it('routes the address bar: url-shaped input navigates, prose searches', async () => {
    const { calls } = chromium({ frame: async () => ({ started: true, url: 'https://example.com' }) })
    mount()
    const box = document.getElementById('wsBody')!
    await screen.findByText('gui.br.waiting')
    const bar = box.querySelector('.bbar input.url') as HTMLInputElement
    bar.value = 'example.org/docs'
    await act(async () => {
      fireEvent.keyDown(bar, { key: 'Enter' })
    })
    expect(calls).toContainEqual(['open', { url: 'example.org/docs' }])
    bar.value = 'rate limits'
    await act(async () => {
      fireEvent.keyDown(bar, { key: 'Enter' })
    })
    expect(calls).toContainEqual(['open', { url: 'https://duckduckgo.com/?q=rate%20limits' }])
    lang.set('zh')
    bar.value = '天气'
    await act(async () => {
      fireEvent.keyDown(bar, { key: 'Enter' })
    })
    expect(calls).toContainEqual(['open', { url: 'https://www.baidu.com/s?wd=%E5%A4%A9%E6%B0%94' }])
  })

  it('clears the address bar in the same tick the page closes', async () => {
    chromium({ frame: async () => ({ started: true, url: 'https://example.com/a' }) })
    mount()
    const box = document.getElementById('wsBody')!
    await screen.findByText('gui.br.waiting')
    const bar = box.querySelector('.bbar input.url') as HTMLInputElement
    /* What a running panel has already done to this node. It matters for what
       is being tested: an imperative write marks the input dirty, and from then
       on React's defaultValue no longer reaches it -- which is why the bar can
       hold an address the state has already dropped. */
    bar.value = 'https://example.com/a'
    await act(async () => {
      await store.closeBrowser()
    })
    /* The bar survives the swap to the idle view at the same position, so
       nothing rebuilds it: without a sync it would still show the address of
       the page that is no longer open until the next poll landed. */
    expect(bar.value).toBe('')
  })

  it('leaves a half-typed address alone when a frame lands mid-edit', async () => {
    chromium({ frame: async () => ({ started: true, url: 'https://example.com/a' }) })
    mount()
    const box = document.getElementById('wsBody')!
    await screen.findByText('gui.br.waiting')
    const bar = box.querySelector('.bbar input.url') as HTMLInputElement
    bar.focus()
    bar.value = 'half typed'
    await act(async () => {
      store.onFrame({ url: 'https://example.com/b', loading: false }, null)
    })
    expect(bar.value).toBe('half typed')
    bar.blur()
    await act(async () => {
      store.onFrame({ url: 'https://example.com/c', loading: false }, null)
    })
    expect(bar.value).toBe('https://example.com/c')
  })

  it('turns a failed navigation into the error page, and retry re-asks', async () => {
    const { calls } = chromium({
      frame: async () => ({ started: true, url: 'https://example.com' }),
      open: async (p) => {
        calls.push(['open', p])
        throw { message: 'boom' }
      },
    })
    mount()
    await screen.findByText('gui.br.waiting')
    await act(async () => {
      await store.open('https://dead.example')
    })
    expect(await screen.findByText('boom')).toBeTruthy()
    const asked = calls.filter(([k]) => k === 'open').length
    await act(async () => {
      screen.getByText('gui.plug.retry').click()
    })
    expect(calls.filter(([k]) => k === 'open').length).toBe(asked + 1)
  })

  it('shows the reason a key could not be pressed instead of dropping it', async () => {
    const { calls } = chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a' }),
      input: async (p) => {
        calls.push(['input', p])
        return { ok: false, error: 'the browser page is busy: waited 45s for the page lock' }
      },
    })
    mount()
    await screen.findByText('gui.br.waiting')
    await act(async () => {
      store.input({ kind: 'key', key: 'Escape' })
    })
    expect(calls).toContainEqual(['input', { kind: 'key', key: 'Escape' }])
    expect(await screen.findByText('the browser page is busy: waited 45s for the page lock')).toBeTruthy()
    /* The live view stays: a refused key is not a failed page. */
    expect(screen.queryByText('gui.br.error')).toBeNull()
    expect(screen.queryByText('gui.plug.retry')).toBeNull()
  })

  it('clears the refused-key note when the next key lands', async () => {
    let refuse = true
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a' }),
      input: async () => (refuse ? { ok: false, error: 'the browser page is busy' } : { ok: true }),
    })
    mount()
    await screen.findByText('gui.br.waiting')
    await act(async () => {
      store.input({ kind: 'key', key: 'Escape' })
    })
    expect(await screen.findByText('the browser page is busy')).toBeTruthy()
    refuse = false
    await act(async () => {
      store.input({ kind: 'key', key: 'Enter' })
    })
    expect(screen.queryByText('the browser page is busy')).toBeNull()
  })

  it('leaves the page alone when the key lands', async () => {
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a' }),
      input: async () => ({ ok: true }),
    })
    mount()
    await screen.findByText('gui.br.waiting')
    await act(async () => {
      store.input({ kind: 'key', key: 'Escape' })
    })
    expect(screen.queryByText('gui.br.error')).toBeNull()
  })

  it('drops the refused-key note when the page navigates', async () => {
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a' }),
      input: async () => ({ ok: false, error: 'the browser page is busy' }),
    })
    mount()
    await screen.findByText('gui.br.waiting')
    await act(async () => {
      store.input({ kind: 'key', key: 'Escape' })
    })
    expect(await screen.findByText('the browser page is busy')).toBeTruthy()
    /* A frame for the page the note is about leaves it alone: the reader keeps
       typing on the same page, and the note still describes it. */
    await act(async () => {
      store.onFrame({ url: 'https://example.com/a', loading: false }, null)
    })
    expect(screen.getByText('the browser page is busy')).toBeTruthy()
    /* A page the agent drove elsewhere is a different page, so the note goes. */
    await act(async () => {
      store.onFrame({ url: 'https://example.com/b', loading: false }, null)
    })
    expect(screen.queryByText('the browser page is busy')).toBeNull()
  })

  it('drops the refused-key note when the reader switches tabs', async () => {
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a' }),
      tabs: async (p) => {
        if (p.action === 'list') return { started: true, tabs: [] }
        /* The other tab is on the same url, which is what makes the url alone
           too weak a signal: the note has to leave with the switch. */
        return { started: true, url: 'https://example.com/a', tabs: [] }
      },
      input: async () => ({ ok: false, error: 'the browser page is busy' }),
    })
    mount()
    await screen.findByText('gui.br.waiting')
    await act(async () => {
      store.input({ kind: 'key', key: 'Escape' })
    })
    expect(await screen.findByText('the browser page is busy')).toBeTruthy()
    await act(async () => {
      await store.tabsAct('activate', { index: 1 })
    })
    expect(screen.queryByText('the browser page is busy')).toBeNull()
  })

  it('drops the refused-key note when the reader closes the active tab', async () => {
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a' }),
      tabs: async (p) => {
        if (p.action !== 'close') {
          return {
            started: true,
            url: 'https://example.com/a',
            tabs: [
              { index: 0, url: 'https://example.com/a' },
              { index: 1, url: 'https://example.com/a', active: true },
            ],
          }
        }
        /* The neighbour that takes over holds the same url, so the url alone is
           too weak a signal that the reader moved to another page. */
        return {
          started: true,
          url: 'https://example.com/a',
          tabs: [{ index: 0, url: 'https://example.com/a', active: true }],
        }
      },
      input: async () => ({ ok: false, error: 'the browser page is busy' }),
    })
    mount()
    await screen.findByText('gui.br.waiting')
    await act(async () => {
      await store.tabsAct('list')
    })
    await act(async () => {
      store.input({ kind: 'key', key: 'Escape' })
    })
    expect(await screen.findByText('the browser page is busy')).toBeTruthy()
    await act(async () => {
      await store.tabsAct('close', { index: 1 })
    })
    expect(screen.queryByText('the browser page is busy')).toBeNull()
  })

  it('keeps the refused-key note when a background tab is closed', async () => {
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a' }),
      tabs: async (p) => {
        if (p.action !== 'close') {
          return {
            started: true,
            url: 'https://example.com/a',
            tabs: [
              { index: 0, url: 'https://example.com/a', active: true },
              { index: 1, url: 'https://example.com/a' },
            ],
          }
        }
        return {
          started: true,
          url: 'https://example.com/a',
          tabs: [{ index: 0, url: 'https://example.com/a', active: true }],
        }
      },
      input: async () => ({ ok: false, error: 'the browser page is busy' }),
    })
    mount()
    await screen.findByText('gui.br.waiting')
    await act(async () => {
      await store.tabsAct('list')
    })
    await act(async () => {
      store.input({ kind: 'key', key: 'Escape' })
    })
    expect(await screen.findByText('the browser page is busy')).toBeTruthy()
    await act(async () => {
      await store.tabsAct('close', { index: 1 })
    })
    expect(screen.getByText('the browser page is busy')).toBeTruthy()
  })

  it('keeps the panel on its page when a tab action is refused', async () => {
    const listed = [{ index: 0, url: 'https://example.com/a', title: 'Example', active: true }]
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a', title: 'Example' }),
      tabs: async (p) => {
        if (p.action === 'list') return { started: true, url: 'https://example.com/a', tabs: listed }
        return { ok: false, error: 'the browser page is busy: waited 45s for the page lock' }
      },
    })
    mount()
    const box = document.getElementById('wsBody')!
    await screen.findByText('Example')
    await act(async () => {
      await store.tabsAct('list')
    })
    await act(async () => {
      await store.tabsAct('close', { index: 1 })
    })
    /* A refusal is not a stopped browser: the stage, the address and the strip
       stay on the page the reader was looking at, and the reason arrives beside
       it rather than as the failed-navigation card over the whole stage. */
    expect(store.get().started).toBe(true)
    expect(store.get().url).toBe('https://example.com/a')
    expect(store.get().tabs).toEqual(listed)
    expect(await screen.findByText('the browser page is busy: waited 45s for the page lock')).toBeTruthy()
    expect(box.querySelector('.bstage')).toBeTruthy()
    expect(box.querySelector('.berr')).toBeNull()
    expect(screen.queryByText('gui.br.idle')).toBeNull()
  })

  it('does not report a page-level error as a refused tab action', async () => {
    const listed = [{ index: 0, url: 'https://example.com/a', title: 'Example', active: true }]
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a', title: 'Example' }),
      tabs: async (p) => {
        if (p.action === 'list') return { started: true, url: 'https://example.com/a', tabs: listed }
        /* The action succeeded; the error is the page's own refused
           navigation, not the tab action's refusal. */
        return {
          ok: true,
          started: true,
          url: 'https://example.com/a',
          tabs: listed,
          error: 'this page refused a navigation',
        }
      },
    })
    mount()
    await screen.findByText('Example')
    await act(async () => {
      await store.tabsAct('list')
    })
    await act(async () => {
      await store.tabsAct('close', { index: 1 })
    })
    expect(store.get().started).toBe(true)
    expect(store.get().url).toBe('https://example.com/a')
    expect(store.get().tabs).toEqual(listed)
    expect(screen.queryByText('this page refused a navigation')).toBeNull()
  })

  it('clears the refused-key note when the agent switches to a tab with the same url', async () => {
    let switched = false
    const tabsNow = () => [
      { index: 0, url: 'https://example.com/a', active: !switched },
      { index: 1, url: 'https://example.com/a', active: switched },
    ]
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a' }),
      tabs: async (p) =>
        p.action === 'list'
          ? { started: true, tabs: tabsNow() }
          : { started: true, url: 'https://example.com/a', tabs: tabsNow() },
      input: async () => ({ ok: false, error: 'the browser page is busy' }),
    })
    mount()
    await screen.findByText('gui.br.waiting')
    await act(async () => {
      await store.tabsAct('list')
    })
    await act(async () => {
      store.input({ kind: 'key', key: 'Escape' })
    })
    expect(await screen.findByText('the browser page is busy')).toBeTruthy()
    /* The agent switches tabs without tabsAct; both tabs hold the same url,
       so the frame url alone cannot carry the note off the page. */
    switched = true
    await act(async () => {
      await store.tabsSync()
    })
    expect(screen.queryByText('the browser page is busy')).toBeNull()
  })

  it('clears the refused-key note when the agent closes the active tab onto a same-url neighbour', async () => {
    let closed = false
    /* The id is what the strip cannot show: closing the active tab moves tab 1
       into slot 0, so the index and the url are unchanged while the page under
       the reader is a different one. */
    const tabsNow = () =>
      closed
        ? [{ id: 1, index: 0, url: 'https://example.com/a', active: true }]
        : [
            { id: 0, index: 0, url: 'https://example.com/a', active: true },
            { id: 1, index: 1, url: 'https://example.com/a' },
          ]
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a' }),
      tabs: async (p) =>
        p.action === 'list'
          ? { started: true, tabs: tabsNow() }
          : { started: true, url: 'https://example.com/a', tabs: tabsNow() },
      input: async () => ({ ok: false, error: 'the browser page is busy' }),
    })
    mount()
    await screen.findByText('gui.br.waiting')
    await act(async () => {
      await store.tabsAct('list')
    })
    await act(async () => {
      store.input({ kind: 'key', key: 'Escape' })
    })
    expect(await screen.findByText('the browser page is busy')).toBeTruthy()
    /* The agent closes the active tab; the note was refused on the page that
       just went away, even though the slot and the url are the same. */
    closed = true
    await act(async () => {
      await store.tabsSync()
    })
    expect(screen.queryByText('the browser page is busy')).toBeNull()
  })

  it('keeps the refused-key note when the agent closes a background tab with the same url', async () => {
    let closed = false
    const tabsNow = () =>
      closed
        ? [{ id: 0, index: 0, url: 'https://example.com/a', active: true }]
        : [
            { id: 0, index: 0, url: 'https://example.com/a', active: true },
            { id: 1, index: 1, url: 'https://example.com/a' },
          ]
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a' }),
      tabs: async (p) =>
        p.action === 'list'
          ? { started: true, tabs: tabsNow() }
          : { started: true, url: 'https://example.com/a', tabs: tabsNow() },
      input: async () => ({ ok: false, error: 'the browser page is busy' }),
    })
    mount()
    await screen.findByText('gui.br.waiting')
    await act(async () => {
      await store.tabsAct('list')
    })
    await act(async () => {
      store.input({ kind: 'key', key: 'Escape' })
    })
    expect(await screen.findByText('the browser page is busy')).toBeTruthy()
    /* The active page never moved, so the note still describes what is shown. */
    closed = true
    await act(async () => {
      await store.tabsSync()
    })
    expect(screen.getByText('the browser page is busy')).toBeTruthy()
  })

  it('folds the stale page away when a tab action finds the browser unavailable', async () => {
    const listed = [{ id: 0, index: 0, url: 'https://example.com/a', title: 'Example', active: true }]
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a', title: 'Example' }),
      tabs: async (p) =>
        p.action === 'list'
          ? { started: true, url: 'https://example.com/a', tabs: listed }
          : { ok: false, error: 'playwright is not installed', available: false },
    })
    mount()
    await screen.findByText('gui.br.waiting')
    await act(async () => {
      await store.tabsAct('list')
    })
    await act(async () => {
      await store.tabsAct('close', { index: 1 })
    })
    /* An unavailable browser is not a refused tab action: there is no page
       left, so the stage folds away and the panel says why, instead of
       keeping a stale screenshot behind a passing note. */
    expect(store.get().avail).toBe(false)
    expect(store.get().started).toBe(false)
    expect(store.get().url).toBe('')
    expect(store.get().tabs).toEqual([])
    expect(store.get().inputNote).toBe('')
    expect(screen.queryByText('playwright is not installed')).toBeTruthy()
    expect(document.getElementById('wsBody')!.querySelector('.bstage')).toBeNull()
  })

  it('keeps its rendered shape', async () => {
    chromium({
      frame: async () => ({ started: true, url: 'https://example.com/a', title: 'Example' }),
      tabs: async () => ({
        started: true,
        tabs: [{ index: 0, url: 'https://example.com/a', title: 'Example', active: true }],
      }),
    })
    mount()
    await screen.findByText('Example')
    expect(domSnapshot(document.getElementById('wsBody')!)).toMatchSnapshot()
  })

  it('puts a disabled navigation button\'s label on its enabled wrapper', async () => {
    chromium({ frame: async () => ({ started: true, url: 'https://example.com/a' }) })
    mount()
    await screen.findByText('gui.br.waiting')
    for (const [cls, label] of [
      ['.bk', 'gui.br.back'],
      ['.fw', 'gui.br.forward'],
      ['.brl', 'gui.br.reload'],
    ] as const) {
      const button = document.querySelector<HTMLButtonElement>(`.bbar .nav ${cls}`)!
      expect(button.hasAttribute('data-tip'), cls).toBe(false)
      const holder = button.parentElement as HTMLElement
      expect(holder.matches('span.tip-wrap'), cls).toBe(true)
      expect(holder.dataset.tip, cls).toBe(label)
      expect(holder.hasAttribute('disabled'), cls).toBe(false)
    }
    expect(document.querySelector<HTMLButtonElement>('.bbar .bk')!.disabled).toBe(true)
    expect(document.querySelector<HTMLButtonElement>('.bbar .fw')!.disabled).toBe(true)
  })
})
