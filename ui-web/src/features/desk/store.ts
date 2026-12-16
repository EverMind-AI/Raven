/** State and actions for the floating workspace desk. */

import { t } from '../../i18n/t'
import { readingImported } from '../../lib/imported'
import { slot } from '../../lib/persist'
import { current as currentSession } from '../../lib/session'
import { onDeskEscape } from '../../state/escapeOrder'
import { makeStore } from '../../state/store'
import { show as toast } from '../../state/toast'
import { pane } from '../../state/wsPane'
import { instanceState } from '../subagents/history'
import * as agents from '../subagents/store'
import * as tasks from '../tasks/store'
import { paneIdOf } from '../tasks/types'
import * as deliveries from '../workspace/deliveries'
import { hasDiffBody } from '../workspace/store'
import * as workspace from '../workspace/store'
import * as palette from './palette'
import * as seen from './seen'

import type { AgentRow, InstanceRow } from '../subagents/types'
import type { TaskFile, TaskNode, TaskRow } from '../tasks/types'
import type { WsChange } from '../workspace/types'
import type { DeskDuo, DeskPane, DeskSplits, DeskState, DeskTab } from './types'

/* What a reload needs to put the desk back: what the reader OPENED, in the
   order they opened it, and where the frame put it.
 *
 * An intent rather than the pane it produced -- a path rather than the `WsFile`,
 * an (agent, handle) rather than the row -- because a pane reads its own body
 * when it opens, and a stored copy of that body would come back as a file the
 * agent has since rewritten. Resuming is therefore replaying the opens, which
 * also means a resumed pane goes through exactly the code a clicked one does.
 *
 * A diff pane has no intent that can be replayed, and is left out. Its hunks are
 * the turn's own live tool events; the gateway cannot answer for them after the
 * fact, so the only way to bring one back would be to store the hunks -- the one
 * place this would keep content instead of a pointer. The change list a diff
 * pane belongs beside comes back empty for the same reason, so a lone restored
 * diff would be the odd one out on the desk rather than the reader's screen. */
export type DeskIntent =
  | { k: 'file'; path: string }
  | { k: 'agent'; agent: string; handle: string; run?: string; node?: string }
  | { k: 'record'; id?: string; run?: string; node?: string; label?: string }

export interface DeskSaved {
  tab: DeskTab
  open: DeskIntent[]
  solo: string | null
  active: string | null
  splits: DeskSplits
  /* Absent from a note written before the field existed, which reads back as
     the stack every desk was until then. */
  duo?: DeskDuo
}

/* Version 2: the `file` tab this note used to be able to name is retired, and a
   stored copy carries no way to say which bundle wrote it. Read back under v1 it
   restored a tab that no longer exists -- the palette then drew no tab as
   selected and fell through to the agents list. */
const KEPT = slot<DeskSaved>('desk', 2)

/* The desk this conversation had before the page was replaced, if it had one. */
export const saved = (key: string): DeskSaved | null => KEPT.read(key)

const intentOf = (pane: DeskPane): DeskIntent | null => {
  if (pane.kind === 'file') {
    return { k: 'file', path: pane.file.path }
  }
  if (pane.kind === 'agent') {
    return {
      k: 'agent',
      agent: pane.row.agent,
      handle: pane.row.handle,
      /* Carried when the instance is a graph node, because that is the pair the
         panel can reopen from nothing: the row itself may not be listed yet
         after a reload, and (run, node) names the work either way. */
      ...(pane.row.runId ? { run: pane.row.runId } : {}),
      ...(pane.row.nodeId ? { node: pane.row.nodeId } : {}),
    }
  }
  if (pane.kind === 'agent-record') {
    const row = pane.row
    if (row.kind === 'dag') {
      if (!row.run_id || !row.node) return null
      /* The heading too, because the pair alone cannot rebuild it. A record pane
         is headed by what the node was for, and the summary that says so lives on
         the run -- which a replay may not have read yet, and may never read if
         the run's directory has since been cleaned. What the reader was looking
         at is a thing the reader's own note can hold. */
      return { k: 'record', run: row.run_id, node: row.node, ...(row.label ? { label: row.label } : {}) }
    }
    return row.id ? { k: 'record', id: row.id } : null
  }
  return null
}

/* Conversations whose desk is being replayed right now.
 *
 * A replay opens each window through the verb a click goes through, so it goes
 * through `commit` as well -- and the note must not be rewritten from the panes
 * that happen to be up part-way through it. Some intents wait on a list the
 * gateway has not answered yet, so a note taken mid-replay drops every one of
 * them, and the next reload then has nothing left to bring back: a page reloaded
 * twice in quick succession, or once while the gateway was unreachable, lost the
 * windows for good. A replay is therefore not a reader's mutation, and the note
 * it is replaying FROM stays exactly as it is until the reader touches the desk
 * themselves.
 *
 * A set keyed by conversation, not one flag: the reader can open another
 * conversation while a list is still in flight, and that one's own mutations
 * still have to be recorded. */
