// SPDX-License-Identifier: MIT
// Portions Copyright (c) 2025 Nous Research (hermes-agent, MIT).
// Modifications Copyright (c) 2026 EverMind.
// See NOTICES.md and LICENSES/MIT-hermes-agent.txt.

import { afterEach, describe, expect, it, vi } from 'vitest'

// `theme.js` reads `process.env` at module-load to compute DEFAULT_THEME,
// and `fromSkin` closes over DEFAULT_THEME.  A developer shell with
// RAVEN_TUI_THEME=light (or RAVEN_TUI_BACKGROUND set to something
// bright) would flip the base and turn these assertions into a local-
// only failure.  We sterilize the relevant env vars + dynamically
// import the module fresh so EVERY symbol that closes over the env
// (DEFAULT_THEME, DARK_THEME, LIGHT_THEME, fromSkin) is loaded against
// a known-empty environment.
//
// `detectLightMode` takes env as an explicit arg, so it's safe to import
// statically — but we stay consistent and dynamic-import it too.
const RELEVANT_ENV = [
  'RAVEN_TUI_LIGHT',
  'RAVEN_TUI_THEME',
  'RAVEN_TUI_BACKGROUND',
  'COLORFGBG',
  'COLORTERM',
  'TERM_PROGRAM'
] as const

async function importThemeWithEnv(env: Partial<Record<(typeof RELEVANT_ENV)[number], string>> = {}) {
  for (const key of RELEVANT_ENV) {
    vi.stubEnv(key, env[key] ?? '')
  }

  vi.resetModules()

  return import('../theme.js')
}

async function importThemeWithCleanEnv() {
  return importThemeWithEnv()
}

afterEach(() => {
  vi.unstubAllEnvs()
  vi.resetModules()
})

describe('DEFAULT_THEME', () => {
  it('has brand defaults', async () => {
    const { DEFAULT_THEME } = await importThemeWithCleanEnv()

    expect(DEFAULT_THEME.brand.name).toBe('Raven Agent')
    expect(DEFAULT_THEME.brand.icon).toBe('🐦‍⬛')
    expect(DEFAULT_THEME.brand.prompt).toBe('❯')
    expect(DEFAULT_THEME.brand.tool).toBe('●')
  })

  it('has color palette', async () => {
    const { DEFAULT_THEME } = await importThemeWithCleanEnv()

    expect(DEFAULT_THEME.color.primary).toBe('#fbe23f')
    expect(DEFAULT_THEME.color.error).toBe('#ec6a5e')
  })
})

describe('LIGHT_THEME', () => {
  it('avoids bright-yellow accents unreadable on white backgrounds (#11300)', async () => {
    const { LIGHT_THEME } = await importThemeWithCleanEnv()

    expect(LIGHT_THEME.color.primary).not.toBe('#FFD700')
    expect(LIGHT_THEME.color.accent).not.toBe('#FFBF00')
    expect(LIGHT_THEME.color.muted).not.toBe('#B8860B')
    expect(LIGHT_THEME.color.statusWarn).not.toBe('#FFD700')
  })

  it('keeps the same shape as DARK_THEME', async () => {
    const { DARK_THEME, LIGHT_THEME } = await importThemeWithCleanEnv()

    expect(Object.keys(LIGHT_THEME.color).sort()).toEqual(Object.keys(DARK_THEME.color).sort())
    expect(LIGHT_THEME.brand).toEqual(DARK_THEME.brand)
  })
})

