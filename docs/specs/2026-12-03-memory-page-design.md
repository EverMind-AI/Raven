# Memory page: a module page with a letter-figure banner -- design

Status: accepted (owner, 2026-12-03). Reverses one part of #591 (2026-09-21), which moved
schedules, channels and memory into the settings dialog: memory comes back out as a page;
schedules stay where they are.

## 1. Why

Memory is not a set-once setting. The section holds 2,000+ episodes, a profile, cases and
skills that a reader browses, searches and reads -- the same kind of visit Knowledge gets,
and Knowledge already has a rail row for exactly that reason (`state/pages.ts` header). Inside
the dialog the list is 286px wide and the reading pane is squeezed into a modal.

The page also gets a visual identity drawn from the EverOS / EverMe product cards: a figure
made of typewriter capitals, which re-forms when the reader switches memory kind. The motion
has one job -- to show that the four kinds are four views of one memory -- and is otherwise
quiet.

## 2. Goals, non-goals, anti-goals

Goals
- A `Memory` rail row between Skills & Tools and Task Board opens a module page.
- The page carries everything the settings section does today: the local/cloud switch, the
  four kinds with counts, semantic search, paging, the reading pane (score strip, approach,
  key insight, profile key-values), the cloud key panel, the local start panel, the
  not-connected note and the error frame.
- A banner on top of the page: eyebrow, title, one-line description, the four counts as the
  kind switch, and the letter figure on the right that morphs per kind.

Non-goals
- No RPC surface or behavior change. The two `note` strings in
  `raven/rpc/methods/memory.py` and the Memory schema descriptions move the reader to the
  Memory page.
- The switch labels stay as they are ("Local EverOS" / "EverOS Cloud", zh
  "本地 EverOS" / "EverOS 云端"; owner, 2026-12-03).
- Figure positions carry no data: no embedding coordinates, no per-memory placement.
- Schedules and the onboarding wizard's memory step (`SetupBodies.tsx` `MemoryStepBody`,
  which is the embedding-model row) are untouched.

Anti-goals (a failure even if it works)
- Small text on the banner under 4.5:1.
- Motion when the reader asked for none (`prefers-reduced-motion`, or the page's own
  `html[data-motion="off"]`).
- A figure that keeps drawing while nobody can see it (another page open, tab hidden).
- Two entries for memory (rail row AND settings section): the section leaves the dialog.

## 3. Approach

One banner over the existing list and reading pane, whose counts are the kind switch and
whose single figure re-forms per kind (option A, ruled 2026-12-03). The banner is short so
the list keeps its height; the motion is attached to the one action the banner offers.

## 4. The design

### 4.1 Page registration

- `state/pages.ts` gains a row `{ id: 'memoryPage', bodyId: 'memoryBody', navButtons:
  ['memoryBtn'], ... head: 'gui.page.memory', aria: 'gui.page.memory' }`, placed after
  `knowledgePage` in body order. Its `escapeRank` sits between Knowledge and the task board
  (the existing ranks shift by one). The header comment's "Five pages and four rail rows" and
  "Schedules and memory are sections of the settings dialog" are rewritten to the new truth.
