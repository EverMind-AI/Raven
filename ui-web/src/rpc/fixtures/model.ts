/* Which providers this install can reach, and the two writes the key form
 * makes.
 *
 * Two libraries in one file: the seven rows the settings page has always shown,
 * and the nine-row first-run canvas `?onboard=demo` opens -- which is an
 * override group rather than part of the offline library, because it is asked
 * for by URL and is wanted on a live page too (a first-run flow that writes
 * nothing is exactly what there was no way to look at before).
 */

import type { FixtureEnv, Fixtures } from '../fixtureTransport'
import type { ModelLabel, ResultOf } from '../generated'
import type { Overrides } from '../overrideTransport'

type Provider = ResultOf<'model.options'>['providers'][number]

/* One row as it is written here; the rest of the wire shape is filled in by
   `wire` below, since a canned list has no protocol overrides or platform
   tags to report. */
interface Entry {
  slug: string
  name: string
  homepage: string
  models: string[]
  authenticated: boolean
  auth_type: string
  default_api_base?: string
  needs_api_base?: boolean
  /** Where the vendor hands out keys; the registry carries it for a few. */
  key_url?: string
  /** Resells other vendors' models; the catalogue page filters on it. */
  gateway?: boolean
  /** The image tool can run here; the roles card offers the image role these. */
  image_api?: boolean
  /** The video tool can run here; the roles card offers the video role these. */
  video_api?: boolean
  /** The kind per model id, where it is not text. The live reply carries one
      for every described model; offline, only the rows a page filters on need
      to differ, and text is what a missing label means. */
  kinds?: Record<string, ModelLabel['kind']>
}

/* What each vendor lists and this install has NOT added, per slug. Kept apart
   from `models` because that field is what the provider carries; this is what
   the add-a-model list has to offer. */
const UNADDED: Record<string, string[]> = {
  anthropic: ['claude-haiku-4-5', 'claude-opus-4-1'],
  openai: ['gpt-5', 'o4-mini'],
  deepseek: ['deepseek-r2'],
  minimax: ['minimax/MiniMax-Text-01'],
  openrouter: ['meta-llama/llama-4-maverick', 'qwen/qwen3-max', 'mistralai/mistral-large-3'],
}

const PROVIDERS: Entry[] = [
  { slug: 'minimax', name: 'MiniMax (Global)', homepage: 'https://platform.minimax.io/',
    models: ['minimax/MiniMax-M3', 'minimax/MiniMax-M2'], authenticated: true, auth_type: 'key' },
  { slug: 'minimax_cn_api', name: 'MiniMax (CN)', homepage: 'https://platform.minimaxi.com/',
    models: ['minimax-cn-api/MiniMax-M3', 'minimax-cn-api/MiniMax-M2'], authenticated: false,
    auth_type: 'endpoint', default_api_base: 'https://api.minimaxi.com/v1/' },
  { slug: 'anthropic', name: 'Anthropic', homepage: 'https://anthropic.com/', key_url: 'https://console.anthropic.com/settings/keys',
    models: ['claude-opus-4-5', 'claude-sonnet-4-6'], authenticated: true, auth_type: 'key' },
  { slug: 'openai', name: 'OpenAI', homepage: 'https://openai.com/', key_url: 'https://platform.openai.com/api-keys',
    models: ['gpt-5.1', 'gpt-5-mini'], authenticated: false, auth_type: 'key', image_api: true },
  { slug: 'deepseek', name: 'DeepSeek', homepage: 'https://deepseek.com/', key_url: 'https://platform.deepseek.com/api_keys',
    models: ['deepseek-v3.2'], authenticated: false, auth_type: 'key' },
  { slug: 'nvidia_nim', name: 'NVIDIA', homepage: 'https://build.nvidia.com/explore/discover',
    models: ['nvidia-nim/nvidia/nemotron-3-super-120b-a12b', 'nvidia-nim/openai/gpt-oss-120b'],
    authenticated: false, auth_type: 'key', default_api_base: 'https://integrate.api.nvidia.com/v1' },
  { slug: 'lm_studio', name: 'LM Studio', homepage: 'https://lmstudio.ai/', models: [],
    authenticated: false, auth_type: 'local', needs_api_base: true,
    default_api_base: 'http://localhost:1234/v1' },
  /* A gateway with one model of each kind a role slot filters on, so the
     offline page can open every slot's picker and show the filter working. */
  { slug: 'openrouter', name: 'OpenRouter', homepage: 'https://openrouter.ai/',
    key_url: 'https://openrouter.ai/keys', gateway: true, image_api: true, video_api: true, authenticated: true,
    auth_type: 'key',
    models: ['anthropic/claude-sonnet-4-5', 'openai/text-embedding-3-small', 'BAAI/bge-reranker-v2-m3', 'google/gemini-2.5-flash-image'],
    kinds: {
      'openai/text-embedding-3-small': 'embedding',
      'BAAI/bge-reranker-v2-m3': 'reranker',
      'google/gemini-2.5-flash-image': 'image',
    } },
]

