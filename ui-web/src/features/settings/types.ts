/* The settings domain's shapes: what one read of the dialog fills, and the
   seam (`SettingsSource`) the rpc layer implements for it. */
import type { ModelTagFacts } from '../../components/ModelTags'
import type {
  ApiUsageModel,
  ExtSkillRow,
  McpSnapshot,
  ResultOf,
  SettingsUsageResult,
  ToolSetupNeed,
} from '../../rpc/generated'

/* One provider row of the model page. Each source owns its provider list;
   the live source shares its fetched rows with the composer's model picker. */
export interface ProviderRow {
  id: string
  name: string
  homepage?: string
  /* The vendor's model index. Distinct from `homepage`: the question this page
     asks is which model to put in the list, and a front page does not answer
     it. Absent for a provider the registry carries no docs link for. */
  docs?: string
  /* Where the vendor hands out API keys, drawn as the "get a key" link beside
     the key field. Absent for a vendor the registry has no page for. */
  keyUrl?: string
  /* Custom request headers by name, each value redacted by the server. */
  headers?: Record<string, string>
  /* The picker's offer: this section's list plus a curated shortlist plus a
     catalogue. What the settings page manages is `configured` below. */
  models: string[]
  configured?: string[]
  /* Every model-id prefix that names this provider, carried so a page asking
     whether two spellings are one model can ask what the backend answers
     (`features/model/types.ts`'s `ModelHost`). These rows are the model
     feature's own (`features/model/source.ts` builds them), so the field is
     here to be read rather than to be filled in again. */
  routes?: readonly string[]
  /* Name and tags per model id, straight off `model.options`. A model with no
     entry is one the registry knows nothing about and nobody has described --
     it lists as its id with no icons. */
  labels?: Record<string, ModelTagFacts & { label?: string; description?: string }>
  on: boolean
  oauthCompletedAttempt?: string
  /* 'key' | 'oauth' | 'local' | 'endpoint' -- the registry's auth shape. */
  kind?: string
  /* Resells other vendors' models under vendor/model ids (the registry's
     `is_gateway`). The catalogue's filter reads it; no client can derive it
     from a slug. */
  gateway?: boolean
  /* The image tool can run on this provider's address and key (the registry's
     `image_api`); the roles card offers the image role exactly these. */
  imageApi?: boolean
  /* The same for the video tool (the registry's `video_api`). */
  videoApi?: boolean
  needsBase?: boolean
  /* Whether the provider takes an API key at all. Absent from a source that
     predates the field, where every non-local provider took one. */
  acceptsKey?: boolean
  apiBase?: string
  defaultApiBase?: string
  /* Addresses this provider serves the same account model from, each with the
     signup that issues a key for it. Present only where the choice is the
     reader's; everywhere else the pane offers a host field instead. */
  platforms?: Array<{ label: string; api_base: string; signup_url: string }>
  env?: string
  warn?: string
  key?: string
}

export interface EverosSection {
  model?: string
  /* The vendor serving `model`, as stored. The page used to derive it by
     matching the section's address against every provider's, which answered
     blank for any endpoint that did not match character for character. */
  provider?: string
  /* Whether that vendor has a usable credential -- the same question the
     memory gate answers, so the card and the gate cannot disagree. */
  api_key_set?: boolean
  /* Set from exported EVEROS_<ROLE>__* variables, which outrank raven. The
     slot is read-only: raven cannot edit a shell. */
  env_managed?: boolean
  /* Unset and running on the chat model, which it follows. Only the memory
     LLM, and only while that model's provider has a key EverOS can use. */
  follows_main?: boolean
}