- `features/memory/manifest.ts`: `page: 'memoryPage'`, no `host`.
- `chrome/Rail.tsx` `NAV_ROWS`: a `memoryBtn` row after `skillsToolsBtn` (the Knowledge row
  lives in the rail's More fold, `chrome/MoreFly.tsx`), label key
  `gui.nav.mem` (exists, currently unused: "Memory" / "记忆"), icon: the glyph the settings
  nav draws for its Memory row today. The `NAV_ROWS` comment is rewritten.
- `features/memory/store.ts` exports `open()` (`page.show('memoryPage')` + today's `enter()`
  body) and `close()`, mirroring `features/knowledge/store.ts`. The
  `settingsDialog.onEnter('memory', enter)` registration goes away.

### 4.2 Leaving the settings dialog

- `features/settings/store.ts`: `'memory'` leaves `SectionId`, `SECTIONS` and `HOSTED`.
- `App.tsx`: the `#memoryBody.spanels[data-for="memory"]` box beside `#spanels` goes.
- `styles/page.css`: the three `.setveil[data-section="memory"] ...` rules go.
- The settings nav label `gui.settings.nav.memory` becomes unused and is removed (the i18n
  gate decides whether an orphan key fails).
- `settingsDialog.requestRefresh()` after a backend switch stays. It asks the settings
  island to reload its snapshot, which it does only while the dialog is up (opening the
  dialog reloads it anyway). What a switch changes in that snapshot is the `settings.everos`
  answer, from which the Model settings section draws its EverOS role rows (under a backend
  other than local EverOS at most the embedding row remains), and the `settings.everosCloud`
  status, which no section draws (`CloudCard.tsx` is mounted nowhere). So the call matters
  only for a dialog opened while a switch was still in flight.

### 4.3 Page layout

Inside the shared module frame (`.page > .work > .wrap`, held by
`module-page-frame-css`), top to bottom:

1. `page-bar`: `h2.page-bar-title` "Memory" / "记忆"; at the end, today's `BackendSwitch`
   (`.memsrc`), unchanged.
2. The banner (section 4.4).
3. Today's content below it, unchanged in behaviour: the two-pane list + reading pane, or
   whichever full-pane state applies (cloud key panel, local start panel, note, error,
   switching wait). The `.memstats` kind switch leaves the side column (the banner's counts
   replace it). Profile, which has one item and no list, renders in the solo two-pane
   (`TwoPane` with no `side`) instead of an empty left column.
4. The two-pane fills the remaining height; the list column widens from 286px to ~372px on
   this page.

### 4.4 The banner

Layout: a 228px-tall card, radius 18px, grid `minmax(0,1fr) 420px`; text on the left, the
figure canvas on the right.

- Eyebrow, bracketed: `[ Kept by {source} ]` / `[ 由{source} 保存 ]`, where `{source}` is the
  switch's own label for the active backend. No timestamp: `memory.stats` has no
  last-written field and this design adds none. When the active backend is not one of the two
  EverOS names (memory off, another backend, a fixture, a failed stats read) the eyebrow is
  not drawn.
- Title: "What Raven *remembers*" -- the italic word in a serif (`Georgia, "Times New Roman",
  serif`; no font files are added, AGENTS section 7). zh: "Raven 记得什么", no italic word
  (an italic Latin serif does not apply to CJK).
- Description, one sentence that names no backend, so it stays true on any of them: "Every
  session leaves a trace: episodes, a profile of you, and the cases and skills learned from
  them." / zh "每次会话都会留下痕迹：经历、你的画像，以及从中学到的经验和技能。"
- Counts: four buttons in a row, divided by hairlines, each the count over the kind's name
  (the existing `gui.mem.tab_*` keys); `aria-pressed` marks the current kind, drawn as a 24px
  underline. Pressing one calls `store.setKind`.
- Counts when there is no store to read. `memory.stats` answers `ok: false` with four literal
  zeros when it carries a `note` or a kind's read failed, and four zeros under "not
  connected" read as loss -- the reason today's section hides the counts in those states. So
  the banner reads `ok` (an existing field; `MemStats` gains `ok?: boolean`, no RPC change)
  and, whenever the page shows a full-pane state (note, error, down, cloud key panel, local
  start panel) or a switch is in flight, every count reads "—", every count button is
  disabled, none is pressed, and the figure is the nebula.
- Colours: a gradient from `#7E6328` (left, under all text) to `#A3884A` (right, under the
  figure); eyebrow `#FFE9A6`; text `#FFFDF5` at .92 (description) / .88 (count labels).
  Measured: every text pair >= 4.5:1. The banner keeps the same colours in light and dark
  themes. Every literal goes through new tokens, declared once as custom properties on
  `.memhero` in `features/memory/styles.css`: the banner does not follow the theme, so no
  theme block carries them (the colour gate admits a literal only on a custom-property line;
  `css-tokens` requires each read token to exist).
- Narrow widths: below a page width where the text column would be narrower than ~420px, the
  figure column is dropped and the text takes the whole card; the counts wrap to 2x2 before
  they ellipsize. Exact breakpoints are the builder's.
- Short windows: the banner gives up height before the list does, which is why A was picked.
  Below a window height of about 800px the banner compacts to ~132px: the description is
  hidden, the title and counts share the text column, the figure shrinks with the card. At
  1440x860 (the owner's screen) the full banner stands.

### 4.5 The letter figure

A canvas component in `features/memory/` (component + a pure-TS engine module, so the shape
and projection maths are unit-testable without a canvas).

- Points: ~1,800 per figure, each drawn as one capital A-Z in `"Courier New", Courier,
  monospace`, weight 500, ~8px at DPR 1. Depth sets size (x0.72..1.22) and alpha
  (front-squared), back-to-front order each frame. Ink `#FCF8EB`; about 3% of letters carry
  an accent (pale yellow, mint, pink).
- Shapes per kind: episodes -> helix (time), profile -> head-and-shoulders bust, cases ->
  cube, skills -> octahedron crystal. A nebula (concentric shells) stands for the states with
  no kind to show (note, error, key panel, local start).
- Motion:
  - Entry: letters converge from a scattered sphere into the shape (~1.25s ease-out, per-letter
    delay up to 0.7s).
  - Idle: slow turn about the vertical axis (~0.22 rad/s); the bust sways +/-0.52 rad instead,
    because side-on it reads as a column. A letter occasionally swaps glyph. The pointer over
    the banner adds a small parallax tilt.
  - Kind switch: the same letters flow from the old shape to the new one (each letter keeps
    its index; same easing), briefly tinted pale yellow while they travel.
  - Ambient burst: about every 8s, ~14 letters arrive from one side in an accent colour and
    settle into the shape. Decoration only: it is tied to no read and claims no meaning. Not
    drawn in the still frame.
- Still frame: under `prefers-reduced-motion: reduce` or `html[data-motion="off"]`, draw one
  assembled frame (and redraw it on kind switch, resize, theme change); no loop.
- Lifetime: the animation loop runs only while `memoryPage` is the open page and
  `document.visibilityState === 'visible'`; it stops on page leave and resumes on return. The
  canvas follows its box with a `ResizeObserver` and renders at `devicePixelRatio`.
- Budget: under 10ms per frame at p95 in headless Chromium without a GPU at DPR 2 (the
  mockup engine measured a 5ms median, 9.6ms p95). Pre-rendering the 26 glyphs per size bucket to sprites is an allowed optimisation.
- Accessibility: the canvas is `aria-hidden`; the banner's text and buttons carry all the
  meaning.

### 4.6 Copy

New keys: `gui.page.memory` ("Memory" / "记忆"), the eyebrow, title (en with the italic
part separable), description. `gui.nav.mem` is reused for the rail row. Python: the two notes
in `raven/rpc/methods/memory.py` become "EverOS Cloud has no API key yet; add one on the
Memory page." (any test asserting the old sentence moves with it).

## 5. Constraints

- `ui-web` conventions and gates: domain manifest + page table equality
  (`domain-registration`, `domain-shape`, `rail-nav-registry`), body order (`boot-order`,
  `state/portals.ts`), module frame (`module-page-frame-css`), class namespace (`mem` prefix,
  declared in the manifest), CSS token and contrast gates, first-frame literals, i18n keys,
  island language subscription. Goldens that change: `region-app.txt` (rail row, new
  section), `region-setVeil.txt` (box removed), boot goldens.
- Source language: en strings in code, zh only in the i18n catalogue (AGENTS section 1.3).
- No new runtime dependency; no font or image file added (AGENTS section 7).
- happy-dom has no canvas or layout: the figure is verified in a real browser (vite stub page
  + Playwright), the engine by unit tests.

## 6. Owner decisions

- 2026-12-03: option A of the mockup round.
- 2026-12-03: the switch labels stay ("Local EverOS" / "EverOS Cloud").
- 2026-12-03: the ambient burst stays as decoration, at a low rate, with no data behind it;
  the page adds no stats polling.

## 7. Placement details

The switch's notice and error lines and the "Change key" link sit under the page bar,
right-aligned with the switch. The entry animation replays on each page open. The figure is
verified in a standalone page that mounts only the figure: the stub page's memory fixture
answers "no engine" and can only show the nebula.

## 8. Left to the builder

Breakpoints and the exact narrow layout; token names; the engine's module split; particle
count and glyph sprite caching within the cost above; test layout beyond the gates named;
where the settings nav icon glyph lives once the settings row is gone (move it, do not copy).
