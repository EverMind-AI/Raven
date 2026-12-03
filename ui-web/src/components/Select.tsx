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
import { useEffect, useRef, useState } from 'react'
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
  const [at, setAt] = useState<{ left: number; width: number; top?: number; bottom?: number } | null>(null)
  const [cursor, setCursor] = useState(0)
  const current = options.find(([v]) => v === value)

  const close = (): void => setAt(null)

  const open = (): void => {
    const r = btn.current!.getBoundingClientRect()
    const below = window.innerHeight - r.bottom
    const width = Math.max(r.width, 200)
    setCursor(Math.max(0, options.findIndex(([v]) => v === value)))
    setAt(below < LIST_H + 12 && r.top > below
      ? { left: r.left, width, bottom: window.innerHeight - r.top + 4 }
      : { left: r.left, width, top: r.bottom + 4 })
  }

  const pick = (v: string): void => {
    close()
    btn.current?.focus()
    if (v !== value) onPick(v)
  }

  useEffect(() => {
    if (!at) return
    const sel = rows.current.get(value)
    sel?.focus({ preventScroll: true })
    sel?.scrollIntoView?.({ block: 'nearest' })
    const inside = (n: EventTarget | null): boolean =>
      !!n && (!!list.current?.contains(n as Node) || !!btn.current?.contains(n as Node))
    const away = (e: Event): void => { if (!inside(e.target)) close() }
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
    document.addEventListener('keydown', esc, true)
    window.addEventListener('scroll', moved, true)
    window.addEventListener('resize', close)
    return () => {
      document.removeEventListener('mousedown', away, true)
      document.removeEventListener('keydown', esc, true)
      window.removeEventListener('scroll', moved, true)
      window.removeEventListener('resize', close)
    }
  }, [at, value])

  const onKey = (e: KeyboardEvent): void => {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
    e.preventDefault()
    const next = Math.min(options.length - 1, Math.max(0, cursor + (e.key === 'ArrowDown' ? 1 : -1)))
    setCursor(next)
    const row = options[next]
    if (row) rows.current.get(row[0])?.focus()
  }

  return (
    <>
      <button
        ref={btn}
        type="button"
        className={['select', className].filter(Boolean).join(' ')}
        aria-haspopup="listbox"
        aria-expanded={!!at}
        aria-label={label}
        onClick={() => (at ? close() : open())}
        onKeyDown={(e) => {
          if ((e.key === 'ArrowDown' || e.key === 'Enter' || e.key === ' ') && !at) {
            e.preventDefault()
            open()
          }
        }}
      >
        <span className="select-label">{current ? current[1] : value}</span>
        <span className="select-ch" aria-hidden="true">{'⌄'}</span>
      </button>
      {at && createPortal(
        <div
          ref={list}
          className="select-list"
          role="listbox"
          aria-label={label}
          onKeyDown={onKey}
          style={{ left: at.left, width: at.width, top: at.top, bottom: at.bottom, maxHeight: LIST_H }}
        >
          {options.map(([v, text], i) => (
            <button
              key={v}
              type="button"
              role="option"
              aria-selected={v === value}
              className="select-opt"
              ref={(el) => { if (el) rows.current.set(v, el); else rows.current.delete(v) }}
              onFocus={() => setCursor(i)}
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
