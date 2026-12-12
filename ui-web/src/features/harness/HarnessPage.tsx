/* Configure, monitor, download and try generated harnesses. */
import { useState, useSyncExternalStore } from 'react'

import { ModelPicker } from '../../components/ModelPicker'
import { TwoPaneFoot, TwoPaneSection } from '../../components/TwoPane'
import { t } from '../../i18n/t'
import * as lang from '../../state/lang'
import * as page from '../../state/page'
import { isOpen, openSection, subscribeOpen } from '../../state/settings'
import { DatasetDetails } from './DatasetDetails'
import { defaultEvaluation, evaluationFields, retestRounds } from './evaluation'
import { RunActivity } from './RunActivity'
import { isRunning, RunOverview, runName, statusKey } from './RunOverview'
import { downloadDataset, generate, openRunChat, previewGoal, tryPackage, uploadDataset } from './source'
import { useHistory } from './store'

import type { HarnessRun, HarnessStartParams } from './types'
import './styles.css'

const label = (key: string) => t('gui.harness.' + key)
function RoleField({ title, value, models, pick }: {
  title: string; value: string; models: string[]; pick: (model: string) => void
}) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null)
  const groups = new Map<string, string[]>()
  for (const model of models) {
    const name = model.split('/')[0] || model
    if (!groups.has(name)) groups.set(name, [])
    groups.get(name)?.push(model)
  }
  return <div className="harness-role">
    <span>{title}</span>
    <button type="button" className="mini" aria-label={title} aria-expanded={Boolean(anchor)}
      disabled={!models.length} onClick={e => setAnchor(e.currentTarget)}>{value || '—'}</button>
    {anchor && <ModelPicker title={title} anchor={anchor} allowTyped={false} emptyNote={label('need_models')}
      providers={Array.from(groups, ([id, items]) => ({ id, name: id, models: items }))}
      current={{ model: value, provider: value.split('/')[0] || '' }} onClose={() => setAnchor(null)}
      onPick={model => { pick(model); setAnchor(null) }} />}
  </div>
}

function HistoryRun({ run, visible, busy, pending, enter, replay, refresh }: {
  run: HarnessRun; visible: boolean; busy: boolean; pending: boolean
  enter: () => void; replay: () => void; refresh: () => void
}) {
  const [expanded, setExpanded] = useState(false)
  return <details className="harness-history" onToggle={e => setExpanded(e.currentTarget.open)}>
    <summary><span className="harness-history-title">{runName(run)}</span>
      <span className="harness-phase" data-state={statusKey(run)}>{label(statusKey(run))}</span>
      <small><time>{new Date(run.created * 1000).toLocaleString()}</time><code>{run.id.slice(0, 8)}</code></small></summary>
    <button type="button" className="mini" disabled={pending} onClick={enter}>{label('open_session')}</button>
    {visible && expanded && <RunActivity run={run} workerBusy={busy} refresh={refresh} />}
    <RunOverview run={run} busy={busy} replay={replay} />
  </details>
}

