//! Keyboard, focus, hover and touch interaction tests for the Rune view.

use crate::app::{ComposerAttachment, SkillsView, State};
use rune::{
    Env, Key, KeyEvent, Mods, Runtime, TextEdit, TextStyle, TouchPhase, col, el, text_input,
};

fn key(key: Key) -> KeyEvent {
    KeyEvent {
        key,
        mods: Mods::default(),
    }
}

fn settle(rt: &mut Runtime<State>) {
    for _ in 0..45 {
        rt.frame(1.0 / 60.0);
    }
}

fn runtime(state: State) -> Runtime<State> {
    crate::i18n::set_language("en");
    let mut rt = Runtime::new(
        state,
        crate::view::build,
        (1060.0, 730.0),
        Env::new(true, 1.0),
    );
    rt.on_key = Some(crate::global_key);
    rt.frame(0.0);
    rt
}

fn with_file_attachment() -> State {
    let mut state = State::default();
    state.demo();
    state.attachments.push(ComposerAttachment {
        name: "notes.md".into(),
        path: "/work/raven/notes.md".into(),
        uploading: false,
        size: Some(42),
    });
    state
}

fn opacity(rt: &Runtime<State>, key: &str) -> f32 {
    rt.elements()
        .into_iter()
        .find(|element| !element.exiting && element.key.as_deref() == Some(key))
        .map(|element| element.opacity)
        .unwrap_or_else(|| panic!("the tree has no {key}"))
}

fn rect(rt: &Runtime<State>, key: &str) -> [f32; 4] {
    rt.elements()
        .into_iter()
        .find(|element| !element.exiting && element.key.as_deref() == Some(key))
        .map(|element| element.rect)
        .unwrap_or_else(|| panic!("the tree has no {key}"))
}

fn focused(rt: &Runtime<State>, key: &str) -> bool {
    rt.elements()
        .iter()
        .any(|element| element.focused && element.key.as_deref() == Some(key))
}

#[test]
fn attachment_remove_buttons_wait_for_hover_or_focus_and_activate() {
    let mut rt = runtime(with_file_attachment());
    settle(&mut rt);
    assert!(opacity(&rt, "attach-remove-0") < 0.01);
    assert!(opacity(&rt, "attach-remove-1") < 0.01);
    assert!(opacity(&rt, "attach-file-icon-1") > 0.99);
    assert!(
        rt.elements()
            .iter()
            .any(|element| element.key.as_deref() == Some("attach-remove-0") && element.focusable)
    );

    let [x, y, w, h] = rect(&rt, "attach-picture-0");
    rt.pointer_move(x + w * 0.5, y + h * 0.5);
    settle(&mut rt);
    assert!(opacity(&rt, "attach-remove-0") > 0.99);
    assert!(opacity(&rt, "attach-remove-1") < 0.01);

    rt.pointer_move(4.0, 4.0);
    settle(&mut rt);
    assert!(opacity(&rt, "attach-remove-0") < 0.01);

    let [x, y, _w, h] = rect(&rt, "attach-file-1");
    rt.pointer_move(x + 8.0, y + h * 0.5);
    settle(&mut rt);
    assert!(opacity(&rt, "attach-remove-1") > 0.99);
    assert!(opacity(&rt, "attach-file-icon-1") < 0.01);

    rt.pointer_move(4.0, 4.0);
    settle(&mut rt);
    assert!(opacity(&rt, "attach-remove-1") < 0.01);
    assert!(opacity(&rt, "attach-file-icon-1") > 0.99);

    rt.update(|_, tx| tx.focus("attach-remove-1", true));
    settle(&mut rt);
    assert!(focused(&rt, "attach-remove-1"));
    assert!(opacity(&rt, "attach-remove-1") > 0.99);
    assert!(opacity(&rt, "attach-file-icon-1") < 0.01);

    rt.update(|_, tx| tx.focus("attach-remove-0", true));
    settle(&mut rt);
    assert!(focused(&rt, "attach-remove-0"));
    assert!(
        rt.elements()
            .iter()
            .any(|element| element.key.as_deref() == Some("attach-remove-0")
                && element.focus_visible)
    );
    assert!(opacity(&rt, "attach-remove-0") > 0.99);
    assert!(opacity(&rt, "attach-remove-1") < 0.01);
    assert!(opacity(&rt, "attach-file-icon-1") > 0.99);

    rt.key(key(Key::Enter));
    settle(&mut rt);
    assert_eq!(rt.state.attachments.len(), 1);
    assert_eq!(rt.state.attachments[0].name, "notes.md");
    assert!(
        rt.elements()
            .iter()
            .filter(|element| !element.exiting)
            .all(|element| element.key.as_deref() != Some("attach-picture-0"))
    );
}

