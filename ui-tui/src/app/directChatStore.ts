// SPDX-License-Identifier: MIT
// Portions Copyright (c) 2025 Nous Research (hermes-agent, MIT).
// Modifications Copyright (c) 2026 EverMind.
// See NOTICES.md and LICENSES/MIT-hermes-agent.txt.

import { atom } from 'nanostores'

import type { InstanceRow } from '../rpc/generated.js'
import type { Msg, PanelSection } from '../types.js'

import { patchUiState } from './uiStore.js'

export interface DirectTargetRef {
  agent: string
  handle: string
}

export interface DirectChatState {
  // null = the main Raven conversation.  Which view is on screen; NOT which
  // conversation an arriving event belongs to -- that is read off the event's
  // own `target`, because a direct turn keeps streaming after the user leaves.
  active: DirectTargetRef | null
  // The view keys (`viewKeyOf`) whose turn is in flight. A list, not one slot:
  // each instance runs on its own lane server-side, so the main agent and any
  // number of instances can be answering at once. `uiState.busy` is this read
  // through the view on screen -- see `syncViewState`.
  running: string[]
  // The view keys whose turn has already been asked to stop. Per lane for the
  // same reason `running` is: the arm means "a cancel is out for THIS lane", so
  // one slot would let a cancel armed on the main agent send the next Ctrl+C in
  // a direct view down the local force-reset path -- which resets that pane and
  // never asks the server to stop the sub-agent. `uiState.escapeArmed` is this
  // read through the view on screen, exactly like `busy`.
  armed: string[]
  instances: InstanceRow[]
  pendingHandoffCount: number
  // Both keyed by directKey(agent, handle).
  scrollPos: Map<string, number>
  transcripts: Map<string, Msg[]>
}

const buildState = (): DirectChatState => ({
  active: null,
  running: [],
  armed: [],
  instances: [],
  pendingHandoffCount: 0,
  scrollPos: new Map(),
  transcripts: new Map()
})

export const $directChat = atom<DirectChatState>(buildState())

export const getDirectChat = () => $directChat.get()

export const patchDirectChat = (next: Partial<DirectChatState>) => $directChat.set({ ...$directChat.get(), ...next })

// Bumped by every rebuild of one transcript, so a caller that appended a row can
// tell whether a read has taken that row over since; see `removeDirectMessage`.
const transcriptRevisions = new Map<string, number>()

/** How many times a read has rebuilt this transcript; see `removeDirectMessage`. */
export const transcriptRevision = (key: string): number => transcriptRevisions.get(key) ?? 0

export const resetDirectChat = () => {
  transcriptRevisions.clear()
  $directChat.set(buildState())
}

/**
 * The map key for one instance.
 *
 * Length-prefixed rather than a bare join: a handle is free-form text the model
 * chose, so `a/b` + `c` and `a` + `b/c` would otherwise share one transcript.
 */
export const directKey = (agent: string, handle: string) => `${agent.length}:${agent}/${handle}`

export const rememberScroll = (key: string, offset: number) => {
  const scrollPos = new Map($directChat.get().scrollPos)
  scrollPos.set(key, offset)
  patchDirectChat({ scrollPos })
}

/** The scroll-memory key of the main conversation. `directKey` always starts
 * with a digit, so it can never collide with this. */
export const MAIN_VIEW_KEY = 'main'

export const viewKeyOf = (active: DirectTargetRef | null) =>
  active === null ? MAIN_VIEW_KEY : directKey(active.agent, active.handle)

// Set by the component that owns the ScrollBox. Reading the offset at switch
// time is the only moment it is still the outgoing view's: by the time an
// effect could observe the change, the rows have already been swapped and
// re-laid-out, so the number is the incoming view's.
let readScrollTop: (() => number) | null = null

export const bindScrollReader = (fn: (() => number) | null) => {
  readScrollTop = fn
}

const switchTo = (active: DirectTargetRef | null) => {
  const from = $directChat.get().active

  if (viewKeyOf(from) === viewKeyOf(active)) {
    return
  }

  rememberScroll(viewKeyOf(from), readScrollTop?.() ?? 0)
  patchDirectChat({ active })
  syncViewState()
}

