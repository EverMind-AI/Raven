import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useSyncExternalStore } from 'react'
import { createPortal } from 'react-dom'

import { AgentMark, MIRASIM_GROUP } from '../../components/AgentMark'
import { HubHead } from '../../components/HubHead'
import { KeyInput } from '../../components/KeyInput'
import { ModelPicker } from '../../components/ModelPicker'
import { ProviderIcon } from '../../components/ProviderMark'
import { t } from '../../i18n/t'
import { ago } from '../../lib/ago'
import * as lang from '../../state/lang'
import { defaultProviders as hostProviders, loadDefaultProviders } from '../model/source'
import { offered, withCurrent } from '../model/types'
import { byOf, familyOf, installOf, isOwnRow, signInNoteOf } from './catalogue'
import { GatewayField } from './GatewayField'
import { badOf, healthOf, kindOf, ledClass, pendingLabel, refusedWrite, shownOf } from './health'
import { installationView } from './installation'
import { MachineConnectSheet, MachineSheet, MachinesGrid, RegisterSheet, WhereField } from './MachineCards'
import * as machines from './machines'
import { CardGrid, InstallControl, InstallStatus, Spin, Tile, WaitGrid, connect, oneLine, ordered, refusedLabel, whyOf } from './Rows'
import { gridEntries, hasEntry, sectionOf, stageOf } from './source'
import * as store from './store'

import type { PickerProvider } from '../../components/ModelPicker'
import type { Shown, Tone } from './health'
import type { GridEntry, Section } from './source'
import type { ExtAgentsState } from './store'
import type { ExtAgentRow, Remedy } from './types'
import type { JSX, RefObject } from 'react'
import './styles.css'

/* The agents this machine can hand work to, drawn to the Agent Hub prototype.
 *
 * One grid of cards, filtered by tabs that answer the reader's three questions
 * -- which agents work for me now, which could I connect, which are not on
 * this machine -- and a card answers three more: who it is (mark, name, a line
 * about what it is good at), how it is doing (a dot that is only there when
 * there is something to say), and the one thing to do about it now. Everything
 * else is in the sheet the card opens: what the agent is good at, as the
 * reader words it; a key, where
 * one is needed; how to install one that is absent; and, in a strip at its
 * top, the state with the presses that change it.
 *
 * Connecting is the server's readiness ping -- one real prompt through the
 * agent, up to a minute -- so the row and the sheet both say "testing" for its
 * length and offer nothing else meanwhile; a refusal stays on the row as red text with a
 * Retry, rather than as a toast that is gone before the reader looks up.
 */

function OutIcon(): JSX.Element {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
      <path d="M14 5h5v5" />
      <path d="M19 5l-7.5 7.5" />
      <path d="M17 14v4a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V8a1 1 0 0 1 1-1h4" />
    </svg>
  )
}

/* Whether `subagents.test` can answer for this row at all. A built-in agent is
   this process, and `run_test` refuses one outright. Everything else has a
   command or an endpoint to dispatch once: a discovered folder is found by
   `source: "vendored"`, a shipped product this install registered as a config
   row by `source: "config"` like any other. */
const canTest = (row: ExtAgentRow): boolean => !row.builtin

/* What the agent is good at, in the reader's words. Committed when the field
   is left: Enter is a newline in a textarea, and a click away from a field one
   has just typed into means the typing. Left blank it goes back to what was
   there -- this is the text the dispatching model reads, and it cannot be
   nothing. The built-in loop's line is not the reader's to word, so it is
   drawn as text rather than as a field that will not take typing. */
function GoodAt({ row, saved, readOnly }: { row: ExtAgentRow; saved: string; readOnly: boolean }): JSX.Element {
  const [draft, setDraft] = useState(saved)
  const box = useRef<HTMLTextAreaElement>(null)
  /* One hint per sheet, named after the row: a generated id would churn the
     sheet's rendered-shape golden every time the tree around it moved. */
  const hint = `extAgents-hint-${row.name.replace(/[^\w-]/g, '-')}`
  useEffect(() => setDraft(saved), [saved])
  /* As tall as its text, up to the stylesheet's ceiling: a one-line
     description in a fixed five-line box read as a form left empty. */
  const fit = useCallback((): void => {
    const el = box.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${el.scrollHeight + el.offsetHeight - el.clientHeight}px`
  }, [])
  useLayoutEffect(fit, [draft, fit])
  /* That height is a px reading of one width. When the panel narrows the text
     wraps, so a width change refits; the height this writes is no reason to. */
  useEffect(() => {
    const el = box.current
    if (!el || typeof ResizeObserver !== 'function') return
    let width = el.clientWidth
    const observer = new ResizeObserver(() => {
      if (el.clientWidth === width) return
      width = el.clientWidth
      fit()
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [fit])
  const commit = (): void => {
    const next = draft.trim()
    if (!next) {
      setDraft(saved)
      return
    }
    if (next !== saved) store.describe(row, next)
  }
  if (readOnly) {
    return (
      <div className="extAgents-fld">
        <span className="extAgents-k">{t('gui.agent.good_at')}</span>
        <p className="extAgents-ro">{saved}</p>
      </div>
    )
  }
  return (
    <label className="extAgents-fld">
      <span className="extAgents-k">{t('gui.agent.good_at')}</span>
      <textarea
        aria-describedby={hint}
        aria-label={t('gui.agent.good_at')}
        onBlur={commit}
        onChange={(e) => setDraft(e.target.value)}
        ref={box}
        rows={1}
        value={draft}
      />
      <span className="extAgents-hint" id={hint}>{t('gui.agent.good_at_hint', { agent: row.name })}</span>
    </label>
  )
}

/* A command the reader runs in a terminal, with a copy button. Copy confirms
   itself on the button rather than in a toast, since the reader is looking at
   the button. Shared by the install block and a refusal's fix, which is the
   same act: a command to run somewhere this page cannot reach. */
function CmdCopy({ cmd }: { cmd: string }): JSX.Element {
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    if (!copied) return
    const timer = setTimeout(() => setCopied(false), 1400)
    return () => clearTimeout(timer)
  }, [copied])
  return (
    <div className="extAgents-cmd">
      <code>{cmd}</code>
      <button
        type="button"
        onClick={() => {
          void navigator.clipboard?.writeText(cmd)
          setCopied(true)
        }}
      >
        {t(copied ? 'gui.agent.copied' : 'gui.agent.copy')}
      </button>
    </div>
  )
}

/* The install block for an absent agent: the vendor's command with a copy
   button, and the vendor's site. */
function InstallBlock({ row }: { row: ExtAgentRow }): JSX.Element | null {
  const { site, cmd, node, note } = installOf(row)
  if (!site && !cmd) return null
  return (
    <div className="extAgents-inst">
      {node ? (
        <div className="extAgents-about">
          {t('gui.agent.needs_node', { agent: row.name, button: t('gui.agent.recheck') })}
        </div>
      ) : null}
      <span className="extAgents-k">{t('gui.plug.install')}</span>
      {note ? <div className="extAgents-about">{t(note)}</div> : null}
      {cmd ? <CmdCopy cmd={cmd} /> : null}
      {site ? (
        <a className="extAgents-site" href={`https://${site}`} rel="noreferrer" target="_blank">
          {site}
          <OutIcon />
        </a>
      ) : null}
    </div>
  )
}

/* The pill's menu, by the row's editing rule. The built-in row picks from
   raven's own connected providers, each with what it offers; an acp row picks
   from the choices its handshake advertised, bucketed the way the agent
   bucketed them. Empty is "no menu", whatever the rule. */
const ravenProviderId = (provider: string): string => JSON.stringify(['raven', provider])
const ravenProviderName = (provider: string): string => hostProviders().find(p => p.id === provider)?.name || provider
const agentProviderId = (row: ExtAgentRow, group: string): string =>
  row.raven_model_choices?.length ? JSON.stringify(['agent', group]) : group

