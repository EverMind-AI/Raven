// @vitest-environment happy-dom
/* The rpc source, against a fake gateway: which method each verb calls, with
   what, and what it says afterwards. */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { fakeGateway, loadPart } from '../../../scripts/module-harness.mjs'

type Source = typeof import('./source')

const seen: Array<[string, unknown]> = []
const toasts: string[] = []
const opened: string[] = []
const railReloads: number[] = []
const permWrites: string[] = []
let stagedPick: string | null = null
/* The conversation the page sits under, which is what tells the picker's own
   provider read apart from the settings page's: one carries it, one does not. */
let sessionId: string | null = null
const chipWrites: string[] = []

async function load(answers: Record<string, unknown> = {}): Promise<Source> {
  seen.length = 0
  toasts.length = 0
  opened.length = 0
  railReloads.length = 0
  permWrites.length = 0
  chipWrites.length = 0
  sessionId = null
  const mod = await loadPart(() => import('./source'), {
    fakes: {
      'src/state/toast': { show: (text: string) => { toasts.push(text) } },
      'src/lib/openUrl': { open: (url: string) => { opened.push(url) } },
      'src/features/rail/source': { loadSessions: async () => { railReloads.push(1) }, SESS_CHANNELS: ['tui', 'cron'] },
      'src/state/banner': { draw: () => {} },
      'src/state/perm': { setFromConfig: (v: string) => { permWrites.push(v) } },
      'src/state/session/staging': { staging: () => ({ model: null, tier: null, perm: stagedPick, effort: null }) },
      'src/lib/session': { current: () => sessionId },
      'src/features/model/source': { showModel: (m: string) => { chipWrites.push(m) } },
      'src/i18n/t': { t: (key: string, vars?: Record<string, unknown>) => (vars ? `${key} ${JSON.stringify(vars)}` : key) },
    },
  }) as Source
  const { absorb } = await import('../../rpc/capabilities')
  absorb(['model.options.selection_only'])
  await fakeGateway(async (method: string, params: unknown) => {
    seen.push([method, params])
    if (method in answers) return answers[method]
    if (method === 'settings.get') return { settings: {}, config_path: '/c.json' }
    if (method === 'model.options') return { model: 'm', provider: 'p', providers: [] }
    if (method === 'ext.list') return { skills: [], plugins: [], tools: [], mcp: [] }
    if (method === 'settings.everos') return { sections: {}, config_path: '', available: false }
    if (method === 'config.get') return { config: {} }
    return {}
  })
  return mod
}

afterEach(() => { vi.restoreAllMocks() })

