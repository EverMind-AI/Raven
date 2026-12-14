// @vitest-environment happy-dom
/* The per-conversation model refresh, driven with deferred responses.
 * model.options does its catalogue work off-thread, so a refresh for a
 * conversation the reader has left can land after the one they moved to; the
 * generation ticket is what keeps the late answer from repainting the page. A
 * synchronous stub cannot exercise that, so this runs the real functions.
 */

import { describe, expect, it } from 'vitest'

import { fakeGateway, loadPart, looseQuery } from '../../../scripts/module-harness.mjs'

/* One entry of the traffic log: a method name with its params, or a page verb
   with whatever it was handed. */
type Call = [string, unknown?]
/* A call the case has not settled yet. */
interface Deferred {
  method: string
  params: Record<string, unknown>
  res(answer: unknown): void
  rej(error: unknown): void
}
interface Options {
  session?: string | null
  answers?: Record<string, unknown> | null
}

/* The two sources and the override part in one fresh graph: the staged picks
 * live in the part and both sources read them, and the generation ticket is a
 * module of its own that all three share.
 *
 * `answers` resolves a call at once; without it every call is held in
 * `pending` for the test to settle in whatever order the race needs.
 */
async function live({ session = null, answers = null }: Options = {}) {
  const calls: Call[] = []
  const pending: Deferred[] = []
  const selections: Deferred[] = []
  /* A view switch re-reads the default model and the permission mode, and
     those two reads are the switch's own -- no case here settles them. Held
     apart so the indices below stay the indices of the calls under test. */
  let switching = false
  await loadPart(() => import('../model/source'), {
    fakes: {
      'src/state/ws': {
        setOpen: () => {},
        reset: () => {},
      },
      'src/state/session/conversation': {
        pitch: () => {},
        unpitch: () => {},
      },
      'src/features/rail/store': {
        draw: () => {},
        endRename: () => {},
      },
      'src/features/composer/mount': {
        drawMeter: () => {},
        goPaint: () => {},
        loadDraft: () => {},
        parkDraft: () => {},
        queueClear: () => {},
        turn: { dispatch: () => {}, busy: () => false },
      },
      'src/features/model/store': {
        current: () => '',
        loadStatus: () => 'ready',
        setCurrent: (m: string) => calls.push(['modelSet', m]),
      },
      'src/lib/dom': {
        $: looseQuery(),
      },
      'src/lib/session': { current: () => session, setCurrent: () => {} },
      'src/state/banner': { draw: () => {} },
      'src/state/toast': { show: (text: string) => calls.push(['toast', text]) },
      /* The tier store's read is recorded, not run: what the staged write's
         re-read is keyed to is the whole of what one case below pins. */
      'src/state/tier': { load: (sid?: string | null, gen?: number) => calls.push(['loadTier', { sid, gen }]) },
      /* The effort store's read is recorded, not run: what the staged write's
         re-read is keyed to is the whole of what one case below pins. */
      'src/state/effort': {
        load: (sid?: string | null, gen?: number, model?: string) =>
          calls.push(['loadEffort', model ? { sid, gen, model } : { sid, gen }]),
      },
      'src/state/perm': { setFromConfig: (m: string) => calls.push(['setPermMode', m]) },
      'src/state/session/residency': { park: () => {} },
      'src/features/settings/store': {
        openModels: () => calls.push(['openModels']),
      },
    },
  })
  const { absorb } = await import('../../rpc/capabilities')
  absorb(['model.options.selection_only'])
  await fakeGateway((method: string, params: Record<string, unknown>) => {
    if (switching) return new Promise(() => {})
    if (method === 'model.options' && params.include_providers === false) {
      if (answers) return Promise.resolve(answers[method] ?? { model: '', provider: '', providers: [] })
      return new Promise((res, rej) => selections.push({ method, params, res, rej }))
    }
    calls.push([method, params])
    /* `?? {}` so a call the case did not name -- the refresh a write kicks
       off behind `void` -- answers an empty envelope rather than crashing
       in a promise nobody is holding. */
    if (answers) return Promise.resolve(answers[method] ?? {})
    return new Promise((res, rej) => pending.push({ method, params, res, rej }))
  })
  const model = await import('../model/source')
  const settingsModule = await import('../settings/source')
  const { generation } = await import('../../state/session/generation')
  const registry = await import('../../state/session/registry')
  const runtime = await import('../../state/session/runtime')
  const { staging } = await import('../../state/session/staging')
  /* The staged picks are the conversation's own now: the draft holds them and
     a switch to another draft drops them with it, so the object the sources
     read is whichever one is on screen. */
  const overrides = {
    get staged() { return staging() },
    startDraft: () => registry.switchToDraft(),
    applyStagedModel: (sessionId: string, gen: number) =>
      runtime.applyStagedModel(registry.viewRuntime(), sessionId, gen),
    applyStagedTier: (sessionId: string, gen: number) =>
      runtime.applyStagedTier(registry.viewRuntime(), sessionId, gen),
    applyStagedEffort: (sessionId: string, gen: number) =>
      runtime.applyStagedEffort(registry.viewRuntime(), sessionId, gen),
    applyStagedPerm: (sessionId: string, gen: number) =>
      runtime.applyStagedPerm(registry.viewRuntime(), sessionId, gen),
  }
  /* Everything the two sources read off the page. `modelSet` is the island's
     verb, faked above; the chip painter is the page's. */
  model.setChipPainter(() => {})
  const settings = {
    setupState: model.setupState,
    openModelsForMissingProvider: model.openModelsForMissingProvider,
    loadProviders: model.loadProviders,
    persistModel: model.persistModel,
    loadPermMode: settingsModule.loadPermMode,
    loadSettings: settingsModule.loadSettings,
    settingsSnapshot: settingsModule.settingsSnapshot,
    loadDefaultProviders: model.loadDefaultProviders,
    get providersLive() { return model.modelSource.providers() },
    get defaultProvidersLive() { return model.defaultProviders() },
    get defaultModelLive() { return model.defaultModel() },
    get defaultProviderLive() { return model.defaultProvider() },
  }
  const tick = () => new Promise((r) => setTimeout(r, 0))
  return {
    settings,
    overrides,
    calls,
    source: model.modelSource,
    /* A switch to the new-task screen, which is one of the two paths that
       spends a generation ticket -- the real counter, not a stand-in. */
    bump: () => {
      switching = true
      try { overrides.startDraft() } finally { switching = false }
      return generation()
    },
    gen: () => generation(),
    effortRead: (sid?: string | null, gen?: number, effortModel?: string) =>
      model.effortSource.read(sid, gen, effortModel),
    effortSet: (effort: string | null) => model.effortSource.set(effort),
    /* Every read the effort store was asked for, as [conversation, ticket]. */
    effortReads: () => calls.filter((c) => c[0] === 'loadEffort').map((c) => c[1] as { sid: string | null | undefined; gen: number | undefined }),
    tierRead: (sid?: string | null, gen?: number) => model.tierSource.read(sid, gen),
    tierSet: (mode: string) => model.tierSource.set(mode),
    /* Every read the tier store was asked for, as [conversation, ticket]. */
    tierReads: () => calls.filter((c) => c[0] === 'loadTier').map((c) => c[1] as { sid: string | null | undefined; gen: number | undefined }),
    inFlight: () => pending.map((p) => p.method),
    param: (i: number) => pending[i]!.params,
    settle: (i: number, answer: unknown) => {
      pending[i]!.res(answer)
      if (pending[i]!.method === 'model.options') {
        selections.filter((p) => p.params.session_id === pending[i]!.params.session_id).forEach((p) => p.res(answer))
      }
      return tick()
    },
    fail: (i: number, error: unknown) => {
      pending[i]!.rej(error)
      if (pending[i]!.method === 'model.options') {
        selections.filter((p) => p.params.session_id === pending[i]!.params.session_id).forEach((p) => p.rej(error))
      }
      return tick()
    },
    modelsSet: () => calls.filter((c) => c[0] === 'modelSet').map((c) => c[1]),
  }
}

