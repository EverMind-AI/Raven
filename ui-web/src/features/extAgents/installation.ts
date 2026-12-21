/** Installation eligibility and presentation, separate from connection health. */

import { t } from '../../i18n/t'
import { has } from '../../rpc/capabilities'
import { familyOf, isOwnRow } from './catalogue'

import type { ExtAgentsState } from './store'
import type { ExtAgentRow } from './types'

const presets = new Set([
  'claude_code', 'codex', 'opencode', 'hermes', 'openclaw', 'minimax_code',
  'dsh', 'antigravity', 'github_copilot', 'qwen_code', 'codebuddy', 'qoder',
  'grok', 'kimi_code', 'kiro', 'pi',
])

export const localInstallation = (row: ExtAgentRow): boolean =>
  !!row.preset && presets.has(row.preset) && !row.machine &&
  !row.builtin && !row.vendored && !isOwnRow(row) && !familyOf(row) &&
  (row.kind === 'cli' || row.kind === 'acp') &&
  !!row.installation && row.installation.availability !== 'excluded'

export const installationRunning = (row: ExtAgentRow): boolean =>
  localInstallation(row) && (row.installation?.operation?.state === 'queued' || row.installation?.operation?.state === 'running')

export const canInstall = (row: ExtAgentRow): boolean =>
  localInstallation(row) && has('subagents.install') && row.installation?.availability === 'auto' &&
  row.installation.prepared !== true && !installationRunning(row) &&
  (!(row.configured || row.enabled) || row.installation.prepared === false || row.probe_status === 'missing') &&
  (row.installation.method === 'npx' || row.preset === 'pi' || row.installation.prepared === false || row.probe_status === 'missing') &&
  (row.installation.operation?.state !== 'failed' || row.installation.operation.retryable)

export function installationView(row: ExtAgentRow, s: ExtAgentsState): {
  busy: boolean; action: boolean; label: string; detail: string; raw: string; failed: boolean
} | null {
  if (!localInstallation(row)) return null
  const op = row.installation?.operation
  const error = s.installErrors[row.name]
  const busy = s.installRequests.includes(row.name) || installationRunning(row)
  const failed = !busy && (!!error || op?.state === 'failed')
  const connectionState = row.configured || row.enabled || row.test_running || row.last_test_ok != null ||
    !!s.joining[row.name] || !!s.failed[row.name] || s.testing.includes(row.name)
  const label = busy
    ? t(op?.state === 'queued' ? 'gui.ws.agent_que' : 'gui.agent.installing')
    : failed ? t('gui.fail')
      : op?.state === 'succeeded' && row.installation?.prepared === true && !connectionState ? t('gui.plug.installed_title') : ''
  return {
    busy, failed, label, detail: '', raw: error || op?.detail || '',
    action: busy || canInstall(row),
  }
}
