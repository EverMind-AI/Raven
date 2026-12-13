/* What a turn event means to the conversation it belongs to.
 *
 * One stage per contract event, declared in the order the page has always
 * handled them, and one exhaustive `switch` that picks the stage -- so a member
 * added to `TurnEvent` is a compile error here rather than a frame the page
 * drops in silence. The four the contract declares and the page does not draw
 * (`permission.review`, `tool.progress`, `dag.node_stalled`, `media`) get a
 * stage that says so; the two the page used to handle and nothing ever sent
 * (`cron.started`, `cron.finished`) are gone.
 *
 * Every stage takes the runtime the frame is about, which is what replaced the
 * page-level `live` object AND the page-level name for whose turn was running:
 * a frame's conversation is the one that holds the open step, the say buffer
 * and the calls in flight it is going to touch, and the one the page is showing
 * is the only conversation a frame is ever applied to -- `stream` in
 * ./pipeline.ts holds the others' frames rather than applying them.
 */

import { drawMeter, goPaint as goState, turn } from '../../features/composer/mount'
import * as dagRun from '../../features/dag/mount'
import { fromStarted } from '../../features/dag/nodes'
import { touchSession } from '../../features/rail/source'
import { draw as sessionDraw } from '../../features/rail/store'
import { directEvent } from '../../features/subagents/store'
import * as transcript from '../../features/transcript/mount'
import { cleanPreview, okOf } from '../../features/transcript/source'
import { wsOnTool, wsOnToolDone } from '../../features/workspace/record'
import { advanceTurn, currentTurn as wsCurrentTurn } from '../../features/workspace/store'
import { t } from '../../i18n/t'
import { current as sessionCurrent } from '../../lib/session'
import { hasToolOk } from '../../rpc/capabilities'
import { session as sheetSession } from '../sheetRack'
import { ds, sources } from '../sources'
import { show as toast } from '../toast'
import { ask, noteRow, tagTurn, unask } from './conversation'
import { applyUsage } from './ctxReport'
import { namingEnded, settleNaming } from './naming'
import { rereadChips, viewRuntime } from './registry'
import {
  drain, dropStaleSteps, duration, ensureStep, finishTurn, flushSay, reset, resend,
  softStop,
} from './runtime'

import type { DirectTarget, TurnEvent } from '../../rpc/generated'
import type { SessionRuntime } from './runtime'

type EventType = TurnEvent['type']
type Of<T extends EventType> = Extract<TurnEvent, { type: T }>

export interface Stage {
  readonly handles: readonly EventType[]
  run(rt: SessionRuntime, ev: TurnEvent): void
}

/* One stage, with its payload typed by the member it handles. */
function arm<T extends EventType>(
  handles: T | readonly T[],
  run: (rt: SessionRuntime, p: Of<T>['payload']) => void,
): Stage {
  return {
    handles: (Array.isArray(handles) ? handles : [handles]) as readonly EventType[],
    run: (rt, ev) => (run as (r: SessionRuntime, p: unknown) => void)(rt, (ev as { payload?: unknown }).payload),
  }
}

/* A stage that exists to say the page draws nothing for these, which is a
   different statement from a frame no arm names. */
const unhandled = (handles: readonly EventType[]): Stage => ({ handles, run: () => {} })

/* A raven_config call that wrote something. A read cannot move a chip, and a
   refused one (the reader said no) wrote nothing. */
const changesSettings = (name: string | undefined, args: unknown): boolean => {
  if (name !== 'raven_config' || !args || typeof args !== 'object') return false
  const action = (args as Record<string, unknown>).action
  return action === 'set' || action === 'unset'
}

/* The stages, in the order the page has always taken them. A frame carries one
   type, so the order is the table rather than a pipeline the frame runs down --
   it is here because reading them in this order is how the turn reads. */
