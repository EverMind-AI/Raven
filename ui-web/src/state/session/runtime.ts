/* One conversation's turn: its clock, its name, its sends and the things a
 * reader can do to it.
 *
 * A `SessionRuntime` is everything that belongs to ONE conversation and
 * outlives a look at another: the phase its turn is in, the step that is open,
 * the calls in flight, the say buffer the rail's preview reads, the queue
 * waiting behind the turn, the wait for a generated title, the model, tier and
 * permission mode a draft picked before it had a conversation to scope them to,
 * and the DOM host its transcript lane lives in.
 *
 * The page shows one of them at a time, and that one -- the registry's `active`
 * -- is the only one whose phase and queue are mirrored into the composer
 * island's own stores, because those stores ARE the visible turn. Everything
 * else is held here until the conversation is looked at again, which is what
 * replaced the page-level `live` object, the parked-turn snapshots and the four
 * names that used to say which conversation a frame was about.
 */

import { claimDraft as claimComposerDraft } from '../../features/composer/mount'
import { drawMeter, goPaint as goState, queuePush, queueShift, turn } from '../../features/composer/mount'
import { reduce } from '../../features/composer/turn'
import { claimDraft as claimDeskDraft } from '../../features/desk/store'
import { adoptSelection, chipModel, loadProviders, rememberUsed } from '../../features/model/source'
import { rowPreview, touchSession } from '../../features/rail/source'
import { draw as sessionDraw } from '../../features/rail/store'
import { plainTitle } from '../../features/rail/title'
import { loadPermMode } from '../../features/settings/source'
import * as transcript from '../../features/transcript/mount'
import { down as scrollTranscriptDown } from '../../features/transcript/tail'
import { wsSetRoot as wsSetRootImpl } from '../../features/workspace/source'
import { currentTurn as wsCurrentTurn } from '../../features/workspace/store'
import { t } from '../../i18n/t'
import { $ } from '../../lib/dom'
import { formatDuration as dur } from '../../lib/duration'
import { isImportedKey } from '../../lib/imported'
import { show as ntfPush } from '../../lib/notifications'
import { current as sessionCurrent, setCurrent as sessionSet } from '../../lib/session'
import { hasNamingFlag, hasTurnDuration } from '../../rpc/capabilities'
import { gateway } from '../../rpc/gateway'
import { ask as confirmAsk } from '../confirm'
import { load as loadEffort } from '../effort'
import { adopt as adoptBases, staged as stagedBases } from '../mentions'
import { ds, sources } from '../sources'
import { load as loadTier } from '../tier'
import { show as toast } from '../toast'
import { clearStaged as clearStagedWorkdir, staged as stagedWorkdir } from '../workdir'
import { ask, noteRow, noteSay, pitch, splitAtts } from './conversation'
import { applyUsage } from './ctxReport'
import { generation } from './generation'
import { beginNaming, namingDeclined } from './naming'
import { get, isActiveRuntime, isDraft as registryIsDraft, mint, subscribe, viewRuntime } from './registry'
import { rows as sessionRows, sess } from './rows'

import type { TurnEvent, TurnSnapshot } from '../../features/composer/turn'
import type { QueuedMessage } from '../../features/composer/types'
import type { Recent } from '../../features/model/recent'
import type { SessRow } from '../../features/rail/types'
import type { UsageReport } from './ctxReport'
import type { Staging } from './staging'

/* The usage a message.complete carries: the window's two counts and the parts
   `applyUsage` reads, plus the token names its fallback measures here. Said as
   one type rather than `Record<string, number>`, which typed the divided parts
   as a count and let a reader of `usage.context_parts` believe it was one. */
type TurnUsagePayload = UsageReport & { input_tokens?: number; prompt_tokens?: number }

/* The composer island's stores hold the visible conversation's phase and
   queue, so a runtime that is NOT on screen keeps its own copies here and the
   one that is reads and writes theirs. */
const IDLE: TurnSnapshot = { phase: 'idle', cancellable: false, resume: null }

interface OpenCall { h: { done(...a: unknown[]): void }; st: unknown; t0: number; name: string; args: unknown }

export class SessionRuntime {
  /* null while this is the new-task screen: a draft is a conversation that
     does not exist on disk yet, and `mint` gives it its key. */
  key: string | null

  subscriptionId: string | null = null

  /* Only read while this runtime is off screen; the visible one's phase is the
     composer island's, which is what `goState` and the stop button read. */
  phase: TurnSnapshot = IDLE

  st: ReturnType<typeof transcript.step> | null = null
  steps: Array<ReturnType<typeof transcript.step>> = []
  say = ''
  open = new Map<string, OpenCall>()
  sawEpisode = false
  startedAt = 0
  answerAt = 0

  /* The running turn's id when the runtime opened it (a delegated result
     re-entering), from its `turn.started`; null for a turn a send opened. The
     stop button names it, because no handle was bound for such a turn and
     `turn.cancel` reaches it only by id -- and only while it is the one
     running, so a stop that arrives late cannot land on the next turn. */
  openedTurn: string | null = null

  /* The id of the turn running in this conversation, from the frame that
     opened it: `message.start` for a turn a send opened, `turn.started` for
     one the runtime opened. It is what tells one frame apart from another --
     a refusal that holds the lane busy has to know which turn's late
     completion to drop, and only the page knows which turn the reader
     pressed stop on. */
  turnId: string | null = null

