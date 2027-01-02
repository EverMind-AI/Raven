import { Cancel01Icon, File01Icon } from '@hugeicons/core-free-icons'
import { useEffect, useRef, useState, useSyncExternalStore } from 'react'

import verbSpec from '../../../../ui-shared/verbs.json'
import { FileBadge, Icon } from '../../components/Icon'
import { t } from '../../i18n/t'
import { readMessage } from '../../lib/attachments'
import { quotedMessage } from '../../lib/quote'
import * as lightbox from '../../state/lightbox'
import { sources } from '../../state/sources'
import { FeatherGlyph } from './FeatherGlyph'
import * as store from './store'
import { SubagentOrbs } from './SubagentOrbs'

import type { Attachment, SlashCmd } from './types'
import type { ReactElement } from 'react'

/* The dock's four drawn collections. Each is its own root over the container
 * page.html already carries -- #queued, #atts, #slashList, and a host in the
 * dock just above the composer card for the live turn row -- so the markup,
 * the class names and the layout read exactly as the renderer they replace.
 *
 * The static single elements of the dock (the field, the send button, the
 * palette's popover shell, the back-to-bottom pill) stay markup and are
 * written by the store: they are one element each, reached by id from half the
 * page, and their whole state is a handful of attributes.
 */

const PEN = 'M4.5 19.5h4L19 9a2.12 2.12 0 0 0-3-3L5.5 16.5v3ZM15.5 6.5l2 2'
const CROSS = 'M6.5 6.5l11 11M17.5 6.5l-11 11'

function useComposer(): number {
  return useSyncExternalStore(store.subscribe, () => store.get().v)
}

/* An icon-only button whose verb lives in the hover pill ([data-tip]). */
function IcBtn({ label, path, onClick }: {
  label: string; path: string; onClick: () => void
}): ReactElement {
  return (
    <button className="icb" data-tip={label} aria-label={label} onClick={onClick}
      dangerouslySetInnerHTML={{
        __html: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${path}"/></svg>`,
      }} />
  )
}

/* ── queued messages ──────────────────────────────────────────────────── */

/* Uncontrolled on purpose: the text belongs to the input until it is
   committed, so typing in a queued row repaints nothing. Escape has to disarm
   the blur commit before it lands, which is what the ref is for. */
function QueueEdit({ text, i }: { text: string; i: number }): ReactElement {
  const ref = useRef<HTMLInputElement | null>(null)
  const cancelled = useRef(false)
  useEffect(() => {
    const e = ref.current
    if (!e) return
    e.focus()
    e.select()
  }, [])
  const done = (commit: boolean): void => {
    if (commit) store.commitRow(i, ref.current ? ref.current.value : '')
    else store.cancelRow()
  }
  return (
    <input ref={ref} defaultValue={text}
      onBlur={() => { if (!cancelled.current) done(true) }}
      onKeyDown={(e) => {
        if (store.composing(e.nativeEvent)) return
        if (e.key === 'Enter') {
          e.preventDefault()
          done(true)
        }
        if (e.key === 'Escape') {
          cancelled.current = true
          done(false)
        }
      }} />
  )
}

export function QueueList(): ReactElement {
  useComposer()
  const editing = store.get().editing
  return (
    <>
      {store.queue().map(({ text }, i) => {
        const reply = quotedMessage(text)
        const queued = readMessage(text)
        const body = reply ? reply.body : queued.body
        return (
          <div className="qrow" key={i}>
            {reply ? <span title={reply.quote.text}>{t('gui.composer.quoted')}</span> : null}
            {editing === i ? <QueueEdit text={body} i={i} /> : <span className="v">{body}</span>}
            {queued.atts.length ? (
              <span className="cp-qatts">
                {queued.atts.map((p, n) => <span className="cp-qatt" key={`${n}:${p}`} title={p}>{p}</span>)}
              </span>
            ) : null}
            <IcBtn label={t('gui.q.edit')} path={PEN} onClick={() => store.editRow(i)} />
            <IcBtn label={t('gui.q.remove')} path={CROSS} onClick={() => store.removeRow(i)} />
          </div>
        )
      })}
    </>
  )
}

/* ── the attachment tray ──────────────────────────────────────────────── */

/* The badge a staged file wears, by its extension: the two kinds the design
   draws one for, and a plain file glyph for the rest. */
function kindMark(name: string): ReactElement {
  const ext = name.slice(name.lastIndexOf('.') + 1).toLowerCase()
  if (ext === 'pdf') return <FileBadge kind="pdf" />
  if (ext === 'doc' || ext === 'docx') return <FileBadge kind="doc" />
  return <Icon icon={File01Icon} size={14} />
}

function AttChip({ a, i }: { a: Attachment; i: number }): ReactElement {
  const isImg = !!a.url
  const size = a.uploading ? t('gui.att.uploading') : store.fmtSize(a.size)
  const tip = size ? `${a.name} · ${size}` : a.name
  const rm = (
    <button className="rm" aria-label={t('gui.att.remove', { name: a.name })}
      onClick={(e) => { e.stopPropagation(); store.removeAtt(i) }}>
      {isImg ? '✕' : <Icon icon={Cancel01Icon} size={12} />}
    </button>
  )
  if (isImg) {
    return (
      <div className={'att img' + (a.uploading ? ' up' : '')}>
        {/* the square crops the image, so a click has to be able to show all of it */}
        <img src={a.url as string} alt={a.name} data-tip={tip} aria-description={tip}
          onClick={(e) => lightbox.open(a.url as string, a.name, { x: e.clientX, y: e.clientY })} />
        {rm}
      </div>
    )
  }
  /* The name and the badge are the chip; a finished file's size, where one is
     known, goes to the tooltip, and only an upload in flight says so in words. The
     remove button takes the badge's slot on hover, the way the design draws it,
     so the chip keeps its width. */
  return (
    <div className={'att' + (a.uploading ? ' up' : '')} data-tip={tip} aria-description={tip}>
      <span className="cp-ik">{kindMark(a.name)}{rm}</span>
      <span className="nm">{a.name}</span>
      {a.uploading ? <span className="sz">{size}</span> : null}
    </div>
  )
}

