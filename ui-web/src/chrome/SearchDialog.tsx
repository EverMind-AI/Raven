/* The session search dialog. The rail's magnifier and the page's Cmd+K both
 * raise it; both go through `state/find.ts`, which is why the term lives there
 * rather than in this component.
 *
 * Two sources answer one term. The rail's rows are matched locally on the title
 * and the last-message preview, instantly; the stored transcripts are asked
 * 250 ms after typing stops, and their hits are drawn under the conversation
 * they belong to. A click on a conversation opens it; a click on a message
 * opens it at that message, which the resume spends through
 * `state/session/jump.ts`.
 *
 * The field is uncontrolled: React never writes its value back, so the caret
 * and an input method's composition stay the browser's. What is this
 * component's own is the active row, because it is a fact about the filtered
 * list and nothing outside re-renders it.
 */

import { Search01Icon } from '@hugeicons/core-free-icons'
import { Fragment, useEffect, useRef, useState, useSyncExternalStore } from 'react'

import { Icon } from '../components/Icon'
import { composing } from '../features/composer/store'
import * as turn from '../features/composer/turn'
import * as store from '../features/rail/store'
import { revealHistoryMessage, revealTail } from '../features/transcript/source'
import { t } from '../i18n/t'
import { current as currentSession } from '../lib/session'
import { gone, has } from '../rpc/capabilities'
import { liveMode } from '../rpc/chooseTransport'
import { gateway } from '../rpc/gateway'
import * as find from '../state/find'
import * as lang from '../state/lang'
import * as jump from '../state/session/jump'
import * as registry from '../state/session/registry'

import type { SessRow } from '../features/rail/types'
import type { ResultOf } from '../rpc/generated'
import type { JSX, KeyboardEvent as ReactKeyboardEvent } from 'react'

type Hit = ResultOf<'session.search'>['hits'][number]

/* One conversation, then its message hits. A conversation with only a title or
   excerpt match is the same header with no hits beneath it. */
interface SessionItem {
  kind: 'session'
  row: SessRow
  local: boolean
  hits: number
}
interface HitItem {
  kind: 'hit'
  row: SessRow
  hit: Hit
}
type Item = SessionItem | HitItem

/* What the reader typed is text, not a pattern: a term of `(` or `*` must still
   find the row it is written in. */
function parts(text: string, term: string): Array<{ text: string; hit: boolean }> {
  if (!term) return [{ text, hit: false }]
  const escaped = term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const out: Array<{ text: string; hit: boolean }> = []
  let last = 0
  for (const m of text.matchAll(new RegExp(escaped, 'gi'))) {
    const at = m.index ?? 0
    if (at > last) out.push({ text: text.slice(last, at), hit: false })
    out.push({ text: m[0], hit: true })
    last = at + m[0].length
  }
  if (!out.length) return [{ text, hit: false }]
  if (last < text.length) out.push({ text: text.slice(last), hit: false })
  return out
}

function Marked({ text, term }: { text: string; term: string }): JSX.Element {
  return (
    <>
      {parts(text, term).map((part, i) =>
        part.hit ? <mark key={i}>{part.text}</mark> : <Fragment key={i}>{part.text}</Fragment>,
      )}
    </>
  )
}

const localMatch = (row: SessRow, term: string): boolean =>
  !term || row.title.toLowerCase().includes(term) || (row.last ?? '').toLowerCase().includes(term)

