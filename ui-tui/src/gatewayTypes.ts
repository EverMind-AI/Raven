// SPDX-License-Identifier: MIT
// Portions Copyright (c) 2025 Nous Research (hermes-agent, MIT).
// Modifications Copyright (c) 2026 EverMind.
// See NOTICES.md and LICENSES/MIT-hermes-agent.txt.

import type { SessionListItem as RpcSessionListItem, SessionListResult } from './rpc/generated.js'
import type { SessionInfo, SlashCategory, Usage } from './types.js'

export interface GatewaySkin {
  banner_hero?: string
  banner_logo?: string
  branding?: Record<string, string>
  colors?: Record<string, string>
  help_header?: string
  tool_prefix?: string
}

export interface GatewayCompletionItem {
  display: string
  meta?: string
  text: string
}

export interface GatewayTranscriptMessage {
  context?: string
  duration_ms?: number
  name?: string
  metadata?: Record<string, unknown>
  tool_calls?: Array<{ arguments?: string; id?: string; name?: string }>
  /**
   * Present on the user entry of a turn the runtime opened, naming what opened
   * it. Absent means a person typed it. A marked row's text is internal prose --
   * a sub-agent's announce carries an untrusted fence, an instance handle and an
   * instruction not to repeat either to the user -- so a reader must not draw it
   * as the user's own words.
   */
  origin?: string
  role: 'assistant' | 'system' | 'tool' | 'user'
  text?: string
}

// ── Commands / completion ────────────────────────────────────────────

export interface CommandsCatalogResponse {
  canon?: Record<string, string>
  categories?: SlashCategory[]
  pairs?: [string, string][]
  skill_count?: number
  sub?: Record<string, string[]>
  warning?: string
}

export interface CompletionResponse {
  items?: GatewayCompletionItem[]
  replace_from?: number
}

export interface SlashExecResponse {
  output?: string
  warning?: string
}

export type CommandDispatchResponse =
  | { output?: string; type: 'exec' | 'plugin' }
  | { target: string; type: 'alias' }
  | { message?: string; name: string; type: 'skill' }
  | { message: string; notice?: string; type: 'send' }

// ── Config ───────────────────────────────────────────────────────────

export interface ConfigDisplayConfig {
  bell_on_complete?: boolean
  busy_input_mode?: string
  details_mode?: string
  inline_diffs?: boolean
  mouse_tracking?: boolean | null | number | string
  sections?: Record<string, string>
  show_cost?: boolean
  show_reasoning?: boolean
  streaming?: boolean
  thinking_mode?: string
  tui_auto_resume_recent?: boolean
  tui_compact?: boolean
  /** Legacy alias for display.mouse_tracking. */
  tui_mouse?: boolean | null | number | string
  // Forward-compat: backend may send styles this client doesn't know yet —
  // `normalizeIndicatorStyle` falls back to 'kaomoji' for those — but the
  // wire type is documented as `string` so consumers don't get a false
  // narrowing-and-autocomplete contract on a value that requires runtime
  // validation anyway.
  tui_status_indicator?: string
  tui_statusbar?: 'bottom' | 'off' | 'on' | 'top' | boolean
}

export interface ConfigVoiceConfig {
  // Raw `yaml.safe_load()` value from config; may be non-string if hand-edited.
  // Callers must normalize/validate at runtime (parseVoiceRecordKey()).
  record_key?: unknown
}

export interface ConfigFullResponse {
  config?: { display?: ConfigDisplayConfig; voice?: ConfigVoiceConfig }
}

export interface ConfigMtimeResponse {
  mtime?: number
}

export interface ConfigGetValueResponse {
  display?: string
  home?: string
  value?: string
}

export interface ConfigSetResponse {
  applied?: boolean
  // Does the asking conversation now run this model? A default-scoped switch
  // moves the sessions that never chose one, so the scope alone cannot answer
  // it and a client that guesses paints a model the conversation is not on.
  applies_to_session?: boolean
  credential_warning?: string
  history_reset?: boolean
  info?: SessionInfo
  previous?: null | string
  scope?: 'default' | 'session'
  session_id?: string
  value?: string
  warning?: string
}

