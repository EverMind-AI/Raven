import { ArrowDown01Icon, BubbleChatIcon, PencilEdit02Icon } from '@hugeicons/core-free-icons'
import { useEffect, useId, useState, useSyncExternalStore } from 'react'
import { createPortal } from 'react-dom'

import catalog from '../../../../i18n/messages.json'
import { AgentsGlyph, Icon } from '../../components/Icon'
import { t } from '../../i18n/t'
import { observe } from '../../lib/harnessRecovery'
import { current, onChange } from '../../lib/session'
import * as page from '../../state/page'
import { HarnessActions } from './HarnessActions'
import { RunActivity } from './RunActivity'
import { isRunning, RunOverview, statusKey } from './RunOverview'
import { changeGoal, readCoach, tryPackage } from './source'
import { useHistory } from './store'

import type { HarnessCoachReadResult } from '../../rpc/generated'

const msg = (key: string, args?: Record<string, unknown>) => t('gui.harness.' + key, args)

type Composer = { field: () => HTMLTextAreaElement | null; fieldInput: () => void }

export function RunChatStatus({ composer }: { composer: Composer }) {
  const session = useSyncExternalStore(onChange, current)
  const module = useSyncExternalStore(page.subscribe, page.get)
  const job = /^tui:harness-([0-9a-f]{32})$/.exec(session ?? '')?.[1]
  return job && !module ? <RunCard key={job} job={job} composer={composer} /> : null
}

function RunCard({ job, composer }: { job: string; composer: Composer }) {
  const { field, fieldInput } = composer
  const detailsId = useId()
  const [expanded, setExpanded] = useState(false)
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
  }, [job, field])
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
  const busy = pending || Boolean(data?.runs.some(isRunning))
  const round = run?.progress?.round_index ?? run?.rounds
  const directions = chat?.messages.filter(m => m.kind === 'direction')
  const phase = run ? statusKey(run) : ''
  const phaseLabel = run?.dataset === 'files' && !run.physics_mcq && !run.catalog_dataset && ['editing', 'evaluating'].includes(phase) ? 'file_' + phase : phase
  const purpose = <div className="harness-composer-tools">
    <div className="harness-purpose" data-direction={Boolean(prefix)}>
      <span className="harness-purpose-label"><Icon icon={prefix ? PencilEdit02Icon : BubbleChatIcon} size={14} />
        {prefix ? (chat?.next_round ? msg('purpose_edit', { n: chat.next_round }) : msg('purpose_unavailable')) : msg('purpose_question')}</span>
      <div className="harness-purpose-actions">
        {prefix ? <button type="button" className="mini ghost" onClick={cancelDirection}>{msg('cancel_requirement')}</button>
          : active && chat?.next_round && <button type="button" className="mini ghost" onClick={direction}>
            {msg('direction')} · {msg('numbered_round', { n: chat.next_round })}</button>}
        {chat?.next_round && <button type="button" className="mini ghost" aria-expanded={Boolean(goalEdit)} onClick={() =>
          setGoalEdit({ round: chat.next_round!, text: queuedGoal?.text || effective || '' })}>{msg('edit_goal')}</button>}
      </div>
    </div>
    {goalEdit && <form className="harness-form harness-goal-edit" onSubmit={e => { e.preventDefault(); void saveGoal() }}>
      <label>{msg('goal_for', { n: goalEdit.round })}<textarea autoFocus required rows={2} maxLength={4000} value={goalEdit.text}
        onChange={e => setGoalEdit({ ...goalEdit, text: e.target.value })} /></label>
      <div className="harness-actions"><button type="submit" className="mini go" disabled={pending || !goalEdit.text.trim() || chat?.next_round !== goalEdit.round}>{msg('save_goal')}</button>
        <button type="button" className="mini" onClick={() => setGoalEdit(null)}>{msg('cancel')}</button></div>
    </form>}
    {queuedGoal && <p className="harness-queued-goal">{msg('pending_goal', { n: queuedGoal.target_round, goal: queuedGoal.text })}</p>}
  </div>
  return <section className="harness-chat-status" aria-label={msg('run_details')}>
    <div className="harness-chat-panel">
      <button type="button" className="harness-chat-head" aria-expanded={expanded} aria-controls={detailsId} onClick={() => setExpanded(!expanded)}>
        <span className="harness-chat-brand"><AgentsGlyph size={17} /><strong>{msg('title')}</strong></span>
        <span className="harness-phase" data-state={phase} data-live={Boolean(run && active)}>{msg(phaseLabel || 'loading_run')}</span>
        {round ? <span className="harness-round-number">{msg('numbered_round', { n: round })}</span> : null}
        <span className="harness-disclosure">{msg('run_panel')}<Icon icon={ArrowDown01Icon} size={14} /></span>
      </button>
      {run && <RunActivity key={job} run={run} showReports={expanded} workerBusy={Boolean(data?.runs.some(isRunning))}
        refresh={() => setRevision(v => v + 1)} />}
      {run && <HarnessActions run={run} busy={busy} replay={() => void replay()} />}
      <div id={detailsId} hidden={!expanded} className="harness-chat-detail">
        {effective && <p>{msg('current_goal', { goal: effective })}</p>}
        {run && <RunOverview run={run} showActions={false} busy={busy} replay={() => void replay()} />}
        {!!run?.timeline?.length && <details><summary>{msg('milestones')}</summary><ol className="harness-milestones">{run.timeline.map((e, i) => <li key={i}>
          <time>{new Date(e.at * 1000).toLocaleTimeString()}</time><span>{e.round_index ? msg('numbered_round', { n: e.round_index }) + ' · ' : ''}
          {msg(run.dataset === 'files' && !run.physics_mcq && !run.catalog_dataset && ['editing', 'evaluating'].includes(e.phase) ? 'file_' + e.phase : e.phase)}</span></li>)}</ol></details>}
        {!!directions?.length && <ul>{directions.map(m => <li key={m.id}>{m.text} · {m.read_round ? msg('was_read', { n: m.read_round })
          : active && run?.phase !== 'trying' ? msg('queued', { n: m.target_round }) : msg('unread')}</li>)}</ul>}
      </div>
      {(error || readError || problem) && <p role="alert">{error || readError || problem}</p>}
    </div>
    {dock ? createPortal(purpose, dock) : purpose}
  </section>
}
