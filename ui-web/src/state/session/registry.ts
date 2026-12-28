/* Which conversation the page is on, and what becomes of the one it leaves.
 *
 * One `SessionRuntime` per session_key, one more for the draft that has no key
 * yet, and one `active` pointer saying which of them the page is showing. A
 * frame off the socket names its subscription, and the subscription names its
 * runtime -- so "which conversation is this about" is one lookup, and the four
 * page-level names that used to answer it (`live.subId`, `turnOwner`,
 * `viewGen`, and the two owner-taking dispatchers) are gone.
 *
 * The switch is here because only a switch can spend a view ticket: a
 * `session.resume` is a round trip, and the reader can leave while it is in
 * flight, so an answer whose ticket has been spent is dropped rather than
 * painted over the conversation that overtook it.
 */

import { drawMeter, goPaint as goState, loadDraft, parkDraft, queueClear, queueRestore, setLiveAnchor, turn } from '../../features/composer/mount'
import { loadProviders, selectionForStream } from '../../features/model/source'
import { rowFrom, SESS_CHANNELS } from '../../features/rail/source'
import { draw as sessionDraw, endRename, markNew as markNewCurrent, reconcileRows } from '../../features/rail/store'
import { plainTitle } from '../../features/rail/title'
import { leaveDeletedSession } from '../../features/rail/wire'
import { loadPermMode } from '../../features/settings/source'
import { killStatus, status as transcriptStatus, stopStream } from '../../features/transcript/mount'
import { renderHistory, revealHistoryMessage } from '../../features/transcript/source'
import { wsOnHistory } from '../../features/workspace/record'
import { wsSetRoot } from '../../features/workspace/source'
import { loadDeliveries } from '../../features/workspace/store'
import { t } from '../../i18n/t'
import { $ } from '../../lib/dom'
import { isImportedKey } from '../../lib/imported'
import { current as sessionCurrent, setCurrent as sessionSet } from '../../lib/session'
import { gateway } from '../../rpc/gateway'
import { draw as drawBanner } from '../banner'
import { clear as clearCtx } from '../ctxWindow'
import { load as loadEffort } from '../effort'
import { adopt as adoptBases, clearStaged as clearStagedBases } from '../mentions'
import { load as loadTier } from '../tier'
import { show as toast } from '../toast'
import { clearStaged as clearStagedWorkdir } from '../workdir'
import { reset as wsReset, settle as wsSettle, setOpen as setWs } from '../ws'
import { noteRow, pitch, readOnly, unpitch } from './conversation'
import { applyUsage } from './ctxReport'
import { drop as dropHost, dropAll as dropHeldHosts } from './hosts'
import * as jump from './jump'
import { park as parkInPlace, resume as resumeInPlace } from './residency'
import { forgetLanding, refreshDag, resume as resumeConversation } from './resume'
import { open as sessionOpen, replace as sessionReplace, rows as sessionRows, sess } from './rows'
import { drain, SessionRuntime, reset as resetTurnState } from './runtime'
import { dispatch } from './stages'

import type { SessRow } from '../../features/rail/types'

const byKey = new Map<string, SessionRuntime>()
const bySub = new Map<string, SessionRuntime>()

/* The new-task screen: a conversation that does not exist on disk yet. It is a
   runtime like any other so that a model, a tier and a permission mode picked
   before the first message have somewhere to live, and `mint` hands the whole
   of it to the session the first message creates. */
let draftRt: SessionRuntime | null = null
let activeRt: SessionRuntime | null = null

/* Which switch the visible page belongs to. Every switch takes the next
   ticket, and an answer whose ticket has been spent is dropped rather than
   painted, which is lossless because a re-open reads the same transcript back
   off disk. */
let switches = 0

export const switchToken = (): number => switches

const nextToken = (): number => { switches += 1; return switches }

/* A change the agent made to its own settings (raven_config) can move what the
   open conversation runs on -- its model, its permission mode -- and nothing
   else tells the page: the chips read those only when a conversation opens or
   the reader picks. Under the current ticket, not a new one, so the view is
   not reset and a reader who has since left keeps the page they moved to. */
export function rereadChips(): void {
  const sid = sessionCurrent()
  void loadProviders(sid, switches)
  void loadPermMode(sid, switches)
}