export interface SetupStatusResponse {
  provider_configured?: boolean
}

// ── Session lifecycle ────────────────────────────────────────────────

export interface SessionCreateResponse {
  info?: SessionInfo & { config_notices?: string[]; config_warning?: string; credential_warning?: string }
  session_id: string
}

export interface SessionResumeResponse {
  info?: SessionInfo & { config_notices?: string[] }
  message_count?: number
  messages: GatewayTranscriptMessage[]
  resumed?: string
  session_id: string
}

export type SessionListItem = RpcSessionListItem
export type SessionListResponse = SessionListResult

export interface SessionDeleteResponse {
  deleted: null | string
}

export interface SessionMostRecentResponse {
  session_id?: null | string
  source?: string
  started_at?: number
  title?: string
}

export interface SessionTitleResponse {
  pending?: boolean
  session_key?: string
  title?: string
}

export interface SessionSaveResponse {
  file?: string
}

export interface SessionUndoResponse {
  removed?: number
}

export interface SessionClearResponse {
  session_id: string
  cleared: boolean
}

export interface SessionExportResponse {
  exported: boolean
  path?: string | null
  reason?: string
  candidates?: string[]
}

export interface SessionUsageResponse {
  cache_read?: number
  cache_write?: number
  calls?: number
  compressions?: number
  context_max?: number
  context_percent?: number
  context_used?: number
  cost_status?: 'estimated' | 'exact'
  cost_usd?: number
  input?: number
  model?: string
  output?: number
  total?: number
}

export interface SessionStatusResponse {
  output?: string
}

export interface SessionCompressResponse {
  after_messages?: number
  after_tokens?: number
  before_messages?: number
  before_tokens?: number
  info?: SessionInfo
  messages?: GatewayTranscriptMessage[]
  removed?: number
  summary?: {
    headline?: string
    noop?: boolean
    note?: null | string
    token_line?: string
  }
  usage?: Usage
}

export interface SessionBranchResponse {
  message_count?: number
  session_id?: string
  title?: string
}

export interface SessionCloseResponse {
  ok?: boolean
}

export interface SessionInterruptResponse {
  ok?: boolean
}

export interface SessionSteerResponse {
  status?: 'queued' | 'rejected'
  text?: string
}

// ── Prompt / submission ──────────────────────────────────────────────

export interface PromptSubmitResponse {
  ok?: boolean
}

export interface BackgroundStartResponse {
  task_id?: string
}

export interface ClarifyRespondResponse {
  ok?: boolean
}

export interface ApprovalRespondResponse {
  ok?: boolean
}

export interface SudoRespondResponse {
  ok?: boolean
}

export interface SecretRespondResponse {
  ok?: boolean
}

export interface ConfirmRespondResponse {
  ok?: boolean
}

// ── Shell / clipboard / input ────────────────────────────────────────

export interface ShellExecResponse {
  code: number
  stderr?: string
  stdout?: string
}

export interface ClipboardPasteResponse {
  attached?: boolean
  count?: number
  height?: number
  message?: string
  token_estimate?: number
  width?: number
}

export interface InputDetectDropResponse {
  height?: number
  is_image?: boolean
  matched?: boolean
  name?: string
  text?: string
  token_estimate?: number
  width?: number
}

export interface TerminalResizeResponse {
  ok?: boolean
}

// ── Image attach ─────────────────────────────────────────────────────

export interface ImageAttachResponse {
  height?: number
  name?: string
  remainder?: string
  token_estimate?: number
  width?: number
}

// ── Voice ────────────────────────────────────────────────────────────

export interface VoiceToggleResponse {
  audio_available?: boolean
  available?: boolean
  details?: string
  enabled?: boolean
  record_key?: string
  stt_available?: boolean
  tts?: boolean
}

export interface VoiceRecordResponse {
  status?: 'busy' | 'recording' | 'stopped'
  text?: string
}

// ── Tools (TS keeps configure since it resets local history) ─────────

