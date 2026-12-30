//! Windowed agent lanes and the shared time ruler for the trajectory page.

use super::*;
use trajectory::{ActivityKind, DisplayRow, TimeAxis};

const ROW: f32 = 38.0;

#[derive(Clone, Copy)]
struct Layout {
    name: f32,
    track: f32,
}

fn duration(ms: i64) -> String {
    match ms {
        0 => "0s".into(),
        1..1000 => format!("{ms}ms"),
        1000..60000 if ms % 1000 != 0 => format!("{:.2}s", ms as f64 / 1000.0),
        _ => clock::duration_text(ms.max(0) as u64),
    }
}

fn tone(kind: ActivityKind) -> Tone {
    match kind {
        ActivityKind::Failure => ERROR,
        ActivityKind::Subagent => CTX_FILES,
        ActivityKind::Model => Tone::pair(0x7955b6, 0xbe9df7),
        ActivityKind::Tool => Tone::pair(0x13796c, 0x59c6b6),
        ActivityKind::Waiting => FAINT,
        ActivityKind::Input => GOLD,
    }
}

fn ruler(axis: &TimeAxis, layout: Layout) -> El {
    let mut track = row().key("trajectory-ruler").w(layout.track).h(26.0);
    for tick in trajectory::axis_ticks(axis, layout.track as f64) {
        let x = tick.left as f32 * layout.track;
        if x + 44.0 > layout.track {
            continue;
        }
        track = track
            .child(el().absolute(x, 19.0).size(1.0, 6.0).fill(color(MUTED)))
            .child(
                mono_label(duration(tick.time - axis.start), 10.0, 500.0, MUTED).absolute(x, 0.0),
            );
    }
    let mut last_gap = -20.0;
    for gap in &axis.gaps {
        let x = ((gap.from + gap.to) * 0.5 / axis.length) as f32 * layout.track;
        if x - last_gap < 14.0 {
            continue;
        }
        last_gap = x;
        let help = crate::i18n::fill(
            "Idle for {time}",
            &[("time", &duration(gap.end - gap.start))],
        );
        track = track.child(
            label("//", 10.0, 650.0, GOLD)
                .absolute(x - 3.0, 12.0)
                .help(help),
        );
    }
    row()
        .w_full()
        .center_y()
        .child(label("Agent / Turn", 11.0, 600.0, MUTED).w(layout.name))
        .child(track)
}

fn track(
    axis: &TimeAxis,
    width: f32,
    bars: impl IntoIterator<Item = (i64, i64, Tone)>,
    height: f32,
) -> El {
    let mut shape = rune::Shape::new().stroke(vec![[0.0, 9.0], [width, 9.0]], 1.0, color(RULE));
    for (start, end, ink) in bars {
        if let Some((left, fraction)) = axis.bar(start, end) {
            let x = (width * left as f32).min(width - 2.0);
            let right = (x + (width * fraction as f32).max(2.0)).min(width);
            shape = shape.stroke(vec![[x, 9.0], [right, 9.0]], height, color(ink));
        }
    }
    el().size(width, 18.0).shape(shape)
}

fn fold(
    key: &str,
    name: &str,
    open: bool,
    indent: f32,
    layout: Layout,
    time: i64,
    ink: Tone,
) -> El {
    row()
        .key(key)
        .role("button")
        .label(name)
        .expanded(open)
        .focusable(true)
        .w_full()
        .h(ROW)
        .center_y()
        .radius(5.0)
        .hover_fill(color(WASH))
        .child(
            row()
                .w(layout.name)
                .center_y()
                .gap(5.0)
                .child(el().w(indent))
                .child(glyph(
                    if open {
                        &icons::CHEVRON_DOWN
                    } else {
                        &icons::ARROW_RIGHT
                    },
                    12.0,
                    ink,
                ))
                .child(
                    label(name, 12.0, 600.0, ink)
                        .grow(1.0)
                        .min_w(0.0)
                        .truncate(),
                )
                .child(mono_label(duration(time), 10.0, 500.0, MUTED))
                .child(el().w(5.0)),
        )
}

