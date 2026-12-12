// SPDX-License-Identifier: MIT
// Copyright (c) 2026 EverMind.
// See NOTICES.md.

import { describe, expect, it } from 'vitest'

import { skillLabel, skillRows } from '../domain/skills.js'
import { setLocale } from '../i18n/index.js'
import { UI_TEXT } from '../i18n/messages.generated.js'

describe('skillRows', () => {
  it('reads the row shape the current server sends', () => {
    const rows = skillRows({
      builtin: [{ blocked: true, name: 'paused', source: 'builtin' }],
      workspace: [{ blocked: false, name: 'active', source: 'workspace' }]
    })

    expect(rows).toEqual({
      builtin: [{ blocked: true, name: 'paused', source: 'builtin' }],
      workspace: [{ blocked: false, name: 'active', source: 'workspace' }]
    })
  })

  it('reads a bare-name list as rows without block state', () => {
    // A server that predates the row shape sends the names alone. Read as a
    // row, every other field of a bare name is undefined.
    const rows = skillRows({ workspace: ['active', 'paused'] })

    expect(rows.workspace).toHaveLength(2)
    expect(rows.workspace[0]).toEqual({ name: 'active' })
    expect(rows.workspace[1]).toEqual({ name: 'paused' })
    expect(rows.workspace[0]?.blocked).toBeUndefined()
  })

  it('keeps a source group named __proto__', () => {
    // A nested skill's group is its first directory segment, and a directory
    // may legally be called `__proto__`. Built by plain assignment that key
    // would set the prototype instead of adding a group, so both surfaces
    // would silently drop every skill under it.
    const rows = skillRows({
      ['__proto__']: [{ blocked: false, name: 'nested', source: '__proto__' }],
      workspace: [{ blocked: true, name: 'paused', source: 'workspace' }]
    })

    expect(Object.keys(rows).sort()).toEqual(['__proto__', 'workspace'])
    expect(rows['__proto__']).toEqual([{ blocked: false, name: 'nested', source: '__proto__' }])
    expect(rows.workspace).toEqual([{ blocked: true, name: 'paused', source: 'workspace' }])
  })

  it('keeps a bare-name group named __proto__ from an older server', () => {
    const rows = skillRows({ ['__proto__']: ['nested'] })

    expect(Object.keys(rows)).toEqual(['__proto__'])
    expect(rows['__proto__']).toEqual([{ name: 'nested' }])
  })

  it('drops an entry that carries no name', () => {
    const rows = skillRows({ workspace: [{ blocked: false }, 'active', null, 7] })

    expect(rows.workspace).toEqual([{ name: 'active' }])
  })

  it('reads a missing or shapeless list as no rows', () => {
    expect(skillRows(undefined)).toEqual({})
    expect(skillRows(null)).toEqual({})
    expect(skillRows('skills')).toEqual({})
    expect(skillRows({ workspace: 'active' })).toEqual({})
  })
})

describe('skillLabel', () => {
  it('leads with the marker, so a narrow panel cuts the name and not the marker', () => {
    expect(skillLabel({ blocked: true, name: 'paused' })).toBe('[blocked] paused')
    expect(skillLabel({ blocked: false, name: 'paused' })).toBe('paused')
    expect(skillLabel({ name: 'paused' })).toBe('paused')
  })

  it('draws the marker in the active locale', () => {
    const english = UI_TEXT.en['gui.skills.blocked']

    expect(skillLabel({ blocked: true, name: 'paused' })).toBe(`${english} paused`)

    setLocale('zh')

    try {
      expect(UI_TEXT.zh['gui.skills.blocked']).not.toBe(english)
      expect(skillLabel({ blocked: true, name: 'paused' })).toBe(`${UI_TEXT.zh['gui.skills.blocked']} paused`)
    } finally {
      setLocale('en')
    }
  })
})
