/* The tasks panel's state, outside React.
 *
 * The page drives this panel imperatively -- a tab click draws it, a session
 * switch resets it, the composer's waiting row is painted from the same rows --
 * so the state lives where those callers can reach it and the component
 * subscribes. Rows are addressed by (kind, id): a spawn's id and a dag's run
 * id share no namespace and can theoretically collide.
 */

import { t } from '../../i18n/t'
import { startsWithQuote } from '../../lib/quote'
import { current as sessionCurrent } from '../../lib/session'
import { sources } from '../../state/sources'
import { makeStore } from '../../state/store'
import { hunksForFile } from './diffs'
import * as live from './live'

import type { WsChange } from '../workspace/types'
import type {
  ProgressStep, TaskBoard, TaskFile, TaskGroup, TaskKind, TaskLinkRef, TaskNode, TaskRow,
  TasksBoardDelta, TasksBoardResult, TasksBoardUpdatedPayload, TasksBoardUpdatingPayload, TasksSource,
} from './types'

export interface TasksState {
  rows: TaskRow[]
  loaded: boolean
  /* Which node each task's pane is showing, keyed by the pane's own id
     (`task:<kind>:<id>`). Per pane, not one field: the desk opens a pane per
     task, so a single selected-node field would move every open pane when
     the reader picked in one of them. */
  nodes: Record<string, string>
  /* Which tab each pane is pinned to, once its reader has picked one --
     keyed by the pane's own id so two open task windows do not move each
     other's tab. A pane absent here has not been pinned: the card decides
     per node until it is (context for one that has run, the work order for
     one that has not). */
  tabByPane: Record<string, 'context' | 'order'>
  /* Bumped once per live event that names one node, keyed by that node's own
     (kind, id, node_id) -- what `TasksPage.tsx`'s `useNodeRecord` reads to
     refetch a node's record the moment a frame moves it, ahead of its next
     beat. `dag.node_updated` marks a node's transitions (its `tool_call_id`
     is the parent turn's `run_subagent_dag` call, not a step of the node's
     own); the steps between transitions reach the panel on the beat. */
  nodeVersions: Record<string, number>
  /* The host's Task Board for the conversation on screen, read whole on open
     and kept current by the delta every write sends. `lineage` maps each run
     that continued a placed run (a replan's successor, a later stint round) to
     the run it continues. */
  board: TaskBoard | null
  lineage: Record<string, string>
  boardLoaded: boolean
  /* A post-turn Task Board update for this conversation is queued or running:
     the desk's Tasks tab marks it while this is up. */
  boardUpdating: boolean
  /* A Task Group the Task Board page asked the sidebar to open, in the
     conversation it belongs to: held until that conversation's board is
     drawn, then spent once (BoardList). */
  focus: { sessionKey: string; groupId: string } | null
  /* The group the reader's next message moves on, in the conversation it was
     picked in: drawn above the composer (MoveOnBar) until that message goes. */
  moveOn: MoveOn | null
}

export interface MoveOn { sessionKey: string; groupId: string; title: string; summary: string }

const initial: TasksState = {
  rows: [], loaded: false, nodes: {}, tabByPane: {}, nodeVersions: {},
  board: null, lineage: {}, boardLoaded: false, boardUpdating: false, focus: null, moveOn: null,
}

const store = makeStore<TasksState>(initial)

const { get, set, subscribe, _resetForTests: resetValue } = store
export { get, set, subscribe }

/* The test seam puts the store value back, and the board's change_seq counters,
   reset generation and leaving conversation with it: they live outside the
   value, and one case's would otherwise follow the next case in. */
export function _resetForTests(): void {
  resetValue()
  appliedSeq = 0
  boardEpoch = undefined
  seenSeq.clear()
  resetGeneration += 1
  leavingKey = null
  boardFailed = false
  pendingResync = null
  groupEdits.clear()
}

const patch = (p: Partial<TasksState>): void => { store.set({ ...store.get(), ...p }) }

export const source = (): TasksSource | null => sources.tasks ?? null

/* A different conversation is a different set of tasks. Carrying them across
   would attribute one conversation's background work to another. */
