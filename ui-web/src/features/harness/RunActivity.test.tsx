// @vitest-environment happy-dom
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import * as confirm from '../../state/confirm'
import { RunActivity } from './RunActivity'
import { controlRun, forkRun, inspectRun, openRunChat } from './source'

import type { HarnessRun } from '../../rpc/generated'

vi.mock('./source', () => ({ inspectRun: vi.fn(), controlRun: vi.fn(), forkRun: vi.fn(), openRunChat: vi.fn(), startSample: vi.fn(async () => ({ id: 'sample' })), uploadDataset: vi.fn(async () => []) }))
const run: HarnessRun = { id: 'job', phase: 'editing', model: 'custom', mode: 'standard', controls: true,
  created: 1, train: ['a'], dev: [], strong_model: 's', weak_model: 'w', max_rounds: 3 }
const report = { index: 1, outcome: 'retained', candidates: 2, version: 'H_0', before: .5, after: .5,
  examples: [{ task: 'a', result: 'previous_fail', before: '0/1' }] }
afterEach(() => { cleanup(); confirm.answer(false); vi.clearAllMocks() })

it('reports no gain and waits for confirmation before pausing or stopping', async () => {
  vi.mocked(inspectRun).mockResolvedValue({ rounds: [report], eta: { low: 5, high: 15, basis: 'observed' } })
  const ui = render(<RunActivity run={run} workerBusy refresh={() => {}} />)
  await waitFor(() => expect(ui.getByText(/Kept H_0/)).toBeTruthy())
  expect(ui.getByText(/5–15 min/)).toBeTruthy()
  expect(ui.getByText(/Unchanged/)).toBeTruthy()
  fireEvent.click(ui.getByText('Pause generation'))
  expect(controlRun).not.toHaveBeenCalled()
  confirm.answer(false)
  fireEvent.click(ui.getByText('Stop now'))
  expect(controlRun).not.toHaveBeenCalled()
  confirm.answer(true)
  await waitFor(() => expect(controlRun).toHaveBeenCalledWith('job', 'stop'))
})

it('offers the selected earlier version as a new run and resumes a paused run by id', async () => {
  vi.mocked(inspectRun).mockResolvedValue({ rounds: [report, { ...report, index: 2, version: 'H_2' }] })
  vi.mocked(forkRun).mockResolvedValue({ id: 'child' })
  const ui = render(<RunActivity run={{ ...run, phase: 'paused' }} workerBusy={false} refresh={() => {}} />)
  await waitFor(() => expect(ui.getByLabelText('Starting version')).toBeTruthy())
  fireEvent.change(ui.getByLabelText('Starting version'), { target: { value: '1' } })
  fireEvent.click(ui.getByText('Start a new run from this version'))
  await waitFor(() => expect(openRunChat).toHaveBeenCalledWith({ id: 'child' }))
  expect(forkRun).toHaveBeenCalledWith('job', 1, 1, '')
  fireEvent.click(ui.getByText('Resume run'))
  await waitFor(() => expect(controlRun).toHaveBeenCalledWith('job', 'resume'))
})

it('tests the final retained version by default and offers a baseline on the same new task', async () => {
  const { startSample } = await import('./source')
  vi.mocked(inspectRun).mockResolvedValue({ rounds: [report, { ...report, index: 2, version: 'H_2' }] })
  const ui = render(<RunActivity run={{ ...run, phase: 'done', dataset: 'files' }} workerBusy={false} refresh={() => {}} />)
  fireEvent.click(await ui.findByText('Try a new sample'))
  expect((ui.getByLabelText('Version to test') as HTMLSelectElement).value).toBe('2')
  fireEvent.change(ui.getByLabelText(/New task/), { target: { value: 'Add 4 and 7' } })
  fireEvent.click(ui.getByLabelText(/Also run the baseline/))
  fireEvent.click(ui.getByRole('button', { name: 'Run sample' }))
  await waitFor(() => expect(startSample).toHaveBeenCalledWith('job', 2, 'Add 4 and 7', [], true, expect.any(String)))
})
