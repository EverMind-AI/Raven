//! The trajectory waterfall: the six-figure header, the activity strip, the
//! clock ruler with its picked stretch, and the windowed agent/turn/span tree.

use std::collections::BTreeMap;

use super::*;
use crate::app::trajectory as model;
use crate::app::trajectory::words;
use crate::app::trajectory::{ActivityKind, DisplayRow, FoldSide, Viewport, WindowText};

const ROW: f32 = 30.0;
const GUIDE_X: f32 = 21.0;
const TURN_GUIDE_X: f32 = 35.0;

// -- tones ---------------------------------------------------------------

const WF_QUIET: Tone = Tone::pair(0xb4b4b4, 0x8a8a88);
const WF_HOVER: Tone = Tone::pair(0xfafafa, 0x262626);
const WF_SOFT: Tone = Tone::pair(0xf1f2f4, 0x2e2e30);
const WF_TILE: Tone = Tone::pair(0xfbfbfc, 0x2a2a2c);
const WF_TONE1_BG: Tone = Tone::pair(0xf7f9fe, 0x212938);
const WF_TONE1_LINE: Tone = Tone::pair(0xe6ecf9, 0x2f3b55);
const WF_TONE2_BG: Tone = Tone::pair(0xf7fbf8, 0x1f2a22);
const WF_TONE2_LINE: Tone = Tone::pair(0xe4f0e7, 0x2c3f31);
const WF_TONE3_BG: Tone = Tone::pair(0xfaf8fd, 0x282233);
const WF_TONE3_LINE: Tone = Tone::pair(0xeee8f7, 0x3b3150);
const WF_GLYPH: Tone = Tone::pair(0xb48ce0, 0xc9aef2);
const WF_FROM_FG: Tone = Tone::pair(0x3f6b2c, 0x9fd48a);
const WF_FROM_BG: Tone = Tone::pair(0xf1f7ee, 0x22301d);
const WF_FROM_LINE: Tone = Tone::pair(0xd9e7d2, 0x34482b);
const WF_SLOW_FG: Tone = Tone::pair(0xc2713a, 0xe8a06c);
const WF_SLOW_BG: Tone = Tone::pair(0xfdf0e3, 0x3d2a1a);
const WF_MODEL: Tone = Tone::pair(0x6a5ae0, 0x776ae0);
const WF_TOOL: Tone = Tone::pair(0x1e9e8c, 0x25a28f);
const WF_USER_BG: Tone = Tone::pair(0xeef0f2, 0x2b2f34);
const WF_USER_LINE: Tone = Tone::pair(0xcdd4db, 0x4a5159);
const WF_SUB_BG: Tone = Tone::pair(0xe7f1e7, 0x22331f);
const WF_SUB_LINE: Tone = Tone::pair(0xbcdabc, 0x3b5933);
const WF_WAIT_BG: Tone = Tone::pair(0xf4f4f4, 0x2a2a2a);
const WF_WAIT_LINE: Tone = Tone::pair(0xd3d3d3, 0x4a4a4a);
const WF_GRID: Tone = Tone::pair(0xe9ebee, 0x2c2c2e);
const WF_GUIDE: Tone = Tone::pair(0xdfe4e9, 0x3a3a3d);
const WF_GRID_MAJOR: Tone = Tone::pair(0xd5d9de, 0x3d3d41);
const WF_MAIN: Tone = Tone::pair(0xb8892a, 0xb68a30);
const WF_AGENT: Tone = Tone::pair(0x66635c, 0xa8a49a);
const WF_ERR: Tone = Tone::pair(0xd0453b, 0xec6b5f);
const RULER_DIM: Tone = Tone::rgba(0x1f2328, 0.07, 0xffffff, 0.06);
const RULER_PICK: Tone = Tone::rgba(0x1f2328, 0.35, 0xffffff, 0.35);
const RULER_GRIP_LINE: Tone = Tone::rgba(0x1f2328, 0.30, 0xffffff, 0.30);
const RULER_GRIP_LINE_HOVER: Tone = Tone::rgba(0x1f2328, 0.55, 0xffffff, 0.55);
const RULER_GRIP_BG: Tone = Tone::pair(0xffffff, 0x3a3a3d);
const ACT_VEIL: Tone = Tone::rgba(0xffffff, 0.62, 0x202020, 0.62);

fn tw(key: &str, fallback: &str) -> String {
    shared_word(key, fallback)
}

fn tf(key: &str, fallback: &str, args: &[(&str, &str)]) -> String {
    shared_fill(key, fallback, args)
}

// -- helpers -------------------------------------------------------------

fn meta_str<'a>(entry: &'a TrajectoryEntry, key: &str) -> Option<&'a str> {
    entry
        .meta
        .get(key)
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
}

fn call_name(entry: &TrajectoryEntry) -> String {
    if entry.kind.starts_with("tool.")
        && let Some(tool) = meta_str(entry, "tool")
    {
        return words::tool_label(tool);
    }
    if entry.kind.starts_with("llm.") {
        return words::kind_label(&entry.kind);
    }
    entry
        .preview
        .clone()
        .filter(|preview| !preview.trim().is_empty())
        .unwrap_or_else(|| entry.span_name.clone())
}

fn call_subject(entry: &TrajectoryEntry) -> Option<String> {
    model::call_subject(entry)
}

fn span_class(entry: &TrajectoryEntry) -> &'static str {
    if entry.failure_entry {
        "failure"
    } else if entry.kind.starts_with("tool.") {
        "tool"
    } else if entry.kind == "user.input" {
        "user"
    } else if entry.kind.starts_with("llm.") {
        "model"
    } else {
        "other"
    }
}

fn span_tones(entry: &TrajectoryEntry) -> (Tone, Tone) {
    match span_class(entry) {
        "failure" => (WF_ERR, WF_ERR),
        "tool" => (WF_TOOL, WF_TOOL),
        "user" => (WF_USER_BG, WF_USER_LINE),
        "model" => (WF_MODEL, WF_MODEL),
        _ => (WF_WAIT_BG, WF_WAIT_LINE),
    }
}

fn segment_tones(kind: ActivityKind) -> (Tone, Tone) {
    match kind {
        ActivityKind::Failure => (WF_ERR, WF_ERR),
        ActivityKind::Subagent => (WF_SUB_BG, WF_SUB_LINE),
        ActivityKind::Model => (WF_MODEL, WF_MODEL),
        ActivityKind::Tool => (WF_TOOL, WF_TOOL),
        ActivityKind::Waiting | ActivityKind::Input => (WF_WAIT_BG, WF_WAIT_LINE),
    }
}

fn normalize_agent_word(raw: &str) -> String {
    let mut word = String::new();
    let mut last = false;
    for ch in raw.to_lowercase().chars() {
        if ch.is_ascii_alphanumeric() {
            word.push(ch);
            last = false;
        } else if !last {
            word.push('_');
            last = true;
        }
    }
    word.trim_matches('_').to_owned()
}

fn preset_of(agent: &model::WaterfallAgent) -> Option<&'static str> {
    const ALIASES: &[(&str, &str)] = &[
        ("claude", "claude_code"),
        ("claude_code", "claude_code"),
        ("claudecode", "claude_code"),
        ("codex", "codex"),
        ("hermes", "hermes"),
        ("hermes_agent", "hermes"),
        ("openclaw", "openclaw"),
        ("opencode", "opencode"),
        ("pi", "pi"),
        ("qwen", "qwen_code"),
        ("qwen_code", "qwen_code"),
        ("kimi", "kimi_code"),
        ("kimi_code", "kimi_code"),
        ("kiro", "kiro"),
        ("kiro_cli", "kiro"),
        ("kiro_cli_agent", "kiro"),
        ("grok", "grok"),
        ("copilot", "github_copilot"),
        ("github_copilot", "github_copilot"),
        ("qoder", "qoder"),
        ("codebuddy", "codebuddy"),
        ("minimax", "minimax_code"),
        ("minimax_code", "minimax_code"),
        ("antigravity", "antigravity"),
        ("zcode", "zcode"),
        ("dsh", "dsh"),
        ("deepseek_harness", "dsh"),
        ("deepseek_harness_acp", "dsh"),
        ("mirothinker", "mirothinker"),
    ];
    let meta = agent.door.as_ref().map(|door| &door.meta)?;
    let raw = meta
        .get("agent")
        .and_then(Value::as_str)
        .or_else(|| meta.get("instance").and_then(Value::as_str))
        .unwrap_or_default();
    let word = normalize_agent_word(raw);
    if word.is_empty() {
        return None;
    }
    let direct = ALIASES
        .iter()
        .find(|(alias, _)| *alias == word)
        .or_else(|| {
            let head = word.split('_').next().unwrap_or_default();
            ALIASES.iter().find(|(alias, _)| *alias == head)
        })
        .map(|(_, preset)| *preset);
    direct.filter(|preset| crate::brand::mark_file(Some(preset), false, None).is_some())
}

fn own_name(agent: &model::WaterfallAgent) -> String {
    let Some(door) = agent.door.as_ref() else {
        return String::new();
    };
    door.meta
        .get("agent")
        .and_then(Value::as_str)
        .or_else(|| door.meta.get("instance").and_then(Value::as_str))
        .unwrap_or_default()
        .to_owned()
}

fn own_of(agent: &model::WaterfallAgent) -> bool {
    let name = own_name(agent);
    let trimmed = name.trim().to_lowercase();
    let Some(rest) = trimmed.strip_prefix("raven") else {
        return false;
    };
    rest.chars()
        .next()
        .is_none_or(|ch| !ch.is_ascii_alphanumeric())
}

