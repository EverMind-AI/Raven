// @vitest-environment happy-dom
/* Verify that the workbench sends the two selected roles independently. */
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { resetTranslator, setTranslator } from '../../i18n/t'
import { HarnessApp } from './HarnessPage'
import { generate } from './source'

vi.mock('./store', () => ({ useHistory: () => ({ data: { setup: '', models: ['custom/runner'], runs: [] }, error: '' }) }))
vi.mock('./source', () => ({ generate: vi.fn().mockResolvedValue({ id: 'test' }), tryPackage: vi.fn() }))

afterEach(() => { cleanup(); resetTranslator(); vi.clearAllMocks() })

it('defaults to GPT editing and DeepSeek running, and submits independent changes', async () => {
  setTranslator(key => key)
  const form = render(<HarnessApp />)
  const strong = form.getByLabelText('gui.harness.strong_model') as HTMLSelectElement
  const weak = form.getByLabelText('gui.harness.weak_model') as HTMLSelectElement
  expect(strong.value).toBe('tokrouter/gpt-6.2-sol')
  expect(weak.value).toBe('deepseek/deepseek-flash')
  fireEvent.change(weak, { target: { value: 'custom/runner' } })
  expect(strong.value).toBe('tokrouter/gpt-6.2-sol')
  fireEvent.change(strong, { target: { value: 'deepseek/deepseek-flash' } })
  fireEvent.click(form.getByText('gui.harness.start'))
  await waitFor(() => expect(generate).toHaveBeenCalledWith({
    strong_model: 'deepseek/deepseek-flash', weak_model: 'custom/runner', mode: 'smoke', tasks: [],
  }))
})
