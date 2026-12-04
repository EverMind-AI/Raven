/* The popover's grid: the window drawn as cells.
 *
 * The rule under test is the one that maps a window onto its cells: how many
 * there are, which part each one belongs to, and the swatch it wears.
 */
import { describe, expect, it } from 'vitest'

import { CELLS, ctxCells, groupTotal, ROWS, SWATCH, TOOL_PARTS } from './ctxGrid'

const parts = (
  over: Partial<
    Record<
      'system' | 'tools' | 'tool_calls' | 'tool_output' | 'conversation' | 'files' | 'memory' | 'skills',
      number
    >
  >,
) => ({
  system: 0,
  tools: 0,
  tool_calls: 0,
  tool_output: 0,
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

  it('colours the cells by the part they belong to', () => {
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

  it('gives the tool calls and the tool output their own cells', () => {
    const cells = ctxCells(
      parts({
        system: 25_000,
        tools: 25_000,
        tool_calls: 2_000,
        tool_output: 48_000,
        conversation: 60_000,
        memory: 20_000,
        skills: 20_000,
      }),
      200_000,
      200_000,
    )
    expect(cells.filter((c) => c.part === 'tool_calls')).toHaveLength(1)
    expect(cells.filter((c) => c.part === 'tool_output')).toHaveLength(27)
    expect(cells).toHaveLength(112)
    /* And in the order the parts fill the window: the traffic sits between
       the schemas and the talk. */
    expect(cells[28]!.part).toBe('tool_calls')
    expect(cells[29]!.part).toBe('tool_output')
    /* The counts are the tokens' own, but the colour is the group's: the call
       and its answer are not painted apart. */
    expect(cells.filter((c) => c.swatch === 'tools')).toHaveLength(42)
    expect(cells[28]!.swatch).toBe('tools')
    expect(cells[29]!.swatch).toBe('tools')
  })
})

describe('the swatches', () => {
  it('wears the tools colour for the whole Tools group', () => {
    expect(SWATCH.tools).toBe('tools')
    expect(SWATCH.tool_calls).toBe('tools')
    expect(SWATCH.tool_output).toBe('tools')
    expect(new Set(TOOL_PARTS.map((p) => SWATCH[p]))).toEqual(new Set(['tools']))
    /* The other five top-level rows keep a swatch of their own. */
    expect(SWATCH.system).toBe('system')
    expect(SWATCH.conversation).toBe('conversation')
    expect(SWATCH.files).toBe('files')
    expect(SWATCH.memory).toBe('memory')
    expect(SWATCH.skills).toBe('skills')
  })

  it('keeps the traffic cells sized by each part rather than by the group', () => {
    const cells = ctxCells(
      parts({ tools: 12_800, tool_calls: 900, tool_output: 40_000, conversation: 146_300 }),
      200_000,
      200_000,
    )
    /* The group is 53 700 of 200 000: 30 cells, and the call's share is the
       one cell it can hold. Merging the colours does not merge the counts. */
    expect(cells.filter((c) => c.part === 'tool_calls')).toHaveLength(1)
    expect(cells.filter((c) => c.part === 'tool_output')).toHaveLength(22)
    expect(cells.filter((c) => c.part === 'tools')).toHaveLength(7)
    expect(cells.filter((c) => c.swatch === 'tools')).toHaveLength(30)
  })
})

describe('the context rows', () => {
  it('lists six top-level rows with the three tool parts under one Tools parent', () => {
    expect(ROWS.map((r) => r.part)).toEqual(['system', 'tools', 'conversation', 'files', 'memory', 'skills'])
    expect(ROWS.filter((r) => r.group).map((r) => r.part)).toEqual(['tools'])
    expect(ROWS.find((r) => r.group)?.group).toEqual(TOOL_PARTS)
    expect(TOOL_PARTS).toEqual(['tools', 'tool_calls', 'tool_output'])
  })

  it('gives the Tools parent the sum of its three parts', () => {
    const p = parts({
      system: 4_200,
      tools: 12_800,
      tool_calls: 900,
      tool_output: 40_000,
      conversation: 108_600,
      memory: 2_100,
      skills: 3_300,
    })
    expect(groupTotal(p, TOOL_PARTS)).toBe(53_700)
  })

  it('reads a breakdown stored before the split with the parent equal to the tool prompt', () => {
    /* Six keys: the traffic rows are not in the record at all, and the group
       must be the tool prompt alone rather than a measured fourth row. */
    const stored = { system: 1_000, tools: 2_000, conversation: 3_000, files: 4_000, memory: 5_000, skills: 6_000 }
    expect(groupTotal(parts(stored), TOOL_PARTS)).toBe(2_000)
  })

  it('draws no traffic cells for a breakdown stored before the split', () => {
    const cells = ctxCells(parts({ system: 25_000, tools: 25_000, conversation: 150_000 }), 200_000, 200_000)
    expect(cells).toHaveLength(CELLS)
    expect(cells.filter((c) => c.part === 'tool_calls' || c.part === 'tool_output')).toHaveLength(0)
  })
})
