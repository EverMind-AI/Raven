/* A dropdown the app draws itself, for the places a native <select> was the
 * wrong shape: the browser's popup is the OS's to draw, and it opens as a
 * grey list of blue-highlighted rows that knows nothing of this page's type,
 * radius or palette. The button is the control the native one was styled to
 * look like -- the same height, radius and ink as the boxes beside it -- and
 * the list it opens is this page's own.
 *
 * The list is drawn in the host the caller hands over, which is the body: a
 * list inside a card or a sheet is clipped by it otherwise. The host is an
 * argument because a component here may not reach for the document itself
 * (scripts/gates/state-dom-touch.test.mjs).
 *
 * `select*` classes are this file's (scripts/check-class-namespace.mjs); the
 * rules are in src/styles/page.css.
 */
import { CheckIcon } from '@hugeicons/core-free-icons'
import { useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

import { Icon } from './Icon'

import type { JSX, KeyboardEvent } from 'react'

/* The list's height, and the room it wants under the field before it would
   rather open upwards. Tall enough for a vendor list of ten to open whole:
   a list that ends in a scrollbar hides the choice the reader was after. */
const LIST_H = 320

export function Select({ value, options, onPick, label, host, className }: {
  value: string
  options: Array<[string, string]>
  onPick: (value: string) => void
  label: string
  /* Where the list is drawn while it is open. */
  host: HTMLElement
  className?: string
}): JSX.Element {
  const btn = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLDivElement>(null)
  const rows = useRef(new Map<string, HTMLButtonElement>())
  const id = useId().replace(/[^\w-]/g, '')
  const listId = `select-${id}-list`
  const optionId = (index: number): string => `select-${id}-opt-${index}`
  const [at, setAt] = useState<{
    left: number
    width: number
    maxHeight: number
    top?: number
    bottom?: number
  } | null>(null)
  const [cursor, setCursor] = useState(0)
  const currentIndex = options.findIndex(([v]) => v === value)
  const current = currentIndex >= 0 ? options[currentIndex] : undefined
  const shown = current ? current[1] : value
  const cursorIndex = Math.min(Math.max(0, cursor), Math.max(0, options.length - 1))
  const active = options[cursorIndex]?.[0]

  const close = (): void => setAt(null)

  const open = (): void => {
    const node = btn.current
    if (!node) return
    const r = node.getBoundingClientRect()
    const edge = 8
    const gap = 4
    const availableWidth = Math.max(0, window.innerWidth - edge * 2)
    const width = Math.min(Math.max(r.width, 200), availableWidth)
    const left = Math.max(edge, Math.min(r.left, window.innerWidth - edge - width))
    const desiredHeight = Math.min(LIST_H, options.length * 28 + 10)
    const below = window.innerHeight - r.bottom - gap - edge
    const above = r.top - gap - edge
    const up = below < desiredHeight && above > below
    const maxHeight = Math.min(desiredHeight, Math.max(0, up ? above : below))
    setCursor(Math.max(0, currentIndex))
    setAt(up
      ? { left, width, maxHeight, bottom: window.innerHeight - r.top + gap }
      : { left, width, maxHeight, top: r.bottom + gap })
  }

  const pick = (v: string): void => {
    close()
    btn.current?.focus()
    if (v !== value) onPick(v)
  }

  useEffect(() => {
    if (!at) return
    const inside = (n: EventTarget | null): boolean =>
      !!n && (!!list.current?.contains(n as Node) || !!btn.current?.contains(n as Node))
    const away = (e: Event): void => { if (!inside(e.target)) close() }
    const focusAway = (e: Event): void => { if (!inside(e.target)) close() }
    /* Captured at the document, so the Escape that closes the list is not also
       the one that closes the sheet around it. */
    const esc = (e: globalThis.KeyboardEvent): void => {
      if (e.key !== 'Escape') return
      e.preventDefault()
      e.stopPropagation()
      close()
      btn.current?.focus()
    }
    /* A list that stayed put while the field it hangs off scrolled away would
       point at nothing. */
    const moved = (e: Event): void => { if (!list.current?.contains(e.target as Node)) close() }
    document.addEventListener('mousedown', away, true)
    document.addEventListener('focusin', focusAway, true)
    document.addEventListener('keydown', esc, true)
    window.addEventListener('scroll', moved, true)
    window.addEventListener('resize', close)
    return () => {
      document.removeEventListener('mousedown', away, true)
      document.removeEventListener('focusin', focusAway, true)
      document.removeEventListener('keydown', esc, true)
      window.removeEventListener('scroll', moved, true)
      window.removeEventListener('resize', close)
    }
  }, [at])

  useEffect(() => {
    if (!at || !active) return
    rows.current.get(active)?.scrollIntoView?.({ block: 'nearest' })
  }, [at, active])

  const onKey = (e: KeyboardEvent): void => {
    if (!at) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === ' ') {
        e.preventDefault()
        open()
      }
      return
    }
    if (e.key === 'Tab') {
      close()
      return
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      const step = e.key === 'ArrowDown' ? 1 : -1
      setCursor(Math.min(options.length - 1, Math.max(0, cursorIndex + step)))
      return
    }
    if (e.key === 'Home' || e.key === 'End') {
      e.preventDefault()
      setCursor(e.key === 'Home' ? 0 : Math.max(0, options.length - 1))
      return
    }
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault()
      const row = options[cursorIndex]
      if (row) pick(row[0])
    }
  }

  return (
    <>
      <button
        ref={btn}
        type="button"
        role="combobox"
        className={['select', className].filter(Boolean).join(' ')}
        aria-haspopup="listbox"
        aria-expanded={!!at}
        aria-controls={at ? listId : undefined}
        aria-activedescendant={at && active ? optionId(cursorIndex) : undefined}
        aria-autocomplete="none"
        aria-label={shown ? `${label}, ${shown}` : label}
        onClick={() => (at ? close() : open())}
        onKeyDown={onKey}
      >
        <span className="select-label">{shown}</span>
        <span className="select-ch" aria-hidden="true">{'⌄'}</span>
      </button>
      {at && createPortal(
        <div
          id={listId}
          ref={list}
          className="select-list"
          role="listbox"
          aria-label={label}
          style={{ left: at.left, width: at.width, top: at.top, bottom: at.bottom, maxHeight: at.maxHeight }}
        >
          {options.map(([v, text], i) => (
            <button
              id={optionId(i)}
              key={v}
              type="button"
              role="option"
              tabIndex={-1}
              aria-selected={v === value}
              data-active={i === cursorIndex ? 'true' : undefined}
              className="select-opt"
              ref={(el) => { if (el) rows.current.set(v, el); else rows.current.delete(v) }}
              onMouseDown={(e) => e.preventDefault()}
              onMouseEnter={() => setCursor(i)}
              onClick={() => pick(v)}
            >
              <span className="select-opt-tick" aria-hidden="true">
                {v === value ? <Icon icon={CheckIcon} size={13} /> : null}
              </span>
              <span className="select-opt-text">{text}</span>
            </button>
          ))}
        </div>,
        host,
      )}
    </>
  )
}
