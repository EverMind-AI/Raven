/* Skills tab: everything already installed (built-in, global, project) in one
 * view and the Skillhub market in the other. The installed view keeps the
 * scope filter, the search box, the project directory context bar, and the
 * grouped two-tone tray cards that open the centered SKILL.md modal.
 */
import {
  AiContentGenerator01Icon,
  ArrowRight01Icon,
  Folder01Icon,
  PlusSignIcon,
  Search01Icon,
} from '@hugeicons/core-free-icons'
import { useRef } from 'react'

import { Icon } from '../../components/Icon'
import { t } from '../../i18n/t'
import { skillTone } from './helpers'
import { HubTab } from './HubTab'
import { CardName, EmptyBox, IconTile, Pill, SearchBox, StatusDot, Switch } from './Parts'
import { ProjectContextBar, ProjectEmptyCard } from './ProjectSection'
import * as store from './store'

import type { SkillRow, SkillScopeFilter, SkillsView } from './types'
import type { JSX, KeyboardEvent } from 'react'

const VIEWS: readonly SkillsView[] = ['all', 'hub']

const isBuiltin = (s: SkillRow): boolean => s.source === 'builtin'

function SkillCard({ row, projectDir }: { row: SkillRow; projectDir?: string }): JSX.Element {
  const off = row.blocked
  const cardCls = off ? 'skillsTools-tray-card skillsTools-is-off' : 'skillsTools-tray-card'
  const flip = (on: boolean): void => {
    void store.toggleSkillBlocked(row.name, !on)
  }
  const open = (): void => { void store.openSkill(row.name, projectDir) }
  /* A card in the project section reads as scoped to that project, but its
     switch writes the operator blocklist, which matches the name in every
     scope. Saying so on the control is the cheapest honest fix. */
  const blockHint = projectDir ? t('gui.skillsTools.skills.block_scope_hint') : undefined
  return (
    <div
      className={cardCls}
      onClick={open}
    >
      <div className="skillsTools-tray-body">
        <div className="skillsTools-ctop">
          <IconTile tone={projectDir ? 'teal' : skillTone(row.name)} size="sm">
            <Icon icon={AiContentGenerator01Icon} size={15} />
          </IconTile>
          <div className="skillsTools-cmeta">
            <CardName name={row.name} mono onOpen={open} />
            <div className="skillsTools-ctags">
              {row.hub ? <Pill tone="hub">{t('gui.skillsTools.skills.hub_tag')}</Pill> : null}
              {row.always ? <Pill tone="neutral">{t('gui.skillsTools.skills.always')}</Pill> : null}
              {projectDir ? <Pill tone="teal">.agents/skills</Pill> : null}
            </div>
          </div>
          <Switch on={!off} label={row.name} hint={blockHint} stop onChange={flip} />
        </div>
        <p className="skillsTools-cdesc">{row.description}</p>
      </div>
      <div className="skillsTools-tray-foot" data-tone={off ? 'off' : 'neutral'}>
        <span className="skillsTools-foot-status">
          <StatusDot tone={off ? 'off' : 'ok'} />
          <span>{t(off ? 'gui.skillsTools.skills.disabled' : 'gui.skillsTools.skills.active')}</span>
        </span>
        <span className="skillsTools-foot-cue">
          <span>{t('gui.skillsTools.details')}</span>
          <Icon icon={ArrowRight01Icon} size={13} />
        </span>
      </div>
    </div>
  )
}

function SectionHeading({ tone, label, count, sub }: {
  tone: 'builtin' | 'global' | 'project'
  label: string
  count: string
  sub: string
}): JSX.Element {
  return (
    <div className="skillsTools-scope-head">
      <span className="skillsTools-scope-dot" data-scope={tone} aria-hidden="true" />
      <span className="skillsTools-scope-title">{label}</span>
      <span className="skillsTools-scope-cnt">{count}</span>
      <span className="skillsTools-scope-sub">{sub}</span>
    </div>
  )
}

/* The two views of this tab, as a tablist of their own: the page's four
   capability tabs above stay as they are, and this strip only chooses which
   half of the Skills tab is showing. */
