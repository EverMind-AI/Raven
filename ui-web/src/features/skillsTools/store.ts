/* State and actions for the Skills & Tools module page.
 *
 * Holds the active capability tab, filter/search controls, cached snapshot,
 * project-scoped skills discovery state and directory picker, agent-plugin
 * packages, and the centered `#detail` modal state. Uses makeStore so React
 * subscriptions stay synchronous and outside callers share one source of truth.
 */
import { t } from '../../i18n/t'
import { current as sessionCurrent } from '../../lib/session'
import { servesFolderDialog } from '../../rpc/capabilities'
import * as detail from '../../state/detail'
import * as page from '../../state/page'
import { rows as sessionRows, sess } from '../../state/session/rows'
import { ds } from '../../state/sources'
import { makeStore } from '../../state/store'
import { show as toast } from '../../state/toast'
import { fmtBytes } from './hub'

import type { HubCopies, HubSort } from './hub'
import type {
  AgentPluginList,
  DetailTarget,
  DirListing,
  HubDetail,
  HubInstallResult,
  HubItem,
  HubScope,
  HubStats,
  McpDetail,
  ProjectSkillsInfo,
  SettingsSnapshot,
  SkillDetail,
  SkillScopeFilter,
  SkillsToolsSource,
  SkillsToolsTab,
  SkillsView,
} from './types'

export const TABS: readonly SkillsToolsTab[] = ['skills', 'tools', 'mcp', 'plugins']

const PROJECT_DIR_STORAGE = 'raven.skillsTools.projectDir'
const RECENT_PROJECTS_MAX = 6

export interface RecentProjectFolder {
  path: string
  name: string
  current: boolean
}

export type PickerOwner = 'all' | 'install'

export interface SkillsToolsState {
  tab: SkillsToolsTab
  snap: SettingsSnapshot
  loaded: boolean
  epoch: number
  err: string
  busy: string[]
  skq: string
  skillFilter: SkillScopeFilter
  toolGroup: string
  toolQ: string
  modal: DetailTarget | null
  skillDetail: SkillDetail | null
  mcpDetail: McpDetail | null
  pkgs: AgentPluginList | null
  projectDir: string | null
  projectInfo: ProjectSkillsInfo | null
  projectLoading: boolean
  projectErr: string
  /* A gateway that answers `project_list` with an unknown action predates the
     project section; the page then hides it rather than drawing that error. */
  projectUnsupported: boolean
  pickerOpen: boolean
  /* Which mounted picker owns the open state: the All tabpanel and the hub
     install dialog both keep one mounted. */
  pickerOwner: PickerOwner | null
  pickerView: 'menu' | 'browse' | 'drives'
  pickerListing: DirListing | null
  pickerLoading: boolean
  pickerPicking: boolean
  pickerAsked: number
  pickerErr: string
  /* Which half of the Skills tab is showing: the installed list or the market. */
  view: SkillsView
  hubQ: string
  hubCat: string
  hubSort: HubSort
  hubItems: HubItem[]
  hubTotal: number
  hubPage: number
  hubBase: string
  hubLoading: boolean
  hubMore: boolean
  hubLoaded: boolean
  hubErr: string
  hubStats: HubStats | null
  hubDetailId: string
  hubDetail: HubDetail | null
  hubInstallId: string
  hubInstallErr: string
  hubInstallConflict: boolean
  hubScope: HubScope
  hubOverwrite: boolean
  hubEnable: boolean
}

const emptySnap = (): SettingsSnapshot => ({
  raw: {},
  configPath: '~/.raven/config.json',
  skillHub: { on: false },
  projectSkillsOn: true,
  pictureSearch: { vendor: '', ready: false, fallback: false },
  contextWindowTokens: null,
  everos: null,
  everosCloud: null,
  providers: [],
  curProvider: '',
  model: '',
  tools: [],
  skills: [],
  mcp: [],
})

