import { useMemo, useState, useSyncExternalStore } from 'react'

import { PageBar } from '../../components/PageBar'
import { TipWrap } from '../../components/TipWrap'
import {
  TwoPane, TwoPaneFind, TwoPaneHead, TwoPaneList, TwoPaneNoHit, TwoPaneNone, TwoPaneRow, TwoPaneWait,
} from '../../components/TwoPane'
import { t } from '../../i18n/t'
import { md } from '../../lib/prose'
import { subscribe as langSubscribe, tag as langTag } from '../../state/lang'
import { MemoryHero } from './MemoryHero'
import { BACKENDS, MEM_KINDS } from './names'
import * as store from './store'
import './styles.css'

import type { MemItem } from './types'
import type { JSX } from 'react'

/* The memory module page: a title row with the source switch, a banner
   whose tabs switch between the four memory kinds, and under it the
   rows of the picked kind with a semantic search box, beside them the picked
   memory, read-only. A store that cannot be read gives the pane under the
   banner to the state that explains why (store.paneState). */

function memWhen(iso?: string): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const two = (n: number) => String(n).padStart(2, '0')
  /* The page's language declaration, which is the only part of the language the
     date line cares about. Read here rather than passed in because this is not
     a component; MemoryApp subscribes to the store for the repaint. */
  return langTag().startsWith('zh')
    ? `${d.getMonth() + 1}月${d.getDate()}日 ${two(d.getHours())}:${two(d.getMinutes())}`
    : `${d.toLocaleString('en-US', { month: 'short' })} ${d.getDate()} ${two(d.getHours())}:${two(d.getMinutes())}`
}

/* A score reads as a fraction of one, whichever scale it arrives on: 0.86 and
   86 are the same score, and the number and the band under it have to agree
   about that. */
const scoreFrac = (v: number): number => (v > 1 ? v / 100 : v)

const scorePct = (v: number): string => `${Math.round(scoreFrac(v) * 100)}%`

/* Where a score lands, on one scale every score on the page shares: the word
   beside a confidence means the same as the word beside the next maturity, so
   the two can be read against each other. Two tables of thresholds would say
   two different things about the same number. */
const BANDS = [
  { min: 0.8, key: 'hi', word: 'gui.mem.band_hi' },
  { min: 0.5, key: 'mid', word: 'gui.mem.band_mid' },
  { min: 0, key: 'lo', word: 'gui.mem.band_lo' },
] as const

function bandOf(v: number): { key: string; word: string } {
  const b = BANDS.find((x) => scoreFrac(v) >= x.min) ?? BANDS[BANDS.length - 1]!
  return { key: b.key, word: b.word }
}

const MEM_GLYPH = (
  <svg viewBox="0 0 24 24"><path d="m12 4.5 8 4-8 4-8-4z" /><path d="m4 12.5 8 4 8-4" /><path d="m4 16.5 8 4 8-4" /></svg>
)

/* A fixture or a failed stats read cannot tell us which sources are installed. */
const canSwitch = (s: store.MemoryState): boolean =>
  Boolean(s.stats?.backend) || Boolean(s.stats?.available_backends?.length)

function BackendSwitch({ s }: { s: store.MemoryState }): JSX.Element {
  const available = new Set(s.stats?.available_backends ?? [])
  return (
    <div className="memsrc" role="group" aria-label={t('gui.mem.src')}>
      {BACKENDS.map((b) => {
        const why = available.has(b.name) ? undefined : t(b.name === 'everme' ? 'gui.mem.everme_install' : 'gui.mem.src_missing')
        return (
          <TipWrap
            key={b.name}
            tip={why}
            wrap={!available.has(b.name) && b.name === 'everme'}
          >
            <button
              type="button"
              className="memsrcbtn"
              aria-pressed={s.stats?.backend === b.name}
              aria-description={why}
              disabled={s.backendBusy || !available.has(b.name)}
              onClick={() => store.switchBackend(b.name)}
            >
              {t(b.label)}
            </button>
          </TipWrap>
        )
      })}
    </div>
  )
}

