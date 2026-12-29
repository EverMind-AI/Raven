/* The empty conversation previews Raven's team without changing the composer target. */
import { Activity01Icon, Layout01Icon, Search01Icon, SourceCodeIcon } from '@hugeicons/core-free-icons'
import { useState, useSyncExternalStore } from 'react'

import { AgentMark } from '../components/AgentMark'
import { Icon } from '../components/Icon'
import { appendPrompt } from '../features/composer/store'
import { t } from '../i18n/t'
import * as lang from '../state/lang'
import { isFresh, onFresh } from '../state/session/conversation'

import type { JSX } from 'react'

const team = [
  ['Raven-Research', 'gui.brand.research'],
  ['Raven-Code', 'gui.brand.code'],
  ['Raven', 'gui.brand.team'],
  ['Raven-Design', 'gui.brand.design'],
  ['Raven-Oncall', 'gui.brand.oncall'],
] as const

function Team(): JSX.Element {
  const [selected, select] = useState<(typeof team)[number]>(team[2])
  return (
    <div id="brand">
      <div className="chrome-greeting" aria-live="polite" aria-atomic="true">
        <div>{selected[0] === 'Raven' && t('gui.brand.hello')}<em>{selected[0]}</em></div>
        <p>{t(selected[1], { name: selected[0] })}</p>
      </div>
      <div className="chrome-flock">
        {team.map((member) => {
          const [name] = member
          return (
            <button key={name} type="button" aria-pressed={selected === member} onClick={() => select(member)}>
              <AgentMark own agent={name} activity="live" />
              <span>{name}</span>
            </button>
          )
        })}
      </div>
    </div>
  )
}

export function Welcome(): JSX.Element | null {
  const fresh = useSyncExternalStore(onFresh, isFresh)
  return fresh ? <Team /> : null
}

const tasks = [
  [Search01Icon, 'gui.brand.compare', 'gui.brand.compare_prompt'],
  [SourceCodeIcon, 'gui.brand.prototype', 'gui.brand.prototype_prompt'],
  [Layout01Icon, 'gui.brand.design_page', 'gui.brand.design_prompt'],
  [Activity01Icon, 'gui.brand.check', 'gui.brand.check_prompt'],
] as const

export function QuickTasks(): JSX.Element | null {
  const fresh = useSyncExternalStore(onFresh, isFresh)
  useSyncExternalStore(lang.subscribe, lang.get)
  if (!fresh) return null
  return (
    <div className="chrome-quick-tasks">
      {tasks.map(([icon, label, prompt]) => (
        <button key={label} type="button" title={t(prompt)} onClick={() => appendPrompt(t(prompt))}>
          <Icon icon={icon} />
          {t(label)}
        </button>
      ))}
    </div>
  )
}