export function reset(nextKey?: string | null): void {
  /* The switch is about to leave this conversation, and the pointer keeps
     naming it until the switch's resume answers. Until then the panel's reads
     and events are still addressed to it -- unless the switch reopens this same
     conversation (a turn-over race), which leaves nothing behind. */
  leavingKey = nextKey != null && nextKey === sessionCurrent() ? null : sessionCurrent()
  rechecked.clear()
  checking.clear()
  boardFailed = false
  /* change_seq is the conversation's own; the one just left says nothing about
     the one arrived at. */
  appliedSeq = 0
  boardEpoch = undefined
  seenSeq.clear()
  pendingResync = null
  groupEdits.clear()
  /* A board read still out was asked for the conversation being left, and the
     switch resets this store before it moves the pointer: by the session guard
     alone, that answer would still be taken for this one's. */
  resetGeneration += 1
  /* The stamps go with the rows they were about. Left behind they would only
     waste room -- the tick is monotonic, so an entry from the conversation
     just left can never out-rank a read taken in the one arrived at. */
  liveAt.clear()
  /* The focus request and the move-on survive: opening a card switches
     conversation, and the switch is what resets this store, before the board it
     asked for exists. Each names its own conversation. */
  store.set({ ...initial, focus: store.get().focus, moveOn: store.get().moveOn })
}

/** The switch `reset` marked has settled: it landed, or it failed and the
    pointer never moved. Either way the mark is spent, so the conversation the
    pointer names reads and updates again. A failed switch leaves that
    conversation on screen, and without this its mark would stand for as long
    as the reader stays on it. */
export function settleSwitch(): void {
  leavingKey = null
  resetGeneration += 1
}

export const rows = (): TaskRow[] => store.get().rows

export function requestFocus(sessionKey: string, groupId: string): void {
  patch({ focus: { sessionKey, groupId } })
}

/** The group waiting to be opened in this conversation's board, if any. */
export function focusFor(sessionKey: string): string | null {
  const { focus } = store.get()
  return focus && focus.sessionKey === sessionKey ? focus.groupId : null
}

export function clearFocus(): void {
  if (store.get().focus) patch({ focus: null })
}

/* ── the task board ─────────────────────────────────────────────────────── */

/* A sequence orders snapshots and deltas within one database. A new database
   needs a whole read, and null marks a database that a newer snapshot replaced. */
let appliedSeq = 0
let boardEpoch: string | undefined
const seenSeq = new Map<string | undefined, number | null>()
/* An older gateway supplies no sequence. Keep its snapshots in request and arrival order. */
let boardAsked = 0
let legacyBoardShown = 0
/* Moves on every reset. A read captures it when it asks and may not adopt once
   it has moved: the switch resets before it moves the pointer, so the session
   guard alone would still let the leaving conversation's answer through. */
let resetGeneration = 0
/* The conversation `reset()` switches away from, until the pointer names
   another one. A reset is a switch, so the panel's reads and events still
   addressed to this key before the pointer moves must leave the store alone. */
let leavingKey: string | null = null

/* True while `key` is the conversation a reset is leaving. The mark goes as
   soon as the pointer has moved: the switch has landed. */
function leavingBoard(key: string): boolean {
  if (leavingKey === null) return false
  if (sessionCurrent() !== leavingKey) { leavingKey = null; return false }
  return key === leavingKey
}

/* Every tasks.board_updating event moves this; a board read remembers it when it
   asks and adopts the answer only if no event landed in between, so a stale
   answer cannot overwrite a newer event. */
let updateEpoch = 0
/* The last read failed: the next change to the Tasks asks again (`noticeUnplaced`),
   since the panel's own effect runs once per load. */
let boardFailed = false
/* Collapses duplicate resync triggers (e.g., a WS delta and its RPC reply on an
   epoch change or gap) while one read covering that sequence is in flight. */
let pendingResync: { key: string; generation: number; epoch: string | undefined; seq: number } | null = null

function resyncFor(p: TasksBoardDelta): void {
  const key = p.session_key
  if (
    pendingResync
    && pendingResync.key === key
    && pendingResync.generation === resetGeneration
    && pendingResync.epoch === p.board_epoch
    && pendingResync.seq >= p.change_seq
  ) {
    return
  }
  const marker = { key, generation: resetGeneration, epoch: p.board_epoch, seq: p.change_seq }
  pendingResync = marker
  void refreshBoard().finally(() => {
    if (pendingResync === marker) pendingResync = null
  })
}