function EverMeSetup({ s }: { s: store.MemoryState }): JSX.Element {
  const status = s.stats?.everme_status
  const unavailable = status === 'unavailable'
  const disabled = status === 'disabled'
  const title = unavailable ? 'gui.mem.everme_unavailable'
    : disabled ? 'gui.mem.everme_disabled'
      : status === 'unauthorized' ? 'gui.mem.everme_refused' : 'gui.mem.everme_connect'
  return (
    <TwoPane>
      <TwoPaneNone
        icon={MEM_GLYPH}
        title={t(title)}
        action={{ label: t('gui.mem.local_recheck'), onClick: () => store.recheckConnection() }}
      >
        {unavailable ? t('gui.mem.everme_retry') : disabled ? t('gui.mem.everme_enable') : t('gui.mem.everme_install')}
      </TwoPaneNone>
    </TwoPane>
  )
}

/* What the switch has to say, under the title row and right-aligned with it:
   the sentence about a switch that waits, a write that failed, and the link
   that replaces a working cloud key. The link opens the same panel a missing
   key does, over a store that already answers; it is offered only while that
   store is what the pane shows. */
function SwitchNotes({ s, pane }: { s: store.MemoryState; pane: store.MemPane }): JSX.Element | null {
  const changeKey = pane === 'store'
    && s.stats?.backend === 'everos-cloud'
    && s.stats.cloud_key_set === true
    && !s.cloudRejected
  if (!s.backendNotice && !s.backendErr && !changeKey) return null
  return (
    <div className="memsrcnotes">
      {s.backendNotice ? <div className="memnote" role="status">{s.backendNotice}</div> : null}
      {s.backendErr ? <div className="memnote memerr" role="alert">{s.backendErr}</div> : null}
      {changeKey ? (
        <button type="button" className="memchange" onClick={() => store.startCloudEdit()}>
          {t('gui.mem.cloud_change')}
        </button>
      ) : null}
    </div>
  )
}

/* The cloud backend with no key: the page has nothing to read, and the store's
   error frame would blame the service for a step the reader has not taken.
   One field, one button, one way to get a key -- the panel is the whole pane
   until the key is on file. */
function CloudConnect({ s }: { s: store.MemoryState }): JSX.Element {
  const [key, setKey] = useState('')
  const save = () => store.saveCloudKey(key)
  /* The same panel serves "there is no key" and "replace the one on file";
     the copy is the only thing that changes. */
  const editing = s.stats?.cloud_key_set === true
  return (
    <div className="memconnect">
      <div className="memconnect-inner">
        <div className="memconnect-glyph" aria-hidden="true">
          <svg viewBox="0 0 24 24">
            <path d="M7.5 18.5h9a4 4 0 0 0 .6-7.95A6 6 0 0 0 5.6 9.4a4.55 4.55 0 0 0 1.9 9.1Z" />
          </svg>
        </div>
        <div className="memconnect-t">{t(editing ? 'gui.mem.cloud_change_t' : 'gui.mem.cloud_t')}</div>
        <div className="memconnect-sub">{t(editing ? 'gui.mem.cloud_change_sub' : 'gui.mem.cloud_sub')}</div>
        <div className="memconnect-row">
          <input
            className="memconnect-in"
            type="password"
            value={key}
            placeholder={t('gui.mem.cloud_ph')}
            aria-label={t('gui.mem.cloud_ph')}
            autoComplete="off"
            spellCheck={false}
            disabled={s.cloudBusy}
            onChange={(e) => setKey(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') save()
            }}
          />
          <button className="mini" disabled={s.cloudBusy || !key.trim()} onClick={save}>
            {s.cloudBusy ? (
              <>
                <span className="memconnect-spin" aria-hidden="true" />
                {t('gui.mem.cloud_checking')}
              </>
            ) : (
              t('gui.mem.cloud_save')
            )}
          </button>
        </div>
        {s.cloudErr ? <div className="memnote memerr">{s.cloudErr}</div> : null}
        <div className="memnote memconnect-link">
          <a href="https://everos.evermind.ai" target="_blank" rel="noreferrer">
            {t('gui.mem.cloud_get')}
          </a>
        </div>
      </div>
    </div>
  )
}