  /* A refusal is holding the lane: the server said the lane still has a turn
     to run whose first frame has not arrived, so the queue waits and no stop
     is offered until a frame names it -- the turn's own opening frame, or the
     frame that ends a turn which sent none. */
  holding = false

  /* The turn such a refusal is holding the lane for: the turn the reader
     stopped. Its own late frames are dropped rather than folded -- the stop
     already folded it, and a fold releases the queue into the turn that is
     starting. Its end arrives as a completion, or as the notice a cancel
     from another client sends in its place. Null when the page never saw that
     turn's opening frame, and then no frame can be told from the next turn's. */
  heldTurn: string | null = null

  /* Set by the notice that says the model chose not to reply, and read when the
     turn lands, a stop or a failure included: such a turn has no answer, so
     nothing it said is promoted into one. Cleared with the rest of the turn by
     `reset`, and again where a turn opens, so the mark never outlives its turn. */
  silent = false

  /* Only read while off screen, same as `phase`. */
  queue: QueuedMessage[] = []

  /* The mid-turn messages already drawn from `message.injected`, by turn id,
     each with the bubble drawn for it. Kept past the end of the turn on
     purpose: the fallback -- the host turn ended before its next drain -- runs
     the same message as a turn of its own and opens it with `message.start`
     under the same id, which arrives after this turn has been reset. The
     bubble is what that frame re-files, from inside the ended turn to the head
     of the turn now opening. */
  injected = new Map<string, number>()

  /* The message a retry would re-send. Held here rather than read back off the
     last `.ask` bubble, which is markup and may belong to another
     conversation. */
  lastAsk = ''

  /* The group that message was sent with, so its retry carries the same one
     rather than a bar the reader picked since. */
  lastAskMoveOn: string | undefined

  /* The bubble a send drew for a turn whose `message.start` has not arrived:
     that frame files the turn's id on it, and a task board step finds the
     turn by that id. Null once filed. */
  asked: number | null = null

  /* The wait for a generated title: the opening line to fall back to, and the
     backstop timer. */
  naming: { fallback: string; timer: ReturnType<typeof setTimeout> } | null = null

  /* A model, tier and permission mode picked while this was still a draft.
     Applied to the conversation the first message mints, then forgotten. */
  staged: Staging = { model: null, tier: null, perm: null, effort: null }

  wsRoot: string | null = null

  /* The transcript lane's DOM host, held while this conversation is off screen
     with a turn still running: the streamed tokens live in the lane's store and
     the lane's life is tied to this element (features/transcript/mount.tsx). */
  host: HTMLElement | null = null

  /* The frames that arrived while this conversation was off screen, or null
     when it is not holding a turn at all. Non-null IS "parked". */
  events: unknown[] | null = null

  /* The rest of what a look at another conversation would otherwise zero: the
     live clock's anchor, the workspace record and which pane was open. */
  liveT0 = 0
  ws: unknown = null
  pane: { tab: string; picked: unknown } | null = null

  constructor(key: string | null) {
    this.key = key
    this.startedAt = Date.now()
  }

  /* A phase event for THIS conversation, whether or not it is on screen. The
     one on screen moves the island's machine, which is what the composer and
     the stop button read; one that is holding a turn off screen folds the
     event into the copy it kept. A conversation that is neither -- no turn of
     its own and not being looked at -- has nowhere to put it, and dropping it
     is what the page has always done. */
  dispatch(event: TurnEvent): void {
    /* The one on screen keeps its phase in the island's machine, which is what
       the composer and the stop button read; `phase` below is only the copy a
       conversation takes when it leaves, so nothing writes it here. */
    if (isActiveRuntime(this)) { turn.dispatch(event); return }
    if (this.events) this.phase = reduce(this.phase, event)
  }
}

/* ---- the turn's own state ---------------------------------------------- */

/** The open step, the streamed say buffer, the calls in flight, the stamps. */
export const state = (): SessionRuntime => viewRuntime()

/** Back to a conversation with no turn running. */
export function reset(rt: SessionRuntime = viewRuntime()): void {
  transcript.stopStream()
  rt.st = null; rt.steps = []; rt.say = ''; rt.open.clear(); rt.sawEpisode = false; rt.silent = false
  rt.openedTurn = null
  rt.turnId = null
  rt.holding = false
  rt.heldTurn = null
  rt.startedAt = Date.now()
  rt.answerAt = 0
}

export function ensureStep(rt: SessionRuntime = viewRuntime()) {
  if (!rt.st) { rt.st = transcript.step(); rt.steps.push(rt.st) }
  return rt.st
}

/* A step opened while no turn is open here belongs to a turn that is gone: a
   stopped turn's late delta still calls `ensureStep` and opens one after the
   fold at the press, and adds its text to the say buffer. Every opening -- a
   send, `message.start`, `turn.started` -- lets go of both, so the next turn
   starts on a clean boundary and its preview and notification do not open
   with the stopped turn's tail. The step is sealed first so a late thought
   does not read as live forever.

   Keyed on `turnId`, which only a fold clears, rather than on the phase: a
   refusal that holds the lane reads `streaming` with no turn open, and a turn
   waiting on a prompt reads `waiting` with one. */
export function dropStaleSteps(rt: SessionRuntime = viewRuntime()): void {
  if (rt.turnId !== null) return
  rt.st?.seal()
  rt.st = null
  rt.steps = []
  flushSay(rt)
}

