/* The Skillhub half of the Skills tab: the Skill Hub routing box with its
 * cumulative counts, the market shelf, and the two dialogs the shelf opens.
 *
 * Everything a card draws comes from one skillhub.search answer; a row's own
 * detail is fetched only when its name is opened. The copies a row already has
 * on this machine are read off the page's own lists, because the hub flags the
 * workspace pool alone and says nothing about a project.
 */
import {
  Alert02Icon,
  ArrowUpRight01Icon,
  Cancel01Icon,
  Download01Icon,
  Folder01Icon,
  RefreshIcon,
  Search01Icon,
  SparklesIcon,
  StarIcon,
} from '@hugeicons/core-free-icons'
import { useEffect, useRef } from 'react'

import { Icon } from '../../components/Icon'
import { t } from '../../i18n/t'
import * as confirm from '../../state/confirm'
import { stripFrontmatter } from './helpers'
import { fmtCount, globalSkillNames, hubConflict, hubCopies, hubDirName, hubSorted, HUB_CATEGORIES, HUB_SORTS } from './hub'
import { IconTile, InlineErr, Pill, SearchBox, Switch } from './Parts'
import { PickerPopover } from './ProjectSection'
import * as store from './store'

import type { TileTone } from './helpers'
import type { HubCopies, HubSort } from './hub'
import type { HubItem, HubScope } from './types'
import type { JSX, ReactNode } from 'react'

const HUB_SWITCH = 'skillForge.router.hub.enabled'

const CATEGORY_TONE: Record<string, TileTone> = {
  'AI-ML': 'plum',
  AUTH: 'clay',
  COMMS: 'blue',
  DATA: 'teal',
  DEV: 'blue',
  'DEVOPS-INFRA': 'slate',
  'DOC-PROC': 'clay',
  'FRONTEND-UI': 'moss',
  META: 'slate',
  MULTIMEDIA: 'plum',
  OTHER: 'slate',
  PRODUCTIVITY: 'amber',
  SECURITY: 'clay',
  TESTING: 'moss',
  WORKFLOW: 'amber',
  WRITING: 'plum',
}

const categoryTone = (category: string): TileTone => CATEGORY_TONE[category] ?? 'slate'

const scopeLabel = (scope: HubScope): string =>
  t(scope === 'project' ? 'gui.skillsTools.hub.scope_project' : 'gui.skillsTools.hub.scope_global')

/* A modal that works on a browser's own <dialog> and still closes where the
   element has no showModal (the offline test canvas): the attribute form is the
   fallback. Either form takes Escape in the capture phase so the key closes this
   dialog and never reaches the page's Escape order behind it. */
