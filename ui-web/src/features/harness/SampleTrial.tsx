import { useRef, useState } from 'react'

import { t } from '../../i18n/t'
import { startSample, uploadDataset } from './source'

import type { HarnessRoundReport, HarnessRun, HarnessSample } from '../../rpc/generated'

const msg = (key: string, args?: Record<string, unknown>) => t('gui.harness.' + key, args)

export function SampleTrial({ run, rounds, samples, busy, refresh }: {
  run: HarnessRun; rounds: HarnessRoundReport[]; samples: HarnessSample[]; busy: boolean; refresh: () => void
}) {
  const [round, setRound] = useState('')
  const [task, setTask] = useState('')
  const [files, setFiles] = useState<File[]>([])
  const [compare, setCompare] = useState(false)
  const [submitted, setSubmitted] = useState('')
  const [sending, setSending] = useState(false)
  const [error, setError] = useState('')
  const request = useRef('')
  const ownFiles = run.dataset === 'files'
  const selected = Number(round || rounds.at(-1)?.index)
  const running = samples.some(s => s.phase === 'running') || Boolean(submitted && !samples.some(s => s.id === submitted))
  async function submit() {
    setSending(true); setError('')
    try {
      request.current ||= crypto.randomUUID().replaceAll('-', '')
      const receipt = await startSample(run.id, selected, task.trim(), await uploadDataset(files), compare, request.current)
      setSubmitted(receipt.id)
      request.current = ''
      refresh()
    } catch (e) { setError(String(e)) }
    finally { setSending(false) }
  }
  const output = (value?: string) => !ownFiles && (value === 'true' || value === 'false')
    ? msg(value === 'true' ? 'sample_pass' : 'sample_fail') : value
  return <details className="harness-samples"><summary>{msg('sample_title')} {samples.length ? '(' + samples.length + ')' : ''}</summary>
    <form className="harness-form" onChange={() => { request.current = '' }}
      onSubmit={e => { e.preventDefault(); void submit() }}>
      <label>{msg('sample_version')}<select value={selected} onChange={e => setRound(e.target.value)}>
        {rounds.map(r => <option key={r.index} value={r.index}>{msg('numbered_round', { n: r.index })} · {r.version}</option>)}</select></label>
      {ownFiles && <label>{msg('sample_files')}<input type="file" multiple onChange={e => setFiles(Array.from(e.target.files ?? []))} /></label>}
      <label>{msg(ownFiles ? 'sample_task' : 'sample_appworld')}<textarea rows={2} maxLength={16000}
        placeholder={ownFiles ? run.goal : undefined} value={task} onChange={e => setTask(e.target.value)} /></label>
      <label><input type="checkbox" checked={compare} onChange={e => setCompare(e.target.checked)} /> {msg('sample_compare')}</label>
      <button className="mini go" disabled={!selected || sending || running || busy || !(task.trim() || files.length)}>{msg('sample_start')}</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {samples.map(s => <article key={s.id} className="harness-example">
      <strong>{s.task}</strong><small>{msg('numbered_round', { n: s.round_index })} · {s.version} · {s.model} · {new Date(s.created * 1000).toLocaleString()}</small>
      <p>{s.files.join(' · ')} {msg('sample_' + s.phase)}</p>
      <div>{s.compare && <p><b>{msg('sample_baseline')}</b>{s.baseline_error || output(s.baseline) || '—'}</p>}
        <p><b>{s.version}</b>{s.output_error || output(s.output) || '—'}</p></div>
      {s.error && <p role="alert">{s.error}</p>}
    </article>)}
  </details>
}
