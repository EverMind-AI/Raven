import { Clock01Icon } from '@hugeicons/core-free-icons'
import { useEffect, useState } from 'react'

import { AgentsGlyph, Icon } from '../../components/Icon'
import { t } from '../../i18n/t'
import * as confirm from '../../state/confirm'
import { SampleTrial } from './SampleTrial'
import { isRunning } from './RunOverview'
import { controlRun, forkRun, inspectRun, openRunChat } from './source'

import type { HarnessRoundReport, HarnessRun, HarnessRunControlParams, HarnessRunInspectResult } from '../../rpc/generated'

const msg = (key: string, args?: Record<string, unknown>) => t('gui.harness.' + key, args)
const pct = (n: number) => (Math.round(n * 1000) / 10) + '%'

function RoundNote({ report: r }: { report: HarnessRoundReport }) {
  return <article className="harness-note">
    <header className="harness-note-head"><span className="harness-coach-mark"><AgentsGlyph size={16} /></span>
      <strong>Coach</strong><span>{msg('numbered_round', { n: r.index })}</span></header>
    <p>{msg('outcome_' + r.outcome, { n: r.candidates, version: r.version })}</p>
    {r.optimization_goal && <p>{msg('current_goal', { goal: r.optimization_goal })}</p>}
    {r.before != null && r.after != null && <p className="harness-score"><span>{msg('training')}</span>
      <b>{pct(r.before)} → {pct(r.after)}</b><small>{msg(r.after > r.before ? 'score_up' : r.after < r.before ? 'score_down' : 'score_flat')}</small></p>}
    {r.outcome !== 'ungraded' && <small>{msg('heldout_score')} · {r.heldout == null ? msg('unreported') : pct(r.heldout)}</small>}
    <details><summary>{msg('compare_examples')} ({r.examples.length})</summary>
      {r.reason && <p>{r.reason}</p>}
      {r.examples.length === 0 && <p>{msg('no_examples')}</p>}
      {r.examples.map(e => <section key={e.task} className="harness-example">
        <strong>{e.task}</strong><small>{msg('example_' + e.result)}</small>
        <div><p><b>{msg('before')}</b>{e.before ?? msg('no_observation')}</p>
          <p><b>{r.compared_candidate ? msg('candidate_output', { id: r.compared_candidate }) : msg('after')}</b>{e.after ?? msg('no_observation')}</p></div>
      </section>)}
    </details>
  </article>
}