fn agent_tile(state: &State, agent: &model::WaterfallAgent, index: usize) -> El {
    let (bg, line) = match index % 4 {
        1 => (WF_TONE1_BG, WF_TONE1_LINE),
        2 => (WF_TONE2_BG, WF_TONE2_LINE),
        3 => (WF_TONE3_BG, WF_TONE3_LINE),
        _ => (WF_TILE, LINE),
    };
    let mut tile = col()
        .size(22.0, 22.0)
        .center()
        .radius(11.0)
        .fill(color(bg))
        .border(1.0, color(line));
    let file = if agent.scope.is_none() || own_of(agent) {
        Some(crate::brand::own_mark_file(Some(own_name(agent).as_str())))
    } else {
        preset_of(agent).and_then(|preset| crate::brand::mark_file(Some(preset), false, None))
    };
    if let Some(file) = file
        && let Some(pixels) =
            crate::brand::avatar_image(state, file, state.avatar_style, false, 17.0)
    {
        return tile.child(el().size(17.0, 17.0).pixels_fit(&pixels, SurfaceFit::Fit));
    }
    tile = tile.child(glyph(&icons::AGENTS, 13.0, WF_GLYPH));
    tile
}

fn busy_text(ms: i64) -> String {
    model::format_duration(ms)
}

fn busy_cell(text: String, strong: bool) -> El {
    row().w(76.0).pr(14.0).justify_end().child(
        label(
            text.as_str(),
            12.5,
            400.0,
            if strong { TEXT } else { MUTED },
        )
        .truncate(),
    )
}

fn scope_name_of(tree: &model::Waterfall, scope: &str) -> String {
    match model::scope_agent_name(tree, scope) {
        Some(name) if name == "Main" => tw("gui.trajectory.scope.main", "Main"),
        Some(name) => name,
        None => scope.to_owned(),
    }
}

fn task_of(agent: &model::WaterfallAgent) -> String {
    let door = agent.door.as_deref();
    if let Some(label) = door.and_then(|door| meta_str(door, "label")) {
        return label.to_owned();
    }
    let title = model::scope_title(door);
    let known = door.is_some_and(|door| {
        meta_str(door, "label").is_some()
            || meta_str(door, "agent").is_some()
            || meta_str(door, "task_id").is_some()
            || meta_str(door, "tool").is_some()
    });
    if known {
        title
    } else {
        tw("gui.trajectory.scope.untitled", "Sub-agent")
    }
}

fn pick_on_view(state: &State, view: Viewport) -> Option<(f64, f64)> {
    let (a, b) = state.trajectory_picked?;
    let span = view.to - view.from;
    if !(span > 0.0) {
        return None;
    }
    let axis = &state.trajectory_waterfall_axis;
    let fraction = |time: i64| (axis.project(time) - view.from) / span;
    Some((fraction(a), fraction(b)))
}

fn playhead_on_view(state: &State, view: Viewport) -> Option<f64> {
    let replay = state.trajectory_replay.as_ref()?;
    let span = view.to - view.from;
    if !(span > 0.0) {
        return None;
    }
    let at = (state.trajectory_waterfall_axis.project(replay.at) - view.from) / span;
    (0.0..=1.0).contains(&at).then_some(at)
}

fn agent_model(agent: &model::WaterfallAgent) -> Option<String> {
    model::agent_model(agent)
}

fn failures_of(agent: &model::WaterfallAgent) -> Vec<i64> {
    let mut out: Vec<i64> = agent
        .turns
        .iter()
        .flat_map(|turn| turn.rows.iter())
        .chain(agent.loose.iter())
        .filter(|row| row.entry.failure_entry)
        .map(|row| row.start)
        .collect();
    out.sort_unstable();
    out
}

fn failure_dot() -> El {
    let label_text = tw("gui.trajectory.status.error", "Failed");
    el().size(7.0, 7.0)
        .radius(3.5)
        .fill(color(WF_ERR))
        .label(label_text)
        .help(tw("gui.trajectory.status.error", "Failed"))
}

// -- stats header --------------------------------------------------------

struct StatCell {
    key: &'static str,
    label: String,
    value: String,
    value_ink: Tone,
    sub: Option<String>,
    jump: Option<(String, u64)>,
    jump_held: bool,
}

fn stat_cells(state: &State) -> Vec<StatCell> {
    let figures = &state.trajectory_figures;
    let agents = state.trajectory_waterfall.agents.len();
    let duration = if agents > 0 {
        (figures.end - figures.start).max(0)
    } else {
        0
    };
    let span = if agents > 0 {
        let (from, to) = model::span_of(figures.start, figures.end);
        Some(tf(
            "gui.trajectory.stat.span",
            "{from} \u{2192} {to}",
            &[("from", &from), ("to", &to)],
        ))
    } else {
        None
    };
    let mut split_parts: Vec<String> = Vec::new();
    if figures.agents.main > 0 {
        split_parts.push(tf(
            "gui.trajectory.stat.main",
            "{n} main",
            &[("n", &figures.agents.main.to_string())],
        ));
    }
    if figures.agents.sub == 1 {
        split_parts.push(tw("gui.trajectory.stat.sub_one", "1 sub-agent"));
    } else if figures.agents.sub > 1 {
        split_parts.push(tf(
            "gui.trajectory.stat.sub_n",
            "{n} sub-agents",
            &[("n", &figures.agents.sub.to_string())],
        ));
    }
    let agent_sub = (!split_parts.is_empty()).then(|| split_parts.join(" \u{00b7} "));
    let median = figures.median_turn.map(|median| {
        tf(
            "gui.trajectory.stat.median",
            "median {duration}",
            &[("duration", &model::format_duration(median))],
        )
    });
    let model_share = figures.model_share.map(|share| {
        let percent = (share * 100.0).round() as i64;
        tf(
            "gui.trajectory.stat.model_share",
            "{percent}% of busy time",
            &[("percent", &percent.to_string())],
        )
    });
    let tools = (!figures.top_tools.is_empty()).then(|| {
        figures
            .top_tools
            .iter()
            .map(|tool| {
                tf(
                    "gui.trajectory.stat.tool_share",
                    "{name} {percent}%",
                    &[
                        ("name", &words::tool_label(&tool.name)),
                        (
                            "percent",
                            &((tool.share * 100.0).round() as i64).to_string(),
                        ),
                    ],
                )
            })
            .collect::<Vec<_>>()
            .join(" \u{00b7} ")
    });
    let jump_text = tw("gui.trajectory.stat.jump", "Jump to first \u{203a}");
    let first_error = figures.first_error.clone();
    let jump_target = first_error.and_then(|id| {
        state
            .trajectory_entries
            .as_deref()?
            .iter()
            .find(|entry| entry.entry_id == id)
            .map(|entry| (id, entry.revision))
    });
    let whole_has_error = state
        .trajectory_whole_figures
        .as_ref()
        .is_some_and(|whole| whole.first_error.is_some());
    let jump_held = jump_target.is_none() && whole_has_error;
    vec![
        StatCell {
            key: "duration",
            label: tw("gui.trajectory.stat.duration", "DURATION"),
            value: model::format_duration(duration),
            value_ink: TEXT,
            sub: span,
            jump: None,
            jump_held: false,
        },
        StatCell {
            key: "agents",
            label: tw("gui.trajectory.stat.agents", "AGENTS"),
            value: agents.to_string(),
            value_ink: TEXT,
            sub: agent_sub,
            jump: None,
            jump_held: false,
        },
        StatCell {
            key: "turns",
            label: tw("gui.trajectory.stat.turns", "TURNS"),
            value: figures.turns.to_string(),
            value_ink: TEXT,
            sub: median,
            jump: None,
            jump_held: false,
        },
        StatCell {
            key: "llm",
            label: tw("gui.trajectory.stat.llm", "LLM CALLS"),
            value: figures.llm_calls.to_string(),
            value_ink: TEXT,
            sub: model_share,
            jump: None,
            jump_held: false,
        },
        StatCell {
            key: "tool",
            label: tw("gui.trajectory.stat.tool", "TOOL CALLS"),
            value: figures.tool_calls.to_string(),
            value_ink: TEXT,
            sub: tools,
            jump: None,
            jump_held: false,
        },
        StatCell {
            key: "errors",
            label: tw("gui.trajectory.stat.errors", "ERRORS"),
            value: figures.errors.to_string(),
            value_ink: if figures.errors > 0 { WF_ERR } else { TEXT },
            sub: None,
            jump: jump_target,
            jump_held,
        },
    ]
    .into_iter()
    .map(|mut cell| {
        if cell.key == "errors" {
            cell.sub = if cell.jump.is_some() || cell.jump_held {
                Some(jump_text.clone())
            } else {
                None
            };
        }
        cell
    })
    .collect()
}

fn replay_readout(replay: &model::Replay) -> String {
    model::replay_readout(replay)
}