const initial = (): SkillsToolsState => ({
  tab: 'skills',
  snap: emptySnap(),
  loaded: false,
  epoch: 0,
  err: '',
  busy: [],
  skq: '',
  skillFilter: 'all',
  toolGroup: 'all',
  toolQ: '',
  modal: null,
  skillDetail: null,
  mcpDetail: null,
  pkgs: null,
  projectDir: null,
  projectInfo: null,
  projectLoading: false,
  projectErr: '',
  projectUnsupported: false,
  pickerOpen: false,
  pickerOwner: null,
  pickerView: 'menu',
  pickerListing: null,
  pickerLoading: false,
  pickerPicking: false,
  pickerAsked: 0,
  pickerErr: '',
  view: 'all',
  hubQ: '',
  hubCat: '',
  hubSort: 'rank',
  hubItems: [],
  hubTotal: 0,
  hubPage: 1,
  hubBase: '',
  hubLoading: false,
  hubMore: false,
  hubLoaded: false,
  hubErr: '',
  hubStats: null,
  hubDetailId: '',
  hubDetail: null,
  hubInstallId: '',
  hubInstallErr: '',
  hubInstallConflict: false,
  hubScope: 'global',
  hubOverwrite: false,
  hubEnable: true,
})

const store = makeStore<SkillsToolsState>(initial())

export const { get, subscribe } = store

export function set(patch: Partial<SkillsToolsState>): void {
  store.set((prev) => ({ ...prev, ...patch }))
}

export const source = (): SkillsToolsSource => ds('skillsTools')

export function folderBaseName(path: string): string {
  const clean = path.replace(/[\\/]+$/, '')
  if (!clean) return path
  const parts = clean.split(/[\\/]/)
  return parts[parts.length - 1] || clean
}

function readStoredProjectDir(): string | null {
  try {
    const saved = window.localStorage?.getItem(PROJECT_DIR_STORAGE)?.trim()
    return saved || null
  } catch {
    return null
  }
}

function writeStoredProjectDir(dir: string | null): void {
  try {
    if (dir) window.localStorage?.setItem(PROJECT_DIR_STORAGE, dir)
    else window.localStorage?.removeItem(PROJECT_DIR_STORAGE)
  } catch {
    /* private mode or unavailable storage */
  }
}

export function activeSessionWorkdir(): string | null {
  try {
    const sid = sessionCurrent()
    const row = sid ? sess(sid) : undefined
    const wd = row?.workdir?.trim()
    return wd || null
  } catch {
    return null
  }
}

export function recentProjectFolders(): RecentProjectFolder[] {
  const curWd = activeSessionWorkdir()
  const seen = new Set<string>()
  const out: RecentProjectFolder[] = []
  const add = (path: string | null | undefined): void => {
    const clean = (path || '').trim()
    if (!clean || seen.has(clean)) return
    seen.add(clean)
    out.push({ path: clean, name: folderBaseName(clean), current: clean === curWd })
  }
  add(curWd)
  let list: ReturnType<typeof sessionRows> = []
  try {
    list = sessionRows()
  } catch {
    return out
  }
  for (const row of list) {
    if (out.length >= RECENT_PROJECTS_MAX) break
    add(row.workdir)
  }
  return out
}

export function nativeFolderPick(): boolean {
  return servesFolderDialog()
}

type AskInChat = (text: string) => void
let askInChat: AskInChat | null = null

export function lendAskInChat(fn: AskInChat | null): void {
  askInChat = fn
}

export function addInChat(text: string): void {
  askInChat?.(text)
}

type OpenProvider = (slug?: string) => void
let openProviderFn: OpenProvider | null = null

export function lendOpenProvider(fn: OpenProvider | null): void {
  openProviderFn = fn
}

export function openProvider(slug?: string): void {
  openProviderFn?.(slug)
}

const sameSnap = (a: SettingsSnapshot, b: SettingsSnapshot): boolean => {
  try {
    return JSON.stringify(a) === JSON.stringify(b)
  } catch {
    return false
  }
}

