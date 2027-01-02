/* The transcript's segment model. A lane is one transcript surface (the main
 * stage, or one agent stage pane); its content is a list of segments, and a
 * turn reads as: an ask, then steps (thought, narration, calls), then the
 * answer -- with the steps folding behind one line once the answer lands.
 *
 * A delegated pane reads the same model with two differences, both in
 * `collapse` and `history`: its fold is born open, because that pane IS one
 * sub-agent's work; and only a text nothing follows becomes the answer, so a
 * line said on the way stays a step where it was said rather than being lifted
 * past the fold.
 */

import type { ImageSize } from '../../lib/attachments'
import type { Quote } from '../../lib/quote'
import type { SnapshotRow } from '../dag/nodes'
import type { DagNode } from '../dag/types'

export interface Hunk {
  add: number
  del: number
  rows: Array<[string, string | string[], (number | null)?, (number | null)?]>
}

export type CallKind = 'plain' | 'spawn' | 'dag'

/* What `dag.get` answers, as much of it as the transcript reads. */
export interface DagRunLike {
  files?: SnapshotRow[]
  task_summary?: string
}

/* What `subagent.context` answers. `messages` is the same wire shape
   `session.resume` returns -- which is the whole point of that shape: one
   renderer draws a delegated run's conversation and a session's, so the two
   cannot drift. */
/* One row of `subagent.list`. Only the fields a card reads: the row also carries
   the clocks and the token cost, which are the panel's business. */
export interface SpawnListRow {
  agent?: string | null
  /* ISO here, where the event sends ms. Both name the run's own clock. */
  started_at?: string | null
  ended_at?: string | null
  id?: string
  instance?: string | null
  kind?: string
  label?: string
  status?: string
}

/* One `subagent.status` frame, as the live layer forwards it. The fields this
   card reads, not the whole wire shape: `task_id`, `started_at` and `ended_at`
   are the live-agents strip's business, and the card has its own clock. */
export interface SubagentStatusLike {
  agent?: string
  call_id?: string | null
  /* The RUN's own clock, in ms. Present from `running` onward and on the terminal
     frame; the tool row's clock measures the dispatch, not the work. */
  started_at?: number | null
  ended_at?: number | null
  instance?: string | null
  label?: string
  status?: string
  tool_call_id?: string | null
}

export type AskUserOutcome = 'unanswered' | 'timed_out' | 'partial'

