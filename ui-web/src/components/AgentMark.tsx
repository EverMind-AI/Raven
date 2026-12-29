/* Agent branding for the roster, on the same terms as ProviderMark.tsx. */

import { useState, useSyncExternalStore } from 'react'

import { assetStamp } from '../lib/assetStamp'
import { avatars } from '../state/look'

import type { JSX } from 'react'

/* Keyed by preset, never by the row's name. What a row draws is a fact about
   the package behind it, and a configured row's name is the user's to change,
   so a renamed row keeps its brand and a hand-written row that merely spells
   itself `codex` gets none -- the boundary ACP_REGISTRY_INSTALL_HINTS draws for
   the same reason.

   Filenames are upstream's, verbatim, so one `cmp` against
   @lobehub/icons-static-svg settles provenance for every file here on the
   terms LICENSES/README.md already records for the provider marks. The
   exceptions are miromind.svg, which that package does not carry and which is
   MiroMind's own favicon, also verbatim; dsh.svg, the favicon DSH's own web
   app ships, verbatim too; minimax-code.svg, the product icon's app artwork,
   resampled inside an SVG wrapper; and kiro.svg, Kiro's own icon.svg from the
   vendor site, copied verbatim.

   `tone` says what the file is made of, which is a fact about the file rather
   than a preference -- tests/test_ui_agent_marks.py derives each one from the
   shapes in the SVG it names. Three answers, because an <img> resolves
   `currentColor` against its own document rather than the page and so renders
   it black:

   - absent: every shape carries its own fill.
   - `mono`: every shape is `currentColor`, so the file draws black.
   - `hybrid`: some shapes are, some are not. Only qoder: brand green beside one
     tone the vendor means to follow the page's text.

   No rule reads it back any more. Every mark sits on a light plate in both
   themes (page.css, `.agent-mark`), because recolouring a mark for a dark
   ground is a per-file guess: inverting a mono illustration gives its negative
   and rotating qoder's hue back lands on a different green. The attribute
   stays as the file's fact, for the test that ties each tone to its file.

   A `mirasim_` row is the agent of the same name run through Mira, so it
   wears that agent's mark; the row's name already says the route. DSH (the
   DeepSeek Harness) wears its own mark, the one-ink whale its web app serves
   as its favicon, rather than DeepSeek's colour one: the harness is a product
   of its own, and that is the mark it gives itself. */
const MARKS: Record<string, { file: string; tone?: 'mono' | 'hybrid' }> = {
  antigravity: { file: 'antigravity-color' },
  claude_code: { file: 'claudecode-color' },
  codebuddy: { file: 'codebuddy-color' },
  codex: { file: 'codex-color' },
  dsh: { file: 'dsh' },
  github_copilot: { file: 'copilot-color' },
  grok: { file: 'grok', tone: 'mono' },
  hermes: { file: 'hermesagent', tone: 'mono' },
  kimi_code: { file: 'kimi', tone: 'mono' },
  kiro: { file: 'kiro' },
  minimax_code: { file: 'minimax-code' },
  mirothinker: { file: 'miromind' },
  openclaw: { file: 'openclaw-color' },
  opencode: { file: 'opencode', tone: 'mono' },
  pi: { file: 'pi', tone: 'mono' },
  qoder: { file: 'qoder-color', tone: 'hybrid' },
  qwen_code: { file: 'qwen-color' },
}

/* Raven's own agents, which carry no preset because there is no third-party
   package behind them to name: `builtin` is this process and `vendored` is a
   Discovered agent under `agents/`. Each is a fact the server asserts about what
   the row runs, exactly as a preset is, so it picks a mark on the same terms --
   and a hand-written row that merely spells itself `Raven-Code` still gets
   none, because `own` is false for it and the flag is read before any name.

   raven.svg is this project's own mark rather than upstream's, so the `cmp`
   against @lobehub/icons-static-svg that settles provenance for the files above
   does not apply to it and LICENSES/README.md counts it separately. It answers
   the theme from a prefers-color-scheme rule inside the file, the way
   miromind.svg does; the tile pins that scheme light, so on its light plate the
   raven is black under either theme, as the app icon draws it.

   It stays the fallback for an own row `OWN_MARKS` does not name -- the
   built-in `raven` row itself, an unfamiliar Discovered agent, and
   `Raven-PPT`, which is hidden from the roster. */
const OWN_MARK: { file: string } = { file: 'raven' }

/* Keyed by display name, unlike `MARKS`: the manifest under `agents/` supplies
   that name, and it is what the roster and the waterfall carry. `own` has
   already established the row is one of raven's own, so this is a lookup inside
   that set, not the name-only test `MARKS` refuses. */