/* The local backend with no server: the same shape as the cloud key panel,
   because it is the same situation -- no store to read, and one action that
   fixes it. The backend starts this server at boot; this is for after that
   process went away. */
function LocalStart({ s }: { s: store.MemoryState }): JSX.Element {
  /* The plugin does not start a root the user manages, so a Start here could
     only be refused. The step is named as theirs, and the button looks again
     once they have taken it. Whose root it is stays the plugin's answer. */
  const theirs = s.stats?.local_startable === false
  return (
    <div className="memconnect">
      <div className="memconnect-inner">
        <div className="memconnect-glyph" aria-hidden="true">
          <svg viewBox="0 0 24 24">
            <path d="M4.5 6.5h15v11h-15z" />
            <path d="M4.5 10.5h15" />
            <path d="M7 14h3" />
          </svg>
        </div>
        <div className="memconnect-t">{t('gui.mem.local_t')}</div>
        <div className="memconnect-sub">{t(theirs ? 'gui.mem.local_foreign_sub' : 'gui.mem.local_sub')}</div>
        <div className="memconnect-row memconnect-actions">
          {theirs ? (
            <button className="mini" onClick={() => store.recheckConnection()}>
              {t('gui.mem.local_recheck')}
            </button>
          ) : (
            <button className="mini" disabled={s.localBusy} onClick={() => store.startLocal()}>
              {s.localBusy ? (
                <>
                  <span className="memconnect-spin" aria-hidden="true" />
                  {t('gui.mem.local_starting')}
                </>
              ) : (
                t('gui.mem.local_start')
              )}
            </button>
          )}
        </div>
        {s.localErr ? <div className="memnote memerr">{s.localErr}</div> : null}
      </div>
    </div>
  )
}

export function MemoryApp(): JSX.Element {
  const s = useSyncExternalStore(store.subscribe, store.get)
  /* The language the page resolved, so a pick repaints this island: memWhen
     above and every word below read it at render time (state/lang/store.ts).
     This subscription is what carries the repaint -- the whole-page redraw no
     longer lists this island. */
  useSyncExternalStore(langSubscribe, langTag)
  const pane = store.paneState(s)
  /* The fixture source's down note has no switch: there is no backend behind
     it to switch between. */
  const switchable = pane !== 'down' && canSwitch(s)
  return (
    <div className="memory-page">
      <PageBar title={t('gui.mem.title')} end={switchable ? <BackendSwitch s={s} /> : undefined} />
      {switchable ? <SwitchNotes s={s} pane={pane} /> : null}
      <MemoryHero s={s} />
      <MemoryPane s={s} pane={pane} />
    </div>
  )
}