export interface CallData {
  v: number
  id: number
  kind: CallKind
  name: string
  args: Record<string, unknown>
  via: boolean
  srv: string | null
  display: string
  label: string
  rowLabel: string
  done: boolean
  ok: boolean
  ms: number
  res: string
  askUserOutcome?: AskUserOutcome
  truncated: boolean
  hunk: Hunk | null
  open: boolean
  /* spawn / dag cards */
  t0: number
  /* Who the run is and what it was asked, from `subagent.status` rather than
     from the model's own arguments. The event is the authority: the caller may
     omit `instance` and have one minted for it, and the header has to name the
     handle that was actually used. All three land on the `pending` frame, before
     any record exists. */
  spawnAgent: string
  spawnInstance: string
  spawnLabel: string
  /* The run's own lifecycle word, which is not the tool call's. A spawn returns
     when the work is *dispatched*, so the tool row is `done` while the run is
     still going -- reading `done` as "the sub-agent finished" is what made a
     finished-looking card sit on a live run. */
  spawnStatus: string
  /* The record id `subagent.context` reads. Empty until the run reports
     `running`, which is when its record is opened. */
  spawnId: string
  /* The manager's task id, which is what a RESTORED card has instead of a record
     id: a record's directory is `<stamp>-<task_id>`, so one `subagent.list` read
     turns this into `spawnId`. Empty on a live card, which never needs it. */
  spawnTaskId: string
  /* Whether that list read has been made for this card. Once, like the dag
     card's `asked`: the answer cannot change for a settled run. */
  spawnAsked: boolean
  /* The RUN's own clock, in ms since the epoch, from whichever source named it.
     Not the tool call's: a spawn returns when the work is dispatched, so `ms` is
     near zero on every spawn card and reading it printed an elapsed 0.0s over a
     run that had taken eight seconds. Zero means unknown. */
  spawnT0: number
  spawnT1: number
  runId: string | null
  /* What the graph was dispatched for. On the arguments for a model-composed
     graph, and only from `dag.get` for a playbook load, whose arguments name
     the playbook and not the graph it assembles. */
  runTitle: string
  /* The graph, in the shape features/dag holds it -- not a reduction of it. The
     card used to keep four fields per node (id, agent, handle, status) and there
     was nowhere for the rest to go: the dependencies that make it a graph, and
     the template and inputs that say what each step was asked. */
  nodes: DagNode[]
  /* Whether the run has an identity, which is what makes a node openable. A node
     that looked like a door before its run_id was known opened nothing. */
  live: boolean
  /* Set once `dag.run_replanned` names a successor for this card's run -- the
     graph was not abandoned, a decision swapped its remaining nodes into a
     fresh run instead. Only that event sets it: a reload's `dag.get` carries
     no such field, so a card restored from history never has one. */
  replannedInto?: string
  /* Set once `dag.run_completed` has been seen for this card's run: the graph is
     over, whatever the nodes this side heard about happen to say. The event
     carries per-node file rows and legitimately carries none -- a run closed by
     a backend error or a cancel has no manifest (raven/rpc/spine.py) -- so the
     nodes it leaves behind can still read `pending`. Recorded rather than
     inferred from them, because "the run ended" is exactly what they cannot
     say. A card restored from history has no such event; `dag.get` gives it the
     real statuses instead. */
  graphClosed?: boolean
  /* Set once a `dag.get` has been asked for, so a card whose arguments carried no
     graph asks once rather than on every re-render. */
  asked: boolean
  /* The provider's id for this tool call, which is what a dag run names itself
     the child of. The card is bound to its run through this rather than through
     "the newest dag card that has no run yet": the run announces itself on a
     side channel that is not ordered against the tool events, so the guess was
     wrong exactly when two things raced -- and a card that lost the race then
     took no update for the rest of the run. Empty for a card restored from
     history, whose events are long gone and which binds through its result. */
  callId: string
}

export interface StepData {
  v: number
  id: number
  kind: 'step'
  think: string
  thinkLive: boolean
  /* When the live thought opened, and how long it ran once it closed. Kept on
     the step so the row can print `Thinking… (5s)` while it grows and
     `Thought for 12s` after it stops; a thought restored from history never
     opened live, so both stay zero and the row keeps its bare label. */
  thinkT0: number
  thinkMs: number
  thinkOpen: boolean
  thinkPinned: boolean
  thinkShown: boolean
  say: string
  sayCaret: boolean
  hasSay: boolean
  hasThink: boolean
  hasQA: boolean
  failed: boolean
  calls: CallData[]
  wkOpen: boolean
  wkPinned: boolean
  merged: boolean
  /* Drawn loose while its turn streamed, then moved into the turn's fold. The
     move re-parents the row, so it mounts again; a row already on screen must
     not replay the arrival animation when it does. */
  seen?: boolean
}

export interface AskData {
  v: number
  id: number
  kind: 'ask'
  /* What opened this turn, when the runtime opened it rather than a person.
     `origin` is the wire's (`cron`, `sentinel`, `heartbeat`, `subagent`) and
     `note` is what that origin says about itself where it says anything -- a
     schedule's own description of when it was set. Absent on a turn somebody
     typed, which is every other one. */
  auto?: { origin: string; note: string }
  /* A message merged into the turn that was already running, so this bubble
     sits INSIDE a turn instead of opening one. Every scan that walks back to
     find where a turn began reads it -- see collapse() and foldRuns(). */
  midTurn?: boolean
  body: string
  quote?: Quote
  atts: string[]
  imageSizes?: ReadonlyMap<string, ImageSize>
  when: string
  /* When it was said, in epoch ms: what the date line between two questions
     far apart is measured from. 0 when the entry carried no usable stamp. */
  at: number
  /* The turn it opened, by the id that turn's `message.start` named: set on a
     bubble drawn on this page, absent on one read back from history, whose
     stored entry carries no id. */
  turnId?: string
  expanded: boolean
  clipped: boolean
  clipOpen: boolean
  /* Read as markdown rather than as typed text: a dispatch is a brief its
     parent wrote in markdown, and nobody typed it into the composer. */
  md?: boolean
}

