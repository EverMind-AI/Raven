/* The Quote selection button that floats over a text selection in a completed
 * assistant answer.
 *
 * It offers itself only where the selection stays inside one answer's prose --
 * never a button, an imported session, or an answer still streaming -- and
 * keeps itself on screen above or below the selected range. A click re-reads
 * the selection, so one that changed since the button was offered is not
 * quoted; quoting stages the excerpt in the composer without touching the
 * draft.
 */
import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'

import { t } from '../../i18n/t'
import { readingImported } from '../../lib/imported'
import { SELECTION_LIMIT, validSelection } from '../../lib/quote'
import { sources } from '../../state/sources'
import { shownLane } from './mount'

import type { ReactElement } from 'react'

function prose(node: Node): Element | null {
  const el = node instanceof Element ? node : node.parentElement
  return el?.closest('button, [role="button"]') ? null : el?.closest('#stage .answer[data-answer] > .prose') ?? null
}

function readSelection() {
  const selection = document.getSelection()
  if (!selection || selection.isCollapsed || selection.rangeCount !== 1 || !sources.transcript?.quote) return null
  const range = selection.getRangeAt(0)
  const box = prose(range.startContainer)
  if (!box || box !== prose(range.endContainer) || readingImported()) return null
  const lane = shownLane()
  const id = Number(box.parentElement?.dataset.answer)
  const source = lane?.segs.find(seg => seg.id === id)
  if (!lane?.main || source?.kind !== 'answer' || source.shown != null) return null
  const text = selection.toString().trim()
  const tooLong = text.length > SELECTION_LIMIT
  if (!tooLong && !validSelection(text)) return null
  const view = box.closest('#scroll')?.getBoundingClientRect()
  const rect = range.getBoundingClientRect()
  if (!view || !rect.width || !rect.height) return null
  const top = Math.max(0, view.top)
  const bottom = Math.min(window.innerHeight, view.bottom, document.querySelector('.dock')?.getBoundingClientRect().top ?? view.bottom)
  const left = Math.max(0, view.left, rect.left)
  const right = Math.min(window.innerWidth, view.right, rect.right)
  if (left >= right || rect.bottom <= top || rect.top >= bottom || bottom - top < 34) return null
  const y = rect.top - 38 >= top ? rect.top - 38 : Math.min(rect.bottom + 6, bottom - 32)
  return { lane, source, text, tooLong, x: (left + right) / 2, y }
}

export function SelectionQuote(): ReactElement | null {
  const [target, setTarget] = useState<ReturnType<typeof readSelection>>(null)
  useEffect(() => {
    const update = () => setTarget(readSelection())
    const scroll = document.getElementById('scroll')
    document.addEventListener('selectionchange', update)
    scroll?.addEventListener('scroll', update, { passive: true })
    window.addEventListener('resize', update)
    return () => {
      document.removeEventListener('selectionchange', update)
      scroll?.removeEventListener('scroll', update)
      window.removeEventListener('resize', update)
    }
  }, [])
  useEffect(() => {
    if (!target) return
    const dismiss = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing || event.keyCode === 229) return
      event.stopPropagation()
      document.getSelection()?.removeAllRanges()
      setTarget(null)
    }
    document.addEventListener('keydown', dismiss, true)
    return () => document.removeEventListener('keydown', dismiss, true)
  }, [target])
  if (!target) return null
  const label = target.tooLong ? t('gui.answer.quote_too_long') : t('gui.answer.quote_selection')
  return createPortal(
    <button type="button" className="transcript-selection-quote"
      disabled={target.tooLong}
      title={target.tooLong ? label : undefined}
      style={{ left: `clamp(min(5rem, 50vw), ${target.x}px, max(50vw, 100vw - 5rem))`, top: target.y }}
      onPointerDown={event => { if (event.button === 0) event.preventDefault() }}
      onClick={() => {
        const current = readSelection()
        setTarget(null)
        if (current?.source !== target.source || current.text !== target.text) return
        document.getSelection()?.removeAllRanges()
        sources.transcript?.quote?.(current.lane, current.source, current.text)
      }}>{label}</button>,
    document.body,
  )
}
