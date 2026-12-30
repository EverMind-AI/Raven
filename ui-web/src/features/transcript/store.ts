import { t } from '../../i18n/t'
import { actName, argPath, firstErrLine, phraseOf, shortArg, splitMcp, verbIngOf, verbOf } from '../../lib/actVerbs'
import { readMessage, runtimeImageSizes } from '../../lib/attachments'
import { formatDuration } from '../../lib/duration'
import * as hunks from '../../lib/hunks'
import { readingImported } from '../../lib/imported'
import { md, mdBlocks as blocksOf } from '../../lib/prose'
import { quotedMessage } from '../../lib/quote'
import { ds, sources } from '../../state/sources'
import { show as toast } from '../../state/toast'
import { pane } from '../../state/wsPane'
import * as dagNodes from '../dag/nodes'
import * as deliveries from '../workspace/deliveries'
import { mountedTurns, opens, revealWin, TAIL_TURNS, tailFrom, TRIM_SLACK, WIDEN_TURNS, widenFrom, widenTo } from './laneWindow'

import type { SubagentRow } from '../../rpc/generated'
import type { DeliveryRow } from '../workspace/types'
import type {
  AnswerData, ArtsData, AskData, AskUserOutcome, CallData, CallHandle,
  DeliveredData, FoldData, HistoryMessage, Hunk, Lane, NoteData, NoteHandle, QaData, Seg,
  SpawnListRow, StageCtx, StageOpts, StatusData, StepData, StepHandle, SubagentStatusLike, TranscriptSource,
} from './types'

/* Plain external store. The callers that drive the transcript are not React:
 * the replay, the live turn machine and the history reader all push segments,
 * and all three are state/session's. So state lives here where they can reach
 * it, mutated in place; each segment carries its own version and the components
 * subscribe per segment, which is what keeps a token append from re-rendering
 * anything but the streaming leaf.
 */

const source = (): TranscriptSource => ds('transcript')

/* Not held here: the desk's shelf lists the same rows for the whole session, so
   the registry they live in is shared ground (workspace/deliveries.ts).

   The lane IS a parameter of it, though the comment here used to say otherwise.
   `history()` records a delivery off any lane it replays, and `agentPaintLane`
   replays a delegated run through it -- so a sub-agent's deliveries land in the
   same registry as the conversation's, under turn numbers that both count from
   one. The scope is what keeps them apart. */
export function recordDelivery(lane: Lane, turn: number, metadata: unknown, callId?: string | null): void {
  deliveries.record(scopeOf(lane), turn, metadata, String(callId || ''))
}

const scopeOf = (lane: Lane): string =>
  (lane.main ? deliveries.SESSION : `agent:${lane.agentKey || '?'}`)

export const deliveriesOf = (lane: Lane, turn: number): DeliveryRow[] =>
  deliveries.ofTurn(scopeOf(lane), turn)

/* Straight to the renderer rather than out through the shell: prose.ts is a
   pure function in this same bundle, and a bridge verb would round-trip
   the shell bridge and back into it while hiding the
   transcript from anyone auditing md()'s callers. */
export const mdHtml = (src: string): string => md(src)
export const mdBlocks = (src: string): string[] => blocksOf(src)

/* The fence lines a dispatch carries around an upstream node's output, set
   apart so the reader sees where the injected text starts and stops. Only the
   markers: the text between them stays ordinary prose. The search is over text
   nobody here wrote, so a failed start stops at the next bracket rather than
   running on to the end of the line, which is what keeps it linear; a marker
   the runtime writes holds no bracket of its own. */
const UNTRUSTED_MARK = /\[(?:BEGIN|END) UNTRUSTED[^[\]\n<]*\]/g
export const markUntrusted = (html: string): string =>
  html.replace(UNTRUSTED_MARK, (mark) => `<span class="transcript-untrusted">${mark}</span>`)

export const durText = formatDuration

const shortPath = (p: string): string => {
  try {
    return ds('workspace').shortPath(p)
  } catch {
    return String(p || '')
  }
}

/* ── segment vocabulary helpers (ported with the renderer) ─────────────── */

const MIN_RUN_STEPS = 2
export const DTL_MAX_LINES = 80

/* An agent message this long keeps its turn's fold open. Importance is read
   off the message's length rather than off measured rows -- a rendered-lines
   test would need a layout pass per segment, and the caller has only the
   string. 140 characters is about two lines at the transcript's reading width
   (a ~70-glyph measure at 15px), so a message that fills two lines is on the
   open side of the threshold. Tune it here, not at a call site. */
export const FOLD_KEEP_OPEN_CHARS = 140

export { actName, argPath, firstErrLine, phraseOf, shortArg, verbIngOf, verbOf }

/* The demo replay hands the one string it displays where the live RPC hands
   the argument object; normalised here so a row reads the same either way. */
function parseArgs(name: string, args: unknown): Record<string, unknown> {
  if (args && typeof args === 'object') return args as Record<string, unknown>
  const s = String(args == null ? '' : args)
  if (name === 'exec') return { command: s }
  if (name === 'web_fetch') return { url: s }
  if (name === 'web_search') return { query: s }
  if (name === 'spawn') return { label: s }
  return { path: s }
}

/* Unwrap the tool_call meta tool and spot mcp_<server>_<tool> names. */
function actId(name: string, rawArgs: unknown): { name: string; args: Record<string, unknown>; via: boolean; srv: string | null } {
  let a = (rawArgs && typeof rawArgs === 'object') ? rawArgs as Record<string, unknown> : parseArgs(name, rawArgs)
  let via = false
  if (name === 'tool_call' && typeof a.name === 'string') {
    via = true
    name = a.name
    let forwarded = a.arguments
    if (typeof forwarded === 'string') {
      try { forwarded = JSON.parse(forwarded) } catch { forwarded = null }
    }
    a = forwarded && typeof forwarded === 'object' && !Array.isArray(forwarded)
      ? forwarded as Record<string, unknown>
      : {}
  }
  const { srv } = splitMcp(name)
  return { name, args: a, via, srv }
}