function pickerProvidersFor(row: ExtAgentRow): PickerProvider[] {
  if (row.model_source === 'raven') {
    /* The text models this host offers, by the same rule the composer's column
       reads: a provider with nothing added yet offers the registry's shortlist
       here too. Reading the added list alone drew a connected vendor with zero
       models beside a composer listing four. No pin -- the tick is the row's. */
    /* Plus whatever this row already holds, where its own provider's column
       does not carry it: a model added by hand, or one the provider has since
       stopped listing, would otherwise open a picker with nothing marked. */
    const held = shownModel(row)
    return hostProviders()
      .filter((p) => p.on)
      .map((p) => ({
        id: p.id,
        name: p.name,
        models: withCurrent(p, offered(p, 'text'), held && held.provider === p.id ? held.id : null),
        labels: p.labels,
      }))
  }
  if (row.model_source !== 'agent') return []
  const groups = new Map<string, PickerProvider>()
  for (const c of row.model_choices || []) {
    const id = agentProviderId(row, c.group || row.name)
    const group: PickerProvider = groups.get(id) ?? { id, icon: c.group || row.name, name: c.group || row.name, section: t('gui.agent.model_group_agent'), detail: c.group && c.group !== row.name ? c.group : undefined, mark: <AgentMark preset={row.preset} agent={row.name} />, models: [], labels: {} }
    group.models.push(c.value)
    if (c.name) group.labels![c.value] = { label: c.name }
    groups.set(id, group)
  }
  for (const c of row.raven_model_choices || []) {
    const id = ravenProviderId(c.provider)
    const group: PickerProvider = groups.get(id) ?? { id, icon: c.provider, name: `Raven · ${ravenProviderName(c.provider)}`, section: t(row.gateway_choices ? 'gui.agent.model_direct' : 'gui.agent.model_group_raven'), detail: ravenProviderName(c.provider), models: [], labels: {} }
    group.models.push(c.model)
    if (c.name) group.labels![c.model] = { label: c.name }
    groups.set(id, group)
  }
  return [...groups.values()]
}

/* The set model as the pill shows it: an acp choice by the name the agent gave
   it and its group; a host id split off the provider it is stored under, the
   way the host stores it. `provider` is what the picker's tick matches. */
function shownModel(row: ExtAgentRow): { id: string; by: string; provider: string } | null {
  if (row.raven_model) {
    const selected = row.raven_model
    const choice = row.raven_model_choices?.find(c => c.provider === selected.provider && c.model === selected.model)
    return { id: choice?.name || selected.model, by: `Raven · ${ravenProviderName(selected.provider)}`, provider: ravenProviderId(selected.provider) }
  }
  if (!row.model) return null
  if (row.model_source === 'agent') {
    const hit = (row.model_choices || []).find((c) => c.value === row.model)
    if (hit) return { id: hit.name || row.model, by: hit.group || '', provider: agentProviderId(row, hit.group || row.name) }
    /* Not one of its choices. One of Raven's own can be carrying a host id it
       took while its menu was still empty -- it is measured behind the page,
       and the id stays what the row dispatches with -- so that one is drawn
       the way the host draws it rather than as an unattributed string. A third
       party's ids are its own, whatever they look like. */
    if (!isOwnRow(row) || !row.model.includes('/')) return { id: row.model, by: '', provider: row.name }
  }
  const cut = row.model.indexOf('/')
  const head = cut > 0 ? row.model.slice(0, cut) : ''
  /* The stored head is the provider's public spelling (`openai-codex`); the
     host list keys it by config slug (`openai_codex`). The two differ by the
     separator alone, so the lookup compares them in one spelling and the
     picker gets the slug back, which is what its tick matches. */
  const known = hostProviders().find((p) => slugOf(p.id) === slugOf(head))
  return { id: cut > 0 ? row.model.slice(cut + 1) : row.model, by: known ? known.name : head, provider: known ? known.id : head }
}

const slugOf = (name: string): string => name.toLowerCase().replace(/-/g, '_')

/* The row as the pill should draw it while a model write is in flight: what the
   write is asking for, rather than what the row still holds. The server proves a
   new model by running it now, so that write can take a minute, and a row
   reading "Testing" beside the model it is leaving reads as though the old one
   is the one under test.

   The effort select beside it reads the row the same way, for the reason its
   own write can outlast the click: disabled on the value the reader just
   picked, it would look like a refused pick for the whole round trip.

   No rollback is needed and none is written: the pending entry goes when the
   write does, so a refusal puts the row's own value back on screen by itself.
   Handing the patched row to `shownModel` rather than reimplementing it keeps
   the choice lookup and the provider split in one place. */
function asAsked(row: ExtAgentRow, s: ExtAgentsState): ExtAgentRow {
  const write = s.joining[row.name]
  if (!write) return row
  if (write.op === 'effort') {
    if (write.args.clear_effort) return { ...row, effort: null }
    return write.args.effort ? { ...row, effort: write.args.effort } : row
  }
  if (write.op !== 'model') return row
  if (write.args.clear_model) return { ...row, model: null, raven_model: null }
  if (write.args.raven_model) return { ...row, model: null, raven_model: write.args.raven_model, raven_model_transport: write.args.raven_model_transport }
  return write.args.model ? { ...row, model: write.args.model, raven_model: null } : row
}

/* The manual re-read beside the model pill: two arcs, the way a refresh reads
   in a toolbar. Drawn here because it is this one control's glyph. */
function RefreshGlyph(): JSX.Element {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24">
      <path d="M20 11a8 8 0 1 0-2.3 5.7" />
      <path d="M20 4v7h-7" />
    </svg>
  )
}

/* The pill's chevron. Drawn rather than typed: the down-caret character sits
   on the text's baseline, so it drew below the middle of every pill. */
function ChevronGlyph(): JSX.Element {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24">
      <path d="M6 9.5l6 6 6-6" />
    </svg>
  )
}

/* The effort ladder as one segmented control, or null where it would not read
   as one: more offered rungs than fit a line beside the label, a rung long
   enough to be cut, a rung the agent itself calls "default" (it would stand
   beside the segment that clears to the agent's own default under the same
   word), or a stored rung the menu no longer offers, which only the select can
   still draw. The cap counts the agent's own rungs; the synthetic Default
   segment is added on top, so a line holds up to five buttons. The select
   carries every case that does not fit. */
const RUNGS_MAX_CHOICES = 4
const RUNG_CHARS = 12

function rungsOf(row: ExtAgentRow): Array<{ value: string; label: string; title: string }> | null {
  const choices = (row.effort_choices || []).map((c) => ({ value: c.value, label: c.name || c.value, title: c.name || c.value }))
  const own = t('gui.agent.effort_default_short')
  if (choices.length > RUNGS_MAX_CHOICES) return null
  if (row.effort && !choices.some((c) => c.value === row.effort)) return null
  const clash = (word: string): boolean => {
    const w = word.trim().toLowerCase()
    return w === 'default' || w === own.toLowerCase()
  }
  if (choices.some((c) => c.label.length > RUNG_CHARS || clash(c.label) || clash(c.value))) return null
  return [{ value: '', label: own, title: t('gui.agent.effort_default') }, ...choices]
}

/* The model a row answers with, and the picker that changes it. Unset reads by
   ownership: one of Raven's own follows the main Raven, a third party runs on
   its own default. A row with no menu wears the pill disabled: an openai or
   cli row (`fixed`) says "managed by itself" -- its configured model is not a
   pick and is not shown as one -- and an acp row whose handshake offered none
   says the same, unless it is Raven's own, which really does follow; a model
   such a row still carries is shown with its clear control, since the clear is
   the one write left. A server that predates the model field draws no pill:
   it has no model write.

   A row that is not on the roster has no entry to update -- the server answers
   such a name with "no configured sub-agent named ..." -- so its pick waits for
   the add that writes the row, the way the family drawer's pick waits. */