export function RunActivity({ run, workerBusy, refresh, showReports = true }: { run: HarnessRun; showReports?: boolean; workerBusy: boolean; refresh: () => void }) {
  const [data, setData] = useState<HarnessRunInspectResult>()
  const [error, setError] = useState('')
  const [readError, setReadError] = useState('')
  const [pending, setPending] = useState(false)
  const [rev, setRev] = useState(0)
  const [round, setRound] = useState('')
  const [count, setCount] = useState(1)
  const [goal, setGoal] = useState('')
  const active = isRunning(run)
  useEffect(() => {
    let disposed = false
    let timer: ReturnType<typeof setTimeout>
    let sampleRunning = false
    let retry = false
    async function fetch() {
      try {
        const result = await inspectRun(run.id)
        retry = false
        sampleRunning = Boolean(result.samples?.some(s => s.phase === 'running'))
        if (!disposed) { setData(result); setReadError('') }
      } catch (e) { retry = true; if (!disposed) setReadError(String(e)) }
      finally { if (!disposed && (active || sampleRunning || retry)) timer = setTimeout(() => void fetch(), 2500) }
    }
    void fetch()
    return () => { disposed = true; clearTimeout(timer) }
  }, [run.id, run.phase, active, rev])
  const refreshed = () => { setRev(v => v + 1); refresh() }
  async function perform(action: () => Promise<void>) {
    setPending(true); setError('')
    try { await action(); refreshed() }
    catch (e) { setError(String(e)) }
    finally { setPending(false) }
  }
  function command(action: HarnessRunControlParams['action']) {
    const send = () => void perform(async () => { await controlRun(run.id, action) })
    if (action === 'pause' || action === 'stop') confirm.ask(msg(action), msg('confirm_' + action), msg(action), send)
    else send()
  }
  const reports = data?.rounds ?? []
  const latest = reports.at(-1)
  const selected = Number(round || latest?.index || 0)
  const waiting = Boolean(pending || data?.command)
  const unfinished = ['stopped', 'paused', 'failed'].includes(run.phase) && (run.rounds ?? run.progress?.round_index ?? 0) > (latest?.index ?? 0)
  return <div className="harness-activity">
    {run.controls && run.phase !== 'trying' && (active || run.phase === 'paused') && <div className="harness-actions">
      {active && <button type="button" className="mini" disabled={waiting} onClick={() => command(data?.stop_after ? 'undo_after' : 'after_round')}>
        {data?.stop_after ? msg('undo_after', { n: data.stop_after }) : msg('after_round')}</button>}
      {active && <button type="button" className="mini" disabled={waiting} onClick={() => command('pause')}>{msg('pause')}</button>}
      {run.phase === 'paused' && <button type="button" className="mini" disabled={waiting || workerBusy} onClick={() => command('resume')}>{msg('resume')}</button>}
      <button type="button" className="mini" disabled={waiting} onClick={() => command('stop')}>{msg('stop')}</button>
    </div>}
    {data?.command && active && <p role="status">{msg('pending_' + data.command)}</p>}
    <div className="harness-version-actions">
      {latest && <details><summary>{msg('fork')}</summary>
        <form className="harness-form" onSubmit={e => { e.preventDefault(); void perform(async () => {
          const child = await forkRun(run.id, selected, count, goal)
          await openRunChat(child.id)
        }) }}>
          <label>{msg('start_version')}<select value={selected} onChange={e => setRound(e.target.value)}>
            {reports.map(r => <option key={r.index} value={r.index}>{msg('numbered_round', { n: r.index })} · {r.version}</option>)}</select></label>
          <label>{msg('new_rounds')}<input type="number" required min={1} max={50} value={count || ''} onChange={e => setCount(Number(e.target.value))} /></label>
          <label>{msg('objective')}<textarea maxLength={4000} value={goal} placeholder={reports.find(r => r.index === selected)?.optimization_goal ?? run.optimization_goal ?? ''} onChange={e => setGoal(e.target.value)} /></label>
          {workerBusy && <small>{msg('fork_busy')}</small>}
          <button className="mini go" disabled={pending || workerBusy}>{msg('fork_start')}</button>
        </form></details>}
      {run.phase === 'done' && latest && <SampleTrial run={run} rounds={reports} samples={data?.samples ?? []}
        busy={workerBusy} refresh={refreshed} />}
    </div>
    {showReports && data && !latest && <p className="harness-fork-unavailable"><b>{msg('fork')}</b> · {msg(active ? 'fork_waiting' : 'fork_no_round')}</p>}
    {run.parent_round != null && <p>{msg('lineage', { run: run.parent_run?.slice(0, 8), n: run.parent_round, version: run.parent_version })}</p>}
    {active && data?.eta && <p className="harness-eta"><Icon icon={Clock01Icon} size={14} />
      {msg('eta_run', { ...data.eta })}<small>{msg('eta_' + data.eta.basis)}</small></p>}
    {run.phase === 'done' && data?.stop_after === latest?.index && data?.stop_after != null && <p>{msg('ended_at_round', { n: data.stop_after })}</p>}
    {run.phase === 'paused' && <p>{msg('pause_info')}</p>}
    {data?.batch && <div className="harness-batch"><p>{msg('last_batch', { name: data.batch.name, n: data.batch.completed, total: data.batch.total,
      at: new Date(data.batch.updated * 1000).toLocaleTimeString() })}</p>
      {data.batch.total > 0 && <progress aria-label={data.batch.name} value={data.batch.completed} max={data.batch.total} />}</div>}
    {run.dataset === 'files' && active && <p>{msg('file_progress', { completed: reports.length, total: run.max_rounds ?? 1 })}</p>}
    {showReports && <div aria-live="polite">{latest && <RoundNote key={latest.index} report={latest} />}
      {unfinished && <p>{msg('round_incomplete')}</p>}</div>}
    {showReports && reports.length > 1 && <details><summary>{msg('earlier_notes')} ({reports.length - 1})</summary>
      {reports.slice(0, -1).map(r => <RoundNote key={r.index} report={r} />)}</details>}
    {(readError || error) && <p role="alert">{error || readError}</p>}
  </div>
}