export function AttTray(): ReactElement {
  useComposer()
  const { atts, quote } = store.get()
  const note = quote?.note
  return (
    <>
      {note ? (
        <div className="cp-quote" data-selected={note.selected} aria-live="polite">
          <button title={note.selected ? undefined : note.text} aria-describedby={note.selected ? 'quotePreview' : undefined}
            onClick={() => sources.transcript?.revealQuote?.(note)}>
            {note.selected ? <strong>{t('gui.composer.one_quote')}</strong> : `${t('gui.composer.quoted')}: ${note.text}`}
          </button>
          {note.selected ? <span id="quotePreview" role="tooltip">{note.text}</span> : null}
          <button aria-label={t('gui.composer.remove_quote')} onClick={store.removeQuote}>
            <Icon icon={Cancel01Icon} size={14} />
          </button>
        </div>
      ) : null}
      {atts.map((a, i) => <AttChip key={i} a={a} i={i} />)}
    </>
  )
}

/* ── the slash palette ────────────────────────────────────────────────── */

function SlashRow({ x, on }: { x: SlashCmd; on: boolean }): ReactElement {
  return (
    <button className="srow" role="option" aria-selected={String(on) as 'true' | 'false'}
      onMouseDown={(e) => { e.preventDefault(); store.runSlash(x) }}>
      <span className="cmd">{store.slashCmd(x)}</span>
      <span className="d">{store.slashDesc(x)}</span>
    </button>
  )
}

export function SlashList(): ReactElement {
  useComposer()
  const s = store.get()
  return <>{s.slashRows.map((x, i) => <SlashRow key={x.id} x={x} on={i === s.slashSel} />)}</>
}

/* ── the live turn row ────────────────────────────────────────────────── */

/* The ticker's vocabularies, read from the same catalogue the TUI rotates in
   ui-shared/verbs.json: one edit moves both front ends. The word cycles every
   `rotationMs`, and the shared list is what keeps the two aligned. */
const VERBS = verbSpec.verbs
const VERB_ROTATION_MS = verbSpec.rotationMs

/* The clock and the rotating word. The word used to be fixed (starting /
   writing / working) for a distinction the reader cannot act on: whether the
   stream has produced a token yet does not change what to do next, and the
   glyph already says the turn is alive. It rotates again, now from the shared
   catalogue and on a fixed cadence rather than by state, because a turn's
   duration says more than which of three phases it is in -- and the same words
   the TUI ticks through are the ones the page shows.

   The word starts at a random offset, as the TUI's does, so two turns do not
   open with the same one; it is decoration, not the row's accessible name. The
   row still reads as one sentence built from `gui.live.busy`, and a word that
   changes every 2.5s must not be announced. */
export function TurnLive({ afterPaint }: { afterPaint?: () => void }): ReactElement | null {
  useComposer()
  /* `subagentRuns` and `subagentOrbs` are pushed into the composer store by
     app/install.ts from the tasks store, so this row reacts to a run starting
     or settling without importing the sibling domain.

     Both states draw the same three children in the same order -- the
     feathers, the fixed-width text slot, the orbs -- so React keeps the canvas
     and the orbs across the switch: the feathers do not restart and the orbs
     do not replay their entrance, and the orbs sit at one x in either state. */
  const live = store.get().live
  const orbs = store.get().subagentOrbs
  const [seed, setSeed] = useState(() => Math.floor(Math.random() * VERBS.length))
  useEffect(() => { if (afterPaint) afterPaint() })
  useEffect(() => {
    if (live) setSeed(Math.floor(Math.random() * VERBS.length))
  }, [live])
  if (!live) {
    /* The host turn is over but the work it delegated is not. No clock: this
       row measures the sub-agents' remaining time, not the host's last turn. */
    if (!store.waitingForSubagents()) return null
    return (
      <div className="turnlive" data-waiting="" role="status">
        <FeatherGlyph />
        <span className="cp-tslot"><span>{t('gui.live.waiting_subagents')}</span></span>
        <SubagentOrbs orbs={orbs} />
      </div>
    )
  }
  const ms = store.liveMs()
  const verb = VERBS[(seed + Math.floor(ms / VERB_ROTATION_MS)) % VERBS.length] ?? ''
  const clock = store.durText(ms)
  return (
    <div className="turnlive" aria-live="off" aria-label={t('gui.live.busy', { t: clock })}>
      <FeatherGlyph />
      <span className="cp-tslot">
        <span className="cp-tv">
          <span className="cp-verb" key={verb} aria-hidden="true">{verb}</span>
          <span className="cp-sep" aria-hidden="true">·</span>
          <span className="lb">{clock}</span>
        </span>
      </span>
      <SubagentOrbs orbs={orbs} />
    </div>
  )
}