#[test]
fn touch_reveals_attachment_remove_buttons() {
    let mut rt = runtime(with_file_attachment());
    settle(&mut rt);
    rt.set_touch_controls(true);
    rt.frame(0.0);
    settle(&mut rt);
    assert!(rt.touch_controls());
    assert!(opacity(&rt, "attach-remove-0") > 0.99);
    assert!(opacity(&rt, "attach-remove-1") > 0.99);
    assert!(opacity(&rt, "attach-file-icon-1") < 0.01);

    let [x, y, w, h] = rect(&rt, "attach-remove-1");
    let (cx, cy) = (x + w * 0.5, y + h * 0.5);
    rt.touch(1, TouchPhase::Started, cx, cy, 0.0);
    rt.touch(1, TouchPhase::Ended, cx, cy, 0.02);
    rt.frame(0.0);
    settle(&mut rt);
    assert_eq!(rt.state.attachments.len(), 1);
    assert_eq!(rt.state.attachments[0].name, "release-shot.png");
}

#[test]
fn window_enter_and_space_release_activate_focused_controls() {
    let mut state = State::default();
    state.demo();
    let mut rt = runtime(state);

    rt.update(|_, tx| tx.focus("plus-toggle", true));
    settle(&mut rt);
    assert!(focused(&rt, "plus-toggle"));
    rt.key(key(Key::Enter));
    settle(&mut rt);
    assert!(rt.state.plus_menu_open);
    rt.key(key(Key::Enter));
    settle(&mut rt);
    assert!(!rt.state.plus_menu_open);

    rt.update(|_, tx| tx.focus("knowledge-toggle", true));
    settle(&mut rt);
    assert!(!rt.state.knowledge_menu_open);
    rt.key(key(Key::Text(" ".into())));
    settle(&mut rt);
    assert!(!rt.state.knowledge_menu_open);
    assert!(rt.key_up(key(Key::Text(" ".into()))));
    settle(&mut rt);
    assert!(rt.state.knowledge_menu_open);
}

#[test]
fn window_enter_opens_a_focused_combobox() {
    let mut state = State::default();
    state.demo();
    state.open_skills();
    state.set_skills_view(SkillsView::Hub);
    let mut rt = runtime(state);
    settle(&mut rt);
    rt.update(|_, tx| tx.focus("hub-sort", true));
    settle(&mut rt);
    assert!(focused(&rt, "hub-sort"));
    rt.key(key(Key::Enter));
    settle(&mut rt);
    assert!(rt.state.hub_sort_open);
}

#[test]
fn window_enter_leaves_text_fields_and_ime_to_the_field() {
    let mut state = State::default();
    state.demo();
    state.begin_rename();
    state.rename = TextEdit::new("Release notes");
    let mut rt = runtime(state);
    settle(&mut rt);
    rt.update(|_, tx| tx.focus("title-rename", true));
    settle(&mut rt);
    assert!(focused(&rt, "title-rename"));
    rt.key(key(Key::Enter));
    settle(&mut rt);
    assert!(rt.state.renaming.is_none());
    assert_eq!(
        rt.state
            .selected
            .as_ref()
            .map(|session| session.title.as_str()),
        Some("Release notes")
    );

    let mut state = State::default();
    state.demo();
    state.begin_rename();
    state.rename = TextEdit::new("ni");
    let mut rt = runtime(state);
    settle(&mut rt);
    rt.update(|_, tx| tx.focus("title-rename", true));
    settle(&mut rt);
    rt.ime(rune::Ime::Preedit("ni".into(), None, vec![]));
    rt.frame(0.0);
    rt.key(key(Key::Enter));
    settle(&mut rt);
    assert!(rt.state.renaming.is_some());
}

