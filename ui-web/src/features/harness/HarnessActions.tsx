import { useState } from 'react'

import { t } from '../../i18n/t'
import * as hub from '../../state/hub'
import { installAgent } from './source'

import type { HarnessRun } from './types'

function InstallAgent({ run }: { run: HarnessRun }) {
  const [pending, setPending] = useState(false)
  const [added, setAdded] = useState<{ run: HarnessRun; name: string }>()
  const [error, setError] = useState('')
  const name = run.installed_agent || (added?.run === run && added.name)

  async function install() {
    setPending(true)
    setError('')
    try { setAdded({ run, name: (await installAgent(run.id)).name }) }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setPending(false) }
  }

  if (name) return <>
    <span role="status">{t('gui.harness.agent_added', { name })}</span>
    <button type="button" className="mini" onClick={() => hub.open('agents')}>{t('gui.harness.view_agents')}</button>
  </>
  return <>
    <button type="button" className="mini" disabled={pending || run.phase !== 'done'} onClick={() => void install()}>
      {t(pending ? 'gui.harness.adding_agent' : 'gui.harness.add_agent')}
    </button>
    {error && <span role="alert">{error}</span>}
  </>
}

export function HarnessActions({ run, busy, replay }: { run: HarnessRun; busy: boolean; replay: () => void }) {
  if (!run.sha256) return null
  return <div className="harness-actions">
    <a className="mini" href={'/harness/download/' + run.id} download>{t('gui.harness.download')}</a>
    <InstallAgent key={run.id} run={run} />
    <button type="button" className="mini" disabled={busy} onClick={replay}>{t('gui.harness.try')}</button>
  </div>
}