export const STAGES: readonly Stage[] = [
  arm('message.start', (rt, p) => {
    dropStaleSteps(rt)
    /* Read BEFORE the phase is set: the window that sent this turn has already
       drawn the question; a window that is only watching has not.

       A message already drawn from `message.injected` is re-filed rather than
       drawn twice: the host turn ended before draining it, so it is running as
       a turn of its own, and the bubble that was drawn inside the ended turn
       belongs at the head of this one -- below that turn's answer, which is
       where a reload puts it. Taking it back and letting the ordinary path
       draw it is what moves it.

       A hold made the machine busy without a turn running in it: the question
       that arrives here belongs to the turn the hold was waiting for, so it
       IS drawn, and the hold is over -- that turn is running now. */
    const held = rt.holding
    rt.holding = false
    if ((!turn.busy() || held) && p.content) {
      const drawn = rt.injected.get(p.turn_id)
      if (drawn !== undefined) { unask(drawn); rt.injected.delete(p.turn_id) }
      rt.asked = ask(p.content)
    }
    /* The question this turn opens on -- drawn just above, or by this window's
       own send -- is filed under the turn's id. A task board step names its
       turn by that id and by a time on the server's clock, which a bubble drawn
       here does not carry: across time zones the time alone misses it. */
    if (rt.asked !== null && p.turn_id) tagTurn(rt.asked, p.turn_id)
    rt.asked = null
    if (p.content) touchSession(sessionCurrent(), p.content)
    rt.openedTurn = null
    rt.turnId = p.turn_id
    rt.silent = false
    rt.dispatch({ type: 'stream', cancellable: true }); goState(); drawMeter()
    advanceTurn()
  }),

  /* A message merged into the turn already running. It joins the turn rather
     than opening one, so none of the turn bookkeeping runs: no workspace turn,
     no phase change, no clock re-anchored. The open step is let go of rather
     than sealed -- the transcript appends at the tail, so the narration that
     follows opens a step BELOW the bubble instead of writing into the step
     that was open above it. */
  arm('message.injected', (rt, p) => {
    /* Marked as mid-turn: every scan that walks back to find where a turn
       began -- the fold, the merge of silent steps, the stop note's "output
       above" -- would otherwise read this bubble as the start of one and file
       the work that follows it above it. */
    rt.injected.set(p.turn_id, ask(p.content, undefined, { midTurn: true }))
    rt.st = null
    touchSession(sessionCurrent(), p.content)
  }),

  arm('turn.started', (rt, p) => {
    dropStaleSteps(rt)
    /* A turn the RUNTIME opened (a delegated result re-entering) has begun.
       The spine suppresses message.start for these, so this event is the whole
       opening: the workspace turn advances, the client enters the busy state
       (a queued send must wait for this turn's message.complete), and the
       delivery row is drawn HERE -- this is the moment the result is actually
       visible, not the moment it was submitted while its parent still owned
       the lane. `delegated` carries the identity AND the injected text, the
       same identity a stored entry carries on replay, so the two views draw
       the same row at the same place. */
    /* Read before the phase is set below. A machine already running a turn when
       that turn's opening arrives belongs to a page that subscribed mid-turn --
       a reload, a reconnect -- and the subscription is replaying the turn from
       this frame: the conversation read off disk has drawn the row and measured
       the turn's age already. Not `busy()`: a window that has just sent is busy
       too, and has drawn nothing of this turn. A hold runs the machine waiting
       for exactly this frame. */
    const replayed = turn.phase() === 'streaming' && !rt.holding
    advanceTurn()
    if (p.delegated && !replayed) {
      const d = p.delegated
      const isDag = d.kind === 'dag'
      transcript.delivered({
        label: d.label || '',
        isDag,
        status: d.status,
        body: d.content || '',
        output: d.output,
        outputTruncated: d.output_truncated,
        turnId: p.turn_id,
        runId: d.run_id,
        nodeId: d.node_id,
        agent: d.agent,
        open: () => {
          if (isDag) { ds('transcript').openDagRun!(d.run_id || d.label || ''); return }
          ds('transcript').openSpawn!(d.node_id || '')
        },
      })
    }
    /* Re-anchor the fallback clock. Nobody typed this turn, so no send ran to
       move it, and it was last set when the PARENT turn ended -- with the
       sub-agent's whole run sitting in between. The server's `duration_ms`
       covers the number that gets drawn; this covers the paths that fall back
       to timing it here, a stop being the one that always does. */
    if (!replayed) {
      rt.startedAt = Date.now()
      rt.answerAt = 0
    }
    /* Cancellable by its id: nothing bound a handle to this turn, so the stop
       button names it and turn.cancel reaches it as the lane's running turn. */
    rt.openedTurn = p.turn_id
    rt.turnId = p.turn_id
    /* The hold was waiting for exactly this frame: the turn the lane was
       holding the queue for has opened. */
    rt.holding = false
    rt.silent = false
    rt.dispatch({ type: 'stream', cancellable: true }); goState(); drawMeter()
  }),

  arm('episode.start', (rt) => {
    if (rt.st) { rt.st.seal() }
    flushSay(rt)
    /* A mid-turn bubble is drawn when the person sends it, while this round is
       still streaming; the model reads it only at this next call. Move it below
       the round here, ahead of the step this boundary opens, which is where the
       stored record and the request put it. */
    if (rt.injected.size) {
      transcript.settleMidTurn([...rt.injected.values()])
      rt.injected.clear()
    }
    rt.st = transcript.step(); rt.steps.push(rt.st); rt.sawEpisode = true
  }),

  /* The server named the session. Replaces whatever the row shows without
     comparing: the event is emitted only when the title actually changed. */
  arm('session.titled', (_rt, p) => { settleNaming(p.session_id, p.title) }),

  /* No title is coming after all: the model answered without calling the
     naming tool, the call outran its budget, this code raised, or a person
     named the session while it ran. `namingEnded` decides what that means for
     the row -- the last of those is not settled onto the opening line. The
     timer is only a backstop for a server that says neither of these. */
  arm('session.naming_ended', (_rt, p) => { void namingEnded(p.session_id, p.reason) }),

  arm('notice', (rt, p) => {
    /* A transient one reports on a turn still running -- the runtime waiting out
       a failed model call -- so it goes on the status line, which the next
       thinking/token/tool frame kills. Sealing
       the step and writing a row would end the turn's prose on a wait it is
       about to come back from. `episode.start` does not kill the status, so the
       line survives the whole silence and dies on the first real output. */
    if (p.transient) { transcript.status(t('gui.notice.' + (p.kind || ''), null, p.kind || '')); return }
    transcript.killStatus()
    /* The model ended the turn on its silence marker, so the turn has no answer:
       what the notice's detail says that reply showed is taken back from the open
       step, and the turn lands without promoting anything it said on the way. The
       row below is all of it. The server holds a marker back while it streams, so
       the detail is at most a think block the model inlined ahead of it, and is
       empty when nothing went out; it is not drawn in the row. An exhausted
       turn's wrap-up shares its step with the last call's narration, which stays.
       Not marked while this page is cancelling the turn: the stop already folded
       it, and the message.complete that would read and clear the mark is
       dropped, so the next turn would land under it. */
    const silent = p.kind === 'silent_turn'
    if (silent && turn.phase() !== 'cancelling') rt.silent = true
    /* Seals the open step first: this ends the turn, so the streamed prose
       above stays where it was said. */
    if (rt.st) {
      rt.st.seal()
      if (silent) rt.st.dropReply(p.detail || '')
      rt.st = null
    }
    flushSay(rt)
    noteRow(t('gui.notice.' + (p.kind || ''), null, p.kind || ''), silent ? '' : p.detail || '', { quiet: true })
  }),

  arm('thinking.delta', (rt, p) => {
    transcript.killStatus()
    ensureStep(rt).thinkAppend(p.text || '')
  }),

  arm('token.delta', (rt, p) => {
    transcript.killStatus()
    const st = ensureStep(rt)
    /* sayDelta folds a finished thought before the prose lands. */
    st.sayDelta(p.text || '')
    rt.say += p.text || ''
    rt.answerAt = Date.now()
  }),

  arm('tool.start', (rt, p) => {
    transcript.killStatus()
    const st = ensureStep(rt)
    /* The call id travels with the row: a `run_subagent_dag` names it on every
       progress event, and it is what binds the graph to this card rather than to
       whichever dag card happened to be the newest. */
    const h = st.tool(p.name || 'tool', p.arguments, p.display, p.tool_call_id)
    rt.open.set(p.tool_call_id, { h, st, t0: Date.now(), name: p.name, args: p.arguments })
    /* The workspace panel gets the WHOLE argument object, not the one-line
       display string: edit_file's old_text/new_text is the diff. */
    if (typeof wsOnTool === 'function') wsOnTool(p.name, p.arguments, false)
  }),

  arm('tool.complete', (rt, p) => {
    if (p.metadata) transcript.delivery(wsCurrentTurn(), p.metadata, p.tool_call_id)
    const o = rt.open.get(p.tool_call_id)
    if (!o) return
    rt.open.delete(p.tool_call_id)
    const preview = cleanPreview(p.result_preview).split('\n').map((l) => l.slice(0, 160)).join('\n')
    // The emit site's verdict is authoritative; the text heuristic survived
    // only as the backstop for an old server that does not send the field.
    const ok = hasToolOk(p.ok) ? p.ok : okOf(o.name || '', preview)
    const took = Date.now() - o.t0
    o.h.done(ok, preview, took, null, p.truncated, p.metadata)
    /* p.diff is the real change on disk -- the only place a whole-file write's
       previous content survives; p.file_change says whether there was a file
       there at all, p.file_removed which files this call made vanish, and
       p.file_written the ones a command left behind that no result names. */
    if (typeof wsOnToolDone === 'function') {
      wsOnToolDone(o.name, o.args, ok, preview, took, p.diff, p.file_change, p.file_removed, p.file_written)
    }
    if (ok && changesSettings(o.name, o.args)) rereadChips()
  }),

  /* Our own cancel already folded and reset the visible turn. The server can
     finish unwinding before turn.cancel replies; only that reply may release
     the queued send. */
  arm('message.complete', (rt, p) => {
    if (turn.phase() === 'cancelling') return
    /* The turn the reader stopped is still owed its end: the server read the
       cancel after that turn had already ended, so it is on the way -- behind
       the refusal, which is written while the frames wait out the
       subscription's window. Folding it here would release the queue into the
       turn that is starting, and the stop already folded this one. A silent
       mark its notice set goes with it: that notice reached a page holding the
       lane, not one cancelling, and a turn that sends no opening frame would
       otherwise land under it. */
    if (rt.heldTurn !== null && p.turn_id === rt.heldTurn) { rt.silent = false; return }
    /* Any other completion ends the hold: the lane has moved on, and the turn
       that ended is not the one the hold was waiting for. */
    rt.holding = false
    finishTurn(p, rt)
  }),

  arm('error', (rt, p) => {
    transcript.killStatus()
    /* The turn the reader stopped, unwinding late: this is that turn's own
       notice, and dropping it keeps the queue held for the turn that is
       starting. Any silent mark that turn set is dropped with it. */
    if (rt.heldTurn !== null && p.turn_id === rt.heldTurn) { rt.silent = false; return }
    /* A turn that ended without an answer, failed or stopped, still measured
       its calls, and the record it filed carries the last reading, so the ring
       moves on with it rather than staying on the turn before -- otherwise a
       reload reads a number the ring never showed. Ahead of the stop's own
       early exits: a stopped turn's reading rides only this event. */
    applyUsage(p.usage, undefined, true)
    /* A cancelled turn is the one "error" a person asked for; the event still
       matters when the cancel came from ANOTHER client on the same session. */
    if (p.reason === 'cancelled_by_client') {
      if (turn.phase() === 'cancelling') return
      /* Any other error ends the hold too: the lane has moved on. */
      rt.holding = false
      if (turn.busy()) softStop(false, rt)
      setTimeout(drain, 400)
      return
    }
    rt.holding = false
    /* The turn ends the way a stop ends it (softStop): the prose that streamed
       before the failure is promoted and its steps sealed, so the note lands
       under a finished turn rather than beside an open one; the runtime is
       reset for the next send, and a send that queued behind the turn goes
       out, since the engine is free. `turn_failed` is the lane's code for a
       turn that died and reads as the words the replayed marker reads; every
       other code keeps its own name. */
    transcript.finishTurn(rt.st, rt.steps, duration(undefined, rt), rt.silent)
    rt.dispatch({ type: 'idle' })
    noteRow(p.message === 'turn_failed' ? transcript.failedTurnLabel() : (p.message || 'error'),
      p.detail || p.reason || '', {
        ...(rt.lastAsk ? { retry: () => resend(rt.lastAsk, rt.lastAskMoveOn) } : {}),
        ...(p.full_detail ? { full: p.full_detail } : {}),
      })
    transcript.artifacts(wsCurrentTurn())
    reset(rt)
    goState(); drawMeter(); sessionDraw()
    drain()
  }),

  arm('cron.delivered', (_rt, p) => { toast(t('gui.cron.new_output', { name: p.name })) }),

  /* One-shot reminders whose time passed while the backend was down. Queued
     at bring-up and flushed to the first subscription, so this arrives once
     per restart rather than per job -- the count is the payload's own. */
  arm('cron.missed', (_rt, p) => { toast(t('gui.cron.missed_x', { count: p.count })) }),

  /* The run's own lifecycle, which is not the spawn tool call's: the tool
     returns when the work is dispatched. This is what tells the card who it
     dispatched (`instance`, `agent`, `label`, all on the first frame) and,
     from `running`, the record id its stream is read by. Through the island
     for the same reason the dag events go through it: what a frame means to a
     card is one definition, next to the model it moves. */
  arm('subagent.status', (_rt, p) => {
    transcript.spawnFeed(p)
    sources.tasks?.onSubagentStatus?.(p)
  }),

  /* The host's task board after a write: the tasks tab's to draw, reached
     through the seam like every other tasks consumer. */
  arm('tasks.board_updated', (_rt, p) => { sources.tasks?.onBoardUpdated?.(p) }),

  /* The host's post-turn Task Board update starting or ending: the desk's
     Tasks tab marks the update for as long as it runs. */
  arm('tasks.board_updating', (_rt, p) => { sources.tasks?.onBoardUpdating?.(p) }),

  /* A result was submitted, not yet visible: the turn it opens is still queued
     behind its parent, so the row does NOT belong here. It arrives with the
     turn's own opening (turn.started, carrying the same identity) -- until then
     this event is nothing, kept for older servers that still send it. */
  unhandled(['subagent.delivered']),

  arm('dag.run_started', (_rt, p) => {
    /* The trail's delegation card paints the same events as the sheet below:
       one feed call per branch, before the sheet's own bookkeeping. */
    transcript.dagFeed('dag.run_started', p)
    /* The graph arrives whole, before any node runs. Filed under the
       conversation it belongs to: a stage only ever runs for the conversation
       on screen, so the current key is the owning key on both paths. */
    /* Through the same adapter the transcript's dag card reads (the bundle's
       features/dag/nodes.ts): the payload was being unpacked field by field here
       as well, so "what a node is" had two definitions that only happened to
       agree. */
    const started = fromStarted(p)
    const key = sheetSession()
    dagRun.start(key, {
      run_id: p.run_id,
      session: key,
      order: started.map((n) => n.id),
      nodes: new Map(started.map((n) => [n.id, n])),
      summary: null, done: false, folded: false,
      task_summary: p.task_summary || null,
    })
    sources.tasks?.onRunStarted?.(p)
  }),

  arm('dag.node_updated', (_rt, p) => {
    transcript.dagFeed('dag.node_updated', p)
    /* Through the island rather than into the run's node map from here: what a
       report means to a node is one definition, next to the model it moves, and
       the copy that lived here had drifted into inventing a clock. */
    dagRun.advance(sheetSession(), p)
    sources.tasks?.onNodeUpdated?.(p)
  }),

  arm('dag.run_completed', (_rt, p) => {
    transcript.dagFeed('dag.run_completed', p)
    dagRun.settle(sheetSession(), p)
    sources.tasks?.onRunCompleted?.(p)
  }),

  /* The trail card alone: one run is held per conversation by design, so a
     replanned run's state just keeps the old graph until the new run's own
     dag.run_started arrives and replaces it wholesale. The tasks panel's
     own row is not so lucky -- there is no second card to swap, so it marks
     the superseded run cancelled itself. */
  arm('dag.run_replanned', (_rt, p) => {
    transcript.dagFeed('dag.run_replanned', p)
    sources.tasks?.onRunReplanned?.(p)
  }),

  /* Declared by the contract and drawn by nothing. Named rather than left to
     fall off the end, so that "the page does not render this" is a decision
     with a place to be revisited. */
  unhandled(['permission.review', 'tool.progress', 'dag.node_stalled', 'media']),
]