describe('brand yellow ramp (title-gradient-table.md)', () => {
  // Truecolor order is [.50,.100,.300,.500,.600,.700,.900,.950,.990] — the
  // extra .600 puts .700 at index 5 and .900 at index 6. The 256 tier keeps the
  // 8-stop set ([.50,.100,.300,.500,.700,.900,.950,.990]) with .700 at index 4.
  it('keeps the documented dark title bands', async () => {
    const { DARK_THEME } = await importThemeWithCleanEnv()

    expect(DARK_THEME.yellow[0]).toBe('#fff7c2') // .50
    expect(DARK_THEME.yellow[2]).toBe('#FFE573') // .300
    expect(DARK_THEME.yellow[3]).toBe('#fbe23f') // .500
    expect(DARK_THEME.yellow[5]).toBe('#c8a900') // .700
    expect(DARK_THEME.yellow[6]).toBe('#8a6d00') // .900
  })

  it('gives light its own gold ramp re-derived around #B87900, not the dark scale', async () => {
    const { DARK_THEME, LIGHT_THEME } = await importThemeWithCleanEnv()

    expect(LIGHT_THEME.yellow[0]).toBe('#F6DA8B') // .50
    expect(LIGHT_THEME.yellow[2]).toBe('#D9A83A') // .300
    expect(LIGHT_THEME.yellow[3]).toBe('#B87900') // .500
    expect(LIGHT_THEME.yellow[5]).toBe('#935F00') // .700
    expect(LIGHT_THEME.yellow[6]).toBe('#684300') // .900

    expect(LIGHT_THEME.yellow).not.toEqual(DARK_THEME.yellow)
  })

  it('carries scheme-specific 256-color ramps for the documented title bands', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()

    const dark = resolveTheme('dark', 2).yellow
    const light = resolveTheme('light', 2).yellow

    // 256 is the 8-stop set: .50/.300/.500/.700/.900 → indices 0/2/3/4/5.
    expect([dark[0], dark[2], dark[3], dark[4], dark[5]]).toEqual([
      'ansi256(229)',
      'ansi256(228)',
      'ansi256(220)',
      'ansi256(178)',
      'ansi256(94)'
    ])
    // yellow.300 and yellow.500 must not collapse onto the same 256 index.
    expect(dark[2]).not.toBe(dark[3])
    expect([light[0], light[2], light[3], light[4], light[5]]).toEqual([
      'ansi256(222)',
      'ansi256(179)',
      'ansi256(136)',
      'ansi256(94)',
      'ansi256(58)'
    ])

    expect(light).not.toEqual(dark)
  })

  it('keeps 16-color yellow for both schemes', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()

    expect(resolveTheme('light', 1).yellow).toEqual(resolveTheme('dark', 1).yellow)
    expect(resolveTheme('light', 1).yellow[0]).toBe('ansi:yellow')
  })
})

describe('cursorColorHex (OSC 12 hardware cursor)', () => {
  it('returns a truecolor hex even when the theme tier is 256/16 (default dark)', async () => {
    const { cursorColorHex, resolveTheme } = await importThemeWithCleanEnv()

    // tiers 1/2 store ansi indices, but OSC 12 needs an RGB color.
    expect(cursorColorHex(resolveTheme('dark', 3))).toBe('#fbe23f') // truecolor primary passed through
    expect(cursorColorHex(resolveTheme('dark', 2))).toBe('#fbe23f')
    expect(cursorColorHex(resolveTheme('dark', 1))).toBe('#fbe23f')
  })

  it('uses the light title color across all tiers when the scheme is light', async () => {
    const { cursorColorHex, resolveTheme } = await importThemeWithEnv({ RAVEN_TUI_THEME: 'light' })

    expect(cursorColorHex(resolveTheme('light', 3))).toBe('#B87900')
    expect(cursorColorHex(resolveTheme('light', 2))).toBe('#B87900')
    expect(cursorColorHex(resolveTheme('light', 1))).toBe('#B87900')
  })
})

describe('DEFAULT_THEME aliasing', () => {
  it('defaults to the dark palette when nothing signals light', async () => {
    const { DEFAULT_THEME, DARK_THEME: DARK } = await importThemeWithCleanEnv()

    // Every role matches the dark palette except the two block surfaces,
    // which are derived from the terminal ground (unknown here, so from the
    // scheme's canonical black).
    expect(DEFAULT_THEME.brand).toBe(DARK.brand)
    expect(DEFAULT_THEME.yellow).toBe(DARK.yellow)
    expect({ ...DEFAULT_THEME.color, detailBg: '', userBg: '' }).toEqual({
      ...DARK.color,
      detailBg: '',
      userBg: ''
    })
  })

  it('derives its block surfaces from a hand-exported RAVEN_TUI_BACKGROUND', async () => {
    const { DEFAULT_THEME, deriveSurfaces } = await importThemeWithEnv({
      RAVEN_TUI_BACKGROUND: '#f5efe3'
    })

    expect(DEFAULT_THEME.color.userBg).toBe(deriveSurfaces('light', '#f5efe3').userBg)
  })
})

