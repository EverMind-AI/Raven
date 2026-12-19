/* -- settings: the rpc source -----------------------------------------
   The settings island (ui-web/src/features/settings/) owns the dialog's
   drawing; this module speaks the gateway for it -- settings.*, the provider
   writes the model page makes, the archive's session calls, the skill and MCP
   calls of their two pages -- and holds what one read fills: the raw config,
   where it is on disk, and the EverOS sections. The model half is beside it in
   features/model/source.ts, which this one asks for the provider list and the
   default pair.

   The permission chip's refresh is here too: it mirrors what the gate reads
   for the visible conversation, which is a settings question rather than the
   chip's own. */

import { code as LANG, t } from '../../i18n/t'
import { open as openUrl } from '../../lib/openUrl'
import { current as sessionCurrent } from '../../lib/session'
import { gateway } from '../../rpc/gateway'
import { draw as drawBanner } from '../../state/banner'
import { setFromConfig as setPermMode } from '../../state/perm'
import { generation } from '../../state/session/generation'
import { staging } from '../../state/session/staging'
import { show as toast } from '../../state/toast'
import { extMcpRows, extSkillRows, extTools, loadExt } from '../installed/source'
import {
  defaultModel,
  defaultProvider,
  loadDefaultProviders,
  loadProviders,
  persistModel,
  defaultProviders,
  setDefaultPair,
} from '../model/source'
import { loadSessions, SESS_CHANNELS } from '../rail/source'

import type { ParamsOf, ResultOf } from '../../rpc/generated'
import type { BannerSource } from '../../state/banner'
import type { AuthField, ProviderOp, SettingsSnapshot, SettingsSource, SkillDetail } from './types'

/* The config settings.get returned, as the file writes it: a top-level block
   may sit in either spelling (`skillForge` or `skill_forge`), and `dig` below
   resolves both. One level per dot. Handed to the island inside its snapshot,
   which is the only reader. */
let RAW: Record<string, unknown> = {}
let settingsRequest = 0
let appliedSettingsRequest = 0

let configPathLive = '~/.raven/config.json'
let skillHub = { on: false }
let projectSkillsOn = true
/* The deck engine's picture search as the runtime would resolve it, answered by
   settings.get rather than inferred from the raw config: the vendor's env var
   and the deck lane's own .env are effective credentials the file cannot show. */
let pictureSearch: ResultOf<'settings.get'>['picture_search'] = { vendor: '', ready: false, fallback: false }
/* The fixed window as the runtime reads it, answered by settings.get rather
   than parsed out of the raw config: the browser's JSON parser cannot tell a
   float, which the runtime refuses, from the int it accepts. */
let contextWindowTokens: number | null = null
let everosLive: ResultOf<'settings.everos'> | null = null
let everosCloudLive: ResultOf<'settings.everosCloud'> | null = null
let cloudProbe: Promise<ResultOf<'settings.everosCloud'> | null> = Promise.resolve(null)

/* The three members that need page chrome no island owns: the version the foot
   learned from `system.version`, the check that drives the update notice and
   the upgrade prompt, and the language pick. Installed by
   features/settings/wire.ts, which owns the settings transport. */
interface SettingsChrome {
  version(): string | null
  /* The newer version when there is one, so the About row can offer the
     upgrade the way the design asked -- a check that silently starts an
     upgrade is a second action the reader did not ask for. */
  checkUpdate(btn: HTMLButtonElement): Promise<void>
  newerVersion(): string | null
  upgrade(): void
  setLang(v: string): void
}

let chrome: SettingsChrome = {
  version: () => null,
  checkUpdate: async () => {},
  newerVersion: () => null,
  upgrade: () => {},
  setLang: () => {},
}

export function setSettingsChrome(next: SettingsChrome): void {
  chrome = next
}

/* The permission mode a draft is staged to start on, or null. */
export function stagedPerm(): string | null {
  return staging().perm ?? null
}

