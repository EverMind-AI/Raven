/* Project-scoped skills controls for the Skills tab: context bar showing the
 * selected repository directory, anchored recent-folders / local-folder picker
 * (native host dialog with in-page `fs.dirs` browser fallback), and the empty
 * guidance card when no project directory is chosen yet.
 */
import {
  ArrowDown01Icon,
  ArrowUp01Icon,
  Folder01Icon,
  HardDriveIcon,
  Home01Icon,
  Tick01Icon,
} from '@hugeicons/core-free-icons'
import { useEffect, useLayoutEffect, useRef } from 'react'
import { createPortal } from 'react-dom'

import { Icon } from '../../components/Icon'
import { TipWrap } from '../../components/TipWrap'
import { t } from '../../i18n/t'
import { overlayRoom } from '../../state/room'
import { inPillLayer, inScrollableTip } from '../../state/tooltip'
import { IconTile, Pill, Switch } from './Parts'
import * as store from './store'

import type { PickerOwner } from './store'
import type { DirListing } from './types'
import type { JSX, RefObject } from 'react'

function showEnd(el: HTMLInputElement | null): void {
  if (el) el.scrollLeft = el.scrollWidth
}

function FolderBrowser({ at, loading, err, asked }: {
  at: DirListing
  loading: boolean
  err: string
  asked: number
}): JSX.Element {
  const roots = at.roots || []
  const field = useRef<HTMLInputElement>(null)
  return (
    <div className="skillsTools-proj-browser">
      <div className="skillsTools-proj-bnav">
        <button
          type="button"
          className="skillsTools-proj-navbtn"
          data-tip={t('gui.skillsTools.skills.dir_home')}
          aria-label={t('gui.skillsTools.skills.dir_home')}
          onClick={() => void store.browseProjectDir(at.home)}
        >
          <Icon icon={Home01Icon} size={14} />
        </button>
        <TipWrap tip={t('gui.skillsTools.skills.dir_up')}>
          <button
            type="button"
            className="skillsTools-proj-navbtn"
            aria-label={t('gui.skillsTools.skills.dir_up')}
            disabled={!at.parent}
            onClick={() => { if (at.parent) void store.browseProjectDir(at.parent) }}
          >
            <Icon icon={ArrowUp01Icon} size={14} />
          </button>
        </TipWrap>
        {roots.length ? (
          <button
            type="button"
            className="skillsTools-proj-navbtn"
            data-tip={t('gui.skillsTools.skills.dir_drives')}
            aria-label={t('gui.skillsTools.skills.dir_drives')}
            onClick={() => store.pickerDrives()}
          >
            <Icon icon={HardDriveIcon} size={14} />
          </button>
        ) : null}
        <input
          key={`${at.path}#${asked}`}
          ref={(el) => {
            field.current = el
            showEnd(el)
          }}
          className="skillsTools-proj-binput mono"
          type="text"
          defaultValue={at.path}
          data-tip={at.path}
          aria-label={t('gui.skillsTools.skills.dir_typed')}
          placeholder={t('gui.skillsTools.skills.dir_typed')}
          spellCheck={false}
          onKeyDown={(e) => {
            if (e.key !== 'Enter') return
            e.preventDefault()
            void store.goProjectDir(e.currentTarget.value)
          }}
        />
      </div>
      <div className="skillsTools-proj-blist">
        <ul className="skillsTools-proj-brows">
          {at.entries.map((entry) => (
            <li key={entry.path}>
              <button
                type="button"
                className={entry.ok ? 'skillsTools-proj-brow' : 'skillsTools-proj-brow skillsTools-proj-brow-off'}
                data-tip={entry.ok ? entry.path : t('gui.skillsTools.skills.dir_blocked')}
                data-tip-wrap={entry.ok ? undefined : ''}
                aria-description={entry.ok ? entry.path : t('gui.skillsTools.skills.dir_blocked')}
                onClick={() => void store.browseProjectDir(entry.path)}
              >
                <Icon icon={Folder01Icon} size={14} />
                <span className="skillsTools-proj-bname">{entry.name}</span>
              </button>
            </li>
          ))}
        </ul>
        {!at.entries.length && !loading ? <div className="skillsTools-proj-bnote">{t('gui.skillsTools.skills.dir_empty')}</div> : null}
        {loading ? <div className="skillsTools-proj-bnote">{t('gui.skillsTools.skills.dir_loading')}</div> : null}
        {err ? <div className="skillsTools-proj-berr" role="alert">{err}</div> : null}
      </div>
      <div className="skillsTools-proj-bfoot">
        <button type="button" className="skillsTools-btn skillsTools-btn-ghost" onClick={() => store.pickerBack()}>
          {t('gui.skillsTools.skills.dir_back')}
        </button>
        <TipWrap tip={at.ok ? at.path : t('gui.skillsTools.skills.dir_blocked')} wrap={!at.ok}>
          <button
            type="button"
            className="skillsTools-btn skillsTools-btn-primary"
            disabled={!at.ok || loading}
            aria-description={at.ok ? at.path : t('gui.skillsTools.skills.dir_blocked')}
            onClick={() => void store.useBrowsedProjectDir(field.current?.value)}
          >
            {t('gui.skillsTools.skills.dir_use')}
          </button>
        </TipWrap>
      </div>
    </div>
  )
}

