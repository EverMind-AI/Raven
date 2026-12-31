//! The Machines tab of the connectors hub: machine cards, the machine sheet,
//! the register form and the connect-an-agent form.

use super::hub::{
    drawer_height, drawer_width, hub_columns, hub_fill, hub_grid_tracks, icon_square, mini_button,
    mini_button_busy, wait_grid,
};
use super::*;

fn machine_state_line(machine: &MachineRow) -> String {
    match machine.state.as_str() {
        "connected" => hub_fill(
            "gui.machine.state_connected",
            "{n} agents running",
            &[("n", &machine.agents.to_string())],
        ),
        "idle" => shared_word("gui.machine.state_idle", "Link up, no agent running"),
        "lost" => {
            if machine.detail.is_empty() {
                shared_word("gui.machine.state_lost", "Link down; agents wait")
            } else {
                machine.detail.clone()
            }
        }
        "error" => {
            if machine.detail.contains("no Raven node on machine") {
                hub_fill(
                    "gui.machine.err_no_node",
                    "No Raven node on it yet: press Install node. {said}",
                    &[("said", &machine.detail)],
                )
            } else if machine
                .detail
                .contains("runs different code from this Raven")
            {
                hub_fill(
                    "gui.machine.err_stale_node",
                    "Its node is another Raven's: press Update node. {said}",
                    &[("said", &machine.detail)],
                )
            } else if machine.detail.is_empty() {
                shared_word("gui.machine.state_error", "Error")
            } else {
                machine.detail.clone()
            }
        }
        _ => {
            if machine.transport == "local" {
                shared_word("gui.machine.transport_local", "This computer")
            } else {
                shared_word(
                    "gui.machine.state_off",
                    "Not connected; the link opens when work is sent",
                )
            }
        }
    }
}

fn machine_installing(state: &State, machine: &MachineRow) -> bool {
    (state.machine_install_busy && state.machine_busy.as_deref() == Some(machine.id.as_str()))
        || machine
            .install
            .as_ref()
            .is_some_and(|install| install.running)
}

fn machine_needs_node(machine: &MachineRow) -> bool {
    machine.transport == "ssh" && !machine.node_current
}

fn machine_node_line(state: &State, machine: &MachineRow) -> String {
    if machine_installing(state, machine) {
        return shared_word("gui.machine.installing", "Installing the node");
    }
    if machine.transport == "local" {
        return shared_word("gui.machine.node_here", "This computer");
    }
    if machine.node_current {
        return hub_fill(
            "gui.machine.node_version",
            "Node {v}",
            &[("v", machine.node_version.as_deref().unwrap_or(""))],
        );
    }
    if let Some(version) = machine.node_version.as_deref().filter(|v| !v.is_empty()) {
        return hub_fill(
            "gui.machine.node_stale",
            "Node {v}, needs updating",
            &[("v", version)],
        );
    }
    shared_word("gui.machine.node_none", "Node not installed")
}

fn machine_agents_here(machine: &MachineRow) -> Vec<String> {
    let mut names = machine.agents_here.clone();
    for name in &machine.agents_off_here {
        names.push(hub_fill(
            "gui.machine.off_suffix",
            "{name} (switched off)",
            &[("name", name)],
        ));
    }
    names
}

fn machine_agents_line(machine: &MachineRow) -> String {
    let names = machine_agents_here(machine);
    if names.is_empty() {
        return shared_word(
            "gui.machine.agents_line_none",
            "No agent connected here yet",
        );
    }
    hub_fill(
        "gui.machine.agents_line",
        "{n} on this machine: {names}",
        &[
            ("n", &names.len().to_string()),
            ("names", &names.join(", ")),
        ],
    )
}

fn machine_tile(size: f32, key: String, new: bool) -> El {
    col()
        .key(key)
        .size(size, size)
        .center()
        .radius(size * 0.28)
        .fill(if new {
            Color::TRANSPARENT
        } else {
            color(RAISED)
        })
        .border_sides(
            [if new { 1.0 } else { 0.0 }; 4],
            if new { color(RULE) } else { Color::TRANSPARENT },
        )
        .a11y_hidden()
        .child(glyph(
            if new { &icons::PLUS } else { &icons::MACHINE },
            if size > 40.0 { 24.0 } else { 18.0 },
            MUTED,
        ))
}

fn machine_dot(machine: &MachineRow) -> El {
    let tone = match machine.state.as_str() {
        "connected" | "idle" => Some(GREEN),
        "lost" => Some(GOLD),
        "error" => Some(CLAY),
        _ => None,
    };
    match tone {
        None => el().size(0.0, 0.0),
        Some(tone) => el().size(6.0, 6.0).radius(3.0).fill(color(tone)),
    }
}

fn machine_chip(id: &str) -> El {
    rune::row()
        .shrink()
        .h(16.0)
        .px(5.0)
        .gap(4.0)
        .center()
        .radius(5.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(LINE_SOFT))
        .help(hub_fill(
            "gui.agent.on_machine",
            "On the registered machine {id}",
            &[("id", id)],
        ))
        .child(glyph(&icons::MACHINE, 11.0, MUTED))
        .child(mono_label(id, 10.5, 450.0, MUTED))
}