/* The first-run canvas's own list. Nine rows rather than seven, and every one
   of them unauthenticated: this is the screen a fresh install opens on, so a
   row that is already signed in would hide the whole of what it is for. */
const ONBOARD: Entry[] = [
  { slug: 'anthropic', name: 'Anthropic', auth_type: 'key', authenticated: false,
    homepage: 'https://anthropic.com/',
    models: ['claude-fable-5', 'claude-opus-5', 'claude-sonnet-5', 'claude-haiku-4-5'] },
  { slug: 'openai', name: 'OpenAI', auth_type: 'key', authenticated: false,
    homepage: 'https://openai.com/', models: ['gpt-5.2', 'gpt-5.2-mini', 'o5', 'gpt-4.1'] },
  { slug: 'minimax_global', name: 'MiniMax Global', auth_type: 'oauth', authenticated: false,
    homepage: 'https://platform.minimax.io/', models: ['MiniMax-M2.5', 'MiniMax-M2'] },
  { slug: 'deepseek', name: 'DeepSeek', auth_type: 'key', authenticated: false,
    homepage: 'https://deepseek.com/', models: ['deepseek-chat', 'deepseek-reasoner'] },
  { slug: 'minimax', name: 'MiniMax (Global)', auth_type: 'key', authenticated: false,
    homepage: 'https://platform.minimax.io/', models: ['minimax/MiniMax-M3', 'minimax/MiniMax-M2.5'] },
  { slug: 'minimax_cn_api', name: 'MiniMax (CN)', auth_type: 'endpoint', authenticated: false,
    homepage: 'https://platform.minimaxi.com/', default_api_base: 'https://api.minimaxi.com/v1/',
    models: ['minimax-cn-api/MiniMax-M3'] },
  { slug: 'nvidia_nim', name: 'NVIDIA', auth_type: 'key', authenticated: false,
    homepage: 'https://build.nvidia.com/explore/discover',
    default_api_base: 'https://integrate.api.nvidia.com/v1',
    models: ['nvidia-nim/nvidia/nemotron-3-super-120b-a12b', 'nvidia-nim/openai/gpt-oss-120b'] },
  { slug: 'lm_studio', name: 'LM Studio', auth_type: 'local', needs_api_base: true, authenticated: false,
    homepage: 'https://lmstudio.ai/', default_api_base: 'http://localhost:1234/v1', models: [] },
  { slug: 'ollama', name: 'Ollama', auth_type: 'local', needs_api_base: true, authenticated: false,
    homepage: 'https://ollama.com/', models: ['qwen3:32b', 'llama4:70b'] },
]

