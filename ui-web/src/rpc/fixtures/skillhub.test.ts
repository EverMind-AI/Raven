import { describe, expect, it } from 'vitest'

import { FixtureTransport } from '../fixtureTransport'
import { demoFixtures } from './index'
import { byCodePoint, createSkillhub } from './skillhub'

import type { ExtFixture } from './ext'

const transport = () => new FixtureTransport(demoFixtures)

const list = async (params: Record<string, unknown> = {}) =>
  transport().call('skills.manage', { action: 'list', ...params })

const extWith = (skills: ExtFixture['skills']): ExtFixture => ({
  fixtures: {},
  skills,
  plugins: [],
  mcp: [],
  disabledTools: [],
  disabledPlugins: [],
  websearchOn: () => false,
})

const listFrom = async (ext: ExtFixture, params: Record<string, unknown> = {}) => {
  const fixtureTransport = new FixtureTransport(
    createSkillhub({ now: () => 0, emit: () => {}, schedule: () => {} }, ext).fixtures,
  )
  return fixtureTransport.call('skills.manage', { action: 'list', ...params })
}

describe('the offline skills.manage list', () => {
  it('groups each row into the bucket its own source names, sorted', async () => {
    /* The live listing pairs the bucket with the row's `source` and sorts
       both levels; the offline answer exercises the same contract, so a page
       reading it offline reads what a gateway would send. */
    const answer = await list({ include_rows: true })

    const buckets = Object.keys(answer.rows ?? {})
    expect(buckets).toEqual([...buckets].sort(byCodePoint))
    for (const [bucket, rows] of Object.entries(answer.rows ?? {})) {
      const names = rows.map((row) => row.name)
      expect(names).toEqual([...names].sort(byCodePoint))
      for (const row of rows) expect(row.source).toBe(bucket)
    }
    expect(Object.keys(answer.skills ?? {})).toEqual(buckets)
  })

  it('keeps the bare-name shape alone in the default answer', async () => {
    const answer = await list()

    expect(answer.skills).toBeTruthy()
    expect(answer.rows).toBeUndefined()
  })

  it('keeps a source named __proto__ as its own bucket', async () => {
    /* A source is a directory name, so `__proto__` is a legal one. A plain
       object would send the lookup through Object.prototype instead of
       creating a bucket, and the push onto the inherited value would throw. */
    const ext: ExtFixture = {
      fixtures: {},
      skills: [
        {
          name: 'nested-skill',
          description: '',
          source: '__proto__',
          always: false,
          hub: false,
          hub_id: '',
          blocked: false,
        },
      ],
      plugins: [],
      mcp: [],
      disabledTools: [],
      disabledPlugins: [],
      websearchOn: () => false,
    }
    const fixtureTransport = new FixtureTransport(
      createSkillhub({ now: () => 0, emit: () => {}, schedule: () => {} }, ext).fixtures,
    )

    const answer = await fixtureTransport.call('skills.manage', { action: 'list', include_rows: true })

    expect(Object.keys(answer.skills ?? {})).toEqual(['__proto__'])
    expect(answer.skills?.['__proto__']).toEqual(['nested-skill'])
    expect(answer.rows?.['__proto__']).toEqual([{ blocked: false, name: 'nested-skill', source: '__proto__' }])
  })

  it('orders names by code point, where the gateway sorts', async () => {
    /* One name opens with an astral character and the other with a BMP one in
       U+E000..U+FFFF: a UTF-16 comparison puts the astral name first, while
       Python's code point comparison puts the BMP name first. */
    const answer = await listFrom(
      extWith([
        {
          name: '\u{1F600}-skill',
          description: '',
          source: 'workspace',
          always: false,
          hub: false,
          hub_id: '',
          blocked: false,
        },
        {
          name: '\uE000-skill',
          description: '',
          source: 'workspace',
          always: false,
          hub: false,
          hub_id: '',
          blocked: false,
        },
      ]),
      { include_rows: true },
    )

    expect(answer.skills?.workspace).toEqual(['\uE000-skill', '\u{1F600}-skill'])
    expect(answer.rows?.workspace?.map((row) => row.name)).toEqual(['\uE000-skill', '\u{1F600}-skill'])
  })

  it('orders bucket names by code point, where the gateway sorts', async () => {
    const answer = await listFrom(
      extWith([
        {
          name: 'astral',
          description: '',
          source: '\u{1F600}',
          always: false,
          hub: false,
          hub_id: '',
          blocked: false,
        },
        {
          name: 'private-use',
          description: '',
          source: '\uE000',
          always: false,
          hub: false,
          hub_id: '',
          blocked: false,
        },
      ]),
      { include_rows: true },
    )

    expect(Object.keys(answer.skills ?? {})).toEqual(['\uE000', '\u{1F600}'])
    expect(Object.keys(answer.rows ?? {})).toEqual(['\uE000', '\u{1F600}'])
  })
})