pub(super) fn machines_module(state: &State, width: f32) -> El {
    let cols = hub_columns(width);
    let mut body = col()
        .key("machines-module")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(0.0);
    body = body.child(
        rune::row()
            .key("machines-toolbar")
            .w_full()
            .justify_end()
            .mb(12.0)
            .child(mini_button(
                "machines-register",
                shared_word("gui.machine.register", "Register a machine").as_str(),
                false,
                false,
                true,
                State::open_machine_form,
            )),
    );
    if let Some(error) = &state.machines_error {
        body = body.child(
            col()
                .key("machines-error")
                .role("status")
                .w_full()
                .gap(3.0)
                .padding(12.0)
                .radius(10.0)
                .fill(color(GOLD).alpha(0.05))
                .border_sides([1.0; 4], color(GOLD).alpha(0.28))
                .mb(12.0)
                .child(label(
                    shared_word("gui.machine.load_bad", "The machine list could not be read")
                        .as_str(),
                    13.0,
                    600.0,
                    GOLD,
                ))
                .child(label(error.as_str(), 12.5, 450.0, TEXT).wrap_anywhere()),
        );
    }
    if state.machine_problems_asked {
        let file_problems: Vec<&str> = state
            .machine_problems
            .iter()
            .filter(|problem| problem.id.is_empty())
            .map(|problem| problem.detail.as_str())
            .collect();
        if !file_problems.is_empty() {
            body = body.child(
                col()
                    .key("machines-file-problems")
                    .role("status")
                    .w_full()
                    .gap(3.0)
                    .padding(12.0)
                    .radius(10.0)
                    .fill(color(GOLD).alpha(0.05))
                    .border_sides([1.0; 4], color(GOLD).alpha(0.28))
                    .mb(12.0)
                    .child(label(
                        shared_word("gui.machine.file_problems", "The registry file").as_str(),
                        13.0,
                        600.0,
                        GOLD,
                    ))
                    .child(
                        label(file_problems.join("\n").as_str(), 12.5, 450.0, TEXT).wrap_anywhere(),
                    ),
            );
        }
    }
    let Some(rows) = &state.machines else {
        if state.machines_busy {
            return body.child(wait_grid(cols, 4));
        }
        return body.child(label(
            shared_word(
                "gui.machine.none",
                "No machine is registered yet. Register one, then install the node on it.",
            )
            .as_str(),
            12.5,
            450.0,
            FAINT,
        ));
    };
    if rows.is_empty() {
        body = body.child(panel_entrance(
            label(
                shared_word(
                    "gui.machine.none",
                    "No machine is registered yet. Register one, then install the node on it.",
                )
                .as_str(),
                12.5,
                450.0,
                FAINT,
            )
            .key("machines-empty")
            .mb(12.0),
        ));
    }
    let mut grid = el()
        .key("machines-grid")
        .w_full()
        .gap(12.0)
        .grid_columns(&hub_grid_tracks(cols))
        .pb(24.0);
    for machine in rows {
        grid = grid.child(machine_card(state, machine));
    }
    grid = grid.child(
        rune::row()
            .key("machine-register-card")
            .role("button")
            .label(shared_word("gui.machine.register", "Register a machine").as_str())
            .focusable(true)
            .focus_ring(2.0, -1.0, color(FOCUS_WARM))
            .w_full()
            .min_h(104.0)
            .center()
            .gap(10.0)
            .radius(12.0)
            .border_sides([1.0; 4], color(RULE))
            .hover_fill(color(WASH))
            .child(machine_tile(32.0, "machine-register-tile".into(), true))
            .child(label(
                shared_word("gui.machine.register", "Register a machine").as_str(),
                14.0,
                600.0,
                MUTED,
            ))
            .on_press(State::open_machine_form),
    );
    let scroll = col()
        .key("machines-grid-scroll")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .child(panel_entrance(grid));
    body.child(scroll.scroll_bar_styled(overlay_bar()))
}

fn machine_card(state: &State, machine: &MachineRow) -> El {
    let id = machine.id.clone();
    let name = if machine.name.is_empty() {
        machine.id.clone()
    } else {
        machine.name.clone()
    };
    let current = state.machine_selected.as_deref() == Some(id.as_str());
    let busy = machine_installing(state, machine);
    let needs = machine_needs_node(machine);
    let failed = state.machine_failed.get(id.as_str()).cloned();
    let mut top = rune::row()
        .w_full()
        .center_y()
        .gap(10.0)
        .min_h(32.0)
        .child(machine_tile(32.0, format!("machine-tile-{id}"), false))
        .child(
            rune::row()
                .grow(1.0)
                .min_w(0.0)
                .center_y()
                .gap(7.0)
                .child(label(name.as_str(), 14.0, 600.0, TEXT).truncate())
                .child(machine_dot(machine)),
        );
    if busy {
        top = top.child(
            rune::row()
                .gap(5.0)
                .center_y()
                .child(spinner(11.0, GOLD))
                .child(label(
                    shared_word("gui.machine.installing", "Installing the node").as_str(),
                    11.5,
                    450.0,
                    FAINT,
                )),
        );
    } else if needs {
        let install_id = id.clone();
        let label_text = shared_word(
            if machine.node_version.is_some() {
                "gui.machine.update"
            } else {
                "gui.machine.install"
            },
            if machine.node_version.is_some() {
                "Update node"
            } else {
                "Install node"
            },
        );
        top = top.child(mini_button(
            &format!("machine-install-{id}"),
            label_text.as_str(),
            false,
            false,
            !state.machines_busy,
            move |s: &mut State| s.install_machine_node(&install_id, ""),
        ));
    }
    let one = rune::row()
        .w_full()
        .min_w(0.0)
        .gap(6.0)
        .center_y()
        .py(10.0)
        .child(machine_chip(id.as_str()))
        .child(
            label(
                machine_node_line(state, machine).as_str(),
                12.0,
                450.0,
                MUTED,
            )
            .grow(1.0)
            .min_w(0.0)
            .truncate(),
        );
    let mut card = col()
        .key(format!("machine-{id}"))
        .role("button")
        .label(name.as_str())
        .focusable(true)
        .focus_ring(2.0, -1.0, color(FOCUS_WARM))
        .w_full()
        .min_h(104.0)
        .padding(14.0)
        .gap(0.0)
        .radius(12.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(if current { FOCUS_WARM } else { RULE }))
        .child(top)
        .child(one);
    if machine.transport == "ssh" {
        card = card.child(
            label(machine_agents_line(machine).as_str(), 12.0, 450.0, MUTED)
                .truncate()
                .mb(6.0),
        );
    }
    let foot_text = failed
        .clone()
        .unwrap_or_else(|| machine_state_line(machine));
    let bad = failed.is_some() || machine.state == "error";
    card = card.child(
        rune::row()
            .key(format!("machine-foot-{id}"))
            .w_full()
            .h(30.0)
            .center_y()
            .child(
                label(
                    foot_text.as_str(),
                    12.0,
                    if bad { 600.0 } else { 450.0 },
                    if bad { CLAY } else { FAINT },
                )
                .truncate(),
            ),
    );
    let open_id = id.clone();
    card.on_press(move |s: &mut State| s.select_machine(&open_id))
}

fn machine_field(key: &str, title: &str, value: El) -> El {
    col()
        .key(key)
        .w_full()
        .gap(6.0)
        .child(label(title, 12.0, 450.0, MUTED))
        .child(value)
}

fn read_only_value(text: &str) -> El {
    label(text, 12.5, 450.0, TEXT).wrap_anywhere()
}