export function draft(): SessionRuntime {
  if (!draftRt) draftRt = new SessionRuntime(null)
  return draftRt
}

/** The runtime one conversation's frames belong to, or nothing. */
export const get = (key: string | null | undefined): SessionRuntime | undefined =>
  (key ? byKey.get(key) : undefined)

/** The same, made if this is the first frame for that conversation. */
export function ensure(key: string | null | undefined): SessionRuntime {
  if (!key) return draft()
  const found = byKey.get(key)
  if (found) return found
  const made = new SessionRuntime(key)
  byKey.set(key, made)
  return made
}

/** The conversation the page is showing. */
export function viewRuntime(): SessionRuntime {
  if (!activeRt) activeRt = ensure(sessionCurrent())
  return activeRt
}

export const isActiveRuntime = (rt: SessionRuntime): boolean => activeRt === rt

/** The conversation the reader is now looking at. */
export function adopt(key: string | null | undefined): SessionRuntime {
  activeRt = ensure(key)
  return activeRt
}

export const adoptRuntime = (rt: SessionRuntime): void => { activeRt = rt }

/* Nobody sets the pointer for a frame: `viewRuntime` above answers with the
   conversation the session pointer names when no switch has claimed one, which
   is what replaced recording the turn's owner by hand at three send sites. */

/** Nothing is on screen: the switch is between two conversations. */
export const release = (): void => { activeRt = null }

/** Whether the page is on the new-task screen rather than in a conversation. */
export const isDraft = (): boolean => activeRt !== null && activeRt === draftRt

/* The draft became a conversation. Everything it was holding belongs to that
   conversation now -- the staged picks, the lane it drew into, the phase of the
   turn already being sent -- so the runtime is given the key rather than
   replaced by a new one, and the next new-task screen gets a fresh draft. */
export function mint(rt: SessionRuntime, key: string): void {
  rt.key = key
  byKey.set(key, rt)
  if (rt.subscriptionId) bySub.set(rt.subscriptionId, rt)
  if (draftRt === rt) draftRt = null
}

/* ---- subscriptions ----------------------------------------------------- */

/* Whether the gateway handed this subscription a turn in flight, or `null`
   when there was nothing to ask: the conversation already had a stream, or the
   call failed. Answered from the far side of the registration, so a `false`
   means the turn ended before this subscription existed and no event of it is
   coming -- see turn_subscribe in raven/rpc/methods/turn.py. */
export async function subscribe(sessionKey: string, resumingTurn = false): Promise<boolean | null> {
  const rt = ensure(sessionKey)
  if (rt.subscriptionId) return null
  if (rt.subscribing) return rt.subscribing
  /* Each registration replays the whole live turn. A quick return must join
     the first registration even before the gateway gives it an id. */
  const pending: Promise<boolean | null> = gateway().call('turn.subscribe', { session_key: sessionKey }).then(r => {
    if (rt.subscribing !== pending) {
      unsubscribe(r.subscription_id)
      return null
    }
    record(sessionKey, r.subscription_id)
    if (resumingTurn && !r.running) {
      rt.historyGap = 'ended'
      const row = sess(sessionKey)
      if (row?.status === 'run') { row.status = null; sessionDraw() }
    }
    return !!r.running
  }).catch((e: unknown) => {
    if (rt.subscribing === pending) toast(t('gui.op.subscribe_failed', { detail: (e as Error).message || e }))
    return null
  }).finally(() => {
    if (rt.subscribing === pending) rt.subscribing = null
  })
  rt.subscribing = pending
  return pending
}

function unsubscribe(id: string): void {
  gateway().call('turn.unsubscribe', { subscription_id: id }).catch(() => {})
}

/* A conversation's stream, by the id the gateway answered with. Its own name
   because a test has to be able to put one on the books without a round trip. */
export function record(key: string | null | undefined, subscriptionId: string | null): void {
  const rt = ensure(key)
  if (rt.subscriptionId) bySub.delete(rt.subscriptionId)
  rt.subscriptionId = subscriptionId
  if (subscriptionId) bySub.set(subscriptionId, rt)
}

/** Which conversation a frame that names a subscription belongs to. */
export const bySubscription = (id: string): string | undefined => bySub.get(id)?.key ?? undefined