function useDialog(open: boolean, onClose: () => void): React.RefObject<HTMLDialogElement | null> {
  const ref = useRef<HTMLDialogElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose

  useEffect(() => {
    const el = ref.current
    if (!el) return
    const native = typeof el.showModal === 'function'
    if (open && !el.hasAttribute('open')) {
      if (native) el.showModal()
      else el.setAttribute('open', '')
    } else if (!open && el.hasAttribute('open')) {
      if (native) el.close()
      else el.removeAttribute('open')
    }
    if (!open) return
    const onKey = (e: KeyboardEvent): void => {
      if (e.key !== 'Escape') return
      e.preventDefault()
      e.stopPropagation()
      closeRef.current()
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [open])

  return ref
}

function Modal({ open, label, onClose, children }: {
  open: boolean
  label: string
  onClose(): void
  children: ReactNode
}): JSX.Element {
  const ref = useDialog(open, onClose)
  return (
    <dialog
      ref={ref}
      className="skillsTools-dlg"
      aria-label={label}
      onCancel={(e) => {
        e.preventDefault()
        onClose()
      }}
      onClick={(e) => {
        if (e.target === ref.current) onClose()
      }}
    >
      <div className="skillsTools-dlg-box">{children}</div>
    </dialog>
  )
}

function HubSkeleton(): JSX.Element {
  const one = (key: number): JSX.Element => (
    <div key={key} className="skillsTools-hub-skel">
      <span className="skillsTools-wbar" style={{ width: '46%', height: 14 }} />
      <span className="skillsTools-wbar" style={{ width: '88%', height: 11 }} />
      <span className="skillsTools-wbar" style={{ width: '62%', height: 11 }} />
      <span className="skillsTools-wbar" style={{ width: '100%', height: 22 }} />
    </div>
  )
  return (
    <div className="skillsTools-hub-grid" role="status" aria-busy="true" aria-label={t('gui.skillsTools.hub.loading')}>
      {[0, 1, 2].map(one)}
    </div>
  )
}

function HubState({ kind, detail = '' }: { kind: 'empty' | 'error'; detail?: string }): JSX.Element {
  const error = kind === 'error'
  return (
    <div className="skillsTools-hub-state">
      <span className="skillsTools-hub-state-ico" aria-hidden="true">
        <Icon icon={error ? Alert02Icon : Search01Icon} size={22} />
      </span>
      <div className="skillsTools-hub-state-t">
        {t(error ? 'gui.skillsTools.hub.error_title' : 'gui.skillsTools.hub.empty_title')}
      </div>
      <div className="skillsTools-hub-state-s">
        {t(error ? 'gui.skillsTools.hub.error_sub' : 'gui.skillsTools.hub.empty_sub')}
      </div>
      {error && detail ? <div className="skillsTools-err" role="alert">{detail}</div> : null}
      {error ? (
        <button
          type="button"
          className="skillsTools-btn skillsTools-btn-primary"
          onClick={() => void store.hubLoad()}
        >
          <Icon icon={RefreshIcon} size={14} />
          <span>{t('gui.skillsTools.hub.retry')}</span>
        </button>
      ) : (
        <button type="button" className="skillsTools-btn" onClick={() => store.hubReset()}>
          {t('gui.skillsTools.hub.reset')}
        </button>
      )}
    </div>
  )
}

function HubCard({ item, copies }: { item: HubItem; copies: HubCopies }): JSX.Element {
  const installed = copies.global || copies.project
  const other: HubScope | null = copies.global === copies.project
    ? null
    : copies.global ? 'project' : 'global'
  const scopes = [copies.global ? 'global' : '', copies.project ? 'project' : ''].filter(Boolean)
    .map((s) => scopeLabel(s as HubScope)).join(' + ')
  const installing = store.isBusy(`hub:install:${item.id}`)
  const removing = store.isBusy(`hub:remove:${item.id}`)

  const askRemove = (): void => {
    const body = copies.global && copies.project
      ? t('gui.skillsTools.hub.remove_body_both')
      : t('gui.skillsTools.hub.remove_body_one', {
          scope: scopeLabel(copies.global ? 'global' : 'project'),
        })
    confirm.ask(
      t('gui.skillsTools.skills.uninstall_title', { name: item.name }),
      body,
      t('gui.skillsTools.hub.remove'),
      () => { void store.removeHubSkill(item, copies) },
    )
  }

  return (
    <article className="skillsTools-hub-card" data-installed={installed}>
      <header className="skillsTools-hub-card-head">
        <IconTile tone={categoryTone(item.category)} size="sm">
          <Icon icon={SparklesIcon} size={15} />
        </IconTile>
        <div className="skillsTools-hub-id">
          <h3>
            <button
              type="button"
              className="skillsTools-cname mono"
              onClick={() => void store.openHubDetail(item.id)}
            >
              {item.name}
            </button>
          </h3>
          <div className="skillsTools-ctags">
            {item.category ? <Pill tone="hub">{item.category}</Pill> : null}
            {item.source ? <Pill>{item.source}</Pill> : null}
            {item.license ? <Pill>{item.license}</Pill> : null}
            {installed ? <Pill tone="ok">{t('gui.skillsTools.hub.installed', { scopes })}</Pill> : null}
          </div>
        </div>
      </header>
      <p className="skillsTools-hub-desc">{item.description}</p>
      {/* Drawn with or without tags: the card is a four-row subgrid, so a row
          left out would shift every card beside it one row short. */}
      <ul className="skillsTools-hub-taglist">
        {item.tags.map((tag) => <li key={tag}>#{tag}</li>)}
      </ul>
      <footer className="skillsTools-hub-foot">
        <div className="skillsTools-hub-metrics">
          <span className="skillsTools-meter" title={t('gui.skillsTools.hub.fact_score', { score: item.quality_score.toFixed(2) })}>
            <span className="skillsTools-meter-track">
              <span className="skillsTools-meter-fill" style={{ width: `${Math.round(item.quality_score * 100)}%` }} />
            </span>
            <span className="mono">{item.quality_score.toFixed(2)}</span>
          </span>
          <span className="skillsTools-metric">
            <Icon icon={Download01Icon} size={12} />
            {fmtCount(item.install_count)}
          </span>
          <span className="skillsTools-metric">
            <Icon icon={StarIcon} size={12} />
            {fmtCount(item.github_star)}
          </span>
        </div>
        <div className="skillsTools-hub-actions">
          {installed ? (
            <button
              type="button"
              className="skillsTools-btn skillsTools-btn-ghost skillsTools-btn-sm"
              disabled={removing}
              onClick={askRemove}
            >
              {t('gui.skillsTools.hub.remove')}
            </button>
          ) : null}
          {other ? (
            <button
              type="button"
              className="skillsTools-btn skillsTools-btn-sm"
              onClick={() => store.openHubInstall(item.id, other)}
            >
              {t('gui.skillsTools.hub.install_other', { scope: scopeLabel(other) })}
            </button>
          ) : null}
          {installed ? null : (
            <button
              type="button"
              className="skillsTools-btn skillsTools-btn-primary skillsTools-btn-sm"
              disabled={installing}
              onClick={() => store.openHubInstall(item.id)}
            >
              <Icon icon={Download01Icon} size={13} />
              <span>{t('gui.skillsTools.hub.install')}</span>
            </button>
          )}
        </div>
      </footer>
    </article>
  )
}

function RoutingBox(): JSX.Element {
  const s = store.get()
  const hubLabel = t('gui.skillsTools.skills.hub_title')
  return (
    <div className="skillsTools-hub-bento">
      <IconTile tone="amber" size="lg">
        <Icon icon={SparklesIcon} size={20} />
      </IconTile>
      <div className="skillsTools-hub-copy">
        <div className="skillsTools-hub-kicker">
          <span className="skillsTools-hub-name">{t('gui.skillsTools.skills.hub_card')}</span>
          <Pill tone="hub">{t(s.snap.skillHub.on ? 'gui.skillsTools.hub.on' : 'gui.skillsTools.hub.off')}</Pill>
        </div>
        <div className="skillsTools-hub-title">{hubLabel}</div>
        <p className="skillsTools-hub-sub">{t('gui.skillsTools.skills.hub_sub')}</p>
      </div>
      <dl className="skillsTools-hub-stats" aria-label={t('gui.skillsTools.hub.stats_aria')}>
        <div className="skillsTools-hub-stat">
          <dt>{t('gui.skillsTools.hub.stat_searched')}</dt>
          <dd>
            <span className="skillsTools-hub-stat-n mono">{s.hubStats ? s.hubStats.searched : '—'}</span>
            <span className="skillsTools-hub-stat-u">{t('gui.skillsTools.hub.stat_unit')}</span>
          </dd>
        </div>
        <div className="skillsTools-hub-stat">
          <dt>{t('gui.skillsTools.hub.stat_used')}</dt>
          <dd>
            <span className="skillsTools-hub-stat-n mono">{s.hubStats ? s.hubStats.used : '—'}</span>
            <span className="skillsTools-hub-stat-u">{t('gui.skillsTools.hub.stat_unit')}</span>
          </dd>
        </div>
      </dl>
      <Switch
        on={s.snap.skillHub.on}
        label={hubLabel}
        onChange={(next) => void store.write(HUB_SWITCH, next, { remount: false })}
      />
    </div>
  )
}

function Shelf(): JSX.Element {
  const s = store.get()
  const rows = hubSorted(s.hubItems, s.hubSort)
  const cats = HUB_CATEGORIES
  const projectRows = s.projectInfo?.skills ?? []
  const openSite = /^https?:\/\//.test(s.hubBase)

  return (
    <section className="skillsTools-sec" aria-labelledby="skillsTools-hub-title">
      <div className="skillsTools-scope-head">
        <span className="skillsTools-scope-dot" data-scope="hub" aria-hidden="true" />
        <h3 className="skillsTools-scope-title" id="skillsTools-hub-title">{t('gui.skillsTools.hub.title')}</h3>
        <span className="skillsTools-scope-cnt">{s.hubLoaded ? s.hubTotal : '—'}</span>
        <span className="skillsTools-scope-sub">{t('gui.skillsTools.hub.sub')}</span>
        <div className="skillsTools-scope-actions">
          <button
            type="button"
            className="skillsTools-btn skillsTools-btn-ghost skillsTools-btn-sm"
            onClick={() => void store.hubLoad()}
          >
            <Icon icon={RefreshIcon} size={13} />
            <span>{t('gui.skillsTools.hub.refresh')}</span>
          </button>
          {openSite ? (
            <a className="skillsTools-link" href={s.hubBase} target="_blank" rel="noopener noreferrer">
              <span>{t('gui.skillsTools.hub.open_site')}</span>
              <Icon icon={ArrowUpRight01Icon} size={12} />
            </a>
          ) : null}
        </div>
      </div>

      <div className="skillsTools-hub-bar">
        <SearchBox
          id="skillsTools-hubq"
          value={s.hubQ}
          placeholder={t('gui.skillsTools.hub.search')}
          ariaLabel={t('gui.skillsTools.hub.search')}
          onChange={(v) => store.hubQuery(v)}
        />
        <div className="skillsTools-chips" role="group" aria-label={t('gui.skillsTools.hub.categories')}>
          <button
            type="button"
            className="skillsTools-chip"
            aria-pressed={s.hubCat === ''}
            onClick={() => store.hubCategory('')}
          >
            {t('gui.skillsTools.hub.categories_all')}
          </button>
          {cats.map((cat) => (
            <button
              key={cat}
              type="button"
              className="skillsTools-chip"
              aria-pressed={s.hubCat === cat}
              onClick={() => store.hubCategory(cat)}
            >
              {cat}
            </button>
          ))}
        </div>
        <select
          className="skillsTools-sel"
          aria-label={t('gui.skillsTools.hub.sort')}
          value={s.hubSort}
          onChange={(e) => store.hubSortBy(e.currentTarget.value as HubSort)}
        >
          {HUB_SORTS.map((id) => (
            <option key={id} value={id}>{t(`gui.skillsTools.hub.sort_${id}`)}</option>
          ))}
        </select>
      </div>

      {s.hubLoading && rows.length === 0 ? <HubSkeleton /> : null}
      {!s.hubLoading && s.hubErr && rows.length === 0 ? <HubState kind="error" detail={s.hubErr} /> : null}
      {!s.hubLoading && !s.hubErr && s.hubLoaded && rows.length === 0 ? <HubState kind="empty" /> : null}
      {rows.length > 0 ? (
        <>
          <div className="skillsTools-hub-grid">
            {rows.map((item) => (
              <HubCard key={item.id} item={item} copies={hubCopies(item, projectRows, s.projectDir)} />
            ))}
          </div>
          <div className="skillsTools-hub-more">
            <span>{t('gui.skillsTools.hub.more', { shown: rows.length, total: s.hubTotal })}</span>
            {s.hubMore ? (
              <button
                type="button"
                className="skillsTools-btn skillsTools-btn-sm"
                disabled={s.hubLoading}
                onClick={() => void store.hubLoad(true)}
              >
                {t('gui.skillsTools.hub.load_more')}
              </button>
            ) : null}
          </div>
        </>
      ) : null}
      {s.hubErr && rows.length > 0 ? <div className="skillsTools-err" role="alert">{s.hubErr}</div> : null}
    </section>
  )
}

function InstallDialog(): JSX.Element {
  const s = store.get()
  const trigger = useRef<HTMLButtonElement>(null)
  const item = s.hubItems.find((i) => i.id === s.hubInstallId)
    || (s.hubDetail && s.hubDetail.id === s.hubInstallId ? s.hubDetail : null)
  const open = Boolean(item)
  const close = (): void => store.closeHubInstall()

  if (!item) {
    return (
      <Modal open={false} label={t('gui.skillsTools.hub.install_title', { name: '' })} onClose={close}>
        <span />
      </Modal>
    )
  }

  const copies = hubCopies(item, s.projectInfo?.skills ?? [], s.projectDir)
  const names = globalSkillNames(s.snap.skills)
  const dir = s.projectDir || ''
  const scope = s.hubScope
  const conflict = hubConflict(item, scope, copies, names) || s.hubInstallConflict
  const own = scope === 'global' ? copies.global : copies.project
  const otherScope: HubScope | null = scope === 'global' ? (copies.project ? 'project' : null) : (copies.global ? 'global' : null)
  const blocked = conflict && !s.hubOverwrite
  const installing = store.isBusy(`hub:install:${item.id}`)
  const name = hubDirName(item.name)

  return (
    <Modal open={open} label={t('gui.skillsTools.hub.install_title', { name: item.name })} onClose={close}>
      <header className="skillsTools-dlg-head">
        <IconTile tone="amber" size="lg">
          <Icon icon={Download01Icon} size={20} />
        </IconTile>
        <div className="skillsTools-dlg-meta">
          <h2 className="skillsTools-dlg-title">{t('gui.skillsTools.hub.install_title', { name: item.name })}</h2>
          <div className="skillsTools-dlg-sub">
            {item.category ? <Pill tone="hub">{item.category}</Pill> : null}
            {item.source ? <span>{item.source}</span> : null}
            {item.license ? <span>·</span> : null}
            {item.license ? <span>{item.license}</span> : null}
            <span>·</span>
            <span>{t('gui.skillsTools.hub.fact_score', { score: item.quality_score.toFixed(2) })}</span>
          </div>
        </div>
        <button
          type="button"
          className="skillsTools-icon-btn"
          aria-label={t('gui.skillsTools.hub.close')}
          onClick={close}
        >
          <Icon icon={Cancel01Icon} size={15} />
        </button>
      </header>

      <div className="skillsTools-dlg-body">
        <fieldset className="skillsTools-choices">
          <legend className="skillsTools-dlg-label">{t('gui.skillsTools.hub.install_location')}</legend>
          <label className="skillsTools-choice">
            <input
              type="radio"
              name="skillsTools-hub-scope"
              value="global"
              checked={scope === 'global'}
              onChange={() => store.chooseHubScope('global')}
            />
            <div>
              <div className="skillsTools-choice-t">
                {scopeLabel('global')}
                <Pill tone="blue">{t('gui.skillsTools.hub.scope_global_tag')}</Pill>
              </div>
              <div className="skillsTools-choice-p mono">~/.raven/workspace/skills/{name}</div>
              <div className="skillsTools-choice-h">{t('gui.skillsTools.hub.global_hint')}</div>
            </div>
          </label>
          <label className="skillsTools-choice">
            <input
              type="radio"
              name="skillsTools-hub-scope"
              value="project"
              checked={scope === 'project'}
              disabled={!dir}
              onChange={() => store.chooseHubScope('project')}
            />
            <div>
              <div className="skillsTools-choice-t">
                {scopeLabel('project')}
                <Pill tone="teal">.agents/skills</Pill>
              </div>
              <div className="skillsTools-choice-p mono">
                {dir ? t('gui.skillsTools.hub.project_path', { dir, name }) : t('gui.skillsTools.hub.project_none')}
              </div>
              <div className="skillsTools-choice-h">
                {t(dir ? 'gui.skillsTools.hub.project_hint' : 'gui.skillsTools.hub.project_hint_none')}
              </div>
              <div className="skillsTools-choice-proj">
                <div className="skillsTools-proj-picker">
                  <button
                    ref={trigger}
                    type="button"
                    className="skillsTools-btn skillsTools-btn-sm"
                    aria-expanded={s.pickerOpen && s.pickerOwner === 'install'}
                    aria-haspopup="dialog"
                    onClick={() => store.togglePicker('install')}
                  >
                    <Icon icon={Folder01Icon} size={13} />
                    <span>{t(dir ? 'gui.skillsTools.hub.project_change' : 'gui.skillsTools.hub.project_choose')}</span>
                  </button>
                  <PickerPopover currentDir={s.projectDir} owner="install" trigger={trigger} />
                </div>
                {dir ? <span className="skillsTools-dlg-foot-note">{t('gui.skillsTools.hub.project_current', { dir })}</span> : null}
              </div>
            </div>
          </label>
        </fieldset>

        {conflict ? (
          <div className="skillsTools-callout" data-tone="bad" role="alert">
            <Icon icon={Alert02Icon} size={15} />
            <span>{t('gui.skillsTools.hub.conflict', { scope: scopeLabel(scope) })}</span>
          </div>
        ) : own ? (
          <div className="skillsTools-callout">
            <Icon icon={Alert02Icon} size={15} />
            <span>{t('gui.skillsTools.hub.upgrade', { scope: scopeLabel(scope) })}</span>
          </div>
        ) : otherScope ? (
          <div className="skillsTools-callout">
            <Icon icon={Alert02Icon} size={15} />
            <span>{t('gui.skillsTools.hub.already_other', { other: scopeLabel(otherScope), scope: scopeLabel(scope) })}</span>
          </div>
        ) : null}

        {conflict ? (
          <label className="skillsTools-check">
            <input
              type="checkbox"
              checked={s.hubOverwrite}
              onChange={(e) => store.setHubOverwrite(e.currentTarget.checked)}
            />
            <span>{t('gui.skillsTools.hub.overwrite')}</span>
          </label>
        ) : null}

        <div className="skillsTools-switch-row">
          <div>
            <div className="skillsTools-switch-label">{t('gui.skillsTools.hub.enable_label')}</div>
            <div className="skillsTools-switch-sub">{t('gui.skillsTools.hub.enable_sub')}</div>
          </div>
          <Switch on={s.hubEnable} label={t('gui.skillsTools.hub.enable_label')} onChange={store.setHubEnable} />
        </div>
        <InlineErr text={s.hubInstallErr} />
      </div>

      <footer className="skillsTools-dlg-foot">
        <span className="skillsTools-dlg-foot-note">{t('gui.skillsTools.hub.foot_note')}</span>
        <button type="button" className="skillsTools-btn" onClick={close}>
          {t('gui.skillsTools.hub.cancel')}
        </button>
        <button
          type="button"
          className="skillsTools-btn skillsTools-btn-primary"
          disabled={blocked || installing}
          onClick={() => void store.installHubSkill(s.hubEnable)}
        >
          {t('gui.skillsTools.hub.install_to', { scope: scopeLabel(scope) })}
        </button>
      </footer>
    </Modal>
  )
}

function DetailDialog(): JSX.Element {
  const s = store.get()
  const d = s.hubDetail
  const open = Boolean(s.hubDetailId)
  const close = (): void => store.closeHubDetail()
  const copies = d ? hubCopies(d, s.projectInfo?.skills ?? [], s.projectDir) : null
  const where = copies
    ? [copies.global ? scopeLabel('global') : '', copies.project ? scopeLabel('project') : ''].filter(Boolean).join(' + ')
    : ''

  return (
    <Modal open={open} label={d ? d.name : t('gui.skillsTools.hub.detail_title')} onClose={close}>
      {d ? (
        <>
          <header className="skillsTools-dlg-head">
            <IconTile tone={categoryTone(d.category)} size="lg">
              <Icon icon={SparklesIcon} size={20} />
            </IconTile>
            <div className="skillsTools-dlg-meta">
              <h2 className="skillsTools-dlg-title">{d.name}</h2>
              <div className="skillsTools-dlg-sub">
                {d.category ? <Pill tone="hub">{d.category}</Pill> : null}
                {/^https?:\/\//i.test(d.source_url) ? (
                  <a className="skillsTools-link" href={d.source_url} target="_blank" rel="noopener noreferrer">
                    <span>{d.source}</span>
                    <Icon icon={ArrowUpRight01Icon} size={12} />
                  </a>
                ) : d.source ? <span>{d.source}</span> : d.source_url ? <span>{d.source_url}</span> : null}
                {d.license ? <span>·</span> : null}
                {d.license ? <span>{d.license}</span> : null}
              </div>
            </div>
            <button
              type="button"
              className="skillsTools-icon-btn"
              aria-label={t('gui.skillsTools.hub.close')}
              onClick={close}
            >
              <Icon icon={Cancel01Icon} size={15} />
            </button>
          </header>

          <div className="skillsTools-dlg-body">
            <p className="skillsTools-dlg-desc">{d.description}</p>
            <dl className="skillsTools-facts">
              <dt>{t('gui.skillsTools.hub.fact_score_label')}</dt>
              <dd className="mono">{d.quality_score.toFixed(2)}</dd>
              <dt>{t('gui.skillsTools.hub.fact_installs')}</dt>
              <dd className="mono">{d.install_count}</dd>
              <dt>{t('gui.skillsTools.hub.fact_stars')}</dt>
              <dd className="mono">{d.github_star}</dd>
              <dt>{t('gui.skillsTools.hub.fact_tokens')}</dt>
              <dd className="mono">{t('gui.skillsTools.hub.unit_tokens', { tokens: d.body_tokens })}</dd>
              <dt>{t('gui.skillsTools.hub.fact_local')}</dt>
              <dd>{where ? t('gui.skillsTools.hub.installed', { scopes: where }) : t('gui.skillsTools.hub.not_installed')}</dd>
            </dl>
            <div>
              <div className="skillsTools-dlg-label">{t('gui.skillsTools.hub.subscores')}</div>
              <div className="skillsTools-subscores">
                {([
                  ['gui.skillsTools.hub.sub_utility', d.subscores.utility],
                  ['gui.skillsTools.hub.sub_robustness', d.subscores.robustness],
                  ['gui.skillsTools.hub.sub_safety', d.subscores.safety],
                ] as const).map(([key, value]) => (
                  <div key={key} className="skillsTools-subscore">
                    <span>{t(key)}</span>
                    <span className="skillsTools-subscore-track">
                      <span className="skillsTools-subscore-fill" style={{ width: `${value * 10}%` }} />
                    </span>
                    <span className="mono">{value}/10</span>
                  </div>
                ))}
              </div>
            </div>
            {d.files.length ? (
              <div>
                <div className="skillsTools-dlg-label">{t('gui.skillsTools.hub.files')}</div>
                <div className="skillsTools-filetags">
                  {d.files.map((file) => <span key={file} className="skillsTools-filetag mono">{file}</span>)}
                </div>
              </div>
            ) : null}
            <pre className="skillsTools-hub-md">{stripFrontmatter(d.skill_md)}</pre>
          </div>

          <footer className="skillsTools-dlg-foot">
            <span className="skillsTools-dlg-foot-note">
              {t(where ? 'gui.skillsTools.hub.detail_foot_installed' : 'gui.skillsTools.hub.detail_foot_new', { scopes: where })}
            </span>
            <button type="button" className="skillsTools-btn" onClick={close}>
              {t('gui.skillsTools.hub.close')}
            </button>
            <button
              type="button"
              className="skillsTools-btn skillsTools-btn-primary"
              onClick={() => store.openHubInstall(d.id)}
            >
              <Icon icon={Download01Icon} size={14} />
              <span>{t('gui.skillsTools.hub.install_ellipsis')}</span>
            </button>
          </footer>
        </>
      ) : (
        <div className="skillsTools-dlg-body" role="status" aria-busy="true">
          <span className="skillsTools-wbar" style={{ width: '46%', height: 16 }} />
          <span className="skillsTools-wbar" style={{ width: '88%', height: 11 }} />
          <span className="skillsTools-wbar" style={{ width: '72%', height: 11 }} />
        </div>
      )}
    </Modal>
  )
}

export function HubTab(): JSX.Element {
  return (
    <>
      <RoutingBox />
      <Shelf />
      <InstallDialog />
      <DetailDialog />
    </>
  )
}
