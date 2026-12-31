//! The conversation's task palette, graph and inline node inspector.

use super::*;
use crate::i18n::{shared, shared_fill};
use crate::protocol::{TaskBoardReply, TaskGroupRow, TaskLinkRef};

fn word(key: &str) -> String {
    shared(key).unwrap_or_default()
}

fn linked<'a>(
    step: &'a TaskStepRow,
    board: &'a TaskBoardReply,
) -> Vec<(&'a str, &'a str, &'a str)> {
    let mut items = Vec::new();
    for TaskLinkRef { kind, id, summary } in &step.tasks {
        items.push((kind.as_str(), id.as_str(), summary.as_str()));
        if kind == "dag" {
            for (child, parent) in &board.lineage {
                if parent == id {
                    items.push(("dag", child, summary));
                }
            }
        }
    }
    items
}

pub(super) fn links(state: &State, step: &TaskStepRow) -> El {
    let mut chips = row().w_full().gap(4.).flex_wrap();
    let Some(board) = state.current_board() else {
        return chips;
    };
    for (kind, id, summary) in linked(step, board) {
        let task = state
            .task_rows
            .iter()
            .find(|t| t.kind == kind && t.id == id);
        let title = task
            .and_then(|t| t.task_summary.as_deref())
            .filter(|s| !s.is_empty())
            .unwrap_or(if summary.is_empty() { id } else { summary });
        let name = format!("{kind} \u{b7} {title}");
        let kind = kind.to_owned();
        let id = id.to_owned();
        let mut chip = label(&name, 11., 500., if task.is_some() { TEXT } else { FAINT })
            .px(6.)
            .py(4.)
            .radius(6.)
            .fill(color(PANEL))
            .truncate()
            .help(name.clone());
        if task.is_some() {
            chip = chip
                .key(format!("task-link-{}-{kind}-{id}", step.id))
                .role("button")
                .focusable(true)
                .label(name)
                .hover_fill(color(HOVER))
                .on_press(move |s: &mut State| s.open_task(&kind, &id));
        }
        chips = chips.child(chip);
    }
    chips
}

fn group_card(state: &State, board: &TaskBoardReply, group: &TaskGroupRow) -> El {
    let mut tasks = BTreeMap::new();
    for (kind, id, _) in group.steps.iter().flat_map(|s| linked(s, board)) {
        tasks.insert(
            (kind, id),
            state
                .task_rows
                .iter()
                .find(|t| t.kind == kind && t.id == id),
        );
    }
    let running = tasks
        .values()
        .flatten()
        .filter(|t| t.status == "running")
        .collect::<Vec<_>>();
    let category = match group.status.as_str() {
        "completed" | "needs_you" => &group.status,
        _ if running.is_empty() => "idle",
        _ => "running",
    };
    let card = TaskBoardCard {
        session_key: state.selected.as_ref().unwrap().id.clone(),
        session_title: String::new(),
        group_id: group.id.clone(),
        title: group.title.clone(),
        summary: group.summary.clone(),
        status: group.status.clone(),
        category: category.into(),
        created_at: group.created_at,
        updated_at: group.updated_at,
        running_since_ms: None,
        events: group.steps.len() as u64,
        sub_agents: tasks
            .values()
            .map(|t| {
                t.filter(|t| t.kind == "dag")
                    .map_or(1, |t| task_row_counts(t).total.max(1))
            })
            .sum(),
    };
    let id = group.id.clone();
    let open = state.task_desk.groups.contains(&id);
    let tone = match category {
        "needs_you" => AMBER,
        "running" => SKY,
        "idle" => MOSS,
        _ => MUTED,
    };
    let mark = if category == "running" {
        spinner(9., tone)
    } else {
        el().size(6., 6.).radius(3.).fill(color(tone))
    };
    let pill = row()
        .gap(5.)
        .center_y()
        .h(18.)
        .px(8.)
        .radius(9.)
        .fill(if category == "completed" {
            color(RAISED)
        } else {
            color(PAPER).mix(
                color(tone),
                if category == "needs_you" { 0.14 } else { 0.12 },
            )
        })
        .child(mark)
        .child(label(&task_category_word(category), 11., 500., tone));
    let mut face = col()
        .key(format!("desk-task-{}-{id}", card.session_key))
        .role("button")
        .focusable(true)
        .label(group.title.clone())
        .expanded(open)
        .w_full()
        .gap(4.)
        .px(12.)
        .pt(11.)
        .pb(2.)
        .hover_fill(color(HOVER))
        .on_press(move |s: &mut State| {
            if !s.task_desk.groups.remove(&id) {
                s.task_desk.groups.insert(id.clone());
            }
        })
        .child(
            row().w_full().gap(8.).items_start().child(pill).child(
                label(&group.title, 13.5, 600., TEXT)
                    .grow(1.)
                    .min_w(0.)
                    .wrap_anywhere(),
            ),
        );
    if !group.summary.is_empty() {
        face = face.child(
            label(&group.summary, 12., 450., MUTED)
                .wrap_anywhere()
                .max_lines(3),
        );
    }
    let mut foot = row().w_full().gap(6.).px(8.).pb(6.).center_y().flex_wrap();
    let meta = if let Some(dag) = running.iter().find(|t| t.kind == "dag") {
        let counts = task_row_counts(dag);
        shared_fill(
            "gui.tasks.board.dag",
            &[
                ("done", &counts.completed.to_string()),
                ("total", &counts.total.to_string()),
            ],
        )
    } else if running.is_empty() {
        tasks_since(group.updated_at, clock::now_ms() as i64)
    } else {
        String::new()
    };
    if !meta.is_empty() {
        foot = foot.child(label(&meta, 10.5, 450., MUTED));
    }
    foot = foot.child(
        label(&task_counters(&card), 10.5, 450., MUTED)
            .grow(1.)
            .truncate(),
    );
    if !open {
        foot = foot.child(task_move_on_button(state, &card));
    }
    let mut panel = col()
        .w_full()
        .radius(10.)
        .fill(color(INK))
        .child(face)
        .child(foot);
    if category == "needs_you" {
        panel = panel
            .fill(color(PAPER).mix(color(AMBER), 0.04))
            .border_sides([1.; 4], color(AMBER).alpha(0.4));
    }
    if open || group.status == "needs_you" {
        panel = panel.child(task_card_thread(state, &card, true, !open));
    }
    panel
}

