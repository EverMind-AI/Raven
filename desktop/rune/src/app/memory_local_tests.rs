//! Tests for memory local behavior.

use super::*;

fn wired() -> (State, tokio::sync::mpsc::UnboundedReceiver<Action>) {
    let mut state = State::default();
    let (sender, actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.memory_stats = Some(MemoryStats {
        ok: false,
        backend: Some("everos".into()),
        episodes: 0,
        profiles: 0,
        agent_cases: 0,
        agent_skills: 0,
        note: None,
        available_backends: vec!["everos".into()],
        local_running: false,
        local_startable: true,
        cloud_key_set: false,
        everme_status: None,
    });
    (state, actions)
}

#[test]
fn starting_the_local_store_asks_the_gateway() {
    let (mut state, mut actions) = wired();
    state.start_memory_local();
    assert!(state.memory_local_busy);
    let action = actions.try_recv().expect("the start is asked for");
    assert!(matches!(action, Action::StartMemoryLocal));
}

#[test]
fn a_local_store_that_answered_says_nothing_and_reads_again() {
    let (mut state, mut actions) = wired();
    state.memory_local_busy = true;
    state.memory_switch_notice = Some("old notice".into());
    state.apply(
        Update::MemoryLocalStarted {
            ok: true,
            detail: None,
            queued: false,
        },
        &mut Tx::default(),
    );
    assert!(!state.memory_local_busy);
    assert!(state.memory_local_error.is_none());
    assert!(state.memory_switch_notice.is_none());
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
fn a_local_store_that_did_not_start_says_why() {
    let (mut state, _actions) = wired();
    state.memory_local_busy = true;
    state.apply(
        Update::MemoryLocalStarted {
            ok: false,
            detail: Some("connection refused".into()),
            queued: false,
        },
        &mut Tx::default(),
    );
    assert!(!state.memory_local_busy);
    assert_eq!(
        state.memory_local_error.as_deref(),
        Some("connection refused")
    );
}

#[test]
fn a_start_queued_for_the_end_of_a_turn_is_a_notice() {
    let (mut state, _actions) = wired();
    state.memory_local_busy = true;
    state.apply(
        Update::MemoryLocalStarted {
            ok: false,
            detail: Some("Saved. A turn is running.".into()),
            queued: true,
        },
        &mut Tx::default(),
    );
    assert!(state.memory_local_error.is_none());
    assert_eq!(
        state.memory_switch_notice.as_deref(),
        Some("Saved. A turn is running.")
    );
}

#[test]
fn a_recheck_reads_the_store_again() {
    let (mut state, mut actions) = wired();
    state.recheck_memory();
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
fn a_failed_read_says_so_and_a_recheck_tries_again() {
    let (mut state, mut actions) = wired();
    state.memory_busy = true;
    state.apply(
        Update::MemoryFailed("connection refused".into()),
        &mut Tx::default(),
    );
    assert!(!state.memory_busy);
    assert_eq!(state.memory_error.as_deref(), Some("connection refused"));
    state.recheck_memory();
    assert!(state.memory_error.is_none());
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
fn a_list_that_answers_again_clears_the_failure() {
    let mut state = State::default();
    state.memory_error = Some("connection refused".into());
    state.apply(
        Update::MemoryList {
            items: Vec::new(),
            total: 0,
            next_page: None,
            note: None,
        },
        &mut Tx::default(),
    );
    assert!(state.memory_error.is_none());
}