/** The runtime itself, which is what the pipeline routes to. */
export const bySubscriptionRuntime = (id: string): SessionRuntime | undefined => bySub.get(id)

/** Stop reading a conversation's stream, and forget that it had one. */
export function forget(key: string): void {
  const rt = get(key)
  if (!rt) return
  rt.subscribing = null
  const subId = rt.subscriptionId
  if (!subId) return
  rt.subscriptionId = null
  bySub.delete(subId)
  unsubscribe(subId)
}

/* ---- the badge on a row this page is not listening to ------------------ */

/* A `run` badge on a row this page holds no subscription for came off
   `session.list`, and only another `session.list` will ever take it off: that
   turn's frames go to whoever started it -- a second tab, a cron run, a turn
   that began before this page loaded -- and both callers of `refreshList` are
   about a conversation this page IS subscribed to. So while such a row is on
   the rail, ask again on a clock; the poll stops itself the moment none is
   left, and a list answer that brings one back arms it again. */
const LISTED_RUN_POLL_MS = 5000
let listedRunTimer: ReturnType<typeof setTimeout> | null = null

const anyListedRunning = (): boolean =>
  sessionRows().some((row: SessRow) => row.status === 'run' && !get(row.id)?.subscriptionId)

/** Keep asking the server while a row says somebody else is answering. */
export function watchListedRunning(): void {
  if (listedRunTimer || !anyListedRunning()) return
  listedRunTimer = setTimeout(() => { listedRunTimer = null; void refreshList() }, LISTED_RUN_POLL_MS)
}

export async function refreshList(): Promise<void> {
  try {
    const r = await gateway().call('session.list', { channels: SESS_CHANNELS })
    const rows = (r.sessions || []).map(rowFrom)
    // Pins and persisted fields come from the server. Only the running/done
    // marker is client state; a not-yet-saved current row also survives until
    // the first list response that contains it.
    const reconciled = reconcileRows(sessionRows(), rows, sessionCurrent())
    const currentMissing = reconciled.currentMissing
    sessionReplace(reconciled.rows)
    if (currentMissing) await leaveDeletedSession(sessionCurrent() as string)
    else sessionDraw()
  } catch { /* keep the stale list */ }
  watchListedRunning()
}

/* ---- the switch -------------------------------------------------------- */

function resetView(rt: SessionRuntime, nextKey?: string | null): void {
  turn.dispatch({ type: 'idle' }); queueClear()
  stopStream()
  /* The turn state belongs to the conversation, so one that kept a turn while
     it was away keeps it: the wipe is for a conversation arrived at fresh,
     which is every conversation that reads itself back off disk. */
  if (!rt.events) resetTurnState(rt)
  wsReset(nextKey)
  setWs(false)
  /* The empty state ends when the reader leaves it, not when its replacement
     finishes arriving: holding it across the round trip left the wordmark and
     the centred composer sitting over an empty stage, and dropped them 81px the
     moment the transcript landed. The draft pitches again right after. */
  unpitch()
  /* Whatever is still on the stage, which is never the lane of a conversation
     that kept its turn: `park` above took that host off and filed it on the
     runtime it belongs to. */
  $('#stage')!.innerHTML = ''
  $('#flash')!.textContent = ''
  drawMeter(); goState(); drawBanner()
}

