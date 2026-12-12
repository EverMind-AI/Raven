/* The popover's grid: the window drawn as cells.
 *
 * The rule under test is the one that maps a window onto its cells: how many
 * there are, which part each one belongs to, and the swatch it wears.
 */
import { describe, expect, it } from 'vitest'

import { CELLS, ctxCells, groupTotal, PARTS, ROWS, SWATCH, TOOL_PARTS } from './ctxGrid'

const parts = (
  over: Partial<
    Record<
      | 'system'
      | 'reasoning'
      | 'tools'
      | 'tool_calls'
      | 'conversation'
      | 'files'
      | 'memory'
      | 'skills',
      number
    >
  >,
) => ({
  system: 0,
  reasoning: 0,
  tools: 0,
  tool_calls: 0,
  conversation: 0,
  files: 0,
  memory: 0,
  skills: 0,
  ...over,
})

describe('the context grid', () => {
  it('is empty for a window nobody has measured', () => {
    expect(ctxCells(null, 0, 200_000)).toEqual([])
    expect(ctxCells(null, 1000, 0)).toEqual([])
  })

  it('draws one cell per share of the window', () => {
    expect(ctxCells(null, 200_000, 200_000)).toHaveLength(CELLS)
    expect(ctxCells(null, 100_000, 200_000)).toHaveLength(CELLS / 2)
    expect(ctxCells(null, 1_000, 200_000)).toHaveLength(1)
  })

  it('never draws more cells than the window has', () => {
    expect(ctxCells(null, 400_000, 200_000)).toHaveLength(CELLS)
  })

  it('leaves the cells uncoloured while no turn has divided the window', () => {
    expect(ctxCells(null, 100_000, 200_000).every((c) => c.part === null)).toBe(true)
  })

  it('colours the cells by the part they belong to, in the order they fill', () => {
    const cells = ctxCells(parts({ system: 25_000, tools: 25_000, conversation: 150_000 }), 200_000, 200_000)
    expect(cells.filter((c) => c.part === 'system')).toHaveLength(14)
    expect(cells.filter((c) => c.part === 'tools')).toHaveLength(14)
    expect(cells.filter((c) => c.part === 'conversation')).toHaveLength(84)
    /* And in the order the parts fill the window. */
    expect(cells[0]!.part).toBe('system')
    expect(cells[14]!.part).toBe('tools')
    expect(cells[28]!.part).toBe('conversation')
  })

  it('draws nothing for parts that are not there', () => {
    const cells = ctxCells(parts({ conversation: 100_000 }), 200_000, 200_000)
    expect(cells.every((c) => c.part === 'conversation')).toBe(true)
  })

  it('gives the parts cells that add up to the fill', () => {
    /* A fill of 88% is 98 cells, and the parts' cells are those 98: the block
       does not stop short of the fill, and it does not overrun it. */
    const cells = ctxCells(
      parts({ system: 4_200, tools: 12_800, conversation: 108_600, memory: 2_100, skills: 3_300 }),
      175_600,
      200_000,
    )
    expect(cells).toHaveLength(98)
  })

  it('keeps one cell for a part too small for one of its own', () => {
    const cells = ctxCells(parts({ system: 100, tools: 1_000, conversation: 100_000 }), 200_000, 200_000)
    expect(cells.filter((c) => c.part === 'system')).toHaveLength(1)
    expect(cells.filter((c) => c.part === 'tools')).toHaveLength(1)
    /* And the cell they cost comes off the part with the most slack. */
    expect(cells.filter((c) => c.part === 'conversation')).toHaveLength(110)
    expect(cells).toHaveLength(112)
  })

  it('gives the memory and the skills their own cells', () => {
    const cells = ctxCells(
      parts({ system: 25_000, tools: 25_000, conversation: 100_000, memory: 30_000, skills: 20_000 }),
      200_000,
      200_000,
    )
    expect(cells.filter((c) => c.part === 'memory')).toHaveLength(17)
    expect(cells.filter((c) => c.part === 'skills')).toHaveLength(11)
    expect(cells).toHaveLength(112)
  })

  it('gives the reasoning its own cells between the tools and the talk', () => {
    const cells = ctxCells(
      parts({ system: 25_000, reasoning: 25_000, tools: 25_000, tool_calls: 25_000, conversation: 100_000 }),
      200_000,
      200_000,
    )
    expect(cells.filter((c) => c.part === 'reasoning')).toHaveLength(14)
    expect(cells.filter((c) => c.part === 'tool_calls')).toHaveLength(14)
    expect(cells).toHaveLength(112)
    /* The thought sits after the whole Tools group and before the talk, which
       is the order the rows read in. */
    expect(cells[14]!.part).toBe('tools')
    expect(cells[28]!.part).toBe('tool_calls')
    expect(cells[42]!.part).toBe('reasoning')
    expect(cells[56]!.part).toBe('conversation')
    /* And the traffic is painted as one group, the reasoning as its own. */
    expect(cells.filter((c) => c.swatch === 'tools')).toHaveLength(28)
    expect(cells.filter((c) => c.swatch === 'reasoning')).toHaveLength(14)
  })
})