const OWN_MARKS: Record<string, { file: string }> = {
  'Raven-Research': { file: 'raven-research' },
  'Raven-Code': { file: 'raven-code' },
  'Raven-Design': { file: 'raven-design' },
  'Raven-Oncall': { file: 'raven-oncall' },
}

/* The name reaches here in two shapes: the roster's display name, and an
   instance name a caller chose for the run -- a model or user may number two
   runs of one agent (`Raven-Design-1`). Normalise case and separators, then
   try the bare word and the word without that trailing number. The runtime's
   own minted handles end in six hex characters (`raven-design-a1b2c3`), so
   this does not shorten those; the waterfall prefers the record's `meta.agent`,
   which is the canonical display name. `hasOwn` for the reason `markFor`
   records below -- a bare index answers `constructor` from the prototype. */
const OWN_BY_WORD: Record<string, { file: string }> = Object.fromEntries(
  Object.entries(OWN_MARKS).map(([name, mark]) => [name.toLowerCase().replace(/[^a-z0-9]+/g, '-'), mark]),
)

function ownMarkFor(agent?: string | null): { file: string } {
  if (!agent) return OWN_MARK
  const word = agent.trim().toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
  for (const key of [word, word.replace(/-\d+$/, '')]) {
    if (Object.hasOwn(OWN_BY_WORD, key)) return OWN_BY_WORD[key]!
  }
  return OWN_MARK
}

/* The group card's mark: one tile standing for the `mirasim_*` rows the
   reader has not picked an agent out of yet.

   Outside `MARKS` on purpose, and parsed separately in the test that reads this
   file, for the reason `OWN_MARK` is: that table's contract is that it equals
   the static third-party presets one for one, and this stands for the Mira
   family at once. It is Mira's own file, from `https://mira.pro/icon.svg` --
   the handwritten "m" the vendor's own `marks.tsx` draws -- copied byte for byte
   except for the comment the site carries. It answers the theme from a
   `prefers-color-scheme` rule inside itself, the way raven.svg and
   miromind.svg do. */
const GROUP_MARK: { file: string } = { file: 'mirasim' }

/* Mira's preset keys are discovered from the host (`mirasim_<agent-id>`), so
   their marks are keyed by agent id rather than spelled into `MARKS`. An agent
   id the table does not know still wears Mira's own mark rather than a generic
   glyph: it is a row Mira runs either way. */
const MIRASIM_MARKS: Record<string, { file: string; tone?: 'mono' | 'hybrid' }> = {
  antigravity: { file: 'antigravity-color' },
  claude: { file: 'claudecode-color' },
  codebuddy: { file: 'codebuddy-color' },
  codex: { file: 'codex-color' },
  dsh: { file: 'dsh' },
  grok: { file: 'grok', tone: 'mono' },
  kimi: { file: 'kimi', tone: 'mono' },
  minimax: { file: 'minimax-code' },
  opencode: { file: 'opencode', tone: 'mono' },
  pi: { file: 'pi', tone: 'mono' },
  qwen: { file: 'qwen-color' },
  zcode: { file: 'zai', tone: 'mono' },
  'acp-raven-code': { file: 'raven-code' },
}

/* The preset key the group card is drawn under. Not a preset: no row carries
   it, and `subagents.list` never sends one. It exists so the group card can
   reach `AgentMark` through the same door every other mark does. */
export const MIRASIM_GROUP = 'mirasim'

/* Spelled once, because four call sites read it off three different row types
   and a fifth that forgets a flag loses the mark on a whole class of rows while
   the others keep working -- a difference nobody reviewing one line would see.
   `own` is the server's semantic answer, and the only flag set on a shipped
   product its installer registered as a plain config row; the provenance flags
   stay for a server that predates it. */
export const isOwnAgent = (row?: { own?: boolean; builtin?: boolean; vendored?: boolean } | null): boolean =>
  !!(row?.own || row?.builtin || row?.vendored)

/* `hasOwn`, not a bare index: a preset reaches this from config, and every
   object literal answers `constructor`, `toString` and `__proto__` from its
   prototype -- truthy, with no `file`, which renders a broken image at
   assets/agents/undefined.svg. raven.config.schema._resolve_preset_provenance
   refuses an unknown preset today, so nothing reaches here through config; that
   is a guard in another language with nothing tying it to this one, and this
   costs a call. `noUncheckedIndexedAccess` does not cover it -- it models the
   miss, not the inherited hit. */
