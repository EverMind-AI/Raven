// @vitest-environment happy-dom
/* The tooltip wrapper: a disabled control's label rides on the enabled box
 * around it, so the pointer still finds a label the control cannot carry. */
import { cleanup, fireEvent, render } from '@testing-library/react'
// @ts-expect-error Vitest provides Node built-ins without adding Node types to the browser bundle.
import { readFileSync } from 'node:fs'
import { afterEach, describe, expect, it, vi } from 'vitest'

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
    expect(holder.hasAttribute('data-tip-wrap')).toBe(false)
  })

  it('adds no label for an empty string either', () => {
    render(
      <TipWrap tip="">
        <button type="button">Go</button>
      </TipWrap>,
    )
    const holder = document.querySelector('button')!.parentElement as HTMLElement
    expect(holder.hasAttribute('data-tip')).toBe(false)
  })

  it('marks a sentence label so the shared pill can wrap it', () => {
    render(
      <TipWrap tip="Run the command in a terminal, then restart Raven." wrap>
        <button type="button" disabled>Use</button>
      </TipWrap>,
    )
    const holder = document.querySelector('.tip-wrap') as HTMLElement
    expect(holder.hasAttribute('data-tip-wrap')).toBe(true)
  })

  it('lets a disabled control pass the pointer to its wrapper', () => {
    const css = readFileSync('src/styles/page.css', 'utf8') as string
    expect(css).toMatch(/\.tip-wrap\s*>\s*:disabled\s*\{[^}]*pointer-events:\s*none/)
  })

  it('stops a press that lands on the wrapper for a disabled control', () => {
    const row = vi.fn()
    render(
      <div onClick={row} onDoubleClick={row}>
        <TipWrap tip="Pick a folder">
          <button type="button" disabled>Use</button>
        </TipWrap>
      </div>,
    )
    const holder = document.querySelector('.tip-wrap') as HTMLElement
    fireEvent.click(holder)
    fireEvent.doubleClick(holder)
    expect(row).not.toHaveBeenCalled()
  })

  it('lets a press on the enabled control reach the row behind it', () => {
    const row = vi.fn()
    render(
      <div onClick={row}>
        <TipWrap tip="Go">
          <button type="button">Go</button>
        </TipWrap>
      </div>,
    )
    fireEvent.click(document.querySelector('button')!)
    expect(row).toHaveBeenCalledTimes(1)
  })
})