pub(super) fn machine_sheet(state: &State, machine: &MachineRow, layout: Layout) -> El {
    let width = drawer_width(layout);
    let height = drawer_height(layout);
    let id = machine.id.clone();
    let name = if machine.name.is_empty() {
        machine.id.clone()
    } else {
        machine.name.clone()
    };
    let busy = machine_installing(state, machine);
    let needs = machine_needs_node(machine);
    let hosts = machine.transport == "ssh" && machine.node_current && !busy;
    let failed = state.machine_failed.get(id.as_str()).cloned();
    let bad = failed.is_some() || machine.state == "error";
    let removing = state.machine_busy.as_deref() == Some(id.as_str())
        && state.machines_busy
        && state.machine_remove_ask.is_none();
    let problems: Vec<String> = if state.machine_problems_asked {
        state
            .machine_problems
            .iter()
            .filter(|problem| problem.id == id)
            .map(|problem| problem.detail.clone())
            .collect()
    } else {
        machine.problems.clone()
    };
    let header = rune::row()
        .w_full()
        .center_y()
        .gap(12.0)
        .padding(20.0)
        .pb(0.0)
        .pr(16.0)
        .child(machine_tile(
            46.0,
            format!("machine-sheet-tile-{id}"),
            false,
        ))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(mono_label(name.as_str(), 16.0, 600.0, TEXT).truncate())
                .child(
                    rune::row()
                        .gap(6.0)
                        .center_y()
                        .child(machine_dot(machine))
                        .child(
                            label(
                                if removing {
                                    shared_word("gui.machine.removing", "Removing")
                                } else {
                                    failed
                                        .clone()
                                        .unwrap_or_else(|| machine_state_line(machine))
                                }
                                .as_str(),
                                12.0,
                                450.0,
                                if bad { CLAY } else { FAINT },
                            )
                            .wrap_anywhere(),
                        ),
                ),
        )
        .child(icon_square(
            "machine-sheet-close",
            &icons::CLOSE,
            shared_word("gui.close", "Close").as_str(),
            true,
            State::close_machine,
        ));
    let mut body = col()
        .key("machine-detail-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .pl(20.0)
        .pr(20.0)
        .pt(14.0)
        .pb(4.0)
        .gap(16.0);
    if machine
        .install
        .as_ref()
        .is_some_and(|install| install.ok == Some(false))
        && !busy
    {
        let detail = machine
            .install
            .as_ref()
            .map(|install| install.detail.clone())
            .unwrap_or_default();
        body = body.child(
            col()
                .key("machine-install-bad")
                .w_full()
                .gap(4.0)
                .padding(12.0)
                .radius(10.0)
                .fill(color(GOLD).alpha(0.05))
                .border_sides([1.0; 4], color(GOLD).alpha(0.28))
                .child(label(
                    shared_word("gui.machine.install_bad", "The install did not finish").as_str(),
                    13.0,
                    600.0,
                    GOLD,
                ))
                .child(label(detail.as_str(), 12.5, 450.0, TEXT).wrap_anywhere())
                .child(
                    label(
                        shared_word(
                            "gui.machine.install_bad_hint",
                            "Fix what the line says, then press Install node again: the next try clears what this one left of the node first.",
                        )
                        .as_str(),
                        12.5,
                        450.0,
                        MUTED,
                    )
                    .wrap_anywhere(),
                ),
        );
    }
    if hosts {
        body = body.child(
            col()
                .key("machine-next-note")
                .w_full()
                .gap(4.0)
                .padding(12.0)
                .radius(10.0)
                .fill(color(SURFACE))
                .border_sides([1.0; 4], color(RULE))
                .child(label(
                    shared_word("gui.machine.next_title", "Next").as_str(),
                    13.0,
                    600.0,
                    TEXT,
                ))
                .child(
                    label(
                        shared_word(
                            "gui.machine.next_body",
                            "Connect an agent that runs on this machine. The agent itself has to be installed and signed in there; Raven's node only starts it.",
                        )
                        .as_str(),
                        12.5,
                        450.0,
                        TEXT,
                    )
                    .wrap_anywhere(),
                ),
        );
    }
    body = body.child(machine_field(
        "machine-detail-id",
        "Id",
        read_only_value(id.as_str()),
    ));
    let transport_text = if machine.transport == "local" {
        shared_word("gui.machine.transport_local", "This computer")
    } else {
        shared_word("gui.machine.transport_ssh", "ssh")
    };
    body = body.child(machine_field(
        "machine-detail-transport",
        shared_word("gui.machine.f_transport", "Connection").as_str(),
        read_only_value(transport_text.as_str()),
    ));
    if machine.transport == "ssh" {
        let auth_text = if machine.auth.as_deref() == Some("password") {
            shared_word(
                "gui.machine.auth_stored",
                "Password (kept on this computer)",
            )
        } else {
            shared_word("gui.machine.auth_key", "Key")
        };
        let mut auth = col()
            .w_full()
            .gap(4.0)
            .child(read_only_value(auth_text.as_str()));
        if machine.auth.as_deref() == Some("password") {
            auth = auth.child(
                label(
                    shared_word(
                        "gui.machine.auth_note",
                        "No ssh alias is written for it; an agent reads and writes its files through Raven's own file tools. When its password changes, remove the machine and register it again.",
                    )
                    .as_str(),
                    12.0,
                    450.0,
                    MUTED,
                )
                .wrap_anywhere(),
            );
        }
        body = body.child(machine_field(
            "machine-detail-auth",
            shared_word("gui.machine.f_auth", "Login").as_str(),
            auth,
        ));
    }
    let node_value = if busy {
        rune::row()
            .gap(8.0)
            .center_y()
            .child(spinner(13.0, GOLD))
            .child(
                label(
                    shared_word("gui.machine.installing", "Installing the node").as_str(),
                    12.5,
                    450.0,
                    MUTED,
                )
                .wrap_anywhere(),
            )
            .key("machine-node-busy")
    } else if machine.transport == "local" {
        read_only_value(shared_word("gui.machine.node_here", "This computer").as_str())
    } else if machine.node_current {
        read_only_value(machine.node_version.as_deref().unwrap_or(""))
    } else if let Some(version) = machine.node_version.as_deref().filter(|v| !v.is_empty()) {
        read_only_value(
            hub_fill(
                "gui.machine.node_stale",
                "Node {v}, needs updating",
                &[("v", version)],
            )
            .as_str(),
        )
    } else {
        read_only_value(shared_word("gui.machine.node_bare_none", "Not installed").as_str())
    };
    body = body.child(machine_field(
        "machine-detail-node",
        shared_word("gui.machine.f_node", "Node").as_str(),
        node_value,
    ));
    if needs && !busy {
        let dir_label = shared_word("gui.machine.f_node_dir", "Install into (optional)");
        let input = text_input(
            &state.machine_node_dir,
            TextStyle::new(12.5, 450.0).mono().lh(18.0),
        )
        .key("machine-node-dir")
        .label(dir_label.clone())
        .single_line()
        .w_full()
        .h(34.0)
        .px(10.0)
        .radius(CTL_R)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .color(color(TEXT))
        .placeholder("~/.raven-node", color(FAINT))
        .on_edit(|s: &mut State| &mut s.machine_node_dir);
        body = body.child(machine_field(
            "machine-field-node-dir",
            dir_label.as_str(),
            col()
                .w_full()
                .gap(6.0)
                .child(input)
                .child(
                    label(
                        shared_word(
                            "gui.machine.node_dir_hint",
                            "Where the node lives on the machine: ~/.raven-node unless its home disk has no room.",
                        )
                        .as_str(),
                        12.0,
                        450.0,
                        MUTED,
                    )
                    .wrap_anywhere(),
                ),
        ));
    }
    body = body.child(machine_field(
        "machine-detail-paths",
        shared_word("gui.machine.paths", "Work directories").as_str(),
        read_only_value(
            if machine.paths.is_empty() {
                shared_word("gui.machine.paths_none", "None listed")
            } else {
                machine.paths.join("\n")
            }
            .as_str(),
        ),
    ));
    if machine.transport == "ssh" {
        let names = machine_agents_here(machine);
        body = body.child(machine_field(
            "machine-detail-agents",
            shared_word("gui.machine.agents_here", "Agents on this machine").as_str(),
            read_only_value(
                if names.is_empty() {
                    shared_word("gui.machine.agents_here_none", "None yet")
                } else {
                    names.join("\n")
                }
                .as_str(),
            ),
        ));
    }
    body = body.child(machine_field(
        "machine-detail-problems",
        shared_word("gui.machine.problems", "Doctor").as_str(),
        read_only_value(
            if problems.is_empty() {
                shared_word("gui.machine.no_problems", "Nothing to report")
            } else {
                problems.join("\n")
            }
            .as_str(),
        ),
    ));
    if state.machine_remove_ask.as_deref() == Some(id.as_str()) {
        let body_key = if machine.auth.as_deref() == Some("password") {
            "gui.machine.remove_body_password"
        } else {
            "gui.machine.remove_body"
        };
        let body_text = hub_fill(
            body_key,
            "{name} ({id}) is taken out of the registry and its ssh alias goes with it. Agent entries that run there have to be disconnected first. The node installed on the machine stays there.",
            &[("name", &name), ("id", &id)],
        );
        body = body.child(
            col()
                .key("machine-remove-confirm")
                .w_full()
                .gap(8.0)
                .padding(12.0)
                .radius(10.0)
                .fill(color(CLAY).alpha(0.05))
                .border_sides([1.0; 4], color(CLAY).alpha(0.28))
                .child(label(body_text.as_str(), 12.5, 450.0, TEXT).wrap_anywhere())
                .child(
                    rune::row()
                        .w_full()
                        .gap(8.0)
                        .justify_end()
                        .child(mini_button(
                            "machine-remove-cancel",
                            shared_word("gui.cancel", "Cancel").as_str(),
                            false,
                            false,
                            true,
                            State::cancel_remove_machine,
                        ))
                        .child(mini_button(
                            "machine-remove-confirm-ok",
                            shared_word("gui.machine.remove_do", "Remove machine").as_str(),
                            false,
                            true,
                            !busy,
                            State::confirm_remove_machine,
                        )),
                ),
        );
    }
    body = body.scroll_bar_styled(overlay_bar());
    let mut actions = rune::row()
        .key("machine-detail-actions")
        .w_full()
        .flex_wrap()
        .justify_end()
        .gap(9.0)
        .padding(14.0)
        .pl(20.0)
        .pr(20.0)
        .pb(18.0)
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT));
    if needs || busy {
        let install_id = id.clone();
        let dir = state.machine_node_dir.text.trim().to_owned();
        let label_text = if busy {
            shared_word("gui.machine.installing", "Installing the node")
        } else {
            shared_word(
                if machine.node_version.is_some() {
                    "gui.machine.update"
                } else {
                    "gui.machine.install"
                },
                if machine.node_version.is_some() {
                    "Update node"
                } else {
                    "Install node"
                },
            )
        };
        actions = actions.child(mini_button(
            "machine-detail-install",
            label_text.as_str(),
            true,
            false,
            !busy && state.machine_remove_ask.is_none(),
            move |s: &mut State| s.install_machine_node(&install_id, &dir),
        ));
    }
    if machine.transport == "ssh" {
        let probe_id = id.clone();
        actions = actions.child(mini_button(
            "machine-detail-probe",
            shared_word("gui.machine.probe", "Test link").as_str(),
            false,
            false,
            !busy,
            move |s: &mut State| s.probe_machine(&probe_id),
        ));
    }
    actions = actions
        .child(mini_button(
            "machine-detail-doctor",
            shared_word("gui.machine.doctor", "Check").as_str(),
            false,
            false,
            true,
            State::run_machine_doctor,
        ))
        .child(mini_button(
            "machine-detail-remove",
            shared_word("gui.machine.remove_do", "Remove machine").as_str(),
            false,
            true,
            !busy,
            {
                let ask_id = id.clone();
                move |s: &mut State| s.ask_remove_machine(&ask_id)
            },
        ));
    if hosts {
        let connect_id = id.clone();
        actions = actions.child(mini_button(
            "machine-connect-open",
            shared_word(
                "gui.machine.connect_here",
                "Connect an agent on this machine",
            )
            .as_str(),
            true,
            false,
            state.machine_remove_ask.is_none(),
            move |s: &mut State| s.open_machine_connect(&connect_id),
        ));
    }
    col()
        .key("machine-detail")
        .role("dialog")
        .label(name.as_str())
        .modal(true, State::close_machine)
        .w(width)
        .h(height)
        .radius(16.0)
        .clip_rounded(16.0)
        .fill(color(PANEL))
        .box_shadows_slice(&modal_shadow(light_mode()))
        .border_sides([1.0; 4], color(RULE))
        .child(header)
        .child(body)
        .child(actions)
}