export function switchToDraft(): void {
  /* Before anything reaches for h1#title -- here and in `switchTo`, the two
     paths that change which conversation is open. An open title editor stands
     IN PLACE OF that heading, so leaving it up would take the heading away for
     the life of the tab. Ending it commits, which is where a name typed there
     belongs: the conversation it was typed over, not the one being opened. */
  endRename()
  /* A draft is the reader asking for a new task; the tab's landing note goes
     even when the pointer was already null, or a reload would come back to the
     conversation this draft replaced. */
  forgetLanding()
  const gen = nextToken()
  park()
  parkDraft(); loadDraft('new')
  /* A fresh draft, so the model, tier, permission mode and working directory
     a previous one staged and never sent go with it: an invisible choice must
     not cross from one conversation to another. */
  draftRt = null
  clearStagedWorkdir()
  /* And the bases it was pointed at: an invisible choice must not cross from
     one conversation to another, and what a draft may search is exactly that
     -- nothing on screen says it once the menu is shut but the count. */
  clearStagedBases()
  /* And the window the conversation left behind: its fill, its size and its
     parts. A draft is a conversation that has measured nothing, so carrying
     any of them over would draw the one just left under the new task's name. */
  clearCtx()
  const rt = draft()
  adoptRuntime(rt)
  resetView(rt)
  readOnly(false)
  sessionSet(null)
  // A draft runs the configured default, so leaving a conversation for one has
  // to read that default back or the chip keeps claiming the model of the
  // conversation just left. A null session omits the field, which is the
  // default's own answer. The tier and the permission mode are the same.
  void loadProviders(null, gen)
  void loadTier(null, gen)
  void loadEffort(null, gen)
  void loadPermMode(null, gen)
  $('#title')!.textContent = t('gui.new_task')
  pitch(); sessionDraw(); $('#ta')!.focus()
}

export function discardLane(rt: SessionRuntime): void {
  rt.historyGap = null
  rt.parkedModel = null
  rt.events = null
  if (rt.host) {
    rt.host.remove()
    dropHost(rt.host)
    rt.host = null
  }
}

/* `turnOver` is the re-open below telling the second pass what only the first
   one can know: the subscription this page already holds has said the turn is
   finished, and nothing on this side can learn that again -- `subscribe`
   answers null for a stream it is reusing, and `session.resume` goes on
   reporting `running` for as long as the gateway takes to unwind the cancelled
   turn (raven/rpc/methods/turn.py emits the error frame first, and the active
   slot clears at the worker's unwind). Without it the second pass arms the
   machine off a `running` that is already false in fact, and the stop button
   stays up over a finished answer. */