function ModelPill({
  row,
  busy,
  held,
  s,
  testing,
}: {
  row: ExtAgentRow
  busy: boolean
  held?: string
  s: ExtAgentsState
  testing: boolean
}): JSX.Element | null {
  /* The picker hangs off the whole row and is drawn beside it, as PickRow's
     does and for its reasons: from the pill, which now starts past the row's
     label, `anchorRow` gave it the width left of the pill and model names
     wrapped; inside the row it would stretch the row it measures. */
  const rowEl = useRef<HTMLDivElement>(null)
  const controlEl = useRef<HTMLButtonElement>(null)
  const [open, setOpen] = useState(false)
  const refreshFailed = s.menusFailed[row.name] || ''
  const refreshing = s.menusBusy.includes(row.name)
  if (!row.model_source) return null
  const own = isOwnRow(row)
  const grouped = row.model_source === 'agent' && !own && !familyOf(row)
  const pending = !hasEntry(row)
  const remote = row.machine || (pending && s.wheres[row.name]?.machine)
  const provs = pickerProvidersFor(remote ? { ...row, raven_model_choices: [] } : row)
  const fixed = row.model_source === 'fixed'
  /* The built-in row's list may simply not have landed yet; its click loads it. */
  const menuless = fixed || (row.model_source === 'agent' && !provs.length)
  /* A preset not yet added has no entry of its own to write to, so its pick
     waits for the add; a folder found on disk and Raven's own loop both have
     somewhere to land. */
  const draftRaven = pending ? s.pickedRaven[row.name] : undefined
  const selectedRow = draftRaven ? { ...row, raven_model: draftRaven } : pending && held ? { ...row, model: held, raven_model: null } : row
  const usingGateway = !!draftRaven?.gateway_binding_id || row.raven_model_transport === 'gateway'
  const shown = fixed ? null : shownModel(selectedRow)
  const noMenu = menuless && !(grouped && shown)
  const value = pending ? (held ?? '') : (row.model ?? '')
  const restore = (): void => {
    setOpen(false)
    if (pending) store.clearPicked(row.name)
    else void store.clearModel(row)
  }
  /* `fixed` outranks ownership: one of raven's own whose folder carries its own
     chat credential runs on that key and the model beside it, so "follows the
     main Raven" was the one thing it does not do. */
  const unset = own && !fixed ? 'gui.agent.model_follow' : menuless ? 'gui.agent.model_managed' : 'gui.agent.model_own_default'
  const efforts = row.effort_choices ?? []
  const rungs = rungsOf(row)
  const cls = [
    'extAgents-pill',
    noMenu ? 'extAgents-pill-fixed' : busy ? 'extAgents-pill-busy' : '',
    shown ? '' : 'extAgents-pill-dim',
    shown && !grouped ? 'extAgents-pill-clearable' : '',
  ]
    .filter(Boolean)
    .join(' ')
  const openPicker = async (): Promise<void> => {
    /* The host list is loaded at boot for the composer's chip; a sheet opened
       before that landed asks once itself rather than offering nothing. */
    if (row.model_source === 'raven' && !hostProviders().length) await loadDefaultProviders()
    setOpen(true)
    /* An acp agent's menu is measured when its handshake last ran, and its own
       catalog can move without its launch config moving -- Mira adding the
       reader's provider profiles is the one that was reported. Opening the menu
       is the reader looking at it, so read it again; the cached list stays on
       screen and fills in when the answer lands. */
    if (row.model_source === 'agent' && !(pending && (draftRaven || remote)) && row.raven_model_transport !== 'gateway') void store.refreshMenus(row)
  }
  return (
    <>
      <div className={'extAgents-fld' + (grouped ? ' extAgents-model' : '')} ref={rowEl}>
        <span className="extAgents-k">{t('gui.agent.model_label')}</span>
      <span className={cls}>
        <button
          aria-expanded={open}
          aria-label={t('gui.agent.model_change')}
          className="extAgents-pm"
          ref={controlEl}
          disabled={noMenu || busy}
          onClick={() => void openPicker()}
          type="button"
        >
          {grouped && <span className="extAgents-modelmark" aria-hidden="true">{selectedRow.raven_model ? <ProviderIcon id={selectedRow.raven_model.provider} name={ravenProviderName(selectedRow.raven_model.provider)} /> : <AgentMark preset={row.preset} agent={row.name} />}</span>}
          {shown ? (
            <>
              <span className="extAgents-mid">{shown.id}</span>
              {shown.by || grouped ? <span className={'extAgents-mpv' + (grouped ? ' extAgents-modelsource' : '')} title={shown.by}>{grouped ? (selectedRow.raven_model ? 'Raven' : t('gui.agent.model_source_agent')) : shown.by}</span> : null}
            </>
          ) : (
            <span className="extAgents-mid">{t(unset)}</span>
          )}
          {noMenu ? null : (
            <span className="extAgents-mch">
              {!grouped && <ChevronGlyph />}
            </span>
          )}
        </button>
        {shown && !grouped ? (
          <button
            aria-label={t('gui.agent.model_clear')}
            className="extAgents-mx"
            disabled={busy}
            onClick={() => {
              if (pending) store.clearPicked(row.name)
              else void store.clearModel(row)
            }}
            type="button"
          >
            {'×'}
          </button>
        ) : null}
      </span>
      {row.model_source === 'agent' && (!grouped || noMenu) ? (
        <button
          aria-label={t('gui.agent.model_refresh')}
          className="extAgents-mrf"
          disabled={refreshing || !!s.joining[row.name] || testing}
          onClick={() => void store.refreshMenus(row, { force: true })}
          title={t('gui.agent.model_refresh')}
          type="button"
        >
          {refreshing ? <Spin /> : <RefreshGlyph />}
        </button>
      ) : null}
      {selectedRow.raven_model && !remote && !usingGateway ? (
        <div className="extAgents-mhelp">{t('gui.agent.model_direct')}</div>
      ) : null}
      {!remote && row.raven_model_transport !== 'gateway' && row.raven_model_unavailable ? <div className={selectedRow.raven_model ? 'extAgents-mnote' : 'extAgents-mhelp'} role={selectedRow.raven_model ? 'status' : undefined}>{row.raven_model_unavailable}</div> : null}
      {refreshFailed && refreshFailed !== row.raven_model_unavailable ? <div className="extAgents-mnote" role="status">{t('gui.agent.model_refresh_failed', { detail: refreshFailed })}</div> : null}
      {selectedRow.raven_model && !grouped ? <div className="extAgents-mhelp">
        {!row.raven_model_unavailable && <span>{t('gui.agent.model_raven_profile')} </span>}
        <button className="extAgents-mrestore" disabled={busy || testing} onClick={restore} type="button">{t('gui.agent.model_restore_native')}</button>
      </div> : null}
      </div>
      {open ? (
        <ModelPicker
          anchor={grouped ? controlEl.current : rowEl.current}
          fitContent={row.model_source === 'agent' && !own}
          grouped={grouped}
          footer={grouped ? <>
            <button className="extAgents-modelrestore" disabled={busy || testing || !shown} onClick={restore} type="button">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 4v6h6M4 10a8 8 0 1 1 1 8" /></svg>
              <span>{t('gui.agent.model_restore_native')}</span>
            </button>
            <button aria-label={t('gui.agent.model_refresh')} className="extAgents-mrf" disabled={refreshing || !!s.joining[row.name] || testing} onClick={() => void store.refreshMenus(row, { force: true })} title={t('gui.agent.model_refresh')} type="button">
              {refreshing ? <Spin /> : <RefreshGlyph />}
            </button>
          </> : undefined}
          current={shown && !usingGateway ? { model: row.model_source === 'agent' ? (selectedRow.raven_model?.model || value) : shown.id, provider: shown.provider } : null}
          emptyNote={t(row.model_source === 'raven' ? 'gui.agent.model_no_provider' : 'gui.agent.model_managed')}
          onClose={() => setOpen(false)}
          onPick={(model, provider) => {
            setOpen(false)
            const raven = row.raven_model_choices?.find(c => c.model === model && ravenProviderId(c.provider) === provider)
            if (raven) {
              if (pending) store.pickRavenModel(row, raven)
              else void store.setRavenModel(row, raven)
            } else if (pending) store.pickModel(row, model)
            else void store.setModel(row, model, row.model_source === 'raven' ? provider : undefined)
          }}
          providers={provs}
          allowTyped={false}
          title={t('gui.agent.model_label')}
        />
      ) : null}
      {/* A preset has no row to write an effort to until Connect adds it. The
          model can ride that add (the family drawer's pick); effort cannot, so
          the field appears on the card the add writes, not on the preset. */}
      {efforts.length && !pending && rungs && !grouped ? (
        <div className="extAgents-fld extAgents-effortfield">
          <span className="extAgents-k">{t('gui.agent.effort_label')}</span>
          <div aria-label={t('gui.agent.effort_label')} className="extAgents-seg extAgents-rungs" role="group">
            {rungs.map((r) => (
              <button
                aria-pressed={(row.effort || '') === r.value}
                disabled={busy}
                key={r.value || '-'}
                onClick={() => {
                  if ((row.effort || '') === r.value) return
                  if (r.value) void store.setEffort(row, r.value)
                  else void store.clearEffort(row)
                }}
                title={r.title}
                type="button"
              >
                {r.label}
              </button>
            ))}
          </div>
        </div>
      ) : !pending && (efforts.length || (row.raven_model && row.effort)) ? (
        <label className="extAgents-fld extAgents-effortfield">
          <span className="extAgents-k">{t('gui.agent.effort_label')}</span>
          <span className="selw extAgents-select">
            <select
              aria-label={t('gui.agent.effort_label')}
              className="extAgents-in extAgents-effort"
              disabled={busy}
              onChange={(e) => {
                const choice = e.currentTarget.value
                if (choice) void store.setEffort(row, choice)
                else void store.clearEffort(row)
              }}
              value={row.effort || ''}
            >
              <option value="">{t(grouped ? 'gui.agent.effort_default_short' : 'gui.agent.effort_default')}</option>
              {efforts.map((c) => (
                <option key={c.value} value={c.value}>
                  {grouped && (c.name || c.value).toLowerCase() === t('gui.agent.effort_default_short').toLowerCase()
                    ? `${c.name || c.value} · ${t('gui.agent.model_source_agent')}` : c.name || c.value}
                </option>
              ))}
              {/* The rung the row still sends, when the menu no longer offers it --
                  an agent whose menus moved under a stored pick. Without it the
                  controlled select has no matching option and draws blank, which
                  reads as "the agent's own" for a row that is not on it. */}
              {row.effort && !efforts.some((c) => c.value === row.effort) ? (
                <option value={row.effort}>{row.effort}</option>
              ) : null}
            </select>
          </span>
        </label>
      ) : null}
    </>
  )
}