async function loadEveros(): Promise<void> {
  try {
    everosLive = await gateway().call('settings.everos', {})
  } catch {
    everosLive = null
  }
}

/* The cloud card's probe. Asked beside the roles, and again after its own key
   is saved -- the answer is a health check of what is on disk now. */
async function loadEverosCloud(): Promise<ResultOf<'settings.everosCloud'> | null> {
  try {
    everosCloudLive = await gateway().call('settings.everosCloud', {})
  } catch {
    everosCloudLive = null
  }
  return everosCloudLive
}

/* Read the permission mode the gate applies to the visible conversation --
   the session's own when it has one, the default otherwise -- and paint the
   chip from it. */
export async function loadPermMode(sid?: string | null, gen?: number): Promise<void> {
  const ticket = gen !== undefined ? gen : generation()
  let r: ResultOf<'config.get'>
  try {
    r = await gateway().call('config.get', { keys: ['permissions.mode'], ...(sid ? { session_id: sid } : {}) })
  } catch {
    return
  }
  if (ticket !== generation()) return
  /* A draft that has picked a mode keeps it. With no session there is nothing
     to scope the read to, so the answer is the configured default -- and
     painting that over a staged pick left the chip claiming a tier the first
     turn does not run at, in the direction that matters: pick full access,
     open the settings dialog (or make any settings write, each of which
     reloads this), and the chip says smart while `applyStagedPerm` writes full
     to the session the next message mints. The model chip guards the same case
     the same way. */
  if (!sid && stagedPerm()) return
  setPermMode(String(((r && r.config) || {})['permissions.mode'] || 'ask'))
}

export const pushPermMode = (): Promise<void> => loadPermMode(sessionCurrent())

/* The version check the About card's button runs; `check: true` asks now, not
   the daily cache. */
export const checkVersion = (): Promise<ResultOf<'system.version'>> =>
  gateway().call('system.version', { check: true })

/* The pick's write-back for a conversation. `applied` false is a refused
   write, which the caller reports. */
export const savePermMode = (mode: string, sid: string): Promise<boolean> =>
  gateway().call('config.set', { key: 'permissions.mode', value: mode, scope: 'session', session_id: sid })
    .then((r) => !!r.applied)

export async function loadSettings(): Promise<void> {
  const request = ++settingsRequest
  const r = await gateway().call('settings.get', {})
  if (request < appliedSettingsRequest) return
  appliedSettingsRequest = request
  RAW = (r.settings || {}) as Record<string, unknown>
  configPathLive = r.config_path || configPathLive
  skillHub = { on: r.skill_hub_on === true }
  projectSkillsOn = r.project_skills_on !== false
  /* A gateway that predates the field sends none, and an absent answer must
     not read as "deck generation cannot run". */
  pictureSearch = r.picture_search ? { ...r.picture_search } : { vendor: '', ready: true, fallback: false }
  const pin = r.context_window_tokens
  contextWindowTokens = typeof pin === 'number' && pin > 0 ? pin : null
  drawBanner()
  const agents = RAW.agents as { defaults?: { model?: string; provider?: string } } | undefined
  const defaults = (agents && agents.defaults) || {}
  // The configured default, kept apart from the visible session's model: the
  // settings default-model control shows and edits THIS pair (model AND
  // provider), while the composer chip shows whatever the open conversation
  // runs. Sharing one value made the settings control display the session's
  // model -- and badge the session's provider -- as the default.
  //
  // Which is why this load stops here. It used to paint the chip from the same
  // defaults, so opening the dialog -- or any settings write, each of which
  // reloads -- put the default back over a conversation that had switched, and
  // the switch read as lost until a reload. The chip belongs to
  // `loadProviders`, which asks `model.options` for the visible conversation
  // and is run by every path that changes which one that is.
  setDefaultPair(defaults.model || '', defaults.provider || '')
}

/* The settings plus the provider catalogue behind `model.options`. Deliberately
   not one function with the above: that catalogue is a live read of every
   configured vendor -- seconds on a home with several of them -- and no
   settings key changes what it answers. Paying it on every write is what made
   a tools switch sit busy for two seconds while the model list was fetched. */
