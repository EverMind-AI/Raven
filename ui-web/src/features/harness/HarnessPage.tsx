/* Configure, monitor, download and try AppWorld harnesses. */
import { useState, useSyncExternalStore } from 'react'
import { t } from '../../i18n/t'
import * as page from '../../state/page'
import * as lang from '../../state/lang'
import { generate, tryPackage } from './source'
import { useHistory } from './store'
import { openSection } from '../../state/settings'
import type { HarnessStartParams } from './types'
import './styles.css'

const label = (key: string) => t('gui.harness.' + key)
const percent = (n?: number) => n === undefined ? '—' : Math.round(n * 1000) / 10 + '%'

export function HarnessApp() {
  const open = useSyncExternalStore(page.subscribe, page.get) === 'harnessPage'
  useSyncExternalStore(lang.subscribe, lang.get)
  const [model, setModel] = useState<HarnessStartParams['model']>('deepseek')
  const [mode, setMode] = useState<HarnessStartParams['mode']>('smoke')
  const [tasks, setTasks] = useState<string[]>([])
  const [revision, setRevision] = useState(0)
  const [pending, setPending] = useState(false)
  const [problem, setProblem] = useState('')
  const { data, error } = useHistory(open, revision)
  const busy = pending || !data || Boolean(data.setup) || data.runs.some(r => !['done', 'failed'].includes(r.phase))
  async function act(action: () => Promise<unknown>) {
    setPending(true)
    setProblem('')
    try { await action(); setRevision(v => v + 1) }
    catch (e) { setProblem(String(e)) }
    finally { setPending(false) }
  }
  const count = Math.min(tasks.length || Infinity, mode === 'smoke' ? 3 : 12)
  return <div className="harness-workbench">
    <form className="harness-form" onSubmit={e => { e.preventDefault(); void act(() => generate({ model, mode, tasks })) }}>
      <h3>{label('generate')}</h3>
      <label>{label('dataset')}<input type="file" accept=".txt,text/plain" disabled={pending} onChange={e => {
        const input = e.currentTarget
        const file = input.files?.[0]
        setTasks([])
        if (!file) return
        void act(async () => {
          try {
            if (file.size > 65536) throw Error(label('badfile'))
            const ids = [...new Set((await file.text()).trim().split(/\s+/).filter(Boolean))]
            if (!ids.length) throw Error(label('badfile'))
            setTasks(ids)
          } catch (ex) { input.value = ''; throw ex }
        })
      }} /></label>
      <small>{label('dataset_hint')}</small>
      <label>{label('template')}<select disabled><option>Raven · AppWorld</option></select></label>
      <button type="button" className="mini" onClick={() => openSection('provider')}>{label('configure')}</button>
      <label>{label('model')}<select value={model} onChange={e => setModel(e.target.value as typeof model)}>
        <option value="deepseek">DeepSeek</option><option value="mixed">DeepSeek + GPT</option>
      </select></label>
      <label>{label('preset')}<select value={mode} onChange={e => setMode(e.target.value as typeof mode)}>
        <option value="smoke">{label('smoke')}</option><option value="standard">{label('standard')}</option>
      </select></label>
      <small>{t('gui.harness.plan', { count, rounds: mode === 'smoke' ? 1 : 2, dev: mode === 'smoke' ? 0 : 6 })}</small>
      <button className="mini gold" disabled={busy}>{label('start')}</button>
      {(problem || error || data?.setup) && <p role="alert">{problem || error || data?.setup}</p>}
    </form>
    <section className="harness-runs"><h3>{label('runs')}</h3>
      {data?.runs.length === 0 && <p>{label('empty')}</p>}
      {data?.runs.map(r => <article className="harness-result" key={r.id}>
        <div><strong>{label(r.phase)}</strong> · {label(r.mode)}</div>
        <small>{new Date(r.created * 1000).toLocaleString()} · {r.model === 'mixed' ? 'DeepSeek + GPT' : 'DeepSeek'} · {r.id.slice(0, 8)}</small>
        {r.error && <p role="alert">{r.error}</p>}
        {r.sha256 && <>
          <p><strong>{label(r.selected === r.base ? 'retained' : 'promoted')}</strong></p>
          <dl><dt>{label('baseline_score')}</dt><dd>{percent(r.baseline)}</dd>
            <dt>{label('final_score')}</dt><dd>{percent(r.score)}</dd>
            <dt>{label('baseline_valid')}</dt><dd>{r.valid}</dd>
            <dt>{label('heldout_score')}</dt><dd>{percent(r.heldout)}</dd></dl>
          {(r.changed?.length ?? 0) > 0 && <p>{r.changed?.join(', ')}</p>}
          <small>SHA-256 · {r.sha256}</small>
          <div className="harness-actions"><a className="mini" href={'/harness/download/' + r.id} download>{label('download')}</a>
            <button className="mini" disabled={busy} onClick={() => void act(() => tryPackage(r.id))}>{label('try')}</button></div>
          {r.trial && <p>{r.trial.task} · {label(r.trial.passed ? 'passed' : 'missed')}</p>}
        </>}
      </article>)}
    </section>
  </div>
}