let loading: Promise<void> | null = null

export async function refresh(): Promise<void> {
  if (loading) return loading
  loading = (async () => {
    try {
      const snap = await source().load()
      const cur = get()
      if (cur.loaded && sameSnap(cur.snap, snap)) return
      set({ snap, loaded: true, epoch: cur.epoch + 1 })
    } catch (e) {
      toast(t('gui.op.load_failed', { detail: (e as Error).message || String(e) }))
    } finally {
      loading = null
    }
  })()
  return loading
}

let refreshTimer: ReturnType<typeof setTimeout> | null = null
export const REFRESH_SOON_MS = 300

export function refreshSoon(): void {
  if (page.get() !== 'skillsToolsPage' || !get().loaded) return
  if (refreshTimer) clearTimeout(refreshTimer)
  refreshTimer = setTimeout(() => {
    refreshTimer = null
    void refresh()
    const dir = get().projectDir
    if (dir) void loadProjectSkills(dir)
  }, REFRESH_SOON_MS)
}

let projectEpoch = 0

export async function loadProjectSkills(dir: string): Promise<void> {
  const fetcher = source().projectSkills
  if (!fetcher) {
    set({ projectDir: dir, projectInfo: null, projectLoading: false, projectErr: '' })
    return
  }
  const epoch = ++projectEpoch
  set({ projectDir: dir, projectLoading: true, projectErr: '' })
  try {
    const info = await fetcher(dir)
    if (epoch !== projectEpoch) return
    set({ projectDir: info.projectDir || dir, projectInfo: info, projectLoading: false, projectErr: '' })
  } catch (e) {
    if (epoch !== projectEpoch) return
    const msg = (e as { data?: { detail?: string }; message?: string })?.data?.detail
      || (e as Error)?.message
      || String(e)
    /* One older gateway answers `unknown skills action` for a method it never
       knew. That is a page talking to the wrong server, not a folder the
       reader picked wrong, so the section leaves quietly instead of drawing
       the raw error. */
    if (/unknown skills action/i.test(msg)) {
      set({ projectInfo: null, projectLoading: false, projectErr: '', projectUnsupported: true })
      return
    }
    set({ projectInfo: null, projectLoading: false, projectErr: msg })
  }
}

export async function selectProjectDir(dir: string | null): Promise<void> {
  const clean = dir?.trim() || null
  writeStoredProjectDir(clean)
  set({ pickerOpen: false, pickerOwner: null, pickerView: 'menu', pickerErr: '' })
  if (!clean) {
    projectEpoch += 1
    set({ projectDir: null, projectInfo: null, projectLoading: false, projectErr: '' })
    return
  }
  await loadProjectSkills(clean)
}

export async function toggleProjectSkillsEnabled(on: boolean): Promise<void> {
  const ok = await write('skillForge.projectSkills.enabled', on, { remount: false })
  if (ok) {
    const cur = get()
    if (cur.projectInfo) set({ projectInfo: { ...cur.projectInfo, enabled: on } })
  }
}

export function togglePicker(owner: PickerOwner = 'all'): void {
  const cur = get()
  if (cur.pickerOpen && cur.pickerOwner === owner) {
    set({ pickerOpen: false, pickerOwner: null, pickerView: 'menu', pickerErr: '' })
  } else {
    set({ pickerOpen: true, pickerOwner: owner, pickerView: 'menu', pickerErr: '' })
  }
}

export function closePicker(): void {
  if (!get().pickerOpen) return
  set({ pickerOpen: false, pickerOwner: null, pickerView: 'menu', pickerErr: '' })
}

