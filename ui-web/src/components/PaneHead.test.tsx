// @vitest-environment happy-dom
/* The pane header: the tooltip's fuller name or path is also its description,
 * so assistive technology keeps what the title used to carry. */
import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { PaneHead } from './PaneHead'

afterEach(() => {
  cleanup()
})

describe('the pane head', () => {
  it('describes a shortened title with the tip', () => {
    render(<PaneHead title="Fetch the futures quote" tip="fetch_comex" />)
    const title = document.querySelector('.pane-head-title') as HTMLElement
    expect(title.dataset.tip).toBe('fetch_comex')
    expect(title.getAttribute('aria-description')).toBe('fetch_comex')
  })

  it('leaves the description off when the title alone is the tooltip', () => {
    render(<PaneHead title="Tasks" />)
    const title = document.querySelector('.pane-head-title') as HTMLElement
    expect(title.dataset.tip).toBe('Tasks')
    expect(title.hasAttribute('aria-description')).toBe(false)
  })
})
