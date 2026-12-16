/* What one task of a conversation is, as the panel holds it.
 *
 * A task is every unit of delegated work the session started: a spawned
 * subagent, or a `run_subagent_dag` graph (a playbook run is one of those).
 * The wire shapes are `tasks.list`'s own contract types, re-exported here
 * rather than hand-maintained -- see rpc-schema/openrpc.json's `TaskRow` /
 * `TaskNode`; the design is docs/specs/2026-09-18-desk-tasks-list-design.md.
 */

import type {
  DagNodeUpdatedEvent,
  DagRunCompletedEvent,
  DagRunReplannedEvent,
  DagRunStartedEvent,
  SubagentRow,
  SubagentStatusEvent,
  TaskCounts,
  TaskFile,
  TaskKind,
  TaskNode,
  TaskReplan,
  TaskRow,
  TaskStatus,
  TasksListParams,
  TasksListResult,
  TaskBoard,
  TaskGroup,
  TaskGroupStatus,
  TaskLinkRef,
  ProgressStep,
  TasksBoardResult,
  TasksBoardsResult,
  TaskBoardCard,
  TasksBoardDelta,
  TasksBoardUpdatedEvent,
  TasksBoardUpdatingEvent,
  TranscriptMessage,
} from '../../rpc/generated'

export type {
  SubagentRow, TaskCounts, TaskFile, TaskKind, TaskNode, TaskReplan, TaskRow, TaskStatus,
  TasksListParams, TasksListResult,
  TaskBoard, TaskGroup, TaskGroupStatus, TaskLinkRef, ProgressStep, TasksBoardResult,
  TaskBoardCard, TasksBoardDelta, TasksBoardsResult,
}

/* The live event's payload: a conversation's board after a write. */
export type TasksBoardUpdatedPayload = TasksBoardUpdatedEvent['payload']

/* The live event's payload: a conversation's board update starting or ending. */
export type TasksBoardUpdatingPayload = TasksBoardUpdatingEvent['payload']

/* The row's own address: a spawn's id and a dag's run id are unique only
   inside their own kind's namespace, so a pane, a seen-mark or a live update
   keys on the pair rather than on `id` alone. */
export const taskKey = (row: TaskRow): string => `${row.kind}:${row.id}`

/* The pane id the desk files a task's window under, shared by the task page
   and the page's wiring so neither spells the key on its own. */
export const paneIdOf = (row: TaskRow): string => `task:${taskKey(row)}`

/* One step of a node's own conversation, in the order it happened. Built from
   the wire's `TranscriptMessage[]` (source.ts's `stepsOf`) rather than a
   second transcript vocabulary: an assistant entry's `reasoning_content` is a
   thought, its own `text` (when the entry is not the trailing answer) is
   something it said between tool calls, its `tool_calls` are actions matched
   to their `role: 'tool'` result, and a `role: 'console'` entry is the live
   cli lane's synthetic stand-in for a channel that keeps no transcript at
   all. */
export type NodeStep =
  | { kind: 'think'; text: string }
  | { kind: 'say'; text: string }
  | { kind: 'tool'; id: string; name: string; args: string; result: string | null; ok: boolean | null }
  | { kind: 'console'; text: string }

/* One node's whole record, normalised from `dag.node` / `subagent.context`.
   `dispatch` is the rendered prompt (upstream output already inlined behind
   its UNTRUSTED fence); `answer` is the trailing assistant entry, when the run
   ended in one rather than in an error or a mid-run stop. No `error` field: a
   node's failure text is already on `TaskNode.error` (capped at 500 chars by
   `tasks.list` itself), and a second copy here could only ever go stale. */
export interface NodeRecord {
  dispatch: string | null
  steps: NodeStep[]
  answer: string | null
  outputTruncated: boolean
  /* The record as the run wrote it, opening with its dispatch: what the context
     tab hands the transcript's renderer, which draws a run's record the way the
     conversation draws its own. The three fields above are read off it. */
  messages: TranscriptMessage[]
}

/* A node's address without the whole row or node around it: the waiting row's
   orbs carry just this, so opening one lands on the same task pane a task row
   opens without reconstructing either parent object. */
export interface NodeRef {
  kind: TaskKind
  rowId: string
  nodeId: string
}

/* The seam the renderer reads. Every verb it needs:
   the list itself, one row addressed by (kind, id), the two stop calls folded
   into one by `kind`, a node's own record, and the roster the work-order tab
   checks an assigned agent against. */
export interface TasksSource {
  list(sessionKey: string): Promise<TaskRow[]>
  one(kind: TaskKind, id: string): Promise<TaskRow | null>
  /* `subagent.interrupt` for a dag (by run id), `subagent.cancel_instance` for
     a spawn (by agent + handle) -- one call, dispatched by `row.kind`. */
  stop(row: TaskRow): Promise<boolean>
  node(row: TaskRow, node: TaskNode): Promise<NodeRecord>
  roster(): Promise<SubagentRow[]>
  /* Opens the task the spawn record `nodeId` belongs to, when the list holds
     one; answers whether it did. The seam a sibling domain reaches this
     store through, rather than importing it (CONTRIBUTING 2.2). */
  openByNode?: (nodeId: string) => boolean
  /* The dag equivalent of `openByNode`: opens the task a `run_subagent_dag` /
     `load_playbook` call's own receipt named, when the list holds that run. */
  openRun?: (runId: string) => boolean
  /* Opens the task pane on one node addressed by ref, picking that node's
     panel -- the door the waiting row's orbs use. Answers whether the row was
     already held; a row the list has not read yet is fetched and opened when
     it lands. */
  openNode?: (ref: NodeRef) => boolean
  /* One run's row as this conversation's list holds it, or null, and a way to
     hear the list change: the seam a sibling reads a run's title, agent and
     clock through (the transcript's delivered row), read-only. */
  rowOf?: (kind: TaskKind, id: string) => TaskRow | null
  watch?: (fn: () => void) => () => void
  /* The five turn-event consumers `state/session/stages.ts` drives (contract
     §5.1), reached the same way: optional so a suite that assembles the
     session pipeline without a tasks source does not throw. */
  onRunStarted?: (p: DagRunStartedEvent['payload']) => void
  onNodeUpdated?: (p: DagNodeUpdatedEvent['payload']) => void
  onRunCompleted?: (p: DagRunCompletedEvent['payload']) => void
  onRunReplanned?: (p: DagRunReplannedEvent['payload']) => void
  onSubagentStatus?: (p: SubagentStatusEvent['payload']) => void
  /* The host's Task Board: read for one conversation, and the reader's two
     actions on a group. Optional so a stand-in source with no board reads as
     a conversation with no board. */
  board?: (sessionKey: string) => Promise<TasksBoardResult>
  /* Every host conversation's cards, for the Task Board page. */
  boards?: (includeCompleted: boolean) => Promise<TasksBoardsResult>
  setGroupStatus?: (sessionKey: string, groupId: string, status: 'completed' | 'idle') => Promise<TasksBoardUpdatedPayload>
  /* One question the reader sets aside; a group asking nothing more goes idle. */
  ignoreQuestion?: (sessionKey: string, groupId: string, stepId: string, question: string) => Promise<TasksBoardUpdatedPayload>
  onBoardUpdated?: (p: TasksBoardUpdatedPayload) => void
  onBoardUpdating?: (p: TasksBoardUpdatingPayload) => void
}