pub(super) fn panel(state: &State) -> El {
    let list = board_list(state);
    if state.board_is_updating() {
        col().w_full().child(board_updating_label()).child(list)
    } else {
        list
    }
}
fn fold(key: &str, name: &str, open: bool, on_press: impl Fn(&mut State) + 'static) -> El {
    row()
        .key(key)
        .role("button")
        .focusable(true)
        .label(name)
        .expanded(open)
        .w_full()
        .gap(6.)
        .px(4.)
        .py(6.)
        .center_y()
        .child(
            glyph(&icons::CHEVRON_DOWN, 13., MUTED).icon_rotation(if open {
                0.
            } else {
                -std::f32::consts::FRAC_PI_2
            }),
        )
        .child(label(name, 12., 450., MUTED))
        .on_press(on_press)
}

fn board_list(state: &State) -> El {
    let Some(board) = state.current_board().filter(|b| !b.board.groups.is_empty()) else {
        return task_rows_list(state, &state.task_rows.iter().collect::<Vec<_>>());
    };
    let mut panel = col().key("desk-task-board").w_full().gap(6.).px(6.);
    let mut groups = board.board.groups.iter().collect::<Vec<_>>();
    groups.sort_by_key(|g| (g.status == "completed", std::cmp::Reverse(g.updated_at)));
    let placed = groups
        .iter()
        .flat_map(|g| &g.steps)
        .flat_map(|s| &s.tasks)
        .map(|t| (t.kind.as_str(), t.id.as_str()))
        .collect::<std::collections::BTreeSet<_>>();
    let loose = state
        .task_rows
        .iter()
        .filter(|t| {
            !(placed.contains(&(t.kind.as_str(), t.id.as_str()))
                || t.kind == "dag" && board.lineage.contains_key(&t.id))
        })
        .collect::<Vec<_>>();
    if !loose.is_empty() {
        let name = format!(
            "{} \u{b7} {}",
            word("gui.tasks.board.unassigned"),
            loose.len()
        );
        panel = panel.child(fold(
            "desk-tasks-loose",
            &name,
            state.task_desk.loose,
            |s| s.task_desk.loose = !s.task_desk.loose,
        ));
        if state.task_desk.loose {
            panel = panel.child(task_rows_list(state, &loose));
        }
    }
    let done = groups.iter().filter(|g| g.status == "completed").count();
    for group in &groups[..groups.len() - done] {
        panel = panel.child(group_card(state, board, group));
    }
    if done > 0 {
        let name = shared_fill("gui.tasks.board.completed", &[("n", &done.to_string())]);
        panel = panel.child(fold("desk-tasks-done", &name, state.task_desk.done, |s| {
            s.task_desk.done = !s.task_desk.done
        }));
        if state.task_desk.done {
            for group in &groups[groups.len() - done..] {
                panel = panel.child(group_card(state, board, group));
            }
        }
    }
    panel
}

fn picked<'a>(state: &State, task: &'a TaskRow, id: u64) -> Option<&'a TaskNode> {
    let key = state.desk_task_nodes.get(&id)?;
    task.nodes.iter().find(|n| &n.node_id == key)
}

fn subtitle(n: &TaskNode) -> String {
    let mut status = task_state_word(&n.status);
    if let Some(routes) = &n.selected_routes {
        let names = if routes.is_empty() {
            word("gui.tasks.node_sel_none")
        } else {
            routes.join(", ")
        };
        status.push_str(&format!(" \u{2192} {names}"));
    }
    let mut parts = vec![n.agent.clone(), status, step_duration(n)];
    if n.tokens_in.is_some() || n.tokens_out.is_some() {
        let tokens = n
            .tokens_in
            .unwrap_or(0)
            .saturating_add(n.tokens_out.unwrap_or(0))
            .max(0) as u64;
        parts.push(shared_fill(
            "gui.tasks.tokens_n",
            &[("n", &memory_number(tokens))],
        ));
    }
    if n.status == "completed" && n.has_output == Some(false) {
        parts.push(word("gui.tasks.no_output"));
    }
    parts.retain(|p| !p.is_empty());
    parts.join(" \u{b7} ")
}

fn title(node: &TaskNode) -> &str {
    node.node_summary
        .as_deref()
        .filter(|s| !s.is_empty())
        .unwrap_or(&node.node_id)
}

pub(super) fn grip(state: &State, task: &TaskRow, id: u64) -> El {
    let name = task
        .task_summary
        .as_deref()
        .filter(|s| !s.is_empty())
        .unwrap_or(&task.id);
    let mut head = row()
        .key(format!("desk-pane-{id}-drag"))
        .grow(1.)
        .min_w(0.)
        .center_y()
        .gap(6.);
    let (heading, tip, meta) = if let Some(node) = picked(state, task, id) {
        let back = word("gui.tasks.back");
        head = head.child(ghost_icon(
            &format!("task-back-{id}"),
            &icons::ARROW_TURN_BACKWARD,
            &back,
            name,
            true,
            move |s: &mut State| s.desk_pick_task_node(id, None),
        ));
        (
            format!("{name} / {}", title(node)),
            node.node_id.as_str(),
            subtitle(node),
        )
    } else {
        let facts = [
            task_status_word(&task.status),
            task_duration(task),
            task_step_line(task),
        ]
        .into_iter()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" \u{b7} ");
        (name.to_owned(), name, facts)
    };
    head.child(
        col()
            .grow(1.)
            .min_w(0.)
            .gap(2.)
            .child(
                label(&heading, 13., 600., TEXT)
                    .help(tip.to_owned())
                    .truncate(),
            )
            .child(
                label(&meta, 11., 450., MUTED)
                    .key(format!("task-meta-{id}"))
                    .help(meta.clone())
                    .truncate(),
            ),
    )
}

fn order(state: &State, id: u64, node: &TaskNode) -> bool {
    state
        .task_desk
        .panes
        .get(&id)
        .and_then(|p| p.order)
        .unwrap_or(node.status == "pending")
}