fn waterfall_row(state: &State, index: usize, layout: Layout) -> El {
    let tree = &state.trajectory_waterfall;
    let axis = &state.trajectory_waterfall_axis;
    let Some(display) = state.trajectory_waterfall_rows.get(index) else {
        return el();
    };
    match display {
        DisplayRow::Agent { key, agent } => {
            let agent = &tree.agents[*agent];
            let id = agent.key.clone();
            let open = state
                .trajectory_agent_folds
                .get(&id)
                .copied()
                .unwrap_or(tree.agents.len() == 1);
            let name = match &agent.scope {
                None => crate::i18n::localize("Main agent".into()),
                Some(scope) if agent.door.is_none() => scope.clone(),
                Some(_) => crate::i18n::localize(trajectory::scope_title(agent.door.as_deref())),
            };
            let ink = if agent.scope.is_none() {
                GOLD
            } else {
                CTX_FILES
            };
            let runs = &agent.busy;
            let busy = runs.iter().map(|run| run.end - run.start).sum();
            let mut help = name.clone();
            if let Some(ordinal) = agent.dispatched_by {
                let sent = crate::i18n::fill("Sent from turn {n}", &[("n", &ordinal.to_string())]);
                help.push_str(&format!(" / {sent}"));
            }
            if let Some(model) = trajectory::agent_model(agent) {
                help.push_str(&format!(" / {model}"));
            }
            fold(key, &name, open, 0.0, layout, busy, ink)
                .fill(color(PANEL))
                .help(help)
                .child(track(
                    axis,
                    layout.track,
                    runs.iter().map(|run| (run.start, run.end, ink)),
                    11.0,
                ))
                .on_press(move |s: &mut State| s.toggle_trajectory_agent(&id))
        }
        DisplayRow::Turn { key, agent, turn } => {
            let agent = &tree.agents[*agent];
            let turn = &agent.turns[*turn];
            let id = trajectory::turn_key(agent, turn);
            let open = state.trajectory_open_turns.contains(&id);
            let mut name = crate::i18n::fill("Turn {n}", &[("n", &turn.ordinal.to_string())]);
            if let Some(source) = turn
                .reported_from
                .as_deref()
                .and_then(|scope| trajectory::scope_agent_name(tree, scope))
            {
                name.push_str(&format!(" <- {source}"));
            } else if let Some(preview) = &turn.preview {
                name.push_str(&format!("  {preview}"));
            }
            let bars = trajectory::turn_segments(turn);
            let chart = if bars.is_empty() {
                track(axis, layout.track, [(turn.start, turn.end, FAINT)], 8.0)
            } else {
                track(
                    axis,
                    layout.track,
                    bars.iter().map(|bar| (bar.start, bar.end, tone(bar.kind))),
                    8.0,
                )
            };
            fold(
                key,
                &name,
                open,
                12.0,
                layout,
                turn.end - turn.start,
                if turn.failure { ERROR } else { TEXT },
            )
            .child(chart)
            .on_press(move |s: &mut State| s.toggle_trajectory_turn(&id))
        }
        DisplayRow::Span {
            key,
            agent,
            turn,
            row: index,
        } => {
            let agent = &tree.agents[*agent];
            let span = match turn {
                Some(turn) => &agent.turns[*turn].rows[*index],
                None => &agent.loose[*index],
            };
            let entry = &span.entry;
            let id = entry.entry_id.clone();
            let revision = entry.revision;
            let selected = state.trajectory_selected.as_deref() == Some(&id);
            let ink = tone(trajectory::segment_of(entry));
            let mut name = crate::i18n::localize(trajectory::call_name(entry));
            if let Some(scope) = &entry.opens_subagent_scope {
                let target =
                    trajectory::scope_agent_name(tree, scope).unwrap_or_else(|| scope.clone());
                name.push_str(&format!(" -> {target}"));
            } else if let Some(subject) = trajectory::call_subject(entry) {
                name.push_str(&format!("  {subject}"));
            }
            let help = format!(
                "{} / {} - {}",
                name,
                duration((span.start - axis.start).max(0)),
                duration((span.end - axis.start).max(0))
            );
            row()
                .key(key.as_str())
                .role("button")
                .label(name.as_str())
                .help(help)
                .focusable(true)
                .checked(selected)
                .w_full()
                .h(ROW)
                .center_y()
                .radius(5.0)
                .hover_fill(color(WASH))
                .fill(if selected {
                    color(SELECTED)
                } else {
                    Color::TRANSPARENT
                })
                .child(
                    row()
                        .w(layout.name)
                        .center_y()
                        .gap(5.0)
                        .child(el().w(if turn.is_some() { 28.0 } else { 12.0 }))
                        .child(el().size(6.0, 6.0).radius(2.0).fill(color(ink)))
                        .child(
                            label(name, 11.5, 500.0, if selected { TEXT } else { MUTED })
                                .grow(1.0)
                                .min_w(0.0)
                                .truncate(),
                        )
                        .child(mono_label(
                            duration(span.end - span.start),
                            10.0,
                            500.0,
                            MUTED,
                        ))
                        .child(el().w(5.0)),
                )
                .child(track(
                    axis,
                    layout.track,
                    [(span.start, span.end, ink)],
                    6.0,
                ))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    s.select_trajectory(&id, revision, tx)
                })
        }
    }
}

