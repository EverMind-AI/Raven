// @vitest-environment happy-dom
import { cleanup, render } from '@testing-library/react'
// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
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

  it('lets a disabled control pass the pointer to its wrapper', () => {
    const css = readFileSync('src/styles/page.css', 'utf8') as string
    expect(css).toMatch(/\.tip-wrap\s*>\s*:disabled\s*\{[^}]*pointer-events:\s*none/)
  })
})