function DrivesList({ roots, err }: {
  roots: readonly { name: string; path: string; ok: boolean }[]
  err: string
}): JSX.Element {
  return (
    <div className="skillsTools-proj-browser">
      <div className="skillsTools-proj-blist">
        <ul className="skillsTools-proj-brows">
          {roots.map((root) => (
            <li key={root.path}>
              <button
                type="button"
                className={root.ok ? 'skillsTools-proj-brow' : 'skillsTools-proj-brow skillsTools-proj-brow-off'}
                data-tip={root.ok ? root.path : t('gui.skillsTools.skills.dir_blocked')}
                data-tip-wrap={root.ok ? undefined : ''}
                aria-description={root.ok ? root.path : t('gui.skillsTools.skills.dir_blocked')}
                onClick={() => void store.browseProjectDir(root.path)}
              >
                <Icon icon={HardDriveIcon} size={14} />
                <span className="skillsTools-proj-bname">{root.name}</span>
              </button>
            </li>
          ))}
        </ul>
        {err ? <div className="skillsTools-proj-berr" role="alert">{err}</div> : null}
      </div>
      <div className="skillsTools-proj-bfoot">
        <button type="button" className="skillsTools-btn skillsTools-btn-ghost" onClick={() => store.pickerBack()}>
          {t('gui.skillsTools.skills.dir_back')}
        </button>
      </div>
    </div>
  )
}

/* Places the picker against its trigger's current rect; a window resize calls
   it again so the open listing keeps its place instead of closing. */
function placePicker(el: HTMLElement, anchor: HTMLElement): void {
  const r = anchor.getBoundingClientRect()
  const room = overlayRoom(anchor)
  const width = Math.min(320, Math.max(0, room.right - room.left))
  el.style.overflowY = 'auto'
  el.style.width = `${width}px`
  el.style.maxHeight = `${Math.max(0, room.bottom - room.top)}px`
  const height = el.offsetHeight
  const gap = 6
  const below = Math.min(room.bottom, Math.max(room.top, r.bottom + gap))
  const aboveEnd = Math.max(room.top, Math.min(room.bottom, r.top - gap))
  const spaceBelow = Math.max(0, room.bottom - below)
  const spaceAbove = Math.max(0, aboveEnd - room.top)
  const fitsBelow = height <= spaceBelow
  const up = !fitsBelow && (height <= spaceAbove || spaceAbove > spaceBelow)
  const maxHeight = Math.max(0, up ? spaceAbove : spaceBelow)
  el.style.maxHeight = `${maxHeight}px`
  const top = up ? aboveEnd - Math.min(height, spaceAbove) : below
  const left = Math.max(room.left, Math.min(r.right - width, Math.max(room.left, room.right - width)))
  el.style.position = 'fixed'
  el.style.top = `${top}px`
  el.style.left = `${left}px`
  el.style.right = 'auto'
  el.style.bottom = 'auto'
}