export interface ToolsConfigureResponse {
  changed?: string[]
  enabled_toolsets?: string[]
  info?: SessionInfo
  missing_servers?: string[]
  reset?: boolean
  unknown?: string[]
}

// ── Model picker ─────────────────────────────────────────────────────

// A hand-written copy of the picker payload that predates the generated RPC
// types. Kept because the test stubs build partial objects that the generated
// shape, whose fields are required, rejects. Two declarations of one contract
// drift, and the drift is silent: a field added to the schema but not here
// arrives on the wire invisible to the component reading this type. The drift
// test beside this file fails if a generated property is missing here.
export interface ModelOptionProvider {
  api_base?: string
  auth_type?: string
  authenticated?: boolean
  /* Whether the save keeps a key the provider already holds when this field
     is left empty: a non-empty `api_key_list` entry, a named `api_key_env`
     variable, or the flat `api_key` is set, and the section has no
     `endpoints` list -- endpoint keys cannot be kept that way. `authenticated`
     cannot answer it: a provider holding a key but no address is not
     authenticated, and that section's only repair is the address -- so an
     empty key field must mean "keep the saved key" there rather than refuse
     the submission. */
  has_key?: boolean
  default_api_base?: string
  /* The vendor's own model index, which is a different link from `homepage`.
     The web settings page draws it beside the model list; the TUI carries the
     field so the two declarations of this payload stay one contract. */
  docs?: string
  homepage?: string
  is_current?: boolean
  key_env?: null | string
  /* Where the vendor hands out API keys; null when the registry has no page. */
  key_url?: null | string
  /* Custom request headers by name, each value redacted by the server. */
  extra_headers?: Record<string, string>
  /* Keyed by the id as it appears in `models`. The tags are drawn as glyphs
     (see components/modelTags.ts); an absent list means the registry publishes
     nothing, not that the model cannot. `context_window` comes from the tables
     that also route, never from the display registry. */
  /* Whether the provider has a key field at all: false for an OAuth flow and
     for a local deployment reached by address alone. Declared by the registry
     so no surface has to match on the slug. */
  accepts_api_key?: boolean
  /* Only what the provider's config section lists. `models` below is the
     picker's offer -- config plus a curated shortlist plus a catalogue -- which
     is what the TUI picker draws; a surface managing the list reads this one. */
  configured_models?: string[]
  /* Resells other vendors' models under `vendor/model` ids (the registry's
     `is_gateway`). The web settings page filters its catalogue on it; here it
     is declared so the drift check stays honest about what the wire sends. */
  gateway?: boolean
  /* The image tool can run on this provider's address and key (the registry's
     `image_api`). The web roles card offers the image role these providers; here
     it is declared for the same reason `gateway` is. */
  image_api?: boolean
  /* The registry's `video_api`, the same answer for the video tool. */
  video_api?: boolean
  /* Every model-id prefix that names this provider: its own name plus the ones
     it used to answer to. A surface comparing two spellings of one model strips
     any of them, the way `providers/wire.py`'s `merge_key` does. The web picker
     reads it; here it is declared for the same reason `gateway` is. */
  route_names?: string[]
  model_labels?: Record<
    string,
    {
      capabilities?: string[]
      context_window?: number
      description?: string
      input_modalities?: string[]
      /* Which bucket a model list files this under, from what it writes
         (`registry_data.kind_of`): reading pictures leaves a model in `text`. */
      kind: 'audio' | 'embedding' | 'image' | 'reranker' | 'text' | 'video'
      label: string
      output_modalities?: string[]
    }
  >
  models?: string[]
  name: string
  needs_api_base?: boolean
  /* Addresses to pick between, empty for the providers that have only one. A
     row that states these is drawn with the list in place of a host field, and
     `signup_url` is per platform because the accounts are: a key from one
     storefront does not work against another. */
  platforms?: {
    api_base: string
    label: string
    signup_url: string
  }[]
  protocol_overrides?: Record<string, string>
  protocols?: Record<string, string>
  slug: string
  total_models?: number
  warning?: string
}

export interface ModelOptionsResponse {
  model?: string
  provider?: string
  providers?: ModelOptionProvider[]
}