export async function switchTo(s: SessRow, turnOver = false, reload = false): Promise<void> {
  if (reload && turn.busy()) return
  endRename()
  const gen = nextToken()
  /* What the page was showing, read before `park` releases it. Not the session
     pointer: a rail click moves that to the conversation being opened before
     it asks for it, so it cannot tell a switch from the reconnect's reopen. */
  const leaving = activeRt
  park()
  parkDraft(); loadDraft(s.id)
  let rt = ensure(s.id)
  adoptRuntime(rt)
  const gap = rt.historyGap
  if (gap === 'overflow') forget(s.id)
  if (gap === 'ended') turnOver = true
  if (gap || reload) discardLane(rt)
  /* The window on screen is the conversation left behind's -- its fill, its
     size and its parts -- and nothing on either path below is sure to replace
     it: a resume carries no usage for a session that measured none, and a kept
     turn brings its own only once it ends -- so all of it goes here, ahead of
     both. Whatever the new conversation has arrives from its own report. The
     reconnect reopens the same conversation and keeps its own. */
  if (leaving !== rt) clearCtx()
  // The model is per conversation now, so the chip must follow the one being
  // opened -- otherwise it keeps the model of the session left behind. Keyed to
  // s.id rather than sessionCurrent(): the current session is not switched over
  // until below (and not at all on the parked-turn path). The gen lets the
  // refresh drop itself if a later open overtakes it, since model.options
  // answers off-thread and can land out of order.
  if (!rt.promoting) {
    rt.staged.model = null; rt.staged.tier = null; rt.staged.perm = null; rt.staged.effort = null
  }
  void loadProviders(s.id, gen, rt.events ? rt.parkedModel : null)
  /* Read here rather than from `session.onChange`, which is what the tier used
     and what left it stale: `setCurrent` returns early when the id is unchanged,
     and the reconnect path reopens the SAME id. The loop holds session policies
     in memory (`_session_policies`, no persistence), so a gateway restart puts
     every session back on the catalogue default -- and the chip went on naming
     the tier from before the gap. Keyed to s.id and the switch, as the effort
     and the permission mode are: the current session is not switched over
     until below, so a read of "the current one" here was a read of the
     conversation being left, and its rung was painted on the one opened. */
  void loadTier(s.id, gen)
  /* The effort is kept on the session's record, so a reopen reads what it
     was left at -- including after a gateway restart, unlike the tier. Keyed
     to s.id and the switch, as the permission mode is: the current session
     is not switched over until below, so a read of "the current one" here
     would be a read of the conversation being left. */
  void loadEffort(s.id, gen)
  void loadPermMode(s.id, gen)
  // Opening it IS reading it. ``s`` can be a bare {id, title} from the
  // reconnect path, so clear the flag on the row in sessionRows(), not on the arg.
  const row = sess(s.id)
  /* `ask` clears for the same reason `done` does: opening the conversation is
     answering the notice. The rack mounts whatever was waiting the moment this
     conversation is the open one, so the row has done its job and a badge left
     behind would outlive the sheet it was pointing at. */
  if (row && (row.status === 'done' || row.status === 'ask')) row.status = null
  markNewCurrent()
  resetView(rt, s.id)
  /* A conversation that waited with an idle turn keeps its queue across the
     switch, exactly as a kept turn's `resume` hands its own back; the disk
     reload below is the transcript's, not the queue's. */
  if (!rt.events && rt.queue.length) queueRestore(rt.queue)
  /* Before the conversation is asked for: the composer must not stand there for
     the length of a round trip on a conversation it can never send to. */
  readOnly(isImportedKey(s.id))
  $('#title')!.textContent = plainTitle(s.title)
  // A kept turn resumes in place of a disk reload: the transcript on disk does
  // not have the still-streaming content, the lane this conversation kept does.
  if (rt.events && !reload) {
    sessionSet(s.id)
    wsSetRoot(rt.wsRoot)
    adoptBases(rt.knowledgeBases)
    resume(rt)
    await subscribe(s.id)
    if (gen !== switches) return
    if (rt.historyGap === 'ended') return recoverEnded(s, rt)
    /* The graph alone, and after the replay above so it reads whatever that put
       back. A conversation buffers the frames it misses, but only while its
       turn is running -- and a graph outlives the turn that started it, so every
       node report after that turn ended was dropped and the sheet is stale. Not
       the whole of `view.resume`: its desk half replays the reader's opens
       through the same verbs a click goes through, and every window they had
       would come back twice. Not awaited, for the reason the resume below is
       not. */
    refreshDag(s.id)
    return
  }
  try {
    const r = await gateway().call('session.resume', { session_id: s.id })
    /* Somebody else's page now. Everything below writes what the reader is
       looking at -- the pointer, the rail selection, the context ring, the
       transcript, the panes -- so a spent ticket has to stop here rather than
       repaint over the switch that overtook it. */
    if (gen !== switches) return
    if (r.session_id && r.session_id !== s.id) {
      /* An unavailable transcript can return a fresh session. Its stream
         and any subsequent send must agree on the new key. */
      s.id = r.session_id
      rt = adopt(s.id)
      void loadProviders(s.id, gen)
      queueClear()
      loadDraft(s.id)
    }
    sessionSet(s.id)
    /* resume hands back the canonical id, so the row rendered from the listed
       id no longer matches the current pointer -- without this redraw the rail
       shows nothing selected until the reader clicks a session themselves. */
    sessionDraw()
    /* The session's working directory, for the path shortener. It rides on
       every init bundle and used to be learned from a directory listing, which
       is a call the page no longer makes. */
    rt.wsRoot = (r.info && r.info.cwd) || null
    wsSetRoot(r.info && r.info.cwd)
    /* And what it is pointed at, off the same bundle: without this the picker
       draws a conversation with three bases attached as attached to none, and
       the reader's next tick would write that emptiness back. */
    adoptBases((r.info && r.info.knowledge_bases) || [])
    const u = (r.info && r.info.usage) || {}
    /* context_estimated rides along in this payload and is not passed on: the
       ring has nowhere to say an estimate, so the writer takes two numbers.
       See state/ctxWindow.ts. */
    applyUsage(u)
    /* The turn this conversation is in the middle of, which nothing else on a
       page that has just loaded can know: its frames went to a socket this page
       did not have. Put the machine back into the state `message.start` would
       have left it in, so the stop button is there, a send queues instead of
       being refused as -32003, and the deltas still to come open a step of
       their own. What already streamed is not recoverable and is not pretended
       at -- the reader picks the answer up from where it has got to. */
    if (r.info && r.info.running && !turnOver) {
      /* Anchored before anything paints the live row: left to default to
         `Date.now()`, the clock on it started again from zero at every reload
         of the same turn. How long the turn has been running is measured on the
         server and the age is what travels, so the browser never reads a server
         wall clock against its own -- in another timezone that is the offset
         between the two, or a turn that started in the future. */
      const ran = r.info.running_ms
      if (typeof ran === 'number' && Number.isFinite(ran)) {
        const askedAt = Date.now() - ran
        setLiveAnchor(askedAt); rt.startedAt = askedAt
      }
      rt.dispatch({ type: 'stream', cancellable: true }); goState()
    }
    /* Every graph this conversation started, oldest first, as the gateway
       stamped them onto the rows that started them. This is the only source
       that survives a run the reader never saw start: no live event reached
       this page for it, so nothing was written down -- see state/session/resume.ts. */
    const dagRuns = (r.messages || [])
      .map((m) => (m && m.dag_run_id) || '')
      .filter((id): id is string => !!id)
    if (r.messages && r.messages.length) {
      // The desk uses these changes to determine its inset before the transcript paints.
      wsOnHistory(r.messages)
      renderHistory(r.messages)
      /* A search hit asked for a stored message: the history read that just
         ran recorded which row drew it. Consumed here, so a later reconnect
         replay does not scroll the reader away from where they are. */
      const target = jump.take(s.id)
      if (target !== null) revealHistoryMessage(jump.indexOf(r.messages, target))
    } else if (isImportedKey(s.id)) {
      /* Not the empty state: a package with no session record still has a
         trajectory, and the empty state is what takes the toggle to it away. */
      noteRow(t('gui.sess.imported_no_transcript'), '', { quiet: true })
    } else pitch()
    /* After the replay, because the replay is the better answer where it has
       one: a manifest on a stored turn knows which turn delivered the file, and
       the registry only knows that this conversation did. What the registry
       adds is everything the replay cannot carry -- a turn still in flight when
       the socket dropped, and one whose messages a compaction has since
       archived. Not awaited: the shelf fills when it answers. */
    loadDeliveries(s.id)
    const running = await subscribe(s.id, !!r.info?.running && !turnOver)
    /* Checked again on this side of the subscribe: the round trip is one more
       place a reader can leave from, and a replayed file window opens on
       whichever desk is on screen. */
    if (gen !== switches) return
    if (rt.historyGap === 'ended') return recoverEnded(s, rt)
    showPendingError(rt)
    if (rt.queue.length && running !== true && !turn.busy()) drain()
    /* Last, and only on this path. The reader may be arriving here after a
       reload -- or after an upgrade replaced the page under them -- in which
       case the graph they were watching and the windows they had open are
       recorded but not on screen. The kept-turn path above takes the graph half
       of this and not the desk half: its conversation never left this page, so
       its windows are still open and replaying them would give the reader each
       one twice -- but its graph went on running with nobody listening, which is
       why that path calls `refreshDag` rather than returning outright.
       Not awaited: it reads the run and the panes back from the gateway, and
       the transcript is already up. */
    resumeConversation(s.id, dagRuns)
  } catch (e) {
    /* Same for the failure: a session the reader has already left must not
       empty their stage, and must not raise a toast about a page nobody is on. */
    if (gen !== switches) return
    /* The pointer never moved, so whatever `resetView` above marked as being
       left is still the conversation on screen. A spent ticket has already had
       its mark overwritten by the switch that overtook it. */
    wsSettle()
    pitch()
    toast(t('gui.op.open_failed', { detail: (e as Error).message || e }))
  }
}

