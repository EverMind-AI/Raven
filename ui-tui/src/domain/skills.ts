// SPDX-License-Identifier: MIT
// Copyright (c) 2026 EverMind.
// See NOTICES.md.
//
// The skill rows the `skills.manage` list returns, read once for every
// surface that draws them.
//
// The callers ask with `include_rows` and read `rows ?? skills` here: `rows`
// carries an object per skill -- name, source and block state -- and `skills`
// is the bare-name list every server answers with. A server that predates the
// flag ignores it, so the read falls back to the bare names; read as a row a
// bare name carries no block state, and a new client against an old server
// shows the skill rather than nothing.

import { t } from '../i18n/index.js'

/** One skill as the list returns it. */
export interface SkillListRow {
  blocked?: boolean
  name: string
  source?: string
}

const toSkillRow = (entry: unknown): SkillListRow | null => {
  if (typeof entry === 'string') {
    return entry ? { name: entry } : null
  }

  if (!entry || typeof entry !== 'object') {
    return null
  }

  const { blocked, name, source } = entry as { blocked?: unknown; name?: unknown; source?: unknown }

  if (typeof name !== 'string' || !name) {
    return null
  }

  return {
    blocked: typeof blocked === 'boolean' ? blocked : undefined,
    name,
    source: typeof source === 'string' ? source : undefined
  }
}

/** The listed skills, keyed by source, with every entry read as a row. */
export const skillRows = (skills: unknown): Record<string, SkillListRow[]> => {
  if (!skills || typeof skills !== 'object') {
    return {}
  }

  const groups: Array<[string, SkillListRow[]]> = []

  for (const [source, entries] of Object.entries(skills as Record<string, unknown>)) {
    if (!Array.isArray(entries)) {
      continue
    }

    groups.push([source, entries.map(toSkillRow).filter((row): row is SkillListRow => row !== null)])
  }

  // A source directory may be called `__proto__`: the registry names a nested
  // skill's group after its first segment. Assigning that key on a plain object
  // hits the inherited setter and creates no own property, so both surfaces
  // would drop the group; `Object.fromEntries` defines each key as data.
  return Object.fromEntries(groups)
}

/** The label a skill row is drawn with.
 *
 * The marker leads, so a narrow panel cuts the name instead of the marker:
 * a skill that reads as blocked must not lose that to the terminal width.
 */
export const skillLabel = (row: SkillListRow): string =>
  row.blocked ? `${t('gui.skills.blocked', '[blocked]')} ${row.name}` : row.name