export async function loadSettingsWithProviders(): Promise<void> {
  await loadSettings()
  try { await loadDefaultProviders() } catch { /* model options unavailable: keep the rows already shown */ }
}

export const settingsSnapshot = (): SettingsSnapshot => ({
  raw: RAW, configPath: configPathLive, skillHub, projectSkillsOn, pictureSearch, contextWindowTokens, everos: everosLive, everosCloud: everosCloudLive,
  // Both default-scoped on purpose: the settings page describes what new
  // conversations start on, so pairing the default model with the visible
  // session's provider badged the wrong row whenever the two scopes differ.
  providers: defaultProviders(), curProvider: defaultProvider(), model: defaultModel(),
  tools: extTools(), skills: extSkillRows(), mcp: extMcpRows(),
}) as SettingsSnapshot

/* The hub serves its text fields as i18n objects; which language wins is
   decided here, once, so the page only ever sees a plain string. */
const hubText = (v: unknown): string =>
  (v && typeof v === 'object'
    ? (v as Record<string, string>)[LANG] || (v as Record<string, string>).en || ''
    : String(v || ''))

/* `plughub.detail` declares its entry as a free JSON object, so the shape read
   out of it is this page's own. Only the MCP contribution's credential fields
   are read, which is all the MCP page asks for. */
interface AuthContribution {
  kind: string
  auth?: { fields?: AuthField[] }
  /* An http or sse server carries a url; a stdio one carries the command. */
  connection?: { url?: string; command?: string; args?: string[] }
  tools_preview?: string[]
}

const settingsErr = (e: unknown): string => {
  const err = e as { data?: { detail?: string }; message?: string }
  return (err && err.data && err.data.detail) || (err && err.message) || String(e)
}

/* Every write goes through here: the failure is toasted where the wording
   lives, and the thrown handled tag tells the island to only redraw. */
async function run<T>(work: Promise<T>): Promise<T> {
  try {
    return await work
  } catch (e) {
    toast(t('gui.plug.op_failed', { err: settingsErr(e) }))
    throw { handled: true }
  }
}

/* The reload that follows a write, chosen by what the write changed. A
   provider write reloads the config too: the display names and the Azure
   fields are read from the provider's own section, not from model.options. */
const afterExt = async (): Promise<SettingsSnapshot> => { await loadExt(); return settingsSnapshot() }
/* A blocklist write already landed. The reads after it can still fail, and
   reporting that as a failed save sends the reader to retry a write that
   happened; the lighter message says the save stands and only the list is
   stale. Both reads run: a failed config read must not also lose the rows. */
const afterSkillWrite = async (): Promise<SettingsSnapshot> => {
  const [settings, ext] = await Promise.allSettled([loadSettings(), loadExt()])
  const failure = settings.status === 'rejected' ? settings.reason
    : ext.status === 'rejected' ? ext.reason : null
  if (failure) toast(t('gui.settings.skills.saved_no_refresh', { detail: settingsErr(failure) }))
  /* Every settings load is followed by this push, which is how the chip keeps
     mirroring the gate; the gate `permission-chip` counts the pair. */
  void pushPermMode()
  return settingsSnapshot()
}
/* Both scopes, because a provider write changes what both of them answer. The
   settings page reads the default-scoped rows and the picker reads the
   session-scoped ones (features/model/source.ts), and only the first was
   reloaded here -- so a model added on this page reached the list the page
   itself draws and no further. The picker kept whatever it had loaded when the
   conversation was opened, which is why an id added in settings did not appear
   in the composer's picker, nor in the role slots on this very page, until a
   reload or a switch of conversation.
   In parallel, not in sequence: each is a live read of every configured vendor.
   The session-scoped one is allowed to fail on its own, like the other. */
const afterProviders = async (): Promise<SettingsSnapshot> => {
  await Promise.all([
    loadSettingsWithProviders(),
    loadProviders().catch(() => { /* the picker keeps the list it has */ }),
  ])
  void pushPermMode()
  return settingsSnapshot()
}

