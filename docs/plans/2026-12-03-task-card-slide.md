# Task cards slide to their new places -- implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When the Task Board replaces a board, every Tasks-panel card that
changes place slides from its old place to its new one instead of jumping.

**Architecture:** A layout effect in `BoardList` records each moving item's
layout offsets in a map keyed by group id (plus one fixed key for the Completed
fold button). On a commit where the board object identity changed, it starts a
Web Animations transform from the previous offset to zero; on any other commit
it only refreshes the map. `.tkboard` becomes the offset parent.

**Tech Stack:** React 19.2 + TypeScript, Web Animations API (`Element.animate`),
vitest + happy-dom, plain CSS.

**Spec:** `docs/specs/2026-12-03-task-card-slide-design.md`

## Global Constraints

- Source and comments are English (AGENTS.md section 1).
- No new dependency, no server/RPC/board-ordering change.
- Tests stay in `ui-web/src/features/tasks/BoardList.test.tsx` (AGENTS.md
  section 5.1), run with `cd ui-web && npm test -- <path>`.
- `prefers-reduced-motion: reduce` means no animation, always.
- Do not commit or push without the owner's explicit word (AGENTS.md sections
  3.4 and 3.6). Each task ends by reporting its diff and test output.
- Branch `feat/task_card_flip_slide`, cut from `origin/main` after the owner
  confirms the base (AGENTS.md section 2.2).

## Review Focus

1. A board update landing while a card is still moving: the first animation is
   cancelled, its raised stacking cleared, and the new one starts from the
   layout offset rather than from the old visual frame.
2. A reader with `prefers-reduced-motion: reduce`: nothing animates, and the
   position map is still refreshed so a later preference change measures right.
3. A conversation switch: a new conversation's first board must not animate
   from the old conversation's coordinates.
4. A group joining an open Completed fold: it is a different DOM node on the
   other side of the fold, so the map must be keyed by group id, not element.
5. A local re-layout (opening a thread) immediately before a board update: the
   local commit must refresh the map, or the update animates from stale
   coordinates.

Task 1 owns tests 1, 2, 3 and 5; Task 2 owns test 4.

---

### Task 1: Slide reordered group cards

**Files:**
- Modify: `ui-web/src/features/tasks/BoardList.tsx`
- Modify: `ui-web/src/features/tasks/styles.css` (the `.tkboard` rule, about
  line 671)
- Test: `ui-web/src/features/tasks/BoardList.test.tsx`

**Interfaces:**
- Produces: `data-slide="g:<group id>"` on every `.tkgcard`; module constant
  `SLIDE_MS = 280`; helper `calm(): boolean`; the layout effect in `BoardList`.
- Consumes: the existing `list` ref; `s.board` from the existing
  `useSyncExternalStore(store.subscribe, store.get)`; `TaskBoard` from
  `./types`.

- [ ] **Step 1: Add the failing tests**

Append a new describe to `BoardList.test.tsx`, after the existing
`describe('the group cards', ...)`:

```tsx
describe('cards moving when the board is replaced', () => {
  type Slide = {
    el: HTMLElement
    from: string
    opts: KeyframeAnimationOptions
    cancelled: boolean
    finish(): void
  }

  let slides: Slide[] = []
  const was = {
    animate: Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'animate'),
    offsetTop: Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetTop'),
  }
  const restore = (name: 'animate' | 'offsetTop'): void => {
    const d = was[name]
    if (d) Object.defineProperty(HTMLElement.prototype, name, d)
    else delete (HTMLElement.prototype as unknown as Record<string, unknown>)[name]
  }
  const card = (id: string): HTMLElement =>
    groupButtons().find((b) => b.dataset.group === id)!.closest<HTMLElement>('.tkgcard')!
  const update = async (groups: TaskGroup[]): Promise<void> => {
    board = { ...board, groups }
    await act(async () => { store.onBoardUpdated({ session_key: 's1', board, lineage: {} }) })
  }

  beforeEach(() => {
    slides = []
    Object.defineProperty(HTMLElement.prototype, 'animate', {
      configurable: true,
      value: function (this: HTMLElement, keyframes: { transform?: string }[], opts: KeyframeAnimationOptions): Animation {
        const heard: Record<string, (() => void)[]> = {}
        const slide: Slide = {
          el: this,
          from: keyframes[0]?.transform ?? '',
          opts,
          cancelled: false,
          finish: () => { for (const fn of heard.finish ?? []) fn() },
        }
        slides.push(slide)
        return {
          addEventListener: (type: string, fn: () => void) => { (heard[type] ||= []).push(fn) },
          cancel: () => { slide.cancelled = true; for (const fn of heard.cancel ?? []) fn() },
        } as unknown as Animation
      },
    })
    /* The column as a browser would lay it out: each moving item sits below the
       ones before it, and an open card is taller than a folded one. */
    Object.defineProperty(HTMLElement.prototype, 'offsetTop', {
      configurable: true,
      get(this: HTMLElement) {
        const items = [...document.querySelectorAll<HTMLElement>('.tkboard [data-slide]')]
        const at = items.indexOf(this)
        return at < 0 ? 0 : items.slice(0, at).reduce((y, el) => y + (el.hasAttribute('data-open') ? 300 : 100), 0)
      },
    })
  })

  afterEach(() => {
    restore('animate')
    restore('offsetTop')
    vi.unstubAllGlobals()
  })

  it('slides a reordered card from where it was to where it is, and lifts it while it rises', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle'), group('b', NOW - 1e6, 'idle')]
    await draw()
    expect(slides).toEqual([])

    /* a was below b; an update makes a the newest, so it rises to the top. */
    await update([{ ...board.groups[0]!, updated_at: NOW }, board.groups[1]!])

    const rising = slides.find((s) => s.el === card('a'))!
    expect(rising.from).toBe('translate(0px, 100px)')
    expect(rising.opts).toMatchObject({ duration: 280, easing: 'ease' })
    expect(card('a').style.zIndex).toBe('2')

    const falling = slides.find((s) => s.el === card('b'))!
    expect(falling.from).toBe('translate(0px, -100px)')
    expect(card('b').style.zIndex).toBe('')

    rising.finish()
    expect(card('a').style.zIndex).toBe('')
  })

  it('cancels a move still in flight and starts the next from the layout', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle'), group('b', NOW - 2e6, 'idle'), group('c', NOW - 1e6, 'idle')]
    await draw() /* order: c, b, a */

    await update([{ ...board.groups[0]!, updated_at: NOW }, board.groups[1]!, board.groups[2]!]) /* a, c, b */
    const first = slides.find((s) => s.el === card('a'))!
    expect(first.from).toBe('translate(0px, 200px)')

    await update([board.groups[0]!, { ...board.groups[1]!, updated_at: NOW + 1 }, board.groups[2]!]) /* b, a, c */
    expect(first.cancelled).toBe(true)
    const second = slides.filter((s) => s.el === card('a')).at(-1)!
    expect(second).not.toBe(first)
    expect(second.from).toBe('translate(0px, -100px)')
  })

  it('does not animate when the reader asks for less motion', async () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true }))
    board.groups = [group('a', NOW - 3e6, 'idle'), group('b', NOW - 1e6, 'idle')]
    await draw()

    await update([{ ...board.groups[0]!, updated_at: NOW }, board.groups[1]!])
    expect(slides).toEqual([])
  })

  it('does not animate a local re-layout, only a board replacement', async () => {
    board.groups = [group('a', NOW - 1e6, 'idle'), group('b', NOW - 2e6, 'idle')]
    await draw()
    expect(slides).toEqual([])

    /* Opening a grows its card and pushes b down: a local commit, not an update. */
    fireEvent.click(groupButtons().find((b) => b.dataset.group === 'a')!)
    expect(card('a').dataset.open).toBe('true')
    expect(slides).toEqual([])
  })

  it('does not carry a position across a conversation switch', async () => {
    board.groups = [group('a', NOW - 3e6, 'idle'), group('b', NOW - 1e6, 'idle')]
    await draw()

    await act(async () => {
      setCurrent('s2')
      store.reset()
    })
    board = { version: 1, groups: [group('a', NOW - 1e6, 'idle')], unassigned: [] }
    await act(async () => { await store.refreshBoard() })

    expect(slides).toEqual([])
  })
})
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `cd ui-web && npm test -- src/features/tasks/BoardList.test.tsx`

Expected: FAIL. The first test fails because no card carries `data-slide` and
`animate` is never called (`slides` is empty); the rest fail or pass vacuously
until Step 3.

- [ ] **Step 3: Implement the slide**

In `BoardList.tsx`:

- Extend the React import with `useLayoutEffect`; extend the type import from
  `./types` with `TaskBoard`.
- Add, above `BoardList`:

```tsx
/* How long a moved card takes to reach its new place: the beat the settings
   list's selection card moves in. */
const SLIDE_MS = 280

/* Whether the reader has asked the page not to move things. Read per update,
   so a preference changed mid-session is obeyed. */
function calm(): boolean {
  return typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches
}
```

- Inside `BoardList`, after the `list` ref, add:

```tsx
const lastBoard = useRef<TaskBoard | null>(null)
const places = useRef(new Map<string, { left: number; top: number }>())
const running = useRef(new WeakMap<HTMLElement, Animation>())

/* The column's items move between commits when the board is replaced; the
   reader asked to see the move, not the jump. FLIP from layout offsets, so an
   in-flight transform and the scroll position never move the reference point:
   the map records where each item DRAWS, not where it happens to appear. */