/* The turn ended between resume and subscribe. A switch may have parked
   this runtime in the meantime. Only its current view can rebuild the lane. */
function recoverEnded(s: SessRow, rt: SessionRuntime): Promise<void> {
  rt.dispatch({ type: 'idle' })
  setLiveAnchor(0)
  return switchTo(s, true)
}

/** Read an already-open conversation back from disk, even if it kept a lane. */
export async function replay(s: SessRow): Promise<void> {
  await switchTo(s, false, true)
}

/* ---- a fresh socket ---------------------------------------------------- */

/* A fresh socket voids every server-side subscription, and the frames a kept
   turn missed while the socket was down are unrecoverable -- drop what every
   conversation kept and let re-opens rebuild from disk. */
export async function reconnect(): Promise<void> {
  killStatus()
  for (const rt of byKey.values()) {
    rt.subscriptionId = null; rt.subscribing = null; rt.historyGap = null
    rt.events = null; rt.host = null
  }
  dropHeldHosts()
  draft().subscriptionId = null
  bySub.clear()
  sessionRows().forEach((s: SessRow) => { if (s.status === 'run') s.status = null })
  /* Re-subscribing is not enough: events emitted while the socket was down
   are gone, and if the turn ENDED in that gap the client would keep its
   busy spinner forever. Reload the whole session from disk instead -- the
   transcript is persisted server-side, so a full re-open is lossless, and
   a turn that is genuinely still running keeps streaming into the fresh
   subscription that the switch sets up. */
  const current = sessionCurrent()
  if (current && !isDraft()) {
    turn.dispatch({ type: 'idle' })
    /* End the editor before reading anything it can change. The teardown
     inside the switch is too late for THIS caller: it is the only one that
     builds a detached { id, title } instead of handing over the live row, so a
     title read here and committed there gets painted stale over the heading the
     commit had just restored. Every other caller passes the row itself and is
     immune by construction.

     And the row is what carries the title; the heading is only where it is
     drawn. Reading the heading FIRST died here with an editor open --
     h1#title does not exist while the input stands in its place, so the
     handler threw on this line and the conversation was never reloaded,
     never re-subscribed and never told the reader it was back. It is the
     wrong first source twice over besides: it holds the plain form with any
     leading icon stripped, and it holds nothing at all while a name is being
     generated. It stays as the last resort for the one thing the row cannot
     answer -- a current conversation that is not in the list. */
    endRename()
    const open = sess(current)
    const heading = $('#title')
    const title = (open && open.title) || (heading && heading.textContent) || ''
    await sessionOpen({ id: current, title })
    transcriptStatus(t('gui.reconnected'))
    setTimeout(() => killStatus(), 2500)
    /* The queue survived the reload (a parked conversation keeps it), so a
       message that waited for the engine goes out now that the turn state is
       the server's again. A running turn still owns the lane: its own end
       drains the queue, as it always has. A reader who moved on while the
       reload ran left the queue to the conversation they are on now. */
    if (sessionCurrent() === current && !turn.busy()) drain()
  } else if (current) {
    void subscribe(current)
  }
}