/* The banner's draw is the shell's; what it draws for is this page's business.
   No websearch notice in live mode: a config gap belongs in the settings page,
   not as a strip above every conversation. A memory fault is not a config gap:
   it means the backend has stopped storing and has been handing back
   normal-looking replies the whole time, and live mode is the only mode where
   it can happen at all. Refusing one notice is a decision about that notice. */
export const bannerSource: BannerSource = {
  websearchNeeds: () => false,
}

export const settingsSource: SettingsSource = {
  load: async () => {
    /* The tool, skill and MCP inventory is part of settings. Loading it here
       keeps every opener on the island's one refresh path. */
    try { await loadExt() } catch (e) { toast(t('gui.op.load_failed', { detail: settingsErr(e) })) }
    await loadSettingsWithProviders()
    void pushPermMode()
    await loadEveros()
    /* Not awaited: the probe can take up to five seconds against a slow or absent
       service; the card draws its checking state until the store patches the
       answer in through `everosCloud()`. */
    cloudProbe = loadEverosCloud()
    return settingsSnapshot()
  },
  everosCloud: () => cloudProbe,
  set: (key, value) => run((async () => {
    const r = await gateway().call('settings.set', { key, value: value as ParamsOf<'settings.set'>['value'] })
    await loadSettings()
    /* A blocklist write made through this generic writer still changes what
       `ext.list` answers, and the skills page draws each row's switch from
       that answer. The skills page's own switch uses `blockSkill`; this keeps
       any other caller of `set` from leaving the rows stale. Both spellings: a
       caller writes one, a hand-written config may carry the other. */
    if (key === 'skillForge.blocklist' || key === 'skill_forge.blocklist') {
      /* The write above succeeded; a refresh that fails is not the save's
         failure. */
      try {
        await loadExt()
      } catch (e) {
        toast(t('gui.settings.skills.saved_no_refresh', { detail: settingsErr(e) }))
      }
    }
    if (key.startsWith('plugins.config.everos-cloud-memory.')) { cloudProbe = loadEverosCloud(); await cloudProbe }
    void pushPermMode()
    /* Only when the server says a save costs something -- a reload-only key,
       a swapped embedding model that invalidates every stored vector. A plain
       save says nothing: the control already shows the new value. */
    if (r.warning) toast(r.warning)
    return settingsSnapshot()
  })()),
  /* A null model means "clear the role" (optional roles only). */
  everosSet: (section, model, provider, protocol) => run((async () => {
    const p: ParamsOf<'settings.everosSet'> = model
      ? { section, model, provider, ...(protocol ? { protocol } : {}) }
      : { section, clear: true }
    const r = await gateway().call('settings.everosSet', p)
    await loadEveros()
    if (r.warning) toast(r.warning)
    return settingsSnapshot()
  })()),
  usage: (range) => gateway().call('settings.usage', { from: range.from, to: range.to }),
  /* The four writes spelled out rather than built as `'model.' + op`: a
     composed name is a string nothing can check. */
  provider: (op: ProviderOp, params) => run((async () => {
    if (op === 'save_key') await gateway().call('model.save_key', params as unknown as ParamsOf<'model.save_key'>)
    else if (op === 'add_model') await gateway().call('model.add_model', params as unknown as ParamsOf<'model.add_model'>)
    else if (op === 'remove_model') await gateway().call('model.remove_model', params as unknown as ParamsOf<'model.remove_model'>)
    else if (op === 'disconnect') await gateway().call('model.disconnect', params as unknown as ParamsOf<'model.disconnect'>)
    else throw new Error(`no provider op ${String(op)}`)
    return afterProviders()
  })()),
  /* A read, so no reload after it here: the fetched list is the sheet's own
     state. What it taught the server's cache reaches the offer through
     `reloadProviders`, which the store runs once the read succeeds. */
  fetchModels: (slug, verify) => gateway().call('model.fetch_models', verify ? { slug, verify: true } : { slug }),
  /* A read as well: the verdict is the form's to act on, and a key the vendor
     refused is refused where the wording lives, not toasted. */
  checkKey: (slug, params) => gateway().call('model.check_key', { slug, ...params }),
  revealKey: (slug) => run(gateway().call('model.reveal_key', { slug }).then((r) => r.api_key ?? null)),
  reloadProviders: afterProviders,
  addModels: (slug, models) => run(gateway().call('model.add_models', { slug, models }).then(afterProviders)),
  setFields: (slug, fields) => run(
    gateway().call('model.set_fields', { slug, fields: fields as ParamsOf<'model.set_fields'>['fields'] })
      .then(afterProviders),
  ),
  /* The browser tab is opened here, on the page: the code shown beside it is
     the same one the vendor's page asks for. */
  oauthLogin: (slug) => run(gateway().call('model.oauth_login', { slug }).then((r) => {
    openUrl(r.verification_uri)
    return r
  })),
  pickModel: (model, provider) => run(persistModel(model, provider, 'default').then((r) => r === 'needs_restart')),
  model: () => defaultModel(),
  defaultProvider: () => defaultProvider(),
  /* The same channels the rail lists, because this page is where a row the
     rail archived has to show up: asking for fewer left an archived scheduled
     run invisible here and unreachable there. */
  archived: () => gateway().call('session.list', { archived: true, channels: SESS_CHANNELS })
    .then((r) => r.sessions || []),
  /* The rail lists by its own read, so it is that read that puts the row back. */
  restore: (id) => run(gateway().call('session.archive', { session_id: id, archived: false })
    .then(() => loadSessions())),
  removeSession: (id) => run(gateway().call('session.delete', { session_id: id }).then(() => undefined)),
  inspectSkill: (name, projectDir) => run(
    gateway().call('skills.manage', projectDir
      ? { action: 'inspect', query: name, project_dir: projectDir }
      : { action: 'inspect', query: name })
      .then((r) => (r.info || {}) as SkillDetail),
  ),
  openSkillFile: (name, file, projectDir) => run(
    gateway().call('skills.manage', projectDir
      ? { action: 'open', query: name, file, project_dir: projectDir }
      : { action: 'open', query: name, file })
      .then(() => undefined),
  ),
  projectSkills: (projectDir) => gateway().call('skills.manage', { action: 'project_list', project_dir: projectDir })
    .then((r) => ({
      projectDir: r.project_dir || projectDir,
      enabled: r.project_skills_enabled !== false,
      skills: (r.project_skills || []).map((item) => ({
        name: String(item.name || ''),
        description: String(item.description || ''),
        source: 'project',
        path: String(item.path || ''),
        always: false,
        hub: false,
        hub_id: '',
        blocked: item.blocked === true,
      })),
    })),
  revealPlace: (place) => run(gateway().call('fs.reveal', { place }).then(() => undefined)),
  uninstallSkill: (name) => run(gateway().call('skillhub.remove', { name }).then(afterExt)),
  /* The name goes over as the registry spells it; the gateway's writer trims
     and casefolds, so the page holds no second opinion about what matches. */
  blockSkill: (name, blocked) => run((async () => {
    await gateway().call('skills.manage', { action: blocked ? 'block' : 'unblock', query: name })
    return afterSkillWrite()
  })()),
  serverDetail: (name) => gateway().call('plughub.detail', { id: name })
    .then((r) => {
      const entry = r.item as unknown as { contributes?: AuthContribution[] }
      const mcp = (entry.contributes || []).find((c) => c.kind === 'mcp')
      const conn = (mcp && mcp.connection) || {}
      const command = conn.command ? [conn.command, ...(conn.args || [])].join(' ') : undefined
      return {
        known: true,
        fields: ((mcp && mcp.auth && mcp.auth.fields) || []).map((f) => ({ ...f, label: hubText(f.label) })),
        address: conn.url || command,
        tools: (mcp && mcp.tools_preview) || [],
      }
    })
    /* A server the catalogue does not carry is ordinary -- anything added by
       hand is one -- so this is a miss, not a failure. It is reported as a
       miss rather than as an empty entry because the panel must not read it
       as "takes no credential". */
    .catch(() => ({ known: false, fields: [], tools: [] })),
  toggleServer: (name, on) => run(gateway().call('plug.toggle', { name, enabled: on }).then(afterExt)),
  retryServer: (name) => run(gateway().call('plug.retry', { name }).then(afterExt)),
  revokeServer: (name) => run(gateway().call('plug.revoke', { name }).then(afterExt)),
  configureServer: (name, form) => run(gateway().call('plug.configure', { name, form }).then(afterExt)),
  authServer: (name) => run(gateway().call('plug.auth', { name }).then((r) => {
    const url = r.mcp && r.mcp.auth_url
    if (url) openUrl(url)
    return afterExt()
  })),
  agentPlugins: () => gateway().call('agent_plugins.list', {}),
  setPackageMcp: (name, on) => run(gateway().call('agent_plugins.set_mcp', { name, enabled: on })
    .then(() => gateway().call('agent_plugins.list', {}))),
  version: () => chrome.version(),
  checkUpdate: (btn) => chrome.checkUpdate(btn),
  newerVersion: () => chrome.newerVersion(),
  upgrade: () => chrome.upgrade(),
  /* Not awaited: the pick repaints synchronously and the persist speaks for
     itself if it fails. */
  setLang: (v) => chrome.setLang(v),
}

