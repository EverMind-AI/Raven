/* The current run and its observed milestones, including partially completed runs. */
import { Fragment } from 'react'

import { t } from '../../i18n/t'
import { evaluationFields } from './evaluation'
import { HarnessActions } from './HarnessActions'
import { isRunning, lastWorkingStage, statusKey } from './runState'
export { isRunning, statusKey } from './runState'

import type { HarnessRun } from './types'
import type { ReactNode } from 'react'

const msg = (key: string, args?: Record<string, unknown>) => t('gui.harness.' + key, args)
const pct = (score: number) => Math.round(score * 1000) / 10 + '%'
export const runName = (r: HarnessRun) => r.catalog_dataset ? msg(r.catalog_dataset.split('.')[0] ?? r.catalog_dataset) + ' · ' + msg(r.catalog_dataset + '_task')
  : r.dataset === 'files' ? r.goal || msg('files') : 'AppWorld · ' + msg(r.mode)
const clock = (seconds: number) => new Date(seconds * 1000).toLocaleTimeString()
const duration = (seconds: number) => seconds < 60 ? msg('seconds', { n: seconds })
  : msg('minutes', { m: Math.floor(seconds / 60), s: seconds % 60 })

export function RunOverview({ run: r, busy, replay, children, showActions = true }: { run: HarnessRun; busy: boolean; replay: () => void; children?: ReactNode; showActions?: boolean }) {
  const running = isRunning(r)
  const evaluation = r.evaluation
  const custom = r.dataset === 'files' && !r.physics_mcq && !r.catalog_dataset
  const p = r.progress
  const replaying = r.phase === 'trying' || p?.stage === 'trying'
  const state = statusKey(r)
  const stage = running ? r.phase : lastWorkingStage(r)
  const limit = r.max_rounds ?? (r.mode === 'standard' ? 2 : 1)
  const round = r.dataset === 'files' ? r.rounds : p?.round_index ?? r.rounds
  const score = r.baseline ?? p?.baseline_score
  const valid = r.valid ?? p?.baseline_valid
  const started = r.attempt_started ?? r.created
  const last = p?.updated ?? r.finished
  const end = running ? Date.now() / 1000 : r.finished ?? last
  const elapsed = end === undefined ? undefined : Math.max(0, Math.floor(end - started))
  const fileStage = custom && (stage === 'editing' || stage === 'evaluating')
  const stageName = stage ? msg(fileStage ? 'file_' + stage : stage) : ''
  const steps = custom ? ['file_iterate', 'package_step'] : ['measure', 'iterate', 'package_step']
  const reached = r.sha256 ? 'package_step' : stage === 'preparing' ? undefined
    : custom ? 'file_iterate' : stage === 'baseline' ? 'measure' : stage ? 'iterate' : undefined
  return <article className="harness-overview">
    <header className="harness-run-head">
      <div><small>{msg(running ? 'current_run' : 'run_result')} · {r.id.slice(0, 8)}</small><h3>{runName(r)}</h3></div>
      <span data-state={state} data-live={running} data-error={Boolean(r.error && state !== 'stopped')} className="harness-state harness-phase" role="status">
        {msg(running ? 'running' : statusKey(r))}
      </span>
    </header>
    {children}
    <div className="harness-run-time">
      <span>{msg('started', { at: new Date(started * 1000).toLocaleString() })}</span>
      {elapsed !== undefined && <span>{msg('elapsed', { time: duration(elapsed) })}</span>}
      {last !== undefined && <span>{msg('activity', { at: clock(last) })}</span>}
    </div>
    {stageName && (running || r.error || state === 'stopped' || state === 'paused') && <p className="harness-stage" aria-live="polite">
      <strong>{msg(state === 'stopped' ? 'stopped_stage' : state === 'paused' ? 'paused_stage' : r.error && !running ? 'failed_stage' : 'current_stage')}</strong> {stageName}
    </p>}
    {!replaying && <ol className="harness-steps" aria-label={msg('workflow')}>
      {steps.map(step => <li key={step} aria-current={step === reached ? 'step' : undefined}>{msg(step)}</li>)}
    </ol>}
    <dl className="harness-metrics">
      <div><dt>{msg('run_round')}</dt><dd>{round === undefined ? msg('round_plan', { n: limit }) : round + ' / ' + limit}</dd></div>
      {custom ? <div><dt>{msg('inputs')}</dt><dd>{r.files?.length ?? 0}</dd></div> : <>
        <div><dt>{msg('training')}</dt><dd>{r.train.length}</dd></div>
        <div><dt>{msg('baseline_score')}</dt><dd>{score !== undefined ? pct(score) : msg('unreported')}</dd>
          {valid !== undefined ? <small>{msg('valid_trials', { n: valid })}</small> : p?.baseline_trials !== undefined &&
            <small>{msg('baseline_count', { count: p.baseline_trials, total: r.train.length })}</small>}</div>
        <div><dt>{msg('heldout_score')}</dt><dd>{r.heldout !== undefined ? pct(r.heldout) : msg(r.dev.length ? 'unreported' : 'not_planned')}</dd>
          {r.dev.length > 0 && <small>{msg('heldout_count', { n: r.dev.length })}</small>}</div>
      </>}
    </dl>
    {!!p?.round_scores?.length && <div>{p.round_scores.map(row => <p key={row.round_index}>
      {msg('round_score', { n: row.round_index, score: pct(row.score) })}</p>)}</div>}
    {p?.pool_size !== undefined && <p>{msg('verified_cases', { n: p.pool_size })}</p>}
    {r.error && statusKey(r) !== 'stopped' && <div className="harness-failure">
      {p?.missing_dependency ? <><strong>{msg('editor_dependency', { name: p.missing_dependency })}</strong>
        <details><summary>{msg('diagnostics')}</summary><pre>{r.error}</pre></details></> : <p>{r.error}</p>}
    </div>}
    {r.output && <details><summary>{msg('output')}</summary><pre>{r.output}</pre></details>}
    {r.sha256 && !custom && <p><strong>{msg(r.selected === r.base ? 'retained' : 'promoted')}</strong>
      {r.score !== undefined && ' · ' + msg('final_score') + ' ' + pct(r.score)}</p>}
    <details className="harness-config"><summary>{msg('run_details')}</summary>
      <dl><dt>{msg('strong_model')}</dt><dd>{r.strong_model}</dd><dt>{msg('weak_model')}</dt><dd>{r.weak_model}</dd></dl>
      {r.optimization_goal && <p>{msg('objective')} · {r.optimization_goal}</p>}
      {r.candidates != null && <p>{msg('candidate_limit')} · {r.candidates}</p>}
      {evaluation && <dl>{evaluationFields.map(({ key }) => <Fragment key={key}>
        <dt>{msg(key)}</dt><dd>{evaluation[key]}</dd>
      </Fragment>)}</dl>}
      {r.tool_iterations != null && <p>{msg('tool_limit')} · {r.tool_iterations}</p>}
      {r.files?.length ? <p>{r.files.map(f => f.replace(/^uploads\//, '')).join(' · ')}</p> : null}
      {r.changed?.length ? <p>{r.changed.join(', ')}</p> : null}
      {r.sha256 && <small>SHA-256 · {r.sha256}</small>}
    </details>
    {showActions && <HarnessActions run={r} busy={busy} replay={replay} />}
    {r.trial && <p>{r.trial.task} · {msg(r.trial.passed ? 'passed' : 'missed')}</p>}
  </article>
}
