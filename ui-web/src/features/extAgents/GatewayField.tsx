/* One execution device's public model catalogue, shared by both connection forms. */

import { useRef, useState } from 'react'

import { t } from '../../i18n/t'
import { source } from './store'

import type { GatewayMenu, RavenModelPick } from './types'
import type { JSX } from 'react'

interface Props {
  name: string
  machine: string
  configured?: boolean
  disabled: boolean
  initial?: GatewayMenu
  selection?: RavenModelPick
  onPick: (model?: RavenModelPick) => void
}

export function GatewayField({ name, machine, configured = false, initial, selection, onPick, disabled }: Props): JSX.Element {
  const [menu, setMenu] = useState<GatewayMenu>()
  const [busy, setBusy] = useState(false)
  const request = useRef(0)
  const current = menu ?? initial
  const choices = current?.gateway_choices ?? []
  const status = current?.gateway_status
  const selected = choices.find(c => selection?.gateway_binding_id
    ? selection.gateway_binding_id === c.binding_id
    : selection?.provider === c.provider && selection.model === c.model)
  const refresh = async (): Promise<void> => {
    const src = source()
    const session = src.installationSession?.()
    const id = ++request.current
    const same = (): boolean => id === request.current && source() === src && session === src.installationSession?.()
    setBusy(true)
    try {
      const result = await src.gatewayMenu?.(name, configured, machine)
      if (same()) setMenu(result ?? { gateway_unavailable: t('gui.agent.model_failed') })
    } catch {
      if (same()) setMenu({ gateway_unavailable: t('gui.agent.model_failed') })
    } finally {
      if (id === request.current) setBusy(false)
    }
  }
  const binding = selection?.gateway_binding_id ? undefined : status
  const key = selected ?? (selection ? binding : undefined)
  return (
    <div className="extAgents-fld">
      <span className="extAgents-k">{t('gui.agent.model_gateway')}</span>
      <select
        aria-label={t('gui.agent.model_gateway')}
        className="extAgents-in"
        disabled={busy || disabled || (!selection && !choices.length)}
        value={selected?.binding_id ?? (selection ? 'unavailable' : '')}
        onChange={event => {
          const value = event.target.value
          if (!value) return onPick()
          const choice = choices.find(c => c.binding_id === value)
          if (choice) onPick({ model: choice.model, provider: choice.provider, gateway_binding_id: choice.binding_id })
        }}
      >
        <option value="">{t(selection ? 'gui.agent.model_restore_native' : choices.length ? 'gui.agent.model_label' : 'gui.agent.model_missing')}</option>
        {selection && !selected && <option disabled value="unavailable">{selection.model}</option>}
        {choices.map(c => (
          <option key={c.binding_id} value={c.binding_id}>
            {c.provider} · {c.model} · {t('gui.agent.model_host_key', { alias: c.key_id, version: String(c.key_version) })}
          </option>
        ))}
      </select>
      <button className="mini" disabled={busy || disabled} onClick={() => void refresh()} type="button">
        {t(busy ? 'gui.agent.checking' : 'gui.agent.model_sync')}
      </button>
      <div className="extAgents-mhelp" role="status">
        {[
          machine || 'local',
          key?.key_id && t('gui.agent.model_host_key', { alias: key.key_id, version: String(key.key_version) }),
          selected && [selected.agent_protocol, '→', selected.upstream_protocol, ...selected.capabilities].join(' '),
          status?.last_sync_ms ? t('gui.agent.model_last_sync', { time: new Date(status.last_sync_ms).toLocaleString() }) : t('gui.agent.model_never'),
          status?.connection === 'disconnected' && t('gui.agent.model_disconnected'),
          binding?.upstream === 'unreachable' && t('gui.agent.model_unreachable'),
          binding && t('gui.agent.model_' + binding.revocation),
          binding?.shared_key && t('gui.agent.model_shared'),
          binding?.issuance_stopped && t('gui.agent.model_stopped'),
          binding?.provider_disabled && t('gui.agent.model_disabled'),
          current?.gateway_unavailable,
          selection && !selected && !current?.gateway_unavailable && t('gui.agent.model_missing'),
        ].filter(Boolean).join(' · ')}
      </div>
    </div>
  )
}