/* -- the web tools' vendor tables ---------------------------------------
   The vendors the two web tools can run on, in the schema's order, with the
   default each falls back to. tests/test_agent_tools_web_providers.py parses
   this table from here and holds it to the schema literals. Exported so the
   Tools page and the onboarding wizard's webStepDone read the one copy. */
interface WebVendorPick {
  path: string
  vendors: string[]
  fallback: string
}
export const WEB_VENDOR: Record<string, WebVendorPick> = {
  web_search: {
    path: 'tools.web.search.provider',
    vendors: [
      'serper', 'anysearch', 'serpapi', 'tavily', 'exa', 'brave', 'firecrawl', 'serply', 'keenable', 'deepseek',
      'sofya', 'plusvibe',
    ],
    fallback: 'serper',
  },
  web_fetch: {
    path: 'tools.web.fetch.provider',
    vendors: ['jina', 'anysearch', 'tavily', 'exa', 'firecrawl', 'keenable', 'deepseek', 'sofya'],
    fallback: 'jina',
  },
}
export const WEB_VENDOR_LABEL: Record<string, string> = {
  serper: 'Serper',
  anysearch: 'AnySearch',
  serpapi: 'SerpApi',
  jina: 'Jina Reader',
  tavily: 'Tavily',
  exa: 'Exa',
  brave: 'Brave Search',
  firecrawl: 'Firecrawl',
  serply: 'Serply',
  keenable: 'Keenable',
  deepseek: 'DeepSeek',
  sofya: 'Sofya',
  plusvibe: 'PlusVibe',
}
/* Where each vendor hands out keys. */
export const WEB_VENDOR_URL: Record<string, string> = {
  serper: 'https://serper.dev', anysearch: 'https://anysearch.com', serpapi: 'https://serpapi.com',
  jina: 'https://jina.ai/reader', tavily: 'https://tavily.com', exa: 'https://exa.ai',
  brave: 'https://brave.com/search/api', firecrawl: 'https://firecrawl.dev', serply: 'https://serply.io',
  keenable: 'https://keenable.ai',
  deepseek: 'https://platform.deepseek.com/api_keys',
  sofya: 'https://sofya.co/dashboard',
  plusvibe: 'https://plusvibeapi.ru/docs/api-reference',
}
/* Jina and Keenable read without a key; every other reader needs one. */
export const FETCH_KEYLESS = new Set(['jina', 'keenable'])
/* The search vendors whose pictures a deck can place (the server's
   PPT_IMAGE_SEARCH_VENDORS): with one of these selected and no picture tool,
   what is missing is a key, not a vendor that fits. */
