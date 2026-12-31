//! Workspace change rows and their diff view, including the launcher the
//! workspace shows before a view has been picked.

use super::*;

/// lists them.
pub(super) fn workspace_changes(state: &State, list_h: f32) -> El {
    let mut list = col()
        .key("workspace-changes")
        .w_full()
        .max_h(list_h)
        .scroll(ScrollSpec::default())
        .gap(2.0);
    if state.desk_changes.is_empty() {
        return list.child(label(
            shared_word("gui.ws.no_changes", "No changes this turn").as_str(),
            12.0,
            450.0,
            MUTED,
        ));
    }
    // The changes of the turn being read come first, and the ones of the
    // turns before it follow, the way the web client groups them.
    let now: Vec<&DeskChange> = state
        .desk_changes
        .iter()
        .filter(|change| change.turn == state.turn_index)
        .collect();
    let earlier: Vec<&DeskChange> = state
        .desk_changes
        .iter()
        .filter(|change| change.turn != state.turn_index)
        .collect();
    if !now.is_empty() {
        list = list.child(
            label(
                shared_word("gui.ws.turn_now", "This turn").as_str(),
                11.5,
                650.0,
                GOLD,
            )
            .key("workspace-changes-now"),
        );
        for change in now {
            list = list.child(workspace_change_row(change, state));
            if state.workspace_change_menu.as_deref() == Some(change.path.as_str()) {
                list = list.child(workspace_change_actions(&change.path));
            }
        }
    }
    if !earlier.is_empty() {
        list = list.child(
            label(
                shared_word("gui.ws.turn_earlier", "Earlier").as_str(),
                11.5,
                650.0,
                MUTED,
            )
            .key("workspace-changes-earlier"),
        );
        for change in earlier {
            list = list.child(workspace_change_row(change, state));
            if state.workspace_change_menu.as_deref() == Some(change.path.as_str()) {
                list = list.child(workspace_change_actions(&change.path));
            }
        }
    }
    list
}