/** Only the local buffer resets; the step keeps its streamed narration. */
export function flushSay(rt: SessionRuntime = viewRuntime()): void {
  rt.say = ''
}

/* ---- the clock -------------------------------------------------------- */

/* How long the turn took. The runtime measures it and sends it on
   message.complete, so that number is the one to draw: timing it here measures
   when the events reached this page, which is a different span and one a
   reload cannot reproduce -- a page that was not open for the turn never saw
   its start, so the same turn came out one number live and another on replay.

   The local subtraction stays as the fallback, for a server too old to send
   the field and for a stop, which ends the turn without a message.complete. It
   stops at the last word of the answer, which is NOT what a reloaded
   transcript computes: the stamps on disk are written by `_save_turn` after
   the turn is fully unwound, so post-turn housekeeping is inside their span
   and outside this one. Hence a fallback, not a second opinion. */
export function duration(serverMs?: number, rt: SessionRuntime = viewRuntime()): string | null {
  if (hasTurnDuration(serverMs)) return dur(Math.max(serverMs as number, 1000))
  const ms = (rt.answerAt || Date.now()) - rt.startedAt
  return rt.startedAt ? dur(Math.max(ms, 1000)) : null
}

export const fmtTok = (n: number): string => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n))

/* The turn folds ONCE, at message.complete: mid-stream nothing can tell the
   answer from another line of narration. */
export function finishTurn(payload: unknown, rt: SessionRuntime = viewRuntime()): void {
  const p = (payload || {}) as { usage?: TurnUsagePayload; duration_ms?: number }
  const usage = p.usage || {}
  transcript.killStatus()
  /* The island promotes the streamed prose into the answer block where the
     prose stood, merges the silent stretches and folds the turn. */
  transcript.finishTurn(rt.st, rt.steps, duration(p.duration_ms, rt), rt.silent)
  /* The turn's products close it, after the answer and after any note: the
     bar is the last line of a turn, and it is only drawn once the turn is
     over -- nothing grows it mid-flight. */
  transcript.artifacts(wsCurrentTurn())
  turn.dispatch({ type: 'idle' })
  const inTok = usage.input_tokens || usage.prompt_tokens || 0
  /* The window fill is the turn's prompt, not the running total. */
  applyUsage(usage, inTok, true)
  const s = sess(sessionCurrent())
  /* A silent turn delivered nothing: it writes no preview, does not move its
     row up the rail (the server's list skips it for its time too) and raises no
     OS notification -- a ping is a delivery, which silence exists to avoid. */
  if (!rt.silent) {
    if (s && rt.say.trim()) s.last = rt.say.trim().split('\n')[0]!.slice(0, 60)
    touchSession(sessionCurrent(), rt.say)
    // OS notification when the answer lands while the window is in the
    // background; ntfPush itself checks focus and the user's preference.
    ntfPush(t('gui.set.ntf.done'), (s && s.title) || rt.say.trim().slice(0, 80))
  }
  reset(rt)
  drawMeter(); goState(); sessionDraw(); scrollTranscriptDown()
  const nx = queueShift()
  if (nx !== undefined) sendQueued(nx)
}

/* ---- sending ---------------------------------------------------------- */

/* The attachment note baked into the message is the record of what was handed
   over -- the reader's own bubble renders its chips from it, and it is what
   survives into session history. So the paths ride to the model as a typed
   `media` field as well, recovered from that same note rather than threaded
   separately: a queued message keeps only its text and its group by the time
   it is drained, and the draft path sends from a second place, so deriving
   here covers all three with one rule. The paths go over exactly as the note
   names them: the composer names an upload by the file it wrote and a file
   attached where it already was by its own path, so nothing here has to work
   out which file a spelling meant. */
export const mediaOf = (text: unknown): { media?: string[] } => {
  const paths = splitAtts(String(text)).atts
  return paths.length ? { media: paths } : {}
}

/* What a message carries when it goes, lent at boot (src/app/install.ts)
   rather than imported from a domain: the Task Board's Move on, which names
   the group the message is about -- in the message's words, which is what the
   bubble draws and what the conversation keeps, and to the server by id. The
   lent hook answers the message as it goes, or nothing. It rides the send itself, so
   nothing waits between the two and a Stop finds no moment where one has gone
   without the other. A message with one waits for a turn of its own rather
   than joining the one running, which was told about something else -- and
   it is taken as the message is sent, so it waits in the queue WITH that
   message. Taken when the queue lets the message go instead, it would go out
   with whichever message left first, a later bar's group included, and would
   keep every message sent meanwhile out of the running turn. Unlent, nothing
   is carried. */
export interface BeforeSend {
  take: (sessionKey: string | null, text: string) => Required<QueuedMessage> | null
}
let beforeSend: BeforeSend | null = null

export function lendBeforeSend(hook: BeforeSend | null): void {
  beforeSend = hook
}

/* Into the turn that is already running: the server merges it at that turn's
   next gap, so the reader can correct it while it works instead of waiting for
   the answer to a question they have already changed their mind about.

   Nothing here touches the runtime. The turn under way is still the turn, its
   clock and its retry text are still its own, and no bubble is drawn from this
   side -- `message.injected` draws it, in every window at once, which is the
   only way the sender and a second tab can agree on where it sits.

   Any refusal falls back to the queue the composer has always had: an old
   gateway that does not know the field (-32602), a lane that went idle between
   the busy check and the call (-32003), and a socket that dropped all look the
   same to the reader, and the message is still in front of them either way. */