const REPLAYING = new Set<string>()

export function replaying(key: string, on: boolean): void {
  if (on) REPLAYING.add(key)
  else REPLAYING.delete(key)
}

/* Recorded from the reader's own mutations, and from nowhere else.
 *
 * `reset` is the counter-example that decides this: it empties the desk on every
 * session switch, and it runs BEFORE the session pointer moves, so a record
 * written from there would file an empty desk under the conversation being left
 * -- erasing what it is tearing down, at the one moment the reader most expects
 * to come back to it. */
function remember(): void {
  const key = currentSession()
  /* A draft has no id to file under and cannot be reopened, so its desk has
     nowhere to come back to. */
  if (!key || REPLAYING.has(key)) return
  KEPT.write(key, {
    tab: get().tab,
    open: get().panes.map(intentOf).filter((intent): intent is DeskIntent => !!intent),
    solo: get().solo,
    active: get().active,
    splits: get().splits,
    duo: get().duo,
  })
}

const TABS: readonly DeskTab[] = ['deliverables', 'tasks', 'diff']

/* What each tab is counting, as the identity of every item in it -- read from
   the source that tab draws from, so "what is in it" and "what is new in it"
   can never disagree: the changes this session made, the files it delivered,
   the background work it started. The badge and the mark both read
   `seen.tracked` of this list -- the slice the record can speak for -- so the
   agreement holds at any length.

   Each id is the key that source already uses for the item, so a door that
   opens ONE thing can name the same thing this does: a change is its path and
   the turn that made it, a delivery is its path, an instance is its handle
   under its agent. */
export function idsOf(tab: DeskTab): string[] {
  if (tab === 'diff') return diffEntries().map((e) => e.id)
  if (tab === 'deliverables') return deliveries.paths()
  /* `kind:id`, never bare `id`: a spawn's record id and a dag's run id share
     no namespace and can collide. */
  return tasks.rows().map((r) => `${r.kind}:${r.id}`)
}

/* One row of the diff tab, whichever half it comes from, under the id the tab
   counts it by and the change it opens. The two halves differ in when their
   change is built -- see `diffEntries` -- so an entry carries the row for one
   and the promise for the other.

   `dir` and `bold` are the shape the half draws its path in, and they are per
   entry rather than per component because the two halves are not the same
   sentence. A session row splits the path the way the record stores it and
   bolds the tail, so a long path's end is what the eye lands on. A task row
   has no split to offer -- its key is the node's own spelling, absolute and
   whole -- and it has always drawn that path plain, so it says so here rather
   than relying on an empty `dir` to draw the same thing. */
export interface DeskDiffEntry {
  id: string
  dir: string
  name: string
  bold: boolean
  kind: WsChange['kind']
  add: number
  del: number
  /* A session row, ready to draw. */
  change?: WsChange
  /* A task's file: its row is assembled on open, because the patch body is
     read from the node's own tool calls rather than held in the list. */
  open?: () => Promise<WsChange>
}

/* Everything the diff tab holds, as one list both the badge and the list
   itself read -- so what the tab counts and what it draws are the same fact,
   and neither can drift from the other.

   A change with no body to show is left out. Only a file tool hands over a
   patch; a command reports the files its listing found, which is a count and
   nothing else, so a picture or a deck among them opens onto an empty pane.
   `hasDiffBody` is that test, by extension -- the one thing known about a file
   nothing has read.

   The session's own changes first, then a task's files, which is the order the
   tab has always drawn them in. */
export function diffEntries(): DeskDiffEntry[] {
  const out: DeskDiffEntry[] = []
  workspace.shared().changes.forEach((c) => {
    if (!hasDiffBody(c.key)) return
    out.push({ id: `${c.key}:${c.turn}`, dir: c.dir, name: c.name, bold: true, kind: c.kind, add: c.add, del: c.del, change: c })
  })
  taskFileEntries().forEach(({ row, node, file }) => {
    if (!hasDiffBody(file.path)) return
    out.push({
      /* Turn zero because that is the turn `tasks.fileDiffChange` builds the
         change with, and `openDeskDiff` marks an item read under
         `${key}:${turn}`: an id spelled any other way here would be counted
         forever and never read. */
      id: `${tasks.taskChangeKey(row, node, file)}:0`,
      dir: '',
      name: file.path,
      bold: false,
      kind: tasks.taskChangeKind(file),
      add: file.add,
      del: file.del,
      open: () => tasks.fileDiffChange(row, node, file),
    })
  })
  return out
}

