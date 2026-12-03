/* A Task Board write in the offline library answers the way the wire does: with
 * a board object that is not the one the page already holds.
 *
 * The desk's card slide keys on that identity (`BoardList.tsx` animates only
 * when the board object was replaced), so a fixture that mutates its board in
 * place makes the offline page jump where the live page slides. Everything else
 * about the fixture is already pinned by the shape gate next door; this is the
 * one wire property a type cannot carry.
 */

import { describe, expect, it } from 'vitest'

import { FixtureTransport } from '../fixtureTransport'
import { demoFixtures } from './index'

const NOW = 1789000000000

const transport = (): FixtureTransport =>
  new FixtureTransport(demoFixtures, { now: () => NOW, timer: (_ms, fn) => fn() })

describe('a Task Board write in the offline library', () => {
  it('answers a status change with a board the page does not already hold', async () => {
    const t = transport()
    const first = (await t.call('tasks.board', { session_key: 'h' })).board
    const group = first.groups[0]!
    const next = (await t.call('tasks.set_group_status', {
      session_key: 'h',
      group_id: group.id,
      status: group.status === 'completed' ? 'idle' : 'completed',
    })).board

    expect(next).not.toBe(first)
    expect(next.groups.find((g) => g.id === group.id)!.status).not.toBe(group.status)
  })

  it('answers an ignored question with a board the page does not already hold', async () => {
    const t = transport()
    const first = (await t.call('tasks.board', { session_key: 'h' })).board
    const group = first.groups.find((g) => g.steps.some((s) => s.questions.length))!
    const step = group.steps.find((s) => s.questions.length)!
    const question = step.questions[0]!
    const next = (await t.call('tasks.ignore_question', {
      session_key: 'h',
      group_id: group.id,
      step_id: step.id,
      question,
    })).board

    expect(next).not.toBe(first)
    expect(next.groups.find((g) => g.id === group.id)!.steps.find((s) => s.id === step.id)!.questions)
      .not.toContain(question)
  })
})
