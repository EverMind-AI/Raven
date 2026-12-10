// SPDX-License-Identifier: MIT
// Copyright (c) 2026 EverMind.
// See NOTICES.md.
//
// Whether anything ever *calls* the live read. The reader and the folding are
// covered elsewhere; this is the half that was not, and it is the half that was
// broken -- three rounds of fixing the reader while nothing polled it.

import { renderSync } from '@hermes/ink'
import React from 'react'
import { PassThrough } from 'stream'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { DirectTargetRef } from '../app/directChatStore.js'

import { directKey, getDirectTranscript, resetDirectChat } from '../app/directChatStore.js'
import { useDirectStepPoll } from '../app/useDirectStepPoll.js'
import { DIRECT_FOLLOW_MAX_UNANSWERED_READS, DIRECT_STEP_POLL_MS } from '../config/limits.js'

const target: DirectTargetRef = { agent: 'Coder', handle: 'h1' }
const key = directKey(target.agent, target.handle)

const liveTurn = (over: Record<string, unknown>) => ({ call_id: 'l', content: '', at_ms: 0, live: true, ...over })

const answering = (turns: unknown[]) => {
  const calls: { method: string; params: Record<string, unknown> }[] = []
  const rpc = async (method: string, params?: Record<string, unknown>) => {
    calls.push({ method, params: params ?? {} })
    return { turns } as never
  }

  return { calls, rpc: rpc as never }
}

// One component type across rerenders: a fresh one would remount, and the
// transition this hook reports is remembered in a ref that a remount resets.
const Probe = ({ rpc, target: ref, working }: { rpc: never; target: DirectTargetRef | null; working: boolean }) => {
  useDirectStepPoll(rpc, () => 's1', ref, working)

  return null
}

const mount = (rpc: never, working: boolean, ref: DirectTargetRef | null = target) =>
  renderSync(<Probe rpc={rpc} target={ref} working={working} />, {
    stdout: new PassThrough() as never
  })