// One of the several url/key groups a provider section can carry. `api_key`
// arrives redacted (`****set****` / `(empty)`) — the gateway never sends the
// real one back, so there is nothing here to unmask.
export interface ProviderEndpointInfo {
  api_base?: null | string
  api_key?: string
  extra_headers?: null | Record<string, string>
  label: string
}

export interface ModelEndpointsResponse {
  endpoints?: ProviderEndpointInfo[]
}

// ── MCP ──────────────────────────────────────────────────────────────

export interface ReloadMcpResponse {
  ok?: boolean
  /** Which line to print. `confirm_required` means nothing was reconnected and
   *  the caller has to re-send with `confirm`; `noop` means there was nothing
   *  to do, or no live agent to do it to -- `message` says which. */
  status?: 'confirm_required' | 'noop' | 'reloaded'
  message?: string
  /** Server records touched. `tools_changed` is the one to act on: it says the
   *  model-facing tool list moved, which costs this conversation its cached
   *  prompt prefix. */
  reloaded?: number
  tools_changed?: boolean
}

export interface ReloadEnvResponse {
  updated?: number
}

export interface ProcessStopResponse {
  killed?: number
}

export interface BrowserManageResponse {
  connected?: boolean
  messages?: string[]
  url?: string
}

export interface RollbackCheckpoint {
  hash: string
  message?: string
  timestamp?: string
}

export interface RollbackListResponse {
  checkpoints?: RollbackCheckpoint[]
  enabled?: boolean
}

export interface RollbackDiffResponse {
  diff?: string
  rendered?: string
  stat?: string
}

export interface RollbackRestoreResponse {
  error?: string
  history_removed?: number
  message?: string
  reason?: string
  restored_to?: string
  success?: boolean
}

// ── Subagent events ──────────────────────────────────────────────────

export interface SubagentEventPayload {
  api_calls?: number
  cost_usd?: number
  depth?: number
  duration_seconds?: number
  files_read?: string[]
  files_written?: string[]
  goal: string
  input_tokens?: number
  iteration?: number
  model?: string
  output_tail?: { is_error?: boolean; preview?: string; tool?: string }[]
  output_tokens?: number
  parent_id?: null | string
  reasoning_tokens?: number
  status?: 'completed' | 'failed' | 'interrupted' | 'queued' | 'running'
  subagent_id?: string
  summary?: string
  task_count?: number
  task_index: number
  text?: string
  tool_count?: number
  tool_name?: string
  tool_preview?: string
  toolsets?: string[]
}

// ── Delegation control RPCs ──────────────────────────────────────────

export interface DelegationStatusResponse {
  active?: {
    depth?: number
    goal?: string
    model?: null | string
    parent_id?: null | string
    started_at?: number
    status?: string
    subagent_id?: string
    tool_count?: number
  }[]
  max_concurrent_children?: number
  max_spawn_depth?: number
  paused?: boolean
}

export interface DelegationPauseResponse {
  paused?: boolean
}

export interface SubagentInterruptResponse {
  found?: boolean
  subagent_id?: string
}

// ── Spawn-tree snapshots ─────────────────────────────────────────────

export interface SpawnTreeListEntry {
  count: number
  finished_at?: number
  label?: string
  path: string
  session_id?: string
  started_at?: number | null
}

export interface SpawnTreeListResponse {
  entries?: SpawnTreeListEntry[]
}

export interface SpawnTreeLoadResponse {
  finished_at?: number
  label?: string
  session_id?: string
  started_at?: null | number
  subagents?: unknown[]
}

