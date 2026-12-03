// SPDX-License-Identifier: MIT
// Portions Copyright (c) 2025 Nous Research (hermes-agent, MIT).
// Modifications Copyright (c) 2026 EverMind.
// See NOTICES.md and LICENSES/MIT-hermes-agent.txt.

import { activeColorTier } from '@hermes/ink'

export interface ThemeColors {
  primary: string
  accent: string
  border: string
  text: string
  muted: string
  completionBg: string
  userBg: string
  completionCurrentBg: string
  // The foreground the current completion row is drawn with. Empty = the row
  // keeps the foreground it already had (`label` / `muted`); set = the row's
  // foreground is replaced, so it can contrast the current row's background.
  completionCurrentFg: string
  completionMetaBg: string
  completionMetaCurrentBg: string
  detailBg: string

  label: string
  ok: string
  error: string
  warn: string

  prompt: string
  sessionLabel: string
  sessionBorder: string

  statusBg: string
  statusFg: string
  statusGood: string
  statusWarn: string
  statusBad: string
  statusCritical: string
  selectionBg: string
  // The foreground a selected cell is drawn with. Empty = the cell keeps
  // the foreground it already had (the default); set = the selection
  // replaces it, so the highlight contrasts whatever the text was.
  selectionFg: string

  diffAdded: string
  diffRemoved: string
  diffAddedWord: string
  diffRemovedWord: string

  shellDollar: string
}

export interface ThemeBrand {
  name: string
  icon: string
  prompt: string
  welcome: string
  goodbye: string
  tool: string
  helpHeader: string
}

export interface Theme {
  color: ThemeColors
  brand: ThemeBrand
  bannerLogo: string
  bannerHero: string
  // Brand yellow ramp (light → dark), resolved for the active tier. Used for
  // the gradient banner art.
  yellow: readonly string[]
}

export type ColorScheme = 'dark' | 'light'

// Whether a filled background reads as a block rather than mud. Tier 1 has no
// shade between black and brightBlack, and tier 0 strips the codes outright,
// so both fall back to the glyph the caller already draws.
export const canFillBackground = () => activeColorTier() >= 2

// ── Color math ───────────────────────────────────────────────────────
//
// Only the helpers the truecolor palettes themselves need. There is NO
// RGB->ANSI conversion at runtime: the reduced-tier palettes below are
// pre-derived literals (see scripts/gen-color-palettes.mjs), so a level-2
// terminal gets curated `ansi256(N)` values instead of chalk's lossy hex
// downsample (which collapsed the dark-green border onto an olive cube cell).

function parseHex(h: string): [number, number, number] | null {
  const m = /^#?([0-9a-f]{6})$/i.exec(h)

  if (!m) {
    return null
  }

  const n = parseInt(m[1]!, 16)

  return [(n >> 16) & 0xff, (n >> 8) & 0xff, n & 0xff]
}

function mix(a: string, b: string, t: number) {
  const pa = parseHex(a)
  const pb = parseHex(b)

  if (!pa || !pb) {
    return a
  }

  const lerp = (i: 0 | 1 | 2) => Math.round(pa[i] + (pb[i] - pa[i]) * t)

  return '#' + ((1 << 24) | (lerp(0) << 16) | (lerp(1) << 8) | lerp(2)).toString(16).slice(1)
}

// ── Brand ────────────────────────────────────────────────────────────

const BRAND: ThemeBrand = {
  name: 'Raven Agent',
  icon: '🐦‍⬛',
  prompt: '❯',
  welcome: 'Type your message or /help for commands.',
  goodbye: 'Goodbye! 🐦‍⬛',
  tool: '●',
  helpHeader: '(^_^)? Commands'
}

const cleanPromptSymbol = (s: string | undefined, fallback: string) => {
  const cleaned = String(s ?? '')
    .replace(/\s+/g, ' ')
    .trim()

  return cleaned || fallback
}

// ── Brand yellow ramp (gradient logo / 3D shadow) ────────────────────
//
// A brand asset (raven-tui-design-system, "Brand ramp"), ordered light → dark.
// Used for the gradient banner art. The .50/.300/.500/.700/.900 stops are the
// documented title bands (docs/tui-color-problem/title-gradient-table.md);
// other stops are interpolated. The banner only reads the first few entries
// (hero bands) and falls back to the last, so ramp length isn't load-bearing.
//
// Truecolor carries an extra .600 stop for a smoother hero gradient (9 entries:
// [.50,.100,.300,.500,.600,.700,.900,.950,.990]); the reduced 256/16 tiers keep
// the 8-stop set ([.50,.100,.300,.500,.700,.900,.950,.990]) — the doc defines
// no .600 there. Dark and light carry DISTINCT scales at truecolor and 256
// (light re-derived around #B87900, not a dimmed dark scale); 16 is `yellow`.

