//! Narrow window navigation, layout and keyboard insets.

use super::{
    Layout, PHONE_TAB_BAR_HEIGHT, PHONE_TAB_BAR_MARGIN, PhoneTab, compact_dock, phone_active_tab,
    phone_tabs_visible, rail_drawer_width,
};
use crate::app::State;
use rune::{Env, Runtime};

fn rect(rt: &Runtime<State>, key: &str) -> [f32; 4] {
    rt.elements()
        .into_iter()
        .find(|element| !element.exiting && element.key.as_deref() == Some(key))
        .map(|element| element.rect)
        .unwrap_or_else(|| panic!("the tree has no {key}"))
}

fn has(rt: &Runtime<State>, key: &str) -> bool {
    rt.elements()
        .iter()
        .any(|element| !element.exiting && element.key.as_deref() == Some(key))
}

fn settle(rt: &mut Runtime<State>) {
    let mut last = f32::NAN;
    for _ in 0..120 {
        rt.frame(1.0 / 60.0);
        let send = rect(rt, "send");
        if (send[1] - last).abs() < 0.01 {
            break;
        }
        last = send[1];
    }
}

fn phone() -> Runtime<State> {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.demo();
    let mut rt = Runtime::new(
        state,
        crate::view::build,
        (390.0, 844.0),
        Env::new(true, 1.0),
    );
    rt.frame(0.0);
    rt
}

#[test]
fn the_shell_folds_below_the_phone_width() {
    assert!(Layout::new(390.0, 844.0, [0.0; 4], 0.0).narrow());
    assert!(Layout::new(639.5, 844.0, [0.0; 4], 0.0).narrow());
    assert!(!Layout::new(640.0, 844.0, [0.0; 4], 0.0).narrow());
    assert!(!Layout::new(844.0, 390.0, [0.0; 4], 0.0).narrow());
    assert!(!Layout::new(1060.0, 730.0, [0.0; 4], 0.0).narrow());
}

#[test]
fn the_bottom_inset_reserves_the_tab_bar_or_the_keyboard() {
    let closed = Layout::new(390.0, 844.0, [0.0, 0.0, 20.0, 0.0], 0.0);
    assert_eq!(
        closed.bottom_inset(),
        20.0 + PHONE_TAB_BAR_MARGIN + PHONE_TAB_BAR_HEIGHT + 8.0
    );
    let typing = Layout::new(390.0, 844.0, [0.0, 0.0, 20.0, 0.0], 300.0);
    assert_eq!(typing.bottom_inset(), 306.0);
    assert_eq!(typing.visible_height(), 544.0);
    assert!(!typing.shows_tab_bar(&State::default()));
    let desktop = Layout::new(1060.0, 730.0, [0.0; 4], 0.0);
    assert_eq!(desktop.bottom_inset(), 0.0);
    let landscape = Layout::new(844.0, 390.0, [0.0; 4], 180.0);
    assert_eq!(landscape.bottom_inset(), 180.0);
    assert_eq!(landscape.visible_height(), 210.0);
}

#[test]
fn the_rail_drawer_stays_narrower_than_the_window() {
    assert_eq!(rail_drawer_width(264.0, 390.0), 264.0);
    assert_eq!(rail_drawer_width(264.0, 280.0), 240.8);
    assert_eq!(rail_drawer_width(340.0, 320.0), 275.2);
}

#[test]
fn the_dock_folds_when_the_conversation_column_is_small() {
    let state = State::default();
    assert!(compact_dock(
        Layout::new(390.0, 844.0, [0.0; 4], 0.0),
        &state
    ));
    assert!(compact_dock(
        Layout::new(844.0, 390.0, [0.0; 4], 0.0),
        &state
    ));
    assert!(!compact_dock(
        Layout::new(1060.0, 730.0, [0.0; 4], 0.0),
        &state
    ));
}

#[test]
fn the_tab_bar_lights_the_open_page() {
    let mut state = State::default();
    assert_eq!(phone_active_tab(&state), Some(PhoneTab::Chat));
    state.open_extagents();
    assert_eq!(phone_active_tab(&state), Some(PhoneTab::Agents));
    state.open_skills();
    assert_eq!(phone_active_tab(&state), Some(PhoneTab::Skills));
    state.open_memory();
    assert_eq!(phone_active_tab(&state), Some(PhoneTab::Memory));
    state.open_tasks();
    assert_eq!(phone_active_tab(&state), Some(PhoneTab::Tasks));
    state.open_knowledge();
    assert_eq!(phone_active_tab(&state), None);
    state.open_settings();
    assert_eq!(phone_active_tab(&state), None);
    assert!(!phone_tabs_visible(&state));
    state.show_conversation();
    assert!(phone_tabs_visible(&state));
    assert_eq!(phone_active_tab(&state), Some(PhoneTab::Chat));
}