describe('settings source', () => {
  it('set writes the key, reloads, and speaks the server warning over the fixed saved', async () => {
    const mod = await load({ 'settings.set': { applied: true, previous: null, warning: 'Applies after a restart' } })
    await mod.settingsSource.set('agents.defaults.maxToolIterations', 50)
    expect(seen[0]).toEqual(['settings.set', { key: 'agents.defaults.maxToolIterations', value: 50 }])
    expect(seen.map(([m]) => m)).toContain('settings.get')
    expect(toasts).toEqual(['Applies after a restart'])
  })

  it('keeps the saved config when an older read finishes after a provider write', async () => {
    const mod = await load()
    const saved = { providers: { custom: { apiBase: 'https://new.example/v1' } } }
    let complete!: (value: { settings: typeof saved }) => void
    const stale = new Promise<{ settings: typeof saved }>((resolve) => { complete = resolve })
    const read = vi.fn().mockReturnValueOnce(stale).mockResolvedValue({ settings: saved })
    await fakeGateway(async (method: string) => {
      if (method === 'settings.get') return read()
      if (method === 'model.options') return { providers: [] }
      return {}
    })

    const refresh = mod.loadSettings()
    await mod.settingsSource.setFields('custom', { api_base: saved.providers.custom.apiBase })
    complete({ settings: { providers: { custom: { apiBase: 'https://old.example/v1' } } } })
    await refresh
    expect(mod.settingsSnapshot().raw).toEqual(saved)
  })

  it('a test asks fetch_models to confirm the key; the model sheet does not', async () => {
    const mod = await load({ 'model.fetch_models': { models: [], status: 'ok' } })
    await mod.settingsSource.fetchModels('openrouter', true)
    await mod.settingsSource.fetchModels('openrouter')
    expect(seen).toEqual([
      ['model.fetch_models', { slug: 'openrouter', verify: true }],
      ['model.fetch_models', { slug: 'openrouter' }],
    ])
  })

  it('asks check_key about a key before it is stored, with the fields the form sent', async () => {
    const mod = await load({ 'model.check_key': { ok: false, status: 'invalid_key', http_status: 401, refused: true } })
    const verdict = await mod.settingsSource.checkKey('openrouter', { api_key: 'sk-or-never-issued' })
    expect(verdict.refused).toBe(true)
    expect(seen).toEqual([['model.check_key', { slug: 'openrouter', api_key: 'sk-or-never-issued' }]])
    expect(toasts).toEqual([])
  })

  it('reads one provider\'s saved key back on request, and null when it keeps none', async () => {
    const mod = await load({ 'model.reveal_key': { api_key: 'sk-or-saved' } })
    expect(await mod.settingsSource.revealKey('openrouter')).toBe('sk-or-saved')
    expect(seen).toEqual([['model.reveal_key', { slug: 'openrouter' }]])

    const none = await load({ 'model.reveal_key': { api_key: null } })
    expect(await none.settingsSource.revealKey('openrouter')).toBeNull()
  })

  it('a settings write reloads the config and leaves the provider catalogue alone', async () => {
    /* `model.options` is a live read of every configured vendor -- seconds on
       a home with several -- and no settings key changes what it answers.
       Reloading it per write made a tools switch sit busy for two seconds.
       The provider writes still refresh it: the setFields case below is the
       control. */
    const mod = await load({ 'settings.set': { applied: true, previous: null } })
    await mod.settingsSource.set('tools.disabledTools', ['exec'])
    expect(seen.map(([m]) => m).filter((m) => m !== 'config.get')).toEqual(['settings.set', 'settings.get'])
  })

  it('a plain save says nothing, and a refusal toasts the detail and throws handled', async () => {
    const mod = await load({ 'settings.set': { applied: true, previous: null } })
    await mod.settingsSource.set('language', 'en')
    expect(toasts).toEqual([])
    await fakeGateway(async () => { throw { message: 'nope', data: { detail: 'tools.web.proxy is not editable here' } } })
    await expect(mod.settingsSource.set('tools.web.proxy', 'x')).rejects.toEqual({ handled: true })
    expect(toasts[0]).toContain('tools.web.proxy is not editable here')
  })

  it('the data-sync step can import once an embedding model is set, and not on the extraction model alone', async () => {
    const bare = await load({})
    await bare.settingsSource.load()
    expect(bare.memoryStepDone()).toBe(false)
    const llmOnly = await load({ 'settings.everos': { sections: { llm: { model: 'm', provider: 'p' } }, config_path: '', available: true } })
    await llmOnly.settingsSource.load()
    expect(llmOnly.memoryStepDone()).toBe(false)
    const set = await load({ 'settings.everos': { sections: { embedding: { model: 'e', provider: 'p' } }, config_path: '', available: true } })
    await set.settingsSource.load()
    expect(set.memoryStepDone()).toBe(true)
  })

  it('a memory model pick says nothing unless the server warns', async () => {
    const mod = await load({ 'settings.everosSet': { ok: true } })
    await mod.settingsSource.everosSet('llm', 'm', 'openrouter')
    expect(toasts).toEqual([])
    const warned = await load({ 'settings.everosSet': { ok: true, warning: 'stored vectors will be rebuilt' } })
    await warned.settingsSource.everosSet('embedding', 'e', 'openrouter')
    expect(toasts).toEqual(['stored vectors will be rebuilt'])
  })

  it('a settings load moves the default pair and leaves the conversation chip alone', async () => {
    /* The chip is the open conversation's model, which is not in this reply.
       Painting it from `agents.defaults` here put the default back over a
       conversation that had switched -- on every dialog open and on every
       settings write, each of which reloads -- and the switch read as lost
       until the page was reloaded, though the turns kept running on it. */
    const settings = { agents: { defaults: { model: 'deepseek/pro', provider: 'deepseek' } } }
    const mod = await load({ 'settings.get': { settings, config_path: '/c.json' } })
    await mod.loadSettings()
    expect(mod.settingsSnapshot().model).toBe('deepseek/pro')
    expect(chipWrites).toEqual([])
  })

  it('the Skill Hub state is the server answer, not a reading of the raw file', async () => {
    /* The raw file names no Hub here, yet the loader nests a legacy top-level
       router under skillForge, so the runtime searches it: only the server can
       say so, and the snapshot carries its word. */
    const settings = { skillRouter: { hub: { endpoint: 'https://hub.internal.test' } } }
    const on = await load({
      'settings.get': { settings, config_path: '/c.json', skill_hub_on: true },
    })
    await on.loadSettings()
    expect(on.settingsSnapshot().skillHub).toEqual({ on: true })

    const off = await load({
      'settings.get': {
        settings: { skillForge: { router: { hub: { endpoint: 'https://h.test' } } } },
        config_path: '/c.json',
        skill_hub_on: false,
      },
    })
    await off.loadSettings()
    expect(off.settingsSnapshot().skillHub).toEqual({ on: false })
  })

  it('a gateway that predates the picture status draws no deck warning', async () => {
    /* An absent answer is not a refusal: reading it as one put a red "deck
       generation cannot run" under every search vendor on an older gateway. */
    const older = await load({ 'settings.get': { settings: {}, config_path: '/c.json', skill_hub_on: true } })
    await older.loadSettings()
    expect(older.settingsSnapshot().pictureSearch).toEqual({ vendor: '', ready: true, fallback: false })

    const answer = { vendor: '', ready: false, fallback: false, reason: 'not_ready' }
    const current = await load({
      'settings.get': { settings: {}, config_path: '/c.json', skill_hub_on: true, picture_search: answer },
    })
    await current.loadSettings()
    expect(current.settingsSnapshot().pictureSearch).toEqual(answer)
  })

  it('the fixed window is the server answer, not a reading of the raw file', async () => {
    /* The runtime takes only a positive int, so a JSON float is no pin even
       though the browser reads it as 300000: the server's answer is the only
       one the drawer can draw without claiming a setting the turn ignores. */
    const settings = { agents: { defaults: { contextWindowTokens: 300000 } } }

    const refused = await load({
      'settings.get': { settings, config_path: '/c.json', context_window_tokens: null },
    })
    await refused.loadSettings()
    expect(refused.settingsSnapshot().contextWindowTokens).toBe(null)

    const pinned = await load({
      'settings.get': { settings, config_path: '/c.json', context_window_tokens: 300000 },
    })
    await pinned.loadSettings()
    expect(pinned.settingsSnapshot().contextWindowTokens).toBe(300000)

    /* A gateway that predates the field sends none, which reads as no pin. */
    const older = await load({ 'settings.get': { settings, config_path: '/c.json' } })
    await older.loadSettings()
    expect(older.settingsSnapshot().contextWindowTokens).toBe(null)
  })

  it('a draft that picked a mode keeps it when the chip is re-read', async () => {
    /* With no session the read is default-scoped, so its answer is the
       configured default. Painting that over a staged pick made the chip claim
       a tier the first turn does not run at -- and in the unsafe direction:
       `applyStagedPerm` still writes the pick to the session the next message
       mints. Reachable from every settings write, each of which re-reads. */
    stagedPick = 'full'
    const mod = await load({ 'config.get': { config: { 'permissions.mode': 'smart' } } })
    await mod.loadPermMode(null)
    expect(permWrites).toEqual([])
  })

  it('a draft with no pick of its own, and a conversation, both follow the read', async () => {
    /* The control for the guard above: it must not swallow the refresh that
       shows a draft the default it will actually start on, nor a
       conversation's own mode, which is what the session-scoped read answers. */
    stagedPick = null
    const draft = await load({ 'config.get': { config: { 'permissions.mode': 'smart' } } })
    await draft.loadPermMode(null)
    expect(permWrites).toEqual(['smart'])

    stagedPick = 'full'
    const open = await load({ 'config.get': { config: { 'permissions.mode': 'ask' } } })
    await open.loadPermMode('tui:1')
    expect(permWrites).toEqual(['ask'])
  })

  it('usage asks for the two dates, inclusive', async () => {
    const mod = await load({ 'settings.usage': { days: 2 } })
    await mod.settingsSource.usage({ from: '2026-09-01', to: '2026-09-02' })
    expect(seen).toEqual([['settings.usage', { from: '2026-09-01', to: '2026-09-02' }]])
  })

  it('restore un-archives and then reloads the rail, which is what puts the row back', async () => {
    const mod = await load({ 'session.archive': { archived: false, session_key: 'tui:1', pending: false } })
    await mod.settingsSource.restore('tui:1')
    expect(seen).toEqual([['session.archive', { session_id: 'tui:1', archived: false }]])
    expect(railReloads).toEqual([1])
  })

  it('archived lists the archived sessions of every channel the rail shows', async () => {
    /* Fewer channels here than the rail lists means a row the rail archived is
       invisible on this page and unreachable on that one: a scheduled run
       could be archived and then neither restored nor deleted. */
    const mod = await load({ 'session.list': { sessions: [{ id: 'a' }] } })
    expect(await mod.settingsSource.archived()).toEqual([{ id: 'a' }])
    expect(seen).toEqual([['session.list', { archived: true, channels: ['tui', 'cron'] }]])
  })

  it('oauthLogin opens the verification page on this browser and returns the code', async () => {
    const mod = await load({ 'model.oauth_login': { verification_uri: 'https://v.example/device', user_code: 'ABCD-1234', expires_in: 900 } })
    const r = await mod.settingsSource.oauthLogin('minimax_global')
    expect(r.user_code).toBe('ABCD-1234')
    expect(opened).toEqual(['https://v.example/device'])
    expect(seen[0]).toEqual(['model.oauth_login', { slug: 'minimax_global' }])
  })

  it('authServer opens the consent page the gateway hands back, then reloads the inventory', async () => {
    const mod = await load({ 'plug.auth': { name: 'asana', mcp: { name: 'asana', auth_url: 'https://asana.example/consent' } } })
    await mod.settingsSource.authServer('asana')
    expect(opened).toEqual(['https://asana.example/consent'])
    expect(seen.map(([m]) => m)).toEqual(['plug.auth', 'ext.list', 'settings.get'])
  })

  it('setFields sends the patch as given, and addModels sends the whole batch', async () => {
    const mod = await load({ 'model.set_fields': { previous: {} }, 'model.add_models': { provider: {} } })
    await mod.settingsSource.setFields('openrouter', { extra_headers: { 'X-Title': 'raven' } })
    await mod.settingsSource.addModels('openrouter', ['a', 'b'])
    expect(seen.filter(([m]) => m.startsWith('model.') || m === 'settings.get')).toEqual([
      ['model.set_fields', { slug: 'openrouter', fields: { extra_headers: { 'X-Title': 'raven' } } }],
      ['settings.get', {}],
      ['model.options', { include_providers: false }],
      ['model.options', {}],
      ['model.options', {}],
      ['model.add_models', { slug: 'openrouter', models: ['a', 'b'] }],
      ['settings.get', {}],
      ['model.options', { include_providers: false }],
      ['model.options', {}],
      ['model.options', {}],
    ])
  })

  it('a provider write reloads the picker list too, not only the page that ordered it', async () => {
    /* Two provider lists, one per scope: this page reads the default-scoped
       rows and the picker reads the session-scoped ones, and only the first was
       reloaded here. So a model added on this page reached the list this page
       draws and no further -- not the composer's picker, and not the role slots
       on this very page, until a reload or a switch of conversation. */
    const mod = await load({ 'model.add_models': { provider: {} } })
    sessionId = 's1'
    await mod.settingsSource.addModels('deepseek', ['deepseek/deepseek-v9-pro'])

    const scopes = seen.filter(([m]) => m === 'model.options').map(([, params]) => params)
    expect(scopes).toHaveLength(3)
    expect(scopes).toContainEqual({})
    expect(scopes).toContainEqual({ session_id: 's1' })
    expect(scopes).toContainEqual({ session_id: 's1', include_providers: false })
  })

  it('inspectSkill and openSkillFile speak skills.manage with the action and the file', async () => {
    const mod = await load({ 'skills.manage': { info: { name: 'x', body: '# x' }, opened: true } })
    const d = await mod.settingsSource.inspectSkill('x')
    expect(d.body).toBe('# x')
    await mod.settingsSource.openSkillFile('x', 'notes.md')
    expect(seen).toEqual([
      ['skills.manage', { action: 'inspect', query: 'x' }],
      ['skills.manage', { action: 'open', query: 'x', file: 'notes.md' }],
    ])
  })

  it('projectSkills maps the gateway rows, keeps hub ownership, and an absent blocked reads as not blocked', async () => {
    /* `blocked` is the server's own casefold match, so the page copies it
       rather than deriving one. A row the gateway answers without the field is
       a row nobody blocked -- `undefined === true` is what keeps it drawn on
       instead of off. `hub`/`hub_id` are the server's too: the shelf matches a
       project copy against them, so dropping them hides the copy as installed. */
    const mod = await load({
      'skills.manage': {
        project_dir: '/work/raven',
        project_skills_enabled: false,
        project_skills: [
          { name: 'lint', description: 'Lint it', source: 'project', path: '/work/raven/.agents/skills/lint/SKILL.md', blocked: true },
          { name: 'notes', description: 'Notes', path: '/work/raven/.agents/skills/notes/SKILL.md' },
          {
            name: 'sql-style',
            description: 'Hub copy',
            path: '/work/raven/.agents/skills/sql-style/SKILL.md',
            hub: true,
            hub_id: 'sh-sql-style',
          },
        ],
      },
    })

    const info = await mod.settingsSource.projectSkills!('/work/elsewhere')

    expect(seen).toContainEqual(['skills.manage', { action: 'project_list', project_dir: '/work/elsewhere' }])
    expect(info.projectDir).toBe('/work/raven')
    expect(info.enabled).toBe(false)
    expect(info.skills.map((row) => [row.name, row.blocked])).toEqual([['lint', true], ['notes', false], ['sql-style', false]])
    expect(info.skills[1]).toMatchObject({ source: 'project', always: false, hub: false, hub_id: '' })
    expect(info.skills[2]).toMatchObject({ source: 'project', always: false, hub: true, hub_id: 'sh-sql-style' })
  })

  it('the plugin verbs name the server and reload the inventory afterwards', async () => {
    const mod = await load()
    await mod.settingsSource.toggleServer('github', false)
    await mod.settingsSource.retryServer('github')
    await mod.settingsSource.revokeServer('asana')
    await mod.settingsSource.configureServer('github', { token: '' })
    expect(seen.filter(([m]) => m.startsWith('plug.'))).toEqual([
      ['plug.toggle', { name: 'github', enabled: false }],
      ['plug.retry', { name: 'github' }],
      ['plug.revoke', { name: 'asana' }],
      ['plug.configure', { name: 'github', form: { token: '' } }],
    ])
    expect(seen.filter(([m]) => m === 'ext.list')).toHaveLength(4)
  })

  it('a blocklist write re-reads ext.list so the row it changed is redrawn', async () => {
    /* The skills page draws each row's switch from `ext.list`; the write
       itself only reloads the file, so without this read the switch lands on
       the value it had and reads as a refused write. Both spellings, because a
       hand-written config may carry the legacy one. */
    const mod = await load()
    await mod.settingsSource.set('skillForge.blocklist', ['git-flow'])
    expect(seen.filter(([m]) => m === 'ext.list')).toHaveLength(1)
    await mod.settingsSource.set('skill_forge.blocklist', [])
    expect(seen.filter(([m]) => m === 'ext.list')).toHaveLength(2)
    await mod.settingsSource.set('cron.defaultTimezone', 'UTC')
    expect(seen.filter(([m]) => m === 'ext.list')).toHaveLength(2)
  })

  it('a skill switch names the row to the gateway and re-reads the rows afterwards', async () => {
    /* The gateway's writer is where the blocklist's trim and casefold live, so
       the page sends the name as the row spells it (`Straße`) and does not
       compute the match itself: JS `toLowerCase` would answer `straße` for a
       stored `STRASSE` that Python's casefold treats as a match. */
    const mod = await load({ 'skills.manage': { name: 'Straße', blocked: false, blocklist: [] } })
    await mod.settingsSource.blockSkill('Straße', false)
    expect(seen).toContainEqual(['skills.manage', { action: 'unblock', query: 'Straße' }])
    expect(seen.filter(([m]) => m === 'ext.list')).toHaveLength(1)
    expect(toasts).toEqual([])
  })

  it('a blocklist write whose refresh failed says the save stands, not that it failed', async () => {
    /* The write landed before the read that failed. Reporting the read as the
       save sends the reader to retry a write that already happened. Covers both
       the switch's own verb and the generic `set` path. */
    const mod = await load({ 'skills.manage': { name: 'x', blocked: true, blocklist: ['x'] } })
    await fakeGateway(async (method: string) => {
      if (method === 'ext.list') throw new Error('socket closed')
      if (method === 'settings.get') return { settings: {}, config_path: '/c.json' }
      return {}
    })
    await expect(mod.settingsSource.blockSkill('x', true)).resolves.toBeTruthy()
    expect(toasts).toHaveLength(1)
    expect(toasts[0]).toContain('gui.settings.skills.saved_no_refresh')
    expect(toasts[0]).not.toContain('gui.plug.op_failed')

    toasts.length = 0
    await expect(mod.settingsSource.set('skillForge.blocklist', ['x'])).resolves.toBeTruthy()
    expect(toasts).toHaveLength(1)
    expect(toasts[0]).toContain('gui.settings.skills.saved_no_refresh')
    expect(toasts[0]).not.toContain('gui.plug.op_failed')
  })

  it('the snapshot carries the wire rows the inventory read, untouched', async () => {
    const mod = await load({ 'ext.list': {
      skills: [{ name: 's', description: 'd', source: 'builtin', always: true, hub: false, hub_id: '', blocked: false }],
      plugins: [], tools: [],
      mcp: [{ name: 'm', transport: 'http', state: 'connected', connected: true, tool_count: 1, enabled: true, auth: 'oauth', credentialed: false }],
    } })
    const snap = await mod.settingsSource.load()
    expect(snap.skills[0]!.always).toBe(true)
    expect(snap.mcp[0]!.auth).toBe('oauth')
    expect(snap.configPath).toBe('/c.json')
  })
})

describe('the cloud memory card', () => {
  it('loads settings.everosCloud beside settings.everos and probes again after its key is saved', async () => {
    const cloud = {
      available: true, selected: true, api_key_set: false, key_source: null, base_url: 'http://fake', status: 'missing', hint: 'no API key',
    }
    const mod = await load({ 'settings.everosCloud': cloud, 'settings.set': { applied: true, previous: null } })
    const first = await mod.settingsSource.load()
    /* The probe is not awaited by load (a slow service must not hold the page): the
       snapshot load hands back does not carry it yet; everosCloud() resolves when it lands. */
    expect(first.everosCloud ?? null).toBe(null)
    expect(await mod.settingsSource.everosCloud()).toEqual(cloud)
    expect(seen.filter(([m]) => m === 'settings.everosCloud').length).toBe(1)

    await mod.settingsSource.set('plugins.config.everos-cloud-memory.api_key', 'ecm-key-rot8')
    expect(seen.filter(([m]) => m === 'settings.everosCloud').length).toBe(2)

    await mod.settingsSource.set('cron.defaultTimezone', 'UTC')
    expect(seen.filter(([m]) => m === 'settings.everosCloud').length).toBe(2)
  })
})
