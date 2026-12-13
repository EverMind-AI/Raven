// SPDX-License-Identifier: MIT
// Portions Copyright (c) 2025 Nous Research (hermes-agent, MIT).
// Modifications Copyright (c) 2026 EverMind.
// See NOTICES.md and LICENSES/MIT-hermes-agent.txt.

import { Box, NoSelect, ScrollBox, type ScrollBoxHandle, Text, useInput, useStdout } from '@hermes/ink'
import { useStore } from '@nanostores/react'
import { type ReactNode, type RefObject, useEffect, useMemo, useRef, useState } from 'react'

import type { GatewayClient } from '../gatewayClientStub.js'
import type { DelegationPauseResponse, DelegationStatusResponse, SubagentInterruptResponse } from '../gatewayTypes.js'
import type {
  DagNodeResult,
  InstanceRow,
  SubagentContextResult,
  SubagentsInstanceSteerResult,
  TranscriptMessage
} from '../rpc/generated.js'
import type { Theme } from '../theme.js'
import type { SubagentLiveRef, SubagentNode, SubagentProgress } from '../types.js'

import {
  $delegationState,
  $overlaySectionsOpen,
  applyDelegationStatus,
  toggleOverlaySection
} from '../app/delegationStore.js'
import {
  $directChat,
  appendDirectMessage,
  directKey,
  type DirectTargetRef,
  getDirectChat,
  isTargetWorking,
  removeDirectMessage,
  rowsOf,
  transcriptRevision
} from '../app/directChatStore.js'
import { fetchDirectHistory, scheduleInstanceRefresh } from '../app/directChatSync.js'
import { sendDirect } from '../app/directSend.js'
import { $liveAgents, agentRows, toSubagentProgress } from '../app/liveAgentsStore.js'
import { scheduleLiveAgentsRefresh } from '../app/liveAgentsSync.js'
import { patchOverlayState } from '../app/overlayStore.js'
import { $spawnDiff, $spawnHistory, clearDiffPair, type SpawnSnapshot } from '../app/spawnHistoryStore.js'
import { useTurnSelector } from '../app/turnStore.js'
import { getUiState } from '../app/uiStore.js'
import { useDirectStepPoll } from '../app/useDirectStepPoll.js'
import { toTranscriptMessages } from '../domain/messages.js'
import { t as uiText } from '../i18n/index.js'
import { asRpcResult } from '../lib/rpc.js'
import {
  buildSubagentTree,
  descendantIds,
  flattenTree,
  fmtCost,
  fmtDuration,
  fmtTokens,
  formatSummary,
  hotnessBucket,
  peakHotness,
  sparkline,
  topLevelSubagents,
  treeTotals,
  widthByDepth
} from '../lib/subagentTree.js'
import { compactPreview } from '../lib/text.js'
import { MessageLine } from './messageLine.js'
import { TextInput } from './textInput.js'

// ── Types + lookup tables ────────────────────────────────────────────

type SortMode = 'depth-first' | 'duration-desc' | 'status' | 'tools-desc'
type FilterMode = 'all' | 'failed' | 'leaf' | 'running'
type Status = SubagentProgress['status']

const SORT_ORDER: readonly SortMode[] = ['depth-first', 'tools-desc', 'duration-desc', 'status']
const FILTER_ORDER: readonly FilterMode[] = ['all', 'running', 'failed', 'leaf']

const SORT_LABEL: Record<SortMode, string> = {
  'depth-first': 'spawn order',
  'duration-desc': 'slowest',
  status: 'status',
  'tools-desc': 'busiest'
}

const FILTER_LABEL: Record<FilterMode, string> = {
  all: 'all',
  failed: 'failed',
  leaf: 'leaves',
  running: 'running'
}

const STATUS_RANK: Record<Status, number> = {
  failed: 0,
  interrupted: 1,
  running: 2,
  queued: 3,
  completed: 4
}

const SORT_COMPARATORS: Record<SortMode, (a: SubagentNode, b: SubagentNode) => number> = {
  'depth-first': (a, b) => a.item.depth - b.item.depth || a.item.index - b.item.index,
  'tools-desc': (a, b) => b.aggregate.totalTools - a.aggregate.totalTools,
  'duration-desc': (a, b) => b.aggregate.totalDuration - a.aggregate.totalDuration,
  status: (a, b) => STATUS_RANK[a.item.status] - STATUS_RANK[b.item.status]
}

const FILTER_PREDICATES: Record<FilterMode, (n: SubagentNode) => boolean> = {
  all: () => true,
  leaf: n => n.children.length === 0,
  running: n => n.item.status === 'running' || n.item.status === 'queued',
  failed: n => n.item.status === 'failed' || n.item.status === 'interrupted'
}

const STATUS_GLYPH: Record<Status, { color: (t: Theme) => string; glyph: string }> = {
  running: { color: t => t.color.accent, glyph: '●' },
  queued: { color: t => t.color.muted, glyph: '○' },
  completed: { color: t => t.color.statusGood, glyph: '✓' },
  interrupted: { color: t => t.color.warn, glyph: '■' },
  failed: { color: t => t.color.error, glyph: '✗' }
}

// Heatmap palette — cold → hot, resolved against the active theme.
const heatPalette = (t: Theme) => [t.color.border, t.color.accent, t.color.primary, t.color.warn, t.color.error]

// ── Pure helpers ─────────────────────────────────────────────────────

const fmtDur = (seconds?: number) => (seconds == null || seconds <= 0 ? '' : fmtDuration(seconds))
const fmtElapsedLabel = (seconds: number) => (seconds < 0 ? '' : fmtDuration(seconds))

const displayElapsedSeconds = (item: SubagentProgress, nowMs: number): number | null => {
  if (item.durationSeconds != null) {
    return item.durationSeconds
  }

  if (item.startedAt != null && (item.status === 'running' || item.status === 'queued')) {
    return Math.max(0, (nowMs - item.startedAt) / 1000)
  }

  return null
}

const indentFor = (depth: number): string => '  '.repeat(Math.max(0, depth))
const formatRowId = (n: number): string => String(n + 1).padStart(2, ' ')
const cycle = <T,>(order: readonly T[], current: T): T => order[(order.indexOf(current) + 1) % order.length]!

const statusGlyph = (item: SubagentProgress, t: Theme) => {
  const g = STATUS_GLYPH[item.status]

  return { color: g.color(t), glyph: g.glyph }
}

const prepareRows = (tree: SubagentNode[], sort: SortMode, filter: FilterMode): SubagentNode[] =>
  tree.length === 0 ? [] : flattenTree([...tree].sort(SORT_COMPARATORS[sort])).filter(FILTER_PREDICATES[filter])

const diffMetricLine = (name: string, a: number, b: number, fmt: (n: number) => string) => {
  const d = b - a
  const sign = d === 0 ? '' : d > 0 ? '+' : '-'

  return `${name}: ${fmt(a)} → ${fmt(b)}  (${sign}${fmt(Math.abs(d)) || '0'})`
}

// ── Sub-components ───────────────────────────────────────────────────

/** Polled on parent `tick` so accordions can resize the thumb without a scroll event. */
function OverlayScrollbar({
  scrollRef,
  t,
  tick
}: {
  scrollRef: RefObject<null | ScrollBoxHandle>
  t: Theme
  tick: number
}) {
  void tick // ensures re-render when the parent clock advances

  const [hover, setHover] = useState(false)
  const [grab, setGrab] = useState<null | number>(null)

  const s = scrollRef.current
  const vp = Math.max(0, s?.getViewportHeight() ?? 0)

  if (!vp) {
    return <Box width={1} />
  }

  const total = Math.max(vp, s?.getScrollHeight() ?? vp)
  const scrollable = total > vp
  const thumb = scrollable ? Math.max(1, Math.round((vp * vp) / total)) : vp
  const travel = Math.max(1, vp - thumb)
  const pos = Math.max(0, (s?.getScrollTop() ?? 0) + (s?.getPendingDelta() ?? 0))
  const thumbTop = scrollable ? Math.round((pos / Math.max(1, total - vp)) * travel) : 0
  const below = Math.max(0, vp - thumbTop - thumb)

  const vBar = (n: number) => (n > 0 ? `${'│\n'.repeat(n - 1)}│` : '')
  const thumbBody = `${'┃\n'.repeat(Math.max(0, thumb - 1))}┃`
  const thumbColor = grab !== null ? t.color.primary : t.color.accent
  const trackColor = hover ? t.color.border : t.color.muted

  const jump = (row: number, offset: number) => {
    if (!s || !scrollable) {
      return
    }

    s.scrollTo(Math.round((Math.max(0, Math.min(travel, row - offset)) / travel) * Math.max(0, total - vp)))
  }

  return (
    <Box
      flexDirection="column"
      onMouseDown={(e: { localRow?: number }) => {
        const row = Math.max(0, Math.min(vp - 1, e.localRow ?? 0))
        const off = row >= thumbTop && row < thumbTop + thumb ? row - thumbTop : Math.floor(thumb / 2)
        setGrab(off)
        jump(row, off)
      }}
      onMouseDrag={(e: { localRow?: number }) =>
        jump(Math.max(0, Math.min(vp - 1, e.localRow ?? 0)), grab ?? Math.floor(thumb / 2))
      }
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
      onMouseUp={() => setGrab(null)}
      width={1}
    >
      {!scrollable ? (
        <Text color={trackColor} dim>
          {vBar(vp)}
        </Text>
      ) : (
        <>
          {thumbTop > 0 ? (
            <Text color={trackColor} dim={!hover}>
              {vBar(thumbTop)}
            </Text>
          ) : null}

          <Text color={thumbColor}>{thumbBody}</Text>

          {below > 0 ? (
            <Text color={trackColor} dim={!hover}>
              {vBar(below)}
            </Text>
          ) : null}
        </>
      )}
    </Box>
  )
}