#[test]
fn a_narrow_window_folds_the_rail_and_keeps_the_send_button_inside() {
    let rt = phone();
    assert!(!has(&rt, "session-rail"));
    assert!(has(&rt, "phone-tabs"));
    for key in [
        "phone-tab-chat",
        "phone-tab-agents",
        "phone-tab-skills",
        "phone-tab-memory",
        "phone-tab-tasks",
    ] {
        assert!(has(&rt, key), "the tab bar has no {key}");
    }
    let send = rect(&rt, "send");
    assert!(
        send[0] >= 0.0,
        "the send button starts off the left: {send:?}"
    );
    assert!(
        send[0] + send[2] <= 390.0,
        "the send button runs off the right: {send:?}"
    );
    assert!(send[2] >= 36.0, "the send button collapsed: {send:?}");
    let conversation = rect(&rt, "conversation");
    assert!(
        conversation[2] >= 340.0,
        "the conversation is squeezed: {conversation:?}"
    );
    let tabs = rect(&rt, "phone-tabs");
    assert!(tabs[2] >= 350.0, "the tab bar is clipped: {tabs:?}");
    assert!(
        send[1] + send[3] <= tabs[1],
        "the send button stands under the tab bar: {send:?} {tabs:?}"
    );
    let composer = rect(&rt, "composer");
    assert!(
        composer[0] >= 0.0 && composer[0] + composer[2] <= 390.1,
        "the composer field overflows: {composer:?}"
    );
}

#[test]
fn the_keyboard_lifts_the_composer_and_keeps_the_caret_above_it() {
    let mut rt = phone();
    rt.click("composer");
    rt.set_keyboard_inset(300.0);
    settle(&mut rt);
    assert!(!has(&rt, "phone-tabs"), "the tab bar stays up while typing");
    let visible_bottom = 844.0 - 300.0;
    let send = rect(&rt, "send");
    assert!(
        send[1] + send[3] <= visible_bottom + 0.5,
        "the send button stands under the keyboard: {send:?}"
    );
    let composer = rect(&rt, "composer");
    assert!(
        composer[1] >= 0.0 && composer[1] + composer[3] <= visible_bottom,
        "the composer field stands under the keyboard: {composer:?}"
    );
    let caret = rt
        .input_caret("composer")
        .expect("the focused field has a caret");
    assert!(
        caret[1] >= 0.0 && caret[1] + caret[3] <= visible_bottom,
        "the caret stands under the keyboard: {caret:?}"
    );
}

#[test]
fn a_landscape_window_with_a_keyboard_keeps_the_composer_above_it() {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.demo();
    let mut rt = Runtime::new(
        state,
        crate::view::build,
        (844.0, 390.0),
        Env::new(true, 1.0),
    );
    rt.frame(0.0);
    assert!(has(&rt, "session-rail"));
    rt.click("composer");
    rt.set_keyboard_inset(160.0);
    settle(&mut rt);
    let visible_bottom = 390.0 - 160.0;
    let send = rect(&rt, "send");
    assert!(
        send[1] + send[3] <= visible_bottom + 0.5,
        "the send button stands under the keyboard: {send:?}"
    );
    let caret = rt
        .input_caret("composer")
        .expect("the focused field has a caret");
    assert!(
        caret[1] + caret[3] <= visible_bottom + 0.5,
        "the caret stands under the keyboard: {caret:?}"
    );
    let toggle = rect(&rt, "knowledge-toggle");
    assert!(
        toggle[0] >= 0.0 && toggle[0] + toggle[2] <= 844.0,
        "the landscape composer's controls overflow: {toggle:?}"
    );
}

#[test]
fn the_drawer_opens_over_the_phone_and_selecting_a_session_closes_it() {
    let mut rt = phone();
    rt.click("phone-nav-open");
    rt.frame(1.0 / 60.0);
    assert!(has(&rt, "phone-nav-drawer"));
    assert!(has(&rt, "phone-nav-scrim"));
    assert!(has(&rt, "session-rail"));
    assert!(!has(&rt, "phone-tabs"));
    let rail = rect(&rt, "session-rail");
    assert!(
        rail[2] <= 390.0 * 0.86 + 0.5,
        "the drawer covers the window: {rail:?}"
    );
    rt.click("session-demo:docs");
    rt.frame(1.0 / 60.0);
    assert!(!has(&rt, "phone-nav-drawer"));
    assert!(has(&rt, "phone-tabs"));
    assert_eq!(
        rt.state
            .selected
            .as_ref()
            .map(|session| session.id.as_str()),
        Some("demo:docs")
    );
}

#[test]
fn the_phone_tabs_open_pages_and_return_to_the_same_session() {
    let mut rt = phone();
    rt.click("phone-tab-memory");
    rt.frame(1.0 / 60.0);
    assert!(has(&rt, "memory-page"));
    assert!(has(&rt, "phone-tabs"));
    rt.click("phone-tab-chat");
    rt.frame(1.0 / 60.0);
    assert!(has(&rt, "raven-window"));
    assert!(!has(&rt, "memory-page"));
    assert_eq!(
        rt.state
            .selected
            .as_ref()
            .map(|session| session.id.as_str()),
        Some("demo:checks")
    );
    rt.click("phone-nav-open");
    rt.frame(1.0 / 60.0);
    rt.click("session-demo:docs");
    rt.click("phone-tab-tasks");
    rt.frame(1.0 / 60.0);
    assert!(has(&rt, "tasks-page"));
    rt.click("phone-tab-chat");
    rt.frame(1.0 / 60.0);
    assert_eq!(
        rt.state
            .selected
            .as_ref()
            .map(|session| session.id.as_str()),
        Some("demo:docs")
    );
}
