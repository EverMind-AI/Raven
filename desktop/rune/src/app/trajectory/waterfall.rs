//! The trajectory waterfall's pure model: agents, their turns and rows, the
//! folded time axis, and the incremental index the page refreshes from.

use std::collections::{BTreeMap, BTreeSet};

use std::sync::Arc;

use serde_json::Value;

use crate::clock::parse_ms;
use crate::protocol::TrajectoryEntry;

pub const LIVE_WINDOW_MS: i64 = 30 * 60_000;
pub const IDLE_MS: i64 = 60_000;
pub const TRAIL_PAD: f64 = 0.02;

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

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Figures {
    pub start: i64,
    pub end: i64,
    pub turns: usize,
    pub llm_calls: usize,
    pub tool_calls: usize,
    pub errors: usize,
    pub first_error: Option<String>,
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
        return format!("{agent} / {label}");
    }
    label
        .or(agent)
        .or_else(|| door.and_then(|entry| meta_str(entry, "instance")))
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
        failure: rows
            .iter()
            .any(|row| segment_of(&row.entry) == ActivityKind::Failure),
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
    agents
}

#[cfg(test)]
fn build_waterfall(entries: &[TrajectoryEntry], now: i64) -> Waterfall {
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

pub fn summarize(waterfall: &Waterfall, entries: &[TrajectoryEntry]) -> Figures {
    let mut figures = Figures::default();
    let mut start = i64::MAX;
    let mut end = i64::MIN;
    for agent in &waterfall.agents {
        start = start.min(agent.start);
        end = end.max(agent.end);
        figures.turns += agent.turns.len();
    }
    let mut llm = BTreeSet::new();
    let mut tools = BTreeSet::new();
    let mut first_error: Option<&TrajectoryEntry> = None;
    for entry in entries {
        if entry.kind.starts_with("llm.") {
            llm.insert((&entry.trace_id, &entry.span_id));
        } else if entry.kind.starts_with("tool.") {
            tools.insert((&entry.trace_id, &entry.span_id));
        }
        if segment_of(entry) != ActivityKind::Failure {
            continue;
        }
        figures.errors += 1;
        if first_error.is_none_or(|held| entry_start(entry) < entry_start(held)) {
            first_error = Some(entry);
        }
    }
    figures.start = if start == i64::MAX { 0 } else { start };
    figures.end = if end == i64::MIN { 0 } else { end };
    figures.llm_calls = llm.len();
    figures.tool_calls = tools.len();
    figures.first_error = first_error.map(|entry| entry.entry_id.clone());
    figures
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

fn axis_of(runs: &[Interval], pad: f64) -> TimeAxis {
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
    let gap_width = (active as f64 / 50.0).clamp(1_000.0, 15_000.0);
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
        append(cursor, run.start, run.start - cursor > IDLE_MS);
        append(cursor.max(run.start), run.end, false);
        cursor = cursor.max(run.end);
    }
    append(cursor, end, end - cursor > IDLE_MS);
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

pub fn build_axis(waterfall: &Waterfall) -> TimeAxis {
    let intervals = waterfall
        .agents
        .iter()
        .flat_map(|agent| {
            agent
                .turns
                .iter()
                .flat_map(|turn| turn.rows.iter())
                .chain(&agent.loose)
        })
        .filter(|row| row.start != 0 || row.end != 0)
        .map(|row| Interval {
            start: row.start,
            end: row.end,
        })
        .collect();
    axis_of(&merge_intervals(intervals), TRAIL_PAD)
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

pub fn display_rows(
    waterfall: &Waterfall,
    agent_folds: &BTreeMap<String, bool>,
    open_turns: &BTreeSet<String>,
) -> Vec<DisplayRow> {
    let folded_by_default = waterfall.agents.len() > 1;
    let mut rows = Vec::new();
    for (agent_index, agent) in waterfall.agents.iter().enumerate() {
        rows.push(DisplayRow::Agent {
            key: format!("trajectory-wf-agent-{}", agent.key),
            agent: agent_index,
        });
        let open = agent_folds
            .get(&agent.key)
            .copied()
            .unwrap_or(!folded_by_default);
        if !open {
            continue;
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
    rows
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
            Self::Agent { key, .. } | Self::Turn { key, .. } | Self::Span { key, .. } => key,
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
        let tree = build_waterfall(&[instant], now() + LIVE_WINDOW_MS);
        let axis = build_axis(&tree);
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
        let axis = build_axis(&build_waterfall(&entries, now_ms));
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
        let figures = summarize(&w, &entries);
        assert_eq!(figures.llm_calls, 1);
        assert_eq!(figures.tool_calls, 1);
        assert_eq!(figures.errors, 1);
        assert_eq!(figures.turns, 1);
    }

    #[test]
    fn display_rows_open_the_only_agent_by_default() {
        let rows = vec![entry("a", |_| {})];
        let w = build_waterfall(&rows, now());
        let drawn = display_rows(&w, &BTreeMap::new(), &BTreeSet::new());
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