function showBoard(board: TaskBoard | null, lineage: Record<string, string> | undefined): void {
  boardFailed = false
  groupEdits.clear()
  patch({ board, lineage: lineage || {}, boardLoaded: true })
}

/* Asked for one conversation, answered into whichever is open now: the same
   guard `refresh` keeps, for the same reason. False when the read failed, when
   it outlived a reset, or when a newer state was already seen. */
export async function refreshBoard(): Promise<boolean> {
  const src = source()
  const key = sessionCurrent()
  if (!src?.board || !key) { showBoard(null, {}); return true }
  const updatingAtRequest = updateEpoch
  const boardAtRequest = boardEpoch
  const generation = resetGeneration
  const asked = ++boardAsked
  let got: TasksBoardResult
  try {
    got = await src.board(key)
  } catch {
    if (generation === resetGeneration && key === sessionCurrent() && boardAtRequest === boardEpoch) {
      boardFailed = true
    }
    return false
  }
  /* A reset moved on while the read was out: it was asked for the state being
     left, and must not seed the one arrived at. */
  if (generation !== resetGeneration) return false
  /* Or it was asked in the window after the reset, before the pointer moved:
     still the leaving conversation's answer. */
  if (leavingBoard(key)) return false
  if (key !== sessionCurrent()) return true
  if (asked < legacyBoardShown) return false
  const changeSeq = got.change_seq ?? 0
  const previous = seenSeq.get(got.board_epoch)
  if (previous === null || changeSeq < (previous ?? 0)) return false
  if (got.board_epoch !== boardEpoch) {
    if (boardAtRequest !== boardEpoch) {
      // Another read installed a replacement first. Check the current database again.
      void refreshBoard()
      return false
    }
    if (boardEpoch === undefined) seenSeq.delete(boardEpoch)
    else seenSeq.set(boardEpoch, null)
    boardEpoch = got.board_epoch
  }
  if (got.change_seq == null) legacyBoardShown = asked
  seenSeq.set(boardEpoch, changeSeq)
  appliedSeq = changeSeq
  showBoard(got.board, got.lineage)
  if (updatingAtRequest === updateEpoch) patch({ boardUpdating: got.updating ?? false })
  return true
}

function isEmptyDelta(p: TasksBoardDelta): boolean {
  return (
    p.upserted_groups.length === 0
    && p.removed_groups.length === 0
    && p.unassigned === undefined
    && p.lineage === undefined
  )
}

/* One write's delta: apply it when it is the state right after the board on
   screen, and otherwise make sure a whole read is on its way. The delta for a
   click and the RPC answer the click also gets carry the same change_seq, so the
   one that lands second is ignored. */
export function applyDelta(p: TasksBoardDelta): boolean {
  if (p.session_key !== sessionCurrent() || leavingBoard(p.session_key)) return false
  const previous = seenSeq.get(p.board_epoch)
  if (previous === null) return false
  if (p.change_seq > (previous ?? 0)) seenSeq.set(p.board_epoch, p.change_seq)
  if (p.board_epoch !== boardEpoch) { resyncFor(p); return false }
  if (p.change_seq <= appliedSeq) return true
  if (isEmptyDelta(p)) { resyncFor(p); return false }
  const board = store.get().board
  if (!board || p.change_seq !== appliedSeq + 1) { resyncFor(p); return false }
  const removed = new Set(p.removed_groups)
  const upserted = new Map<string, TaskGroup>()
  for (const id of removed) groupEdits.delete(id)
  for (const group of p.upserted_groups) {
    if (removed.has(group.id)) continue
    const edits = groupEdits.get(group.id)
    if (edits) {
      edits.confirmed = group
      upserted.set(group.id, [...edits.pending].reduce((g, apply) => apply(g), group))
    } else {
      upserted.set(group.id, group)
    }
  }
  const groups = board.groups.filter((g) => !removed.has(g.id)).map((g) => upserted.get(g.id) ?? g)
  for (const [id, g] of upserted) if (!groups.some((x) => x.id === id)) groups.push(g)
  const next: TaskBoard = { ...board, groups }
  if (p.unassigned !== undefined) next.unassigned = p.unassigned
  const nextState: Partial<TasksState> = { board: next }
  if (p.lineage !== undefined) nextState.lineage = p.lineage
  appliedSeq = p.change_seq
  patch(nextState)
  return true
}