describe('the first-run provider guard', () => {
  it('opens Models when setup reports no configured provider', async () => {
    const h = await live()
    h.settings.setupState.providerConfigured = false
    expect(h.settings.openModelsForMissingProvider()).toBe(true)
    expect(h.calls.filter((c) => c[0] === 'openModels')).toHaveLength(1)
  })

  it('stops redirecting as soon as a provider refresh authenticates one', async () => {
    const h = await live({ session: 'sess-1' })
    h.settings.setupState.providerConfigured = false
    const read = h.settings.loadProviders()
    await h.settle(0, { providers: [{ slug: 'anthropic', name: 'Anthropic', authenticated: true, models: [] }] })
    await read

    expect(h.settings.openModelsForMissingProvider()).toBe(false)
    expect(h.calls.filter((c) => c[0] === 'openModels')).toEqual([])
  })

  it('does not redirect while first-run status is still unknown', async () => {
    const h = await live()
    expect(h.settings.openModelsForMissingProvider()).toBe(false)
    expect(h.calls.filter((c) => c[0] === 'openModels')).toEqual([])
  })
})

describe('the picker\'s settings door', () => {
  it('lands on Model providers, which is the page it names', async () => {
    /* The footer says "manage models and accounts", and settings opened
       wherever it had been left last -- General, on a fresh page -- so the
       reader who asked for one page got another. Model providers is where a
       key is entered and a model list is built. */
    const h = await live()
    h.source.openSettings()
    expect(h.calls.filter((c) => c[0] === 'openModels')).toHaveLength(1)
  })
})

describe('the live model refresh', () => {
  it('drops a superseded refresh even when its response lands last', async () => {
    const h = await live()
    h.bump()
    h.settings.loadProviders('a', h.gen())
    h.bump()
    h.settings.loadProviders('b', h.gen())

    await h.settle(1, { model: 'model-b', providers: [] })
    await h.settle(0, { model: 'model-a', providers: [] })

    expect(h.modelsSet()).toEqual(['model-b'])
  })

  it('commits a refresh whose generation is still current', async () => {
    const h = await live()
    h.bump()
    h.settings.loadProviders('a', h.gen())
    await h.settle(0, { model: 'model-a', providers: [] })
    expect(h.calls).toContainEqual(['modelSet', 'model-a'])
  })

  it('takes its own ticket when the caller brought none, so a late answer is still dropped', async () => {
    /* Three call sites do not pass a generation (the settings load, the
       provider-op refresh, and any future one). Capturing at entry is what
       makes them safe by construction instead of by each caller remembering. */
    const h = await live()
    h.settings.loadProviders('a')
    h.bump()
    await h.settle(0, { model: 'model-a', providers: [] })
    expect(h.modelsSet()).toEqual([])
  })

  it('commits a ticketless refresh when nothing moved under it', async () => {
    const h = await live()
    h.settings.loadProviders('a')
    await h.settle(0, { model: 'model-a', providers: [] })
    expect(h.calls).toContainEqual(['modelSet', 'model-a'])
  })

  it('omits session_id when there is no session, rather than serializing null', async () => {
    const h = await live()
    h.settings.loadProviders(null)
    expect(h.param(0)).toEqual({})
    h.settings.loadProviders('a')
    expect(h.param(1)).toEqual({ session_id: 'a' })
  })
})