export async function browseProjectDir(
  path?: string,
  owner: PickerOwner = get().pickerOwner ?? 'all',
): Promise<void> {
  const listDirs = source().listDirs
  if (!listDirs) {
    set({ pickerErr: t('gui.skillsTools.skills.project_browse_unavailable') })
    return
  }
  set({ pickerOpen: true, pickerOwner: owner, pickerView: 'browse', pickerLoading: true, pickerErr: '' })
  try {
    const listing = await listDirs(path)
    set({ pickerListing: listing, pickerLoading: false, pickerAsked: get().pickerAsked + 1, pickerErr: '' })
  } catch (e) {
    const msg = (e as { data?: { detail?: string }; message?: string })?.data?.detail
      || (e as Error)?.message
      || String(e)
    set({ pickerLoading: false, pickerAsked: get().pickerAsked + 1, pickerErr: msg })
  }
}

export async function chooseProjectFolder(
  owner: PickerOwner = get().pickerOwner ?? 'all',
): Promise<void> {
  if (nativeFolderPick() && source().pickDir) {
    if (get().pickerPicking) return
    set({ pickerPicking: true, pickerErr: '' })
    try {
      const picked = await source().pickDir!()
      set({ pickerPicking: false })
      if (!picked || !picked.path) return
      if (!picked.ok) {
        set({ pickerErr: t('gui.skillsTools.skills.dir_blocked') })
        return
      }
      await selectProjectDir(picked.path)
      return
    } catch {
      set({ pickerPicking: false })
    }
  }
  await browseProjectDir(get().projectDir || undefined, owner)
}

export async function goProjectDir(typed: string): Promise<void> {
  const clean = typed.trim()
  if (!clean) return
  await browseProjectDir(clean)
}

export async function useBrowsedProjectDir(typed?: string): Promise<void> {
  const cur = get().pickerListing
  const clean = typed?.trim()
  if (clean && cur && clean !== cur.path) {
    await browseProjectDir(clean)
    const after = get().pickerListing
    if (after && after.path === clean && after.ok) {
      await selectProjectDir(after.path)
    }
    return
  }
  if (cur && cur.ok) await selectProjectDir(cur.path)
}

export function pickerBack(): void {
  const cur = get()
  if (cur.pickerView === 'drives') {
    set({ pickerView: 'browse', pickerErr: '' })
    return
  }
  set({ pickerView: 'menu', pickerErr: '' })
}

export function pickerDrives(): void {
  set({ pickerView: 'drives', pickerErr: '' })
}

export async function open(tab?: SkillsToolsTab): Promise<void> {
  if (tab) set({ tab, err: '' })
  page.show('skillsToolsPage')
  const curDir = get().projectDir ?? readStoredProjectDir() ?? activeSessionWorkdir()
  const jobs: Promise<void>[] = [refresh(), pkgsLoad()]
  if (curDir) jobs.push(loadProjectSkills(curDir))
  await Promise.all(jobs)
}

export function close(): void {
  closePicker()
  page.show(null)
}

export function setTab(tab: SkillsToolsTab): void {
  if (get().modal) detail.close()
  closePicker()
  set({ tab, err: '' })
  if (tab === 'plugins' && get().pkgs === null) void pkgsLoad()
}

export function detailHost(): HTMLDivElement {
  return detail.host('skillsTools')
}

export async function openSkill(name: string, projectDir?: string): Promise<void> {
  closePicker()
  set({ modal: { kind: 'skill', name, ...(projectDir ? { projectDir } : {}) }, skillDetail: null, err: '' })
  detail.open('skillsTools', { fill: true })
  try {
    const info = await source().inspectSkill(name, projectDir)
    const cur = get().modal
    if (cur?.kind === 'skill' && cur.name === name && cur.projectDir === projectDir) {
      set({ skillDetail: info })
    }
  } catch {
    /* toasted by the source; modal stays on its skeleton */
  }
}

export async function toggleSkillBlocked(name: string, blocked: boolean): Promise<boolean> {
  const ok = await run(`block:${name}`, () => source().blockSkill(name, blocked), { remount: false })
  /* The blocklist is matched by the server's casefold, which is not a fold this
     page can reproduce: `STRASSE` hides a row drawn as `Straße` there, while
     `"Straße".toLowerCase()` is still `straße`. So the rows are read back
     instead of patched here, and `loadProjectSkills` keeps the epoch that
     drops an answer to an older flip. */
  const dir = get().projectDir
  if (ok && dir) await loadProjectSkills(dir)
  return ok
}