function ViewTabs({ view, counts }: {
  view: SkillsView
  counts: Record<SkillsView, string>
}): JSX.Element {
  const refs = useRef<Partial<Record<SkillsView, HTMLButtonElement | null>>>({})

  const onKeyDown = (e: KeyboardEvent<HTMLButtonElement>, idx: number): void => {
    let next = -1
    if (e.key === 'ArrowRight') next = (idx + 1) % VIEWS.length
    else if (e.key === 'ArrowLeft') next = (idx - 1 + VIEWS.length) % VIEWS.length
    else if (e.key === 'Home') next = 0
    else if (e.key === 'End') next = VIEWS.length - 1
    if (next < 0) return
    e.preventDefault()
    const target = VIEWS[next]!
    store.setView(target)
    refs.current[target]?.focus()
  }

  return (
    <div className="skillsTools-subtabs" role="tablist" aria-label={t('gui.skillsTools.view.aria')}>
      {VIEWS.map((id, idx) => {
        const selected = id === view
        return (
          <button
            key={id}
            ref={(el) => { refs.current[id] = el }}
            type="button"
            role="tab"
            id={`skillsTools-view-tab-${id}`}
            aria-selected={selected}
            aria-controls={`skillsTools-view-panel-${id}`}
            tabIndex={selected ? 0 : -1}
            className="skillsTools-subtab"
            onClick={() => store.setView(id)}
            onKeyDown={(e) => onKeyDown(e, idx)}
          >
            <span>{t(`gui.skillsTools.view.${id}`)}</span>
            <span className="skillsTools-subtab-sub">{t(`gui.skillsTools.view.${id}_sub`)}</span>
            <span className="skillsTools-pill-n">{counts[id]}</span>
          </button>
        )
      })}
    </div>
  )
}