/* Every file a task's nodes touched, across every task -- beside the session's
   own rows rather than instead of them: a sub-agent's writes never reach the
   session's own change list, and they are changes to the same working
   directory. Not the shelf: what a task wrote is not what the conversation
   handed over, which only `deliver_files` decides.

   Unfiltered, because `diffEntries` is not its only reader: the task pane lists
   the same files as chips of its own, where an image is worth opening as the
   file it is. */
interface TaskFileEntry { row: TaskRow; node: TaskNode; file: TaskFile }

function taskFileEntries(): TaskFileEntry[] {
  const out: TaskFileEntry[] = []
  tasks.rows().forEach((row) => row.nodes.forEach((node) => node.files.forEach((file) => {
    out.push({ row, node, file })
  })))
  return out
}

/* The tasks tab's own badge: how many are running right now, not how many
   the reader has not seen -- a reader who has already opened every task once
   still wants to know one is still going. The other two tabs keep counting
   what is new. */
export const runningTaskCount = (): number => tasks.running(tasks.rows()).length

/* The groups waiting on the reader, which the chip carries beside the running
   count: an answer owed is the one thing on the desk that is the reader's move. */
export const askingTaskCount = (): number => tasks.needingYou()

/* The tasks store's subscription, for whatever draws the two counts above:
   they are read through this module, so the change that moves them is too. */
export const subscribeTasks = tasks.subscribe
export const tasksSnapshot = tasks.get

/* Whether the desk should be up for this conversation, when the reader has not
   said. The note in `palette.ts` states the rule and this is where it can be
   applied: a palette over nothing written, delivered or delegated is three empty
   lists, and a conversation that HAS those is where the desk earns its place.

   Read from the tabs' own contents rather than a flag, so a conversation one
   second old and a draft answer the same way -- which is the whole point, since
   a promotion turns one into the other in place, on the same screen. And a
   conversation the reader returns to answers the way it always did, because by
   then it has something in it.

   Only ever a fallback: a reader who has stated an answer keeps it, open or
   shut, and that is what `palette.stated` returns. */
const worthShowing = (): boolean => TABS.some((tab) => idsOf(tab).length > 0)

const deskUp = (key: string | null): boolean =>
  palette.stated(key) ?? (key ? worthShowing() : false)

/* The draft screen is shut unless the reader opened it, and does not weigh what
   is on the desk. It has no conversation to weigh: what the tabs hold belongs to
   whichever one was last on screen, and that is not this one. */

function initialState(): DeskState {
  return {
    /* The prototype's own resting tab: its `DESK` state starts on "tasks" and
       carries no ladder at all. `pickTab` below is this page's own addition
       for the reader's explicit toggle and keeps its own tested rungs (a
       settled shelf outranks a still-running task); this is only what a
       conversation that has never had the desk toggled once opens showing. */
    tab: 'tasks',
    paletteOpen: deskUp(currentSession()),
    panes: [],
    solo: null,
    active: null,
    splits: { column: 50, left: 50, right: 50 },
    duo: 'rows',
  }
}

const store = makeStore<DeskState>(initialState())

export const { get, subscribe } = store

/** A patch, merged into the desk's state. */
export function set(patch: Partial<DeskState>): void {
  store.set((prev) => ({ ...prev, ...patch }))
}

/* One change the reader made, recorded so a reload can replay it. */
function record(patch: Partial<DeskState>): void {
  set(patch)
  remember()
}

/* Only when it is not already showing. Opening the workspace is not a cheap
   setter: it runs a full workspace draw, which unmounts and rebuilds the pane's
   islands. Every pane opened, and every click on a row whose pane was already
   up, would pay for that -- invisibly, since in desk mode the pane it rebuilds
   is display:none. The split's own flag is the honest answer to "is it open",
   the same way the rail reads the app's page flag. */
function revealWorkspace(): void {
  const split = document.getElementById('split')
  if (split && split.dataset.open === 'true') return
  pane().setOpen(true)
}

/* `supersedes` names a pane this one REPLACES rather than joins: the same work
   reached a second way must land in the slot the first one took, or the reader
   ends up with two panes showing one node. */