export function openTool(id: string): void {
  closePicker()
  set({ modal: { kind: 'tool', id }, err: '' })
  detail.open('skillsTools')
}

export async function openMcp(name: string): Promise<void> {
  closePicker()
  set({ modal: { kind: 'mcp', name }, mcpDetail: null, err: '' })
  detail.open('skillsTools', { fill: true })
  try {
    const info = await source().serverDetail(name)
    const cur = get().modal
    if (cur?.kind === 'mcp' && cur.name === name) set({ mcpDetail: info })
  } catch {
    const cur = get().modal
    if (cur?.kind === 'mcp' && cur.name === name) set({ mcpDetail: { known: false, fields: [], tools: [] } })
  }
}

export function openPlugin(name: string): void {
  closePicker()
  set({ modal: { kind: 'plugin', name }, err: '' })
  detail.open('skillsTools')
}

export function closeDetail(): void {
  detail.close()
}

function dismissed(): void {
  if (!get().modal) return
  const gen = detail.get().gen
  detail.dropAfterFade(
    () => set({ modal: null, skillDetail: null, mcpDetail: null, err: '' }),
    () => detail.get().gen !== gen,
  )
}
detail.onClose('skillsTools', dismissed)

export async function run(
  key: string,
  work: () => Promise<SettingsSnapshot | void>,
  opts?: { remount?: boolean },
): Promise<boolean> {
  set({ busy: [...get().busy, key], err: '' })
  try {
    const snap = await work()
    if (snap) set({ snap, epoch: opts?.remount === false ? get().epoch : get().epoch + 1 })
    return true
  } catch (e) {
    if (!(e as { handled?: boolean }).handled) {
      toast(t('gui.plug.op_failed', { err: (e as Error).message || String(e) }))
    }
    return false
  } finally {
    set({ busy: get().busy.filter((k) => k !== key) })
  }
}

export const write = (key: string, value: unknown, opts?: { remount?: boolean }): Promise<boolean> =>
  run(`set:${key}`, () => source().set(key, value), opts)

export const isBusy = (key: string): boolean => get().busy.includes(key)

export function refuse(msg: string): void {
  set({ err: msg })
}

let pkgsLoading: Promise<void> | null = null
let pkgsEpoch = 0

/* A write's answer is newer than any package read already in flight. */
export function syncPkgs(pkgs: AgentPluginList): void {
  pkgsEpoch += 1
  set({ pkgs })
}

export function pkgsLoad(): Promise<void> {
  if (pkgsLoading) return pkgsLoading
  const epoch = ++pkgsEpoch
  const loading = (async () => {
    try {
      const pkgs = await source().agentPlugins()
      if (epoch === pkgsEpoch) set({ pkgs })
    } catch (e) {
      if (epoch === pkgsEpoch) {
        toast(t('gui.op.load_failed', { detail: (e as Error).message || String(e) }))
        set({ pkgs: { packages: [], problems: [] } })
      }
    }
  })()
  pkgsLoading = loading
  void loading.then(() => {
    if (pkgsLoading === loading) pkgsLoading = null
  })
  return loading
}



/* ---------------------------------------------------------------------------
 * The Skillhub market: the shelf, its detail, and installing from it
 * ------------------------------------------------------------------------- */

export const HUB_PAGE = 8
export const HUB_QUERY_DELAY_MS = 280

let hubEpoch = 0
let hubStatsEpoch = 0
let hubTimer: ReturnType<typeof setTimeout> | null = null
let hubDetailEpoch = 0

const errorText = (e: unknown): string =>
  (e as { data?: { detail?: string }; message?: string })?.data?.detail
  || (e as Error)?.message
  || String(e)