export function sendMidTurn(text: string): void {
  const current = sessionCurrent()
  /* No conversation, no turn to merge into: the caller's guard reads the
     registry, this one reads the key actually being sent, and a send with none
     is refused by the gateway rather than queued. */
  if (!current) { queuePush(text); return }
  gateway().call('turn.send', { session_key: current, content: text, busy: 'inject', ...mediaOf(text) })
    .catch((e: unknown) => {
      queuePush(text)
      const err = e as { message?: string }
      const dropped = err.message === 'not connected'
      /* The queue is the recovery: the message already waits there, and a retry
         would send it a second time beside that copy. A dropped socket can take
         the turn with it, so that branch promises the message, never the turn. */
      noteRow(t(dropped ? 'gui.err.queued_offline' : 'gui.err.queued'), dropped ? '' : (err.message || String(e)))
      /* The completion can fold the turn between the busy check and this
         refusal: the queue is all that is left of the message, so let the engine
         pick it up once the server has unwound the turn that ended -- the same
         delay a cancelled turn's drain uses. */
      const was = sessionCurrent()
      setTimeout(() => { if (sessionCurrent() === was) drain() }, 400)
    })
}

/** Send, into the turn that is running or as one of its own. */
export function send(text: string): void {
  /* Every way of sending ends here, the ones that skip the composer's own
     button included; an imported session takes none of them. */
  if (isImportedKey(sessionCurrent())) return
  route(beforeSend?.take(sessionCurrent(), text) ?? { text })
}

/** A queued message, let go with the group it was sent with. */
export function sendQueued(queued: QueuedMessage): void {
  if (isImportedKey(sessionCurrent())) return
  route(queued)
}

/* A retry re-sends the message that failed, as it first went out: it keeps
   that message's group and never takes the bar, which by now may belong to
   another message. */
export function resend(text: string, moveOn?: string): void {
  if (isImportedKey(sessionCurrent())) return
  route(moveOn ? { text, moveOn } : { text })
}

function route({ text, moveOn }: QueuedMessage): void {
  /* There is no turn to merge into until the conversation exists. A draft's
     first message is still being turned into one -- `registryIsDraft` is
     already false while `promoting` runs its staged writes -- so a second
     message typed a moment later would call the gateway with no session key at
     all, which is a refusal the reader sees as a red row over a message the
     queue then delivers anyway. It waits in the queue, as it always has; so
     does a message about a Task Group (BeforeSend, above). */
  if (turn.busy()) {
    if (moveOn || registryIsDraft() || promoting) queuePush(text, moveOn)
    else sendMidTurn(text)
    return
  }
  const rt = viewRuntime()
  /* What a retry re-sends. Recorded after the attachment note is folded in, so
     the second attempt carries the same message as the first. */
  rt.lastAsk = text
  rt.lastAskMoveOn = moveOn
  rt.asked = ask(text)
  turn.dispatch({ type: 'send' })
  dropStaleSteps(rt)
  reset(rt)
  drawMeter(); goState(); sessionDraw()
  const failed = (e: unknown) => {
    const err = e as { message?: string }
    transcript.killStatus()
    turn.dispatch({ type: 'idle' })
    noteRow(t('gui.err.send'), err.message === 'not connected' ? t('gui.err.disconnected') : (err.message || String(e)),
      { retry: () => resend(text, moveOn) })
    goState(); drawMeter()
  }
  if (!registryIsDraft()) {
    sendOnSession(text, failed, moveOn)
    return
  }
  // The draft becomes a real session here, on its first message.
  ;(async () => {
    const id = await openConversation(rowPreview(text))
    beginNaming(text)
    const ran = runsOn(id)
    /* `sessionCurrent()` rather than `id`, which is what this has always sent:
       the two differ only when the reader opened another conversation inside
       the promotion above, and making them agree is a fix about where a raced
       first message lands, not about this one. Left alone deliberately. */
    const sent = await gateway().call('turn.send', {
      session_key: sessionCurrent() as string, content: text, ...mediaOf(text), ...(moveOn ? { move_on: moveOn } : {}),
    })
    if (ran && sent.accepted !== false) rememberUsed(ran)
    if (hasNamingFlag(sent) && sent.naming === false) namingDeclined(id as string)
  })().catch(failed)
}

/* A send onto a conversation that already exists, held until that conversation
 * is finished being made.
 *
 * A promotion the ROSTER started may still be running. It moves the pointer and
 * lowers the draft flag before awaiting the staged model, tier and permission
 * writes and the subscription, so the page reads as a settled conversation
 * while the draft's own settings are not on it yet and its events have nowhere
 * to arrive. Sending into that window starts the first turn on a conversation
 * that is half made, under settings the reader chose and did not get.
 *
 * Joined rather than queued, because `openConversation` answers exactly when
 * that setup is complete, which is exactly when this send is safe. The guard is
 * on this function rather than on its caller so that the wait cannot be
 * bypassed by a second way in -- the caller is one line either way. */
export function sendOnSession(text: string, failed: (e: unknown) => void, moveOn?: string): void {
  if (promoting) {
    openConversation().then(() => dispatchSend(text, failed, moveOn), failed)
    return
  }
  dispatchSend(text, failed, moveOn)
}