describe('the live effort read', () => {
  it('asks about the conversation it was given, and drops an answer whose switch was overtaken', async () => {
    /* A switch asks for the conversation being opened before the page's
       current session moves over, so the key is the caller's to name; and an
       answer about a view the reader has left is dropped, as the provider
       refresh drops its own. */
    const h = await live()
    h.bump()
    const read = h.effortRead('b', h.gen())
    expect(h.inFlight()).toEqual(['session.set_effort'])
    expect(h.param(0)).toEqual({ session_key: 'b' })
    h.bump()
    await h.settle(0, { session_key: 'b', effort: 'high', default: null, options: ['low', 'high'] })
    expect(await read).toBeNull()
  })

  it('answers a read whose switch still stands, and reads the draft with no key', async () => {
    const h = await live()
    const read = h.effortRead('a', h.gen())
    await h.settle(0, { session_key: 'a', effort: 'low', default: null, options: ['low', 'high'] })
    expect(await read).toEqual({ session_key: 'a', effort: 'low', default: null, options: ['low', 'high'] })
    void h.effortRead(null)
    expect(h.param(1)).toEqual({ session_key: '' })
  })

  it('forwards the model a draft asks about', async () => {
    const h = await live()
    void h.effortRead(null, undefined, 'openai/gpt-5.5-pro')
    expect(h.param(0)).toEqual({ session_key: '', model: 'openai/gpt-5.5-pro' })
  })
})

describe('the live tier read', () => {
  const MENU = [{ id: 'high', name: 'High' }, { id: 'max', name: 'Max' }]

  it('asks about the conversation it was given, and drops an answer whose switch was overtaken', async () => {
    /* The same shape as the effort read, for the same switch: the key is the
       caller's to name, because a switch asks before the page's current
       session moves over; and an answer about a view the reader has left is
       dropped rather than painted. */
    const h = await live()
    h.bump()
    const read = h.tierRead('b', h.gen())
    expect(h.inFlight()).toEqual(['session.set_mode'])
    expect(h.param(0)).toEqual({ session_key: 'b' })
    h.bump()
    await h.settle(0, { mode: 'max', availableModes: MENU })
    expect(await read).toBeNull()
  })

  it('answers a read whose switch still stands, and reads the draft with no key', async () => {
    const h = await live()
    const read = h.tierRead('a', h.gen())
    await h.settle(0, { mode: 'high', availableModes: MENU })
    expect(await read).toEqual({ mode: 'high', availableModes: MENU })
    void h.tierRead(null)
    expect(h.param(1)).toEqual({ session_key: '' })
  })

  it('reads the view on screen when the caller names none', async () => {
    /* The boot read and the command that re-reads the chip bring no
       conversation of their own: the source answers for whatever is on screen,
       under the ticket current when the read starts. */
    const h = await live({ session: 'sess-1' })
    const read = h.tierRead()
    expect(h.inFlight()).toEqual(['session.set_mode'])
    expect(h.param(0)).toEqual({ session_key: 'sess-1' })
    await h.settle(0, { mode: 'high', availableModes: MENU })
    expect(await read).toEqual({ mode: 'high', availableModes: MENU })
  })

  it('keeps the catalogue a dropped answer carried, which is the deployment\'s and not the conversation\'s', async () => {
    /* A pick staged on a draft is echoed back with the catalogue last heard,
       so the row can draw the rungs before any session exists -- and the
       rungs are the same whichever conversation the answer was about. */
    const h = await live()
    h.bump()
    const read = h.tierRead('b', h.gen())
    h.bump()
    await h.settle(0, { mode: 'max', availableModes: MENU })
    expect(await read).toBeNull()
    expect(await h.tierSet('high')).toEqual({ mode: 'high', availableModes: MENU })
  })
})

describe('the live tier set', () => {
  const MENU = [{ id: 'high', name: 'High' }, { id: 'max', name: 'Max' }]

  it('drops a pick the switch has overtaken rather than painting it on the new view', async () => {
    /* The write is about the conversation on screen when the row was clicked,
       and its reply paints the chip. A reader who opens another conversation
       before that reply lands must keep the new view's own rung: the store
       absorbs nothing when the source answers null. */
    const h = await live({ session: 'a' })
    const set = h.tierSet('max')
    expect(h.inFlight()).toEqual(['session.set_mode'])
    expect(h.param(0)).toEqual({ session_key: 'a', mode: 'max' })
    h.bump()
    await h.settle(0, { mode: 'max', availableModes: MENU })
    expect(await set).toBeNull()
  })

  it('answers a pick whose view still stands', async () => {
    const h = await live({ session: 'a' })
    const set = h.tierSet('max')
    await h.settle(0, { mode: 'max', availableModes: MENU })
    expect(await set).toEqual({ mode: 'max', availableModes: MENU })
  })
})

