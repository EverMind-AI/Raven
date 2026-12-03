import { afterEach, describe, expect, it } from 'vitest'

import * as jump from './jump'

afterEach(() => jump._resetForTests())

describe('a pending search jump', () => {
  it('is taken by the resume of the session it names', () => {
    jump.want({ sessionId: 'tui:a', index: 4 })
    expect(jump.take('tui:a')?.index).toBe(4)
    expect(jump.take('tui:a')).toBeNull()
  })

  it('waits through another session being resumed', () => {
    jump.want({ sessionId: 'tui:a', index: 2 })
    expect(jump.take('tui:b')).toBeNull()
    expect(jump.take('tui:a')?.index).toBe(2)
  })

  it('is replaced by the next hit', () => {
    jump.want({ sessionId: 'tui:a', index: 1 })
    jump.want({ sessionId: 'tui:b', index: 9 })
    expect(jump.take('tui:a')).toBeNull()
    expect(jump.take('tui:b')?.index).toBe(9)
  })
})

describe('the row a hit lands on', () => {
  const target = (over: Partial<jump.JumpTarget> = {}): jump.JumpTarget => ({
    sessionId: 'tui:a', index: 2, role: 'assistant', ...over,
  })

  it('uses the stored timestamp when a repaired call shifted the list', () => {
    const messages = [
      { role: 'user', timestamp: '2026-12-03T10:00:01' },
      { role: 'assistant', timestamp: '2026-12-03T10:00:02' },
      { role: 'tool' },
      { role: 'user', timestamp: '2026-12-03T10:00:03' },
    ]
    /* The scan counted the user row as index 2; the repair inserted the tool
       row before it, so the resume hands it over at 3. */
    expect(jump.indexOf(messages, target({ index: 2, role: 'user', at: '2026-12-03T10:00:03' }))).toBe(3)
  })

  it('matches the role as well as the stamp', () => {
    const messages = [
      { role: 'user', timestamp: '2026-12-03T10:00:02' },
      { role: 'assistant', timestamp: '2026-12-03T10:00:02' },
    ]
    expect(jump.indexOf(messages, target({ index: 0, at: '2026-12-03T10:00:02' }))).toBe(1)
  })

  it('keeps the stored index when the timestamp is gone', () => {
    const messages = [{ role: 'assistant', timestamp: '2026-12-03T10:00:02' }]
    expect(jump.indexOf(messages, target({ index: 0, at: '2026-12-03T10:00:09' }))).toBe(0)
  })

  it('keeps the stored index when the hit carried no timestamp', () => {
    expect(jump.indexOf([], target({ index: 5, at: undefined }))).toBe(5)
  })
})
