//! The Subagents panel: the flat instance roster and one instance's own
//! conversation, aligned with the React view.

use super::hub::{agent_tile, hub_fill, hub_say, mini_button};
use super::*;

fn instance_state_word(status: &str) -> &'static str {
    match status {
        "running" | "pending" | "run" => "live",
        "failed" | "cancelled" | "interrupted" | "aborted" | "error" => "bad",
        "idle" => "idle",
        _ => "done",
    }
}

fn instance_status_ink(status: &str) -> Tone {
    match instance_state_word(status) {
        "live" => GOLD,
        "bad" => CLAY,
        "idle" => GOLD,
        _ => GREEN,
    }
}

fn roster_tile(state: &State, agent: &str, size: f32, key: String) -> El {
    let row = state
        .subagent_roster
        .as_deref()
        .and_then(|rows| rows.iter().find(|row| row.name == agent))
        .or_else(|| state.agent_row(agent));
    match row {
        Some(row) => agent_tile(state, row, size, key, false, false),
        None => col()
            .key(key)
            .size(size, size)
            .center()
            .radius(size * 0.28)
            .fill(color(PLATE))
            .border_sides([1.0; 4], color(MARK_PLATE_LINE))
            .a11y_hidden()
            .child(glyph(&icons::AGENTS, size * 0.52, MUTED)),
    }
}

fn instance_mark(_state: &State, instance: &InstanceRow) -> El {
    if instance_state_word(instance.status.as_str()) == "live" {
        return spinner(12.0, GOLD);
    }
    el().size(6.0, 6.0)
        .radius(3.0)
        .fill(color(instance_status_ink(instance.status.as_str())))
}

fn instance_title(instance: &InstanceRow) -> String {
    instance
        .title
        .clone()
        .filter(|title| !title.trim().is_empty())
        .or_else(|| {
            instance
                .node_id
                .clone()
                .filter(|title| !title.trim().is_empty())
        })
        .unwrap_or_else(|| instance.handle.clone())
}

fn status_word_key(status: &str) -> &'static str {
    match instance_state_word(status) {
        "live" => "gui.ws.instance_live",
        "bad" => "gui.ws.instance_bad",
        "idle" => "gui.ws.instance_idle",
        _ => "gui.ws.instance_done",
    }
}