const wire = (e: Entry, current: string): Provider => ({
  slug: e.slug, name: e.name, homepage: e.homepage, authenticated: e.authenticated,
  is_current: e.slug === current, auth_type: e.auth_type, models: e.models,
  configured_models: e.models, total_models: e.models.length,
  needs_api_base: !!e.needs_api_base, warning: '',
  key_url: e.key_url ?? null,
  extra_headers: {},
  gateway: !!e.gateway,
  image_api: !!e.image_api,
  video_api: !!e.video_api,
  /* The prefixes this provider answers to. Canned rows are named once and
     never renamed, so that is the slug itself. */
  route_names: [e.slug],
  /* One label per model, because the live reply carries a kind on every row it
     describes and the surfaces file a model by it. */
  model_labels: Object.fromEntries(
    e.models.map((m) => [m, { label: m.split('/').pop() as string, kind: e.kinds?.[m] ?? 'text' }]),
  ),
  ...(e.default_api_base ? { default_api_base: e.default_api_base } : {}),
})

/* The vendor's answer to a key before it is stored. A key spelled `bad` (or
   `sk-bad...`) is refused the way a vendor refuses one it never issued;
   anything else is confirmed against the row's own list. */
const keyCheck = (row: Entry | undefined, key?: string): ResultOf<'model.check_key'> => {
  if (key && /^(sk-)?bad/.test(key)) {
    return { ok: false, status: 'invalid_key', http_status: 401, models_count: 0, error: 'HTTP 401', refused: true }
  }
  if (!row) return { ok: false, status: 'unknown_provider', refused: false }
  return { ok: true, status: 'valid', http_status: 200, models_count: row.models.length, refused: false }
}

export interface ModelFixture {
  fixtures: Fixtures
}

export function createModel(_env: FixtureEnv): ModelFixture {
  const rows = PROVIDERS.map((p) => ({ ...p, models: [...p.models] }))
  const model = 'claude-fable-5'
  const provider = 'anthropic'
  const find = (slug: string): Entry | undefined => rows.find((p) => p.slug === slug)

  return {
    fixtures: {
      'model.options': (p) => p.include_providers === false
        ? { model, provider, providers: [] }
        : { model, provider, providers: rows.map((p) => wire(p, provider)), oauth_completed_attempts: {} },
      'model.check_key': (p) => keyCheck(find(p.slug), p.api_key),
      'model.save_key': (p) => {
        const row = find(p.slug)
        if (row) row.authenticated = true
        return { provider: wire(row || rows[0]!, provider) }
      },
      'model.disconnect': (p) => {
        const row = find(p.slug)
        if (row) row.authenticated = false
        return { disconnected: true }
      },
      /* A made-up key per connected row, so the eye has something to show. */
      'model.reveal_key': (p) => {
        const row = find(p.slug)
        return { api_key: row && row.authenticated ? `sk-fixture-${row.slug}-0000` : null }
      },
      'model.add_model': (p) => {
        const params = p as { slug: string; model: string }
        const row = find(params.slug)
        if (row && !row.models.includes(params.model)) row.models.push(params.model)
        return { provider: wire(row || rows[0]!, provider) }
      },
      'model.remove_model': (p) => {
        const params = p as { slug: string; model: string }
        const row = find(params.slug)
        if (row) row.models = row.models.filter((m) => m !== params.model)
        return { provider: wire(row || rows[0]!, provider) }
      },
      /* Nothing to ask: the drawer's list is whatever the row already
         declares, which is the honest answer with no provider behind it. */
      /* A vendor lists more than any one install has added -- that gap is the
         whole content of the add-a-model list, and returning the configured
         rows back verbatim left the offline page unable to show it at all:
         every row came back `added` and the list had nothing to offer. The
         catalogue is the row's own models plus a few of this vendor's that
         nobody added. */
      'model.fetch_models': (p) => {
        const row = find((p as { slug: string }).slug)
        const extra = row ? (UNADDED[row.slug] || []) : []
        return {
          models: [...(row ? row.models : []), ...extra].map((id) => ({
            id, label: id, kind: (row && row.kinds && row.kinds[id]) || 'chat',
            added: !!row && row.models.includes(id),
          })),
          status: 'ok',
          refused: false,
        }
      },
      'model.add_models': (p) => {
        const row = find(p.slug)
        for (const m of p.models) if (row && !row.models.includes(m)) row.models.push(m)
        return { provider: wire(row || rows[0]!, provider) }
      },
      'model.set_fields': (p) => ({ previous: Object.fromEntries(Object.keys(p.fields).map((k) => [k, null])) }),
      /* A device flow with no vendor behind it: the code is shown and never
         lands, which is the page's "waiting" state. */
      'model.oauth_login': () => ({
        verification_uri: 'https://example.com/device', user_code: 'ABCD-1234', expires_in: 900, attempt_id: 'demo-attempt',
      }),
      'model.set_protocol': (p) => ({
        provider: wire(find((p as { slug: string }).slug) || rows[0]!, provider),
      }),
    },
  }
}

