// @vitest-environment happy-dom
/* Exercise both dataset sources and the two independent model selections. */
import { cleanup, fireEvent, render, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { resetTranslator, setTranslator } from '../../i18n/t'
import * as page from '../../state/page'
import { inspectFile } from './DatasetDetails'
import { HarnessApp } from './HarnessPage'
import { RunOverview } from './RunOverview'
import { downloadDataset, generate, installAgent, inspectRun, openRunChat, uploadDataset } from './source'

import type { HarnessRun } from './types'

const runs: HarnessRun[] = []
const chemistry = { id: 'science_chemistry', filename: 'molecular_weights_to_formula.jsonl', bytes: 8814,
  development: 10, heldout: 5, ready: false }
const redox = { ...chemistry, id: 'science_chemistry.redox_potential', filename: 'redox_potential.jsonl', development: 5, heldout: 3 }
const catalog = [chemistry, redox]
vi.mock('./store', () => ({ useHistory: () => ({ data: { setup: '', catalog, models: ['custom/editor', 'custom/runner'], runs }, error: '' }) }))
vi.mock('./source', () => ({ downloadDataset: vi.fn(), generate: vi.fn().mockResolvedValue({ id: 'new-run' }),
  installAgent: vi.fn(), inspectRun: vi.fn(async () => ({ rounds: [] })), previewGoal: vi.fn(), readCoach: vi.fn().mockResolvedValue({ messages: [], next_round: 2 }), openRunChat: vi.fn(), tryPackage: vi.fn(), uploadDataset: vi.fn().mockResolvedValue(['uploads/raw.unknown']) }))

afterEach(() => { cleanup(); sessionStorage.clear(); runs.length = 0; chemistry.ready = false; redox.ready = false; resetTranslator(); vi.clearAllMocks() })

it('sends the original files, goal, round limit and selected roles', async () => {
  setTranslator(key => key)
  const form = render(<HarnessApp />)
  fireEvent.click(form.getByRole('button', { name: 'gui.harness.weak_model' }))
  const picker = form.getByRole('dialog')
  fireEvent.click(within(picker).getByRole('button', { name: /custom\/runner/ }))
  const file = new File([new Uint8Array([255, 0, 7])], 'raw.unknown')
  fireEvent.change(form.getByLabelText('gui.harness.inputs'), { target: { files: [file] } })
  fireEvent.change(form.getByLabelText('gui.harness.goal'), { target: { value: 'Inspect records' } })
  fireEvent.click(form.getByText('gui.harness.start'))
  await waitFor(() => expect(generate).toHaveBeenCalledWith({
    strong_model: 'custom/editor', weak_model: 'custom/runner', mode: 'standard',
    files: ['uploads/raw.unknown'], goal: 'Inspect records', max_rounds: 1,
  }))
  expect(uploadDataset).toHaveBeenCalledWith([file])
})

it('retains AppWorld quick trial', async () => {
  setTranslator(key => key)
  const form = render(<HarnessApp />)
  fireEvent.change(form.getByLabelText('gui.harness.dataset'), { target: { value: 'appworld' } })
  fireEvent.click(form.getByText('gui.harness.start'))
  await waitFor(() => expect(generate).toHaveBeenCalledWith({
    strong_model: 'custom/editor', weak_model: 'custom/editor', mode: 'smoke', tasks: [],
  }))
})

it('keeps completed baseline results visible when an editor fails', () => {
  const { getByText } = render(<RunOverview run={{
    id: 'deadbeef', created: 1000, finished: 1050, phase: 'failed', model: 'custom', mode: 'standard',
    strong_model: 'custom/editor', weak_model: 'custom/runner', train: ['a', 'b'], dev: ['c'],
    error: 'CAHO failed', progress: { stage: 'editing', updated: 1050, baseline_valid: 2, baseline_score: 1,
      round_index: 1, pool_size: 1, missing_dependency: 'pydantic' },
  }} busy={false} replay={() => undefined} />)
  expect(getByText('100%')).toBeTruthy()
  expect(getByText('1 / 2')).toBeTruthy()
  expect(getByText(/During this run.*pydantic/)).toBeTruthy()
  expect(getByText('No result yet')).toBeTruthy()
})

it('keeps a previous failure in collapsed history while the worker is idle', () => {
  const previous: HarnessRun = { id: 'aabbccdd', created: 1000, finished: 1050, phase: 'failed', model: 'custom',
    mode: 'standard', strong_model: 'custom/editor', weak_model: 'custom/runner', train: [], dev: [],
    error: 'CAHO failed', progress: { stage: 'editing', missing_dependency: 'pydantic' } }
  runs.push(previous)
  const form = render(<HarnessApp />)
  expect(form.getByText('No runs in progress')).toBeTruthy()
  const record = form.container.querySelector<HTMLDetailsElement>('details.harness-history')
  expect(record?.open).toBe(false)
  expect(record?.querySelector('summary')?.textContent).toContain('aabbccdd')
  runs.push({ ...previous, id: '11223344', phase: 'preparing', finished: undefined, error: undefined, progress: undefined })
  form.rerender(<HarnessApp />)
  expect(form.queryByText('No runs in progress')).toBeNull()
  expect(form.getByText(/Current run.*11223344/)).toBeTruthy()
  expect(form.container.querySelectorAll('details.harness-history')).toHaveLength(1)
})


it('opens the native chat on generation and from a historic run', async () => {
  const form = render(<HarnessApp />)
  fireEvent.change(form.getByLabelText('Data source'), { target: { value: 'appworld' } })
  fireEvent.click(form.getByText('Start generation'))
  await waitFor(() => expect(openRunChat).toHaveBeenCalledWith({ id: 'new-run' }))
  runs.push({ id: 'older', phase: 'done', model: 'custom', mode: 'standard', created: 1,
    strong_model: 'editor', weak_model: 'runner', train: [], dev: [] })
  form.rerender(<HarnessApp />)
  fireEvent.click(form.getByText('Open run conversation'))
  await waitFor(() => expect(openRunChat).toHaveBeenCalledWith('older'))
})

it('counts logical records without turning file counts into task counts', async () => {
  expect(await inspectFile(new File(['name,value\n"a\nb",1\n'], 'sample.csv'))).toEqual({ key: 'table_records', n: 2 })
  expect(await inspectFile(new File(['{"a":1}\n\n{"a":2}'], 'rows.jsonl'))).toEqual({ key: 'records', n: 2 })
  expect(await inspectFile(new File(['{"questions":[1,2,3]}'], 'tasks.json'))).toEqual({ key: 'task_entries', n: 3 })
  expect(await inspectFile(new File(['broken'], 'data.json'))).toBeUndefined()
})

it('keeps the original goal until the user adopts Coach’s wording', async () => {
  const { previewGoal } = await import('./source')
  vi.mocked(previewGoal).mockResolvedValue({ goal: 'Count distinct serial numbers.' })
  const form = render(<HarnessApp />)
  fireEvent.change(form.getByLabelText('Data source'), { target: { value: 'appworld' } })
  const goal = form.getByLabelText('Goal') as HTMLTextAreaElement
  fireEvent.change(goal, { target: { value: 'Avoid duplicates.' } })
  fireEvent.click(form.getByText('Ask Coach to restate the goal'))
  expect(await form.findByText('Count distinct serial numbers.')).toBeTruthy()
  expect(goal.value).toBe('Avoid duplicates.')
  fireEvent.click(form.getByText('Use this wording'))
  expect(goal.value).toBe('Count distinct serial numbers.')
  fireEvent.click(form.getByText('Start generation'))
  await waitFor(() => expect(generate).toHaveBeenCalledWith(expect.objectContaining({ optimization_goal: goal.value })))
})


it('keeps a stopped generation out of current runs and shows the last working stage', () => {
  const stopped: HarnessRun = { id: '4512b1bc', phase: 'stopped', model: 'custom', mode: 'smoke',
    created: 1000, finished: 1131, strong_model: 'editor', weak_model: 'runner', train: [], dev: [],
    progress: { stage: 'stopped' }, timeline: [{ phase: 'analyzing', at: 1050 }, { phase: 'stopped', at: 1131 }] }
  runs.push(stopped)
  const ui = render(<HarnessApp />)
  expect(ui.getByText('No runs in progress')).toBeTruthy()
  expect(ui.getByText('Elapsed 2m 11s')).toBeTruthy()
  expect(ui.getByText('Stopped during').parentElement?.textContent).toContain('Analyzing failures')
  expect(ui.queryByText('Running')).toBeNull()
  runs[0] = { ...stopped, phase: 'analyzing', error: 'Stopped at user request' }
  ui.rerender(<HarnessApp />)
  expect(ui.getByText('No runs in progress')).toBeTruthy()
  expect(ui.queryByText('Running')).toBeNull()
})

it('exposes pause on the workbench and starting versions in an expanded history row', async () => {
  const fixture: HarnessRun = { id: 'history', created: 100, phase: 'done', model: 'custom',
    mode: 'standard', train: [], dev: [], strong_model: 'editor', weak_model: 'worker' }
  const report = { index: 1, outcome: 'retained', candidates: 1, version: 'H_0', examples: [] }
  vi.mocked(inspectRun).mockResolvedValue({ rounds: [report, { ...report, index: 2 }] })
  runs.push(fixture, { ...fixture, id: 'live', phase: 'editing', controls: true })
  const view = vi.spyOn(page, 'get').mockReturnValue('harnessPage')
  try {
    const ui = render(<HarnessApp />)
    expect(ui.getByRole('button', { name: 'Pause generation' })).toBeTruthy()
    expect(ui.getByRole('button', { name: 'Stop now' })).toBeTruthy()
    const history = ui.container.querySelector<HTMLDetailsElement>('.harness-history')!
    fireEvent.click(history.querySelector('summary')!)
    await waitFor(() => expect(within(history).getByText('Continue from a round')).toBeTruthy())
    fireEvent.click(within(history).getByText('Continue from a round'))
    expect(within(history).getByLabelText<HTMLSelectElement>('Starting version').options.length).toBe(2)
  } finally { view.mockRestore() }
})


it('shows applicable advanced settings for each source and lets a quick trial switch presets', async () => {
  const form = render(<HarnessApp />)
  fireEvent.click(form.getByText('Advanced settings'))
  expect(form.getByRole('spinbutton', { name: 'Maximum model turns per file task' })).toBeTruthy()
  fireEvent.change(form.getByLabelText('Data source'), { target: { value: 'appworld' } })
  expect(form.getByText(/Quick trial uses one round/)).toBeTruthy()
  fireEvent.click(form.getByRole('button', { name: 'Switch to standard evaluation' }))
  expect(generate).not.toHaveBeenCalled()
  const candidates = form.getByRole('spinbutton', { name: 'Maximum candidate edits per round' })
  fireEvent.change(candidates, { target: { value: '1' } })
  expect((form.getByLabelText('Repair targets per round') as HTMLInputElement).value).toBe('1')
  fireEvent.change(candidates, { target: { value: '4' } })
  fireEvent.change(form.getByLabelText('Maximum simultaneous tasks'), { target: { value: '2' } })
  fireEvent.change(form.getByLabelText('Task timeout (seconds)'), { target: { value: '600' } })
  fireEvent.change(form.getByLabelText('Repair targets per round'), { target: { value: '2' } })
  fireEvent.change(form.getByLabelText('Rounds between retests'), { target: { value: '1' } })
  fireEvent.change(form.getByLabelText('Trials per task on retest rounds'), { target: { value: '4' } })
  expect(form.getByText('Planned retest rounds: 1, 2. Trials per task: 4.')).toBeTruthy()
  fireEvent.click(form.getByText('Start generation'))
  await waitFor(() => expect(generate).toHaveBeenCalledWith(expect.objectContaining({ mode: 'standard', max_rounds: 2, candidates: 4,
    evaluation: { concurrency: 2, task_timeout_s: 600, repair_targets_per_round: 2, retest_interval: 1, retest_trials: 4 } })))
})

it('adds a completed Harness to Connections, and restores its installed state from history', async () => {
  const run: HarnessRun = { id: 'generated', mode: 'standard', model: 'custom', phase: 'done',
    train: [], dev: [], created: 1, strong_model: 'editor', weak_model: 'worker', sha256: 'digest' }
  vi.mocked(installAgent).mockRejectedValueOnce(new Error('Package checksum mismatch'))
    .mockResolvedValueOnce({ name: 'dataset-example' })
  const ui = render(<RunOverview run={run} busy={false} replay={() => {}} />)
  fireEvent.click(ui.getByText('Add as a Rook'))
  await ui.findByText('Package checksum mismatch')
  fireEvent.click(ui.getByText('Add as a Rook'))
  expect(await ui.findByText('Rook “dataset-example” added to Raven')).toBeTruthy()
  expect(installAgent).toHaveBeenCalledWith(run.id)
  ui.rerender(<RunOverview run={{...run, installed_agent: 'dataset-example'}} busy={false} replay={() => {}} />)
  expect(ui.getByText('View in Connections')).toBeTruthy()
  expect(ui.queryByText('Add as a Rook')).toBeNull()
})

it('starts graded physics with the selected CSV and model roles', async () => {
  setTranslator(key => key)
  const form = render(<HarnessApp />)
  fireEvent.change(form.getByLabelText('gui.harness.dataset'), { target: { value: 'physics' } })
  const file = new File(['questions'], 'multiple_choice.csv')
  fireEvent.change(form.getByLabelText('gui.harness.physics_inputs'), { target: { files: [file] } })
  fireEvent.change(form.getByLabelText('gui.harness.goal'), { target: { value: 'Solve the questions' } })
  fireEvent.click(form.getByText('gui.harness.start'))
  await waitFor(() => expect(generate).toHaveBeenCalledWith(expect.objectContaining({
    mode: 'standard', physics_mcq: true, goal: 'Solve the questions',
    strong_model: 'custom/editor', weak_model: 'custom/editor',
  })))
  expect(uploadDataset).toHaveBeenCalledWith([file])
})

it('retries a download and starts a cached science track without an upload or a model-written goal', async () => {
  vi.mocked(downloadDataset).mockRejectedValueOnce(new Error('Checksum mismatch')).mockImplementationOnce(async () => {
    chemistry.ready = true
    return chemistry
  })
  const form = render(<HarnessApp />)
  fireEvent.change(form.getByLabelText('Data source'), { target: { value: 'science_chemistry' } })
  const start = form.getByRole('button', { name: 'Start generation' }) as HTMLButtonElement
  expect(start.disabled).toBe(true)
  expect(form.getByText('10 development questions · 5 held-out questions')).toBeTruthy()
  fireEvent.click(form.getByRole('button', { name: 'Download task file to Raven' }))
  expect(await form.findByRole('alert')).toHaveProperty('textContent', 'Error: Checksum mismatch')
  fireEvent.click(form.getByRole('button', { name: 'Download task file to Raven' }))
  await form.findByText('Downloaded and verified')
  expect(downloadDataset).toHaveBeenCalledWith('science_chemistry')
  fireEvent.click(start)
  await waitFor(() => expect(generate).toHaveBeenCalledWith({
    catalog_dataset: 'science_chemistry', strong_model: 'custom/editor', weak_model: 'custom/editor',
    mode: 'standard', goal: '', max_rounds: 1,
  }))
  expect(uploadDataset).not.toHaveBeenCalled()
})

it('downloads and launches the chosen task within a subject independently of its sibling', async () => {
  chemistry.ready = true
  vi.mocked(downloadDataset).mockImplementationOnce(async () => {
    redox.ready = true
    return redox
  })
  const form = render(<HarnessApp />)
  fireEvent.change(form.getByLabelText('Data source'), { target: { value: chemistry.id } })
  expect(form.getByText('Downloaded and verified')).toBeTruthy()
  fireEvent.change(form.getByLabelText('Task'), { target: { value: redox.id } })
  expect(form.getByText(redox.filename)).toBeTruthy()
  const start = form.getByRole('button', { name: 'Start generation' }) as HTMLButtonElement
  expect(start.disabled).toBe(true)
  fireEvent.click(form.getByRole('button', { name: 'Download task file to Raven' }))
  await form.findByText('Downloaded and verified')
  fireEvent.click(start)
  await waitFor(() => expect(generate).toHaveBeenCalledWith(expect.objectContaining({ catalog_dataset: redox.id })))
  expect(downloadDataset).toHaveBeenCalledWith(redox.id)
})