/* One-line label for a call, derived from its arguments. */
export function actLabel(name: string, a: Record<string, unknown>, display?: string | null): string {
  if (display) return String(display)
  const s = (k: string): string => String(a[k] || '')
  switch (name) {
    case 'read_file': case 'write_file': case 'edit_file':
      return shortPath(argPath(a))
    case 'list_dir': return a.path ? shortPath(String(a.path)) + '/' : ''
    case 'grep': return s('pattern') + (a.glob ? '  ' + s('glob') : '')
    case 'find': return s('pattern')
    case 'exec': return String(a.intent || a.command || '')
    case 'web_search': case 'tool_search':
      return a.query ? '“' + s('query') + '”' : ''
    case 'web_fetch': return s('url').replace(/^https?:\/\//, '')
    case 'understand_media': {
      const ps = Array.isArray(a.paths) ? (a.paths as unknown[]).map((p) => String(p).split('/').pop()) : []
      return ps.length > 2 ? `${ps[0]} ×${ps.length}` : ps.join(' ')
    }
    case 'spawn': return String(a.task_summary || a.label || String(a.prompt_template || a.task || '').split('\n')[0])
    /* The graph's own line, which the model is required to write. Not left to
       the default branch below: it picks the first string in the arguments,
       which for a dag call is whichever key pydantic happened to serialise
       first, and for `load_playbook` is the playbook's directory name -- the
       one thing about that call that is not what it dispatched. A playbook load
       carries no summary in its arguments at all, so it stays empty here and
       the card fills it in from `dag.get`. */
    case 'run_subagent_dag': return s('task_summary')
    /* The playbook's name, which is all its arguments carry -- the graph it
       assembles does not exist yet, so what running it dispatched arrives later
       from `dag.get` and lands on `runTitle`, not here. Spelled out rather than
       left to the default branch, which picks whichever string comes first. */
    case 'load_playbook': return s('name')
    case 'message': return a.channel ? '→ ' + s('channel') : s('content').split('\n')[0] as string
    case 'cron': return [a.action, a.cron_expr, a.every_seconds ? `${a.every_seconds}s` : '',
      s('message').split('\n')[0]].filter(Boolean).join(' · ')
    case 'use_skill': case 'read_skill': return s('skill_id')
    /* Its `path` names a setting, not a file: the action and the setting read as
       the line, where the default branch picked whichever string came first. */
    case 'raven_config': return [s('action'), s('path')].filter(Boolean).join(' ')
    case 'image_generate': case 'video_generate': return s('prompt').split('\n')[0] as string
    case 'text_to_speech': return s('text').split('\n')[0] as string
    default: {
      const v = Object.values(a || {}).find((x) => typeof x === 'string' && x.trim())
      return v ? String(v) : ''
    }
  }
}

/* When an answer landed: today needs only a clock, older needs the date. */
export function stamp(when: number | string | Date): string {
  const d = when instanceof Date ? when : new Date(when)
  if (!d || isNaN(d.getTime())) return ''
  const p = (n: number): string => String(n).padStart(2, '0')
  const hm = `${p(d.getHours())}:${p(d.getMinutes())}`
  const now = new Date()
  const sameYear = d.getFullYear() === now.getFullYear()
  const today = sameYear && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()
  if (today) return hm
  const md = `${p(d.getMonth() + 1)}-${p(d.getDate())} ${hm}`
  return sameYear ? md : `${d.getFullYear()}-${md}`
}

/* Two result shapes carry the run id and only one is persisted; the restore
   path is the one this exists for.

   Per line (`m`), not from the start of the string: a stored tool result arrives
   wrapped in the untrusted-content fence, whose `[BEGIN UNTRUSTED ...]` header
   is the first line. Anchored at the string start this matched only the
   unfenced form -- so every *restored* card failed to bind its run, and with no
   run id it never asked `dagRun` for the node states. A live card looked right
   because its events had already filled it in; the same card after a refresh
   showed its node names with no status and a 0.0s clock. Still line-anchored
   rather than a bare search, so a run id is only read from a line that opens
   with the announcement. */
export const dagRunIdFrom = (res: unknown): string | null =>
  (/^DAG\s+(?:run\s+)?(\S+?)[:\s]/m.exec(String(res || '')) || [])[1] || null

/* Every word `DagNodeStatus` can carry, and one more the reconciler writes.

   A word missing here is not a node drawn plainly -- it is a node the tally
   counts as none of its four cases, so it leaves the line entirely. `cancelled`
   was missing, and a graph of three stopped after one finished read "1 done":
   the same sentence a graph of one produces.

   `cancelled` gets its own value rather than joining either neighbour. Not
   `skipped`: those are different facts -- a skipped node was never going to run,
   a cancelled one was running and was stopped. And not `bad` either, which is
   what this first tried: the tally renders `bad` through `gui.deleg.dag_bad`,
   which reads "failed" in both locales, so a stopped node came out labelled as
   one that went wrong. The runner keeps the two apart on purpose
   (docs/plans/2026-08-17-acp-cancel-and-node-status.md); the line has to as well. */
export const DOT_OF: Record<string, string> = {
  pending: '', running: 'run', completed: 'ok',
  failed: 'bad', cancelled: 'stop', skipped: 'skip', interrupted: 'bad',
  /* Its own value for the same reason: a node a branch left out is not a skip. A skipped node is one a
     failure cascaded past, so a run that skipped went wrong somewhere; this one the run chose away,
     and the run is none the worse for it. The tally says so in its own word. */
  not_executed: 'notx',
  /* And its own value: a node a replan handed to the successor run went on, so it
     is neither a failure nor a skip -- and it is settled here, because this run
     has nothing left to do with it. The successor's own card carries its clock. */
  carried: 'on',
}

/* A graph node that has stopped, whatever it stopped as. `pending` and
   `running` are the two that have not. */
const NODE_SETTLED = new Set([
  'completed', 'failed', 'skipped', 'cancelled', 'interrupted', 'not_executed', 'carried',
])

/* Whether one node has stopped. Exported because the graph's own clock is not
   the only reader: the transcript card's state word is about the graph rather
   than about the call that dispatched it, and "has every node stopped" is the
   question it asks (features/transcript/TranscriptPage.tsx). An absent status
   is `pending`, which has not. */
export const nodeSettled = (status?: string | null): boolean =>
  NODE_SETTLED.has(String(status || 'pending'))

/* How long the GRAPH has been going, which is not how long the call took.
   `run_subagent_dag` is backgrounded by default, so the call returns as soon as
   the run is submitted: `c.ms` is that submit, a number near zero that never
   moves again while the graph runs for minutes. The nodes carry the real clock.
   `null` when no node has started -- there is nothing to report yet, and zero
   would read as an answer.

   `open` and a null `to` are two different facts and the caller needs both.
   `open` means a node has not stopped, so the clock is still running. A null
   `to` on a CLOSED span means every node stopped without leaving an end stamp,
   which is what a cancel looks like over the wire: the transition the runner
   publishes for `cancelled` and `skipped` carries neither stamp, so a node that
   got `started_at` from its `running` event settles with `ended_at` still null.
   Reading that as open is what makes a cancelled graph count up forever. */
export function dagSpan(nodes: Array<{ status?: string; started_at?: number | null; ended_at?: number | null }>):
  { from: number; to: number | null; open: boolean } | null {
  const started = nodes.map((n) => n.started_at).filter((x): x is number => typeof x === 'number' && x > 0)
  if (!started.length) return null
  const from = Math.min(...started)
  const open = nodes.some((n) => !NODE_SETTLED.has(String(n.status || 'pending')))
  if (open) return { from, to: null, open }
  const ended = nodes.map((n) => n.ended_at).filter((x): x is number => typeof x === 'number' && x > 0)
  return { from, to: ended.length ? Math.max(...ended) : null, open }
}

/* ── lanes ─────────────────────────────────────────────────────────────── */

let segId = 0
const nextId = (): number => (segId += 1)

const lanes = new Set<Lane>()

export function newLane(key: string, main: boolean): Lane {
  const lane: Lane = {
    key, main, epoch: 0, listV: 0, scrollReq: 0, segs: [], winFrom: 0, winTo: 0, listeners: new Set(),
    pend: '', pendStep: null, flush: null,
    agentKey: null, agentDrawn: 0, agentHold: null, agentTurn: 0, agentShut: false, agentStart: 0, liveFold: 0, running: false, empty: '',
  }
  lanes.add(lane)
  return lane
}

/* Releasing a lane whose host the page threw away (mount.tsx decides which
   those are). Everything still holding it goes too: a buffered flush would
   fire into an unmounted root, and a dag card whose run never reported
   completion would pin the lane for the life of the page. */
export function dropLane(lane: Lane): void {
  lanes.delete(lane)
  stopFlush(lane)
  for (const [id, f] of dagLive) if (f.lane === lane) dagLive.delete(id)
  for (const [id, f] of dagByCall) if (f.lane === lane) dagByCall.delete(id)
  if (dagPending && dagPending.lane === lane) dagPending = null
  for (const [id, f] of spawnByCall) if (f.lane === lane) spawnByCall.delete(id)
}

export function subscribe(lane: Lane, l: () => void): () => void {
  lane.listeners.add(l)
  return () => { lane.listeners.delete(l) }
}

function emit(lane: Lane): void {
  for (const l of [...lane.listeners]) l()
}

function bumpList(lane: Lane): void {
  lane.listV += 1
  emit(lane)
}

function bump(lane: Lane, seg: { v: number }): void {
  seg.v += 1
  emit(lane)
}

/* The appends that ask the view to scroll down: toggles never scroll (they pin
   the clicked row instead), so this is its own counter. */
function poke(lane: Lane): void {
  lane.scrollReq += 1
}

/* A language flip changes no data; every visible word comes from t() at
   render time, so bumping every version is the whole repaint. */
export function redraw(): void {
  for (const lane of lanes) {
    const walk = (segs: Seg[]): void => segs.forEach((s) => {
      s.v += 1
      if (s.kind === 'fold') walk(s.steps)
      if (s.kind === 'step') s.calls.forEach((c) => { c.v += 1 })
    })
    walk(lane.segs)
    lane.listV += 1
    emit(lane)
  }
}

/* ── streaming: one paint per frame ────────────────────────────────────
   The answer prose is re-read from the whole buffer, so notifying per delta
   would mean a render per token. Deltas land in the segment's buffer and the
   version bump rides requestAnimationFrame; a hidden window falls back to a
   timer, because frame callbacks never fire there and a turn streaming into
   a backgrounded window still has to land its text. */
function scheduleFlush(lane: Lane, seg: StepData): void {
  if (lane.flush) return
  const run = (): void => {
    lane.flush = null
    poke(lane)
    bump(lane, seg)
  }
  lane.flush = (typeof document !== 'undefined' && document.hidden)
    ? { t: setTimeout(run, 120) as unknown as number, timer: true }
    : { t: requestAnimationFrame(run), timer: false }
}

export function stopFlush(lane: Lane): void {
  if (!lane.flush) return
  if (lane.flush.timer) clearTimeout(lane.flush.t)
  else cancelAnimationFrame(lane.flush.t)
  lane.flush = null
}

/* Re-emit whatever is buffered; the restore path pokes this. */
export function nudge(lane: Lane): void {
  bumpList(lane)
}

/* Which stretch the stage draws (laneWindow.ts). */
export function setWindow(lane: Lane, from: number, to: number): void {
  if (lane.winFrom === from && lane.winTo === to) return
  lane.winFrom = from
  lane.winTo = to
  bumpList(lane)
}

export function widenWindow(lane: Lane): void {
  setWindow(lane, widenFrom(lane.segs, lane.winFrom, WIDEN_TURNS), lane.winTo)
}

export function widenWindowDown(lane: Lane): void {
  setWindow(lane, lane.winFrom, widenTo(lane.segs, lane.winTo, WIDEN_TURNS))
}

/* Only for a reader at the tail: what goes is above anything they are reading.
   A window short of the tail has no tail to be at. */
export function trimWindow(lane: Lane): void {
  if (lane.winTo) return
  if (mountedTurns(lane.segs, { from: lane.winFrom, to: 0 }) > TAIL_TURNS + TRIM_SLACK) {
    setWindow(lane, tailFrom(lane.segs, TAIL_TURNS), 0)
  }
}

export function revealWindow(lane: Lane, id: number): void {
  const win = revealWin(lane.segs, { from: lane.winFrom, to: lane.winTo }, id, TAIL_TURNS)
  setWindow(lane, win.from, win.to)
}

/* A window short of the tail, for a reader going to it: the newest turns are
   mounted in its place, and the view is asked to follow them down again once
   they are drawn, since the height it would scroll to now is the old window's. */
export function windowToTail(lane: Lane): void {
  if (!lane.winTo) return
  poke(lane)
  setWindow(lane, tailFrom(lane.segs, TAIL_TURNS), 0)
}

/* ── segment ops ───────────────────────────────────────────────────────── */

function push(lane: Lane, seg: Seg): void {
  lane.segs.push(seg)
  poke(lane)
  bumpList(lane)
}

function ask(
  lane: Lane, body: string, atts: string[], when?: string | null,
  opts?: { auto?: { origin: string; note: string }; midTurn?: boolean; at?: number; md?: boolean; quote?: AskData['quote']; imageSizes?: AskData['imageSizes'] } | null,
): AskData {
  const o = opts || {}
  const seg: AskData = {
    v: 0, id: nextId(), kind: 'ask', ...(o.auto ? { auto: o.auto } : {}),
    ...(o.midTurn ? { midTurn: true } : {}), ...(o.md ? { md: true } : {}), body, atts,
    ...(o.quote ? { quote: o.quote } : {}),
    ...(o.imageSizes ? { imageSizes: o.imageSizes } : {}),
    when: when != null ? when : stamp(Date.now()),
    at: o.at != null ? o.at : when != null ? 0 : Date.now(), expanded: false,
    clipped: body.length > 640 || body.split('\n').length > 12,
    clipOpen: false,
  }
  push(lane, seg)
  return seg
}

/* Take a segment back off the stage. The one caller is the mid-turn bubble
   whose message the host turn never merged: it runs as a turn of its own, and
   that turn's own opening draws the question where the turn begins. */
export function dropSeg(lane: Lane, id: number): boolean {
  const i = lane.segs.findIndex((s) => s.id === id)
  if (i < 0) return false
  lane.segs.splice(i, 1)
  bumpList(lane)
  return true
}

/* Move the bubbles drawn for mid-turn messages below the round they arrived in.

   The bubble is drawn the moment the person sends it, while that round is still
   running on screen; the model reads it only after the round. The live stage
   calls this at the next model call, once the round's message and tool results
   are rendered, so the reader's order is the record's and the request's. A
   bubble no longer on the lane is ignored -- the same take-back `dropSeg` is
   for. */
export function settleMidTurn(lane: Lane, ids: readonly number[]): void {
  const moving = new Set(ids)
  if (!moving.size) return
  const settled: Seg[] = []
  for (let i = lane.segs.length - 1; i >= 0; i -= 1) {
    const seg = lane.segs[i] as Seg
    if (seg.kind === 'ask' && moving.has(seg.id)) {
      settled.unshift(seg)
      lane.segs.splice(i, 1)
    }
  }
  if (!settled.length) return
  lane.segs.push(...settled)
  bumpList(lane)
}

/* File a turn's id on the question that opened it. Nothing draws the id, so
   nothing re-renders; a bubble since redrawn from history is not found and
   keeps none. */
export function tagTurn(lane: Lane, id: number, turnId: string): void {
  const seg = lane.segs.find((s) => s.id === id)
  if (seg?.kind === 'ask') seg.turnId = turnId
}

/* The header of the reminder a cron turn carries, and the two lines inside it
   a reader may be shown.

   The entry's text as a whole is runtime prose -- the contract's `origin` says
   so and raven/agent/loop/_shared.py says why -- but it is not prose all the
   way down. `raven/core/cron_stack.py` writes five parts, and two of them were
   written FOR the reader: the parenthetical, whose own docstring says it
   describes when the reminder was set "for the user", and the instruction,
   which is the sentence the reader wrote when they made the job (the same
   string the schedules section edits). The three that were not are the header,
   the closing "when you reply, mention ..." and the paragraph after it that
   teaches the model to answer `[SILENT]` -- wording aimed at the model, and a
   reader shown those is a reader shown the prompt. That last paragraph follows
   the closing line, so the instruction's run to that line already leaves it out. */
const CRON_HEAD = /^\[Scheduled Task\]/
const CRON_WHEN = /^Task '.*' \((.+)\) has been triggered\.$/
const CRON_SAID = /^Scheduled instruction: /
const CRON_TAIL = /^When you reply, mention/

/** A cron reminder read down to its reader-facing halves, or null. */
export function cronReminder(text: string): { note: string; said: string } | null {
  const lines = String(text || '').split('\n')
  if (!CRON_HEAD.test(lines[0] ?? '')) return null
  const at = lines.findIndex((line) => CRON_SAID.test(line))
  if (at < 0) return null
  /* The instruction may be several lines: it runs to the closing paragraph, or
     to the end of a reminder written without one. */
  let end = lines.findIndex((line, i) => i > at && CRON_TAIL.test(line))
  if (end < 0) end = lines.length
  const said = [(lines[at] as string).replace(CRON_SAID, ''), ...lines.slice(at + 1, end)]
  let note = ''
  for (const line of lines) {
    const when = CRON_WHEN.exec(line)
    /* Without the backticks the expression is written in: they are markdown
       for the model, and the chip that carries this is plain text. */
    if (when) { note = (when[1] as string).replace(/`/g, ''); break }
  }
  return { note, said: said.join('\n').trim() }
}

/* A turn the runtime opened. It stands where a question would, because that is
   what it is to the turn under it -- and it is drawn on the reader's own side
   for the same reason, outlined rather than filled because nobody typed it.
   What it says is the origin, and for a schedule the instruction that fired,
   which is the reader's own sentence. Every other origin has a shape of its
   own that nothing here reads, so the row is the chip alone. */
export function askAuto(lane: Lane, origin: string, text: string, when?: string | null, at?: number): void {
  /* A delegated record's first message: the brief its parent wrote, every word
     of it meant for whoever reads the record. Never on the wire -- the painter
     names it (`markDispatch`) -- so no stored entry can claim it. */
  if (origin === DISPATCH) {
    ask(lane, text, [], when, { auto: { origin, note: '' }, md: true, ...(at != null ? { at } : {}) })
    return
  }
  const said = origin === 'cron' ? cronReminder(text) : null
  ask(lane, said ? said.said : '', [], when, {
    auto: { origin, note: said ? said.note : '' }, ...(at != null ? { at } : {}),
  })
}

export function note(lane: Lane, label: string, detail: string,
  opts?: { quiet?: boolean; retry?: (() => void) | null; full?: string | null } | null): NoteHandle {
  const seg: NoteData = {
    v: 0, id: nextId(), kind: 'note', label: String(label || ''), detail: String(detail || ''),
    full: String((opts && opts.full) || ''),
    quiet: !!(opts && opts.quiet), retry: (opts && opts.retry) || null,
  }
  push(lane, seg)
  return {
    set(l: string, d: string) { seg.label = String(l || ''); seg.detail = String(d || ''); bump(lane, seg) },
    remove() {
      const i = lane.segs.indexOf(seg)
      if (i >= 0) { lane.segs.splice(i, 1); bumpList(lane) }
    },
    get title() { return seg.detail ? `${seg.label} · ${seg.detail}` : seg.label },
  }
}

export function qa(lane: Lane, question: string, answer: string, opts?: { skipped?: boolean } | null): void {
  push(lane, {
    v: 0, id: nextId(), kind: 'qa',
    q: String(question || '').replace(/\s+/g, ' ').trim(),
    a: String(answer || '').replace(/\s+/g, ' ').trim(),
    skipped: !!(opts && opts.skipped), open: false,
  } satisfies QaData)
}

/* What a delegated result looks like to a reader: the text from INSIDE the
   untrusted fence, and nothing else -- unless the delivery also carries what a
   dag node returned (`delivered`, below), since that report's fence holds a
   brief written for the model.

   One rule, and it is the fence's own contract rather than a guess about the
   prose around it. A spawn's injection wraps the result in framing the model
   was given ("Task: ...", "Summarize this naturally...") and that framing sits
   OUTSIDE the fence, so it drops out; a dag's injection is the fence and
   nothing else, so all of it stays. The live path runs this over the event's
   `content` and the replay path over the stored entry's `text` -- the same
   string in both cases, which is why the two views cannot disagree about what
   was delivered.

   No markers at all means nothing was fenced (wrap_untrusted returns blank
   content unchanged): fall back to every line that is not a marker, which is
   what the tool-preview cleaner does with the same input. */
/* `status` is loosely typed and normalised here rather than by the caller,
   because one caller is the live path's plain-JS turn handler, which has no
   import statements and only ever hands this function a raw wire string. */
const DELIVERED_STATUSES: ReadonlySet<string> = new Set(['error', 'exception', 'notice', 'cancelled'])
const deliveredStatus = (v: unknown): DeliveredData['status'] =>
  typeof v === 'string' && DELIVERED_STATUSES.has(v) ? v as DeliveredData['status'] : 'ok'

/* `output` is a dag node's own words, sent beside its report. A string, even an
   empty one, wins over the fenced brief: empty is a node that said nothing, and
   then there is nothing to fold open. Absent is a server that never sent it. */
export function delivered(lane: Lane, p: {
  label: string; isDag: boolean; status?: string; open: () => void; body?: string; output?: string; outputTruncated?: boolean | null
  at?: number; turnId?: string; runId?: string | null; nodeId?: string | null; agent?: string | null
}): void {
  const said = typeof p.output === 'string'
  push(lane, {
    v: 0, id: nextId(), kind: 'sdlv', at: p.at ?? Date.now(), ...(p.turnId ? { turnId: p.turnId } : {}),
    label: p.label, isDag: p.isDag, runId: String(p.runId || ''), nodeId: String(p.nodeId || ''), agent: String(p.agent || ''),
    status: deliveredStatus(p.status), open: p.open,
    body: said ? (p.output as string).trim() : defence(p.body || ''), said, shown: false,
    outputTruncated: said && p.outputTruncated === true,
  } satisfies DeliveredData)
}

const FENCE_OPEN = /\[BEGIN UNTRUSTED ([^ #\]]+) #([^ \]]+) [^\n]*\n/g
const FENCE_CLOSE = /^\s*\[END UNTRUSTED ([^ #]+) #([^ ]+) /

/* A forged close marker must not end a fence. wrap_untrusted tags both ends
   with a per-call nonce for exactly that reason: a fence ends only at the close
   marker whose source AND nonce match its opening one's, and the next opening
   marker is looked for after that close. Anything else -- a close-shaped line
   with a different tag, a marker the result quotes -- is content, and if the
   genuine close never appears the whole rest is content too. Every fence is
   kept, joined by newlines, not only the first: a result made of content blocks
   is fenced one text block at a time, and session.resume joins the blocks with a
   space, so one restored row can hold several fences in a row. */
export function defence(text: string): string {
  const src = String(text || '')
  const open = new RegExp(FENCE_OPEN.source, 'g')
  const parts: string[] = []
  let m: RegExpExecArray | null
  while ((m = open.exec(src))) {
    const start = m.index + m[0].length
    const close = `\n[END UNTRUSTED ${m[1]} #${m[2]}]`
    const end = src.indexOf(close, start - 1)
    parts.push(src.slice(start, end < 0 ? undefined : Math.max(start, end)))
    if (end < 0) break
    open.lastIndex = end + close.length
  }
  if (!parts.length) {
    return src.split('\n').filter((l) => !FENCE_CLOSE.test(l)).join('\n').trim()
  }
  return parts.join('\n').trim()
}

export function toggleDelivered(lane: Lane, seg: DeliveredData): void {
  seg.shown = !seg.shown
  bump(lane, seg)
}

/* The turn's deliveries, as its closing line. Appended once the turn is over and
   only when it delivered something: a bar reading "0 products" is furniture the
   reader learns to skip, and then skips on the turn that had some. The check
   can be made here because every delivery is recorded off its tool result,
   which always lands before the turn ends.

   Nothing is copied in. The row list is read from the registry when the tiles
   draw, so a reload and a live turn cannot disagree about what a turn
   delivered. */
export function artifacts(lane: Lane, turn: number): void {
  if (!deliveriesOf(lane, turn).length) return
  push(lane, {
    v: 0, id: nextId(), kind: 'arts', turn, deliveriesOpen: false,
  } satisfies ArtsData)
}

export function toggleArts(lane: Lane, seg: ArtsData): void {
  seg.deliveriesOpen = !seg.deliveriesOpen
  bump(lane, seg)
}

export function status(lane: Lane, text: string): void {
  killStatus(lane)
  push(lane, { v: 0, id: nextId(), kind: 'status', text } satisfies StatusData)
}

export function killStatus(lane: Lane): void {
  const i = lane.segs.findIndex((s) => s.kind === 'status')
  if (i >= 0) { lane.segs.splice(i, 1); bumpList(lane) }
}

export function answer(
  lane: Lane, text: string, when?: string | null, at?: number | null, promoted = false,
): AnswerData {
  const seg: AnswerData = {
    v: 0, id: nextId(), kind: 'answer', text,
    when: when != null ? when : stamp(Date.now()), shown: null,
    ...(promoted ? { promoted: true } : {}),
  }
  if (at != null && at >= 0 && at <= lane.segs.length) lane.segs.splice(at, 0, seg)
  else lane.segs.push(seg)
  poke(lane)
  bumpList(lane)
  return seg
}

/* The demo replay's typing effect: progress moves the visible slice. */
export function answerProgress(lane: Lane, seg: AnswerData, shown: number | null): void {
  seg.shown = shown
  poke(lane)
  bump(lane, seg)
}

/* ── steps and calls ───────────────────────────────────────────────────── */

function hunkFor(name: string, a: Record<string, unknown>): Hunk | null {
  if (name === 'edit_file' && typeof a.old_text === 'string' && typeof a.new_text === 'string') {
    return hunks.fromEdit(a.old_text, a.new_text)
  }
  if (name === 'write_file' && typeof a.content === 'string') {
    return hunks.fromWrite(a.content)
  }
  return null
}

/* What the four `dag.*` events carry, as one type: the card reads `nodes` off
   the first, node/status/times off the second, a list of the same off the
   third, and the successor run id off the fourth. The adapters in
   features/dag/nodes.ts do the reading -- this only has to be loose enough to
   hand them. */
export interface DagFeedPayload {
  run_id?: string
  tool_call_id?: string
  node?: string
  status?: string
  started_at?: number
  ended_at?: number
  files?: Array<{ node?: string; status?: string; carried_into?: string }>
  nodes?: Array<Record<string, unknown>>
  replan_run_id?: string
  carried?: string[]
}

/* The trail's dag card is bound to its run through these.
 *
 * `tool_call_id` is the binding, and it is on every dag event the gateway sends:
 * the run names the tool call it belongs to, so neither side has to guess. What
 * it replaces was a guess -- the newest dag card with no run yet claimed the
 * next `dag.run_started` -- and the guess is wrong whenever the announcement
 * beats the tool row it belongs under. The two travel on different channels (the
 * dag tool publishes its own progress rather than going through the delivery
 * hub, see raven/rpc/spine.py), so nothing orders them, and a card that lost
 * that race then dropped every node update for the rest of the run: it sat at
 * "3 nodes, all waiting" while the sheet above the composer drew the same graph
 * finishing.
 *
 * `dagPending` stays as the fallback for a server that sends no `tool_call_id`,
 * and `dagEarly` holds an announcement that arrived before its card, so the
 * ordering stops mattering in both directions. */
let dagPending: { lane: Lane; call: CallData } | null = null
const dagLive = new Map<string, { lane: Lane; call: CallData }>()
const dagByCall = new Map<string, { lane: Lane; call: CallData }>()
/* What a run said before its card existed, in arrival order, per tool call.
   Only ever holds events for a run that has announced itself and found nobody
   -- an update for any other unknown run is an update for another card's run,
   and buffering those would be a leak with no reader. */
const dagEarly = new Map<string, Array<[string, DagFeedPayload]>>()
/* A card that never arrives would otherwise buffer for the life of the page.
   The window this covers is one tool event wide; anything past this is not the
   race it was built for. */
const EARLY_MAX = 64

/* A card just appeared. It takes whatever announced itself while it was in
   flight, and otherwise stands as the fallback claimant.
 *
 * One object in both maps, not two that describe the same card: the identity is
 * how `dagFeed` knows the claim it just made was the fallback's and clears it.
 * Built twice, that check could never be true for a card claimed by id, so the
 * fallback stayed armed pointing at a card that already had its run -- and the
 * NEXT graph to announce itself before its own row landed on that card, taking
 * its run id and merging its nodes in. Worse than the guess this replaced, which
 * at least left the first card alone. */
function claimRun(lane: Lane, call: CallData): void {
  const owner = { lane, call }
  dagPending = owner
  if (!call.callId) return
  dagByCall.set(call.callId, owner)
  const early = dagEarly.get(call.callId)
  if (!early) return
  dagEarly.delete(call.callId)
  /* In arrival order, through the same door a live event comes in by: the first
     is the announcement, which binds, and the rest apply to what it bound. */
  early.forEach(([type, p]) => dagFeed(type, p))
}

/* Which agent a spawn named, from the model's own arguments. Both spellings:
   the field was renamed `agent` -> `subagent`, and these arguments are recorded
   with the call, so a conversation opened from history hands us calls written
   before the rename for as long as those transcripts exist. Reading only the new
   name dropped the agent out of every delegated row -- the label fell back to
   "raven" whichever agent had actually run. Same tolerance the reader and the
   spawn tool itself already carry. */
export const spawnAgentOf = (a: Record<string, unknown>): string =>
  String(a.subagent || a.agent || '')

/* Test seam: what each raced opening is holding, as (call id, event) pairs.
   Applying an announcement twice is invisible on screen -- `merge` is
   idempotent and `fromStarted` cannot walk a status back -- so the buffer's own
   contents are the only place the claim "buffered once" can be checked. */
export const _earlyForTests = (): Array<[string, string]> =>
  [...dagEarly].flatMap(([id, evs]) => evs.map((e): [string, string] => [id, e[0]]))

/* Test seam: the node states dagFeed's binding produced, readable now that the
   card draws no graph of its own. Five regression tests for that binding --
   two graphs in one turn kept apart, a claimed card not claimed again by the
   next announcement, one that outran its row, a node that reported inside that
   gap, and a fenced result binding its run -- used to read this off the
   card's own nodes and need a seam of their own now that nothing is drawn. */
export const _dagCallsForTests = (): Array<{
  runId: string | null
  graphClosed: boolean
  nodes: Array<{ id: string; status: string; started_at: number | null; ended_at: number | null }>
}> => {
  const out: Array<{
    runId: string | null
    graphClosed: boolean
    nodes: Array<{ id: string; status: string; started_at: number | null; ended_at: number | null }>
  }> = []
  for (const lane of lanes) {
    for (const seg of lane.segs) {
      if (seg.kind !== 'step') continue
      for (const call of seg.calls) {
        if (call.kind !== 'dag') continue
        out.push({
          runId: call.runId,
          graphClosed: Boolean(call.graphClosed),
          nodes: call.nodes.map((n) => (
            { id: n.id, status: String(n.status), started_at: n.started_at, ended_at: n.ended_at }
          )),
        })
      }
    }
  }
  return out
}

/* Terminal words for a spawned RUN, which are not the tool call's.

   `subagent.status` reports the manager's own vocabulary; anything outside this
   set is the run still going. Read as a closed set rather than as "not running",
   so a word this build has never seen keeps the stream open instead of freezing
   a live run at whatever it had said last. */
const SPAWN_SETTLED = new Set(['completed', 'failed', 'cancelled', 'aborted'])

/* Whether this card's run is still producing. `done` is deliberately not
   consulted: the spawn tool returns when the work is DISPATCHED, so the tool row
   settles while the sub-agent is still working -- which is the whole reason this
   card looked finished on a live run. */
export function spawnLive(c: CallData): boolean {
  return c.kind === 'spawn' && !!c.spawnId && !SPAWN_SETTLED.has(c.spawnStatus)
}

/* Which of the three words the card's state cell says, for a spawn.

   `done`/`ok` describe the DISPATCH: the tool row settles `ok` within a second
   of a run that may go on for minutes, and stays `ok` if that run later fails.
   Before the run has said anything the dispatch is all there is, which is what
   the fallback is for -- a spawn refused before it ran never reports at all. */
/* Settled without succeeding. `cancelled` belongs here and not with `completed`:
   stopping is not finishing, and this front end already decided that two files
   away -- features/subagents/history.ts puts `cancelled` in its own BAD set, and
   the comment there names this exact failure, "how a running instance and a
   failed one both came to wear the green finished dot". */
const SPAWN_BAD = new Set(['failed', 'aborted', 'cancelled', 'interrupted'])

export function spawnState(c: CallData): 'ok' | 'bad' | 'run' {
  if (SPAWN_BAD.has(c.spawnStatus)) return 'bad'
  if (SPAWN_SETTLED.has(c.spawnStatus)) return 'ok'
  if (c.spawnStatus) return 'run'
  return c.done ? (c.ok ? 'ok' : 'bad') : 'run'
}

/* Epoch milliseconds from whatever a record carries: the wire's ISO string, or
   the millisecond number a task row holds. A number is taken as-is -- handing
   its decimal digits to Date.parse reads them as a year (Date.parse('1000')
   is the year 1000, and a real epoch lands on NaN) -- and anything unparseable
   is 0. */
const msOfTime = (raw: unknown): number => {
  if (typeof raw === 'number') return Number.isFinite(raw) ? raw : 0
  const ms = Date.parse(String(raw || ''))
  return Number.isFinite(ms) ? ms : 0
}

/* How long the RUN took, or has been going. Empty when nothing named its clock,
   so the row is dropped rather than printed with a blank -- a labelled row with
   no value reads as a broken render. */
export function spawnCost(c: CallData, now: number): string {
  if (!c.spawnT0) return ''
  const end = c.spawnT1 || now
  const ms = end - c.spawnT0
  return ms > 0 ? durText(ms) : ''
}

/* `subagent.list` and `subagent.status` name the same states differently -- the
   list says `run | ok | error | cancelled | queued | skipped`, the event says
   `pending | running | completed | failed | cancelled`. Translated here rather
   than by teaching `SPAWN_SETTLED` both, so a card holds one vocabulary and the
   difference lives at the one boundary it crosses.

   This was a real bug, and the test that should have caught it did not: its
   fixture spoke the event's words where the server sends the list's, so a
   restored card carried `ok`, `SPAWN_SETTLED` did not recognise it, and a run
   that had ended days ago drew a live second line.

   An unknown word settles rather than runs. The opposite default is what
   produced the bug, and a restored card is a finished run far more often than
   not. */
const LIST_STATUS: Record<string, string> = {
  run: 'running',
  queued: 'pending',
  ok: 'completed',
  error: 'failed',
  cancelled: 'cancelled',
  skipped: 'cancelled',
}

const fromListStatus = (raw: unknown): string => LIST_STATUS[String(raw || '')] || 'completed'

/* One `subagent.list` read for the whole conversation, shared by every restored
   card in it. The promise is memoised rather than the rows, so two cards opened
   in the same tick share one request. */
let spawnRoster: Promise<SpawnListRow[]> | null = null

/* Find the record a restored card's run wrote, which is what fills its header
   and clock: a conversation restored from history saw no `subagent.status`
   frame, so nothing else says which instance ran or for how long.

   A record is named by the call's own `node_id` -- required on every spawn, and
   unique in the conversation because it doubles as the record's filename -- so
   the arguments name the row exactly. Records written before the id was the
   model's word are `<stamp>-<task_id>` (the manager's own `make_call_id`), and
   for those the task id the tool's result sentence names -- stamped onto the
   transcript row as `spawn_task_id` -- is found by suffix, the same match
   ui-tui/src/domain/spawnRun.ts makes.

   Called on open, not at restore: a transcript can hold a dozen delegated calls
   and asking for all of them would be a dozen requests for detail nobody has
   looked at -- the rule `hydrateDag` already follows.

   The list also supplies the header a restored card could not otherwise draw: its
   arguments hold no minted handle, so a resumed conversation named the agent and
   never the instance. Nothing the card already knows is overwritten -- a live
   card never comes here, and if one did, the event is the fresher word. */
export function resolveSpawn(lane: Lane, c: CallData): void {
  if (readingImported()) return
  const node = String(c.args.node_id || c.args.call_id || '')
  if (c.spawnId || (!node && !c.spawnTaskId) || c.spawnAsked) return
  const read = source().spawnList
  if (!read) return
  c.spawnAsked = true
  if (!spawnRoster) spawnRoster = read()
  const suffix = c.spawnTaskId ? `-${c.spawnTaskId}` : ''
  spawnRoster.then((rows) => {
    const spawns = (rows || []).filter((r) => (r.kind || 'spawn') === 'spawn' && r.id)
    const row = (node ? spawns.find((r) => String(r.id) === node) : undefined)
      || (suffix ? spawns.find((r) => String(r.id).endsWith(suffix)) : undefined)
    if (!row || !row.id) return
    c.spawnId = String(row.id)
    c.spawnAgent = c.spawnAgent || String(row.agent || '')
    c.spawnInstance = c.spawnInstance || String(row.instance || '')
    c.spawnLabel = c.spawnLabel || String(row.label || '')
    c.spawnStatus = c.spawnStatus || fromListStatus(row.status)
    c.spawnT0 = c.spawnT0 || msOfTime(row.started_at)
    c.spawnT1 = c.spawnT1 || msOfTime(row.ended_at)
    bump(lane, c)
  }).catch(() => {
    /* Asked again if the reader reopens the card, and the memoised promise goes
       with it -- kept, every later card would inherit this one rejection. */
    c.spawnAsked = false
    spawnRoster = null
  })
}

/* The header one spawn card carries: `Spawn <instance>@<agent>: <task_summary>`.

   The event's values win over the model's arguments wherever it has landed. It
   has to: a caller that names no `instance` has one minted for it, so the
   arguments hold no handle at all while the run has a real one -- and the header
   must name the handle the conversation can actually be resumed by. Before the
   first frame the arguments are all there is, which is the whole reason for the
   fallbacks rather than an empty header.

   `agent` empty means the built-in loop, which the arguments spell as absent
   rather than as a name. */
export function spawnHead(c: CallData): { agent: string; instance: string; task: string } {
  const a = c.args as { instance?: string; task?: string }
  return {
    agent: c.spawnAgent || String(spawnAgentOf(a) || '') || t('gui.deleg.self'),
    instance: c.spawnInstance || String(a.instance || ''),
    task: c.spawnLabel || c.label || String(a.task || '').slice(0, 160),
  }
}

/* A spawn card is bound to its run through this, the same way a dag card is
   bound through `dagByCall` -- and for the same reason: `subagent.status`
   publishes on the delivery spine while the spawn's own tool row rides the turn
   channel, so nothing orders the two and a card that lost the race would drop
   every frame for the rest of the run.

   Separate maps rather than one shared with dag, because the two event families
   name different things by `tool_call_id`: sharing would let a graph's
   announcement land on a spawn card that happened to be keyed the same.

   No `dagPending`-style fallback here. Measured on this host, every
   `subagent.status` frame carries `tool_call_id` and it matches the spawn
   `tool.start` exactly, so there is nothing to guess -- and guessing is the bug
   the dag comment above describes. A frame without one is dropped: a spawn drawn
   on the wrong card is worse than one drawn with no stream. */
const spawnByCall = new Map<string, { lane: Lane; call: CallData }>()
/* What a run said before its card existed, per tool call. Bounded like
   `dagEarly` and for the same reason: a card that never arrives would otherwise
   buffer for the life of the page. */
const spawnEarly = new Map<string, SubagentStatusLike[]>()

/* A spawn card just appeared: it takes whatever announced itself while the row
   was in flight. */
function claimSpawn(lane: Lane, call: CallData): void {
  if (!call.callId) return
  spawnByCall.set(call.callId, { lane, call })
  const early = spawnEarly.get(call.callId)
  if (!early) return
  spawnEarly.delete(call.callId)
  early.forEach((p) => spawnFeed(p))
}

/* One lifecycle frame for a spawned run.

   The identity lands from `pending`, before any record exists: `instance`,
   `agent` and `label` are all on the first frame, which is what lets the card
   name the run it is waiting on rather than showing a bare tool call. The record
   id arrives with `running` -- that is what `subagent.context` reads, so it is
   what opens the stream. */
export function spawnFeed(p: SubagentStatusLike | null): void {
  if (!p) return
  const callId = p.tool_call_id ? String(p.tool_call_id) : ''
  if (!callId) return
  const owner = spawnByCall.get(callId)
  if (!owner) {
    const waiting = spawnEarly.get(callId)
    if (waiting) {
      if (waiting.length < EARLY_MAX) waiting.push(p)
    } else {
      spawnEarly.set(callId, [p])
    }
    return
  }
  const { lane, call } = owner
  call.spawnAgent = String(p.agent || '') || call.spawnAgent
  call.spawnInstance = String(p.instance || '') || call.spawnInstance
  call.spawnLabel = String(p.label || '') || call.spawnLabel
  call.spawnStatus = String(p.status || '') || call.spawnStatus
  /* Only from `running` onward, and never unset: a terminal frame carries it
     too, and the finished stream is read through the same id. */
  if (p.call_id) call.spawnId = String(p.call_id)
  if (p.started_at) call.spawnT0 = Number(p.started_at) || 0
  if (p.ended_at) call.spawnT1 = Number(p.ended_at) || 0
  bump(lane, call)
}

export function dagFeed(type: string, p: DagFeedPayload | null): void {
  if (!p) return
  const callId = p.tool_call_id ? String(p.tool_call_id) : ''
  if (type === 'dag.run_started') {
    /* By id when the run named one, and only otherwise by "whoever asked last".
       Both clear the fallback: a claim that has been made must not be made
       twice, or the next graph the turn dispatches lands on this card. */
    const owner = (callId && dagByCall.get(callId)) || dagPending
    if (owner) {
      dagLive.set(String(p.run_id), owner)
      if (owner === dagPending) dagPending = null
    } else if (callId) {
      /* The announcement outran the tool row. Kept for the card to collect when
         it arrives rather than dropped, which is what left the graph unbound.
         Returning here rather than falling through to the unbound guard below,
         which would find the array this line just created and push the same
         event onto it a second time. Harmless while an announcement is
         idempotent, and the duplicate sits adjacent to the original so it
         replays before any node report -- but both of those are accidents of
         how the array is built, and the first thing that makes a run's opening
         count for something inherits a double-fire with nothing covering it. */
      dagEarly.set(callId, [[type, p]])
      return
    }
  }
  const f = dagLive.get(String(p.run_id))
  if (!f) {
    /* A node that reported inside the same gap. Buffered only behind an
       announcement already waiting for this call, so this is the rest of one
       run's opening rather than a bucket for every event nothing claims. */
    const waiting = callId ? dagEarly.get(callId) : undefined
    if (waiting && waiting.length < EARLY_MAX) waiting.push([type, p])
    return
  }
  const { lane, call } = f
  if (type === 'dag.run_started') {
    /* A successor a replan started: the card follows its chain. It keeps what it
       knew of the nodes the replan carried, drops the ones that stopped with the
       old run, and asks for the new run's request afresh. */
    if (call.runId && call.runId !== String(p.run_id)) {
      const kept = new Set((p.nodes || []).map((n) => String(n.id)))
      call.nodes = call.nodes.filter((n) => kept.has(n.id))
      call.replannedInto = undefined
      call.graphClosed = false
      call.asked = false
    }
    call.runId = String(p.run_id)
    call.live = true
    /* Merged, not assigned. A dag call the model made already holds the whole
       request from its own arguments, and this event carries structure only -- so
       letting it win would replace every prompt template with nothing. For the
       load of a `mode: dag` playbook it is the other way round: the arguments are
       `{name, params, fills}` and this event is the first time the graph exists at
       all. Both cases are the same merge. */
    call.nodes = dagNodes.merge(call.nodes, dagNodes.fromStarted(p))
    /* Which is also when the rest of the request becomes worth asking for: the
       event says who and in what order, never what each node was asked. */
    if (call.open) hydrateDag(lane, call)
    bump(lane, call)
  } else if (type === 'dag.node_updated') {
    call.nodes = dagNodes.applyUpdate(call.nodes, p)
    bump(lane, call)
  } else if (type === 'dag.run_completed') {
    if (call.runId !== String(p.run_id)) {
      /* The run this card followed out of. Its completion is that run's seal, and
         says nothing about the successor the card shows now. */
      dagLive.delete(String(p.run_id))
      return
    }
    ;(p.files || []).forEach((x) => { call.nodes = dagNodes.applyUpdate(call.nodes, x) })
    /* Before the files, not because of them: the event closes the run whether or
       not it brought a row per node, and a run closed by a backend error or a
       cancel brings none. The card reads this rather than the nodes to decide
       the run is over, so a graph whose last node never reported would otherwise
       be drawn as running for as long as the page stayed open. */
    call.graphClosed = true
    dagLive.delete(String(p.run_id))
    if (call.callId) dagByCall.delete(call.callId)
    bump(lane, call)
  } else if (type === 'dag.run_replanned') {
    /* Arrives before the successor's own `dag.run_started` and before this run's
       `dag.run_completed`, so `dagLive` still holds this card here. The
       successor's id is filed under the same card now: its frames carry the
       work this run carried on, and the card follows them. */
    if (p.replan_run_id) {
      call.replannedInto = String(p.replan_run_id)
      dagLive.set(String(p.replan_run_id), f)
    }
    bump(lane, call)
  }
}

/* A card restored from history saw none of its run's events, so the run id has to
   come out of the result line it kept. Separate from the read below because it is
   needed earlier and costs nothing: a node is only openable once its run has an
   identity, and that is true whether or not anyone opened the card. */
function bindRun(call: CallData): void {
  if (call.runId) return
  const id = dagRunIdFrom(call.res)
  if (!id) return
  call.runId = id
  call.live = true
}

/* Read the run back off disk: `dag.get` is the only source that carries state
   *and* the whole request, so it serves two cases that used to be handled apart.
   A card restored from history saw none of its events and needs everything; a
   live card dispatched by the engine has structure from `run_started` and is
   missing the templates and inputs. Merging covers both, and the merge is what
   keeps the second from erasing what the first already knew.
 *
 * Asked once per card (`asked`), because it answers a question that cannot change
 * for a finished run and because a card is re-rendered on every node update. */
function hydrateDag(lane: Lane, call: CallData): void {
  bindRun(call)
  /* An imported session's runs are on another machine. With no record to
     read, the nodes the arguments named stay pending forever, so the graph is
     closed here: a run that ended long ago must not read as still going. */
  if (readingImported()) {
    call.graphClosed = true
    return
  }
  if (!call.runId || call.asked) return
  const read = source().dagRun
  if (!read) return
  call.asked = true
  const id = call.runId
  read(id).then((run) => {
    call.nodes = dagNodes.merge(call.nodes, dagNodes.fromSnapshot(run?.files || []))
    /* Only when the card has none. A model-composed graph put its line on the
       arguments and has it from the first paint; a playbook load has nothing
       until here. Letting the read win either way would replace a title that is
       already on screen with the identical string on every hydrate. */
    if (!call.runTitle) call.runTitle = String(run?.task_summary || '')
    bump(lane, call)
  }).catch(() => {
    /* A run whose dir is gone keeps whatever the card already had, and may be
       asked again: the failure is about the read, not about the run. */
    call.asked = false
  })
}

function newCallData(
  id: ReturnType<typeof actId>,
  kind: CallData['kind'],
  display?: string | null,
  callId?: string | null,
): CallData {
  const a = id.args
  const c: CallData = {
    v: 0, id: nextId(), kind, name: id.name, args: a, via: id.via, srv: id.srv,
    display: display ? String(display) : '',
    label: actLabel(id.name, a, display), rowLabel: '',
    done: false, ok: true, ms: 0, res: '', truncated: false,
    hunk: kind === 'plain' ? hunkFor(id.name, a) : null,
    open: false, t0: Date.now(), runId: null, runTitle: '', nodes: [], live: false, asked: false,
    callId: callId ? String(callId) : '',
    spawnAgent: '', spawnInstance: '', spawnLabel: '', spawnStatus: '', spawnId: '',
    spawnTaskId: '', spawnAsked: false, spawnT0: 0, spawnT1: 0,
  }
  if (kind === 'dag') c.runTitle = String(a.task_summary || '')
  if (kind === 'spawn') {
    const who = spawnAgentOf(a) ? String(spawnAgentOf(a)) + (a.instance ? ' @' + a.instance : '') : t('gui.deleg.self')
    c.rowLabel = c.label ? `${who} · ${c.label}` : who
  }
  // The graph, when the call itself described one. A `load_playbook` in dag mode
  // does not: its arguments are `{name, params, fills}` and the graph only exists
  // once the engine has assembled it, so those nodes arrive later, from the
  // run-started event or from `dag.get`. Neither label is written here -- the row
  // reads `label` (the playbook's name, or nothing) beside the shape it derives
  // from whatever nodes it has by then, which is a rendering decision and moves
  // as the nodes do.
  if (kind === 'dag') c.nodes = dagNodes.fromArgs(a)
  return c
}

/* A call whose information a one-line summary cannot stand in for. A spawn or
   a dag row is the only place the delegation is visible -- which sub-agent ran,
   and how far its graph got -- so the default-open rules read this predicate
   rather than restating it. The reader's own toggle still decides either way:
   this answers "what does an untouched step do", never "may the reader shut
   it".

   `load_playbook` is classified `dag` by name even when it runs in prompt mode
   and starts no run (see `DAG_CALLS` in `newStep`), so such a turn opens here
   too: the card it draws still names the playbook. The TUI has no card for a
   call with no run and leaves the same turn folded; that is the one place the
   two clients disagree about this rule. */
const callKeepsOpen = (c: CallData): boolean => c.kind === 'spawn' || c.kind === 'dag'

/* The row-fold transitions: a step that just outgrew a single call folds its
   rows for the first time, and one holding a spawn or dag call defaults open
   instead of folding, so the delegation is readable without a click. Both are
   defaults -- `wkPinned` is the reader having taken the fold over, and from
   then on nothing here moves it. A failed call does not open the fold: a tool
   that went wrong is ordinary work, and the row carries the word instead. */
function paintWork(lane: Lane, seg: StepData, grewPast1: boolean): void {
  if (seg.calls.length > 1 && !seg.wkPinned) {
    if (seg.calls.some(callKeepsOpen)) seg.wkOpen = true
    else if (grewPast1) seg.wkOpen = false
  }
  bump(lane, seg)
}

function readAskUserOutcome(metadata: Record<string, unknown> | null | undefined): AskUserOutcome | undefined {
  const outcome = metadata?.ask_user_outcome
  return outcome === 'timed_out' || outcome === 'unanswered' || outcome === 'partial' ? outcome : undefined
}

function callDone(lane: Lane, seg: StepData, c: CallData,
  ok: boolean, res: unknown, ms: number, diff?: string | string[] | null, truncated?: boolean,
  metadata?: Record<string, unknown> | null): void {
  c.done = true
  c.ok = ok
  c.res = String(res == null ? '' : res)
  if (c.name === 'ask_user') c.askUserOutcome = readAskUserOutcome(metadata)
  c.ms = ms || 0
  c.truncated = !!truncated
  if (diff) c.hunk = hunks.fromUnified(diff)
  if (c.kind === 'dag') {
    if (dagPending && dagPending.call === c) dagPending = null
    /* The id only. The rest of the run is read when someone opens the card:
       asking here would be one request per dag card of every conversation
       restored, for detail nobody has looked at. */
    bindRun(c)
    if (c.open) hydrateDag(lane, c)
  }
  if (!ok) seg.failed = true
  poke(lane)
  bump(lane, c)
  paintWork(lane, seg, false)
}

export function newStep(lane: Lane): StepHandle {
  const seg: StepData = {
    v: 0, id: nextId(), kind: 'step',
    think: '', thinkLive: false, thinkT0: 0, thinkMs: 0, thinkOpen: false, thinkPinned: false, thinkShown: false,
    say: '', sayCaret: false, hasSay: false, hasThink: false, hasQA: false, failed: false,
    calls: [], wkOpen: true, wkPinned: false, merged: false,
  }
  push(lane, seg)

  /* A live thought is shown folded: the design's small "thinking" card (Figma:
     Raven / Thinking) is what a turn opens with, and the thought itself is one
     click away -- where it follows its newest line for as long as it grows. */
  const reveal = (): void => {
    seg.thinkShown = true
    if (!seg.thinkLive) {
      seg.thinkLive = true
      seg.thinkT0 = Date.now()
    }
    poke(lane)
    bump(lane, seg)
  }

  const thinkDone = (): void => {
    if (!seg.thinkShown) return
    if (seg.thinkLive) {
      seg.thinkLive = false
      seg.thinkMs = seg.thinkT0 ? Date.now() - seg.thinkT0 : 0
      if (!seg.thinkPinned) seg.thinkOpen = false
    }
    bump(lane, seg)
  }

  /* Where the prose of the step's latest model call starts. A call's narration
     comes before the tools it calls, so prose after the step's last tool call
     is a later call's: an exhausted turn's wrap-up opens no episode and streams
     into the step the last call left open. */

  const h: StepHandle = {
    seg,
    get hasThink() { return seg.hasThink },
    set hasThink(x: boolean) { seg.hasThink = x; bump(lane, seg) },
    get hasSay() { return seg.hasSay },
    set hasSay(x: boolean) { seg.hasSay = x; bump(lane, seg) },
    get hasQA() { return seg.hasQA },
    set hasQA(x: boolean) { seg.hasQA = x; bump(lane, seg) },
    get failed() { return seg.failed },
    set failed(x: boolean) { seg.failed = x; bump(lane, seg) },
    thinkAppend(text: string) {
      seg.hasThink = true
      seg.think += text || ''
      seg.thinkShown = true
      if (!seg.thinkLive) {
        seg.thinkLive = true
        seg.thinkT0 = Date.now()
      }
      poke(lane)
      scheduleFlush(lane, seg)
    },
    reveal,
    thinkDone,
    setThinkOpen(open: boolean) {
      seg.thinkOpen = open
      bump(lane, seg)
    },
    setSay(text: string) {
      seg.hasSay = true
      seg.say = String(text || '')
      bump(lane, seg)
    },
    sayDelta(text: string) {
      thinkDone()
      seg.hasSay = true
      seg.say += text || ''
      seg.sayCaret = true
      scheduleFlush(lane, seg)
    },
    dropReply(shown: string) {
      /* What the closing reply put on screen is the end of what the step holds,
         or, on a page that joined the turn part-way, all of what it holds is the
         end of that reply. Anything else the step said is not the reply's. */
      const say = seg.say
      seg.say = say.endsWith(shown) ? say.slice(0, say.length - shown.length) : shown.endsWith(say) ? '' : say
      seg.hasSay = !!seg.say
      seg.sayCaret = false
      if (!seg.hasThink && !seg.calls.length && !seg.hasQA && replaceStep(lane, seg, null)) bumpList(lane)
      else bump(lane, seg)
    },
    tool(name: string, args: unknown, display?: string | null, callId?: string | null): CallHandle {
      thinkDone()
      const id = actId(name || 'tool', args)
      // `load_playbook` is a dag call too, from the card's point of view: a
      // `mode: dag` playbook is dispatched by the engine, so the only call the
      // model makes is the load, and the graph is what that call produced.
      // Keyed on the tool name alone, the run's events arrived with no card
      // waiting for them and every one of them was dropped -- the sheet drew
      // the graph while the trail showed a plain call that had somehow started
      // six sub-agents. A `mode: prompt` load starts no run and leaves the
      // pending slot unclaimed, which `callDone` clears.
      const DAG_CALLS = ['run_subagent_dag', 'load_playbook']
      const kind: CallData['kind'] = id.name === 'spawn' ? 'spawn' : DAG_CALLS.includes(id.name) ? 'dag' : 'plain'
      const c = newCallData(id, kind, display, callId)
      const grew = seg.calls.length === 1
      seg.calls.push(c)
      if (kind === 'dag') claimRun(lane, c)
      else if (kind === 'spawn') claimSpawn(lane, c)
      poke(lane)
      paintWork(lane, seg, grew)
      bumpList(lane)
      return {
        done: (ok, res, ms, diff, truncated, metadata) => callDone(lane, seg, c, ok, res, ms, diff, truncated, metadata),
        spawnTask: (taskId) => { c.spawnTaskId = String(taskId || '') },
      }
    },
    seal() {
      thinkDone()
      seg.sayCaret = false
      paintWork(lane, seg, false)
    },
  }
  return h
}

/* ── folding ───────────────────────────────────────────────────────────── */

const stepSolid = (s: StepData): boolean =>
  s.calls.length > 0 || (s.thinkShown && s.hasThink) || !!s.say.trim()

/* Whether a turn's work reads as important enough not to fold away. Two things
   qualify, and both are display defaults rather than a change to what folding
   can do -- the reader may still shut the fold by hand:
 *
 *  - an agent message of two or more rendered lines (`FOLD_KEEP_OPEN_CHARS`);
 *  - a spawn or dag call, whose whole point is that the reader can see the
 *    delegation happened. */
const foldKeepsOpen = (steps: StepData[]): boolean =>
  steps.some((s) => s.say.trim().length >= FOLD_KEEP_OPEN_CHARS || s.calls.some(callKeepsOpen))

/* Every fold this lane opened by itself, shut. The reader's own are left
 * alone: `toggleFold` clears `auto`, so a fold they have touched is no longer
 * one of these.
 *
 * A fold holding a message or a delegation the rule protects stays open. The
 * rule is re-read here rather than latched at creation because the work that
 * completes it can land after the fold exists.
 *
 * A run still executing under the fold is not what holds it open -- the run's
 * own status lives on the task rows, which is where a reader follows it. It is
 * the call's kind that does: a spawn or dag row is the only place the
 * delegation is visible, whether or not the run has finished. */
function shutAutoFolds(lane: Lane, except: FoldData | null): void {
  lane.segs.forEach((s) => {
    if (s.kind !== 'fold' || s === except || !s.auto || foldKeepsOpen(s.steps)) return
    s.auto = false
    s.open = false
    bump(lane, s)
  })
}

/* Once the answer has landed, everything that led to it collapses behind one
   line. A turn gets ONE fold: work landing after an early fold joins it.
 *
 * `live` is the turn the reader just watched. Its steps were on screen, loose,
 * the whole time the turn ran; once the answer lands they fold shut behind the
 * one line, so what stays on screen is the answer and not the trail that led
 * to it. The trail is one click away, and the row's clock says there is one.
 *
 * `foldKeepsOpen` is the exception, and it applies on both paths: a turn whose
 * work carries an agent message of two or more rendered lines, or a spawn or
 * dag call, arrives with its fold open. That is a default, not a lock -- a
 * reader who shuts it keeps it shut (`toggleFold` clears `auto`). What the
 * weight still gets is every other turn, and the shut bodies of every fold a
 * reader never opened: a forty-turn session built 7361 nodes and 6400 of them
 * sat in shut fold bodies. */
export function collapse(lane: Lane, time?: string | null, live = false): void {
  const segs = lane.segs
  const loose: StepData[] = []
  let fold: FoldData | null = null
  let firstAt = -1
  for (let i = segs.length - 1; i >= 0; i -= 1) {
    const s = segs[i] as Seg
    /* Where THIS turn began. A question is one opening; a delivery row is the
       other -- a delegated result re-entering opens a turn with no question
       typed, so a scan that only stopped at `ask` walked back over it into the
       previous turn, folded this turn's work into that turn's fold and wrote
       this turn's clock onto it. The reader then saw one fold whose header
       said 20s over a thought inside it that said 21s.

       A mid-turn bubble opens nothing: it was merged into the turn under way.
       What is below it is that turn's tail and folds under it, which is where
       the reader's correction put it; with nothing below it -- the message
       never reached a gap and runs as a turn of its own -- the turn's work is
       all ABOVE, and stopping here would leave it loose and unheaded. */
    if (s.kind === 'ask' && (s as AskData).midTurn) { if (loose.length) break; continue }
    if (s.kind === 'ask' || s.kind === 'sdlv') break
    if (s.kind === 'fold') { fold = s; break }
    if (s.kind === 'step') { loose.unshift(s); firstAt = i }
  }
  if (!loose.length) return
  if (fold) {
    loose.forEach((s) => {
      const i = segs.indexOf(s)
      if (i >= 0) segs.splice(i, 1)
      fold!.steps.push(s)
    })
    fold.time = time || null
    /* Work joining a fold the runtime still owns brings the rule with it: a
       long message or a delegation that completes the turn opens the fold
       around it. A fold the reader touched has `auto` cleared and is left the
       way they left it. */
    if (fold.auto && foldKeepsOpen(fold.steps)) fold.open = true
    bump(lane, fold)
    bumpList(lane)
    return
  }
  if (!loose.some(stepSolid)) return
  /* A delegated lane's fold is born open unless the pane asked for settled work
     to fold shut (`agentShut`, which a run still going never sets). The direct
     chat IS one sub-agent's work, and its steps are what the reader opened it
     for -- putting them behind a click hid the only thing there was to see.
     Every turn's, not just the last: one instance's conversation is short
     enough to read at once. Marked `auto` either way, so the reader's own
     collapse takes it over from the runtime (`toggleFold`) and survives the
     next poll.

     The main conversation's fold opens on the same rule when its work carries
     a long message or a delegation (`foldKeepsOpen`), and stays open across
     later turns because `shutAutoFolds` re-reads that rule rather than the one
     decision made here. Shutting a record's untouched folds when its run
     settles is `agentPaintLane`'s call, where that run's state is known. */
  const born = !lane.main && !lane.agentShut
  const keepOpen = born || foldKeepsOpen(loose)
  const f: FoldData = {
    v: 0, id: nextId(), kind: 'fold', time: time || null, open: keepOpen, auto: true, steps: [],
  }
  if (live) shutAutoFolds(lane, f)
  segs.splice(firstAt, 0, f)
  loose.forEach((s) => {
    const i = segs.indexOf(s)
    if (i >= 0) segs.splice(i, 1)
    f.steps.push(s)
  })
  bumpList(lane)
}

const isSilent = (s: StepData): boolean =>
  !s.hasSay && !s.hasThink && !s.hasQA && !s.failed && s.calls.length > 0

/* Whether a question stands between these two steps on the stage. Inside one
   turn that is a mid-turn bubble, and the steps on either side of it are the
   work before the reader's correction and the work it asked for: merging them
   would file both under one row at the FIRST one's place, above the bubble. */
function parted(lane: Lane, a: StepData, b: StepData): boolean {
  const from = lane.segs.indexOf(a)
  const to = lane.segs.indexOf(b)
  if (from < 0 || to < 0) return false
  return lane.segs.slice(from + 1, to).some((s) => s.kind === 'ask')
}

/* Consecutive silent steps read as one stretch: their rows merge under one
   summary line. Operates on the turn's own steps, wherever they now sit. */
export function foldRuns(lane: Lane, steps: StepData[]): void {
  let i = 0
  while (i < steps.length) {
    if (!isSilent(steps[i] as StepData)) { i += 1; continue }
    let j = i
    while (j < steps.length && isSilent(steps[j] as StepData)
      && (j === i || !parted(lane, steps[j - 1] as StepData, steps[j] as StepData))) j += 1
    if (j - i >= MIN_RUN_STEPS) mergeRun(lane, steps.slice(i, j))
    i = j
  }
}

/* An episode that produced ONLY a thought: no prose, no call, no failure. The
   agent loop opens an episode per model call, and a call that comes back with
   nothing usable is retried -- so a turn the model had to retry four times left
   four "thought" rows behind, one per attempt, over a single answer. Reloading
   the same turn showed one, because the session keeps only the message that
   landed: the live turn and its own replay disagreeing about what happened. */
const isThoughtOnly = (s: StepData): boolean =>
  s.hasThink && !s.hasSay && !s.hasQA && !s.failed && !s.calls.length

/* One row for the run, holding every thought in it -- nothing the reader
   watched arrive is thrown away, it is just no longer one row per attempt. */
function mergeThoughts(lane: Lane, group: StepData[]): void {
  const head = group[0] as StepData
  head.think = group.map((s) => s.think).filter((x) => x.trim()).join('\n\n')
  group.slice(1).forEach((s) => replaceStep(lane, s, null))
  bump(lane, head)
  bumpList(lane)
}

/* Same shape as foldRuns, over the other kind of run. Separate passes because
   the two merges keep different things: a silent run keeps its calls under a
   new holder, a thought run keeps its first step and absorbs the rest. */
function foldThoughts(lane: Lane, steps: StepData[]): void {
  let i = 0
  while (i < steps.length) {
    if (!isThoughtOnly(steps[i] as StepData)) { i += 1; continue }
    let j = i
    while (j < steps.length && isThoughtOnly(steps[j] as StepData)
      && (j === i || !parted(lane, steps[j - 1] as StepData, steps[j] as StepData))) j += 1
    if (j - i >= MIN_RUN_STEPS) mergeThoughts(lane, steps.slice(i, j))
    i = j
  }
}

function replaceStep(lane: Lane, at: StepData, next: StepData | null): boolean {
  const i = lane.segs.indexOf(at)
  if (i >= 0) {
    if (next) lane.segs.splice(i, 1, next)
    else lane.segs.splice(i, 1)
    return true
  }
  for (const s of lane.segs) {
    if (s.kind !== 'fold') continue
    const j = s.steps.indexOf(at)
    if (j >= 0) {
      if (next) s.steps.splice(j, 1, next)
      else s.steps.splice(j, 1)
      bump(lane, s)
      return true
    }
  }
  return false
}

function mergeRun(lane: Lane, group: StepData[]): void {
  const calls = group.flatMap((s) => s.calls)
  if (!calls.length || !calls.every((c) => c.done)) return
  /* A merged step is a fresh default, unless one of the steps it replaces was
     the reader's: then their choice travels with the calls it was made about.
     Otherwise the same rule `paintWork` applies holds -- a run holding a
     delegation stays open until someone closes it. */
  const pinned = group.find((s) => s.wkPinned)
  const holder: StepData = {
    v: 0, id: nextId(), kind: 'step',
    think: '', thinkLive: false, thinkT0: 0, thinkMs: 0, thinkOpen: false, thinkPinned: false, thinkShown: false,
    say: '', sayCaret: false, hasSay: false, hasThink: false, hasQA: false,
    failed: calls.some((c) => !c.ok),
    calls,
    wkOpen: pinned ? pinned.wkOpen : calls.some(callKeepsOpen),
    wkPinned: Boolean(pinned),
    merged: true,
    seen: group.some((s) => s.seen),
  }
  replaceStep(lane, group[0] as StepData, holder)
  group.slice(1).forEach((s) => replaceStep(lane, s, null))
  bumpList(lane)
}

/* The render half of the turn's landing: promote the streamed prose into the
   answer block where the prose stood, merge the silent stretches, fold.

   A `silent` turn ended on the model's own silence marker and has no answer, so
   nothing it said on the way is promoted into one: it stays narration under the
   fold, which is what a reload of the same turn draws. */
export function finishTurn(
  lane: Lane, st: StepHandle | null, steps: StepData[], time?: string | null, silent = false,
): void {
  stopFlush(lane)
  if (st) st.seal()
  /* Every step of this turn was on screen while it streamed; the landing
     re-parents them into the fold, and a re-parent is a remount. */
  for (const g of steps) g.seen = true
  /* The last step that said something, which is usually the open one -- but a
     step boundary opens on every episode, and a notice clears the open step
     outright, so a turn stopped in a later episode has its prose in an earlier
     one. Promoting only the open step left that prose as narration for the
     fold to close over, while a reload of the same turn showed it as the
     answer: the two halves disagreeing again, one case over. */
  const said = silent
    ? null
    : st && st.seg.say.trim()
      ? st.seg
      : [...steps].reverse().find((g) => g.say.trim()) || null
  if (said) {
    const seg = said
    const text = seg.say
    let at = lane.segs.indexOf(seg)
    seg.say = ''
    seg.hasSay = false
    seg.sayCaret = false
    if (!seg.hasThink && !seg.calls.length) {
      replaceStep(lane, seg, null)
      const k = steps.indexOf(seg)
      if (k >= 0) steps.splice(k, 1)
    } else {
      at += 1
      bump(lane, seg)
    }
    answer(lane, text, stamp(Date.now()), at >= 0 ? at : null, true)
  }
  foldRuns(lane, steps)
  /* After the answer is promoted, not before: promoting empties the last
     step's prose, which is what makes it the tail of the retry run it belongs
     to. */
  foldThoughts(lane, steps)
  /* The one live caller, and the only fold that opens. */
  collapse(lane, time, true)
}

/* Whether this turn put anything on the stage: an answer, a fold, or a step
   still loose. The stop note's promise is checked against this -- "the output
   above is kept" over a bare question is a promise about nothing. Runtime rows
   (a note, a status line) are not the turn's output and do not count. */
export function turnKept(lane: Lane): boolean {
  for (let i = lane.segs.length - 1; i >= 0; i -= 1) {
    const s = lane.segs[i] as Seg
    /* A mid-turn bubble is not where the turn began, so what stands above it
       is this turn's output: a stop pressed just after one was answered with
       "nothing to keep" over the work the reader was watching. */
    if (s.kind === 'ask') { if ((s as AskData).midTurn) continue; return false }
    if (s.kind === 'note' || s.kind === 'status') continue
    return true
  }
  return false
}

/* ── toggles (the components call these; scroll pinning stays with them) ── */

export function toggleThink(lane: Lane, seg: StepData): void {
  seg.thinkPinned = true
  seg.thinkOpen = !seg.thinkOpen
  bump(lane, seg)
}

export function toggleWork(lane: Lane, seg: StepData): void {
  seg.wkPinned = true
  seg.wkOpen = !seg.wkOpen
  bump(lane, seg)
}

export function toggleCall(lane: Lane, c: CallData): void {
  c.open = !c.open
  /* Opening a dag card is what makes the rest of the request worth fetching: a
     card the engine dispatched has only structure until then, and asking on
     every card of every restored conversation would be a read per card for
     detail nobody opened. */
  if (c.open && c.kind === 'dag') hydrateDag(lane, c)
  bump(lane, c)
}

export function toggleFold(lane: Lane, f: FoldData): void {
  /* The reader has taken this one over. Whatever they leave it at is where it
     stays: the next turn shuts only the folds nobody has touched. */
  f.auto = false
  f.open = !f.open
  bump(lane, f)
}

export function toggleQa(lane: Lane, s: QaData): void {
  s.open = !s.open
  bump(lane, s)
}

export function toggleAskClip(lane: Lane, s: AskData): void {
  s.clipOpen = !s.clipOpen
  bump(lane, s)
}

export function expandAskAtts(lane: Lane, s: AskData): void {
  s.expanded = true
  bump(lane, s)
}

/* ── history: reading a stored turn as segments ────────────────────────── */

function callIndex(messages: HistoryMessage[]): Map<string, { name: string; args: Record<string, unknown> }> {
  const byId = new Map<string, { name: string; args: Record<string, unknown> }>()
  messages.forEach((m) => {
    if (!m || m.role !== 'assistant' || !Array.isArray(m.tool_calls)) return
    m.tool_calls.forEach((c) => {
      let args: Record<string, unknown> = {}
      try { args = JSON.parse(c.arguments || '{}') || {} } catch { args = {} }
      byId.set(String(c.id || ''), { name: c.name || '', args })
    })
  })
  return byId
}

/* An ACP transcript puts a human title where a tool name goes: the program
   becomes the verb and the command the argument. A raven tool name has no
   colon and comes back unchanged; a shell title spans newlines on purpose. */
const ACP_TITLE_RE = /^([A-Za-z_][\w.-]{0,31}):\s*(\S[\s\S]*)$/
const callParts = (raw: unknown): { name: string; display: string } => {
  const m = ACP_TITLE_RE.exec(String(raw || ''))
  return m ? { name: m[1] as string, display: m[2] as string } : { name: String(raw || ''), display: '' }
}

/* The label a failed turn's row reads, live and replayed alike: one string, so
   the two views of one turn cannot drift apart. */
export const failedTurnLabel = (): string => t('gui.turn_died', { e: '' }).replace(/\s*[-·]\s*$/, '')

/* The notice kind the runtime raises when a turn ends on the model's silence
   marker. A stored silent row reads as the same kind, so the replayed line is
   the live one -- except after a message-tool reply: that turn's marker is
   filed silent too, but the server sent no notice live, where the turn landed
   with the reply as its answer. A reload draws this line there instead, with
   the reply inside the message call's row. */
const SILENT_KIND = 'silent_turn'

function legacyAskNotices(messages: HistoryMessage[]): Map<HistoryMessage, string> {
  const notices = new Map<HistoryMessage, string>()
  let detail = ''
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const row = messages[i]!
    if (row.role === 'user' && !row.mid_turn) detail = ''
    else if (row.notice?.kind === 'question_unanswered') detail = '\n' + (row.notice.detail || '') + '\n'
    else if (detail && row.role === 'tool' && row.name === 'ask_user') notices.set(row, detail)
  }
  return notices
}

export function history(lane: Lane, messages: HistoryMessage[], after: HistoryMessage[] = []): void {
  /* Every read replaces the map: the indices address one resume payload, and a
     reopened conversation hands over a fresh list. */
  if (lane.main) {
    lane.hist = new Map()
    lane.histRows = messages.slice()
  }
  /* A different conversation, so a different roster -- but only on the lane that
     IS one.

     `subagent.list` is asked per session and the memo was not, so a card restored
     in the second conversation searched the first one's rows, matched nothing,
     and stayed unresolved for good: `spawnAsked` is set once. Cleared here rather
     than keyed by a session id the store does not hold -- this is the call that
     means "the transcript is now showing a different conversation", and the cards
     it is about to build are new objects anyway, so the memo and the flags that
     read it reset together.

     `lane.main` is load-bearing. `agentPaintLane` replays through here as well,
     four times, to draw a delegated run's own messages; clearing on those threw
     the memo away every time a card's stream painted, and the second card opened
     in one conversation read the list all over again. One read per conversation
     is the contract, and this is what separates the two callers.

     A reconnect replay of the same conversation does come through and pays one
     extra read, which is the right price: the list may have grown while the
     socket was down. */
  if (lane.main) spawnRoster = null
  const src = source()
  /* This conversation's own delivery rows go: they are about to be replayed, or
     it is a different conversation now. Its scope, and only its scope.

     `lane.main` again, and load-bearing for the same reason as the roster above.
     `agentPaintLane` replays through here on a lane of its own, four times per
     poll, to draw a delegated run -- and clearing the whole registry on those
     emptied the deliveries of the conversation underneath. Nothing brought them
     back either: `loadDeliveries` only runs when a conversation is opened. So
     the turn's card and the desk's shelf, which read the same registry, both
     went blank the moment a reader opened a sub-agent panel.

     A delegated stream's own rows are not cleared here. They end where the
     conversation does -- `resetView` calls `wsReset`, and the workspace store's
     `resetShared` restores an empty registry. */
  if (lane.main) deliveries.dropScope(deliveries.SESSION)
  let toolRun: StepHandle | null = null
  const sealTools = (): void => { if (toolRun) { toolRun.seal(); toolRun = null } }
  const calls = callIndex(messages)
  /* Only the LAST assistant text before the next user message is the turn's
     answer; the ones before it are the model narrating mid-turn -- and a
     marker the runtime wrote is neither. A marker carries `text` too (the
     closing entry of a stopped turn reads "(turn cancelled by the user)", a
     notice says what the runtime did) because the model reads it on the next
     turn; counting it as model prose meant the turn's real last words were no
     longer the last, so they were drawn as narration and the fold closed over
     them -- under a note promising the output above was kept. */
  const spoken = (m: HistoryMessage | undefined): boolean =>
    !!m && m.role === 'assistant' && !m.turn_ended && !m.notice && !!m.text && !!m.text.trim()
  /* A silent row is deliberately not left out of `spoken`: it is the model's
     last word, and a turn that ends on it has no answer. Counting it keeps what
     the model said on the way narration -- the turn's fold -- as the live turn
     does; leaving it out would lift that narration into the answer. */
  /* Scanned over what FOLLOWS as well, which is not always drawn. The agent
     stage paints a run in slices -- each poll hands over only what arrived
     since the last one -- and "is anything still to be said" cannot be answered
     from inside one slice. Answered from inside it, the last assistant message
     of every slice looked like the turn's answer, so a run came out as a
     column of finished answers, one per poll, each with its own copy button,
     instead of narration folded under the work it introduced. `after` is the
     rest of the conversation; nothing in it is drawn here. */
  const ahead = after.length ? messages.concat(after) : messages
  const legacyNotices = legacyAskNotices(ahead)
  /* Work the model did after saying something. Its own calls count: the text was
     written before them, and their results arrive as later rows. */
  const worked = (m: HistoryMessage | undefined): boolean =>
    !!m && (m.role === 'tool' || !!(m.tool_calls || []).length)
  const isFinal = messages.map((m, i) => {
    if (!(m && m.role === 'assistant' && m.text && m.text.trim())) return false
    /* On a delegated lane the answer is the model's LAST WORD, not merely the
       last thing it said. The two differ whenever a turn goes on working after
       speaking, and the answer is emitted past the turn's fold -- so a line that
       introduced a tool call was drawn below the call, and a running turn, which
       is redrawn from its newest line on every poll, pinned that line under
       everything that came after it. Such a line is narration and stays in the
       fold where it was said; the turn keeps its answer row for the text
       nothing follows.

       The conversation's own lane is not read this way. Its live path does not
       come through here at all -- `finishTurn` inserts the answer past the step
       as the turn ends -- so this reading is what keeps a replay agreeing with
       what the reader watched. */
    const lastWord = !lane.main
    if (lastWord && worked(m)) return false
    for (let j = i + 1; j < ahead.length; j += 1) {
      const n = ahead[j] as HistoryMessage
      if (n && n.role === 'user' && !n.mid_turn && n.text && n.text.trim()) return true
      if (spoken(n)) return false
      if (lastWord && worked(n)) return false
    }
    return true
  })
  /* The gap between the question and the answer IS how long the turn took. */
  let turnAt = 0
  const msOf = (x: unknown): number => { const v = new Date(x as string).getTime(); return isNaN(v) ? 0 : v }
  const mark = (index: number, id: number): void => {
    if (lane.main) lane.hist?.set(index, id)
  }
  const foldClose = (endAt: number): void => {
    collapse(lane, turnAt && endAt && endAt - turnAt >= 1000 ? durText(endAt - turnAt) : null)
  }
  /* An answer whose own message also carried tool calls waits for the end of
     the turn. The text was said BEFORE those calls, and their results come
     after it in the payload, so emitting it here would fold the work in
     afterwards and leave the answer sitting ABOVE the calls it introduced --
     the reverse of the order the same turn ends in live, where finishTurn
     inserts the answer past the step.

     The conversation's lane only. A delegated lane never reaches this: `worked`
     above has already made a text that carried calls into narration, which is
     the same ordering question answered the other way round, for a surface
     whose live path is this function rather than finishTurn. */
  let held: { text: string; when: string | null; index: number } | null = null
  /* The turn number the workspace record files a change under, counted the way
     it counts them: one per user message with text
     (features/workspace/record.ts does exactly this, over these same
     messages). Two readers of one numbering rather than a number passed
     between them, because the pane's replay and this one are separate entry
     points on the same payload -- but that makes the rule itself the contract,
     so it is stated here and there in the same words.

     A delegated lane resumes its own count rather than starting over: it is
     painted a slice at a time, so counting from zero over each slice filed every
     poll's first turn under the same key as the last poll's. The conversation's
     lane is handed its whole list and genuinely starts at zero. */
  let turnNo = lane.main ? 0 : lane.agentTurn || 0
  /* The fold and the answer the turn was holding. */
  const closeTurn = (endAt: number): void => {
    foldClose(endAt)
    if (held) {
      const seg = answer(lane, held.text, held.when)
      mark(held.index, seg.id)
      held = null
    }
  }
  /* The products, last. Two call sites, and every turn reaches exactly one:
     the next question closes the turn before it, and the end of the payload
     closes the final one. Neither runs before the note a stop marker leaves,
     which is the order softStop appends them in live -- the note, then the
     products. */
  const closeProducts = (): void => { artifacts(lane, turnNo) }
  const legacyUnanswered = new Set<string>()
  messages.forEach((m, i) => {
    if (m.role === 'user' && !m.mid_turn) legacyUnanswered.clear()
    if (m.role === 'user' && (m.origin || m.delegated)) {
      /* A user entry the RUNTIME wrote, not a person typing. Two shapes:
         - `delegated` (a sub-agent / dag result re-entering): the full
           delivery identity. It opens a turn like a question does -- the turn
           bookkeeping below is the same -- and the row a live client draws
           from the boundary is drawn here off the same identity, so the two
           views agree.
         - `origin` alone (a cron reminder, a sentinel notice, a sub-agent
           announce an older server wrote): no run to open, so the row is the
           reader's own side of the turn with the origin on it -- plus, for a
           schedule, the two lines of its reminder that were written for a
           reader (`cronReminder`). No workspace turn opens: that bookkeeping
           belongs to the delegated shape. */
      sealTools()
      closeTurn(msOf(m.timestamp))
      const d = m.delegated
      if (d) {
        /* Close the PARENT's products before opening this turn -- the same
           moment a plain question would, so the two branches agree about
           which turn a file belongs to. */
        closeProducts()
        turnNo += 1
        turnAt = msOf(m.timestamp)
        const isDag = d.kind === 'dag'
        delivered(lane, {
          label: String(d.label || ''),
          isDag,
          runId: d.run_id,
          nodeId: d.node_id,
          agent: d.agent,
          at: turnAt,
          status: d.status,
          body: m.text || '',
          output: d.output,
          outputTruncated: d.output_truncated,
          open: () => {
            const src = source()
            if (isDag) src.openDagRun?.(String(d.run_id || d.label || ''))
            else src.openSpawn?.(String(d.node_id || ''))
          },
        })
      } else {
        foldClose(msOf(m.timestamp))
        /* Where the cron reminder's own turn starts. The delegated branch above
           moves the clock's anchor and this one did not, which nothing showed
           while both turns shared one fold -- the span was wrong but it was
           wrong on a header nobody could attribute. Now that the turn has a
           fold of its own, that header reads as ITS duration, so it has to be
           measured from here. `turnNo` stays put: the workspace-turn
           bookkeeping belongs to the delegated shape, as the note above says. */
        turnAt = msOf(m.timestamp)
        askAuto(lane, String(m.origin || ''), m.text || '', stamp(m.timestamp as string), msOf(m.timestamp))
      }
      return
    }
    if (m.role === 'user' && m.mid_turn && m.text && m.text.trim()) {
      /* Merged into the turn that was already running, so the turn it belongs
         to is the one being drawn: nothing is sealed, nothing folded, no
         products filed and no turn number spent. What a live client draws from
         `message.injected`, one bubble inside the turn.

         The open step is let go of rather than sealed, which is what the live
         arm does with its own: the work that follows the message belongs below
         it, and appending it to the step above would put the reader's
         correction after the calls it asked for. */
      const mid = askText(lane, m.text, stamp(m.timestamp as string), { midTurn: true, at: msOf(m.timestamp) })
      mark(i, mid.id)
      toolRun = null
      return
    }
    if (m.role === 'user' && m.text && m.text.trim()) {
      sealTools()
      closeTurn(msOf(m.timestamp))
      closeProducts()
      turnNo += 1
      turnAt = msOf(m.timestamp)
      const asked = askText(lane, m.text, stamp(m.timestamp as string), { at: msOf(m.timestamp) })
      mark(i, asked.id)
      return
    }
    if (m.role === 'assistant' && m.notice) {
      sealTools()
      closeTurn(msOf(m.timestamp))
      let detail = m.notice.detail || ''
      if (m.notice.kind === 'question_unanswered' && detail && legacyUnanswered.size) {
        detail = '\n' + detail + '\n'
        for (const question of legacyUnanswered) detail = detail.replace('\n' + question + '\n', '\n')
        detail = detail.trim()
        if (!detail) return
      }
      note(lane, t('gui.notice.' + (m.notice.kind || ''), undefined, m.notice.kind || ''),
        detail, { quiet: true })
      return
    }
    if (m.role === 'assistant' && m.silent) {
      /* The model's own silence marker: the row is kept because the model reads
         it next turn, and a reader is shown one quiet line in its place -- the
         one a live silent turn closes with (a marker after a message-tool reply
         is the exception, see SILENT_KIND). Its reasoning is the model's work
         and is drawn like any other step's, so the fold has the thought the live
         turn showed. */
      const thought = String(m.reasoning_content || '').trim()
      if (thought) {
        sealTools()
        toolRun = newStep(lane)
        toolRun.seg.hasThink = true
        toolRun.seg.think = thought
        toolRun.reveal()
        toolRun.thinkDone()
      }
      sealTools()
      closeTurn(msOf(m.timestamp))
      note(lane, t('gui.notice.' + SILENT_KIND, undefined, SILENT_KIND), '', { quiet: true })
      return
    }
    if (m.role === 'assistant' && m.turn_ended) {
      sealTools()
      closeTurn(msOf(m.timestamp))
      const stopped = m.turn_ended.status === 'cancelled'
      /* Same promise as the live stop, checked the same way: a replayed turn
         whose whole content is this marker has no output above to keep. */
      const halted = turnKept(lane) ? 'gui.halted' : 'gui.halted_bare'
      const full = stopped ? '' : (m.turn_ended.full_detail || '')
      note(lane, stopped ? t(halted) : failedTurnLabel(),
        stopped ? '' : (m.turn_ended.reason || ''), { quiet: stopped, ...(full ? { full } : {}) })
      return
    }
    if (m.role === 'assistant') {
      const thought = String(m.reasoning_content || '').trim()
      const text = String(m.text || '').trim()
      if (thought) {
        sealTools()
        toolRun = newStep(lane)
        toolRun.seg.hasThink = true
        toolRun.seg.think = thought
        toolRun.reveal()
        toolRun.thinkDone()
      }
      if (!text) return
      if (isFinal[i]) {
        sealTools()
        if ((m.tool_calls || []).length) {
          held = { text, when: stamp(m.timestamp as string), index: i }
          return
        }
        foldClose(msOf(m.timestamp))
        const said = answer(lane, text, stamp(m.timestamp as string))
        mark(i, said.id)
      } else if (thought && toolRun) {
        toolRun.setSay(text)
        mark(i, toolRun.seg.id)
      } else {
        sealTools()
        const st = newStep(lane)
        st.setSay(text)
        st.seal()
        mark(i, st.seg.id)
      }
      return
    }
    if (m.role === 'tool') {
      recordDelivery(lane, turnNo, m.metadata, m.tool_call_id)
      if (!toolRun) toolRun = newStep(lane)
      const hit = calls.get(String(m.tool_call_id || '')) || { name: '', args: null }
      const parts = callParts(hit.name || m.name || 'tool')
      const h = toolRun.tool(parts.name, hit.args || null, parts.display || null)
      /* Before `done`, which is when a spawn card first has anything to resolve:
         the server stamps the run's task id on the result row it wrote the
         sentence for, and it is the only thread a restored card has back to the
         record. */
      if (m.spawn_task_id && h.spawnTask) h.spawnTask(String(m.spawn_task_id))
      /* The stored result is the model's copy: inside its fence, and after it
         whatever note this system added for the model (a dispatch receipt's
         reply rules). The live preview is the raw result, so this one is the
         fence's content alone. */
      const result = src.clean(defence(String(m.text || '')))
      const isAskUser = actId(parts.name, hit.args).name === 'ask_user'
      let outcome = isAskUser ? readAskUserOutcome(m.metadata) : undefined
      const legacyDetail = isAskUser && !outcome ? legacyNotices.get(m) : undefined
      if (legacyDetail) {
        // An old result can mix an answer with a miss; the notice alone only
        // names the missed question, so read the result for whether any
        // question was answered.
        const answeredSome = /(?:^|\. )User answered: "/.test(result)
        for (const match of result.matchAll(/(?:^|\. )For "(.*?)": \(user did not answer;/gs)) {
          const question = match[1]!
          if (!legacyDetail.includes('\n' + question + '\n')) continue
          legacyUnanswered.add(question)
          outcome = answeredSome ? 'partial' : 'unanswered'
        }
      }
      const display = isAskUser && typeof m.metadata?.ask_user_preview === 'string' ? m.metadata.ask_user_preview : result
      const preview = display.split('\n').slice(0, 8).map((l) => l.slice(0, 160)).join('\n')
      const metadata = outcome ? { ask_user_outcome: outcome } : m.metadata
      h.done(!!outcome || src.okOf(m.name || '', preview), preview, m.duration_ms ?? 0, m.diff, undefined, metadata)
    }
  })
  sealTools()
  /* The last turn has no following question to close it. */
  closeTurn(0)
  closeProducts()
  /* Where the next slice of this stream picks the count up. */
  if (!lane.main) lane.agentTurn = turnNo
  else setWindow(lane, tailFrom(lane.segs, TAIL_TURNS), 0)
}

/* The composer bakes an "[attachments]" note plus "- path" bullets into the
   message; the reader gets chips instead. Parsed against both language
   variants, since history may have been written under the other one. */
/* A question as the reader asked it, with its files as chips.
 *
 * Both the live send and a replay come through here, and only one of them is
 * the text the composer built: a message that carried a picture comes back from
 * `session.resume` with the engine's own lines in it, written for the model.
 * Reading those as the question is what a reload used to show -- the note, the
 * paths and the engine's line, all as prose (src/lib/attachments.ts). */
export function askText(
  lane: Lane, text: string, when?: string | null, opts?: { midTurn?: boolean; at?: number } | null,
): AskData {
  const raw = String(text)
  const { body, atts } = readMessage(raw)
  const reply = lane.main ? quotedMessage(raw) : null
  return ask(lane, reply?.body ?? body, atts, when, {
    ...opts, quote: reply?.quote, imageSizes: atts.length ? runtimeImageSizes(raw) : undefined,
  })
}

/* ── the agent stage: a delegated run drawn with this same renderer ─────
   `agentDrawn` counts messages, not nodes: a poll appends what arrived since
   the last one and never touches what is on screen. */
function agentFlatCalls(ctx: { tool_calls?: unknown[]; messages?: HistoryMessage[] } | null): unknown[] {
  const calls = (ctx && ctx.tool_calls) || []
  const msgs = (ctx && ctx.messages) || []
  if (!calls.length || msgs.length > 2) return []
  if (msgs.some((m) => m && m.tool_calls && m.tool_calls.length)) return []
  return calls
}

function agentDidStep(lane: Lane, calls: unknown[]): void {
  const st = newStep(lane)
  calls.forEach((title) => {
    const parts = callParts(title)
    st.tool(parts.display ? parts.name : 'subagent_call', {}, parts.display || String(title)).done(true, '', 0)
  })
  st.seal()
}

/* The last fold of the turn the lane ends on, found the way `collapse` finds
   it: scanning stops at the turn's opening, so a final turn that produced no
   work answers null rather than the turn above it. A mid-turn question is the
   boundary only when work sits above it, which is `collapse`'s own rule. */
function lastTurnFold(lane: Lane): FoldData | null {
  let above = 0
  for (let i = lane.segs.length - 1; i >= 0; i -= 1) {
    const s = lane.segs[i] as Seg
    if (s.kind === 'fold') return s
    if (s.kind === 'step') { above += 1; continue }
    if (s.kind === 'ask' && s.midTurn) { if (above) return null; continue }
    if (s.kind === 'ask' || s.kind === 'sdlv') return null
  }
  return null
}

/* How many turns the lane holds. A typed question or a delegated result opens
   one; a mid-turn injection joins the turn under way, which is the boundary
   `collapse` draws too. */
function turnCount(lane: Lane): number {
  return lane.segs.filter(opens).length
}

/* When the lane's last turn opened, from its own opening row's stamp. */
function lastTurnOpening(lane: Lane): number {
  for (let i = lane.segs.length - 1; i >= 0; i -= 1) {
    const s = lane.segs[i] as Seg
    if (opens(s)) return s.at || 0
  }
  return 0
}

/* The fold the history read just closed carries no clock; the record's own
   start and end are the truer span for a delegated run anyway. The ctx clock is
   the RECORD's, though, so only a one-turn record takes it: a longer history's
   earlier folds keep their own spans and the last one would otherwise claim the
   record's whole life for a single turn. */
function agentFoldTime(lane: Lane, ctx: { started_at?: string | number; ended_at?: string | number }): void {
  const fold = lastTurnFold(lane)
  if (!fold) return
  if (turnCount(lane) > 1) return
  const from = msOfTime(ctx && ctx.started_at)
  const to = msOfTime(ctx && ctx.ended_at)
  if (!from || !to || to <= from) return
  const time = durText(to - from)
  if (fold.time === time) return
  fold.time = time
  bump(lane, fold)
}

/* The origin a delegated record's first message is drawn under, when the pane
   says the record opens with its parent's brief. Client-side only: the wire's
   origins are the runtime's own (`cron`, `heartbeat`, ...). */
const DISPATCH = 'dispatch'

/* The record with its opening brief marked as one. Only a plain user message
   qualifies -- an entry that already says where it came from keeps saying it --
   and only the first: a later user message in the same record is the reader's,
   typed into the direct chat. A copy, so the caller's snapshot is untouched. */
function markDispatch(msgs: HistoryMessage[], on: boolean): HistoryMessage[] {
  const first = msgs[0]
  if (!on || !first || first.role !== 'user' || first.origin || first.delegated) return msgs
  return [{ ...first, origin: DISPATCH }, ...msgs.slice(1)]
}

/* The call in this lane that started the run a delivered result came back from:
   the graph call bound to its run id, or the spawn whose record id it is. What
   the row says about who ran it and how long it took is read off this. Null
   when the conversation holds no such call -- a branched conversation replays
   its parent's results, whose calls are in the parent. */
export function callOfDelivery(lane: Lane, seg: DeliveredData): CallData | null {
  for (const s of lane.segs) {
    const steps = s.kind === 'step' ? [s] : s.kind === 'fold' ? s.steps : []
    for (const st of steps) {
      for (const c of st.calls) {
        if (seg.isDag && c.kind === 'dag' && seg.runId && c.runId === seg.runId) return c
        if (!seg.isDag && c.kind === 'spawn' && seg.nodeId
          && (c.spawnId === seg.nodeId || String(c.args.node_id || '') === seg.nodeId)) return c
      }
    }
  }
  return null
}

/* Which mark a named agent wears, for the row its result comes back as. A call
   names its agent by the name it was dispatched under, and only the roster says
   which package is behind that name -- the lookup the agents list makes, for
   the reason AgentMark keys on a preset rather than on a name. Read once and
   kept until a reload: the roster changes when someone adds an agent, not
   while a conversation is being read. */
export interface AgentBrand { preset: string | null; own: boolean }

let brands: Map<string, AgentBrand> | null = null
let brandsAsked = false
let brandsV = 0
const brandListeners = new Set<() => void>()

export function brandOf(name: string): AgentBrand | null {
  if (!brands && !brandsAsked) askBrands()
  return (brands && brands.get(name)) || null
}

/* The mark each named agent wears, from the roster rows that say which package
   is behind the name. `own` is the server's semantic answer and the only flag a
   shipped product registered as a plain config row carries; the provenance
   flags stay for a server that predates it. */
export function brandsFrom(
  rows: ReadonlyArray<{ name: string; preset?: string; builtin?: boolean; vendored?: boolean; own?: boolean }>,
): Map<string, AgentBrand> {
  return new Map(rows.map((r) => [r.name, { preset: r.preset ?? null, own: !!(r.own || r.builtin || r.vendored) }]))
}

function askBrands(): void {
  const roster = sources.subagents?.roster
  if (!roster) return
  brandsAsked = true
  roster()
    .then((rows: SubagentRow[]) => {
      brands = brandsFrom(rows)
      brandsV += 1
      brandListeners.forEach((fn) => fn())
    })
    /* Asked again on the next row that wants a mark: a roster that failed once
       is not a roster with nobody in it. */
    .catch(() => { brandsAsked = false })
}

export function subscribeBrands(fn: () => void): () => void {
  brandListeners.add(fn)
  return () => { brandListeners.delete(fn) }
}

export const brandsVersion = (): number => brandsV

export interface AgentCtxLike extends StageCtx {
  tool_calls?: unknown[]
}

/* The rows a redraw replaces keep the identity the reader is looking at.

   A run in flight is redrawn from its newest committed row on every poll: the
   provisional rows are thrown away and drawn again from the messages, and
   `history` mints every row it draws a fresh id. The views key on that id, so
   the same sentence came back as a new element -- measured against the shipped
   renderer, the answer row was a different node after every poll of a growing
   answer (`answer#84 -> #94 -> #104`), and a row's `.in` runs its entrance
   animation on mount. On screen that is the last paragraph fading in again
   every two seconds for as long as the model is writing -- and, with a
   delegated fold born open, every step inside it too, on every new call. The
   store-level guard in the subagents island only refuses a poll whose snapshot
   did not change; a snapshot that grew by one token still came through here.

   Read by position, the way `readToggles` is: the redraw walks the same
   messages, so a row that was there keeps its place and new rows only follow.
   Adopted only where the kind agrees. A line the model said can stop being the
   turn's answer and become narration inside a fold when a call follows it, and
   that IS a different row -- one that should arrive as one. */
function adoptIdentity(prev: Seg[], next: Seg[]): void {
  next.forEach((seg, i) => {
    const old = prev[i]
    if (!old || old.kind !== seg.kind) return
    seg.id = old.id
    if (seg.kind === 'fold' && old.kind === 'fold') adoptStepIdentity(old.steps, seg.steps)
    if (seg.kind === 'step' && old.kind === 'step') adoptCallIdentity(old, seg)
  })
}

function adoptStepIdentity(prev: StepData[], next: StepData[]): void {
  next.forEach((st, i) => {
    const old = prev[i]
    if (!old) return
    st.id = old.id
    adoptCallIdentity(old, st)
  })
}

/* A call row is keyed on its own id inside the step. Matched on what it is as
   well as where it is: two calls at the same index with different names are a
   redraw that reordered the work, not one call growing. */
function adoptCallIdentity(prev: StepData, next: StepData): void {
  next.calls.forEach((c, i) => {
    const old = prev.calls[i]
    if (old && old.kind === c.kind && old.name === c.name) c.id = old.id
  })
}

/* What the reader opened on the rows a poll is about to redraw. The provisional
   rows are thrown away and drawn again from the messages, so a fold opened while
   its run was still going closed again on the next poll. Read by position and
   written back by position: the redraw walks the same messages, so an existing
   row keeps its place and new rows only follow. Only the reader's own choices
   travel -- a thought's live open/close is the step's, and is left to it. */
interface FoldToggles { open: boolean; auto: boolean; steps: Array<{ think: boolean | null; work: boolean | null; calls: boolean[] }> }

function readToggles(lane: Lane): FoldToggles[] {
  return lane.segs.flatMap((s) => (s.kind !== 'fold' ? [] : [{
    open: s.open,
    /* Carried so a fold the reader took over stays over when the provisional
       tail is redrawn as a new object: the runtime shuts the folds nobody
       touched, and `auto` is how it knows. */
    auto: s.auto,
    steps: s.steps.map((st) => ({
      think: st.thinkPinned ? st.thinkOpen : null,
      work: st.wkPinned ? st.wkOpen : null,
      calls: st.calls.map((c) => c.open),
    })),
  }]))
}

function writeToggles(lane: Lane, saved: FoldToggles[]): void {
  const folds = lane.segs.filter((s): s is FoldData => s.kind === 'fold')
  saved.forEach((t, i) => {
    const f = folds[i]
    if (!f) return
    f.open = t.open
    f.auto = t.auto
    t.steps.forEach((ts, j) => {
      const st = f.steps[j]
      if (!st) return
      if (ts.think != null) { st.thinkPinned = true; st.thinkOpen = ts.think }
      if (ts.work != null) { st.wkPinned = true; st.wkOpen = ts.work }
      ts.calls.forEach((o, k) => { const c = st.calls[k]; if (c) c.open = o })
      bump(lane, st)
    })
    bump(lane, f)
  })
}

export function agentPaintLane(lane: Lane, r: AgentCtxLike | null, opts?: StageOpts | null): void {
  const msgs = markDispatch((r && r.messages) || [], !!(opts && opts.dispatch))
  const running = !!(r && r.status === 'run')
  const key = (opts && opts.key) || ''
  /* The pane asks for a settled record's work to fold shut. While the run is
     still going its work is what the reader is watching, so the ask binds only
     once the record has settled. */
  lane.agentShut = !!(opts && opts.shut) && !running
  if (opts && opts.reset) lane.agentKey = null
  const fresh = lane.agentKey !== key
  /* A lane the next node takes over says nothing about this one's run. */
  const wasRunning = !fresh && lane.running
  if (fresh) {
    lane.segs = []
    lane.agentKey = key
    lane.agentDrawn = 0
    lane.agentHold = null
    lane.agentTurn = 0
    lane.epoch += 1
  }
  /* An answer still being written is redrawn rather than appended: it is the
     one message a later read can replace, and only an assistant message -- the
     user prompt is never rewritten and for most of a run it is the only
     message there is.

     Drawn, not withheld. It used to be skipped until the record called itself
     settled, which made the whole answer depend on a status this stage does not
     own: a node whose list row had aged out, or whose last turn was still
     flagged live, kept saying "working" forever and its answer -- written,
     complete, sitting in the record -- was never drawn at all. */
  const said = (m: HistoryMessage | undefined): boolean =>
    !!m && m.role === 'assistant' && !m.turn_ended && !m.notice && !!m.text && !!m.text.trim()
  /* Where the certain part of this snapshot ends. While the run is going, the
     last thing the model said is not yet known to be the turn's answer -- the
     next round can make it narration -- and neither is what follows it, so the
     hold starts there rather than at the last message. Snapshots do not always
     end on an assistant row: the runtime records a tool result as soon as it
     has one, before the next model round, and a slice that ends there used to
     commit the narration above it as a finished answer, which the next round's
     real answer then stood beside. Nothing said means nothing at risk. */
  let commit = msgs.length
  if (running) {
    for (let i = msgs.length - 1; i >= 0; i -= 1) {
      /* Only this turn's own words are unsettled. A pane that stays open across
         turns hands over the whole conversation each poll, so a search that ran
         past the question would pick the PREVIOUS turn's answer the moment a
         second question arrived and nothing had been said yet -- and redraw
         that answer, and the new question, under the rows already on screen. */
      const m = msgs[i] as HistoryMessage | undefined
      if (m && m.role === 'user' && m.text && m.text.trim()) break
      if (said(m)) { commit = i; break }
    }
  }
  /* And never behind what is already committed: those rows are on screen, and
     a hold that started before them would draw them a second time. */
  if (commit < lane.agentDrawn) commit = lane.agentDrawn
  const hold = lane.agentHold
  const toggles = hold ? readToggles(lane) : null
  /* The rows the previous paint drew provisionally, read before the restore
     below throws them away: every segment past the committed prefix, and the
     steps it appended into the committed folds. `adoptIdentity` hands their ids
     to the rows drawn in their place once this paint is done. */
  const redrawn = hold ? lane.segs.slice(hold.segs.length) : []
  const drawnAt = hold ? hold.segs.length : 0
  const heldSteps = hold ? hold.folds.map(({ steps }) => steps.length) : []
  const appended = hold ? hold.folds.map(({ fold }, i) => fold.steps.slice(heldSteps[i])) : []
  /* Whatever the previous paint drew provisionally goes first, so the answer
     grows in place instead of stacking one copy per poll. */
  if (hold) {
    lane.segs = hold.segs
    hold.folds.forEach(({ fold, steps, time }) => {
      fold.steps = steps
      fold.time = time
      bump(lane, fold)
    })
    lane.agentHold = null
  }
  const tail = msgs.slice(lane.agentDrawn, commit)
  const did = fresh && r ? agentFlatCalls(r) : []
  if (tail.length || did.length) {
    const after = msgs.slice(commit)
    if (did.length) {
      history(lane, tail.filter((m) => m && m.role === 'user'), after)
      agentDidStep(lane, did)
      history(lane, tail.filter((m) => !(m && m.role === 'user')), after)
    } else {
      history(lane, tail, after)
    }
    lane.agentDrawn = commit
  }
  if (commit < msgs.length) {
    lane.agentHold = {
      segs: lane.segs.slice(),
      folds: lane.segs.flatMap((s) => (s.kind === 'fold' ? [{ fold: s, steps: s.steps.slice(), time: s.time }] : [])),
    }
    history(lane, msgs.slice(commit))
  }
  if (hold) {
    adoptIdentity(redrawn, lane.segs.slice(drawnAt))
    hold.folds.forEach(({ fold }, i) => adoptStepIdentity(appended[i] || [], fold.steps.slice(heldSteps[i])))
  }
  if (toggles) writeToggles(lane, toggles)
  /* The record's own clock, for the fold this paint closed or extended. Set on
     every paint so a record whose last paint brought nothing new (a run ending
     on a tool result) still gets its settled span; the helper returns without a
     bump when the value has not moved, so a poll does not redraw the fold. */
  if (r) agentFoldTime(lane, r)
  lane.running = running
  /* Which fold is the live one: the lane's last turn, not every turn it holds.
     A direct-chat history spans many turns, and only the one still going wears
     the state word and the clock. */
  lane.liveFold = running ? (lastTurnFold(lane)?.id ?? 0) : 0
  /* The live clock's anchor. On a one-turn record it is the record's own start,
     the same span the settled fold shows; on a longer history it is the live
     turn's opening, because the record's start belongs to an earlier turn. */
  const recordStart = msOfTime(r && r.started_at)
  const openedAt = lastTurnOpening(lane)
  lane.agentStart = turnCount(lane) > 1 ? (openedAt || recordStart) : (recordStart || openedAt)
  /* A fold born open because the run was going shuts when it settles, the same
     rule a record born settled gets. `shutAutoFolds` leaves a fold the reader
     touched and one carrying a delegation or a long message. A record ending on
     an unstaged tool result has no provisional tail for the next paint to
     redraw, so this is what shuts the fold it kept. */
  if (opts && opts.shut && wasRunning && !running) shutAutoFolds(lane, null)
  lane.empty = (opts && opts.empty) || t('gui.ws.agents_none')
  bumpList(lane)
}

/* ── answer actions ────────────────────────────────────────────────────── */

export function copyText(text: string): void {
  if (typeof navigator !== 'undefined' && navigator.clipboard) void navigator.clipboard.writeText(text)
}

export function branchOf(lane: Lane): ((text: string) => void) | null {
  if (!lane.main || readingImported()) return null
  try { return source().branch || null } catch { return null }
}

export function openDagRun(runId: string): void {
  if (readingImported()) { toast(t('gui.sess.imported_unavailable')); return }
  try { source().openDagRun?.(runId) } catch { /* no opener wired */ }
}

export function openSpawn(nodeId: string): void {
  if (readingImported()) { toast(t('gui.sess.imported_unavailable')); return }
  const src = source()
  if (src.openSpawn) { src.openSpawn(nodeId); return }
  pane().show('agents')
}

/* Test seam. */
export function _resetForTests(): void {
  /* The delivery registry too. It was never cleared here: the unconditional
     `deliveries.reset()` at the top of `history()` happened to wipe the previous
     case's rows, so every test that painted a transcript started clean by
     accident. Scoping that reset to the conversation took the accident away and
     the leak showed up as a count that was one too high -- in a case that passes
     on its own and fails in the file. Cleared deliberately now. */
  deliveries.reset()
  lanes.clear()
  dagLive.clear()
  dagByCall.clear()
  spawnByCall.clear()
  spawnEarly.clear()
  spawnRoster = null
  dagEarly.clear()
  dagPending = null
  segId = 0
  brands = null
  brandsAsked = false
}