#[derive(Default)]
struct SharedEnter {
    field: TextEdit,
    area: TextEdit,
    pressed: Vec<&'static str>,
    submitted: usize,
    area_submitted: usize,
}

fn shared_enter_view(state: &SharedEnter, cx: &mut rune::Cx<SharedEnter>) -> rune::El {
    cx.press_on_return();
    cx.press_on_space_release();
    let button_label = "Button";
    let plain_label = "Plain";
    let field_label = "Field";
    let area_label = "Area";
    let default_label = "OK";
    col()
        .key("root")
        .size(360.0, 280.0)
        .child(
            el().key("button")
                .role("button")
                .label(button_label)
                .size(80.0, 30.0)
                .focusable(true)
                .on_press(|s: &mut SharedEnter| s.pressed.push("button")),
        )
        .child(
            el().key("plain")
                .role("button")
                .label(plain_label)
                .size(80.0, 30.0)
                .focusable(true),
        )
        .child(
            text_input(&state.field, TextStyle::new(14.0, 400.0))
                .key("field")
                .label(field_label)
                .single_line()
                .size(160.0, 30.0)
                .on_edit(|s: &mut SharedEnter| &mut s.field)
                .on_submit(|s: &mut SharedEnter, _| s.submitted += 1),
        )
        .child(
            text_input(&state.area, TextStyle::new(14.0, 400.0))
                .key("area")
                .label(area_label)
                .return_inserts_newline(true)
                .size(160.0, 60.0)
                .on_edit(|s: &mut SharedEnter| &mut s.area)
                .on_submit(|s: &mut SharedEnter, _| s.area_submitted += 1),
        )
        .child(
            el().key("default")
                .role("button")
                .label(default_label)
                .size(80.0, 30.0)
                .focusable(true)
                .default_button()
                .on_press(|s: &mut SharedEnter| s.pressed.push("default")),
        )
}

#[test]
fn window_enter_keeps_default_button_space_and_ime_semantics() {
    let mut rt = Runtime::new(
        SharedEnter::default(),
        shared_enter_view,
        (360.0, 280.0),
        Env::new(true, 1.0),
    );
    rt.frame(0.0);

    rt.update(|_, tx| tx.focus("button", true));
    rt.frame(0.0);
    rt.key(key(Key::Enter));
    rt.frame(0.0);
    assert_eq!(rt.state.pressed, ["button"]);

    rt.key(key(Key::Text(" ".into())));
    rt.frame(0.0);
    assert_eq!(rt.state.pressed, ["button"]);
    assert!(rt.key_up(key(Key::Text(" ".into()))));
    rt.frame(0.0);
    assert_eq!(rt.state.pressed, ["button", "button"]);

    rt.update(|_, tx| tx.focus("plain", true));
    rt.frame(0.0);
    rt.key(key(Key::Enter));
    rt.frame(0.0);
    assert_eq!(rt.state.pressed, ["button", "button", "default"]);

    rt.update(|_, tx| tx.focus("field", true));
    rt.frame(0.0);
    rt.key(key(Key::Enter));
    rt.frame(0.0);
    assert_eq!(rt.state.submitted, 1);
    assert_eq!(rt.state.pressed.len(), 3);

    rt.update(|_, tx| tx.focus("area", true));
    rt.frame(0.0);
    rt.key(key(Key::Enter));
    rt.frame(0.0);
    assert_eq!(rt.state.area.text, "\n");
    assert_eq!(rt.state.area_submitted, 0);
    assert_eq!(rt.state.pressed.len(), 3);

    rt.update(|s, _| s.field = TextEdit::new("ni"));
    rt.frame(0.0);
    rt.update(|_, tx| tx.focus("field", true));
    rt.frame(0.0);
    rt.ime(rune::Ime::Preedit("ni".into(), None, vec![]));
    rt.frame(0.0);
    rt.key(key(Key::Enter));
    rt.frame(0.0);
    assert_eq!(rt.state.submitted, 1);
    assert_eq!(rt.state.pressed.len(), 3);
}

