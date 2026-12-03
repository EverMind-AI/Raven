// @vitest-environment happy-dom
/* The dropdown the app draws itself: it names what is chosen, opens a list
   of its own, and closes on Escape without reaching anything behind it. */

import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { Select } from './Select'

afterEach(() => {
  cleanup()
})

const OPTS: Array<[string, string]> = [
  ['serper', 'Serper'],
  ['tavily', 'Tavily'],
  ['exa', 'Exa'],
]

describe('the dropdown', () => {
  it('names what is chosen and keeps its list closed until it is asked for', () => {
    render(<Select value="serper" options={OPTS} onPick={() => {}} label="Search service" host={document.body} />)

    const field = screen.getByLabelText('Search service')
    expect(field.textContent).toContain('Serper')
    expect(field.getAttribute('aria-expanded')).toBe('false')
    expect(document.querySelector('[role="listbox"]')).toBeNull()
  })

  it('opens a list of the options and marks the one in force', () => {
    render(<Select value="serper" options={OPTS} onPick={() => {}} label="Search service" host={document.body} />)

    fireEvent.click(screen.getByLabelText('Search service'))
    const list = document.querySelector('[role="listbox"]')!
    expect(list).toBeTruthy()
    const rows = [...list.querySelectorAll('[role="option"]')]
    expect(rows.map((r) => r.textContent)).toEqual(['Serper', 'Tavily', 'Exa'])
    expect(rows[0]!.getAttribute('aria-selected')).toBe('true')
    expect(rows[1]!.getAttribute('aria-selected')).toBe('false')
  })

  it('picks the option that was pressed and closes the list', () => {
    const picked: string[] = []
    render(<Select value="serper" options={OPTS} onPick={(v) => picked.push(v)} label="Search service" host={document.body} />)

    fireEvent.click(screen.getByLabelText('Search service'))
    fireEvent.click(screen.getByRole('option', { name: 'Tavily' }))
    expect(picked).toEqual(['tavily'])
    expect(document.querySelector('[role="listbox"]')).toBeNull()
  })

  it('says nothing when the option already in force is pressed again', () => {
    const picked: string[] = []
    render(<Select value="serper" options={OPTS} onPick={(v) => picked.push(v)} label="Search service" host={document.body} />)

    fireEvent.click(screen.getByLabelText('Search service'))
    fireEvent.click(screen.getByRole('option', { name: 'Serper' }))
    expect(picked).toEqual([])
  })

  it('Escape closes the list without picking, and the field takes the focus back', () => {
    const picked: string[] = []
    render(<Select value="serper" options={OPTS} onPick={(v) => picked.push(v)} label="Search service" host={document.body} />)

    const field = screen.getByLabelText('Search service')
    fireEvent.click(field)
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(document.querySelector('[role="listbox"]')).toBeNull()
    expect(picked).toEqual([])
    expect(document.activeElement).toBe(field)
  })

  it('a press outside the list closes it', () => {
    render(<Select value="serper" options={OPTS} onPick={() => {}} label="Search service" host={document.body} />)

    fireEvent.click(screen.getByLabelText('Search service'))
    expect(document.querySelector('[role="listbox"]')).toBeTruthy()
    fireEvent.mouseDown(document.body)
    expect(document.querySelector('[role="listbox"]')).toBeNull()
  })
})