function GanttStrip({
  cols,
  cursor,
  flatNodes,
  maxRows,
  now,
  t
}: {
  cols: number
  cursor: number
  flatNodes: SubagentNode[]
  maxRows: number
  now: number
  t: Theme
}) {
  const spans = flatNodes
    .map((node, idx) => {
      const started = node.item.startedAt ?? now

      const ended =
        node.item.durationSeconds != null && node.item.startedAt != null
          ? node.item.startedAt + node.item.durationSeconds * 1000
          : now

      return { endAt: ended, idx, node, startAt: started }
    })
    .filter(s => s.endAt >= s.startAt)

  if (!spans.length) {
    return null
  }

  const globalStart = Math.min(...spans.map(s => s.startAt))
  const globalEnd = Math.max(...spans.map(s => s.endAt))
  const totalSpan = Math.max(1, globalEnd - globalStart)
  const totalSeconds = (globalEnd - globalStart) / 1000

  // 5-col id gutter ("  12  ") so the bar doesn't press against the id.
  // 10-col right reserve: pad + up to `12m 30s`-style label without
  // truncate-end against a full-width bar.
  const idGutter = 5
  const labelReserve = 10
  const barWidth = Math.max(10, cols - idGutter - labelReserve)
  const startIdx = Math.max(0, Math.min(Math.max(0, spans.length - maxRows), cursor - Math.floor(maxRows / 2)))
  const shown = spans.slice(startIdx, startIdx + maxRows)

  const bar = (startAt: number, endAt: number) => {
    const s = Math.floor(((startAt - globalStart) / totalSpan) * barWidth)
    const e = Math.min(barWidth, Math.ceil(((endAt - globalStart) / totalSpan) * barWidth))
    const fill = Math.max(1, e - s)

    return ' '.repeat(s) + '█'.repeat(fill) + ' '.repeat(Math.max(0, barWidth - s - fill))
  }

  const charStep = totalSeconds < 20 && barWidth > 20 ? 5 : 10

  const ruler = Array.from({ length: barWidth }, (_, i) => {
    if (i > 0 && i % 10 === 0) {
      return '┼'
    }

    if (i > 0 && i % 5 === 0) {
      return '·'
    }

    return '─'
  }).join('')

  const rulerLabels = (() => {
    const chars = new Array(barWidth).fill(' ')

    for (let pos = 0; pos < barWidth; pos += charStep) {
      const secs = (pos / barWidth) * totalSeconds
      const label = pos === 0 ? '0' : secs >= 1 ? `${Math.round(secs)}s` : `${secs.toFixed(1)}s`

      for (let j = 0; j < label.length && pos + j < barWidth; j++) {
        chars[pos + j] = label[j]!
      }
    }

    return chars.join('')
  })()

  const windowLabel =
    spans.length > maxRows ? `  (${startIdx + 1}-${Math.min(spans.length, startIdx + maxRows)}/${spans.length})` : ''

  return (
    <Box flexDirection="column" marginBottom={1}>
      <Text color={t.color.muted}>
        Timeline · {fmtElapsedLabel(Math.max(0, totalSeconds))}
        {windowLabel}
      </Text>

      {shown.map(({ endAt, idx, node, startAt }) => {
        const active = idx === cursor
        const { color } = statusGlyph(node.item, t)
        const accent = active ? t.color.accent : t.color.muted

        const elSec = displayElapsedSeconds(node.item, now)
        const elLabel = elSec != null ? fmtElapsedLabel(elSec) : ''

        return (
          <Text key={node.item.id} wrap="truncate-end">
            <Text bold={active} color={accent}>
              {formatRowId(idx)}
              {'  '}
            </Text>

            <Text color={active ? t.color.accent : color}>{bar(startAt, endAt)}</Text>

            {elLabel ? (
              <Text color={accent}>
                {'   '}
                {elLabel}
              </Text>
            ) : null}
          </Text>
        )
      })}

      <Text color={t.color.muted} dim>
        {'    '}
        {ruler}
      </Text>

      {totalSeconds > 0 ? (
        <Text color={t.color.muted} dim>
          {'    '}
          {rulerLabels}
        </Text>
      ) : null}
    </Box>
  )
}

/** One collapsible section of a node's detail pane.
 *
 * `scope` is what the section belongs to (the run) and `id` is which section it
 * is; together they are the state key. The title is display only, so a title
 * that changes while the run finishes does not take the reader's fold with it.
 *
 * Exported for the test that pins that key down; nothing else renders one. */
export function OverlaySection({
  children,
  count,
  defaultOpen = false,
  id,
  scope,
  title,
  t
}: {
  children: ReactNode
  count?: number
  defaultOpen?: boolean
  id: string
  scope: string
  title: string
  t: Theme
}) {
  const openMap = useStore($overlaySectionsOpen)
  const key = `${scope}:${id}`
  const open = key in openMap ? openMap[key]! : defaultOpen

  return (
    <Box flexDirection="column" marginTop={1}>
      <Box onClick={() => toggleOverlaySection(key, defaultOpen)}>
        <Text color={t.color.label}>
          <Text color={t.color.accent}>{open ? '▾ ' : '▸ '}</Text>
          {title}
          {typeof count === 'number' ? ` (${count})` : ''}
        </Text>
      </Box>

      {open ? <Box flexDirection="column">{children}</Box> : null}
    </Box>
  )
}

function Field({ name, t, value }: { name: string; t: Theme; value: ReactNode }) {
  return (
    <Text wrap="truncate-end">
      <Text color={t.color.label}>{name} · </Text>
      <Text color={t.color.text}>{value}</Text>
    </Text>
  )
}

const TRANSCRIPT_TAIL_MSGS = 6
const TRANSCRIPT_POLL_MS = 600
const CONSOLE_TAIL_CHARS = 1200
// A conversation row is a whole folded turn, so the window is wider than the
// per-step transcript's.
const CONVERSATION_TAIL_ROWS = 12

/** Structurally `GatewayRpc`, restated so the overlay can build one off its gateway. */
type Rpc = <T extends object>(
  method: string,
  params?: Record<string, unknown>,
  opts?: { quiet?: boolean }
) => Promise<null | T>

const readSid = () => getUiState().sid

/** The Direct Chat a run's detail pane can open: which instance, and whether it takes a prompt. */
export interface InstanceConversationRef {
  resumable: boolean
  target: DirectTargetRef
}

/**
 * The conversation behind one run, or null when it has none.
 *
 * A run has one when the manager bound it to an instance -- a stateful
 * sub-agent's spawn. Whether that instance can be *talked to* is the registry
 * row's `resumable`, answered by the server; an instance the strip has not
 * listed yet reads as not resumable rather than guessed at, and the composer
 * appears once the refresh lands.
 */
export const conversationOf = (item: SubagentProgress, instances: InstanceRow[]): InstanceConversationRef | null => {
  const instance = item.instance

  if (instance === undefined) {
    return null
  }

  const row = instances.find(r => r.agent === instance.agent && r.handle === instance.handle)

  return { resumable: row?.resumable === true, target: instance }
}