describe('detectLightMode', () => {
  it('returns false on empty env', async () => {
    const { detectLightMode } = await importThemeWithCleanEnv()

    expect(detectLightMode({})).toBe(false)
  })

  it('stays dark on Apple Terminal when no stronger signal is present', async () => {
    const { detectLightMode } = await importThemeWithCleanEnv()

    // TERM_PROGRAM alone is no longer a light signal: Terminal.app ships both
    // light and dark profiles and emits no COLORFGBG, so it defaults to dark.
    expect(detectLightMode({ TERM_PROGRAM: 'Apple_Terminal' })).toBe(false)
  })

  it('honors RAVEN_TUI_LIGHT on/off', async () => {
    const { detectLightMode } = await importThemeWithCleanEnv()

    expect(detectLightMode({ RAVEN_TUI_LIGHT: '1' })).toBe(true)
    expect(detectLightMode({ RAVEN_TUI_LIGHT: 'true' })).toBe(true)
    expect(detectLightMode({ RAVEN_TUI_LIGHT: 'on' })).toBe(true)
    expect(detectLightMode({ RAVEN_TUI_LIGHT: '0' })).toBe(false)
    expect(detectLightMode({ RAVEN_TUI_LIGHT: 'off' })).toBe(false)
  })

  it('sniffs COLORFGBG bg slots 7 and 15 as light (#11300)', async () => {
    const { detectLightMode } = await importThemeWithCleanEnv()

    expect(detectLightMode({ COLORFGBG: '0;15' })).toBe(true)
    expect(detectLightMode({ COLORFGBG: '0;default;15' })).toBe(true)
    expect(detectLightMode({ COLORFGBG: '0;7' })).toBe(true)
    expect(detectLightMode({ COLORFGBG: '15;0' })).toBe(false)
    expect(detectLightMode({ COLORFGBG: '7;default;0' })).toBe(false)
  })

  it('falls through on malformed COLORFGBG with empty/non-numeric trailing field', async () => {
    const { detectLightMode } = await importThemeWithCleanEnv()
    // `Number('')` is 0, so `'15;'` would have been read as bg=0
    // (authoritative dark) and incorrectly blocked TERM_PROGRAM.
    // The strict /^\d+$/ guard makes these fall through instead.
    const allowList = new Set(['Apple_Terminal'])

    expect(detectLightMode({ COLORFGBG: '15;', TERM_PROGRAM: 'Apple_Terminal' }, allowList)).toBe(true)
    expect(detectLightMode({ COLORFGBG: 'default;default', TERM_PROGRAM: 'Apple_Terminal' }, allowList)).toBe(true)
    // Without an allow-list match, fall-through still defaults to dark.
    expect(detectLightMode({ COLORFGBG: '15;' })).toBe(false)
  })

  it('lets RAVEN_TUI_LIGHT=0 override a light COLORFGBG', async () => {
    const { detectLightMode } = await importThemeWithCleanEnv()

    expect(detectLightMode({ COLORFGBG: '0;15', RAVEN_TUI_LIGHT: '0' })).toBe(false)
  })

  it('honors RAVEN_TUI_THEME=light/dark as a symmetric explicit override', async () => {
    const { detectLightMode } = await importThemeWithCleanEnv()

    expect(detectLightMode({ RAVEN_TUI_THEME: 'light' })).toBe(true)
    expect(detectLightMode({ RAVEN_TUI_THEME: 'dark' })).toBe(false)
    expect(detectLightMode({ COLORFGBG: '0;15', RAVEN_TUI_THEME: 'dark' })).toBe(false)
    expect(detectLightMode({ COLORFGBG: '15;0', RAVEN_TUI_THEME: 'light' })).toBe(true)
  })

  it('uses RAVEN_TUI_BACKGROUND luminance when COLORFGBG is missing', async () => {
    const { detectLightMode } = await importThemeWithCleanEnv()

    expect(detectLightMode({ RAVEN_TUI_BACKGROUND: '#ffffff' })).toBe(true)
    expect(detectLightMode({ RAVEN_TUI_BACKGROUND: '#000000' })).toBe(false)
    expect(detectLightMode({ RAVEN_TUI_BACKGROUND: '#1e1e1e' })).toBe(false)
    // Three-char hex normalises like CSS.
    expect(detectLightMode({ RAVEN_TUI_BACKGROUND: '#fff' })).toBe(true)
    // Garbage falls through to the default-dark path.
    expect(detectLightMode({ RAVEN_TUI_BACKGROUND: 'not-a-colour' })).toBe(false)
  })

  it('rejects partially-invalid hex instead of silently truncating', async () => {
    const { detectLightMode } = await importThemeWithCleanEnv()
    // `parseInt('fffgff'.slice(2,4), 16)` would return 15 — the strict
    // regex must reject these inputs so they fall through to default-
    // dark instead of producing a false-positive light reading.
    expect(detectLightMode({ RAVEN_TUI_BACKGROUND: '#fffgff' })).toBe(false)
    expect(detectLightMode({ RAVEN_TUI_BACKGROUND: 'ffggff' })).toBe(false)
    expect(detectLightMode({ RAVEN_TUI_BACKGROUND: '#xyz' })).toBe(false)
    // Wrong length also rejected (no implicit padding/truncation).
    expect(detectLightMode({ RAVEN_TUI_BACKGROUND: '#fffff' })).toBe(false)
    expect(detectLightMode({ RAVEN_TUI_BACKGROUND: '#fffffff' })).toBe(false)
  })

  it('treats COLORFGBG as authoritative when present so it dominates the TERM_PROGRAM allow-list', async () => {
    const { detectLightMode } = await importThemeWithCleanEnv()
    // Injecting the allow-list keeps this precedence rule explicit even if
    // production defaults change.
    const allowList = new Set(['Apple_Terminal'])

    // Sanity: the allow-list alone WOULD turn this terminal light.
    expect(detectLightMode({ TERM_PROGRAM: 'Apple_Terminal' }, allowList)).toBe(true)

    // Dark COLORFGBG must beat the allow-list.
    expect(detectLightMode({ COLORFGBG: '15;0', TERM_PROGRAM: 'Apple_Terminal' }, allowList)).toBe(false)
  })
})

