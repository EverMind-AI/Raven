/* A usage report onto the composer's context ring.
 *
 * Three reports carry how full the window is: a finished turn's
 * message.complete, the error a turn that ended without an answer sends, and a
 * resumed session's usage. They all reach the ring through here, so the fields
 * are read one way whichever of them arrives.
 */

import { clear as clearWindow, set } from '../ctxWindow'

/* The two fields of the wire's usage shape the ring is drawn from, and the
   third the popover is drawn from: the window divided. */
export interface UsageReport {
  context_used?: number
  context_max?: number
  context_parts?: {
    system?: number
    reasoning?: number
    tools?: number
    tool_calls?: number
    conversation?: number
    files?: number
    memory?: number
    skills?: number
  } | null
}

/* `fallbackUsed` stands in for a report that measured no window, and only a
   finished turn has one to give: its prompt count. A resumed session's zero is
   a reading -- an empty session -- so without a fallback it is drawn as zero.

   `live` is a finished turn's own report, as opposed to the reading a resumed
   session replays. A live turn can be served by a model the loop cannot name,
   and then it states an explicit zero window beside a positive fill: that is
   "unknown", not a window. Keeping the last positive denominator would draw
   this turn's fill on a window nobody measured, so the live entry takes the
   reading away and the next report with a positive window brings it back. A
   report that measured nothing (no fill and no window) is not a refusal to
   state a denominator and keeps the old rule, and so does a resume -- its zero
   on an empty session is a reading. */
export function applyUsage(u: UsageReport | undefined, fallbackUsed?: number, live = false): void {
  if (!u) return
  const used = fallbackUsed !== undefined && !u.context_used ? fallbackUsed : u.context_used
  if (live && u.context_max === 0 && typeof used === 'number' && used > 0) {
    clearWindow()
    return
  }
  set(used, u.context_max, u.context_parts ?? undefined)
}