pub(super) fn controls(state: &State, task: &TaskRow, id: u64, segment_padding: f32) -> Vec<El> {
    let mut controls = Vec::new();
    let selected = picked(state, task, id);
    if let Some(node) = selected {
        let tabs = [
            ("context", "gui.tasks.tab_context", false),
            ("order", "gui.tasks.tab_order", true),
        ]
        .into_iter()
        .map(|(key, label, value)| {
            segmented_tab(
                &format!("task-{key}-{id}"),
                &word(label),
                order(state, id, node) == value,
                None,
                move |s| {
                    if let Some(p) = s.task_desk.panes.get_mut(&id) {
                        p.order = Some(value);
                        s.desk_set_active(id);
                    }
                },
            )
            .px(segment_padding)
        })
        .collect();
        controls.push(segmented_control(&format!("task-tabs-{id}"), tabs).role("tablist"));
    }
    if task.status == "running" && selected.is_none_or(|n| n.status == "running") {
        let held = task.clone();
        let name = word(if task.kind == "dag" {
            "gui.tasks.stop_title"
        } else {
            "gui.stop"
        });
        controls.push(ghost_icon(
            &format!("task-stop-{id}"),
            &icons::STOP,
            &name,
            &name,
            !state
                .task_desk
                .stopping
                .contains(&format!("{}:{}", task.kind, task.id)),
            move |s: &mut State| s.stop_task(&held),
        ));
    }
    controls
}

pub(super) fn body(
    state: &State,
    pane: &DeskPane,
    solo: bool,
    cx: &mut Cx<State>,
    slot: [f32; 4],
) -> El {
    let id = pane.id;
    let Some(task) = state.pane_task(pane) else {
        return caption_button(
            &format!("tasks-return-{id}"),
            &word("gui.tasks.back"),
            true,
            move |s| {
                s.desk_close_pane(id);
                s.open_tasks_tab();
            },
        );
    };
    let mut frame = col()
        .key(format!("task-body-{id}"))
        .w_full()
        .grow(1.)
        .min_h(0.)
        .gap(6.);
    let node = picked(state, task, id);
    if node.is_none() || solo {
        if let Some(why) = banner(task, state, id) {
            frame = frame.child(why);
        }
        let pad = if solo { 16.0 } else { 11.0 };
        let chip_width = (slot[2] - 2.0 * pad).max(1.0);
        if let Some(files) = chips(state, id, task, chip_width, slot[3]) {
            frame = frame.child(files);
        }
    }
    let mut work = row()
        .key(format!("task-fork-{id}"))
        .w_full()
        .grow(1.)
        .min_h(0.)
        .gap(14.);
    if node.is_none() || solo {
        let key = format!("task-canvas-{id}");
        let size = cx
            .layout_size(key.as_str())
            .unwrap_or([(slot[2] - 24.).max(1.), (slot[3] - 68.).max(1.)]);
        let layout = task_layout::layout(&task.nodes);
        let graph = rune_kit::Canvas::new(
            move |s: &mut State| &mut s.task_desk.panes.entry(id).or_default().zoom,
            layout.size,
            task_fork_graph(task, id, node.map(|n| n.node_id.as_str()), layout, solo),
        )
        .key(key)
        .label(word("gui.tasks.canvas"))
        .padding(14.)
        .min_scale(0.3)
        .max_scale(2.)
        .build(&state.task_desk.panes[&id].zoom, size);
        let pitch = if solo { 20 } else { 22 };
        let dot = color(FAINT).alpha(0.42);
        let mut grid = rune::Shape::new();
        for y in (0..size[1] as usize).step_by(pitch) {
            for x in (0..size[0] as usize).step_by(pitch) {
                grid = grid.rounded_rect([x as f32, y as f32, 2.2, 2.2], 1.1, dot);
            }
        }
        let graph = graph
            .fill(color(INK))
            .shape(grid)
            .radius(if solo { 16. } else { 0. })
            .border_sides(
                if solo { [1.; 4] } else { [0., 1., 0., 0.] },
                color(if solo { LINE } else { LINE_SOFT }),
            );
        let graph = if node.is_some() {
            graph.on_press(move |s: &mut State| s.desk_pick_task_node(id, None))
        } else {
            graph
        };
        let mut controls = row()
            .key(format!("task-zoom-{id}"))
            .center_y()
            .gap(1.)
            .padding(if solo { 2. } else { 1. })
            .fill(color(INK))
            .border_sides([1.; 4], color(if solo { LINE } else { LINE_SOFT }))
            .radius(9.);
        for (key, desc, label_text, by) in [
            ("out", "gui.dag.zoom_out", "\u{2212}".into(), 1. / 1.15),
            (
                "fit",
                "gui.dag.zoom_fit",
                format!(
                    "{}%",
                    (state.task_desk.panes[&id].zoom.scale() * 100.).round() as i32
                ),
                0.,
            ),
            ("in", "gui.dag.zoom_in", "+".into(), 1.15),
        ] {
            let name = word(desc);
            controls = controls.child(
                row()
                    .key(format!("task-zoom-{key}-{id}"))
                    .role("button")
                    .focusable(true)
                    .label(name.clone())
                    .help(name)
                    .h(if solo { 22. } else { 20. })
                    .w(match (solo, by == 0.) {
                        (true, true) => 44.,
                        (false, true) => 36.,
                        (true, false) => 22.,
                        _ => 20.,
                    })
                    .center()
                    .hover_fill(color(HOVER))
                    .radius(5.)
                    .child(mono_label(&label_text, 11., 500., TEXT))
                    .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                        if let Some(p) = s.task_desk.panes.get_mut(&id) {
                            if by == 0. {
                                p.zoom.fit(tx);
                            } else {
                                p.zoom.zoom_by(by, tx);
                            }
                            s.desk_set_active(id);
                        }
                    }),
            );
        }
        work = work.child(
            col()
                .grow(1.)
                .min_w(0.)
                .h_full()
                .child(graph)
                .child(controls.pin(
                    None,
                    None,
                    Some(if solo { 10. } else { 8. }),
                    Some(if solo { 10. } else { 8. }),
                )),
        );
    }
    if let Some(n) = node {
        let showing_order = order(state, id, n);
        let content = branch_facts(col().w_full().gap(12.).padding(8.), n);
        let content = if showing_order {
            work_order(state, id, task, n, content)
        } else {
            context(state, id, task, n, content)
        };
        let panel = col()
            .key(if showing_order {
                format!("task-spec-{id}")
            } else {
                format!("task-record-{id}")
            })
            .min_w(0.)
            .h_full()
            .scroll(ScrollSpec {
                stick_bottom: !showing_order && n.status == "running",
            })
            .on_scroll_tail_gap_if(40., move |s: &mut State, far| {
                if let Some(p) = s.task_desk.panes.get_mut(&id) {
                    p.away = far;
                }
                false
            })
            .child(content);
        work = work.child(if solo {
            panel
                .w(((slot[2] - 32.) * 0.42).min(440.))
                .radius(14.)
                .border_sides([1.; 4], color(LINE))
                .fill(color(INK))
        } else {
            panel.w_full()
        });
    }
    frame.child(work)
}

