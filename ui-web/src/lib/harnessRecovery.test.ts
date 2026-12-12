// @vitest-environment happy-dom
import { expect, it } from 'vitest'

import { landing } from '../state/session/resume'
import { lastObservation, noteExpiry, observe, returnAfterSignin, signedInKey } from './harnessRecovery'

it('restores the affected Coach only on fresh sign-in and keeps other new tabs on their usual landing', () => {
  const id = 'tui:harness-' + 'a'.repeat(32)
  observe(id, 'Round 2')
  noteExpiry(id)
  expect(lastObservation(id)?.status).toBe('Round 2')
  expect(landing([id])).toBeNull()
  sessionStorage.clear()
  sessionStorage.setItem(signedInKey, '1')
  expect(landing([])).toBe(id)
  expect(returnAfterSignin()).toBeNull()
})