const YELLOW_RAMP_TC_DARK: readonly string[] = [
  '#fff7c2', // 50
  '#fff0a4', // 100
  '#FFE573', // 300
  '#fbe23f', // 500
  '#e1c405', // 600
  '#c8a900', // 700
  '#8a6d00', // 900
  '#594600', // 950
  '#2d2300' // 990
]

const YELLOW_RAMP_TC_LIGHT: readonly string[] = [
  '#F6DA8B',
  '#EBC76C',
  '#D9A83A',
  '#B87900', // 500
  '#935F00', // 600
  '#935F00', // 700
  '#684300',
  '#432B00',
  '#221600'
]

const YELLOW_RAMP_256_DARK: readonly string[] = [
  'ansi256(229)',
  'ansi256(229)',
  'ansi256(228)',
  'ansi256(220)', // 500
  'ansi256(178)',
  'ansi256(94)',
  'ansi256(58)',
  'ansi256(234)'
]

const YELLOW_RAMP_256_LIGHT: readonly string[] = [
  'ansi256(222)',
  'ansi256(222)',
  'ansi256(179)',
  'ansi256(136)',
  'ansi256(94)',
  'ansi256(58)',
  'ansi256(58)',
  'ansi256(234)'
]

const YELLOW_RAMP_16: readonly string[] = [
  'ansi:yellow',
  'ansi:yellow',
  'ansi:yellow',
  'ansi:yellow',
  'ansi:yellow',
  'ansi:yellow',
  'ansi:yellow',
  'ansi:yellow'
]

function yellowRamp(tier: 0 | 1 | 2 | 3, scheme: ColorScheme): readonly string[] {
  if (tier === 2) {
    return scheme === 'light' ? YELLOW_RAMP_256_LIGHT : YELLOW_RAMP_256_DARK
  }
  if (tier === 1) {
    return YELLOW_RAMP_16
  }
  return scheme === 'light' ? YELLOW_RAMP_TC_LIGHT : YELLOW_RAMP_TC_DARK
}

// ── Tier 3: truecolor (source of truth) ──────────────────────────────

export const DARK_THEME: Theme = {
  color: {
    primary: '#fbe23f',
    accent: '#fbe23f',
    border: '#2d333b',
    text: '#FFF5EA',
    muted: '#858482',
    completionBg: '#000000',
    // The two block surfaces are re-derived from the terminal ground before
    // they reach the UI (see deriveSurfaces); these are that derivation over
    // the canonical dark ground, which is what an unprobed terminal gets.
    userBg: '#242424',
    completionCurrentBg: '#2a260c',
    completionCurrentFg: '',
    completionMetaBg: '#080808',
    completionMetaCurrentBg: '#221d08',
    detailBg: '#121212',

    label: '#858482',
    ok: '#3ee07a',
    error: '#ec6a5e',
    warn: '#f5a623',

    prompt: '#fbe23f',
    sessionLabel: '#858482',
    sessionBorder: '#2d333b',

    statusBg: '#000000',
    statusFg: '#999999',
    statusGood: '#3ee07a',
    statusWarn: '#f5a623',
    statusBad: '#ec6a5e',
    statusCritical: '#ec6a5e',
    selectionBg: '#8a6d00',
    selectionFg: '',

    diffAdded: '#13260f',
    diffRemoved: '#2a1416',
    diffAddedWord: '#86c957',
    diffRemovedWord: '#f85149',
    shellDollar: '#fbe23f'
  },

  brand: BRAND,

  bannerLogo: '',
  bannerHero: '',
  yellow: YELLOW_RAMP_TC_DARK
}

// Light-terminal palette: darker, higher-contrast values that stay legible on
// white backgrounds. Same shape as DARK_THEME so `fromSkin` still layers on
// top cleanly (#11300).
export const LIGHT_THEME: Theme = {
  color: {
    primary: '#B87900',
    accent: '#B87900',
    border: '#d0d7de',
    text: '#24201a',
    muted: '#57606a',
    completionBg: '#f6f8fa',
    // Derivation over the canonical light ground; see the dark note above.
    userBg: '#eeeeee',
    completionCurrentBg: '#fff8e7',
    completionCurrentFg: '',
    completionMetaBg: '#eef1f4',
    completionMetaCurrentBg: '#ffefc2',
    detailBg: '#f7f7f7',

    label: '#6e7681',
    ok: '#1f7a33',
    error: '#cf222e',
    warn: '#a05500',

    prompt: '#B87900',
    sessionLabel: '#6e7681',
    sessionBorder: '#d0d7de',

    statusBg: '#f6f8fa',
    statusFg: '#57606a',
    statusGood: '#1f7a33',
    statusWarn: '#a05500',
    statusBad: '#cf222e',
    statusCritical: '#cf222e',
    selectionBg: '#ffdf85',
    selectionFg: '',

    diffAdded: '#e6f7dd',
    diffRemoved: '#ffe3e0',
    diffAddedWord: '#3f6f1f',
    diffRemovedWord: '#c0282f',
    shellDollar: '#B87900'
  },

  brand: BRAND,

  bannerLogo: '',
  bannerHero: '',
  yellow: YELLOW_RAMP_TC_LIGHT
}

