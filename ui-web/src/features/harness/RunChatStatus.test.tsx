// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { setCurrent } from '../../lib/session'
import { RunChatStatus } from './RunChatStatus'

const runId = 'b'.repeat(32)
vi.mock('./source', () => ({
  inspectRun: vi.fn(async () => ({ rounds: [] })),
  readCoach: vi.fn(async () => ({ messages: [], next_round: 2 })),
  changeGoal: vi.fn(), tryPackage: vi.fn(),
}))
vi.mock('./store', () => ({ useHistory: () => ({ data: { runs: [{ id: runId, phase: 'editing', dataset: 'files',
  model: 'custom', mode: 'standard', train: [], dev: [], rounds: 1, max_rounds: 2, created: 1 }] } }) }))
const composer = { field: () => document.querySelector('textarea'), fieldInput: vi.fn() }

afterEach(() => { cleanup(); setCurrent(null) })

it('uses the main composer for a direction and removes the run card when switching chats', async () => {
  setCurrent('tui:harness-' + runId)
  const ui = render(<><RunChatStatus composer={composer} /><textarea aria-label="Composer" defaultValue="Keep units" /></>)
  await waitFor(() => expect(ui.getByRole('button', { name: /Send an editor requirement/ })).toBeTruthy())
  fireEvent.click(ui.getByRole('button', { name: /Send an editor requirement/ }))
  const field = ui.getByRole('textbox') as HTMLTextAreaElement
  expect(field.value).toBe('Next round: Keep units')
  expect(document.activeElement).toBe(field)
  act(() => setCurrent('tui:regular'))
  expect(ui.queryByText('Harness')).toBeNull()
})

it('shows the purpose before sending and keeps the draft when a requirement is cancelled', async () => {
  setCurrent('tui:harness-' + runId)
  const ui = render(<><div id="harness-purpose" /><RunChatStatus composer={composer} /><textarea aria-label="Composer" defaultValue="Check the totals" /></>)
  await waitFor(() => expect(ui.getByText(/Ask Coach ·/)).toBeTruthy())
  fireEvent.click(await ui.findByRole('button', { name: /Send an editor requirement/ }))
  expect(ui.getByText(/expected in round 2/)).toBeTruthy()
  fireEvent.click(ui.getByText('Switch to question'))
  expect((ui.getByLabelText('Composer') as HTMLTextAreaElement).value).toBe('Check the totals')
  expect(ui.getByText(/Ask Coach ·/)).toBeTruthy()
})

it('saves an edited goal to the displayed round only after the user submits it', async () => {
  const { changeGoal } = await import('./source')
  vi.mocked(changeGoal).mockResolvedValue({ messages: [{ id: 'edit', kind: 'goal', text: 'Count serial numbers', target_round: 2 }], next_round: 2 })
  setCurrent('tui:harness-' + runId)
  const ui = render(<><RunChatStatus composer={composer} /><textarea aria-label="Composer" /></>)
  fireEvent.click(await ui.findByText('Edit goal'))
  fireEvent.change(ui.getByLabelText('Goal from round 2'), { target: { value: 'Count serial numbers' } })
  expect(changeGoal).not.toHaveBeenCalled()
  fireEvent.click(ui.getByText('Save for this round'))
  expect(await ui.findByText('Goal queued for round 2: Count serial numbers')).toBeTruthy()
  expect(changeGoal).toHaveBeenCalledWith(runId, 'Count serial numbers', 2)
})


it('expands the round evidence without moving the writing field or clearing its draft', async () => {
  const { inspectRun } = await import('./source')
  vi.mocked(inspectRun).mockResolvedValueOnce({ rounds: [
    { index: 1, outcome: 'ungraded', candidates: 1, version: 'R1', examples: [] },
  ] })
  setCurrent('tui:harness-' + runId)
  const ui = render(<><div id="harness-purpose" /><RunChatStatus composer={composer} /><textarea aria-label="Composer" defaultValue="Keep units" /></>)
  const toggle = await ui.findByRole('button', { name: /Raven Works.*Run details/i })
  expect(toggle.getAttribute('aria-expanded')).toBe('false')
  await ui.findByText('Continue from a round')
  expect(ui.queryByText(/Saved R1 and its output/)).toBeNull()
  fireEvent.click(toggle)
  expect(await ui.findByText(/Saved R1 and its output/)).toBeTruthy()
  fireEvent.click(toggle)
  expect(ui.queryByText(/Saved R1 and its output/)).toBeNull()
  expect((ui.getByLabelText('Composer') as HTMLTextAreaElement).value).toBe('Keep units')
})