export function SearchDialog(): JSX.Element {
  const s = useSyncExternalStore(find.subscribe, find.get)
  const rail = useSyncExternalStore(store.subscribe, store.get)
  useSyncExternalStore(lang.subscribe, lang.get)
  const [active, setActive] = useState(0)
  const [found, setFound] = useState<{ query: string; hits: Hit[] }>({ query: '', hits: [] })
  const [searching, setSearching] = useState(false)
  const [inComposition, setInComposition] = useState(false)
  const field = useRef<HTMLInputElement>(null)
  const clear = useRef<HTMLButtonElement>(null)
  const veil = useRef<HTMLDivElement>(null)
  const list = useRef<HTMLDivElement>(null)
  const cancelIdleReplay = useRef<(() => void) | null>(null)
  /* One number per effect run: a slow answer for an older term must not paint
     over the results of the term typed after it. */
  const asked = useRef(0)

  const whenIdle = (run: () => void): (() => void) => {
    let timer = 0
    let cancelled = false
    const check = (): void => {
      if (cancelled) return
      if (!turn.busy()) {
        run()
        return
      }
      timer = window.setTimeout(check, 100)
    }
    check()
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }

  useEffect(() => {
    asked.current += 1
    const mine = asked.current
    const term = s.query.trim()
    if (!s.open || !term) {
      setFound({ query: '', hits: [] })
      setSearching((prev) => (prev ? false : prev))
      return
    }
    /* An input method is still choosing characters, the demo has no server, or
       an older gateway refused the method: the local matches are the answer. */
    if (inComposition || !liveMode() || !has('session.search')) {
      setSearching((prev) => (prev ? false : prev))
      return
    }
    setSearching(true)
    const timer = window.setTimeout(() => {
      try {
        void gateway()
          .call('session.search', { query: term, limit: 20 })
          .then(
            (r) => {
              if (asked.current !== mine) return
              setFound({ query: term, hits: r.hits })
              setSearching(false)
            },
            (err) => {
              if (asked.current !== mine) return
              gone('session.search', err)
              setFound({ query: term, hits: [] })
              setSearching(false)
            },
          )
      } catch {
        if (asked.current === mine) {
          setFound({ query: term, hits: [] })
          setSearching(false)
        }
      }
    }, 250)
    return () => window.clearTimeout(timer)
  }, [s.query, s.open, inComposition])

  /* The results as they are drawn: rail order, one header per conversation
     that matched locally or has message hits, its hits beneath it. A hit whose
     conversation is not in the rail (archived while the dialog was open, or
     deleted) has nothing to open and is left out. */
  const hits = found.query === s.query ? found.hits : []
  const groups = new Map<string, Hit[]>()
  for (const hit of hits) {
    const held = groups.get(hit.session_id)
    if (held) held.push(hit)
    else groups.set(hit.session_id, [hit])
  }
  const items: Item[] = []
  for (const row of rail.snap?.rows ?? []) {
    const rowHits = groups.get(row.id) ?? []
    groups.delete(row.id)
    const local = localMatch(row, s.query)
    if (!local && !rowHits.length) continue
    items.push({ kind: 'session', row, local, hits: rowHits.length })
    for (const hit of rowHits) items.push({ kind: 'hit', row, hit })
  }
  const sessionCount = items.filter((item) => item.kind === 'session').length
  const messageCount = items.length - sessionCount
  const at = Math.min(active, Math.max(0, items.length - 1))
  /* Whether results are on screen, which is not the same as whether the filter
     matched: with no term typed nothing is rendered, so a key must not act on
     the rows that are merely waiting behind it. */
  const showing = Boolean(s.query && items.length)

  useEffect(() => setActive(0), [s.query, s.open])

  useEffect(() => {
    if (s.open) {
      field.current?.focus()
      return
    }
    if (field.current) field.current.value = ''
    find.set({ query: '' })
  }, [s.open])

  /* The active row is reached by moving aria-activedescendant while focus stays
     in the field, so the browser never scrolls it in: a list taller than the
     card would otherwise let the selection walk out of sight. */
  useEffect(() => {
    const el = list.current?.children[at] as HTMLElement | undefined
    el?.scrollIntoView?.({ block: 'nearest' })
  }, [at, s.query])

  useEffect(() => {
    const el = veil.current
    if (!el) return
    const away = (e: Event): void => {
      if (e.target === el) find.toggle(false)
    }
    el.addEventListener('click', away)
    return () => el.removeEventListener('click', away)
  }, [])

  useEffect(() => () => cancelIdleReplay.current?.(), [])

  const choose = (row: SessRow | undefined): void => {
    if (!row) return
    cancelIdleReplay.current?.()
    cancelIdleReplay.current = null
    store.openSession(row)
    find.toggle(false)
  }

  const openHit = (row: SessRow, hit: Hit): void => {
    cancelIdleReplay.current?.()
    cancelIdleReplay.current = null
    const target = {
      sessionId: hit.session_id,
      index: hit.message_index,
      role: hit.role,
      ...(hit.at ? { at: hit.at } : {}),
    }
    if (currentSession() === row.id) {
      /* Already on screen: the last history read can reveal a stored row. A
         live turn added after that read has no recorded row; replaying gives
         the jump a fresh index map instead of dropping the reader at the tail. */
      if (!revealHistoryMessage(hit.message_index, hit.at, hit.role)) {
        if (turn.busy()) {
          revealTail()
          cancelIdleReplay.current = whenIdle(() => {
            cancelIdleReplay.current = null
            if (currentSession() !== row.id) return
            jump.want(target)
            store.openSession(row)
            void registry.replay(row)
          })
        } else {
          jump.want(target)
          store.openSession(row)
          void registry.replay(row)
          find.toggle(false)
          return
        }
      }
    } else {
      jump.want(target)
    }
    store.openSession(row)
    find.toggle(false)
  }

  const activate = (item: Item | undefined): void => {
    if (!item) return
    if (item.kind === 'session') choose(item.row)
    else openHit(item.row, item.hit)
  }

  /* The card claims aria-modal, so Tab stays in it: the page behind the scrim
     is dimmed and out of reach, and a Tab that walked into it would land the
     reader on a control they cannot see. The stops are the refs this component
     already holds, in the order they are laid out. */
  const onTab = (e: ReactKeyboardEvent<HTMLDivElement>): void => {
    if (e.key !== 'Tab') return
    const stops: HTMLElement[] = []
    if (field.current) stops.push(field.current)
    if (clear.current && !clear.current.hidden) stops.push(clear.current)
    if (list.current) stops.push(...(Array.from(list.current.children) as HTMLElement[]))
    const i = stops.indexOf(e.target as HTMLElement)
    if (i === -1) return
    e.preventDefault()
    const next = e.shiftKey ? (i - 1 + stops.length) % stops.length : (i + 1) % stops.length
    stops[next]?.focus()
  }

  const onKey = (e: ReactKeyboardEvent<HTMLInputElement>): void => {
    /* Composition belongs to the input method: the Enter that picks a candidate
       must not also pick a conversation. */
    if (composing(e.nativeEvent)) return
    if (e.key === 'Escape') {
      e.stopPropagation()
      find.toggle(false)
      return
    }
    if (!showing) return
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setActive((at + 1) % items.length)
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setActive((at - 1 + items.length) % items.length)
    } else if (e.key === 'Enter') {
      e.preventDefault()
      activate(items[at])
    }
  }

  return (
    <div className="veil" id="findVeil" ref={veil} data-open={s.open ? 'true' : 'false'} inert={!s.open}>
      <div className="chrome-find-card" role="dialog" aria-modal="true" aria-label={lang.attr('gui.search_sessions')} onKeyDown={onTab}>
        <div className="chrome-find-field">
          <span className="chrome-find-ic"><Icon icon={Search01Icon} size={16} /></span>
          <input
            id="sfind"
            ref={field}
            placeholder={t('gui.search_sessions')}
            aria-label={lang.attr('gui.search_sessions')}
            role="combobox"
            aria-autocomplete="list"
            aria-expanded={showing}
            aria-controls={showing ? 'findList' : undefined}
            aria-activedescendant={showing ? `findhit-${at}` : undefined}
            autoComplete="off"
            onInput={(e) => find.set({ query: e.currentTarget.value.trim().toLowerCase() })}
            onCompositionStart={() => setInComposition(true)}
            onCompositionEnd={() => setInComposition(false)}
            onKeyDown={onKey}
          />
          <button
            className="chrome-find-clr"
            id="sclr"
            ref={clear}
            hidden={!s.query}
            aria-label={lang.attr('gui.clear_search')}
            onClick={() => {
              if (field.current) field.current.value = ''
              find.set({ query: '' })
              field.current?.focus()
            }}
          >
            &#10005;
          </button>
        </div>
        {s.query ? (
          <>
            <div className="chrome-find-count" id="findCount">
              {searching && !items.length
                ? t('gui.find.searching')
                : t('gui.find.count_hits', { sessions: sessionCount, hits: messageCount })}
            </div>
            {items.length ? (
              <div className="chrome-find-list" id="findList" ref={list} role="listbox" aria-labelledby="findCount">
                {items.map((item, i) =>
                  item.kind === 'session' ? (
                    <button
                      key={`s-${item.row.id}`}
                      className="chrome-find-hit chrome-find-group"
                      role="option"
                      id={`findhit-${i}`}
                      aria-selected={i === at}
                      onMouseEnter={() => setActive(i)}
                      onClick={() => choose(item.row)}
                    >
                      <span className="chrome-find-title"><Marked text={item.row.title} term={s.query} /></span>
                      {item.local && item.row.last
                        ? <span className="chrome-find-excerpt"><Marked text={item.row.last} term={s.query} /></span>
                        : null}
                      {item.hits
                        ? <span className="chrome-find-hits">{t('gui.find.hits', { n: item.hits })}</span>
                        : null}
                    </button>
                  ) : (
                    <button
                      key={`h-${item.row.id}-${item.hit.message_index}`}
                      className="chrome-find-hit chrome-find-msg"
                      role="option"
                      id={`findhit-${i}`}
                      aria-selected={i === at}
                      onMouseEnter={() => setActive(i)}
                      onClick={() => openHit(item.row, item.hit)}
                    >
                      <span className="chrome-find-role">
                        {t(item.hit.role === 'user' ? 'gui.find.role_user' : 'gui.find.role_assistant')}
                      </span>
                      <span className="chrome-find-excerpt"><Marked text={item.hit.text} term={s.query} /></span>
                    </button>
                  ),
                )}
              </div>
            ) : searching ? null : (
              <div className="chrome-find-empty">{t('gui.find.empty')}</div>
            )}
          </>
        ) : null}
      </div>
    </div>
  )
}