export function PickerPopover({ currentDir, owner, trigger }: {
  currentDir: string | null
  owner: PickerOwner
  trigger: RefObject<HTMLButtonElement | null>
}): JSX.Element | null {
  const s = store.get()
  const popRef = useRef<HTMLDivElement>(null)
  const owned = s.pickerOpen && s.pickerOwner === owner

  /* Fixed, measured and rendered out of the page: the tab panel around the
     trigger plays an entrance transform, which would make that panel the
     containing block for a fixed child and clip the popover. A modal dialog
     takes the popover instead, because the body behind it is inert. It hangs
     below its trigger when the room allows and flips above otherwise, capped
     to the space on the side it opens on and clamped inside the room. */
  useLayoutEffect(() => {
    const el = popRef.current
    const anchor = trigger.current
    if (!el || !anchor) return
    placePicker(el, anchor)
  }, [s.pickerOpen, s.pickerView, s.pickerListing, s.pickerLoading, s.pickerErr, s.pickerAsked, trigger])

  useEffect(() => {
    if (!owned) return
    const onPointer = (e: MouseEvent): void => {
      const target = e.target as Node | null
      if (!target || inScrollableTip(target)) return
      const inside = !!popRef.current?.contains(target) || !!trigger.current?.contains(target)
      if (!inside) store.closePicker()
    }
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        if (inPillLayer(e.target)) return
        e.preventDefault()
        e.stopPropagation()
        store.closePicker()
        return
      }
      const key = e.key.toLowerCase()
      if ((e.metaKey || e.ctrlKey) && (key === 'k' || key === 'f' || key === ',')) store.closePicker()
    }
    const onScroll = (e: Event): void => {
      const target = e.target as Node | null
      if (target && (popRef.current?.contains(target) || inScrollableTip(target))) return
      store.closePicker()
    }
    const onResize = (): void => {
      const el = popRef.current
      const anchor = trigger.current
      if (el && anchor) placePicker(el, anchor)
    }
    document.addEventListener('mousedown', onPointer)
    /* Window capture so a picker opened inside a dialog answers Escape before
       the dialog's own document capture handler closes it. */
    window.addEventListener('keydown', onKey, true)
    document.addEventListener('scroll', onScroll, true)
    window.addEventListener('resize', onResize)
    return () => {
      document.removeEventListener('mousedown', onPointer)
      window.removeEventListener('keydown', onKey, true)
      document.removeEventListener('scroll', onScroll, true)
      window.removeEventListener('resize', onResize)
    }
  }, [owned, trigger])
  /* A dialog the keyboard can open has to be where the keyboard goes: without
     this the focus stays on the button behind the popover and Escape closes
     something the reader never entered. The first control inside takes focus;
     the popover itself is the fallback when it holds none. The listing is a
     dependency because the browse view replaces the menu after the fetch, and
     the replaced markup took the focus with it. */
  useEffect(() => {
    if (!owned) return
    const node = popRef.current
    if (!node) return
    if (node.contains(document.activeElement)) return
    const first = node.querySelector<HTMLElement>('button:not([disabled]), input')
    ;(first ?? node).focus()
  }, [owned, s.pickerView, s.pickerListing])

  if (!owned) return null
  const recents = store.recentProjectFolders()

  return createPortal(
    <div
      ref={popRef}
      className="skillsTools-proj-pop"
      role="dialog"
      aria-label={t('gui.skillsTools.skills.project_choose')}
      tabIndex={-1}
    >
      {s.pickerView === 'browse' && s.pickerListing ? (
        <FolderBrowser at={s.pickerListing} loading={s.pickerLoading} err={s.pickerErr} asked={s.pickerAsked} />
      ) : s.pickerView === 'drives' && s.pickerListing ? (
        <DrivesList roots={s.pickerListing.roots || []} err={s.pickerErr} />
      ) : (
        <>
          {recents.length > 0 ? (
            <>
              <div className="skillsTools-proj-pop-kicker">{t('gui.skillsTools.skills.project_recent_title')}</div>
              {recents.map((item) => {
                const active = item.path === currentDir
                return (
                  <button
                    key={item.path}
                    type="button"
                    className={active ? 'skillsTools-proj-prow skillsTools-proj-prow-active' : 'skillsTools-proj-prow'}
                    onClick={() => void store.selectProjectDir(item.path)}
                  >
                    <Icon icon={Folder01Icon} size={14} />
                    <span className="skillsTools-proj-pmeta">
                      <span className="skillsTools-proj-pname-line">
                        <span className="skillsTools-proj-pname">{item.name}</span>
                        {item.current ? <Pill tone="teal">{t('gui.skillsTools.skills.project_current')}</Pill> : null}
                      </span>
                      <span className="skillsTools-proj-ppath mono">{item.path}</span>
                    </span>
                    {active ? <Icon icon={Tick01Icon} size={14} /> : null}
                  </button>
                )
              })}
              <div className="skillsTools-proj-hr" />
            </>
          ) : null}
          <button
            type="button"
            className="skillsTools-proj-prow skillsTools-proj-choose"
            disabled={s.pickerPicking}
            onClick={() => void store.chooseProjectFolder(owner)}
          >
            <Icon icon={Folder01Icon} size={14} />
            <span>{t(store.nativeFolderPick() ? 'gui.skillsTools.skills.project_browse' : 'gui.skillsTools.skills.dir_open_remote')}</span>
          </button>
          {s.pickerErr ? <div className="skillsTools-proj-berr" role="alert">{s.pickerErr}</div> : null}
        </>
      )}
    </div>,
    trigger.current?.closest('dialog[open]') ?? document.body,
  )
}

