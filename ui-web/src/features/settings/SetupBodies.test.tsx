// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { createElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import catalogue from '../../../../i18n/messages.json'
import { setGateway } from '../../rpc/gateway'
import { resetSources, setSources } from '../../state/sources'
import { install, modelSource, mount, snap, source as settingsSource } from '../../test/settingsHarness'
import { _resetForTests as resetModelSource, setDefaultPair } from '../model/source'
import { MemoryStepBody, ModelStepBody, WebStepBody } from './SetupBodies'
import { _resetForTests as resetSettingsSource, loadSettingsWithProviders, modelStepDone, webStepDone } from './source'
import * as store from './store'

import type { RpcTransport } from '../../rpc/transport'
import type { SettingsSnapshot } from './types'
import type { JSX } from 'react'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

vi.mock('../../state/toast', () => ({ show: () => {}, subscribe: () => () => {}, get: () => [] }))

beforeEach(() => {
  setSources({ settings: settingsSource, model: modelSource })
})

afterEach(() => {
  cleanup()
  store._resetForTests()
  vi.restoreAllMocks()
  resetSources()
})

/* Both panes render straight into the test container -- neither portals
   anywhere -- so a plain render plus the wizard's own refresh() is the whole
   setup, the same call the real wizard makes on its own. */
async function openBody(Pane: () => JSX.Element): Promise<void> {
  render(createElement(Pane))
  await act(async () => { await store.refresh() })
}

/* Nothing connected: off[0] is the row Providers' own effect opens. */
function noneConnected(): SettingsSnapshot {
  const data = snap()
  data.providers = data.providers.map((p) => ({ ...p, on: false }))
  return data
}

