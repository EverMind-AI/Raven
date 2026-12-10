// SPDX-License-Identifier: MIT
// Copyright (c) 2026 EverMind.
// See NOTICES.md.
//
// What Enter in the detail pane's composer does: send when the instance is
// idle, steer the running turn when it is not. Driven through the real overlay
// with fake stdin, because the decision reads three sources (the store, the
// registry row, the run's own status) and a unit of any one would miss the
// others.

import { AlternateScreen, Box, renderSync } from '@hermes/ink'
import React from 'react'
import { PassThrough } from 'stream'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import type { InstanceRow } from '../rpc/generated.js'

import { directKey, getDirectTranscript, patchDirectChat, resetDirectChat } from '../app/directChatStore.js'
import { bindDirectSender, resetDirectSender } from '../app/directSend.js'
import { applyDagEvent, applySubagentStatus, resetLiveAgents } from '../app/liveAgentsStore.js'
import { patchUiState, resetUiState } from '../app/uiStore.js'
import { AgentsOverlay } from '../components/agentsOverlay.js'
import { DEFAULT_THEME } from '../theme.js'
import { TerminalScreen } from './support/terminalScreen.js'

const delay = (ms: number) => new Promise(r => setTimeout(r, ms))

const seed = (status: 'completed' | 'running') => {
  resetUiState()
  resetDirectChat()
  resetLiveAgents()
  resetDirectSender()
  patchUiState({ sid: 's1' })
  applySubagentStatus({ agent: 'Coder', call_id: 'rec-1', instance: 'h1', label: 'build', status, task_id: 't1' })
  patchDirectChat({
    instances: [{ agent: 'Coder', handle: 'h1', kind: 'cli', resumable: true, sessionKey: 's1', status }]
  })
}

const row = (agent: string, handle: string, status: 'completed' | 'running' = 'running'): InstanceRow => ({
  agent,
  handle,
  kind: 'cli',
  resumable: true,
  sessionKey: 's1',
  status
})

const updateNode = (
  node: string,
  instance: string,
  subagent: string,
  status: 'completed' | 'failed' | 'running',
  attemptAgents?: string[]
) => {
  applyDagEvent({
    payload: { attempt_agents: attemptAgents, instance, node, run_id: 'run-1', status, subagent },
    type: 'dag.node_updated'
  })
}