// ── Tier 2: 256-color (per design tokens, docs/tui-color-problem/tokens.md) ──

const DARK_256_COLORS: ThemeColors = {
  primary: 'ansi256(221)',
  accent: 'ansi256(221)',
  border: 'ansi256(236)',
  text: 'ansi256(255)',
  muted: 'ansi256(102)',
  completionBg: 'ansi256(16)',
  userBg: 'ansi256(235)',
  completionCurrentBg: 'ansi256(234)',
  completionCurrentFg: '',
  completionMetaBg: 'ansi256(232)',
  completionMetaCurrentBg: 'ansi256(234)',
  detailBg: 'ansi256(234)',
  label: 'ansi256(102)',
  ok: 'ansi256(78)',
  error: 'ansi256(203)',
  warn: 'ansi256(214)',
  prompt: 'ansi256(221)',
  sessionLabel: 'ansi256(102)',
  sessionBorder: 'ansi256(236)',
  statusBg: 'ansi256(16)',
  statusFg: 'ansi256(246)',
  statusGood: 'ansi256(78)',
  statusWarn: 'ansi256(214)',
  statusBad: 'ansi256(203)',
  statusCritical: 'ansi256(203)',
  selectionBg: 'ansi256(58)',
  selectionFg: '',
  diffAdded: 'ansi256(234)',
  diffRemoved: 'ansi256(234)',
  diffAddedWord: 'ansi256(107)',
  diffRemovedWord: 'ansi256(203)',
  shellDollar: 'ansi256(221)'
}

const LIGHT_256_COLORS: ThemeColors = {
  detailBg: 'ansi256(255)',
  primary: 'ansi256(136)',
  accent: 'ansi256(136)',
  border: 'ansi256(188)',
  text: 'ansi256(234)',
  muted: 'ansi256(59)',
  completionBg: 'ansi256(231)',
  userBg: 'ansi256(254)',
  completionCurrentBg: 'ansi256(230)',
  completionCurrentFg: '',
  completionMetaBg: 'ansi256(255)',
  completionMetaCurrentBg: 'ansi256(229)',
  label: 'ansi256(243)',
  ok: 'ansi256(29)',
  error: 'ansi256(160)',
  warn: 'ansi256(130)',
  prompt: 'ansi256(136)',
  sessionLabel: 'ansi256(243)',
  sessionBorder: 'ansi256(188)',
  statusBg: 'ansi256(231)',
  statusFg: 'ansi256(59)',
  statusGood: 'ansi256(29)',
  statusWarn: 'ansi256(130)',
  statusBad: 'ansi256(160)',
  statusCritical: 'ansi256(160)',
  selectionBg: 'ansi256(222)',
  selectionFg: '',
  diffAdded: 'ansi256(194)',
  diffRemoved: 'ansi256(224)',
  diffAddedWord: 'ansi256(64)',
  diffRemovedWord: 'ansi256(124)',
  shellDollar: 'ansi256(136)'
}

// ── Tier 1: 16-color (per design tokens, docs/tui-color-problem/tokens.md) ──
//
// Three caveats vs the token spec, which a single color string can't encode:
//   - completion current rows use brightYellow plus a completionCurrentFg
//     drawn on top of it: `label`/`muted` already occupy brightBlack, and no
//     background can carry brightBlack text at 4.5:1.
//   - the selection is a saturated background plus a selectionFg drawn on
//     top of it, instead of a background that merely differs from the text
//     color. The tier has no shade between the ground and brightBlack, so a
//     muted (brightBlack) foreground would vanish into a brightBlack
//     highlight; replacing the foreground keeps the highlight readable
//     whatever role the selected text had.
//   - statusCritical's `+ bold` is dropped (bold is a text style, not a
//     color), leaving it `red` like the spec's base.
//
// The 16-color selection pair measures 10.6:1 (dark) and 6.7:1 (light)
// against the xterm default palette, the completion row pair (black on
// brightYellow) measures 19.6:1 in both schemes, and black on any standard
// cyan (#008080 and brighter) stays at 4.4:1 or better; the numbers are
// checked by the contrast table in src/__tests__/theme.test.ts.

