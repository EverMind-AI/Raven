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

fn memory_state(selected: Option<&str>) -> State {
    crate::i18n::set_language("en");
    let mut state = State::default();
    state.demo();
    if let Some(stats) = state.memory_stats.as_mut() {
        stats.local_running = true;
    }
    state.memory_items = Some(vec![
        crate::protocol::MemoryItem {
            id: "ep-1".into(),
            kind: "episode".into(),
            subject: "Shipped the release checks".into(),
            summary: "The release checks ran on the tag.".into(),
            body: "The checks ran on every tag and the notes stayed in step.".into(),
            key_insight: String::new(),
            timestamp: Some("2026-12-27 09:30".into()),
            score: Some(0.912),
            session_id: Some("demo:checks".into()),
            profile_data: None,
            quality_score: Some(0.6),
            confidence: Some(0.85),
            maturity_score: Some(0.42),
        },
        crate::protocol::MemoryItem {
            id: "ac-1".into(),
            kind: "agent_case".into(),
            subject: "Cut the release".into(),
            summary: "How the release was cut.".into(),
            body: "Bump the version, then run the checks.".into(),
            key_insight: "The notes ship with the tag.".into(),
            timestamp: Some("2026-12-27 10:00".into()),
            score: None,
            session_id: Some("demo:checks".into()),
            profile_data: None,
            quality_score: None,
            confidence: Some(0.9),
            maturity_score: None,
        },
    ]);
    state.memory_total = 45;
    state.memory_selected = selected.map(str::to_owned);
    state.memory_open = true;
    state
}

fn memory_runtime(state: State, size: (f32, f32)) -> Runtime<State> {
    let mut rt = Runtime::new(state, crate::view::build, size, Env::new(true, 1.0));
    rt.frame(0.0);
    rt
}