export interface AnswerData {
  v: number
  id: number
  kind: 'answer'
  text: string
  when: string
  /* demo typing effect: characters shown so far; null once settled */
  shown: number | null
  /* Lifted out of the streamed step when its turn lands. The text was already
     on screen, so its new element must not play the arrival animation; a
     replayed or typed answer arrives without this marker. */
  promoted?: boolean
}

export interface NoteData {
  v: number
  id: number
  kind: 'note'
  label: string
  detail: string
  /* The account at length when the runner kept more than `detail` says; empty otherwise. */
  full: string
  quiet: boolean
  retry: (() => void) | null
}

export interface QaData {
  v: number
  id: number
  kind: 'qa'
  q: string
  a: string
  skipped: boolean
  open: boolean
}

export interface StatusData {
  v: number
  id: number
  kind: 'status'
  text: string
}

export interface DeliveredData {
  v: number
  id: number
  kind: 'sdlv'
  /* When the result re-entered, in epoch ms: the stored entry's stamp, or this
     page's clock for one drawn live. The turn it opens is found by it -- a
     task board step keyed by that turn names it the way it names a question's. */
  at: number
  /* The turn it opened, by the id its `turn.started` named; absent on a row
     read back from history, as on a question. */
  turnId?: string
  label: string
  isDag: boolean
  /* Which run came back: the graph's run id, or the spawn's record id (a node
     report carries both). The row reads who ran it and how it went off the call
     in this conversation that started it, found by these. */
  runId: string
  nodeId: string
  /* Who sent it, when the server says so. Only an unprompted report does: it
     answers no call, so there is no run to read the sender off. Empty otherwise. */
  agent: string
  status: 'ok' | 'error' | 'exception' | 'notice' | 'cancelled'
  open: () => void
  /* What was delivered, as a reader may read it: the text from inside the
     untrusted fence, with the fence and the framing the model was given left
     out. Empty when the delivery carried none -- and then the row has no fold,
     which is also what an older session's stored entry gives. A dag node's
     report is the exception: what the node itself returned, when the server
     sent it, rather than the brief inside the fence, which is addressed to the
     model. */
  body: string
  /* That `body` is a node's own output rather than the injected text. */
  said: boolean
  outputTruncated: boolean
  /* Whether that fold is open. */
  shown: boolean
}

export interface ArtsData {
  v: number
  id: number
  kind: 'arts'
  /* Which turn's products these are. The list is READ from the source at
     render time rather than copied in here: the workspace record is rebuilt
     from history on a reload, and a copy taken while the turn was live would
     then disagree with it. */
  turn: number
  deliveriesOpen: boolean
}

export interface FoldData {
  v: number
  id: number
  kind: 'fold'
  time: string | null
  open: boolean
  /* The runtime still owns this fold's open state, so it may open or shut it
     as the turn's content changes (see `shutAutoFolds` and `collapse`). A fold
     the reader has touched is theirs from then on: `toggleFold` clears this,
     and nothing moves it afterwards. */
  auto: boolean
  steps: StepData[]
}

export interface AgentHold {
  segs: Seg[]
  folds: Array<{ fold: FoldData; steps: StepData[]; time: string | null }>
}

export type Seg =
  | AskData | StepData | AnswerData | NoteData | QaData | StatusData | DeliveredData
  | ArtsData | FoldData