fn stats_header(state: &State) -> El {
    let cells = stat_cells(state);
    let mut inner = row()
        .key("trajectory-wf-stats-inner")
        .h_full()
        .center_y()
        .gap(0.0);
    for (index, cell) in cells.into_iter().enumerate() {
        let mut wrap = col()
            .key(format!("trajectory-wf-stat-{}", cell.key))
            .h_full()
            .pl(if index == 0 { 4.0 } else { 20.0 })
            .pr(20.0)
            .gap(8.0);
        if index > 0 {
            wrap = wrap
                .border_sides([0.0, 0.0, 0.0, 1.0], color(LINE_SOFT))
                .pl(20.0);
        }
        wrap = wrap.child(
            label(cell.label.as_str(), 11.0, 500.0, FAINT)
                .font(TextStyle::new(11.0, 500.0).lh(11.0).tracking(1.1))
                .truncate(),
        );
        wrap = wrap.child(
            label(cell.value.as_str(), 23.0, 600.0, cell.value_ink)
                .font(TextStyle::new(23.0, 600.0).lh(23.0).tracking(-0.23))
                .truncate(),
        );
        if let Some(sub) = &cell.sub {
            if cell.key == "errors" {
                if let Some((id, revision)) = cell.jump.clone() {
                    wrap = wrap.child(
                        row()
                            .key("trajectory-first-error")
                            .role("button")
                            .label(sub.as_str())
                            .focusable(true)
                            .focus_ring(2.0, -1.0, color(FOCUS_WARM))
                            .radius(3.0)
                            .hover_fill(color(WASH))
                            .child(
                                label(sub.as_str(), 11.5, 500.0, super::theme::CLAY)
                                    .font(TextStyle::new(11.5, 500.0).lh(11.5)),
                            )
                            .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                                s.pick_trajectory_entry(&id, revision, tx)
                            }),
                    );
                } else if cell.jump_held {
                    wrap = wrap.child(
                        label(sub.as_str(), 11.5, 500.0, super::theme::CLAY)
                            .font(TextStyle::new(11.5, 500.0).lh(11.5))
                            .opacity(0.0),
                    );
                }
            } else {
                wrap = wrap.child(
                    label(sub.as_str(), 11.5, 400.0, FAINT)
                        .font(TextStyle::new(11.5, 400.0).lh(11.5))
                        .truncate()
                        .key(format!("trajectory-wf-stat-{}-sub", cell.key)),
                );
            }
        }
        inner = inner.child(wrap);
    }
    let replaying = state.trajectory_replay.is_some();
    let replay_text = if replaying {
        tw("gui.trajectory.replay.stop", "Stop")
    } else {
        tw("gui.trajectory.replay.start", "Replay")
    };
    let replay_help = match &state.trajectory_replay {
        None => {
            let seconds = (model::REPLAY_MS / 1000.0) as i64;
            tf(
                "gui.trajectory.replay.hint",
                "Replay the session from its first step, in at most {seconds} seconds",
                &[("seconds", &seconds.to_string())],
            )
        }
        Some(replay) if replay.pressed.is_none() => tf(
            "gui.trajectory.replay.catching_up",
            "Catching up to the present at {rate} speed",
            &[("rate", &replay_readout(replay))],
        ),
        Some(_) => replay_text.clone(),
    };
    let axis_has_time = state.trajectory_waterfall_axis.end > state.trajectory_waterfall_axis.start;
    let replay_enabled = replaying || axis_has_time;
    let mut replay_button = row()
        .key("trajectory-wf-replay")
        .role("button")
        .label(replay_text.as_str())
        .help(replay_help.clone())
        .focusable(replay_enabled)
        .focus_ring(2.0, -2.0, color(FOCUS_WARM))
        .disabled(!replay_enabled)
        .h(25.0)
        .py(6.0)
        .px(11.0)
        .border_layout()
        .gap(6.0)
        .center()
        .radius(9.0)
        .fill(if replaying {
            color(WF_SOFT)
        } else {
            color(PAPER)
        })
        .border_sides([1.0; 4], color(LINE))
        .child(glyph(
            if replaying {
                &icons::STOP
            } else {
                &icons::PLAY
            },
            13.0,
            if replaying { TEXT } else { MUTED },
        ))
        .child(
            label(
                replay_text.as_str(),
                11.0,
                500.0,
                if replaying { TEXT } else { MUTED },
            )
            .font(TextStyle::new(11.0, 500.0).lh(11.0)),
        );
    if let Some(replay) = &state.trajectory_replay {
        replay_button = replay_button.child(
            label(replay_readout(replay).as_str(), 11.0, 500.0, MUTED)
                .font(TextStyle::new(11.0, 500.0).lh(11.0)),
        );
    }
    if !replay_enabled {
        replay_button = replay_button.opacity(0.45);
    }
    if replay_enabled {
        replay_button = replay_button.on_press(|s: &mut State, tx: &mut rune::Tx| {
            if s.toggle_trajectory_replay() {
                tx.scroll_to_instant("trajectory-waterfall", 0.0, 0.0);
                tx.wake_after_key(rune::WakeKey::new(3), std::time::Duration::from_millis(33));
            }
        });
    }
    let active = state.trajectory_active_preset();
    let mut zoom = row()
        .key("trajectory-wf-zoom")
        .role("group")
        .label(tw("gui.trajectory.zoom.label", "Window").as_str())
        .h(26.0)
        .radius(9.0)
        .border_layout()
        .border_sides([1.0; 4], color(LINE))
        .fill(color(PAPER))
        .clip_rounded(9.0);
    for (index, (name, key, length)) in [
        ("fit", "gui.trajectory.zoom.fit", None),
        ("3h", "gui.trajectory.zoom.3h", Some(3 * 3_600_000i64)),
        ("1h", "gui.trajectory.zoom.1h", Some(3_600_000)),
        ("15m", "gui.trajectory.zoom.15m", Some(15 * 60_000)),
    ]
    .into_iter()
    .enumerate()
    {
        let pressed = active == Some(name);
        let mut button = row()
            .key(format!("trajectory-wf-zoom-{name}"))
            .role("button")
            .label(tw(key, name).as_str())
            .checked(pressed)
            .focusable(true)
            .focus_ring(2.0, -2.0, color(FOCUS_WARM))
            .h(24.0)
            .px(11.0)
            .center()
            .fill(if pressed {
                color(TEXT)
            } else {
                Color::TRANSPARENT
            });
        if index > 0 {
            button = button.border_sides([0.0, 0.0, 0.0, 1.0], color(LINE));
        }
        if !pressed {
            button = button.hover_group_pointer();
        }
        let text_el = label(
            tw(key, name).as_str(),
            12.0,
            500.0,
            if pressed { PAPER } else { MUTED },
        )
        .font(TextStyle::new(12.0, 500.0).lh(12.0));
        let text_el = if pressed {
            text_el
        } else {
            text_el.group_color(color(TEXT))
        };
        zoom = zoom.child(
            button
                .child(text_el)
                .on_press(move |s: &mut State| s.choose_trajectory_preset(length)),
        );
    }
    let fold_text = tw("gui.trajectory.fold_all", "Collapse");
    let fold_all = row()
        .key("trajectory-wf-foldall")
        .role("button")
        .label(fold_text.as_str())
        .focusable(true)
        .focus_ring(2.0, -2.0, color(FOCUS_WARM))
        .h(25.0)
        .py(6.0)
        .px(11.0)
        .border_layout()
        .center()
        .radius(9.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(LINE))
        .child(
            label(fold_text.as_str(), 11.0, 500.0, MUTED)
                .font(TextStyle::new(11.0, 500.0).lh(11.0)),
        )
        .on_press(State::fold_all_trajectory);
    let tools = row()
        .key("trajectory-wf-tools")
        .h_full()
        .center_y()
        .gap(8.0)
        .pl(16.0)
        .child(replay_button)
        .child(zoom)
        .child(fold_all);
    inner = inner.child(rune::spacer()).child(tools);
    row()
        .key("trajectory-wf-stats")
        .w_full()
        .h(model::WF_STATS_H)
        .pt(16.0)
        .pb(16.0)
        .pl(24.0)
        .pr(24.0)
        .scroll_x()
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE))
        .child(inner)
}

// -- activity strip ------------------------------------------------------

fn diamond(x: f32, y: f32, size: f32, ink: Tone) -> El {
    let half = size * 0.5;
    let shape = rune::Shape::new().fill(
        vec![[half, 0.0], [size, half], [half, size], [0.0, half]],
        color(ink),
    );
    el().absolute(x - half, y - half)
        .size(size, size)
        .shape(shape)
}