fn detail(text: &str, ink: Tone) -> El {
    label(text, 12.5, 450., ink)
        .wrap_anywhere()
        .selectable(true)
}

fn field(label_key: &str, value: El) -> El {
    col()
        .w_full()
        .gap(4.)
        .child(label(&word(label_key), 11., 550., MUTED))
        .child(value)
}

fn attempts(agents: &[String]) -> String {
    let mut list = agents;
    let mut parts = Vec::new();
    while let Some(agent) = list.first() {
        let count = list.iter().take_while(|a| *a == agent).count();
        parts.push(if count > 1 {
            format!("{agent} x{count}")
        } else {
            agent.clone()
        });
        list = &list[count..];
    }
    parts.join(" -> ")
}

fn branch_facts(mut body: El, node: &TaskNode) -> El {
    if node.status == "not_executed"
        && let Some(key) = match node.reason.as_deref() {
            Some("when_false") => Some("gui.tasks.node_reason_when_false"),
            Some("when_unknown") => Some("gui.tasks.node_reason_when_unknown"),
            Some("upstream_not_executed") => Some("gui.tasks.node_reason_upstream"),
            _ => None,
        }
    {
        body = body.child(field("gui.tasks.node_reason", detail(&word(key), TEXT)));
    }
    if let Some(guard) = node.when.as_ref().filter(|g| !g.is_empty()) {
        body = body.child(field(
            "gui.tasks.node_guard",
            mono_label(guard, 12., 450., TEXT)
                .wrap_anywhere()
                .selectable(true),
        ));
    }
    if let Some(evidence) = node.route_evidence.as_ref().filter(|s| !s.is_empty()) {
        body = body.child(field("gui.tasks.node_evidence", detail(evidence, TEXT)));
    }
    if let Some(agents) = node.attempt_agents.as_ref().filter(|v| !v.is_empty()) {
        body = body.child(field(
            "gui.tasks.node_attempts",
            detail(&attempts(agents), TEXT),
        ));
    }
    body
}

fn why(task: &TaskRow, node: &TaskNode) -> String {
    match node.status.as_str() {
        "not_executed" => word("gui.tasks.ctx_not_executed"),
        "interrupted" => word("gui.tasks.ctx_why_interrupted"),
        "skipped" => node
            .depends_on
            .iter()
            .filter_map(|dep| task.nodes.iter().find(|n| &n.node_id == dep))
            .find(|n| matches!(n.status.as_str(), "failed" | "skipped"))
            .map_or_else(
                || word("gui.tasks.skip_why"),
                |n| shared_fill("gui.tasks.skip_why_named", &[("name", title(n))]),
            ),
        _ => word("gui.tasks.ctx_none"),
    }
}

fn context(state: &State, id: u64, task: &TaskRow, node: &TaskNode, mut body: El) -> El {
    let pane = &state.task_desk.panes[&id];
    let Some(record) = &pane.record else {
        if pane.loading {
            return body.child(detail(&word("gui.tasks.ctx_loading"), MUTED));
        }
        if pane.failed {
            return body
                .child(detail(&word("gui.tasks.ctx_load_failed"), ERROR))
                .child(caption_button(
                    &format!("task-retry-{id}"),
                    &word("gui.retry"),
                    true,
                    move |s| s.read_task_node(id),
                ));
        }
        return body.child(detail(&why(task, node), MUTED));
    };
    let Some(prompt) = record.dispatch().filter(|p| !p.is_empty()) else {
        return body.child(detail(&why(task, node), MUTED));
    };
    let mut messages = record.messages.iter().peekable();
    let first = messages.next_if(|m| m.role == "user");
    let ask = crate::protocol::SubagentMessage {
        role: "user".into(),
        text: prompt.to_owned(),
        ..Default::default()
    };
    for (index, m) in std::iter::once(first.unwrap_or(&ask))
        .chain(messages)
        .enumerate()
    {
        if m.role == "console" || m.role == "tool" {
            continue;
        }
        let turn = DirectTurn {
            call_id: String::new(),
            role: m.role.clone(),
            content: m.text.clone(),
            at_ms: None,
            reasoning_content: Some(m.reasoning_content.clone()),
            tool_call_id: Some(m.tool_call_id.clone()),
            tool_calls: Vec::new(),
            live: false,
            steer: false,
            interrupted: false,
        };
        if !turn.content.is_empty() || !m.reasoning_content.is_empty() {
            body = body.child(
                instance_turn_row(state, &turn, index).key(format!("task-message-{id}-{index}")),
            );
        }
        for (i, call) in m.tool_calls.iter().enumerate() {
            let key = format!("task-tool-{id}-{index}-{i}");
            let open = pane.tools.contains(&key);
            let reply = record.messages.iter().find(|msg| {
                msg.role == "tool" && !call.id.is_empty() && msg.tool_call_id == call.id
            });
            let mut line = col().w_full().gap(4.).child(
                row()
                    .key(key.clone())
                    .w_full()
                    .center_y()
                    .gap(5.)
                    .focusable(true)
                    .role("button")
                    .expanded(open)
                    .label(call.name.clone())
                    .hover_fill(color(HOVER))
                    .child(glyph(tool_call_icon(&call.name, true), 14., MUTED))
                    .child(label(&call.name, 12., 500., MUTED).grow(1.).truncate())
                    .child(
                        glyph(&icons::CHEVRON_DOWN, 12., MUTED).icon_rotation(if open {
                            0.
                        } else {
                            -std::f32::consts::FRAC_PI_2
                        }),
                    )
                    .on_press(move |s: &mut State| {
                        if let Some(p) = s.task_desk.panes.get_mut(&id)
                            && !p.tools.remove(&key)
                        {
                            p.tools.insert(key.clone());
                        }
                    }),
            );
            if open {
                line = line.child(
                    mono_label(&call.arguments, 11., 450., MUTED)
                        .wrap_anywhere()
                        .selectable(true),
                );
                if let Some(msg) = reply {
                    line = line.child(detail(&msg.text, TEXT));
                }
            }
            body = body.child(line);
        }
    }
    if record.messages.iter().any(|m| m.role == "console") {
        body = body.child(detail(&word("gui.tasks.ctx_console"), MUTED));
    }
    if !record
        .messages
        .last()
        .is_some_and(|m| m.role == "assistant" && m.tool_calls.is_empty() && !m.text.is_empty())
    {
        if node.status == "failed" {
            let reason = node
                .error
                .clone()
                .or_else(|| task.nodes.iter().find_map(|n| n.error.clone()))
                .unwrap_or_else(|| word("gui.tasks.ctx_failed"));
            body = body.child(detail(&reason, ERROR));
        } else if node.status == "interrupted" {
            body = body.child(detail(&word("gui.tasks.ctx_interrupted"), ERROR));
        }
    }
    if record.truncated {
        body = body.child(detail(&word("gui.tasks.ctx_truncated"), MUTED));
    }
    body
}