export function SkillsTab(): JSX.Element {
  const s = store.get()
  const rows = s.snap.skills
  const q = s.skq.trim().toLowerCase()
  const builtinAll = rows.filter(isBuiltin)
  const globalAll = rows.filter((r) => !isBuiltin(r))
  const hasProject = Boolean(s.projectDir)
  const projectAll = hasProject && s.projectInfo ? s.projectInfo.skills : []
  const totalAll = builtinAll.length + globalAll.length + projectAll.length

  const matches = (r: SkillRow): boolean =>
    !q || r.name.toLowerCase().includes(q) || (r.description || '').toLowerCase().includes(q)

  const builtinFiltered = builtinAll.filter(matches)
  const globalFiltered = globalAll.filter(matches)
  const projectFiltered = projectAll.filter(matches)

  const filters: Array<{ id: SkillScopeFilter; label: string; count: string }> = [
    { id: 'all', label: t('gui.skillsTools.skills.filter_all'), count: String(totalAll) },
    { id: 'builtin', label: t('gui.skillsTools.skills.builtin'), count: String(builtinAll.length) },
    { id: 'global', label: t('gui.skillsTools.skills.global'), count: String(globalAll.length) },
    ...(s.projectUnsupported
      ? []
      : [{
        id: 'project' as SkillScopeFilter,
        label: t('gui.skillsTools.skills.project'),
        count: hasProject ? String(projectAll.length) : '—',
      }]),
  ]

  const showBuiltin = s.skillFilter === 'all' || s.skillFilter === 'builtin'
  const showGlobal = s.skillFilter === 'all' || s.skillFilter === 'global'
  const showProject = !s.projectUnsupported && (s.skillFilter === 'all' || s.skillFilter === 'project')

  const countOf = (list: SkillRow[]): string => {
    const onN = list.filter((r) => !r.blocked).length
    return onN === list.length ? String(list.length) : t('gui.skillsTools.skills.on_of', { on: onN, total: list.length })
  }

  const noSearchHit = Boolean(q)
    && (!showBuiltin || builtinFiltered.length === 0)
    && (!showGlobal || globalFiltered.length === 0)
    && (!showProject || projectFiltered.length === 0)

  const counts: Record<SkillsView, string> = {
    all: String(totalAll),
    hub: s.hubLoaded ? String(s.hubTotal) : '—',
  }

  return (
    <div className="skillsTools-pane">
      <ViewTabs view={s.view} counts={counts} />

      {/* Both views stay mounted and the inactive one is hidden, so a dialog
          opened in one keeps its state across a switch and the strip's
          aria-controls always names an element that is there. */}
      <div
        className="skillsTools-subpane"
        role="tabpanel"
        id="skillsTools-view-panel-all"
        aria-labelledby="skillsTools-view-tab-all"
        hidden={s.view !== 'all'}
      >
        <div className="skillsTools-toolbar">
          <div className="skillsTools-filter-pills" role="group" aria-label={t('gui.skillsTools.skills.filter_aria')}>
            {filters.map((f) => (
              <button
                key={f.id}
                type="button"
                className="skillsTools-filter-pill"
                aria-pressed={s.skillFilter === f.id}
                onClick={() => store.set({ skillFilter: f.id })}
              >
                <span>{f.label}</span>
                <span className="skillsTools-pill-n">{f.count}</span>
              </button>
            ))}
          </div>
          <SearchBox
            id="skillsTools-skq"
            value={s.skq}
            placeholder={t('gui.skillsTools.skills.search')}
            ariaLabel={t('gui.skillsTools.skills.search')}
            onChange={(v) => store.set({ skq: v })}
          />
          <button
            type="button"
            className="skillsTools-btn skillsTools-btn-primary skillsTools-toolbar-end"
            onClick={() => store.addInChat(t('gui.skillsTools.skills.add_prompt'))}
          >
            <Icon icon={PlusSignIcon} size={14} />
            <span>{t('gui.skillsTools.skills.add')}</span>
          </button>
        </div>

        {showBuiltin && builtinFiltered.length > 0 ? (
          <section className="skillsTools-sec">
            <SectionHeading
              tone="builtin"
              label={t('gui.skillsTools.skills.builtin')}
              count={countOf(builtinFiltered)}
              sub={t('gui.skillsTools.skills.builtin_sub')}
            />
            <div className="skillsTools-grid">
              {builtinFiltered.map((row) => <SkillCard key={row.name} row={row} />)}
            </div>
          </section>
        ) : null}

        {showGlobal && globalFiltered.length > 0 ? (
          <section className="skillsTools-sec">
            <SectionHeading
              tone="global"
              label={t('gui.skillsTools.skills.global')}
              count={countOf(globalFiltered)}
              sub={t('gui.skillsTools.skills.global_sub')}
            />
            <div className="skillsTools-grid">
              {globalFiltered.map((row) => <SkillCard key={row.name} row={row} />)}
            </div>
          </section>
        ) : null}

        {showProject && (!q || projectFiltered.length > 0 || s.skillFilter === 'project') ? (
          <section className="skillsTools-sec">
            <SectionHeading
              tone="project"
              label={t('gui.skillsTools.skills.project')}
              count={hasProject ? countOf(projectFiltered) : '—'}
              sub={t('gui.skillsTools.skills.project_sub')}
            />
            {hasProject ? (
              <>
                <ProjectContextBar />
                {s.projectErr ? (
                  <div className="skillsTools-err" role="alert">{s.projectErr}</div>
                ) : s.projectLoading ? (
                  <div className="skillsTools-note">{t('gui.skillsTools.loading')}</div>
                ) : projectFiltered.length > 0 ? (
                  <div className="skillsTools-grid">
                    {projectFiltered.map((row) => (
                      <SkillCard key={`project:${row.name}`} row={row} projectDir={s.projectDir || undefined} />
                    ))}
                  </div>
                ) : (
                  <EmptyBox icon={<Icon icon={Folder01Icon} size={22} />}>
                    {q ? t('gui.skillsTools.skills.none') : t('gui.skillsTools.skills.project_none')}
                  </EmptyBox>
                )}
              </>
            ) : (
              <ProjectEmptyCard />
            )}
          </section>
        ) : null}

        {noSearchHit ? (
          <EmptyBox icon={<Icon icon={Search01Icon} size={22} />}>
            {t('gui.skillsTools.skills.none')}
          </EmptyBox>
        ) : null}
      </div>

      <div
        className="skillsTools-subpane"
        role="tabpanel"
        id="skillsTools-view-panel-hub"
        aria-labelledby="skillsTools-view-tab-hub"
        hidden={s.view !== 'hub'}
      >
        <HubTab />
      </div>
    </div>
  )
}