export function onBoardUpdated(p: TasksBoardUpdatedPayload): boolean {
  if (!('board' in p)) return applyDelta(p)
  if (p.session_key !== sessionCurrent() || leavingBoard(p.session_key)) return false
  legacyBoardShown = ++boardAsked
  showBoard(p.board, p.lineage)
  return true
}

/* The reader's own action, drawn before its write answers: the question leaves
   its step and, on a needs_you group whose latest step now asks nothing, the
   group goes idle. Its `updated_at` stays, so setting a question aside cannot
   reorder the cards. The write's delta replaces the group whole. A refusal
   withdraws its edit and re-reads the board. Only server updates advance
   `appliedSeq`. */
export function applyIgnoreLocally(groupId: string, stepId: string, question: string): () => void {
  const before = store.get().board?.groups.find((g) => g.id === groupId)?.steps.find((s) => s.id === stepId)
  const countBefore = before ? before.questions.filter((q) => q === question).length : 0
  if (countBefore === 0) return () => {}
  const targetCount = countBefore - 1
  return editGroup(groupId, (g) => {
    const step = g.steps.find((s) => s.id === stepId)
    if (!step || step.questions.filter((q) => q === question).length <= targetCount) return g
    const at = step.questions.indexOf(question)
    const steps = g.steps.map((s) => (s.id === stepId
      ? { ...s, questions: [...s.questions.slice(0, at), ...s.questions.slice(at + 1)] }
      : s))
    const waits = (steps[steps.length - 1]?.questions.length ?? 0) > 0
    return { ...g, steps, status: g.status === 'needs_you' && !waits ? 'idle' : g.status }
  })
}

/** The card's own status button, drawn before its write answers. */
export function applyStatusLocally(groupId: string, status: 'completed' | 'idle', nowMs: number): () => void {
  return editGroup(groupId, (g) => ({ ...g, status, updated_at: nowMs }))
}

type GroupEdit = (group: TaskGroup) => TaskGroup
const groupEdits = new Map<string, { confirmed: TaskGroup; pending: Set<GroupEdit> }>()

function editGroup(groupId: string, edit: GroupEdit): () => void {
  const current = store.get().board?.groups.find((group) => group.id === groupId)
  if (!current) return () => {}
  const edits = groupEdits.get(groupId) ?? { confirmed: current, pending: new Set<GroupEdit>() }
  groupEdits.set(groupId, edits)
  edits.pending.add(edit)
  drawGroup(groupId, edit(current))
  return () => {
    if (groupEdits.get(groupId) !== edits || !edits.pending.delete(edit)) return
    if (edits.pending.size === 0) groupEdits.delete(groupId)
    const restored = [...edits.pending].reduce((group, apply) => apply(group), edits.confirmed)
    drawGroup(groupId, restored)
  }
}

function drawGroup(groupId: string, next: TaskGroup): void {
  const board = store.get().board
  if (!board) return
  patch({ board: { ...board, groups: board.groups.map((group) => (group.id === groupId ? next : group)) } })
}

export function onBoardUpdating(p: TasksBoardUpdatingPayload): void {
  if (p.session_key !== sessionCurrent() || leavingBoard(p.session_key)) return
  updateEpoch += 1
  patch({ boardUpdating: p.updating })
}

export const boardUpdating = (): boolean => store.get().boardUpdating

/* What Answer puts in the composer for a group that needs the reader: the
   group named, then each question its latest event asked with a slot under
   it, and where the cursor goes -- the end of the first slot. A group whose
   latest event named none gets the heading alone. */
export function answerDraft(group: TaskGroup): { text: string; caret: number } {
  const head = t('gui.tasks.board.answer_head', { title: group.title })
  const questions = group.steps[group.steps.length - 1]?.questions ?? []
  if (!questions.length) return { text: `${head}\n`, caret: head.length + 1 }
  const slot = t('gui.tasks.board.answer_slot')
  const text = [head, ...questions.flatMap((q, i) => [`${i + 1}. ${q}`, slot])].join('\n')
  return { text, caret: head.length + 1 + `1. ${questions[0]}`.length + 1 + slot.length }
}