const DARK_16_COLORS: ThemeColors = {
  detailBg: 'ansi:black',
  primary: 'ansi:yellowBright',
  accent: 'ansi:yellowBright',
  border: 'ansi:blackBright',
  text: 'ansi:white',
  muted: 'ansi:blackBright',
  completionBg: 'ansi:black',
  userBg: 'ansi:blackBright',
  completionCurrentBg: 'ansi:yellowBright',
  completionCurrentFg: 'ansi:black',
  completionMetaBg: 'ansi:black',
  completionMetaCurrentBg: 'ansi:yellowBright',
  label: 'ansi:blackBright',
  ok: 'ansi:greenBright',
  error: 'ansi:redBright',
  warn: 'ansi:yellow',
  prompt: 'ansi:yellowBright',
  sessionLabel: 'ansi:blackBright',
  sessionBorder: 'ansi:blackBright',
  statusBg: 'ansi:black',
  statusFg: 'ansi:blackBright',
  statusGood: 'ansi:greenBright',
  statusWarn: 'ansi:yellow',
  statusBad: 'ansi:redBright',
  statusCritical: 'ansi:red',
  selectionBg: 'ansi:cyan',
  selectionFg: 'ansi:black',
  diffAdded: 'ansi:blackBright',
  diffRemoved: 'ansi:blackBright',
  diffAddedWord: 'ansi:green',
  diffRemovedWord: 'ansi:red',
  shellDollar: 'ansi:yellowBright'
}

const LIGHT_16_COLORS: ThemeColors = {
  detailBg: 'ansi:white',
  primary: 'ansi:yellow',
  accent: 'ansi:yellow',
  border: 'ansi:blackBright',
  text: 'ansi:black',
  muted: 'ansi:blackBright',
  completionBg: 'ansi:white',
  userBg: 'ansi:white',
  completionCurrentBg: 'ansi:yellowBright',
  completionCurrentFg: 'ansi:black',
  completionMetaBg: 'ansi:white',
  completionMetaCurrentBg: 'ansi:yellowBright',
  label: 'ansi:blackBright',
  ok: 'ansi:green',
  error: 'ansi:red',
  warn: 'ansi:yellow',
  prompt: 'ansi:yellow',
  sessionLabel: 'ansi:blackBright',
  sessionBorder: 'ansi:blackBright',
  statusBg: 'ansi:white',
  statusFg: 'ansi:blackBright',
  statusGood: 'ansi:green',
  statusWarn: 'ansi:yellow',
  statusBad: 'ansi:red',
  statusCritical: 'ansi:red',
  selectionBg: 'ansi:magentaBright',
  selectionFg: 'ansi:black',
  diffAdded: 'ansi:blackBright',
  diffRemoved: 'ansi:blackBright',
  diffAddedWord: 'ansi:green',
  diffRemovedWord: 'ansi:red',
  shellDollar: 'ansi:yellow'
}

const DARK_256: Theme = { ...DARK_THEME, color: DARK_256_COLORS, yellow: YELLOW_RAMP_256_DARK }
const DARK_16: Theme = { ...DARK_THEME, color: DARK_16_COLORS, yellow: YELLOW_RAMP_16 }
const LIGHT_256: Theme = { ...LIGHT_THEME, color: LIGHT_256_COLORS, yellow: YELLOW_RAMP_256_LIGHT }
const LIGHT_16: Theme = { ...LIGHT_THEME, color: LIGHT_16_COLORS, yellow: YELLOW_RAMP_16 }

/**
 * Pick the palette for a scheme + color tier. Tier 3 (truecolor) and tier 0
 * (no color — chalk strips the codes anyway) both use the hex palette, so the
 * truecolor `Theme` reference is returned unchanged for identity checks.
 */
export function resolveTheme(scheme: ColorScheme, tier: 0 | 1 | 2 | 3): Theme {
  if (scheme === 'light') {
    if (tier === 2) {
      return LIGHT_256
    }
    if (tier === 1) {
      return LIGHT_16
    }
    return LIGHT_THEME
  }

  if (tier === 2) {
    return DARK_256
  }
  if (tier === 1) {
    return DARK_16
  }
  return DARK_THEME
}

// ── Light/dark detection ─────────────────────────────────────────────

const TRUE_RE = /^(?:1|true|yes|on)$/
const FALSE_RE = /^(?:0|false|no|off)$/