export function dispatchSend(text: string, failed: (e: unknown) => void, moveOn?: string): void {
  const current = sessionCurrent()
  touchSession(current, text)
  beginNaming(text)
  const ran = runsOn(current)
  /* `=== false`, not falsy: a server too old to carry the field says nothing
     at all, and reading that as "declined" would tear down a placeholder
     while a title really is on its way. Which servers carry it is
     rpc/capabilities.ts's question; what the verdict means stays here. */
  gateway()
    .call('turn.send', {
      session_key: current as string, content: text, ...mediaOf(text), ...(moveOn ? { move_on: moveOn } : {}),
    })
    .then((r) => {
      if (ran && r.accepted !== false) rememberUsed(ran)
      if (hasNamingFlag(r) && r.naming === false) namingDeclined(current as string)
    })
    .catch(failed)
}

/* Conversations whose staged model the server refused while they were being
   made, until the reload that refusal fired lands. Their first turn runs on the
   model the session already had, which the chip shows only once that reload
   lands -- so a send that reads the chip in that window records nothing. Cleared
   by that send or by the reload, whichever comes first: a conversation the
   roster made has no send to clear it, and its first one, however much later,
   would otherwise record nothing either. */
const refusedModel = new Set<string>()

/* The refusal's reload: it puts the chip back on what the session runs, and from
   then on the chip can be read again. */
function reconcileChip(sessionId: string, gen: number): void {
  void Promise.resolve(loadProviders(sessionId, gen)).finally(() => { refusedModel.delete(sessionId) })
}

/* What a turn leaving now on `sessionId` runs on, for the picker's recent list
   (features/model/recent.ts): the chip's model and account, read as the message
   goes and recorded once the server has taken it, so a pick made while it is on
   its way does not stand in for it. A message merged into a running turn rides
   on the model that turn started with and records nothing (`sendMidTurn`). */
function runsOn(sessionId: string | null | undefined): Recent | null {
  if (sessionId && refusedModel.delete(sessionId)) return null
  return chipModel()
}

/* The stop button: cancel the turn the reader started. */
export function stop(): void {
  /* The machine's guard, not a statement about the turn: a send-bound turn and
     a runtime-opened one (a delegated result re-entering) can both be stopped,
     so what stops a second press here is the cancelling phase the first press
     moved the machine into. The runtime-opened one is named by its id: the
     server cancels it only while it is still the turn running, and goes past a
     message the reader slipped into it -- that message runs next as a turn of
     its own, as it does when a sent turn is stopped. */
  if (!turn.cancellable()) return
  const owner = sessionCurrent()
  const opened = viewRuntime().openedTurn
  /* The turn this stop is about: the one running here. Its id came from the
     frame that opened it -- `message.start` for a turn a send opened,
     `turn.started` for one the runtime opened -- and that is the id the
     cancel names when it names one. It is read HERE, before the fold at the
     press clears the runtime, because a refusal has to drop that turn's late
     completion. */
  const stopped = viewRuntime().turnId
  turn.dispatch({ type: 'cancel' })
  gateway().call('turn.cancel', { session_key: owner as string, ...(opened ? { turn_id: opened } : {}) })
    .then((r) => {
      const rt = get(owner)
      /* Refused: the turn it named had already ended. A turn that opened since
         took the phase off `cancelling` with its first frame -- `openedTurn`
         cannot say so, the fold at the press cleared it and a turn a send
         opened never sets it -- and that turn is the one running now: going
         idle would take its stop button and release the queue into it. */
      if (r.cancelled === false && rt && (isActiveRuntime(rt) ? turn.phase() : rt.phase.phase) !== 'cancelling') return
      /* Refused, and the lane still has a turn to run whose first frame is not
         here yet: the reply does not wait out the server's coalescing window,
         and that frame does. Going idle would release the queue under that
         turn, so the conversation stays busy, with no stop to offer until the
         frame arrives and says which turn it is.

         The hold remembers the turn that was stopped: the server read the
         cancel after that turn had already ended, so its completion is still
         on the way -- and behind this reply, because the reply is written
         while the frames wait out the subscription's window. Folding it would
         release the queue into the turn that is starting. */
      if (r.cancelled === false && r.busy === true) {
        if (rt) {
          rt.heldTurn = stopped
          rt.holding = true
          rt.dispatch({ type: 'stream', cancellable: false })
        }
        if (sessionCurrent() === owner) { drawMeter(); goState() }
        return
      }
      rt?.dispatch({ type: 'idle' })
      if (sessionCurrent() === owner) { drawMeter(); goState(); sessionDraw(); drain() }
    }, () => {
      get(owner)?.dispatch({ type: 'idle' })
      if (sessionCurrent() === owner) { drawMeter(); goState(); sessionDraw() }
    })
  softStop(true)
}

/* A stop is not a failure: everything already streamed stays on the stage, and
   the only new line is the note that a person asked for the stop. Shared by
   the button and by the cancelled event another client can cause.

   The turn ends the same way a finished one does -- finishTurn promotes the
   prose that streamed into the answer block. Sealing the open step instead
   left that prose as narration, which the fold then closed over: the reader
   pressed stop and watched the half-written answer disappear behind
   "done", under a note saying the output was kept. */
