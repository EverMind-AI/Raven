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
                    .map_or(1, |t| t.counts.total.max(1))
            })
            .sum(),
    };
    let id = group.id.clone();
    let open = state.task_desk.groups.contains(&id);
    let mut face = col()
        .key(format!("desk-task-{}-{id}", card.session_key))
        .role("button")
        .focusable(true)
        .label(group.title.clone())
        .expanded(open)
        .w_full()
        .gap(4.)
        .padding(8.)
        .hover_fill(color(HOVER))
        .on_press(move |s: &mut State| {
            if !s.task_desk.groups.remove(&id) {
                s.task_desk.groups.insert(id.clone());
            }
        })
        .child(
            row()
                .w_full()
                .gap(7.)
                .center_y()
                .child(label(
                    &task_category_word(category),
                    10.5,
                    550.,
                    task_words(&card, clock::now_ms() as i64).1,
                ))
                .child(label(&group.title, 13., 600., TEXT).grow(1.).truncate()),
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
        shared_fill(
            "gui.tasks.board.dag",
            &[
                ("done", &dag.counts.completed.to_string()),
                ("total", &dag.counts.total.to_string()),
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
        panel = panel.child(
            caption_button("desk-tasks-loose", &name, true, |s| {
                s.task_desk.loose = !s.task_desk.loose
            })
            .expanded(state.task_desk.loose),
        );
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
        panel = panel.child(
            caption_button("desk-tasks-done", &name, true, |s| {
                s.task_desk.done = !s.task_desk.done
            })
            .expanded(state.task_desk.done),
        );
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

pub(super) fn controls(state: &State, task: &TaskRow, id: u64) -> Vec<El> {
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
            true,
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
    let node = picked(state, task, id);
    let mut work = row()
        .key(format!("task-fork-{id}"))
        .w_full()
        .grow(1.)
        .min_h(0.)
        .gap(10.);
    if node.is_none() || solo {
        let key = format!("task-canvas-{id}");
        let size = cx
            .layout_size(key.as_str())
            .unwrap_or([(slot[2] - 24.).max(1.), (slot[3] - 68.).max(1.)]);
        let graph = rune_kit::Canvas::new(
            move |s: &mut State| &mut s.task_desk.panes.entry(id).or_default().zoom,
            task_fork_layout(task).1,
            task_fork_graph(task, id, node.map(|n| n.node_id.as_str())),
        )
        .key(key)
        .label(word("gui.tasks.canvas"))
        .padding(14.)
        .min_scale(0.15)
        .max_scale(2.)
        .build(&state.task_desk.panes[&id].zoom, size);
        work = work.child(col().grow(1.).min_w(0.).h_full().child(graph));
    }
    if let Some(n) = node {
        work = work.child(
            col()
                .grow(1.)
                .min_w(0.)
                .h_full()
                .scroll(ScrollSpec::default())
                .child(label(title(n), 13., 500., TEXT)),
        );
    }
    work
}
