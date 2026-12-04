/* The popover's grid: the window drawn as cells.
 *
 * A window is a number, and a number does not say what is inside it. The grid
 * is the window as a block of small squares -- a progress bar's idea, but with
 * the fill's composition in it: every cell is a slice of the window, and the
 * cells of one part wear that part's colour.
 *
 * The cells are the *filled* ones only. A window with room left in it shows a
 * block that stops short, the way a bar does, rather than a row of empty
 * squares that would have to be read as "empty of context" rather than "empty
 * of window".
 *
 * The parts are the leaves, and the card lists them under seven top-level rows:
 * the two tool parts are one group (ROWS), whose total is their sum. The grid
 * still sizes each part's cells by that part's own tokens -- the schemas and
 * the traffic take very different shares -- but both wear the Tools swatch: the
 * group is one subject, and the rows tell its parts apart by name.
 */

export type CtxPart =
  | 'system'
  | 'reasoning'
  | 'tools'
  | 'tool_calls'
  | 'conversation'
  | 'files'
  | 'memory'
  | 'skills'

export interface CtxParts {
  readonly system: number
  /** The model's own thinking, cut out of the conversation. */
  readonly reasoning: number
  /** The tool prompt: the schemas sent beside the messages. The wire key is
      still `tools`, the name the row had before the card renamed it. */
  readonly tools: number
  /** The tool traffic: the calls the model made and the answers they got. */
  readonly tool_calls: number
  readonly conversation: number
  readonly files: number
  readonly memory: number
  readonly skills: number
}

export interface CtxCell {
  /** The part whose tokens this cell is; null when no turn has divided the window. */
  readonly part: CtxPart | null
  /** The colour the cell wears, which is the part's own except inside the
      Tools group, where all three parts share the Tools swatch. */
  readonly swatch: CtxPart | null
}

/** The parts, in the order the card reads them: what is fixed first, then the
    tools the request offered and the traffic the turn spent on them, then what
    the model thought, then the conversation with the files riding in it, and
    last what this turn recalled on top of it.

    The order is the rows' own (:data:`ROWS` flattened, the group's children in
    place), because the grid is a composition and not a ranking: it sorts by no
    size, so a part sits in the bar where its row sits in the list. */
export const PARTS: readonly CtxPart[] = [
  'system',
  'tools',
  'tool_calls',
  'reasoning',
  'conversation',
  'files',
  'memory',
  'skills',
]

/** The two rows under the Tools parent, in the order they fill: the schemas
    the request sent, and the traffic the turn spent using them. */
export const TOOL_PARTS: readonly CtxPart[] = ['tools', 'tool_calls']

/** The colour each part wears in the grid and in the rows.
 *
 * The two tool parts share the Tools swatch: the group is one subject, and the
 * rows tell its parts apart by their names, not by their colours. The cells the
 * traffic is made of are still sized by each part's own tokens. */
export const SWATCH: Record<CtxPart, CtxPart> = {
  system: 'system',
  reasoning: 'reasoning',
  tools: 'tools',
  tool_calls: 'tools',
  conversation: 'conversation',
  files: 'files',
  memory: 'memory',
  skills: 'skills',
}

/** One row of the popover's list. `group` is the rows nested under it, and a
    parent's value is their sum rather than a measurement of its own. */
export interface CtxRow {
  readonly part: CtxPart
  readonly group?: readonly CtxPart[]
}

/** The rows the card lists: seven top-level, with the two tool parts nested
    under the Tools parent. The parent's `part` only names the row; its swatch
    wears its children's colour, and its count is their sum. */
export const ROWS: readonly CtxRow[] = [
  { part: 'system' },
  { part: 'tools', group: TOOL_PARTS },
  { part: 'reasoning' },
  { part: 'conversation' },
  { part: 'files' },
  { part: 'memory' },
  { part: 'skills' },
]

/** A parent row's value: the sum of the parts under it.
 *
 * A breakdown stored before the traffic was split carries no `tool_calls` and
 * counts zero for it: the parent is then the tool prompt alone, which is what
 * that window held. A breakdown stored while the calls and the answers were two
 * keys is folded onto `tool_calls` on the way out of the session, so the parent
 * is the same number either way. */
export function groupTotal(parts: CtxParts, group: readonly CtxPart[]): number {
  return group.reduce((sum, part) => sum + (parts[part] ?? 0), 0)
}

/** The cells a full window is drawn with: a hundred and twelve, twenty-eight
    across. The stylesheet's grid has those twenty-eight columns, and the two
    have to agree. */
export const CELLS = 112

/**
 * How many cells each part's share of the fill comes to.
 *
 * Largest-remainder: every part's share is floored, and the cells left over go
 * to the parts with the biggest fractional shares, so the parts' cells add up
 * to exactly the fill -- a fill of 88% ends with a coloured cell in the 88th
 * hundredth of the block, not in the 84th.
 *
 * A part too small for a cell of its own keeps one all the same, so a part the
 * fill cannot show is still visible; the cell that costs comes off the part
 * with the most slack, which is the one that grew into the window.
 */
function cellsFor(parts: CtxParts, total: number, cells: number): number[] {
  const shares = PARTS.map((part) => {
    const tokens = parts[part] ?? 0
    const quota = total > 0 ? (tokens / total) * cells : 0
    const floor = Math.floor(quota)
    return { tokens, quota, cells: floor, rest: quota - floor }
  })
  for (const s of shares) {
    if (s.tokens > 0 && s.cells === 0) s.cells = 1
  }
  let sum = shares.reduce((n, s) => n + s.cells, 0)
  /* More parts than the fill has room for: the one with the most slack above
     its own share gives a cell back. */
  while (sum > cells) {
    const donor = shares
      .filter((s) => s.cells > 1)
      .sort((a, b) => (b.quota - b.cells) - (a.quota - a.cells))[0]
    if (!donor) break
    donor.cells -= 1
    sum -= 1
  }
  /* The leftovers go to the parts with the biggest fractional shares, one each:
     the fractional shares add up to less than the number of parts, so no part
     takes more than one of them. */
  const order = [...shares].sort((a, b) => b.rest - a.rest)
  for (const s of order) {
    if (sum >= cells) break
    s.cells += 1
    sum += 1
  }
  return shares.map((s) => s.cells)
}

/**
 * The window as cells: the filled ones, each with the part it belongs to and
 * the swatch it wears.
 *
 * `parts` is null while no turn has divided the window, and then the cells
 * carry no part and no swatch -- one colour for a window nobody has divided.
 */
export function ctxCells(parts: CtxParts | null, used: number, max: number): CtxCell[] {
  if (max <= 0 || used <= 0) return []
  const filled = Math.min(CELLS, Math.max(1, Math.round((CELLS * used) / max)))
  if (!parts) return Array.from({ length: filled }, () => ({ part: null, swatch: null }))
  const total = PARTS.reduce((sum, p) => sum + (parts[p] ?? 0), 0)
  if (total <= 0) return Array.from({ length: filled }, () => ({ part: null, swatch: null }))
  const counts = cellsFor(parts, total, filled)
  const cells: CtxCell[] = []
  PARTS.forEach((part, i) => {
    for (let k = 0; k < (counts[i] ?? 0); k++) cells.push({ part, swatch: SWATCH[part] })
  })
  return cells.slice(0, filled)
}
