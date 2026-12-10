import { useEffect, useState, useSyncExternalStore } from 'react'

import { createPortal } from 'react-dom'

import catalog from '../../../../i18n/messages.json'
import { t } from '../../i18n/t'
import { current, onChange } from '../../lib/session'
import * as page from '../../state/page'
import { field, fieldInput } from '../composer/store'
import { RunActivity } from './RunActivity'
import { isRunning, RunOverview, statusKey } from './RunOverview'
import { observe } from './recovery'
import { changeGoal, readCoach, tryPackage } from './source'
import { useHistory } from './store'

import type { HarnessCoachReadResult } from '../../rpc/generated'

const msg = (key: string, args?: Record<string, unknown>) => t('gui.harness.' + key, args)

export function RunChatStatus() {
  const session = useSyncExternalStore(onChange, current)
  const module = useSyncExternalStore(page.subscribe, page.get)
  const job = /^tui:harness-([0-9a-f]{32})$/.exec(session ?? '')?.[1]
  return job && !module ? <RunCard key={job} job={job} /> : null
}

function RunCard({ job }: { job: string }) {
  const [revision, setRevision] = useState(0)
  const [pending, setPending] = useState(false)
  const [problem, setProblem] = useState('')
  const [chat, setChat] = useState<HarnessCoachReadResult>()
  const [readError, setReadError] = useState('')
  const { data, error } = useHistory(true, revision)
  const run = data?.runs.find(r => r.id === job)
  const active = !run || isRunning(run)
  useEffect(() => {
    let disposed = false
    let timer: ReturnType<typeof setTimeout>
    async function refresh() {
      try {
        const result = await readCoach(job)
        if (!disposed) { setChat(result); setReadError('') }
      } catch (e) { if (!disposed) setReadError(String(e)) }
      finally { if (!disposed && active) timer = setTimeout(() => void refresh(), 3000) }
    }
    void refresh()
    return () => { disposed = true; clearTimeout(timer) }
  }, [job, active])

  const [prefix, setPrefix] = useState('')
  const [goalEdit, setGoalEdit] = useState<{ round: number; text: string } | null>(null)
  const [dock, setDock] = useState<HTMLElement | null>(null)
  const goals = chat?.messages.filter(m => m.kind === 'goal') ?? []
  const effective = goals.filter(m => m.read_round).at(-1)?.text || run?.optimization_goal
  const queuedGoal = goals.filter(m => !m.read_round).at(-1)
  useEffect(() => {
    if (run && !error) observe('tui:harness-' + job, msg(statusKey(run)) +
      (run.progress?.round_index || run.rounds ? ' · ' + msg('numbered_round', { n: run.progress?.round_index || run.rounds }) : ''))
  }, [job, run, error])
  useEffect(() => {
    const ta = field()
    setDock(document.getElementById('harness-purpose'))
    if (!ta) return
    const prefixes = Object.values(catalog.ui['gui.harness.direction_prefix'])
    const sync = () => setPrefix(prefixes.find(p => ta.value.trimStart().toLowerCase().startsWith(p.toLowerCase())) || '')
    sync()
    ta.addEventListener('composer-paint', sync)
    ta.addEventListener('input', sync)
    return () => { ta.removeEventListener('composer-paint', sync); ta.removeEventListener('input', sync) }
  }, [job])
  async function saveGoal() {
    if (!goalEdit) return
    setPending(true); setProblem('')
    try { setChat(await changeGoal(job, goalEdit.text.trim(), goalEdit.round)); setGoalEdit(null) }
    catch (e) { setProblem(String(e)) }
    finally { setPending(false) }
  }
  function cancelDirection() {
    const ta = field()
    if (ta && prefix) {
      ta.value = ta.value.trimStart().slice(prefix.length).trimStart()
      setPrefix(''); fieldInput(); ta.focus()
    }
  }
  function direction() {
    const ta = field()
    if (!ta) return
    const prefix = msg('direction_prefix')
    if (!Object.values(catalog.ui['gui.harness.direction_prefix']).some(p => ta.value.trimStart().toLowerCase().startsWith(p.toLowerCase()))) ta.value = prefix + ' ' + ta.value
    setPrefix(prefix)
    fieldInput(); ta.focus()
  }
  async function replay() {
    setPending(true); setProblem('')
    try { await tryPackage(job); setRevision(v => v + 1) }
    catch (e) { setProblem(String(e)) }
    finally { setPending(false) }
  }
  const round = run?.progress?.round_index ?? run?.rounds
  const directions = chat?.messages.filter(m => m.kind === 'direction')
  return <section className="harness-chat-status" aria-label={msg('run_details')}>
    <details><summary><strong>Harness</strong> · {run ? msg(statusKey(run)) : msg('loading_run')}
      {round ? ' · ' + msg('numbered_round', { n: round }) : ''}</summary>
      {run && <RunOverview run={run} busy={pending || Boolean(data?.runs.some(isRunning))} replay={() => void replay()} />}
      {!!run?.timeline?.length && <details><summary>{msg('milestones')}</summary><ol>{run.timeline.map((e, i) => <li key={i}>
        {new Date(e.at * 1000).toLocaleTimeString()} · {e.round_index ? msg('numbered_round', { n: e.round_index }) + ' · ' : ''}
        {msg(run.dataset === 'files' && ['editing', 'evaluating'].includes(e.phase) ? 'file_' + e.phase : e.phase)}</li>)}</ol></details>}
      {!!directions?.length && <ul>{directions.map(m => <li key={m.id}>{m.text} · {m.read_round ? msg('was_read', { n: m.read_round })
        : active && run?.phase !== 'trying' ? msg('queued', { n: m.target_round }) : msg('unread')}</li>)}</ul>}
    </details>
    {run && <RunActivity key={job} run={run} workerBusy={Boolean(data?.runs.some(isRunning))} refresh={() => setRevision(v => v + 1)} />}
    {dock && createPortal(<div className="harness-purpose">
      <span>{prefix ? (chat?.next_round ? msg('purpose_edit', { n: chat.next_round }) : msg('purpose_unavailable')) : msg('purpose_question')}</span>
      {prefix && <button type="button" className="mini ghost" onClick={cancelDirection}>{msg('cancel_requirement')}</button>}
    </div>, dock)}
    {effective && <p>{msg('current_goal', { goal: effective })}</p>}
    {queuedGoal && <p>{msg('pending_goal', { n: queuedGoal.target_round, goal: queuedGoal.text })}</p>}
    {chat?.next_round && <button type="button" className="mini" onClick={() =>
      setGoalEdit({ round: chat.next_round!, text: queuedGoal?.text || effective || '' })}>{msg('edit_goal')}</button>}
    {goalEdit && <form className="harness-form" onSubmit={e => { e.preventDefault(); void saveGoal() }}>
      <label>{msg('goal_for', { n: goalEdit.round })}<textarea required maxLength={4000} value={goalEdit.text}
        onChange={e => setGoalEdit({ ...goalEdit, text: e.target.value })} /></label>
      <button type="submit" className="mini go" disabled={pending || !goalEdit.text.trim() || chat?.next_round !== goalEdit.round}>{msg('save_goal')}</button>
      <button type="button" className="mini" onClick={() => setGoalEdit(null)}>{msg('cancel')}</button>
    </form>}
    {active && chat?.next_round && <button className="mini" onClick={direction}>{msg('direction')} · {msg('numbered_round', { n: chat.next_round })}</button>}
    {(error || readError || problem) && <p role="alert">{error || readError || problem}</p>}
  </section>
}
