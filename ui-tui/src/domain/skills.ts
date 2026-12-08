// SPDX-License-Identifier: MIT
// Copyright (c) 2026 EverMind.
// See NOTICES.md.
//
// The skill rows the `skills.manage` list returns, read once for every
// surface that draws them.
//
// The list answers with two fields: `skills`, the bare-name lists every
// server sends, and the additive `rows`, an object per skill -- name, source
// and block state. Callers pass `rows ?? skills` here. An older server sends
// only the bare names, and a client that reads them as the current shape
// draws `undefined` for every field. The bare name is read as a row without
// block state, so a new client against an old server shows the skill rather
// than nothing.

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

  const rows: Record<string, SkillListRow[]> = {}

  for (const [source, entries] of Object.entries(skills as Record<string, unknown>)) {
    if (!Array.isArray(entries)) {
      continue
    }

    rows[source] = entries.map(toSkillRow).filter((row): row is SkillListRow => row !== null)
  }

  return rows
}

/** The label a skill row is drawn with.
 *
 * The marker leads, so a narrow panel cuts the name instead of the marker:
 * a skill that reads as blocked must not lose that to the terminal width.
 */
export const skillLabel = (row: SkillListRow): string =>
  row.blocked ? `${t('gui.skills.blocked', '[blocked]')} ${row.name}` : row.name