export function setView(view: SkillsView): void {
  if (get().view === view) return
  closePicker()
  set({
    view,
    hubDetailId: '',
    hubDetail: null,
    hubInstallId: '',
    hubInstallErr: '',
    hubInstallConflict: false,
    hubOverwrite: false,
    hubEnable: true,
  })
  if (view !== 'hub') return
  if (!get().hubLoaded) void hubLoad()
  else void hubStatsLoad()
}

function invalidateShelf(): void {
  if (hubTimer) clearTimeout(hubTimer)
  hubTimer = null
  hubEpoch += 1
  closeHubDetail()
  set({ hubLoaded: false, hubLoading: false, hubItems: [], hubPage: 1, hubMore: false, hubTotal: 0, hubErr: '' })
}

export async function uninstallSkill(name: string): Promise<boolean> {
  const ok = await run(`uninstall:${name}`, () => source().uninstallSkill(name))
  if (ok) {
    invalidateShelf()
    if (get().view === 'hub') void hubLoad()
  }
  return ok
}

export async function hubLoad(more = false): Promise<void> {
  const cur = get()
  /* Only a second page waits: the rows already fetched are still on screen,
     and asking for the same page twice would duplicate them. A fresh search
     -- a new query, a new category, a retry -- supersedes the one in flight
     instead, and the epoch below drops the answer it was owed. */
  if (more && cur.hubLoading) return
  const page = more ? cur.hubPage + 1 : 1
  const epoch = ++hubEpoch
  set({
    hubLoading: true,
    hubErr: '',
    ...(more ? {} : { hubItems: [], hubPage: 1, hubMore: false }),
  })
  try {
    const answer = await source().hubSearch({
      query: cur.hubQ.trim(),
      category: cur.hubCat,
      page,
      limit: HUB_PAGE,
    })
    if (epoch !== hubEpoch) return
    const items = more ? [...get().hubItems, ...answer.items] : answer.items
    const total = answer.total || items.length
    set({
      hubItems: items,
      hubTotal: total,
      hubPage: page,
      hubBase: answer.base_url || '',
      hubMore: items.length < total,
      hubLoading: false,
      hubLoaded: true,
      hubErr: '',
    })
  } catch (e) {
    if (epoch !== hubEpoch) return
    set({ hubLoading: false, hubLoaded: true, hubErr: errorText(e) })
  }
  await hubStatsLoad()
}

export function hubQuery(q: string): void {
  set({ hubQ: q })
  if (hubTimer) clearTimeout(hubTimer)
  hubTimer = setTimeout(() => {
    hubTimer = null
    void hubLoad()
  }, HUB_QUERY_DELAY_MS)
}

export function hubCategory(category: string): void {
  set({ hubCat: category })
  void hubLoad()
}

export function hubSortBy(sort: HubSort): void {
  set({ hubSort: sort })
}

export function hubReset(): void {
  if (hubTimer) clearTimeout(hubTimer)
  hubTimer = null
  set({ hubQ: '', hubCat: '' })
  void hubLoad()
}

export async function hubStatsLoad(): Promise<void> {
  const epoch = ++hubStatsEpoch
  try {
    const stats = await source().hubStats()
    if (epoch === hubStatsEpoch) set({ hubStats: stats })
  } catch {
    /* The counts decorate the routing box; a gateway that cannot answer them
       leaves the box without numbers rather than failing the shelf. */
  }
}

export async function openHubDetail(id: string): Promise<void> {
  const epoch = ++hubDetailEpoch
  set({ hubDetailId: id, hubDetail: null })
  try {
    const info = await source().hubDetail(id)
    if (epoch === hubDetailEpoch) set({ hubDetail: info })
  } catch (e) {
    if (epoch !== hubDetailEpoch) return
    set({ hubDetailId: '', hubDetail: null })
    toast(t('gui.op.load_failed', { detail: errorText(e) }))
  }
}

export function closeHubDetail(): void {
  hubDetailEpoch += 1
  set({ hubDetailId: '', hubDetail: null })
}

