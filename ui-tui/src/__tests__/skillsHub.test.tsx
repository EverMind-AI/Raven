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

const mount = (response: { rows?: unknown; skills?: unknown }, columns = 100) => {
  const requests: Array<Record<string, unknown>> = []
  const gw = {
    request: async (method: string, params: Record<string, unknown> = {}) => {
      requests.push({ method, ...params })
      if (method === 'skills.manage' && params.action === 'list') {
        return response
      }
      return {}
    }
  }
  const stdout = new PassThrough()
  const stdin = new PassThrough()
  const stderr = new PassThrough()
  let output = ''

  Object.assign(stdout, { columns, isTTY: true, rows: 40 })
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
    requests,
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

const BLOCKED_FIRST = {
  rows: {
    workspace: [
      { blocked: true, name: 'paused', source: 'workspace' },
      { blocked: false, name: 'active', source: 'workspace' }
    ]
  }
}

const waitForRequests = async (
  app: ReturnType<typeof mount>,
  action: string,
  count = 1
): Promise<Array<Record<string, unknown>>> => {
  for (let i = 0; i < 40; i++) {
    const found = app.requests.filter(request => request.action === action)
    if (found.length >= count) {
      return found
    }
    await delay(30)
  }
  throw new Error(`timed out waiting for ${count} ${action} request(s): ${JSON.stringify(app.requests)}`)
}

describe('SkillsHub blocked marker', () => {
  it('marks a blocked skill without hiding it', async () => {
    const app = mount({
      skills: {
        workspace: [
          { blocked: false, name: 'active', source: 'workspace' },
          { blocked: true, name: 'paused', source: 'workspace' }
        ]
      }
    })

    await waitForFrame(app, 'workspace')
    await app.type('\r')
    await waitForFrame(app, '[blocked] paused')

    expect(app.frame()).toContain('active')
    expect(app.frame()).not.toContain('[blocked] active')
    app.unmount()
  })

  it('prefers the additive rows when the legacy names ride along', async () => {
    // The list answers `skills` as bare names for older clients and puts the
    // block state in `rows`; the overlay must read `rows`, not the names.
    const app = mount({
      skills: { workspace: ['active', 'paused'] },
      rows: {
        workspace: [
          { blocked: false, name: 'active', source: 'workspace' },
          { blocked: true, name: 'paused', source: 'workspace' }
        ]
      }
    })

    await waitForFrame(app, 'workspace')
    await app.type('\r')
    await waitForFrame(app, '[blocked] paused')

    expect(app.frame()).toContain('active')
    expect(app.frame()).not.toContain('undefined')
    app.unmount()
  })

  it('keeps a source group named __proto__ in the skills hub', async () => {
    // A nested skill's group is its first directory segment, and a directory
    // may legally be called `__proto__`. Rebuilding the read map by plain
    // assignment would drop that key, so the category would never be listed.
    const app = mount({
      rows: { ['__proto__']: [{ blocked: false, name: 'nested', source: '__proto__' }] }
    })

    await waitForFrame(app, '__proto__')
    await app.type('\r')
    await waitForFrame(app, 'nested')

    expect(app.frame()).not.toContain('undefined')
    app.unmount()
  })

  it('asks the server for the rows before it reads them', async () => {
    // The rows only ride on an explicit opt-in, so a client that reads them
    // has to send `include_rows`; a server that predates the flag ignores it
    // and the bare names below still draw.
    const app = mount({ skills: { workspace: ['active', 'paused'] } })

    await waitForFrame(app, 'workspace')

    const list = app.requests.find(params => params.action === 'list')
    expect(list?.include_rows).toBe(true)
    app.unmount()
  })

  it('shows a bare-name list from an older server without inventing fields', async () => {
    // A server that predates the row shape sends the names alone. Read as a
    // row, every field of a bare name is undefined, and the overlay draws
    // "undefined" for a skill that is really there.
    const app = mount({ skills: { workspace: ['active', 'paused'] } })

    await waitForFrame(app, 'workspace')
    await app.type('\r')
    await waitForFrame(app, 'paused')

    expect(app.frame()).toContain('active')
    expect(app.frame()).not.toContain('undefined')
    app.unmount()
  })

  it('keeps the marker readable when the name overruns a narrow overlay', async () => {
    const app = mount(
      {
        skills: {
          workspace: [{ blocked: true, name: 'a-name-long-enough-to-overrun-the-overlay-width', source: 'workspace' }]
        }
      },
      40
    )

    await waitForFrame(app, 'workspace')
    await app.type('\r')
    await waitForFrame(app, '[blocked]')

    expect(app.frame()).not.toContain('undefined')
    app.unmount()
  })

  it('inspects a blocked skill by its bare name when Enter opens it', async () => {
    const app = mount(BLOCKED_FIRST)

    await waitForFrame(app, 'workspace')
    await app.type('\r')
    await waitForFrame(app, '[blocked] paused')
    await app.type('\r')

    const [inspect] = await waitForRequests(app, 'inspect')

    expect(inspect?.method).toBe('skills.manage')
    expect(inspect?.query).toBe('paused')
    expect(inspect?.query).not.toBe('[blocked] paused')
    expect(typeof inspect?.query).toBe('string')
    app.unmount()
  })

  it('inspects a blocked skill by its bare name from the number shortcut', async () => {
    const app = mount(BLOCKED_FIRST)

    await waitForFrame(app, 'workspace')
    await app.type('\r')
    await waitForFrame(app, '[blocked] paused')
    await app.type('1')

    const [inspect] = await waitForRequests(app, 'inspect')

    expect(inspect?.method).toBe('skills.manage')
    expect(inspect?.query).toBe('paused')
    expect(inspect?.query).not.toBe('[blocked] paused')
    expect(typeof inspect?.query).toBe('string')
    app.unmount()
  })

  it('keeps the actions shortcuts and install on the bare skill name', async () => {
    const app = mount(BLOCKED_FIRST)

    await waitForFrame(app, 'workspace')
    await app.type('\r')
    await waitForFrame(app, '[blocked] paused')
    await app.type('\r')
    await waitForRequests(app, 'inspect')

    await app.type('i')
    const inspected = await waitForRequests(app, 'inspect', 2)

    await app.type('x')
    const installed = await waitForRequests(app, 'install')

    for (const request of [...inspected, ...installed]) {
      expect(request.method).toBe('skills.manage')
      expect(typeof request.query).toBe('string')
      expect(request.query).toBe('paused')
      expect(request.query).not.toBe('[blocked] paused')
    }
    app.unmount()
  })
})