/* The composer's verb, lent at boot (src/app/install.ts) rather than imported
   from a sibling domain; unlent, Answer does nothing. */
type Answer = (draft: string, caret: number) => void
let answerVerb: Answer | null = null

export function lendAnswer(fn: Answer | null): void {
  answerVerb = fn
}

/* The answer is a message about this group, so it is held as the move-on too:
   the server is told as it goes, and its turn lists the group first. */
export function answer(sessionKey: string | null, group: TaskGroup): void {
  if (!answerVerb) return
  if (sessionKey) hold(sessionKey, group)
  const draft = answerDraft(group)
  answerVerb(draft.text, draft.caret)
}

/* The composer's focus, lent at boot like Answer's verb; unlent, nothing moves. */
let focusVerb: (() => void) | null = null

export function lendFocus(fn: (() => void) | null): void {
  focusVerb = fn
}

/* Move on: the next message in that conversation is about this group. The
   reader is put in the composer to write it; the server hears which group
   with the message itself (`takeMoveOn`), not before, so a bar put away tells
   it nothing. */
export function moveOn(sessionKey: string, group: Pick<TaskGroup, 'id' | 'title' | 'summary'>): void {
  hold(sessionKey, group)
  focusVerb?.()
}

function hold(sessionKey: string, group: Pick<TaskGroup, 'id' | 'title' | 'summary'>): void {
  patch({ moveOn: { sessionKey, groupId: group.id, title: group.title, summary: group.summary } })
}

export function moveOnFor(sessionKey: string | null): MoveOn | null {
  const { moveOn: held } = store.get()
  return held && held.sessionKey === sessionKey ? held : null
}

export function clearMoveOn(): void {
  if (store.get().moveOn) patch({ moveOn: null })
}

/* Lent to the send (src/app/install.ts): the message about the group is going
   -- out at once, or into the queue behind a running turn -- and carries it, so
   the bar is put away. The server notes it as the turn the message opens is
   submitted; one that cannot costs the note, never the message. That note
   reaches only the turn the message opens, so the message also names the group
   in its own words, under the heading Answer's draft opens with -- once: a
   draft that already carries it is left as it was written. */
export function takeMoveOn(sessionKey: string | null, text: string): { text: string; moveOn: string } | null {
  const held = moveOnFor(sessionKey)
  if (!held) return null
  clearMoveOn()
  const head = t('gui.tasks.board.answer_head', { title: held.title })
  if (text.includes(head)) return { text, moveOn: held.groupId }
  return { text: `${head}\n${startsWithQuote(text) ? '\n' : ''}${text}`, moveOn: held.groupId }
}

const newestFirst = (a: TaskGroup, b: TaskGroup): number => b.updated_at - a.updated_at

export const openGroups = (board: TaskBoard): TaskGroup[] =>
  board.groups.filter((g) => g.status !== 'completed').sort(newestFirst)

export const completedGroups = (board: TaskBoard): TaskGroup[] =>
  board.groups.filter((g) => g.status === 'completed').sort(newestFirst)

/* How many groups of the board on screen wait on the reader: the desk's chip
   says it in the header whether the palette is up or not. */
export const needingYou = (board: TaskBoard | null = store.get().board): number =>
  board ? board.groups.filter((g) => g.status === 'needs_you').length : 0

export interface LinkedRow { link: TaskLinkRef; row: TaskRow | null }

/* A step's Tasks, each followed by the runs that continued it. A link whose row
   `tasks.list` no longer holds -- a branched conversation, a removed run -- is
   kept, with no row, so the step still names what it started. */
export function linkedRows(step: ProgressStep, list: TaskRow[], lineage: Record<string, string>): LinkedRow[] {
  const find = (kind: TaskKind, id: string): TaskRow | null => list.find((r) => r.kind === kind && r.id === id) || null
  const out: LinkedRow[] = []
  for (const link of step.tasks) {
    out.push({ link, row: find(link.kind, link.id) })
    if (link.kind !== 'dag') continue
    for (const [child, parent] of Object.entries(lineage)) {
      if (parent === link.id) out.push({ link: { kind: 'dag', id: child, summary: link.summary }, row: find('dag', child) })
    }
  }
  return out
}

/* The rows no step places, directly or as a run continuing a placed one. With
   no board, that is every row. */
