/* Pure helpers for the Skillhub shelf: how a page of hub rows is sorted, how
 * the copies already on this machine are read off the page's own lists, and
 * how a name clash at the install target is told from an upgrade.
 */
import type { HubItem, HubScope, ProjectSkillRow, SkillRow } from './types'

export type HubSort = 'rank' | 'score' | 'installs'

export const HUB_SORTS: readonly HubSort[] = ['rank', 'score', 'installs']

/* The directory a skill lives in. `project_list` names the skill's SKILL.md,
   so the directory is that file's parent; a path that already names a
   directory is its own answer. */
export const skillDirName = (path: string): string => {
  const parts = path.replace(/[\\/]+$/, '').split(/[\\/]/).filter(Boolean)
  const last = parts[parts.length - 1] || ''
  return last === 'SKILL.md' && parts.length > 1 ? parts[parts.length - 2] || '' : last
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

export function hubCategories(items: readonly HubItem[]): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const item of items) {
    if (item.category && !seen.has(item.category)) {
      seen.add(item.category)
      out.push(item.category)
    }
  }
  return out
}

export interface HubCopies {
  /* The workspace pool holds this hub entry's own copy. */
  global: boolean
  /* A project skill of the same name sits in the chosen project. */
  project: boolean
  /* The directory that copy lives in, which is what a removal names. */
  projectName: string
}

export function hubCopies(item: HubItem, projectRows: readonly ProjectSkillRow[]): HubCopies {
  const row = projectRows.find((r) => r.name === item.name || skillDirName(r.path) === item.name)
  return {
    global: item.installed,
    project: Boolean(row),
    projectName: row ? skillDirName(row.path) : '',
  }
}

export const globalSkillNames = (rows: readonly SkillRow[]): Set<string> => new Set(rows.map((r) => r.name))

/* Whether installing into `scope` meets a directory this entry does not own.
   A global copy the hub itself flagged is an upgrade, not a clash; any other
   same-named directory is one the caller may only replace on request. */
export function hubConflict(
  item: HubItem,
  scope: HubScope,
  copies: HubCopies,
  globalNames: ReadonlySet<string>,
): boolean {
  if (scope === 'global') return !copies.global && globalNames.has(item.name)
  return copies.project
}
