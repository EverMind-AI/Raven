/* The "@" in the composer bar, and the menu it opens.
 *
 * Two things a conversation can be pointed at, behind one button: the folder
 * its turns run in, and the knowledge bases they may search. Both are answers
 * to the same question -- what is this about -- which is why they share a
 * button rather than each having one, and why the bar reads as a line of
 * actions rather than a row of chips.
 *
 * The folder row hands off to the workdir popover, which already owns picking
 * one; nothing here reimplements it. The bases row opens its own panel in
 * place, because ticking several is not a pick-one-and-close.
 *
 * The button and the menu share one anchor (`.chrome-anch`), the way the "+"
 * and the chips beside it do, so the stylesheet hangs the menu off the
 * button's top edge and lib/popover.ts keeps its horizontal edge inside the
 * room.
 */

import { useLayoutEffect, useRef, useSyncExternalStore } from 'react'

import { t } from '../i18n/t'
import { usePopoverFit } from '../lib/popover'
import * as lang from '../state/lang'
import * as mentions from '../state/mentions'
import * as wd from '../state/workdir'
import { FOLDER, WorkdirPopover } from './WorkdirPopover'

import type { JSX } from 'react'

function Glyph({ d }: { d: string }): JSX.Element {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true" className="pico">
      <path d={d} />
    </svg>
  )
}

/** A stack of sheets: the drawing the knowledge page uses for a base. */
const BOOKS = 'M4 6.5A2 2 0 0 1 6 4.5h5v15H6a2 2 0 0 0-2 2ZM20 6.5a2 2 0 0 0-2-2h-5v15h5a2 2 0 0 1 2 2Z'

export function AtBtn(): JSX.Element {
  const s = useSyncExternalStore(mentions.subscribe, mentions.get)
  useSyncExternalStore(lang.subscribe, lang.get)
  const word = lang.attr('gui.at.point')
  return (
    <button
      className={s.picked.length ? 'plus chrome-at-set' : 'plus'}
      id="atBtn"
      aria-expanded={s.open ? 'true' : 'false'}
      aria-haspopup="true"
      data-tip={word}
      aria-label={word}
      onClick={() => mentions.toggle()}
    >
      <span aria-hidden="true">@</span>
      {/* How many bases it is pointed at, on the button rather than only
          inside the menu: the scope of a question is worth seeing while it is
          being typed, not only while it is being set. */}
      {s.picked.length > 0 && <span className="chrome-at-n">{s.picked.length}</span>}
    </button>
  )
}

function Bases({ s }: { s: mentions.MentionState }): JSX.Element {
  if (s.failed) {
    return (
      <div className="chrome-at-note">{s.failed}</div>
    )
  }
  if (s.bases === null) {
    return <div className="chrome-at-note">{t('gui.at.loading')}</div>
  }
  if (!s.bases.length) {
    return <div className="chrome-at-note">{t('gui.at.no_bases')}</div>
  }
  return (
    <>
      {s.bases.map((base) => {
        const on = s.picked.includes(base.id)
        return (
          <button
            key={base.id}
            className="prow chrome-at-row"
            role="menuitemcheckbox"
            aria-checked={on}
            onClick={() => mentions.pick(base.id)}
          >
            <span className="chrome-at-tick" aria-hidden="true">
              {on ? '✓' : ''}
            </span>
            <span className="nm">{base.name}</span>
            <span className="chrome-at-count">{t('gui.at.documents', { n: base.documents })}</span>
          </button>
        )
      })}
    </>
  )
}

export function AtPopover(): JSX.Element {
  const s = useSyncExternalStore(mentions.subscribe, mentions.get)
  const folder = useSyncExternalStore(wd.subscribe, wd.get)
  useSyncExternalStore(lang.subscribe, lang.get)
  const popRef = useRef<HTMLDivElement>(null)
  /* The panel the reader last saw (the root rows or the bases list) stays
     through the exit, so the closing popover leaves with its content and
     height; inert takes it out of reach in the same commit the close lands.
     Nothing is here before the first open. */
  const last = useRef<mentions.MentionState | null>(null)
  useLayoutEffect(() => {
    if (s.open) last.current = s
  }, [s])
  usePopoverFit(popRef, s.open)
  const shown = s.open ? s : last.current
  /* A conversation takes its working directory at the create and cannot be
     moved afterwards, which is why the chip hides itself there. The row has to
     go with it: offered and pressed, it would open a popover the same state
     forces shut, under an anchor that is not on screen -- a row that does
     nothing, which is worse than one that is not there. */
  const movable = !folder.paint?.locked
  return (
    <div
      ref={popRef}
      className="pop"
      id="atPop"
      data-open={s.open ? 'true' : 'false'}
      inert={!s.open}
      role="dialog"
      aria-label={lang.attr('gui.at.point')}
    >
      {shown ? (
        shown.panel === 'bases' ? (
          <>
            <button className="prow chrome-at-row chrome-at-back" onClick={() => mentions.openRows()}>
              <span aria-hidden="true">{'‹'}</span>
              <span className="nm">{t('gui.at.bases')}</span>
            </button>
            <Bases s={shown} />
          </>
        ) : (
          <>
            {/* The folder first, because it is the one every conversation has
                whether or not anybody set it. */}
            {movable && (
              <button
                className="prow chrome-plus-row"
                onClick={() => {
                  mentions.close()
                  wd.toggle()
                }}
              >
                <Glyph d={FOLDER} />
                <span className="nm">{t('gui.at.folder')}</span>
                {/* Which one, on the row rather than only behind it: a reader
                    opening this menu is asking what the conversation is
                    pointed at, and half the answer is a name. */}
                <span className="chrome-at-count">{folder.paint?.label ?? ''}</span>
              </button>
            )}
            <button className="prow chrome-plus-row" onClick={() => mentions.openBases()}>
              <Glyph d={BOOKS} />
              <span className="nm">{t('gui.at.bases')}</span>
              {shown.picked.length > 0 && <span className="chrome-at-count">{shown.picked.length}</span>}
            </button>
          </>
        )
      ) : null}
    </div>
  )
}

/* The button and its menus in one anchor, the way the "+" is.
 *
 * Both menus. The folder used to be chosen from a chip of its own, and its
 * popover hung off that chip; the chip said which folder and opened the
 * popover, and this button's Folder row did the same thing one click further
 * in. The row names the folder now, so the chip was a second door to one
 * place -- and the popover it anchored had to come here with it, or the row
 * would open something with nowhere to hang. */
export function At(): JSX.Element {
  return (
    <span className="chrome-anch">
      <AtBtn />
      <AtPopover />
      <WorkdirPopover />
    </span>
  )
}