describe('applyDetectedBackground (OSC 11 reply)', () => {
  it('parses 16-bit rgb: replies and flips the scheme to light on a bright bg', async () => {
    const { applyDetectedBackground, currentScheme } = await importThemeWithCleanEnv()

    expect(currentScheme()).toBe('dark')

    const res = applyDetectedBackground('rgb:ffff/ffff/ffff')

    expect(res).toEqual({ changed: true, scheme: 'light', surfacesChanged: true })
    expect(currentScheme()).toBe('light')
  })

  it('parses 8-bit rgb: and #rrggbb dark replies as dark', async () => {
    const { applyDetectedBackground } = await importThemeWithCleanEnv()

    expect(applyDetectedBackground('rgb:1e/1e/2e')).toEqual({
      changed: false,
      scheme: 'dark',
      surfacesChanged: true
    })
    // Same ground re-reported: nothing to re-theme for.
    expect(applyDetectedBackground('#1e1e2e')).toEqual({
      changed: false,
      scheme: 'dark',
      surfacesChanged: false
    })
  })

  it('caches the measured color into RAVEN_TUI_BACKGROUND', async () => {
    const { applyDetectedBackground } = await importThemeWithCleanEnv()

    applyDetectedBackground('rgb:eaea/eaea/eaea')

    expect(process.env.RAVEN_TUI_BACKGROUND).toBe('#eaeaea')
  })

  it('lets an explicit RAVEN_TUI_THEME override the measured background', async () => {
    const { applyDetectedBackground, currentScheme } = await importThemeWithEnv({ RAVEN_TUI_THEME: 'dark' })

    // Bright measured bg, but the explicit dark override wins (precedence is
    // reused from detectLightMode).
    expect(applyDetectedBackground('rgb:ffff/ffff/ffff')).toEqual({
      changed: false,
      scheme: 'dark',
      surfacesChanged: true
    })
    expect(currentScheme()).toBe('dark')
  })

  it('returns null and leaves the scheme untouched on an unparseable reply', async () => {
    const { applyDetectedBackground, currentScheme } = await importThemeWithCleanEnv()

    expect(applyDetectedBackground('not-a-color')).toBeNull()
    expect(currentScheme()).toBe('dark')
  })
})

