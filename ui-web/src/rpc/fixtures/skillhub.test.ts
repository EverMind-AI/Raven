import { describe, expect, it } from 'vitest'

import { FixtureTransport } from '../fixtureTransport'
import { demoFixtures } from './index'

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
})