export const enterDirect = (agent: string, handle: string) => switchTo({ agent, handle })

export const leaveDirect = () => switchTo(null)

/**
 * Put one instance on the strip now, without waiting for the next refresh.
 *
 * The registry has no change notification, so the strip is re-read on a
 * debounce (`scheduleInstanceRefresh`) -- long enough that an instance the user
 * just created is switched into before its own chip exists. The row written
 * here is the one the server persisted rather than a guess, so the refresh
 * behind it agrees instead of correcting.
 */
export const rememberInstance = (row: InstanceRow) => {
  const rest = $directChat.get().instances.filter(r => !(r.agent === row.agent && r.handle === row.handle))
  patchDirectChat({ instances: [row, ...rest] })
}

export const isDirectTarget = (a: DirectTargetRef | null, b: DirectTargetRef | null) =>
  a !== null && b !== null && a.agent === b.agent && a.handle === b.handle

/**
 * The direct-chat switch order: main (null) first, then this session's
 * addressable instances by when each first appeared.
 *
 * `createdAtMs` rather than `updatedAtMs`, which bumps on every status change --
 * with several instances answering at once the order would resort under the
 * user, so one arrow press stopped landing on the same instance twice. Only
 * `resumable` rows are offered, since switching into a non-stateful agent's
 * instance opens a chat the backend refuses -- except the row already active,
 * which stays in the cycle whatever its flag says: the conversation on screen
 * must always be a way out of itself, and a just-created instance's refresh
 * may not have landed yet.
 */
export const orderedTargets = (
  rows: readonly InstanceRow[],
  active: DirectTargetRef | null
): (DirectTargetRef | null)[] => [
  null,
  ...rows
    .filter(
      r =>
        r.kind !== 'dag-node' && (r.resumable === true || isDirectTarget(active, { agent: r.agent, handle: r.handle }))
    )
    .sort((a, b) => (a.createdAtMs ?? 0) - (b.createdAtMs ?? 0))
    .map(r => ({ agent: r.agent, handle: r.handle }))
]

/** The target before / after `active`, wrapping at both ends. An active target
 * not in the list cycles from main, which is always `targets[0]`. */
export const cycleTarget = (
  targets: readonly (DirectTargetRef | null)[],
  active: DirectTargetRef | null,
  step: -1 | 1
): DirectTargetRef | null => {
  if (targets.length === 0) {
    return null
  }

  const at = targets.findIndex(t => (t === null ? active === null : isDirectTarget(active, t)))
  const from = at === -1 ? 0 : at

  return targets[(from + step + targets.length) % targets.length] ?? null
}

export const setDirectTranscript = (key: string, msgs: Msg[]) => {
  transcriptRevisions.set(key, transcriptRevision(key) + 1)
  const transcripts = new Map($directChat.get().transcripts)
  transcripts.set(key, msgs)
  patchDirectChat({ transcripts })
}

export const getDirectTranscript = (key: string): Msg[] => $directChat.get().transcripts.get(key) ?? []

export const appendDirectMessage = (key: string, msg: Msg) => {
  const transcripts = new Map($directChat.get().transcripts)
  transcripts.set(key, [...(transcripts.get(key) ?? []), msg])
  patchDirectChat({ transcripts })
}

/**
 * Remove the exact row the caller appended; identity, not content.
 *
 * Only while it is still the last row and no read has rebuilt the transcript
 * since it was appended. A read that landed in between rebuilds the transcript
 * and keeps the same object for any row whose content matches, so a caller's row
 * can now stand for a row the record owns -- and a running turn that has
 * reported only its prompt ends on that very object, which the last-row check
 * alone cannot tell from the caller's own row. The revision the caller appended
 * at is what separates the two: removing after a rebuild would delete a row the
 * conversation really has.
 */
export const removeDirectMessage = (key: string, msg: Msg, appendRevision: number) => {
  const rows = $directChat.get().transcripts.get(key)

  if (rows === undefined || rows[rows.length - 1] !== msg) {
    return
  }

  if (transcriptRevision(key) !== appendRevision) {
    return
  }

  const transcripts = new Map($directChat.get().transcripts)
  transcripts.set(key, rows.slice(0, -1))
  patchDirectChat({ transcripts })
}