fn tags(items: &[String], empty: &str) -> El {
    if items.is_empty() {
        return detail(&word(empty), MUTED);
    }
    items
        .iter()
        .fold(row().w_full().flex_wrap().gap(4.), |line, item| {
            line.child(
                detail(item, TEXT)
                    .px(6.)
                    .py(3.)
                    .radius(5.)
                    .fill(color(PANEL)),
            )
        })
}

fn work_order(state: &State, id: u64, task: &TaskRow, node: &TaskNode, mut body: El) -> El {
    let pane = &state.task_desk.panes[&id];
    let mut agent = row().w_full().flex_wrap().center_y().gap(6.);
    if node.agent.is_empty() {
        agent = agent.child(detail(&word("gui.tasks.left_blank"), MUTED));
    } else {
        agent = agent.child(detail(&node.agent, TEXT));
        if state
            .subagent_roster
            .as_ref()
            .is_some_and(|rows| !rows.iter().any(|r| r.name == node.agent))
        {
            agent = agent.child(caption_button(
                &format!("task-missing-{id}"),
                &word("gui.tasks.agent_missing"),
                true,
                State::open_extagents,
            ));
        }
        if let Some(instance) = &node.instance {
            agent = agent.child(detail(
                &shared_fill("gui.tasks.instance_note", &[("instance", instance)]),
                MUTED,
            ));
        }
    }
    body = body.child(field("gui.tasks.assigned_to", agent));
    let mut external = std::collections::BTreeSet::new();
    for dep in node.depends_on.iter().map(String::as_str).chain(
        node.inputs
            .iter()
            .flat_map(|inputs| inputs.values())
            .filter_map(|v| v.get("node")?.as_str()),
    ) {
        if !task.nodes.iter().any(|n| n.node_id == dep) && external.insert(dep) {
            body = body.child(detail(
                &format!(
                    "{} {dep} {}",
                    word("gui.tasks.depends_on_pre"),
                    word("gui.tasks.depends_on_post")
                ),
                MUTED,
            ));
        }
    }
    body = body
        .child(field(
            "gui.tasks.skills",
            tags(&node.skills, "gui.tasks.skills_none"),
        ))
        .child(field(
            "gui.tasks.mcps",
            tags(&node.mcps, "gui.tasks.mcps_none"),
        ));
    if let Some(inputs) = node.inputs.as_ref().filter(|m| !m.is_empty()) {
        let mut list = col().w_full().gap(5.);
        for (key, value) in inputs {
            let mut line = row().w_full().gap(6.).child(
                mono_label(key, 11.5, 500., MUTED)
                    .max_w_frac(0.35)
                    .wrap_anywhere(),
            );
            let text = if let Some((key, text)) = ["file", "node"]
                .iter()
                .find_map(|k| value.get(*k)?.as_str().map(|s| (*k, s)))
            {
                line = line.child(
                    mono_label(key, 10.5, 450., SKY)
                        .px(5.)
                        .radius(5.)
                        .fill(color(PANEL)),
                );
                text.to_owned()
            } else {
                value
                    .as_str()
                    .map(str::to_owned)
                    .unwrap_or_else(|| value.to_string())
            };
            list = list.child(line.child(detail(&text, TEXT).grow(1.).min_w(0.)));
        }
        body = body.child(field("gui.tasks.inputs", list));
    }
    let rendered = pane.record.as_ref().and_then(|r| r.dispatch());
    let left = node.status == "not_executed";
    let (key, text) = if let Some(text) = rendered {
        ("gui.tasks.instruction", text.to_owned())
    } else if pane.loading {
        (
            "gui.tasks.instruction",
            word("gui.tasks.instruction_loading"),
        )
    } else if let Some(template) = &node.prompt_template {
        ("gui.tasks.instruction_template", template.clone())
    } else {
        (
            "gui.tasks.instruction",
            word(if left {
                "gui.tasks.ctx_not_executed"
            } else {
                "gui.tasks.instruction_pending"
            }),
        )
    };
    body = body.child(field(
        key,
        detail(&text, TEXT).key(format!("task-instruction-{id}")),
    ));
    if rendered.is_none() && !pane.loading && node.prompt_template.is_some() {
        body = body.child(detail(
            &word(if left {
                "gui.tasks.ctx_not_executed"
            } else {
                "gui.tasks.instruction_note"
            }),
            MUTED,
        ));
    }
    let run = task.id.clone();
    body.child(
        row()
            .w_full()
            .center_y()
            .gap(6.)
            .child(detail(
                &word(if task.kind == "dag" {
                    "gui.tasks.run_label"
                } else {
                    "gui.tasks.call_label"
                }),
                MUTED,
            ))
            .child(
                mono_label(&task.id, 11., 450., TEXT)
                    .grow(1.)
                    .wrap_anywhere()
                    .selectable(true),
            )
            .child(task_icon_button(
                &format!("task-copy-{id}"),
                &icons::COPY,
                &word("gui.tasks.copy"),
                true,
                move |_, tx| {
                    tx.copy_then(
                        run.clone(),
                        |s: &mut State, r: Result<(), rune::CopyError>, _| {
                            if r.is_ok() {
                                s.notify(&word("gui.tasks.copied"));
                            } else {
                                s.path_copied(false);
                            }
                        },
                    );
                },
            )),
    )
}

