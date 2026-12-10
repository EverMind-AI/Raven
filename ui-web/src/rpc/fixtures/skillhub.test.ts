import { describe, expect, it } from 'vitest'

import { FixtureTransport } from '../fixtureTransport'
import { demoFixtures } from './index'
import { createSkillhub } from './skillhub'

import type { ExtFixture } from './ext'

const transport = () => new FixtureTransport(demoFixtures)

const list = async (params: Record<string, unknown> = {}) =>
  transport().call('skills.manage', { action: 'list', ...params })

describe('the offline skills.manage list', () => {
  it('groups each row into the bucket its own source names, sorted', async () => {
    /* The live listing pairs the bucket with the row's `source` and sorts
       both levels; the offline answer exercises the same contract, so a page
       reading it offline reads what a gateway would send. */
    const answer = await list({ include_rows: true })

    const buckets = Object.keys(answer.rows ?? {})
    expect(buckets).toEqual([...buckets].sort())
    for (const [bucket, rows] of Object.entries(answer.rows ?? {})) {
      const names = rows.map((row) => row.name)
      expect(names).toEqual([...names].sort())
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
})