/**
 * The `?onboard=demo` group: the first-run wizard on a machine that has
 * nothing set up, so it writes nothing.
 *
 * The base library describes a configured install -- two providers signed in,
 * a chat model chosen -- which is the one thing a first-run canvas cannot
 * show. So the provider list is this file's own unauthenticated rows, the
 * default model is withheld until the canvas sees it chosen, and
 * `setup.status` answers first-run; the roster, the web tools and the
 * importer keep the base library's answers, which already carry the scan
 * states the agents step and the sync step draw.
 */
export function onboardDemoOverrides(schedule: (ms: number, fn: () => void) => void): Overrides {
  const rows = ONBOARD.map((p) => ({ ...p, models: [...p.models] }))
  const completedAttempts: Record<string, string> = {}
  let attemptNumber = 0
  let picked: { model: string; provider: string } | null = null
  const wait = <T>(v: T, ms = 420): Promise<T> => new Promise((resolve) => { schedule(ms, () => resolve(v)) })
  const current = (): string => picked?.provider ?? ''

  return {
    'model.options': (p) => p.include_providers === false
      ? { model: picked?.model ?? '', provider: current(), providers: [] }
      : wait({
          model: picked?.model ?? '', provider: current(), providers: rows.map((p) => wire(p, current())),
          oauth_completed_attempts: { ...completedAttempts },
        }),
    'model.check_key': (p) => wait(keyCheck(rows.find((x) => x.slug === p.slug), p.api_key)),
    'model.save_key': (p) => {
      const row = rows.find((x) => x.slug === p.slug)
      /* The contract's answer is a provider, so a slug this library does not
         have is an error rather than a null one -- which is what it used to
         answer, behind a cast, for a shape the contract forbids. */
      if (!row) throw new Error(`no provider ${p.slug}`)
      row.authenticated = true
      return wait({ provider: wire(row, current()) })
    },
    'model.disconnect': (p) => {
      const row = rows.find((x) => x.slug === p.slug)
      if (row) row.authenticated = false
      if (picked?.provider === p.slug) picked = null
      return wait({ disconnected: true })
    },
    /* A device flow that lands on the next read, so the canvas can walk the
       browser sign-in path through to a connected row. */
    'model.oauth_login': (p) => {
      const attemptId = String(++attemptNumber)
      schedule(3000, () => {
        const row = rows.find((x) => x.slug === p.slug)
        if (row) {
          row.authenticated = true
          completedAttempts[p.slug] = attemptId
        }
      })
      return wait({ verification_uri: 'https://example.com/device', user_code: 'ABCD-1234', expires_in: 900, attempt_id: attemptId })
    },
    'config.set': async (p, next) => {
      if (p.key === 'model' && typeof p.value === 'string') picked = { model: p.value, provider: p.provider ?? '' }
      return next()
    },
    /* The base library's config, minus the default pair until one is picked
       here: a first run has no model until the reader chooses one. */
    'settings.get': async (_p, next) => {
      const r = await next()
      const settings = { ...(r.settings as Record<string, unknown>) }
      const agents = { ...((settings.agents as Record<string, unknown> | undefined) ?? {}) }
      const defaults = { ...((agents.defaults as Record<string, unknown> | undefined) ?? {}) }
      if (picked) {
        defaults.model = picked.model
        defaults.provider = picked.provider
      } else {
        delete defaults.model
        delete defaults.provider
      }
      agents.defaults = defaults
      settings.agents = agents
      return { ...r, settings: settings as typeof r.settings }
    },
    'setup.status': () => wait({ provider_configured: !!picked }, 300),
  }
}