#[test]
fn pressing_the_trajectory_head_focuses_details_for_escape() {
    let mut state = State::default();
    state.demo();
    state.open_trajectory();
    let mut rt = runtime(state);
    settle(&mut rt);
    let [x, y, _w, h] = rect(&rt, "trajectory-details-head");
    let (px, py) = (x + 24.0, y + h * 0.5);
    rt.pointer_down(px, py);
    rt.pointer_up(px, py);
    settle(&mut rt);
    assert!(
        rt.elements()
            .iter()
            .any(|element| element.key.as_deref() == Some("trajectory-details") && element.focused),
        "pressing the details head background did not focus the pane"
    );
    rt.key(key(Key::Escape));
    settle(&mut rt);
    assert!(!rt.state.trajectory_details_open);
    assert!(rt.state.trajectory_open);
    assert!(focused(&rt, "trajectory-waterfall"));
}

#[test]
fn the_session_row_menu_anchors_to_its_button() {
    let mut state = State::default();
    state.demo();
    let mut rt = runtime(state);
    settle(&mut rt);
    let [x, y, w, h] = rect(&rt, "session-menu-demo:plan");
    rt.pointer_down(x + w * 0.5, y + h * 0.5);
    rt.pointer_up(x + w * 0.5, y + h * 0.5);
    settle(&mut rt);
    let panel = rect(&rt, "session-menu-panel-demo:plan");
    assert!(
        panel[1] >= y + h - 1.0,
        "the menu hangs below its button: panel {panel:?}, button {x},{y},{w},{h}"
    );
    let names: Vec<String> = rt
        .elements()
        .iter()
        .filter_map(|element| element.accessible_name.clone())
        .collect();
    for wanted in ["Rename", "Unpin", "Archive", "Delete"] {
        assert!(
            names.iter().any(|name| name == wanted),
            "the menu lacks {wanted}: {names:?}"
        );
    }
    let [px, py] = {
        let [mx, my, mw, mh] = rect(&rt, "session-menu-pin-demo:plan");
        [mx + mw * 0.5, my + mh * 0.5]
    };
    rt.pointer_down(px, py);
    rt.pointer_up(px, py);
    settle(&mut rt);
    assert!(rt.state.rail_menu.is_none());
    assert!(
        rt.state
            .sessions
            .iter()
            .find(|session| session.id == "demo:plan")
            .is_some_and(|session| !session.pinned)
    );
    assert_eq!(
        rt.state.notices.last().map(|notice| notice.text.as_str()),
        Some("Unpinned")
    );
    assert!(
        rt.elements()
            .iter()
            .all(|element| element.key.as_deref() != Some("session-menu-panel-demo:plan"))
    );
}

#[test]
fn closing_the_search_dialog_returns_focus_to_its_opener() {
    let mut state = State::default();
    state.demo();
    state.connection = crate::app::Connection::Online;
    let mut rt = runtime(state);
    settle(&mut rt);
    let [x, y, w, h] = rect(&rt, "rail-search");
    rt.pointer_down(x + w * 0.5, y + h * 0.5);
    rt.pointer_up(x + w * 0.5, y + h * 0.5);
    settle(&mut rt);
    assert!(rt.state.find_open);
    assert!(focused(&rt, "sfind"));
    let field = rt
        .elements()
        .into_iter()
        .find(|element| element.key.as_deref() == Some("sfind"))
        .expect("the search field");
    assert_eq!(field.label.as_deref(), Some("Search sessions"));
    assert!(
        field
            .accessible_name
            .as_deref()
            .is_some_and(|name| name == "Search sessions")
    );
    rt.key(key(Key::Escape));
    settle(&mut rt);
    assert!(!rt.state.find_open);
    assert!(focused(&rt, "rail-search"));

    rt.update(|_, tx| tx.focus("composer", true));
    settle(&mut rt);
    let command = KeyEvent {
        key: Key::Command('k'),
        mods: Mods {
            cmd: true,
            ..Mods::default()
        },
    };
    rt.key(command);
    settle(&mut rt);
    assert!(rt.state.find_open);
    rt.key(key(Key::Escape));
    settle(&mut rt);
    assert!(!rt.state.find_open);
    assert!(focused(&rt, "composer"));
}