pub(super) fn waterfall(state: &State, width: f32) -> El {
    let name = (width * 0.44).clamp(150.0, 290.0);
    let layout = Layout {
        name,
        track: (width - name - 12.0).max(64.0),
    };
    let figures = &state.trajectory_figures;
    let stats = crate::i18n::fill(
        "{agents} agents / {turns} turns / {models} model calls / {tools} tool calls",
        &[
            (
                "agents",
                &state.trajectory_waterfall.agents.len().to_string(),
            ),
            ("turns", &figures.turns.to_string()),
            ("models", &figures.llm_calls.to_string()),
            ("tools", &figures.tool_calls.to_string()),
        ],
    );
    let mut header = row()
        .w_full()
        .center_y()
        .gap(6.0)
        .child(
            label(stats, 11.0, 500.0, MUTED)
                .truncate()
                .grow(1.0)
                .min_w(0.0),
        )
        .child(label(
            duration(figures.end - figures.start),
            11.0,
            600.0,
            TEXT,
        ));
    if let Some(id) = figures.first_error.clone() {
        let title = crate::i18n::fill("Errors {count}", &[("count", &figures.errors.to_string())]);
        header = header.child(
            row()
                .key("trajectory-first-error")
                .role("button")
                .label(title.as_str())
                .focusable(true)
                .child(label(title, 11.0, 600.0, ERROR))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    if let Some(entry) = trajectory_entry_by_id(s, &id) {
                        s.select_trajectory(&id, entry.revision, tx);
                    }
                }),
        );
    }
    let rows = col()
        .key("trajectory-waterfall-rows")
        .w_full()
        .growth(GrowthSpec::default())
        .virtual_rows(
            state.trajectory_waterfall_rows.len(),
            ROW,
            |s: &State, i| {
                s.trajectory_waterfall_rows
                    .get(i)
                    .map(|row| Cow::Borrowed(row.key()))
                    .unwrap_or_default()
            },
            move |s: &State, i| waterfall_row(s, i, layout),
        )
        .virtual_rows_version((
            state.trajectory_waterfall_version,
            width.to_bits(),
            light_mode(),
        ));
    col()
        .key("trajectory-waterfall-pane")
        .w(width)
        .h_full()
        .min_h(0.0)
        .gap(5.0)
        .child(header)
        .child(ruler(&state.trajectory_waterfall_axis, layout))
        .child(
            col()
                .key("trajectory-waterfall")
                .grow(1.0)
                .min_h(0.0)
                .w_full()
                .scroll(ScrollSpec::default())
                .child(rows),
        )
}