/* What fills the pane under the banner, one branch per store.paneState. */
function MemoryPane({ s, pane }: { s: store.MemoryState; pane: store.MemPane }): JSX.Element {
  if (pane === 'evermeSetup') return <EverMeSetup s={s} />
  if (pane === 'down') {
    return (
      <TwoPane>
        <TwoPaneNone icon={MEM_GLYPH} title={t('gui.mem.off_t')}>{t('gui.mem.down')}</TwoPaneNone>
      </TwoPane>
    )
  }
  /* The cloud backend with no key is not a service failure: every read would
     answer 401, and the error frame would ask the reader to retry something
     only a key can fix. The panel takes the whole pane instead. */
  if (pane === 'cloudKey') {
    return (
      <TwoPane>
        <CloudConnect s={s} />
      </TwoPane>
    )
  }
  /* The local backend with no server: the store would answer only zeros, so
     the pane is the one action that brings it back. */
  if (pane === 'localStart') {
    return (
      <TwoPane>
        <LocalStart s={s} />
      </TwoPane>
    )
  }
  /* Not a failure and not an empty store: this install keeps its memories
     somewhere this page does not read. Saying so beats four zeros, which a
     reader takes for loss. The switch in the title row stays: leaving a
     backend that is missing or turned off is exactly what a reader needs
     here. */
  if (pane === 'note') {
    return (
      <TwoPane>
        <TwoPaneNone icon={MEM_GLYPH} title={t('gui.mem.off_t')}>{s.note}</TwoPaneNone>
      </TwoPane>
    )
  }
  /* A read that failed is the service being down, not an empty store -- an
     empty store answers, with no rows -- and it leaves the kind switch, the
     search and the list nothing to work on, their counts dashes. So it takes
     the whole frame, with the retry as its one control, instead of a red
     paragraph and a full-width button squeezed under a search box. */
  if (pane === 'error') {
    return (
      <TwoPane>
        <TwoPaneNone
          icon={MEM_GLYPH}
          title={t('gui.mem.err_t')}
          detail={s.err}
          action={{ label: t('gui.plug.retry'), onClick: () => store.recheckConnection() }}
        >
          {t('gui.mem.err_sub')}
        </TwoPaneNone>
      </TwoPane>
    )
  }
  const none = s.stats?.backend === 'everme' && s.kind !== 'profile'
    ? <TwoPaneNone icon={MEM_GLYPH}>{t(s.bySession ? 'gui.mem.everme_session_hint' : 'gui.mem.everme_search_hint')}</TwoPaneNone>
    : <TwoPaneNone icon={MEM_GLYPH} title={t('gui.mem.empty_t')}>{t('gui.mem.empty')}</TwoPaneNone>
  /* A profile is one item with no list to pick it from, so it takes the whole
     pane rather than sitting beside an empty column. */
  return (
    <TwoPane side={s.kind === 'profile' ? undefined : <MemSide s={s} />}>
      {pane === 'switching' ? (
        /* The switch's wait lives in the pane whose contents are changing; the
           list column keeps the shape it had, so it does not jump while the
           new backend is read. */
        <div className="memconnect">
          <div className="memconnect-inner">
            <div className="memconnect-glyph" aria-hidden="true">
              <span className="memconnect-spin" />
            </div>
            <div className="memconnect-t">{t('gui.mem.switching')}</div>
          </div>
        </div>
      ) : s.kind === 'profile' ? (
        s.items[0] ? <ProfileCard it={s.items[0]} /> : s.phase === 'ready' ? none : null
      ) : s.detail ? (
        <MemDetail it={s.detail} />
      ) : s.phase === 'ready' && !s.items.length && !s.q.trim() ? (
        /* "Nothing here yet" is this column's, and the list says nothing: said
           in both columns it reads as two separate emptinesses. */
        none
      ) : (s.phase === 'idle' || s.phase === 'loading') && !s.items.length ? (
        /* The first read is still out: "Pick a memory" here flashed for a
           moment before the key panel or the rows arrived, on every entry. */
        null
      ) : (
        <TwoPaneNone>{t('gui.mem.pick')}</TwoPaneNone>
      )}
    </TwoPane>
  )
}

/* The list column: what the picked kind is, the search over it, then the rows.
   The kind switch and its counts are the banner's. */