/// One changed file: the mark of its kind, its path, and the lines it added
/// and removed.
pub(super) fn workspace_change_row(change: &DeskChange, state: &State) -> El {
    let path = change.path.clone();
    let selected = state.workspace_change.as_deref() == Some(path.as_str());
    row()
        .key(format!("workspace-change-{path}"))
        .role("button")
        .label(path.as_str())
        .w_full()
        .center_y()
        .gap(8.0)
        .px(8.0)
        .py(6.0)
        .radius(6.0)
        .fill(if selected {
            color(SELECTED)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(
            label(change_glyph(change.kind.as_str()), 11.0, 650.0, GOLD).help(
                crate::i18n::localize(change_mark(change.kind.as_str()).1.into()),
            ),
        )
        .child(
            mono_label(path.as_str(), 12.0, 500.0, TEXT)
                .grow(1.0)
                .truncate(),
        )
        .child(label(
            format!("+{} -{}", change.added, change.deleted),
            11.0,
            450.0,
            MUTED,
        ))
        .child({
            let menu_path = path.clone();
            let actions_label = shared_word("gui.ws.actions", "File actions");
            row()
                .key(format!("workspace-change-actions-{path}"))
                .role("button")
                .label(actions_label.clone())
                .help(actions_label)
                .focusable(true)
                .has_popup(rune::HasPopup::Menu)
                .expanded(state.workspace_change_menu.as_deref() == Some(path.as_str()))
                .size(24.0, 24.0)
                .center()
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(glyph(&icons::MORE, 13.0, MUTED))
                .on_press(move |s: &mut State| {
                    s.toggle_workspace_change_menu(&menu_path);
                })
        })
        .on_press(move |s: &mut State| {
            s.workspace_open_change(&path);
        })
}

/// The mark a change wears, and what it says: the four kinds of change
/// the web client tells apart.
pub(super) fn change_mark(kind: &str) -> (&'static str, &'static str) {
    match kind {
        "delete" => ("D", "Deleted"),
        "add" => ("A", "New file"),
        "write" => ("W", "Whole file written"),
        _ => ("M", "Edited in place"),
    }
}

/// The mark a change wears.
pub(super) fn change_glyph(kind: &str) -> &'static str {
    change_mark(kind).0
}

/// The diff of the change the reader picked.
pub(super) fn workspace_change_view(state: &State) -> El {
    let Some(path) = state.workspace_change.clone() else {
        return col().w_full().grow(1.0).center().child(
            label("Select a change to read its diff.", 13.0, 500.0, MUTED)
                .key("workspace-change-prompt"),
        );
    };
    let Some(change) = state.desk_changes.iter().find(|change| change.path == path) else {
        return col().w_full().grow(1.0).center().child(
            label("This change is not in the record.", 13.0, 500.0, MUTED)
                .key("workspace-change-missing"),
        );
    };
    col()
        .w_full()
        .grow(1.0)
        .min_w(0.0)
        .gap(6.0)
        .child(change_header(state, path.as_str()))
        .child(
            col()
                .key("workspace-diff")
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .scroll(ScrollSpec::default())
                .child(structured_diff(
                    state,
                    &change.hunks,
                    &change.diff,
                    400,
                    &format!("change:{}", change.path),
                    true,
                )),
        )
}

/// The header of a change: the path it sits at, and the actions that act
/// on it.
pub(super) fn change_header(state: &State, path: &str) -> El {
    let copy = path.to_owned();
    let reveal = path.to_owned();
    let open = path.to_owned();
    let show = path.to_owned();
    let apps = state.open_with_apps();
    let open_label = open_title(state, path);
    // The path takes a line of its own: the actions are wide, and a row that
    // held both pushed the last of them off the pane, out of reach.
    col()
        .key("workspace-change-header")
        .w_full()
        .gap(6.0)
        .child(mono_label(path, 12.5, 600.0, TEXT).w_full().truncate())
        .child(
            row()
                .w_full()
                .gap(8.0)
                .flex_wrap()
                .center_y()
                .child(button_tx(
                    "workspace-change-copy",
                    shared_word("gui.ws.copy_path_do", "Copy path").as_str(),
                    false,
                    state.can_switch(),
                    move |s: &mut State, tx: &mut rune::Tx| s.copy_path(&copy, tx),
                ))
                .child(button(
                    "workspace-change-reveal",
                    reveal_label(&state.host_platform).as_str(),
                    false,
                    state.can_switch(),
                    move |s: &mut State| s.reveal_file(reveal.clone()),
                ))
                .child(button(
                    "workspace-change-open",
                    open_label.as_str(),
                    false,
                    state.can_switch(),
                    move |s: &mut State| s.open_file(open.clone()),
                ))
                .child(caption_button(
                    "workspace-change-file",
                    "Show file",
                    true,
                    move |s: &mut State| s.workspace_show_file(&show),
                ))
                .child(if apps.is_empty() {
                    col()
                } else {
                    caption_button(
                        "workspace-change-open-with",
                        shared_word("gui.ws.open_with_pick", "Choose another app").as_str(),
                        true,
                        State::toggle_open_with_menu,
                    )
                }),
        )
}

/// The launcher the workspace shows before the reader has picked a view: the
/// two entries the web client offers first, each with what it holds.
pub(super) fn workspace_launch() -> El {
    let cards: [(&str, &str, &str, &'static Icon, fn(&mut State)); 2] = [
        (
            "workspace-launch-changes",
            "gui.ws.changes",
            "gui.ws.sub.changes",
            &icons::DIFF,
            |s| s.workspace_show_tab("changes"),
        ),
        (
            "workspace-launch-browser",
            "gui.ws.browser",
            "gui.ws.sub.browser",
            &icons::BROWSER,
            State::open_browser,
        ),
    ];
    let mut panel = col()
        .key("workspace-launch")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .padding(14.0)
        .gap(10.0)
        .fill(color(BASE));
    for (key, title_key, sub_key, icon, action) in cards {
        let title_fallback = match title_key {
            "gui.ws.changes" => "Diff",
            _ => "Browser",
        };
        let sub_fallback = match sub_key {
            "gui.ws.sub.changes" => "Files it wrote, with line diffs",
            _ => "Pages and searches it went through",
        };
        let title = shared_word(title_key, title_fallback);
        let sub = shared_word(sub_key, sub_fallback);
        panel = panel.child(
            row()
                .key(key)
                .role("button")
                .label(title.clone())
                .focusable(true)
                .press_on_return()
                .w_full()
                .padding(14.0)
                .gap(10.0)
                .center_y()
                .radius(12.0)
                .fill(color(PAPER))
                .border_sides([1.0; 4], color(RULE))
                .hover_fill(color(WASH))
                .child(glyph(icon, 20.0, GOLD))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .gap(2.0)
                        .child(label(title.as_str(), 14.0, 600.0, TEXT))
                        .child(label(sub.as_str(), 12.0, 450.0, MUTED).wrap_anywhere()),
                )
                .on_press(action),
        );
    }
    panel
}

/// The actions a change row offers: open the file as it stands, or copy the
/// path it names.
pub(super) fn workspace_change_actions(path: &str) -> El {
    let open = path.to_owned();
    let copy = path.to_owned();
    let open_label = shared_word("gui.ws.open", "Open");
    let copy_label = shared_word("gui.ws.copy_path_do", "Copy path");
    col()
        .key(format!("workspace-change-menu-{path}"))
        .role("menu")
        .w_full()
        .padding(4.0)
        .gap(1.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            row()
                .key(format!("workspace-change-open-file-{path}"))
                .role("menuitem")
                .label(open_label.as_str())
                .focusable(true)
                .w_full()
                .h(28.0)
                .px(9.0)
                .center_y()
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(label(open_label.as_str(), 12.0, 450.0, TEXT))
                .on_press(move |s: &mut State| {
                    s.close_workspace_change_menu();
                    s.workspace_show_file(&open);
                }),
        )
        .child(
            row()
                .key(format!("workspace-change-copy-path-{path}"))
                .role("menuitem")
                .label(copy_label.as_str())
                .focusable(true)
                .w_full()
                .h(28.0)
                .px(9.0)
                .center_y()
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(label(copy_label.as_str(), 12.0, 450.0, TEXT))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    s.close_workspace_change_menu();
                    s.copy_path(&copy, tx);
                }),
        )
}