function addPane(pane: DeskPane, supersedes?: string | null): void {
  const same = get().panes.findIndex((item) => item.id === pane.id)
  /* Already on the desk, and holding nothing a replacement could refresh: bring
     it forward and stop. Re-opening it replaced the pane object and re-tiled the
     grid to arrive at exactly the screen that was already there, remounting the
     pane body on the way -- a click that looked inert but was not.

     Narrowed to these two kinds because only their payload is re-read: an
     `agent` pane re-finds its row in `get().instances` on every render and an
     `agent-record` pane in `get().rows` (SubagentsPage.tsx), so the object held
     here is never staler than the one that would replace it. A `file` pane is
     the opposite -- `FileView` renders `workspace.makeFile(...)` directly, so
     the replacement is how a re-open picks up a download path the first caller
     did not pass and how the body re-reads a file the agent has since rewritten
     (`FileBody` is keyed on `seq` and fetches only while `text` is null). A
     `diff` pane likewise holds its own change. Both fall through. */
  if (same >= 0 && !supersedes && (pane.kind === 'agent' || pane.kind === 'agent-record')) {
    /* The fullscreen still has to give way when it is showing a DIFFERENT pane,
       or the one just asked for stays hidden behind it with no way out but the
       toggle -- `DeskSurface` draws only the soloed pane while solo is set.
       Same rule the full path applies below, and it has to be applied here too:
       returning before it is what made the click genuinely inert. */
    const solo = get().solo === pane.id ? get().solo : null
    /* `paletteOpen` joins the guard rather than forcing a commit: a click that
       changes nothing must still change nothing, which is what this branch
       exists for. */
    if (get().active !== pane.id || solo !== get().solo || get().paletteOpen) {
      record({ active: pane.id, solo, paletteOpen: false })
    }
    revealWorkspace()
    return
  }
  const slot = same >= 0
    ? same
    : supersedes ? get().panes.findIndex((item) => item.id === supersedes) : -1
  let panes: DeskPane[]
  if (slot >= 0) panes = get().panes.map((item, index) => index === slot ? pane : item)
  else {
    if (get().panes.length >= 4) {
      toast(t('gui.ws.desk_limit'))
      return
    }
    panes = [...get().panes, pane]
  }
  record({
    panes,
    /* A pane taking the fullscreen pane's own slot keeps the fullscreen: the
       reader did not ask to come back out. Anything else is a new thing to
       look at, and looking at it means leaving the one screen that hides it. */
    solo: get().solo && (get().solo === pane.id || get().solo === supersedes) ? pane.id : null,
    active: pane.id,
    /* The desk stands down for what it just opened. Not written to the
       conversation's palette note, so this is a suspension rather than a
       choice: `closePane` hands the desk back to whatever the reader last
       chose once the last window is gone. */
    paletteOpen: false,
  })
  revealWorkspace()
}

/* The tabs, in the order they are drawn, which is also the order `pickTab`
   ranks them in. Deliverables first because a file handed over is what the
   session produced; then the work it delegated; then what it edited on the
   way. */
/* What is in this tab that the reader has not seen.

   Zero for the tab that is showing, said here rather than left to the record
   catching up: the record moves in an effect, so between something landing and
   that effect running there is a frame where the open tab could paint a bubble
   for what is already on screen.

   Qualified by `showing()`, which the count this replaced was not -- it argued
   that a shut palette draws no bubble, so the answer could not be observed. The
   launcher draws one now and the argument died with it: collapsed on the shelf
   while a file was delivered, this answered 0 for the one tab the reader is
   most likely to have left in front of them. */
export function unseen(tab: DeskTab): number {
  if (showing() && get().tab === tab) return 0
  const known = seen.of_(tab)
  /* The same slice `seeTab` marks, never the whole tab: a badge that counts
     what the record cannot hold is a badge that never reaches zero. */
  return seen.tracked(idsOf(tab)).filter((id) => !known.has(id)).length
}

/* Everything the desk has to say, for the launcher: while the palette is down
   the launcher stands in for all three tabs, so it carries their sum. */
export const unseenAll = (): number => TABS.reduce((n, tab) => n + unseen(tab), 0)

/* Whether any delegated run is still going -- the launcher's other signal, and
   the one that is not a count: three running and one running ask the same thing
   of the reader. Through the subagents panel's own predicate rather than a
   second reading of `status`, because two spellings of "live" is how a row
   comes to breathe on one screen and sit still on another. */
export const working = (): boolean =>
  agents.instances().some((it) => instanceState(it.status ?? undefined) === 'live')

/* One item the reader opened, wherever they opened it from. The desk is not the
   only door: a delivered file has its own card in the conversation, and so does
   a delegated run. Opening the thing a tab counts is what makes that thing stop
   being new, so the doors say it here rather than each tab inventing its own
   idea of when to stop counting. */
export function readItem(tab: DeskTab, id: string): void {
  const tracked = seen.tracked(idsOf(tab))
  /* Past that slice an id is not counted, and recording it would only evict one
     that is -- opening an old item must leave the badge exactly where it was. A
     tab short of the cap has no overflow, so every id in it is still marked. */
  if (tracked.length === seen.CAP && !tracked.includes(id)) return
  if (seen.mark(tab, [id])) set({})
}