export function openHubInstall(id: string, scope?: HubScope): void {
  const cur = get()
  const wanted = scope ?? cur.hubScope
  closePicker()
  set({
    hubInstallId: id,
    /* The detail itself stays: an install opened from the detail dialog has
       no card row to read its fields from, so the dialog reads the entry it
       was opened from. */
    hubDetailId: '',
    hubOverwrite: false,
    hubEnable: true,
    hubInstallErr: '',
    hubInstallConflict: false,
    /* Project stays the remembered choice only while a directory is chosen:
       without one the control is disabled, so a remembered Project would open
       a dialog whose own button cannot be pressed. */
    hubScope: wanted === 'project' && cur.projectDir ? 'project' : 'global',
  })
}

export function closeHubInstall(): void {
  closePicker()
  set({ hubInstallId: '', hubInstallErr: '', hubInstallConflict: false, hubOverwrite: false, hubEnable: true })
}

export function chooseHubScope(scope: HubScope): void {
  set({ hubScope: scope, hubOverwrite: false, hubInstallConflict: false })
}

export function setHubOverwrite(on: boolean): void {
  set({ hubOverwrite: on })
}

export function setHubEnable(on: boolean): void {
  set({ hubEnable: on })
}

async function afterHubWrite(reloadShelf = false): Promise<void> {
  const shelf = reloadShelf ? hubLoad() : null
  await refresh()
  const dir = get().projectDir
  if (dir) await loadProjectSkills(dir)
  if (shelf) await shelf
  else void hubStatsLoad()
}

function installedToast(out: HubInstallResult): string {
  const scope = t(out.scope === 'project' ? 'gui.skillsTools.hub.scope_project' : 'gui.skillsTools.hub.scope_global')
  const parts = [t('gui.skillsTools.hub.toast_installed', { scope, path: out.path })]
  if (out.replaced) parts.push(t('gui.skillsTools.hub.toast_replaced'))
  if (out.skipped.length) {
    parts.push(t('gui.skillsTools.hub.toast_skipped', {
      count: out.skipped.length,
      names: out.skipped.slice(0, 3).join(', '),
    }))
  }
  parts.push(t('gui.skillsTools.hub.toast_size', { size: fmtBytes(out.size_bytes) }))
  return parts.join(' · ')
}

/* Installation identifies the entry, so it can keep the loaded pages. */
function patchHubItem(id: string, patch: Partial<HubItem>): void {
  const cur = get()
  set({
    hubItems: cur.hubItems.map((i) => (i.id === id ? { ...i, ...patch } : i)),
    hubDetail: cur.hubDetail && cur.hubDetail.id === id ? { ...cur.hubDetail, ...patch } : cur.hubDetail,
  })
}

/* Overwriting a directory transfers it from its previous owner. */
function clearHubInstalled(name: string, exceptId = ''): void {
  if (!name) return
  const cur = get()
  const matches = (i: { id: string; name: string; installed_name: string }): boolean =>
    i.id !== exceptId && (i.installed_name === name || i.name === name)
  set({
    hubItems: cur.hubItems.map((i) => (matches(i) ? { ...i, installed: false, installed_name: '' } : i)),
    hubDetail: cur.hubDetail && matches(cur.hubDetail)
      ? { ...cur.hubDetail, installed: false, installed_name: '' }
      : cur.hubDetail,
  })
}

async function installedBlockName(
  item: HubItem,
  scope: HubScope,
  projectDir: string | null,
  out: HubInstallResult,
): Promise<string> {
  if (out.skill_name) return out.skill_name
  await refresh()
  if (scope === 'project' && projectDir) await loadProjectSkills(projectDir)
  const cur = get()
  const rows = scope === 'project' ? cur.projectInfo?.skills ?? [] : cur.snap.skills
  const row = rows.find((r) => r.hub && r.hub_id !== '' && (r.hub_id === item.id || r.hub_id === item.skill_id))
  return row?.name || out.name
}