/* The sentence for each kind of fix. `command` says whether a command follows
   it: a kind that may come without one has a bare spelling that ends the
   sentence instead of leading into a command that is not there. `then` says the
   command is only the way in and a step follows it. Every key is written out,
   so the catalogue gate reads each one. */
const FIX_SAY: Record<
  Remedy['kind'],
  (vars: { agent: string; button: string }, command: boolean, then: boolean, remedy: Remedy) => string
> = {
  sign_in: (v, command) => (command ? t('gui.agent.fix_sign_in', v) : t('gui.agent.fix_sign_in_bare', v)),
  setup: (v, command, then) =>
    !command ? t('gui.agent.fix_sign_in_bare', v) : then ? t('gui.agent.fix_setup_then', v) : t('gui.agent.fix_setup', v),
  api_key: (v) => t('gui.agent.fix_api_key', v),
  download: (v, command) => (command ? t('gui.agent.fix_download', v) : t('gui.agent.fix_download_bare', v)),
  model: (v, command) => (command ? t('gui.agent.fix_model', v) : t('gui.agent.fix_model_bare', v)),
  billing: (v, command) => (command ? t('gui.agent.fix_billing', v) : t('gui.agent.fix_billing_bare', v)),
  quota: (v, command) => (command ? t('gui.agent.fix_quota', v) : t('gui.agent.fix_quota_bare', v)),
  network: (v, command) => (command ? t('gui.agent.fix_network', v) : t('gui.agent.fix_network_bare', v)),
  silent: (v, command) => (command ? t('gui.agent.fix_silent', v) : t('gui.agent.fix_silent_bare', v)),
  upgrade: (v, command) => (command ? t('gui.agent.fix_upgrade', v) : t('gui.agent.fix_upgrade_bare', v)),
  exited: (v) => t('gui.agent.fix_exited', v),
  /* Both versions or neither: without them the sentence would name no Node.js,
     and what is left is a launch that quit. */
  runtime: (v, command, _then, r) =>
    !r.needs || !r.found
      ? t('gui.agent.fix_exited', v)
      : command
        ? t('gui.agent.fix_runtime', { ...v, needs: r.needs, found: r.found })
        : t('gui.agent.fix_runtime_bare', { ...v, needs: r.needs, found: r.found }),
  plan: (v, command) => (command ? t('gui.agent.fix_plan', v) : t('gui.agent.fix_plan_bare', v)),
  config: (v, command) => (command ? t('gui.agent.fix_config', v) : t('gui.agent.fix_config_bare', v)),
}

/* What to do about the last thing that went wrong, as the block at the top of
   the sheet's body draws it. The head only says what state the agent is in;
   this is the why and the how. */
interface NoteSpec {
  title: string
  /* How long ago, for a remembered test verdict. */
  when?: string
  lead: string
  command?: string
  /* What to type once `command` runs, when the fix is a step inside the agent:
     the note then draws two numbered steps, each with its own copy button. */
  then?: string
  /* A sentence the catalogue adds to a fix, for a credential whose setup needs
     more than the terminal command -- the desktop app's data dir. */
  note?: string
  /* The server's own sentence. Folded under the lead when the lead already
     explains it (a classified refusal); shown as it came when it is all there
     is to go on. */
  raw: string
  folded: boolean
  /* A caveat on a connected row rather than a failure: drawn in the warning
     colour, with the check's own words folded under "what the check found". */
  warn?: boolean
  /* Handing the failure to Raven: a new conversation whose composer opens with
     this prompt, naming the agent and the reason, for the reader to send. */
  ask?: { key: string; agent: string; reason: string }
}

/* The reason a prompt hands Raven: the classified title when there is one --
   it names what is missing in the reader's language -- else the first line of
   the server's own sentence, since a generic title ("connect failed") says
   nothing the prompt does not already. */
function askFor(key: string, agent: string, spec: NoteSpec, classified: boolean): NoteSpec['ask'] {
  const said = spec.raw.split('\n').find((l) => l.trim())?.trim() || ''
  const reason = classified || !said ? spec.title : said.length > 160 ? `${said.slice(0, 157)}...` : said
  return { key, agent, reason }
}

/* A refusal the server classified: what is missing, in the reader's language,
   the command that supplies it on a line of its own, and the button to press
   after -- with the agent's own words folded under, since the sentence is
   English and written for a log. Null when the server named no fix. */
function remedied(agent: string, remedy: Remedy | null, button: string, raw: string): NoteSpec | null {
  if (!remedy) return null
  const command = remedy.kind === 'api_key' ? '' : remedy.command
  const then = command ? remedy.then || '' : ''
  const lead = FIX_SAY[remedy.kind]({ agent, button }, !!command, !!then, remedy)
  return { title: badOf(kindOf(remedy), agent), lead, command, then, raw, folded: true }
}

/* The block for this row, or none. A write this page refused comes first; then
   a test the server remembers failing, which the sheet reports from the
   unauthorized state too, since Test is offered there and its failure would
   otherwise leave no trace. Without a fix the reader is told in their own
   language what failed and what to press, and the server's sentence is shown
   as it came: it is the only reason there is, and folding it away made the
   block say nothing. */
/* The press the sheet's status strip offers after a failed test, which is
   the one its note has to name: read off the same branches as the strip's
   presses in `AgentSheet`. A connected row retests; an unauthorized one tests, since that
   is how it earns its Connect back; any other row that is not connected offers
   Connect alone -- a key to fill in, or a handshake a test has since cleared --
   and connecting runs the same test. Empty where the strip offers nothing
   to press, which is Raven itself, whose rows are never tested. */
function testPress(row: ExtAgentRow, shown: Shown): string {
  if (shown === 'on') return canTest(row) ? t('gui.agent.test_again') : ''
  if (shown !== 'off') return ''
  return t(stageOf(row) === 'unauthorized' ? 'gui.agent.test_label' : 'gui.agent.connect')
}

/* `press` is the primary's current label, so a refused write's note names the
   press the reader will actually make: Retry, or Connect once a key is typed
   beside it. */