describe('deriveSurfaces', () => {
  const channel = (hex: string, i: 0 | 1 | 2) => parseInt(hex.slice(1 + i * 2, 3 + i * 2), 16)
  const redMinusBlue = (hex: string) => channel(hex, 0) - channel(hex, 2)

  it('scales a light ground proportionally, so the terminal hue survives', async () => {
    const { deriveSurfaces } = await importThemeWithCleanEnv()

    const warm = '#f5efe3'
    const { detailBg, userBg } = deriveSurfaces('light', warm)

    // mix(ground, black, alpha) == ground * (1 - alpha) on every channel.
    expect(userBg).toBe('#e5dfd4')
    expect(detailBg).toBe('#ede7dc')

    expect(redMinusBlue(warm)).toBeGreaterThan(0)
    expect(redMinusBlue(userBg)).toBeGreaterThan(0)
    expect(redMinusBlue(detailBg)).toBeGreaterThan(0)
  })

  it('leaves a neutral ground neutral', async () => {
    const { deriveSurfaces } = await importThemeWithCleanEnv()

    for (const hex of Object.values(deriveSurfaces('light', '#f7f7f7'))) {
      expect(channel(hex, 0)).toBe(channel(hex, 1))
      expect(channel(hex, 1)).toBe(channel(hex, 2))
    }
  })

  it('gives the tool card half the user block step', async () => {
    const { deriveSurfaces } = await importThemeWithCleanEnv()

    const light = deriveSurfaces('light', '#ffffff')
    const dark = deriveSurfaces('dark', '#000000')

    expect(255 - channel(light.userBg, 1)).toBe(17)
    expect(255 - channel(light.detailBg, 1)).toBe(8)
    expect(channel(dark.userBg, 1)).toBe(36)
    expect(channel(dark.detailBg, 1)).toBe(18)
  })

  it('steps further on dark than on light', async () => {
    const { deriveSurfaces } = await importThemeWithCleanEnv()

    const lightStep = 255 - channel(deriveSurfaces('light', '#ffffff').userBg, 1)
    const darkStep = channel(deriveSurfaces('dark', '#000000').userBg, 1)

    expect(darkStep).toBeGreaterThan(lightStep)
  })

  it('falls back to the canonical ground, which is what the raw palette carries', async () => {
    const { DARK_THEME, deriveSurfaces, LIGHT_THEME } = await importThemeWithCleanEnv()

    expect(deriveSurfaces('dark', null)).toEqual({
      detailBg: DARK_THEME.color.detailBg,
      userBg: DARK_THEME.color.userBg
    })
    expect(deriveSurfaces('light', null)).toEqual({
      detailBg: LIGHT_THEME.color.detailBg,
      userBg: LIGHT_THEME.color.userBg
    })
  })
})

describe('terminalBackground', () => {
  it('reads the slot the OSC 11 probe caches into, expanding 3-digit hex', async () => {
    const { terminalBackground } = await importThemeWithCleanEnv()

    expect(terminalBackground({ RAVEN_TUI_BACKGROUND: '#F5EFE3' })).toBe('#f5efe3')
    expect(terminalBackground({ RAVEN_TUI_BACKGROUND: 'f5efe3' })).toBe('#f5efe3')
    expect(terminalBackground({ RAVEN_TUI_BACKGROUND: '#fff' })).toBe('#ffffff')
  })

  it('returns null on anything it cannot parse', async () => {
    const { terminalBackground } = await importThemeWithCleanEnv()

    expect(terminalBackground({})).toBeNull()
    expect(terminalBackground({ RAVEN_TUI_BACKGROUND: '' })).toBeNull()
    expect(terminalBackground({ RAVEN_TUI_BACKGROUND: 'cream' })).toBeNull()
    expect(terminalBackground({ RAVEN_TUI_BACKGROUND: '#fffgff' })).toBeNull()
  })
})

describe('reduced color tiers keep their curated surfaces', () => {
  it('does not put a derived hex where only an ANSI value can render', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()

    for (const tier of [1, 2] as const) {
      for (const scheme of ['light', 'dark'] as const) {
        const { detailBg, userBg } = resolveTheme(scheme, tier).color

        expect(userBg.startsWith('#')).toBe(false)
        expect(detailBg.startsWith('#')).toBe(false)
      }
    }
  })
})