describe('the live model persist', () => {
  it('a default write carries the visible session and repaints a chip that follows the default', async () => {
    const h = await live({ session: 'sess-1', answers: { 'config.set': { applied: true, applies_to_session: true } } })
    await expect(h.settings.persistModel('m2', 'minimax', 'default')).resolves.toBeUndefined()
    expect(h.calls[0]).toEqual(['config.set', { key: 'model', value: 'm2', provider: 'minimax', scope: 'default', session_id: 'sess-1' }])
    expect(h.calls).toContainEqual(['model.options', { session_id: 'sess-1' }])
    expect([h.settings.defaultModelLive, h.settings.defaultProviderLive]).toEqual(['m2', 'minimax'])
  })

  it('says needs_restart when the default landed in a gateway with no loop', async () => {
    /* A first run: the config is right and this process still cannot chat on
       it. The wizard's model step reads this to say so. */
    const h = await live({ answers: { 'config.set': { applied: true, needs_restart: true } } })
    await expect(h.settings.persistModel('m2', 'minimax', 'default')).resolves.toBe('needs_restart')
  })

  it('re-reads the effort row with a staged model pick', async () => {
    const h = await live()
    await h.settings.persistModel('m2', 'minimax', 'session')
    expect(h.effortReads().at(-1)).toEqual({ sid: null, gen: h.gen(), model: 'm2' })
  })

  it('re-reads the effort row of the session it wrote', async () => {
    const h = await live({ session: 'sess-1', answers: { 'config.set': { applied: true } } })
    await h.settings.persistModel('m2', 'minimax', 'session')
    expect(h.effortReads().at(-1)).toEqual({ sid: 'sess-1', gen: h.gen() })
  })

  it('re-reads the effort row of the session a both-scope write moved', async () => {
    /* The composer chip is the opener that draws the effort row, and it opens
       with scope 'both'; this branch returned before reading it. */
    const h = await live({ session: 'sess-1', answers: { 'config.set': { applied: true } } })
    await h.settings.persistModel('m2', 'minimax', 'both')
    expect(h.effortReads().at(-1)).toEqual({ sid: 'sess-1', gen: h.gen() })
  })

  it('re-reads the effort row with the staged model of a both-scope draft write', async () => {
    const h = await live({ answers: { 'config.set': { applied: true } } })
    await h.settings.persistModel('m2', 'minimax', 'both')
    expect(h.effortReads().at(-1)).toEqual({ sid: null, gen: h.gen(), model: 'm2' })
  })

  it('rejects a refused session write, because only the caller\'s catch puts the chip back', async () => {
    /* `choose` moves the chip before the round trip and rolls it back only in
       its catch, so a refusal that RESOLVES left the chip on a model the
       session does not have and the page saying it switched. */
    const h = await live({ session: 'sess-1', answers: { 'config.set': { applied: false, previous: null, scope: 'session' } } })
    const { t } = await import('../../i18n/t')
    await expect(h.settings.persistModel('m2', 'minimax', 'session')).rejects.toMatchObject({
      data: { detail: t('gui.model.refused') },
    })
  })

  it('an applied session write resolves and says nothing', async () => {
    const h = await live({ session: 'sess-1', answers: { 'config.set': { applied: true, previous: 'm1', scope: 'session' } } })
    await expect(h.settings.persistModel('m2', 'minimax', 'session')).resolves.toBeUndefined()
  })

  it('a default write moves a visible draft chip, which follows the default like an unswitched session', async () => {
    const h = await live({ answers: { 'config.set': { applied: true } } })
    await h.settings.persistModel('m2', 'minimax', 'default')
    expect(h.calls).toContainEqual(['modelSet', 'm2'])
  })

  it('a default write leaves a draft that staged its own pick alone', async () => {
    const h = await live({ answers: { 'config.set': { applied: true } } })
    h.overrides.staged.model = { model: 'other', provider: 'anthropic' }
    await h.settings.persistModel('m2', 'minimax', 'default')
    expect(h.modelsSet()).toEqual([])
  })

  it('a default write leaves a session with its own binding alone', async () => {
    const h = await live({ session: 'sess-1', answers: { 'config.set': { applied: true, applies_to_session: false } } })
    await h.settings.persistModel('m2', 'minimax', 'default')
    expect(h.calls.filter((c) => c[0] === 'model.options')).toEqual([])
    expect([h.settings.defaultModelLive, h.settings.defaultProviderLive]).toEqual(['m2', 'minimax'])
  })

  it('a refused default write moves neither half of the stored default pair', async () => {
    const h = await live({ session: 'sess-1' })
    /* Caught as it is made, not after the refusal: a rejection left unheld
       while the test drives the clock is an unhandled rejection. */
    const write = h.settings.persistModel('m2', 'minimax', 'default')
      .then(() => null, (e) => e)
    await h.fail(0, new Error('boom'))
    expect((await write)?.message).toBe('boom')
    expect([h.settings.defaultModelLive, h.settings.defaultProviderLive]).toEqual(['', ''])
  })

  /* The fourth path, added with the migration: a session pick WITH a session
     writes under it and nothing else -- no default pair moves, no refresh. */
  it('a session pick writes under that session and moves no default', async () => {
    const h = await live({ session: 'sess-1', answers: { 'config.set': { applied: true } } })
    await h.settings.persistModel('m2', 'minimax', 'session')
    expect(h.calls).toEqual([
      ['config.set', { key: 'model', value: 'm2', provider: 'minimax', session_id: 'sess-1' }],
      ['loadEffort', { sid: 'sess-1', gen: h.gen() }],
    ])
    expect([h.settings.defaultModelLive, h.settings.defaultProviderLive]).toEqual(['', ''])
  })

  it('a session pick with no session stages and says so', async () => {
    const h = await live()
    const out = await h.settings.persistModel('m2', 'minimax', 'session')
    expect(out).toBe('staged')
    expect(h.overrides.staged.model).toEqual({ model: 'm2', provider: 'minimax' })
    expect(h.calls).toEqual([['loadEffort', { sid: null, gen: h.gen(), model: 'm2' }]])
  })

  /* The composer chip's pick: one write moves this conversation and the
     default a new one starts on. Two calls would leave a partial failure --
     a session binding written and a default refused, or the reverse -- with
     the picker unable to roll either half back. */
  it('a composer pick writes the conversation and the default in one call', async () => {
    const h = await live({ session: 'sess-1', answers: { 'config.set': { applied: true, scope: 'both', applies_to_session: true } } })
    await expect(h.settings.persistModel('m2', 'minimax', 'both')).resolves.toBeUndefined()
    expect(h.calls[0]).toEqual([
      'config.set',
      { key: 'model', value: 'm2', provider: 'minimax', scope: 'both', session_id: 'sess-1' },
    ])
    expect([h.settings.defaultModelLive, h.settings.defaultProviderLive]).toEqual(['m2', 'minimax'])
  })

  it('a composer pick on a draft writes the default and holds the pick for its new session', async () => {
    const h = await live({ answers: { 'config.set': { applied: true } } })
    const out = await h.settings.persistModel('m2', 'minimax', 'both')
    expect(out).toBe('staged')
    /* No session_id: the default is what a conversation minted from this
       draft reads, and the staged pair re-states it on that session. */
    expect(h.calls[0]).toEqual(['config.set', { key: 'model', value: 'm2', provider: 'minimax', scope: 'both' }])
    expect(h.overrides.staged.model).toEqual({ model: 'm2', provider: 'minimax' })
    expect([h.settings.defaultModelLive, h.settings.defaultProviderLive]).toEqual(['m2', 'minimax'])
  })

  it('a draft composer pick reaches the session its first message mints', async () => {
    const h = await live({ answers: { 'config.set': { applied: true } } })
    await h.settings.persistModel('m2', 'minimax', 'both')
    const applied = h.overrides.applyStagedModel('new-session', h.gen())
    await applied
    /* The default write is what the minted session reads; the staged pair is
       also bound to it before the first turn, so a default moved elsewhere in
       between cannot take the draft's pick. */
    expect(h.calls).toContainEqual([
      'config.set',
      { key: 'model', value: 'm2', provider: 'minimax', session_id: 'new-session' },
    ])
  })

  it('a draft pick in flight stays with the draft it was made in', async () => {
    const h = await live()
    /* The write is in flight and the reader starts another draft meanwhile. The
       pick belongs to the first draft's staging object; reading `staging()`
       after the await would put it on the new draft, an invisible choice
       crossing a conversation boundary. */
    const first = h.overrides.staged
    const write = h.settings.persistModel('m2', 'minimax', 'both')
    h.bump()
    const second = h.overrides.staged
    await h.settle(0, { applied: true })
    await write
    expect(first.model).toEqual({ model: 'm2', provider: 'minimax' })
    expect(second.model).toBeNull()
  })

  it('binds a pending composer pick to the session created before the write returns', async () => {
    const h = await live()
    const first = h.overrides.staged
    const write = h.settings.persistModel('m2', 'minimax', 'both')
    const promotion = h.overrides.applyStagedModel('made', h.gen())
    h.bump()
    await h.settle(0, { applied: true })
    await write
    expect(h.inFlight()).toEqual(['config.set', 'config.set'])
    expect(h.param(1)).toEqual({ key: 'model', value: 'm2', provider: 'minimax', session_id: 'made' })
    await h.settle(1, { applied: true })
    await promotion
    expect(first.model).toBeNull()
    expect(h.overrides.staged.model).toBeNull()
  })

  it('rejects a refused composer pick so the chip rolls back', async () => {
    const h = await live({ session: 'sess-1', answers: { 'config.set': { applied: false, previous: null, scope: 'both' } } })
    const { t } = await import('../../i18n/t')
    await expect(h.settings.persistModel('m2', 'minimax', 'both')).rejects.toMatchObject({
      data: { detail: t('gui.model.refused') },
    })
    expect([h.settings.defaultModelLive, h.settings.defaultProviderLive]).toEqual(['', ''])
  })
})