export const PPT_IMAGE_VENDORS = ['serper', 'serpapi', 'brave', 'firecrawl', 'serply']
/* Keenable searches without a key; every other search vendor needs one. */
export const SEARCH_KEYLESS = new Set(['keenable'])

/* The snake twin pydantic's alias generator accepts for a camelCase name. */
const toSnake = (name: string): string => name.replace(/[A-Z]/g, (c) => `_${c.toLowerCase()}`)

/* Reads a dotted path. The first segment resolves both top-level spellings the
   loader accepts: a config file may carry `skillForge` or `skill_forge`, the
   loader drops a null block and reads the first non-null spelling, and the
   writer keeps the one already there -- so a read takes the camel spelling
   unless it is null, then the snake one. Below the top level the path matches
   the key exactly. */
export const dig = (raw: Record<string, unknown>, path: string): unknown => {
  const [head, ...rest] = path.split('.')
  let node: unknown = raw[head!] ?? raw[toSnake(head!)]
  for (const key of rest) node = node && typeof node === 'object' ? (node as Record<string, unknown>)[key] : undefined
  return node
}
export const str = (raw: Record<string, unknown>, path: string): string => {
  const v = dig(raw, path)
  return typeof v === 'string' ? v : ''
}

/* The vendor a web tool runs on, from the config or the default. */
export const webVendor = (tool: string, raw: Record<string, unknown>): string => {
  const pick = WEB_VENDOR[tool]!
  return str(raw, pick.path) || pick.fallback
}
/* The slot the tools read a vendor's key from, and the pre-vendor leaf a key
   may still sit in: the tools read that too, so the row counts it as set and
   a clear retires both. */
