// SPDX-License-Identifier: MIT
// Copyright (c) 2026 EverMind.
// See NOTICES.md.
//
// The 16-color completion menu paints the current row on a bright yellow
// background. The palette's own `label`/`muted` roles are brightBlack there,
// and brightBlack on brightYellow is only 3.7:1 -- so the current row draws
// its text with the palette's `completionCurrentFg` instead. This renders the
// menu at tier 1 and reads the cell styles back off a terminal model.

import { Box, renderSync } from '@hermes/ink'
import React from 'react'
import { PassThrough } from 'stream'
import { describe, expect, it } from 'vitest'

import type { CompletionItem, GatewayServices } from '../app/interfaces.js'

import { GatewayProvider } from '../app/gatewayContext.js'
import { resetOverlayState } from '../app/overlayStore.js'
import { patchUiState, resetUiState } from '../app/uiStore.js'
import { FloatingOverlays } from '../components/appOverlays.js'
import { resolveTheme } from '../theme.js'
import { TerminalScreen } from './support/terminalScreen.js'

const gwServices = { gw: {}, rpc: async () => null } as unknown as GatewayServices

const COMPLETIONS: CompletionItem[] = [
  { display: '/help', text: '/help' },
  { display: '/model', meta: 'switch model', text: '/model' }
]

const renderMenu = async (): Promise<TerminalScreen> => {
  resetUiState()
  resetOverlayState()
  patchUiState({ theme: resolveTheme('dark', 1) })

  const stdout = new PassThrough()
  const stdin = new PassThrough()
  const stderr = new PassThrough()
  const screen = new TerminalScreen(80, 12)

  Object.assign(stdout, { columns: 80, isTTY: true, rows: 12 })
  Object.assign(stdin, { isTTY: true, ref: () => {}, setRawMode: () => {}, unref: () => {} })
  Object.assign(stderr, { isTTY: true })
  stdout.on('data', chunk => screen.write(chunk.toString()))

  const instance = renderSync(
    <GatewayProvider value={gwServices}>
      <Box height={12}>
        <FloatingOverlays
          cols={80}
          compIdx={1}
          completions={COMPLETIONS}
          onModelSelect={() => {}}
          onPickerDeleteActive={() => {}}
          onPickerSelect={() => {}}
          pagerPageSize={10}
        />
      </Box>
    </GatewayProvider>,
    {
      patchConsole: false,
      stderr: stderr as NodeJS.WriteStream,
      stdin: stdin as NodeJS.ReadStream,
      stdout: stdout as NodeJS.WriteStream
    }
  )

  await new Promise(resolve => setTimeout(resolve, 40))
  instance.unmount()
  instance.cleanup()

  return screen
}

const styleOf = (screen: TerminalScreen, needle: string) => {
  const lines = screen.text().split('\n')
  const row = lines.findIndex(line => line.includes(needle))
  const line = lines[row] ?? ''

  return screen.styleAt(line.indexOf(needle), row)
}

describe('16-color completion highlight', () => {
  it('draws the current row in black on the bright yellow highlight', async () => {
    const screen = await renderMenu()

    // Black on brightYellow = 19.6:1 against the xterm default palette.
    expect(styleOf(screen, '/model')).toBe('fg:30,bg:103,bold')
    expect(styleOf(screen, 'switch model')).toBe('fg:30,bg:103')
  })

  it('keeps the current row distinguishable from the rows around it', async () => {
    const screen = await renderMenu()

    // The rows around it stay brightBlack on black.
    expect(styleOf(screen, '/help')).toBe('fg:90,bg:40,bold')
    expect(styleOf(screen, '/model')).not.toBe(styleOf(screen, '/help'))
  })
})