fn activity_strip(state: &State, gutter: f32, track: f32) -> Option<El> {
    if state.trajectory_waterfall.agents.is_empty() {
        return None;
    }
    let axis = model::strip_axis(&state.trajectory_waterfall_axis, track as f64);
    let bucket_ms = model::bucket_width(&axis, track as f64);
    let buckets = model::activity(&state.trajectory_shown_entries, &axis, bucket_ms);
    let peak = buckets
        .iter()
        .map(|bucket| bucket.llm + bucket.tool)
        .max()
        .unwrap_or(1)
        .max(1) as f32;
    let full = axis.length.max(1.0);
    let bar_h = 48.0_f32;
    let base_bottom = 26.0_f32;
    let bar_top = model::WF_ACT_H - base_bottom - bar_h;
    let title = tw("gui.trajectory.activity.title", "ACTIVITY");
    let per = tf(
        "gui.trajectory.activity.per",
        "calls per {length} \u{b7} idle time folded",
        &[("length", &model::length_of(bucket_ms))],
    );
    let mut legend = row().gap(0.0).center_y();
    for (index, (kind, key, text)) in [
        ("llm", "gui.trajectory.activity.llm", "LLM call"),
        ("tool", "gui.trajectory.activity.tool", "Tool call"),
        ("error", "gui.trajectory.activity.error", "Error"),
    ]
    .into_iter()
    .enumerate()
    {
        let swatch = if kind == "error" {
            el().size(7.0, 7.0).shape(rune::Shape::new().fill(
                vec![[3.5, 0.0], [7.0, 3.5], [3.5, 7.0], [0.0, 3.5]],
                color(WF_ERR),
            ))
        } else {
            el().size(9.0, 9.0)
                .radius(2.0)
                .fill(color(if kind == "llm" { WF_MODEL } else { WF_TOOL }))
        };
        let swatch = if index > 0 { swatch.ml(12.0) } else { swatch };
        legend = legend.child(swatch.mr(5.0)).child(
            label(tw(key, text).as_str(), 11.5, 400.0, MUTED)
                .font(TextStyle::new(11.5, 400.0).lh(11.5)),
        );
    }
    let key_col = col()
        .key("trajectory-act-key")
        .w(gutter)
        .h(model::WF_ACT_H)
        .pl(24.0)
        .pr(16.0)
        .gap(6.0)
        .justify_center()
        .child(
            label(title.as_str(), 10.5, 500.0, FAINT)
                .font(TextStyle::new(10.5, 500.0).lh(10.5).tracking(0.945)),
        )
        .child(
            label(per.as_str(), 12.0, 400.0, FAINT)
                .font(TextStyle::new(12.0, 400.0).lh(12.0))
                .truncate(),
        )
        .child(legend);
    let mut plot = col()
        .key("trajectory-act-plot")
        .w(track)
        .h(model::WF_ACT_H)
        .cursor(rune::Cursor::Crosshair)
        .on_drag(
            move |s: &mut State, d: &mut rune::Drag, tx: &mut rune::Tx| {
                let fraction = (d.x / track.max(1.0)).clamp(0.0, 1.0) as f64;
                match d.phase {
                    rune::Phase::Down => s.strip_drag_down(fraction, track as f64),
                    rune::Phase::Move => s.strip_drag_move(fraction, track as f64),
                    rune::Phase::Up => {
                        if d.cancelled() {
                            s.strip_drag_cancel();
                        } else {
                            s.strip_drag_up(fraction, track as f64);
                        }
                        tx.scroll_to_instant("trajectory-waterfall", 0.0, 0.0);
                    }
                }
            },
        );
    plot = plot.child(
        el().absolute(0.0, model::WF_ACT_H - base_bottom)
            .w(track)
            .h(1.0)
            .fill(color(LINE)),
    );
    for bucket in &buckets {
        let left = (axis.project(bucket.start) / full).clamp(0.0, 1.0) as f32;
        let right = (axis.project(bucket.end) / full).clamp(0.0, 1.0) as f32;
        let width = ((right - left) * track).max(1.0);
        let x = left * track;
        let mut column = col()
            .absolute(x, bar_top)
            .w(width)
            .h(bar_h)
            .border_layout()
            .justify_end()
            .gap(1.0)
            .pl(1.0)
            .pr(1.0);
        let tool_h = if bucket.tool > 0 {
            ((bucket.tool as f32 / peak) * bar_h).max(1.0)
        } else {
            0.0
        };
        let llm_h = if bucket.llm > 0 {
            ((bucket.llm as f32 / peak) * bar_h).max(1.0)
        } else {
            0.0
        };
        if tool_h > 0.0 {
            column = column.child(el().w_full().h(tool_h).radius(1.5).fill(color(WF_TOOL)));
        }
        if llm_h > 0.0 {
            column = column.child(el().w_full().h(llm_h).fill(color(WF_MODEL)));
        }
        plot = plot.child(column);
        if bucket.failed {
            let stack = ((bucket.llm + bucket.tool) as f32 / peak) * bar_h;
            let cx = x + width * 0.5;
            let cy = model::WF_ACT_H - base_bottom - stack - 6.0;
            plot = plot.child(diamond(cx, cy, 6.0, WF_ERR));
        }
    }
    for gap in &axis.gaps {
        let left = (gap.from / full) as f32;
        let width = ((gap.to - gap.from) / full) as f32 * track;
        if width < 22.0 {
            continue;
        }
        plot = plot.child(
            col()
                .absolute(left, 12.0)
                .w(width)
                .h(model::WF_ACT_H - 12.0 - base_bottom)
                .radius(5.0)
                .fill(color(WF_SOFT))
                .justify_end()
                .center()
                .pb(4.0)
                .child(
                    label(
                        model::idle_length(gap.end - gap.start).as_str(),
                        10.5,
                        400.0,
                        FAINT,
                    )
                    .font(TextStyle::new(10.5, 400.0).lh(10.5)),
                ),
        );
    }
    let mut days: Vec<(f32, String)> = vec![(0.0, model::day_of(axis.start, false))];
    let mut day = model::day_of(axis.start, false);
    for gap in &axis.gaps {
        let next = model::day_of(gap.end, false);
        if next != day {
            days.push((((gap.to / full) as f32), next.clone()));
            day = next;
        }
    }
    for (left, text) in days {
        plot = plot.child(
            label(text.as_str(), 10.5, 600.0, TEXT)
                .font(TextStyle::new(10.5, 600.0).lh(10.5))
                .absolute(left * track + 2.0, 0.0),
        );
    }
    plot = plot
        .child(
            label(
                model::clock_of(axis.start, model::ClockPrecision::Minute).as_str(),
                10.5,
                500.0,
                MUTED,
            )
            .font(TextStyle::new(10.5, 500.0).lh(10.5))
            .absolute(0.0, model::WF_ACT_H - 9.0 - 10.5),
        )
        .child(
            row()
                .absolute(track - 70.0, model::WF_ACT_H - 9.0 - 10.5)
                .w(70.0)
                .justify_end()
                .child(
                    label(
                        model::clock_of(axis.unproject(full), model::ClockPrecision::Minute)
                            .as_str(),
                        10.5,
                        500.0,
                        MUTED,
                    )
                    .font(TextStyle::new(10.5, 500.0).lh(10.5)),
                ),
        );
    if state.trajectory_zoomed() {
        let (window_from, window_to) = state.trajectory_window();
        let lo = (axis.project(window_from) / full).clamp(0.0, 1.0) as f32;
        let hi = (axis.project(window_to) / full).clamp(0.0, 1.0) as f32;
        let brush_h = model::WF_ACT_H - 12.0 - base_bottom;
        plot = plot
            .child(
                el().absolute(0.0, 12.0)
                    .w(lo * track)
                    .h(brush_h)
                    .fill(color(ACT_VEIL)),
            )
            .child(
                el().absolute(hi * track, 12.0)
                    .w(((1.0 - hi) * track).max(0.0))
                    .h(brush_h)
                    .fill(color(ACT_VEIL)),
            )
            .child(
                el().absolute(lo * track, 12.0)
                    .w(((hi - lo) * track).max(2.0))
                    .h(brush_h)
                    .radius(4.0)
                    .border(1.0, color(TEXT)),
            )
            .child(
                el().absolute(lo * track - 3.0, 12.0 + brush_h * 0.5 - 9.0)
                    .size(6.0, 18.0)
                    .radius(3.0)
                    .fill(color(PAPER))
                    .border(1.0, color(TEXT)),
            )
            .child(
                el().absolute(hi * track - 3.0, 12.0 + brush_h * 0.5 - 9.0)
                    .size(6.0, 18.0)
                    .radius(3.0)
                    .fill(color(PAPER))
                    .border(1.0, color(TEXT)),
            );
    }
    Some(
        row()
            .key("trajectory-act")
            .w(gutter + track)
            .h(model::WF_ACT_H)
            .gap(0.0)
            .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE))
            .child(key_col)
            .child(plot),
    )
}

// -- ruler and head ------------------------------------------------------

fn line_left(left: f64) -> f32 {
    if left >= 1.0 { 1.0 } else { left as f32 }
}

fn head_row(state: &State, gutter: f32, track: f32, view: Viewport) -> El {
    let axis = &state.trajectory_waterfall_axis;
    let replaying = state.trajectory_replay.is_some();
    let clock_now = state
        .trajectory_replay
        .as_ref()
        .map(|replay| replay.at)
        .unwrap_or_else(|| crate::clock::now_ms() as i64);
    let _ = clock_now;
    let (window_from, window_to) = state.trajectory_window();
    let figures = &state.trajectory_figures;
    let has_agents = !state.trajectory_waterfall.agents.is_empty();
    let shown_from = window_from.clamp(figures.start, figures.end.max(figures.start));
    let shown_to = window_to.max(shown_from).min(figures.end.max(shown_from));
    let step = model::step_for(view, track as f64);
    let named: WindowText = model::window_text(
        shown_from,
        shown_to,
        if step < 60_000 {
            model::ClockPrecision::Second
        } else {
            model::ClockPrecision::Minute
        },
    );
    let window_text = if state.trajectory_zoomed() {
        tf(
            "gui.trajectory.window.zoomed",
            "{from} \u{2013} {to} \u{00b7} {length} window",
            &[
                ("from", &named.from),
                ("to", &named.to),
                ("length", &model::length_of(window_to - window_from)),
            ],
        )
    } else {
        tf(
            "gui.trajectory.window.whole",
            "{from} \u{2013} {to} \u{00b7} whole session",
            &[("from", &named.from), ("to", &named.to)],
        )
    };
    let mut label_col = row()
        .key("trajectory-wf-headlabel")
        .w(gutter)
        .h(model::WF_RULER_H)
        .center_y()
        .gap(0.0);
    if has_agents {
        label_col = label_col.child(
            row()
                .key("trajectory-wf-window")
                .grow(1.0)
                .min_w(0.0)
                .pl(24.0)
                .pr(16.0)
                .center_y()
                .gap(8.0)
                .child(
                    label(named.day.as_str(), 12.5, 600.0, TEXT)
                        .font(TextStyle::new(12.5, 600.0).lh(12.5))
                        .truncate(),
                )
                .child(
                    label(window_text.as_str(), 12.5, 400.0, FAINT)
                        .font(TextStyle::new(12.5, 400.0).lh(12.5))
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                ),
        );
    } else {
        label_col = label_col.child(el().grow(1.0));
    }
    label_col = label_col.child(
        row().w(76.0).pr(14.0).justify_end().child(
            label(
                tw("gui.trajectory.busy", "BUSY").as_str(),
                10.5,
                500.0,
                FAINT,
            )
            .font(TextStyle::new(10.5, 500.0).lh(10.5).tracking(0.945))
            .truncate(),
        ),
    );
    let marks = model::clock_ticks(axis, view, track as f64);
    let mut ruler = col()
        .key("trajectory-ruler")
        .w(track)
        .h(model::WF_RULER_H)
        .cursor(rune::Cursor::Crosshair)
        .on_drag(
            move |s: &mut State, d: &mut rune::Drag, tx: &mut rune::Tx| {
                let fraction = (d.x / track.max(1.0)).clamp(0.0, 1.0) as f64;
                match d.phase {
                    rune::Phase::Down => s.ruler_drag_down(fraction, track),
                    rune::Phase::Move => {
                        s.ruler_drag_move(fraction);
                        tx.scroll_to_instant("trajectory-waterfall", 0.0, 0.0);
                    }
                    rune::Phase::Up => {
                        if d.cancelled() {
                            s.ruler_drag_cancel();
                        } else {
                            s.ruler_drag_up(fraction);
                        }
                        tx.scroll_to_instant("trajectory-waterfall", 0.0, 0.0);
                    }
                }
            },
        );
    for tick in &marks {
        let x = line_left(tick.left) * track;
        let tick_h = if tick.major { 10.0 } else { 6.0 };
        ruler = ruler.child(
            el().absolute(x, model::WF_RULER_H - tick_h)
                .w(1.0)
                .h(tick_h)
                .fill(color(WF_GRID_MAJOR)),
        );
        if x >= 24.0 && track - x >= 24.0 {
            let text = model::tick_label(tick.time, step);
            ruler = ruler.child(
                row()
                    .absolute(x - 45.0, 0.0)
                    .w(90.0)
                    .h(model::WF_RULER_H)
                    .justify_center()
                    .child(
                        label(
                            text.as_str(),
                            14.0,
                            if tick.major { 500.0 } else { 400.0 },
                            if tick.major { TEXT } else { FAINT },
                        )
                        .font(
                            TextStyle::new(14.0, if tick.major { 500.0 } else { 400.0 }).lh(56.0),
                        ),
                    ),
            );
        }
    }
    let span = view.to - view.from;
    if span > 0.0 {
        for gap in &axis.gaps {
            let left = ((gap.from - view.from) / span).clamp(0.0, 1.0) as f32;
            let right = ((gap.to - view.from) / span).clamp(0.0, 1.0) as f32;
            let width = (right - left) * track;
            if width < 64.0 {
                continue;
            }
            let said = tf(
                "gui.trajectory.axis.idle",
                "{duration} idle",
                &[("duration", &model::format_duration(gap.end - gap.start))],
            );
            ruler = ruler.child(
                row()
                    .absolute(left * track, 0.0)
                    .w(width)
                    .h(22.0)
                    .center()
                    .border_sides([0.0, 1.0, 0.0, 1.0], color(LINE))
                    .child(
                        label(said.as_str(), 9.0, 400.0, WF_QUIET)
                            .font(TextStyle::new(9.0, 400.0).mono().lh(9.0))
                            .truncate(),
                    ),
            );
        }
    }
    if let Some((from, to)) = pick_on_view(state, view) {
        let lo = from.min(to).clamp(0.0, 1.0) as f32;
        let hi = from.max(to).clamp(0.0, 1.0) as f32;
        ruler = ruler
            .child(
                el().absolute(0.0, 0.0)
                    .w(lo * track)
                    .h(model::WF_RULER_H)
                    .fill(color(RULER_DIM)),
            )
            .child(
                el().absolute(hi * track, 0.0)
                    .w(((1.0 - hi) * track).max(0.0))
                    .h(model::WF_RULER_H)
                    .fill(color(RULER_DIM)),
            )
            .child(
                el().absolute(lo * track, 0.0)
                    .w(((hi - lo) * track).max(0.0))
                    .h(model::WF_RULER_H)
                    .border_sides([0.0, 1.0, 0.0, 1.0], color(RULER_PICK)),
            )
            .child(
                el().absolute((lo * track - 5.0).max(0.0), 9.0)
                    .size(10.0, 38.0)
                    .radius(4.0)
                    .fill(color(RULER_GRIP_BG))
                    .border(1.0, color(RULER_GRIP_LINE))
                    .key("trajectory-ruler-grip-lo"),
            )
            .child(
                el().absolute((hi * track - 5.0).clamp(0.0, (track - 10.0).max(0.0)), 9.0)
                    .size(10.0, 38.0)
                    .radius(4.0)
                    .fill(color(RULER_GRIP_BG))
                    .border(1.0, color(RULER_GRIP_LINE))
                    .key("trajectory-ruler-grip-hi"),
            );
        let _ = RULER_GRIP_LINE_HOVER;
        let _ = replaying;
    }
    if let Some(playhead) = playhead_on_view(state, view) {
        ruler = ruler.child(
            el().absolute(line_left(playhead) * track - 1.0, 0.0)
                .w(2.0)
                .h(model::WF_RULER_H)
                .fill(color(TEXT)),
        );
    }
    row()
        .key("trajectory-wf-head")
        .w(gutter + track)
        .h(model::WF_RULER_H)
        .gap(0.0)
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE))
        .child(label_col)
        .child(ruler)
}

