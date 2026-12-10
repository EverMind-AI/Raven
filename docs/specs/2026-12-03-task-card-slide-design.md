# Task cards slide to their new places -- design

Status: approved by the owner 2026-12-03; implemented. Small change: no server,
RPC or board-ordering change. Front-end only.

## 1. Why

The conversation's tasks panel (the desk palette's Tasks tab, `TasksPanel` ->
`BoardList`) draws one card per Task Group, newest first by `updated_at`
(`store.openGroups`, `ui-web/src/features/tasks/store.ts:249`). Every Task Board
write that moves a group's `updated_at` -- the post-turn update, Mark completed --
replaces the whole board in the store (`onBoardUpdated`, `store.ts:161`). React
keeps the keyed card elements, but a reorder moves the DOM nodes between frames
with no transition,
so the group that just changed jumps to the top and the rest jump down: the
reader sees a flash rather than a movement. The owner asked (2026-12-03) that a
card slide to its new place instead.

## 2. Goals and non-goals

Goals:

- A card whose layout position changes because the board object was replaced
  moves from its old position to its new one in about 280 ms, `ease`.
- Several moving cards each start from their own previous position.
- A card moving into an open Completed fold animates from its old place in the
  open list. It is a different DOM node on the other side of the fold; the
  position map is keyed by group id, not by element.
- The Completed fold button is one item of the same column, so it slides rather
  than jumps while the cards around it move.
- `prefers-reduced-motion: reduce` jumps directly to the new position.
- No change to card content, board ordering, data or RPC.

Non-goals:

- User-driven re-layout does not animate: opening or collapsing a thread, or
  opening the Completed/Unassigned fold, leaves the cards below to jump. The
  expanded content appears at once; sliding its siblings from their old
  positions would draw them over it.
- New cards do not fade in and removed cards do not fade out. A card with no
  previous position is drawn where it lands.
- The standalone Task Board page (`BoardsPage`) is unchanged.
- The Unassigned fold's flat rows are unchanged.

## 3. Approach

Chosen: a hand-written FLIP inside `BoardList` (approach A of the conversation).

Rejected:

- View Transitions API (approach B): browser support (Firefox; Safari's
  version floor), the extra coordination with the store's synchronous
  `flushSync` notify, and the need for hand-written per-card keyframes make it
  less controllable than a FLIP, and the test environment cannot exercise it.
- Gold wash only (approach C): the card's position still jumps, which is the
  thing being fixed.

## 4. How it works

- The moving items carry `data-slide`: each group card (keyed by group id) and
  the Completed fold button (a stable key). They are direct children of
  `.tkboard`.
- `BoardList` keeps a `Map<key, {left, top}>` of the previous layout positions,
  read from `offsetLeft` / `offsetTop`. Layout coordinates are used rather than
  `getBoundingClientRect` so an in-flight transform cannot move the reference
  point, and scroll cannot enter the measurement.
- A layout effect runs on every commit. It measures every `data-slide` element,
  then:
  - if the board object identity changed since the last commit and the reader
    does not prefer reduced motion: each element whose position differs from
    the map animates
    `el.animate([{ transform: translate(dx, dy) }, { transform: 'none' }],
    { duration: 280, easing: 'ease' })`;
  - otherwise it only refreshes the map, recording where things stand after a
    local re-layout so the next board update measures from the right place.
- Cards moving upward get `z-index: 2` for the duration, so they pass over the
  cards moving down; the value is cleared when the animation finishes or is
  cancelled.
- A commit with no board (a conversation switch) clears the map, so a new
  conversation's first board never animates from the old conversation's
  coordinates.
- `Element.animate` is feature-detected; an environment without it (the
  happy-dom tests, unless they install a stub) jumps.

`offsetTop` is measured in `.tkboard`'s frame, so that selector gains
`position: relative`. The rule changes no box in the layout; it puts every item's
offset in one measurement frame. It does not create a stacking context by
itself: the animation-time `z-index` is painted in the desk palette's existing
stacking context, and `.desk-body`'s clipping keeps it inside the palette.

## 5. Where the code goes

- `ui-web/src/features/tasks/BoardList.tsx`: the map, the layout effect, and the
  `data-slide` attributes. No new module.
- `ui-web/src/features/tasks/styles.css`: `position: relative` on `.tkboard`.
- `ui-web/src/features/tasks/BoardList.test.tsx`: tests for a reorder animating
  from the old position, reduced motion skipping it, a local expansion not
  animating, and a move into the open Completed fold animating. The file already
  owns the board's behaviour (AGENTS.md section 5.1).

## 6. Left to the builder

- Exact duration and easing constants (280 ms and `ease` match the settings
  list's selection card, `two-pane-sel`).
- The z-index rule's exact values.
- Whether the Unassigned fold joins later; it is out of this change.

## 7. Verification

- `cd ui-web && npm test -- src/features/tasks/BoardList.test.tsx`
- Manual: run the web UI against a live conversation, let a turn update the
  board and watch the changed group rise to the top instead of jumping.