describe('16-color contrast', () => {
  // Selection and completion contrast use the xterm default ANSI slots.
  const XTERM_16 = {
    black: '#000000',
    red: '#cd0000',
    green: '#00cd00',
    yellow: '#cdcd00',
    blue: '#0000ee',
    magenta: '#cd00cd',
    cyan: '#00cdcd',
    white: '#e5e5e5',
    blackBright: '#7f7f7f',
    redBright: '#ff0000',
    greenBright: '#00ff00',
    yellowBright: '#ffff00',
    blueBright: '#5c5cff',
    magentaBright: '#ff00ff',
    cyanBright: '#00ffff',
    whiteBright: '#ffffff'
  } as const

  const ansiHex = (token: string): string => {
    const hex = XTERM_16[token.replace('ansi:', '') as keyof typeof XTERM_16]

    if (!hex) {
      throw new Error(`not a 16-color token: ${token}`)
    }

    return hex
  }

  const relativeLuminance = (hex: string): number => {
    const channel = (value: number) => {
      const c = value / 255

      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
    }

    const [r, g, b] = [1, 3, 5].map(i => channel(parseInt(hex.slice(i, i + 2), 16)))

    return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!
  }

  const contrastRatio = (a: string, b: string): number => {
    const [high, low] = [relativeLuminance(a), relativeLuminance(b)].sort((x, y) => y - x)

    return (high! + 0.05) / (low! + 0.05)
  }

  it('keeps the highlight off the foreground roles it covers', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()
    const c = resolveTheme('dark', 1).color

    expect(c.selectionBg).not.toBe(c.muted)
    expect(c.selectionBg).not.toBe(c.label)
    expect(c.selectionBg).not.toBe(c.text)
  })

  it('draws selected text over the highlight at a contrast the tier can hold', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()

    for (const scheme of ['dark', 'light'] as const) {
      const c = resolveTheme(scheme, 1).color

      expect(c.selectionFg).not.toBe('')
      // Dark: black on cyan = 10.6:1. Light: black on bright magenta = 6.7:1.
      expect(contrastRatio(ansiHex(c.selectionFg), ansiHex(c.selectionBg))).toBeGreaterThanOrEqual(4.5)
    }
  })

  it('leaves the higher tiers their own foreground under the highlight', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()

    for (const tier of [0, 2, 3] as const) {
      expect(resolveTheme('dark', tier).color.selectionFg).toBe('')
      expect(resolveTheme('light', tier).color.selectionFg).toBe('')
    }
  })

  it('draws the current completion row at a contrast the tier can hold', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()

    for (const scheme of ['dark', 'light'] as const) {
      const c = resolveTheme(scheme, 1).color

      expect(c.completionCurrentFg).not.toBe('')
      // Black on brightYellow = 19.6:1 against the xterm default palette.
      expect(contrastRatio(ansiHex(c.completionCurrentFg), ansiHex(c.completionCurrentBg))).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(ansiHex(c.completionCurrentFg), ansiHex(c.completionMetaCurrentBg))).toBeGreaterThanOrEqual(4.5)
    }
  })

  it('leaves the higher tiers their own foreground under the completion highlight', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()

    for (const tier of [0, 2, 3] as const) {
      expect(resolveTheme('dark', tier).color.completionCurrentFg).toBe('')
      expect(resolveTheme('light', tier).color.completionCurrentFg).toBe('')
    }
  })

  // Dark palettes remap these slots. In Solarized Dark, blackBright is the ground itself.
  const DARK_PALETTES = {
    xterm: { ground: '#000000', blackBright: '#7f7f7f', white: '#e5e5e5', whiteBright: '#ffffff' },
    'solarized dark': { ground: '#002b36', blackBright: '#002b36', white: '#eee8d5', whiteBright: '#fdf6e3' },
    nord: { ground: '#2e3440', blackBright: '#4c566a', white: '#e5e9f0', whiteBright: '#eceff4' },
    'gruvbox dark': { ground: '#282828', blackBright: '#928374', white: '#a89984', whiteBright: '#ebdbb2' }
  } as const

  const DIM_TEXT_ROLES = ['muted', 'label', 'sessionLabel', 'statusFg'] as const

  const paletteHex = (palette: (typeof DARK_PALETTES)[keyof typeof DARK_PALETTES], token: string): string => {
    const hex = palette[token.replace('ansi:', '') as keyof typeof palette]

    if (!hex) {
      throw new Error(`not a gray slot of the measured palettes: ${token}`)
    }

    return hex
  }

  it('keeps dim text readable on the dark grounds terminals ship', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()
    const c = resolveTheme('dark', 1).color

    for (const [name, palette] of Object.entries(DARK_PALETTES)) {
      for (const role of DIM_TEXT_ROLES) {
        expect(
          contrastRatio(paletteHex(palette, c[role]), palette.ground),
          `${role} on ${name}`
        ).toBeGreaterThanOrEqual(4.5)
      }
    }
  })

  it('keeps body text a step above dim text', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()
    const c = resolveTheme('dark', 1).color

    expect(c.text).not.toBe(c.muted)

    for (const [name, palette] of Object.entries(DARK_PALETTES)) {
      const body = contrastRatio(paletteHex(palette, c.text), palette.ground)

      for (const role of DIM_TEXT_ROLES) {
        expect(body, `text over ${role} on ${name}`).toBeGreaterThan(
          contrastRatio(paletteHex(palette, c[role]), palette.ground)
        )
      }
    }
  })
})

