// SPDX-License-Identifier: MIT
// Copyright (c) 2026 EverMind.
// See NOTICES.md.

import { renderSync } from '@hermes/ink'
import React from 'react'
import { PassThrough } from 'stream'
import { describe, expect, it } from 'vitest'

import { SkillsHub } from '../components/skillsHub.js'
import { DEFAULT_THEME } from '../theme.js'

const delay = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))

const ESC_RE = new RegExp(String.fromCharCode(27), 'g')
const normalize = (raw: string) =>
  raw
    .replace(new RegExp(`${String.fromCharCode(27)}\\[[0-9;?<>=]*[a-zA-Z]`, 'g'), ' ')
    .replace(new RegExp(`${String.fromCharCode(27)}\\][^\\u0007]*\\u0007?`, 'g'), ' ')
    .replace(ESC_RE, ' ')
    .replace(/\s+/g, ' ')

const mount = () => {
  const gw = {
    request: async (method: string, params: Record<string, unknown> = {}) => {
      if (method === 'skills.manage' && params.action === 'list') {
        return {
          skills: {
            workspace: [
              { blocked: false, name: 'active', source: 'workspace' },
              { blocked: true, name: 'paused', source: 'workspace' }
            ]
          }
        }
      }
      return {}
    }
  }
  const stdout = new PassThrough()
  const stdin = new PassThrough()
  const stderr = new PassThrough()
  let output = ''

  Object.assign(stdout, { columns: 100, isTTY: true, rows: 40 })
  Object.assign(stdin, { isTTY: true, ref: () => {}, setRawMode: () => {}, unref: () => {} })
  Object.assign(stderr, { isTTY: true })
  stdout.on('data', chunk => {
    output += chunk.toString()
  })

  const instance = renderSync(<SkillsHub gw={gw as never} onClose={() => {}} t={DEFAULT_THEME} />, {
    patchConsole: false,
    stderr: stderr as never,
    stdin: stdin as never,
    stdout: stdout as never
  })

  return {
    frame: () => normalize(output),
    type: async (s: string) => {
      stdin.write(s)
      await delay(80)
    },
    unmount: () => {
      instance.unmount()
      instance.cleanup()
    }
  }
}

const waitForFrame = async (app: ReturnType<typeof mount>, text: string) => {
  for (let i = 0; i < 40; i++) {
    if (app.frame().includes(text)) {
      return
    }
    await delay(30)
  }
  expect(app.frame()).toContain(text)
}

describe('SkillsHub blocked marker', () => {
  it('marks a blocked skill without hiding it', async () => {
    const app = mount()

    await waitForFrame(app, 'workspace')
    await app.type('\r')
    await waitForFrame(app, 'paused [blocked]')

    expect(app.frame()).toContain('active')
    expect(app.frame()).not.toContain('active [blocked]')
    app.unmount()
  })
})
