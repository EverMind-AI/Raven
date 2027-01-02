/* What the transcript reads that is not a turn event: how a tool result is
 * previewed and judged, the stored conversation a session open replays, and the
 * five verbs a delegated row offers.
 *
 * The previewing pair is wire knowledge -- the guards a tool result arrives
 * wrapped in, and what an old server's silence about success means -- and the
 * delegation verbs are chrome: which window a graph node or a spawn record
 * opens in. Neither is about the turn that is running, which is why neither is
 * in src/state/session/.
 */

import { t } from '../../i18n/t'
import { excerpt } from '../../lib/quote'
import { current as sessionCurrent, setCurrent as sessionSet } from '../../lib/session'
import { has } from '../../rpc/capabilities'
import { gateway } from '../../rpc/gateway'
import { unpitch } from '../../state/session/conversation'
import * as jump from '../../state/session/jump'
import { open as sessionOpen, rows as sessionRows } from '../../state/session/rows'
import { ds } from '../../state/sources'
import { show as toast } from '../../state/toast'
import { openDeskTab, openDeskTask } from '../desk/store'
import { draw as sessionDraw } from '../rail/store'
import { opens } from './laneWindow'
import { agentStage, history as drawHistory, reveal, shownLane } from './mount'
import { toggleFold, windowToTail } from './store'
import { setStuck } from './tail'
import { bringUp } from './TurnNav'

import type { Quote } from '../../lib/quote'
import type { SessRow } from '../rail/types'
import type {
  AnswerData, AskData, DeliveredData, FoldData, HistoryMessage, Seg, StageCtx, StageOpts,
} from './types'

/* Every delegation verb here is addressed to the conversation on screen, and
   the card that offers it only exists inside one. */
const openKey = (): string => sessionCurrent() as string

/* Tool results arrive wrapped in prompt-injection guards
   ([BEGIN UNTRUSTED ...] / [END UNTRUSTED ...]). Those markers protect the
   model, not the reader -- strip them from every preview. */
