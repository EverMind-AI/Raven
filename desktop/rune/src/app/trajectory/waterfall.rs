//! The trajectory waterfall's pure model: agents, their turns and rows, the
//! folded time axis, and the incremental index the page refreshes from.

use std::collections::{BTreeMap, BTreeSet};

use std::sync::Arc;

use serde_json::Value;

use crate::clock;
use crate::clock::parse_ms;
use crate::protocol::TrajectoryEntry;

pub const LIVE_WINDOW_MS: i64 = 30 * 60_000;
pub const IDLE_MS: i64 = 60_000;
pub const TRAIL_PAD: f64 = 0.02;
pub const STRIP_FOLD_PX: f64 = 36.0;
const STRIP_FOLD_SHARE: f64 = 1.0 / 3.0;
pub const REPLAY_MS: f64 = 15_000.0;
pub const CATCH_UP_RATE: f64 = 2.0;
pub const LABEL_PX: f64 = 90.0;

#[derive(Clone, Debug, PartialEq)]
pub struct WaterfallRow {
    pub entry: Arc<TrajectoryEntry>,
    pub start: i64,
    pub end: i64,
}

#[derive(Clone, Debug, PartialEq)]
pub struct WaterfallTurn {
    pub id: String,
    pub ordinal: usize,
    pub preview: Option<String>,
    pub start: i64,
    pub end: i64,
    pub reported_from: Option<String>,
    pub failure: bool,
    pub rows: Arc<[WaterfallRow]>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct WaterfallAgent {
    pub key: String,
    pub scope: Option<String>,
    pub scopes: Vec<Option<String>>,
    pub door: Option<Arc<TrajectoryEntry>>,
    pub start: i64,
    pub end: i64,
    pub turns: Vec<WaterfallTurn>,
    pub loose: Vec<WaterfallRow>,
    pub busy: Vec<Interval>,
    pub dispatched_by: Option<usize>,
    /// The agent holding the row that opened this worker, and when it was sent.
    pub dispatch_holder: Option<usize>,
    pub dispatch_at: Option<i64>,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Waterfall {
    pub agents: Vec<WaterfallAgent>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ActivityKind {
    Failure,
    Subagent,
    Model,
    Tool,
    Waiting,
    Input,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Segment {
    pub start: i64,
    pub end: i64,
    pub kind: ActivityKind,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct AgentCounts {
    pub main: usize,
    pub sub: usize,
}

#[derive(Clone, Debug, PartialEq)]
pub struct ToolShare {
    pub name: String,
    pub share: f64,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Figures {
    pub start: i64,
    pub end: i64,
    pub agents: AgentCounts,
    pub turns: usize,
    pub median_turn: Option<i64>,
    pub llm_calls: usize,
    pub model_share: Option<f64>,
    pub tool_calls: usize,
    pub top_tools: Vec<ToolShare>,
    pub errors: usize,
    pub first_error: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct ActivityBucket {
    pub start: i64,
    pub end: i64,
    pub llm: usize,
    pub tool: usize,
    pub failed: bool,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Viewport {
    pub from: f64,
    pub to: f64,
}

#[derive(Clone, Debug, PartialEq)]
pub struct ClockTick {
    pub left: f64,
    pub time: i64,
    pub major: bool,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Replay {
    pub at: i64,
    pub pressed: Option<i64>,
    pub played: f64,
    pub duration: f64,
}

#[derive(Clone, Debug, PartialEq)]
pub struct TurnBreakdown {
    pub total: i64,
    pub model_calls: usize,
    pub model_ms: i64,
    pub tool_calls: usize,
    pub tool_ms: i64,
    pub subagent_ms: i64,
    pub failure_ms: i64,
    pub waiting_ms: i64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FoldSide {
    Earlier,
    Later,
}

impl FoldSide {
    pub fn key(self) -> &'static str {
        match self {
            Self::Earlier => "earlier",
            Self::Later => "later",
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        match key {
            "earlier" => Some(Self::Earlier),
            "later" => Some(Self::Later),
            _ => None,
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct WindowText {
    pub day: String,
    pub from: String,
    pub to: String,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Interval {
    pub start: i64,
    pub end: i64,
}

#[derive(Clone, Debug, PartialEq)]
pub struct AxisGap {
    pub start: i64,
    pub end: i64,
    pub from: f64,
    pub to: f64,
}

#[derive(Clone, Debug, Default, PartialEq)]
struct Piece {
    start: i64,
    end: i64,
    from: f64,
    to: f64,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct TimeAxis {
    pub start: i64,
    pub end: i64,
    pub length: f64,
    pub gaps: Vec<AxisGap>,
    pieces: Vec<Piece>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct AxisTick {
    pub left: f64,
    pub time: i64,
}

#[derive(Clone, Debug, PartialEq)]
pub enum DisplayRow {
    Agent {
        key: String,
        agent: usize,
    },
    Turn {
        key: String,
        agent: usize,
        turn: usize,
    },
    Span {
        key: String,
        agent: usize,
        turn: Option<usize>,
        row: usize,
    },
    Fold {
        key: String,
        side: FoldSide,
        agents: Vec<usize>,
    },
}

pub fn meta_str<'a>(entry: &'a TrajectoryEntry, key: &str) -> Option<&'a str> {
    entry
        .meta
        .get(key)
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
}

pub fn scope_title(door: Option<&TrajectoryEntry>) -> String {
    let agent = door.and_then(|entry| meta_str(entry, "agent"));
    let label = door.and_then(|entry| meta_str(entry, "label"));
    if let (Some(agent), Some(label)) = (agent, label) {
        return format!("{agent} \u{00b7} {label}");
    }
    label
        .or_else(|| door.and_then(|entry| meta_str(entry, "task_id")))
        .or_else(|| door.and_then(|entry| meta_str(entry, "tool")))
        .unwrap_or("Sub-agent")
        .to_owned()
}

pub fn call_name(entry: &TrajectoryEntry) -> String {
    if entry.kind.starts_with("tool.")
        && let Some(tool) = meta_str(entry, "tool")
    {
        return tool.to_owned();
    }
    if entry.kind.starts_with("llm.") {
        return match entry.kind.as_str() {
            "llm.input" => "LLM input".into(),
            "llm.thinking" => "Thinking".into(),
            "llm.output" => "LLM output".into(),
            other => other.to_owned(),
        };
    }
    entry
        .preview
        .clone()
        .filter(|preview| !preview.trim().is_empty())
        .unwrap_or_else(|| entry.span_name.clone())
}

pub fn call_subject(entry: &TrajectoryEntry) -> Option<String> {
    if entry.kind.starts_with("llm.") {
        return meta_str(entry, "model").map(str::to_owned);
    }
    if entry.kind.starts_with("tool.") {
        let tool = meta_str(entry, "tool")?;
        let said = entry.preview.as_deref().unwrap_or_default();
        let prefix = format!("{tool}: ");
        let space = format!("{tool} ");
        let rest = if let Some(rest) = said.strip_prefix(&prefix) {
            rest
        } else if let Some(rest) = said.strip_prefix(&space) {
            rest
        } else {
            said
        };
        return (!rest.trim().is_empty()).then(|| rest.to_owned());
    }
    (!entry.span_name.is_empty()).then(|| entry.span_name.clone())
}

fn stamp(value: Option<&str>) -> Option<i64> {
    value.and_then(parse_ms)
}

pub fn entry_start(entry: &TrajectoryEntry) -> i64 {
    stamp(entry.operation_start.as_deref())
        .or_else(|| parse_ms(&entry.event_time))
        .or_else(|| stamp(entry.operation_end.as_deref()))
        .unwrap_or(0)
}

pub fn entry_end(entry: &TrajectoryEntry, now: i64) -> i64 {
    if entry.operation_status == "running" && is_live(entry, now) {
        return now.max(entry_start(entry));
    }
    let start = entry_start(entry);
    stamp(entry.operation_end.as_deref())
        .or_else(|| is_live(entry, now).then_some(now))
        .or_else(|| parse_ms(&entry.event_time))
        .unwrap_or(start)
        .max(start)
}

pub fn is_live(entry: &TrajectoryEntry, now: i64) -> bool {
    if entry.operation_status == "running" {
        let heard = stamp(entry.operation_end.as_deref()).unwrap_or_else(|| entry_start(entry));
        return now - heard <= LIVE_WINDOW_MS;
    }
    if entry.operation_end.is_some() {
        return false;
    }
    now - entry_start(entry) <= LIVE_WINDOW_MS
}

fn build_turn(id: &str, rows: Arc<[WaterfallRow]>) -> WaterfallTurn {
    let start = rows[0].start;
    let end = rows
        .iter()
        .find(|row| row.entry.slot == "turn.output")
        .map(|row| row.end)
        .unwrap_or_else(|| rows.iter().map(|row| row.end).max().unwrap_or(start));
    let first = rows.iter().find(|row| row.entry.turn_start);
    WaterfallTurn {
        id: id.to_owned(),
        ordinal: 0,
        preview: first.unwrap_or(&rows[0]).entry.preview.clone(),
        start,
        end,
        reported_from: first.and_then(|row| row.entry.dispatched_by_subagent_scope.clone()),
        failure: rows.iter().any(|row| row.entry.failure_entry),
        rows,
    }
}

fn agent_identity(scope: Option<&String>, door: Option<&TrajectoryEntry>) -> (String, bool) {
    let Some(scope) = scope else {
        return ("main".into(), false);
    };
    if let Some(instance) = door.and_then(|entry| meta_str(entry, "instance")) {
        return (format!("agent:{instance}"), false);
    }
    if let Some(agent) = door.and_then(|entry| meta_str(entry, "agent")) {
        return (format!("agent:{agent}"), true);
    }
    (format!("scope:{scope}"), false)
}

fn fold_agents(parts: Vec<WaterfallAgent>) -> Vec<WaterfallAgent> {
    struct Group {
        by_name: bool,
        runs: Vec<WaterfallAgent>,
    }
    let mut identities: BTreeMap<String, Group> = BTreeMap::new();
    for part in parts {
        let (key, by_name) = agent_identity(part.scope.as_ref(), part.door.as_deref());
        identities
            .entry(key)
            .or_insert_with(|| Group {
                by_name,
                runs: Vec::new(),
            })
            .runs
            .push(part);
    }
    let mut groups: Vec<(String, Vec<WaterfallAgent>)> = Vec::new();
    let by_start = |a: &WaterfallAgent, b: &WaterfallAgent| {
        a.start.cmp(&b.start).then_with(|| a.scope.cmp(&b.scope))
    };
    for (key, mut group) in identities {
        group.runs.sort_by(by_start);
        if !group.by_name {
            groups.push((key, group.runs));
            continue;
        }
        let mut lanes: Vec<Vec<WaterfallAgent>> = Vec::new();
        for run in group.runs {
            if let Some(lane) = lanes
                .iter_mut()
                .find(|lane| lane.last().is_some_and(|last| last.end <= run.start))
            {
                lane.push(run);
            } else {
                lanes.push(vec![run]);
            }
        }
        for (at, lane) in lanes.into_iter().enumerate() {
            let lane_key = if at == 0 {
                key.clone()
            } else {
                format!("scope:{}", lane[0].scope.as_deref().unwrap_or_default())
            };
            groups.push((lane_key, lane));
        }
    }
    let mut agents: Vec<WaterfallAgent> = groups
        .into_iter()
        .map(|(key, runs)| {
            let mut turns: Vec<WaterfallTurn> = Vec::new();
            for part in &runs {
                for turn in &part.turns {
                    let mut turn = turn.clone();
                    if let Some(scope) = &part.scope {
                        turn.id = format!("{scope}/{}", turn.id);
                    }
                    turns.push(turn);
                }
            }
            turns.sort_by(|a, b| a.start.cmp(&b.start).then_with(|| a.id.cmp(&b.id)));
            for (index, turn) in turns.iter_mut().enumerate() {
                turn.ordinal = index + 1;
            }
            let mut loose: Vec<WaterfallRow> = runs
                .iter()
                .flat_map(|part| part.loose.iter().cloned())
                .collect();
            loose.sort_by(|a, b| {
                a.start
                    .cmp(&b.start)
                    .then_with(|| a.entry.entry_id.cmp(&b.entry.entry_id))
            });
            let first = runs.first().expect("a lane has a run");
            WaterfallAgent {
                key,
                scope: first.scope.clone(),
                scopes: runs.iter().map(|part| part.scope.clone()).collect(),
                door: runs.iter().find_map(|part| part.door.clone()),
                start: runs.iter().map(|part| part.start).min().unwrap_or(0),
                end: runs.iter().map(|part| part.end).max().unwrap_or(0),
                turns,
                loose,
                busy: Vec::new(),
                dispatched_by: None,
                dispatch_holder: None,
                dispatch_at: None,
            }
        })
        .collect();
    let mut dispatches = BTreeMap::new();
    for agent in &agents {
        for turn in &agent.turns {
            for row in turn.rows.iter() {
                if let Some(scope) = &row.entry.opens_subagent_scope {
                    dispatches.insert(scope.clone(), turn.ordinal);
                }
            }
        }
    }
    for agent in &mut agents {
        agent.dispatched_by = agent
            .scope
            .as_ref()
            .and_then(|s| dispatches.get(s))
            .copied();
        agent.busy = busy_runs(agent);
    }
    agents.sort_by(|a, b| match (a.scope.is_none(), b.scope.is_none()) {
        (true, false) => std::cmp::Ordering::Less,
        (false, true) => std::cmp::Ordering::Greater,
        _ => a.start.cmp(&b.start).then_with(|| a.key.cmp(&b.key)),
    });
    let mut holders: BTreeMap<String, (usize, i64)> = BTreeMap::new();
    for (at, agent) in agents.iter().enumerate() {
        for turn in &agent.turns {
            for row in turn.rows.iter() {
                if let Some(scope) = &row.entry.opens_subagent_scope {
                    holders
                        .entry(scope.clone())
                        .or_insert_with(|| (at, row.start));
                }
            }
        }
        for row in &agent.loose {
            if let Some(scope) = &row.entry.opens_subagent_scope {
                holders
                    .entry(scope.clone())
                    .or_insert_with(|| (at, row.start));
            }
        }
    }
    for agent in &mut agents {
        if let Some((holder, at)) = agent.scope.as_ref().and_then(|scope| holders.get(scope)) {
            agent.dispatch_holder = Some(*holder);
            agent.dispatch_at = Some(*at);
        }
    }
    agents
}

pub fn build_waterfall(entries: &[TrajectoryEntry], now: i64) -> Waterfall {
    let mut index = WaterfallIndex::new(now);
    index.add(entries);
    index.waterfall()
}

fn busy_runs(agent: &WaterfallAgent) -> Vec<Interval> {
    merge_intervals(
        agent
            .turns
            .iter()
            .map(|turn| Interval {
                start: turn.start,
                end: turn.end,
            })
            .chain(agent.loose.iter().map(|row| Interval {
                start: row.start,
                end: row.end,
            }))
            .collect(),
    )
}

pub fn segment_of(entry: &TrajectoryEntry) -> ActivityKind {
    if entry.failure_entry || entry.operation_status == "error" {
        return ActivityKind::Failure;
    }
    if entry.opens_subagent_scope.is_some() {
        return ActivityKind::Subagent;
    }
    if entry.kind == "user.input" {
        return ActivityKind::Input;
    }
    if entry.kind.starts_with("llm.") {
        return ActivityKind::Model;
    }
    if entry.kind.starts_with("tool.") {
        return ActivityKind::Tool;
    }
    ActivityKind::Waiting
}

const PRIORITY: [ActivityKind; 5] = [
    ActivityKind::Failure,
    ActivityKind::Subagent,
    ActivityKind::Model,
    ActivityKind::Tool,
    ActivityKind::Waiting,
];

fn rank_of(kind: ActivityKind) -> Option<usize> {
    match kind {
        ActivityKind::Input => None,
        other => PRIORITY.iter().position(|candidate| *candidate == other),
    }
}

pub fn turn_segments(turn: &WaterfallTurn) -> Vec<Segment> {
    if turn.end <= turn.start {
        return Vec::new();
    }
    let mut edges: Vec<(i64, i32, usize)> = Vec::new();
    for row in turn.rows.iter() {
        let Some(rank) = rank_of(segment_of(&row.entry)) else {
            continue;
        };
        let from = turn.start.max(row.start);
        let to = turn.end.min(row.end);
        if to <= from {
            continue;
        }
        edges.push((from, 1, rank));
        edges.push((to, -1, rank));
    }
    edges.sort_by_key(|edge| edge.0);
    let mut open = [0i32; 5];
    let mut segments: Vec<Segment> = Vec::new();
    let mut from = turn.start;
    let mut paint = |to: i64, open: &[i32], segments: &mut Vec<Segment>| {
        if to <= from {
            return;
        }
        let kind = open
            .iter()
            .position(|count| *count > 0)
            .map(|rank| PRIORITY[rank])
            .unwrap_or(ActivityKind::Waiting);
        if let Some(last) = segments.last_mut()
            && last.kind == kind
            && last.end == from
        {
            last.end = to;
        } else {
            segments.push(Segment {
                start: from,
                end: to,
                kind,
            });
        }
        from = to;
    };
    let mut at = 0;
    while at < edges.len() {
        let when = edges[at].0;
        paint(when, &open, &mut segments);
        while at < edges.len() && edges[at].0 == when {
            open[edges[at].2] += edges[at].1;
            at += 1;
        }
    }
    paint(turn.end, &open, &mut segments);
    segments
}

pub fn summarize(waterfall: &Waterfall, entries: &[TrajectoryEntry], now: i64) -> Figures {
    let mut figures = Figures::default();
    let mut start = i64::MAX;
    let mut end = i64::MIN;
    let mut lengths: Vec<i64> = Vec::new();
    let mut turn_time: i64 = 0;
    let mut model_time: i64 = 0;
    for agent in &waterfall.agents {
        if agent.scope.is_none() {
            figures.agents.main += 1;
        } else {
            figures.agents.sub += 1;
        }
        start = start.min(agent.start);
        end = end.max(agent.end);
        for turn in &agent.turns {
            lengths.push(turn.end - turn.start);
            turn_time += turn.end - turn.start;
            for segment in turn_segments(turn) {
                if segment.kind == ActivityKind::Model {
                    model_time += segment.end - segment.start;
                }
            }
        }
    }
    figures.start = if start == i64::MAX { 0 } else { start };
    figures.end = if end == i64::MIN { 0 } else { end };
    figures.turns = lengths.len();
    figures.median_turn = median(&lengths);
    figures.model_share = (turn_time > 0).then(|| (model_time as f64 / turn_time as f64).min(1.0));
    figures.llm_calls = entries
        .iter()
        .filter(|entry| entry.kind.starts_with("llm."))
        .map(|entry| (entry.trace_id.as_str(), entry.span_id.as_str()))
        .collect::<BTreeSet<_>>()
        .len();
    let mut tool_names: BTreeMap<(&str, &str), Option<&str>> = BTreeMap::new();
    let mut first_error: Option<&TrajectoryEntry> = None;
    for entry in entries {
        if entry.kind.starts_with("tool.") {
            let slot = tool_names
                .entry((entry.trace_id.as_str(), entry.span_id.as_str()))
                .or_insert(None);
            if slot.is_none() {
                *slot = meta_str(entry, "tool");
            }
        }
        if !entry.failure_entry {
            continue;
        }
        figures.errors += 1;
        if first_error.is_none_or(|held| entry_start(entry) < entry_start(held)) {
            first_error = Some(entry);
        }
    }
    figures.tool_calls = tool_names.len();
    let mut per_tool: BTreeMap<&str, usize> = BTreeMap::new();
    for name in tool_names.values().flatten() {
        *per_tool.entry(name).or_default() += 1;
    }
    let mut top: Vec<ToolShare> = per_tool
        .into_iter()
        .map(|(name, calls)| ToolShare {
            name: name.to_owned(),
            share: calls as f64 / tool_names.len() as f64,
        })
        .collect();
    top.sort_by(|a, b| {
        b.share
            .partial_cmp(&a.share)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| a.name.cmp(&b.name))
    });
    top.truncate(2);
    figures.top_tools = top;
    figures.first_error = first_error.map(|entry| entry.entry_id.clone());
    let _ = now;
    figures
}

fn median(values: &[i64]) -> Option<i64> {
    if values.is_empty() {
        return None;
    }
    let mut sorted = values.to_vec();
    sorted.sort_unstable();
    let middle = sorted.len() >> 1;
    Some(if sorted.len() % 2 == 1 {
        sorted[middle]
    } else {
        (sorted[middle - 1] + sorted[middle]) / 2
    })
}

fn merge_intervals(mut intervals: Vec<Interval>) -> Vec<Interval> {
    intervals.retain(|interval| interval.end >= interval.start);
    intervals.sort_by_key(|interval| interval.start);
    let mut merged: Vec<Interval> = Vec::new();
    for interval in intervals {
        if let Some(last) = merged.last_mut()
            && interval.start <= last.end
        {
            last.end = last.end.max(interval.end);
            continue;
        }
        merged.push(interval);
    }
    merged
}

struct AxisOptions {
    idle_ms: i64,
    gap_width: Option<f64>,
    pad: f64,
}

fn axis_of(runs: &[Interval], options: AxisOptions) -> TimeAxis {
    if runs.is_empty() {
        return TimeAxis {
            start: 0,
            end: 0,
            length: 1.0,
            gaps: Vec::new(),
            pieces: Vec::new(),
        };
    }
    let active: i64 = runs.iter().map(|run| run.end - run.start).sum();
    let gap_width = options
        .gap_width
        .unwrap_or_else(|| (active as f64 / 50.0).clamp(1_000.0, 15_000.0));
    let idle_ms = options.idle_ms;
    let pad = options.pad;
    let start = runs[0].start;
    let end = runs
        .last()
        .map(|run| run.end)
        .unwrap_or(start)
        .max(start + 1);
    let mut pieces: Vec<Piece> = Vec::new();
    let mut gaps: Vec<AxisGap> = Vec::new();
    let mut position = 0.0;
    let mut append = |from: i64, to: i64, gap: bool| {
        if to <= from {
            return;
        }
        let width = if gap { gap_width } else { (to - from) as f64 };
        let piece = Piece {
            start: from,
            end: to,
            from: position,
            to: position + width,
        };
        if gap {
            gaps.push(AxisGap {
                start: from,
                end: to,
                from: piece.from,
                to: piece.to,
            });
        }
        pieces.push(piece);
        position += width;
    };
    let mut cursor = start;
    for run in runs {
        append(cursor, run.start, run.start - cursor > idle_ms);
        append(cursor.max(run.start), run.end, false);
        cursor = cursor.max(run.end);
    }
    append(cursor, end, end - cursor > idle_ms);
    let mut length = position;
    let pad_ms = if pad > 0.0 {
        (position * pad).round().max(1.0) as i64
    } else {
        0
    };
    if pad_ms > 0 {
        pieces.push(Piece {
            start: end,
            end: end + pad_ms,
            from: length,
            to: length + pad_ms as f64,
        });
        length += pad_ms as f64;
    }
    TimeAxis {
        start,
        end: end + pad_ms,
        length: length.max(1.0),
        gaps,
        pieces,
    }
}

pub fn create_axis(
    intervals: &[Interval],
    idle_ms: i64,
    gap_width: Option<f64>,
    pad: f64,
) -> TimeAxis {
    axis_of(
        &merge_intervals(intervals.to_vec()),
        AxisOptions {
            idle_ms,
            gap_width,
            pad,
        },
    )
}

pub fn build_axis(entries: &[TrajectoryEntry], now: i64) -> TimeAxis {
    let intervals: Vec<Interval> = entries
        .iter()
        .map(|entry| Interval {
            start: entry_start(entry),
            end: entry_end(entry, now),
        })
        .filter(|interval| interval.start != 0 || interval.end != 0)
        .collect();
    create_axis(&intervals, IDLE_MS, None, TRAIL_PAD)
}

impl TimeAxis {
    fn piece_at(&self, value: f64, from_end: bool) -> Option<&Piece> {
        let at = self.pieces.partition_point(|piece| {
            let edge = if from_end { piece.end as f64 } else { piece.to };
            edge < value
        });
        self.pieces.get(at).or_else(|| self.pieces.last())
    }

    pub fn project(&self, time: i64) -> f64 {
        let Some(piece) = self.piece_at(time as f64, true) else {
            return 0.0;
        };
        if time < piece.start {
            return piece.from;
        }
        if time > piece.end {
            return piece.to;
        }
        let span = (piece.end - piece.start).max(1) as f64;
        piece.from + ((time - piece.start) as f64 / span) * (piece.to - piece.from)
    }

    pub fn unproject(&self, target: f64) -> i64 {
        let Some(piece) = self.piece_at(target, false) else {
            return 0;
        };
        if target < piece.from {
            return piece.start;
        }
        if target > piece.to {
            return piece.end;
        }
        let span = (piece.to - piece.from).max(f64::EPSILON);
        piece.start + (((target - piece.from) / span) * (piece.end - piece.start) as f64) as i64
    }

    pub fn bar(&self, start: i64, end: i64) -> Option<(f64, f64)> {
        if self.length <= 0.0 {
            return None;
        }
        let a = self.project(start);
        let b = self.project(end).max(a);
        let left = (a / self.length).clamp(0.0, 1.0);
        let right = (b / self.length).clamp(0.0, 1.0);
        Some((left, (right - left).max(0.0)))
    }

    /// A real stretch drawn inside `view`, as fractions of the visible
    /// viewport, or None when it lies wholly outside it.
    pub fn bar_in(&self, view: Viewport, start: i64, end: i64) -> Option<(f64, f64)> {
        let span = view.to - view.from;
        if !(span > 0.0) {
            return None;
        }
        let a = self.project(start);
        let b = self.project(end).max(a);
        if b < view.from || a > view.to {
            return None;
        }
        let left = (a.max(view.from) - view.from) / span;
        let right = (b.min(view.to) - view.from) / span;
        Some((left, (right - left).max(0.0)))
    }

    /// Whether the whole session fits in `view`.
    pub fn whole_view() -> Viewport {
        Viewport { from: 0.0, to: 0.0 }
    }
}

pub fn clamp_viewport(viewport: Viewport, length: f64) -> Viewport {
    let width = length.min((viewport.to - viewport.from).max(length.min(1.0)));
    let from = viewport.from.clamp(0.0, (length - width).max(0.0));
    Viewport {
        from,
        to: from + width,
    }
}

pub fn zoom_viewport(viewport: Viewport, factor: f64, anchor: f64, length: f64) -> Viewport {
    let span = viewport.to - viewport.from;
    if !(span > 0.0) || !(factor > 0.0) {
        return clamp_viewport(viewport, length);
    }
    let ratio = ((anchor - viewport.from) / span).clamp(0.0, 1.0);
    let width = span / factor;
    let from = anchor - width * ratio;
    clamp_viewport(
        Viewport {
            from,
            to: from + width,
        },
        length,
    )
}

pub fn preset_window(axis: &TimeAxis, view: Viewport, length: i64) -> Option<(i64, i64)> {
    if axis.end - axis.start <= length {
        return None;
    }
    let mut middle = axis.unproject((view.from + view.to) / 2.0);
    if let Some(gap) = axis
        .gaps
        .iter()
        .find(|gap| gap.start < middle && middle < gap.end)
    {
        middle = if middle - gap.start < gap.end - middle {
            gap.start
        } else {
            gap.end
        };
    }
    let start = (middle - length / 2).clamp(axis.start, axis.end - length);
    Some((start, start + length))
}

/// The strip's own axis: the rows' working stretches, between their folds,
/// every fold `STRIP_FOLD_PX` wide at this width unless the folds would take
/// more than `STRIP_FOLD_SHARE` of it.
pub fn strip_axis(rows_axis: &TimeAxis, room: f64) -> TimeAxis {
    let end = rows_axis.unproject(rows_axis.length);
    let mut runs: Vec<Interval> = Vec::new();
    let mut from = rows_axis.start;
    for gap in &rows_axis.gaps {
        if gap.start > from {
            runs.push(Interval {
                start: from,
                end: gap.start,
            });
        }
        from = from.max(gap.end);
    }
    if end > from {
        runs.push(Interval { start: from, end });
    }
    if runs.is_empty() {
        runs.push(Interval {
            start: rows_axis.start,
            end: end.max(rows_axis.start + 1),
        });
    }
    let working: i64 = runs.iter().map(|run| run.end - run.start).sum();
    let folds = rows_axis.gaps.len();
    let fold_px = if folds > 0 {
        STRIP_FOLD_PX.min((room * STRIP_FOLD_SHARE) / folds as f64)
    } else {
        STRIP_FOLD_PX
    };
    let gap_width = (fold_px * working as f64) / (room - folds as f64 * fold_px).max(1.0);
    axis_of(
        &runs,
        AxisOptions {
            idle_ms: 0,
            gap_width: Some(gap_width),
            pad: 0.0,
        },
    )
}

const ACTIVITY_BUCKETS: [i64; 9] = [
    10_000, 30_000, 60_000, 120_000, 300_000, 600_000, 900_000, 1_800_000, 3_600_000,
];

/// The shortest bucket that still draws at least `min_px` wide at this width.
pub fn bucket_width(axis: &TimeAxis, width_px: f64) -> i64 {
    let per_px = axis.length / width_px.max(1.0);
    ACTIVITY_BUCKETS
        .iter()
        .copied()
        .find(|ms| *ms as f64 / per_px >= 6.0)
        .unwrap_or(*ACTIVITY_BUCKETS.last().expect("buckets"))
}

pub fn activity(
    entries: &[TrajectoryEntry],
    axis: &TimeAxis,
    bucket_ms: i64,
) -> Vec<ActivityBucket> {
    let bucket_ms = bucket_ms.max(1);
    let mut calls: BTreeMap<(&str, &str), (i64, bool)> = BTreeMap::new();
    let mut failures: Vec<i64> = Vec::new();
    for entry in entries {
        let is_llm = entry.kind.starts_with("llm.");
        let is_tool = entry.kind.starts_with("tool.");
        if is_llm || is_tool {
            let at = entry_start(entry);
            let slot = calls
                .entry((entry.trace_id.as_str(), entry.span_id.as_str()))
                .or_insert((at, is_llm));
            if at < slot.0 {
                *slot = (at, is_llm);
            }
        }
        if entry.failure_entry {
            failures.push(entry_start(entry));
        }
    }
    let mut buckets: BTreeMap<i64, ActivityBucket> = BTreeMap::new();
    let bucket_at = |at: i64| -> ActivityBucket {
        let index = (at - axis.start).div_euclid(bucket_ms);
        let start = axis.start + index * bucket_ms;
        ActivityBucket {
            start,
            end: start + bucket_ms,
            llm: 0,
            tool: 0,
            failed: false,
        }
    };
    for (at, is_llm) in calls.values() {
        let bucket = bucket_at(*at);
        let entry = buckets.entry(bucket.start).or_insert(bucket);
        if *is_llm {
            entry.llm += 1;
        } else {
            entry.tool += 1;
        }
    }
    for at in failures {
        let bucket = bucket_at(at);
        let entry = buckets.entry(bucket.start).or_insert(bucket);
        entry.failed = true;
    }
    buckets.into_values().collect()
}

const TICK_STEPS: [i64; 21] = [
    100, 200, 500, 1_000, 2_000, 5_000, 10_000, 15_000, 30_000, 60_000, 120_000, 300_000, 600_000,
    900_000, 1_800_000, 3_600_000, 7_200_000, 10_800_000, 21_600_000, 43_200_000, 86_400_000,
];

pub fn axis_ticks(axis: &TimeAxis, width_px: f64) -> Vec<AxisTick> {
    if axis.length <= 0.0 || width_px <= 0.0 {
        return Vec::new();
    }
    let wanted = axis.length * 90.0 / width_px.max(1.0);
    let step = TICK_STEPS
        .iter()
        .copied()
        .find(|step| *step as f64 >= wanted)
        .unwrap_or(*TICK_STEPS.last().expect("steps"));
    let from = axis.unproject(0.0);
    let to = axis.unproject(axis.length);
    let mut ticks = Vec::new();
    let mut time = from;
    let mut last_px = f64::NEG_INFINITY;
    while time <= to {
        let next_gap = axis.gaps.partition_point(|gap| gap.end <= time);
        if let Some(gap) = axis.gaps.get(next_gap).filter(|gap| gap.start < time) {
            time = from + ((gap.end - from - 1).div_euclid(step) + 1) * step;
            continue;
        }
        let left = axis.project(time) / axis.length;
        let px = left * width_px;
        if px - last_px >= 54.0 {
            last_px = px;
            ticks.push(AxisTick { left, time });
        }
        time += step;
    }
    ticks
}

/// The shortest round step that leaves a label its room.
pub fn step_for(view: Viewport, width_px: f64) -> i64 {
    let wanted = (view.to - view.from) * LABEL_PX / width_px.max(1.0);
    TICK_STEPS
        .iter()
        .copied()
        .find(|step| *step as f64 >= wanted)
        .unwrap_or(*TICK_STEPS.last().expect("steps"))
}

fn aligned(time: i64, step: i64) -> i64 {
    const HOUR: i64 = 3_600_000;
    let Some(day) = clock::from_epoch_ms(time) else {
        return time;
    };
    if step >= HOUR {
        let hour_step = step / HOUR;
        for k in 0..=4_000i64 {
            let hour = k * hour_step;
            let Some(at) = clock::local_time_ms(day.year, day.month, day.day, hour as i32) else {
                break;
            };
            if at >= time {
                let shown = clock::from_epoch_ms(at)
                    .is_some_and(|shown| shown.hour as i64 == hour % 24 && shown.minute == 0);
                if shown || hour % 24 == 0 {
                    return at;
                }
            }
        }
    }
    let midnight = clock::local_day_start_ms(time);
    let offset = (time - midnight).max(0);
    let steps = (offset + step - 1) / step;
    midnight + steps * step
}

fn at_midnight(time: i64) -> bool {
    clock::local_day_start_ms(time) == time
}

fn major_at(time: i64, step: i64) -> bool {
    const SECOND: i64 = 1_000;
    const MINUTE: i64 = 60 * SECOND;
    const HOUR: i64 = 60 * MINUTE;
    let Some(at) = clock::from_epoch_ms(time) else {
        return false;
    };
    if at.second != 0 || at.millis != 0 {
        return false;
    }
    if step < MINUTE {
        return true;
    }
    if at.minute != 0 {
        return false;
    }
    step < HOUR || at_midnight(time)
}

pub fn clock_ticks(axis: &TimeAxis, view: Viewport, width_px: f64) -> Vec<ClockTick> {
    let span = view.to - view.from;
    if !(span > 0.0) || !(width_px > 0.0) {
        return Vec::new();
    }
    let step = step_for(view, width_px);
    let from = axis.unproject(view.from);
    let to = axis.unproject(view.to);
    let mut ticks = Vec::new();
    let mut fold = 0usize;
    let mut last_px = f64::NEG_INFINITY;
    let mut time = aligned(from, step);
    let mut guard = 0usize;
    while time <= to && guard < 50_000 {
        guard += 1;
        while fold < axis.gaps.len() && axis.gaps[fold].end <= time {
            fold += 1;
        }
        if let Some(gap) = axis.gaps.get(fold)
            && gap.start < time
        {
            time = aligned(gap.end, step);
            continue;
        }
        let left = (axis.project(time) - view.from) / span;
        if left * width_px - last_px >= LABEL_PX * 0.6 {
            last_px = left * width_px;
            ticks.push(ClockTick {
                left,
                time,
                major: major_at(time, step),
            });
        }
        let next = aligned(time + 1, step);
        if next <= time {
            time += step;
        } else {
            time = next;
        }
    }
    ticks
}

pub fn tick_label(time: i64, step: i64) -> String {
    if at_midnight(time) {
        return day_of(time, false);
    }
    let precision = if step >= 60_000 {
        ClockPrecision::Minute
    } else if step >= 1_000 {
        ClockPrecision::Second
    } else {
        ClockPrecision::Tenth
    };
    clock_of(time, precision)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ClockPrecision {
    Minute,
    Second,
    Tenth,
}

fn two(value: u32) -> String {
    format!("{value:02}")
}

pub fn clock_of(ms: i64, precision: ClockPrecision) -> String {
    let Some(at) = clock::from_epoch_ms(ms) else {
        return String::new();
    };
    let minutes = format!("{}:{}", two(at.hour), two(at.minute));
    match precision {
        ClockPrecision::Minute => minutes,
        ClockPrecision::Second => format!("{minutes}:{}", two(at.second)),
        ClockPrecision::Tenth => {
            format!("{minutes}:{}.{}", two(at.second), at.millis / 100)
        }
    }
}

pub fn day_of(ms: i64, weekday: bool) -> String {
    const MONTHS: [&str; 12] = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ];
    const WEEKDAYS: [&str; 7] = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
    const WEEKDAYS_ZH: [&str; 7] = [
        "\u{5468}\u{65e5}",
        "\u{5468}\u{4e00}",
        "\u{5468}\u{4e8c}",
        "\u{5468}\u{4e09}",
        "\u{5468}\u{56db}",
        "\u{5468}\u{4e94}",
        "\u{5468}\u{516d}",
    ];
    let Some(at) = clock::from_epoch_ms(ms) else {
        return String::new();
    };
    let day = at.weekday();
    if crate::i18n::is_chinese() {
        let base = format!("{}{}{}{}", at.month, "\u{6708}", at.day, "\u{65e5}");
        if weekday {
            format!("{base}{}", WEEKDAYS_ZH[day])
        } else {
            base
        }
    } else if weekday {
        format!(
            "{}, {} {}",
            WEEKDAYS[day],
            MONTHS[(at.month as usize).clamp(1, 12) - 1],
            at.day
        )
    } else {
        format!(
            "{} {}",
            MONTHS[(at.month as usize).clamp(1, 12) - 1],
            at.day
        )
    }
}

fn same_day(a: i64, b: i64) -> bool {
    match (clock::from_epoch_ms(a), clock::from_epoch_ms(b)) {
        (Some(a), Some(b)) => a.year == b.year && a.month == b.month && a.day == b.day,
        _ => false,
    }
}

pub fn span_of(from: i64, to: i64) -> (String, String) {
    let start = format!(
        "{} {}",
        day_of(from, false),
        clock_of(from, ClockPrecision::Minute)
    );
    let stop = if same_day(from, to) {
        clock_of(to, ClockPrecision::Minute)
    } else {
        format!(
            "{} {}",
            day_of(to, false),
            clock_of(to, ClockPrecision::Minute)
        )
    };
    (start, stop)
}

pub fn length_of(ms: i64) -> String {
    if ms > 0 && ms % 3_600_000 == 0 {
        return format!("{}h", ms / 3_600_000);
    }
    if ms > 0 && ms < 3_600_000 && ms % 60_000 == 0 {
        return format!("{}m", ms / 60_000);
    }
    format_duration(ms)
}

pub fn window_text(from: i64, to: i64, precision: ClockPrecision) -> WindowText {
    let same = same_day(from, to);
    WindowText {
        day: day_of(from, true),
        from: clock_of(from, precision),
        to: if same {
            clock_of(to, precision)
        } else {
            format!("{} {}", day_of(to, false), clock_of(to, precision))
        },
    }
}

pub fn format_duration(ms: i64) -> String {
    let total = (ms.max(0) / 1000) as u64;
    let h = total / 3600;
    let m = (total % 3600) / 60;
    let s = total % 60;
    if h > 0 {
        format!("{h}h {m}m")
    } else if m > 0 {
        format!("{m}m {s}s")
    } else {
        format!("{s}s")
    }
}

/// The spellings a count rising to `ms` needs room for.
pub fn widest_durations(ms: i64) -> Vec<String> {
    const WIDEST: [u64; 5] = [59, 599, 3599, 35_999, 359_999];
    let t = (ms.max(0) / 1000) as u64;
    let turned = if t >= 3600 {
        t.saturating_sub(t % 3600 + 60)
    } else if t >= 60 {
        t.saturating_sub(t % 60 + 1)
    } else {
        t
    };
    let mut values = vec![t, turned];
    for mark in WIDEST {
        if mark < t {
            values.push(mark);
        }
    }
    let mut out: Vec<String> = values
        .into_iter()
        .map(|seconds| format_duration(seconds as i64 * 1000))
        .collect();
    out.sort();
    out.dedup();
    out
}

pub fn idle_length(ms: i64) -> String {
    if ms >= 3_600_000 {
        format!("{}h", ((ms as f64) / 3_600_000.0).round() as i64)
    } else if ms >= 60_000 {
        format!("{}m", ((ms as f64) / 60_000.0).round() as i64)
    } else {
        format!("{}s", ((ms as f64) / 1000.0).round() as i64)
    }
}

fn session_end(entries: &[TrajectoryEntry], now: i64) -> i64 {
    let mut end = i64::MIN;
    for entry in entries {
        end = end.max(entry_end(entry, now));
    }
    end
}

fn history_at(axis: &TimeAxis, entries: &[TrajectoryEntry], now: i64, pressed: i64) -> (i64, f64) {
    let mut until = i64::MIN;
    for entry in entries {
        if entry_start(entry) <= pressed {
            until = until.max(entry_end(entry, now).min(pressed));
        }
    }
    until = until.min(axis.end);
    let length = if until == i64::MIN {
        0.0
    } else {
        axis.project(until) - axis.project(axis.start)
    };
    (until, length)
}

fn resume_at(entries: &[TrajectoryEntry], after: i64, now: i64) -> Option<i64> {
    let mut next = i64::MAX;
    for entry in entries {
        let start = entry_start(entry);
        if start > after {
            next = next.min(start);
        } else if entry_end(entry, now) > after {
            return Some(after);
        }
    }
    (next != i64::MAX).then_some(next)
}

pub fn start_replay(
    axis: &TimeAxis,
    entries: &[TrajectoryEntry],
    now: i64,
    clock: i64,
) -> Option<Replay> {
    let pressed = clock.max(session_end(entries, now));
    let (_, length) = history_at(axis, entries, now, pressed);
    if !(axis.end > axis.start) || !(length > 0.0) {
        return None;
    }
    Some(Replay {
        at: axis.start,
        pressed: Some(pressed),
        played: 0.0,
        duration: length.min(REPLAY_MS),
    })
}

pub fn advance_replay(
    replay: &Replay,
    axis: &TimeAxis,
    elapsed_ms: f64,
    entries: &[TrajectoryEntry],
    now: i64,
) -> Option<Replay> {
    let step = elapsed_ms.max(0.0);
    if let Some(pressed) = replay.pressed {
        let played = replay.played + step;
        let (until, length) = history_at(axis, entries, now, pressed);
        let duration = length.clamp(0.0, REPLAY_MS);
        if played < duration && duration > 0.0 {
            let at = replay
                .at
                .max(axis.unproject(axis.project(axis.start) + (played * length) / duration));
            return Some(Replay {
                at,
                played,
                duration,
                ..replay.clone()
            });
        }
        let resume = resume_at(
            entries,
            if until != i64::MIN { until } else { replay.at },
            now,
        )?;
        return Some(Replay {
            at: resume,
            pressed: None,
            played,
            duration,
        });
    }
    let limit = session_end(entries, now).min(axis.end);
    let moved = axis.unproject(axis.project(replay.at) + step * CATCH_UP_RATE);
    let at = replay.at.max(moved.min(limit));
    (at < limit).then(|| Replay {
        at,
        ..replay.clone()
    })
}

pub fn replay_readout(replay: &Replay) -> String {
    if replay.pressed.is_none() {
        return format!("{}x", CATCH_UP_RATE as i64);
    }
    let left = ((replay.duration - replay.played) / 1000.0).ceil().max(0.0) as i64;
    format!("{}:{:02}", left / 60, left % 60)
}

pub fn entry_at(entry: &TrajectoryEntry, at: i64, now: i64) -> Option<TrajectoryEntry> {
    if entry_start(entry) > at {
        return None;
    }
    if entry_end(entry, now) <= at {
        return Some(entry.clone());
    }
    let mut cut = entry.clone();
    cut.operation_status = "running".into();
    cut.operation_end = None;
    cut.failure_entry = false;
    Some(cut)
}

pub fn entries_at(entries: &[TrajectoryEntry], at: i64, now: i64) -> Vec<TrajectoryEntry> {
    let mut shown = Vec::new();
    for entry in entries {
        if let Some(seen) = entry_at(entry, at, now) {
            shown.push(seen);
        }
    }
    shown
}

/// What a turn's time went on, read off its bar.
pub fn turn_breakdown(turn: &WaterfallTurn) -> TurnBreakdown {
    let mut failure = 0i64;
    let mut subagent = 0i64;
    let mut model = 0i64;
    let mut tool = 0i64;
    let mut waiting = 0i64;
    for segment in turn_segments(turn) {
        let span = segment.end - segment.start;
        match segment.kind {
            ActivityKind::Failure => failure += span,
            ActivityKind::Subagent => subagent += span,
            ActivityKind::Model => model += span,
            ActivityKind::Tool => tool += span,
            ActivityKind::Waiting => waiting += span,
            ActivityKind::Input => {}
        }
    }
    let mut models = BTreeSet::new();
    let mut tools = BTreeSet::new();
    for row in turn.rows.iter() {
        if row.entry.kind.starts_with("llm.") {
            models.insert(row.entry.span_id.as_str());
        } else if row.entry.kind.starts_with("tool.") {
            tools.insert(row.entry.span_id.as_str());
        }
    }
    TurnBreakdown {
        total: (turn.end - turn.start).max(0),
        model_calls: models.len(),
        model_ms: model,
        tool_calls: tools.len(),
        tool_ms: tool,
        subagent_ms: subagent,
        failure_ms: failure,
        waiting_ms: waiting,
    }
}

pub fn display_rows(
    waterfall: &Waterfall,
    agent_folds: &BTreeMap<String, bool>,
    open_turns: &BTreeSet<String>,
    outside: &BTreeMap<usize, FoldSide>,
    open_folds: &BTreeSet<String>,
) -> Vec<DisplayRow> {
    let folded_by_default = waterfall.agents.len() > 1;
    let mut rows = Vec::new();
    for agent_index in 0..waterfall.agents.len() {
        let agent = &waterfall.agents[agent_index];
        if agent.scope.is_none() && !outside.contains_key(&agent_index) {
            push_agent_rows(
                &mut rows,
                waterfall,
                agent_folds,
                open_turns,
                agent_index,
                folded_by_default,
            );
        }
    }
    push_fold_rows(
        &mut rows,
        waterfall,
        agent_folds,
        open_turns,
        outside,
        open_folds,
        FoldSide::Earlier,
        folded_by_default,
    );
    for agent_index in 0..waterfall.agents.len() {
        let agent = &waterfall.agents[agent_index];
        if agent.scope.is_some() && !outside.contains_key(&agent_index) {
            push_agent_rows(
                &mut rows,
                waterfall,
                agent_folds,
                open_turns,
                agent_index,
                folded_by_default,
            );
        }
    }
    push_fold_rows(
        &mut rows,
        waterfall,
        agent_folds,
        open_turns,
        outside,
        open_folds,
        FoldSide::Later,
        folded_by_default,
    );
    rows
}

fn push_agent_rows(
    rows: &mut Vec<DisplayRow>,
    waterfall: &Waterfall,
    agent_folds: &BTreeMap<String, bool>,
    open_turns: &BTreeSet<String>,
    agent_index: usize,
    folded_by_default: bool,
) {
    let agent = &waterfall.agents[agent_index];
    rows.push(DisplayRow::Agent {
        key: format!("trajectory-wf-agent-{}", agent.key),
        agent: agent_index,
    });
    let open = agent_folds
        .get(&agent.key)
        .copied()
        .unwrap_or(!folded_by_default);
    if !open {
        return;
    }
    for (turn_index, turn) in agent.turns.iter().enumerate() {
        let turn_key = turn_key(agent, turn);
        rows.push(DisplayRow::Turn {
            key: format!("trajectory-wf-turn-{turn_key}"),
            agent: agent_index,
            turn: turn_index,
        });
        if !open_turns.contains(&turn_key) {
            continue;
        }
        for (row_index, row) in turn.rows.iter().enumerate() {
            rows.push(DisplayRow::Span {
                key: format!("trajectory-wf-row-{}", row.entry.entry_id),
                agent: agent_index,
                turn: Some(turn_index),
                row: row_index,
            });
        }
    }
    for (row_index, row) in agent.loose.iter().enumerate() {
        rows.push(DisplayRow::Span {
            key: format!("trajectory-wf-row-{}", row.entry.entry_id),
            agent: agent_index,
            turn: None,
            row: row_index,
        });
    }
}

#[allow(clippy::too_many_arguments)]
fn push_fold_rows(
    rows: &mut Vec<DisplayRow>,
    waterfall: &Waterfall,
    agent_folds: &BTreeMap<String, bool>,
    open_turns: &BTreeSet<String>,
    outside: &BTreeMap<usize, FoldSide>,
    open_folds: &BTreeSet<String>,
    side: FoldSide,
    folded_by_default: bool,
) {
    let mut agents: Vec<usize> = outside
        .iter()
        .filter(|(_, where_side)| **where_side == side)
        .map(|(at, _)| *at)
        .collect();
    agents.sort_unstable();
    if agents.is_empty() {
        return;
    }
    rows.push(DisplayRow::Fold {
        key: format!("trajectory-wf-fold-{}", side.key()),
        side,
        agents: agents.clone(),
    });
    if open_folds.contains(side.key()) {
        for at in agents {
            push_agent_rows(
                rows,
                waterfall,
                agent_folds,
                open_turns,
                at,
                folded_by_default,
            );
        }
    }
}

/// Once the reader narrows the window, a worker whose work lies wholly before
/// it, or wholly after it, steps into one fold row for each side.
pub fn outside_agents(
    waterfall: &Waterfall,
    window_from: i64,
    window_to: i64,
) -> BTreeMap<usize, FoldSide> {
    let mut side = BTreeMap::new();
    for (index, agent) in waterfall.agents.iter().enumerate() {
        if agent.scope.is_none() {
            continue;
        }
        let Some(first) = agent.busy.first() else {
            continue;
        };
        let Some(last) = agent.busy.last() else {
            continue;
        };
        if last.end < window_from {
            side.insert(index, FoldSide::Earlier);
        } else if first.start > window_to {
            side.insert(index, FoldSide::Later);
        }
    }
    side
}

/// Only what ran inside the picked stretch stays: an agent, a turn and a row
/// are in it when their own stretch of time meets it.
pub fn filter_rows_by_pick(
    rows: Vec<DisplayRow>,
    waterfall: &Waterfall,
    range: (i64, i64),
) -> Vec<DisplayRow> {
    let start = range.0.min(range.1);
    let end = range.0.max(range.1);
    let overlaps = |from: i64, to: i64| to >= start && from <= end;
    rows.into_iter()
        .filter(|row| match row {
            DisplayRow::Fold { .. } => true,
            DisplayRow::Agent { agent, .. } => waterfall
                .agents
                .get(*agent)
                .is_some_and(|agent| overlaps(agent.start, agent.end)),
            DisplayRow::Turn { agent, turn, .. } => waterfall
                .agents
                .get(*agent)
                .and_then(|agent| agent.turns.get(*turn))
                .is_some_and(|turn| overlaps(turn.start, turn.end)),
            DisplayRow::Span {
                agent,
                turn,
                row: at,
                ..
            } => {
                let found = waterfall.agents.get(*agent).and_then(|agent| match turn {
                    Some(turn) => agent.turns.get(*turn).and_then(|turn| turn.rows.get(*at)),
                    None => agent.loose.get(*at),
                });
                found.is_some_and(|row| overlaps(row.start, row.end))
            }
        })
        .collect()
}

/// Every entry the reader can see, in the order the page draws them, for the
/// arrow keys: every agent, turn and fold open, filtered by the picked range.
pub fn order_entries_for_keyboard(
    waterfall: &Waterfall,
    outside: &BTreeMap<usize, FoldSide>,
    pick: Option<(i64, i64)>,
) -> Vec<String> {
    let open_agents: BTreeMap<String, bool> = waterfall
        .agents
        .iter()
        .map(|agent| (agent.key.clone(), true))
        .collect();
    let all_turns: BTreeSet<String> = waterfall
        .agents
        .iter()
        .flat_map(|agent| {
            agent
                .turns
                .iter()
                .map(|turn| turn_key(agent, turn))
                .collect::<Vec<_>>()
        })
        .collect();
    let all_folds: BTreeSet<String> = ["earlier", "later"]
        .iter()
        .map(|s| (*s).to_owned())
        .collect();
    let rows = display_rows(waterfall, &open_agents, &all_turns, outside, &all_folds);
    let rows = match pick {
        Some(range) => filter_rows_by_pick(rows, waterfall, range),
        None => rows,
    };
    rows.into_iter()
        .filter_map(|row| match row {
            DisplayRow::Span {
                agent, turn, row, ..
            } => {
                let entry = match turn {
                    Some(turn) => waterfall
                        .agents
                        .get(agent)?
                        .turns
                        .get(turn)?
                        .rows
                        .get(row)?,
                    None => waterfall.agents.get(agent)?.loose.get(row)?,
                };
                Some(entry.entry.entry_id.clone())
            }
            _ => None,
        })
        .collect()
}

pub fn entry_row_interval(waterfall: &Waterfall, entry_id: &str) -> Option<(i64, i64)> {
    for agent in &waterfall.agents {
        for turn in &agent.turns {
            if let Some(row) = turn.rows.iter().find(|row| row.entry.entry_id == entry_id) {
                return Some((row.start, row.end));
            }
        }
        if let Some(row) = agent
            .loose
            .iter()
            .find(|row| row.entry.entry_id == entry_id)
        {
            return Some((row.start, row.end));
        }
    }
    None
}

pub fn locate_entry(waterfall: &Waterfall, entry_id: &str) -> Option<(usize, Option<usize>)> {
    for (agent_index, agent) in waterfall.agents.iter().enumerate() {
        for (turn_index, turn) in agent.turns.iter().enumerate() {
            if turn.rows.iter().any(|row| row.entry.entry_id == entry_id) {
                return Some((agent_index, Some(turn_index)));
            }
        }
        if agent.loose.iter().any(|row| row.entry.entry_id == entry_id) {
            return Some((agent_index, None));
        }
    }
    None
}

impl DisplayRow {
    pub fn key(&self) -> &str {
        match self {
            Self::Agent { key, .. }
            | Self::Turn { key, .. }
            | Self::Span { key, .. }
            | Self::Fold { key, .. } => key,
        }
    }
}

pub fn agent_model(agent: &WaterfallAgent) -> Option<String> {
    agent
        .turns
        .iter()
        .flat_map(|turn| turn.rows.iter())
        .find_map(|row| meta_str(&row.entry, "model").map(str::to_owned))
}

pub fn turn_key(agent: &WaterfallAgent, turn: &WaterfallTurn) -> String {
    format!("{}:{}", agent.key, turn.id)
}

pub fn scope_agent_name(waterfall: &Waterfall, scope: &str) -> Option<String> {
    waterfall
        .agents
        .iter()
        .find(|agent| {
            agent
                .scopes
                .iter()
                .any(|held| held.as_deref() == Some(scope))
        })
        .map(|agent| {
            if agent.scope.is_none() {
                "Main".into()
            } else {
                scope_title(agent.door.as_deref())
            }
        })
}

type BucketKey = (Option<String>, Option<String>);

#[derive(Default)]
struct Bucket {
    entries: BTreeMap<String, Arc<TrajectoryEntry>>,
    rows: Option<Arc<[WaterfallRow]>>,
    live: bool,
}

impl Bucket {
    fn rows(&mut self, now: i64) -> Arc<[WaterfallRow]> {
        if let Some(rows) = &self.rows {
            return rows.clone();
        }
        self.live = self.entries.values().any(|entry| is_live(entry, now));
        let mut rows: Vec<_> = self
            .entries
            .values()
            .map(|entry| WaterfallRow {
                entry: entry.clone(),
                start: entry_start(entry),
                end: entry_end(entry, now),
            })
            .collect();
        rows.sort_by_key(|row| row.start);
        let rows: Arc<[_]> = rows.into();
        self.rows = Some(rows.clone());
        rows
    }
}

/// A page or a delta only invalidates the affected turns. Unchanged rows
/// share their metadata and sorted order across successive views.
#[derive(Default)]
pub struct WaterfallIndex {
    now: i64,
    buckets: BTreeMap<BucketKey, Bucket>,
    locations: BTreeMap<String, BucketKey>,
    doors: BTreeMap<String, BTreeMap<String, Arc<TrajectoryEntry>>>,
    live: bool,
}

impl WaterfallIndex {
    pub fn new(now: i64) -> Self {
        Self {
            now,
            ..Self::default()
        }
    }

    pub fn set_now(&mut self, now: i64) -> bool {
        if now == self.now {
            return false;
        }
        self.now = now;
        if self.live {
            for bucket in self.buckets.values_mut().filter(|bucket| bucket.live) {
                bucket.rows = None;
            }
        }
        self.live
    }

    pub fn add(&mut self, entries: &[TrajectoryEntry]) {
        for entry in entries {
            let id = &entry.entry_id;
            if self.locations.contains_key(id) {
                continue;
            }
            let key = (entry.subagent_scope.clone(), entry.turn_span_id.clone());
            self.locations.insert(id.clone(), key.clone());
            let entry = Arc::new(entry.clone());
            if let Some(scope) = &entry.opens_subagent_scope {
                self.doors
                    .entry(scope.clone())
                    .or_default()
                    .insert(id.clone(), entry.clone());
            }
            let bucket = self.buckets.entry(key).or_default();
            bucket.entries.insert(id.clone(), entry);
            bucket.rows = None;
        }
    }

    fn remove(&mut self, id: &str) {
        let Some(key) = self.locations.remove(id) else {
            return;
        };
        let Some(bucket) = self.buckets.get_mut(&key) else {
            return;
        };
        if let Some(entry) = bucket.entries.remove(id)
            && let Some(scope) = &entry.opens_subagent_scope
            && let Some(doors) = self.doors.get_mut(scope)
        {
            doors.remove(id);
            if doors.is_empty() {
                self.doors.remove(scope);
            }
        }
        bucket.rows = None;
        if bucket.entries.is_empty() {
            self.buckets.remove(&key);
        }
    }

    pub fn apply_changes(&mut self, upserts: &[TrajectoryEntry], removed: &[String]) {
        for entry in upserts {
            self.remove(&entry.entry_id);
            self.add(std::slice::from_ref(entry));
        }
        for id in removed {
            self.remove(id);
        }
    }

    pub fn waterfall(&mut self) -> Waterfall {
        let mut parts = BTreeMap::new();
        self.live = false;
        for ((scope, turn), bucket) in &mut self.buckets {
            let rows = bucket.rows(self.now);
            self.live |= bucket.live;
            let part = parts
                .entry(scope.clone())
                .or_insert_with(|| WaterfallAgent {
                    key: String::new(),
                    scope: scope.clone(),
                    scopes: vec![scope.clone()],
                    door: scope
                        .as_ref()
                        .and_then(|s| self.doors.get(s))
                        .and_then(|doors| doors.values().next())
                        .cloned(),
                    start: i64::MAX,
                    end: i64::MIN,
                    turns: Vec::new(),
                    loose: Vec::new(),
                    busy: Vec::new(),
                    dispatched_by: None,
                    dispatch_holder: None,
                    dispatch_at: None,
                });
            part.start = part.start.min(rows[0].start);
            part.end = part
                .end
                .max(rows.iter().map(|row| row.end).max().unwrap_or(rows[0].end));
            match turn {
                Some(id) => part.turns.push(build_turn(id, rows)),
                None => part.loose = rows.to_vec(),
            }
        }
        Waterfall {
            agents: fold_agents(parts.into_values().collect()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn at(seconds: i64) -> String {
        let total = 10 * 3600 + seconds;
        format!(
            "2026-10-28T{:02}:{:02}:{:02}Z",
            total / 3600,
            (total % 3600) / 60,
            total % 60
        )
    }

    fn entry(id: &str, over: impl FnOnce(&mut TrajectoryEntry)) -> TrajectoryEntry {
        let mut entry = TrajectoryEntry {
            entry_id: id.into(),
            revision: 1,
            kind: "llm.output".into(),
            span_name: "llm.call".into(),
            slot: "llm.output".into(),
            trace_id: "t".into(),
            span_id: id.into(),
            turn_span_id: Some("T1".into()),
            turn_number: Some(1),
            origin: "main".into(),
            event_time: at(0),
            preview: Some(id.into()),
            operation_status: "ok".into(),
            operation_start: Some(at(0)),
            operation_end: Some(at(1)),
            ..Default::default()
        };
        over(&mut entry);
        entry
    }

    fn now() -> i64 {
        parse_ms("2026-10-28T10:30:00Z").expect("now")
    }

    #[test]
    fn turns_are_numbered_per_agent() {
        let entries = vec![
            entry("m1", |e| {
                e.operation_start = Some(at(0));
                e.operation_end = Some(at(10));
            }),
            entry("c1", |e| {
                e.subagent_scope = Some("t:sub".into());
                e.span_id = "b".into();
                e.turn_span_id = Some("ST1".into());
                e.turn_number = Some(2);
                e.operation_start = Some(at(5));
                e.operation_end = Some(at(60));
            }),
            entry("m2", |e| {
                e.turn_span_id = Some("T2".into());
                e.span_id = "c".into();
                e.turn_number = Some(3);
                e.operation_start = Some(at(60));
                e.operation_end = Some(at(70));
            }),
        ];
        let w = build_waterfall(&entries, now());
        assert_eq!(
            w.agents[0]
                .turns
                .iter()
                .map(|turn| turn.ordinal)
                .collect::<Vec<_>>(),
            vec![1, 2]
        );
        assert_eq!(w.agents[1].turns[0].ordinal, 1);
    }

    #[test]
    fn a_parallel_named_agent_keeps_separate_lanes() {
        let run = |id: &str, from: i64, to: i64| {
            vec![
                entry(&format!("d-{id}"), |e| {
                    e.kind = "subagent.run".into();
                    e.opens_subagent_scope = Some(format!("t:{id}"));
                    e.meta.insert("agent".into(), json!("Raven-General"));
                    e.operation_start = Some(at(from));
                    e.operation_end = Some(at(to));
                }),
                entry(&format!("w-{id}"), |e| {
                    e.subagent_scope = Some(format!("t:{id}"));
                    e.turn_span_id = Some(format!("W-{id}"));
                    e.operation_start = Some(at(from + 1));
                    e.operation_end = Some(at(to - 1));
                }),
            ]
        };
        let entries: Vec<TrajectoryEntry> = [run("n1", 5, 65), run("n2", 5, 65), run("n3", 6, 60)]
            .into_iter()
            .flatten()
            .collect();
        let w = build_waterfall(&entries, now());
        assert_eq!(w.agents.len(), 4);
        assert_eq!(
            w.agents
                .iter()
                .map(|agent| agent.scopes.clone())
                .collect::<Vec<_>>(),
            vec![
                vec![None],
                vec![Some("t:n1".into())],
                vec![Some("t:n2".into())],
                vec![Some("t:n3".into())]
            ]
        );
    }

    #[test]
    fn a_named_agents_later_run_folds_into_its_finished_lane() {
        let run = |id: &str, from: i64, to: i64| {
            vec![
                entry(&format!("d-{id}"), |e| {
                    e.kind = "subagent.run".into();
                    e.opens_subagent_scope = Some(format!("t:{id}"));
                    e.meta.insert("agent".into(), json!("Raven-General"));
                    e.operation_start = Some(at(from));
                    e.operation_end = Some(at(to));
                }),
                entry(&format!("w-{id}"), |e| {
                    e.subagent_scope = Some(format!("t:{id}"));
                    e.turn_span_id = Some(format!("W-{id}"));
                    e.operation_start = Some(at(from + 1));
                    e.operation_end = Some(at(to - 1));
                }),
            ]
        };
        let entries: Vec<TrajectoryEntry> = [run("a", 0, 10), run("b", 5, 15), run("c", 20, 30)]
            .into_iter()
            .flatten()
            .collect();
        let w = build_waterfall(&entries, now());
        assert_eq!(
            w.agents
                .iter()
                .skip(1)
                .map(|agent| agent.scopes.clone())
                .collect::<Vec<_>>(),
            vec![
                vec![Some("t:a".into()), Some("t:c".into())],
                vec![Some("t:b".into())]
            ]
        );
    }

    #[test]
    fn a_turn_ends_where_its_own_output_ends() {
        let entries = vec![
            entry("m1", |e| {
                e.operation_start = Some(at(0));
                e.operation_end = Some(at(20));
            }),
            entry("spawn", |e| {
                e.kind = "tool.output".into();
                e.operation_start = Some(at(16));
                e.operation_end = Some(at(135));
            }),
            entry("end", |e| {
                e.kind = "turn.end".into();
                e.slot = "turn.output".into();
                e.operation_start = Some(at(20));
                e.operation_end = Some(at(20));
            }),
        ];
        let w = build_waterfall(&entries, now());
        assert_eq!(w.agents[0].turns[0].end, parse_ms(&at(20)).expect("20s"));
    }

    #[test]
    fn an_entry_without_a_turn_is_loose() {
        let entries = vec![entry("bg", |e| {
            e.turn_span_id = None;
            e.operation_start = Some(at(60));
            e.operation_end = Some(at(81));
        })];
        let w = build_waterfall(&entries, now());
        assert_eq!(w.agents[0].loose[0].entry.entry_id, "bg");
        assert_eq!(w.agents[0].turns.len(), 0);
    }

    #[test]
    fn a_turn_names_the_scope_whose_report_started_it() {
        let entries = vec![entry("m1", |e| {
            e.turn_start = true;
            e.dispatched_by_subagent_scope = Some("t:sub".into());
            e.operation_start = Some(at(0));
            e.operation_end = Some(at(10));
        })];
        let w = build_waterfall(&entries, now());
        assert_eq!(w.agents[0].turns[0].reported_from.as_deref(), Some("t:sub"));
    }

    #[test]
    fn a_running_span_runs_to_the_clock_only_while_fresh() {
        let now_ms = now();
        let recent = entry("recent", |e| {
            e.operation_start = Some("2026-10-28T10:29:00Z".into());
            e.operation_end = None;
        });
        let stale = entry("stale", |e| {
            e.event_time = "2026-10-28T04:00:00Z".into();
            e.operation_start = Some(e.event_time.clone());
            e.operation_end = None;
        });
        assert!(is_live(&recent, now_ms));
        assert!(!is_live(&stale, now_ms));
        assert_eq!(entry_end(&recent, now_ms), now_ms);
        assert_eq!(entry_end(&stale, now_ms), entry_start(&stale));
    }

    #[test]
    fn the_incremental_index_matches_the_one_shot_tree() {
        let rows = vec![
            entry("a", |e| {
                e.operation_start = Some(at(0));
                e.operation_end = Some(at(5));
            }),
            entry("b", |e| {
                e.parent_span_id = Some("a".into());
                e.operation_start = Some(at(1));
                e.operation_end = Some(at(2));
            }),
            entry("spawn", |e| {
                e.kind = "tool.output".into();
                e.opens_subagent_scope = Some("t:sub".into());
                e.operation_start = Some(at(3));
                e.operation_end = Some(at(4));
            }),
            entry("c", |e| {
                e.turn_span_id = Some("T2".into());
                e.operation_start = Some(at(6));
                e.operation_end = Some(at(9));
            }),
            entry("bg", |e| {
                e.turn_span_id = None;
                e.operation_start = Some(at(10));
                e.operation_end = Some(at(12));
            }),
            entry("s1", |e| {
                e.subagent_scope = Some("t:sub".into());
                e.turn_span_id = Some("S1".into());
                e.operation_start = Some(at(3));
                e.operation_end = Some(at(30));
            }),
        ];
        let pages = [rows[..1].to_vec(), rows[1..3].to_vec(), rows[3..].to_vec()];
        let mut index = WaterfallIndex::new(now());
        for page in &pages {
            index.add(page);
        }
        assert_eq!(index.waterfall(), build_waterfall(&rows, now()));
        let reordered = vec![
            rows[1].clone(),
            rows[0].clone(),
            rows[2].clone(),
            rows[3].clone(),
            rows[4].clone(),
            rows[5].clone(),
        ];
        let mut index = WaterfallIndex::new(now());
        index.add(&reordered[..2]);
        index.add(&reordered[2..]);
        assert_eq!(index.waterfall(), build_waterfall(&rows, now()));
    }

    #[test]
    fn the_incremental_index_applies_live_upserts_and_removals() {
        let rows = vec![
            entry("a", |e| {
                e.operation_start = Some(at(0));
                e.operation_end = Some(at(5));
            }),
            entry("b", |e| {
                e.operation_start = Some(at(1));
                e.operation_end = Some(at(2));
            }),
        ];
        let mut index = WaterfallIndex::new(now());
        index.add(&rows);
        let mut moved = rows[1].clone();
        moved.revision = 2;
        moved.operation_start = Some(at(4));
        moved.operation_end = Some(at(8));
        index.apply_changes(&[moved.clone()], &["a".to_owned()]);
        let expected = build_waterfall(&[moved], now());
        assert_eq!(index.waterfall(), expected);
    }

    #[test]
    fn a_new_page_reuses_untouched_turns_and_a_late_door_names_the_worker() {
        let worker = entry("w", |e| e.subagent_scope = Some("run".into()));
        let door = entry("d", |e| {
            e.opens_subagent_scope = Some("run".into());
            e.meta.insert("agent".into(), json!("coder"));
        });
        let mut index = WaterfallIndex::new(now());
        index.add(std::slice::from_ref(&worker));
        let before = index.waterfall();
        index.add(&[worker, door]);
        let after = index.waterfall();
        assert_eq!(after.agents[1].key, "agent:coder");
        let rows = &after.agents[1].turns[0].rows;
        assert_eq!(rows.len(), 1);
        assert!(Arc::ptr_eq(rows, &before.agents[0].turns[0].rows));
        assert!(!index.set_now(now() + 1000));
        index.apply_changes(&[], &["d".into()]);
        assert_eq!(index.waterfall(), before);
    }

    #[test]
    fn a_single_instant_can_be_located_without_stretching_to_the_present() {
        let instant = entry("old", |e| {
            e.operation_end = None;
            e.operation_start = None;
        });
        let tree = build_waterfall(std::slice::from_ref(&instant), now() + LIVE_WINDOW_MS);
        let axis = build_axis(std::slice::from_ref(&instant), now() + LIVE_WINDOW_MS);
        assert_eq!(tree.agents.len(), 1);
        assert_eq!(axis.start, parse_ms(&at(0)).unwrap());
        assert!(axis.length > 0.0 && axis.length < 10.0);
        assert_eq!(axis_ticks(&axis, 200.0).len(), 1);
        assert_eq!(axis.bar(axis.start, axis.start), Some((0.0, 0.0)));
    }

    #[test]
    fn the_incremental_index_recuts_a_running_row_as_the_clock_moves() {
        let running = entry("live", |e| {
            e.operation_start = Some(at(1));
            e.operation_end = None;
        });
        let start = parse_ms("2026-10-28T10:00:10Z").expect("start");
        let mut index = WaterfallIndex::new(start);
        index.add(&[running.clone()]);
        let first = index.waterfall();
        index.set_now(parse_ms("2026-10-28T10:01:30Z").expect("later"));
        let next = index.waterfall();
        assert_eq!(
            next.agents[0].turns[0].end,
            first.agents[0].turns[0].end + 80_000
        );
        assert_eq!(
            next,
            build_waterfall(&[running], parse_ms("2026-10-28T10:01:30Z").expect("later"))
        );
    }

    #[test]
    fn parallel_bars_share_one_axis_and_idle_time_folds() {
        let entries = vec![
            entry("a", |e| {
                e.subagent_scope = Some("t:a".into());
                e.operation_start = Some(at(0));
                e.operation_end = Some(at(10));
            }),
            entry("b", |e| {
                e.subagent_scope = Some("t:b".into());
                e.operation_start = Some(at(5));
                e.operation_end = Some(at(15));
            }),
            entry("late", |e| {
                e.subagent_scope = Some("t:b".into());
                e.operation_start = Some(at(1000));
                e.operation_end = Some(at(1010));
            }),
        ];
        let now_ms = parse_ms("2026-10-28T12:00:00Z").expect("now");
        let axis = build_axis(&entries, now_ms);
        let (a_left, a_width) = axis
            .bar(entry_start(&entries[0]), entry_end(&entries[0], now_ms))
            .expect("bar");
        let (b_left, b_width) = axis
            .bar(entry_start(&entries[1]), entry_end(&entries[1], now_ms))
            .expect("bar");
        assert!(a_left < b_left && b_left < a_left + a_width);
        assert!(b_width > 0.0);
        assert_eq!(axis.gaps.len(), 1);
        assert!(
            axis.unproject(axis.project(entry_start(&entries[0]))) - entry_start(&entries[0]) <= 1
        );
    }

    #[test]
    fn turn_segments_paint_failures_over_the_work_they_interrupt() {
        let entries = vec![
            entry("a", |e| {
                e.kind = "llm.output".into();
                e.operation_start = Some(at(0));
                e.operation_end = Some(at(10));
            }),
            entry("b", |e| {
                e.kind = "tool.output".into();
                e.failure_entry = true;
                e.operation_status = "error".into();
                e.operation_start = Some(at(3));
                e.operation_end = Some(at(5));
            }),
        ];
        let tree = build_waterfall(&entries, now());
        let segments = turn_segments(&tree.agents[0].turns[0]);
        let kinds: Vec<ActivityKind> = segments.iter().map(|segment| segment.kind).collect();
        assert_eq!(
            kinds,
            vec![
                ActivityKind::Model,
                ActivityKind::Failure,
                ActivityKind::Model
            ]
        );
    }

    #[test]
    fn figures_count_a_call_once_per_span() {
        let entries = vec![
            entry("i", |e| {
                e.kind = "llm.input".into();
                e.span_id = "o".into();
                e.failure_entry = false;
            }),
            entry("o", |e| {
                e.kind = "llm.output".into();
                e.failure_entry = true;
            }),
            entry("t", |e| {
                e.kind = "tool.output".into();
            }),
        ];
        let w = build_waterfall(&entries, now());
        let figures = summarize(&w, &entries, now());
        assert_eq!(figures.llm_calls, 1);
        assert_eq!(figures.tool_calls, 1);
        assert_eq!(figures.errors, 1);
        assert_eq!(figures.turns, 1);
    }

    #[test]
    fn display_rows_open_the_only_agent_by_default() {
        let rows = vec![entry("a", |_| {})];
        let w = build_waterfall(&rows, now());
        let drawn = display_rows(
            &w,
            &BTreeMap::new(),
            &BTreeSet::new(),
            &BTreeMap::new(),
            &BTreeSet::new(),
        );
        assert_eq!(drawn.len(), 2);
        assert!(matches!(drawn[0], DisplayRow::Agent { .. }));
        assert!(matches!(drawn[1], DisplayRow::Turn { .. }));
    }

    #[test]
    fn a_selected_row_locates_its_agent_and_turn() {
        let rows = vec![
            entry("a", |_| {}),
            entry("b", |e| {
                e.subagent_scope = Some("t:sub".into());
                e.turn_span_id = Some("S1".into());
            }),
        ];
        let w = build_waterfall(&rows, now());
        assert_eq!(locate_entry(&w, "b"), Some((1, Some(0))));
        assert_eq!(locate_entry(&w, "missing"), None);
    }
}

#[cfg(test)]
mod parity_tests {
    use super::*;
    use serde_json::json;

    fn at(seconds: i64) -> String {
        let total = 10 * 3600 + seconds;
        format!(
            "2026-10-28T{:02}:{:02}:{:02}Z",
            total / 3600,
            (total % 3600) / 60,
            total % 60
        )
    }

    fn entry(id: &str, kind: &str, start: i64, end: i64) -> TrajectoryEntry {
        TrajectoryEntry {
            entry_id: id.into(),
            revision: 1,
            kind: kind.into(),
            span_name: id.into(),
            slot: kind.into(),
            trace_id: "t".into(),
            span_id: id.into(),
            turn_span_id: Some("T1".into()),
            turn_number: Some(1),
            origin: "main".into(),
            event_time: at(start),
            preview: Some(id.into()),
            operation_status: "ok".into(),
            operation_start: Some(at(start)),
            operation_end: Some(at(end)),
            ..Default::default()
        }
    }

    fn now() -> i64 {
        parse_ms("2026-10-28T10:30:00Z").expect("now")
    }

    #[test]
    fn the_header_counts_agents_median_share_and_top_tools() {
        let mut user = entry("user", "user.input", 0, 1);
        user.turn_span_id = Some("T1".into());
        let mut call1 = entry("call1", "llm.output", 1, 5);
        call1.turn_start = true;
        call1.meta.insert("model".into(), json!("m1"));
        let mut call2 = entry("call2", "llm.input", 6, 7);
        call2.turn_span_id = Some("T2".into());
        call2.trace_id = "t2".into();
        let mut tool1 = entry("tool1", "tool.output", 5, 9);
        tool1.meta.insert("tool".into(), json!("bash"));
        let mut tool2 = entry("tool2", "tool.input", 5, 6);
        tool2.span_id = "tool1".into();
        tool2.meta.insert("tool".into(), json!("bash"));
        let mut tool3 = entry("tool3", "tool.output", 7, 8);
        tool3.meta.insert("tool".into(), json!("edit"));
        let mut failed = entry("failed", "tool.output", 8, 8);
        failed.failure_entry = true;
        failed.operation_status = "error".into();
        failed.trace_id = "t3".into();
        let entries = vec![user, call1, call2, tool1, tool2, tool3, failed];
        let tree = build_waterfall(&entries, now());
        let figures = summarize(&tree, &entries, now());
        assert_eq!(figures.agents.main, 1);
        assert_eq!(figures.agents.sub, 0);
        assert_eq!(figures.turns, 2);
        assert_eq!(figures.turns, 2);
        assert_eq!(figures.llm_calls, 2);
        assert_eq!(figures.tool_calls, 3);
        assert_eq!(figures.errors, 1);
        assert_eq!(figures.first_error.as_deref(), Some("failed"));
        assert_eq!(figures.top_tools.len(), 2);
        assert_eq!(figures.top_tools[0].name, "bash");
        assert!((figures.top_tools[0].share - 1.0 / 3.0).abs() < 1e-6);
        assert_eq!(figures.top_tools[1].name, "edit");
        assert!(figures.median_turn.is_some());
        assert!(figures.model_share.is_some());
    }

    #[test]
    fn durations_and_clock_labels_follow_the_web_format() {
        assert_eq!(format_duration(0), "0s");
        assert_eq!(format_duration(45_000), "45s");
        assert_eq!(format_duration(200_000), "3m 20s");
        assert_eq!(format_duration(7_500_000), "2h 5m");
        assert_eq!(length_of(3 * 3_600_000), "3h");
        assert_eq!(length_of(15 * 60_000), "15m");
        assert_eq!(length_of(90_000), "1m 30s");
        assert!(widest_durations(5_000).contains(&"4m 59s".to_owned()) == false);
        assert!(widest_durations(303_000).contains(&"4m 59s".to_owned()));
        let ms = parse_ms("2026-10-28T10:05:09Z").unwrap();
        assert_eq!(clock_of(ms, ClockPrecision::Minute), "10:05");
        assert_eq!(clock_of(ms, ClockPrecision::Second), "10:05:09");
        assert_eq!(idle_length(3_600_000), "1h");
        assert_eq!(idle_length(90_000), "2m");
    }

    #[test]
    fn days_are_spelled_in_the_reader_language() {
        crate::i18n::set_language("en");
        let ms = parse_ms("2026-10-27T10:00:00Z").unwrap();
        assert_eq!(day_of(ms, false), "Oct 27");
        assert_eq!(day_of(ms, true), "Tue, Oct 27");
        crate::i18n::set_language("zh");
        assert_eq!(day_of(ms, false), "10\u{6708}27\u{65e5}");
        assert_eq!(day_of(ms, true), "10\u{6708}27\u{65e5}\u{5468}\u{4e8c}");
        crate::i18n::set_language("en");
    }

    #[test]
    fn viewports_zoom_about_the_anchor_and_clamp() {
        let view = Viewport {
            from: 0.0,
            to: 100.0,
        };
        let zoomed = zoom_viewport(view, 2.0, 50.0, 100.0);
        assert!((zoomed.from - 25.0).abs() < 1e-6 && (zoomed.to - 75.0).abs() < 1e-6);
        let clamped = clamp_viewport(
            Viewport {
                from: -20.0,
                to: 150.0,
            },
            100.0,
        );
        assert_eq!(
            clamped,
            Viewport {
                from: 0.0,
                to: 100.0
            }
        );
        let pushed = clamp_viewport(
            Viewport {
                from: 80.0,
                to: 120.0,
            },
            100.0,
        );
        assert_eq!(
            pushed,
            Viewport {
                from: 60.0,
                to: 100.0
            }
        );
    }

    #[test]
    fn a_preset_window_centres_on_the_shown_stretch() {
        let entries = vec![
            entry("a", "llm.output", 0, 3600),
            entry("b", "llm.output", 7200, 10800),
        ];
        let axis = build_axis(&entries, now());
        let view = Viewport {
            from: 0.0,
            to: axis.length,
        };
        let window = preset_window(&axis, view, 3_600_000).expect("a window");
        assert!(window.1 - window.0 == 3_600_000);
        assert!(window.0 >= axis.start && window.1 <= axis.end);
        assert!(preset_window(&axis, view, 24 * 3_600_000).is_none());
    }

    #[test]
    fn the_strip_axis_folds_idle_time_and_counts_buckets() {
        let entries = vec![
            entry("a", "llm.output", 0, 10),
            entry("b", "tool.output", 3600, 3610),
        ];
        let axis = build_axis(&entries, now());
        assert_eq!(axis.gaps.len(), 1);
        let strip = strip_axis(&axis, 600.0);
        assert_eq!(strip.gaps.len(), 1);
        let width = bucket_width(&strip, 600.0);
        assert!(width >= 10_000);
        let buckets = activity(&entries, &axis, width);
        assert_eq!(buckets.len(), 2);
        assert_eq!(buckets[0].llm, 1);
        assert_eq!(buckets[1].tool, 1);
    }

    #[test]
    fn clock_ticks_land_on_round_times_and_skip_folds() {
        let entries = vec![
            entry("a", "llm.output", 0, 120),
            entry("b", "llm.output", 7200, 7320),
        ];
        let axis = build_axis(&entries, now());
        let view = Viewport {
            from: 0.0,
            to: axis.length,
        };
        let ticks = clock_ticks(&axis, view, 800.0);
        assert!(!ticks.is_empty());
        assert!(
            ticks
                .iter()
                .all(|tick| tick.left >= 0.0 && tick.left <= 1.0)
        );
        assert!(ticks.iter().any(|tick| tick.major));
    }

    #[test]
    fn a_replay_plays_history_then_catches_up_and_stops() {
        let entries = vec![
            entry("a", "llm.output", 0, 10),
            entry("b", "llm.output", 20, 30),
        ];
        let now_ms = parse_ms("2026-10-28T10:00:00Z").unwrap();
        let axis = build_axis(&entries, now_ms);
        let mut replay = start_replay(&axis, &entries, now_ms, now_ms).expect("a replay");
        assert!(replay.pressed.is_some());
        assert_eq!(replay.at, axis.start);
        replay = advance_replay(&replay, &axis, 5_000.0, &entries, now_ms).expect("still playing");
        assert!(replay.at >= axis.start);
        let shown = entries_at(&entries, parse_ms(&at(5)).unwrap(), now_ms);
        assert_eq!(shown.len(), 1);
        assert_eq!(shown[0].operation_status, "running");
        let mut still = Some(replay);
        let mut guard = 0;
        while let Some(current) = still {
            still = advance_replay(&current, &axis, 15_000.0, &entries, now_ms);
            guard += 1;
            if guard > 10 {
                break;
            }
        }
        assert!(still.is_none() || guard <= 10);
        assert!(start_replay(&axis, &[], now_ms, now_ms).is_none());
    }

    #[test]
    fn a_fold_row_groups_workers_outside_the_window_and_pick_filters_rows() {
        let mut main = entry("m1", "llm.output", 0, 100);
        main.turn_span_id = Some("T1".into());
        let mut worker = entry("w1", "llm.output", 200, 300);
        worker.turn_span_id = Some("W1".into());
        worker.subagent_scope = Some("sub".into());
        let mut door = entry("d1", "subagent.run", 150, 160);
        door.opens_subagent_scope = Some("sub".into());
        door.meta.insert("agent".into(), json!("coder"));
        let entries = vec![main, door, worker];
        let tree = build_waterfall(&entries, now());
        assert_eq!(tree.agents.len(), 2);
        assert_eq!(tree.agents[1].dispatch_holder, Some(0));
        let outside = outside_agents(&tree, 0, 120);
        assert_eq!(outside.get(&1), Some(&FoldSide::Later));
        let rows = display_rows(
            &tree,
            &BTreeMap::new(),
            &BTreeSet::new(),
            &outside,
            &BTreeSet::new(),
        );
        assert!(rows.iter().any(|row| matches!(
            row,
            DisplayRow::Fold {
                side: FoldSide::Later,
                ..
            }
        )));
        let open = display_rows(
            &tree,
            &BTreeMap::new(),
            &BTreeSet::new(),
            &outside,
            &["later".to_owned()].into_iter().collect(),
        );
        assert!(
            open.iter()
                .any(|row| matches!(row, DisplayRow::Agent { agent: 1, .. }))
        );
        let folds: BTreeMap<String, bool> = [("main".to_owned(), true)].into_iter().collect();
        let turns: BTreeSet<String> = ["main:T1".to_owned()].into_iter().collect();
        let start = parse_ms(&at(0)).unwrap();
        let end = parse_ms(&at(160)).unwrap();
        let picked = filter_rows_by_pick(
            display_rows(&tree, &folds, &turns, &BTreeMap::new(), &BTreeSet::new()),
            &tree,
            (start, end),
        );
        assert!(
            picked
                .iter()
                .any(|row| matches!(row, DisplayRow::Span { .. }))
        );
        let order = order_entries_for_keyboard(&tree, &BTreeMap::new(), Some((start, end)));
        assert_eq!(order, vec!["m1".to_owned(), "d1".to_owned()]);
    }

    #[test]
    fn a_turn_breakdown_counts_calls_once_per_span() {
        let mut a = entry("a", "llm.input", 0, 5);
        a.span_id = "one".into();
        let mut b = entry("b", "llm.output", 5, 10);
        b.span_id = "one".into();
        let mut tool = entry("t", "tool.output", 10, 12);
        tool.meta.insert("tool".into(), json!("bash"));
        tool.span_id = "two".into();
        let tree = build_waterfall(&[a, b, tool], now());
        let breakdown = turn_breakdown(&tree.agents[0].turns[0]);
        assert_eq!(breakdown.total, 12_000);
        assert_eq!(breakdown.model_calls, 1);
        assert_eq!(breakdown.tool_calls, 1);
        assert_eq!(
            breakdown.model_ms + breakdown.tool_ms + breakdown.waiting_ms,
            12_000
        );
    }
}