pub(super) fn machine_form_drawer(state: &State, layout: Layout) -> El {
    let width = drawer_width(layout);
    let height = drawer_height(layout);
    let Some(form) = &state.machine_form else {
        return col();
    };
    let busy = state.machines_busy;
    let ready = !form.id.text.trim().is_empty()
        && !form.name.text.trim().is_empty()
        && !form.host.text.trim().is_empty()
        && !form.user.text.trim().is_empty()
        && if form.password_auth {
            !form.password.text.is_empty()
        } else {
            !form.key.text.trim().is_empty()
        };
    let sub = if busy {
        shared_word("gui.machine.adding", "Reaching the machine")
    } else if let Some(reason) = &state.machine_add_reason {
        machine_add_sub(reason)
    } else {
        shared_word(
            "gui.machine.add_hint",
            "An ssh login, with a key or with a password. The machine's host key is recorded at the first contact and checked after.",
        )
    };
    let sub_bad = state.machine_add_reason.is_some() && !busy;
    let header = rune::row()
        .w_full()
        .center_y()
        .gap(12.0)
        .padding(20.0)
        .pb(0.0)
        .pr(16.0)
        .child(machine_tile(46.0, "machine-form-tile".into(), false))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(mono_label(
                    shared_word("gui.machine.register", "Register a machine").as_str(),
                    16.0,
                    600.0,
                    TEXT,
                ))
                .child(
                    label(
                        sub.as_str(),
                        12.0,
                        450.0,
                        if sub_bad { CLAY } else { FAINT },
                    )
                    .wrap_anywhere(),
                ),
        )
        .child(icon_square(
            "machine-form-close",
            &icons::CLOSE,
            shared_word("gui.close", "Close").as_str(),
            true,
            State::close_machine_form,
        ));
    let text_field = |key: &str,
                      label_text: &str,
                      value: &TextEdit,
                      placeholder: &str,
                      mono: bool,
                      edit: fn(&mut State) -> &mut TextEdit|
     -> El {
        let mut font = TextStyle::new(12.5, 450.0).lh(18.0);
        if mono {
            font = font.mono();
        }
        let input = text_input(value, font)
            .key(key)
            .label(label_text)
            .single_line()
            .w_full()
            .h(34.0)
            .px(10.0)
            .radius(CTL_R)
            .fill(color(PAPER))
            .border_sides([1.0; 4], color(RULE))
            .color(color(TEXT))
            .placeholder(placeholder, color(FAINT))
            .on_edit(edit);
        col()
            .key(format!("machine-field-{key}"))
            .w_full()
            .gap(6.0)
            .child(label(label_text, 12.0, 450.0, MUTED))
            .child(input)
    };
    let mut body = col()
        .key("machine-form-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .padding(18.0)
        .pt(14.0)
        .pl(20.0)
        .pr(20.0)
        .gap(16.0);
    body = body
        .child(text_field(
            "machine-form-name",
            shared_word("gui.machine.f_name", "Name").as_str(),
            &form.name,
            "GPU box 1",
            false,
            |s| {
                &mut s
                    .machine_form
                    .as_mut()
                    .expect("the register form is open")
                    .name
            },
        ))
        .child(text_field(
            "machine-form-id",
            shared_word("gui.machine.f_id", "Id (short; never renamed)").as_str(),
            &form.id,
            "gpu1",
            true,
            |s| {
                &mut s
                    .machine_form
                    .as_mut()
                    .expect("the register form is open")
                    .id
            },
        ))
        .child(text_field(
            "machine-form-host",
            shared_word("gui.machine.f_host", "Address").as_str(),
            &form.host,
            "",
            true,
            |s| {
                &mut s
                    .machine_form
                    .as_mut()
                    .expect("the register form is open")
                    .host
            },
        ));
    body = body.child(
        rune::row()
            .w_full()
            .gap(10.0)
            .child(
                text_field(
                    "machine-form-port",
                    shared_word("gui.machine.f_port", "Port").as_str(),
                    &form.port,
                    "22",
                    true,
                    |s| {
                        &mut s
                            .machine_form
                            .as_mut()
                            .expect("the register form is open")
                            .port
                    },
                )
                .grow(1.0),
            )
            .child(
                text_field(
                    "machine-form-user",
                    shared_word("gui.machine.f_user", "User").as_str(),
                    &form.user,
                    "",
                    true,
                    |s| {
                        &mut s
                            .machine_form
                            .as_mut()
                            .expect("the register form is open")
                            .user
                    },
                )
                .grow(1.0),
            ),
    );
    let auth_label = shared_word("gui.machine.f_auth", "Login");
    let auth = col()
        .key("machine-form-auth")
        .w_full()
        .gap(6.0)
        .child(label(auth_label.as_str(), 12.0, 450.0, MUTED))
        .child(
            rune::row()
                .gap(4.0)
                .child(cron_chip(
                    "machine-form-auth-key",
                    shared_word("gui.machine.auth_key", "Key").as_str(),
                    !form.password_auth,
                    |s: &mut State| s.set_machine_auth(false),
                ))
                .child(cron_chip(
                    "machine-form-auth-password",
                    shared_word("gui.machine.auth_password", "Password").as_str(),
                    form.password_auth,
                    |s: &mut State| s.set_machine_auth(true),
                )),
        );
    body = body.child(auth);
    if form.password_auth {
        let pwd_label = shared_word("gui.machine.f_password", "Password");
        let input = text_input(&form.password, TextStyle::new(13.0, 450.0).lh(19.0))
            .key("machine-form-password")
            .label(pwd_label.clone())
            .single_line()
            .secure()
            .w_full()
            .h(34.0)
            .px(10.0)
            .radius(CTL_R)
            .fill(color(PAPER))
            .border_sides([1.0; 4], color(RULE))
            .color(color(TEXT))
            .on_edit(|s: &mut State| {
                &mut s
                    .machine_form
                    .as_mut()
                    .expect("the register form is open")
                    .password
            });
        body = body
            .child(
                col()
                    .key("machine-field-password")
                    .w_full()
                    .gap(6.0)
                    .child(label(pwd_label.as_str(), 12.0, 450.0, MUTED))
                    .child(input),
            )
            .child(
                label(
                    shared_word(
                        "gui.machine.password_note",
                        "The password is kept on this computer, readable by your account alone, and handed to ssh on every connection: never on a command line, never in a log. The first connection records the machine's host key and then sends the password, so on a network you do not trust, ssh once from a terminal and check the fingerprint before registering. When the machine's password changes, remove the machine and register it again.",
                    )
                    .as_str(),
                    12.0,
                    450.0,
                    MUTED,
                )
                .wrap_anywhere(),
            );
    } else {
        let key_label = shared_word("gui.machine.f_key", "Private key path");
        let key_placeholder = if state.local_keys.is_empty() {
            "~/.ssh/id_ed25519"
        } else {
            ""
        };
        let input = text_input(&form.key, TextStyle::new(12.5, 450.0).mono().lh(18.0))
            .key("machine-form-key")
            .label(key_label.clone())
            .single_line()
            .w_full()
            .h(34.0)
            .px(10.0)
            .radius(CTL_R)
            .fill(color(PAPER))
            .border_sides([1.0; 4], color(RULE))
            .color(color(TEXT))
            .placeholder(key_placeholder, color(FAINT))
            .on_edit(|s: &mut State| {
                &mut s
                    .machine_form
                    .as_mut()
                    .expect("the register form is open")
                    .key
            });
        body = body
            .child(
                col()
                    .key("machine-field-key")
                    .w_full()
                    .gap(6.0)
                    .child(label(key_label.as_str(), 12.0, 450.0, MUTED))
                    .child(input),
            )
            .child(
                label(
                    format!(
                        "{} {}",
                        shared_word(
                            if state.local_keys.is_empty() {
                                "gui.machine.keys_none"
                            } else {
                                "gui.machine.keys_found"
                            },
                            if state.local_keys.is_empty() {
                                "No ssh key was found on this computer. Type a path, or pick Password: Raven then keeps the password on this computer and logs in with it."
                            } else {
                                "Found on this computer and filled in; pick another or type a path."
                            },
                        ),
                        shared_word(
                            "gui.machine.key_note",
                            "Only the path is stored. The key never leaves this computer.",
                        ),
                    )
                    .as_str(),
                    12.0,
                    450.0,
                    MUTED,
                )
                .wrap_anywhere(),
            );
        if !state.local_keys.is_empty() {
            let mut keys = col()
                .key("machine-local-keys")
                .w_full()
                .max_h(120.0)
                .scroll(ScrollSpec::default())
                .gap(3.0);
            for key in &state.local_keys {
                let path = key.clone();
                let chosen = form.key.text == *key;
                keys = keys.child(
                    rune::row()
                        .key(format!("machine-key-{key}"))
                        .role("button")
                        .label(key.as_str())
                        .focusable(true)
                        .w_full()
                        .h(26.0)
                        .px(8.0)
                        .center_y()
                        .radius(5.0)
                        .fill(color(if chosen { SELECTED } else { PAPER }))
                        .hover_fill(color(WASH))
                        .child(
                            mono_label(key.as_str(), 11.5, 450.0, TEXT)
                                .grow(1.0)
                                .min_w(0.0)
                                .truncate(),
                        )
                        .on_press(move |s: &mut State| s.choose_local_key(&path)),
                );
            }
            body = body.child(keys);
        }
    }
    let paths_label = shared_word(
        "gui.machine.f_paths",
        "Work directories on the machine, one per line (optional)",
    );
    let paths = text_input(&form.paths, TextStyle::new(12.5, 450.0).lh(18.0))
        .key("machine-form-paths")
        .label(paths_label.clone())
        .w_full()
        .h(64.0)
        .px(10.0)
        .py(7.0)
        .radius(CTL_R)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .color(color(TEXT))
        .placeholder("/data/alice/projects", color(FAINT))
        .on_edit(|s: &mut State| {
            &mut s
                .machine_form
                .as_mut()
                .expect("the register form is open")
                .paths
        });
    body = body.child(
        col()
            .key("machine-field-paths")
            .w_full()
            .gap(6.0)
            .child(label(paths_label.as_str(), 12.0, 450.0, MUTED))
            .child(paths),
    );
    if state.machine_add_detail.is_some() || state.machine_add_reason.is_some() {
        body = body.child(
            col()
                .key("machine-form-refusal")
                .w_full()
                .gap(4.0)
                .padding(12.0)
                .radius(10.0)
                .fill(color(CLAY).alpha(0.04))
                .border_sides([1.0; 4], color(CLAY).alpha(0.22))
                .child(label(
                    shared_word("gui.machine.add_bad", "Not registered").as_str(),
                    13.0,
                    600.0,
                    CLAY,
                ))
                .child(
                    label(
                        state.machine_add_detail.as_deref().unwrap_or(""),
                        12.5,
                        450.0,
                        TEXT,
                    )
                    .wrap_anywhere(),
                ),
        );
    }
    body = body.scroll_bar_styled(overlay_bar());
    let foot = rune::row()
        .key("machine-form-foot")
        .w_full()
        .justify_end()
        .padding(14.0)
        .pl(20.0)
        .pr(20.0)
        .pb(18.0)
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT))
        .child(mini_button(
            "machine-form-submit",
            shared_word(
                if busy {
                    "gui.machine.adding"
                } else {
                    "gui.machine.add_do"
                },
                if busy {
                    "Reaching the machine"
                } else {
                    "Reach it once and register"
                },
            )
            .as_str(),
            true,
            false,
            ready && !busy,
            State::submit_machine,
        ));
    col()
        .key("machine-form")
        .role("dialog")
        .label(shared_word("gui.machine.register", "Register a machine").as_str())
        .modal(true, State::close_machine_form)
        .w(width)
        .h(height)
        .radius(16.0)
        .clip_rounded(16.0)
        .fill(color(SURFACE))
        .box_shadows_slice(&modal_shadow(light_mode()))
        .border_sides([1.0; 4], color(RULE))
        .child(header)
        .child(body)
        .child(foot)
}