describe('the live settings snapshot', () => {
  it('pairs the default model with the default provider, not the visible session', async () => {
    const h = await live({
      session: 'sess-1',
      answers: {
        'settings.get': { settings: { agents: { defaults: { model: 'default-b', provider: 'openrouter' } } } },
        'model.options': { model: 'session-a', provider: 'anthropic', providers: [] },
      },
    })
    await h.settings.loadSettings()
    const snap = h.settings.settingsSnapshot()
    expect(snap.model).toBe('default-b')
    expect(snap.curProvider).toBe('openrouter')
  })
})

describe('providers the page does not offer', () => {
  const row = (slug: string) => ({ slug, name: slug, authenticated: false, models: [] })

  async function listed(providers: unknown[]) {
    const h = await live({ session: 'sess-1', answers: { 'model.options': { model: '', provider: '', providers } } })
    await h.settings.loadProviders()
    return h.settings.providersLive
  }

  it('keeps every row the wire reports, the two generic ones included', async () => {
    /* `hosted_vllm` and `custom` used to be dropped here, on the reasoning that
       a row whose name says nothing about what it reaches is noise beside fifty
       that do. The settings catalogue has a search box and six filters, and
       `custom` is the page's only entry for a vendor Raven carries no spec for,
       so the whole list travels and the surfaces choose. */
    const rows = await listed([row('anthropic'), row('custom'), row('hosted_vllm'), row('ollama_chat')])

    expect(rows.map((p) => p.id)).toEqual(['anthropic', 'custom', 'hosted_vllm', 'ollama_chat'])
  })

  it('carries the two facts only the registry has: gateway and which row is current', async () => {
    const rows = await listed([
      { ...row('openrouter'), gateway: true },
      { ...row('anthropic'), is_current: true },
    ])

    expect(rows.map((p) => [p.id, !!p.gateway, !!p.current])).toEqual([
      ['openrouter', true, false],
      ['anthropic', false, true],
    ])
  })
})

describe('one catalogue read per question', () => {
  const row = (slug: string) => ({ slug, name: slug, authenticated: true, models: [`${slug}/m`] })

  it('two default-scoped reads in flight share one model.options call', async () => {
    /* The boot asks this question from three places within a second, and each
       was a full catalogue build on the gateway. */
    const h = await live()
    const chip = h.settings.loadProviders(null)
    const snapshot = h.settings.loadDefaultProviders()
    expect(h.inFlight()).toEqual(['model.options'])

    await h.settle(0, { model: 'deepseek/d', provider: 'deepseek', providers: [row('deepseek')] })
    await Promise.all([chip, snapshot])

    expect(h.settings.providersLive.map((p) => p.id)).toEqual(['deepseek'])
    expect(h.settings.defaultProvidersLive.map((p) => p.id)).toEqual(['deepseek'])
  })

  it('a read for a conversation is its own question', async () => {
    const h = await live()
    void h.settings.loadProviders('sess-1')
    void h.settings.loadDefaultProviders()
    expect(h.inFlight()).toEqual(['model.options', 'model.options'])
  })

  it('asks again once the shared answer has landed', async () => {
    const h = await live()
    const first = h.settings.loadDefaultProviders()
    await h.settle(0, { providers: [row('deepseek')] })
    await first
    void h.settings.loadDefaultProviders()
    expect(h.inFlight()).toEqual(['model.options', 'model.options'])
  })
})