fn inside(outer: [f32; 4], inner: [f32; 4]) -> bool {
    inner[0] >= outer[0] - 0.5
        && inner[1] >= outer[1] - 0.5
        && inner[0] + inner[2] <= outer[0] + outer[2] + 0.5
        && inner[1] + inner[3] <= outer[1] + outer[3] + 0.5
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
    state.open_skill_detail("example", None);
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
fn the_phone_bar_tracks_trajectory_setup_and_export() {
    let mut state = State::default();
    state.demo();
    state.open_trajectory();
    assert!(phone_tabs_visible(&state));
    assert_eq!(phone_active_tab(&state), None);
    state.show_conversation();
    state.open_export();
    assert!(!phone_tabs_visible(&state));
    assert_eq!(phone_active_tab(&state), None);
    state.close_export();
    state.open_onboard();
    assert!(!phone_tabs_visible(&state));
    assert_eq!(phone_active_tab(&state), None);
    state.close_onboard();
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
    assert!(send[2] >= 32.0, "the send button collapsed: {send:?}");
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
    assert!(has(&rt, "title-fresh"));
    assert!(has(&rt, "welcome-flock"));
    assert!(!has(&rt, "session-title"));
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

#[test]
fn the_memory_page_folds_into_the_phone_column() {
    let mut rt = memory_runtime(memory_state(None), (390.0, 844.0));
    let window = [0.0, 0.0, 390.0, 844.0];
    let page = rect(&rt, "memory-page");
    assert!(inside(window, page), "the page leaves the phone: {page:?}");
    for key in [
        "memory-hero",
        "memory-side",
        "memory-list",
        "memory-search",
        "memory-close",
    ] {
        assert!(has(&rt, key), "the phone memory page has no {key}");
    }
    assert!(!has(&rt, "memory-figure"), "a narrow page hides the figure");
    let close = rect(&rt, "memory-close");
    assert!(
        inside(window, close),
        "the close button leaves the phone: {close:?}"
    );
    let hero = rect(&rt, "memory-hero");
    assert!(inside(page, hero), "the hero leaves the page: {hero:?}");
    let episode = rect(&rt, "memory-kind-episode");
    let profile = rect(&rt, "memory-kind-profile");
    let cases = rect(&rt, "memory-kind-agent_case");
    let skills = rect(&rt, "memory-kind-agent_skill");
    for kpi in [episode, profile, cases, skills] {
        assert!(
            inside(hero, kpi),
            "a kind tab leaves the hero: {kpi:?} in {hero:?}"
        );
    }
    assert!(
        (episode[1] - profile[1]).abs() < 1.0,
        "the first two kinds share a row"
    );
    assert!(
        (cases[1] - skills[1]).abs() < 1.0,
        "the last two kinds share a row"
    );
    assert!(
        cases[1] > episode[1] + episode[3] - 0.5,
        "the last two kinds fold under the first two"
    );
    let side = rect(&rt, "memory-side");
    assert!(inside(page, side), "the list leaves the page: {side:?}");
    assert!(
        side[2] >= 330.0,
        "the list is squeezed on the phone: {side:?}"
    );
    assert!(
        side[1] >= hero[1] + hero[3] - 0.5,
        "the list overlaps the hero"
    );

    rt.click("memory-ep-1");
    rt.frame(1.0 / 60.0);
    assert!(has(&rt, "memory-detail-pane"));
    assert!(has(&rt, "memory-detail"));
    assert!(has(&rt, "memory-back"));
    assert!(
        !has(&rt, "memory-side"),
        "the detail stands in place of the list"
    );
    assert_eq!(rt.state.memory_selected.as_deref(), Some("ep-1"));
    let back = rect(&rt, "memory-back");
    assert!(
        inside(window, back),
        "the back button leaves the phone: {back:?}"
    );
    let detail = rect(&rt, "memory-detail");
    assert!(
        detail[0] >= page[0] - 0.5
            && detail[0] + detail[2] <= page[0] + page[2] + 0.5
            && detail[1] >= page[1] - 0.5,
        "the detail leaves the page columns: {detail:?} in {page:?}"
    );

    rt.click("memory-back");
    rt.frame(1.0 / 60.0);
    assert!(has(&rt, "memory-side"), "going back returns to the list");
    assert!(!has(&rt, "memory-detail-pane"));
    assert!(rt.state.memory_selected.is_none());
}

#[test]
fn the_memory_page_fits_the_landscape_window() {
    let rt = memory_runtime(memory_state(Some("ep-1")), (844.0, 390.0));
    let window = [0.0, 0.0, 844.0, 390.0];
    let page = rect(&rt, "memory-page");
    assert!(inside(window, page), "the page leaves the window: {page:?}");
    let close = rect(&rt, "memory-close");
    assert!(
        inside(window, close),
        "the close button leaves the window: {close:?}"
    );
    let hero = rect(&rt, "memory-hero");
    assert!(inside(page, hero), "the hero leaves the page: {hero:?}");
    assert!(
        hero[3] <= 132.5,
        "the short window keeps a small hero: {hero:?}"
    );
    assert!(!has(&rt, "memory-figure"), "a narrow page hides the figure");
    let side = rect(&rt, "memory-side");
    let detail = rect(&rt, "memory-detail");
    let pane = rect(&rt, "memory-pane");
    let main = rect(&rt, "memory-main");
    assert!(inside(page, side), "the list leaves the page: {side:?}");
    assert!(
        side[3] <= 390.0 * 0.38 + 0.5,
        "the stacked list is taller than 38vh: {side:?}"
    );
    assert!(
        side[2] >= pane[2] - 2.5,
        "the stacked list spans the frame: side {side:?}, pane {pane:?}"
    );
    assert!(
        pane[3] >= 279.5,
        "the two-pane frame keeps its 280px floor: {pane:?}"
    );
    assert!(
        inside(pane, main),
        "the reading pane leaves the frame: main {main:?}, pane {pane:?}"
    );
    assert!(
        side[1] + side[3] <= main[1] + 0.5,
        "the list stands above the reading pane: side {side:?}, main {main:?}"
    );
    assert!(
        detail[0] >= main[0] + 15.5 && detail[1] >= main[1] + 13.5,
        "the stacked reading pane keeps its insets: detail {detail:?}, main {main:?}"
    );
    let search = rect(&rt, "memory-search");
    assert!(
        inside(side, search),
        "the search leaves the list: {search:?}"
    );
}

#[test]
fn the_desktop_memory_page_keeps_its_columns() {
    let rt = memory_runtime(memory_state(Some("ep-1")), (1060.0, 900.0));
    let hero = rect(&rt, "memory-hero");
    assert!(
        (hero[3] - 228.0).abs() < 0.5,
        "the desktop hero changed: {hero:?}"
    );
    let figure = rect(&rt, "memory-figure");
    assert!(
        (figure[2] - 420.0).abs() < 0.5 && (figure[3] - 228.0).abs() < 0.5,
        "the desktop figure changed: {figure:?}"
    );
    let side = rect(&rt, "memory-side");
    assert!(
        (side[2] - 372.0).abs() < 0.5,
        "the desktop side changed: {side:?}"
    );
    let detail = rect(&rt, "memory-detail");
    assert!(
        side[0] + side[2] <= detail[0] + 0.5,
        "the desktop columns overlap: side {side:?}, detail {detail:?}"
    );
}

#[test]
fn a_phone_memory_profile_fills_the_width_and_empty_or_switching_fit() {
    let mut profile = memory_state(None);
    profile.memory_kind = "profile".into();
    let mut data = serde_json::Map::new();
    data.insert("name".into(), serde_json::Value::String("Ada".into()));
    if let Some(items) = profile.memory_items.as_mut() {
        items.truncate(1);
        items[0].kind = "profile".into();
        items[0].profile_data = Some(data);
    }
    let rt = memory_runtime(profile, (390.0, 844.0));
    let window = [0.0, 0.0, 390.0, 844.0];
    assert!(!has(&rt, "memory-side"));
    let pane = rect(&rt, "memory-profile-pane");
    assert!(
        inside(window, pane),
        "the profile leaves the phone: {pane:?}"
    );
    assert!(pane[2] >= 330.0, "the profile is squeezed: {pane:?}");

    let mut empty = memory_state(None);
    empty.memory_items = Some(Vec::new());
    empty.memory_total = 0;
    let rt = memory_runtime(empty, (390.0, 844.0));
    assert!(has(&rt, "memory-side"));
    assert!(has(&rt, "memory-empty"));
    let page = rect(&rt, "memory-page");
    let blank = rect(&rt, "memory-empty");
    assert!(
        inside(page, blank),
        "the empty state leaves the page: {blank:?}"
    );

    let mut switching = memory_state(None);
    switching.memory_switching = true;
    switching.memory_switch_busy = true;
    switching.memory_items = None;
    let rt = memory_runtime(switching, (390.0, 844.0));
    assert!(has(&rt, "memory-switching"));
    assert!(has(&rt, "memory-hero"));
    assert!(!has(&rt, "memory-detail-pane"));
    let wait = rect(&rt, "memory-switching");
    assert!(
        inside(window, wait),
        "the switch wait leaves the phone: {wait:?}"
    );
}

#[test]
fn a_phone_can_switch_to_trajectory_and_back() {
    let mut rt = phone();
    assert!(inside(rect(&rt, "chat-header"), rect(&rt, "traj-view-btn")));
    rt.click("traj-view-btn");
    rt.frame(1.0 / 60.0);
    assert!(has(&rt, "trajectory-page"));
    rt.click("chat-view-btn");
    rt.frame(1.0 / 60.0);
    assert!(has(&rt, "conversation"));
}

#[test]
fn a_phone_draft_keeps_every_quick_task_above_the_tabs() {
    let mut state = State::default();
    state.demo();
    state.start_draft(None);
    let mut rt = Runtime::new(
        state,
        crate::view::build,
        (390.0, 844.0),
        Env::new(true, 1.0),
    );
    rt.frame(0.0);
    let tasks = rect(&rt, "quick-tasks");
    assert!(tasks[1] + tasks[3] <= rect(&rt, "phone-tabs")[1]);
    for key in ["compare", "prototype", "design_page", "check"] {
        let button = rect(&rt, &format!("quick-gui.brand.{key}"));
        assert!(
            inside(tasks, button),
            "{key} at {button:?} escaped {tasks:?}"
        );
    }
}

#[test]
fn the_workspace_column_uses_its_remembered_width_beside_the_chat() {
    let mut state = State::default();
    state.sync_workspace_layout(1060.0, 264.0);
    let desktop = Layout::new(1060.0, 730.0, [0.0; 4], 0.0);
    assert_eq!(desktop.workspace_width(&state), 366.0);

    state.sync_workspace_layout(1600.0, 0.0);
    state.resize_workspace(420.0, -280.0, 1600.0, 0.0);
    let wide = Layout::new(1600.0, 960.0, [0.0; 4], 0.0);
    assert_eq!(wide.workspace_width(&state), 700.0);

    let compact = Layout::new(900.0, 700.0, [0.0; 4], 0.0);
    assert_eq!(compact.workspace_width(&state), 900.0 - 264.0);

    let phone = Layout::new(390.0, 844.0, [0.0; 4], 0.0);
    assert_eq!(phone.workspace_width(&state), 390.0);
}