/* The reader is looking at this tab, so nothing in it is new any more. Called
   while the palette is showing -- including as things land underneath it, which
   is why it runs on every render of the open palette and not only on a switch. */
export function seeTab(tab: DeskTab): void {
  /* `update`, not `commit`: the seen record keeps its own per-conversation
     store (seen.ts), and `remember()` would republish the whole desk note from
     whatever is on screen at that instant -- during a resume, nothing. */
  if (seen.mark(tab, seen.tracked(idsOf(tab)))) set({})
}

/* Whether the palette is on screen, which is not the same question as whether
   the reader left it open. A fullscreen pane IS the window -- there is no
   column for the desk to hang off and nothing of it should be over the pane --
   so the desk is not showing while one is up.
 *
 * `paletteOpen` itself now moves on two events besides the reader's own hand:
 * opening a window puts the desk down (`addPane`) and closing the last one
 * hands it back at whatever the reader last chose (`closePane`). Both are
 * edge-triggered, and deliberately not a predicate over `panes.length`: a
 * predicate would refuse the reader the desk for as long as any window is up,
 * and reaching for it over a window -- to open a second file beside the first
 * -- is the thing the launcher is for. So the desk goes down when a window
 * arrives and stays wherever the reader puts it after that.
 *
 * One answer, because more than the rendering reads it: the marks are moved
 * from the same flag, and a bubble cleared behind a fullscreen pane is news the
 * reader never saw. */
export const showing = (): boolean => get().paletteOpen && !get().solo

/* Which tab the desk should come up on.
 *
 * Not the one it was left on: the reader collapsed the desk and went back to
 * the conversation, and what they want when they reach for it again is
 * whatever happened while it was down. The ladder is the tab order -- news
 * first, then anything at all, then the shelf as the answer for a conversation
 * that has produced nothing yet.
 *
 * Read BEFORE `paletteOpen` flips, and that ordering is load-bearing: `unseen`
 * exempts the tab that is showing, so deciding afterwards exempts whichever tab
 * was remembered from its own rung. With the shelf remembered -- the common
 * case, since it is also the fallback -- the desk still landed on the shelf and
 * the rung it took was the fallback, so a rule that never fired looked exactly
 * like one that always did. */
export function pickTab(): DeskTab {
  if (unseen('deliverables') > 0) return 'deliverables'
  if (unseen('tasks') > 0) return 'tasks'
  /* Existence, not news, and only on this rung: with nothing new anywhere, what
     the session has been editing is the most useful thing to be looking at.
     Above it the test is "unseen" twice, so an old delegated run does not keep
     winning the desk from a change that just landed. */
  if (idsOf('diff').length > 0) return 'diff'
  return 'deliverables'
}

let layoutFrame = 0

function animateDeskLayout(): void {
  if (layoutFrame) cancelAnimationFrame(layoutFrame)
  layoutFrame = 0
  delete document.documentElement.dataset.deskSettling
}

function settleDeskLayout(): void {
  const root = document.documentElement
  if (!root.classList.contains('desk-ready')) return
  if (layoutFrame) cancelAnimationFrame(layoutFrame)
  root.dataset.deskSettling = ''
  // Paint the new inset before allowing another transition.
  layoutFrame = requestAnimationFrame(() => {
    layoutFrame = requestAnimationFrame(animateDeskLayout)
  })
}

export function toggleDesk(): void {
  animateDeskLayout()
  const paletteOpen = !get().paletteOpen
  const tab = paletteOpen ? pickTab() : get().tab
  /* Filed under the conversation, so this conversation is how the reader left
     it the next time they open it (palette.ts). */
  palette.write(currentSession(), paletteOpen)
  /* `commit`, so the tab the ladder picked is the tab a reload comes back to.
     With `update` the note kept whatever the reader had LEFT the desk on, and a
     reload landed there instead of on what was in front of them -- self-
     correcting on the next pane they opened, which is worse than either
     answer for being intermittent. Safe from here in a way it is not from
     `seeTab`: this is the reader's own hand on their own desk, never a
     mark moving mid-replay. */
  record({ paletteOpen, tab })
}

function applyPalette(key: string | null): void {
  const paletteOpen = deskUp(key)
  if (paletteOpen !== get().paletteOpen) set({ paletteOpen })
}

/* The conversation changed under the desk, so the palette's own answer did too.
 *
 * Driven from the session pointer (main.tsx) rather than from `reset`, and that
 * is the whole reason this exists: a reset runs on the way OUT -- before the
 * pointer moves, while `session.resume` is still in flight -- so it cannot know
 * whose desk is about to be on screen. The pointer moving is the one event that
 * does, and every way of arriving somewhere goes through it. */
export function sync(): void {
  settleDeskLayout()
  applyPalette(currentSession())
}