fn archive_names(rt: &Runtime<State>) -> Vec<String> {
    rt.elements()
        .iter()
        .filter_map(|element| element.accessible_name.clone())
        .collect()
}

#[test]
fn the_archive_page_names_rows_and_empty_state_like_the_web() {
    let mut state = State::default();
    state.demo();
    state.settings_open = true;
    state.settings_tab = crate::app::SettingsTab::Archive;
    state.archive = Some(Vec::new());
    let mut rt = runtime(state);
    settle(&mut rt);
    let names = archive_names(&rt);
    for wanted in [
        "Archived sessions",
        "No archived sessions yet",
        "Archived sessions are kept here, and any of them can be restored.",
        "Auto-archive",
        "Sessions with no new message for 30 days",
    ] {
        assert!(
            names.iter().any(|name| name == wanted),
            "the archive page lacks {wanted:?}: {names:?}"
        );
    }

    let mut state = State::default();
    state.demo();
    state.settings_open = true;
    state.settings_tab = crate::app::SettingsTab::Archive;
    let updated_at = 1_760_000_000.0_f64;
    let mut session = crate::protocol::Session::new("arch-1".into(), "");
    session.preview = "Draft notes".into();
    session.updated_at = updated_at;
    state.archive = Some(vec![session]);
    let mut rt = runtime(state);
    settle(&mut rt);
    let names = archive_names(&rt);
    let when = crate::clock::when_label(updated_at, &crate::clock::now());
    for wanted in ["Draft notes", when.as_str(), "Restore", "Delete"] {
        assert!(
            names.iter().any(|name| name == wanted),
            "the archive row lacks {wanted:?}: {names:?}"
        );
    }

    let mut state = State::default();
    state.demo();
    state.settings_open = true;
    state.settings_tab = crate::app::SettingsTab::Archive;
    state.archive = None;
    let mut rt = runtime(state);
    settle(&mut rt);
    let wait = rt
        .elements()
        .into_iter()
        .find(|element| element.key.as_deref() == Some("archive-wait"))
        .expect("the archive wait");
    assert_eq!(wait.role, "status");
    assert_eq!(wait.label.as_deref(), Some("Loading"));
}

#[test]
fn the_about_page_lists_the_web_rows_and_labels_its_actions() {
    let mut state = State::default();
    state.demo();
    state.settings_open = true;
    state.settings_tab = crate::app::SettingsTab::About;
    let mut rt = runtime(state);
    settle(&mut rt);
    let names = archive_names(&rt);
    for wanted in [
        "Version",
        "1.5.0",
        "Update",
        "Check for updates",
        "GitHub",
        "https://github.com/EverMind-AI/Raven",
        "Config file",
        "~/.raven/config.json",
        "Storage location",
        "~/.raven/workspace",
        "Reveal in Finder",
    ] {
        assert!(
            names.iter().any(|name| name == wanted),
            "the about page lacks {wanted:?}: {names:?}"
        );
    }
    for unwanted in ["Server", "RPC schema", "Repository"] {
        assert!(
            !names.iter().any(|name| name == unwanted),
            "the about page still carries {unwanted:?}: {names:?}"
        );
    }
    let version = rect(&rt, "about-version-row");
    let update = rect(&rt, "about-update-row");
    let github = rect(&rt, "about-github-row");
    let config = rect(&rt, "about-config-row");
    let storage = rect(&rt, "about-storage-row");
    assert!(version[1] < update[1]);
    assert!(update[1] < github[1]);
    assert!(github[1] < config[1]);
    assert!(config[1] < storage[1]);

    let mut state = State::default();
    state.demo();
    state.settings_open = true;
    state.settings_tab = crate::app::SettingsTab::About;
    state.host_is_local = false;
    state.update_check_note = Some("latest");
    let mut rt = runtime(state);
    settle(&mut rt);
    let names = archive_names(&rt);
    assert!(names.iter().any(|name| name == "Copy path"));
    assert!(names.iter().any(|name| name == "Up to date"));
    assert!(!names.iter().any(|name| name == "Reveal in Finder"));

    let mut state = State::default();
    state.demo();
    state.settings_open = true;
    state.settings_tab = crate::app::SettingsTab::About;
    state.checking_update = true;
    state.latest_version = Some("2.0".into());
    let mut rt = runtime(state);
    settle(&mut rt);
    let names = archive_names(&rt);
    assert!(names.iter().any(|name| name == "Checking"));
    assert!(names.iter().any(|name| name == "Upgrade to 2.0"));
}