fn banner(task: &TaskRow, state: &State, id: u64) -> Option<El> {
    let mut banner = col()
        .key(format!("task-why-{id}"))
        .w_full()
        .gap(3.)
        .padding(8.)
        .radius(8.)
        .fill(color(AMBER).alpha(0.12));
    if let Some(replan) = task.replan.as_ref().filter(|r| r.started) {
        let next = replan.run_id.clone();
        banner = banner.child(detail(&word("gui.tasks.replan_superseded"), TEXT));
        return Some(
            banner.child(
                if state
                    .task_rows
                    .iter()
                    .any(|t| t.id == next && t.kind == "dag")
                {
                    caption_button(
                        &format!("task-successor-{id}"),
                        &shared_fill("gui.tasks.replan_at", &[("id", &next)]),
                        true,
                        move |s| s.open_task("dag", &next),
                    )
                } else {
                    detail(&next, MUTED)
                },
            ),
        );
    }
    if !matches!(task.status.as_str(), "interrupted" | "failed") {
        return None;
    }
    let bad = task
        .nodes
        .iter()
        .find(|n| matches!(n.status.as_str(), "failed" | "interrupted"));
    let reason = if let Some(r) = &task.replan {
        r.error.clone()
    } else if task.status == "interrupted" {
        Some(word("gui.tasks.why_interrupted"))
    } else {
        bad.and_then(|n| n.error.clone())
    }
    .filter(|s| !s.is_empty())
    .unwrap_or_else(|| word("gui.tasks.why_failed_fallback"));
    banner = banner.child(label(&reason, 12., 450., TEXT).wrap_anywhere());
    if let Some(n) = bad {
        let key = n.node_id.clone();
        let at = format!("{}{}", word("gui.tasks.why_at"), title(n));
        banner = banner
            .role("button")
            .focusable(true)
            .label(format!("{reason} {at}"))
            .on_press(move |s: &mut State| s.desk_pick_task_node(id, Some(&key)))
            .child(label(&at, 12., 600., TEXT).truncate());
    }
    Some(banner)
}

fn human_size(bytes: i64) -> String {
    if bytes <= 0 {
        return String::new();
    }
    let units = ["B", "KB", "MB", "GB"];
    let mut value = bytes as f64;
    let mut unit = 0usize;
    while value >= 1024.0 && unit < units.len() - 1 {
        value /= 1024.0;
        unit += 1;
    }
    if unit == 0 {
        format!("{} {}", value.round(), units[unit])
    } else if value < 10.0 {
        format!("{:.1} {}", (value * 10.0).round() / 10.0, units[unit])
    } else {
        format!("{} {}", value.round(), units[unit])
    }
}

const CHIP_LINE: f32 = 19.2;
const CHIP_PAD: f32 = 10.0;
const CHIP_ICON: f32 = 13.0;
const CHIP_INNER_GAP: f32 = 7.0;
const CHIP_BASE: f32 = 2.0 + 2.0 * CHIP_PAD + CHIP_ICON + CHIP_INNER_GAP;
const CHIP_GAP: f32 = 5.0;
const CHIP_ROWS: usize = 2;
const CHIP_ROWS_OPEN: usize = 6;

fn chip_name_style() -> TextStyle {
    TextStyle::new(12.0, 400.0).lh(CHIP_LINE)
}

fn chip_small_style() -> TextStyle {
    TextStyle::new(10.5, 400.0).mono().lh(16.8)
}

fn chip_stat_style() -> TextStyle {
    TextStyle::new(10.5, 700.0).mono().lh(16.8)
}

fn chip_fold_style() -> TextStyle {
    TextStyle::new(11.0, 400.0).mono().lh(17.6)
}

fn fold_width(rest: usize) -> f32 {
    2.0 + 16.0 + rune::text::advance(&format!("+{rest}"), chip_fold_style()) + 3.0 + 12.0
}