export function cleanPreview(text: unknown): string {
  return String(text || '')
    .split('\n')
    .filter((l) => !/^\s*\[(BEGIN|END) UNTRUSTED /.test(l))
    .join('\n')
    .trim()
}

/* A completed call's success is guessed from its result text until the wire
   carries a real flag (pending backend change): the registry stamps failed
   calls with its retry hint, error-shaped first lines count, and
   understand_media reports per-file failures inline. */
export function okOf(name: string, preview: string): boolean {
  if (preview.includes('[Analyze the error above')) return false
  if (/^\s*(error|traceback|failed)\b/i.test(preview)) return false
  if (name === 'understand_media' && preview.includes('[could not understand:')) return false
  return true
}

/* One delegated run's record, painted by this island's renderer into a box a
   sibling owns (features/tasks' context tab) -- reached through the seam, so
   the sibling neither imports this island nor keeps a renderer of its own.
   The subagents domain exposes its own `stagePaint` for the instance pane;
   this one is the task pane's and carries the extra options a record needs. */
export const stagePaint = (box: HTMLElement, ctx: StageCtx | null,
  opts?: StageOpts | null): void => agentStage(box, ctx, opts)

export function renderHistory(messages: HistoryMessage[]): void {
  /* Opening a stored conversation IS content: the new-task flag comes down
     before the island paints. Already down if the switch went through
     resetView; still needed for the reconnect replay, which repaints a
     conversation without leaving it. */
  unpitch()
  drawHistory(messages)
}

/* Scroll the row a search hit named, in the transcript now on the stage.
   `index` is the wire index the hit carried; a resume whose repair inserted a
   synthetic tool row may have shifted it, so the history read also keeps the
   stored message list and resolves the hit by timestamp and role first. False
   when that message drew no row (an assistant answer folded behind its work,
   for one); the caller can replay the transcript rather than scroll to a
   guess. */
export function revealHistoryMessage(index: number, at?: string, role?: string): boolean {
  const lane = shownLane()
  if (!lane) return false
  const resolved = lane.histRows
    ? jump.indexOf(lane.histRows, {
        sessionId: '',
        index,
        ...(at ? { at } : {}),
        ...(role ? { role } : {}),
      })
    : index
  const id = lane.hist?.get(resolved)
  if (id == null) return false
  /* A step is folded into its turn's card as soon as that turn settles, so the
     window anchor is the fold (a top-level segment) and the fold is opened
     first -- otherwise the row this hit names is not in the DOM to scroll to. */
  const fold = lane.segs.find(
    (seg): seg is FoldData => seg.kind === 'fold' && seg.steps.some((step) => step.id === id),
  )
  if (fold && !fold.open) toggleFold(lane, fold)
  const anchor = lane.segs.some((seg) => seg.id === id) ? id : fold ? fold.id : id
  revealRow(anchor, id, fold)
  return true
}

export function revealQuote(quote: Quote): void {
  const lane = shownLane()
  const answer = lane?.segs.filter(seg => seg.kind === 'answer')[quote.answer - 1]
  if (!answer || (!quote.selected && excerpt(answer.text) !== quote.text)) {
    toast(t('gui.answer.missing'))
    return
  }
  revealRow(answer.id, answer.id, undefined, quote.selected ? quote.text : undefined)
}

function revealRow(anchor: number, id: number, fold?: FoldData, selection?: string): void {
  const mounted = reveal(anchor)
  requestAnimationFrame(() => {
    const exact = document.querySelector<HTMLElement>(
      `#stage [data-ask="${id}"], #stage [data-answer="${id}"], #stage [data-step="${id}"]`,
    )
    const row = exact
      ?? (fold ? document.querySelector<HTMLElement>(`#stage [data-fold="${fold.id}"]`) : null)
    if (!row) return
    if (selection) {
      const rendered = row.querySelector<HTMLElement>('.prose')?.innerText ?? ''
      if (!rendered.replace(/\s+/g, ' ').includes(selection.replace(/\s+/g, ' '))) {
        toast(t('gui.answer.missing'))
        return
      }
    }
    bringUp(row, mounted)
    row.classList.add('transcript-hit-flash')
    window.setTimeout(() => row.classList.remove('transcript-hit-flash'), 1600)
  })
}

/* The newest end of the conversation, for a hit the history read did not draw.
   A search hit addresses one resume payload; a message that arrived after that
   resume (a live turn) has no recorded row, and its position is the tail. */
export function revealTail(): void {
  const lane = shownLane()
  if (!lane) return
  setStuck(true)
  windowToTail(lane)
  requestAnimationFrame(() => {
    const scroll = document.getElementById('scroll')
    if (scroll) scroll.scrollTo({ top: scroll.scrollHeight, behavior: 'smooth' })
  })
}

/* Opening the run's task pane on the desk. The tasks store rarely misses: a
   live run is inserted the moment `dag.run_started` announces it, and a
   session change re-reads `tasks.list` whole, so `openRun` below answers most
   of the time. The one-shot `one()` read covers a page that never opened the
   tasks tab at all; the tab itself is where a run this conversation does not
   own lands -- a branched conversation replays its parent's delivered row,
   and the run that row names belongs to a session whose `tasks.list` this
   one never reads. */
export function openDagRun(runId: string): void {
  const id = String(runId || '')
  if (id && ds('tasks').openRun?.(id)) return
  if (id) {
    ds('tasks').one('dag', id)
      .then((row) => { if (row) openDeskTask(row); else openDeskTab('tasks') })
      .catch(() => openDeskTab('tasks'))
    return
  }
  openDeskTab('tasks')
}

/* Per-node status for a card whose events are long gone: `dag.get` reads the
   run back off disk, reconciled against the registry, so a graph reopened from
   history shows what actually happened rather than a row of pending dots. */
/* The rows as the server sends them, unreduced. They used to be mapped down to
   four fields here, which is why a card restored from history could never show a
   dependency, a prompt template or an input -- a field this mapper did not name
   was a field the card could not have. The shape the card wants is decided by the
   adapter that reads it (ui-web/src/features/dag/nodes.ts), not by this seam. */
export const dagRun = (runId: string) =>
  gateway().call('dag.get', { run_id: runId, session_key: openKey() })
    .then((r) => (r && r.run) || {})

/* Every delegated call this conversation made. Read once per conversation, to
   find the record a restored card's run wrote (store.ts `resolveSpawn`). */
export function spawnList() {
  /* Guarded like sources.subagents.list is: a server without the subagent surface
   answers -32601, and a card that asked would then re-ask on every reopen for
   an answer that cannot arrive. */
  if (!has('subagent')) return Promise.resolve([])
  return gateway().call('subagent.list', { session_id: openKey() })
    .then((r) => (r && r.items) || [])
}

/* A spawn opens as its task -- the same pane a graph's card opens through
   `openDagRun` above, addressed by the record id the card and the delivered row
   both carry (the call's `node_id`).

   The row may not be in the tasks store yet when the card has just appeared:
   the pending frame files it under the run's task id, and only the running
   frame renames it to the record id. So the store is asked first, then the
   server for that one row, on a short ladder, and the tasks list is where a
   run that never turns up lands.

   Never the agents panel's instance window. Falling back to a label match there
   is what made the same click open two different windows depending on how soon
   after dispatch it came. */
export function openSpawn(nodeId: string): void {
  const id = String(nodeId || '')
  if (!id) { openDeskTab('tasks'); return }
  const attempt = (n: number): void => {
    if (ds('tasks').openByNode?.(id)) return
    ds('tasks').one('spawn', id)
      .then((row) => {
        if (row) { openDeskTask(row); return }
        if (n >= SPAWN_RETRIES) { openDeskTab('tasks'); return }
        setTimeout(() => attempt(n + 1), SPAWN_RETRY_MS)
      })
      .catch(() => openDeskTab('tasks'))
  }
  attempt(0)
}

const SPAWN_RETRIES = 4
const SPAWN_RETRY_MS = 700

/* Forking the open conversation. The island only offers it on the main lane, so
   a delegated run's pane never claims to fork a session it does not have. */
export function branch(): void {
  gateway().call('session.branch', { session_id: openKey() })
    .then((r) => {
      if (!r.session_id) { toast(t('gui.sess.branch_empty')); return }
      const s: SessRow = {
        id: r.session_id, title: r.title || t('gui.sess.branch_title'),
        last: t('gui.sess.branched'), when: t('gui.sess.just_now'),
        at: Math.floor(Date.now() / 1000), run: null, live: true,
      }
      sessionRows().unshift(s); sessionSet(s.id); sessionDraw(); sessionOpen(s)
      toast(t('gui.sess.branched_n', { n: r.message_count || 0 }))
    })
    .catch((e) => toast(t('gui.op.branch_failed', { detail: (e as Error).message || e })))
}

/* How far a task board step's time may sit from a turn's opening and still
   name it, for an opening that carries no turn id. One read back from history
   carries the timestamp the step was keyed by, so it matches exactly; one drawn
   here without its turn's id carries the browser's clock, which is near only
   when the browser and the server share a time zone. */
const TURN_NEAR_MS = 5 * 60 * 1000

type Opening = AskData | DeliveredData

/* The answer a turn ended on: the last one between its opening and the next. */
function replyOf(segs: readonly Seg[], opening: Opening): AnswerData | null {
  let reply: AnswerData | null = null
  for (const seg of segs.slice(segs.indexOf(opening) + 1)) {
    if (opens(seg)) break
    if (seg.kind === 'answer') reply = seg
  }
  return reply
}

const rowOf = (attr: string, id: number): HTMLElement | null =>
  document.querySelector<HTMLElement>(`#stage [data-${attr}="${id}"]`)

/* The opening nearest a step's time. When the step names its turn, an opening
   filed under another turn's id is not it, however near. */
function nearest(segs: readonly Seg[], turnAt: string, turnId: string | null | undefined): Opening | null {
  const target = new Date(turnAt).getTime()
  if (Number.isNaN(target)) return null
  let best = null as Opening | null
  for (const seg of segs) {
    if (!opens(seg) || !seg.at || (turnId && seg.turnId)) continue
    if (!best || Math.abs(seg.at - target) < Math.abs(best.at - target)) best = seg
  }
  return best && Math.abs(best.at - target) <= TURN_NEAR_MS ? best : null
}

/** Scroll the transcript to what Raven said in the turn a task board step names
 *  -- by the turn's id where the opening drawn here carries it, else by the
 *  opening message's timestamp -- to the reply the turn ended on, or where the
 *  turn begins while it has none; whether that turn was on the stage. */
export function revealTurnAt(turnAt: string, turnId?: string | null): boolean {
  const lane = shownLane()
  if (!lane) return false
  const best = (turnId ? lane.segs.find((seg): seg is Opening => opens(seg) && seg.turnId === turnId) : undefined)
    ?? nearest(lane.segs, turnAt, turnId)
  if (!best) return false
  const mounted = reveal(best.id)
  const reply = replyOf(lane.segs, best)
  const row = reply ? rowOf('answer', reply.id) : rowOf(best.kind === 'sdlv' ? 'delivered' : 'ask', best.id)
  if (row) bringUp(row, mounted)
  return true
}