#[test]
fn the_upgrade_card_holds_the_web_width() {
    let mut state = State::default();
    state.demo();
    state.upgrade_card = Some(crate::app::UpgradeCard {
        text: "Upgrading Raven...".into(),
        progress: None,
        failure: None,
    });
    let mut rt = runtime(state);
    settle(&mut rt);
    let card = rect(&rt, "upgrade-card");
    assert!(
        (card[2] - 420.0).abs() < 1.0,
        "the card is 420 wide on a desktop window: {card:?}"
    );

    let mut state = State::default();
    state.demo();
    state.upgrade_card = Some(crate::app::UpgradeCard {
        text: "Upgrading Raven...".into(),
        progress: None,
        failure: None,
    });
    let mut rt = Runtime::new(
        state,
        crate::view::build,
        (400.0, 600.0),
        Env::new(true, 1.0),
    );
    rt.frame(0.0);
    settle(&mut rt);
    let card = rect(&rt, "upgrade-card");
    assert!(
        (card[2] - 352.0).abs() < 1.0,
        "the card leaves the window its margins: {card:?}"
    );
}

fn keys(rt: &Runtime<State>) -> Vec<String> {
    rt.elements()
        .into_iter()
        .filter(|element| !element.exiting)
        .filter_map(|element| element.key)
        .collect()
}

#[test]
fn the_instance_composer_lists_and_removes_queued_messages() {
    let mut state = State::default();
    state.demo();
    state.subagents_open = true;
    state.subagent_instance_selected = Some(("hermes".into(), "hermes-1".into()));
    state.instance_queue.insert(
        ("hermes".into(), "hermes-1".into()),
        vec![crate::app::InstanceQueued {
            text: "wait for the answer".into(),
            media: Vec::new(),
        }],
    );
    let mut rt = runtime(state);
    settle(&mut rt);
    let found = keys(&rt);
    for key in [
        "instance-queue",
        "instance-queue-0",
        "instance-queue-remove-0",
    ] {
        assert!(found.iter().any(|item| item == key), "no {key}: {found:?}");
    }
    let [x, y, w, h] = rect(&rt, "instance-queue-remove-0");
    rt.pointer_down(x + w * 0.5, y + h * 0.5);
    rt.pointer_up(x + w * 0.5, y + h * 0.5);
    settle(&mut rt);
    assert!(rt.state.instance_queued("hermes", "hermes-1").is_empty());
}

#[test]
fn the_machine_connect_form_shows_the_countdown_cancel_and_pending_choice() {
    let mut state = State::default();
    state.demo();
    state.extagents_open = true;
    state.extagents_tab = crate::app::ExtAgentsTab::Machines;
    state.machine_connect = Some("lab-box".into());
    state.machine_connect_gen = 1;
    state.machine_connect_active_gen = Some(1);
    state.machine_connect_since = Some(0.0);
    state.clock_s = 4.0;
    state.preset_busy = Some("gemini_cli@lab-box".into());
    state.machine_connect_preset = Some("gemini_cli".into());
    let mut rt = runtime(state);
    settle(&mut rt);
    let found = keys(&rt);
    for key in [
        "machine-connect",
        "machine-connect-cancel",
        "machine-connect-do",
        "machine-connect-pending-gemini_cli",
    ] {
        assert!(found.iter().any(|item| item == key), "no {key}: {found:?}");
    }
    for hidden in [
        "machine-connect-options",
        "machine-connect-cwd",
        "machine-connect-option-claude_code",
    ] {
        assert!(
            !found.iter().any(|item| item == hidden),
            "{hidden} should be hidden while busy: {found:?}"
        );
    }
}