/* The draft on screen just became this conversation.
 *
 * Announced by the session runtime that performs it (state/session/runtime.ts)
 * rather than inferred here. At the pointer, "the draft became this
 * session" and "the reader opened this session while a draft was up" are the
 * same move, null to an id, and three sites make the second one: opening a
 * conversation from the rail, forking one, and opening a cron run (the last two
 * move the pointer BEFORE the desk is reset, so no ordering rule separates
 * them either). Inferring it therefore carried an answer about the new-task
 * screen into a forked session and into a cron run. */
export function claimDraft(key: string | null): void {
  palette.adopt(key)
  applyPalette(key)
}

/* The callers are the pane's `pick` and `setOpen` (state/ws.ts), which forward
   whatever view name they were given as a `DeskTab` without validating it, and
   features/transcript/source.ts. An unknown name falling through the palette's
   own switch would draw the agents list, so it is stopped here instead: the tab
   does not change and the palette still opens. */
export function openDeskTab(tab: DeskTab): void {
  /* Asking for a view of the desk is asking for the desk, so it outranks a
     collapse this conversation had on file. */
  palette.write(currentSession(), true)
  record({ paletteOpen: true, ...(TABS.includes(tab) ? { tab } : {}) })
}

/* Every way of opening a file lands here -- the shelf's row, the delivery card
   in the conversation, a changed file's row there, an attachment chip, and the
   replay a reload does -- because they all go through `workspace.showFile`. So
   this is where a delivery stops being new, whichever of them the reader used.

   The shelf only, never the diff list, and that is a decision rather than an
   omission: what opens here is the file as it stands now, which is not the
   change some turn made to it. Clearing a change from this would quietly retire
   a hunk the reader never read, on the strength of them opening the file for
   some other reason. A change is marked read where a change is actually shown
   -- `openDeskDiff`. */
export function openDeskFile(path: string): void {
  /* An imported session names files on the machine that recorded it, and
     whatever answers to that path here is not that file. Every way of opening
     one comes through this door, so this is the one place that says so. */
  if (readingImported()) {
    toast(t('gui.sess.imported_no_files'))
    return
  }
  /* Only a path the shelf actually carries. This door is also every other way
     of opening a file -- an attachment chip, a changed file's row, the replay a
     reload does -- and a record of having "seen" a file no tab counts is a
     record that can only grow. Safe to gate on the shelf being loaded, because
     a card the reader can click is a card whose row the same turn event put
     there. */
  if (deliveries.paths().includes(path)) readItem('deliverables', path)
  addPane({ id: `file:${path}`, kind: 'file', file: workspace.makeFile(path) })
}

export function openDeskDiff(change: WsChange): void {
  readItem('diff', `${change.key}:${change.turn}`)
  /* A row with no hunks has no patch to draw: a command whose change the
     runtime could not measure (no earlier copy of the file, not text, or too
     large) leaves a row that knows a count at most. The file as it stands is the nearest thing
     to the change and is what the reader clicked for -- an empty patch pane is
     not. A removal keeps its pane: there the missing hunk IS the answer, and
     there is no file left to open. */
  const bare = !(change.hunks || []).length && change.kind !== 'delete'
  if (bare && !tasks.isTaskChangeKey(change.key)) {
    openDeskFile(change.key)
    return
  }
  addPane({ id: `diff:${change.key}:${change.turn}`, kind: 'diff', change })
}

/* The id openDeskAgentRecord gives a graph node's own record, so an instance
   that turns out to BE that node can take its place. */
const recordIdOfNode = (runId: string, node: string): string => `agent-record:${runId}:${node}`

export function openDeskAgent(row: InstanceRow, recordId?: string | null): void {
  /* A node opened before its instance row was known shows as the node's record;
     when the row arrives the panel promotes it, and the promoted view is the
     same work -- so it replaces that pane instead of opening beside it.

     A plain spawn gets the same promotion but cannot be derived here: its
     record is identified by the call id, which `InstanceRow` has no field for
     (`runId` and `nodeId` name a graph node, and a spawn has neither). The
     promoting store knows it, so it hands it over. Without this the record
     pane -- the composer-less one the reader was being moved off -- stayed on
     the desk beside the instance pane, which is the whole thing this
     promotion exists to avoid. */
  const supersedes = recordId
    ? `agent-record:${recordId}`
    : (row.runId && row.nodeId ? recordIdOfNode(row.runId, row.nodeId) : null)
  /* Reached from the panel's own list and from the conversation's card alike --
     both come through `subagents.openInstance` -- so this is the one place that
     has to say the reader has now seen this run.

     `openDeskAgentRecord` needs no such line: a record is a spawn or a graph
     node, and neither is in the instance list the agents tab counted, so there
     is nothing there for opening one to clear.

     Nor does this one any more. The palette counts tasks now, and an instance
     is not one of them, so there is no tab rung for opening a run to clear --
     the pane still opens, from the transcript's graph card, and clears nothing
     because nothing counted it. */
  addPane({ id: `agent:${row.agent}:${row.handle}`, kind: 'agent', row }, supersedes)
}