export type GatewayEvent =
  | { payload?: { skin?: GatewaySkin }; session_id?: string; type: 'gateway.ready' }
  | { payload?: GatewaySkin; session_id?: string; type: 'skin.changed' }
  | { payload: SessionInfo; session_id?: string; type: 'session.info' }
  | { payload?: { text?: string }; session_id?: string; type: 'thinking.delta' }
  | { payload?: undefined; session_id?: string; type: 'message.start' }
  | { payload?: { index?: number }; session_id?: string; type: 'episode.start' }
  | { payload?: { kind?: string; text?: string }; session_id?: string; type: 'status.update' }
  | { payload?: { state?: 'idle' | 'listening' | 'transcribing' }; session_id?: string; type: 'voice.status' }
  | { payload?: { no_speech_limit?: boolean; text?: string }; session_id?: string; type: 'voice.transcript' }
  | { payload: { line: string }; session_id?: string; type: 'gateway.stderr' }
  | {
      payload?: { level?: 'info' | 'warn' | 'error'; message?: string }
      session_id?: string
      type: 'browser.progress'
    }
  | {
      payload?: { cwd?: string; python?: string; stderr_tail?: string }
      session_id?: string
      type: 'gateway.start_timeout'
    }
  | { payload?: { preview?: string }; session_id?: string; type: 'gateway.protocol_error' }
  | { payload?: { text?: string }; session_id?: string; type: 'reasoning.delta' | 'reasoning.available' }
  | { payload: { name?: string; preview?: string }; session_id?: string; type: 'tool.progress' }
  | { payload: { name?: string }; session_id?: string; type: 'tool.generating' }
  | {
      payload: { context?: string; name?: string; tool_id: string; todos?: unknown[] }
      session_id?: string
      type: 'tool.start'
    }
  | {
      payload: {
        duration_s?: number
        error?: string
        inline_diff?: string
        name?: string
        summary?: string
        tool_id: string
        todos?: unknown[]
      }
      session_id?: string
      type: 'tool.complete'
    }
  | {
      payload: {
        batch?: { header?: string; question: string }[]
        choices: string[] | null
        header?: string
        index?: number
        question: string
        recommended?: string
        request_id: string
        timeout_s?: number
        total?: number
      }
      session_id?: string
      type: 'clarify.request'
    }
  | {
      payload: { conversation_id: string; request_id: string }
      session_id?: string
      type: 'clarify.closed'
    }
  | {
      payload: {
        approval_id: string
        command: string
        conversation_id: string
        description: string
        // What a richer surface draws the prompt from; the terminal shows the
        // description and the command and ignores these.
        evidence: Record<string, unknown>
        family: string
        kind: string
        origin: { kind: string; name: string }
        suggested_pattern?: string
        tool_call_id: string
        turn_id: string
      }
      session_id?: string
      type: 'approval.request'
    }
  | {
      payload: {
        approval_id: string
        conversation_id: string
        reason: string
      }
      session_id?: string
      type: 'approval.closed'
    }
  | { payload: { request_id: string }; session_id?: string; type: 'sudo.request' }
  | { payload: { env_var: string; prompt: string; request_id: string }; session_id?: string; type: 'secret.request' }
  | {
      payload: { conversation_id?: string; default: boolean; prompt: string; request_id: string }
      session_id?: string
      type: 'confirm.request'
    }
  | { payload: { task_id: string; text: string }; session_id?: string; type: 'background.complete' }
  | {
      payload: { fired_at: string; job_id: string; name: string; text: string }
      session_id?: string
      type: 'cron.delivered'
    }
  | { payload?: { text?: string }; session_id?: string; type: 'review.summary' }
  | { payload: SubagentEventPayload; session_id?: string; type: 'subagent.spawn_requested' }
  | { payload: SubagentEventPayload; session_id?: string; type: 'subagent.start' }
  | { payload: SubagentEventPayload; session_id?: string; type: 'subagent.thinking' }
  | { payload: SubagentEventPayload; session_id?: string; type: 'subagent.tool' }
  | { payload: SubagentEventPayload; session_id?: string; type: 'subagent.progress' }
  | { payload: SubagentEventPayload; session_id?: string; type: 'subagent.complete' }
  | { payload: { rendered?: string; text?: string }; session_id?: string; type: 'message.delta' }
  | {
      payload?: { reasoning?: string; rendered?: string; text?: string; usage?: Usage }
      session_id?: string
      type: 'message.complete'
    }
  | { payload?: { message?: string; usage?: Usage }; session_id?: string; type: 'error' }