export function softStop(keepCancelling?: boolean, rt: SessionRuntime = viewRuntime()): void {
  transcript.killStatus()
  transcript.finishTurn(rt.st, rt.steps, duration(undefined, rt), rt.silent)
  if (!keepCancelling) turn.dispatch({ type: 'idle' })
  /* Only promise the output was kept when there is output above to keep. */
  noteRow(t(transcript.turnKept() ? 'gui.halted' : 'gui.halted_bare'), '',
    { quiet: true, host: $('#stage') })
  /* A stopped turn still produced what it produced. */
  transcript.artifacts(wsCurrentTurn())
  reset(rt)
  drawMeter(); goState(); sessionDraw()
}

/* Queued messages were waiting for the engine, and a stop is the engine coming
   free -- so the queue drains into it, same as after a finished turn. */
export function drain(): void {
  if (turn.busy()) return
  const nx = queueShift()
  if (nx !== undefined) sendQueued(nx)
}

/* ---- promotion --------------------------------------------------------- */

/* A conversation to work in, made if there is not one yet.
 *
 * The draft on screen becomes a real session here, and two callers want that
 * while only one of them has a message: `send` above promotes on the reader's
 * first send, and the sub-agent roster's new-instance button promotes because
 * an instance has to live inside a conversation and pressing it is the reader
 * asking for both at once. What is here is what both need -- the row, the
 * pointer, the composer's draft, the staged settings and the subscription.
 * What only a send needs -- the naming request, the row's preview line --
 * stays with the send.
 *
 * Answers the open conversation when there already is one rather than refusing:
 * "give me a conversation" is what both callers actually want, and a seam that
 * has to be asked separately whether it applies is one a caller can get wrong.
 */
let promoting: Promise<string | null> | null = null

export async function openConversation(
  preview?: string,
  atPointer?: (id: string) => void,
): Promise<string | null> {
  /* One promotion, however many callers ask inside it, and it is asked about
     FIRST -- before the flag. `promote` lowers the draft partway through, while
     the staged writes and the subscription are still running, so a caller
     arriving in that window reads the page as already settled. Checking the
     flag first answered it "there is one, carry on" and sent it straight past
     the setup that had not finished: the send then started the first turn under
     settings the reader chose and did not get.

     Shared rather than refused, because both callers want the same answer and
     both are owed it -- ahead of the flag, a second press of the new-task
     screen's button also stops minting a SECOND conversation for one visit.
     The joiner's hook runs on the way out instead of from inside, which is the
     same guarantee later: what it is for is a pointer that has already moved. */
  if (promoting) {
    const joined = await promoting
    if (atPointer) atPointer(joined as string)
    return joined
  }
  if (!registryIsDraft()) return sessionCurrent()
  promoting = promote(preview, atPointer)
  try {
    return await promoting
  } finally {
    promoting = null
  }
}

export async function promote(preview?: string, atPointer?: (id: string) => void): Promise<string> {
  /* Taken before the first await, so a caller reporting on THIS conversation
     reads the view as it stood when the promotion began rather than whatever
     the reader has opened since. */
  const gen = generation()
  const draftRt = viewRuntime()
  /* The folder the draft picked goes on the create, because the create is the
     only moment the engine takes one (raven/rpc/methods/session.py); the row
     carries it too, so the rail groups the conversation and the chip reports it
     before the list is read back. Spent once the session exists, and left
     staged when the create fails, since the draft is still on screen. */
  const workdir = stagedWorkdir()
  /* And what it may search, for the same reason and at the same moment: the
     draft held the pick because there was no session to write it to. */
  const bases = stagedBases()
  const r = await gateway().call('session.create', {
    ...(workdir ? { workdir } : {}),
    ...(bases.length ? { knowledge_bases: bases } : {}),
  })
  setWsRoot(draftRt, r.info && r.info.cwd)
  const s: SessRow = {
    id: r.session_id, title: t('gui.new_task'), last: preview || t('gui.sess.not_started'),
    when: t('gui.sess.just_now'), at: Math.floor(Date.now() / 1000), run: null, live: true, persisted: false,
    workdir: workdir || null,
  }
  sessionRows().unshift(s); sessionSet(s.id)
  clearStagedWorkdir()
  /* Not cleared: the pick belongs to the conversation that was just minted,
     and the panel goes on showing what it is pointed at. What is dropped is
     the staging, which `mentions.adopt` below re-states against the session. */
  adoptBases(bases)
  /* The draft IS the conversation now: everything it was holding -- the staged
     model, tier and permission mode, the lane it drew into -- belongs to the
     session that was just minted. */
  mint(draftRt, s.id)
  adoptSelection(s.id, gen)
  /* The pointer has moved, and a caller with something to file under the new
     conversation files it HERE rather than after the round trips below: the
     send records the turn's owner at exactly this point, and a reader switching
     conversations inside the staged-settings calls would otherwise leave the
     in-flight turn parked under the wrong one. */
  if (atPointer) atPointer(s.id)
  // The composer was owned by 'new' until this point; keep later keystrokes
  // filed under the session that just came into being.
  /* One announcement, two owners: the composer's draft text and the desk's
     palette are both filed under the draft and have to follow it to the
     session (see features/desk/store.ts's claimDraft). */
  claimComposerDraft(sessionCurrent())
  claimDeskDraft(sessionCurrent())
  await applyStagedModel(draftRt, s.id, gen)
  await applyStagedTier(draftRt, s.id, gen)
  await applyStagedEffort(draftRt, s.id, gen)
  await applyStagedPerm(draftRt, s.id, gen)
  sessionDraw()
  await subscribe(s.id)
  return s.id
}