export const vendorKey = (vendor: string): string => `tools.web.providers.${vendor}.apiKey`
export const legacyKey = (tool: string, vendor: string): string | null =>
  (tool === 'web_search' && vendor === 'serper') ? 'tools.web.search.apiKey'
    : (tool === 'web_fetch' && vendor === 'jina') ? 'tools.web.jinaApiKey' : null
export const keySet = (tool: string, vendor: string, raw: Record<string, unknown>): boolean => {
  const legacy = legacyKey(tool, vendor)
  return !!str(raw, vendorKey(vendor)) || (!!legacy && !!str(raw, legacy))
}

/* Web vendors whose API runs on the same account as an LLM provider: an empty
   vendor slot borrows the provider's apiKey. Mirrors WEB_VENDOR_BORROWED_KEYS
   in raven/config/schema.py; the vendor tests hold the two lists equal. */
export const BORROWED_VENDOR = new Set(['deepseek', 'plusvibe'])

/* The LLM provider each borrowing vendor's key comes from, when it is not the
   vendor's own section name. Mirrors web_vendor_llm_source; plusvibe's search
   endpoint shares the account with the `custom` provider the chat runs on. */
const BORROW_SOURCE: Record<string, string> = { deepseek: 'deepseek', plusvibe: 'custom' }

/* The host each borrowing vendor's own web endpoints live on. A borrowed key
   is issued for this host; a section pointed elsewhere lends nothing to a tool
   whose endpoint is a literal. */
const OWN_WEB_HOST: Record<string, string> = { deepseek: 'api.deepseek.com', plusvibe: 'plusvibeapi.ru' }

const asString = (value: unknown): string => (typeof value === 'string' ? value : '')

const field = (value: Record<string, unknown>, camel: string, snake: string): string =>
  asString(value[camel]) || asString(value[snake])

const hostOf = (base: string): string => {
  try {
    return new URL(base).hostname
  } catch {
    return ''
  }
}

/* The key and address provider_connection resolves for the section: the first
   endpoint with a key, else the first endpoint, else the flat fields. Mirrors
   raven/config/update_providers.py so the page cannot claim a borrow the server
   will refuse. */