export function ProjectContextBar(): JSX.Element {
  const s = store.get()
  const trigger = useRef<HTMLButtonElement>(null)
  const dir = s.projectDir || ''
  const name = store.folderBaseName(dir)
  const isCurrent = dir === store.activeSessionWorkdir()
  const enabled = s.projectInfo ? s.projectInfo.enabled : s.snap.projectSkillsOn !== false

  return (
    <div className="skillsTools-proj-bar">
      <div className="skillsTools-proj-left">
        <IconTile tone="teal" size="sm">
          <Icon icon={Folder01Icon} size={15} />
        </IconTile>
        <div className="skillsTools-proj-info">
          <div className="skillsTools-proj-name-row">
            <span className="skillsTools-proj-name">{name}</span>
            <Pill tone="mono">.agents/skills</Pill>
            {isCurrent ? <Pill tone="teal">{t('gui.skillsTools.skills.project_current')}</Pill> : null}
          </div>
          <div className="skillsTools-proj-path mono" data-tip={dir} aria-description={dir}>{dir}</div>
        </div>
      </div>

      <div className="skillsTools-proj-right">
        <div className="skillsTools-proj-toggle">
          <span className="skillsTools-proj-toggle-lbl">
            <span>{t('gui.skillsTools.skills.project_switch')}</span>
            <span className="skillsTools-proj-toggle-hint">{t('gui.skillsTools.skills.project_switch_scope')}</span>
          </span>
          <Switch
            on={enabled}
            label={t('gui.skillsTools.skills.project_switch')}
            hint={t('gui.skillsTools.skills.project_switch_scope')}
            onChange={(next) => void store.toggleProjectSkillsEnabled(next)}
          />
        </div>
        <div className="skillsTools-proj-picker">
          <button
            ref={trigger}
            type="button"
            className="skillsTools-btn"
            aria-expanded={s.pickerOpen && s.pickerOwner === 'all'}
            aria-haspopup="dialog"
            onClick={() => store.togglePicker('all')}
          >
            <Icon icon={Folder01Icon} size={14} />
            <span>{t('gui.skillsTools.skills.project_change')}</span>
            <Icon icon={ArrowDown01Icon} size={13} />
          </button>
          <PickerPopover currentDir={dir} owner="all" trigger={trigger} />
        </div>
      </div>
    </div>
  )
}

export function ProjectEmptyCard(): JSX.Element {
  const s = store.get()
  const trigger = useRef<HTMLButtonElement>(null)
  const recents = store.recentProjectFolders()

  return (
    <div className="skillsTools-proj-empty">
      <IconTile tone="teal" size="lg">
        <Icon icon={Folder01Icon} size={20} />
      </IconTile>
      <div className="skillsTools-proj-empty-t">{t('gui.skillsTools.skills.project_empty_title')}</div>
      <div className="skillsTools-proj-empty-s">{t('gui.skillsTools.skills.project_empty_desc')}</div>
      <div className="skillsTools-proj-picker skillsTools-proj-empty-act">
        <button
          ref={trigger}
          type="button"
          className="skillsTools-btn skillsTools-btn-primary"
          disabled={s.pickerPicking}
          onClick={() => void store.chooseProjectFolder('all')}
        >
          <Icon icon={Folder01Icon} size={14} />
          <span>{t('gui.skillsTools.skills.project_choose')}</span>
        </button>
        <PickerPopover currentDir={null} owner="all" trigger={trigger} />
      </div>
      {recents.length > 0 ? (
        <div className="skillsTools-proj-recents">
          <span className="skillsTools-proj-recents-lbl">{t('gui.skillsTools.skills.project_recent')}</span>
          {recents.slice(0, 3).map((item) => (
            <button
              key={item.path}
              type="button"
              className="skillsTools-proj-chip"
              data-tip={item.path}
              aria-description={item.path}
              onClick={() => void store.selectProjectDir(item.path)}
            >
              <Icon icon={Folder01Icon} size={13} />
              <span>{item.name}</span>
            </button>
          ))}
        </div>
      ) : null}
    </div>
  )
}