export function unplacedRows(list: TaskRow[], board: TaskBoard | null, lineage: Record<string, string>): TaskRow[] {
  if (!board) return list
  const placed = new Set<string>(Object.keys(lineage).map((id) => `dag:${id}`))
  for (const g of board.groups) for (const s of g.steps) for (const t of s.tasks) placed.add(`${t.kind}:${t.id}`)
  return list.filter((r) => !placed.has(rowKey(r)))
}

/* A dag row nothing places may be a stint round or a replan's successor the
   board's lineage was read without: the board is re-read once per such row, once
   a read has answered for it -- one that failed leaves the row to ask about again.
   A row whose read is still out is not asked about twice. */
const rechecked = new Set<string>()
const checking = new Set<string>()

export async function noticeUnplaced(): Promise<void> {
  const s = store.get()
  const key = sessionCurrent()
  if (!key) return
  if (!s.boardLoaded) {
    if (boardFailed) { boardFailed = false; await refreshBoard() }
    return
  }
  const fresh = unplacedRows(s.rows, s.board, s.lineage)
    .filter((r) => r.kind === 'dag')
    .map((r) => `${key}|${rowKey(r)}`)
    .filter((k) => !rechecked.has(k) && !checking.has(k))
  if (!fresh.length) return
  for (const k of fresh) checking.add(k)
  const read = await refreshBoard()
  for (const k of fresh) {
    checking.delete(k)
    if (read) rechecked.add(k)
  }
}

export const rowKey = (row: TaskRow): string => `${row.kind}:${row.id}`

export const byKey = (kind: TaskKind, id: string): TaskRow | null =>
  store.get().rows.find((r) => r.kind === kind && r.id === id) || null

/* Bumped by every live frame this store applies, and stamped per row so the
   one read that replaces the whole list can tell which rows it is allowed to
   speak for.
 *
 * The read is the problem this exists for. `tasks.list` answers from the state
 * the server held when it was asked, so a frame that lands during the round
 * trip describes a row the answer cannot: a run dispatched in that window is
 * missing from it entirely, and a node the frame moved is stale in it. Neither
 * is recoverable afterwards -- `dag.run_started` fires once per run, and
 * `applyNodeUpdated` schedules a reconcile only on a node's own terminal frame,
 * so whatever the answer writes stands until the next frame or the next read.
 *
 * A key stamped later than the tick a read captured is a row that read must
 * leave alone. A key stamped with no row behind it is one a frame RETIRED (a
 * spawn cancelled before it ran), and the answer must not put it back. */
let liveTick = 0
const liveAt = new Map<string, number>()

/* Every live frame lands through here rather than `patch` directly, so no
   consumer can add a sixth and forget the stamp. Which rows moved is read off
   object identity rather than asked of the reducers: each one rebuilds only
   the row it touches and passes the rest through by reference (live.ts), so
   the diff is exact and the reducers stay pure. */
function liveRows(next: TaskRow[]): void {
  liveTick += 1
  const was = new Map(store.get().rows.map((r) => [rowKey(r), r]))
  for (const r of next) {
    const k = rowKey(r)
    if (was.get(k) !== r) liveAt.set(k, liveTick)
    was.delete(k)
  }
  for (const k of was.keys()) liveAt.set(k, liveTick)
  patch({ rows: next })
}

/* Read the open conversation's rows. Answers whether the read landed: false
   is a refusal (a gateway restarting under the page, say), not "no tasks", and
   it is what lets the desk panel ask again instead of staying blank. Asking
   again is the caller's decision -- the boot's own read does not. */