/**
 * One instance's Direct Chat, drawn inside the detail pane.
 *
 * Reads the same store rows the chat view would show for this instance --
 * `fetchDirectHistory` on entry, `useDirectStepPoll` while it works, and the
 * deltas `chatStream` routes by the event's own target -- so what is seen here
 * and what Direct Chat shows are one transcript, not two readings of it.
 */
export function InstanceConversation({
  cols,
  live,
  rpc,
  scope,
  t,
  target
}: {
  cols: number
  live: boolean
  rpc: Rpc
  scope: string
  t: Theme
  target: DirectTargetRef
}) {
  const direct = useStore($directChat)
  const { agent, handle } = target
  // Stable per instance: the poll arms its interval on the target's identity,
  // and the tree hands out a fresh object every time the live rows move.
  const stable = useMemo(() => ({ agent, handle }), [agent, handle])
  const working = live || isTargetWorking(direct, stable)
  const workingRef = useRef(working)
  workingRef.current = working
  const noteHistoryRead = useDirectStepPoll(rpc, readSid, stable, working)

  // An idle instance is read as settled, not entered: the store may still hold
  // the last live snapshot of a run that ended while this pane was closed, and
  // the entering read keeps whatever it finds. The turn that ran in between is
  // on disk and nowhere else. Its answer goes to the poll: a run that outlived
  // its registry row is still live, and only the continuation can land it.
  useEffect(() => {
    let cancelled = false

    void fetchDirectHistory(rpc, readSid(), stable, workingRef.current ? 'enter' : 'settled').then(hasLive => {
      if (!cancelled) {
        noteHistoryRead(hasLive)
      }
    })

    return () => {
      cancelled = true
    }
  }, [noteHistoryRead, rpc, stable])

  const rows = rowsOf(direct, stable)
  const tail = rows.slice(-CONVERSATION_TAIL_ROWS)
  const dropped = rows.length - tail.length

  return (
    <OverlaySection
      count={rows.length}
      defaultOpen
      id="transcript"
      scope={scope}
      t={t}
      title={working ? `Session · ${agent}/${handle} · live` : `Session · ${agent}/${handle}`}
    >
      {dropped > 0 ? <Text color={t.color.muted}>…{dropped} earlier</Text> : null}

      {tail.map((m, i) => (
        <MessageLine
          cols={Math.max(40, cols - 6)}
          isStreaming={working && i === tail.length - 1 && m.role === 'assistant'}
          key={dropped + i}
          msg={m}
          t={t}
        />
      ))}
    </OverlaySection>
  )
}

/**
 * The run's own transcript, read back while it runs.
 *
 * Polls rather than subscribes: there is no per-subagent event stream, but the
 * server keeps a live activity index that `subagent.context` and `dag.node`
 * both serve mid-flight (they return the same message shape by design). A
 * finished run is fetched once — the record on disk no longer changes.
 *
 * Rendered through `toTranscriptMessages` + `MessageLine` — the exact pipeline
 * a resumed main session draws with — so a delegated run reads like the main
 * agent, not like a second renderer that drifts. That pipeline and nothing
 * beside it: a tail of tool results past the last narrated row is claimed by
 * the mapper itself, and the fallback that used to append them as generic trail
 * lines drew every one of them a second time, under a renderer this view had
 * otherwise retired. The console tail (a cli lane's raw output) has no
 * main-agent equivalent and stays a dim block.
 */
function LiveTranscript({
  cols,
  gw,
  live,
  refInfo,
  scope,
  t
}: {
  cols: number
  gw: GatewayClient
  live: boolean
  refInfo: SubagentLiveRef
  scope: string
  t: Theme
}) {
  const [msgs, setMsgs] = useState<null | TranscriptMessage[]>(null)

  const callId = refInfo.kind === 'spawn' ? refInfo.callId : undefined
  const runId = refInfo.kind === 'dag' ? refInfo.runId : undefined
  const nodeId = refInfo.kind === 'dag' ? refInfo.nodeId : undefined

  useEffect(() => {
    let alive = true

    const load = () => {
      const sid = getUiState().sid

      if (!sid) {
        return
      }

      if (callId) {
        gw.request<SubagentContextResult>('subagent.context', { id: callId, session_id: sid })
          .then(raw => {
            const r = asRpcResult<SubagentContextResult>(raw)

            if (alive && r?.messages) {
              setMsgs(r.messages)
            }
          })
          .catch(() => {})
      } else if (runId && nodeId) {
        gw.request<DagNodeResult>('dag.node', { node: nodeId, run_id: runId, session_key: sid })
          .then(raw => {
            const r = asRpcResult<DagNodeResult>(raw)

            if (alive && r?.node?.messages) {
              setMsgs(r.node.messages)
            }
          })
          .catch(() => {})
      }
    }

    load()

    if (!live) {
      return () => {
        alive = false
      }
    }

    const timer = setInterval(load, TRANSCRIPT_POLL_MS)

    return () => {
      alive = false
      clearInterval(timer)
    }
  }, [callId, gw, live, nodeId, runId])

  if (refInfo.kind === 'spawn' && !callId) {
    return (
      <OverlaySection defaultOpen id="transcript" scope={scope} t={t} title={uiText('gui.panel.transcript')}>
        <Text color={t.color.muted}>{uiText('gui.panel.queued_none')}</Text>
      </OverlaySection>
    )
  }

  if (!msgs || msgs.length === 0) {
    return (
      <OverlaySection defaultOpen id="transcript" scope={scope} t={t} title={uiText('gui.panel.transcript')}>
        <Text color={t.color.muted}>
          {live ? uiText('gui.panel.waiting_first') : uiText('gui.panel.no_step_record')}
        </Text>
      </OverlaySection>
    )
  }

  const rows = msgs.filter(m => m.role !== 'console')
  const consoleTail = msgs
    .filter(m => m.role === 'console')
    .map(m => m.text ?? '')
    .join('')
    .slice(-CONSOLE_TAIL_CHARS)

  // `openTurn` while the run is in flight: its last rows are provisional -- the
  // transport republishes a synthesized trailing row for what the agent has said
  // since its last step, and the next step absorbs it -- so a shelf drawn off
  // them would name a turn that has not closed.
  const items = toTranscriptMessages(rows, { openTurn: live })
  const tail = items.slice(-TRANSCRIPT_TAIL_MSGS)
  const dropped = items.length - tail.length

  return (
    <OverlaySection
      count={rows.length}
      defaultOpen
      id="transcript"
      scope={scope}
      t={t}
      title={live ? 'Transcript · live' : 'Transcript'}
    >
      {dropped > 0 ? <Text color={t.color.muted}>…{dropped} earlier</Text> : null}

      {/* Keyed by the row's place in the whole transcript, not in the window:
          this window slides, so a window-relative key hands the instance that
          held row N to row N+1 as the tail moves -- and with it any state that
          lives in the row (an artifact shelf's show-more, a long system
          message's expansion). */}
      {tail.map((m, i) => (
        <MessageLine
          cols={Math.max(40, cols - 6)}
          isStreaming={live && i === tail.length - 1 && m.role === 'assistant'}
          key={dropped + i}
          msg={m}
          t={t}
        />
      ))}

      {tail.length === 0 && !consoleTail ? (
        <Text color={t.color.muted}>
          {live ? uiText('gui.panel.waiting_first') : uiText('gui.panel.no_step_record')}
        </Text>
      ) : null}

      {consoleTail ? (
        <Box flexDirection="column" marginTop={tail.length > 0 ? 1 : 0}>
          <Text color={t.color.label}>{uiText('gui.panel.console')}</Text>
          <Text color={t.color.muted} wrap="wrap">
            {consoleTail}
          </Text>
        </Box>
      ) : null}
    </OverlaySection>
  )
}

