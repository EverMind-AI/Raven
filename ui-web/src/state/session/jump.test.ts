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