function MemSide({ s }: { s: store.MemoryState }): JSX.Element {
  const kindDef = MEM_KINDS.find((k) => k.kind === s.kind) ?? MEM_KINDS[0]!
  const canReadSession = s.stats?.backend === 'everme' && (s.kind === 'episode' || s.kind === 'agent_case')
  return (
    <>
      <div className="memnote">{t(kindDef.hint)}</div>
      {canReadSession ? (
        <div className="memsrc memlookup" role="group" aria-label={t('gui.mem.everme_lookup')}>
          <button type="button" className="memsrcbtn" aria-pressed={!s.bySession} onClick={() => store.setSessionMode(false)}>
            {t('gui.mem.everme_search')}
          </button>
          <button type="button" className="memsrcbtn" aria-pressed={s.bySession} onClick={() => store.setSessionMode(true)}>
            {t('gui.mem.everme_session')}
          </button>
        </div>
      ) : null}
      {/* Keyed by kind: switching kind resets the query, and the remount is
          what clears the field. */}
      <TwoPaneFind
        key={s.kind}
        value={s.q}
        onChange={(v) => store.search(v)}
        placeholder={t(s.bySession ? 'gui.mem.everme_session_ph' : 'gui.mem.search_ph')}
      />
      {/* Keyed by page: a new page starts at its first row, not wherever the
          last one was scrolled to. */}
      <TwoPaneList key={s.page}>
        {s.phase !== 'ready' && s.items.length === 0 ? (
          <TwoPaneWait />
        ) : s.items.length === 0 ? (
          s.q.trim() ? <TwoPaneNoHit>{t('gui.mem.none_found', { q: s.q })}</TwoPaneNoHit> : null
        ) : (
          s.items.map((it) => (
            <TwoPaneRow
              key={it.id}
              current={s.detail?.id === it.id}
              name={it.subject || it.summary || it.id}
              sub={(it.kind === 'agent_case' ? it.key_insight || it.body : it.summary || it.body) || ''}
              {...(it.timestamp ? { when: memWhen(it.timestamp) } : {})}
              onOpen={() => store.openDetail(it)}
            />
          ))
        )}
      </TwoPaneList>
      <Pager s={s} />
      {/* Kept through a page turn's reload: the rows stay up while the next
          page is read, and dropping this line for that moment moved the pager
          under the pointer that had just clicked it. Absent with no rows: "0
          total" under an empty list is a number about nothing, and the empty
          state beside it already says so. */}
      {!s.bySession && s.items.length > 0 && (s.phase === 'ready' || s.phase === 'loading') ? (
        <div className="memnote" role="status">{t(s.q.trim() ? 'gui.mem.n_hits' : 'gui.mem.n_total', { n: s.total })}</div>
      ) : null}
    </>
  )
}

/* profile_data values are engine-shaped: strings, arrays of objects,
   nested dicts, epoch stamps. Render all of them as prose lines. */
function memVal(v: unknown): string {
  if (v == null) return ''
  if (Array.isArray(v)) return v.map(memVal).filter(Boolean).join('\n')
  if (typeof v === 'object') {
    return Object.entries(v as Record<string, unknown>)
      .map(([k, x]) => `${k}: ${memVal(x)}`)
      .join(' · ')
  }
  return String(v)
}

function ProfileCard({ it }: { it: MemItem }): JSX.Element {
  const data = it.profile_data || {}
  return (
    <div className="memkv">
      {Object.keys(data).map((k) => {
        const isStamp = /_ms$/i.test(k) && Number(data[k]) > 1e12
        return (
          <div className="row" key={k}>
            <div className="k">{k}</div>
            <div className="v">{isStamp ? memWhen(new Date(Number(data[k])).toISOString()) : memVal(data[k])}</div>
          </div>
        )
      })}
    </div>
  )
}

function Pager({ s }: { s: store.MemoryState }): JSX.Element | null {
  const pages = Math.max(1, Math.ceil(s.total / store.MEM_PAGE_SIZE))
  if (s.bySession ? (s.page === 1 && !s.nextPage) : (s.q.trim() || pages <= 1)) return null
  return (
    <div className="hubpage">
      <button className="mini ghost" disabled={s.phase === 'loading' || s.page <= 1} onClick={() => store.pageBy(-1)}>
        {t('gui.mem.prev')}
      </button>
      <span className="pnote">{s.bySession ? t('gui.mem.everme_page', { p: s.page }) : t('gui.mem.page', { p: s.page, n: pages })}</span>
      <button className="mini ghost" disabled={s.phase === 'loading' || (s.bySession ? !s.nextPage : s.page >= pages)} onClick={() => store.pageBy(1)}>
        {t('gui.mem.next')}
      </button>
    </div>
  )
}