export function openDeskTask(row: TaskRow, supersedes?: string): void {
  const key = `${row.kind}:${row.id}`
  const id = paneIdOf(row)
  readItem('tasks', key)
  addPane({ id, kind: 'task', row }, supersedes)
  /* A graph of one node -- a spawn, or a single-node dag -- has no second
     thing to pick, so opening on it is one click fewer rather than one more:
     the reader would only have picked the one node there is. */
  if (row.nodes.length === 1) tasks.pickNode(id, row.nodes[0]!.node_id)
}

/* Opens a task's pane at one of its nodes: the door the waiting row's orbs
   use, since an orb names a step rather than the whole task. The task pane
   reads the same record either way and opens on that step's panel. */
export function openDeskTaskNode(row: TaskRow, nodeId: string): void {
  openDeskTask(row)
  if (!row.nodes.some((node) => node.node_id === nodeId)) return
  const id = paneIdOf(row)
  if (tasks.nodeOf(id) !== nodeId) tasks.pickNode(id, nodeId)
}

export function openDeskAgentRecord(row: AgentRow): void {
  const identity = row.kind === 'dag' ? `${row.run_id}:${row.node}` : row.id
  addPane({ id: `agent-record:${identity || row.label || 'unknown'}`, kind: 'agent-record', row })
}

export function closePane(id: string): void {
  const panes = get().panes.filter((item) => item.id !== id)
  record({
    panes,
    solo: get().solo === id ? null : get().solo,
    active: get().active === id ? panes[panes.length - 1]?.id || null : get().active,
    /* The last window closing gives the reader their desk back -- as they left
       it, not open. `deskUp` is the same answer `sync` gives on a session
       switch, so a conversation whose desk the reader collapsed stays collapsed
       here too. While windows remain there is nothing to hand back: the desk is
       still standing down for them. */
    ...(panes.length ? {} : { paletteOpen: deskUp(currentSession()) }),
  })
  if (!panes.length) pane().setOpen(false)
}

export function setActive(id: string): void {
  if (get().active !== id) record({ active: id })
}

export function toggleSolo(id: string): void {
  record({ solo: get().solo === id ? null : id })
}

export function updateSplits(patch: Partial<DeskSplits>): void {
  record({ splits: { ...get().splits, ...patch } })
}

/* The desk a drop leaves behind: the same panes, in the order and orientation
   the reader chose. Refused unless `order` names exactly the panes that are up,
   each once -- the caller is working from rects it measured a frame ago, and a
   pane that closed mid-drag must not make the drop scramble what is left. A
   commit, always: the drop indicator previews without touching the store, so
   the drop is the gesture's only mutation and a reload should replay it. */
export function arrange(order: string[], duo: DeskDuo): void {
  const by = new Map(get().panes.map((pane) => [pane.id, pane]))
  /* Counted as a list, not only as a set. `['a', 'b', 'b']` names two distinct
     panes, both of them up, and passed a set-size test while committing three
     entries with one pane object in it twice -- two windows sharing a pane's
     get(), and a React key repeated. */
  if (order.length !== by.size || new Set(order).size !== order.length) return
  if (order.some((id) => !by.has(id))) return
  const panes = order.map((id) => by.get(id) as DeskPane)
  record({ panes, duo })
}

/* A stored split is a percentage the surface hands straight to a CSS
   template, so a value that is not one is not a layout to argue with. */
const pct = (v: unknown, fallback: number): number =>
  typeof v === 'number' && isFinite(v) && v >= 10 && v <= 90 ? v : fallback

/* Where the frame was, applied once the opens have been replayed: every
   `addPane` makes itself the active pane, so the reader's own front pane and
   fullscreen can only be put back after the last of them is up.
   Records nothing, like the opens it follows: it is applying a note, not
   writing one. */
export function applyLayout(kept: DeskSaved): void {
  const here = (id: string | null): boolean => !!id && get().panes.some((pane) => pane.id === id)
  set({
    /* Checked as well as versioned: the version bump covers the bundle that
       wrote it, this covers a note that arrived any other way -- edited by hand,
       or written by a build the reader rolled back to and forward from. This is
       the one door into the tab that does not go through `openDeskTab`. */
    tab: TABS.includes(kept.tab) ? kept.tab : get().tab,
    /* Only onto a pane that actually came back. A solo id naming a pane whose
       intent could not be replayed would leave the desk fullscreen on nothing --
       `DeskSurface` draws the soloed pane and only it. */
    solo: here(kept.solo) ? kept.solo : null,
    active: here(kept.active) ? kept.active : get().active,
    splits: {
      column: pct(kept.splits?.column, 50),
      left: pct(kept.splits?.left, 50),
      right: pct(kept.splits?.right, 50),
    },
    duo: kept.duo === 'cols' ? 'cols' : 'rows',
  })
}