export async function refresh(): Promise<boolean> {
  const src = source()
  const key = sessionCurrent()
  /* No source or no open conversation reads as no tasks, not as an error: a
     draft has no session for a task to be filed under, and a read asked before
     the seam is on has no list to ask. */
  if (!src || !key) { patch({ rows: [], loaded: true }); return true }
  const tick = liveTick
  let got: TaskRow[]
  try {
    got = await src.list(key)
  } catch {
    return false
  }
  /* Asked for one conversation, answered into whichever is open now: the
     reader can switch sessions while this is in flight. The same guard the
     agents lists, the deliveries shelf and the desk replay use. */
  if (key !== sessionCurrent()) return true
  const answered = Array.isArray(got) ? got : []
  const held = new Map(store.get().rows.map((r) => [rowKey(r), r]))
  if (tick === liveTick) {
    patch({ rows: answered.map((r) => live.carryOutcome(held.get(rowKey(r)), r)), loaded: true })
    return true
  }
  /* A frame landed while the read was out, so the answer is no longer the
     whole truth -- but only about the rows those frames named. Row by row:
     the answer speaks for everything it has not been overtaken on, and a
     frame speaks for what it moved after this read was asked.
     Preferring the frame there rather than the answer is the safe way round.
     The answer is the richer copy -- it alone carries the tokens, the output
     files and the final error text -- but it may also be describing a node
     the reader has already watched finish, and nothing would correct that:
     a mid-run `dag.node_updated` schedules no reconcile. The other way costs nothing
     for long, because every terminal frame DOES schedule one (`apply`'s
     refetch), so the richer copy lands a moment later of its own accord. */
  const fresher = (k: string): boolean => (liveAt.get(k) ?? 0) > tick
  const merged: TaskRow[] = []
  for (const r of answered) {
    const k = rowKey(r)
    if (!fresher(k)) { merged.push(live.carryOutcome(held.get(k), r)); continue }
    /* Held, or retired by that frame and deliberately not put back. */
    const frame = held.get(k)
    if (frame) merged.push(frame)
  }
  /* And the rows the answer has not caught up to at all, which is the case
     this whole branch was written for. Only the ones a frame actually put
     there: a row the answer dropped that no frame touched is a row that is
     gone, and the plain path above would have dropped it too. */
  const named = new Set(answered.map(rowKey))
  const missed = store.get().rows.filter((r) => !named.has(rowKey(r)) && fresher(rowKey(r)))
  patch({ rows: [...missed, ...merged], loaded: true })
  return true
}

/* The two groups the panel shows. A row is finished when it is not running --
   failure is an ending, and grouping it with the live work would put a red
   dot where the reader looks for progress. */
export const running = (list: TaskRow[] = store.get().rows): TaskRow[] => list.filter((r) => r.status === 'running')
export const settled = (list: TaskRow[] = store.get().rows): TaskRow[] => list.filter((r) => r.status !== 'running')

/** Which node that task's pane is describing, once the reader has picked one. */
export const nodeOf = (paneId: string): string | null => store.get().nodes[paneId] ?? null

/** Picks in one pane, leaving what every other pane is describing where it is. */
export function pickNode(paneId: string, id: string | null): void {
  const nodes = { ...store.get().nodes }
  if (id) nodes[paneId] = id
  else delete nodes[paneId]
  patch({ nodes })
}

/** Which tab a pane is pinned to, or null while it is still following the
    node's own default. */
export const tabOf = (paneId: string): 'context' | 'order' | null => store.get().tabByPane[paneId] ?? null

/* Only the reader pins a tab, per pane; the card decides per node until
   they do (context for one that has run, the work order for one that has
   not). */
export function pickTab(paneId: string, tab: 'context' | 'order'): void {
  patch({ tabByPane: { ...store.get().tabByPane, [paneId]: tab } })
}

const nodeKeyOf = (kind: TaskKind, id: string, nodeId: string): string => `${kind}:${id}:${nodeId}`

/** How many live events have named this node so far -- what `useNodeRecord`
    keys its refetch on, so a running node's steps and answer keep arriving
    without the reader closing and reopening it. */
export const nodeVersion = (kind: TaskKind, id: string, nodeId: string): number =>
  store.get().nodeVersions[nodeKeyOf(kind, id, nodeId)] ?? 0

function bumpNodeVersion(kind: TaskKind, id: string, nodeId: string): void {
  const key = nodeKeyOf(kind, id, nodeId)
  patch({ nodeVersions: { ...store.get().nodeVersions, [key]: (store.get().nodeVersions[key] ?? 0) + 1 } })
}

/* The server's own read for one row, folded back over whatever a live event
   already guessed. Used after every terminal live event, after a stop, and on
   each read of a running node's record (`TasksPage.tsx`'s `useNodeRecord`):
   a frame carries no tokens, no files and no final error text, a stop's own
   answer is a bare `found` flag, and a running node's usage and counts grow
   on the server with no frame to carry them. */
