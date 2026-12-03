/* Where a search hit lands, carried across the open round trip.
 *
 * The dialog knows which stored message it wants, but opening the session is
 * `session.resume` over the socket, and the transcript arrives later. This is
 * the one fact that survives that gap: written before the open, taken by the
 * resume that lands on the same session.
 */

export interface JumpTarget {
  sessionId: string
  /** The 0-based index into the messages `session.resume` returns. */
  index: number
  /** The stored timestamp and role, used to correct the index when a repaired
      dangling tool call has shifted the list the scan addressed. */
  at?: string
  role?: string
}

let pending: JumpTarget | null = null

export function want(target: JumpTarget): void {
  pending = target
}

/** The pending target for this session, consuming it; null for another one. */
export function take(sessionId: string): JumpTarget | null {
  if (!pending || pending.sessionId !== sessionId) return null
  const target = pending
  pending = null
  return target
}

export function _resetForTests(): void {
  pending = null
}