export function HarnessApp() {
  const open = useSyncExternalStore(page.subscribe, page.get) === 'harnessPage'
  useSyncExternalStore(lang.subscribe, lang.get)
  const settingsOpen = useSyncExternalStore(subscribeOpen, isOpen)
  const [objective, setObjective] = useState('')
  const [proposal, setProposal] = useState<{ input: string; text: string }>()
  const [previewing, setPreviewing] = useState(false)
  const [candidates, setCandidates] = useState(3)
  const [evaluation, setEvaluation] = useState(defaultEvaluation)
  const [toolLimit, setToolLimit] = useState('')
  const [strong, setStrong] = useState('')
  const [weak, setWeak] = useState('')
  const [dataset, setDataset] = useState('files')
  const [downloading, setDownloading] = useState('')
  const [mode, setMode] = useState<HarnessStartParams['mode']>('smoke')
  const [files, setFiles] = useState<File[]>([])
  const [goal, setGoal] = useState('')
  const [ids, setIds] = useState('')
  const [rounds, setRounds] = useState(1)
  const [train, setTrain] = useState(12)
  const [dev, setDev] = useState(6)
  const [revision, setRevision] = useState(0)
  const [pending, setPending] = useState(false)
  const [problem, setProblem] = useState('')
  const { data, error } = useHistory(open && !settingsOpen, revision)
  const models = data?.models ?? []
  const physics = dataset === 'physics'
  const catalog = data?.catalog ?? []
  const selected = catalog.find(item => item.id === dataset)
  const subject = dataset.split('.')[0] ?? dataset
  const subjects = [...new Set(catalog.map(item => item.id.split('.')[0] ?? item.id))]
  const subjectTasks = catalog.filter(item => item.id.split('.')[0] === subject)
  const graded = physics || Boolean(selected)
  const defaultEditor = graded ? models.find(m => m === 'tokrouter/gpt-6.2-sol' || m === 'custom/gpt-6.2-sol') : undefined
  const defaultRunner = graded ? models.find(m => m === 'deepseek/deepseek-flash') : undefined
  const strongModel = models.includes(strong) ? strong : defaultEditor ?? models[0] ?? ''
  const weakModel = models.includes(weak) ? weak : defaultRunner ?? models[0] ?? ''
  const custom = dataset !== 'appworld'
  const activeRun = data?.runs.find(isRunning)
  const historyRuns = data?.runs.filter(r => r.id !== activeRun?.id) ?? []
  const busy = pending || !data || data.runs.some(isRunning)
  const setup = custom ? '' : data?.setup
  const ready = !busy && !setup && strongModel && weakModel && (!custom || (selected ? selected.ready : files.length && goal.trim()))
  async function act(action: () => Promise<unknown>) {
    setPending(true)
    setProblem('')
    try { await action(); setRevision(v => v + 1) }
    catch (e) { setProblem(String(e)) }
    finally { setPending(false) }
  }
  const task = custom ? goal || (selected ? label(selected.id + '_task') : '') : 'AppWorld'
  const names = selected ? [selected.filename] : files.map(f => f.name)
  const previewInput = JSON.stringify([strongModel, dataset, task, objective, names])
  async function preview() {
    setPreviewing(true); setProblem('')
    try { const r = await previewGoal(strongModel, task, objective, names); setProposal({ input: previewInput, text: r.goal }) }
    catch (e) { setProblem(String(e)) }
    finally { setPreviewing(false) }
  }
  function selectPreset(next: HarnessStartParams['mode']) {
    setMode(next)
    setRounds(next === 'standard' ? 2 : 1)
  }

  function selectDataset(next: string) {
    setDataset(next)
    setFiles([])
    setProblem('')
    if (next === 'physics' || catalog.some(item => item.id === next)) {
      setMode('standard')
      setRounds(1)
    }
  }

  async function start() {
    const roles = { strong_model: strongModel, weak_model: weakModel, ...(objective.trim() ? { optimization_goal: objective.trim() } : {}) }
    if (selected) {
      const result = await generate({ ...roles, mode, catalog_dataset: selected.id, goal, max_rounds: rounds })
      await openRunChat(result)
    } else if (custom) {
      const result = await generate({ ...roles, mode: physics ? mode : 'standard', ...(physics ? { physics_mcq: true } : {}), files: await uploadDataset(files), goal, max_rounds: rounds,
        ...(!physics && toolLimit ? { tool_iterations: Number(toolLimit) } : {}) })
      await openRunChat(result)
    } else {
      const tasks = ids.trim().split(/\s+/).filter(Boolean)
      const limits = mode === 'standard' ? { max_rounds: rounds, train_limit: train, dev_limit: dev, candidates, evaluation } : {}
      await openRunChat(await generate({ ...roles, mode, tasks, ...limits }))
    }
  }
  const retests = retestRounds(rounds, evaluation.retest_interval)
  const chosen = new Set(ids.trim().split(/\s+/).filter(Boolean)).size
  return <div className="harness-workbench">
    {error && <p className="harness-refresh-error" role="alert">{label('refresh_error')} {error}</p>}
    {activeRun && <RunOverview run={activeRun} busy={busy} replay={() => void act(() => tryPackage(activeRun.id))}>
      {open && !settingsOpen && <RunActivity key={activeRun.id} run={activeRun} workerBusy={busy} refresh={() => setRevision(v => v + 1)} />}
    </RunOverview>}
    {activeRun && <button className="mini harness-enter" disabled={pending} onClick={() => void act(() => openRunChat(activeRun.id))}>{label('open_session')}</button>}
    {data && !activeRun && !error && <p className="harness-idle" role="status">{label('idle')}</p>}
    <form className="harness-form" onSubmit={e => { e.preventDefault(); if (ready) void act(start) }}>
      <h3>{label('generate')}</h3>
      <TwoPaneSection label={label('dataset')}>
        <select className="sel" aria-label={label('dataset')} value={subject} onChange={e => selectDataset(e.target.value)}>
          <option value="files">{label('files')}</option>
          {subjects.map(id => <option key={id} value={id}>{label(id)}</option>)}
          <option value="physics">{label('physics_mcq')}</option><option value="appworld">AppWorld</option>
        </select>
        {custom ? <>
          {selected ? <div className="harness-preview">
            {subjectTasks.length > 1 ? <label>{label('catalog_task')}
              <select className="sel" value={dataset} onChange={e => selectDataset(e.target.value)}>
                {subjectTasks.map(item => <option key={item.id} value={item.id}>{label(item.id + '_task')}</option>)}
              </select></label> : <strong>{label(selected.id + '_task')}</strong>}
            <p><code>{selected.filename}</code> · {Math.ceil(selected.bytes / 1024)} KiB</p>
            <p>{t('gui.harness.catalog_split', { development: selected.development, heldout: selected.heldout })}</p>
            {selected.ready ? <span role="status">{label('catalog_ready')}</span> :
              <button type="button" className="mini" disabled={Boolean(downloading)}
                onClick={() => {
                  setDownloading(selected.id)
                  void act(() => downloadDataset(selected.id)).finally(() => setDownloading(''))
                }}>{label(downloading === selected.id ? 'catalog_downloading' : 'catalog_download')}</button>}
          </div> : <>
            <label>{label(physics ? 'physics_inputs' : 'inputs')}<input type="file" accept={physics ? '.csv,.json' : undefined} multiple onChange={e => setFiles(Array.from(e.target.files ?? []))} /></label>
            <DatasetDetails files={files} />
          </>}
          <label>{label(selected ? 'catalog_goal' : 'goal')}<textarea required={!selected} rows={3} maxLength={16000} value={goal} onChange={e => setGoal(e.target.value)} /></label>
        </> : <label>{label('ids')}<textarea rows={2} value={ids} onChange={e => setIds(e.target.value)} />
          <input type="file" aria-label={label('ids')} onChange={e => {
            const file = e.target.files?.[0]
            if (file) void act(async () => setIds(await file.text()))
          }} /></label>}
        <label>{label('objective')}<textarea rows={2} maxLength={4000} placeholder={label('objective_hint')}
          value={objective} onChange={e => setObjective(e.target.value)} /></label>
        <button type="button" className="mini" disabled={previewing || !strongModel || !(task.trim() || objective.trim())}
          onClick={() => void preview()}>{label(previewing ? 'reading_goal' : 'review_goal')}</button>
        {proposal?.input === previewInput && <div className="harness-preview"><strong>{label('coach_proposal')}</strong>
          <p>{proposal.text}</p><button type="button" className="mini" onClick={() => { setObjective(proposal.text); setProposal(undefined) }}>{label('use_goal')}</button></div>}
        {!custom && data?.available && <div className="harness-preview"><strong>{t('gui.harness.available', { ...data.available })}</strong>
          <p>{t('gui.harness.planned', { train: Math.min(data.available.train, chosen || Infinity, mode === 'smoke' ? 3 : train),
            dev: mode === 'smoke' ? 0 : Math.min(data.available.dev, dev) })}</p></div>}
      </TwoPaneSection>
      <TwoPaneSection label={label('models')} act={<button className="mini ghost" type="button" onClick={() => openSection('provider')}>{label('configure')}</button>}>
        <RoleField title={label('strong_model')} value={strongModel} models={models} pick={setStrong} />
        <RoleField title={label('weak_model')} value={weakModel} models={models} pick={setWeak} />
        {!models.length && data && <small>{label('need_models')}</small>}
      </TwoPaneSection>
      <TwoPaneSection label={label('settings')}>
        {(!custom || graded) && <label>{label('preset')}<select className="sel" value={mode} onChange={e => selectPreset(e.target.value as typeof mode)}><option value="smoke">{label('smoke')}</option><option value="standard">{label('standard')}</option></select></label>}
        {((custom && !graded) || mode === 'standard') && <label>{label('round_limit')}<input required type="number" min={1} max={50} value={rounds || ''} onChange={e => setRounds(Number(e.target.value))} /></label>}
        {!custom && mode === 'standard' && <div className="harness-limits">
          <label>{label('train_limit')}<input required type="number" min={1} value={train || ''} onChange={e => setTrain(Number(e.target.value))} /></label>
          <label>{label('dev_limit')}<input required type="number" min={0} value={dev} onChange={e => setDev(Number(e.target.value))} /></label>
        </div>}
        <details className="harness-advanced"><summary>{label('advanced')}</summary>
          {!custom && mode === 'smoke' && <>
            <p>{label('quick_limits')}</p>
            <button type="button" className="mini" onClick={() => selectPreset('standard')}>{label('switch_standard')}</button>
          </>}
          {custom && !graded && <label>{label('tool_limit')}<input type="number" min={2} max={200} placeholder={label('provider_default')} value={toolLimit} onChange={e => setToolLimit(e.target.value)} /></label>}
          {!custom && mode === 'standard' && <div className="harness-limits">
            <label>{label('candidate_limit')}<input required type="number" min={1} max={8} value={candidates || ''}
              onChange={e => {
                const count = Number(e.target.value)
                setCandidates(count)
                if (count >= 1 && evaluation.repair_targets_per_round > count) {
                  setEvaluation({ ...evaluation, repair_targets_per_round: count })
                }
              }} /></label>
            {evaluationFields.map(({ key, max }) => <label key={key}>{label(key)}
              <input required type="number" min={1} max={key === 'repair_targets_per_round' ? candidates : max}
                value={evaluation[key] || ''} onChange={e => setEvaluation({ ...evaluation, [key]: Number(e.target.value) })} />
            </label>)}
          </div>}
        </details>
        {!custom && mode === 'standard' && retests.length > 0 && evaluation.retest_trials >= 1 && evaluation.retest_trials <= 10 &&
          <p className="harness-retest-plan">{t('gui.harness.retest_plan', { rounds: retests.join(', '), trials: evaluation.retest_trials })}</p>}
        {!custom && mode === 'smoke' && !data?.available && <small>{t('gui.harness.plan', { count: 3, rounds: 1, dev: 0 })}</small>}
      </TwoPaneSection>
      <TwoPaneFoot><button className="mini go" disabled={!ready}>{label(pending ? 'preparing' : 'start')}</button></TwoPaneFoot>
      {(problem || setup) && <p role="alert">{problem || setup}</p>}
    </form>
    <section className="harness-runs"><h3>{label('runs')}</h3>
      {data && !historyRuns.length && <p>{label(activeRun ? 'no_earlier' : 'empty')}</p>}
      {historyRuns.map(r => <HistoryRun key={r.id} run={r} visible={open && !settingsOpen} busy={busy} pending={pending}
        enter={() => void act(() => openRunChat(r.id))} replay={() => void act(() => tryPackage(r.id))}
        refresh={() => setRevision(v => v + 1)} />)}
    </section>
  </div>
}
