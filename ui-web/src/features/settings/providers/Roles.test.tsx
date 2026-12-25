// @vitest-environment happy-dom
import { act, cleanup, fireEvent, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetSources, setSources } from '../../../state/sources'
import { install, modelSource, mount, settle, snap, source as settingsSource } from '../../../test/settingsHarness'
import * as store from '../store'
import { ROLES, ROLE_GROUPS, everosLocked, followsChat, roleProviders, roleValue, rolesUsing } from './Roles'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

vi.mock('../../../state/toast', () => ({ show: () => {}, subscribe: () => () => {}, get: () => [] }))


beforeEach(() => {
  setSources({ settings: settingsSource, model: modelSource })
})

afterEach(() => {
  cleanup()
  store._resetForTests()
  vi.restoreAllMocks()
  resetSources()
})

const role = (id: string) => ROLES.find((r) => r.id === id)!
const pill = (roleName: string): HTMLElement => screen.getByLabelText(`gui.settings.roles.change {"role":"${roleName}"}`)
/* One picker for the whole page since 2026-09-20: the composer's, at the body. */
const picker = (): HTMLElement => document.querySelector('.mpick') as HTMLElement
/* The picker is one list grouped by provider, so a model is reached through
   its group: the named provider's where one is given, the first group listing
   it otherwise. */
const group = (name: string): HTMLElement =>
  [...picker().querySelectorAll<HTMLElement>('.model-group')]
    .find((g) => g.querySelector('.model-group-hd .nm')?.textContent?.includes(name))!
const pick = async (roleName: string, model: string, providerName?: string): Promise<void> => {
  await act(async () => { fireEvent.click(pill(roleName)) })
  const scope = providerName ? group(providerName) : picker()
  await act(async () => { fireEvent.click(within(scope).getAllByText(model)[0]!) })
}
const sets = (calls: Array<[string, unknown]>) => calls.filter(([m]) => m === 'set').map(([, a]) => a)
/* OpenAI connected with one image model, as `model.options` answers a key whose
   list carries gpt-image-2. */
const withOpenAI = (): ReturnType<typeof snap> => {
  const data = snap()
  data.providers = data.providers.map((p) => (p.id === 'openai'
    ? { ...p, on: true, models: ['gpt-image-2'], configured: ['gpt-image-2'],
        labels: { 'gpt-image-2': { label: 'gpt-image-2', kind: 'image' } } }
    : p))
  return data
}
/* MiniMax connected with one video model; the registry marks it for both media
   tools. */
const withMiniMax = (data = snap()): ReturnType<typeof snap> => {
  data.providers = [...data.providers, {
    id: 'minimax', name: 'MiniMax (Global)', models: ['MiniMax-Hailuo-2.3'], configured: ['MiniMax-Hailuo-2.3'],
    on: true, kind: 'key', acceptsKey: true, imageApi: true, videoApi: true,
    labels: { 'MiniMax-Hailuo-2.3': { label: 'MiniMax-Hailuo-2.3', kind: 'video' } },
  }]
  return data
}
/* A row whose model the catalogue states a window for: the Auto-to-fixed
   switch then writes that figure without asking. */
const withKnownWindow = (data: ReturnType<typeof snap>, window = 128000): ReturnType<typeof snap> => {
  data.providers = data.providers.map((p) => (p.id === data.curProvider
    ? { ...p, labels: { ...p.labels, [data.model]: { label: data.model, context_window: window, kind: 'text' } } }
    : p))
  return data
}