describe('fromSkin', () => {
  // `fromSkin` closes over DEFAULT_THEME (which is env-derived), so we
  // must dynamic-import it after sterilizing env — otherwise an ambient
  // RAVEN_TUI_THEME=light would flip the base palette and make these
  // assertions order-dependent on the developer's shell.

  it('overrides banner colors', async () => {
    const { fromSkin } = await importThemeWithCleanEnv()

    expect(fromSkin({ banner_title: '#FF0000' }, {}).color.primary).toBe('#FF0000')
  })

  it('preserves unset colors', async () => {
    const { DEFAULT_THEME, fromSkin } = await importThemeWithCleanEnv()

    expect(fromSkin({ banner_title: '#FF0000' }, {}).color.accent).toBe(DEFAULT_THEME.color.accent)
  })

  it('lets the block surfaces follow the terminal ground when the skin is silent', async () => {
    const { deriveSurfaces, fromSkin } = await importThemeWithEnv({ RAVEN_TUI_BACKGROUND: '#f5efe3' })

    const theme = fromSkin({ banner_title: '#FF0000' }, {})
    const expected = deriveSurfaces('light', '#f5efe3')

    expect(theme.color.userBg).toBe(expected.userBg)
    expect(theme.color.detailBg).toBe(expected.detailBg)
  })

  it('lets an explicit skin surface win over the derived one', async () => {
    const { fromSkin } = await importThemeWithEnv({ RAVEN_TUI_BACKGROUND: '#f5efe3' })

    const theme = fromSkin({ ui_detail_bg: '#123456', ui_user_bg: '#abcdef' }, {})

    expect(theme.color.userBg).toBe('#abcdef')
    expect(theme.color.detailBg).toBe('#123456')
  })

  it('derives completion current background from resolved completion background', async () => {
    const { fromSkin } = await importThemeWithCleanEnv()

    const theme = fromSkin({ banner_accent: '#000000', completion_menu_bg: '#ffffff' }, {})

    expect(theme.color.completionBg).toBe('#ffffff')
    expect(theme.color.completionCurrentBg).toBe('#bfbfbf')
  })

  it('uses active completion color as the selection highlight fallback', async () => {
    const { fromSkin } = await importThemeWithCleanEnv()

    const theme = fromSkin({ completion_menu_current_bg: '#123456' }, {})

    expect(theme.color.selectionBg).toBe('#123456')
  })

  it('maps completion meta background colors from skins', async () => {
    const { fromSkin } = await importThemeWithCleanEnv()

    const theme = fromSkin(
      {
        completion_menu_meta_bg: '#111111',
        completion_menu_meta_current_bg: '#222222'
      },
      {}
    )

    expect(theme.color.completionMetaBg).toBe('#111111')
    expect(theme.color.completionMetaCurrentBg).toBe('#222222')
  })

  it('lets selection_bg override completion highlight colors', async () => {
    const { fromSkin } = await importThemeWithCleanEnv()

    const theme = fromSkin({ completion_menu_current_bg: '#123456', selection_bg: '#654321' }, {})

    expect(theme.color.selectionBg).toBe('#654321')
  })

  it('overrides branding', async () => {
    const { fromSkin } = await importThemeWithCleanEnv()
    const { brand } = fromSkin({}, { agent_name: 'TestBot', prompt_symbol: '$' })

    expect(brand.name).toBe('TestBot')
    expect(brand.prompt).toBe('$')
  })

  it('normalizes skin prompt symbols to trimmed single-line text', async () => {
    const { DEFAULT_THEME, fromSkin } = await importThemeWithCleanEnv()

    expect(fromSkin({}, { prompt_symbol: ' ⚔ ❯ \n' }).brand.prompt).toBe('⚔ ❯')
    expect(fromSkin({}, { prompt_symbol: ' Ψ > \n' }).brand.prompt).toBe('Ψ >')
    expect(fromSkin({}, { prompt_symbol: '\n\t' }).brand.prompt).toBe(DEFAULT_THEME.brand.prompt)
  })

  it('defaults for empty skin', async () => {
    const { DEFAULT_THEME, fromSkin } = await importThemeWithCleanEnv()

    expect(fromSkin({}, {}).color).toEqual(DEFAULT_THEME.color)
    expect(fromSkin({}, {}).brand.icon).toBe(DEFAULT_THEME.brand.icon)
  })

  it('passes banner logo/hero', async () => {
    const { fromSkin } = await importThemeWithCleanEnv()

    expect(fromSkin({}, {}, 'LOGO', 'HERO').bannerLogo).toBe('LOGO')
    expect(fromSkin({}, {}, 'LOGO', 'HERO').bannerHero).toBe('HERO')
  })

  it('maps ui_ color keys + cascades to status', async () => {
    const { fromSkin } = await importThemeWithCleanEnv()
    const { color } = fromSkin({ ui_ok: '#008000' }, {})

    expect(color.ok).toBe('#008000')
    expect(color.statusGood).toBe('#008000')
  })
})