struct MachineConnectChoice {
    key: String,
    preset: PresetChoice,
    off: String,
    taken: bool,
    pending: bool,
}

fn machine_connect_choices(state: &State, machine: &str) -> Vec<MachineConnectChoice> {
    let mut choices = Vec::new();
    let Some(presets) = &state.subagent_presets else {
        return choices;
    };
    for preset in presets {
        let taken = preset.on_machines.iter().any(|id| id == machine);
        let offs: Vec<&crate::protocol::PresetOffEntry> = preset
            .off_on_machines
            .iter()
            .filter(|entry| entry.machine == machine)
            .collect();
        for entry in &offs {
            let pending = state.preset_busy.as_deref() == Some(entry.name.as_str())
                || state.agent_busy.as_deref() == Some(entry.name.as_str());
            choices.push(MachineConnectChoice {
                key: format!("{}::{}", preset.preset, entry.name),
                preset: preset.clone(),
                off: entry.name.clone(),
                taken: false,
                pending,
            });
        }
        if taken || offs.is_empty() {
            let pending = state.preset_busy.as_deref()
                == Some(format!("{}@{machine}", preset.preset).as_str());
            choices.push(MachineConnectChoice {
                key: preset.preset.clone(),
                preset: preset.clone(),
                off: String::new(),
                taken,
                pending,
            });
        }
    }
    choices
}