export interface Lane {
  key: string
  main: boolean
  epoch: number
  listV: number
  /* bumps on every append that asks the view to scroll down */
  scrollReq: number
  segs: Seg[]
  /* The Lane Window (laneWindow.ts): the opening segment the stage draws from
     (0: the start of the lane), and the one it stops before (0: the tail). */
  winFrom: number
  winTo: number
  /* The wire message index (as `session.resume` returned it) of the last
     history read, mapped to the segment that drew it. A search hit names a
     stored message; this is how the stage finds the row to reveal. Only a main
     lane's history read fills it. */
  hist?: Map<number, number>
  /* The messages `hist` was built from. A search scans the file before the
     reader's current resume, so a repaired tool row can shift its raw index;
     the stored timestamp and role resolve that hit against this payload. */
  histRows?: HistoryMessage[]
  listeners: Set<() => void>
  /* streaming say buffer for the open step, flushed once per frame */
  pend: string
  pendStep: StepData | null
  flush: { t: number; timer: boolean } | null
  /* agent stage bookkeeping: messages already drawn, running glyph */
  agentKey: string | null
  agentDrawn: number
  /* How many turns of this delegated stream have been painted. A delegated lane
     is painted a slice at a time, and each slice's turns are counted from where
     the last one stopped: `history` counts from zero over what it is given, so a
     lane that only ever sees the newly appended rows would number every poll's
     turns from one and file each turn's deliveries under the previous turn's
     key. The conversation's own lane is handed its whole list and starts at zero
     every time, which is why this is not on that path. */
  agentTurn: number
  /* The segments as they stood before the last paint's provisional draw,
     put back before the next one. A snapshot rather than a count: the
     provisional steps get folded into a fold that already exists, which a
     truncation by length never reached; null means nothing is provisional. */
  agentHold: AgentHold | null
  /* Whether a delegated record's settled work folds shut. The direct chat keeps
     its steps open; the task pane asks for the conversation's own default. */
  agentShut: boolean
  /* When this lane's run started, in epoch ms (0 when unknown). The fold's live
     clock counts from it while the run is going. */
  agentStart: number
  /* The id of the fold the lane's last turn closed while that turn is still
     running, or 0. A lane holds a multi-turn history, so the lane-wide `running`
     says nothing about a fold belonging to an earlier turn. */
  liveFold: number
  running: boolean
  empty: string
}

/* What a caller gets back from newStep()/tool(): a handle that drives the
   store, so the session pipeline never touches the DOM. */
export interface CallHandle {
  done(
    ok: boolean, res: unknown, ms: number, diff?: string | string[] | null, truncated?: boolean,
    metadata?: Record<string, unknown> | null,
  ): void
  /* The run a restored spawn call started, from the `spawn_task_id` the server
     stamped on its result row. A live card learns its run from
     `subagent.status`; a restored one saw none of those frames, and this is the
     only thread back to the record -- the same one ui-tui pulls on. */
  spawnTask?(taskId: string): void
}

export interface StepHandle {
  seg: StepData
  hasThink: boolean
  hasSay: boolean
  hasQA: boolean
  failed: boolean
  thinkAppend(text: string): void
  reveal(): void
  thinkDone(): void
  setThinkOpen(open: boolean): void
  setSay(text: string): void
  sayDelta(text: string): void
  /* Take back `shown`, what the server says the reply it read as the silence
     marker had already streamed (a think block it inlined ahead of the marker):
     that reply is not an answer. Only that suffix of the step's prose goes, so
     narration before it stays, as a reload draws it. A step left with nothing
     else on it is removed. */
  dropReply(shown: string): void
  tool(name: string, args: unknown, display?: string | null, callId?: string | null): CallHandle
  seal(): void
}

export interface NoteHandle {
  set(label: string, detail: string): void
  remove(): void
  readonly title: string
}