// TERM_PROGRAM fallback allow-list for terminals whose default profile is
// light and which may not expose COLORFGBG. Empty by default: a TERM_PROGRAM
// alone can't tell a light profile from a dark one (Terminal.app ships both
// and emits no COLORFGBG either way), and dark profiles are common, so an
// undetectable terminal stays dark unless an explicit signal (RAVEN_TUI_THEME
// / RAVEN_TUI_LIGHT / RAVEN_TUI_BACKGROUND / COLORFGBG) says light. Still
// injectable so tests can exercise the precedence rules.
const LIGHT_DEFAULT_TERM_PROGRAMS = new Set<string>([])

// Best-effort RGB → luminance check.  Currently only accepts a 3- or
// 6-digit hex value (with or without a leading `#`); the env var name
// `RAVEN_TUI_BACKGROUND` is intentionally generic so a future OSC11
// query helper can cache its answer there too, but additional formats
// (rgb()/hsl()/named colours) would need explicit parsing here first.
const LUMA_LIGHT_THRESHOLD = 0.6

// Strict allow-list: parseInt(..., 16) silently truncates at the first
// non-hex character (e.g. `fffgff` would parse as `fff` and yield a
// false-positive "white" reading), so reject anything that doesn't match
// the canonical 3- or 6-digit shape up front.
const HEX_3_RE = /^[0-9a-f]{3}$/
const HEX_6_RE = /^[0-9a-f]{6}$/

function backgroundLuminance(raw: string): null | number {
  const v = raw.trim().toLowerCase()

  if (!v) {
    return null
  }

  const hex = v.startsWith('#') ? v.slice(1) : v

  const rgb = HEX_6_RE.test(hex)
    ? [parseInt(hex.slice(0, 2), 16), parseInt(hex.slice(2, 4), 16), parseInt(hex.slice(4, 6), 16)]
    : HEX_3_RE.test(hex)
      ? [parseInt(hex[0]! + hex[0]!, 16), parseInt(hex[1]! + hex[1]!, 16), parseInt(hex[2]! + hex[2]!, 16)]
      : null

  if (!rgb) {
    return null
  }

  // Rec. 709 luma — close enough for "is this background bright".
  return (0.2126 * rgb[0]! + 0.7152 * rgb[1]! + 0.0722 * rgb[2]!) / 255
}

// Pick light vs dark with ordered, explainable signals (#11300):
//
//   1. `RAVEN_TUI_LIGHT` boolean — `1`/`true`/`yes`/`on` → light;
//      `0`/`false`/`no`/`off` → dark.  Either explicit value wins
//      regardless of any later signal.
//   2. `RAVEN_TUI_THEME` named override — `light` / `dark` win over
//      every signal below.
//   3. `RAVEN_TUI_BACKGROUND` hex hint (3- or 6-digit) — luminance
//      ≥ LUMA_LIGHT_THRESHOLD → light.
//   4. `COLORFGBG` last field — XFCE / rxvt / Terminal.app emit
//      slot 7 or 15 on light profiles; 0–15 ranges are otherwise
//      treated as authoritatively dark so the TERM_PROGRAM
//      allow-list below cannot override an explicit dark profile.
//   5. `TERM_PROGRAM` light-default allow-list (empty by default; see
//      LIGHT_DEFAULT_TERM_PROGRAMS).
//
// Anything we can't decide stays dark — the default Raven palette
// is the dark one.
export function detectLightMode(
  env: NodeJS.ProcessEnv = process.env,
  // Injectable so tests can prove the COLORFGBG-over-TERM_PROGRAM
  // precedence rule even though the production allow-list is empty.
  lightDefaultTermPrograms: ReadonlySet<string> = LIGHT_DEFAULT_TERM_PROGRAMS
): boolean {
  const lightFlag = (env.RAVEN_TUI_LIGHT ?? '').trim().toLowerCase()

  if (TRUE_RE.test(lightFlag)) {
    return true
  }

  if (FALSE_RE.test(lightFlag)) {
    return false
  }

  const themeFlag = (env.RAVEN_TUI_THEME ?? '').trim().toLowerCase()

  if (themeFlag === 'light') {
    return true
  }

  if (themeFlag === 'dark') {
    return false
  }

  const bgHint = backgroundLuminance(env.RAVEN_TUI_BACKGROUND ?? '')

  if (bgHint !== null) {
    return bgHint >= LUMA_LIGHT_THRESHOLD
  }

  const colorfgbg = (env.COLORFGBG ?? '').trim()

  if (colorfgbg) {
    // Validate as a decimal integer before coercing — `Number('')` is 0,
    // so a malformed `COLORFGBG='15;'` would otherwise look like an
    // authoritative dark slot and incorrectly block the TERM_PROGRAM
    // allow-list.  Anything that isn't pure digits falls through.
    const lastField = colorfgbg.split(';').at(-1) ?? ''

    if (/^\d+$/.test(lastField)) {
      const bg = Number(lastField)

      if (bg === 7 || bg === 15) {
        return true
      }

      // Slots 0–6 and 8–14 are the dark half of the 0–15 ANSI range.
      // When COLORFGBG is set we trust it as authoritative — a non-light
      // value here shouldn't get overridden by the TERM_PROGRAM allow-list.
      if (bg >= 0 && bg < 16) {
        return false
      }
    }
  }

  const termProgram = (env.TERM_PROGRAM ?? '').trim()

  return lightDefaultTermPrograms.has(termProgram)
}