/** Whether the page is on a draft rather than in a conversation. */
export const isDraft = (): boolean => registryIsDraft()

/* ---- the three staged picks -------------------------------------------- */

export function setWsRoot(rt: SessionRuntime, root: unknown): void {
  rt.wsRoot = (root as string) || null
  wsSetRootImpl(root)
}

/* Apply a staged draft pick to the session the first message just minted.
   Awaited before that turn is sent, so the turn runs on the chosen model rather
   than racing the write.

   ``gen`` is the view as it stood when the send began, not when this runs: a
   refusal reconciles the chip to what THAT session actually runs, and the
   reader may have opened another conversation while the write was in flight. */
export async function applyStagedModel(rt: SessionRuntime, sessionId: string, gen: number): Promise<void> {
  if (!rt.staged.model) return
  const pm = rt.staged.model; rt.staged.model = null
  try {
    const r = await gateway().call('config.set', { key: 'model', value: pm.model, provider: pm.provider, session_id: sessionId })
    /* A refusal RESOLVES. Watching only for a raise is how a first run went
       quiet here: with no loop to bind to, the server answers applied:false,
       and the chip kept a model the session does not have. */
    if (r && r.applied === false) {
      refusedModel.add(sessionId)
      toast(t('gui.op.switch_failed', { detail: t('gui.model.refused') }))
      reconcileChip(sessionId, gen)
    }
  } catch (e) {
    refusedModel.add(sessionId)
    // Said out loud, not just reversed: the pick was announced as staged, so a
    // silent chip flip back would be an unexplained contradiction.
    toast(t('gui.op.switch_failed', { detail: detailOf(e) }))
    reconcileChip(sessionId, gen)
  }
}

/* The tier picked while this was still a draft, written now that there is a
   session_key to write it under. Awaited before the turn is sent, for the same
   reason the model is: the turn dispatches sub-agents, and a tier that lands
   after it starts is a tier that turn did not run at.

   A failure is said rather than reversed silently, and then re-read: the chip is
   showing the staged tier as though it were in force, so leaving it there after
   a refusal is the one outcome worse than the refusal.

   `gen` is the ticket the promotion began under, as `applyStagedModel` takes
   it: the re-read runs after the awaited write, and a ticket taken then is
   whichever view the reader has opened since -- so a reader who left for
   another conversation while the write was in flight got this session's rung
   painted over that conversation's own read. Under the promotion's ticket the
   source drops that answer instead. */
export async function applyStagedTier(rt: SessionRuntime, sessionId: string, gen: number): Promise<void> {
  const mode = rt.staged.tier
  rt.staged.tier = null
  if (!mode) return
  try {
    await gateway().call('session.set_mode', { session_key: sessionId, mode })
  } catch (e) {
    toast(`${t('gui.tier.title')}: ${detailOf(e)}`)
  }
  void loadTier(sessionId, gen)
}

/* The reasoning effort picked while this was still a draft, written now that
   there is a session_key to write it under. Awaited before the turn is sent,
   for the reason the tier is: the turn's first call reads it, and a pick that
   lands after the call went out is one that turn did not run at. Said rather
   than reversed silently on a failure, and then re-read, as the tier is.

   The re-read is about the session the promotion minted and carries the
   ticket the promotion began under, as `applyStagedModel`'s does: a ticket
   taken after the awaited write is whichever view the reader has opened
   since, and under that one the source would paint this session's rung over
   that view's own read. The source drops the late answer instead.

   The pick is read off the draft's own runtime, not the view on screen now:
   the model and tier writes above can await long enough for the reader to
   open another conversation, and its staging is not this draft's. */
export async function applyStagedEffort(rt: SessionRuntime, sessionId: string, gen: number): Promise<void> {
  const effort = rt.staged.effort
  rt.staged.effort = null
  if (!effort) return
  try {
    await gateway().call('session.set_effort', { session_key: sessionId, effort })
  } catch (e) {
    toast(`${t('gui.effort.title')}: ${detailOf(e)}`)
  }
  void loadEffort(sessionId, gen)
}

/* The permission mode picked while this was still a draft, written now that
   there is a session_id to write it under. Awaited before the turn is sent so
   its first tool call already reads the chosen mode.

   `gen` is the ticket the promotion began under, as the tier and effort writes
   take it: the re-read runs after the awaited write, and a ticket taken then is
   whichever view the reader has opened since -- so a reader who left for
   another conversation while the write was in flight got this session's mode
   painted over that conversation's own read. Under the promotion's ticket the
   read drops that answer instead. */
export async function applyStagedPerm(rt: SessionRuntime, sessionId: string, gen: number): Promise<void> {
  const mode = rt.staged.perm
  rt.staged.perm = null
  if (!mode) return
  try {
    await gateway().call('config.set', { key: 'permissions.mode', value: mode, scope: 'session', session_id: sessionId })
  } catch (e) {
    toast(`${t('gui.perm.title')}: ${detailOf(e)}`)
  }
  void loadPermMode(sessionId, gen)
}

const detailOf = (e: unknown): string => {
  const o = e as { data?: { detail?: string }; message?: string } | null
  return (o && ((o.data && o.data.detail) || o.message)) || String(e)
}

/* ---- what a reader can do to a conversation ---------------------------- */