export interface EverosInfo {
  sections?: Record<string, EverosSection>
  /* False when this install has no EverOS to configure. The rows used to
     render "not set" in that case -- indistinguishable from an install where
     the plugin is present and merely unconfigured -- so a person could fill
     in a model and a key and have nothing happen. */
  available?: boolean
  note?: string | null
  /* "other_backend" when long-term memory runs on a backend that is not EverOS:
     the three EverOS-only role rows are then hidden (Roles.tsx). */
  reason?: string | null
  /* False for a root the user manages: raven neither starts it nor writes its
     config, so the slots are shown and not editable. */
  owned?: boolean
  config_path?: string
  /* Which roles each vendor can serve, by provider id. The rerank slot used to
     offer OpenAI because it asked only whether a provider had a key. */
  supports?: Record<string, string[]>
  /* Roles the server refuses to clear. Read rather than mirrored: this page
     mirrored it, drifted, and drew a clear button on a slot whose clear the
     write rejects. */
  required?: string[]
}

export type UsageModelRow = ApiUsageModel
export type UsageStats = SettingsUsageResult
/* Two ISO dates, inclusive; the server clamps to 90 days back. */
export interface UsageRange {
  from: string
  to: string
}

/* One built-in tool. In live mode `on` is an accessor over
   `tools.disabledTools`, so assigning it persists the flip. */
export interface ToolRow {
  id: string
  name: string
  group: string
  reach: string
  one: string
  on: boolean
  danger?: boolean
  /* Set when the tool exists but is withheld for want of a key. The contract's
     own shape (`ToolSetupNeed`): the page reads it for truth only -- the row is
     here so a key-gated tool is visible rather than simply absent. */
  needs?: ToolSetupNeed | null
  /* The registry's word: a tool the model reaches only through `tool_call`, so
     no switch belongs on it. Read from the row rather than inferred from the
     card it sits in -- the DAG controls belong beside the tool they control
     and are still not switchable. */
  builtin?: boolean
}

export type SkillRow = ExtSkillRow
export interface ProjectSkillRow extends SkillRow {
  path: string
}
export interface ProjectSkillsInfo {
  projectDir: string
  enabled: boolean
  skills: ProjectSkillRow[]
}
export type SkillDetail = NonNullable<ResultOf<'skills.manage'>['info']>
export type ArchivedSession = ResultOf<'session.list'>['sessions'][number]
/* The EverOS Cloud card's data: settings.everosCloud's own shape. */
export type EverosCloudInfo = ResultOf<'settings.everosCloud'>
export type OauthStart = ResultOf<'model.oauth_login'>
/* What the vendor said about a key before it was stored (`model.check_key`). */
export type KeyCheck = ResultOf<'model.check_key'>
/* The plugins page's read: the Agent Plugin packages and the configured paths
   that hold none (`agent_plugins.list`). */
export type AgentPluginList = ResultOf<'agent_plugins.list'>
export type AgentPluginRow = AgentPluginList['packages'][number]

/* Everything the dialog draws from, in one read. `raw` is the config
   settings.get returned, as the file writes it (one level per dot; a
   top-level block may be camelCase or snake_case). The skill and MCP rows are
   `ext.list`'s own, untouched, because the two pages read fields the
   inventory's row shapes drop (`always`, `auth`, `credentialed`). */
export interface SettingsSnapshot {
  raw: Record<string, unknown>
  configPath: string
  /* The Skill Hub source as the runtime reads it, answered by settings.get:
     the loader's migrations and boolean rules decide it, not the raw file. */
  skillHub: { on: boolean }
  /* Whether project-scoped .agents/skills discovery is enabled on disk. */
  projectSkillsOn?: boolean
  /* The deck engine's picture search as the runtime would resolve it,
     answered by settings.get: the vendor it would use, whether a key
     resolves, and whether that vendor is a Serper fallback. */
  pictureSearch: { vendor: string; ready: boolean; fallback: boolean }
  /* The fixed context window, answered by settings.get from the read the turn
     uses: a positive int, or null for no pin -- which also covers a value the
     runtime refuses, such as a JSON float. The page must not parse the number
     out of `raw`: JSON.parse has one number type, so it cannot tell the float
     the runtime ignores from the int it takes. */
  contextWindowTokens: number | null
  everos: EverosInfo | null
  everosCloud?: EverosCloudInfo | null
  providers: ProviderRow[]
  curProvider: string
  model: string
  tools: ToolRow[]
  skills: SkillRow[]
  mcp: McpSnapshot[]
}