describe('the two provider scopes', () => {
  const row = (slug: string, current = false) =>
    ({ slug, name: slug, authenticated: true, models: [`${slug}/m`], is_current: current })

  it('a default-scoped read leaves the conversation rows alone', async () => {
    /* `is_current` is the whole difference: the backend marks the
       conversation's provider when the read names a session and
       agents.defaults' when it does not. Sharing one array let the settings
       dialog's read -- which every settings write repeats -- put the default's
       answer under the composer's picker, which then opened on the default's
       column with the conversation's model prepended and ticked there, under a
       vendor whose key does not serve it. */
    const h = await live({ session: 'sess-1' })

    const perSession = h.settings.loadProviders()
    await h.settle(0, { model: 'gemini/g', provider: 'gemini', providers: [row('deepseek'), row('gemini', true)] })
    await perSession
    expect(h.settings.providersLive.filter((p) => p.current).map((p) => p.id)).toEqual(['gemini'])

    const perDefault = h.settings.loadDefaultProviders()
    await h.settle(1, { model: 'deepseek/d', provider: 'deepseek', providers: [row('deepseek', true), row('gemini')] })
    await perDefault

    expect(h.settings.providersLive.filter((p) => p.current).map((p) => p.id)).toEqual(['gemini'])
    expect(h.settings.defaultProvidersLive.filter((p) => p.current).map((p) => p.id)).toEqual(['deepseek'])
  })
})

describe('the completed device sign-in attempt', () => {
  it('rides from model.options onto the provider row the settings page reads', async () => {
    /* A reauthorization closes when the attempt it was issued matches the one
       the gateway reports; a row that drops the field leaves the code on
       screen until it expires. A provider the gateway never names keeps no
       attempt, which is the older-gateway answer. */
    const h = await live()
    const read = h.settings.loadDefaultProviders()
    await h.settle(0, {
      model: 'gpt-5', provider: 'openai_codex',
      providers: [
        { slug: 'openai_codex', name: 'OpenAI Codex', authenticated: true, models: [] },
        { slug: 'minimax_global', name: 'MiniMax Global', authenticated: true, models: [] },
      ],
      oauth_completed_attempts: { openai_codex: 'attempt-1' },
    })
    await read

    expect(h.settings.defaultProvidersLive.map((p) => [p.id, p.oauthCompletedAttempt])).toEqual([
      ['openai_codex', 'attempt-1'],
      ['minimax_global', undefined],
    ])
  })
})

describe('the default-scoped provider read', () => {
  const row = (slug: string, current = false) => ({ slug, name: slug, authenticated: true, current, models: [] })
  it('asks once when the page and the picker both refresh with no conversation open', async () => {
    /* A provider write refreshes both; with no session the two reads are the
       same live round trip to every vendor, most of a second each. */
    const h = await live({ session: null })
    const a = h.settings.loadDefaultProviders()
    const b = h.settings.loadProviders()
    expect(h.inFlight()).toEqual(['model.options'])
    await h.settle(0, { model: 'deepseek/d', provider: 'deepseek', providers: [row('deepseek', true)] })
    await Promise.all([a, b])
    expect(h.settings.defaultProvidersLive.map((p) => p.id)).toEqual(['deepseek'])
    expect(h.settings.providersLive.map((p) => p.id)).toEqual(['deepseek'])
  })

  it('asks again once the shared read has answered', async () => {
    const h = await live({ session: null })
    const a = h.settings.loadDefaultProviders()
    await h.settle(0, { providers: [] })
    await a
    void h.settings.loadDefaultProviders()
    expect(h.inFlight()).toEqual(['model.options', 'model.options'])
  })
})

describe('the follows-default repaint under navigation', () => {
  it('drops the repaint when the reader left during the write', async () => {
    const h = await live({ session: 'a' })
    const write = h.settings.persistModel('m2', 'minimax', 'default')
    h.bump()
    await h.settle(0, { applied: true, applies_to_session: true })
    await write
    expect(h.inFlight()).toEqual(['config.set'])
    expect(h.modelsSet()).toEqual([])
  })

  it('drops a draft repaint when the reader opened a conversation during the write', async () => {
    /* The draft branch runs after the same await, so it needs the same ticket:
       the picker has closed, nothing locks the write, and opening a conversation
       advances the generation. Without the check the resolved draft write
       repaints a chip that has since been loaded for that conversation. */
    const h = await live()
    const write = h.settings.persistModel('m2', 'minimax', 'default')
    h.bump()
    await h.settle(0, { applied: true })
    await write
    expect(h.modelsSet()).toEqual([])
  })

  it('commits a draft repaint when the reader stayed on the draft', async () => {
    const h = await live()
    const write = h.settings.persistModel('m2', 'minimax', 'default')
    await h.settle(0, { applied: true })
    await write
    expect(h.calls).toContainEqual(['modelSet', 'm2'])
  })

  it('commits the repaint when the reader stayed', async () => {
    const h = await live({ session: 'a' })
    const write = h.settings.persistModel('m2', 'minimax', 'default')
    await h.settle(0, { applied: true, applies_to_session: true })
    await write
    await h.settle(1, { model: 'm2', providers: [] })
    expect(h.calls).toContainEqual(['modelSet', 'm2'])
  })
})

