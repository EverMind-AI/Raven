/* A Task Board write in the offline library answers the way the wire does: with
 * a delta, and with a board object the page does not already hold when the next
 * read adopts it.
 *
 * The desk's card slide keys on that identity (`BoardList.tsx` animates only
 * when the board object was replaced). The sidebar replaces it from the delta,
 * and a read replaces it again; a fixture that mutated its board in place would
 * make the offline page jump where the live page slides. Everything else about
 * the fixture is already pinned by the shape gate next door; this is the
 * property a type cannot carry.
 */

import { assert, describe, expect, it } from 'vitest'

import { FixtureTransport } from '../fixtureTransport'
import { demoFixtures } from './index'

const NOW = 1789000000000

const transport = (): FixtureTransport =>
  new FixtureTransport(demoFixtures, { now: () => NOW, timer: (_ms, fn) => fn() })

describe('a Task Board write in the offline library', () => {
  it('answers a status change with a delta and a board the next read does not already hold', async () => {
    const t = transport()
    const first = (await t.call('tasks.board', { session_key: 'h' })).board
    const group = first.groups[0]!
    const status = group.status === 'completed' ? 'idle' : 'completed'
    const delta = await t.call('tasks.set_group_status', {
      session_key: 'h',
      group_id: group.id,
      status,
    })
    const next = (await t.call('tasks.board', { session_key: 'h' })).board

    expect(next).not.toBe(first)
    expect(next.groups.find((g) => g.id === group.id)!.status).toBe(status)
    assert('change_seq' in delta)
    expect(delta.change_seq).toBeGreaterThan(0)
    expect(delta.upserted_groups.find((g) => g.id === group.id)!.status).toBe(status)
  })

  it('answers an ignored question with a delta and a board the next read does not already hold', async () => {
    const t = transport()
    const first = (await t.call('tasks.board', { session_key: 'h' })).board
    const group = first.groups.find((g) => g.steps.some((s) => s.questions.length))!
    const step = group.steps.find((s) => s.questions.length)!
    const question = step.questions[0]!
    const delta = await t.call('tasks.ignore_question', {
      session_key: 'h',
      group_id: group.id,
      step_id: step.id,
      question,
    })
    const next = (await t.call('tasks.board', { session_key: 'h' })).board

    expect(next).not.toBe(first)
    expect(next.groups.find((g) => g.id === group.id)!.steps.find((s) => s.id === step.id)!.questions)
      .not.toContain(question)
    assert('change_seq' in delta)
    expect(delta.change_seq).toBeGreaterThan(0)
    expect(delta.upserted_groups.find((g) => g.id === group.id)!.updated_at).toBe(group.updated_at)
    expect(delta.upserted_groups.find((g) => g.id === group.id)!.steps.find((s) => s.id === step.id)!.questions)
      .not.toContain(question)
  })

  /* change_seq is one conversation's own: the server keeps it per session
     (raven/agent/task_board/store.py), so a write on one conversation must not
     move what another conversation's reads answer. A shared counter left the
     offline page seeing a gap on every conversation but the one written to. */
  it('keeps change_seq per conversation', async () => {
    const t = transport()
    const beforeOther = (await t.call('tasks.board', { session_key: 'c' })).change_seq

    const first = (await t.call('tasks.board', { session_key: 'h' })).board
    const group = first.groups[0]!
    const delta = await t.call('tasks.set_group_status', {
      session_key: 'h',
      group_id: group.id,
      status: group.status === 'completed' ? 'idle' : 'completed',
    })

    const afterOther = (await t.call('tasks.board', { session_key: 'c' })).change_seq
    const afterWritten = (await t.call('tasks.board', { session_key: 'h' })).change_seq

    expect(afterOther).toBe(beforeOther)
    assert('change_seq' in delta && beforeOther !== undefined)
    expect(afterWritten).toBe(delta.change_seq)
    expect(delta.change_seq).toBe(beforeOther + 1)
  })

  it('carries a per-conversation board_epoch on board reads and deltas', async () => {
    const t = transport()
    const readH = await t.call('tasks.board', { session_key: 'h' })
    const readC = await t.call('tasks.board', { session_key: 'c' })

    expect(readH.board_epoch).toBeTruthy()
    expect(readC.board_epoch).toBeTruthy()
    expect(readH.board_epoch).not.toBe(readC.board_epoch)

    const asking = readH.board.groups.find((g) => g.steps.some((s) => s.questions.length))!
    const step = asking.steps.find((s) => s.questions.length)!
    const ignored = await t.call('tasks.ignore_question', {
      session_key: 'h',
      group_id: asking.id,
      step_id: step.id,
      question: step.questions[0]!,
    })
    const statusDelta = await t.call('tasks.set_group_status', {
      session_key: 'h',
      group_id: asking.id,
      status: 'completed',
    })

    assert('change_seq' in ignored && 'change_seq' in statusDelta)
    expect(ignored.board_epoch).toBe(readH.board_epoch)
    expect(statusDelta.board_epoch).toBe(readH.board_epoch)
  })
})