export async function installHubSkill(enable = true): Promise<boolean> {
  const cur = get()
  const item = cur.hubItems.find((i) => i.id === cur.hubInstallId)
    || (cur.hubDetail && cur.hubDetail.id === cur.hubInstallId ? cur.hubDetail : null)
  if (!item) return false
  if (cur.hubScope === 'project' && !cur.projectDir) return false
  const key = `hub:install:${item.id}`
  set({ busy: [...get().busy, key], err: '', hubInstallErr: '' })
  try {
    const out = await source().hubInstall({
      id: item.id,
      scope: cur.hubScope,
      ...(cur.hubScope === 'project' && cur.projectDir ? { projectDir: cur.projectDir } : {}),
      ...(cur.hubOverwrite ? { overwrite: true } : {}),
    })
    set({ hubInstallId: '', hubInstallErr: '', hubInstallConflict: false, hubOverwrite: false, hubEnable: true })
    if (cur.hubScope === 'global') {
      clearHubInstalled(out.name, item.id)
      patchHubItem(item.id, { installed: true, installed_name: out.name })
    }
    /* "Enable after install" sets the operator blocklist outright: off leaves
       the skill on disk and out of reach until the switch on its card is
       thrown, and on clears a name an earlier block left on the list. */
    const block = source().blockSkill(await installedBlockName(item, cur.hubScope, cur.projectDir, out), !enable)
    toast(installedToast(out))
    await block
    await afterHubWrite()
    return true
  } catch (e) {
    if (!(e as { handled?: boolean }).handled) {
      const msg = t('gui.plug.op_failed', { err: errorText(e) })
      if (get().hubInstallId) {
        const conflict = (e as { data?: { conflict?: unknown } }).data?.conflict === true
        set(conflict ? { hubInstallErr: msg, hubInstallConflict: true } : { hubInstallErr: msg })
      } else toast(msg)
    }
    return false
  } finally {
    set({ busy: get().busy.filter((k) => k !== key) })
  }
}

export async function removeHubSkill(item: HubItem, copies: HubCopies): Promise<boolean> {
  const cur = get()
  const key = `hub:remove:${item.id}`
  const gone: string[] = []
  let removedGlobal = false
  set({ busy: [...get().busy, key], err: '' })
  try {
    if (copies.global) {
      const removed = item.installed_name || item.name
      await source().hubRemove({ name: removed, scope: 'global' })
      removedGlobal = true
      invalidateShelf()
    }
    if (copies.project && cur.projectDir) {
      await source().hubRemove({
        name: copies.projectName || item.name,
        scope: 'project',
        projectDir: cur.projectDir,
      })
      gone.push(t('gui.skillsTools.hub.scope_project'))
    }
    await afterHubWrite(removedGlobal)
    /* A name-only removal may have deleted a different entry's cached bundle. */
    if (removedGlobal && get().hubItems.find((i) => i.id === item.id)?.installed === false) {
      gone.unshift(t('gui.skillsTools.hub.scope_global'))
    }
    if (gone.length) {
      toast(t('gui.skillsTools.hub.toast_removed', { name: item.name, scopes: gone.join(' + ') }))
    }
    return gone.length > 0
  } catch (e) {
    if (removedGlobal) await afterHubWrite(true)
    if (!(e as { handled?: boolean }).handled) {
      toast(t('gui.plug.op_failed', { err: errorText(e) }))
    }
    return false
  } finally {
    set({ busy: get().busy.filter((k) => k !== key) })
  }
}

export function _resetForTests(): void {
  if (refreshTimer) clearTimeout(refreshTimer)
  refreshTimer = null
  if (hubTimer) clearTimeout(hubTimer)
  hubTimer = null
  hubEpoch += 1
  hubStatsEpoch += 1
  hubDetailEpoch += 1
  loading = null
  pkgsLoading = null
  pkgsEpoch += 1
  projectEpoch += 1
  askInChat = null
  openProviderFn = null
  writeStoredProjectDir(null)
  store._resetForTests()
  store.set(initial())
}