// -- rows ----------------------------------------------------------------

fn guide(x: f32) -> El {
    el().absolute(x, 0.0).w(1.0).h(ROW).fill(color(WF_GUIDE))
}

fn bar_box(
    x: f32,
    top: f32,
    width: f32,
    height: f32,
    radius: f32,
    fill: Tone,
    border: Option<Tone>,
) -> El {
    let mut el = el()
        .absolute(x, top)
        .w(width.max(3.0))
        .h(height)
        .radius(radius)
        .fill(color(fill));
    if let Some(border) = border {
        el = el.border(1.0, color(border));
    }
    el
}

fn agent_row(
    state: &State,
    index: usize,
    display: &DisplayRow,
    gutter: f32,
    track: f32,
    view: Viewport,
) -> El {
    let DisplayRow::Agent { key, agent } = display else {
        return el();
    };
    let Some(agent_data) = state.trajectory_waterfall.agents.get(*agent) else {
        return el();
    };
    let agent_key = agent_data.key.clone();
    let (window_from, window_to) = state.trajectory_window();
    let span = view.to - view.from;
    let collapsed = state
        .trajectory_agent_folds
        .get(&agent_data.key)
        .copied()
        .unwrap_or(state.trajectory_waterfall.agents.len() <= 1);
    let open = !collapsed;
    let name = if agent_data.scope.is_none() {
        tw("gui.trajectory.scope.main", "Main")
    } else {
        task_of(agent_data)
    };
    let main = agent_data.scope.is_none();
    let tone = if main { WF_MAIN } else { WF_AGENT };
    let runs = &agent_data.busy;
    let busy_ms: i64 = runs.iter().map(|run| run.end - run.start).sum();
    let first = runs.first();
    let last = runs.last();
    let shown_runs: Vec<&model::Interval> = runs
        .iter()
        .filter(|run| run.end >= window_from && run.start <= window_to)
        .collect();
    let next_run = (shown_runs.is_empty())
        .then(|| runs.iter().find(|run| run.start > window_to))
        .flatten();
    let previous_run = (shown_runs.is_empty() && next_run.is_none())
        .then_some(last)
        .flatten();

    let mut label_col = row()
        .w(gutter)
        .h(ROW)
        .pl(12.0)
        .gap(6.0)
        .center_y()
        .child(glyph(
            if open {
                &icons::CHEVRON_DOWN
            } else {
                &icons::ARROW_RIGHT
            },
            14.0,
            FAINT,
        ))
        .child(agent_tile(state, agent_data, *agent));
    if !main && open {
        let runner = meta_str(
            agent_data
                .door
                .as_deref()
                .unwrap_or(&TrajectoryEntry::default()),
            "agent",
        )
        .map(str::to_owned);
        let sent = agent_data.dispatched_by.map(|n| {
            tf(
                "gui.trajectory.agent.from_turn",
                "from Turn {n}",
                &[("n", &n.to_string())],
            )
        });
        let turns = if agent_data.turns.len() == 1 {
            tw("gui.trajectory.agent.turns_one", "1 turn")
        } else {
            tf(
                "gui.trajectory.agent.turns_n",
                "{n} turns",
                &[("n", &agent_data.turns.len().to_string())],
            )
        };
        let parts: Vec<String> = [runner, sent, Some(turns)].into_iter().flatten().collect();
        label_col = label_col.child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .justify_center()
                .child(
                    label(name.as_str(), 15.0, 600.0, TEXT)
                        .font(TextStyle::new(15.0, 600.0).lh(17.25))
                        .truncate(),
                )
                .child(
                    label(parts.join(" \u{00b7} ").as_str(), 11.0, 400.0, FAINT)
                        .font(TextStyle::new(11.0, 400.0).lh(12.65))
                        .truncate(),
                ),
        );
    } else {
        label_col = label_col.child(
            label(name.as_str(), 16.0, 600.0, TEXT)
                .font(TextStyle::new(16.0, 600.0).lh(20.8))
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    }
    if main && let Some(model_name) = agent_model(agent_data) {
        label_col = label_col.child(
            label(model_name.as_str(), 13.5, 400.0, FAINT)
                .max_w(0.42 * gutter)
                .truncate(),
        );
    }
    label_col = label_col.child(busy_cell(busy_text(busy_ms), main));
    let mut track_col = col().w(track).h(ROW);
    if let (Some(first), Some(last)) = (first, last)
        && let Some((life_left, life_width)) =
            state
                .trajectory_waterfall_axis
                .bar_in(view, first.start, last.end)
    {
        track_col = track_col.child(
            el().absolute(life_left as f32 * track, ROW * 0.5 - 1.0)
                .w((life_width as f32 * track).max(0.0))
                .h(2.0)
                .radius(1.0)
                .fill(color(tone))
                .opacity(0.3),
        );
    }
    for run in &shown_runs {
        if let Some((left, width)) = state
            .trajectory_waterfall_axis
            .bar_in(view, run.start, run.end)
        {
            track_col = track_col.child(bar_box(
                left as f32 * track,
                ROW * 0.5 - 6.0,
                (width as f32 * track).max(4.0),
                12.0,
                6.0,
                tone,
                None,
            ));
        }
    }
    for time in failures_of(agent_data)
        .into_iter()
        .filter(|time| *time >= window_from && *time <= window_to)
    {
        if span > 0.0 {
            let left = ((state.trajectory_waterfall_axis.project(time) - view.from) / span) as f32;
            let cx = (left * track).clamp(0.0, track);
            track_col = track_col.child(
                diamond(cx, ROW * 0.5 - 4.0, 8.0, WF_ERR)
                    .key(format!("trajectory-wf-fail-{}-{time}", agent_data.key)),
            );
        }
    }
    if let Some(first) = first
        && first.start < window_from
    {
        let shape = rune::Shape::new().fill(
            vec![
                [7.0, ROW * 0.5 - 4.0],
                [7.0, ROW * 0.5 + 4.0],
                [0.0, ROW * 0.5],
            ],
            color(WF_QUIET),
        );
        track_col = track_col.child(el().absolute(0.0, 0.0).w(7.0).h(ROW).shape(shape));
    }
    if let Some(last) = last
        && last.end > window_to
    {
        let shape = rune::Shape::new().fill(
            vec![
                [track - 7.0, ROW * 0.5 - 4.0],
                [track - 7.0, ROW * 0.5 + 4.0],
                [track, ROW * 0.5],
            ],
            color(WF_QUIET),
        );
        track_col = track_col.child(el().absolute(0.0, 0.0).w(track).h(ROW).shape(shape));
    }
    if let Some(next) = next_run {
        let said = tf(
            "gui.trajectory.next",
            "next at {time} \u{203a}",
            &[(
                "time",
                &model::clock_of(next.start, model::ClockPrecision::Minute),
            )],
        );
        track_col = track_col.child(
            row()
                .absolute(track - 130.0, ROW * 0.5 - 10.0)
                .w(116.0)
                .justify_end()
                .child(
                    label(said.as_str(), 11.0, 400.0, FAINT)
                        .px(8.0)
                        .h(20.0)
                        .radius(10.0)
                        .fill(color(PAPER))
                        .border(1.0, color(LINE)),
                ),
        );
    }
    if let Some(previous) = previous_run {
        let said = tf(
            "gui.trajectory.last",
            "\u{2039} last at {time}",
            &[(
                "time",
                &model::clock_of(previous.end, model::ClockPrecision::Minute),
            )],
        );
        track_col = track_col.child(
            row().absolute(14.0, ROW * 0.5 - 10.0).child(
                label(said.as_str(), 11.0, 400.0, FAINT)
                    .px(8.0)
                    .h(20.0)
                    .radius(10.0)
                    .fill(color(PAPER))
                    .border(1.0, color(LINE)),
            ),
        );
    }
    let _ = index;
    row()
        .key(key.as_str())
        .role("treeitem")
        .label(name.as_str())
        .expanded(open)
        .w_full()
        .h(ROW)
        .hover_fill(color(WF_HOVER))
        .on_press(move |s: &mut State| s.toggle_trajectory_agent(&agent_key))
        .on_double_press(|s: &mut State| s.reset_trajectory_zoom())
        .child(label_col)
        .child(track_col)
}

