// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { resetTranslator, setCode } from '../../i18n/t'
import { _resetForTests, get } from '../ctxWindow'
import { applyUsage } from './ctxReport'

beforeEach(() => {
  resetTranslator()
  setCode('en')
  _resetForTests()
})

afterEach(() => {
  _resetForTests()
  resetTranslator()
})

describe('a usage report on the context ring', () => {
  it('draws the window the report measured', () => {
    applyUsage({ context_used: 7000, context_max: 40000 })
    expect(get().tip).toBe('Context 7.0k/40k 18%')
  })

  it('stands the fallback in only for a report that measured no window', () => {
    applyUsage({ context_used: 0, context_max: 40000 }, 3100)
    expect(get().tip).toBe('Context 3.1k/40k 8%')
    applyUsage({ context_used: 7000, context_max: 40000 }, 3100)
    expect(get().tip).toBe('Context 7.0k/40k 18%')
  })

  it("keeps a resumed session's zero, which is an empty session and not a gap", () => {
    applyUsage({ context_used: 7000, context_max: 40000 })
    applyUsage({ context_used: 0, context_max: 40000 })
    expect(get().tip).toBe('Context 0/40k 0%')
  })

  it('moves nothing without a report', () => {
    applyUsage({ context_used: 7000, context_max: 40000 })
    applyUsage(undefined)
    expect(get().tip).toBe('Context 7.0k/40k 18%')
  })

  /* A live turn the loop cannot attribute states an explicit zero window. That
     is "unknown", and drawing its fill on the previous denominator would show a
     measurement nobody made; the next positive report brings the ring back. */
  it('hides the ring when a live turn states an unknown window', () => {
    applyUsage({ context_used: 7000, context_max: 40000 })
    applyUsage({ context_used: 9000, context_max: 0 }, undefined, true)
    expect(get().shown).toBe(false)
    expect(get().max).toBe(0)
    applyUsage({ context_used: 9000, context_max: 40000 }, undefined, true)
    expect(get().tip).toBe('Context 9.0k/40k 23%')
  })

  /* The same zero on a resumed session is the reading of an empty session, and
     a report that omits the field keeps whatever the last window was: neither
     is a live refusal to state a denominator. */
  it('keeps the replayed reading on the old rule', () => {
    applyUsage({ context_used: 7000, context_max: 40000 })
    applyUsage({ context_used: 2500, context_max: 0 })
    expect(get()).toMatchObject({ shown: true, used: 2500, max: 40000 })
    applyUsage({ context_used: 6000 }, undefined, true)
    expect(get()).toMatchObject({ shown: true, used: 6000, max: 40000 })
    applyUsage({ context_used: 0, context_max: 0 }, undefined, true)
    expect(get()).toMatchObject({ shown: true, used: 0, max: 40000 })
  })

  /* The third field the wire carries, through the one path that puts a report
     on the store: without this the popover's rows are only ever tested by
     calling `set` directly, so dropping the argument from `applyUsage` leaves
     every suite green and the browser's card empty. */
  it('carries the window divided onto the popover', () => {
    applyUsage({
      context_used: 175_600,
      context_max: 200_000,
      context_parts: {
        system: 4_200,
        reasoning: 3_000,
        tools: 12_800,
        tool_calls: 40_900,
        conversation: 108_600,
        files: 1_500,
        memory: 2_100,
        skills: 3_300,
      },
    })
    expect(get().parts).toEqual({
      system: 4_200,
      reasoning: 3_000,
      tools: 12_800,
      tool_calls: 40_900,
      conversation: 108_600,
      files: 1_500,
      memory: 2_100,
      skills: 3_300,
    })
  })
})