export async function reconcile(kind: TaskKind, id: string): Promise<void> {
  const src = source()
  if (!src) return
  const key = sessionCurrent()
  const tick = liveTick
  const row = await src.one(kind, id).catch(() => null)
  /* Same guard as refresh: a row read for the conversation the reader has
     since left does not belong in the one they are looking at now, and a
     stop reconciled after the switch must not re-insert it either. */
  if (!row || key !== sessionCurrent()) return
  /* And the same rule as refresh for a frame that landed while the read was
     out: the answer is then the older copy of this row, and the frame's own
     reconcile brings the newer one a moment later. Without this a read
     started on the beat could put a settled row back to running. */
  if ((liveAt.get(rowKey(row)) ?? 0) > tick) return
  const now = store.get().rows
  const at = now.findIndex((r) => r.kind === kind && r.id === id)
  const next = at >= 0 ? now.map((r, i) => (i === at ? live.carryOutcome(r, row) : r)) : [row, ...now]
  patch({ rows: next })
}

function apply(next: live.LiveResult): void {
  liveRows(next.rows)
  if (next.refetch) void reconcile(next.refetch.kind, next.refetch.id)
}

/* One consumer per live event the contract names (§5.1), called from
   state/session/stages.ts beside the transcript's own calls for the same
   frames. Each wraps its reducer in `live.ts` -- pure there, applied here. */
export function onRunStarted(p: live.RunStartedPayload): void {
  liveRows(live.applyRunStarted(store.get().rows, p))
}
export function onNodeUpdated(p: live.NodeUpdatedPayload): void {
  apply(live.applyNodeUpdated(store.get().rows, p))
  bumpNodeVersion('dag', p.run_id, p.node)
}
export function onRunCompleted(p: live.RunCompletedPayload): void {
  apply(live.applyRunCompleted(store.get().rows, p))
}
export function onRunReplanned(p: live.RunReplannedPayload): void {
  apply(live.applyRunReplanned(store.get().rows, p))
}
export function onSubagentStatus(p: live.SubagentStatusPayload): void {
  apply(live.applySubagentStatus(store.get().rows, p))
}

/** The id one of a task's files is opened under, so the desk's diff tab can
    count the same item the pane's own chip opens. */
export const taskChangeKey = (row: TaskRow, node: TaskNode, file: TaskFile): string =>
  `task:${row.kind}:${row.id}:${node.node_id}:${file.path}`

/* A task file's row is keyed by the node that touched it, not by a path on
   disk -- two nodes of one run can write the same file -- so a door that would
   read a change's key as a path has to ask first. */
export const isTaskChangeKey = (key: string): boolean => key.startsWith('task:')

/* The lane already folded every touch of this path into one verdict (add,
   write, edit or delete), so the row draws what it was told. Deriving it from
   the counts instead -- a write with no deleted lines read as a creation --
   drew `+` on every append to a file that was already there. */
export const taskChangeKind = (file: TaskFile): WsChange['kind'] => file.op

/* A file chip's diff pane, read from the node's own tool calls
   (diffs.ts) since the wire carries only the counts (`add` / `del` / `size`),
   never a patch body. Shared by every door that opens one of a task's
   files as a diff -- the pane's own file chips and the desk's diff tab --
   so the same click reads the same patch wherever it is made. */
export async function fileDiffChange(row: TaskRow, node: TaskNode, file: TaskFile): Promise<WsChange> {
  const src = source()
  const rec = src ? await src.node(row, node).catch(() => null) : null
  return {
    key: taskChangeKey(row, node, file),
    dir: file.path.includes('/') ? file.path.slice(0, file.path.lastIndexOf('/') + 1) : '',
    name: file.path.split('/').pop() || file.path, kind: taskChangeKind(file),
    add: file.add, del: file.del,
    hunks: rec ? hunksForFile(rec.steps, file.path, file.op) : [], turn: 0, open: false,
  }
}

/** Stop a running task -- `subagent.interrupt` for a dag, `subagent.cancel_instance`
    for a spawn, dispatched by `row.kind` -- then reconcile it. */
export async function stop(row: TaskRow): Promise<void> {
  const src = source()
  if (!src) return
  await src.stop(row)
  await reconcile(row.kind, row.id)
}