describe('the swatches', () => {
  it('wears the tools colour for the whole Tools group', () => {
    expect(SWATCH.tools).toBe('tools')
    expect(SWATCH.tool_calls).toBe('tools')
    expect(new Set(TOOL_PARTS.map((p) => SWATCH[p]))).toEqual(new Set(['tools']))
    /* The other top-level rows keep a swatch of their own, reasoning
       included: it is a row, not a tool. */
    expect(SWATCH.system).toBe('system')
    expect(SWATCH.reasoning).toBe('reasoning')
    expect(SWATCH.conversation).toBe('conversation')
    expect(SWATCH.files).toBe('files')
    expect(SWATCH.memory).toBe('memory')
    expect(SWATCH.skills).toBe('skills')
  })

  it('keeps the traffic cells sized by each part rather than by the group', () => {
    const cells = ctxCells(
      parts({ tools: 12_500, tool_calls: 37_500, conversation: 150_000 }),
      200_000,
      200_000,
    )
    /* The group is 50 000 of 200 000: 28 cells, split 7 and 21 by each part's
       own tokens. Merging the colours does not merge the counts. */
    expect(cells.filter((c) => c.part === 'tool_calls')).toHaveLength(21)
    expect(cells.filter((c) => c.part === 'tools')).toHaveLength(7)
    expect(cells.filter((c) => c.swatch === 'tools')).toHaveLength(28)
    expect(cells.every((c) => c.swatch !== 'tool_calls')).toBe(true)
  })
})

describe('the context rows', () => {
  it('lists seven top-level rows with the two tool parts under one Tools parent', () => {
    expect(ROWS.map((r) => r.part)).toEqual([
      'system',
      'tools',
      'reasoning',
      'conversation',
      'files',
      'memory',
      'skills',
    ])
    expect(ROWS.filter((r) => r.group).map((r) => r.part)).toEqual(['tools'])
    expect(ROWS.find((r) => r.group)?.group).toEqual(TOOL_PARTS)
    expect(TOOL_PARTS).toEqual(['tools', 'tool_calls'])
    /* The grid has no order of its own: the bar is the list, flattened. */
    expect(PARTS).toEqual(ROWS.flatMap((r) => (r.group ? [...r.group] : [r.part])))
  })

  it('gives the Tools parent the sum of its two parts', () => {
    const p = parts({
      system: 4_200,
      reasoning: 3_000,
      tools: 12_800,
      tool_calls: 40_900,
      conversation: 108_600,
      memory: 2_100,
      skills: 3_300,
    })
    expect(groupTotal(p, TOOL_PARTS)).toBe(53_700)
    expect(groupTotal(p, TOOL_PARTS)).toBe(p.tools + p.tool_calls)
  })

  it('reads a breakdown stored before the split with the parent equal to the tool prompt', () => {
    /* Six keys: no traffic row and no reasoning in the record at all, and the
       group must be the tool prompt alone rather than a measured third row. */
    const stored = { system: 1_000, tools: 2_000, conversation: 3_000, files: 4_000, memory: 5_000, skills: 6_000 }
    expect(groupTotal(parts(stored), TOOL_PARTS)).toBe(2_000)
    expect(parts(stored).reasoning).toBe(0)
  })

  it('draws no traffic or reasoning cells for a breakdown stored before the split', () => {
    const cells = ctxCells(parts({ system: 25_000, tools: 25_000, conversation: 150_000 }), 200_000, 200_000)
    expect(cells).toHaveLength(CELLS)
    expect(
      cells.filter((c) => c.part === 'tool_calls' || c.part === 'reasoning'),
    ).toHaveLength(0)
  })
})
