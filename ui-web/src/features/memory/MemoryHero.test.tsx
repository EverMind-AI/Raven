// @vitest-environment happy-dom
/* The banner over the memory page: its counts are the kind switch, its eyebrow
   names the store it reads, and a page with no store to read draws dashes and
   the nebula rather than four zeros. happy-dom has no canvas, so the figure is
   stood in for by a canvas that records the shape it was handed. */
import { act, cleanup, render, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { resetTranslator, setTranslator, t } from '../../i18n/t'
import * as confirmStore from '../../state/confirm'
import * as lang from '../../state/lang/store'
import { PAGES } from '../../state/pages'
import { resetSources, setSources } from '../../state/sources'
import { heroState } from './MemoryHero'
import { MemoryApp } from './MemoryPage'
import * as store from './store'

import type { MemItem, MemStats, MemorySource } from './types'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const figure = vi.hoisted(() => ({ shapes: [] as string[] }))

vi.mock('./MemoryFigure', async () => {
  const { createElement } = await import('react')
  return {
    MemoryFigure: ({ shape }: { shape: string }) => {
      figure.shapes.push(shape)
      return createElement('canvas', { className: 'memfig', 'aria-hidden': 'true' })
    },
  }
})

function item(over: Partial<MemItem> = {}): MemItem {
  return {
    id: 'm1',
    kind: 'episode',
    subject: 'shipped the island',
    summary: 'what the session did',
    body: 'the long form of the episode',
    timestamp: '2026-08-19T08:00:00Z',
    session_id: 's1',
    ...over,
  }
}

function install(over: Partial<MemorySource> = {}, stats: MemStats | null = null) {
  const source: MemorySource = {
    stats: async () => stats,
    list: async () => ({ items: [item()], total: 1 }),
    setBackend: async () => ({ applied: true }),
    setCloudKey: async () => ({ applied: true }),
    probeCloud: async () => ({ status: 'ok' }),
    switchStatus: async () => ({ active: false, turns: 0 }),
    applyRuntime: async () => ({ ok: true }),
    startLocal: async () => ({ ok: true, running: true, base_url: '' }),
    ...over,
  }
  setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
  vi.spyOn(confirmStore, 'ask').mockImplementation((_t, _b, _l, fn) => fn())
  setSources({ memory: source })
  document.body.innerHTML = '<div class="app">' + PAGES.map(
    (p) => `<section class="page" id="${p.id}" data-open="false"><div class="work"><div class="wrap" id="${p.bodyId}"></div></div></section>`,
  ).join('') + '</div>'
  return { source }
}

async function mount() {
  const view = render(<MemoryApp />, { container: document.getElementById('memoryBody')! })
  await act(async () => {
    store.setKind('episode')
    store.open()
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
  return view
}

const hero = (): HTMLElement => document.querySelector('.memhero') as HTMLElement
const counts = (): HTMLButtonElement[] => Array.from(hero().querySelectorAll<HTMLButtonElement>('.memkpi'))
const values = (): string[] => counts().map((b) => b.querySelector('.memkpi-v')?.textContent ?? '')
const lastShape = (): string | undefined => figure.shapes[figure.shapes.length - 1]

const ZEROS = { episodes: 0, profiles: 0, agent_cases: 0, agent_skills: 0 }
const COUNTS = { episodes: 3, profiles: 1, agent_cases: 2, agent_skills: 4 }
const both = { ...ZEROS, available_backends: ['everos', 'everos-cloud'] }

afterEach(() => {
  cleanup()
  act(() => { store._resetForTests() })
  vi.restoreAllMocks()
  resetSources()
  resetTranslator()
  lang._resetForTests()
  figure.shapes.length = 0
})

describe('the memory banner', () => {
  it('counts are the kind switch', async () => {
    const asked: string[] = []
    install(
      {
        list: async (req) => {
          asked.push(req.kind)
          return { items: [item()], total: 1 }
        },
      },
      { ok: true, backend: 'everos', episodes: 2329, profiles: 1, agent_cases: 148, agent_skills: 50 },
    )
    await mount()
    expect(values()).toEqual(['2,329', '1', '148', '50'])
    expect(counts().map((b) => b.querySelector('.memkpi-k')?.textContent)).toEqual([
      'gui.mem.tab_episode', 'gui.mem.tab_profile', 'gui.mem.tab_case', 'gui.mem.tab_skill',
    ])
    expect(counts().map((b) => b.getAttribute('aria-pressed'))).toEqual(['true', 'false', 'false', 'false'])
    expect(counts().every((b) => !b.disabled)).toBe(true)
    expect(lastShape()).toBe('helix')

    await act(async () => {
      within(hero()).getByText('gui.mem.tab_case').click()
    })
    expect(asked).toContain('agent_case')
    expect(counts().map((b) => b.getAttribute('aria-pressed'))).toEqual(['false', 'false', 'true', 'false'])
    expect(lastShape()).toBe('cube')
  })

  /* Real numbers in every case, and no `ok: false`: the dashes, the disabled
     switch and the nebula have to come from the pane each case names, not from
     a missing or failed stats read. */
  describe('no store to read shows dashes', () => {
    const cases: Array<[string, store.MemPane, Partial<MemorySource>, MemStats, string]> = [
      ['the fixture\'s down note', 'down', { list: async () => { throw { down: true } } }, COUNTS, 'gui.mem.down'],
      ['a note in place of the store', 'note', { list: async () => ({ items: [], total: 0, note: 'kept elsewhere' }) }, COUNTS, 'kept elsewhere'],
      ['a list read that fails', 'error', { list: async () => { throw new Error('engine offline') } }, COUNTS, 'gui.mem.err_t'],
      ['the cloud backend with no key', 'cloudKey', {}, { ...both, ...COUNTS, backend: 'everos-cloud', cloud_key_set: false }, 'gui.mem.cloud_t'],
      ['the local backend with no server', 'localStart', {}, { ...both, ...COUNTS, backend: 'everos', local_running: false }, 'gui.mem.local_t'],
    ]
    for (const [name, pane, over, stats, says] of cases) {
      it(name, async () => {
        install(over, stats)
        await mount()
        expect(store.paneState(store.get())).toBe(pane)
        expect(within(document.querySelector('.two-pane-main') as HTMLElement).getByText(says)).toBeTruthy()
        expect(values()).toEqual(['—', '—', '—', '—'])
        expect(counts().every((b) => b.disabled)).toBe(true)
        expect(counts().some((b) => b.getAttribute('aria-pressed') === 'true')).toBe(false)
        expect(heroState(store.get())).toMatchObject({ counts: false, switchable: false, shape: 'nebula' })
        expect(lastShape()).toBe('nebula')
      })
    }
  })

  /* One kind's count read failed: memory.stats answers ok: false with four
     zeros and no note, and the list still answers. The zeros are not counts,
     but the banner is the page's only kind switch, so it stays one. */
  it('keeps the switch when only the counts failed', async () => {
    const asked: string[] = []
    install(
      {
        list: async (req) => {
          asked.push(req.kind)
          return { items: [item()], total: 1 }
        },
      },
      { ...ZEROS, ok: false, backend: 'everos' },
    )
    await mount()
    expect(store.paneState(store.get())).toBe('store')
    expect(values()).toEqual(['—', '—', '—', '—'])
    expect(counts().every((b) => !b.disabled)).toBe(true)
    expect(counts().map((b) => b.getAttribute('aria-pressed'))).toEqual(['true', 'false', 'false', 'false'])
    expect(heroState(store.get())).toMatchObject({ counts: false, switchable: true, shape: 'helix' })
    expect(lastShape()).toBe('helix')

    await act(async () => {
      within(hero()).getByText('gui.mem.tab_case').click()
    })
    expect(asked).toContain('agent_case')
    expect(counts().map((b) => b.getAttribute('aria-pressed'))).toEqual(['false', 'false', 'true', 'false'])
    expect(lastShape()).toBe('cube')
  })

  it('names the backend only when it is EverOS', async () => {
    const eyebrow = (): Element | null => hero().querySelector('.memhero-eyebrow')

    install({}, { ...ZEROS, backend: 'everos' })
    await mount()
    expect(eyebrow()?.textContent).toContain('gui.mem.src_local')
    expect(heroState(store.get()).source).toBe('gui.mem.src_local')
    cleanup()
    act(() => { store._resetForTests() })

    install({}, { ...ZEROS, backend: 'everos-cloud', cloud_key_set: true })
    await mount()
    expect(eyebrow()?.textContent).toContain('gui.mem.src_cloud')
    cleanup()
    act(() => { store._resetForTests() })

    for (const backend of [null, 'mem0']) {
      install({}, { ...ZEROS, backend })
      await mount()
      expect(eyebrow()).toBeNull()
      expect(heroState(store.get()).source).toBeNull()
      cleanup()
      act(() => { store._resetForTests() })
    }
  })

  it('disables the counts during a switch', async () => {
    let land: (() => void) | null = null
    install(
      {
        stats: async () => ({ ...both, episodes: 7, backend: 'everos' }),
        setBackend: () => new Promise<{ applied: boolean }>((resolve) => {
          land = () => resolve({ applied: true })
        }),
      },
      { ...both, episodes: 7, backend: 'everos' },
    )
    await mount()
    expect(values()[0]).toBe('7')
    await act(async () => {
      store.switchBackend('everos-cloud')
      await Promise.resolve()
    })
    expect(store.get().switching).toBe(true)
    expect(values()).toEqual(['—', '—', '—', '—'])
    expect(counts().every((b) => b.disabled)).toBe(true)
    expect(counts().some((b) => b.getAttribute('aria-pressed') === 'true')).toBe(false)
    expect(lastShape()).toBe('nebula')
    await act(async () => { land!(); await Promise.resolve(); await Promise.resolve() })
  })

  /* The italic word is the English title's; a CJK title has no Latin word to
     set in a serif, and the catalogue leaves its accent empty. */
  it('sets the accent word apart only where the title has one', async () => {
    install({}, { ...ZEROS, backend: 'everos' })
    resetTranslator()
    act(() => { lang.set('en') })
    await mount()
    const title = (): HTMLElement => hero().querySelector('.memhero-title') as HTMLElement
    expect(title().textContent).toBe('What Raven remembers')
    expect(title().querySelector('.memhero-accent')?.textContent).toBe('remembers')

    act(() => { lang.set('zh') })
    expect(title().querySelector('.memhero-accent')).toBeNull()
    expect(title().textContent).toBe(t('gui.mem.hero_title'))
    expect(title().textContent).not.toContain('{accent}')
  })
})