/* The history messages session.resume hands over. */
export interface HistoryMessage {
  role: string
  /* The run a spawn call started, stamped by the server onto the result row
     whose sentence names it (`session.resume`). Absent on every other tool, and
     on a spawn refused before it ran. What a restored card resolves itself by --
     it saw no `subagent.status` and has no record id without this. */
  spawn_task_id?: string
  text?: string
  name?: string
  timestamp?: string | number
  tool_call_id?: string
  tool_calls?: Array<{ id?: string; name?: string; arguments?: string }>
  reasoning_content?: string
  reasoning_ms?: number
  duration_ms?: number
  diff?: string | string[]
  metadata?: Record<string, unknown>
  notice?: { kind?: string; detail?: string }
  origin?: string
  turn_ended?: { status?: string; reason?: string; full_detail?: string }
  /* Present on a USER entry the runtime wrote: a delegated run's result coming
     back. The model reads `text`, a reader must not -- see the note on the
     delivery branch in history(). */
  delegated?: {
    kind?: string; label?: string; status?: string; run_id?: string; node_id?: string; output?: string; output_truncated?: boolean | null
    agent?: string
  }
  /* Set on a user entry the runtime merged into a turn already running. It is
     drawn inside that turn -- see the mid-turn branch in history(). */
  mid_turn?: boolean
  /* Set on an assistant entry that is the model's own silence marker: `text` is
     the marker, never an answer. It is drawn as one quiet line -- see the silent
     branch in history(). */
  silent?: boolean
}

/* What a stage painter is handed: a record's messages, and the clock its fold
   reads. Times are epoch milliseconds or an ISO string, whichever the pane
   holds -- a task node carries the first, a spawn record the second. */
export interface StageCtx {
  status?: string
  messages?: HistoryMessage[]
  started_at?: string | number
  ended_at?: string | number
}

/* The pull half of the seam. Event pushes arrive through this island's own
   verbs, which the session pipeline calls directly (features/transcript/mount). */
export interface TranscriptSource {
  clean(text: unknown): string
  okOf(name: string, preview: string): boolean
  branch?: (text: string) => void
  quote?: (lane: Lane, answer: AnswerData, selection?: string) => void
  revealQuote?: (quote: Quote) => void
  /* `dag.get`'s own `run.files` rows, unreduced. They were being mapped down to
     four fields on the way in, which is why a restored card could never show a
     dependency or a prompt: the adapter (features/dag/nodes.ts) reads the wire
     shape, so this seam does not need to know which fields matter. */
  /* The whole run, not its rows. It was `dagRows` and answered `run.files`,
     which is why the card could name every node and never the graph: a field
     this seam did not return was a field no card could draw. */
  dagRun?: (runId: string) => Promise<DagRunLike>
  /* Every delegated call this conversation made, as `subagent.list` answers it.
     Read to find the record a restored card's run wrote -- once per
     conversation, not once per card. */
  spawnList?: () => Promise<SpawnListRow[]>
  /* Open a spawn's task pane by its record id -- the call's `node_id`, which
     the card's arguments and the wire's `delegated` payload both carry. */
  openSpawn?: (nodeId: string) => void
  /* Open the run's task pane on the desk. Both the delivered row and the
     card's own task cell go through this one verb, so the replayed row opens
     the same place the live one does. */
  openDagRun?: (runId: string) => void
  /* Paints one delegated run's record into a box with this island's renderer --
     the conversation's own cards, folds and rows -- so a sibling that shows a
     run's record (features/tasks) draws it the way the conversation draws its
     own rather than keeping a second renderer that drifts from this one. */
  stagePaint?: (box: HTMLElement, ctx: StageCtx | null, opts?: StageOpts | null) => void
}

/* How a delegated record is painted. `key` names the record (a different key
   starts the box over), `empty` is what an empty record says, `reset` forces a
   fresh paint. `dispatch` draws the record's first message as the task its
   parent sent rather than as something the reader typed, and `shut` folds the
   work of a settled turn behind its one line, the conversation's own default. */
export interface StageOpts {
  key?: string
  empty?: string
  reset?: boolean
  dispatch?: boolean
  shut?: boolean
}