const resolvedConnection = (section: Record<string, unknown>): { base: string; key: string } => {
  const flatBase = field(section, 'apiBase', 'api_base')
  const endpoints = (Array.isArray(section.endpoints) ? section.endpoints : []).filter(
    (entry): entry is Record<string, unknown> => !!entry && typeof entry === 'object',
  )
  if (endpoints.length) {
    const chosen = endpoints.find((entry) => !!field(entry, 'apiKey', 'api_key')) ?? endpoints[0]!
    return { base: field(chosen, 'apiBase', 'api_base') || flatBase, key: field(chosen, 'apiKey', 'api_key') }
  }
  const keyList = (Array.isArray(section.apiKeyList) ? section.apiKeyList : Array.isArray(section.api_key_list) ? section.api_key_list : []).filter(
    (key): key is string => typeof key === 'string',
  )
  if (keyList.length) return { base: flatBase, key: keyList[0]! }
  return { base: flatBase, key: field(section, 'apiKey', 'api_key') }
}

export const borrowedKey = (vendor: string, raw: Record<string, unknown>): string => {
  if (!BORROWED_VENDOR.has(vendor)) return ''
  const section = dig(raw, `providers.${BORROW_SOURCE[vendor] ?? vendor}`)
  if (!section || typeof section !== 'object' || Array.isArray(section)) return ''
  const { base, key } = resolvedConnection(section as Record<string, unknown>)
  return base && hostOf(base) !== OWN_WEB_HOST[vendor] ? '' : key
}

/* Whether a web tool has what it needs to run: a vendor that needs no key, a
   key in its own slot (or the pre-vendor leaf), or a borrowed LLM-provider
   key. The slot itself stays the editable one -- the borrow is a read. */
export const webKeyReady = (tool: string, raw: Record<string, unknown>): boolean => {
  const vendor = webVendor(tool, raw)
  if ((tool === 'web_search' ? SEARCH_KEYLESS : FETCH_KEYLESS).has(vendor)) return true
  return keySet(tool, vendor, raw) || !!borrowedKey(vendor, raw)
}

/* The onboarding wizard's two step-done predicates: whether its model step
   already has a connected provider and a chat model, and whether its web
   step already has a key on file for either web tool's vendor. */
export function modelStepDone(): boolean {
  return defaultProviders().some((p) => p.on) && !!defaultModel()
}

/* Whether the wizard's data-sync step may import: it asks for an embedding
   model before an import is distilled into memories. */
export function memoryStepDone(): boolean {
  return !!everosLive?.sections?.embedding?.model
}

/* Whether the wizard's web step has a key on file for this tool: its own slot
   (or the pre-vendor leaf), or the borrowed model-provider key. A keyless
   vendor does not count -- the step asks for a key, not for a runnable tool. */
const webKeyOnFile = (tool: string, raw: Record<string, unknown>): boolean => {
  const vendor = webVendor(tool, raw)
  return keySet(tool, vendor, raw) || !!borrowedKey(vendor, raw)
}

export function webStepDone(): boolean {
  return webKeyOnFile('web_search', RAW) || webKeyOnFile('web_fetch', RAW)
}

/* The manager's word on a server, pushed as it changes; the MCP page
   redraws its chips from it. Returns the unsubscribe. */
export const watchMcp = (onStatus: () => void): (() => void) => gateway().on('mcp.status', onStatus)

/* Test seam only: the raw config, the path it came from and the chrome the page
   registered are all the module's. */
export function _resetForTests(): void {
  appliedSettingsRequest = ++settingsRequest
  RAW = {}
  configPathLive = '~/.raven/config.json'
  skillHub = { on: false }
  pictureSearch = { vendor: '', ready: false, fallback: false }
  contextWindowTokens = null
  everosLive = null
  everosCloudLive = null
  cloudProbe = Promise.resolve(null)
  chrome = { version: () => null, checkUpdate: async () => {}, newerVersion: () => null, upgrade: () => {}, setLang: () => {} }
}