fn fit_chips(
    widths: &[f32],
    avail: f32,
    rows: usize,
    more: impl Fn(usize) -> f32,
) -> (usize, usize) {
    let mut lines = 0;
    let mut used = 0.0;
    let mut fit = 0;
    let mut marker = None;
    for (i, &width) in widths.iter().enumerate() {
        if lines > 0 && used + CHIP_GAP + width <= avail {
            used += CHIP_GAP + width;
        } else {
            lines += 1;
            used = width;
        }
        if lines > rows || i + 1 == widths.len() {
            continue;
        }
        let rest = widths.len() - i - 1;
        // A monospace +9 needs less room than +10, even on the same row.
        let digits = rest.ilog10();
        let marker_width = match marker {
            Some((n, width)) if n == digits => width,
            _ => {
                let width = more(rest);
                marker = Some((digits, width));
                width
            }
        };
        if lines < rows || used + CHIP_GAP + marker_width <= avail {
            fit = i + 1;
        }
    }
    (if lines <= rows { widths.len() } else { fit }, lines)
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum ChipKind {
    Write,
    Edit,
    Delete,
}

struct TaskChip {
    node_id: String,
    file: crate::protocol::TaskFile,
    kind: ChipKind,
    name: String,
    size_text: Option<String>,
    add: i64,
    del: i64,
    width: f32,
    label: String,
}

fn chips(state: &State, id: u64, task: &TaskRow, width: f32, height: f32) -> Option<El> {
    let mut files = task
        .nodes
        .iter()
        .flat_map(|n| n.files.iter().map(move |file| (n, file)))
        .filter(|(_, f)| {
            matches!(f.op.as_str(), "write" | "add" | "edit")
                || f.op == "delete" && crate::app::has_task_diff(&f.path)
        })
        .collect::<Vec<_>>();
    if files.is_empty() {
        return None;
    }
    files.sort_by_key(|(_, f)| match f.op.as_str() {
        "edit" => 1,
        "delete" => 2,
        _ => 0,
    });
    let name_style = chip_name_style();
    let small_style = chip_small_style();
    let stat_style = chip_stat_style();
    let mut chips: Vec<TaskChip> = Vec::new();
    for (node, file) in files {
        let name = file
            .path
            .rsplit('/')
            .next()
            .filter(|name| !name.is_empty())
            .unwrap_or(&file.path)
            .to_owned();
        let kind = match file.op.as_str() {
            "edit" => ChipKind::Edit,
            "delete" => ChipKind::Delete,
            _ => ChipKind::Write,
        };
        let name_width = rune::text::advance(&name, name_style);
        let (size_text, width, label) = match kind {
            ChipKind::Write => {
                let size_text = file.size.map(human_size).filter(|text| !text.is_empty());
                let mut width = CHIP_BASE + name_width;
                let mut label = name.clone();
                if let Some(text) = size_text.as_deref() {
                    width += CHIP_INNER_GAP + 5.0 + rune::text::advance(text, small_style);
                    label.push(' ');
                    label.push_str(text);
                }
                (size_text, width, label)
            }
            ChipKind::Edit => {
                let add = format!("+{}", file.add);
                let del = format!("\u{2212}{}", file.del);
                let stat = format!("{add} {del}");
                let width = CHIP_BASE
                    + name_width
                    + CHIP_INNER_GAP
                    + rune::text::advance(&stat, stat_style);
                let label = format!("{name} {stat}");
                (None, width, label)
            }
            ChipKind::Delete => {
                let del = format!("\u{2212}{}", file.del);
                let width =
                    CHIP_BASE + name_width + CHIP_INNER_GAP + rune::text::advance(&del, stat_style);
                let label = format!("{name} {del}");
                (None, width, label)
            }
        };
        chips.push(TaskChip {
            node_id: node.node_id.clone(),
            file: file.clone(),
            kind,
            name,
            size_text,
            add: file.add,
            del: file.del,
            width,
            label,
        });
    }
    let pane = &state.task_desk.panes[&id];
    let expanded = pane.expanded;
    let closing = pane.files_closing && motion_allowed();
    let avail = if pane.file_strip_width > 0.0 {
        pane.file_strip_width
    } else {
        width
    };
    let tall = if pane.file_chip_height > 0.0 {
        pane.file_chip_height
    } else {
        CHIP_LINE + 10.0
    };
    let widths: Vec<_> = chips.iter().map(|chip| chip.width.min(avail)).collect();
    let (fit, lines) = fit_chips(&widths, avail, CHIP_ROWS, fold_width);
    let shown = if expanded || closing {
        chips.len()
    } else {
        fit
    };
    let rest = chips.len() - shown;
    let cap = |rows: usize| rows as f32 * (tall + CHIP_GAP) - CHIP_GAP;
    let motion = Curve::tween(
        if motion_allowed() { 0.28 } else { 0.0 },
        Easing::cubic(0.22, 1.0, 0.36, 1.0),
    );
    let mut strip = row()
        .key(format!("task-files-strip-{id}"))
        .w_full()
        .min_h(0.0)
        .flex_wrap()
        .gap(CHIP_GAP)
        .on_layout_tx(move |s: &mut State, rect, tx| {
            if let Some(pane) = s.task_desk.panes.get_mut(&id)
                && rect[2] > 0.0
                && pane.file_strip_width != rect[2]
            {
                pane.file_strip_width = rect[2];
            } else {
                tx.live_only();
            }
        })
        .max_h(cap(lines))
        .animated_height(
            cap(if expanded { CHIP_ROWS_OPEN } else { CHIP_ROWS }),
            motion,
        );
    if expanded || closing {
        strip = strip.scroll(ScrollSpec::default()).scroll_edge_fade(22.0);
    } else {
        strip = strip.clip_soft(0.0);
    }
    if closing {
        strip = strip.inert();
    }
    for (index, chip) in chips.iter().take(shown).enumerate() {
        let node_id = chip.node_id.clone();
        let file = chip.file.clone();
        let mut control = row()
            .key(format!("task-file-{id}-{index}"))
            .role("button")
            .label(chip.label.clone())
            .focusable(true)
            .w(widths[index])
            .shrink_by(0.0)
            .border_layout()
            .border_sides([1.0; 4], Color::TRANSPARENT)
            .px(CHIP_PAD)
            .py(4.0)
            .gap(CHIP_INNER_GAP)
            .center_y()
            .radius(8.0)
            .fill(color(SURFACE))
            .hover_fill(color(RAISED))
            .focus_ring(1.5, -1.0, color(FOCUS_WARM))
            .child(
                glyph(
                    match chip.kind {
                        ChipKind::Write => &icons::TASK_FILE_DOC,
                        ChipKind::Edit | ChipKind::Delete => &icons::TASK_FILE_DIFF,
                    },
                    CHIP_ICON,
                    FAINT,
                )
                .shrink_by(0.0),
            )
            .child(
                plain(chip.name.clone(), 12.0, 400.0, TEXT)
                    .font(name_style)
                    .min_w(0.0)
                    .shrink()
                    .truncate(),
            );
        if index == 0 {
            control = control.on_layout_tx(move |s: &mut State, rect, tx| {
                if let Some(pane) = s.task_desk.panes.get_mut(&id)
                    && rect[3] > 0.0
                    && pane.file_chip_height != rect[3]
                {
                    pane.file_chip_height = rect[3];
                } else {
                    tx.live_only();
                }
            });
        }
        match chip.kind {
            ChipKind::Write => {
                if let Some(size_text) = &chip.size_text {
                    control = control.child(
                        plain(size_text.clone(), 10.5, 400.0, FAINT)
                            .font(small_style)
                            .ml(5.0)
                            .truncate(),
                    );
                }
            }
            ChipKind::Edit | ChipKind::Delete => {
                let mut stats = row().gap(0.0).center_y().shrink_by(0.0);
                if chip.kind == ChipKind::Edit {
                    stats = stats
                        .child(plain(format!("+{}", chip.add), 10.5, 700.0, MOSS).font(stat_style))
                        .child(el().w(rune::text::advance(" ", stat_style)))
                        .child(
                            plain(format!("\u{2212}{}", chip.del), 10.5, 700.0, CLAY)
                                .font(stat_style),
                        );
                } else {
                    stats = stats.child(
                        plain(format!("\u{2212}{}", chip.del), 10.5, 700.0, CLAY).font(stat_style),
                    );
                }
                control = control.child(stats);
            }
        }
        strip = strip.child(control.on_press(move |s: &mut State, _tx: &mut rune::Tx| {
            s.task_file(id, &node_id, &file);
        }));
    }
    if rest > 0 {
        let more_label = shared_fill("gui.tasks.files_more", &[("n", &rest.to_string())]);
        let more_width = fold_width(rest);
        strip = strip.child(
            row()
                .key(format!("task-more-{id}"))
                .role("button")
                .label(more_label)
                .expanded(false)
                .focusable(true)
                .w(more_width)
                .shrink_by(0.0)
                .border_layout()
                .py(4.0)
                .pl(9.0)
                .pr(7.0)
                .gap(3.0)
                .center_y()
                .radius(8.0)
                .fill(Color::TRANSPARENT)
                .border_sides([1.0; 4], color(LINE_SOFT))
                .hover_fill(color(RAISED))
                .hover_border(color(LINE))
                .hover_group()
                .focus_ring(1.5, -1.0, color(FOCUS_WARM))
                .child(
                    plain(format!("+{rest}"), 11.0, 400.0, MUTED)
                        .font(chip_fold_style())
                        .group_color(color(TEXT)),
                )
                .child(glyph(&icons::CHIP_CHEV, 12.0, MUTED).group_color(color(TEXT)))
                .on_press(move |s: &mut State| {
                    if let Some(pane) = s.task_desk.panes.get_mut(&id) {
                        pane.files_closing = false;
                        pane.expanded = true;
                    }
                }),
        );
    }
    let mut container = col()
        .key(format!("task-files-{id}"))
        .w_full()
        .mt(8.0)
        .child(strip);
    let mut slot = col()
        .key(format!("task-less-slot-{id}"))
        .items_start()
        .shrink_by(0.0)
        .clip_soft(0.0)
        .animated_height(if expanded { 27.25 } else { 0.0 }, motion);
    if expanded || closing {
        container = container.max_h((height * 0.45).max(tall));
        let less_label = shared_fill("gui.tasks.files_less", &[("n", &chips.len().to_string())]);
        slot = slot.child(
            row()
                .key(format!("task-less-{id}"))
                .role("button")
                .label(less_label.clone())
                .expanded(expanded)
                .focusable(true)
                .focus_ring(1.5, -1.0, color(FOCUS_WARM))
                .shrink_by(0.0)
                .mt(6.0)
                .py(2.0)
                .px(4.0)
                .gap(3.0)
                .center_y()
                .radius(6.0)
                .hover_group()
                .child(plain(less_label, 11.5, 400.0, FAINT).group_color(color(TEXT)))
                .child(
                    glyph(&icons::CHIP_CHEV, 12.0, FAINT)
                        .rotate(std::f32::consts::PI)
                        .group_color(color(TEXT)),
                )
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    if let Some(pane) = s.task_desk.panes.get_mut(&id) {
                        tx.scroll_to_instant(format!("task-files-strip-{id}"), 0.0, 0.0);
                        pane.expanded = false;
                        pane.files_closing = motion_allowed();
                        if !pane.files_closing && tx.focus_visible() {
                            tx.focus(format!("task-more-{id}"), true);
                        }
                    }
                }),
        );
    }
    if closing {
        slot = slot.on_drawn_layout_tx(move |s: &mut State, rect, tx| {
            if rect[3] < 0.5
                && let Some(pane) = s.task_desk.panes.get_mut(&id)
            {
                pane.files_closing = false;
                if tx.focused() == Some(format!("task-less-{id}").as_str()) {
                    tx.focus(format!("task-more-{id}"), tx.focus_visible());
                }
            } else {
                tx.live_only();
            }
        });
    }
    container = container.child(slot);
    Some(container)
}

