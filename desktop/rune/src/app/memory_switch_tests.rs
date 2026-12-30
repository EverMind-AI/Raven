//! Tests for memory switch behavior.

use super::*;

fn wired() -> (State, tokio::sync::mpsc::UnboundedReceiver<Action>) {
    let mut state = State::default();
    let (sender, actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.memory_stats = Some(MemoryStats {
        ok: true,
        backend: Some("everos".into()),
        episodes: 0,
        profiles: 0,
        agent_cases: 0,
        agent_skills: 0,
        note: None,
        available_backends: vec!["everos".into(), "everos-cloud".into()],
        local_running: true,
        local_startable: true,
        cloud_key_set: false,
        everme_status: None,
    });
    (state, actions)
}

#[test]
fn picking_another_installed_backend_asks_before_writing() {
    let (mut state, mut actions) = wired();
    state.switch_memory_backend("everos");
    state.switch_memory_backend("everme");
    assert!(
        actions.try_recv().is_err(),
        "the current and the uninstalled backend are not offered a switch"
    );

    state.switch_memory_backend("everos-cloud");
    assert!(state.memory_switch_busy);
    let action = actions.try_recv().expect("the switch is checked first");
    assert!(matches!(
        action,
        Action::CheckMemorySwitch { backend } if backend == "everos-cloud"
    ));
}

#[test]
fn a_switch_that_waits_asks_the_reader_first() {
    let mut state = State::default();
    state.memory_switch_busy = true;
    state.apply(
        Update::MemorySwitchWaits {
            backend: "everos-cloud".into(),
        },
        &mut Tx::default(),
    );
    assert_eq!(state.memory_switch_confirm.as_deref(), Some("everos-cloud"));
    assert!(!state.memory_switch_busy);
}

#[test]
fn going_ahead_writes_the_chosen_backend() {
    let (mut state, mut actions) = wired();
    state.memory_switch_confirm = Some("everos-cloud".into());
    state.confirm_memory_backend();
    assert!(state.memory_switch_confirm.is_none());
    assert!(state.memory_switch_busy);
    let action = actions.try_recv().expect("the switch is written");
    assert!(matches!(
        action,
        Action::SetMemoryBackend { backend } if backend == "everos-cloud"
    ));
}

#[test]
fn a_switched_backend_becomes_the_one_the_page_reads() {
    let (mut state, mut actions) = wired();
    state.memory_switch_busy = true;
    state.memory_items = Some(Vec::new());
    state.apply(
        Update::MemorySwitched {
            backend: "everos-cloud".into(),
            warning: Some(
                "Saved. A turn is running; the memory backend switches when that turn finishes."
                    .into(),
            ),
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state
            .memory_stats
            .as_ref()
            .and_then(|stats| stats.backend.as_deref()),
        Some("everos-cloud")
    );
    assert_eq!(
        state.memory_switch_notice.as_deref(),
        Some("Saved. A turn is running; the memory backend switches when that turn finishes.")
    );
    assert!(!state.memory_switch_busy);
    assert!(state.memory_items.is_none());
    let mut reread = Vec::new();
    while let Ok(action) = actions.try_recv() {
        reread.push(action);
    }
    assert!(
        reread
            .iter()
            .any(|action| matches!(action, Action::LoadMemoryStats))
    );
    assert!(
        reread
            .iter()
            .any(|action| matches!(action, Action::LoadMemory { .. }))
    );
}

#[test]
fn a_refused_switch_says_why() {
    let (mut state, _actions) = wired();
    state.memory_switch_busy = true;
    state.memory_switching = true;
    state.apply(
        Update::MemorySwitchFailed("unknown memory backend: 'gone'; installed: everos".into()),
        &mut Tx::default(),
    );
    assert_eq!(
        state.memory_switch_error.as_deref(),
        Some("unknown memory backend: 'gone'; installed: everos")
    );
    assert!(!state.memory_switch_busy);
    assert!(!state.memory_switching);
}

#[test]
fn starting_a_switch_clears_the_old_store_and_marks_the_new_backend() {
    let (mut state, _actions) = wired();
    state.memory_items = Some(Vec::new());
    state.memory_selected = Some("one".into());
    state.memory_query = TextEdit::new("coffee");
    state.memory_by_session = true;
    state.memory_page = 2;
    state.memory_next_page = Some(3);
    state.memory_switch_notice = Some("old notice".into());
    state.memory_switch_error = Some("old error".into());
    state.memory_cloud_rejected = true;
    state.memory_cloud_editing = true;
    state.apply(
        Update::MemorySwitchStarted {
            backend: "everos-cloud".into(),
        },
        &mut Tx::default(),
    );
    assert!(state.memory_switching);
    assert!(state.memory_switch_busy);
    assert_eq!(
        state
            .memory_stats
            .as_ref()
            .and_then(|stats| stats.backend.as_deref()),
        Some("everos-cloud")
    );
    assert!(state.memory_query.text.is_empty());
    assert!(!state.memory_by_session);
    assert_eq!(state.memory_page, 1);
    assert!(state.memory_next_page.is_none());
    assert!(state.memory_selected.is_none());
    assert!(state.memory_items.is_none());
    assert!(state.memory_switch_notice.is_none());
    assert!(state.memory_switch_error.is_none());
    assert!(!state.memory_cloud_rejected);
    assert!(!state.memory_cloud_editing);
}

#[test]
fn the_switch_wait_lasts_until_the_new_list_answers() {
    let (mut state, mut actions) = wired();
    state.memory_switching = true;
    state.memory_switch_busy = true;
    state.apply(
        Update::MemorySwitched {
            backend: "everos-cloud".into(),
            warning: None,
        },
        &mut Tx::default(),
    );
    assert!(state.memory_switching);
    assert!(state.memory_busy);
    let mut reread = Vec::new();
    while let Ok(action) = actions.try_recv() {
        reread.push(action);
    }
    assert!(
        reread
            .iter()
            .any(|action| matches!(action, Action::LoadMemoryStats))
    );
    assert!(
        reread
            .iter()
            .any(|action| matches!(action, Action::LoadMemory { .. }))
    );
    state.apply(
        Update::MemoryList {
            items: Vec::new(),
            total: 0,
            next_page: None,
            note: None,
        },
        &mut Tx::default(),
    );
    assert!(!state.memory_switching);
    assert!(!state.memory_switch_busy);
}