describe('the staged draft-write recovery', () => {
  /* The real applyStagedModel driving the real loadProviders over one shared
   * viewGen, with the config.set response deferred: the recovery refresh reports
   * on the session the send began under, so leaving it must drop the answer. */
  async function staged() {
    const h = await live({ session: 'a' })
    h.overrides.staged.model = { model: 'm2', provider: 'minimax' }
    return h
  }

  it('drops its refusal refresh when the reader opened another conversation', async () => {
    /* Order is the whole point: the reader leaves while `config.set` is still
       pending, so by the time the refusal fires the generation has ALREADY
       moved. A ticket taken when the refresh starts would read as current and
       repaint B; only the generation captured when the send began is right. */
    const h = await staged()
    const applied = h.overrides.applyStagedModel('a', h.gen())
    h.bump()
    await h.fail(0, { data: { detail: 'credential gone' } })
    await applied
    expect(h.inFlight()).toEqual(['config.set'])
    expect(h.modelsSet()).toEqual([])
    expect(h.calls.some((c) => c[0] === 'toast')).toBe(true)
  })

  it('reconciles the chip when the reader stayed on that conversation', async () => {
    const h = await staged()
    const applied = h.overrides.applyStagedModel('a', h.gen())
    await h.fail(0, { data: { detail: 'credential gone' } })
    await applied
    await h.settle(1, { model: 'model-a', providers: [] })
    expect(h.calls).toContainEqual(['modelSet', 'model-a'])
  })

  it('speaks and reconciles when the refusal RESOLVES rather than raises', async () => {
    /* A first run answers `applied: false`: there is no loop to bind a session
       to, because this gateway started without a model. That resolves, so a
       catch-only recovery heard nothing and left the chip showing a model the
       session does not have -- after a pick the reader was told was staged. */
    const h = await staged()
    const applied = h.overrides.applyStagedModel('a', h.gen())
    await h.settle(0, { applied: false, previous: null, scope: 'session' })
    await applied
    expect(h.calls.some((c) => c[0] === 'toast')).toBe(true)
    expect(h.inFlight()).toEqual(['config.set', 'model.options'])
    await h.settle(1, { model: 'model-a', providers: [] })
    expect(h.calls).toContainEqual(['modelSet', 'model-a'])
  })

  it('says nothing and refreshes nothing when the write lands', async () => {
    const h = await staged()
    const applied = h.overrides.applyStagedModel('a', h.gen())
    await h.settle(0, { applied: true })
    await applied
    expect(h.calls.filter((c) => c[0] === 'toast' || c[0] === 'modelSet')).toEqual([])
    expect(h.inFlight()).toEqual(['config.set'])
  })
})

describe('the staged effort write', () => {
  /* The real applyStagedEffort over the real switch counter, with the
     `session.set_effort` write deferred. The re-read that follows the write is
     about the session the promotion minted, and it has to carry the ticket the
     promotion began under: a ticket taken after the await is whichever view the
     reader has opened since, and under that one the effort source would paint
     this session's rung over that view's own read. */
  const reply = { session_key: 'a', effort: 'high', default: null, options: ['low', 'high'] }

  it('re-reads the minted session under the promotion\'s ticket, not the one current after the write', async () => {
    const h = await live({ session: 'a' })
    h.overrides.staged.effort = 'high'
    const began = h.gen()
    const applied = h.overrides.applyStagedEffort('a', began)
    expect(h.inFlight()).toEqual(['session.set_effort'])
    expect(h.param(0)).toEqual({ session_key: 'a', effort: 'high' })
    /* The reader opens another view while the write is in flight; that view
       reads its own effort at once, under its own ticket. */
    h.bump()
    await h.settle(0, reply)
    await applied
    expect(h.effortReads()).toEqual([{ sid: null, gen: h.gen() }, { sid: 'a', gen: began }])
    /* And that ticket is spent, so the read it starts is one the source drops. */
    expect(began).not.toBe(h.gen())
    const read = h.effortRead('a', began)
    await h.settle(1, reply)
    expect(await read).toBeNull()
  })

  it('re-reads under a ticket that still stands when the reader stayed', async () => {
    const h = await live({ session: 'a' })
    h.overrides.staged.effort = 'high'
    const began = h.gen()
    const applied = h.overrides.applyStagedEffort('a', began)
    await h.settle(0, reply)
    await applied
    expect(h.effortReads()).toEqual([{ sid: 'a', gen: began }])
    expect(began).toBe(h.gen())
  })

  it('writes the draft\'s own pick after the reader has switched views', async () => {
    const h = await live({ session: 'a' })
    const registry = await import('../../state/session/registry')
    const runtime = await import('../../state/session/runtime')
    const draftRt = registry.viewRuntime()
    draftRt.staged.effort = 'high'
    h.bump()
    const applied = runtime.applyStagedEffort(draftRt, 'a', h.gen())
    const setAt = h.inFlight().lastIndexOf('session.set_effort')
    expect(setAt).toBeGreaterThan(-1)
    expect(h.param(setAt)).toEqual({ session_key: 'a', effort: 'high' })
    await h.settle(setAt, reply)
    await applied
  })
})

describe('a draft\'s effort pick', () => {
  /* A draft has no session to write to, so the pick is staged and the default
     read back for the reply. Staged before the read, so a send during the round
     trip carries it -- and put back when the read fails, because the caller then
     says the pick was not made and repaints the old rung, and a value left
     staged would run the first turn at a pick the reader was told did not take. */
  const draft = { session_key: '', effort: null, default: 'low', options: ['low', 'high'] }

  it('stages the pick before the draft read, and puts it back when that read fails', async () => {
    const h = await live()
    const failed = h.effortSet('high').catch((e: unknown) => e)
    expect(h.overrides.staged.effort).toBe('high')
    expect(h.inFlight()).toEqual(['session.set_effort'])
    expect(h.param(0)).toEqual({ session_key: '' })
    await h.fail(0, new Error('socket closed'))
    expect(await failed).toEqual(new Error('socket closed'))
    expect(h.overrides.staged.effort).toBeNull()
  })

  it('keeps the pick staged when the read lands, and answers it over the default', async () => {
    const h = await live()
    const set = h.effortSet('high')
    await h.settle(0, draft)
    expect(await set).toEqual({ ...draft, effort: 'high' })
    expect(h.overrides.staged.effort).toBe('high')
  })

  it('discards an answer for a draft the reader left while the set was in flight', async () => {
    const h = await live()
    const set = h.effortSet('high')
    h.bump()
    await h.settle(0, draft)
    expect(await set).toBeNull()
  })

  it('puts back the last pick whose read landed, not the one a failing read overtook', async () => {
    /* `high` landed; `medium` and then `low` go out and both fail. Neither
       stood, so what is staged afterwards is `high` -- not `medium`, which is
       merely what was staged when `low` was picked. */
    const h = await live()
    const first = h.effortSet('high')
    await h.settle(0, draft)
    await first
    const second = h.effortSet('medium').catch((e: unknown) => e)
    const third = h.effortSet('low').catch((e: unknown) => e)
    expect(h.overrides.staged.effort).toBe('low')
    await h.fail(1, new Error('socket closed'))
    await second
    /* The earlier failure finds a later pick staged and leaves it alone. */
    expect(h.overrides.staged.effort).toBe('low')
    await h.fail(2, new Error('socket closed'))
    await third
    expect(h.overrides.staged.effort).toBe('high')
  })
})