function noteOf(row: ExtAgentRow, s: ExtAgentsState, shown: Shown, press: string): NoteSpec | null {
  const agent = row.name
  const signInNote = signInNoteOf(row)
  const fixNote = (remedy: Remedy | null): string =>
    remedy && (remedy.kind === 'sign_in' || remedy.kind === 'setup') ? signInNote : ''
  const failed = s.failed[row.name]
  if (failed) {
    const write = refusedWrite(failed)
    const key = write === 'connect' ? 'gui.agent.ask_connect' : 'gui.agent.ask_fix'
    const remedy = failed.remedy || null
    const spec = remedied(agent, remedy, press, failed.detail)
    if (spec) return { ...spec, note: fixNote(remedy), ask: askFor(key, agent, spec, true) }
    const plain: NoteSpec = {
      title: write === 'save' ? t('gui.agent.bad_save') : t(write === 'disconnect' ? 'gui.agent.bad_disconnect' : 'gui.agent.bad_connect', { agent }),
      lead: write === 'save' ? t('gui.agent.said_save') : t(write === 'disconnect' ? 'gui.agent.said_disconnect' : 'gui.agent.said_connect', { button: press }),
      raw: failed.detail,
      folded: false,
    }
    return { ...plain, ask: askFor(key, agent, plain, false) }
  }
  const button = testPress(row, shown)
  if (row.last_test_ok === false) {
    if (!button) return null
    const when = ago(row.last_test_at_ms)
    const remedy = row.last_test_remedy || null
    const spec = remedied(agent, remedy, button, row.last_test_detail || '')
    if (spec) return { ...spec, when, note: fixNote(remedy), ask: askFor('gui.agent.ask_test', agent, spec, true) }
    const plain: NoteSpec = { title: t('gui.agent.st_test_bad'), when, lead: t('gui.agent.said_test', { button }), raw: row.last_test_detail || '', folded: false }
    return { ...plain, ask: askFor('gui.agent.ask_test', agent, plain, false) }
  }
  /* Connected, but the last check found something: the same block as a
     failure, in the warning colour. A check that says it needs a sign-in
     reads as one; anything else names the check and folds its words. */
  if (shown !== 'on' || row.builtin || row.probe_status !== 'attention') return null
  const signIn = !!row.needs_auth
  /* The strip's own label: with no failed test behind it the press is Test,
     not Test again (testPress names the press after a failure). */
  const testLabel = canTest(row) ? t('gui.agent.test_label') : ''
  const warn: NoteSpec = {
    title: signIn ? t('gui.agent.bad_sign_in', { agent }) : t('gui.agent.warn_title', { agent }),
    lead: testLabel
      ? t(signIn ? 'gui.agent.fix_sign_in_bare' : 'gui.agent.warn_lead', { agent, button: testLabel })
      : t('gui.agent.warn_lead_bare'),
    note: signIn ? signInNote : '',
    raw: row.probe_detail || '',
    folded: true,
    warn: true,
  }
  return { ...warn, ask: askFor('gui.agent.ask_check', agent, warn, signIn) }
}

/* `actions` are the presses that answer the note -- Test again, Retry -- drawn
   at its foot, since in the sheet the note is the status strip itself. */
function Note({
  title,
  when,
  lead,
  command,
  then,
  note,
  raw,
  folded,
  warn,
  ask,
  actions,
  rootRef,
  onPress,
}: NoteSpec & { actions?: JSX.Element | null; rootRef?: RefObject<HTMLDivElement | null>; onPress?: () => void }): JSX.Element {
  return (
    <div ref={rootRef} className={warn ? 'extAgents-note extAgents-note-warn' : 'extAgents-note'} role="status">
      <div className="extAgents-note-h">
        <div className="extAgents-note-t">
          {title}
          {when ? <span className="extAgents-note-when">{when}</span> : null}
        </div>
        {ask ? (
          <button className="extAgents-note-ask" onClick={() => store.handToRaven(ask.key, ask.agent, { reason: ask.reason })}>
            {t('gui.agent.ask_raven')}
          </button>
        ) : null}
      </div>
      <div className="extAgents-note-p">{lead}</div>
      {command && then ? (
        <ol className="extAgents-steps">
          <li>
            {t('gui.agent.fix_step_run')}
            <CmdCopy cmd={command} />
          </li>
          <li>
            {t('gui.agent.fix_step_type')}
            <CmdCopy cmd={then} />
          </li>
        </ol>
      ) : command ? (
        <CmdCopy cmd={command} />
      ) : null}
      {note ? <div className="extAgents-about">{note}</div> : null}
      {!raw ? null : folded ? (
        <details className="extAgents-note-raw">
          <summary>{t(warn ? 'gui.agent.probe_raw' : 'gui.agent.fix_raw')}</summary>
          <pre>{raw}</pre>
        </details>
      ) : (
        <pre className="extAgents-note-said">{raw}</pre>
      )}
      {actions ? <div className="extAgents-act" onClickCapture={onPress}>{actions}</div> : null}
    </div>
  )
}

/* The strip at the top of the sheet: the agent's state and last test,
   beside the presses that change the state --
   Test where it is connected, Connect where it is not. Test sits with the
   state because a test is how that state is measured. Where there is
   something to explain -- a refusal with its fix, a failed test, a caveat --
   the note takes the strip's place and carries the same presses at its foot,
   so the why and the press that answers it are one block.

   The words come from `healthOf`, as the card's dot does, except while a write
   is in flight: the press then wears the write's own word ("Testing"), so the
   strip keeps the state the row is in rather than saying it twice. */
function StatusStrip({
  row,
  shown,
  s,
  note,
  actions,
  press,
}: {
  row: ExtAgentRow
  shown: Shown
  s: ExtAgentsState
  note: NoteSpec | null
  actions: JSX.Element | null
  press: RefObject<string | null>
}): JSX.Element {
  const noteRef = useRef<HTMLDivElement>(null)
  const stripRef = useRef<HTMLDivElement>(null)
  /* A test runs through `run`, not the per-row `joining` map, so both marks of
     a write in flight count. A re-check starts none: it is a read. */
  const busy = s.joining[row.name] !== undefined || s.testing.includes(row.name)
  const mark = (): void => {
    press.current = row.name
  }
  useEffect(() => {
    /* A press in the strip is answered by a remount -- the sheet is keyed by
       epoch -- so the button the keyboard was on is gone. Hand focus to the
       note's own press, or back to the strip's press when the write landed
       without a note (a test that passed, a connect that succeeded), unless
       the reader has since put it somewhere else, and never on an opening
       sheet, which had neither before it had a reader. The note can arrive a
       render before the write lets go of the row, while that press is still
       held disabled; the intent waits for the write to end. One that lands
       with no note and no enabled press leaves no intent behind. */
    if (press.current !== row.name) return
    if (busy) return
    press.current = null
    const active = document.activeElement
    if (active !== null && active !== document.body && document.documentElement.contains(active)) return
    if (note !== null) {
      const main = noteRef.current?.querySelector<HTMLButtonElement>('.extAgents-act button')
      if (main && !main.disabled) main.focus()
      return
    }
    const next =
      stripRef.current?.querySelector<HTMLButtonElement>('.extAgents-act button:not(:disabled)') ?? stripRef.current
    next?.focus()
  }, [busy, note, press, row.name, s])
  if (note) return <Note {...note} actions={actions} onPress={mark} rootRef={noteRef} />
  const say = sayOf(row, shown, s)
  /* `ledClass` draws no dot for `none`; the strip still wants one, in grey. */
  const led = say.tone === 'none' ? 'extAgents-led extAgents-led-none' : ledClass(say.tone)
  return (
    <div className={`extAgents-stat extAgents-stat-${say.tone}`} ref={stripRef} tabIndex={-1}>
      <div className="extAgents-say">
        {say.spin ? <Spin /> : <span aria-hidden="true" className={led} />}
        <span className="extAgents-say-t">
          <b>{say.word}</b>
          {say.when ? <span className="extAgents-say-when">{say.when}</span> : null}
        </span>
      </div>
      {actions ? <div className="extAgents-act" onClickCapture={mark}>{actions}</div> : null}
    </div>
  )
}

