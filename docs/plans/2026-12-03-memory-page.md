# Memory Page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Memory leaves the settings dialog and becomes a module page behind a rail row, topped by a banner whose counts switch the kind and whose letter figure re-forms per kind.

**Architecture:** The page is one new row in `state/pages.ts`; every page table (body order, Escape chain, rail mark, region goldens, island mount) derives from it. The existing `MemoryApp` island moves into the page body unchanged in behaviour, gains a `MemoryHero` banner, and loses its settings-section wiring. The figure is a pure-TS engine (`figure.ts`, unit-tested) drawn by a thin canvas component (`MemoryFigure.tsx`) that only animates while the page is open and visible.

**Tech Stack:** React 19 + TypeScript (ui-web, vite, vitest + happy-dom), Canvas 2D, plain CSS (`features/memory/styles.css`), Python 3.12 (one RPC note string), Playwright for the real-browser test.

**Spec:** `docs/specs/2026-12-03-memory-page-design.md`

## Global Constraints

- Work in a worktree cut from `origin/main` on branch `feat/memory_module_page`. ui-web needs its own `node_modules`: `cd ui-web && nice -n 19 npm ci` (never symlink into another checkout).
- Run ui-web tests as `cd ui-web && nice -n 19 npx vitest run <files>`; the full suite as `nice -n 19 npm test`. Python: `uv run pytest <files>` (never `-n 8`; keep CPU light).
- Switch labels unchanged: "Local EverOS" / "EverOS Cloud" (`gui.mem.src_local` / `gui.mem.src_cloud`).
- No RPC surface or behavior change; `MemStats` only gains the existing field `ok?: boolean`,
  and Memory descriptions point at the page.
- Source language: English in code; zh only in `i18n/messages.json`, then `npm run gen:i18n --prefix ui-tui` to regenerate `ui-tui/src/i18n/messages.generated.ts`.
- No font, image, svg or html file added (AGENTS section 7). Serif accent: `Georgia, "Times New Roman", serif`. Figure glyphs: `"Courier New", Courier, monospace`, weight 500.
- New classes carry the `mem` prefix and live in `features/memory/styles.css`; colour literals only on `--token:` lines (`scripts/check-css.mjs`).
- Banner colours (theme-independent, declared as custom properties on `.memhero`): `--memhero-from: #7E6328`, `--memhero-to: #A3884A`, `--memhero-eyebrow: #FFE9A6`, `--memhero-ink: #FFFDF5`; description at .92, count labels at .88; figure ink `#FCF8EB`, accents `#FFE9A6`, `#A8E6CF`, `#F4C4CE`.
- Commits: only after the owner says "commit" (AGENTS 3.4); Conventional Commits, ASCII only, header <= 100 chars.

## Review Focus

- A backend with nothing to read (memory off, non-EverOS backend, cloud without a key, local server down, failed stats): the banner must show dashes, disabled counts, no pressed count, no eyebrow when not EverOS, and the nebula -- never "0 0 0 0". Pinned in Task 4.
- Leaving the page mid-animation, hiding the tab, or opening settings over it: no rAF callback may run while `page.get() !== 'memoryPage'` or `document.hidden`. Pinned in Task 2.
- `html[data-motion="off"]` flipped while the page is open (Settings > General): the loop must stop and one still frame be drawn without a reload. Pinned in Task 2.
- A kind switch pressed during a morph or during a backend switch: the morph restarts from the letters' current positions (no jump), and counts are disabled while `switching`. Pinned in Tasks 1 and 4.
- A short or narrow window (1280x720, 900px wide): the banner compacts / drops the figure column and the list keeps at least five rows visible. Pinned in Task 5.

---

### Task 1: Figure engine

**Files:**
- Create: `ui-web/src/features/memory/figure.ts`
- Test: `ui-web/src/features/memory/figure.test.ts`