beforeEach(() => {
  resetDirectChat()
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useDirectStepPoll', () => {
  it('reads at once, so a view opened mid-turn is not blank until the first tick', async () => {
    const { calls, rpc } = answering([liveTurn({ role: 'user', content: 'the task' })])
    const app = mount(rpc, true)
    await vi.advanceTimersByTimeAsync(0)

    expect(calls.map(c => c.method)).toEqual(['subagents.instance.history'])
    expect(calls[0]!.params).toMatchObject({ agent: 'Coder', handle: 'h1', session_key: 's1' })
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task'])
    app.unmount()
  })

  it('keeps reading while the turn runs', async () => {
    const { calls, rpc } = answering([liveTurn({ role: 'user', content: 'the task' })])
    const app = mount(rpc, true)
    await vi.advanceTimersByTimeAsync(0)
    await vi.advanceTimersByTimeAsync(1300)

    expect(calls.length).toBeGreaterThanOrEqual(4)
    app.unmount()
  })

  it('renders the steps and the answer text as they arrive', async () => {
    // The whole point: a spawned turn reaches this view through nothing else.
    const { rpc } = answering([
      liveTurn({ role: 'user', content: 'the task' }),
      liveTurn({
        role: 'assistant',
        tool_calls: [{ id: 'c1', name: 'exec', arguments: '{"command":"pwd"}' }]
      }),
      liveTurn({ role: 'tool', tool_call_id: 'c1', content: '/repo' }),
      liveTurn({ role: 'assistant', content: 'It is /repo.' })
    ])
    const app = mount(rpc, true)
    await vi.advanceTimersByTimeAsync(0)

    const rows = getDirectTranscript(key)
    expect(rows.map(m => [m.role, m.kind ?? '', m.text])).toEqual([
      ['user', '', 'the task'],
      ['assistant', 'episodes', 'It is /repo.']
    ])
    expect(rows[1]!.episodes![0]!.tools[0]!.summary).toBe('pwd')
    app.unmount()
  })

  it('does not read while the instance is idle', async () => {
    const { calls, rpc } = answering([liveTurn({ role: 'user', content: 'the task' })])
    const app = mount(rpc, false)
    await vi.advanceTimersByTimeAsync(2000)

    expect(calls).toEqual([])
    app.unmount()
  })

  it('does not read with no instance on screen', async () => {
    const { calls, rpc } = answering([])
    const app = mount(rpc, true, null)
    await vi.advanceTimersByTimeAsync(2000)

    expect(calls).toEqual([])
    app.unmount()
  })

  it('reads the record once the work stops', async () => {
    // For a spawn there is no `message.complete` addressed to this instance, so
    // this is the only thing that replaces the last live snapshot.
    const { calls, rpc } = answering([{ call_id: 's', role: 'assistant', content: 'settled', at_ms: 1 }])
    const app = mount(rpc, true)
    await vi.advanceTimersByTimeAsync(0)
    const during = calls.length

    app.rerender(<Probe rpc={rpc} target={target} working={false} />)
    await vi.advanceTimersByTimeAsync(0)

    expect(calls.length).toBe(during + 1)
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['settled'])
    app.unmount()
  })

  it('keeps reading when the read after the work stops cannot answer', async () => {
    // That read is the only one this pane gets: the poll stopped with the work,
    // and neither a spawn nor a DAG node brings a `message.complete` addressed
    // here. Dropped, it left the last live snapshot on screen for good, so the
    // continuation has to pick the turn up from it.
    let failing = true
    const calls: { method: string; params: Record<string, unknown> }[] = []
    const rpc = async (method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params: params ?? {} })

      if (failing) {
        return null
      }

      return {
        turns: [
          { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
          { call_id: 'a', role: 'assistant', content: 'the final answer', at_ms: 2 }
        ]
      } as never
    }

    const app = mount(rpc as never, true)
    await vi.advanceTimersByTimeAsync(10)

    // The registry row is gone, and the read that would settle the transcript
    // fails on top of it.
    app.rerender(<Probe rpc={rpc as never} target={target} working={false} />)
    await vi.advanceTimersByTimeAsync(10)

    const reads = calls.length
    await vi.advanceTimersByTimeAsync(900)

    // The failed read armed the continuation instead of ending the view.
    expect(calls.length).toBeGreaterThan(reads)

    failing = false
    await vi.advanceTimersByTimeAsync(1300)

    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the final answer'])

    const stopped = calls.length
    await vi.advanceTimersByTimeAsync(1200)
    expect(calls.length).toBe(stopped)
    app.unmount()
  })

  it('keeps reading when the settled read still reports a running turn', async () => {
    // The addressed instance can drop off the registry before its run ends.
    // The settled read then still carries the turn as live; the view looks
    // idle, so only this continuation can bring its final answer in.
    let landed = false
    const calls: { method: string; params: Record<string, unknown> }[] = []
    const rpc = async (method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params: params ?? {} })
      return {
        turns: landed
          ? [
              { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
              { call_id: 'a', role: 'assistant', content: 'the final answer', at_ms: 2 }
            ]
          : [
              { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
              { call_id: 'a', role: 'assistant', content: 'the answer so far', at_ms: 2, live: true }
            ]
      } as never
    }

    const app = mount(rpc as never, true)
    await vi.advanceTimersByTimeAsync(10)

    // The registry row is gone; the view stops reading as working.
    app.rerender(<Probe rpc={rpc as never} target={target} working={false} />)
    await vi.advanceTimersByTimeAsync(10)

    // The settled read still found the turn running: its rows stay...
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the answer so far'])

    // ...and the poll keeps going.
    const afterSettle = calls.length
    await vi.advanceTimersByTimeAsync(900)
    expect(calls.length).toBeGreaterThan(afterSettle)

    landed = true
    await vi.advanceTimersByTimeAsync(1300)

    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the final answer'])

    const stopped = calls.length
    await vi.advanceTimersByTimeAsync(1200)
    expect(calls.length).toBe(stopped)
    app.unmount()
  })

  it('keeps following when the settled read that lands the turn cannot answer', async () => {
    // The read that reports the turn gone is the one that installs the settled
    // transcript. When that very call is the one that fails, the turn has
    // landed but the pane still holds its last live snapshot; ending the
    // follow there left the snapshot on screen for good.
    let landed = false
    const planned: (null | unknown[])[] = []
    const calls: { method: string; params: Record<string, unknown> }[] = []
    const liveRows = [
      { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
      { call_id: 'a', role: 'assistant', content: 'the answer so far', at_ms: 2, live: true }
    ]
    const landedRows = [
      { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
      { call_id: 'a', role: 'assistant', content: 'the final answer', at_ms: 2 }
    ]
    const rpc = async (method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params: params ?? {} })

      const next = planned.shift()

      if (next !== undefined) {
        return (next === null ? null : { turns: next }) as never
      }

      return { turns: landed ? landedRows : liveRows } as never
    }

    const app = mount(rpc as never, true)
    await vi.advanceTimersByTimeAsync(10)

    // The registry row is gone; the view stops reading as working.
    app.rerender(<Probe rpc={rpc as never} target={target} working={false} />)
    await vi.advanceTimersByTimeAsync(10)
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the answer so far'])

    // The turn lands: the read that finds no running turn is answered, and the
    // settled read owed on top of it gets a broken transport.
    landed = true
    planned.push(landedRows, null)

    await vi.advanceTimersByTimeAsync(900)

    // The failed settling read did not end the follow: the next read landed it.
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the final answer'])

    const stopped = calls.length
    await vi.advanceTimersByTimeAsync(1200)
    expect(calls.length).toBe(stopped)
    app.unmount()
  })

  it('stops following a record that never answers, after one last settled read', async () => {
    // A record nothing can open is not going to produce the answer. The
    // continuation rides out a dropped call or two (next test), but a run of
    // them must end it rather than poll a dead record for the rest of the
    // session.
    let reading = true
    const calls: { method: string; params: Record<string, unknown> }[] = []
    const rpc = async (method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params: params ?? {} })

      if (!reading) {
        return null
      }

      return {
        turns: [
          { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
          { call_id: 'a', role: 'assistant', content: 'the answer so far', at_ms: 2, live: true }
        ]
      } as never
    }

    const app = mount(rpc as never, true)
    await vi.advanceTimersByTimeAsync(10)

    // The registry row is gone while the run is still live.
    app.rerender(<Probe rpc={rpc as never} target={target} working={false} />)
    await vi.advanceTimersByTimeAsync(10)
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the answer so far'])

    reading = false
    const before = calls.length
    await vi.advanceTimersByTimeAsync(DIRECT_STEP_POLL_MS * 3)

    // The follow is armed, not merely quiet: the failing reads keep arriving
    // before the bound is reached.
    expect(calls.length).toBeGreaterThanOrEqual(before + 3)

    await vi.advanceTimersByTimeAsync(DIRECT_STEP_POLL_MS * (DIRECT_FOLLOW_MAX_UNANSWERED_READS - 3) + 50)

    const stopped = calls.length
    await vi.advanceTimersByTimeAsync(2000)

    expect(calls.length).toBe(stopped)
    app.unmount()
  })

  it('stops a follow whose landing read never answers, at the bound', async () => {
    // The live read answers "no running turn" every time, but the settled read
    // that would land it keeps failing. The bound must cover that path too.
    let alternating = false
    let reads = 0
    const calls: { method: string; params: Record<string, unknown> }[] = []
    const liveRows = [
      { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
      { call_id: 'a', role: 'assistant', content: 'the answer so far', at_ms: 2, live: true }
    ]
    const landedRows = [
      { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
      { call_id: 'a', role: 'assistant', content: 'the final answer', at_ms: 2 }
    ]
    const rpc = async (method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params: params ?? {} })

      if (!alternating) {
        return { turns: liveRows } as never
      }

      reads += 1

      return (reads % 2 === 1 ? { turns: landedRows } : null) as never
    }

    const app = mount(rpc as never, true)
    await vi.advanceTimersByTimeAsync(10)

    // The registry row is gone; the view stops reading as working.
    app.rerender(<Probe rpc={rpc as never} target={target} working={false} />)
    await vi.advanceTimersByTimeAsync(10)
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the answer so far'])

    alternating = true
    reads = 0
    const before = calls.length
    await vi.advanceTimersByTimeAsync(DIRECT_STEP_POLL_MS * (DIRECT_FOLLOW_MAX_UNANSWERED_READS - 2))
    expect(calls.length).toBeGreaterThan(before)

    await vi.advanceTimersByTimeAsync(DIRECT_STEP_POLL_MS * 6)
    const stopped = calls.length
    await vi.advanceTimersByTimeAsync(2000)

    expect(calls.length).toBe(stopped)
    // The failed landings kept the last live snapshot rather than blanking it.
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the answer so far'])
    app.unmount()
  })

  it('stops a landing read exactly at its own bound', async () => {
    // The landing read keeps its own count, so the bound has to hold on that
    // path too: one cycle fewer and the turn was not given the reads it is
    // owed, one more and a record that cannot answer is polled past the limit.
    // A cycle is one live read plus the settled read it owes; the fake records
    // the failed landings themselves, so the count does not depend on how many
    // timer ticks fit around the continuation's teardown.
    let alternating = false
    let reads = 0
    let failedLandings = 0
    const calls: { method: string; params: Record<string, unknown> }[] = []
    const liveRows = [
      { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
      { call_id: 'a', role: 'assistant', content: 'the answer so far', at_ms: 2, live: true }
    ]
    const landedRows = [
      { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
      { call_id: 'a', role: 'assistant', content: 'the final answer', at_ms: 2 }
    ]
    const rpc = async (method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params: params ?? {} })

      if (!alternating) {
        return { turns: liveRows } as never
      }

      reads += 1

      // The live read answers "no running turn" (which the reader drops without
      // touching the rows), and the settled read it then owes cannot answer.
      if (reads % 2 === 1) {
        return { turns: landedRows } as never
      }

      failedLandings += 1

      return null
    }

    const app = mount(rpc as never, true)
    await vi.advanceTimersByTimeAsync(10)

    app.rerender(<Probe rpc={rpc as never} target={target} working={false} />)
    await vi.advanceTimersByTimeAsync(10)
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the answer so far'])

    alternating = true
    reads = 0
    failedLandings = 0
    const before = calls.length

    // The continuation stops on the cycle that takes its landing count past the
    // bound: the fake sees the bound's worth of failed landings plus the one
    // that reports the stop, never fewer and never more. Each landing spends
    // exactly one live read and one settled read; the early return in `read()`
    // keeps ticks after the stop off the wire, so the total is exact too.
    await vi.advanceTimersByTimeAsync(DIRECT_STEP_POLL_MS * (DIRECT_FOLLOW_MAX_UNANSWERED_READS + 2))
    expect(failedLandings).toBe(DIRECT_FOLLOW_MAX_UNANSWERED_READS + 1)
    expect(calls.length - before).toBe(failedLandings * 2)

    const stopped = calls.length
    await vi.advanceTimersByTimeAsync(2000)
    expect(calls.length).toBe(stopped)
    // The failed landings kept the last live snapshot rather than blanking it.
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the answer so far'])
    app.unmount()
  })

  it('arms the continuation when an entry read cannot answer', async () => {
    // An idle view's arrival read is the only read it gets: a dropped call
    // there must start the same bounded follow rather than leave the last
    // snapshot (or the reading placeholder) on screen until the pane is
    // reopened.
    let reading = true
    const calls: { method: string; params: Record<string, unknown> }[] = []
    const rpc = async (method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params: params ?? {} })

      if (reading) {
        return null
      }

      return {
        turns: [
          { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
          { call_id: 'a', role: 'assistant', content: 'the final answer', at_ms: 2 }
        ]
      } as never
    }

    const EntryReadProbe = ({ fire }: { fire: boolean }) => {
      const note = useDirectStepPoll(rpc as never, () => 's1', target, false)

      React.useEffect(() => {
        if (fire) {
          note(null)
        }
      }, [fire, note])

      return null
    }

    // Real timers: arming lands as a state update set from inside the effect,
    // and it is the renderer's own scheduler that has to flush it. Fake timers
    // do not drive that scheduler, so the poll would never start under them.
    vi.useRealTimers()

    const app = renderSync(<EntryReadProbe fire={false} />, { stdout: new PassThrough() as never })
    await new Promise(resolve => setTimeout(resolve, 25))

    // Idle and not following: nothing is read before the entry read fails.
    expect(calls).toEqual([])

    app.rerender(<EntryReadProbe fire />)

    // The failed entry read armed the follow: its first live read is already out.
    await vi.waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(1))

    reading = false
    await vi.waitFor(
      () => expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the final answer']),
      { timeout: 3000 }
    )

    const stopped = calls.length
    await new Promise(resolve => setTimeout(resolve, DIRECT_STEP_POLL_MS * 3))
    expect(calls.length).toBe(stopped)
    app.unmount()
  })

  it('re-arms the continuation when the capped read still reports a running turn', async () => {
    // A transport that recovers exactly when the cap runs out must not end the
    // follow: the settled read still carries the turn, so polling resumes and
    // the final answer still lands.
    let failing = false
    let failures = 0
    let recovered = false
    let landed = false
    const calls: { method: string; params: Record<string, unknown> }[] = []
    const rpc = async (method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params: params ?? {} })

      if (landed) {
        return {
          turns: [
            { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
            { call_id: 'a', role: 'assistant', content: 'the final answer', at_ms: 2 }
          ]
        } as never
      }

      if (failing) {
        if (failures < DIRECT_FOLLOW_MAX_UNANSWERED_READS) {
          failures += 1

          return null
        }

        // The continuation's last settled read: the transport is back, and the
        // record still reports the turn running.
        failing = false
        recovered = true

        return {
          turns: [
            { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
            { call_id: 'a', role: 'assistant', content: 'the answer so far', at_ms: 2, live: true }
          ]
        } as never
      }

      return {
        turns: [
          { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
          { call_id: 'a', role: 'assistant', content: 'the answer so far', at_ms: 2, live: true }
        ]
      } as never
    }

    const app = mount(rpc as never, true)
    await vi.advanceTimersByTimeAsync(10)

    // The registry row is gone; the view stops reading as working.
    app.rerender(<Probe rpc={rpc as never} target={target} working={false} />)
    await vi.advanceTimersByTimeAsync(10)
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the answer so far'])

    failing = true
    await vi.advanceTimersByTimeAsync(DIRECT_STEP_POLL_MS * DIRECT_FOLLOW_MAX_UNANSWERED_READS + 50)
    expect(recovered).toBe(true)

    // The settled read answered and still carried the turn: keep following.
    const afterRecovery = calls.length
    await vi.advanceTimersByTimeAsync(DIRECT_STEP_POLL_MS * 2)
    expect(calls.length).toBeGreaterThan(afterRecovery)

    landed = true
    await vi.advanceTimersByTimeAsync(1300)
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the final answer'])

    const stopped = calls.length
    await vi.advanceTimersByTimeAsync(1200)
    expect(calls.length).toBe(stopped)
    app.unmount()
  })

  it('rides out a run of reads that cannot answer', async () => {
    // One dropped call is not the turn ending: the next read that answers must
    // resume the continuation and still land the answer.
    let dropped = 0
    let landed = false
    const calls: { method: string; params: Record<string, unknown> }[] = []
    const rpc = async (method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params: params ?? {} })

      if (landed) {
        return {
          turns: [
            { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
            { call_id: 'a', role: 'assistant', content: 'the final answer', at_ms: 2 }
          ]
        } as never
      }

      if (dropped > 0) {
        dropped -= 1

        return null
      }

      return {
        turns: [
          { call_id: 'u', role: 'user', content: 'the task', at_ms: 1 },
          { call_id: 'a', role: 'assistant', content: 'the answer so far', at_ms: 2, live: true }
        ]
      } as never
    }

    const app = mount(rpc as never, true)
    await vi.advanceTimersByTimeAsync(10)

    app.rerender(<Probe rpc={rpc as never} target={target} working={false} />)
    await vi.advanceTimersByTimeAsync(10)
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the answer so far'])

    dropped = 3
    const before = calls.length
    await vi.advanceTimersByTimeAsync(DIRECT_STEP_POLL_MS * 3 + 50)

    expect(calls.length).toBeGreaterThan(before)
    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the answer so far'])

    landed = true
    await vi.advanceTimersByTimeAsync(1300)

    expect(getDirectTranscript(key).map(m => m.text)).toEqual(['the task', 'the final answer'])
    app.unmount()
  })

  it('stops reading once it is unmounted', async () => {
    const { calls, rpc } = answering([liveTurn({ role: 'user', content: 'the task' })])
    const app = mount(rpc, true)
    await vi.advanceTimersByTimeAsync(0)
    const before = calls.length
    app.unmount()
    await vi.advanceTimersByTimeAsync(2000)

    expect(calls.length).toBe(before)
  })
})