function sayOf(row: ExtAgentRow, shown: Shown, s: ExtAgentsState): { tone: Tone; word: string; when: string; spin: boolean } {
  const testing = s.testing.includes(row.name) || row.test_running
  if (testing) return { tone: 'busy', word: t('gui.agent.testing_head'), when: '', spin: true }
  const on = sectionOf(row) === 'on'
  if (shown === 'pending') return { tone: 'busy', word: t(on ? 'gui.agent.g_on' : 'gui.agent.st_off'), when: '', spin: false }
  const health = healthOf(row, s)
  /* A failure or a caveat with no note to carry it -- Raven's own loop, which
     is never tested -- still says what it is. */
  if (health.tone === 'bad' || health.tone === 'warn') return { tone: health.tone, word: health.label, when: '', spin: false }
  if (shown === 'missing') return { tone: 'none', word: t('gui.agent.not_installed'), when: '', spin: false }
  if (on) {
    const when =
      row.last_test_ok && row.last_test_at_ms
        ? t('gui.agent.st_tested_ago', { ago: ago(row.last_test_at_ms) })
        : canTest(row) && row.last_test_ok == null
          ? t('gui.agent.test_never')
          : ''
    return { tone: 'good', word: t('gui.agent.g_on'), when, spin: false }
  }
  if (stageOf(row) === 'unauthorized') return { tone: 'warn', word: t('gui.agent.unauthorized'), when: '', spin: false }
  return { tone: 'none', word: t('gui.agent.st_off'), when: '', spin: false }
}

/* The sheet, drawn as a settings list: who the agent is, a strip with its
   state and the presses that change it, then the fields the reader owns in
   framed groups -- what it is good at, and how it runs -- and at the foot,
   on a row of its own, the one press that takes it off the roster. Every
   change lands as it is made, so there is no Save. The shared drawer's own
   close control floats at the top right; the head leaves it room. */
function AgentSheet({ row, s, press }: { row: ExtAgentRow; s: ExtAgentsState; press: RefObject<string | null> }): JSX.Element {
  const menuRow = row
  if (!row.configured && s.pickedRaven[row.name]) row = { ...row, raven_model: s.pickedRaven[row.name] }
  const dHost = store.detailHost()
  const ms = useSyncExternalStore(machines.subscribe, machines.get)
  const keyRef = useRef<HTMLInputElement>(null)
  const [keyTyped, setKeyTyped] = useState(false)
  const shown = shownOf(row, s)
  const stage = stageOf(row)
  const pictureBlocked = (row.routes || []).some((route) => route.image_search_ready === false)
  const testing = s.testing.includes(row.name) || row.test_running
  const saveKey = (): void => {
    const api_key = keyRef.current ? keyRef.current.value.trim() : ''
    void store.saveKey(row, api_key)
  }
  /* The field is drawn at every stage but live and stale, not only where a
     key is missing: a stored key the endpoint rejects has no other way to be
     replaced from here, and the refusal's own sentence says to replace it.
     Not at stage live, whatever the row's last write did -- there the button
     retries that write, and a key typed beside it would displace it. Not at
     stale either: that connect is a migration, and a key would let the press
     put the old command line on the roster instead. A missing key and a
     write in flight hold the button; a key typed into the field is what the
     press means, and the button says so rather than promising a retry it
     will not make. */
  const keyField = row.kind === 'openai' && stage !== 'live' && stage !== 'stale'
  const keyMissing = stage === 'key'
  const primaryDisabled = shown === 'pending' || (keyMissing && !keyTyped)
  const verb = keyTyped ? 'gui.agent.connect' : shown === 'failed' ? 'gui.retry' : 'gui.agent.connect'
  /* A key typed beside a refusal supersedes every retry but a connect's: the
     press will connect with the key, not save the refused change again, so
     that refusal leaves the strip and its note -- both read a state without
     it, and say what they would have said otherwise. */
  const failed = s.failed[row.name]
  const refusalStands = !keyTyped || !failed || refusedWrite(failed) === 'connect'
  const lineState = refusalStands ? s : { ...s, failed: Object.fromEntries(Object.entries(s.failed).filter(([name]) => name !== row.name)) }
  const note = noteOf(row, lineState, shownOf(row, lineState), t(verb))
  const primary = (): void => {
    if (keyTyped) saveKey()
    else if (shown === 'failed') store.retry(row)
    else connect(row)
  }

  /* An absent agent can still be connected on a registered machine, where
     it is installed: the machine picked in the sheet's "Runs on", if any.
     Only a preset not yet on the roster, as the other "Runs on" below: a row
     that exists connects by toggle, which takes no machine, so offering one
     here would press a button that did another thing. */
  const machinePicked = ms.rows.find(m => m.id === store.whereOf(row.name).machine)
  const device = row.machine || store.whereOf(row.name).machine
  const draft = s.pickedRaven[row.name]
  const gateway = row.preset === 'opencode' && row.gateway_choices && !row.vendored ? (
    <GatewayField
      key={JSON.stringify([row.name, device, menuRow.raven_model_transport, menuRow.raven_model,
        row.gateway_choices.map(c => c.binding_id), store.source().installationSession?.()])}
      configured={row.configured}
      disabled={!!s.joining[row.name] || testing}
      initial={device && !row.configured ? undefined : row}
      machine={device}
      name={row.name}
      selection={draft?.gateway_binding_id ? draft : row.raven_model_transport === 'gateway' ? row.raven_model ?? undefined : undefined}
      onPick={model => {
        if (row.configured) void (model ? store.setRavenModel(row, model) : store.clearModel(row))
        else if (model) store.pickRavenModel(row, model)
        else store.clearPicked(row.name)
      }}
    />
  ) : null
  const offersMachines = ms.rows.some(m => m.transport === 'ssh') && !row.configured && !row.builtin && !row.vendored
  let actions: JSX.Element | null
  const installation = installationView(row, s)
  const localGateway = !row.configured && !device && !!draft?.gateway_binding_id
  if (installation?.action && !store.whereOf(row.name).machine && !localGateway) {
    actions = <InstallControl row={row} s={s} />
  } else if (shown === 'missing' && !localGateway) {
    actions = (
      <>
        <button
          className={machinePicked ? 'mini' : 'mini go'}
          disabled={s.loading}
          onClick={() => void store.recheck(row)}
        >
          {s.loading ? <Spin /> : null}
          {t(s.loading ? 'gui.agent.checking' : 'gui.agent.recheck')}
        </button>
        {machinePicked && offersMachines ? (
          <button className="mini go" disabled={!!s.joining[row.name]} onClick={() => connect(row)}>
            {s.joining[row.name] ? <Spin /> : null}
            {t('gui.machine.connect_on', { name: machinePicked.name })}
          </button>
        ) : null}
      </>
    )
  } else if (shown === 'on') {
    actions = row.builtin ? null : (
      <>
        {/* Every agent but the built-in loop can leave the roster, Raven's own
            specialists included. Coming with Raven, rather than being something
            the reader connected, does not keep one on: the reader can still want
            it out of the dispatching model's reach, and a shipped folder is
            switched off by a row the server writes for it, like any other. */}
        {canTest(row) && testing ? (
          <button className="mini danger" onClick={() => store.stopTest(row)}>
            <Spin />
            {t('gui.stop')}
          </button>
        ) : canTest(row) ? (
          /* After a failed test, testing again is the press the note asks for,
             so it is the primary; on a passing row it is a check, not a call. */
          <button className={row.last_test_ok === false ? 'mini go' : 'mini'} onClick={() => void store.runTest(row)}>
            {t(row.last_test_ok === false ? 'gui.agent.test_again' : 'gui.agent.test_label')}
          </button>
        ) : null}
      </>
    )
  } else if (stage === 'unauthorized' && shown === 'off') {
    /* The strip says the row needs a sign-in; the one press that can take it
       back is Test, which re-measures the handshake, and a sign-in that has
       happened since lets the row return to Connect. */
    actions = (
      <>
        {testing ? (
          <button className="mini danger" onClick={() => store.stopTest(row)}>
            <Spin />
            {t('gui.stop')}
          </button>
        ) : (
          <button className="mini" onClick={() => void store.runTest(row)}>
            {t('gui.agent.test_label')}
          </button>
        )}
      </>
    )
  } else {
    actions = (
      <button className="mini go" disabled={primaryDisabled} onClick={primary}>
        {shown === 'pending' ? <Spin /> : null}
        {t(shown === 'pending' ? pendingLabel(row, s) : verb)}
      </button>
    )
  }

  const by = byOf(row)
  const strip = <StatusStrip actions={actions} note={note} press={press} row={row} s={lineState} shown={shownOf(row, lineState)} />
  return createPortal(
    <div className="extAgents-sheet extAgents-sheet-list extAgents-sheet-agent" aria-label={row.name} role="document">
      <div className="extAgents-head">
        <Tile row={row} />
        <div className="extAgents-meta">
          <h3>{row.name}</h3>
          {by ? <div className="extAgents-maker">{by}</div> : null}
        </div>
      </div>
      <div className="extAgents-body">
        {strip}
        <InstallStatus row={row} s={s} />
        {shown === 'missing' ? (
          <>
            {row.description ? <div className="extAgents-about">{row.description}</div> : null}
            <InstallBlock row={row} />
            {s.stillMissing.includes(row.name) && !s.loading ? (
              <div className="extAgents-probe extAgents-probe-bad">{t('gui.agent.still_missing')}</div>
            ) : null}
            {(row.configured || (!device && !!row.gateway_choices?.length)) && gateway}
            {offersMachines ? (
              <>
                <div className="extAgents-about">{t('gui.machine.missing_but_machine')}</div>
                <WhereField ms={ms} row={row} />
                {machinePicked && gateway}
              </>
            ) : null}
          </>
        ) : (
          <>
            {pictureBlocked ? (
              <div className="extAgents-probe extAgents-probe-bad">{t('gui.agent.route_no_picture')}</div>
            ) : null}
            <GoodAt
              readOnly={!!row.builtin}
              row={row}
              saved={(!row.configured && !row.vendored && store.draftOf(row.name)) || row.description || ''}
            />
            {/* How it runs, one row per setting. Empty -- a server that
                predates the model field, on a row with nothing else to set --
                the group draws nothing (`:empty` in the sheet). */}
            <div className="extAgents-grp">
              {!row.configured && device ? null : <ModelPill busy={shown === 'pending'} held={s.picked[row.name]} row={asAsked(menuRow, s)} s={s} testing={testing} />}
              {/* Only a preset not yet on the roster picks where it runs -- at
                  the add stage, or at the key stage an openai preset waits in
                  until its key is typed: the machine is written with the add,
                  and a row that exists has its machine on its card. */}
              {!row.configured && !row.builtin && !row.vendored ? <WhereField ms={ms} row={row} /> : null}
              {gateway}
              {keyField ? (
                <label className="extAgents-fld">
                  <span className="extAgents-k">{t('gui.agent.key')}</span>
                  <KeyInput
                    aria-label={t('gui.agent.key')}
                    onChange={(e) => setKeyTyped(!!e.target.value.trim())}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && keyTyped && !primaryDisabled) saveKey()
                    }}
                    placeholder={row.has_api_key ? t('gui.agent.key_set') : ''}
                    ref={keyRef}
                  />
                </label>
              ) : null}
            </div>
            {/* Every agent but the built-in loop can leave the roster, Raven's
                own specialists included. Coming with Raven, rather than being
                something the reader connected, does not keep one on: the reader
                can still want it out of the dispatching model's reach, and a
                shipped folder is switched off by a row the server writes for
                it, like any other. Its own row, apart from the presses that
                keep the agent working. */}
            {shown === 'on' && !row.builtin ? (
              <div className="extAgents-disconnect">
                <button className="extAgents-out" onClick={() => store.disconnectRow(row)} type="button">
                  {t('gui.agent.disconnect')}
                </button>
              </div>
            ) : null}
          </>
        )}
      </div>
    </div>,
    dHost,
  )
}