describe('resolveTheme', () => {
  it('returns the hex palette for truecolor and no-color tiers', async () => {
    const { resolveTheme, DARK_THEME, LIGHT_THEME } = await importThemeWithCleanEnv()

    expect(resolveTheme('dark', 3)).toBe(DARK_THEME)
    expect(resolveTheme('dark', 0)).toBe(DARK_THEME)
    expect(resolveTheme('light', 3)).toBe(LIGHT_THEME)
  })

  it('uses curated ansi256 values at tier 2', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()

    expect(resolveTheme('dark', 2).color.primary).toBe('ansi256(221)')
    expect(resolveTheme('light', 2).color.primary).toBe('ansi256(136)')
  })

  it('uses named 16-color values at tier 1', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()

    expect(resolveTheme('dark', 1).color.primary).toBe('ansi:yellowBright')
    expect(resolveTheme('dark', 1).color.accent).toBe('ansi:yellowBright')

    const expected = 'ansi:yellowBright'
    for (const scheme of ['dark', 'light'] as const) {
      const c = resolveTheme(scheme, 1).color
      expect([c.completionCurrentBg, c.completionMetaCurrentBg]).toEqual([expected, expected])
      expect(c.completionCurrentBg).not.toBe(c.label)
      expect(c.completionMetaCurrentBg).not.toBe(c.muted)
      expect(c.completionCurrentBg).not.toBe(c.completionBg)
      expect(c.completionMetaCurrentBg).not.toBe(c.completionMetaBg)
    }
  })

  it('gives the prompt block a shade the plain transcript ground does not have', async () => {
    const { resolveTheme } = await importThemeWithCleanEnv()

    for (const scheme of ['dark', 'light'] as const) {
      for (const tier of [2, 3] as const) {
        const { completionBg, userBg } = resolveTheme(scheme, tier).color

        expect(userBg).not.toBe(completionBg)
      }
    }
  })

  it('fills a background only where the tier has shades to fill with', async () => {
    for (const [level, fills] of [
      ['0', false],
      ['1', false],
      ['2', true],
      ['3', true]
    ] as const) {
      vi.stubEnv('HERMES_TUI_LEVEL', level)
      vi.resetModules()

      const { canFillBackground } = await import('../theme.js')

      expect(canFillBackground()).toBe(fills)
    }
  })

  it('keeps the same color-role shape across every tier', async () => {
    const { resolveTheme, DARK_THEME } = await importThemeWithCleanEnv()
    const roles = Object.keys(DARK_THEME.color).sort()

    for (const tier of [0, 1, 2, 3] as const) {
      expect(Object.keys(resolveTheme('dark', tier).color).sort()).toEqual(roles)
      expect(Object.keys(resolveTheme('light', tier).color).sort()).toEqual(roles)
    }
  })
})