/* The desk gaining its first item, whichever tab it lands in.
 *
 * This is when the fallback can be weighed and, for a conversation the reader
 * returns to, the ONLY time: `sync` runs on a session switch and the desk is
 * empty then -- `reset` tears it down on the way out and the replay refills it
 * after. So the open answer is reached here or nowhere.
 *
 * Which makes one event of two cases that look different and are not: a
 * conversation being replayed, and a first delivery landing in the one on
 * screen. Both are the desk going from nothing to something, which is exactly
 * when it stops being three empty lists.
 *
 * Three guards, and each is a different question:
 *
 * - not while a window is up. The desk is down for two unrelated reasons that
 *   look identical in the state -- nothing to show, and standing aside for a
 *   pane -- and answering the first would pull the desk over a file the reader
 *   had just opened. `closePane` states the same rule from the other end.
 * - one direction only. Content leaving is not a reason to take the desk away
 *   from a reader who is looking at it.
 * - `worthShowing` rather than `deskUp`, with the stated answer asked
 *   separately: this is the fallback's own path, and `deskUp` would answer it
 *   with the reader's own open, which the first guard has already dealt with. */
function weighTheDesk(): void {
  const key = currentSession()
  if (!get().panes.length && !get().paletteOpen && palette.stated(key) === null && worthShowing()) {
    settleDeskLayout()
    set({ paletteOpen: true })
    return
  }
  set({})
}

export function notifyDesk(): void {
  weighTheDesk()
}

/* The third source, which sends no news of its own.
 *
 * Changed files and deliveries reach `notifyDesk` through the workspace, but
 * delegated rows are polled -- `DeskApp` asks every few seconds and the answer
 * lands in the subagents store, which re-renders the palette from its own
 * subscription and tells this one nothing. A background playbook that spawns an
 * instance and writes no file is a conversation whose only desk content arrives
 * that way, and it left the desk down for good.
 *
 * Subscribed here rather than fixed at the poll: the poll is one of several
 * writers -- the panel refreshes on its own, and `state/session/resume` forces one --
 * and a store should hear its own evidence change wherever it changes from.
 *
 * Both stores, because both are still evidence: the tasks store is what a tab
 * counts, and the subagents store is what the launcher's running glyph reads. */
agents.subscribe(weighTheDesk)
tasks.subscribe(weighTheDesk)

/* The pane Escape would act on: the active one, or the last one opened when
   nothing is active -- the same fallback the prototype's own chain reads
   (`paneById(DESK.active) || DESK.panes[DESK.panes.length - 1]`). */
function escapePane(): DeskPane | null {
  const state = get()
  return state.panes.find((candidate) => candidate.id === state.active) ?? state.panes[state.panes.length - 1] ?? null
}

/* Escape's own retreat through the desk, one layer at a time: fullscreen ->
   the picked node -> the open pane -> the desk itself -- the prototype's own
   chain (proto.js:5499-5510), translated from its own comment there.
   Registered into `state/escapeOrder.ts`'s table below, at this module's own
   evaluation --
   `state/` may not reach into `features/` at runtime, so the reach runs the
   other way, the same shape `src/app/install.ts` fills `state/page.ts`'s
   `onShow` slots with. */
function escapeOpen(): boolean {
  return get().paletteOpen || get().panes.length > 0
}

function escapeClose(): void {
  const solo = get().solo
  if (solo) { toggleSolo(solo); return }
  const at = escapePane()
  if (at?.kind === 'task' && tasks.nodeOf(at.id)) { tasks.pickNode(at.id, null); return }
  if (at) { closePane(at.id); return }
  toggleDesk()
}

onDeskEscape({ id: 'desk.escapeOpen()', isOpen: escapeOpen, close: escapeClose })

export function reset(): void {
  /* The palette is NOT shut here, and that is the point: a reset runs on the way
     out, before the pointer moves, so the conversation whose desk is about to be
     on screen is not known yet (`sync`). Shutting it now and opening it again a
     moment later is a flicker with no information in it. `initialState` reads
     the conversation being left, which is what is on screen. */
  store.set(initialState())
}

export function _resetForTests(): void {
  animateDeskLayout()
  palette._resetForTests()
  store.set(initialState())
  seen._resetForTests()
  KEPT.clear()
  REPLAYING.clear()
}