/* ---- residency --------------------------------------------------------- */

export function park(): void {
  const rt = activeRt
  parkInPlace()
  if (rt?.events) {
    rt.parkedModel = rt.key && !rt.promoting && !rt.staged.pendingModel ? selectionForStream(rt.key) : null
  }
}

export { dispatchTo } from './residency'

/* The half of a return that residency cannot do on its own: what a buffered
   frame means is the pipeline's, so the applier is handed over here. */
export function resume(rt: SessionRuntime): void {
  resumeInPlace(rt, dispatch)
  showPendingError(rt)
  /* The queue moves once the conversation is back and its phase with it: a
     turn that ended while it was away leaves the engine free. */
  if (!turn.busy()) drain()
}

function showPendingError(rt: SessionRuntime): void {
  if (!rt.showSendError) return
  rt.showSendError()
  rt.showSendError = null
  const row = sess(rt.key)
  if (row?.status === 'err') { row.status = null; sessionDraw() }
}

/** Whether the conversation still holds its turn while it is off screen. */
export const isResident = (key: string): boolean => !!get(key)?.events

/** The runtime holding that turn, for a caller that wants what it kept. */
export function parked(key: string): SessionRuntime | undefined {
  const rt = get(key)
  return rt && rt.events ? rt : undefined
}

/* Whether any conversation is holding this lane host -- the question the
   transcript island asks before it drops a detached one. Kept as a set of its
   own (./hosts) so that the island's renderer can ask it without importing the
   session layer behind it. */
export { holdsHost } from './hosts'

/* Test seam only: the draft runtime, the active pointer and the switch counter
   are the module's. The runtimes themselves are dropped with them: a case's
   conversation must not be the next case's active one. */
export function _resetForTests(): void {
  if (listedRunTimer) { clearTimeout(listedRunTimer); listedRunTimer = null }
  draftRt = null
  activeRt = null
  switches = 0
}