export type ProviderOp = 'save_key' | 'add_model' | 'remove_model' | 'disconnect'

/* One model a provider reports. `added` is about this provider's configured
   list, not about the vendor: the same model behind two gateways is added to
   each separately. */
export interface ModelCandidate extends ModelTagFacts {
  id: string
  label: string
  kind: string
  added: boolean
  description?: string
  /* Whether the vendor named it just now or it comes from the bundled catalogue. */
  source?: string
}

/* `status` is the probe's own vocabulary -- `ok`, or why the vendor did not
   answer. An empty list with a status is not the same as a provider that
   genuinely serves nothing, so both travel. */
export interface ModelCatalogue {
  models: ModelCandidate[]
  status: string
  error?: string | null
  /* With a verify: the vendor itself refused the stored key. `invalid_key`
     alone also covers a 403, which is not that. */
  refused?: boolean
}

/* What a provider's credential check answered, after a connect or on a
   "check again". `status` is the probe's word -- valid, invalid_key,
   key_unchecked, no_credits, rate_limited, network_error, proxy_unreachable,
   certificate_untrusted, no_probe_endpoint, http_<code>. */
export interface ConnectProbe {
  ok: boolean
  status: string
  http_status?: number | null
  models_count?: number | null
  error?: string | null
  /* The vendor's own refusal of the key -- the one verdict a row calls
     "rejected". `invalid_key` alone is broader: a 403 maps to it as well, and
     a 403 can mean a region, a plan or a proxy, not the key. */
  refused?: boolean
}

/* The DS.settings contract the rpc source implements. A write that fails
   toasts where the wording lives and throws { handled: true }, so the island
   only redraws; a write that succeeds resolves to the fresh snapshot where the
   page behind it changed. */
/* One credential field of a catalogue entry's MCP contribution: the key it is
   written under, and what to call it. `label` arrives from the hub as an i18n
   object and is flattened to this language by the source. */
export interface AuthField {
  key: string
  label?: string
  secret?: boolean
  help_url?: string
}

/* What the catalogue knows about one installed server, beside what the runtime
   row already carries. `known` is the difference between "this server takes no
   credential" and "the catalogue has no entry for it": both leave `fields`
   empty, and only one of them is a thing to tell the reader. */
export interface McpDetail {
  known: boolean
  fields: AuthField[]
  /* A URL for an http or sse server, a command line for a stdio one. */
  address?: string
  tools: string[]
}