fn machine_connect_label(choice: &MachineConnectChoice) -> String {
    let name = if choice.preset.name.is_empty() {
        choice.preset.preset.clone()
    } else {
        choice.preset.name.clone()
    };
    if choice.taken {
        return hub_fill(
            "gui.machine.preset_on_machine",
            "{name} (already connected on this machine)",
            &[("name", &name)],
        );
    }
    if choice.pending {
        let shown = if choice.off.is_empty() {
            name.clone()
        } else {
            choice.off.clone()
        };
        return hub_fill(
            "gui.machine.preset_connecting",
            "{name} (being connected on this machine right now)",
            &[("name", &shown)],
        );
    }
    if !choice.off.is_empty() {
        return hub_fill(
            "gui.machine.preset_off_entry",
            "{name} (connected on this machine as {entry}, switched off)",
            &[("name", &name), ("entry", &choice.off)],
        );
    }
    if choice.preset.connected_here {
        return hub_fill(
            "gui.machine.preset_connected_here",
            "{name} (connected on this computer; this adds one on the machine)",
            &[("name", &name)],
        );
    }
    name
}

pub(super) fn machine_connect_drawer(state: &State, machine: &MachineRow, layout: Layout) -> El {
    let width = drawer_width(layout);
    let height = drawer_height(layout);
    let id = machine.id.clone();
    let name = if machine.name.is_empty() {
        machine.id.clone()
    } else {
        machine.name.clone()
    };
    let title = hub_fill(
        "gui.machine.connect_title",
        "Connect an agent on {name}",
        &[("name", &name)],
    );
    let busy = state.machine_connect_busy();
    let late = busy && state.machine_connect_late;
    let stopped = if busy {
        None
    } else {
        state.machine_connect_stopped
    };
    let failed = if busy || stopped.is_some() {
        None
    } else {
        state.machine_connect_failed.as_deref()
    };
    let cancelling = state.machine_connect_cancelling;
    let waited = state.machine_connect_elapsed();
    let choices = machine_connect_choices(state, id.as_str());
    let pickable: Vec<&MachineConnectChoice> = choices
        .iter()
        .filter(|choice| !choice.taken && !choice.pending)
        .collect();
    let chosen = state
        .machine_connect_preset
        .as_deref()
        .and_then(|key| pickable.iter().find(|choice| choice.key == key).copied())
        .or_else(|| pickable.first().copied());
    let head_bad = !busy
        && (failed.is_some()
            || stopped.is_some_and(MachineConnectStopped::unsure)
            || state.presets_failed.is_some());
    let sub = if busy {
        let (key, fallback) = if late {
            (
                "gui.machine.connect_late_for",
                "Too late to cancel; waiting for it to finish, {s}s so far",
            )
        } else {
            (
                "gui.machine.connecting_for",
                "Starting it on the machine, {s}s so far",
            )
        };
        hub_fill(key, fallback, &[("s", &waited.to_string())])
    } else if let Some(stopped) = stopped {
        let fallback = match stopped {
            MachineConnectStopped::Cancelled => "Cancelled",
            MachineConnectStopped::Timeout => "No answer",
            MachineConnectStopped::Missed => "Not stopped",
            MachineConnectStopped::Unconfirmed => "Cancel not confirmed",
        };
        shared_word(stopped.head_key(), fallback)
    } else if failed.is_some() || state.presets_failed.is_some() {
        shared_word("gui.machine.connect_bad", "Not connected")
    } else if chosen.is_some_and(|choice| !choice.off.is_empty()) {
        shared_word(
            "gui.machine.reconnect_hint",
            "The entry is switched back on: it is started there once first, as proof.",
        )
    } else {
        shared_word(
            "gui.machine.connect_hint",
            "It is started there once first, as proof, and written only when it answers.",
        )
    };
    let header = rune::row()
        .w_full()
        .center_y()
        .gap(12.0)
        .padding(20.0)
        .pb(0.0)
        .pr(16.0)
        .child(machine_tile(46.0, "machine-connect-tile".into(), false))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(mono_label(title.as_str(), 16.0, 600.0, TEXT).truncate())
                .child(
                    label(
                        sub.as_str(),
                        12.0,
                        450.0,
                        if head_bad { CLAY } else { FAINT },
                    )
                    .wrap_anywhere(),
                ),
        )
        .child(icon_square(
            "machine-connect-close",
            &icons::CLOSE,
            shared_word("gui.close", "Close").as_str(),
            true,
            State::close_machine_connect,
        ));
    let mut body = col()
        .key("machine-connect-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .padding(18.0)
        .pt(14.0)
        .pl(20.0)
        .pr(20.0)
        .gap(14.0);
    if busy {
        for choice in choices.iter().filter(|choice| choice.pending) {
            body = body.child(
                label(machine_connect_label(choice).as_str(), 12.5, 450.0, MUTED)
                    .key(format!("machine-connect-pending-{}", choice.key))
                    .wrap_anywhere(),
            );
        }
        let (key, fallback) = if late {
            (
                "gui.machine.connect_late_hint",
                "There was nothing left to stop: it had already answered, or had not started yet, so it may still be written. This form says how it ends.",
            )
        } else {
            (
                "gui.machine.connecting_hint",
                "The node on the machine starts it, then it has to answer one test message: a few seconds to a minute as a rule, ten minutes at most. Cancel asks it to stop, and this form says whether anything was written.",
            )
        };
        body = body
            .child(label(shared_word(key, fallback).as_str(), 12.5, 450.0, MUTED).wrap_anywhere());
    } else if state.subagent_presets.is_none()
        && !state.presets_busy
        && state.presets_failed.is_none()
    {
        body = body.child(label(
            shared_word("gui.machine.presets_loading", "Reading the agents").as_str(),
            12.5,
            450.0,
            MUTED,
        ));
    } else if state.subagent_presets.is_none() && state.presets_busy {
        body = body.child(
            rune::row()
                .gap(8.0)
                .center_y()
                .child(spinner(13.0, GOLD))
                .child(label(
                    shared_word("gui.machine.presets_loading", "Reading the agents").as_str(),
                    12.5,
                    450.0,
                    MUTED,
                )),
        );
    } else if let Some(presets_failed) = &state.presets_failed {
        body = body.child(
            col()
                .key("machine-connect-failed")
                .w_full()
                .gap(3.0)
                .padding(12.0)
                .radius(10.0)
                .fill(color(GOLD).alpha(0.05))
                .border_sides([1.0; 4], color(GOLD).alpha(0.28))
                .child(label(presets_failed.as_str(), 12.5, 450.0, TEXT).wrap_anywhere()),
        );
    } else if pickable.is_empty() {
        let (key, fallback) = if choices.iter().any(|choice| choice.pending) {
            (
                "gui.machine.presets_pending",
                "Something is still being connected on this machine; the choices come back when it ends.",
            )
        } else {
            (
                "gui.machine.presets_none",
                "Nothing to connect: every agent that can run on a machine is already connected on this one.",
            )
        };
        body = body
            .child(label(shared_word(key, fallback).as_str(), 12.5, 450.0, MUTED).wrap_anywhere());
    } else {
        let preset_label = shared_word("gui.machine.f_preset", "Agent");
        let mut options = col()
            .key("machine-connect-options")
            .w_full()
            .max_h(190.0)
            .scroll(ScrollSpec::default())
            .gap(4.0);
        for choice in &choices {
            let label_text = machine_connect_label(choice);
            let enabled = !choice.taken && !choice.pending;
            let selected = chosen.is_some_and(|pick| pick.key == choice.key);
            let key = choice.key.clone();
            let control = rune::row()
                .key(format!("machine-connect-option-{}", choice.key))
                .role("button")
                .label(label_text.as_str())
                .checked(selected)
                .focusable(enabled)
                .disabled(!enabled)
                .w_full()
                .min_h(30.0)
                .px(9.0)
                .center_y()
                .radius(CTL_R)
                .fill(color(if selected { SELECTED } else { PAPER }))
                .border_sides([1.0; 4], color(if selected { GOLD } else { RULE }))
                .hover_fill(color(WASH))
                .child(
                    label(
                        label_text.as_str(),
                        12.5,
                        if selected { 550.0 } else { 450.0 },
                        if enabled { TEXT } else { FAINT },
                    )
                    .wrap_anywhere(),
                );
            options = options.child(if enabled {
                control.on_press(move |s: &mut State| s.select_machine_preset(&key))
            } else {
                control
            });
        }
        body = body.child(
            col()
                .key("machine-field-preset")
                .w_full()
                .gap(6.0)
                .child(label(preset_label.as_str(), 12.0, 450.0, MUTED))
                .child(options),
        );
        if let Some(choice) = chosen {
            if !choice.preset.description.is_empty() {
                body = body.child(
                    label(choice.preset.description.as_str(), 12.5, 450.0, MUTED).wrap_anywhere(),
                );
            }
            if choice.off.is_empty() {
                let cwd_label =
                    shared_word("gui.machine.remote_cwd", "Working directory on the machine");
                let input = text_input(
                    &state.machine_connect_cwd,
                    TextStyle::new(12.5, 450.0).mono().lh(18.0),
                )
                .key("machine-connect-cwd")
                .label(cwd_label.clone())
                .single_line()
                .w_full()
                .h(34.0)
                .px(10.0)
                .radius(CTL_R)
                .fill(color(PAPER))
                .border_sides([1.0; 4], color(RULE))
                .color(color(TEXT))
                .placeholder("~/raven-work", color(FAINT))
                .on_edit(|s: &mut State| s.edit_machine_cwd());
                body = body.child(
                    col()
                        .key("machine-field-cwd")
                        .w_full()
                        .gap(6.0)
                        .child(label(cwd_label.as_str(), 12.0, 450.0, MUTED))
                        .child(input),
                );
            }
            body = body.child(
                label(
                    shared_word(
                        "gui.machine.next_body",
                        "Connect an agent that runs on this machine. The agent itself has to be installed and signed in there; Raven's node only starts it.",
                    )
                    .as_str(),
                    12.5,
                    450.0,
                    MUTED,
                )
                .wrap_anywhere(),
            );
        }
    }
    if let Some(detail) = failed {
        body = body.child(
            col()
                .key("machine-connect-refusal")
                .w_full()
                .gap(3.0)
                .padding(12.0)
                .radius(10.0)
                .fill(color(CLAY).alpha(0.04))
                .border_sides([1.0; 4], color(CLAY).alpha(0.24))
                .child(label(
                    shared_word("gui.machine.connect_bad", "Not connected").as_str(),
                    12.5,
                    600.0,
                    CLAY,
                ))
                .child(label(detail, 12.5, 450.0, TEXT).wrap_anywhere()),
        );
    }
    if let Some(stopped) = stopped {
        let fallback_head = match stopped {
            MachineConnectStopped::Cancelled => "Cancelled",
            MachineConnectStopped::Timeout => "No answer",
            MachineConnectStopped::Missed => "Not stopped",
            MachineConnectStopped::Unconfirmed => "Cancel not confirmed",
        };
        let fallback_said = match stopped {
            MachineConnectStopped::Cancelled => {
                "Cancelled; nothing was written. It can be connected again."
            }
            MachineConnectStopped::Timeout => {
                "No answer in ten minutes, so the form asked the run to stop. See the Agents page for whether it connected; if not, connect again."
            }
            MachineConnectStopped::Missed => {
                "It was past the point where it could be cancelled, so it may have been written. See the Agents page for whether it connected; if not, connect again."
            }
            MachineConnectStopped::Unconfirmed => {
                "The stop gave no answer, so it may still be written. See the Agents page for whether it connected; if not, connect again."
            }
        };
        let head = shared_word(stopped.head_key(), fallback_head);
        let said = shared_word(stopped.said_key(), fallback_said);
        let ink = if stopped.unsure() { GOLD } else { MUTED };
        body = body.child(
            col()
                .key("machine-connect-stopped")
                .w_full()
                .gap(3.0)
                .padding(12.0)
                .radius(10.0)
                .fill(color(ink).alpha(0.05))
                .border_sides([1.0; 4], color(ink).alpha(0.24))
                .child(label(head.as_str(), 12.5, 600.0, ink))
                .child(label(said.as_str(), 12.5, 450.0, TEXT).wrap_anywhere()),
        );
    }
    body = body.scroll_bar_styled(overlay_bar());
    let go_label = if busy {
        shared_word("gui.machine.connecting", "Starting it on the machine")
    } else if chosen.is_some_and(|choice| !choice.off.is_empty()) {
        shared_word("gui.machine.reconnect_do", "Reconnect")
    } else {
        shared_word("gui.machine.connect_do", "Connect")
    };
    let can_go = chosen.is_some() && !busy;
    let machine_id = id.clone();
    let pick = chosen.map(|choice| (choice.preset.preset.clone(), choice.off.clone()));
    let cwd = state.machine_connect_cwd.text.trim().to_owned();
    let mut foot = rune::row()
        .key("machine-connect-foot")
        .w_full()
        .justify_end()
        .gap(8.0)
        .padding(14.0)
        .pl(20.0)
        .pr(20.0)
        .pb(18.0)
        .border_sides([1.0, 0.0, 0.0, 0.0], color(LINE_SOFT));
    if busy && !late {
        let cancel_label = if cancelling {
            shared_word("gui.machine.cancelling", "Stopping")
        } else {
            shared_word("gui.cancel", "Cancel")
        };
        foot = foot.child(mini_button_busy(
            "machine-connect-cancel",
            cancel_label.as_str(),
            false,
            true,
            !cancelling,
            cancelling,
            State::cancel_machine_connect,
        ));
    }
    foot = foot.child(mini_button_busy(
        "machine-connect-do",
        go_label.as_str(),
        true,
        false,
        can_go,
        busy,
        move |s: &mut State| {
            let Some((preset, off)) = pick.clone() else {
                return;
            };
            if !off.is_empty() {
                s.reconnect_preset_on_machine(&machine_id, &off);
            } else {
                s.connect_preset_with_cwd(&machine_id, &preset, &cwd);
            }
        },
    ));
    col()
        .key("machine-connect")
        .role("dialog")
        .label(title.as_str())
        .modal(true, State::close_machine_connect)
        .w(width)
        .h(height)
        .radius(16.0)
        .clip_rounded(16.0)
        .fill(color(PANEL))
        .box_shadows_slice(&modal_shadow(light_mode()))
        .border_sides([1.0; 4], color(RULE))
        .child(header)
        .child(body)
        .child(foot)
}

fn machine_add_sub(reason: &str) -> String {
    let known = matches!(
        reason,
        "unreachable"
            | "login"
            | "prompt"
            | "hostkey"
            | "timeout"
            | "nossh"
            | "platform"
            | "duplicate"
            | "invalid"
            | "registry"
    );
    if known {
        if let Some(text) = crate::i18n::shared(&format!("gui.machine.why_{reason}")) {
            return text;
        }
    }
    shared_word("gui.machine.add_bad", "Not registered")
}

#[cfg(test)]
mod machine_add_tests {
    use super::machine_add_sub;

    #[test]
    fn a_register_refusal_names_its_reason_or_says_not_registered() {
        crate::i18n::set_language("en");
        assert_eq!(
            machine_add_sub("login"),
            "The machine refused the login. With a key: check the user name and the private key path, and that the key's public half is on the machine. With a password: check it, and that the machine accepts password logins at all."
        );
        assert_eq!(machine_add_sub(""), "Not registered");
        assert_eq!(machine_add_sub("surprise"), "Not registered");
    }
}