/* The permission chip's refresh runs the same race as the model's: two opens in
   a row, the first answer landing last. Same ticket, same outcome -- the chip
   shows the conversation the reader is in, which is the one the gate runs. */
describe('the staged tier write', () => {
  /* The real applyStagedTier over the real switch counter, with the
     `session.set_mode` write deferred. The re-read that follows the write is
     about the session the promotion minted, and it has to carry the ticket the
     promotion began under: a ticket taken after the await is whichever view the
     reader has opened since, and under that one the tier source would paint
     this session's rung over that view's own read. */
  it('re-reads the minted session under the promotion\'s ticket, not the one current after the write', async () => {
    const h = await live({ session: 'a' })
    h.overrides.staged.tier = 'max'
    const began = h.gen()
    const applied = h.overrides.applyStagedTier('a', began)
    expect(h.inFlight()).toEqual(['session.set_mode'])
    expect(h.param(0)).toEqual({ session_key: 'a', mode: 'max' })
    /* The reader opens another view while the write is in flight; that view
       reads its own tier at once, under its own ticket. */
    h.bump()
    await h.settle(0, { mode: 'max', availableModes: [] })
    await applied
    expect(h.tierReads()).toEqual([{ sid: null, gen: h.gen() }, { sid: 'a', gen: began }])
    /* And that ticket is spent, so the read it starts is one the source drops. */
    expect(began).not.toBe(h.gen())
    const read = h.tierRead('a', began)
    await h.settle(1, { mode: 'max', availableModes: [] })
    expect(await read).toBeNull()
  })

  it('re-reads under a ticket that still stands when the reader stayed', async () => {
    const h = await live({ session: 'a' })
    h.overrides.staged.tier = 'max'
    const began = h.gen()
    const applied = h.overrides.applyStagedTier('a', began)
    await h.settle(0, { mode: 'max', availableModes: [] })
    await applied
    expect(h.tierReads()).toEqual([{ sid: 'a', gen: began }])
    expect(began).toBe(h.gen())
  })
})

describe('the staged permission write', () => {
  /* The real applyStagedPerm over the real switch counter, with the
     `config.set` write deferred. As with the tier and the effort, the re-read
     after the write is about the session the promotion minted and carries the
     promotion's ticket, so a reader who left for another view is not painted
     with this session's mode. */
  it('re-reads under the promotion\'s ticket after the write', async () => {
    const h = await live({ session: 'a' })
    h.overrides.staged.perm = 'full'
    const began = h.gen()
    const applied = h.overrides.applyStagedPerm('a', began)
    expect(h.inFlight()).toEqual(['config.set'])
    expect(h.param(0)).toEqual({ key: 'permissions.mode', value: 'full', scope: 'session', session_id: 'a' })
    /* The reader opens another view while the write is in flight; that view
       reads its own mode at once, under its own ticket. */
    h.bump()
    await h.settle(0, { applied: true })
    await applied
    expect(h.calls.filter((c) => c[0] === 'config.get').at(-1)![1])
      .toEqual({ keys: ['permissions.mode'], session_id: 'a' })
    /* The staged write's re-read lands under a spent ticket and paints
       nothing; the view the reader opened keeps the mode its own read gave.
       That read ran while the switch was starting, so the harness answered it
       with a promise that never settles -- nothing else is waiting to paint. */
    await h.settle(1, { config: { 'permissions.mode': 'full' } })
    expect(h.calls.filter((c) => c[0] === 'setPermMode').map((c) => c[1])).toEqual([])
  })

  it('re-reads under a ticket that still stands when the reader stayed', async () => {
    const h = await live({ session: 'a' })
    h.overrides.staged.perm = 'full'
    const began = h.gen()
    const applied = h.overrides.applyStagedPerm('a', began)
    await h.settle(0, { applied: true })
    await applied
    await h.settle(1, { config: { 'permissions.mode': 'full' } })
    expect(h.calls.filter((c) => c[0] === 'setPermMode').map((c) => c[1])).toEqual(['full'])
  })
})

describe('the live permission-mode refresh', () => {
  it('drops a superseded refresh even when its response lands last', async () => {
    const h = await live()
    h.bump()
    h.settings.loadPermMode('a', h.gen())
    h.bump()
    h.settings.loadPermMode('b', h.gen())

    await h.settle(1, { config: { 'permissions.mode': 'full' } })
    await h.settle(0, { config: { 'permissions.mode': 'ask' } })

    expect(h.calls.filter((c) => c[0] === 'setPermMode').map((c) => c[1])).toEqual(['full'])
    expect(h.param(0)).toEqual({ keys: ['permissions.mode'], session_id: 'a' })
  })

  it('reads the default for a draft and takes its own ticket when the caller brought none', async () => {
    const h = await live()
    h.bump()
    h.settings.loadPermMode(null)
    expect(h.param(0)).toEqual({ keys: ['permissions.mode'] })
    await h.settle(0, { config: {} })
    expect(h.calls.filter((c) => c[0] === 'setPermMode').map((c) => c[1])).toEqual(['ask'])
  })
})