// ── Terminal-derived block surfaces ──────────────────────────────────
//
// The two filled blocks in the transcript -- the user's message and a tool
// card -- used to be literal hex tuned against pure white and pure black
// (#eaeef2 / #f6f8fa and #1c2128 / #161b22, all four cool GitHub greys). On a
// terminal whose ground is not neutral they read as patches of the wrong hue
// rather than as another layer: against a cream #f5efe3 the user block's
// luminance step is only 1.02:1, so cold-vs-warm is the entire signal the eye
// gets.
//
// So derive them from the ground instead, the way codex does (codex-rs
// tui/src/style.rs user_message_bg): mix the ground toward black on light and
// toward white on dark, at an alpha per scheme. On light that mix reduces to
// `ground * (1 - alpha)` -- a proportional scale of all three channels, so the
// derived surface keeps the terminal's hue exactly.
//
// Two departures from codex, both deliberate:
//   - codex fills one surface; we fill two, so each scheme carries a second
//     alpha at half the first. The user block stays the heavier layer.
//   - codex draws NO background when the probe fails (its Option<bg> is None).
//     We fall back to deriving from the scheme's canonical ground, which
//     yields a neutral grey block -- no hue to clash -- because _can_probe()
//     declines under tmux / screen / SSH / CI (raven/cli/_theme.py) and
//     dropping the fill there would lose it for a large slice of real use.
//
// Alphas are calibrated so a pure-white or pure-black terminal reproduces the
// old literals' luminance step (light 1.16 / 1.06), leaving hue as the only
// thing that changes there. Dark is the exception: the old pair sat 1.30 and
// 1.21 above black, close enough that the two block kinds read as one surface,
// so dark takes the same halved relationship as light.
const SURFACE_ALPHA = {
  dark: { detail: 0.07, user: 0.14 },
  light: { detail: 0.033, user: 0.065 }
} as const

const SCHEME_GROUND: Record<ColorScheme, string> = { dark: '#000000', light: '#ffffff' }
const SURFACE_TOP: Record<ColorScheme, string> = { dark: '#ffffff', light: '#000000' }

/** The terminal's own background as `#rrggbb`, or null when nothing has told
 *  us. Reads the same `RAVEN_TUI_BACKGROUND` slot the OSC 11 probe caches its
 *  answer into (see applyDetectedBackground), so a user who exports it by hand
 *  gets the derived surfaces too. */
export function terminalBackground(env: NodeJS.ProcessEnv = process.env): null | string {
  const raw = (env.RAVEN_TUI_BACKGROUND ?? '').trim().toLowerCase()
  const hex = raw.startsWith('#') ? raw.slice(1) : raw

  if (HEX_6_RE.test(hex)) {
    return '#' + hex
  }

  if (HEX_3_RE.test(hex)) {
    return '#' + [...hex].map(c => c + c).join('')
  }

  return null
}

export interface DerivedSurfaces {
  detailBg: string
  userBg: string
}

/** The two block backgrounds for a scheme, derived from `background` (default:
 *  whatever the terminal has told us) or from the scheme's canonical ground
 *  when that is unknown. */
export function deriveSurfaces(scheme: ColorScheme, background: null | string = terminalBackground()): DerivedSurfaces {
  const ground = background ?? SCHEME_GROUND[scheme]
  const top = SURFACE_TOP[scheme]
  const alpha = SURFACE_ALPHA[scheme]

  return { detailBg: mix(ground, top, alpha.detail), userBg: mix(ground, top, alpha.user) }
}

/** A palette with its two block surfaces re-derived from the terminal ground.
 *  Tiers 1 and 2 are returned untouched: a derived hex has no representation
 *  there, so they keep their curated ANSI values -- the same rule skins follow
 *  in fromSkin. Returns the input by reference when nothing moved. */