function Section({ label, text }: { label: string; text: string }): JSX.Element {
  /* The column redraws on every store notify, a keystroke in the find box
     included, and a long body is a parse each time: only the text decides it. */
  const html = useMemo(() => md(text), [text])
  return (
    <div className="pmsec">
      <div className="cap">{label}</div>
      {/* A memory is written as a document: the engine that learned it wrote
         it in markdown, the way a skill file is written. Rendered as markdown,
         so a skill reads as the document it is rather than as the source of
         one -- a heading is a heading, and a list is a list. The renderer's
         own escaping is what keeps the body a text and not markup. */}
      <div className="mempre prose" dangerouslySetInnerHTML={{ __html: html }} />
    </div>
  )
}

/* One score and the label that names it. */
interface ScoreRow {
  label: string
  value: number
}

/* The scores a memory carries, in a block of their own: the label, the
   number, and the word that bands it. Numbers rather than meters -- a meter
   says "more", a number says "how much", and only the second can be quoted
   back or read against the row above it. */
function ScoreStrip({ rows }: { rows: ScoreRow[] }): JSX.Element | null {
  if (!rows.length) return null
  return (
    <div
      className="memstrip"
      style={{ gridTemplateColumns: `repeat(${rows.length}, minmax(0, 1fr))` }}
    >
      {rows.map((r) => {
        const band = bandOf(r.value)
        return (
          <div className="memscore" key={r.label}>
            <div className="memcap">{r.label}</div>
            <div className="memnum">{scorePct(r.value)}</div>
            <div className="memband" data-band={band.key}>{t(band.word)}</div>
          </div>
        )
      })}
    </div>
  )
}

/* The picked memory, in the right column beside the list rather than in a
   drawer over it: the list is what a reader comparing two memories needs to
   keep in view. */
function MemDetail({ it }: { it: MemItem }): JSX.Element {
  const kindDef = MEM_KINDS.find((k) => k.kind === it.kind) ?? MEM_KINDS[0]!
  const name = it.subject || t(kindDef.tab)
  const metaRows: Array<[string, string]> = []
  if (it.session_id) metaRows.push([t('gui.mem.meta_session'), it.session_id])
  /* The head says what the memory is; the strip under it says how good it is.
     Every score the memory carries is in that one place, so a reader compares
     the two numbers of a skill the way they compare the two words of a
     heading. */
  const scores: ScoreRow[] = []
  if (it.confidence != null) scores.push({ label: t('gui.mem.meta_confidence'), value: it.confidence })
  if (it.maturity_score != null) scores.push({ label: t('gui.mem.meta_maturity'), value: it.maturity_score })
  if (it.quality_score != null) scores.push({ label: t('gui.mem.meta_quality'), value: it.quality_score })
  return (
    <>
      <TwoPaneHead
        name={name}
        meta={
          <>
            <span>{[t(kindDef.tab), memWhen(it.timestamp)].filter(Boolean).join(' · ')}</span>
            {metaRows.map(([k, v]) => (
              <span className="pmcnt" key={k}>{`${k} · ${v}`}</span>
            ))}
          </>
        }
      />
      <ScoreStrip rows={scores} />
      {it.kind === 'agent_case' ? (
        <>
          {it.body ? <Section label={t('gui.mem.sec_approach')} text={it.body} /> : null}
          {it.key_insight ? <Section label={t('gui.mem.sec_insight')} text={it.key_insight} /> : null}
        </>
      ) : (
        <Section label={t('gui.mem.sec_detail')} text={it.body || it.summary || ''} />
      )}
    </>
  )
}