export interface SettingsSource {
  load(): Promise<SettingsSnapshot>
  /* The cloud probe `load` started without waiting for it (a slow or absent
     service must not hold the page): resolves when it lands, null when it failed,
     so the store can patch the snapshot the moment the answer is in. */
  everosCloud(): Promise<EverosCloudInfo | null>
  set(key: string, value: unknown): Promise<SettingsSnapshot>
  /* A role is a pair: a model and the vendor serving it. No credential travels
     -- the address and key stay on the provider and are resolved at spawn, so
     rotating a key is one edit and every role on that vendor follows.
     `protocol` is rerank against a self-hosted endpoint only: the request shape
     nothing but the operator can name. A null model clears the role. */
  everosSet(section: string, model: string | null, provider?: string,
    protocol?: string): Promise<SettingsSnapshot>
  usage(range: UsageRange): Promise<UsageStats | null>
  provider(op: ProviderOp, params: Record<string, unknown>): Promise<SettingsSnapshot>
  /* Ask the provider what it serves right now. A read: nothing is written
     until a row is added. */
  fetchModels(slug: string, verify?: boolean): Promise<ModelCatalogue>
  /* The vendor's answer to a credential a form holds, before anything is
     stored: a read, with `refused` for a key the vendor itself turned away. */
  checkKey(slug: string, params: { api_key?: string; api_base?: string }): Promise<KeyCheck>
  /* The key a connected provider saved, for the eye beside its empty key
     field; null when it keeps none in its own section. Asked for one provider
     on a press, never part of the snapshot. */
  revealKey(slug: string): Promise<string | null>
  /* The provider offer again, with no write before it: what a live read put in
     the server's served-models cache changes it. */
  reloadProviders(): Promise<SettingsSnapshot>
  addModels(slug: string, models: string[]): Promise<SettingsSnapshot>
  /* The non-credential fields: api_base, deployment, api_version, and an
     extra_headers patch ({name: value | null}). */
  setFields(slug: string, fields: Record<string, unknown>): Promise<SettingsSnapshot>
  oauthLogin(slug: string): Promise<OauthStart>
  /* The chat role: agents.defaults.model and .provider, through the same write
     the composer's picker makes. */
  /** Resolves true when the write landed in a gateway that has to restart
      before it can chat on it (a first run). */
  pickModel(model: string, provider: string): Promise<boolean>
  model(): string
  defaultProvider(): string
  archived(): Promise<ArchivedSession[]>
  restore(id: string): Promise<void>
  removeSession(id: string): Promise<void>
  inspectSkill(name: string, projectDir?: string): Promise<SkillDetail>
  openSkillFile(name: string, file: string, projectDir?: string): Promise<void>
  projectSkills?(projectDir: string): Promise<ProjectSkillsInfo>
  /* One of raven's own locations in the host's file manager: the config file
     shown selected, agent home opened. Named rather than sent as a path -- the
     gateway resolves both itself, so this reaches nothing else. */
  revealPlace(place: 'config' | 'workspace'): Promise<void>
  uninstallSkill(name: string): Promise<SettingsSnapshot>
  /* Add or remove one name on skillForge.blocklist. The gateway does the
     matching (trim + Unicode casefold) and writes atomically, so the page
     hands over the registry's spelling and never reproduces the fold: JS
     `toLowerCase` answers differently for `Straße`/`STRASSE`. */
  blockSkill(name: string, blocked: boolean): Promise<SettingsSnapshot>
  /* The credential fields the catalogue declares for this server, empty for
     one nobody installed from the catalogue. A read, so no snapshot back. */
  serverDetail(name: string): Promise<McpDetail>
  toggleServer(name: string, on: boolean): Promise<SettingsSnapshot>
  retryServer(name: string): Promise<SettingsSnapshot>
  revokeServer(name: string): Promise<SettingsSnapshot>
  /* An empty form value clears that credential field. */
  configureServer(name: string, form: Record<string, string>): Promise<SettingsSnapshot>
  /* Resolves once the browser tab is open; the token lands later. */
  authServer(name: string): Promise<SettingsSnapshot>
  agentPlugins(): Promise<AgentPluginList>
  /* Allows or withholds one package's MCP servers. The running engine keeps
     the set it started with, so the answer is the fresh list, whose `allowed`
     and `live` disagree until the next start. */
  setPackageMcp(name: string, on: boolean): Promise<AgentPluginList>
  version(): string | null
  /* The newer version when there is one, so the About row can offer the
     upgrade the way the design asked -- a check that silently starts an
     upgrade is a second action the reader did not ask for. */
  checkUpdate(btn: HTMLButtonElement): Promise<void>
  /* The newer version the page knows about, or null. Read on every draw
     rather than handed back by the check: the check redraws the dialog, which
     replaces the row that asked. */
  newerVersion(): string | null
  upgrade(): void
  /* The language pick. On the source rather than the shell because what a flip
     MEANS differs between the modes -- live persists it through config.language,
     which also drives the TUI and the language the agent replies in. */
  setLang(lang: string): void
}