function withDerivedSurfaces(theme: Theme, scheme: ColorScheme, tier: 0 | 1 | 2 | 3): Theme {
  if (tier === 1 || tier === 2) {
    return theme
  }

  const { detailBg, userBg } = deriveSurfaces(scheme)

  if (detailBg === theme.color.detailBg && userBg === theme.color.userBg) {
    return theme
  }

  return { ...theme, color: { ...theme.color, detailBg, userBg } }
}

const DEFAULT_LIGHT_MODE = detectLightMode()
const DEFAULT_SCHEME: ColorScheme = DEFAULT_LIGHT_MODE ? 'light' : 'dark'

export const DEFAULT_THEME: Theme = withDerivedSurfaces(
  resolveTheme(DEFAULT_SCHEME, activeColorTier()),
  DEFAULT_SCHEME,
  activeColorTier()
)

// Scheme detected at runtime by the OSC 11 background-color probe (see
// applyDetectedBackground). Null until — or unless — the terminal answers the
// query. When set it wins over the env-sniffed DEFAULT_SCHEME for every theme
// built afterwards, so a late reply re-themes the whole app.
let detectedScheme: ColorScheme | null = null

/** Effective light/dark scheme: the OSC 11 probe result if we have one, else
 *  the env-sniffed default. Theme builders read this (not DEFAULT_SCHEME) so a
 *  late probe reply takes effect when the theme is rebuilt. */
export function currentScheme(): ColorScheme {
  return detectedScheme ?? DEFAULT_SCHEME
}

/** Curated per-scheme palette for the current scheme + color tier, with no
 *  skin applied. Used to rebuild the theme when the probe flips the scheme
 *  before any gateway skin has arrived. */
export function resolveCurrentDefaultTheme(): Theme {
  const scheme = currentScheme()
  const tier = activeColorTier()

  return withDerivedSurfaces(resolveTheme(scheme, tier), scheme, tier)
}

/** Truecolor hex for the OSC 12 hardware-cursor color. OSC 12 takes an RGB
 *  value, so we use the hex primary regardless of the text color tier — a
 *  256/16 terminal still renders its cursor in truecolor. A skin's hex primary
 *  (tier 3) is honored; otherwise the curated per-scheme title color. */
export function cursorColorHex(theme: Theme): string {
  const p = theme.color.primary

  return p.startsWith('#') ? p : currentScheme() === 'light' ? LIGHT_THEME.color.primary : DARK_THEME.color.primary
}

// Parse an OSC 11 background reply payload into a #rrggbb hex string.
// xterm-class terminals answer `rgb:RRRR/GGGG/BBBB` (1-4 hex digits per
// channel, scaled to that channel's max); a few reply `#RRGGBB`. Anything
// else returns null so the caller keeps the env-based scheme.
function oscColorToHex(data: string): null | string {
  const s = data.trim().toLowerCase()
  const m = /^rgba?:([0-9a-f]{1,4})\/([0-9a-f]{1,4})\/([0-9a-f]{1,4})/.exec(s)

  if (m) {
    const scale = (h: string) => Math.round((parseInt(h, 16) / (16 ** h.length - 1)) * 255)

    return '#' + [m[1]!, m[2]!, m[3]!].map(h => scale(h).toString(16).padStart(2, '0')).join('')
  }

  const hex = s.startsWith('#') ? s.slice(1) : s

  if (HEX_6_RE.test(hex)) {
    return '#' + hex
  }

  if (HEX_3_RE.test(hex)) {
    return '#' + [...hex].map(c => c + c).join('')
  }

  return null
}

/**
 * Fold an OSC 11 background-color reply into light/dark detection.
 *
 * Caches the parsed color into RAVEN_TUI_BACKGROUND and re-runs
 * detectLightMode() so the existing precedence rules apply unchanged — an
 * explicit RAVEN_TUI_THEME / RAVEN_TUI_LIGHT still wins over the measured
 * background. Returns the resolved scheme, whether it differs from the scheme
 * that was in effect, and whether the block surfaces derived from the ground
 * moved (they follow the exact color, so they can change while the scheme
 * holds). The caller re-themes when either is true. Null when the reply isn't
 * a color we can parse.
 */
export function applyDetectedBackground(
  oscData: string
): { changed: boolean; scheme: ColorScheme; surfacesChanged: boolean } | null {
  const hex = oscColorToHex(oscData)

  if (!hex) {
    return null
  }

  // Read the previous ground BEFORE caching this one — terminalBackground()
  // reads the same env slot we are about to overwrite.
  const surfacesChanged = hex !== terminalBackground()

  process.env.RAVEN_TUI_BACKGROUND = hex
  const scheme: ColorScheme = detectLightMode() ? 'light' : 'dark'
  const changed = scheme !== currentScheme()
  detectedScheme = scheme

  return { changed, scheme, surfacesChanged }
}