/** Fork it, and open the fork. */
export const branch = (_text = ''): void => ds('transcript').branch?.(_text)

/** Empty its transcript, from the slash palette. */
export const clear = (): void => ds('composer').slash.find((x) => x.id === 'gui.clear')?.fn()

/* Manual compaction. The runtime already compacts when a prompt outgrows the
   window; this forces the same pass early, which is what you want once the
   earlier half of a session has stopped being useful. */
export async function compressNow(): Promise<void> {
  const key = sessionCurrent()
  if (!key || registryIsDraft()) return
  const line = noteRow(t('gui.compress.running'), '', { quiet: true, host: $('#stage') })
  try {
    const r = await gateway().call('session.compress', { session_id: key })
    noteSay(line, r.removed
      ? t('gui.compress.done', { n: r.removed, before: fmtTok(r.before_tokens), after: fmtTok(r.after_tokens) })
      : t('gui.compress.noop'), '')
  } catch (e) {
    line.remove()
    /* Same rule as the clear handler, and here it is the failure path that
       needed it: `line` is a segment in the lane this started in, so a switch
       has already dropped it and writing to it lands nowhere -- but a bare
       noteRow asks for the CURRENT lane, so a compaction that failed for the
       conversation being left posted its error over the one being read. */
    const detail = detailOf(e)
    if (key !== sessionCurrent()) {
      const s = sess(key)
      toast(t('gui.sess.compress_failed', { title: plainTitle((s && s.title) || key), detail }))
      return
    }
    noteRow(t('gui.compress.fail', { err: '' }).replace(/[:：]\s*$/, ''), detail)
  }
  /* The tail this scrolls is the open conversation's. */
  if (key !== sessionCurrent()) return
  scrollTranscriptDown()
}

/** Compact it now, rather than when the window fills. */
export const compress = (): Promise<void> => compressNow()

/* The slash palette's `/clear`. */
export function clearConversation(): void {
  confirmAsk(t('gui.clear_title'), t('gui.clear_body'), t('gui.clear_yes'), () => {
    /* Which conversation was cleared, read once. The reply used to ask for the
     pointer again, and by then it can name a different one: clearing A and
     clicking B mid-flight wiped B's stage, gave B the new-task layout, and
     stamped B's row "cleared" while B's transcript sat untouched on disk. */
    const key = sessionCurrent() as string
    gateway().call('session.clear', { session_id: key })
      .then(() => {
        /* The row belongs to the conversation that was cleared, wherever the
         reader is now -- it really is empty, and a list that says otherwise
         is wrong until the next reload. */
        const s = sess(key); if (s) s.last = t('gui.sess.cleared')
        sessionDraw()
        /* The stage and the meter are the open conversation's, so they are
         only this reply's to touch while it IS the open one. */
        if (key !== sessionCurrent()) return
        $('#stage')!.innerHTML = ''; pitch()
        drawMeter()
      })
      /* A failure is news for the conversation it happened to. Posted on
         whatever is open, it reads as that conversation refusing to clear;
         dropped, the reader walks away believing a session was wiped when its
         transcript is still on disk, which is the one direction where being
         wrong costs something. So it goes where the other session actions put
         theirs -- a toast naming the conversation, same as delete, archive and
         rename in this file. Not the row's `status = 'err'` channel: nothing
         clears that (a session open only clears 'done'), so it would pin a
         failure marker on a row whose conversation is fine once opened. */
      .catch((e) => {
        const detail = detailOf(e)
        if (key !== sessionCurrent()) {
          const s = sess(key)
          toast(t('gui.sess.clear_failed', { title: plainTitle((s && s.title) || key), detail }))
          return
        }
        noteRow(t('gui.clear_title'), detail)
      })
  })
}

/** Delete it, transcript and all. */
export const remove = (s: SessRow): void => ds('rail').remove?.(s)

/** Hide it from the rail, with an undo. */
export const archive = (s: SessRow): void => ds('rail').archive?.(s)

/** Pin it to the top of the rail. */
export const pin = (id: string, pinned: boolean): void => ds('rail').pin?.(id, pinned)

/** Persist a title the reader typed. */
export const rename = (id: string, title: string, previous: string): void =>
  ds('rail').renamed?.(id, title, previous)

/** Delete every conversation, from the settings page. */
export const deleteAll = (): void => ds('rail').deleteAll?.()

/* ---- installs ---------------------------------------------------------- */

/* The two actions, installed on the source the composer already asks. `stop`
   is the go button's other half and the Escape key's; `send` is what the island
   hands a folded message to. */
export function installComposerActions(): void {
  if (!sources.composer) return
  sources.composer.send = send
  /* The one way anything outside the dock can get a conversation to work in.
   The composer has always made one on its first send; this is the same
   promotion offered by name, for a caller that needs the conversation and has
   no message to start it with. */
  sources.composer.startConversation = () => openConversation().then((id) => id as string)
  sources.composer.stop = stop
}

/* The slash palette's two session verbs, replaced on the rows the composer
   island declares. */
export function installSlashActions(): void {
  ds('composer').slash.forEach((x) => {
    if (x.id === 'gui.clear') x.fn = clearConversation
    if (x.id === 'gui.compress') x.fn = compressNow
  })
}

/* Test seam only: the promotion in flight is the module's, and a case that left
   one pending would hand it to the next. */
export function _resetForTests(): void {
  promoting = null
}