/**
 * Write a slash command's output to the chat it was typed in.
 *
 * A direct chat renders `visibleRows` -- that instance's rows, never the main
 * list -- so a command run there had its answer written where it cannot be
 * read. Routing only the typed echo made that worse rather than better: the
 * command appeared with nothing under it, which reads as a hang rather than as
 * nothing having happened.
 *
 * `target` is passed in, not read here, and that is the whole point: most of
 * these answers arrive from an RPC, and by then the user may be looking at a
 * different instance. Reading the live store would deliver the reply to
 * whatever is on screen at that moment, leaving the chat that asked showing a
 * bare echo and an unrelated chat holding an answer naming someone else. The
 * caller captures it once per dispatch, exactly as it captures `sid`.
 *
 * Only slash output. The gateway and the turn stream also write through `sys`,
 * and what they report is about the main conversation, so it belongs there
 * whichever view happens to be open.
 */
export const sysInTarget = (toMain: (text: string) => void, target: DirectTargetRef | null, text: string): void => {
  if (target === null) {
    return toMain(text)
  }

  appendDirectMessage(directKey(target.agent, target.handle), { kind: 'slash', role: 'system', text })
}

/** `sysInTarget` for a panel; the two views share one renderer, so it draws either side. */
export const panelInTarget = (
  toMain: (title: string, sections: PanelSection[]) => void,
  target: DirectTargetRef | null,
  title: string,
  sections: PanelSection[]
): void => {
  if (target === null) {
    return toMain(title, sections)
  }

  appendDirectMessage(directKey(target.agent, target.handle), {
    kind: 'panel',
    panelData: { sections, title },
    role: 'system',
    text: ''
  })
}

/**
 * Append to the last message when it is the same role, else start a new one.
 *
 * A reply arrives as a run of token deltas, and one message per delta would
 * render a column of one-word rows.
 */
export const appendDirectDelta = (key: string, role: Msg['role'], text: string) => {
  const transcripts = new Map($directChat.get().transcripts)
  const rows = transcripts.get(key) ?? []
  const last = rows[rows.length - 1]
  if (last !== undefined && last.role === role) {
    transcripts.set(key, [...rows.slice(0, -1), { ...last, text: last.text + text }])
  } else {
    transcripts.set(key, [...rows, { role, text }])
  }
  patchDirectChat({ transcripts })
}

export const recallScroll = (key: string) => $directChat.get().scrollPos.get(key) ?? 0

/**
 * `uiState.busy` is "is the conversation I am looking at working?", and
 * `uiState.escapeArmed` is "has the turn I am looking at already been told to
 * stop?".
 *
 * Both are kept as one boolean deliberately: every reader of `busy` -- the
 * spinner, the status line, the queue dispatcher, the long-run tool charms --
 * means exactly that, and would mean nothing useful if it became "is anything
 * working". So the sets live here and the booleans are their projection through
 * the view on screen, recomputed on every start, end and switch.
 *
 * `escapeArmed` has to be projected the same way and at the same moments. It
 * gates the second rung of the Ctrl+C ladder, and while it was one global slot a
 * switch that recomputed `busy` left a stale arm behind: the next Ctrl+C went
 * straight to the local force-reset and reset the pane of a sub-agent nobody had
 * asked to stop.
 */
const syncViewState = () => {
  const state = $directChat.get()
  const key = viewKeyOf(state.active)
  patchUiState({ busy: state.running.includes(key), escapeArmed: state.armed.includes(key) })
}

export const markRunning = (target: DirectTargetRef | null) => {
  const key = viewKeyOf(target)
  const state = $directChat.get()
  if (!state.running.includes(key)) {
    patchDirectChat({ running: [...state.running, key] })
  }
  syncViewState()
}

export const clearRunningKey = (key: string) => {
  patchDirectChat({ running: $directChat.get().running.filter(k => k !== key) })
  syncViewState()
}

export const clearRunning = (target: DirectTargetRef | null) => clearRunningKey(viewKeyOf(target))

export const isRunning = (state: DirectChatState, target: DirectTargetRef | null) =>
  state.running.includes(viewKeyOf(target))