fn turn_row(
    state: &State,
    index: usize,
    display: &DisplayRow,
    gutter: f32,
    track: f32,
    view: Viewport,
) -> El {
    let DisplayRow::Turn { key, agent, turn } = display else {
        return el();
    };
    let Some(agent_data) = state.trajectory_waterfall.agents.get(*agent) else {
        return el();
    };
    let Some(turn_data) = agent_data.turns.get(*turn) else {
        return el();
    };
    let turn_key = model::turn_key(agent_data, turn_data);
    let open = state.trajectory_open_turns.contains(&turn_key);
    let name = tf(
        "gui.trajectory.turn.ordinal",
        "Turn {n}",
        &[("n", &turn_data.ordinal.to_string())],
    );
    let _ = turn_data;
    let mut label_col = row()
        .w(gutter)
        .h(ROW)
        .pl(26.0)
        .gap(6.0)
        .center_y()
        .child(glyph(
            if open {
                &icons::CHEVRON_DOWN
            } else {
                &icons::ARROW_RIGHT
            },
            14.0,
            FAINT,
        ))
        .child(label(name.as_str(), 15.0, 400.0, TEXT).font(TextStyle::new(15.0, 400.0).lh(19.5)));
    if turn_data.failure {
        label_col = label_col.child(failure_dot());
    }
    if let Some(preview) = &turn_data.preview
        && !preview.trim().is_empty()
    {
        label_col = label_col.child(
            label(preview.as_str(), 13.5, 400.0, FAINT)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    } else {
        label_col = label_col.child(el().grow(1.0));
    }
    if let Some(scope) = &turn_data.reported_from {
        let name = scope_name_of(&state.trajectory_waterfall, scope);
        let said = tf(
            "gui.trajectory.turn.from_report",
            "From {name}",
            &[("name", &name)],
        );
        label_col = label_col.child(
            label(said.as_str(), 10.5, 500.0, WF_FROM_FG)
                .font(TextStyle::new(10.5, 500.0).lh(10.5))
                .px(7.0)
                .py(3.0)
                .radius(6.0)
                .fill(color(WF_FROM_BG))
                .border(1.0, color(WF_FROM_LINE))
                .truncate(),
        );
    }
    label_col = label_col.child(busy_cell(busy_text(turn_data.end - turn_data.start), false));
    let mut track_col = col().w(track).h(ROW);
    for segment in model::turn_segments(turn_data) {
        if let Some((left, width)) =
            state
                .trajectory_waterfall_axis
                .bar_in(view, segment.start, segment.end)
        {
            let (fill, border) = segment_tones(segment.kind);
            track_col = track_col.child(bar_box(
                left as f32 * track,
                ROW * 0.5 - 6.0,
                (width as f32 * track).max(3.0),
                12.0,
                4.0,
                fill,
                Some(border),
            ));
        }
    }
    let hover_key = format!("{index}|{key}");
    let row_el = row()
        .key(turn_key.as_str())
        .role("treeitem")
        .label(name.as_str())
        .expanded(open)
        .w_full()
        .h(ROW)
        .hover_fill(color(WF_HOVER))
        .on_press({
            let turn_key = turn_key.clone();
            move |s: &mut State| s.toggle_trajectory_turn(&turn_key)
        })
        .on_double_press(|s: &mut State| s.reset_trajectory_zoom())
        .on_hover_change(move |s: &mut State, inside: bool, _tx: &mut rune::Tx| {
            if inside {
                s.trajectory_hover_turn = Some(hover_key.clone());
            } else if s.trajectory_hover_turn.as_deref() == Some(hover_key.as_str()) {
                s.trajectory_hover_turn = None;
            }
        })
        .child(guide(GUIDE_X))
        .child(label_col)
        .child(track_col);
    let _ = (index, key);
    row_el
}

fn span_row(
    state: &State,
    _index: usize,
    display: &DisplayRow,
    gutter: f32,
    track: f32,
    view: Viewport,
    slowest: Option<&str>,
) -> El {
    let DisplayRow::Span {
        key,
        agent,
        turn,
        row: at,
    } = display
    else {
        return el();
    };
    let Some(agent_data) = state.trajectory_waterfall.agents.get(*agent) else {
        return el();
    };
    let span_row_data = match turn {
        Some(turn) => agent_data
            .turns
            .get(*turn)
            .and_then(|turn| turn.rows.get(*at)),
        None => agent_data.loose.get(*at),
    };
    let Some(span_row_data) = span_row_data else {
        return el();
    };
    let entry = &span_row_data.entry;
    let id = entry.entry_id.clone();
    let revision = entry.revision;
    let selected = state.trajectory_selected.as_deref() == Some(id.as_str());
    let is_slowest = slowest == Some(id.as_str());
    let (fill, border) = span_tones(entry);
    let name = call_name(entry);
    let subject = call_subject(entry);
    let mut label_col = row()
        .w(gutter)
        .h(ROW)
        .pl(44.0)
        .gap(5.0)
        .center_y()
        .child(el().size(8.0, 8.0).radius(2.0).fill(color(fill)));
    label_col = label_col.child(
        label(name.as_str(), 15.0, 400.0, TEXT)
            .font(TextStyle::new(15.0, 400.0).lh(19.5))
            .grow(1.0)
            .min_w(0.0)
            .truncate(),
    );
    if entry.failure_entry {
        label_col = label_col.child(failure_dot());
    }
    if let Some(subject) = subject {
        label_col = label_col.child(
            label(subject.as_str(), 13.5, 400.0, FAINT)
                .max_w((gutter * 0.42).max(60.0))
                .truncate(),
        );
    }
    if is_slowest {
        let said = tw("gui.trajectory.slowest", "slowest");
        label_col = label_col.child(
            label(said.as_str(), 10.5, 600.0, WF_SLOW_FG)
                .font(TextStyle::new(10.5, 600.0).lh(10.5))
                .px(7.0)
                .py(4.0)
                .radius(6.0)
                .fill(color(WF_SLOW_BG)),
        );
    }
    if let Some(opens) = &entry.opens_subagent_scope {
        let opens_label = tw("gui.trajectory.scope.opens", "Open its trajectory");
        let scope = opens.clone();
        label_col = label_col.child(
            row()
                .key(format!("trajectory-wf-opens-{}", id))
                .role("button")
                .label(opens_label.as_str())
                .help(opens_label.clone())
                .focusable(true)
                .size(18.0, 18.0)
                .center()
                .radius(6.0)
                .hover_fill(color(WF_SOFT))
                .child(label("\u{2197}", 12.0, 450.0, WF_QUIET))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    s.enter_trajectory_scope(&scope, tx);
                })
                .on_double_press(|s: &mut State| s.reset_trajectory_zoom()),
        );
    }
    label_col = label_col.child(busy_cell(
        busy_text(span_row_data.end - span_row_data.start),
        false,
    ));
    let mut track_col = col().w(track).h(ROW);
    if let Some((left, width)) =
        state
            .trajectory_waterfall_axis
            .bar_in(view, span_row_data.start, span_row_data.end)
    {
        track_col = track_col.child(bar_box(
            left as f32 * track,
            ROW * 0.5 - 6.0,
            (width as f32 * track).max(4.0),
            12.0,
            4.0,
            fill,
            Some(border),
        ));
    }
    row()
        .key(key.as_str())
        .role("treeitem")
        .label(name.as_str())
        .checked(selected)
        .w_full()
        .h(ROW)
        .fill(if selected {
            color(SELECTED)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(SELECTED))
        .on_press(move |s: &mut State, tx: &mut rune::Tx| {
            s.pick_trajectory_entry(&id, revision, tx);
        })
        .on_double_press(|s: &mut State| s.reset_trajectory_zoom())
        .child(
            el().absolute(GUIDE_X, 0.0)
                .w(1.0)
                .h(ROW)
                .fill(color(WF_GUIDE)),
        )
        .child(
            el().absolute(TURN_GUIDE_X, 0.0)
                .w(1.0)
                .h(ROW)
                .fill(color(WF_GUIDE)),
        )
        .child(label_col)
        .child(track_col)
}