describe('ModelStepBody', () => {
  it('a role row with no provider opens the add form above on a vendor that serves it', async () => {
    /* The wizard has no providers page to switch to; sending the reader there
       changed a tab nobody can see. */
    const data = snap()
    data.providers = data.providers.map((p) => (p.id === 'openrouter' ? { ...p, on: false } : p))
    install(data)
    await openBody(ModelStepBody)
    expect(document.querySelector('.settings-padd')).toBeNull()
    await act(async () => { fireEvent.click(screen.getAllByText('gui.settings.roles.connect_openrouter')[0]!) })
    expect(store.get().provAdd).toBe('openrouter')
    expect(store.get().tab).not.toBe('provider')
    expect(document.querySelector('.settings-padd .settings-vpick')!.lastElementChild!.textContent).toBe('OpenRouter')
  })

  it('the vendor dropdown opens a scrolling list of fixed height and a pick swaps the form', async () => {
    /* A native select opens a popup as tall as the screen for fifty-odd
       vendors, and its height is not the page's to set. */
    install(noneConnected())
    await openBody(ModelStepBody)
    const field = document.querySelector('.settings-padd .settings-vpick') as HTMLButtonElement
    await act(async () => { fireEvent.click(field) })
    const list = document.querySelector('.settings-vlist') as HTMLElement
    expect(list.parentElement).toBe(document.body)
    expect(list.style.maxHeight).toBe('300px')
    const openrouter = screen.getByRole('option', { name: 'OpenRouter' })
    await act(async () => { fireEvent.click(openrouter) })
    expect(document.querySelector('.settings-vlist')).toBeNull()
    expect(store.get().provAdd).toBe('openrouter')
    expect(document.querySelector('.settings-padd .settings-vpick')!.lastElementChild!.textContent).toBe('OpenRouter')
  })

  it('Escape closes the vendor list without reaching anything behind it', async () => {
    install(noneConnected())
    await openBody(ModelStepBody)
    const behind = vi.fn()
    document.addEventListener('keydown', behind)
    await act(async () => { fireEvent.click(document.querySelector('.settings-padd .settings-vpick')!) })
    await act(async () => { fireEvent.keyDown(document.activeElement || document.body, { key: 'Escape' }) })
    document.removeEventListener('keydown', behind)
    expect(document.querySelector('.settings-vlist')).toBeNull()
    expect(behind).not.toHaveBeenCalled()
  })

  it('draws both cards on the empty snapshot, and never a wait shape', async () => {
    install()
    render(createElement(ModelStepBody))
    expect(document.querySelector('.settings-panel.settings-setup')!.getAttribute('data-section')).toBe('model')
    /* Before the payload: the real cards, counting the providers it knows of,
       which on the run this step exists for is none. */
    expect(document.querySelector('.settings-wait')).toBeNull()
    expect(screen.getByText('gui.settings.providers.title {"n":0}')).toBeTruthy()
    expect(screen.getByText('gui.settings.roles.title_card')).toBeTruthy()
    await act(async () => { await store.refresh() })
    expect(document.querySelector('.settings-wait')).toBeNull()
    expect(screen.getByText('gui.settings.providers.title {"n":2}')).toBeTruthy()
    expect(screen.getByText('gui.settings.roles.title_card')).toBeTruthy()
  })

  it('a connected row\'s trailing button disconnects it, calling the provider op directly', async () => {
    const { calls } = install()
    await openBody(ModelStepBody)
    const row = [...document.querySelectorAll('.settings-prow2')].find((r) => r.textContent?.includes('Anthropic'))!
    expect(row.querySelector('button')!.textContent).toBe('gui.settings.providers.disconnect')
    await act(async () => { fireEvent.click(row.querySelector('button')!) })
    expect(calls).toEqual([['provider', { op: 'disconnect', slug: 'anthropic' }]])
  })

  it('a connected row names the vendor once', async () => {
    install()
    await openBody(ModelStepBody)
    const row = [...document.querySelectorAll('.settings-prow2')].find((r) => r.textContent?.includes('Anthropic'))!
    expect(row.textContent).not.toContain('anthropic')
  })

  it('draws the rule under the add form, not between the card title and the form', async () => {
    install()
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    const form = document.querySelector('.settings-padd')!
    expect(form.previousElementSibling!.className).toContain('settings-ch')
    expect(form.nextElementSibling!.className).toContain('settings-prow2')
  })

  it('opens the add block on its own on an empty machine, with no Cancel button', async () => {
    install(noneConnected())
    await openBody(ModelStepBody)
    expect(document.querySelector('.settings-padd')).toBeTruthy()
    expect(screen.queryByText('gui.cancel')).toBeNull()
    expect(screen.queryByText('gui.settings.providers.add')).toBeNull()
  })

  it('groups the vendors the catalogue page\'s way, an aggregator by what it resells and not by its credential', async () => {
    const data = noneConnected()
    data.providers.push(
      { id: 'custom', name: 'Custom', models: [], configured: [], on: false, kind: 'endpoint', acceptsKey: true, gateway: true },
      { id: 'azure_openai', name: 'Azure', models: [], configured: [], on: false, kind: 'endpoint', acceptsKey: true, needsBase: true },
    )
    install(data)
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(document.querySelector('.settings-padd .settings-vpick')!) })
    const groups = [...document.querySelectorAll('.settings-vlist [role="group"]')]
    expect(groups.map((g) => g.getAttribute('aria-label'))).toEqual([
      'gui.settings.providers.filter_direct',
      'gui.settings.providers.filter_gateway',
      'gui.settings.providers.filter_oauth',
      'gui.model.kind.local',
    ])
    const inGroup = (label: string): string[] =>
      [...groups.find((g) => g.getAttribute('aria-label') === label)!.querySelectorAll('[role="option"]')].map((o) => o.lastElementChild!.textContent!)
    expect(inGroup('gui.settings.providers.filter_gateway')).toEqual(['OpenRouter', 'Custom'])
    expect(inGroup('gui.settings.providers.filter_direct')).toEqual(['Anthropic', 'OpenAI', 'Azure'])
    expect(inGroup('gui.settings.providers.filter_oauth')).toEqual(['MiniMax Global'])
    expect(inGroup('gui.model.kind.local')).toEqual(['Ollama'])
  })

  it('an aggregator takes an address too, filled and hinted from the one it ships with', async () => {
    const data = noneConnected()
    data.providers = data.providers.map((p) => (p.id === 'openrouter' ? { ...p, apiBase: '' } : p))
    install(data)
    await openBody(ModelStepBody)
    expect(screen.queryByLabelText('gui.settings.providers.base')).toBeNull()
    await act(async () => { fireEvent.click(document.querySelector('.settings-padd .settings-vpick')!) })
    await act(async () => { fireEvent.click(screen.getByRole('option', { name: 'OpenRouter' })) })
    const address = screen.getByLabelText('gui.settings.providers.base') as HTMLInputElement
    expect(address.value).toBe('https://openrouter.ai/api/v1')
    expect(address.placeholder).toBe('https://openrouter.ai/api/v1')
  })

  it('the add form connects a key-only vendor with its key alone, whatever address it was handed', async () => {
    /* The form draws no address field for a key-only vendor, but it was seeded
       with the address `model.options` hands over for display and sent it on
       Connect -- Gemini's bare host, stored in a section nobody typed it into. */
    const data = snap()
    data.providers = [...data.providers, {
      id: 'gemini', name: 'Gemini', models: [], configured: [], on: false, kind: 'key', acceptsKey: true,
      defaultApiBase: 'https://generativelanguage.googleapis.com',
    }]
    const { calls } = install(data)
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    await act(async () => { fireEvent.click(document.querySelector('.settings-padd .settings-vpick')!) })
    await act(async () => { fireEvent.click(screen.getByRole('option', { name: 'Gemini' })) })
    expect(screen.queryByLabelText('gui.settings.providers.base')).toBeNull()
    await act(async () => { fireEvent.change(screen.getByLabelText('gui.settings.providers.api_key'), { target: { value: 'AIza-new' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.connect')) })
    expect(calls.filter(([m]) => m === 'provider')).toEqual([['provider', { op: 'save_key', slug: 'gemini', api_key: 'AIza-new' }]])
  })

  it('the add form sends the address it draws', async () => {
    /* The other half of the rule above: a local deployment is reached by the
       address typed into the field the form shows for it. */
    const { calls } = install(snap())
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    await act(async () => { fireEvent.click(document.querySelector('.settings-padd .settings-vpick')!) })
    await act(async () => { fireEvent.click(screen.getByRole('option', { name: 'Ollama' })) })
    await act(async () => { fireEvent.change(screen.getByLabelText('gui.settings.providers.base'), { target: { value: 'http://localhost:11434' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.connect')) })
    expect(calls.filter(([m]) => m === 'provider')).toEqual([['provider', { op: 'save_key', slug: 'ollama', api_base: 'http://localhost:11434' }]])
  })

  it('connect asks the vendor first; a key it did not refuse is saved, the form closes, and the row carries the verdict', async () => {
    /* A 403 is reported but not refused -- vendors answer it for a region or a
       plan as well -- so the key is stored, the row keeps "Connected" in the
       warning colour with the note beside it, and a retry is offered. No
       second test on the side: the check already was the test. */
    const data = snap()
    const { calls } = install(data, {
      provider: async (op, params) => {
        calls.push(['provider', { op, ...params }])
        data.providers = data.providers.map((p) => (p.id === params.slug ? { ...p, on: true } : p))
        return { ...data }
      },
      checkKey: async (slug, params) => {
        calls.push(['checkKey', { slug, ...params }])
        return { ok: false, status: 'invalid_key', http_status: 403, error: 'HTTP 403', refused: false }
      },
    })
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    await act(async () => { fireEvent.change(screen.getByLabelText('gui.settings.providers.api_key'), { target: { value: '111' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.connect')) })
    const saved = calls.find(([m]) => m === 'provider')![1] as { op: string; slug: string }
    expect(saved.op).toBe('save_key')
    expect(calls.map(([m]) => m)).toEqual(['checkKey', 'provider'])
    expect(calls[0]![1]).toEqual({ slug: saved.slug, api_key: '111' })
    expect(document.querySelector('.settings-padd')).toBeNull()
    const row = (): Element => [...document.querySelectorAll('.settings-prow2')].find((r) => r.querySelector('.settings-pnote'))!
    const note = row().querySelector('.settings-pnote')!
    expect(note.textContent).toContain('gui.settings.providers.probe_invalid_saved')
    expect(note.getAttribute('data-tip')).toBe('HTTP 403')
    expect(note.hasAttribute('data-tip-wrap')).toBe(true)
    expect(note.getAttribute('aria-description')).toBe('HTTP 403')
    expect(row().querySelector('.settings-chip')!.className).toContain('settings-warn')
    expect(row().querySelector('.settings-chip')!.textContent).toBe('gui.settings.providers.connected')
    expect(screen.getByText('gui.settings.providers.probe_recheck')).toBeTruthy()
  })

  it('a stored key the vendor refuses on a re-check reads Key rejected; a 403 does not', async () => {
    /* `refused` is the backend's own verdict (a 401, or the key named invalid).
       `invalid_key` alone also covers a 403, which can mean a region, a plan or
       a proxy, so that row keeps "Connected". */
    const data = snap()
    let answer: { status: string; refused?: boolean } = { status: 'invalid_key', refused: true }
    install(data, { fetchModels: async () => ({ ...answer, models: [], error: 'HTTP 401' }) })
    await openBody(ModelStepBody)
    const chip = (): Element => [...document.querySelectorAll('.settings-prow2')].find((r) => r.textContent!.includes('OpenRouter'))!.querySelector('.settings-chip')!
    await act(async () => { await store.recheck('openrouter') })
    expect(chip().textContent).toBe('gui.settings.providers.key_rejected')
    expect(chip().className).toContain('settings-warn')
    answer = { status: 'invalid_key' }
    await act(async () => { await store.recheck('openrouter') })
    expect(chip().textContent).toBe('gui.settings.providers.connected')
    expect(chip().className).toContain('settings-warn')
  })

  it('a key the vendor refuses is not saved, and the form says so', async () => {
    const data = snap()
    const { calls } = install(data, {
      checkKey: async (slug, params) => {
        calls.push(['checkKey', { slug, ...params }])
        return { ok: false, status: 'invalid_key', http_status: 401, error: 'HTTP 401', refused: true }
      },
    })
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    await act(async () => { fireEvent.change(screen.getByLabelText('gui.settings.providers.api_key'), { target: { value: 'sk-never-issued' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.connect')) })
    expect(calls.map(([m]) => m)).toEqual(['checkKey'])
    expect(document.querySelector('.settings-padd')).not.toBeNull()
    const { slug } = calls[0]![1] as { slug: string }
    const vendor = data.providers.find((p) => p.id === slug)!.name
    expect(screen.getByRole('alert').textContent).toBe(`gui.settings.providers.key_refused {"vendor":"${vendor}"}`)
    expect(document.querySelectorAll('.settings-prow2')).toHaveLength(data.providers.filter((p) => p.on).length)
  })

  it('a check that cannot run does not hold the key back: saved, then tested on the side', async () => {
    const data = snap()
    const { calls } = install(data, {
      provider: async (op, params) => {
        calls.push(['provider', { op, ...params }])
        data.providers = data.providers.map((p) => (p.id === params.slug ? { ...p, on: true } : p))
        return { ...data }
      },
      checkKey: async () => { throw new Error('gateway gone') },
      fetchModels: async (slug, verify) => { calls.push([verify ? 'fetchModels:verify' : 'fetchModels', slug]); return { models: [], status: 'ok' } },
    })
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    await act(async () => { fireEvent.change(screen.getByLabelText('gui.settings.providers.api_key'), { target: { value: '111' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.connect')) })
    const saved = calls.find(([m]) => m === 'provider')![1] as { slug: string }
    expect(calls.map(([m]) => m)).toEqual(['provider', 'fetchModels:verify'])
    expect(calls[1]![1]).toBe(saved.slug)
    expect(document.querySelector('.settings-padd')).toBeNull()
  })

  it('a verified key says how many models the vendor named', async () => {
    const data = snap()
    install(data, {
      provider: async (_op, params) => {
        data.providers = data.providers.map((p) => (p.id === params.slug ? { ...p, on: true } : p))
        return { ...data }
      },
      checkKey: async () => ({ ok: true, status: 'valid', http_status: 200, models_count: 2, refused: false }),
    })
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    await act(async () => { fireEvent.change(screen.getByLabelText('gui.settings.providers.api_key'), { target: { value: 'sk-1' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.connect')) })
    const note = document.querySelector('.settings-pnote')!
    expect(note.getAttribute('data-tone')).toBe('ok')
    expect(note.textContent).toBe('gui.settings.providers.probe_valid {"n":2}')
  })

  it('a live read that succeeds reloads the offer, so the pickers list what the vendor named', async () => {
    const data = snap()
    let status = 'ok'
    const { calls } = install(data, {
      provider: async (_op, params) => {
        data.providers = data.providers.map((p) => (p.id === params.slug ? { ...p, on: true } : p))
        return { ...data }
      },
      fetchModels: async () => ({ status, models: [] }),
      reloadProviders: async () => {
        calls.push(['reloadProviders', null])
        return { ...data, model: 'from-the-reload' }
      },
    })
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    await act(async () => { fireEvent.change(screen.getByLabelText('gui.settings.providers.api_key'), { target: { value: 'sk-1' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.connect')) })
    expect(calls.filter(([m]) => m === 'reloadProviders')).toHaveLength(1)
    expect(store.get().snap.model).toBe('from-the-reload')

    status = 'invalid_key'
    await act(async () => { await store.recheck('openrouter') })
    await act(async () => { await store.sheetOpen('openrouter') })
    expect(calls.filter(([m]) => m === 'reloadProviders')).toHaveLength(1)

    status = 'ok'
    await act(async () => { await store.sheetOpen('openrouter') })
    expect(calls.filter(([m]) => m === 'reloadProviders')).toHaveLength(2)
  })

  it('a key with characters no key has is refused before anything is saved', async () => {
    const { calls } = install(snap())
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    await act(async () => {
      fireEvent.change(screen.getByLabelText('gui.settings.providers.api_key'), { target: { value: '\u{1F916} Generated with Claude Code' } })
    })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.connect')) })
    expect(calls.find(([m]) => m === 'provider')).toBeUndefined()
    expect(document.querySelector('.settings-padd')).not.toBeNull()
    expect(screen.getByText('gui.settings.providers.key_not_ascii').closest('.settings-padd')).not.toBeNull()
    expect(document.querySelector('.settings-inline-err')).toBeNull()
  })

  it('the data-sync body draws the embedding row alone, without calling it optional', async () => {
    install(snap())
    await openBody(MemoryStepBody)
    const names = [...document.querySelectorAll('.settings-rt')].map((el) => el.firstChild!.textContent)
    expect(names).toEqual(['gui.settings.roles.embedding'])
    expect(document.querySelectorAll('.settings-mpill').length).toBe(1)
    expect(document.querySelector('.settings-opttag')).toBeNull()
  })

  it('a key a public catalogue cannot confirm is said so plainly, with nothing to retry', async () => {
    const data = snap()
    install(data, {
      provider: async (_op, params) => {
        data.providers = data.providers.map((p) => (p.id === params.slug ? { ...p, on: true } : p))
        return { ...data }
      },
      checkKey: async () => ({ ok: false, status: 'key_unchecked', refused: false }),
    })
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    await act(async () => { fireEvent.change(screen.getByLabelText('gui.settings.providers.api_key'), { target: { value: '111' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.connect')) })
    const note = document.querySelector('.settings-pnote')!
    expect(note.textContent).toBe('gui.settings.providers.probe_unchecked')
    expect(note.getAttribute('data-tone')).toBe('muted')
    expect(screen.queryByText('gui.settings.providers.probe_recheck')).toBeNull()
  })

  it('a failed test checks again on request', async () => {
    const data = snap()
    install(data, {
      provider: async (_op, params) => {
        data.providers = data.providers.map((p) => (p.id === params.slug ? { ...p, on: true } : p))
        return { ...data }
      },
      checkKey: async () => ({ ok: false, status: 'network_error', refused: false }),
      fetchModels: async () => ({ status: 'ok', models: [] }),
    })
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    await act(async () => { fireEvent.change(screen.getByLabelText('gui.settings.providers.api_key'), { target: { value: 'sk-1' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.connect')) })
    expect(document.querySelector('.settings-pnote')!.textContent).toContain('gui.settings.providers.probe_unreachable')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.probe_recheck')) })
    expect(document.querySelector('.settings-pnote')!.getAttribute('data-tone')).toBe('ok')
  })

  it('a certificate this machine does not trust is named, not called unreachable', async () => {
    const data = snap()
    install(data, {
      provider: async (_op, params) => {
        data.providers = data.providers.map((p) => (p.id === params.slug ? { ...p, on: true } : p))
        return { ...data }
      },
      checkKey: async () => ({ ok: false, status: 'certificate_untrusted', refused: false }),
    })
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    await act(async () => { fireEvent.change(screen.getByLabelText('gui.settings.providers.api_key'), { target: { value: 'sk-1' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.connect')) })
    const note = document.querySelector('.settings-pnote')!
    expect(note.textContent).toContain('gui.settings.providers.probe_certificate')
    expect(note.getAttribute('data-tone')).toBe('warn')
  })

  it('a save that fails leaves the form open and tests nothing', async () => {
    const data = snap()
    const { calls } = install(data, {
      provider: async () => { throw { handled: true } },
    })
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    await act(async () => { fireEvent.change(screen.getByLabelText('gui.settings.providers.api_key'), { target: { value: 'sk-1' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.connect')) })
    expect(document.querySelector('.settings-padd')).not.toBeNull()
    expect(calls.filter(([m]) => String(m).startsWith('fetchModels'))).toEqual([])
  })

  it('the Cancel button is back once a provider is connected', async () => {
    install()
    await openBody(ModelStepBody)
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.providers.add')) })
    expect(screen.getByText('gui.cancel')).toBeTruthy()
  })
})

describe('WebStepBody', () => {
  it('draws the search and fetch cards with their vendor selects and ready/unset chips', async () => {
    install()
    await openBody(WebStepBody)
    expect(document.querySelector('.settings-panel.settings-setup')!.getAttribute('data-section')).toBe('tools')
    expect(document.querySelectorAll('.settings-card')).toHaveLength(2)
    expect(screen.getByText('gui.settings.setup.web_search')).toBeTruthy()
    expect(screen.getByText('gui.settings.setup.web_fetch')).toBeTruthy()
    expect(screen.getByRole('combobox', { name: 'gui.settings.tools.search_vendor, Serper' })).toBeTruthy()
    expect(screen.getByRole('combobox', { name: 'gui.settings.tools.fetch_vendor, Jina Reader' })).toBeTruthy()
    // The fixture's default search vendor (serper) carries no key yet; its
    // default fetch vendor (jina) needs none, so that card reads ready.
    expect(screen.getByText('gui.settings.setup.unset')).toBeTruthy()
    expect(screen.getByText('gui.settings.setup.ready')).toBeTruthy()
    // A search vendor that needs a key is asked for one: no optional tag.
    expect(screen.getByLabelText('gui.settings.tools.vendor_key {"name":"Serper"}')).toBeTruthy()
  })

  it('a search vendor with a key on file reads as ready', async () => {
    const data = snap()
    ;(data.raw.tools as Record<string, unknown>).web = { search: { provider: 'serper' }, providers: { serper: { apiKey: '****set****' } } }
    install(data)
    await openBody(WebStepBody)
    // Both cards read ready now: the search vendor has its key, and the fetch
    // vendor is the keyless jina.
    expect(screen.getAllByText('gui.settings.setup.ready')).toHaveLength(2)
    expect(screen.queryByText('gui.settings.setup.unset')).toBeNull()
  })

  it('a search vendor that needs no key reads as ready without one', async () => {
    const data = snap()
    ;(data.raw.tools as Record<string, unknown>).web = { search: { provider: 'keenable' } }
    install(data)
    await openBody(WebStepBody)
    // The same answer the tools page's blocker gives: Keenable searches keyless.
    expect(screen.getAllByText('gui.settings.setup.ready')).toHaveLength(2)
    expect(screen.queryByText('gui.settings.setup.unset')).toBeNull()
  })

  it('the keyless fetch vendor (jina) carries an optional tag and the keyless hint', async () => {
    install()
    await openBody(WebStepBody)
    expect(screen.getByLabelText('gui.settings.tools.vendor_key {"name":"Jina Reader"} · gui.settings.roles.optional')).toBeTruthy()
    expect(screen.getByText('gui.settings.setup.fetch_keyless_hint')).toBeTruthy()
    expect(screen.queryByText('gui.settings.setup.search_keyless_hint')).toBeNull()
  })

  it('the keyless search vendor (keenable) carries an optional tag and the keyless hint', async () => {
    const data = snap()
    // The fetch vendor is keyed here, so the one hint on the page is the
    // search card's -- which is what says a search key is optional.
    ;(data.raw.tools as Record<string, unknown>).web = { search: { provider: 'keenable' }, fetch: { provider: 'tavily' } }
    install(data)
    await openBody(WebStepBody)
    expect(screen.getByLabelText('gui.settings.tools.vendor_key {"name":"Keenable"} · gui.settings.roles.optional')).toBeTruthy()
    expect(screen.getByText('gui.settings.setup.search_keyless_hint')).toBeTruthy()
    expect(screen.queryByText('gui.settings.setup.fetch_keyless_hint')).toBeNull()
    // The keyed fetch vendor keeps the plain field, with no tag of its own.
    expect(screen.getByLabelText('gui.settings.tools.vendor_key {"name":"Tavily"}')).toBeTruthy()
  })

  it.each([
    ['keenable', 'jina'],
    ['keenable', 'keenable'],
  ])('keyless %s search and %s fetch: each card names its own role, not one sentence twice', async (search, fetch) => {
    const data = snap()
    ;(data.raw.tools as Record<string, unknown>).web = { search: { provider: search }, fetch: { provider: fetch } }
    install(data)
    await openBody(WebStepBody)
    const [searchCard, fetchCard] = Array.from(document.querySelectorAll<HTMLElement>('.settings-card'))
    expect(within(searchCard!).getByText('gui.settings.setup.search_keyless_hint')).toBeTruthy()
    expect(within(searchCard!).queryByText('gui.settings.setup.fetch_keyless_hint')).toBeNull()
    expect(within(fetchCard!).getByText('gui.settings.setup.fetch_keyless_hint')).toBeTruthy()
    expect(within(fetchCard!).queryByText('gui.settings.setup.search_keyless_hint')).toBeNull()
    // The harness answers keys, so hold the sentences themselves apart too.
    const words = catalogue.ui as Record<string, { en?: string; zh?: string }>
    for (const lang of ['en', 'zh'] as const) {
      expect(words['gui.settings.setup.search_keyless_hint']?.[lang]).not.toBe(words['gui.settings.setup.fetch_keyless_hint']?.[lang])
    }
  })

  it('a keyed fetch vendor carries no optional tag and no hint', async () => {
    const data = snap()
    ;(data.raw.tools as Record<string, unknown>).web = { fetch: { provider: 'tavily' } }
    install(data)
    await openBody(WebStepBody)
    expect(screen.getByLabelText('gui.settings.tools.vendor_key {"name":"Tavily"}')).toBeTruthy()
    expect(screen.queryByText('gui.settings.setup.search_keyless_hint')).toBeNull()
    expect(screen.queryByText('gui.settings.setup.fetch_keyless_hint')).toBeNull()
    // Neither vendor has a key, so neither card reads ready.
    expect(screen.getAllByText('gui.settings.setup.unset')).toHaveLength(2)
    expect(screen.queryByText('gui.settings.setup.ready')).toBeNull()
  })
})

describe('the dialog path', () => {
  it('opens the provider on the catalogue page, where the wizard disconnects in place', async () => {
    /* Was: the settings model page showed the same list with a "manage" button
       that paged into the detail. The catalogue page draws the detail beside
       the list instead, so there is nothing to page to and no manage button --
       the wizard, which has no detail pane, keeps its disconnect. */
    install()
    await mount('provider')
    expect(screen.queryByText('gui.settings.providers.manage')).toBeNull()
    const rows = [...document.querySelectorAll('.settings-tp-row')]
    expect(rows.length).toBeGreaterThan(0)
    /* Two columns: the list, and the provider it opened on. */
    expect(document.querySelector('.settings-tp')!.children.length).toBe(2)
  })
})

describe('the wizard step-done predicates', () => {
  afterEach(() => {
    setGateway(null)
    resetModelSource()
    resetSettingsSource()
  })

  /* Drives the real settings and model sources through a fake gateway --
     modelStepDone and webStepDone read their module state directly, so a
     canned SettingsSnapshot (which is all the harness above hands out) never
     reaches them. */
  async function loadRaw(
    tools: Record<string, unknown>,
    agentsDefaults: Record<string, unknown> = {},
    providers: Array<Record<string, unknown>> = [],
    rawProviders: Record<string, unknown> = {},
  ): Promise<void> {
    setGateway({
      call: async (method: string) => {
        if (method === 'settings.get') return { settings: { tools, agents: { defaults: agentsDefaults }, providers: rawProviders }, config_path: '~/.raven/config.json' }
        if (method === 'model.options') return { providers, model: '' }
        throw new Error(`unmocked ${method}`)
      },
      on: () => () => {},
      binary: () => () => {},
    } as unknown as RpcTransport)
    // The wizard's refresh runs the with-providers load; the step verdict reads both.
    await loadSettingsWithProviders()
  }

  it('modelStepDone needs both a connected provider and a default model', async () => {
    await loadRaw({})
    expect(modelStepDone()).toBe(false)
    await loadRaw({}, { model: 'claude-opus-4-5', provider: 'anthropic' })
    expect(modelStepDone()).toBe(false)
    await loadRaw({}, {}, [{ slug: 'anthropic', name: 'Anthropic', authenticated: true }])
    expect(modelStepDone()).toBe(false)
    await loadRaw({}, { model: 'claude-opus-4-5', provider: 'anthropic' }, [{ slug: 'anthropic', name: 'Anthropic', authenticated: true }])
    expect(modelStepDone()).toBe(true)
    // setDefaultPair is the same seam a persisted pick writes through.
    setDefaultPair('', '')
    expect(modelStepDone()).toBe(false)
  })

  it('webStepDone is set by either web tool vendor holding a key, the legacy leaf included', async () => {
    await loadRaw({})
    expect(webStepDone()).toBe(false)
    await loadRaw({ web: { providers: { serper: { apiKey: 'k' } } } })
    expect(webStepDone()).toBe(true)
    await loadRaw({ web: { search: { apiKey: 'legacy' } } })
    expect(webStepDone()).toBe(true)
    await loadRaw({ web: { fetch: { provider: 'tavily' }, providers: { tavily: { apiKey: 'k' } } } })
    expect(webStepDone()).toBe(true)
    await loadRaw({ web: { fetch: { provider: 'tavily' } } })
    expect(webStepDone()).toBe(false)
    // A borrowed model-provider key is a key on file, as the tools page reads it.
    await loadRaw({ web: { search: { provider: 'deepseek' } } }, {}, [], { deepseek: { apiKey: 'sk-llm' } })
    expect(webStepDone()).toBe(true)
  })
})