export const armEscape = (target: DirectTargetRef | null) => {
  const key = viewKeyOf(target)
  const state = $directChat.get()
  if (!state.armed.includes(key)) {
    patchDirectChat({ armed: [...state.armed, key] })
  }
  syncViewState()
}

export const disarmEscapeKey = (key: string) => {
  patchDirectChat({ armed: $directChat.get().armed.filter(k => k !== key) })
  syncViewState()
}

export const disarmEscape = (target: DirectTargetRef | null) => disarmEscapeKey(viewKeyOf(target))

// The one line a direct view shows before its first read lands. Muted, because
// it is a status and not something anybody said.
const READING = 'reading this instance\u2019s session\u2026'
const UNUSED = 'nothing said to this instance yet \u2014 type to start'

/**
 * Which rows the chat view shows: the main conversation, or one instance's.
 *
 * A direct view is never zero rows. An instance is read on entering, over rpc,
 * so there is a round trip during which its transcript is empty -- and a render
 * with nothing in it has nothing to paint over the rows that were on screen a
 * moment ago, so the *main* conversation stayed visible until the read landed
 * and then vanished. One line is what makes the swap paint, and saying what is
 * happening beats a blank.
 *
 * Absent and empty are different states, and only the map can tell them apart:
 * `get` answers `undefined` while the read is still out and `[]` once it has
 * landed carrying nothing. Collapsing them left a user-created instance saying
 * it was reading for as long as it stayed unused -- an instance entered before
 * anything was said to it is the one case where the read legitimately returns
 * no turns, and `/new-instance` is what made it reachable.
 */
export const visibleRows = (state: DirectChatState, main: Msg[]): Msg[] =>
  state.active === null ? main : rowsOf(state, state.active)

/** One instance's conversation as the chat view shows it -- never zero rows; see `visibleRows`. */
export const rowsOf = (state: DirectChatState, target: DirectTargetRef): Msg[] => {
  const rows = state.transcripts.get(directKey(target.agent, target.handle))

  if (rows === undefined) {
    return [{ kind: 'slash', role: 'system', text: READING }]
  }

  return rows.length > 0 ? rows : [{ kind: 'slash', role: 'system', text: UNUSED }]
}

/** Statuses the registry uses for a turn that has not finished. */
const IN_FLIGHT = new Set(['pending', 'running'])

/**
 * Whether the instance on screen has a turn in flight, from either signal.
 *
 * Two signals because neither sees both cases. `running` is turns dispatched
 * from here, known the instant they start and before any strip refresh. The
 * strip row is turns dispatched somewhere else -- a `spawn` the main agent made,
 * a DAG node -- which nothing tells this store about: the wire tags an instance
 * on the four events of a *direct* turn only, so `markRunning` is never reached
 * for the other two lanes. Reading only `running` is what left a spawned turn
 * showing nothing while it worked.
 */
export const isViewWorking = (state: DirectChatState): boolean => isTargetWorking(state, state.active)

/** `isViewWorking` for any instance, not only the one on screen. */
export const isTargetWorking = (state: DirectChatState, target: DirectTargetRef | null): boolean => {
  if (target === null) {
    return false
  }

  if (isRunning(state, target)) {
    return true
  }

  const row = state.instances.find(r => r.agent === target.agent && r.handle === target.handle)

  return row !== undefined && IN_FLIGHT.has(row.status ?? '')
}

/**
 * Why sending is paused in the view now on screen, or null when it is live.
 *
 * Only the view's *own* turn pauses it now that each instance runs on its own
 * lane: talking to one instance while another answers is the point. What is
 * still refused is a second prompt to an instance that is mid-reply -- it would
 * serialise on that instance's handle anyway, behind a wait with no bound.
 *
 * The main agent is not covered here: its own turn is what the busy-input modes
 * (interrupt / steer / queue) are for, and those act on the turn the user is
 * looking at. A sub-agent's turn is not cancellable (spec D3), so there is
 * nothing for them to act on.
 */
export const sendingPausedReason = (state: DirectChatState): null | string => {
  const active = state.active
  if (active === null || !isRunning(state, active)) {
    return null
  }

  return `${active.agent}/${active.handle} is still replying; you can continue once it lands`
}