fn instance_row(state: &State, instance: &InstanceRow) -> El {
    let agent = instance.agent.clone();
    let handle = instance.handle.clone();
    let title = instance_title(instance);
    let selected = state
        .subagent_instance_selected
        .as_ref()
        .is_some_and(|(row_agent, row_handle)| row_agent == &agent && row_handle == &handle);
    let state_name = instance_state_word(instance.status.as_str());
    let mut list_row = rune::row()
        .key(format!("instance-{agent}-{handle}"))
        .role("button")
        .label(title.as_str())
        .focusable(true)
        .w_full()
        .min_h(48.0)
        .px(10.0)
        .py(8.0)
        .gap(9.0)
        .center_y()
        .radius(9.0)
        .fill(if selected {
            color(SELECTED)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(roster_tile(
            state,
            &agent,
            22.0,
            format!("instance-tile-{agent}-{handle}"),
        ))
        .child(instance_mark(state, instance));
    let mut line = rune::row().w_full().min_w(0.0).gap(8.0).center_y();
    if !instance.status.is_empty() && state_name != "live" {
        line = line.child(label(
            hub_say(
                status_word_key(instance.status.as_str()),
                match state_name {
                    "bad" => "Did not finish",
                    "idle" => "Not addressed yet",
                    _ => "Finished",
                },
            )
            .as_str(),
            11.0,
            450.0,
            FAINT,
        ));
    }
    line = line.child(label(agent.as_str(), 11.0, 450.0, FAINT));
    if let Some(run_title) = instance.run_title.clone().filter(|t| !t.trim().is_empty()) {
        line = line.child(
            label(run_title.as_str(), 11.0, 450.0, FAINT)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    } else {
        line = line.child(el().grow(1.0));
    }
    if instance.resumable {
        line = line.child(label(
            hub_say("gui.ws.instance_resumable", "Can continue").as_str(),
            11.0,
            450.0,
            FAINT,
        ));
    }
    if instance
        .run_id
        .as_deref()
        .is_some_and(|id| !id.trim().is_empty())
    {
        line = line.child(label(
            hub_say("gui.ws.instance_of_graph", "From a graph").as_str(),
            11.0,
            450.0,
            FAINT,
        ));
    }
    if let Some(clock) = instance_turn_clock(instance) {
        line = line.child(
            mono_label(clock.as_str(), 10.5, 500.0, GOLD)
                .key(format!("instance-clock-{agent}-{handle}")),
        );
    }
    list_row = list_row.child(
        col()
            .grow(1.0)
            .min_w(0.0)
            .gap(2.0)
            .child(
                label(title.as_str(), 13.0, 450.0, TEXT)
                    .truncate()
                    .key(format!("instance-name-{agent}-{handle}")),
            )
            .child(line),
    );
    let forget_agent = agent.clone();
    let forget_handle = handle.clone();
    let forget_note = hub_say(
        "gui.ws.instance_forget_note",
        "Drops the row. For an ACP instance the agent-side session is dropped too, stopping a running turn. Your records stay on disk.",
    );
    let forget_label = hub_say("gui.ws.instance_forget", "Remove");
    list_row = list_row.child(
        rune::row()
            .key(format!("instance-forget-{agent}-{handle}"))
            .role("button")
            .label(forget_label.as_str())
            .help(forget_note)
            .focusable(true)
            .h(26.0)
            .px(8.0)
            .center()
            .radius(7.0)
            .hover_fill(color(SELECTED))
            .child(label(forget_label.as_str(), 11.5, 500.0, MUTED))
            .on_press(move |s: &mut State| {
                s.forget_subagent_instance(&forget_agent, &forget_handle)
            }),
    );
    list_row = list_row.child(glyph(&icons::CHEVRON_RIGHT, 15.0, FAINT));
    list_row.on_press(move |s: &mut State| s.open_subagent_instance(&agent, &handle))
}

fn instances_body(state: &State) -> El {
    if let Some((agent, handle)) = state.subagent_instance_selected.clone() {
        return instance_detail(state, &agent, &handle);
    }
    if state.selected.is_none() {
        return col().grow(1.0).center().child(label(
            "Open a session to see its subagent instances.",
            13.0,
            500.0,
            MUTED,
        ));
    }
    let Some(instances) = &state.subagent_instances else {
        return col().grow(1.0).center().child(label(
            if state.subagent_instances_busy {
                "Loading subagent instances..."
            } else {
                "No subagent instances loaded."
            },
            13.0,
            450.0,
            FAINT,
        ));
    };
    let mut content = col()
        .key("subagent-instances-content")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(0.0)
        .child(
            col()
                .w_full()
                .pl(10.0)
                .pr(10.0)
                .pt(6.0)
                .child(super::instance_new_row(state)),
        );
    if instances.is_empty() {
        content = content.child(
            col().w_full().grow(1.0).center().child(
                label(
                    hub_say("gui.ws.agents_none", "No background work yet").as_str(),
                    12.0,
                    450.0,
                    FAINT,
                )
                .key("instances-empty"),
            ),
        );
        return content;
    }
    let mut list = col()
        .key("subagent-instances")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .padding(8.0)
        .pb(12.0)
        .gap(2.0);
    for instance in instances {
        list = list.child(instance_row(state, instance));
    }
    content.child(list.scroll_bar_styled(overlay_bar()))
}

fn instance_detail(state: &State, agent: &str, handle: &str) -> El {
    let row = state.subagent_instances.as_ref().and_then(|rows| {
        rows.iter()
            .find(|row| row.agent == agent && row.handle == handle)
    });
    let title = row.map(instance_title).unwrap_or_else(|| handle.to_owned());
    let run_title = row.and_then(|row| row.run_title.clone());
    let run_id = row.and_then(|row| row.run_id.clone());
    let resumable = row.is_some_and(|row| row.resumable);
    let back_label = hub_say("gui.cron.back", "Back");
    let mut header = rune::row()
        .key("instance-header")
        .w_full()
        .gap(8.0)
        .center_y();
    header = header.child(
        rune::row()
            .key("instance-back")
            .role("button")
            .label(back_label.as_str())
            .focusable(true)
            .h(28.0)
            .px(8.0)
            .gap(6.0)
            .center_y()
            .radius(7.0)
            .hover_fill(color(WASH))
            .child(glyph(&icons::CHEVRON_LEFT, 14.0, MUTED))
            .child(label(back_label.as_str(), 13.0, 450.0, MUTED))
            .on_press(|s: &mut State| s.close_subagent_instance()),
    );
    let mut title_col = col().grow(1.0).min_w(0.0).gap(2.0).child(
        label(title.as_str(), 14.0, 600.0, TEXT)
            .truncate()
            .key("instance-detail-title"),
    );
    let mut meta = rune::row().w_full().min_w(0.0).gap(8.0).center_y();
    if title != handle {
        meta = meta.child(
            mono_label(handle, 11.0, 450.0, FAINT)
                .key("instance-detail-handle")
                .truncate(),
        );
    }
    meta = meta.child(label(agent, 11.0, 450.0, FAINT).key("instance-detail-agent"));
    if let Some(run_title) = run_title.as_deref().filter(|t| !t.trim().is_empty()) {
        meta = meta.child(
            label(run_title, 11.0, 450.0, FAINT)
                .key("instance-detail-run")
                .truncate(),
        );
    }
    if run_id.as_deref().is_some_and(|id| !id.trim().is_empty()) {
        meta = meta.child(label(
            hub_say("gui.ws.instance_of_graph", "From a graph").as_str(),
            11.0,
            450.0,
            FAINT,
        ));
    }
    if let Some(clock) = row.and_then(instance_turn_clock) {
        meta = meta.child(mono_label(clock.as_str(), 11.0, 600.0, GOLD));
    }
    title_col = title_col.child(meta);
    header = header.child(title_col);
    let open_label = "Open in desk";
    let detail_agent = agent.to_owned();
    let detail_handle = handle.to_owned();
    header = header.child(mini_button(
        "instance-open-desk",
        open_label,
        false,
        false,
        true,
        move |s: &mut State| s.open_instance_in_desk(&detail_agent, &detail_handle),
    ));

    let mut panel = col()
        .key("instance-detail")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(0.0)
        .child(
            col()
                .w_full()
                .pl(12.0)
                .pr(12.0)
                .pt(8.0)
                .pb(8.0)
                .child(header),
        );
    let mut controls = rune::row().w_full().pl(12.0).pr(12.0).pb(6.0).gap(16.0);
    controls = controls
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .child(super::instance_mode_row(state, agent, handle)),
        )
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .child(super::instance_model_row(state, agent, handle)),
        );
    panel = panel.child(controls);
    let mut turns = col()
        .key("instance-turns")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .pl(12.0)
        .pr(12.0)
        .gap(5.0);
    match &state.subagent_instance_turns {
        Some(loaded) if !loaded.is_empty() => {
            for (index, turn) in loaded.iter().enumerate() {
                turns = turns.child(super::instance_turn_row(turn, index));
            }
        }
        Some(_) => {
            turns = turns.child(
                label(
                    hub_say(
                        "gui.ws.instance_empty",
                        "No session on record for this subagent.",
                    )
                    .as_str(),
                    12.0,
                    450.0,
                    FAINT,
                )
                .key("instance-turns-empty")
                .py(20.0),
            );
        }
        None => {
            turns = turns.child(
                label(
                    if state.subagent_instance_turns_busy {
                        "Loading the conversation..."
                    } else {
                        "No conversation loaded."
                    },
                    12.0,
                    450.0,
                    FAINT,
                )
                .py(20.0),
            );
        }
    }
    panel = panel.child(turns.scroll_bar_styled(overlay_bar()));
    if resumable {
        panel = panel.child(instance_composer(state, agent, handle, &title));
    }
    if let Some(status) = &state.subagent_instance_status {
        panel = panel.child(
            label(status.as_str(), 12.0, 450.0, MUTED)
                .wrap_anywhere()
                .px(12.0)
                .py(6.0),
        );
    }
    panel
}

fn instance_attach_icon() -> El {
    rune::row()
        .key("instance-attach")
        .role("button")
        .label(hub_say("gui.attach", "Attach").as_str())
        .help(hub_say("gui.attach", "Attach"))
        .focusable(true)
        .size(30.0, 30.0)
        .center()
        .radius(8.0)
        .hover_fill(color(WASH))
        .child(glyph(&icons::PAPERCLIP, 15.0, MUTED))
        .on_press({
            move |s: &mut State| {
                let (agent, handle) = match &s.subagent_instance_selected {
                    Some((agent, handle)) => (agent.clone(), handle.clone()),
                    None => return,
                };
                s.toggle_instance_attach(&agent, &handle);
            }
        })
}

fn instance_composer(state: &State, agent: &str, handle: &str, name: &str) -> El {
    let running =
        state
            .subagent_instance_running
            .as_ref()
            .is_some_and(|(running_agent, running_handle)| {
                running_agent == agent && running_handle == handle
            });
    let handoff = state.subagent_pending_handoff;
    let note = if handoff == 0 {
        hub_say(
            "gui.ws.instance_handoff_hint",
            "What you say here is not added to the main agent's context automatically. With your next message, the main agent is told which direct chats have happened in this session, so it can read them if it needs to.",
        )
    } else if handoff == 1 {
        hub_say(
            "gui.ws.instance_handoff_count_one",
            "With your next message, the main agent is told about 1 direct-chat entry from this session; the text is not added to its context automatically and enters only if the agent reads it.",
        )
    } else {
        hub_fill(
            "gui.ws.instance_handoff_count_n",
            "With your next message, the main agent is told about {n} direct-chat entries from this session; the text is not added to its context automatically and enters only if the agent reads it.",
            &[("n", &handoff.to_string())],
        )
    };
    let hint = hub_fill(
        "gui.ws.instance_say_hint",
        "Carry on with {name}",
        &[("name", name)],
    );
    let input_title = format!("Message to {name}");
    let editor = text_input(
        &state.subagent_instance_input,
        TextStyle::new(13.0, 450.0).lh(19.0),
    )
    .key("instance-input")
    .label(input_title)
    .w_full()
    .min_h(52.0)
    .px(10.0)
    .py(7.0)
    .radius(10.0)
    .fill(color(PAPER))
    .border_sides([1.0; 4], color(RULE))
    .color(color(TEXT))
    .placeholder(hint, color(FAINT))
    .reveal_caret_on_focus(true)
    .on_edit(|s: &mut State| &mut s.subagent_instance_input)
    .on_submit({
        let agent = agent.to_owned();
        let handle = handle.to_owned();
        move |s: &mut State, _| s.send_to_subagent_instance(&agent, &handle)
    });
    let mut panel = col()
        .key("instance-composer")
        .w_full()
        .gap(6.0)
        .padding(10.0)
        .pt(8.0)
        .radius(14.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            label(note.as_str(), 10.5, 450.0, MUTED)
                .key("instance-handoff")
                .help(note)
                .truncate(),
        )
        .child(editor);
    if let Some(tray) = super::instance_attach_view(state, agent, handle, "instance") {
        panel = panel.child(tray);
    }
    let mut actions = rune::row()
        .w_full()
        .gap(8.0)
        .center_y()
        .child(instance_attach_icon());
    let send_label = hub_say("gui.ws.instance_say", "Send");
    let ready =
        !state.subagent_instance_send_busy && !state.subagent_instance_input.text.trim().is_empty();
    let send_agent = agent.to_owned();
    let send_handle = handle.to_owned();
    if running {
        let stop_agent = agent.to_owned();
        let stop_handle = handle.to_owned();
        actions = actions.child(
            rune::row()
                .key("instance-stop")
                .role("button")
                .label(hub_say("gui.stop", "Stop").as_str())
                .help(hub_say("gui.stop", "Stop").to_owned())
                .focusable(true)
                .size(30.0, 30.0)
                .center()
                .radius(15.0)
                .fill(color(CLAY).alpha(0.12))
                .hover_fill(color(CLAY).alpha(0.2))
                .child(glyph(&icons::STOP, 14.0, CLAY))
                .on_press(move |s: &mut State| {
                    s.stop_subagent_instance_turn(&stop_agent, &stop_handle)
                }),
        );
    }
    let send = rune::row()
        .key("instance-send")
        .role("button")
        .label(send_label.as_str())
        .help(send_label.clone())
        .focusable(ready)
        .disabled(!ready)
        .size(30.0, 30.0)
        .center()
        .radius(15.0)
        .fill(color(if ready { SEND_ON } else { SEND_OFF }))
        .hover_fill(color(if ready { SEND_ON } else { SEND_OFF }))
        .child(glyph(
            &icons::SEND_UP,
            15.0,
            if ready { SEND_ON_INK } else { SEND_OFF_INK },
        ));
    actions = actions.child(if ready {
        send.on_press(move |s: &mut State| s.send_to_subagent_instance(&send_agent, &send_handle))
    } else {
        send
    });
    panel.child(actions)
}

pub(super) fn subagents_panel(state: &State) -> El {
    let mut panel = col()
        .key("subagents-page")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(0.0)
        .fill(color(BASE));
    panel = panel.child(
        col()
            .w_full()
            .pl(10.0)
            .pr(10.0)
            .pt(8.0)
            .child(super::subagents_tab_row(state)),
    );
    if let Some(error) = &state.error {
        panel = panel.child(
            label(error.as_str(), 12.5, 500.0, ERROR)
                .wrap_anywhere()
                .px(10.0)
                .py(4.0),
        );
    }
    panel = panel.child(match state.subagents_tab {
        SubagentsTab::Calls => super::subagent_calls_body(state),
        SubagentsTab::Instances => instances_body(state),
    });
    panel
}