type Tab = 'all' | Section

const TABS: Array<{ tab: Tab; label: string; empty: string }> = [
  { tab: 'all', label: 'gui.filter.all', empty: 'gui.agent.none' },
  { tab: 'on', label: 'gui.agent.g_on', empty: 'gui.agent.none' },
  { tab: 'avail', label: 'gui.agent.g_avail', empty: 'gui.agent.none_avail' },
  { tab: 'missing', label: 'gui.agent.g_missing', empty: 'gui.agent.none_missing' },
]

/* One row of the family picker: the agent, the model to run it on, and the one
   press that connects it. The pick is held in the store (`picked`) and sent
   with the connect, which is what keeps the row from being briefly connected on
   the agent's default before the reader's model lands. */
function PickRow({ row, s }: { row: ExtAgentRow; s: ExtAgentsState }): JSX.Element {
  /* The model picker hangs off the row, not the pill: `anchorRow` sizes a
     popover from its anchor's left edge to the drawer's right, and the pill
     sits at the right of the row, which left the picker at its 320px floor --
     too narrow for a provider heading and a model name side by side. From the
     row it opens as wide as the sheet's. It is drawn BESIDE the row, not in it:
     `anchorRow` measures the anchor before the picker leaves the flow, and a
     picker inside the row stretched the row it measured, so every one flipped
     up over the drawer. */
  const rowEl = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  const pick = s.picked[row.name] ?? ''
  const provs = pickerProvidersFor(row)
  /* Nothing to pick is the agent's own answer -- a handshake that offered no
     model choices -- which is why the pill says so rather than opening an
     empty picker. */
  const menuless = !provs.length
  const busy = !!s.joining[row.name]
  const refreshing = s.menusBusy.includes(row.name)
  const refreshFailed = s.menusFailed[row.name] || ''
  const missing = sectionOf(row) === 'missing'
  /* The same verdict the card carries, and for the same reason: the handshake
     already refused this agent for want of a credential, and the fix -- signing
     in -- is outside this page, so a press here would spend a launch to arrive
     at the sentence the row already says. Left to `connectRow`, it would take
     the `toggle` branch, which the server answers with "no configured sub-agent
     named ...".
     After `missing`: a command this machine has never had is the earlier fact. */
  const refused = !missing && !s.pickedRaven[row.name] && stageOf(row) === 'unauthorized'
  const failed = s.failed[row.name]
  const ravenPick = s.pickedRaven[row.name]
  const shown = ravenPick ? shownModel({ ...row, raven_model: ravenPick }) : pick ? shownModel({ ...row, model: pick }) : null
  /* The sheet's own pill states: no frame when there is nothing to pick, locked
     while the connect runs, the muted face while it is still the default. */
  const cls = [
    'extAgents-pill',
    menuless ? 'extAgents-pill-fixed' : busy ? 'extAgents-pill-busy' : '',
    shown ? '' : 'extAgents-pill-dim',
  ]
    .filter(Boolean)
    .join(' ')
  /* A refusal takes the line, in red, with the reason when the server named
     one -- most often the model, which is the one thing this row can change
     before pressing again. */
  const line = failed ? [refusedLabel(failed), failed.remedy ? whyOf(failed.remedy) : ''].filter(Boolean).join(' · ') : oneLine(row)
  return (
    <>
      <div className="extAgents-pickrow" ref={rowEl}>
        <Tile plain row={row} />
        <div className="extAgents-pickwho">
          <span className="extAgents-picknm">{row.name}</span>
          <span className={'extAgents-pickone' + (failed ? ' extAgents-pickone-bad' : '')} title={failed ? failed.detail : line}>
            {line}
          </span>
        </div>
        {missing ? null : <div className="extAgents-pickpill">
          <span className="extAgents-mrow">
            <span className={cls}>
              <button
                aria-expanded={open}
                aria-label={t('gui.agent.model_change')}
                className="extAgents-pm"
                disabled={menuless || busy}
                onClick={() => {
                  setOpen(true)
                  /* The same read the sheet's pill makes: a preset's menu is a
                     measurement too, and the reader opening it is the moment to
                     take it again. */
                  if (row.model_source === 'agent') void store.refreshMenus(row)
                }}
                type="button"
              >
                <span className="extAgents-mid">
                  {shown ? shown.id : t(menuless ? 'gui.agent.model_managed' : 'gui.agent.model_own_default')}
                </span>
                {menuless ? null : (
                  <span className="extAgents-mch">
                    <ChevronGlyph />
                  </span>
                )}
              </button>
            </span>
            {row.model_source === 'agent' ? (
              <button
                aria-label={t('gui.agent.model_refresh')}
                className="extAgents-mrf"
                disabled={refreshing || busy}
                onClick={() => void store.refreshMenus(row, { force: true })}
                title={refreshFailed || t('gui.agent.model_refresh')}
                type="button"
              >
                {refreshing ? <Spin /> : <RefreshGlyph />}
              </button>
            ) : null}
          </span>
        </div>}
        <button
          className="extAgents-pickgo mini go"
          disabled={busy || refused}
          onClick={() => {
            /* The row is the picker's anchor, so a press on its own button is not
               "outside" the picker and would leave it open over a running connect. */
            setOpen(false)
            if (missing) store.sheetOpen(row)
            else void store.pickAndConnect(row)
          }}
          type="button"
        >
          {busy ? <Spin /> : null}
          {t(
            busy
              ? pendingLabel(row, s)
              : missing
                ? 'gui.agent.go_install'
                : refused
                  ? 'gui.agent.unauthorized'
                  : 'gui.agent.connect',
          )}
        </button>
      </div>
      {open && !missing ? (
        <ModelPicker
          anchor={rowEl.current}
          allowTyped={false}
          /* The tick matches on the value the agent lists, not the name shown
             for it -- the same rule the sheet's pill follows for an acp row. */
          current={shown ? { model: ravenPick?.model || pick, provider: shown.provider } : null}
          emptyNote={t('gui.agent.model_managed')}
          onClose={() => setOpen(false)}
          onPick={(model, provider) => {
            setOpen(false)
            const raven = row.raven_model_choices?.find(c => c.model === model && ravenProviderId(c.provider) === provider)
            if (raven) store.pickRavenModel(row, raven)
            else store.pickModel(row, model)
          }}
          providers={provs}
          title={t('gui.agent.model_label')}
        />
      ) : null}
    </>
  )
}