const BY_TYPE = new Map<EventType, Stage>()
for (const stage of STAGES) for (const type of stage.handles) BY_TYPE.set(type, stage)

/* The compiler's half of the coverage gate: a member added to `TurnEvent` has
   no case here and falls to `assertNever`, which does not accept it. */
function assertNever(ev: never): undefined {
  void ev
  return undefined
}

function stageOf(ev: TurnEvent): Stage | undefined {
  switch (ev.type) {
    case 'message.start':
    case 'message.injected':
    case 'turn.started':
    case 'episode.start':
    case 'session.titled':
    case 'session.naming_ended':
    case 'notice':
    case 'permission.review':
    case 'thinking.delta':
    case 'token.delta':
    case 'tool.start':
    case 'tool.progress':
    case 'tool.complete':
    case 'message.complete':
    case 'error':
    case 'cron.delivered':
    case 'cron.missed':
    case 'subagent.status':
    case 'subagent.delivered':
    case 'dag.run_started':
    case 'dag.node_updated':
    case 'dag.run_completed':
    case 'dag.run_replanned':
    case 'dag.node_stalled':
    case 'media':
    case 'tasks.board_updated':
    case 'tasks.board_updating':
      return BY_TYPE.get(ev.type)
    default:
      return assertNever(ev)
  }
}

const targetOf = (ev: TurnEvent): DirectTarget | undefined =>
  (ev.payload as { target?: DirectTarget } | undefined)?.target

/** One turn event, for the conversation this page is showing. */
export function dispatch(ev: unknown): void {
  const frame = (ev || {}) as TurnEvent
  /* A turn addressed to a sub-agent instance, not to this conversation. The
     client holds ONE subscription per session, and the lane stamps every event
     of a direct chat with its `target` precisely so the two can be told apart
     here (see `_subscription` in raven/rpc/spine.py); an untagged frame is the
     main agent's.

     Dropping them was already the effect -- a delta arriving with no turn of
     ours open finds no slot to land in -- but only by accident. Send a direct
     turn while the main agent is answering and that slot exists, and one
     instance's words get typed into the conversation as if raven had said them.
     These belong on the instance's own page, which reads them back through
     `subagents.instance.history`. */
  const target = targetOf(frame)
  if (target) { directEvent(target, frame.type, frame.payload as { content?: string }); return }
  const stage = stageOf(frame)
  if (!stage) return
  stage.run(viewRuntime(), frame)
}
