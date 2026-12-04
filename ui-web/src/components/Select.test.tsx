// @vitest-environment happy-dom
/* The dropdown the app draws itself: it names what is chosen, opens a list
   of its own, and closes on Escape without reaching anything behind it. */

import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { Select } from './Select'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

const OPTS: Array<[string, string]> = [
  ['serper', 'Serper'],
  ['tavily', 'Tavily'],
  ['exa', 'Exa'],
]

describe('the dropdown', () => {
  it('keeps the chosen vendor in the combobox name and its list closed until asked for', () => {
    render(<Select value="serper" options={OPTS} onPick={() => {}} label="Search service" host={document.body} />)

    const field = screen.getByRole('combobox', { name: 'Search service, Serper' })
    expect(field.textContent).toContain('Serper')
    expect(field.getAttribute('aria-expanded')).toBe('false')
    expect(document.querySelector('[role="listbox"]')).toBeNull()
  })

  it('opens a list of the options and marks the one in force', () => {
    render(<Select value="serper" options={OPTS} onPick={() => {}} label="Search service" host={document.body} />)

    fireEvent.click(screen.getByRole('combobox', { name: 'Search service, Serper' }))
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

    fireEvent.click(screen.getByRole('combobox', { name: 'Search service, Serper' }))
    fireEvent.click(screen.getByRole('option', { name: 'Tavily' }))
    expect(picked).toEqual(['tavily'])
    expect(document.querySelector('[role="listbox"]')).toBeNull()
  })

  it('says nothing when the option already in force is pressed again', () => {
    const picked: string[] = []
    render(<Select value="serper" options={OPTS} onPick={(v) => picked.push(v)} label="Search service" host={document.body} />)

    fireEvent.click(screen.getByRole('combobox', { name: 'Search service, Serper' }))
    fireEvent.click(screen.getByRole('option', { name: 'Serper' }))
    expect(picked).toEqual([])
  })

  it('walks the active option with arrows, Home and End, then picks it with Enter', () => {
    const picked: string[] = []
    render(<Select value="serper" options={OPTS} onPick={(v) => picked.push(v)} label="Search service" host={document.body} />)

    const field = screen.getByRole('combobox', { name: 'Search service, Serper' })
    fireEvent.click(field)
    const rows = [...document.querySelectorAll<HTMLElement>('[role="option"]')]
    expect(field.getAttribute('aria-activedescendant')).toBe(rows[0]!.id)
    expect(rows.map((row) => row.tabIndex)).toEqual([-1, -1, -1])

    fireEvent.keyDown(field, { key: 'ArrowDown' })
    expect(field.getAttribute('aria-activedescendant')).toBe(rows[1]!.id)
    fireEvent.keyDown(field, { key: 'End' })
    expect(field.getAttribute('aria-activedescendant')).toBe(rows[2]!.id)
    fireEvent.keyDown(field, { key: 'Home' })
    expect(field.getAttribute('aria-activedescendant')).toBe(rows[0]!.id)
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    fireEvent.keyDown(field, { key: 'Enter' })
    expect(picked).toEqual(['tavily'])
  })

  it('closes on Tab without sending focus through the options', () => {
    render(<Select value="serper" options={OPTS} onPick={() => {}} label="Search service" host={document.body} />)

    const field = screen.getByRole('combobox', { name: 'Search service, Serper' })
    fireEvent.click(field)
    fireEvent.keyDown(field, { key: 'Tab' })
    expect(document.querySelector('[role="listbox"]')).toBeNull()
  })

  it('Escape closes the list without picking, and the field takes the focus back', () => {
    const picked: string[] = []
    render(<Select value="serper" options={OPTS} onPick={(v) => picked.push(v)} label="Search service" host={document.body} />)

    const field = screen.getByRole('combobox', { name: 'Search service, Serper' })
    fireEvent.click(field)
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(document.querySelector('[role="listbox"]')).toBeNull()
    expect(picked).toEqual([])
    expect(document.activeElement).toBe(field)
  })

  it('a press outside the list closes it', () => {
    render(<Select value="serper" options={OPTS} onPick={() => {}} label="Search service" host={document.body} />)

    fireEvent.click(screen.getByRole('combobox', { name: 'Search service, Serper' }))
    expect(document.querySelector('[role="listbox"]')).toBeTruthy()
    fireEvent.mouseDown(document.body)
    expect(document.querySelector('[role="listbox"]')).toBeNull()
  })

  it('starts at the first option when the configured vendor is no longer offered', () => {
    const picked: string[] = []
    render(<Select value="gone" options={OPTS} onPick={(v) => picked.push(v)} label="Search service" host={document.body} />)

    const field = screen.getByRole('combobox', { name: 'Search service, gone' })
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    const rows = [...document.querySelectorAll<HTMLElement>('[role="option"]')]
    expect(field.getAttribute('aria-activedescendant')).toBe(rows[0]!.id)
    fireEvent.keyDown(field, { key: 'Enter' })
    expect(picked).toEqual(['serper'])
  })

  it('keeps the list inside a narrow, short viewport', () => {
    vi.spyOn(window, 'innerWidth', 'get').mockReturnValue(320)
    vi.spyOn(window, 'innerHeight', 'get').mockReturnValue(150)
    render(<Select value="serper" options={OPTS} onPick={() => {}} label="Search service" host={document.body} />)

    const field = screen.getByRole('combobox', { name: 'Search service, Serper' })
    vi.spyOn(field, 'getBoundingClientRect').mockReturnValue({
      left: 260, right: 400, top: 90, bottom: 122, width: 140, height: 32, x: 260, y: 90, toJSON: () => ({}),
    })
    fireEvent.click(field)

    const list = document.querySelector<HTMLElement>('[role="listbox"]')!
    expect(list.style.left).toBe('112px')
    expect(list.style.width).toBe('200px')
    expect(list.style.maxHeight).toBe('78px')
    expect(list.style.bottom).toBe('64px')
  })
})