pub(super) fn transcript_link(
    state: &State,
    entry: u64,
    target: &crate::app::DelegationTarget,
    summary: &str,
) -> El {
    let (id, record) = state.task_desk.delegations.resolve(target);
    let kind = target.kind;
    let task = state
        .task_rows
        .iter()
        .find(|r| r.kind == kind && r.id == id);
    let name = task
        .and_then(|r| r.task_summary.as_deref())
        .or_else(|| record.map(|r| r.label.as_str()))
        .filter(|s| !s.is_empty())
        .unwrap_or(if summary.is_empty() { &id } else { summary });
    let mut text = format!("{}   {name}", word("gui.deleg.d_task"));
    if let Some(record) = record {
        if let Some(agent) = &record.agent {
            text.push_str(&format!(" \u{b7} {agent}"));
        }
        if let Some(handle) = &record.instance {
            text.push_str(&format!(" @{handle}"));
        }
    }
    let status = task.map(|t| t.status.as_str()).or_else(|| {
        record.map(|r| match r.status.as_str() {
            "run" => "running",
            "queued" => "pending",
            "error" => "failed",
            "cancelled" | "skipped" => "cancelled",
            _ => "completed",
        })
    });
    if let Some(status) = status {
        text.push_str(&format!(" \u{b7} {}", task_state_word(status)));
    }
    let link = row()
        .key(format!("delegation-open-{entry}"))
        .w_full()
        .gap(6.)
        .center_y()
        .padding(8.)
        .radius(8.)
        .fill(color(PANEL))
        .hover_fill(color(HOVER))
        .role("button")
        .focusable(true)
        .label(text.clone())
        .help(word("gui.deleg.open_hint"))
        .child(label(&text, 12., 500., TEXT).grow(1.).truncate())
        .child(glyph(&icons::ARROW_RIGHT_02, 12., MUTED));
    link.on_press(move |s: &mut State| s.open_task(kind, &id))
}

#[cfg(test)]
mod task_chip_tests {
    use super::{fit_chips, human_size};

    #[test]
    fn file_sizes_read_like_the_web_client() {
        assert_eq!(human_size(0), "");
        assert_eq!(human_size(-4), "");
        assert_eq!(human_size(512), "512 B");
        assert_eq!(human_size(1536), "1.5 KB");
        assert_eq!(human_size(1280), "1.3 KB");
        assert_eq!(human_size(10752), "11 KB");
        assert_eq!(human_size(25 * 1024), "25 KB");
        assert_eq!(human_size(3 * 1024 * 1024), "3.0 MB");
    }

    #[test]
    fn chips_fold_by_the_width_the_text_needs() {
        let widths = [100.0, 100.0, 100.0, 100.0, 100.0];
        assert_eq!(fit_chips(&widths, 520.0, 2, |_| 60.0), (5, 1));
        assert_eq!(fit_chips(&widths, 310.0, 2, |_| 60.0), (5, 2));
        assert_eq!(fit_chips(&widths, 205.0, 2, |_| 60.0), (3, 3));
        assert_eq!(fit_chips(&[100.0, 100.0], 150.0, 1, |_| 60.0), (0, 2));
        assert_eq!(
            fit_chips(&[100.0; 10], 165.0, 1, |n| if n < 10 { 60.0 } else { 70.0 }),
            (1, 10)
        );
    }
}