fn fold_row(state: &State, display: &DisplayRow, gutter: f32, track: f32) -> El {
    let DisplayRow::Fold { key, side, agents } = display else {
        return el();
    };
    let members: Vec<&model::WaterfallAgent> = agents
        .iter()
        .filter_map(|index| state.trajectory_waterfall.agents.get(*index))
        .collect();
    let edges: Vec<&model::Interval> = members.iter().flat_map(|agent| agent.busy.iter()).collect();
    let time = match side {
        FoldSide::Earlier => edges.iter().map(|run| run.end).max().unwrap_or(0),
        FoldSide::Later => edges.iter().map(|run| run.start).min().unwrap_or(0),
    };
    let clock = model::clock_of(time, model::ClockPrecision::Minute);
    let one = members.len() == 1;
    let label_text = match (side, one) {
        (FoldSide::Earlier, true) => tf(
            "gui.trajectory.fold.earlier_one",
            "1 agent finished earlier \u{b7} last at {time}",
            &[("time", &clock)],
        ),
        (FoldSide::Earlier, false) => tf(
            "gui.trajectory.fold.earlier_n",
            "{n} agents finished earlier \u{b7} last at {time}",
            &[("n", &members.len().to_string()), ("time", &clock)],
        ),
        (FoldSide::Later, true) => tf(
            "gui.trajectory.fold.later_one",
            "1 more agent later \u{b7} from {time}",
            &[("time", &clock)],
        ),
        (FoldSide::Later, false) => tf(
            "gui.trajectory.fold.later_n",
            "{n} more agents later \u{b7} from {time}",
            &[("n", &members.len().to_string()), ("time", &clock)],
        ),
    };
    let opened = state.trajectory_fold_open.contains(side.key());
    let mut stack = row().gap(-4.0).center_y();
    for (index, member) in members.iter().take(4).enumerate() {
        stack = stack.child(agent_tile(state, member, index));
    }
    let label_col = row()
        .w(gutter)
        .h(ROW)
        .pl(12.0)
        .gap(6.0)
        .center_y()
        .child(glyph(
            if opened {
                &icons::CHEVRON_DOWN
            } else {
                &icons::ARROW_RIGHT
            },
            14.0,
            FAINT,
        ))
        .child(stack)
        .child(
            label(label_text.as_str(), 15.0, 500.0, MUTED)
                .font(TextStyle::new(15.0, 500.0).lh(19.5))
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    let mut track_col = col().w(track).h(ROW);
    let arrow = if *side == FoldSide::Earlier {
        rune::Shape::new().fill(
            vec![
                [7.0, ROW * 0.5 - 4.0],
                [7.0, ROW * 0.5 + 4.0],
                [0.0, ROW * 0.5],
            ],
            color(WF_QUIET),
        )
    } else {
        rune::Shape::new().fill(
            vec![
                [track - 7.0, ROW * 0.5 - 4.0],
                [track - 7.0, ROW * 0.5 + 4.0],
                [track, ROW * 0.5],
            ],
            color(WF_QUIET),
        )
    };
    track_col = track_col.child(el().absolute(0.0, 0.0).w(track).h(ROW).shape(arrow));
    let side_value = *side;
    row()
        .key(key.as_str())
        .role("treeitem")
        .label(label_text.as_str())
        .expanded(opened)
        .w_full()
        .h(ROW)
        .hover_fill(color(WF_HOVER))
        .on_press(move |s: &mut State| s.toggle_trajectory_fold(side_value))
        .on_double_press(|s: &mut State| s.reset_trajectory_zoom())
        .child(label_col)
        .child(track_col)
}

fn slowest_span(state: &State) -> Option<String> {
    let mut slowest: Option<(i64, String)> = None;
    for agent in &state.trajectory_waterfall.agents {
        let rows = agent
            .turns
            .iter()
            .flat_map(|turn| turn.rows.iter())
            .chain(agent.loose.iter());
        for row in rows {
            let ms = row.end - row.start;
            if slowest.as_ref().is_none_or(|(held, _)| ms > *held) {
                slowest = Some((ms, row.entry.entry_id.clone()));
            }
        }
    }
    slowest.map(|(_, id)| id)
}

fn row_el(
    state: &State,
    index: usize,
    gutter: f32,
    track: f32,
    view: Viewport,
    slowest: Option<&str>,
) -> El {
    let Some(display) = state.trajectory_waterfall_rows.get(index) else {
        return el();
    };
    match display {
        DisplayRow::Agent { .. } => agent_row(state, index, display, gutter, track, view),
        DisplayRow::Turn { .. } => turn_row(state, index, display, gutter, track, view),
        DisplayRow::Span { .. } => span_row(state, index, display, gutter, track, view, slowest),
        DisplayRow::Fold { .. } => fold_row(state, display, gutter, track),
    }
}

fn dispatch_links(
    state: &State,
    gutter: f32,
    track: f32,
    view: Viewport,
    rows: &[DisplayRow],
    total_h: f32,
) -> (Option<El>, Vec<El>) {
    let span = view.to - view.from;
    if !(span > 0.0) {
        return (None, Vec::new());
    }
    let mut row_of_agent: BTreeMap<usize, usize> = BTreeMap::new();
    for (index, row) in rows.iter().enumerate() {
        if let DisplayRow::Agent { agent, .. } = row {
            row_of_agent.insert(*agent, index);
        }
    }
    let (window_from, window_to) = state.trajectory_window();
    let mut links = rune::Shape::new();
    let mut dots = Vec::new();
    let mut has_links = false;
    for (index, at) in &row_of_agent {
        let agent = &state.trajectory_waterfall.agents[*index];
        if agent.scope.is_none() {
            continue;
        }
        let collapsed = state
            .trajectory_agent_folds
            .get(&agent.key)
            .copied()
            .unwrap_or(state.trajectory_waterfall.agents.len() <= 1);
        if !collapsed {
            continue;
        }
        let Some(sent_at) = agent.dispatch_at else {
            continue;
        };
        let Some(holder) = agent.dispatch_holder else {
            continue;
        };
        let Some(start) = agent.busy.first() else {
            continue;
        };
        let Some(from_index) = row_of_agent.get(&holder) else {
            continue;
        };
        if !(sent_at >= window_from && sent_at <= window_to) {
            continue;
        }
        let main = state.trajectory_waterfall.agents[holder].scope.is_none();
        let x1 = ((state.trajectory_waterfall_axis.project(sent_at) - view.from) / span) as f32;
        let x2 = (((state.trajectory_waterfall_axis.project(start.start) - view.from) / span)
            as f32)
            .clamp(0.0, 1.0);
        let y1 = *from_index as f32 * ROW + ROW * 0.5;
        let y2 = *at as f32 * ROW + ROW * 0.5;
        let middle = (y1 + y2) * 0.5;
        let path = rune::Path::new().move_to([x1 * track, y1]).cubic_to(
            [x1 * track, middle],
            [x2 * track, middle],
            [x2 * track, y2],
        );
        links = links.stroke_path(
            &path,
            1.2,
            rune::LineCap::Round,
            color(if main { WF_MAIN } else { WF_AGENT }),
        );
        has_links = true;
        dots.push(
            el().absolute(gutter + x1 * track - 3.5, y1 - 3.5)
                .size(7.0, 7.0)
                .radius(3.5)
                .fill(color(PAPER))
                .border(1.5, color(if main { WF_MAIN } else { WF_AGENT })),
        );
    }
    let shape_el = has_links.then(|| el().absolute(gutter, 0.0).w(track).h(total_h).shape(links));
    (shape_el, dots)
}

fn turn_tip(state: &State, gutter: f32, track: f32, view: Viewport) -> Option<El> {
    let hover = state.trajectory_hover_turn.as_deref()?;
    let (index_text, key) = hover.split_once('|')?;
    let at: usize = index_text.parse().ok()?;
    let row_data = state.trajectory_waterfall_rows.get(at)?;
    if row_data.key() != key {
        return None;
    }
    let DisplayRow::Turn { agent, turn, .. } = row_data else {
        return None;
    };
    let agent_data = state.trajectory_waterfall.agents.get(*agent)?;
    let turn_data = agent_data.turns.get(*turn)?;
    let parts = model::turn_breakdown(turn_data);
    let share = |ms: i64| -> i64 {
        if parts.total > 0 {
            ((ms as f64 / parts.total as f64) * 100.0).round() as i64
        } else {
            0
        }
    };
    let calls = |n: usize| -> String {
        if n == 1 {
            tw("gui.trajectory.tip.calls_one", "1 call")
        } else {
            tf(
                "gui.trajectory.tip.calls_n",
                "{n} calls",
                &[("n", &n.to_string())],
            )
        }
    };
    let precision = if (parts.total as f64) < MODEL_TIP_PRECISION {
        model::ClockPrecision::Second
    } else {
        model::ClockPrecision::Minute
    };
    let head = tf(
        "gui.trajectory.tip.head",
        "{turn} \u{b7} {from} \u{2013} {to} \u{b7} {length}",
        &[
            (
                "turn",
                &tf(
                    "gui.trajectory.turn.ordinal",
                    "Turn {n}",
                    &[("n", &turn_data.ordinal.to_string())],
                ),
            ),
            ("from", &model::clock_of(turn_data.start, precision)),
            ("to", &model::clock_of(turn_data.end, precision)),
            ("length", &model::format_duration(parts.total)),
        ],
    );
    let line = |said: String, key_ink: Tone, key_border: Option<Tone>| -> El {
        let mut row_el = row().w_full().center_y().gap(6.0).child(
            el().size(8.0, 8.0)
                .radius(2.0)
                .fill(color(key_ink))
                .border_sides([1.0; 4], color(key_border.unwrap_or(key_ink))),
        );
        row_el = row_el.child(
            text(said.as_str())
                .font(TextStyle::new(11.5, 450.0).lh(16.0))
                .color(color(PAPER)),
        );
        row_el
    };
    let mut tip = col()
        .key("trajectory-wf-tip")
        .role("tooltip")
        .w(262.0_f32.min(track + gutter))
        .py(10.0)
        .px(12.0)
        .gap(3.0)
        .radius(10.0)
        .fill(color(TEXT));
    let left = state
        .trajectory_waterfall_axis
        .bar_in(view, turn_data.start, turn_data.end)
        .map(|(left, _)| (left as f32).clamp(0.0, 0.72))
        .unwrap_or(0.0);
    let x = (gutter + track * left).min((gutter + track - 262.0).max(0.0));
    tip =
        trajectory_view::entrance(tip, -4.0, 0.97, 0.14).absolute(x, (at as f32 + 1.0) * ROW + 4.0);
    tip = tip.child(
        text(head.as_str())
            .font(TextStyle::new(11.5, 600.0).lh(16.0))
            .color(color(PAPER)),
    );
    tip = tip
        .child(line(
            tf(
                "gui.trajectory.tip.model",
                "LLM {calls} \u{b7} {time} \u{b7} {percent}%",
                &[
                    ("calls", &calls(parts.model_calls)),
                    ("time", &model::format_duration(parts.model_ms)),
                    ("percent", &share(parts.model_ms).to_string()),
                ],
            ),
            WF_MODEL,
            None,
        ))
        .child(line(
            tf(
                "gui.trajectory.tip.tool",
                "Tools {calls} \u{b7} {time} \u{b7} {percent}%",
                &[
                    ("calls", &calls(parts.tool_calls)),
                    ("time", &model::format_duration(parts.tool_ms)),
                    ("percent", &share(parts.tool_ms).to_string()),
                ],
            ),
            WF_TOOL,
            None,
        ));
    if parts.subagent_ms > 0 {
        tip = tip.child(line(
            tf(
                "gui.trajectory.tip.subagent",
                "Sub-agents {time} \u{b7} {percent}%",
                &[
                    ("time", &model::format_duration(parts.subagent_ms)),
                    ("percent", &share(parts.subagent_ms).to_string()),
                ],
            ),
            WF_SUB_LINE,
            None,
        ));
    }
    if parts.failure_ms > 0 {
        tip = tip.child(line(
            tf(
                "gui.trajectory.tip.failure",
                "Failed {time} \u{b7} {percent}%",
                &[
                    ("time", &model::format_duration(parts.failure_ms)),
                    ("percent", &share(parts.failure_ms).to_string()),
                ],
            ),
            WF_ERR,
            None,
        ));
    }
    tip = tip.child(line(
        tf(
            "gui.trajectory.tip.waiting",
            "Waiting {time} \u{b7} {percent}%",
            &[
                ("time", &model::format_duration(parts.waiting_ms)),
                ("percent", &share(parts.waiting_ms).to_string()),
            ],
        ),
        WF_QUIET,
        None,
    ));
    Some(tip)
}

const MODEL_TIP_PRECISION: f64 = 120_000.0;

fn waterfall_key(state: &mut State, event: &rune::KeyEvent, tx: &mut rune::Tx) -> bool {
    match event.key {
        rune::Key::Up | rune::Key::Down | rune::Key::Home | rune::Key::End => {
            let view = state.trajectory_viewport();
            let from = state.trajectory_waterfall_axis.unproject(view.from);
            let to = state.trajectory_waterfall_axis.unproject(view.to);
            let outside = model::outside_agents(&state.trajectory_waterfall, from, to);
            let order = model::order_entries_for_keyboard(
                &state.trajectory_waterfall,
                &outside,
                state.trajectory_picked,
            );
            if order.is_empty() {
                return false;
            }
            let at = state
                .trajectory_selected
                .as_deref()
                .and_then(|id| order.iter().position(|item| item == id));
            let next = match event.key {
                rune::Key::Home => 0,
                rune::Key::End => order.len() - 1,
                rune::Key::Down => at.map(|at| (at + 1).min(order.len() - 1)).unwrap_or(0),
                _ => at.map(|at| at.saturating_sub(1)).unwrap_or(0),
            };
            if let Some(id) = order.get(next) {
                let id = id.clone();
                if let Some(revision) = state
                    .trajectory_entries
                    .as_deref()
                    .and_then(|entries| entries.iter().find(|entry| entry.entry_id == id))
                    .map(|entry| entry.revision)
                {
                    state.select_trajectory_across(&id, revision, tx);
                    return true;
                }
            }
            false
        }
        rune::Key::Enter => {
            let Some(id) = state.trajectory_selected.clone() else {
                return false;
            };
            let scope = state
                .trajectory_entries
                .as_deref()
                .and_then(|entries| entries.iter().find(|entry| entry.entry_id == id))
                .and_then(|entry| entry.opens_subagent_scope.clone());
            if let Some(scope) = scope {
                state.enter_trajectory_scope(&scope, tx);
                return true;
            }
            if let Some((agent, Some(turn))) = model::locate_entry(&state.trajectory_waterfall, &id)
            {
                let agent_data = &state.trajectory_waterfall.agents[agent];
                let key = model::turn_key(agent_data, &agent_data.turns[turn]);
                state.toggle_trajectory_turn(&key);
                return true;
            }
            false
        }
        _ => false,
    }
}

fn trajectory_wheel(state: &mut State, event: rune::WheelEvent, gutter: f32, track: f32) -> bool {
    let zooming = event.mods.cmd || event.mods.ctrl;
    let panning = event.mods.shift && !zooming;
    if !zooming && !panning {
        return false;
    }
    let anchor = ((event.x - gutter) / track.max(1.0)).clamp(0.0, 1.0) as f64;
    if panning {
        let current = state.trajectory_viewport();
        let span = current.to - current.from;
        let shift = span * event.dy as f64 / track.max(1.0) as f64;
        state.pan_trajectory_wheel(shift);
    } else {
        let factor = (-(event.dy as f64) * 0.0015).exp().clamp(0.5, 2.0);
        state.zoom_trajectory_wheel(factor, anchor);
    }
    true
}

pub(super) fn waterfall(state: &State, area_width: f32, _area_height: f32) -> El {
    let gutter = (area_width * 0.34).clamp(180.0, 420.0);
    let gutter = gutter.min((area_width - 64.0).max(64.0));
    let track = (area_width - gutter).max(64.0);
    let view = state.trajectory_viewport();
    let rows = &state.trajectory_waterfall_rows;
    let total_h = rows.len() as f32 * ROW;
    let axis = &state.trajectory_waterfall_axis;
    let replaying = state.trajectory_replay.is_some();
    let root = col()
        .key("trajectory-wf")
        .w(area_width)
        .h_full()
        .min_h(0.0)
        .on_wheel(
            move |s: &mut State, event: rune::WheelEvent, _tx: &mut rune::Tx| {
                trajectory_wheel(s, event, gutter, track)
            },
        );
    let mut root = root.child(stats_header(state));
    if let Some(strip) = activity_strip(state, gutter, track) {
        root = root.child(strip);
    }
    root = root.child(head_row(state, gutter, track, view));
    let marks = model::clock_ticks(axis, view, track as f64);
    let mut overlay = col()
        .key("trajectory-wf-links")
        .absolute(gutter, 0.0)
        .w(track)
        .h(total_h);
    for tick in &marks {
        let x = line_left(tick.left) * track;
        overlay = overlay.child(
            el().absolute(x, 0.0)
                .w(1.0)
                .h(total_h)
                .fill(color(if tick.major { WF_GRID_MAJOR } else { WF_GRID })),
        );
    }
    if let Some(playhead) = playhead_on_view(state, view) {
        overlay = overlay.child(
            el().absolute(line_left(playhead) * track - 1.0, 0.0)
                .w(2.0)
                .h(total_h)
                .fill(color(TEXT)),
        );
    }
    let (dispatch_shape, dots) = dispatch_links(state, gutter, track, view, rows, total_h);
    let mut canvas = col().key("trajectory-wf-rows").w_full().gap(0.0);
    canvas = canvas.child(overlay);
    if let Some(shape) = dispatch_shape {
        canvas = canvas.child(shape);
    }
    for dot in dots {
        canvas = canvas.child(dot);
    }
    let count = rows.len();
    let slowest = slowest_span(state);
    let width_bits = area_width.to_bits();
    let keys_version = (
        state.trajectory_waterfall_version,
        state.trajectory_pane_version,
        state.trajectory_detail_version,
        width_bits,
        light_mode(),
        state.trajectory_replay.is_some(),
        state.trajectory_replay.as_ref().map(|replay| replay.at),
        state.trajectory_selected.clone(),
        state.trajectory_hover_turn.clone(),
        state.trajectory_fold_open.clone(),
        state.trajectory_agent_folds.clone(),
        state.trajectory_open_turns.clone(),
    );
    canvas = canvas.child(
        col()
            .key("trajectory-wf-list")
            .w_full()
            .gap(0.0)
            .growth(GrowthSpec::default())
            .virtual_rows(
                count,
                ROW,
                |s: &State, i| {
                    s.trajectory_waterfall_rows
                        .get(i)
                        .map(|row| Cow::Owned(row.key().to_owned()))
                        .unwrap_or_else(|| Cow::Owned(format!("trajectory-wf-row-{i}")))
                },
                {
                    let slowest = slowest.clone();
                    move |s: &State, i| row_el(s, i, gutter, track, view, slowest.as_deref())
                },
            )
            .virtual_rows_version(keys_version),
    );
    if let Some(tip) = turn_tip(state, gutter, track, view) {
        canvas = canvas.child(tip);
    }
    let scroller = col()
        .key("trajectory-waterfall")
        .w(area_width)
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .focusable(true)
        .focus_ring(2.0, -2.0, color(FOCUS_WARM))
        .role("tree")
        .label(tw("gui.trajectory.agents", "Agents").as_str())
        .on_wheel(
            move |s: &mut State, event: rune::WheelEvent, _tx: &mut rune::Tx| {
                trajectory_wheel(s, event, gutter, track)
            },
        )
        .on_key(waterfall_key)
        .on_double_press(|s: &mut State| s.reset_trajectory_zoom())
        .child(canvas);
    let _ = replaying;
    root.child(scroller)
}
