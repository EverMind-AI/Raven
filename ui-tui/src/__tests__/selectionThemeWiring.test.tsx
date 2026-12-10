// SPDX-License-Identifier: MIT
// Copyright (c) 2026 EverMind.
// See NOTICES.md.
//
// The app hands the active theme's selection colors to the ink instance on
// mount and whenever the theme changes. Selection is painted by ink's own
// StylePool, so the effect is the only link between the theme and what a
// selected cell looks like; without it the theme's selection colors are dead
// values. The foreground half had no test: deleting its effect left the whole
// suite green.

import type * as Ink from '@hermes/ink'

import React from 'react'
import { PassThrough } from 'stream'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { GatewayClient } from '../gatewayClientStub.js'

const selection = vi.hoisted(() => ({
  clearSelection: vi.fn(),
  copySelection: vi.fn(async () => ({ path: null, text: '' })),
  copySelectionNoClear: vi.fn(async () => ({ path: null, text: '' })),
  getState: vi.fn(() => null),
  hasSelection: vi.fn(() => false),
  setSelectionBgColor: vi.fn(),
  setSelectionFgColor: vi.fn(),
  subscribe: vi.fn(() => () => {}),
  version: vi.fn(() => 0)
}))

vi.mock('@hermes/ink', async importOriginal => {
  const actual = await importOriginal<typeof Ink>()

  return {
    ...actual,
    useApp: () => ({ exit: () => {} }),
    useHasSelection: () => false,
    useInput: () => {},
    useSelection: () => selection,
    useStdin: () => ({
      internal_exitOnCtrlC: false,
      isRawModeSupported: false,
      setRawMode: () => {},
      stdin: process.stdin
    }),
    useStdout: () => ({ stdout: undefined }),
    useTerminalTitle: () => {}
  }
})

const { renderSync, Text } = await import('@hermes/ink')
const { useMainApp } = await import('../app/useMainApp.js')
const { GatewayClientStub } = await import('../gatewayClientStub.js')
const { patchUiState, resetUiState } = await import('../app/uiStore.js')
const { DEFAULT_THEME } = await import('../theme.js')
const { patchDirectChat, resetDirectChat } = await import('../app/directChatStore.js')

const flush = () => new Promise(resolve => setTimeout(resolve, 25))

const waitFor = async (assertion: () => void) => {
  const deadline = Date.now() + 1000

  for (;;) {
    try {
      assertion()

      return
    } catch (err) {
      if (Date.now() > deadline) {
        throw err
      }

      await new Promise(resolve => setTimeout(resolve, 10))
    }
  }
}

function Harness({ gw }: { gw: GatewayClient }) {
  useMainApp(gw)

  return <Text>harness</Text>
}

const mount = (element: React.ReactElement) => {
  const stdout = new PassThrough()
  const stdin = new PassThrough()
  const stderr = new PassThrough()

  Object.assign(stdout, { columns: 80, isTTY: true, rows: 24 })
  Object.assign(stdin, { isTTY: true, ref: () => {}, setRawMode: () => {}, unref: () => {} })
  Object.assign(stderr, { isTTY: true })

  return renderSync(element, {
    patchConsole: false,
    stderr: stderr as NodeJS.WriteStream,
    stdin: stdin as NodeJS.ReadStream,
    stdout: stdout as NodeJS.WriteStream
  })
}

describe('selection theme wiring', () => {
  afterEach(() => {
    resetUiState()
    resetDirectChat()
    vi.clearAllMocks()
  })

  it('pushes the theme selection foreground to ink on mount and on theme change', async () => {
    resetUiState()

    const instance = mount(<Harness gw={new GatewayClientStub() as unknown as GatewayClient} />)

    await flush()

    await waitFor(() => expect(selection.setSelectionFgColor).toHaveBeenLastCalledWith(DEFAULT_THEME.color.selectionFg))

    const next = {
      ...DEFAULT_THEME,
      color: {
        ...DEFAULT_THEME.color,
        selectionBg: 'ansi:cyan',
        selectionFg: 'ansi:black'
      }
    }

    patchUiState({ theme: next })

    await waitFor(() => expect(selection.setSelectionFgColor).toHaveBeenLastCalledWith('ansi:black'))
    await waitFor(() => expect(selection.setSelectionBgColor).toHaveBeenLastCalledWith('ansi:cyan'))

    instance.unmount()
    instance.cleanup()
  })

  // Not a theme case. It rides this file's mounted `useMainApp` harness, the only
  // one that renders the chat view with an ink mock and a stub gateway, to prove
  // the view hands its arrival read to the poll instead of discarding it.
  describe('the direct view arrival read', () => {
    it('arms the poll when the idle view finds a live run', async () => {
      // The view is idle, so no working signal can arm its poll. Only the
      // arrival read's answer can, and a second history read proves the sink
      // in useMainApp was fed instead of discarded.
      resetUiState()
      resetDirectChat()
      patchUiState({ sid: 's1' })

      let historyCalls = 0

      class HistoryGateway extends GatewayClientStub {
        async request<T = unknown>(method: string, params: Record<string, unknown> = {}): Promise<T> {
          if (method === 'subagents.instance.history') {
            historyCalls += 1

            return {
              turns: [
                { at_ms: 1, call_id: 'u', content: 'the task', role: 'user' },
                { at_ms: 2, call_id: 'a', content: 'the answer so far', live: true, role: 'assistant' }
              ]
            } as unknown as T
          }

          return super.request<T>(method, params)
        }
      }

      patchDirectChat({
        active: { agent: 'alpha', handle: 'old' },
        instances: [
          { agent: 'alpha', handle: 'old', kind: 'cli', resumable: true, sessionKey: 's1', status: 'completed' }
        ]
      })

      const instance = mount(<Harness gw={new HistoryGateway() as unknown as GatewayClient} />)

      // The arrival read is the first call; the poll's own immediate read is
      // the second, and the interval keeps it going while the view stays idle.
      await waitFor(() => expect(historyCalls).toBeGreaterThanOrEqual(2))

      const afterPoll = historyCalls
      await waitFor(() => expect(historyCalls).toBeGreaterThan(afterPoll))

      instance.unmount()
      instance.cleanup()
    })
  })
})