function Detail({
  cols,
  conversation,
  gw,
  id,
  live,
  node,
  rpc,
  t
}: {
  cols: number
  conversation: InstanceConversationRef | null
  gw: GatewayClient
  id?: string
  live: boolean
  node: SubagentNode
  rpc: Rpc
  t: Theme
}) {
  const { aggregate: agg, item } = node
  const { color, glyph } = statusGlyph(item, t)

  const inputTokens = item.inputTokens ?? 0
  const outputTokens = item.outputTokens ?? 0
  const localTokens = inputTokens + outputTokens
  const subtreeTokens = agg.inputTokens + agg.outputTokens - localTokens
  const localCost = item.costUsd ?? 0
  const subtreeCost = agg.costUsd - localCost

  const filesRead = item.filesRead ?? []
  const filesWritten = item.filesWritten ?? []
  const outputTail = item.outputTail ?? []
  // Tool calls: prefer the live stream; for archived / post-turn views
  // that stream is often empty even when tool_count > 0, so fall back to
  // the tool names captured in outputTail at subagent.complete time.
  const toolLines = item.tools.length > 0 ? item.tools : outputTail.map(e => e.tool).filter(Boolean)

  const filesOverflow = Math.max(0, filesRead.length - 8) + Math.max(0, filesWritten.length - 8)

  return (
    <Box flexDirection="column">
      <Text bold color={t.color.text} wrap="wrap">
        {id ? <Text color={t.color.accent}>#{id} </Text> : null}
        <Text color={color}>{glyph}</Text> {item.goal}
      </Text>

      <Box flexDirection="column" marginTop={1}>
        <Field name="depth" t={t} value={`${item.depth} · ${item.status}`} />
        {item.model ? <Field name="model" t={t} value={item.model} /> : null}
        {item.toolsets?.length ? <Field name="toolsets" t={t} value={item.toolsets.join(', ')} /> : null}
        <Field name="tools" t={t} value={`${item.toolCount ?? 0} (subtree ${agg.totalTools})`} />
        <Field
          name="subtree"
          t={t}
          value={`${agg.descendantCount} agent${agg.descendantCount === 1 ? '' : 's'} · d${agg.maxDepthFromHere} · ⚡${agg.activeCount}`}
        />
        {item.durationSeconds ? <Field name="elapsed" t={t} value={fmtDur(item.durationSeconds)} /> : null}
        {item.iteration != null ? <Field name="iteration" t={t} value={String(item.iteration)} /> : null}
        {item.apiCalls ? <Field name="api calls" t={t} value={String(item.apiCalls)} /> : null}
      </Box>

      {conversation ? (
        <InstanceConversation cols={cols} live={live} rpc={rpc} scope={item.id} t={t} target={conversation.target} />
      ) : item.liveRef ? (
        <LiveTranscript
          cols={cols}
          gw={gw}
          live={item.status === 'running' || item.status === 'queued'}
          refInfo={item.liveRef}
          scope={item.id}
          t={t}
        />
      ) : null}

      {localTokens > 0 || localCost > 0 ? (
        <OverlaySection defaultOpen id="budget" scope={item.id} t={t} title={uiText('gui.panel.budget')}>
          {localTokens > 0 ? (
            <Field
              name="tokens"
              t={t}
              value={
                <>
                  {fmtTokens(inputTokens)} in · {fmtTokens(outputTokens)} out
                  {item.reasoningTokens ? ` · ${fmtTokens(item.reasoningTokens)} reasoning` : ''}
                </>
              }
            />
          ) : null}

          {localCost > 0 ? (
            <Field
              name="cost"
              t={t}
              value={
                <>
                  {fmtCost(localCost)}
                  {subtreeCost >= 0.01 ? ` · subtree +${fmtCost(subtreeCost)}` : ''}
                </>
              }
            />
          ) : null}

          {subtreeTokens > 0 ? <Field name="subtree tokens" t={t} value={`+${fmtTokens(subtreeTokens)}`} /> : null}
        </OverlaySection>
      ) : null}

      {filesRead.length > 0 || filesWritten.length > 0 ? (
        <OverlaySection
          count={filesRead.length + filesWritten.length}
          id="files"
          scope={item.id}
          t={t}
          title={uiText('gui.panel.files')}
        >
          {filesWritten.slice(0, 8).map((p, i) => (
            <Text color={t.color.statusGood} key={`w-${i}`} wrap="truncate-end">
              +{p}
            </Text>
          ))}

          {filesRead.slice(0, 8).map((p, i) => (
            <Text color={t.color.text} key={`r-${i}`} wrap="truncate-end">
              <Text color={t.color.muted}>·</Text> {p}
            </Text>
          ))}

          {filesOverflow > 0 ? <Text color={t.color.muted}>…+{filesOverflow} more</Text> : null}
        </OverlaySection>
      ) : null}

      {toolLines.length > 0 ? (
        <OverlaySection
          count={toolLines.length}
          defaultOpen
          id="tools"
          scope={item.id}
          t={t}
          title={uiText('gui.panel.tool_calls')}
        >
          {toolLines.map((line, i) => (
            <Text color={t.color.text} key={i} wrap="wrap">
              <Text color={t.color.muted}>·</Text> {line}
            </Text>
          ))}
        </OverlaySection>
      ) : null}

      {outputTail.length > 0 ? (
        <OverlaySection
          count={outputTail.length}
          defaultOpen
          id="output"
          scope={item.id}
          t={t}
          title={uiText('gui.panel.output')}
        >
          {outputTail.map((entry, i) => (
            <Text color={entry.isError ? t.color.error : t.color.text} key={i} wrap="wrap">
              <Text bold color={entry.isError ? t.color.error : t.color.accent}>
                {entry.tool}
              </Text>{' '}
              {entry.preview}
            </Text>
          ))}
        </OverlaySection>
      ) : null}

      {item.notes.length ? (
        <OverlaySection
          count={item.notes.length}
          id="progress"
          scope={item.id}
          t={t}
          title={uiText('gui.panel.progress')}
        >
          {item.notes.slice(-6).map((line, i) => (
            <Text color={t.color.text} key={i} wrap="wrap">
              <Text color={t.color.label}>·</Text> {line}
            </Text>
          ))}
        </OverlaySection>
      ) : null}

      {item.summary ? (
        <OverlaySection defaultOpen id="summary" scope={item.id} t={t} title={uiText('gui.panel.summary')}>
          <Text color={t.color.text} wrap="wrap">
            {item.summary}
          </Text>
        </OverlaySection>
      ) : null}
    </Box>
  )
}

function ListRow({
  active,
  index,
  node,
  peak,
  t,
  width
}: {
  active: boolean
  index: number
  node: SubagentNode
  peak: number
  t: Theme
  width: number
}) {
  const { color, glyph } = statusGlyph(node.item, t)
  const palette = heatPalette(t)
  const heatIdx = hotnessBucket(node.aggregate.hotness, peak, palette.length)
  const heatMarker = heatIdx >= 2 ? palette[heatIdx]! : null

  const goal = compactPreview(node.item.goal || 'subagent', width - 28 - node.item.depth * 2)
  const toolsCount = node.aggregate.totalTools > 0 ? ` ·${node.aggregate.totalTools}t` : ''
  const kids = node.children.length ? ` ·${node.children.length}↓` : ''
  const line = node.item.status === 'running' ? node.item.tools.at(-1) : undefined
  const paren = line ? line.indexOf('(') : -1
  const toolShort = line ? (paren > 0 ? line.slice(0, paren) : line).trim() : ''
  const trailing = toolShort ? ` · ${compactPreview(toolShort, 14)}` : ''
  const fg = active ? t.color.accent : t.color.text

  return (
    <Text bold={active} color={fg} inverse={active} wrap="truncate-end">
      {' '}
      <Text color={active ? fg : t.color.muted}>{formatRowId(index)} </Text>
      {indentFor(node.item.depth)}
      {heatMarker ? <Text color={heatMarker}>▍</Text> : null}
      <Text color={active ? fg : color}>{glyph}</Text> {goal}
      <Text color={active ? fg : t.color.muted}>
        {toolsCount}
        {kids}
        {trailing}
      </Text>
    </Text>
  )
}

function DiffPane({
  label,
  snapshot,
  t,
  totals,
  width
}: {
  label: string
  snapshot: SpawnSnapshot
  t: Theme
  totals: ReturnType<typeof treeTotals>
  width: number
}) {
  return (
    <Box flexDirection="column" width={width}>
      <Text bold color={t.color.text}>
        {label}
      </Text>

      <Text color={t.color.muted} wrap="truncate-end">
        {snapshot.label}
      </Text>

      <Box marginTop={1}>
        <Text color={t.color.muted} wrap="truncate-end">
          {formatSummary(totals)}
        </Text>
      </Box>

      <Box flexDirection="column" marginTop={1}>
        {topLevelSubagents(snapshot.subagents)
          .slice(0, 8)
          .map(s => {
            const { color, glyph } = statusGlyph(s, t)

            return (
              <Text color={t.color.muted} key={s.id} wrap="truncate-end">
                <Text color={color}>{glyph}</Text> {s.goal || 'subagent'}
              </Text>
            )
          })}
      </Box>
    </Box>
  )
}

function DiffView({
  cols,
  onClose,
  pair,
  t
}: {
  cols: number
  onClose: () => void
  pair: { baseline: SpawnSnapshot; candidate: SpawnSnapshot }
  t: Theme
}) {
  const aTotals = useMemo(() => treeTotals(buildSubagentTree(pair.baseline.subagents)), [pair.baseline])
  const bTotals = useMemo(() => treeTotals(buildSubagentTree(pair.candidate.subagents)), [pair.candidate])
  const paneWidth = Math.floor((cols - 4) / 2)

  useInput((ch, key) => {
    if (key.escape || ch === 'q') {
      onClose()
    }
  })

  const round = (n: number) => String(Math.round(n))
  const sumTokens = (x: typeof aTotals) => x.inputTokens + x.outputTokens
  const dollars = (n: number) => fmtCost(n) || '$0.00'

  return (
    <Box flexDirection="column" flexGrow={1} paddingX={1} paddingY={1}>
      <Box flexDirection="column" marginBottom={1}>
        <Text bold color={t.color.primary}>
          Replay diff
        </Text>
        <Text color={t.color.muted}>{uiText('gui.panel.k_diff')}</Text>
      </Box>

      <Box flexDirection="row" marginBottom={1}>
        <DiffPane label="A · baseline" snapshot={pair.baseline} t={t} totals={aTotals} width={paneWidth} />
        <Box width={2} />
        <DiffPane label="B · candidate" snapshot={pair.candidate} t={t} totals={bTotals} width={paneWidth} />
      </Box>

      <Box flexDirection="column" marginTop={1}>
        <Text bold color={t.color.accent}>
          Δ
        </Text>

        <Text color={t.color.text}>
          {diffMetricLine('agents', aTotals.descendantCount, bTotals.descendantCount, round)}
        </Text>
        <Text color={t.color.text}>{diffMetricLine('tools', aTotals.totalTools, bTotals.totalTools, round)}</Text>
        <Text color={t.color.text}>
          {diffMetricLine('depth', aTotals.maxDepthFromHere, bTotals.maxDepthFromHere, round)}
        </Text>
        <Text color={t.color.text}>
          {diffMetricLine('duration', aTotals.totalDuration, bTotals.totalDuration, n => `${n.toFixed(1)}s`)}
        </Text>
        <Text color={t.color.text}>{diffMetricLine('tokens', sumTokens(aTotals), sumTokens(bTotals), fmtTokens)}</Text>
        <Text color={t.color.text}>{diffMetricLine('cost', aTotals.costUsd, bTotals.costUsd, dollars)}</Text>
      </Box>
    </Box>
  )
}

// ── Main overlay ─────────────────────────────────────────────────────

/**
 * A draft's addressed conversation, and the row it was typed on.
 *
 * The row decides which node the detail header describes: a status reorder can
 * move another row under a cursor that did not move, so no navigation ran to
 * clear the draft and the pane must keep naming the node its words are pinned
 * to rather than the row the sort put there.
 */
interface DraftPin {
  conversation: InstanceConversationRef
  rowId: string
}

export function AgentsOverlay({ focusId = null, gw, initialHistoryIndex = 0, onClose, t }: AgentsOverlayProps) {
  const turnSubagents = useTurnSelector(state => state.subagents)
  const liveAgentRows = useStore($liveAgents)
  const delegation = useStore($delegationState)
  const history = useStore($spawnHistory)
  const diffPair = useStore($spawnDiff)
  const { stdout } = useStdout()

  // The turn-scoped tree (legacy gateway bus) and the cross-turn live rows
  // (`subagent.status` + `dag.*`) describe the same runs from different
  // sources; the richer turn rows win when both name an id.
  // The turn rows carry no record id or instance of their own, so those two
  // are borrowed from the live row of the same run.
  const liveSubagents = useMemo(() => {
    const agents = agentRows(liveAgentRows)
    const live = new Map(agents.map(r => [r.id, toSubagentProgress(r)]))
    const merged = turnSubagents.map(s => {
      const row = live.get(s.id)

      return row ? { ...s, instance: s.instance ?? row.instance, liveRef: s.liveRef ?? row.liveRef } : s
    })
    const seen = new Set(turnSubagents.map(s => s.id))

    return [...merged, ...agents.filter(r => !seen.has(r.id)).map(r => live.get(r.id)!)]
  }, [liveAgentRows, turnSubagents])

  const direct = useStore($directChat)
  const instances = direct.instances
  const rpc: Rpc = useMemo(
    () =>
      async <T extends object>(method: string, params: Record<string, unknown> = {}) =>
        asRpcResult<T>(await gw.request<T>(method, params)),
    [gw]
  )

  // historyIndex === 0: live turn.  1..N pulls the Nth-most-recent archived
  // snapshot.  /replay passes N on open.
  const [historyIndex, setHistoryIndex] = useState(() =>
    Math.max(0, Math.min(history.length, Math.floor(initialHistoryIndex)))
  )

  const [sort, setSort] = useState<SortMode>('depth-first')
  const [filter, setFilter] = useState<FilterMode>('all')
  const [cursor, setCursor] = useState(0)
  const [flash, setFlash] = useState<string>('')
  const [now, setNow] = useState(() => Date.now())
  // cc-style view switching: list = full-width row picker, detail = full-width
  // scrollable pane.  Two panes side-by-side in Ink fought Yoga flex.
  const [mode, setMode] = useState<'detail' | 'list'>('list')
  // The conversation composer: what is typed, and whether keys go to it or to
  // the pane. Typing wins by default when the run can be talked to.
  const [draft, setDraft] = useState('')
  const [composing, setComposing] = useState(true)

  const detailScrollRef = useRef<null | ScrollBoxHandle>(null)
  const prevLiveCountRef = useRef(liveSubagents.length)

  // ── Derived state ──────────────────────────────────────────────────

  const activeSnapshot = historyIndex > 0 ? history[historyIndex - 1] : null
  // Instant fallback to history[0] the moment the live list clears — avoids
  // a one-frame "no subagents" flash while the auto-follow effect fires.
  const justFinishedSnapshot = historyIndex === 0 && liveSubagents.length === 0 ? (history[0] ?? null) : null
  const effectiveSnapshot = activeSnapshot ?? justFinishedSnapshot
  const replayMode = effectiveSnapshot != null
  const subagents = replayMode ? effectiveSnapshot.subagents : liveSubagents

  const tree = useMemo(() => buildSubagentTree(subagents), [subagents])
  const totals = useMemo(() => treeTotals(tree), [tree])
  const widths = useMemo(() => widthByDepth(tree), [tree])
  const spark = useMemo(() => sparkline(widths), [widths])
  const peak = useMemo(() => peakHotness(tree), [tree])
  const rows = useMemo(() => prepareRows(tree, sort, filter), [tree, sort, filter])

  const selected = rows[cursor] ?? null
  const currentConversation = selected ? conversationOf(selected.item, instances) : null
  const [draftPin, setDraftPin] = useState<DraftPin | null>(null)
  // Bumped by every edit, navigation and submit. A steer answer arrives later
  // than the send it belongs to, and may only hand its text back while the
  // draft it was sent from is still the composer's own: anything the user did
  // since -- typing, moving the pin, leaving the pane -- moved this on, and the
  // late answer must not overwrite it.
  const draftEpochRef = useRef(0)
  // Bumped by the navigation reset, which clears the draft with it. An epoch
  // alone cannot say why a draft is gone once the pane the words were typed in
  // is opened again, so a late answer tells that case apart instead of guessing.
  // Both tokens are moved while rendering rather than from the reset effect
  // below, for the reason `screenIdRef` is read from one: leaving a pane and
  // opening the same row again puts the pane back before that effect runs, and
  // an answer can resolve in between -- it has to see the reset already.
  const paneResetRef = useRef(0)
  // The submit whose steering status owns the flash line. Two submits to the
  // same instance write the same text, so an older answer needs more than the
  // text to know whether the status it sees is still its own to clear.
  const steeringEpochRef = useRef(0)
  // The pane on screen, read from a ref: an answer can resolve between the
  // render that changed it and the effects that follow, so the pane an answer
  // belongs to has to be compared from the render that is up.
  const screenId = `${mode}:${selected?.item.id ?? ''}`
  const screenIdRef = useRef(screenId)
  screenIdRef.current = screenId
  // The same comparison for the reset tokens: a navigation is detected as a
  // change of this tuple during render, never as its value. Leaving a pane and
  // opening the same row again returns every member to what it was, so only a
  // token bumped on the way out can tell that reset from an edit made since.
  const navKey = `${cursor}:${historyIndex}:${mode}`
  const navKeyRef = useRef(navKey)
  if (navKeyRef.current !== navKey) {
    navKeyRef.current = navKey
    draftEpochRef.current += 1
    paneResetRef.current += 1
  }
  // A running dag node can be handed to another instance while this draft is
  // being written; keep the addressed target pinned until the draft is sent.
  // The pin also keeps the resumable answer it was typed under: the moved
  // node's old handle can leave the instance list, and re-deriving it there
  // would unmount the composer with the draft still in it. It deliberately
  // carries no working state -- whether the words steer or start a turn is
  // decided when they are sent: the registry is read again then, and the row
  // on screen contributes the status it shows at that point.
  const conversation = draft.length > 0 && draftPin ? draftPin.conversation : currentConversation
  // The header follows the transcript rather than the cursor: while a draft is
  // pinned, a reorder can put another row under a cursor that did not move, and
  // the pane above those words must keep describing the node they were typed
  // on. A pinned row a filter has since hidden falls back to the cursor's own.
  const pinnedIndex = draft.length > 0 && draftPin !== null ? rows.findIndex(r => r.item.id === draftPin.rowId) : -1
  const pinnedRow = pinnedIndex >= 0 ? rows[pinnedIndex] : null
  const detailNode = pinnedRow ?? selected
  const detailId = formatRowId(pinnedRow !== null ? pinnedIndex : cursor).trim()
  const composerOn = mode === 'detail' && conversation?.resumable === true
  // The pin routes the draft; it must not freeze what the transcript sees.
  // While the row on screen still names the pinned target, that row's status
  // is the live one; after a move only the registry can say whether the pinned
  // handle is still working.
  const targetIsCurrent =
    conversation !== null &&
    currentConversation !== null &&
    conversation.target.agent === currentConversation.target.agent &&
    conversation.target.handle === currentConversation.target.handle
  // Whether the addressed instance is mid-turn now, from the live row and the
  // registry signal (see `isTargetWorking`).
  const rowWorking = targetIsCurrent && (selected?.item.status === 'running' || selected?.item.status === 'queued')
  const conversationWorking = conversation !== null && (rowWorking || isTargetWorking(direct, conversation.target))
  // Nothing on screen says the addressed instance is mid-turn, but the registry
  // no longer lists its handle: the submit then asks the steer contract first
  // and falls back to a send on `no_turn` (see `sendToInstance`), because only
  // that call can say whether the run outlived its row. The hints below name
  // that lane rather than promising a send the submit will not make first.
  const steerFirst =
    conversation !== null &&
    !conversationWorking &&
    !direct.instances.some(r => r.agent === conversation.target.agent && r.handle === conversation.target.handle)

  const cols = stdout?.columns ?? 80
  const rowsH = Math.max(8, (stdout?.rows ?? 24) - 10)
  const listWindowStart = Math.max(0, cursor - Math.floor(rowsH / 2))

  // ── Effects ────────────────────────────────────────────────────────

  useEffect(() => {
    // Ticker drives both the live gantt and OverlayScrollbar content-reflow
    // detection.  Slower in replay (nothing's growing) but not stopped
    // because accordions still expand.
    const id = setInterval(() => setNow(Date.now()), replayMode ? 300 : 500)

    return () => clearInterval(id)
  }, [replayMode])

  useEffect(() => {
    // Clamp stale index when history grows/shrinks beneath us.
    if (historyIndex > history.length) {
      setHistoryIndex(history.length)
    }
  }, [history.length, historyIndex])

  useEffect(() => {
    // Auto-follow the just-finished turn onto history[1] so the user isn't
    // dropped into an empty live view.  Fires only when transitioning from
    // "had live subagents" → "live empty" while in live mode.
    const prev = prevLiveCountRef.current
    prevLiveCountRef.current = liveSubagents.length

    if (historyIndex === 0 && prev > 0 && liveSubagents.length === 0 && history.length > 0) {
      setHistoryIndex(1)
      setCursor(0)
      setFlash('turn finished · inspect freely · q to close')
    }
  }, [history.length, historyIndex, liveSubagents.length])

  useEffect(() => {
    // Reset detail scroll on navigation so the top of the new node shows. The
    // reset tokens already moved with the render that applied it.
    detailScrollRef.current?.scrollTo(0)
    setDraft('')
    setDraftPin(null)
    setComposing(true)
    // The steering status belongs to the pane the words were typed in; a pane
    // opened since must not keep saying a steer is in flight elsewhere.
    setFlash(prev => (prev.startsWith('steering ') ? '' : prev))
  }, [cursor, historyIndex, mode])

  useEffect(() => {
    // A reorder can move another row under a cursor that did not move, so the
    // navigation reset above does not run and the status would outlive its pane
    // until the answer arrives -- which it may never. Only the status: the draft
    // and the pane's scroll belong to the user's keystrokes, not to a reorder.
    setFlash(prev => (prev.startsWith('steering ') ? '' : prev))
  }, [screenId])

  useEffect(() => {
    // Warm caps + paused flag on open, and settle the live rows against disk.
    gw.request<DelegationStatusResponse>('delegation.status', {})
      .then(r => applyDelegationStatus(asRpcResult<DelegationStatusResponse>(r)))
      .catch(() => {})
    scheduleLiveAgentsRefresh()
    // The registry rows answer `resumable`, which decides whether a detail
    // pane gets a composer.
    scheduleInstanceRefresh()
  }, [gw])

  useEffect(() => {
    if (cursor >= rows.length) {
      setCursor(Math.max(0, rows.length - 1))
    }
  }, [cursor, rows.length])

  useEffect(() => {
    // A strip click asked for one row's detail. Consumed exactly once — the
    // id is cleared even when the row is gone by the time the overlay opens,
    // so reopening later does not replay a stale jump.
    if (!focusId) {
      return
    }

    const idx = rows.findIndex(r => r.item.id === focusId)

    if (idx >= 0) {
      setHistoryIndex(0)
      setCursor(idx)
      setMode('detail')
    }

    patchOverlayState({ agentsFocusId: null })
  }, [focusId, rows])

  // ── Actions ────────────────────────────────────────────────────────

  const guardLive = (action: () => void) => {
    if (replayMode) {
      setFlash('replay mode — controls disabled')
    } else {
      action()
    }
  }

  const interrupt = (id: string) =>
    gw.request<SubagentInterruptResponse>('subagent.interrupt', { subagent_id: id, session_key: readSid() ?? '' })

  const killOne = (id: string) =>
    guardLive(() => {
      interrupt(id)
        .then(raw => {
          const r = asRpcResult<SubagentInterruptResponse>(raw)
          setFlash(r?.found ? `killing ${id}` : `not found: ${id}`)
        })
        .catch(() => setFlash(`kill failed: ${id}`))
    })

  const killSubtree = (node: SubagentNode) =>
    guardLive(() => {
      const ids = [node.item.id, ...descendantIds(node)]
      ids.forEach(id => interrupt(id).catch(() => {}))
      setFlash(`killing subtree · ${ids.length} node${ids.length === 1 ? '' : 's'}`)
    })

  const togglePause = () =>
    guardLive(() => {
      gw.request<DelegationPauseResponse>('delegation.pause', { paused: !delegation.paused })
        .then(raw => {
          const r = asRpcResult<DelegationPauseResponse>(raw)
          applyDelegationStatus({ paused: r?.paused })
          setFlash(r?.paused ? 'spawning paused' : 'spawning resumed')
        })
        .catch(() => setFlash('pause failed'))
    })

  const stepHistory = (delta: -1 | 1) =>
    setHistoryIndex(idx => {
      const next = Math.max(0, Math.min(history.length, idx + delta))

      if (next !== idx) {
        setCursor(0)
        setFlash(next === 0 ? 'live turn' : `replay · ${next}/${history.length}`)
      }

      return next
    })

  const closeWithCleanup = () => {
    clearDiffPair()
    onClose()
  }

  const sendToInstance = (text: string) => {
    const content = text.trim()

    if (!conversation || content.length === 0) {
      return
    }

    const { target } = conversation
    const key = directKey(target.agent, target.handle)
    const name = `${target.agent}/${target.handle}`
    const epoch = ++draftEpochRef.current
    const submittedFrom = screenIdRef.current
    const submittedPaneReset = paneResetRef.current
    // The row the words were typed on, restored with the draft: the header must
    // stay on that node while the restored draft is pinned again.
    const submittedRowId = draftPin?.rowId ?? selected?.item.id ?? ''
    const steeringMessage = `steering ${name}…`

    // The pin fixes who hears the words; how they travel is read from that
    // instance at submit time. The registry is read again here, so a turn that
    // started since the last render is still steered; the row on screen adds
    // its own status while it still names the target. With no word at all --
    // the moved node's old handle already gone -- the instance may still be
    // mid-turn, so the steer contract decides: it answers `no_turn` when
    // nothing is running.
    const state = getDirectChat()
    const listed = state.instances.some(r => r.agent === target.agent && r.handle === target.handle)
    const working = rowWorking || isTargetWorking(state, target)

    // Anything handed back lands only while this submit still owns the
    // composer; a draft typed or a pane opened since then keeps its text. The
    // status line and the scroll are part of that answer: a late one must not
    // land in a pane the user has since opened. The pane id is compared as well
    // as the epoch because a status reorder moves another row under a cursor
    // that did not move: no navigation happened, so neither token moved, while
    // the row -- and with it the transcript -- on screen changed.
    const stillOurs = () => draftEpochRef.current === epoch && screenIdRef.current === submittedFrom

    const restore = () => {
      if (!stillOurs()) {
        return
      }

      setDraft(content)
      setDraftPin({ conversation, rowId: submittedRowId })
    }

    const flashIfCurrent = (message: string) => {
      if (stillOurs()) {
        setFlash(message)
      }
    }

    const scrollIfCurrent = () => {
      if (stillOurs()) {
        detailScrollRef.current?.scrollToBottom?.()
      }
    }

    // A late answer that no longer owns the composer must not leave this
    // submit's status line in a pane the user has since opened; another
    // submit to the same instance draws the same text, and its status is not
    // this one's to clear. The epoch says which submit last drew the status.
    const clearStaleSteering = () => {
      if (!stillOurs() && steeringEpochRef.current === epoch) {
        setFlash(prev => (prev === steeringMessage ? '' : prev))
      }
    }

    // The words were consumed by a lane that can no longer hand them back;
    // leave the failure in the transcript that asked for them.
    const noteDropped = (detail: string) => {
      if (!stillOurs()) {
        appendDirectMessage(key, { role: 'system', text: uiText('gui.panel.error_x', '', { detail }) })
      }
    }

    // The failure row stays readable later, so name the cause that still holds.
    // Back on the pane the words were typed in, the draft may still be gone
    // because leaving that pane reset it, which is not the user typing since.
    const staleReason = () => {
      if (screenIdRef.current !== submittedFrom) {
        return 'the pane changed'
      }

      return paneResetRef.current === submittedPaneReset ? 'the composer moved on' : 'the pane was reset'
    }

    const deliver = (text: string, note?: string) => {
      // Echo before dispatch: the send marks the instance running before it
      // awaits the server, and the live read that follows already carries this
      // prompt; an echo appended after that read would draw the words twice. A
      // refused send removes this exact row again.
      const echo = { role: 'user' as const, text }
      appendDirectMessage(key, echo)
      // Taken after the append: a read that rebuilds the transcript since then
      // takes this same object over when it carries the same content, and a
      // refused send must leave the row the record owns; see
      // `removeDirectMessage`.
      const echoRevision = transcriptRevision(key)
      scrollIfCurrent()

      sendDirect(target, text)
        .then(() => {
          if (note !== undefined) {
            flashIfCurrent(note)
          }
        })
        .catch((e: Error) => {
          removeDirectMessage(key, echo, echoRevision)
          // A refusal can hand the words back only while this submit still owns
          // the composer; after an edit or a move, name the cause that holds.
          const detail = stillOurs()
            ? e.message
            : `send failed: ${e.message}; the draft was not restored because ${staleReason()}`
          appendDirectMessage(key, { role: 'system', text: uiText('gui.panel.error_x', '', { detail }) })
          flashIfCurrent(`send failed: ${e.message}`)
          restore()
        })
    }

    setDraft('')
    setDraftPin(null)

    // Mid-turn the words are merged into the run rather than queued behind it:
    // a second prompt would serialise on the instance's handle behind a wait
    // with no bound. The run announces the merged words itself (a user row on
    // its live transcript), so nothing is echoed here; a refusal hands the
    // text back to the draft rather than losing it.
    if (!working && listed) {
      return deliver(content)
    }

    steeringEpochRef.current = epoch
    setFlash(steeringMessage)
    rpc<SubagentsInstanceSteerResult>('subagents.instance.steer', {
      agent: target.agent,
      handle: target.handle,
      session_key: readSid() ?? '',
      text: content
    })
      .then(r => {
        clearStaleSteering()

        if (r?.status === 'injected') {
          flashIfCurrent(`steer landed — ${name} reads it before its next step`)
          scrollIfCurrent()
        } else if (r?.status === 'unsupported') {
          noteDropped(
            `${name} cannot take a message mid-turn; the draft was not restored because ${staleReason()}`
          )
          restore()
          flashIfCurrent(`${name} cannot take a message mid-turn; send it once the run lands`)
        } else if (r?.status === 'no_turn') {
          // The run ended between the keystroke and the call: nothing to merge
          // into, so the words go as the next turn -- and only a confirmed
          // send says they went.
          deliver(content, `no turn to steer — sent to ${name}`)
        } else {
          // A status the contract does not define is not a send.
          noteDropped(
            `steer failed: unexpected answer from ${name}; the draft was not restored because ${staleReason()}`
          )
          restore()
          flashIfCurrent(`steer failed: unexpected answer from ${name}; draft kept`)
        }
      })
      .catch((e: Error) => {
        clearStaleSteering()
        noteDropped(`steer failed: ${e.message}; the draft was not restored because ${staleReason()}`)
        restore()
        flashIfCurrent(`steer failed: ${e.message}`)
      })
  }

  // ── Input ──────────────────────────────────────────────────────────

  const detailPageSize = Math.max(4, rowsH - 2)
  const wheelDetailDy = 3
  const scrollDetail = (dy: number) => detailScrollRef.current?.scrollBy(dy)

  useInput((ch, key) => {
    // Composer focused: letters are the prompt's. Esc clears a draft before it
    // leaves, so a half-typed message is never lost to a reflex; Tab hands the
    // keys to the pane; paging and the wheel still scroll the conversation.
    if (composerOn && composing) {
      if (key.escape) {
        if (draft.length > 0) {
          draftEpochRef.current += 1
          setDraft('')
          setDraftPin(null)
        } else {
          setMode('list')
        }
        return
      }

      if (key.tab) {
        return setComposing(false)
      }

      if (key.pageUp || key.wheelUp) {
        return scrollDetail(key.pageUp ? -detailPageSize : -wheelDetailDy)
      }

      if (key.pageDown || key.wheelDown) {
        return scrollDetail(key.pageDown ? detailPageSize : wheelDetailDy)
      }

      return
    }

    if (composerOn && key.tab) {
      return setComposing(true)
    }

    if (ch === 'q') {
      return closeWithCleanup()
    }

    if (key.escape) {
      return mode === 'detail' ? setMode('list') : closeWithCleanup()
    }

    // Shared actions (both modes).
    if (ch === '<' || ch === '[') {
      return stepHistory(1)
    }

    if (ch === '>' || ch === ']') {
      return stepHistory(-1)
    }

    if (ch === 'p') {
      return togglePause()
    }

    if (ch === 'x' && selected) {
      // subagent.interrupt reaches spawns only; a graph node stops with its run.
      if (selected.item.liveRef?.kind === 'dag') {
        return setFlash('graph nodes stop with their run — no per-node kill')
      }

      return killOne(selected.item.id)
    }

    if (ch === 'X' && selected) {
      if (selected.item.liveRef?.kind === 'dag') {
        return setFlash('graph nodes stop with their run — no per-node kill')
      }

      return killSubtree(selected)
    }

    if (mode === 'detail') {
      if (key.leftArrow || ch === 'h') {
        return setMode('list')
      }

      if (key.pageUp || (key.ctrl && ch === 'u')) {
        return scrollDetail(-detailPageSize)
      }

      if (key.pageDown || (key.ctrl && ch === 'd')) {
        return scrollDetail(detailPageSize)
      }

      if (key.wheelUp) {
        return scrollDetail(-wheelDetailDy)
      }

      if (key.wheelDown) {
        return scrollDetail(wheelDetailDy)
      }

      if (key.upArrow || ch === 'k') {
        return scrollDetail(-2)
      }

      if (key.downArrow || ch === 'j') {
        return scrollDetail(2)
      }

      if (ch === 'g') {
        return detailScrollRef.current?.scrollTo(0)
      }

      if (ch === 'G') {
        return detailScrollRef.current?.scrollToBottom?.()
      }

      return
    }

    // List mode.
    if ((key.return || key.rightArrow || ch === 'l') && selected) {
      return setMode('detail')
    }

    if (key.upArrow || ch === 'k' || key.wheelUp) {
      return setCursor(c => Math.max(0, c - 1))
    }

    if (key.downArrow || ch === 'j' || key.wheelDown) {
      return setCursor(c => Math.min(Math.max(0, rows.length - 1), c + 1))
    }

    if (ch === 'g') {
      return setCursor(0)
    }

    if (ch === 'G') {
      return setCursor(Math.max(0, rows.length - 1))
    }

    if (ch === 's') {
      return setSort(m => cycle(SORT_ORDER, m))
    }

    if (ch === 'f') {
      return setFilter(m => cycle(FILTER_ORDER, m))
    }
  })

  // ── Header assembly ────────────────────────────────────────────────

  const mix = Object.entries(
    subagents.reduce<Record<string, number>>((acc, it) => {
      const key = it.model ? it.model.split('/').pop()! : 'inherit'
      acc[key] = (acc[key] ?? 0) + 1

      return acc
    }, {})
  )
    .sort((a, b) => b[1] - a[1])
    .slice(0, 4)
    .map(([k, v]) => `${k}×${v}`)
    .join(' · ')

  const capsLabel = delegation.maxSpawnDepth
    ? `caps d${delegation.maxSpawnDepth}/${delegation.maxConcurrentChildren ?? '?'}`
    : ''

  const title =
    replayMode && effectiveSnapshot
      ? `${
          historyIndex > 0
            ? uiText('gui.panel.replay_x', '', { i: historyIndex, n: history.length })
            : uiText('gui.panel.last_turn')
        } · finished ${new Date(effectiveSnapshot.finishedAt).toLocaleTimeString()}`
      : `Spawn tree${delegation.paused ? ' · ⏸ paused' : ''}`

  const metaLine = [formatSummary(totals), spark, capsLabel, mix ? `· ${mix}` : ''].filter(Boolean).join('  ')

  const controlsHint = replayMode
    ? ' · controls locked'
    : ` · x kill · X subtree · p ${delegation.paused ? 'resume' : 'pause'}`

  // ── Rendering ──────────────────────────────────────────────────────

  if (diffPair) {
    return <DiffView cols={cols} onClose={closeWithCleanup} pair={diffPair} t={t} />
  }

  return (
    <Box alignItems="stretch" flexDirection="column" flexGrow={1} paddingX={1} paddingY={1}>
      <Box flexDirection="column" marginBottom={1}>
        <Text wrap="truncate-end">
          <Text bold color={replayMode ? t.color.muted : t.color.primary}>
            {title}
          </Text>
          {metaLine ? (
            <Text color={t.color.muted}>
              {'   '}
              {metaLine}
            </Text>
          ) : null}
        </Text>
      </Box>

      {rows.length === 0 ? (
        <Box flexDirection="column" flexGrow={1}>
          <Text color={t.color.muted}>No delegated runs. spawn and run_subagent_dag populate this view live.</Text>
        </Box>
      ) : mode === 'list' ? (
        <Box flexDirection="column" flexGrow={1} flexShrink={1} minHeight={0}>
          <GanttStrip cols={cols} cursor={cursor} flatNodes={rows} maxRows={6} now={now} t={t} />

          <Box flexDirection="column" flexGrow={0} flexShrink={0} overflow="hidden">
            {rows.slice(listWindowStart, listWindowStart + rowsH).map((node, i) => (
              <ListRow
                active={listWindowStart + i === cursor}
                index={listWindowStart + i}
                key={node.item.id}
                node={node}
                peak={peak}
                t={t}
                width={cols}
              />
            ))}
          </Box>
        </Box>
      ) : (
        /* flexBasis 0 is load-bearing. With an auto basis, yoga sizes this row
           by measuring its content with no height bound, and a later pass that
           hits the row's layout cache leaves the ScrollBox at that content
           height for one frame -- the pane then shows its top and snaps back.
           It fired on exactly the composer keystrokes that re-measure a
           sibling (a draft ending in a space); a fixed basis needs no measure. */
        <Box flexBasis={0} flexDirection="row" flexGrow={1} flexShrink={1} minHeight={0}>
          <ScrollBox flexDirection="column" flexGrow={1} flexShrink={1} ref={detailScrollRef}>
            <Box flexDirection="column" paddingBottom={4} paddingRight={1}>
              {detailNode ? (
                <Detail
                  cols={cols}
                  conversation={conversation}
                  gw={gw}
                  id={detailId}
                  live={conversationWorking}
                  node={detailNode}
                  rpc={rpc}
                  t={t}
                />
              ) : null}
            </Box>
          </ScrollBox>

          <NoSelect flexShrink={0} marginLeft={1}>
            <OverlayScrollbar scrollRef={detailScrollRef} t={t} tick={now} />
          </NoSelect>
        </Box>
      )}

      {/* Pinned height, like the footer: this sits under the flexGrow pane, and
          a row that changes height resizes the pane above it and repaints the
          screen. A draft longer than the row is clipped rather than wrapped. */}
      {composerOn && conversation ? (
        <Box flexDirection="row" flexShrink={0} height={1} marginTop={1} overflow="hidden">
          <Text bold color={composing ? t.color.accent : t.color.muted}>
            {'› '}
          </Text>
          <Box flexGrow={1} height={1} overflow="hidden">
            <TextInput
              columns={Math.max(20, cols - 4)}
              focus={composing}
              onChange={next => {
                draftEpochRef.current += 1
                setDraft(next)
                if (next.length > 0 && !draftPin && conversation) {
                  setDraftPin({ conversation, rowId: selected?.item.id ?? '' })
                } else if (next.length === 0) {
                  setDraftPin(null)
                }
              }}
              onSubmit={sendToInstance}
              placeholder={
                composing
                  ? `message ${conversation.target.agent}/${conversation.target.handle} · Enter to ${
                      conversationWorking ? 'steer the running turn' : steerFirst ? 'steer, else send' : 'send'
                    }`
                  : 'Tab to type'
              }
              value={draft}
            />
          </Box>
        </Box>
      ) : null}

      {/* Two rows, always: the flash line is drawn empty rather than omitted,
          and no hint names state that changes on a keystroke -- the footer
          that said what Esc would do to the draft changed length on exactly
          the keys that empty or fill it, and flickered the pane on each. */}
      <Box flexDirection="column" flexShrink={0} height={2} marginTop={1}>
        <Text color={t.color.accent} wrap="truncate-end">
          {flash || ' '}
        </Text>

        {mode === 'list' ? (
          <Text color={t.color.muted} wrap="truncate-end">
            ↑↓/jk move · g/G top/bottom · Enter/→ open detail{controlsHint} · s sort:{SORT_LABEL[sort]} · f filter:
            {FILTER_LABEL[filter]}
            {history.length > 0 ? ` · [ / ] history ${historyIndex}/${history.length}` : ''}
            {' · q close'}
          </Text>
        ) : composerOn && composing ? (
          <Text color={t.color.muted} wrap="truncate-end">
            Enter {conversationWorking ? 'steer' : steerFirst ? 'steer, else send' : 'send'} · Tab pane keys ·
            PgUp/PgDn page · Esc clear draft / back to list
          </Text>
        ) : (
          <Text color={t.color.muted} wrap="truncate-end">
            ↑↓/jk scroll · PgUp/PgDn page · g/G top/bottom{composerOn ? ' · Tab type' : ''} · Esc/← back to list
            {controlsHint} · q close
          </Text>
        )}
      </Box>
    </Box>
  )
}

interface AgentsOverlayProps {
  focusId?: null | string
  gw: GatewayClient
  initialHistoryIndex?: number
  onClose: () => void
  t: Theme
}

export const closeAgentsOverlay = () => patchOverlayState({ agents: false })
export const openAgentsOverlay = () => patchOverlayState({ agents: true })
/** Open straight into one row's detail — what a Live Agents Strip row click does. */
export const openAgentsOverlayAt = (id: string) => patchOverlayState({ agents: true, agentsFocusId: id })