**Interfaces:**
- Produces:
  - `export type FigShape = 'helix' | 'bust' | 'cube' | 'crystal' | 'nebula'`
  - `export const KIND_SHAPE: Record<MemKind, FigShape>` = `{ episode: 'helix', profile: 'bust', agent_case: 'cube', agent_skill: 'crystal' }`
  - `export function shapePoints(shape: FigShape, n: number, seed: number): Float32Array` -- `3n` floats, x/y/z in [-1, 1], y down; deterministic for a seed.
  - `export interface DrawItem { x: number; y: number; size: number; alpha: number; glyph: string; tone: 0 | 1 | 2 | 3 }` (tone 0 = ink, 1..3 = accents)
  - `export class FigureEngine { constructor(opts: { count: number; seed: number; shape: FigShape; still: boolean }); morph(shape: FigShape, nowMs: number): void; enter(nowMs: number): void; setStill(still: boolean, nowMs?: number): void; setPointer(dx: number): void; frame(nowMs: number, w: number, h: number): DrawItem[] }`
  - `export const BURST_EVERY_MS = 8000`, `export const MORPH_MS = 1250`, `export const SWAY_RAD = 0.52`, `export const SPIN_RAD_S = 0.22`

- [ ] **Step 1: Write the failing tests** in `figure.test.ts`:
  - `shapePoints is deterministic and bounded`: same `(shape, 500, 7)` twice -> equal arrays; every coordinate of every shape within `[-1.05, 1.05]`; length `1500`.
  - `KIND_SHAPE maps the four kinds`: exactly the mapping above.
  - `a still engine is assembled at once`: `new FigureEngine({count: 300, seed: 1, shape: 'cube', still: true}).frame(0, 400, 228)` -> 300 items, and a second `frame(5000, ...)` returns identical x/y (no motion).
  - `items come back far to near`: for any frame, `size` is non-decreasing along the array (size grows with nearness).
  - `entry converges`: a moving engine's items at `t=0` have a larger mean distance from the canvas centre than at `t=3000`.
  - `enter replays the entry`: after convergence, `enter(10000)` -> items at `t=10000` are scattered again (mean distance back above the `t=0` value's 80%) and converged by `t=13000`.
  - `a morph ends on the new shape`: after `morph('crystal', 1000)`, `frame(1000 + MORPH_MS + 800, ...)` positions equal those of a fresh still `'crystal'` engine with the same count/seed and the same angle (expose angle via a frame at a fixed time, or compare unprojected targets through a test-only `targets()` accessor).
  - `a morph mid-flight restarts from where the letters are`: `morph('cube', 0)`, `morph('helix', 400)` -> the first item's position at `t=400` is continuous (difference to the `t=399` frame < 5px).
  - `the bust sways and the others turn`: over 20s of frames the bust's angle (test-only `angle()` accessor) stays within `±(SWAY_RAD + 0.5)`; the helix's angle increases monotonically.
  - `bursts are rare and absent when still`: count frames where accent-tinted arriving letters appear over 30s at 60fps -> 3 or 4 bursts (every `BURST_EVERY_MS`); a still engine never tints.
- [ ] **Step 2: Run and see them fail.** Run: `cd ui-web && nice -n 19 npx vitest run src/features/memory/figure.test.ts` -- Expected: FAIL, module not found.
- [ ] **Step 3: Implement `figure.ts`.** Port the shape generators and frame maths from the approved mockup's prototype engine (`bust`, `helix`, `cube` without the screen inset, `crystal`, `nebula`; perspective `f = 3.4 / (3.4 + z)`; fixed x-tilt `-0.16`; size `base*(0.72 + 0.5*front)*f`; alpha `0.14 + 0.78*front^2`; glyph swap probability `0.0016` per frame; about 2.8% of letters carry an accent; a burst re-launches 14 letters from one side). Use a seeded LCG for everything except per-frame glyph swaps, so tests are deterministic; take time only from the `nowMs` argument (no `performance.now()` inside the engine). Sizes are in CSS px; the component scales by DPR.
- [ ] **Step 4: Run and see them pass.** Same command -- Expected: PASS.
- [ ] **Step 5: Stage** `figure.ts figure.test.ts` (commit only on the owner's word).

### Task 2: Figure component

**Files:**
- Create: `ui-web/src/features/memory/MemoryFigure.tsx`
- Test: `ui-web/src/features/memory/MemoryFigure.test.tsx`

**Interfaces:**
- Consumes: `FigureEngine`, `FigShape`, `DrawItem` (Task 1); `page.get/subscribe` (`state/page.ts`).
- Produces: `export function MemoryFigure({ shape }: { shape: FigShape }): JSX.Element` -- renders `<canvas className="memfig" aria-hidden="true">`; colours read once per mount and on theme change from the canvas's computed style: `--memfig-ink`, `--memfig-acc-1..3` (set by Task 4's sheet).

- [ ] **Step 1: Write the failing tests** (happy-dom; stub `HTMLCanvasElement.prototype.getContext` to return a recorder with `fillText`, `clearRect`, `setTransform`, writable `font`/`fillStyle`; stub `requestAnimationFrame`/`cancelAnimationFrame` with a manual queue):
  - `draws nothing and schedules nothing while another page is open`: `page.show('knowledgePage')` then mount -> rAF queue empty.
  - `animates only while the memory page is open and visible`: show `memoryPage` -> one rAF queued; flush -> `fillText` called; `page.show(null)` -> queue drained and no further `fillText` after flushing; `document.hidden = true` + `visibilitychange` -> stops; back to visible -> resumes.
  - `draws one still frame when motion is off`: `document.documentElement.dataset.motion = 'off'` before mount -> `fillText` called, rAF queue empty; setting `data-motion` from `'on'` to `'off'` while running stops the loop and draws once (MutationObserver on the `data-motion` attribute).
  - `honours prefers-reduced-motion`: `matchMedia` stub returning `matches: true` -> still frame, no rAF.
  - `re-forms on a shape change without remounting`: rerender with a new `shape` -> the same canvas element, engine `morph` called (spy).
  - `replays the entry when the page reopens`: show `memoryPage`, `page.show(null)`, show `memoryPage` again -> engine `enter` called on each arrival (spy).
  - `a still figure redraws on a shape change`: motion off, rerender with a new `shape` -> `fillText` called again, rAF queue still empty.
  - `re-reads its colours on a theme change`: change `html[data-theme]` -> the next frame's `fillStyle` writes use the new computed `--memfig-ink` (stub `getComputedStyle`).
  - `tolerates a canvas with no 2d context`: `getContext` returns null -> mounts and unmounts without throwing.
- [ ] **Step 2: Run and see them fail.** `cd ui-web && nice -n 19 npx vitest run src/features/memory/MemoryFigure.test.tsx` -- FAIL.
- [ ] **Step 3: Implement `MemoryFigure`.** `ResizeObserver` on the canvas sizes the backing store to `devicePixelRatio`; pointer move over the canvas's parent feeds `setPointer`; one effect owns the loop and starts it only when `page.get() === 'memoryPage' && !document.hidden && motionOn()`, where `motionOn()` is `document.documentElement.dataset.motion !== 'off' && !matchMedia('(prefers-reduced-motion: reduce)').matches`; otherwise draw one still frame. Group `fillText` calls by font string to limit `ctx.font` writes.
- [ ] **Step 4: Run and see them pass.** Same command -- PASS.
- [ ] **Step 5: Stage** both files.

### Task 3: Memory becomes a module page

**Files:**
- Modify: `ui-web/src/state/pages.ts` (new `memoryPage` row after `knowledgePage`, escape ranks shifted, header comment rewritten)
- Modify: `ui-web/src/features/memory/manifest.ts` (`page: 'memoryPage'`, drop `host`, rewrite the comment)
- Modify: `ui-web/src/features/memory/store.ts` (export `open()`/`close()`; drop `settingsDialog.onEnter('memory', enter)`; rewrite the "section of the settings dialog" comments)
- Modify: `ui-web/src/chrome/Rail.tsx` (`memoryBtn` row after `knowledgeBtn`, `<Icon icon={BrainIcon} />`, label `gui.nav.mem`; rewrite the `NAV_ROWS` comment)
- Modify: `ui-web/src/features/settings/store.ts` (remove `'memory'` from `SectionId`, `SECTIONS`, `HOSTED`), `ui-web/src/features/settings/SettingsApp.tsx` (remove the memory icon and label rows), `ui-web/src/App.tsx` (remove `#memoryBody.spanels`, fix the "two sections" comment), `ui-web/src/styles/page.css` (remove the three `.setveil[data-section="memory"]` rules)
- Modify: `i18n/messages.json` (add `gui.page.memory` = "Memory" / "记忆"; remove `gui.settings.nav.memory`), regenerate `ui-tui/src/i18n/messages.generated.ts`
- Modify: `raven/rpc/methods/memory.py` lines with "add one in Settings > Memory." -> "add one on the Memory page."
- Tests/goldens: `ui-web/src/chrome/Rail.test.tsx`, `ui-web/src/state/escapeOrder.test.ts`, `ui-web/src/state/page.test.ts`, `ui-web/src/chrome/MoreFly.test.tsx` (if it enumerates rail rows), `ui-web/src/features/settings/SettingsApp.test.tsx`, `ui-web/src/features/memory/MemoryPage.test.tsx`, `ui-web/src/test/__golden__/region-app.txt`, `region-setVeil.txt`, new `region-memoryPage.txt`, `ui-web/scripts/__golden__/boot-stub.txt`, `boot-live-noserver.txt`

**Interfaces:**
- Produces: `export function open(): void` (= `page.show('memoryPage')` then today's `enter()` body), `export function close(): void` (= `page.show(null)`) in `features/memory/store.ts`; `PageId` now includes `'memoryPage'`; `NavButton` includes `'memoryBtn'`.

- [ ] **Step 1: Write the failing tests.**
  - `Rail.test.tsx`: `opens the memory page from its row` -- click `memoryBtn` -> `page.get() === 'memoryPage'` and the button carries `aria-current`; `orders the rows` -- `memoryBtn` immediately after `knowledgeBtn` and before `boardsBtn`.
  - `escapeOrder.test.ts`: add `#memoryPage` to its lists so `#knowledgePage` < `#memoryPage` < `#tasksBoardPage`.
  - `SettingsApp.test.tsx`: `has no memory section` -- the nav renders no `gui.settings.nav.memory`, and `SECTIONS` excludes `'memory'`.
  - `MemoryPage.test.tsx`: replace the `settingsDialog.enterSection('memory')` re-entry test with `keeps a failed switch notice across a reopen of the page` using `store.open()`; replace `mount()`'s comment and calls with `store.open()` where it stands for arrival.
- [ ] **Step 2: Run and see them fail.** `cd ui-web && nice -n 19 npx vitest run src/chrome/Rail.test.tsx src/state/escapeOrder.test.ts src/state/page.test.ts src/features/settings/SettingsApp.test.tsx src/features/memory/MemoryPage.test.tsx` -- FAIL.
- [ ] **Step 3: Make the registration change** across the files listed above, in one go (the gates hold the page table, manifests, rail and body order equal, so a partial change fails them).
- [ ] **Step 4: Regenerate goldens and i18n.** `UPDATE_REGION_GOLDENS=1 nice -n 19 npx vitest run src/test/regions.test.ts`; `npm run build && node scripts/boot-snapshot.mjs dist/index.html --update` (and the `--url`/`--golden scripts/__golden__/boot-live-noserver.txt` form as its header shows); `npm run gen:i18n --prefix ../ui-tui`. Read each golden diff: only the rail row, the new section and the removed `#memoryBody` box may change.
- [ ] **Step 5: Run the gates and the touched tests.** `nice -n 19 npm test` (vitest's default include also runs `scripts/gates/*.test.mjs`); `node scripts/check-css.mjs && node scripts/check-class-namespace.mjs && node scripts/check-page.mjs`; `npm run type-check && npm run lint`; `npm run lint:i18n --prefix ../ui-tui`; `cd .. && uv run pytest tests -k "memory and rpc" -q`. Expected: all green.
- [ ] **Step 6: Stage.**

### Task 4: The banner and the page layout

**Files:**
- Create: `ui-web/src/features/memory/MemoryHero.tsx`, `ui-web/src/features/memory/styles.css`
- Modify: `ui-web/src/features/memory/MemoryPage.tsx` (page bar, banner, side column without `.memstats`, profile solo), `ui-web/src/features/memory/types.ts` (`MemStats.ok?: boolean`), `i18n/messages.json` (+ regenerate), `ui-web/src/features/memory/__snapshots__/MemoryPage.test.tsx.snap`
- Test: `ui-web/src/features/memory/MemoryHero.test.tsx`, `ui-web/src/features/memory/MemoryPage.test.tsx`

**Interfaces:**
- Consumes: `MemoryFigure` (Task 2), `KIND_SHAPE` (Task 1), `store.setKind`, `store.MemoryState`.
- Produces: `export function MemoryHero({ s }: { s: store.MemoryState }): JSX.Element`; `export function heroState(s: store.MemoryState): { readable: boolean; source: string | null; shape: FigShape }` where `readable` is false for note / error / down / cloud-key panel / local-start panel / `switching` / `stats?.ok === false`, `source` is `'gui.mem.src_local'` / `'gui.mem.src_cloud'` for `everos` / `everos-cloud` and null otherwise, and `shape` is `KIND_SHAPE[s.kind]` when readable else `'nebula'`.
- New i18n keys: `gui.mem.hero_eyebrow` = "[ Kept by {source} ]" / "[ 由{source} 保存 ]"; `gui.mem.hero_title` = "What Raven {accent}" / "Raven 记得什么"; `gui.mem.hero_title_accent` = "remembers" / "" ; `gui.mem.hero_sub` = "Every session leaves a trace: episodes, a profile of you, and the cases and skills learned from them." / "每次会话都会留下痕迹：经历、你的画像，以及从中学到的经验和技能。"

- [ ] **Step 1: Write the failing tests** in `MemoryHero.test.tsx` (same install/mount helpers as `MemoryPage.test.tsx`):
  - `counts are the kind switch`: stats `{ok: true, backend: 'everos', episodes: 2329, profiles: 1, agent_cases: 148, agent_skills: 50}` -> four buttons reading `2,329`, `1`, `148`, `50` over `gui.mem.tab_*`; the episode one `aria-pressed="true"`; clicking the cases one calls `list` with `agent_case`.
  - `no store to read shows dashes`: each of (a) stats `{ok: false, note: 'off', ...zeros}`, (b) list rejects (error frame), (c) `backend: 'everos-cloud', cloud_key_set: false`, (d) `backend: 'everos', local_running: false` -> four `—`, all buttons disabled, none pressed, and `heroState(...).shape === 'nebula'`.
  - `names the backend only when it is EverOS`: `backend: 'everos'` -> eyebrow text contains `gui.mem.src_local`; `backend: 'everos-cloud'` -> `gui.mem.src_cloud`; `backend: null` and `backend: 'mem0'` -> no `.memhero-eyebrow` element.
  - `disables the counts during a switch`: during `switching` -> dashes and disabled.
  - `MemoryPage.test.tsx`: `puts the source switch in the page bar` (`.page-bar .memsrc` exists, `.two-pane-side .memsrc` does not); `draws the profile across the whole pane` (kind `profile` -> `.two-pane.two-pane-solo`, no `.two-pane-side`); update `keeps its rendered shape` snapshot.
- [ ] **Step 2: Run and see them fail.** `cd ui-web && nice -n 19 npx vitest run src/features/memory` -- FAIL.
- [ ] **Step 3: Implement.** `MemoryApp` renders `<div className="memory-page">` with: `.page-bar` (`h2.page-bar-title` `t('gui.page.memory')`, `.page-bar-end` holding `BackendSwitch` and `ChangeCloudKey`; the notice / error lines under the bar, right-aligned), `MemoryHero`, then today's state switch (unchanged branches) with `MemSide` minus `.memstats`, and profile through `TwoPane` without `side`. `MemoryHero`: grid text + figure; the title renders `hero_title` with `{accent}` replaced by a `<span className="memhero-accent">` holding `hero_title_accent` (empty in zh, so no span). `styles.css`: `.memhero` tokens and layout (228px, radius 18px, `grid-template-columns: minmax(0,1fr) 420px`, gradient `var(--memhero-from)` 0%/42% -> `var(--memhero-to)`), `--memfig-*` tokens, `.memkpi` hairline dividers and the 24px underline, the list column at 372px on this page; `@media (max-height: 800px)` compact banner (132px, description hidden); a container query or media query dropping the figure column when the text column would fall under 420px, with the four counts wrapping to 2x2 before any count ellipsizes; the page fills the frame's height so the two-pane takes the rest.
- [ ] **Step 4: Run and see them pass.** `nice -n 19 npx vitest run src/features/memory` -- PASS. Then `nice -n 19 npm test`, `node scripts/check-css.mjs`, `node scripts/check-class-namespace.mjs`, `npm run type-check && npm run lint`, `npm run lint:i18n --prefix ../ui-tui` -- all green.
- [ ] **Step 5: Stage.**

### Task 5: Real-browser paint facts

**Files:**
- Create: `tests/integration/test_web_memory_page_real_browser.py`

**Interfaces:**
- Consumes: `ui-web/src/styles/page.css`, `ui-web/src/features/memory/styles.css` (spliced in `build.py`'s order), the banner markup Task 4 renders (copy it as a static fixture string, as `test_web_skills_page_real_browser.py` does).

- [ ] **Step 1: Write the tests** (same skip/CI-fail contract and markers as `test_web_skills_page_real_browser.py`):
  - `test_banner_text_contrast`: for the eyebrow, title, description and a count label, compute the contrast of the computed colour (alpha-composited) against the banner's computed background at the element's left edge (sample the gradient by computing `--memhero-from`/`--memhero-to` at the element's x fraction) -> every ratio >= 4.5.
  - `test_short_window_compacts_banner`: viewport 1280x720 -> banner height <= 140px, description `display: none`; viewport 1440x860 -> banner height 228px.
  - `test_narrow_page_drops_figure_column`: page width 900px -> `.memhero .memfig` not displayed, text column width >= 420px.
  - `test_list_keeps_five_rows`: at 1280x720 with ten fixture rows, at least five `.two-pane-row` boxes lie fully inside the list's visible rect.
- [ ] **Step 2: Run.** `uv run pytest tests/integration/test_web_memory_page_real_browser.py -q` -- Expected: PASS (or a clean skip with the reason if no browser outside CI).
- [ ] **Step 3: Verify the figure by eye** (not committed): run `vite` with a scratch config (`cacheDir` under `/tmp`, `proxy: {}`, port 5281, `?stub=1`), mount a standalone page that renders `<MemoryFigure shape=...>` for each shape inside `.memhero`, and shoot it with Playwright at DPR 2 after 2s; then press each count on the stub page and confirm the canvas pixels change. Measure frame cost by wrapping `requestAnimationFrame` (median and p95 over 5s) -> p95 < 10ms.
- [ ] **Step 4: Stage.**

### Task 6: Whole-branch check and hand-off

- [ ] **Step 1: Re-sync with main.** `git fetch origin main`; `git merge-tree --write-tree HEAD origin/main` (git >= 2.38; otherwise the old three-argument form) -> clean, or rebase and re-run Task 3 Step 5 and Task 4 Step 4.
- [ ] **Step 2: Repo gates.** `make check-source-language` (three-dot diff against `origin/main`), `make check-large-files`, `make lint-ui`, `make lint-tui`.
- [ ] **Step 3: Deploy for the owner's look** (only if asked): build the worktree's dist and point the live :18792 pair at it with the overlay switch the owner already uses; report the URL.
- [ ] **Step 4: Report** the measured results, screenshots in light and dark, and the staged diff summary; wait for the commit word.