// One dag node on alpha/old, as a run that is working sees it.
const seedMoved = () => {
  resetUiState()
  resetDirectChat()
  resetLiveAgents()
  resetDirectSender()
  patchUiState({ sid: 's1' })
  patchDirectChat({ instances: [row('alpha', 'old'), row('beta', 'new')] })
  applyDagEvent({
    payload: { nodes: [{ depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' }], run_id: 'run-1' },
    type: 'dag.run_started'
  })
  updateNode('write', 'old', 'alpha', 'running')
}

// The node is handed to gamma/other and alpha/old drops off the registry.
const moveWrite = () => {
  updateNode('write', 'other', 'gamma', 'running', ['alpha', 'gamma'])
  patchDirectChat({ instances: [row('beta', 'new'), row('gamma', 'other')] })
}

// A transcript tall enough that a scroll to the bottom would move the marked
// turn out of view.
const longTurns = (topMarker = 'top-of-the-sibling'): unknown[] =>
  Array.from({ length: 8 }, (_, turn) => [
    {
      at_ms: turn * 2 + 1,
      call_id: `u${turn}`,
      content: [
        turn === 2 ? topMarker : `user ${turn}`,
        ...Array.from({ length: 20 }, (_, line) => `user ${turn} line ${line}`)
      ].join('\n'),
      role: 'user'
    },
    {
      at_ms: turn * 2 + 2,
      call_id: `a${turn}`,
      content: [
        `assistant ${turn}`,
        ...Array.from({ length: 20 }, (_, line) => `assistant ${turn} line ${line}`)
      ].join('\n'),
      role: 'assistant'
    }
  ]).flat()

type SteerAnswer = 'injected' | 'no_turn' | 'reject' | 'unknown' | 'unsupported'

const mount = (
  steerStatus: SteerAnswer = 'injected',
  focusId: null | string = 't1',
  extra: { history?: (params: Record<string, unknown>) => { turns: unknown[] }; holdSteer?: boolean } = {}
) => {
  const calls: { method: string; params: Record<string, unknown> }[] = []
  // Held steer calls answer in the order they were made, so a case can leave
  // two submits in flight and release the older answer first.
  const heldSteers: ((status: SteerAnswer) => void)[] = []
  const releaseSteer = (status: SteerAnswer) => heldSteers.shift()?.(status)
  const gw = {
    request: async (method: string, params: Record<string, unknown> = {}) => {
      calls.push({ method, params })
      if (method === 'subagents.instance.steer') {
        if (extra.holdSteer) {
          return await new Promise((resolve, reject) => {
            heldSteers.push(status =>
              status === 'reject' ? reject(new Error('boom')) : resolve(status === 'unknown' ? {} : { status })
            )
          })
        }
        if (steerStatus === 'reject') {
          throw new Error('boom')
        }
        return steerStatus === 'unknown' ? {} : { status: steerStatus }
      }
      if (method === 'subagents.instance.history') {
        return extra.history ? extra.history(params) : { turns: [] }
      }
      return {}
    }
  }
  const stdout = new PassThrough()
  const stdin = new PassThrough()
  const stderr = new PassThrough()
  const terminal = new TerminalScreen(120, 40)
  Object.assign(stdout, { columns: 120, isTTY: true, rows: 40 })
  Object.assign(stdin, { isTTY: true, ref: () => {}, setRawMode: () => {}, unref: () => {} })
  Object.assign(stderr, { isTTY: true })
  stdout.on('data', c => {
    terminal.write(c.toString())
  })

  const inst = renderSync(
    <AlternateScreen>
      <Box flexDirection="column" flexGrow={1}>
        <Box flexDirection="row" flexGrow={1}>
          <AgentsOverlay focusId={focusId} gw={gw as never} onClose={() => {}} t={DEFAULT_THEME} />
        </Box>
      </Box>
    </AlternateScreen>,
    { patchConsole: false, stderr: stderr as never, stdin: stdin as never, stdout: stdout as never }
  )

  return {
    calls,
    releaseSteer,
    screen: () => terminal.text(),
    type: async (s: string) => {
      stdin.write(s)
      await delay(80)
    },
    unmount: () => {
      inst.unmount()
      inst.cleanup()
    }
  }
}

describe('the detail pane composer', () => {
  beforeEach(() => {
    resetDirectSender()
  })

  afterEach(() => {
    resetDirectSender()
  })

  it('sends to the instance when it is idle', async () => {
    seed('completed')
    const sent: [unknown, string][] = []
    bindDirectSender(async (target, text) => {
      sent.push([target, text])
    })
    const app = mount()
    await delay(150)

    await app.type('read the docs')
    await app.type('\r')

    expect(sent).toEqual([[{ agent: 'Coder', handle: 'h1' }, 'read the docs']])
    expect(getDirectTranscript(directKey('Coder', 'h1')).map(m => [m.role, m.text])).toEqual([
      ['user', 'read the docs']
    ])
    expect(app.calls.map(c => c.method)).not.toContain('subagents.instance.steer')
    app.unmount()
  })

  it('does not echo a live prompt twice when the send is slow', async () => {
    seed('completed')
    let releaseSend: null | (() => void) = null
    let sent = false
    bindDirectSender(async () => {
      sent = true
      patchDirectChat({ running: [directKey('Coder', 'h1')] })
      await new Promise<void>(resolve => {
        releaseSend = resolve
      })
    })
    const app = mount('injected', 't1', {
      history: () => ({
        turns: sent
          ? [
              { at_ms: 1, call_id: 'u1', content: 'carry on', role: 'user', live: true },
              { at_ms: 2, call_id: 'a1', content: 'working on it', role: 'assistant', live: true }
            ]
          : []
      })
    })
    await delay(150)

    await app.type('carry on')
    await app.type('\r')
    await delay(200)

    // The send is still in flight and the poll has already read the prompt
    // back from the live turn.
    const rows = getDirectTranscript(directKey('Coder', 'h1'))
    expect(rows.map(m => m.text)).toContain('working on it')
    expect(rows.filter(m => m.role === 'user').map(m => m.text)).toEqual(['carry on'])

    releaseSend?.()
    await delay(150)

    // The settled acknowledgement must not append a second copy.
    expect(getDirectTranscript(directKey('Coder', 'h1')).filter(m => m.role === 'user').map(m => m.text)).toEqual([
      'carry on'
    ])
    app.unmount()
  })

  it('keeps a record-backed prompt when a refused send cleans up', async () => {
    seed('completed')
    let rejectSend: (e: Error) => void = () => {}
    let sent = false
    bindDirectSender(async () => {
      sent = true
      patchDirectChat({ running: [directKey('Coder', 'h1')] })
      await new Promise((_, reject) => {
        rejectSend = reject
      })
    })
    const app = mount('injected', 't1', {
      history: () => ({
        turns: sent
          ? [
              { at_ms: 1, call_id: 'u1', content: 'carry on', role: 'user', live: true },
              { at_ms: 2, call_id: 'a1', content: 'working on it', role: 'assistant', live: true }
            ]
          : []
      })
    })
    try {
      await delay(150)

      await app.type('carry on')
      await app.type('\r')
      await delay(250)

      // The live read has rebuilt the transcript around the echoed row: the
      // record now owns that prompt, and the streaming reply is after it.
      const rows = getDirectTranscript(directKey('Coder', 'h1'))
      expect(rows.filter(m => m.role === 'user').map(m => m.text)).toEqual(['carry on'])
      expect(rows.at(-1)?.role).toBe('assistant')

      rejectSend(new Error('transport lost'))
      await delay(200)

      // A refused send removes only the row it appended while that row is
      // still the last one; the record-backed prompt must survive.
      expect(getDirectTranscript(directKey('Coder', 'h1')).filter(m => m.role === 'user').map(m => m.text)).toEqual([
        'carry on'
      ])
      expect(app.screen()).toContain('send failed: transport lost')
    } finally {
      app.unmount()
    }
  })

  it('keeps a record-backed prompt when a refused send cleans up before any reply', async () => {
    seed('completed')
    let rejectSend: (e: Error) => void = () => {}
    let sent = false
    bindDirectSender(async () => {
      sent = true
      patchDirectChat({ running: [directKey('Coder', 'h1')] })
      await new Promise((_, reject) => {
        rejectSend = reject
      })
    })
    const app = mount('injected', 't1', {
      history: () => ({
        turns: sent ? [{ at_ms: 1, call_id: 'u1', content: 'carry on', role: 'user', live: true }] : []
      })
    })
    try {
      await delay(150)

      await app.type('carry on')
      await app.type('\r')
      await delay(250)

      // A running turn that has reported only its prompt: the read rebuilt the
      // transcript around the echoed row, which is both the last row and the
      // record's own prompt at the same time.
      const rows = getDirectTranscript(directKey('Coder', 'h1'))
      expect(rows.filter(m => m.role === 'user').map(m => m.text)).toEqual(['carry on'])
      expect(rows.at(-1)?.role).toBe('user')

      rejectSend(new Error('transport lost'))
      await delay(200)

      // The refused send may only remove the row it appended itself; the prompt
      // the record now carries must survive even with no reply after it.
      expect(getDirectTranscript(directKey('Coder', 'h1')).filter(m => m.role === 'user').map(m => m.text)).toEqual([
        'carry on'
      ])
      expect(app.screen()).toContain('send failed: transport lost')
    } finally {
      app.unmount()
    }
  })

  it('steers the running turn instead, and echoes nothing itself', async () => {
    seed('running')
    const sent: unknown[] = []
    bindDirectSender(async (...args) => {
      sent.push(args)
    })
    const app = mount('injected')
    await delay(150)

    await app.type('the docs first')
    await app.type('\r')
    await delay(100)

    const steer = app.calls.find(c => c.method === 'subagents.instance.steer')
    expect(steer?.params).toEqual({ agent: 'Coder', handle: 'h1', session_key: 's1', text: 'the docs first' })
    expect(sent).toEqual([])
    // The run announces the merged words on its own transcript; a local echo
    // would draw them twice once the next live read lands.
    expect(getDirectTranscript(directKey('Coder', 'h1'))).toEqual([])
    expect(app.screen()).toContain('steer landed')
    app.unmount()
  })

  it('keeps a draft addressed to the instance that was on screen when a dag node moves', async () => {
    resetUiState()
    resetDirectChat()
    resetLiveAgents()
    resetDirectSender()
    patchUiState({ sid: 's1' })
    patchDirectChat({
      instances: [
        { agent: 'alpha', handle: 'old', kind: 'cli', resumable: true, sessionKey: 's1', status: 'running' },
        { agent: 'beta', handle: 'new', kind: 'cli', resumable: true, sessionKey: 's1', status: 'running' }
      ]
    })
    applyDagEvent({
      payload: { nodes: [{ depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' }], run_id: 'run-1' },
      type: 'dag.run_started'
    })
    applyDagEvent({
      payload: { instance: 'old', node: 'write', run_id: 'run-1', status: 'running', subagent: 'alpha' },
      type: 'dag.node_updated'
    })
    const app = mount('injected', 'run-1/write')
    await delay(150)

    await app.type('use the old findings')
    await delay(100)
    applyDagEvent({
      payload: {
        attempt_agents: ['alpha', 'beta'],
        instance: 'new',
        node: 'write',
        run_id: 'run-1',
        status: 'running',
        subagent: 'beta'
      },
      type: 'dag.node_updated'
    })
    patchDirectChat({
      instances: [
        { agent: 'alpha', handle: 'old', kind: 'cli', resumable: true, sessionKey: 's1', status: 'running' },
        { agent: 'beta', handle: 'new', kind: 'cli', resumable: true, sessionKey: 's1', status: 'running' }
      ]
    })
    await delay(150)
    await app.type('\r')
    await delay(100)

    const steer = app.calls.find(c => c.method === 'subagents.instance.steer')
    expect(steer?.params, app.screen()).toEqual({
      agent: 'alpha',
      handle: 'old',
      session_key: 's1',
      text: 'use the old findings'
    })
    app.unmount()
  })

  it("keeps the pinned draft sendable after the moved node's old handle leaves the instance list", async () => {
    resetUiState()
    resetDirectChat()
    resetLiveAgents()
    resetDirectSender()
    patchUiState({ sid: 's1' })
    patchDirectChat({
      instances: [
        { agent: 'alpha', handle: 'old', kind: 'cli', resumable: true, sessionKey: 's1', status: 'running' },
        { agent: 'beta', handle: 'new', kind: 'cli', resumable: true, sessionKey: 's1', status: 'running' }
      ]
    })
    applyDagEvent({
      payload: { nodes: [{ depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' }], run_id: 'run-1' },
      type: 'dag.run_started'
    })
    applyDagEvent({
      payload: { instance: 'old', node: 'write', run_id: 'run-1', status: 'running', subagent: 'alpha' },
      type: 'dag.node_updated'
    })
    const app = mount('injected', 'run-1/write')
    await delay(150)

    await app.type('use the old findings')
    await delay(100)
    applyDagEvent({
      payload: {
        attempt_agents: ['alpha', 'beta'],
        instance: 'new',
        node: 'write',
        run_id: 'run-1',
        status: 'running',
        subagent: 'beta'
      },
      type: 'dag.node_updated'
    })
    // The collapsed registry rows for a moved dag node no longer list the
    // minted old handle; the pinned draft must still reach it.
    patchDirectChat({
      instances: [{ agent: 'beta', handle: 'new', kind: 'cli', resumable: true, sessionKey: 's1', status: 'running' }]
    })
    await delay(150)
    await app.type('\r')
    await delay(100)

    const steer = app.calls.find(c => c.method === 'subagents.instance.steer')
    expect(steer?.params, app.screen()).toEqual({
      agent: 'alpha',
      handle: 'old',
      session_key: 's1',
      text: 'use the old findings'
    })
    app.unmount()
  })

  it('keeps the pinned header and target when a status reorder moves another row under the cursor', async () => {
    resetUiState()
    resetDirectChat()
    resetLiveAgents()
    resetDirectSender()
    patchUiState({ sid: 's1' })
    patchDirectChat({ instances: [row('alpha', 'old'), row('beta', 'new')] })
    applyDagEvent({
      payload: {
        nodes: [
          { depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' },
          { depends_on: [], id: 'read', instance: 'new', subagent: 'beta' }
        ],
        run_id: 'run-1'
      },
      type: 'dag.run_started'
    })
    updateNode('write', 'old', 'alpha', 'running')
    updateNode('read', 'new', 'beta', 'running')
    const sent: unknown[] = []
    bindDirectSender(async (...args) => {
      sent.push(args)
    })
    // No focusId: the focus effect re-seats the cursor whenever rows change,
    // which would hide the reorder this case is about.
    const app = mount('injected', null)
    await delay(150)

    // Status sort, with the cursor on `write` while both rows run.
    await app.type('s')
    await app.type('s')
    await app.type('s')
    await app.type('\r')
    await delay(150)
    await app.type('use the old findings')
    await delay(100)

    // The addressed node moves to another instance while the other node
    // fails, so a failed row now sorts above the cursor without it moving.
    updateNode('write', 'other', 'gamma', 'running', ['alpha', 'gamma'])
    updateNode('read', 'new', 'beta', 'failed')
    patchDirectChat({ instances: [row('beta', 'new'), row('gamma', 'other')] })
    await delay(200)

    // The header above the words keeps naming the node they were typed on, not
    // the row the sort moved under a cursor that did not move. The pane is
    // drawn from the pinned row, so the goal and the numbered id follow it
    // while the transcript below stays the addressed instance's.
    expect(app.screen()).toContain('write · gamma · dag run-1')
    expect(app.screen()).not.toContain('read · beta · dag run-1')

    await app.type('\r')
    await delay(100)

    const steer = app.calls.find(c => c.method === 'subagents.instance.steer')
    expect(steer?.params, app.screen()).toEqual({
      agent: 'alpha',
      handle: 'old',
      session_key: 's1',
      text: 'use the old findings'
    })
    expect(sent).toEqual([])
    app.unmount()
  })

  it('keeps a late steer answer out of the row a reorder moves under the cursor', async () => {
    resetUiState()
    resetDirectChat()
    resetLiveAgents()
    resetDirectSender()
    patchUiState({ sid: 's1' })
    patchDirectChat({ instances: [row('alpha', 'old'), row('beta', 'new')] })
    applyDagEvent({
      payload: {
        nodes: [
          { depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' },
          { depends_on: [], id: 'read', instance: 'new', subagent: 'beta' }
        ],
        run_id: 'run-1'
      },
      type: 'dag.run_started'
    })
    updateNode('write', 'old', 'alpha', 'running')
    updateNode('read', 'new', 'beta', 'running')
    // No focusId: the focus effect re-seats the cursor whenever rows change.
    const app = mount('injected', null, { holdSteer: true })
    try {
      await delay(150)

      // Status sort, with the cursor on `write` while both rows run.
      await app.type('s')
      await app.type('s')
      await app.type('s')
      await app.type('\r')
      await delay(150)
      await app.type('use the old findings')
      await delay(100)
      await app.type('\r')
      await delay(100)

      // The addressed node completes and moves away while `read` keeps running,
      // so the running row sorts above the fixed cursor. Cursor, mode and
      // history do not change, so the epoch is not bumped: only the screen id
      // differs when the answer arrives.
      updateNode('write', 'other', 'gamma', 'completed', ['alpha', 'gamma'])
      patchDirectChat({ instances: [row('beta', 'new'), row('gamma', 'other')] })
      await delay(200)
      expect(app.screen()).toContain('message beta/new')
      // The status named the pane the words were typed in, and no navigation
      // ran to clear it: a reorder alone must not leave it in the pane now on
      // screen while the answer is still out. It is held here, not released.
      expect(app.screen()).not.toContain('steering alpha/old')

      app.releaseSteer('reject')
      await delay(200)

      // The late answer must neither paint nor hand its draft into the row now
      // under the cursor, and its own status must not linger there.
      expect(app.screen()).not.toContain('steer failed')
      expect(app.screen()).not.toContain('steering alpha/old')
      const original = getDirectTranscript(directKey('alpha', 'old'))
      const dropped = original.some(m => m.role === 'system' && m.text.includes('draft was not restored'))
      expect(dropped).toBe(true)

      await app.type('second words')
      await delay(100)
      await app.type('\r')
      await delay(100)

      const steers = app.calls.filter(c => c.method === 'subagents.instance.steer')
      expect(steers.at(-1)?.params, app.screen()).toEqual({
        agent: 'beta',
        handle: 'new',
        session_key: 's1',
        text: 'second words'
      })
    } finally {
      app.unmount()
    }
  })

  it('settles the addressed run under a draft and sends to it', async () => {
    resetUiState()
    resetDirectChat()
    resetLiveAgents()
    resetDirectSender()
    patchUiState({ sid: 's1' })
    patchDirectChat({ instances: [row('alpha', 'old')] })
    applyDagEvent({
      payload: { nodes: [{ depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' }], run_id: 'run-1' },
      type: 'dag.run_started'
    })
    updateNode('write', 'old', 'alpha', 'running')
    const sent: [unknown, string][] = []
    bindDirectSender(async (target, text) => {
      sent.push([target, text])
    })
    const app = mount('no_turn', 'run-1/write')
    await delay(150)

    await app.type('use the old findings')
    await delay(100)

    // The poll is reading before the landing; otherwise the silence below
    // would also pass for a poll that never started.
    const whileWorking = app.calls.filter(c => c.method === 'subagents.instance.history').length
    await delay(900)
    expect(app.calls.filter(c => c.method === 'subagents.instance.history').length).toBeGreaterThan(whileWorking)

    // The addressed turn lands while the draft is still open. The transcript
    // must settle instead of following a run that is gone.
    updateNode('write', 'old', 'alpha', 'completed')
    patchDirectChat({ instances: [row('alpha', 'old', 'completed')] })
    await delay(150)

    const reads = app.calls.filter(c => c.method === 'subagents.instance.history').length
    await delay(900)
    expect(app.calls.filter(c => c.method === 'subagents.instance.history').length).toBe(reads)
    expect(app.calls.filter(c => c.method === 'subagents.instance.history').at(-1)?.params).toEqual({
      agent: 'alpha',
      handle: 'old',
      session_key: 's1'
    })

    await app.type('\r')
    await delay(100)

    // The pin still routes the words to the instance they were typed on, but
    // that run is over: they go as the next turn, with no steer to attempt.
    expect(app.calls.filter(c => c.method === 'subagents.instance.steer')).toEqual([])
    expect(sent).toEqual([[{ agent: 'alpha', handle: 'old' }, 'use the old findings']])
    app.unmount()
  })

  it('reads the settled record and draws it when the addressed run lands', async () => {
    resetUiState()
    resetDirectChat()
    resetLiveAgents()
    resetDirectSender()
    patchUiState({ sid: 's1' })
    patchDirectChat({ instances: [row('alpha', 'old')] })
    applyDagEvent({
      payload: { nodes: [{ depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' }], run_id: 'run-1' },
      type: 'dag.run_started'
    })
    updateNode('write', 'old', 'alpha', 'running')
    let landed = false
    const app = mount('injected', 'run-1/write', {
      history: () => ({
        turns: landed
          ? [
              { at_ms: 1, call_id: 'c1', content: 'use the old findings', role: 'user' },
              { at_ms: 2, call_id: 'c2', content: 'the landed reply', role: 'assistant' }
            ]
          : []
      })
    })
    await delay(150)

    await app.type('use the old findings')
    await delay(100)
    landed = true
    updateNode('write', 'old', 'alpha', 'completed')
    patchDirectChat({ instances: [row('alpha', 'old', 'completed')] })
    await delay(900)

    // The record the settled read carried is what the pane draws now.
    expect(app.screen()).toContain('the landed reply')
    const reads = app.calls.filter(c => c.method === 'subagents.instance.history').length
    await delay(900)
    expect(app.calls.filter(c => c.method === 'subagents.instance.history').length).toBe(reads)
    app.unmount()
  })

  it('keeps reading a moved run the settled read still reports as live', async () => {
    // The old handle leaves the registry while its turn is still running. The
    // settled read triggered by that must keep the live rows and keep the
    // poll alive; otherwise the final answer never arrives in a pane that only
    // looks idle.
    seedMoved()
    let landed = false
    const app = mount('injected', 'run-1/write', {
      history: () => ({
        turns: landed
          ? [
              { at_ms: 1, call_id: 'h1', content: 'the old findings', role: 'user' },
              { at_ms: 2, call_id: 'h2', content: 'the final answer', role: 'assistant' }
            ]
          : [
              { at_ms: 1, call_id: 'h1', content: 'the old findings', role: 'user' },
              { at_ms: 2, call_id: 'h2', content: 'the answer so far', role: 'assistant', live: true }
            ]
      })
    })
    await delay(150)

    await app.type('use the old findings')
    await delay(100)
    moveWrite()
    await delay(200)

    // The run outlived its registry row: the live turn stays on screen...
    expect(app.screen()).toContain('the answer so far')

    // ...and the poll keeps reading instead of stopping on the move.
    const reads = app.calls.filter(c => c.method === 'subagents.instance.history').length
    await delay(900)
    expect(app.calls.filter(c => c.method === 'subagents.instance.history').length).toBeGreaterThan(reads)

    // The first read that no longer calls the turn live settles the record.
    landed = true
    await delay(900)

    expect(app.screen()).toContain('the final answer')
    const settledReads = app.calls.filter(c => c.method === 'subagents.instance.history').length
    await delay(900)
    expect(app.calls.filter(c => c.method === 'subagents.instance.history').length).toBe(settledReads)
    app.unmount()
  })

  it('keeps reading when the pane opens on a run the record still reports live', async () => {
    // The row settles before the record does -- the runtime writes a turn's
    // terminal metadata and its rows as separate steps -- and the pane is
    // opened in that window. The view never reads as working, so the arrival
    // read is the only thing that can find the running turn, and its answer has
    // to arm the poll. Dropping it left a single snapshot on screen and nothing
    // to land the answer.
    resetUiState()
    resetDirectChat()
    resetLiveAgents()
    resetDirectSender()
    patchUiState({ sid: 's1' })
    patchDirectChat({ instances: [] })
    applyDagEvent({
      payload: { nodes: [{ depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' }], run_id: 'run-1' },
      type: 'dag.run_started'
    })
    updateNode('write', 'old', 'alpha', 'running')
    updateNode('write', 'old', 'alpha', 'completed')

    let landed = false
    const app = mount('injected', 'run-1/write', {
      history: () => ({
        turns: landed
          ? [
              { at_ms: 1, call_id: 'h1', content: 'the old findings', role: 'user' },
              { at_ms: 2, call_id: 'h2', content: 'the final answer', role: 'assistant' }
            ]
          : [
              { at_ms: 1, call_id: 'h1', content: 'the old findings', role: 'user' },
              { at_ms: 2, call_id: 'h2', content: 'the answer so far', role: 'assistant', live: true }
            ]
      })
    })
    await delay(150)

    // The arrival read carried the turn as live: its rows are drawn...
    expect(app.screen()).toContain('the answer so far')

    // ...and the poll keeps reading even though the view looks idle.
    const reads = app.calls.filter(c => c.method === 'subagents.instance.history').length
    await delay(900)
    expect(app.calls.filter(c => c.method === 'subagents.instance.history').length).toBeGreaterThan(reads)

    landed = true
    await delay(900)
    expect(app.screen()).toContain('the final answer')

    const settledReads = app.calls.filter(c => c.method === 'subagents.instance.history').length
    await delay(900)
    expect(app.calls.filter(c => c.method === 'subagents.instance.history').length).toBe(settledReads)
    app.unmount()
  })

  it('steers when a turn starts on the instance before the registry catches up', async () => {
    resetUiState()
    resetDirectChat()
    resetLiveAgents()
    resetDirectSender()
    patchUiState({ sid: 's1' })
    patchDirectChat({ instances: [row('alpha', 'old', 'completed')] })
    applyDagEvent({
      payload: { nodes: [{ depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' }], run_id: 'run-1' },
      type: 'dag.run_started'
    })
    updateNode('write', 'old', 'alpha', 'completed')
    const sent: unknown[] = []
    bindDirectSender(async (...args) => {
      sent.push(args)
    })
    const app = mount('injected', 'run-1/write')
    await delay(150)

    await app.type('use the old findings')
    await delay(100)
    // A turn starts on the instance and this client knows it at once; the
    // registry row still says the run is over.
    patchDirectChat({ running: [directKey('alpha', 'old')] })
    await delay(150)
    await app.type('\r')
    await delay(100)

    const steer = app.calls.find(c => c.method === 'subagents.instance.steer')
    expect(steer?.params, app.screen()).toEqual({
      agent: 'alpha',
      handle: 'old',
      session_key: 's1',
      text: 'use the old findings'
    })
    expect(sent).toEqual([])
    app.unmount()
  })

  it('asks the steer contract first when the moved node leaves no state behind', async () => {
    resetUiState()
    resetDirectChat()
    resetLiveAgents()
    resetDirectSender()
    patchUiState({ sid: 's1' })
    patchDirectChat({ instances: [row('alpha', 'old', 'completed'), row('beta', 'new')] })
    applyDagEvent({
      payload: { nodes: [{ depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' }], run_id: 'run-1' },
      type: 'dag.run_started'
    })
    updateNode('write', 'old', 'alpha', 'completed')
    const sent: [unknown, string][] = []
    bindDirectSender(async (target, text) => {
      sent.push([target, text])
    })
    const app = mount('no_turn', 'run-1/write')
    await delay(150)

    await app.type('use the old findings')
    await delay(100)

    // The node is handed to another instance while the draft is open; the old
    // handle leaves the registry with no word on whether its turn is still
    // running. The pin keeps the target, and the contract decides: only its
    // `no_turn` answer hands the words to a new turn.
    updateNode('write', 'other', 'gamma', 'running', ['alpha', 'gamma'])
    patchDirectChat({ instances: [row('beta', 'new'), row('gamma', 'other')] })
    await delay(150)

    await app.type('\r')
    await delay(100)

    const steers = app.calls.filter(c => c.method === 'subagents.instance.steer')
    expect(steers.map(c => c.params)).toEqual([
      { agent: 'alpha', handle: 'old', session_key: 's1', text: 'use the old findings' }
    ])
    expect(sent).toEqual([[{ agent: 'alpha', handle: 'old' }, 'use the old findings']])
    app.unmount()
  })

  it('drops the pin when Esc clears the draft', async () => {
    seedMoved()
    const app = mount('injected', 'run-1/write')
    await delay(150)

    await app.type('use the old findings')
    await delay(100)
    moveWrite()
    await delay(150)

    await app.type('\x1b')
    await delay(120)
    await app.type('use the new findings')
    await delay(100)
    await app.type('\r')
    await delay(100)

    const steers = app.calls.filter(c => c.method === 'subagents.instance.steer')
    expect(steers.at(-1)?.params, app.screen()).toEqual({
      agent: 'gamma',
      handle: 'other',
      session_key: 's1',
      text: 'use the new findings'
    })
    app.unmount()
  })

  it('drops the pin when the pane is left and re-entered', async () => {
    seedMoved()
    const app = mount('injected', 'run-1/write')
    await delay(150)

    await app.type('use the old findings')
    await delay(100)
    moveWrite()
    await delay(150)

    await app.type('\t')
    await delay(60)
    await app.type('h')
    await delay(60)
    await app.type('\r')
    await delay(150)
    await app.type('use the new findings')
    await delay(100)
    await app.type('\r')
    await delay(100)

    const steers = app.calls.filter(c => c.method === 'subagents.instance.steer')
    expect(steers.at(-1)?.params, app.screen()).toEqual({
      agent: 'gamma',
      handle: 'other',
      session_key: 's1',
      text: 'use the new findings'
    })
    app.unmount()
  })

  it('drops the pin when the draft is backspaced empty', async () => {
    seedMoved()
    const app = mount('injected', 'run-1/write')
    await delay(150)

    await app.type('stale')
    await delay(100)
    for (let i = 0; i < 5; i++) {
      await app.type('\x7f')
    }
    await delay(150)
    moveWrite()
    await delay(150)
    await app.type('fresh')
    await delay(100)
    await app.type('\r')
    await delay(100)

    const steers = app.calls.filter(c => c.method === 'subagents.instance.steer')
    expect(steers.at(-1)?.params, app.screen()).toEqual({
      agent: 'gamma',
      handle: 'other',
      session_key: 's1',
      text: 'fresh'
    })
    app.unmount()
  })

  it('falls back to a send when the run ended before the steer arrived', async () => {
    seed('running')
    const sent: [unknown, string][] = []
    bindDirectSender(async (target, text) => {
      sent.push([target, text])
    })
    const app = mount('no_turn')
    await delay(150)

    await app.type('carry on')
    await app.type('\r')
    await delay(100)

    expect(sent).toEqual([[{ agent: 'Coder', handle: 'h1' }, 'carry on']])
    // The fallback must say what happened: the words went as the next turn,
    // not as a steer into a run that no longer exists.
    expect(app.screen()).toContain('no turn to steer — sent to Coder/h1')
    app.unmount()
  })

  it('hands the text back when the run cannot be steered', async () => {
    seed('running')
    const app = mount('unsupported')
    await delay(150)

    await app.type('carry on')
    await app.type('\r')
    await delay(100)

    expect(app.screen()).toContain('cannot take a message mid-turn')
    expect(getDirectTranscript(directKey('Coder', 'h1'))).toEqual([])

    // The handed-back draft keeps the live answer, so Enter offers it again
    // to the same instance instead of finding no composer.
    await app.type('\r')
    await delay(100)

    const steers = app.calls.filter(c => c.method === 'subagents.instance.steer')
    expect(steers).toHaveLength(2)
    expect(steers[1]?.params).toEqual({ agent: 'Coder', handle: 'h1', session_key: 's1', text: 'carry on' })
    app.unmount()
  })

  it('keeps a newer draft when a late steer answer arrives', async () => {
    seed('running')
    const app = mount('injected', 't1', { holdSteer: true })
    await delay(150)

    await app.type('first words')
    await app.type('\r')
    await delay(100)

    await app.type('second words')
    await delay(100)
    app.releaseSteer('unsupported')
    await delay(150)

    await app.type('\r')
    await delay(100)

    // The refused answer must not put the old text back over the new draft.
    const steers = app.calls.filter(c => c.method === 'subagents.instance.steer')
    expect(steers.map(c => c.params.text)).toEqual(['first words', 'second words'])
    app.unmount()
  })

  it("keeps a newer submit's status when an older steer answer arrives", async () => {
    seed('running')
    const app = mount('injected', 't1', { holdSteer: true })
    try {
      await delay(150)

      await app.type('first words')
      await app.type('\r')
      await delay(100)

      // A second submit to the same instance draws the same status text while
      // the first answer is still out; neither differs by anything but the
      // submit that wrote it.
      await app.type('second words')
      await app.type('\r')
      await delay(100)
      expect(app.screen()).toContain('steering Coder/h1')

      // The first answer no longer owns the composer, and it must not clear a
      // status line the second submit is still waiting on.
      app.releaseSteer('injected')
      await delay(150)
      expect(app.screen()).toContain('steering Coder/h1')

      // The second answer is the one that lands it.
      app.releaseSteer('injected')
      await delay(150)
      expect(app.screen()).toContain('steer landed')
      expect(app.screen()).not.toContain('steering Coder/h1')
    } finally {
      app.unmount()
    }
  })

  it.each(['reject', 'unsupported', 'unknown'] as const)(
    'keeps the pane it was typed in when a late %s steer answer arrives',
    async answer => {
      resetUiState()
      resetDirectChat()
      resetLiveAgents()
      resetDirectSender()
      patchUiState({ sid: 's1' })
      patchDirectChat({ instances: [row('alpha', 'old'), row('beta', 'new')] })
      applyDagEvent({
        payload: {
          nodes: [
            { depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' },
            { depends_on: [], id: 'read', instance: 'new', subagent: 'beta' }
          ],
          run_id: 'run-1'
        },
        type: 'dag.run_started'
      })
      updateNode('write', 'old', 'alpha', 'running')
      updateNode('read', 'new', 'beta', 'running')
      const app = mount('injected', 'run-1/write', { holdSteer: true })
      await delay(150)

      await app.type('first words')
      await app.type('\r')
      await delay(100)

      // Leave the pane and open the sibling node while the answer is in flight.
      await app.type('\t')
      await app.type('h')
      await delay(80)
      await app.type('j')
      await app.type('\r')
      await delay(200)
      app.releaseSteer(answer)
      await delay(150)

      // The late answer must not paint its failure into the pane now on screen,
      // and its own steering status must not linger there.
      expect(app.screen()).not.toContain('steer failed')
      expect(app.screen()).not.toContain('cannot take a message')
      expect(app.screen()).not.toContain('unexpected answer')
      expect(app.screen()).not.toContain('steering alpha/old')

      // The words could not be restored there, so the transcript that asked for
      // them says so instead of losing the attempt silently.
      const original = getDirectTranscript(directKey('alpha', 'old'))
      const dropped = original.some(m => m.role === 'system' && m.text.includes('draft was not restored'))
      expect(dropped).toBe(true)

      await app.type('second words')
      await app.type('\r')
      await delay(100)

      // The next submit goes to the pane on screen, not to the one the stale
      // answer tried to reopen.
      const steers = app.calls.filter(c => c.method === 'subagents.instance.steer')
      expect(steers.at(-1)?.params, app.screen()).toEqual({
        agent: 'beta',
        handle: 'new',
        session_key: 's1',
        text: 'second words'
      })
      app.unmount()
    }
  )

  // Pinned here is the wording a dropped draft gets, not the moment the reset
  // tokens move. The answer is released after the navigation has committed and
  // its passive effects have run, so an implementation that bumped both tokens
  // from the reset effect would still pass. Landing an answer between that
  // commit and the effects needs control of the React root's scheduler, and no
  // arrangement of the harness's keystrokes and waits places it there
  // deterministically; that window therefore has no case in this suite.
  it('names the pane reset when the same pane is opened again before a late answer', async () => {
    seed('running')
    const app = mount('injected', 't1', { holdSteer: true })
    try {
      await delay(150)

      await app.type('first words')
      await app.type('\r')
      await delay(100)

      // Leave the pane and open the same row again: the draft is gone because
      // leaving reset it, not because the user typed since. The epoch alone
      // cannot tell those apart, and blaming the composer would name an edit
      // nobody made.
      await app.type('\t')
      await app.type('h')
      await delay(80)
      await app.type('\r')
      await delay(200)

      app.releaseSteer('unsupported')
      await delay(150)

      const noted = getDirectTranscript(directKey('Coder', 'h1'))
        .filter(m => m.role === 'system')
        .map(m => m.text)
        .join('\n')

      expect(noted).toContain('draft was not restored because the pane was reset')
      expect(noted).not.toContain('composer moved on')
      expect(noted).not.toContain('the pane changed')
    } finally {
      app.unmount()
    }
  })

  it.each(['injected', 'no_turn'] as const)(
    'does not scroll a pane opened since when a late %s answer arrives',
    async status => {
      resetUiState()
      resetDirectChat()
      resetLiveAgents()
      resetDirectSender()
      patchUiState({ sid: 's1' })
      patchDirectChat({ instances: [row('alpha', 'old'), row('beta', 'new')] })
      applyDagEvent({
        payload: {
          nodes: [
            { depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' },
            { depends_on: [], id: 'read', instance: 'new', subagent: 'beta' }
          ],
          run_id: 'run-1'
        },
        type: 'dag.run_started'
      })
      updateNode('write', 'old', 'alpha', 'running')
      updateNode('read', 'new', 'beta', 'running')
      const app = mount(status, 'run-1/write', {
        history: params =>
          params.handle === 'new' ? { turns: longTurns() } : { turns: longTurns('top-of-original') },
        holdSteer: true
      })

      try {
        await delay(150)

        await app.type('first words')
        await app.type('\r')
        await delay(100)

        // Leave the pane and open the sibling while the answer is in flight. Its
        // transcript is tall; scroll it to the top so a scroll to the bottom
        // would move the marked turn out of view. The composer and the unique
        // marker prove the sibling transcript, not the one the draft came from.
        await app.type('\t')
        await app.type('h')
        await delay(80)
        await app.type('j')
        await app.type('\r')
        await delay(250)
        await app.type('\t')
        await app.type('g')
        await delay(100)
        // Hand the keys back to the composer before reading its placeholder:
        // the line naming the addressed instance is only drawn while the
        // composer is focused, and it is what proves the composer followed the
        // pane. `g` scrolled the pane above instead.
        await app.type('\t')
        await delay(100)
        expect(app.screen()).toContain('message beta/new')
        expect(app.screen()).toContain('top-of-the-sibling')
        expect(app.screen()).not.toContain('top-of-original')
        expect(app.screen()).not.toContain('steering alpha/old')

        app.releaseSteer(status)
        await delay(200)

        // The late answer belongs to the pane the draft was typed in; it must not
        // scroll the pane opened since.
        expect(app.screen()).toContain('top-of-the-sibling')
        expect(app.screen()).not.toContain('top-of-original')
      } finally {
        // A failing assertion must not leave this overlay polling: its store
        // writes land in the next case's transcript.
        app.unmount()
      }
    }
  )

  it('keeps the words when the fallback send is refused', async () => {
    seed('running')
    const sent: unknown[] = []
    bindDirectSender(async (...args) => {
      sent.push(args)
      throw new Error('turn already in progress')
    })
    const app = mount('no_turn')
    try {
      await delay(150)

      await app.type('carry on')
      await app.type('\r')
      await delay(150)

      expect(sent).toHaveLength(1)
      expect(app.screen()).toContain('send failed: turn already in progress')
      expect(getDirectTranscript(directKey('Coder', 'h1')).filter(m => m.role === 'user')).toEqual([])

      // The refused words are back in the composer, addressed to the same
      // instance, so Enter offers them again.
      await app.type('\r')
      await delay(150)

      const steers = app.calls.filter(c => c.method === 'subagents.instance.steer')
      expect(steers).toHaveLength(2)
      expect(steers[1]?.params).toEqual({ agent: 'Coder', handle: 'h1', session_key: 's1', text: 'carry on' })
    } finally {
      app.unmount()
    }
  })

  it('names the pane change when a refused send can no longer restore the draft', async () => {
    resetUiState()
    resetDirectChat()
    resetLiveAgents()
    resetDirectSender()
    patchUiState({ sid: 's1' })
    patchDirectChat({ instances: [row('alpha', 'old', 'completed'), row('beta', 'new')] })
    applyDagEvent({
      payload: {
        nodes: [
          { depends_on: [], id: 'write', instance: 'old', subagent: 'alpha' },
          { depends_on: [], id: 'read', instance: 'new', subagent: 'beta' }
        ],
        run_id: 'run-1'
      },
      type: 'dag.run_started'
    })
    updateNode('write', 'old', 'alpha', 'completed')
    updateNode('read', 'new', 'beta', 'running')

    let rejectSend: (e: Error) => void = () => {}

    bindDirectSender(
      async () =>
        await new Promise<void>((_, reject) => {
          rejectSend = reject
        })
    )

    const app = mount('injected', 'run-1/write')
    try {
      await delay(150)

      await app.type('first words')
      await app.type('\r')
      await delay(100)

      // Leave the pane while the send is still out.
      await app.type('\t')
      await app.type('h')
      await delay(80)
      await app.type('j')
      await app.type('\r')
      await delay(200)
      expect(app.screen()).toContain('beta/new')

      rejectSend(new Error('transport lost'))
      await delay(200)

      // The words could not be restored there, so the failure row names the
      // cause that still holds; the raw error alone would lose the attempt.
      const noted = getDirectTranscript(directKey('alpha', 'old'))
      const failure = noted.find(m => m.role === 'system')
      expect(failure?.text).toContain('send failed: transport lost')
      expect(failure?.text).toContain('the draft was not restored because the pane changed')

      // The refused send removed its own echo; nothing of the words survives.
      expect(noted.filter(m => m.role === 'user')).toEqual([])

      // The failure stays in the transcript that asked, not in the pane now on
      // screen.
      expect(app.screen()).not.toContain('send failed: transport lost')
    } finally {
      app.unmount()
    }
  })

  it('keeps the draft when the steer answer is not one the contract defines', async () => {
    seed('running')
    const sent: unknown[] = []
    bindDirectSender(async (...args) => {
      sent.push(args)
    })
    const app = mount('unknown')
    await delay(150)

    await app.type('carry on')
    await app.type('\r')
    await delay(150)

    // An answer outside injected/no_turn/unsupported is not a send.
    expect(sent).toEqual([])
    expect(app.screen()).toContain('unexpected answer')

    await app.type('\r')
    await delay(100)

    const steers = app.calls.filter(c => c.method === 'subagents.instance.steer')
    expect(steers).toHaveLength(2)
    expect(steers[1]?.params).toEqual({ agent: 'Coder', handle: 'h1', session_key: 's1', text: 'carry on' })
    app.unmount()
  })

  it('does not call the fallback send sent before it lands', async () => {
    seed('running')
    let releaseSend: null | (() => void) = null
    bindDirectSender(
      async () =>
        await new Promise<void>(resolve => {
          releaseSend = resolve
        })
    )
    const app = mount('no_turn')
    await delay(150)

    await app.type('carry on')
    await app.type('\r')
    await delay(200)

    expect(app.screen()).not.toContain('no turn to steer')
    releaseSend?.()
    await delay(100)
    expect(app.screen()).toContain('no turn to steer — sent to Coder/h1')
    app.unmount()
  })

  it('restores the draft and its instance when the steer call fails', async () => {
    seed('running')
    const sent: unknown[] = []
    bindDirectSender(async (...args) => {
      sent.push(args)
    })
    const app = mount('reject')
    await delay(150)

    await app.type('carry on')
    await app.type('\r')
    await delay(100)

    expect(app.screen()).toContain('steer failed: boom')
    expect(sent).toEqual([])

    // The handed-back draft keeps its address: Enter tries the same instance
    // again instead of finding an empty composer.
    await app.type('\r')
    await delay(100)

    const steers = app.calls.filter(c => c.method === 'subagents.instance.steer')
    expect(steers).toHaveLength(2)
    expect(steers[1]?.params).toEqual({ agent: 'Coder', handle: 'h1', session_key: 's1', text: 'carry on' })
    app.unmount()
  })
})