useLayoutEffect(() => {
  const root = list.current
  const boardNow = s.board
  /* No board is a conversation switch (or a board still loading): the next
     board measures from nothing, never from the one just left. */
  if (!root || !boardNow) {
    places.current = new Map()
    lastBoard.current = null
    return
  }
  const replaced = boardNow !== lastBoard.current
  const still = calm()
  const next = new Map<string, { left: number; top: number }>()
  for (const el of root.querySelectorAll<HTMLElement>('[data-slide]')) {
    const key = el.dataset.slide
    if (!key) continue
    const place = { left: el.offsetLeft, top: el.offsetTop }
    next.set(key, place)
    const was = places.current.get(key)
    if (!replaced || still || !was || typeof el.animate !== 'function') continue
    const dx = was.left - place.left
    const dy = was.top - place.top
    if (!dx && !dy) continue
    running.current.get(el)?.cancel()
    /* A card on its way up passes over the ones giving way. */
    if (dy > 0) el.style.zIndex = '2'
    const anim = el.animate(
      [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'none' }],
      { duration: SLIDE_MS, easing: 'ease' },
    )
    running.current.set(el, anim)
    const settle = (): void => {
      if (running.current.get(el) !== anim) return
      running.current.delete(el)
      el.style.zIndex = ''
    }
    anim.addEventListener('finish', settle)
    anim.addEventListener('cancel', settle)
  }
  places.current = next
  lastBoard.current = boardNow
})
```

- In `GroupRows`, put the key on the card element:

```tsx
<div
  key={group.id}
  className="tkgcard"
  data-slide={`g:${group.id}`}
  ...
```

In `styles.css`, add `position: relative;` to the `.tkboard` rule with one
comment line saying why (the offsets are measured in the column):

```css
.tkboard { position: relative; display: flex; flex-direction: column; gap: 6px; ... }
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `cd ui-web && npm test -- src/features/tasks/BoardList.test.tsx`

Expected: PASS, including the existing board tests.

- [ ] **Step 5: Type-check, lint, and the CSS gates**

Run:

```bash
cd ui-web
npm run type-check
npx eslint src/features/tasks/BoardList.tsx src/features/tasks/BoardList.test.tsx
npm test -- scripts/gates/desk-tasks-ground-css.test.mjs scripts/gates/check-css.test.mjs scripts/gates/css-one-owner.test.mjs
```

Expected: all pass.

- [ ] **Step 6: Report**

Show the diff and the test output. Do not commit; wait for the owner's word.

---

### Task 2: The Completed fold moves with its cards

**Files:**
- Modify: `ui-web/src/features/tasks/BoardList.tsx`
- Test: `ui-web/src/features/tasks/BoardList.test.tsx`

**Interfaces:**
- Produces: `data-slide="fold:completed"` on the `.tkdonefold` button.
- Consumes: Task 1's layout effect and its keyed position map unchanged.

- [ ] **Step 1: Add the failing test**

Extend the `describe('cards moving when the board is replaced', ...)` block:

```tsx
it('slides the Completed fold and a group joining it', async () => {
  board.groups = [group('p', NOW - 1e6, 'idle'), group('a', NOW - 2e6, 'idle'), group('z', NOW - 3e6, 'completed')]
  await draw() /* open: p, a */
  fireEvent.click(document.querySelector('.tkdonefold') as HTMLElement)
  expect(slides).toEqual([])

  /* a joins the open fold as its newest group. */
  await update([
    board.groups[0]!,
    { ...board.groups[1]!, status: 'completed', updated_at: NOW },
    board.groups[2]!,
  ])

  const fold = slides.find((s) => s.el === document.querySelector('.tkdonefold'))!
  expect(fold.from).toBe('translate(0px, 100px)')
  const moved = slides.find((s) => s.el === card('a'))!
  expect(moved.from).toBe('translate(0px, -100px)')
})
```

- [ ] **Step 2: Run the test and confirm it fails**

Run: `cd ui-web && npm test -- src/features/tasks/BoardList.test.tsx -t "Completed fold"`

Expected: FAIL. The fold button carries no `data-slide`, so it is not measured
and neither it nor `a` moves in the mock's layout.

- [ ] **Step 3: Mark the fold button**

In `BoardList`, on the Completed fold button:

```tsx
<button
  type="button"
  className="tkdonefold"
  data-slide="fold:completed"
  aria-expanded={showDone}
  onClick={() => setShowDone((v) => !v)}
>
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `cd ui-web && npm test -- src/features/tasks/BoardList.test.tsx`

Expected: PASS.

- [ ] **Step 5: Type-check and lint**

Run:

```bash
cd ui-web
npm run type-check
npx eslint src/features/tasks/BoardList.tsx src/features/tasks/BoardList.test.tsx
```

Expected: all pass.

- [ ] **Step 6: Report**

Show the diff and the test output. Do not commit; wait for the owner's word.
