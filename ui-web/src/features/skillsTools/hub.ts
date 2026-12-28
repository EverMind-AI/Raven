/* Pure helpers for the Skillhub shelf: how a page of hub rows is sorted, how
 * the copies already on this machine are read off the page's own lists, and
 * how a name clash at the install target is told from an upgrade.
 */
import { hostPlatform } from '../../lib/platform'

import type { HubItem, HubScope, ProjectSkillRow, SkillRow } from './types'

export type HubSort = 'rank' | 'score' | 'installs'

export const HUB_SORTS: readonly HubSort[] = ['rank', 'score', 'installs']

export const HUB_CATEGORIES: readonly string[] = [
  'AI-ML',
  'AUTH',
  'COMMS',
  'DATA',
  'DEV',
  'DEVOPS-INFRA',
  'DOC-PROC',
  'FRONTEND-UI',
  'META',
  'MULTIMEDIA',
  'OTHER',
  'PRODUCTIVITY',
  'SECURITY',
  'TESTING',
  'WORKFLOW',
  'WRITING',
]

/* The directory a skill lives in. `project_list` names the skill's SKILL.md,
   so the directory is that file's parent; a path that already names a
   directory is its own answer. */
export const skillDirName = (path: string): string => {
  const parts = path.replace(/[\\/]+$/, '').split(/[\\/]/).filter(Boolean)
  const last = parts[parts.length - 1] || ''
  return last === 'SKILL.md' && parts.length > 1 ? parts[parts.length - 2] || '' : last
}

const HUB_NAME_CHAR = /[\p{L}\p{N}_.-]/u
const normalizePath = (path: string): string => path.replace(/\\/g, '/').replace(/\/+$/, '')
/* NTFS resolves names case-insensitively; POSIX hosts stay exact. */
const foldName = (value: string): string => (hostPlatform() === 'windows' ? value.toLowerCase() : value)
const sameName = (a: string, b: string): boolean => foldName(a) === foldName(b)

/* Mirror the server's install-directory sanitiser so a hand-written copy at the
   target directory is recognised as a conflict. */
export const hubDirName = (name: string): string => {
  const cleaned = Array.from(name.trim()).filter((ch) => HUB_NAME_CHAR.test(ch)).join('').replace(/^\.+/, '')
  return Array.from(cleaned || 'skill').slice(0, 80).join('')
}

const projectSkillRoot = (projectDir: string | null | undefined): string => {
  const dir = (projectDir || '').trim()
  return dir ? `${normalizePath(dir)}/.agents/skills` : ''
}

const inProjectSkillRoot = (path: string, root: string): boolean => {
  if (!root) return false
  const dir = foldName(normalizePath(root))
  return foldName(normalizePath(path)).startsWith(`${dir}/`)
}

export const fmtCount = (n: number): string => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n))

export const fmtBytes = (n: number): string => {
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`
  if (n >= 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${n} B`
}

/* The hub ranks a page by relevance and ignores sort params, so the other two
   orders are this page's own: quality score, then install count. */
export function hubSorted(items: readonly HubItem[], sort: HubSort): HubItem[] {
  if (sort === 'rank') return [...items]
  const key = sort === 'score' ? 'quality_score' : 'install_count'
  return [...items].sort((a, b) => (b[key] || 0) - (a[key] || 0))
}

export interface HubCopies {
  /* The workspace pool holds this hub entry's own copy. */
  global: boolean
  /* This hub entry's own copy sits in the chosen project's .agents/skills. */
  project: boolean
  /* The directory that copy lives in, which is what a removal names. */
  projectName: string
  /* Another directory at the project install target blocks installing here. */
  projectConflict: boolean
}

export function hubCopies(
  item: HubItem,
  projectRows: readonly ProjectSkillRow[],
  projectDir?: string | null,
): HubCopies {
  const root = projectSkillRoot(projectDir)
  const local = projectRows.filter((row) => inProjectSkillRoot(row.path, root))
  const owned = local.find(
    (row) => row.hub && row.hub_id !== '' && (row.hub_id === item.id || row.hub_id === item.skill_id),
  )
  const target = hubDirName(item.name)
  return {
    global: item.installed,
    project: Boolean(owned),
    projectName: owned ? skillDirName(owned.path) : '',
    projectConflict: !owned && local.some((row) => sameName(skillDirName(row.path), target)),
  }
}

export const globalSkillNames = (rows: readonly SkillRow[]): Set<string> =>
  new Set(rows.filter((r) => r.source === 'workspace').map((r) => foldName(r.name)))

/* Whether installing into `scope` meets a directory this entry does not own.
   A global copy the hub itself flagged is an upgrade, not a clash; any other
   same-named directory is one the caller may only replace on request. */
export function hubConflict(
  item: HubItem,
  scope: HubScope,
  copies: HubCopies,
  globalNames: ReadonlySet<string>,
): boolean {
  if (scope === 'global') return !copies.global && globalNames.has(foldName(hubDirName(item.name)))
  return copies.projectConflict
}
