// @vitest-environment happy-dom
import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { TipWrap } from './TipWrap'

afterEach(() => {
  cleanup()
})

describe('the tooltip wrapper', () => {
  it('carries the label on an enabled box around a disabled control', () => {
    render(
      <TipWrap tip="Pick a folder">
        <button type="button" disabled aria-label="Use">Use</button>
      </TipWrap>,
    )
    const button = document.querySelector('button')!
    const holder = button.parentElement as HTMLElement
    expect(holder.tagName).toBe('SPAN')
    expect(holder.className).toBe('tip-wrap')
    expect(holder.dataset.tip).toBe('Pick a folder')
    expect(holder.hasAttribute('disabled')).toBe(false)
    expect(button.disabled).toBe(true)
    expect(button.hasAttribute('data-tip')).toBe(false)
    expect(button.getAttribute('aria-label')).toBe('Use')
  })

  it('adds no label when there is nothing to explain', () => {
    render(
      <TipWrap>
        <button type="button">Go</button>
      </TipWrap>,
    )
    const holder = document.querySelector('button')!.parentElement as HTMLElement
    expect(holder.hasAttribute('data-tip')).toBe(false)
  })
})