function markFor(
  preset?: string | null, own?: boolean, agent?: string | null,
): { file: string; tone?: 'mono' | 'hybrid' } | undefined {
  if (own) return ownMarkFor(agent)
  if (preset === MIRASIM_GROUP) return GROUP_MARK
  if (preset?.startsWith(`${MIRASIM_GROUP}_`)) {
    const id = preset.slice(MIRASIM_GROUP.length + 1)
    return Object.hasOwn(MIRASIM_MARKS, id) ? MIRASIM_MARKS[id]! : GROUP_MARK
  }
  return preset && Object.hasOwn(MARKS, preset) ? MARKS[preset] : undefined
}

let calm: MediaQueryList | null | undefined

function motionQuery(): MediaQueryList | null {
  if (calm === undefined) {
    calm = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-reduced-motion: reduce)')
      : null
  }
  return calm
}

function watchMotion(listener: () => void): () => void {
  const query = motionQuery()
  if (!query) return () => {}
  query.addEventListener('change', listener)
  return () => query.removeEventListener('change', listener)
}

function motionReduced(): boolean {
  return !!motionQuery()?.matches
}

type Activity = 'live' | 'hover' | 'still'

function Avatar({ file, activity }: { file: string; activity: Activity }): JSX.Element {
  const { flat, paused } = useSyncExternalStore(avatars.subscribe, avatars.get)
  const reduced = useSyncExternalStore(watchMotion, motionReduced)
  const [hover, setHover] = useState(false)
  const [stillLoaded, setStillLoaded] = useState<string | null>(null)
  const moving = !paused && !reduced && (activity === 'live' || (activity === 'hover' && hover))
  const stillPath = flat ? `assets/agents/${file}.svg` : `assets/avatars/${file}-still.webp`
  const movingPath = flat ? `assets/avatars/${file}.svg` : `assets/avatars/${file}.webp`
  /* Decode the small still first, so the welcome flock does not start five
     animated WebPs at once; the animation replaces it once the still is up. */
  const src = moving && stillLoaded === stillPath ? movingPath : stillPath
  return (
    <img
      alt=""
      draggable="false"
      loading="lazy"
      decoding="async"
      src={src + assetStamp()}
      onLoad={src === stillPath ? () => setStillLoaded(stillPath) : undefined}
      onPointerEnter={activity === 'hover' ? () => setHover(true) : undefined}
      onPointerLeave={activity === 'hover' ? () => setHover(false) : undefined}
    />
  )
}

export function agentMarkPath(preset?: string | null, own?: boolean, agent?: string | null): string | null {
  const mark = markFor(preset, own, agent)
  return mark ? `assets/agents/${mark.file}.svg` : null
}

/* The generic glyph, for a row with neither a preset nor one of raven's own
   flags behind it: an agent the user configured themselves, and a group that
   exists only because an instance reported it -- `InstanceRow` carries no
   preset, so a group with no registration has nothing to look up. */
function BotIcon(): JSX.Element {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
      <rect x="5" y="7" width="14" height="11" rx="3" />
      <path d="M9 12h.01M15 12h.01M12 7V4M9 18v2M15 18v2" />
    </svg>
  )
}

/* One slot for both shapes, which is what keeps a roster of presets and
   hand-written rows starting its names at one x. The size lives on the slot,
   not on what fills it.

   `own` is the row's ownness flags, not a name test: it is resolved by the
   caller because those flags live on the row and their spelling is the
   server's, not this module's. */
export function AgentMark({
  preset, own, agent, badge, activity,
}: { preset?: string | null; own?: boolean; agent?: string | null; badge?: string | null; activity?: Activity }): JSX.Element {
  const mark = markFor(preset, own, agent)
  /* The overlaid mark, for an agent that reaches the reader through another
     one: the plate keeps the route's mark and the badge names the agent. Both
     files are already in the table -- the route's and the agent's -- so this
     draws a composite out of what ships rather than adding a third file per
     agent, which is also why the pair is a prop and not a second table. */
  const over = badge ? markFor(badge) : undefined
  return (
    <span className="agent-mark" aria-hidden="true">
      {activity && own && mark ? (
        <Avatar file={mark.file} activity={activity} />
      ) : mark ? (
        <img
          src={`assets/agents/${mark.file}.svg${assetStamp()}`}
          alt=""
          draggable="false"
          data-agent={preset}
          data-tone={mark.tone}
        />
      ) : <BotIcon />}
      {over ? (
        <span className="agent-mark-badge">
          <img
            src={`assets/agents/${over.file}.svg`}
            alt=""
            draggable="false"
            data-agent={badge}
            data-tone={over.tone}
          />
        </span>
      ) : null}
    </span>
  )
}
