// SPDX-License-Identifier: MIT
// Copyright (c) 2026 EverMind.
// See NOTICES.md.
//
// `--print-colors` is the diagnostic that shows what each palette role
// resolves to. An empty role has no color to paint, so it is reported as
// `(unset)` instead of being sent through the colorizer; without that branch
// the row advertises a swatch it cannot actually paint.

import { colorize } from '@hermes/ink'
import chalk from 'chalk'
import { describe, expect, it } from 'vitest'

import type { Theme } from '../theme.js'

import { renderColorPreview, renderColorSwatches } from '../lib/printColors.js'
import { DEFAULT_THEME } from '../theme.js'

const roleLine = (theme: Theme, role: string) =>
  renderColorSwatches(theme, 3)
    .split('\n')
    .find(line => new RegExp(`^\\s+${role}\\s`).test(line)) ?? ''

describe('renderColorSwatches', () => {
  it('reports an empty role as (unset) instead of painting a swatch', () => {
    const theme: Theme = {
      ...DEFAULT_THEME,
      color: { ...DEFAULT_THEME.color, selectionFg: '' }
    }

    const line = roleLine(theme, 'selectionFg')

    expect(line).toMatch(/^\s+selectionFg\s+\(unset\)$/)
    expect(line).not.toContain('████████')
  })

  it('still paints a swatch for a role that carries a color', () => {
    const theme: Theme = {
      ...DEFAULT_THEME,
      color: { ...DEFAULT_THEME.color, selectionBg: 'ansi:cyan' }
    }

    const line = roleLine(theme, 'selectionBg')

    expect(line).toContain('████████')
    expect(line).not.toContain('(unset)')
  })
})

describe('renderColorPreview', () => {
  it('paints the current completion row with the current-row foreground', () => {
    const theme: Theme = {
      ...DEFAULT_THEME,
      color: {
        ...DEFAULT_THEME.color,
        completionCurrentBg: 'ansi:yellowBright',
        completionCurrentFg: 'ansi:black',
        completionMetaCurrentBg: 'ansi:yellowBright'
      }
    }

    // The assertion below compares escape codes, so pin the level chalk runs
    // at -- without the codes it would match the plain text instead.
    const level = chalk.level
    chalk.level = 1

    try {
      const preview = renderColorPreview(theme, 1)
      const row = colorize(colorize(' /model   ', 'ansi:yellowBright', 'background'), 'ansi:black', 'foreground')
      const meta = colorize(colorize(' switch model  ', 'ansi:yellowBright', 'background'), 'ansi:black', 'foreground')

      expect(preview).toContain(row)
      expect(preview).toContain(meta)
    } finally {
      chalk.level = level
    }
  })
})