// ── Skin → Theme ─────────────────────────────────────────────────────

function skinColors(colors: Record<string, string>): ThemeColors {
  const scheme = currentScheme()
  const base = (scheme === 'light' ? LIGHT_THEME : DARK_THEME).color
  // A skin dresses the app; it does not own the terminal's ground. Unless the
  // skin names these two explicitly they follow the ground, same as an
  // unskinned palette.
  const surfaces = deriveSurfaces(scheme)
  const c = (k: string) => colors[k]
  const hasSkinColors = Object.keys(colors).length > 0

  const accent = c('ui_accent') ?? c('banner_accent') ?? base.accent
  const bannerAccent = c('banner_accent') ?? c('banner_title') ?? base.accent
  const muted = c('banner_dim') ?? base.muted
  const completionBg = c('completion_menu_bg') ?? base.completionBg

  const completionCurrentBg =
    c('completion_menu_current_bg') ??
    (hasSkinColors ? mix(completionBg, bannerAccent, 0.25) : base.completionCurrentBg)

  // Meta columns cascade off the matching skin key, then fall back to the
  // palette's own (distinct) meta value — so an empty skin reproduces the
  // default theme exactly while a skin that sets only the main completion bg
  // still carries it into the meta column.
  const completionMetaBg = c('completion_menu_meta_bg') ?? c('completion_menu_bg') ?? base.completionMetaBg
  const completionMetaCurrentBg =
    c('completion_menu_meta_current_bg') ??
    c('completion_menu_current_bg') ??
    (hasSkinColors ? completionCurrentBg : base.completionMetaCurrentBg)

  return {
    detailBg: c('ui_detail_bg') ?? surfaces.detailBg,
    primary: c('ui_primary') ?? c('banner_title') ?? base.primary,
    accent,
    border: c('ui_border') ?? c('banner_border') ?? base.border,
    text: c('ui_text') ?? c('banner_text') ?? base.text,
    muted,
    completionBg,
    completionCurrentBg,
    completionCurrentFg: base.completionCurrentFg,
    completionMetaBg,
    completionMetaCurrentBg,
    userBg: c('ui_user_bg') ?? surfaces.userBg,

    label: c('ui_label') ?? base.label,
    ok: c('ui_ok') ?? base.ok,
    error: c('ui_error') ?? base.error,
    warn: c('ui_warn') ?? base.warn,

    prompt: c('prompt') ?? c('banner_text') ?? base.prompt,
    sessionLabel: c('session_label') ?? base.sessionLabel,
    sessionBorder: c('session_border') ?? base.sessionBorder,

    statusBg: base.statusBg,
    statusFg: base.statusFg,
    statusGood: c('ui_ok') ?? base.statusGood,
    statusWarn: c('ui_warn') ?? base.statusWarn,
    statusBad: base.statusBad,
    statusCritical: base.statusCritical,
    selectionBg:
      c('selection_bg') ?? c('completion_menu_current_bg') ?? (hasSkinColors ? completionCurrentBg : base.selectionBg),
    selectionFg: base.selectionFg,

    diffAdded: base.diffAdded,
    diffRemoved: base.diffRemoved,
    diffAddedWord: base.diffAddedWord,
    diffRemovedWord: base.diffRemovedWord,
    shellDollar: c('shell_dollar') ?? base.shellDollar
  }
}

export function fromSkin(
  colors: Record<string, string>,
  branding: Record<string, string>,
  bannerLogo = '',
  bannerHero = '',
  toolPrefix = '',
  helpHeader = ''
): Theme {
  const d = DEFAULT_THEME

  const brand: ThemeBrand = {
    name: branding.agent_name ?? d.brand.name,
    icon: d.brand.icon,
    prompt: cleanPromptSymbol(branding.prompt_symbol, d.brand.prompt),
    welcome: branding.welcome ?? d.brand.welcome,
    goodbye: branding.goodbye ?? d.brand.goodbye,
    tool: toolPrefix || d.brand.tool,
    helpHeader: branding.help_header ?? (helpHeader || d.brand.helpHeader)
  }

  // Skins are authored in truecolor hex. The reduced tiers can't represent
  // arbitrary hex, so fall back to the curated built-in palette for that tier
  // (per product decision) — only branding + banner art carry over. The hex
  // path covers tier 3 and, harmlessly, tier 0 (codes are stripped anyway).
  const tier = activeColorTier()
  const color = tier === 1 || tier === 2 ? resolveTheme(currentScheme(), tier).color : skinColors(colors)

  return { color, brand, bannerLogo, bannerHero, yellow: yellowRamp(tier, currentScheme()) }
}