/* The family card's drawer: the agents behind the card, each with the model to
   run it on and one press that connects it.

   Its own component and its own state rather than a mode of the sheet, because
   the two are different objects -- the sheet is a row and this stands for nine
   of them. Every row drawn here is one the card is hiding, and the press
   connects that one; the card that appears afterwards is the add having written
   the row, not a flag this drawer set. */
function FamilyPicker({ family, s }: { family: string; s: ExtAgentsState }): JSX.Element {
  const dHost = store.detailHost()
  const members = ordered(s.rows.filter((row) => familyOf(row) === family && !row.configured))
  return createPortal(
    <div className="extAgents-sheet extAgents-sheet-list extAgents-sheet-family" aria-label={t('gui.agent.fam_mirasim')} role="document">
      <div className="extAgents-head">
        <span className="extAgents-tile">
          <AgentMark preset={MIRASIM_GROUP} />
        </span>
        <div className="extAgents-meta">
          <h3>{t('gui.agent.fam_mirasim')}</h3>
          <div className="extAgents-maker">{t('gui.agent.fam_lead')}</div>
        </div>
      </div>
      <div className="extAgents-body">
        <div className="extAgents-picklist">
          {members.map((row) => (
            <PickRow key={row.name} row={row} s={s} />
          ))}
        </div>
      </div>
    </div>,
    dHost,
  )
}

export function ExtAgentsApp(): JSX.Element {
  const s = useSyncExternalStore(store.subscribe, store.get)
  /* The language the page resolved, so a pick repaints this island: every word
     below is a t(key) read at render time (state/lang/store.ts). */
  useSyncExternalStore(lang.subscribe, lang.get)
  const ms = useSyncExternalStore(machines.subscribe, machines.get)
  useEffect(() => {
    void machines.load()
  }, [])
  const [tab, setTab] = useState<Tab>('all')
  /* The row whose status press is being answered: the sheet remounts per
     epoch, so the intent has to live above it to reach the note. It belongs to
     the sheet that was open when the press was made, not to the next one. */
  const press = useRef<string | null>(null)
  useEffect(() => {
    press.current = null
  }, [s.sheet])
  /* Folded, then ordered -- not the other way round: a family takes the
     position of its first member, so the sort has to have decided where that
     is. `ordered` is stable, so within a tab the server's own order survives. */
  const by = (section: Section): GridEntry[] =>
    gridEntries(
      ordered(s.rows.filter((row) => sectionOf(row) === section)),
      section,
    )
  const entries: Record<Section | 'all', GridEntry[]> = { all: [], on: by('on'), avail: by('avail'), missing: by('missing') }
  entries.all = [...entries.on, ...entries.avail, ...entries.missing]
  /* The count is the number of CARDS, which is what the reader counts on the
     grid, so a family of nine counts once. */
  const count = (x: Tab): number => entries[x].length
  const current = TABS.find((x) => x.tab === tab)!
  /* Before the first answer only: a later reload keeps showing the rows it
     has, the way the wizard's step does. */
  const scanning = s.loading && s.rows.length === 0
  const sheetRow = s.sheet ? s.rows.find((x) => x.name === s.sheet) : undefined
  const machineRow = s.msheet && s.msheet !== 'new' ? ms.rows.find((x) => x.id === s.msheet) : undefined
  const connectOn = s.mconnect ? ms.rows.find((x) => x.id === s.mconnect) : undefined
  /* The drawer's content, whichever module is drawn: a machine's sheet or the
     register form opens from the machines module, an agent's sheet or the
     family picker from the agents module, and all of them portal into the one
     drawer, so the page renders at most one. */
  const sheets = (
    <>
      {connectOn ? (
        /* Not remounted per `epoch`, like the picker: the form holds a choice
           in progress, and its own write reloads the roster. */
        <MachineConnectSheet key={`connect:${connectOn.id}:${s.mconnectGen}:${store.source().installationSession?.()}`} row={connectOn} s={s} />
      ) : s.msheet === 'new' ? (
        <RegisterSheet key={`new:${s.epoch}`} ms={ms} />
      ) : machineRow ? (
        <MachineSheet key={`${machineRow.id}:${s.epoch}`} ms={ms} row={machineRow} />
      ) : sheetRow ? (
        <AgentSheet key={`${s.sheet}:${s.epoch}`} press={press} row={sheetRow} s={s} />
      ) : null}
      {s.picking ? <FamilyPicker family={s.picking} key={s.picking} s={s} /> : null}
    </>
  )
  if (s.module === 'machines') {
    /* Where the agents may run besides this computer: the registered
       machines, their links and nodes. The hub's own tab, beside the agents
       and the channels, with the register form as its one action: a reader
       with no machine yet is the one that form is for. */
    return (
      <>
        <HubHead current="machines" />
        <div className="extAgents-tabs" role="toolbar">
          <button className="mini extAgents-tabs-end" onClick={() => store.machineSheetOpen('new')} type="button">
            {t('gui.machine.register')}
          </button>
        </div>
        <MachinesGrid ms={ms} />
        {sheets}
      </>
    )
  }
  return (
    <>
      <HubHead current="agents" />
      {/* All and Connected are always offered; the other two only with agents
          in them, or while they are the tab being read -- so connecting the
          last one leaves the reader on an emptied tab rather than moving
          them. */}
      <div className="extAgents-tabs" role="tablist">
        {TABS.filter((x) => x.tab === 'all' || x.tab === 'on' || x.tab === tab || count(x.tab)).map((x) => (
          <button
            aria-selected={tab === x.tab}
            className="extAgents-tab"
            key={x.tab}
            onClick={() => setTab(x.tab)}
            role="tab"
            type="button"
          >
            {t(x.label)}
            {scanning ? <span className="extAgents-wbar extAgents-wtn" /> : <span className="extAgents-tn">{String(count(x.tab))}</span>}
          </button>
        ))}
      </div>
      {/* Keyed by the tab, so a change of tab remounts the grid and its
          entrance plays once on the new element. */}
      {scanning ? <WaitGrid /> : <CardGrid key={tab} empty={t(current.empty)} entries={entries[tab]} s={s} modelOf={row => {
        if (row.model_source !== 'agent' || isOwnRow(row)) return undefined
        const draft = s.pickedRaven[row.name]
        const native = s.picked[row.name]
        const selected = draft ? { ...row, raven_model: draft } : native ? { ...row, model: native, raven_model: null } : row
        const model = shownModel(selected)
        if (!model) return hasEntry(row) ? t('gui.agent.model_native_default') : undefined
        return `${selected.raven_model ? model.by : row.name} · ${model.id}`
      }} />}
      {sheets}
    </>
  )
}