describe('model roles', () => {
  it('the role groups partition ROLES without overlap or omission', () => {
    const grouped = ROLE_GROUPS.flatMap(group => group.roles.map(r => r.id))
    expect(new Set(grouped).size).toBe(grouped.length)
    expect([...grouped].sort()).toEqual(ROLES.map(r => r.id).sort())
  })

  it.each([
    ['title', 'claude-sonnet-4-5', 'Anthropic'],
    ['embedding', 'text-embedding-3-small', 'OpenRouter'],
  ])('allows the %s role to change during a composer provider catalogue refresh', async (slot, model, provider) => {
    const { calls } = install()
    setSources({ model: {
      providers: modelSource.providers,
      persist: modelSource.persist,
      openSettings: modelSource.openSettings,
      loading: () => true,
    } })
    await mount('model')
    await pick(`gui.settings.roles.${slot}`, model, provider)
    expect(calls).toEqual(slot === 'title' ? [
      ['set', { key: 'sessionTitle.model', value: 'claude-sonnet-4-5' }],
      ['set', { key: 'sessionTitle.provider', value: 'anthropic' }],
    ] : [
      ['everosSet', { section: 'embedding', model: 'text-embedding-3-small', provider: 'openrouter' }],
    ])
  })

  it('a keyed role writes its model then its provider; clearing writes null to both', async () => {
    const data = snap()
    data.raw.sessionTitle = { model: 'anthropic/claude-sonnet-4-5', provider: 'openrouter' }
    const { calls } = install(data)
    await mount('model')
    expect(pill('gui.settings.roles.title').textContent).toContain('anthropic/claude-sonnet-4-5')
    await pick('gui.settings.roles.title', 'claude-sonnet-4-5')
    expect(sets(calls)).toEqual([
      { key: 'sessionTitle.model', value: 'claude-sonnet-4-5' },
      { key: 'sessionTitle.provider', value: 'anthropic' },
    ])
    calls.length = 0
    await act(async () => { fireEvent.click(screen.getByLabelText('gui.settings.roles.clear {"role":"gui.settings.roles.title"}')) })
    expect(sets(calls)).toEqual([
      { key: 'sessionTitle.model', value: null },
      { key: 'sessionTitle.provider', value: null },
    ])
  })

  it('reads a keyed role from whichever spelling the config file carries', async () => {
    const camel = snap()
    camel.raw.sessionTitle = { model: 'claude-haiku-4-5', provider: 'anthropic' }
    expect(roleValue(role('title'), camel)).toEqual({ model: 'claude-haiku-4-5', provider: 'anthropic' })

    const snake = snap()
    snake.raw.session_title = { model: 'claude-haiku-4-5', provider: 'anthropic' }
    expect(roleValue(role('title'), snake)).toEqual({ model: 'claude-haiku-4-5', provider: 'anthropic' })

    install(snake)
    await mount('model')
    expect(pill('gui.settings.roles.title').textContent).toContain('claude-haiku-4-5')
  })

  it('the chat role writes through pickModel and reloads', async () => {
    const { calls } = install()
    await mount('model')
    await pick('gui.settings.roles.chat', 'claude-sonnet-4-5')
    expect(calls).toEqual([['pickModel', { model: 'claude-sonnet-4-5', provider: 'anthropic' }]])
  })

  it('a chat pick the gateway cannot chat on yet sets the restart flag', async () => {
    /* A first run: the write landed and the process has no loop to serve it.
       The flag is what the onboarding wizard's frame reads to say so. */
    install(snap(), { pickModel: async () => true })
    await mount('model')
    expect(store.get().needsRestart).toBe(false)
    await pick('gui.settings.roles.chat', 'claude-sonnet-4-5')
    expect(store.get().needsRestart).toBe(true)
  })

  it('an OpenRouter image pick writes the selection, naming no provider, then unhides the tool', async () => {
    const { calls } = install()
    await mount('model')
    /* The image slot lists image models: a text model on the same provider is
       not offered for it any more. */
    await pick('gui.settings.roles.image', 'gemini-2.5-flash-image')
    expect(sets(calls)).toEqual([
      { key: 'tools.media.image', value: { model: 'google/gemini-2.5-flash-image', quality: '', provider: '' } },
      { key: 'tools.disabledTools', value: ['write_file'] },
    ])
  })

  it('the image and video roles offer the connected providers their tools run on; speech keeps to OpenRouter', () => {
    const data = withMiniMax(withOpenAI())
    expect(roleProviders(role('image'), data).map((p) => p.id)).toEqual(['openrouter', 'openai', 'minimax'])
    expect(roleProviders(role('speech'), data).map((p) => p.id)).toEqual(['openrouter'])
    expect(roleProviders(role('video'), data).map((p) => p.id)).toEqual(['openrouter', 'minimax'])
  })

  it('a video pick writes the provider it runs on, empty for OpenRouter', async () => {
    /* Empty rather than left out: a pick back to OpenRouter has to move the role
       off MiniMax, or the next call sends a Kling id to MiniMax. */
    const data = withMiniMax()
    data.providers = data.providers.map((p) => (p.id === 'openrouter'
      ? { ...p, models: [...p.models, 'kwaivgi/kling-v3.0-std'], configured: [...(p.configured || []), 'kwaivgi/kling-v3.0-std'],
          labels: { ...p.labels, 'kwaivgi/kling-v3.0-std': { label: 'kling-v3.0-std', kind: 'video' } } }
      : p))
    const { calls } = install(data)
    await mount('model')
    await pick('gui.settings.roles.video', 'MiniMax-Hailuo-2.3', 'MiniMax')
    expect(sets(calls)[0]).toEqual({ key: 'tools.media.video', value: { model: 'MiniMax-Hailuo-2.3', quality: '', provider: 'minimax' } })
    calls.length = 0
    await pick('gui.settings.roles.video', 'kling-v3.0-std', 'OpenRouter')
    expect(sets(calls)[0]).toEqual({ key: 'tools.media.video', value: { model: 'kwaivgi/kling-v3.0-std', quality: '', provider: '' } })
  })

  it('an image pick on another provider writes that provider into the selection', async () => {
    const { calls } = install(withOpenAI())
    await mount('model')
    await pick('gui.settings.roles.image', 'gpt-image-2', 'OpenAI')
    expect(sets(calls)[0]).toEqual({ key: 'tools.media.image', value: { model: 'gpt-image-2', quality: '', provider: 'openai' } })
  })

  it('the image slot reads its provider off the selection, OpenRouter when it names none', () => {
    const data = withOpenAI()
    const media = data.raw.tools as { media?: unknown }
    media.media = { image: { model: 'gpt-image-2', quality: '', provider: 'openai' } }
    expect(roleValue(role('image'), data)).toEqual({ model: 'gpt-image-2', provider: 'openai' })
    /* Counted where a disconnect asks which roles still run on the provider. */
    expect(rolesUsing(data, 'openai').map((r) => r.id)).toContain('image')
    media.media = { image: { model: 'google/gemini-2.5-flash-image', quality: '' } }
    expect(roleValue(role('image'), data)).toEqual({ model: 'google/gemini-2.5-flash-image', provider: 'openrouter' })
  })

  it('clearing a media role empties the model, keeps the quality, and puts the tool back on the disabled list', async () => {
    const data = snap()
    ;(data.raw.tools as { media?: unknown; disabledTools: string[] }).media = { speech: { model: 'x/tts', quality: '' } }
    const { calls } = install(data)
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByLabelText('gui.settings.roles.clear {"role":"gui.settings.roles.speech"}')) })
    expect(sets(calls)).toEqual([
      { key: 'tools.media.speech', value: { model: '', quality: '' } },
      { key: 'tools.disabledTools', value: ['image_generate', 'write_file', 'text_to_speech'] },
    ])
  })

  it('a media role with OpenRouter not connected offers to connect it instead of a picker', async () => {
    const data = snap()
    data.providers = data.providers.map((p) => (p.id === 'openrouter' ? { ...p, on: false } : p))
    install(data)
    await mount('model')
    expect(screen.getAllByText('gui.settings.roles.connect_openrouter').length).toBeGreaterThan(0)
  })

  it('an EverOS role offers every connected vendor, and writes the pair', async () => {
    /* Which models a vendor serves is the vendor's to say: a catalogue that
       lags it is no reason to refuse the slot, and an id can be typed. The
       fixture's table leaves Anthropic out of embedding; it is offered anyway. */
    const { calls } = install()
    await mount('model')
    expect(roleProviders(role('embedding'), snap()).map((p) => p.id)).toEqual(['anthropic', 'openrouter'])
    expect(pill('gui.settings.roles.memllm').textContent).toContain('openai/gpt-4o')
    await pick('gui.settings.roles.embedding', 'text-embedding-3-small', 'OpenRouter')
    expect(calls).toEqual([
      ['everosSet', { section: 'embedding', model: 'text-embedding-3-small', provider: 'openrouter' }],
    ])
  })

  it('a self-hosted endpoint is a vendor here like any other', async () => {
    /* The reason the slot stopped asking about auth shape: somebody's own box
       is `local`, never `key`, so the old filter hid every one of them -- and a
       role pinned to a vendor is the only way one can be recorded at all. */
    const data = snap()
    data.providers = data.providers.map((p) => (p.id === 'ollama' ? { ...p, on: true } : p))
    expect(roleProviders(role('memllm'), data).map((p) => p.id)).toEqual(['anthropic', 'openrouter', 'ollama'])
  })

  it('the rerank slot offers a self-hosted box only once something knows its shape', async () => {
    /* Reranking against somebody's own server needs a request shape no table
       can name, and this page has nowhere to ask for one -- the write refuses a
       first save of exactly those providers. Offering it anyway is a picker
       entry whose only outcome is an error toast. The wizard asks, so a
       configured one stays pickable and its model stays editable. */
    const fresh = snap()
    fresh.providers = fresh.providers.map((p) => (p.id === 'ollama' ? { ...p, on: true } : p))
    expect(roleProviders(role('rerank'), fresh).map((p) => p.id)).toEqual(['openrouter'])

    const configured = snap()
    configured.providers = configured.providers.map((p) => (p.id === 'ollama' ? { ...p, on: true } : p))
    configured.everos = {
      ...configured.everos,
      sections: { rerank: { model: 'bge-reranker', provider: 'ollama', api_key_set: true } },
    }
    expect(roleProviders(role('rerank'), configured).map((p) => p.id)).toEqual(['openrouter', 'ollama'])
  })

  it('a required role has no clear control', async () => {
    /* The server refuses to clear llm and embedding -- one turns long-term
       memory off outright, the other is what every stored vector was written
       under. The button was drawn anyway, and its only result was an error. */
    const data = snap()
    data.everos = {
      ...data.everos,
      sections: {
        llm: { model: 'openai/gpt-4o', provider: 'openrouter', api_key_set: true },
        embedding: { model: 'text-embedding-3-small', provider: 'openrouter', api_key_set: true },
        rerank: { model: 'r', provider: 'openrouter', api_key_set: true },
      },
    }
    install(data)
    await mount('model')

    const clearLabel = (id: string) => `gui.settings.roles.clear {"role":"gui.settings.roles.${id}"}`
    expect(screen.queryByLabelText(clearLabel('memllm'))).toBe(null)
    expect(screen.queryByLabelText(clearLabel('embedding'))).toBe(null)
    expect(screen.queryByLabelText(clearLabel('rerank'))).not.toBe(null)
  })

  it('an unset memory model the server says follows the chat model reads that way, and counts through it', async () => {
    /* "Use the chat model" is what leaving it alone means. The slot said
       "not set" and the memory switched off; now the server resolves it to the
       chat model and the slot has to say so, or the page and memory disagree. */
    const data = snap()
    data.everos = { ...data.everos, sections: { llm: { model: '', provider: '', api_key_set: true, follows_main: true } } }
    expect(followsChat(role('memllm'), data)).toBe(true)
    expect(rolesUsing(data, 'anthropic').map((r) => r.id)).toContain('memllm')
    install(data)
    await mount('model')
    expect(pill('gui.settings.roles.memllm').textContent).toContain('gui.settings.roles.follows_chat')

    /* The control: a chat model EverOS cannot use leaves the slot unset. */
    const cannot = snap()
    cannot.everos = { ...cannot.everos, sections: { llm: { model: '', provider: '', api_key_set: false } } }
    expect(followsChat(role('memllm'), cannot)).toBe(false)
    expect(rolesUsing(cannot, 'anthropic').map((r) => r.id)).not.toContain('memllm')
  })

  it('the slot shows the vendor as stored, with no address to match', async () => {
    /* The page used to name the vendor by comparing the section's address with
       every provider's. A self-hosted endpoint matches none of them, so the
       slot went blank for exactly the case that needed it most. */
    const data = snap()
    data.everos = { ...data.everos, sections: { llm: { model: 'qwen3-8b', provider: 'ollama', api_key_set: true } } }
    expect(roleValue(role('memllm'), data)).toEqual({ model: 'qwen3-8b', provider: 'ollama' })
  })

  it('a locked slot draws its value with nothing to click', async () => {
    /* The function answering "locked" is not the promise -- the promise is that
       the click is gone. A disabled-looking pill that still opens the picker
       takes a save raven cannot apply and reports it as done. */
    const data = snap()
    data.everos = { ...data.everos, owned: false }
    install(data)
    await mount('model')
    const shown = [...document.querySelectorAll<HTMLElement>('[data-tip="gui.settings.roles.locked_foreign"]')]
    expect(shown.length).toBe(4)
    for (const el of shown) {
      expect(el.tagName).not.toBe('BUTTON')
      expect(el.querySelector('button')).toBe(null)
      expect(el.hasAttribute('data-tip-wrap')).toBe(true)
      expect(el.getAttribute('aria-description')).toBe('gui.settings.roles.locked_foreign')
    }
    expect(shown.map((el) => el.textContent).join(' ')).toContain('openai/gpt-4o')
  })

  it('a root the user manages locks the slots, and exported variables lock one', async () => {
    const foreign = snap()
    foreign.everos = { ...foreign.everos, owned: false }
    expect(everosLocked(role('memllm'), foreign)).toBe('foreign')

    const exported = snap()
    exported.everos = {
      ...exported.everos,
      sections: { rerank: { model: 'm', provider: 'openrouter', api_key_set: true, env_managed: true } },
    }
    expect(everosLocked(role('rerank'), exported)).toBe('env')
    expect(everosLocked(role('memllm'), exported)).toBe(null)
    expect(everosLocked(role('title'), foreign)).toBe(null)
  })

  it('a typed id is added to the provider before the role names it', async () => {
    const { calls } = install()
    await mount('model')
    await act(async () => { fireEvent.click(pill('gui.settings.roles.title')) })
    const box = screen.getByPlaceholderText('gui.picker.search_or_type_ph') as HTMLInputElement
    await act(async () => { fireEvent.change(box, { target: { value: 'claude-haiku-4-5' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.model.pick_use {"id":"claude-haiku-4-5"}')) })
    expect(calls).toEqual([
      ['provider', {
        op: 'add_model', slug: 'anthropic', model: 'claude-haiku-4-5',
        output_modalities: ['text'],
      }],
      ['set', { key: 'sessionTitle.model', value: 'claude-haiku-4-5' }],
      ['set', { key: 'sessionTitle.provider', value: 'anthropic' }],
    ])
  })

  it('a pick shows in the slot before the write answers, and a refused one is put back', async () => {
    let refuse: (e: unknown) => void = () => {}
    install(snap(), { set: () => new Promise((_res, rej) => { refuse = rej }) })
    await mount('model')
    await pick('gui.settings.roles.title', 'claude-sonnet-4-5')
    expect(pill('gui.settings.roles.title').textContent).toContain('claude-sonnet-4-5')
    await act(async () => { refuse({ handled: true }) })
    expect(pill('gui.settings.roles.title').textContent).not.toContain('claude-sonnet-4-5')
  })

  it('a slot with no provider offers the providers page and goes there', async () => {
    /* A fresh install starts here: every slot empty, and the way out has to be
       reachable. A sentence naming the page is not. */
    const data = snap()
    data.providers = data.providers.map((p) => ({ ...p, on: false }))
    install(data)
    await mount('model')
    const out = screen.getAllByText('gui.settings.roles.no_provider')[0]!.closest('button')!
    await act(async () => { fireEvent.click(out) })
    expect(store.get().tab).toBe('provider')
  })

  it('every slot says to connect a provider until one is connected, then names what it is missing', async () => {
    /* "None of the connected vendors serves this role" read as a claim about
       vendors the reader had never connected. */
    const none = snap()
    none.providers = none.providers.map((p) => ({ ...p, on: false }))
    install(none)
    await mount('model')
    expect(screen.queryAllByText('gui.settings.roles.no_vendor_for_role')).toHaveLength(0)
    expect(screen.queryAllByText('gui.settings.roles.connect_openrouter')).toHaveLength(0)
    for (const media of ['image', 'speech', 'video']) {
      const row = screen.getByText(`gui.settings.roles.${media}`).closest('.settings-row')!
      expect(row.querySelector('.settings-ctl')!.textContent).toContain('gui.settings.roles.no_provider')
    }
    cleanup()
    store._resetForTests()
    const some = snap()
    some.everos = { ...some.everos!, supports: {}, sections: {} }
    install(some)
    await mount('model')
    /* Only rerank still names a missing capability: the other memory slots
       take any connected vendor. */
    expect(screen.getAllByText('gui.settings.roles.no_vendor_for_role')).toHaveLength(1)
    expect(screen.getByText('gui.settings.roles.rerank').closest('.settings-row')!.textContent)
      .toContain('gui.settings.roles.no_vendor_for_role')
  })

  it('with no EverOS installed the memory slots say so instead of blaming the vendors', async () => {
    const data = snap()
    data.everos = { available: false, note: 'install everos-memory', sections: {} }
    install(data)
    await mount('model')
    const row = screen.getByText('gui.settings.roles.embedding').closest('.settings-row')!
    expect(row.textContent).toContain('gui.settings.roles.everos_missing')
    const note = row.querySelector('[data-tip="install everos-memory"]')!
    expect(note).not.toBeNull()
    expect(note.hasAttribute('data-tip-wrap')).toBe(true)
    expect(note.getAttribute('aria-description')).toBe('install everos-memory')
    expect(screen.queryAllByText('gui.settings.roles.no_vendor_for_role')).toHaveLength(0)
  })

  it('a slot with no provider sits in the same box as a slot with a model', async () => {
    /* Three labels of three lengths drawn as buttons sized to their words made
       a ragged column beside the served rows' pills. */
    const data = snap()
    data.providers = data.providers.map((p) => (p.id === 'openrouter' ? { ...p, on: false } : p))
    install(data)
    await mount('model')
    const served = pill('gui.settings.roles.title').closest('.settings-ctl > *')!
    const unserved = screen.getAllByText('gui.settings.roles.connect_openrouter')[0]!.closest('.settings-ctl > *')!
    expect(unserved.className.split(' ')).toContain('settings-mpill')
    expect(served.className.split(' ')).toContain('settings-mpill')
  })

  it('a media slot with OpenRouter off opens that row on the providers page', async () => {
    const data = snap()
    data.providers = data.providers.map((p) => (p.id === 'openrouter' ? { ...p, on: false } : p))
    install(data)
    await mount('model')
    await act(async () => { fireEvent.click(screen.getAllByText('gui.settings.roles.connect_openrouter')[0]!) })
    expect([store.get().tab, store.get().provider]).toEqual(['provider', 'openrouter'])
  })

  it('a typed id keeps the kind the chip stated, not the one its name implies', async () => {
    /* "our-finetune" matches neither name pattern, so without the chip's answer
       it is stored as text and disappears from the embedding slot it was just
       typed into. */
    const { calls } = install()
    await mount('model')
    await act(async () => { fireEvent.click(pill('gui.settings.roles.embedding')) })
    const box = screen.getByPlaceholderText('gui.picker.search_or_type_ph') as HTMLInputElement
    await act(async () => { fireEvent.change(box, { target: { value: 'our-finetune' } }) })
    await act(async () => { fireEvent.click(screen.getByText('gui.model.pick_use {"id":"our-finetune"}')) })
    expect(calls[0]![0]).toBe('provider')
    expect(calls[0]![1]).toMatchObject({
      op: 'add_model', model: 'our-finetune', capabilities: ['embedding'], output_modalities: ['vector'],
    })
  })

  it('rolesUsing counts a role following the chat model through the chat provider', () => {
    const data = snap()
    expect(rolesUsing(data, 'anthropic').map((r) => r.id)).toEqual(['chat', 'title'])
    expect(rolesUsing(data, 'openrouter').map((r) => r.id)).toEqual(['memllm'])
    expect(rolesUsing(data, 'anthropic', 'claude-sonnet-4-5')).toEqual([])
    expect(rolesUsing(data, 'openrouter', 'openai/gpt-4o').map((r) => r.id)).toEqual(['memllm'])
  })

  it('the chat parameters write effort and iterations, and refuse a cap outside 1-200 before any write', async () => {
    const { calls } = install()
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.effort_high')) })
    await act(async () => { fireEvent.click(screen.getByLabelText('gui.settings.more')) })
    expect(sets(calls)).toEqual([
      { key: 'agents.defaults.reasoningEffort', value: 'high' },
      { key: 'agents.defaults.maxToolIterations', value: 41 },
    ])
    cleanup()
    store._resetForTests()
    const capped = snap()
    ;(capped.raw.agents as { defaults: Record<string, unknown> }).defaults.maxToolIterations = 200
    const second = install(capped)
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    await act(async () => { fireEvent.click(screen.getByLabelText('gui.settings.more')) })
    expect(second.calls).toEqual([])
    expect(screen.getByRole('alert').textContent).toBe('gui.settings.roles.max {"n":200}')
  })

  /* An explicit null or 0 is the file saying "no cap", which is not the
     built-in 40: Number(null) is 0 and `0 || 40` is 40, so the number control
     used to report a cap the file never wrote. */
  it.each([
    ['null', null],
    ['zero', 0],
  ])('an explicit %s cap reads as unbounded, not as 40', async (_spelling, value) => {
    const data = snap()
    ;(data.raw.agents as { defaults: Record<string, unknown> }).defaults.maxToolIterations = value
    const { calls } = install(data)
    await mount('model')
    const disc = screen.getByText('gui.settings.roles.params').closest('button') as HTMLButtonElement
    expect([...disc.querySelectorAll('.settings-sv')][1]!.textContent)
      .toBe('gui.settings.roles.sum_itersgui.settings.roles.iterations_unbounded')
    await act(async () => { fireEvent.click(disc) })
    expect(screen.getByText('gui.settings.roles.iterations_unbounded')).toBeTruthy()
    expect(screen.queryByText(/40 gui\.settings\.roles\.times/)).toBeNull()
    /* No stepper to bump: one here would silently write 41 and cap a value the
       file says is uncapped, and this surface cannot write the null back. */
    expect(screen.queryByLabelText('gui.settings.more')).toBeNull()
    expect(screen.getByText('gui.settings.roles.iterations_unbounded_note')).toBeTruthy()
    expect(sets(calls)).toEqual([])
  })

  it('an absent cap keeps the built-in 40, which an explicit null does not', async () => {
    const data = snap()
    delete (data.raw.agents as { defaults: Record<string, unknown> }).defaults.maxToolIterations
    install(data)
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    expect(screen.getByText('40 gui.settings.roles.times')).toBeTruthy()
    expect(screen.queryByText('gui.settings.roles.iterations_unbounded')).toBeNull()
    expect(screen.getByLabelText('gui.settings.more')).toBeTruthy()
  })

  it('a positive cap reads as that number', async () => {
    const data = snap()
    ;(data.raw.agents as { defaults: Record<string, unknown> }).defaults.maxToolIterations = 150
    install(data)
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    expect(screen.getByText('150 gui.settings.roles.times')).toBeTruthy()
    expect(screen.queryByText('gui.settings.roles.iterations_unbounded')).toBeNull()
  })

  it('an unset effort reads as the provider default, and that rung clears the key rather than writing a word', async () => {
    /* The harness holds `low`; this is the install that never touched the key,
       which the page used to draw as Low -- a setting the file does not hold. */
    const unset = snap()
    delete (unset.raw.agents as { defaults: Record<string, unknown> }).defaults.reasoningEffort
    const { calls } = install(unset)
    await mount('model')
    const disc = screen.getByText('gui.settings.roles.params').closest('button') as HTMLButtonElement
    expect([...disc.querySelectorAll('.settings-sv')][0]!.textContent)
      .toBe('gui.settings.roles.sum_effortgui.settings.roles.effort_default')
    await act(async () => { fireEvent.click(disc) })
    expect(screen.getByText('gui.settings.roles.effort_default').getAttribute('aria-pressed')).toBe('true')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.effort_medium')) })
    /* Re-queried: a write bumps the epoch and the card is rebuilt under it. */
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.effort_default')) })
    expect(sets(calls)).toEqual([
      { key: 'agents.defaults.reasoningEffort', value: 'medium' },
      { key: 'agents.defaults.reasoningEffort', value: null },
    ])
  })

  it('a fixed context window below 1024 is refused; above the model window it saves and warns', async () => {
    const { calls } = install()
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    expect(screen.getByText('200,000 tok')).toBeTruthy()
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.ctx_pin')) })
    expect(sets(calls)).toEqual([{ key: 'agents.defaults.contextWindowTokens', value: 200000 }])
    cleanup()
    store._resetForTests()
    const pinned = snap({ contextWindowTokens: 300000 })
    const second = install(pinned)
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    expect(screen.getByText('gui.settings.roles.ctx_over {"n":"200,000"}')).toBeTruthy()
    const box = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    await act(async () => { fireEvent.change(box, { target: { value: '512' } }); fireEvent.keyDown(box, { key: 'Enter' }) })
    expect(second.calls).toEqual([])
    expect(screen.getByRole('alert').textContent).toBe('gui.settings.roles.ctx_min {"n":1024}')
  })

  it('the closed disclosure reads out all three values, and opening it hands them to the drawer', async () => {
    install()
    await mount('model')
    const disc = screen.getByText('gui.settings.roles.params').closest('button') as HTMLButtonElement
    const chunks = (): string[] => [...disc.querySelectorAll('.settings-sv')].map((n) => n.textContent || '')
    expect(disc.getAttribute('aria-expanded')).toBe('false')
    /* One truncating line: the values sit in a single span that can ellipsize. */
    expect(disc.querySelectorAll('.settings-sum > .settings-sv')).toHaveLength(3)
    expect(chunks()).toEqual([
      'gui.settings.roles.sum_effortgui.settings.roles.effort_low',
      'gui.settings.roles.sum_itersgui.settings.roles.sum_iters_n {"n":40}',
      'gui.settings.roles.sum_ctxgui.settings.roles.sum_ctx_auto',
    ])
    expect(document.querySelector('.settings-cfg')).toBeNull()
    const row = disc.closest('.settings-row') as HTMLElement
    expect(row.className).not.toContain('settings-open')
    await act(async () => { fireEvent.click(disc) })
    expect(disc.getAttribute('aria-expanded')).toBe('true')
    expect(chunks()).toEqual([])
    expect(document.querySelector('.settings-cfg')).toBeTruthy()
    /* The row hands over its separator, which it only grows at all because the
       drawer stopped it being the last child of its wrapper. */
    expect(row.className).toContain('settings-open')
  })

  it('a pinned window is the value the closed disclosure shows, and the mode sits beside it when open', async () => {
    install(snap({ contextWindowTokens: 300000 }))
    await mount('model')
    const disc = screen.getByText('gui.settings.roles.params').closest('button') as HTMLButtonElement
    expect([...disc.querySelectorAll('.settings-sv')].map((n) => n.textContent)).toContain('gui.settings.roles.sum_ctx300,000 tok')
    await act(async () => { fireEvent.click(disc) })
    /* One row owns the window: the box that holds it and the two modes. */
    const row = screen.getByLabelText('gui.settings.roles.ctx_fixed').closest('.settings-row') as HTMLElement
    expect(row.querySelector('.settings-k')?.textContent).toBe('gui.settings.roles.ctx')
    expect([...row.querySelectorAll('.settings-seg button')].map((b) => b.textContent))
      .toEqual(['gui.settings.roles.ctx_auto', 'gui.settings.roles.ctx_pin'])
  })

  /* A row the backend will not confirm offers no number (a routed model, a
     section whose wires disagree, an override that may rename the request).
     Switching it to a fixed window used to write the generic 128000, which the
     runtime then trusted above every later resolution though the person had
     confirmed nothing. The switch opens the number box instead, and the setting
     is written from what is typed. */
  it('an unknown window is not turned into a fixed one by the mode switch alone', async () => {
    const data = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o' })
    const { calls } = install(data)
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    expect(screen.getByText('gui.settings.roles.ctx_unknown')).toBeTruthy()

    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.ctx_pin')) })
    expect(sets(calls)).toEqual([])
    const box = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    expect(box.value).toBe('')

    await act(async () => {
      fireEvent.change(box, { target: { value: '50000' } })
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    expect(sets(calls)).toEqual([{ key: 'agents.defaults.contextWindowTokens', value: 50000 }])
  })

  it('an unknown window refuses a typed value below the floor and writes nothing', async () => {
    const data = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o' })
    const { calls } = install(data)
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.ctx_pin')) })
    const box = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    await act(async () => {
      fireEvent.change(box, { target: { value: '512' } })
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    expect(sets(calls)).toEqual([])
    expect(screen.getByRole('alert').textContent).toBe('gui.settings.roles.ctx_min {"n":1024}')
  })

  it('an existing fixed window is kept when its mode is clicked again', async () => {
    const data = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o', contextWindowTokens: 300000 })
    const { calls } = install(data)
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    const box = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    expect(box.value).toBe('300000')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.ctx_pin')) })
    await act(async () => { fireEvent.blur(box) })
    expect(sets(calls)).toEqual([])
    expect(box.value).toBe('300000')
  })

  it('a failed fixed window can be submitted again and succeed', async () => {
    const data = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o' })
    const attempts: Array<{ key: string; value: unknown }> = []
    install(data, {
      set: async (key, value) => {
        attempts.push({ key, value })
        if (attempts.length === 1) throw new Error('rpc failed')
        return data
      },
    })
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.ctx_pin')) })
    const box = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    await act(async () => {
      fireEvent.change(box, { target: { value: '50000' } })
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    expect(attempts).toHaveLength(1)
    const retry = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    expect(retry.value).toBe('50000')
    await act(async () => { fireEvent.keyDown(retry, { key: 'Enter' }) })
    await settle()
    expect(attempts).toHaveLength(2)
    expect(attempts[1]).toEqual({ key: 'agents.defaults.contextWindowTokens', value: 50000 })
    expect(screen.queryByLabelText('gui.settings.roles.ctx_fixed')).toBeNull()
  })

  it('a failed fixed-window edit can be submitted again and succeed', async () => {
    const data = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o', contextWindowTokens: 300000 })
    const attempts: Array<{ key: string; value: unknown }> = []
    install(data, {
      set: async (key, value) => {
        attempts.push({ key, value })
        if (attempts.length === 1) throw new Error('rpc failed')
        return data
      },
    })
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    const box = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    expect(box.value).toBe('300000')
    await act(async () => {
      fireEvent.change(box, { target: { value: '400000' } })
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    expect(attempts).toHaveLength(1)
    const retry = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    expect(retry.value).toBe('400000')
    await act(async () => { fireEvent.keyDown(retry, { key: 'Enter' }) })
    expect(attempts).toHaveLength(2)
    expect(attempts[1]).toEqual({ key: 'agents.defaults.contextWindowTokens', value: 400000 })
  })

  it('submits the same value once while its write is in flight', async () => {
    const data = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o' })
    const attempts: Array<{ key: string; value: unknown }> = []
    let release: (value: typeof data) => void = () => {}
    const pending = new Promise<typeof data>((resolve) => { release = resolve })
    install(data, {
      set: async (key, value) => {
        attempts.push({ key, value })
        return pending
      },
    })
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.ctx_pin')) })
    const box = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    await act(async () => {
      fireEvent.change(box, { target: { value: '50000' } })
      fireEvent.keyDown(box, { key: 'Enter' })
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    expect(attempts).toHaveLength(1)
    await act(async () => { release(data) })
    expect(attempts).toHaveLength(1)
  })

  it('serializes the setting key across different values in flight', async () => {
    const data = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o' })
    const attempts: Array<{ key: string; value: unknown }> = []
    let release: (value: typeof data) => void = () => {}
    const pending = new Promise<typeof data>((resolve) => { release = resolve })
    install(data, {
      set: async (key, value) => {
        attempts.push({ key, value })
        return pending
      },
    })
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.ctx_pin')) })
    const box = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    await act(async () => {
      fireEvent.change(box, { target: { value: '50000' } })
      fireEvent.keyDown(box, { key: 'Enter' })
      fireEvent.change(box, { target: { value: '60000' } })
      fireEvent.keyDown(box, { key: 'Enter' })
      fireEvent.change(box, { target: { value: '50000' } })
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    expect(attempts).toHaveLength(1)
    expect(attempts[0]).toEqual({ key: 'agents.defaults.contextWindowTokens', value: 50000 })
    const next = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o', contextWindowTokens: 50000 })
    await act(async () => { release(next) })
    await settle()
    expect(attempts).toHaveLength(1)
    expect((screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement).value).toBe('50000')
  })

  /* The source writes with settings.set and then reloads with settings.get.
     A rejection therefore can be a refused write or a write that landed and
     failed its readback. The page keeps the typed value retryable either way;
     it does not claim the value was not written. */
  it('a write that landed but failed to read back stays retryable', async () => {
    const data = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o' })
    const attempts: Array<{ key: string; value: unknown }> = []
    let landed = false
    install(data, {
      set: async (key, value) => {
        attempts.push({ key, value })
        if (attempts.length === 1) {
          landed = true
          throw new Error('readback failed')
        }
        return data
      },
    })
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.ctx_pin')) })
    const box = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    await act(async () => {
      fireEvent.change(box, { target: { value: '50000' } })
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    expect(attempts).toHaveLength(1)
    expect(landed).toBe(true)
    const retry = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    expect(retry.value).toBe('50000')
    await act(async () => { fireEvent.keyDown(retry, { key: 'Enter' }) })
    expect(attempts).toHaveLength(2)
    expect(attempts[1]).toEqual({ key: 'agents.defaults.contextWindowTokens', value: 50000 })
  })

  it('blocks the mode switch while a number save is in flight', async () => {
    const data = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o', contextWindowTokens: 300000 })
    const attempts: Array<{ key: string; value: unknown }> = []
    let release: (value: typeof data) => void = () => {}
    const pending = new Promise<typeof data>((resolve) => { release = resolve })
    install(data, {
      set: async (key, value) => {
        attempts.push({ key, value })
        return pending
      },
    })
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    const box = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    await act(async () => {
      fireEvent.change(box, { target: { value: '400000' } })
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    await settle()
    expect(attempts).toHaveLength(1)
    expect((screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement).disabled).toBe(true)
    const auto = screen.getByRole('button', { name: 'gui.settings.roles.ctx_auto' }) as HTMLButtonElement
    expect(auto.disabled).toBe(true)
    await act(async () => { fireEvent.click(auto) })
    expect(attempts).toHaveLength(1)
    const next = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o', contextWindowTokens: 400000 })
    await act(async () => { release(next) })
    await settle()
    expect(attempts).toHaveLength(1)
    expect((screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement).value).toBe('400000')
  })

  it('blocks a number and the reverse switch while the mode save is in flight', async () => {
    const data = withKnownWindow(snap({ curProvider: 'openrouter', model: 'openai/gpt-4o', contextWindowTokens: 300000 }))
    const attempts: Array<{ key: string; value: unknown }> = []
    let release: (value: typeof data) => void = () => {}
    const pending = new Promise<typeof data>((resolve) => { release = resolve })
    install(data, {
      set: async (key, value) => {
        attempts.push({ key, value })
        return pending
      },
    })
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    const auto = screen.getByRole('button', { name: 'gui.settings.roles.ctx_auto' }) as HTMLButtonElement
    await act(async () => { fireEvent.click(auto) })
    await settle()
    expect(attempts).toEqual([{ key: 'agents.defaults.contextWindowTokens', value: null }])
    const box = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    expect(box.disabled).toBe(true)
    await act(async () => {
      fireEvent.change(box, { target: { value: '50000' } })
      fireEvent.keyDown(box, { key: 'Enter' })
    })
    expect(attempts).toHaveLength(1)
    const pin = screen.getByRole('button', { name: 'gui.settings.roles.ctx_pin' }) as HTMLButtonElement
    expect(pin.disabled).toBe(true)
    await act(async () => { fireEvent.click(pin) })
    expect(attempts).toHaveLength(1)
    const next = withKnownWindow(snap({ curProvider: 'openrouter', model: 'openai/gpt-4o' }))
    await act(async () => { release(next) })
    await settle()
    expect(attempts).toHaveLength(1)
    expect(screen.queryByLabelText('gui.settings.roles.ctx_fixed')).toBeNull()
    const autoAfter = screen.getByRole('button', { name: 'gui.settings.roles.ctx_auto' }) as HTMLButtonElement
    expect(autoAfter.getAttribute('aria-pressed')).toBe('true')
  })

  it('blocks the reverse switch while a known-window mode save is in flight', async () => {
    const data = withKnownWindow(snap({ curProvider: 'openrouter', model: 'openai/gpt-4o' }))
    const attempts: Array<{ key: string; value: unknown }> = []
    let release: (value: typeof data) => void = () => {}
    const pending = new Promise<typeof data>((resolve) => { release = resolve })
    install(data, {
      set: async (key, value) => {
        attempts.push({ key, value })
        return pending
      },
    })
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    const pin = screen.getByRole('button', { name: 'gui.settings.roles.ctx_pin' }) as HTMLButtonElement
    await act(async () => { fireEvent.click(pin) })
    await settle()
    expect(attempts).toEqual([{ key: 'agents.defaults.contextWindowTokens', value: 128000 }])
    expect(pin.disabled).toBe(true)
    const auto = screen.getByRole('button', { name: 'gui.settings.roles.ctx_auto' }) as HTMLButtonElement
    expect(auto.disabled).toBe(true)
    await act(async () => { fireEvent.click(auto) })
    await act(async () => { fireEvent.click(pin) })
    expect(attempts).toHaveLength(1)
    const next = withKnownWindow(snap({ curProvider: 'openrouter', model: 'openai/gpt-4o', contextWindowTokens: 128000 }))
    await act(async () => { release(next) })
    await settle()
    expect(attempts).toHaveLength(1)
    expect((screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement).value).toBe('128000')
  })

  it('clears the fixed window the server answered through the mode switch', async () => {
    const data = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o', contextWindowTokens: 300000 })
    const next = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o', contextWindowTokens: null })
    const attempts: Array<{ key: string; value: unknown }> = []
    install(data, {
      set: async (key, value) => {
        attempts.push({ key, value })
        return next
      },
    })
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    const box = screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement
    expect(box.value).toBe('300000')
    expect(screen.getByRole('button', { name: 'gui.settings.roles.ctx_pin' }).getAttribute('aria-pressed')).toBe('true')
    const auto = screen.getByRole('button', { name: 'gui.settings.roles.ctx_auto' }) as HTMLButtonElement
    await act(async () => { fireEvent.click(auto) })
    await settle()
    expect(attempts).toEqual([{ key: 'agents.defaults.contextWindowTokens', value: null }])
    expect(screen.queryByLabelText('gui.settings.roles.ctx_fixed')).toBeNull()
    const autoAfter = screen.getByRole('button', { name: 'gui.settings.roles.ctx_auto' })
    expect(autoAfter.getAttribute('aria-pressed')).toBe('true')
  })

  /* The server answers the pin from the runtime's read, which takes the snake
     spelling when the camel one is null; the page draws that answer rather
     than parsing the file itself. */
  it('shows the window the server answered, not one parsed out of the raw file', async () => {
    const data = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o', contextWindowTokens: 300000 })
    const defaults = (data.raw.agents as { defaults: Record<string, unknown> }).defaults
    defaults.contextWindowTokens = null
    defaults.context_window_tokens = 300000
    install(data)
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    expect((screen.getByLabelText('gui.settings.roles.ctx_fixed') as HTMLInputElement).value).toBe('300000')
    expect(screen.getByRole('button', { name: 'gui.settings.roles.ctx_pin' }).getAttribute('aria-pressed')).toBe('true')
  })

  /* The runtime accepts only a positive int, so a JSON float in the file is no
     pin and the server answers null. Parsed in the page, 300000.0 and 300000
     are the same JavaScript number, which is how the drawer used to claim a
     fixed window the turn never ran with. */
  it('draws Auto when the server answers no pin even though the file holds a number', async () => {
    const data = snap({ curProvider: 'openrouter', model: 'openai/gpt-4o' })
    ;(data.raw.agents as { defaults: Record<string, unknown> }).defaults.contextWindowTokens = 300000
    install(data)
    await mount('model')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.roles.params')) })
    expect(screen.queryByLabelText('gui.settings.roles.ctx_fixed')).toBeNull()
    expect(screen.getByRole('button', { name: 'gui.settings.roles.ctx_auto' }).getAttribute('aria-pressed')).toBe('true')
    expect(screen.getByText('gui.settings.roles.ctx_unknown')).toBeTruthy()
  })
})

describe('another memory backend', () => {
  it('hides the three EverOS-only rows when the roles RPC says other_backend and keeps embedding', async () => {
    const data = snap()
    data.everos = {
      ...data.everos,
      reason: 'other_backend',
      sections: { embedding: { model: 'text-embedding-3-small', provider: 'openrouter', api_key_set: true } },
    }
    install(data)
    await mount('model')

    expect(screen.queryByText(/gui\.settings\.roles\.memllm$/)).toBe(null)
    expect(screen.queryByText(/gui\.settings\.roles\.rerank$/)).toBe(null)
    expect(screen.queryByText(/gui\.settings\.roles\.multimodal$/)).toBe(null)
    expect(screen.queryByText('gui.settings.roles.everos_missing')).toBe(null)
    expect(screen.getAllByText(/gui\.settings\.roles\.embedding$/).length).toBeGreaterThan(0)
  })

  it('draws no EverOS row at all on a cloud-only install: other_backend with empty sections', async () => {
    const data = snap()
    data.everos = { available: false, note: 'not here', config_path: '', reason: 'other_backend', sections: {} }
    install(data)
    await mount('model')

    expect(screen.queryByText(/gui\.settings\.roles\.memllm$/)).toBe(null)
    expect(screen.queryByText(/gui\.settings\.roles\.rerank$/)).toBe(null)
    expect(screen.queryByText(/gui\.settings\.roles\.multimodal$/)).toBe(null)
    expect(screen.queryByText(/gui\.settings\.roles\.embedding$/)).toBe(null)
    expect(screen.queryByText('gui.settings.roles.everos_missing')).toBe(null)
  })

  it('keeps the four rows and the not-installed pill when available is false without a reason', async () => {
    const data = snap()
    data.everos = { available: false, sections: {}, note: 'not here', config_path: '' }
    install(data)
    await mount('model')

    for (const id of ['memllm', 'embedding', 'rerank', 'multimodal']) {
      expect(screen.getAllByText(new RegExp(`gui\\.settings\\.roles\\.${id}$`)).length).toBeGreaterThan(0)
    }
    expect(screen.getAllByText('gui.settings.roles.everos_missing').length).toBe(4)
  })
})
