//! Memory list pagination and backend switching.

use super::*;

fn wired() -> (State, tokio::sync::mpsc::UnboundedReceiver<Action>) {
    let mut state = State::default();
    let (sender, actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.memory_total = 45;
    state.memory_items = Some(Vec::new());
    state.memory_selected = Some("one".into());
    (state, actions)
}

#[test]
fn the_list_spans_pages_of_twenty_and_turns_between_them() {
    let (mut state, mut actions) = wired();
    assert_eq!(state.memory_page_count(), 3);
    state.memory_page_by(1);
    assert_eq!(state.memory_page, 2);
    assert!(state.memory_selected.is_none());
    let action = actions.try_recv().expect("the next page is read");
    assert!(matches!(action, Action::LoadMemory { page: 2, .. }));

    state.memory_busy = false;
    state.memory_page_by(1);
    assert_eq!(state.memory_page, 3);
    let _ = actions.try_recv();
    state.memory_busy = false;
    state.memory_page_by(1);
    assert_eq!(state.memory_page, 3);
    assert!(
        actions.try_recv().is_err(),
        "the last page does not turn past its end"
    );

    state.memory_page_by(-2);
    assert_eq!(state.memory_page, 1);
    let action = actions.try_recv().expect("the first page is read again");
    assert!(matches!(action, Action::LoadMemory { page: 1, .. }));
}

#[test]
fn a_busy_list_does_not_turn_its_page() {
    let (mut state, mut actions) = wired();
    state.memory_busy = true;
    state.memory_page_by(1);
    assert_eq!(state.memory_page, 1);
    assert!(actions.try_recv().is_err());
}

#[test]
fn another_kind_or_a_search_starts_at_the_first_page() {
    let (mut state, mut actions) = wired();
    state.memory_page = 3;
    state.set_memory_kind("profile");
    assert_eq!(state.memory_page, 1);
    let action = actions.try_recv().expect("the kind is read");
    assert!(matches!(action, Action::LoadMemory { page: 1, .. }));

    state.memory_busy = false;
    state.memory_page = 2;
    state.search_memory();
    assert_eq!(state.memory_page, 1);
    let action = actions.try_recv().expect("the search is read");
    assert!(matches!(action, Action::LoadMemory { page: 1, .. }));
}

#[test]
fn reading_by_session_sends_the_conversation_instead_of_a_query() {
    let (mut state, mut actions) = wired();
    state.set_memory_by_session(true);
    assert!(state.memory_by_session);
    assert!(
        actions.try_recv().is_err(),
        "switching the lookup clears the field without reading"
    );
    state.memory_query = TextEdit::new("conv-7");
    state.search_memory();
    let action = actions.try_recv().expect("the session read is sent");
    assert!(matches!(
        action,
        Action::LoadMemory {
            query,
            conversation_id: Some(id),
            page: 1,
            ..
        } if query.is_empty() && id == "conv-7"
    ));
    state.memory_busy = false;
    state.set_memory_by_session(false);
    assert!(state.memory_query.text.is_empty());
    state.memory_query = TextEdit::new("coffee");
    state.search_memory();
    let action = actions.try_recv().expect("the topic search is sent");
    assert!(matches!(
        action,
        Action::LoadMemory {
            query,
            conversation_id: None,
            ..
        } if query == "coffee"
    ));
}

#[test]
fn switching_kind_clears_the_query_and_the_session_lookup() {
    let (mut state, mut actions) = wired();
    state.memory_query = TextEdit::new("coffee");
    state.memory_by_session = true;
    state.memory_page = 2;
    state.memory_next_page = Some(3);
    state.set_memory_kind("agent_case");
    assert_eq!(state.memory_kind, "agent_case");
    assert!(state.memory_query.text.is_empty());
    assert!(!state.memory_by_session);
    assert_eq!(state.memory_page, 1);
    assert!(state.memory_next_page.is_none());
    assert!(state.memory_selected.is_none());
    assert!(state.memory_items.is_none());
    let action = actions.try_recv().expect("the new kind is read");
    assert!(matches!(
        action,
        Action::LoadMemory {
            kind,
            query,
            conversation_id: None,
            page: 1,
            ..
        } if kind == "agent_case" && query.is_empty()
    ));
}

#[test]
fn switching_session_mode_clears_the_results_without_reading() {
    let (mut state, mut actions) = wired();
    state.memory_query = TextEdit::new("coffee");
    state.memory_page = 2;
    state.memory_next_page = Some(3);
    state.set_memory_by_session(true);
    assert!(state.memory_by_session);
    assert!(state.memory_query.text.is_empty());
    assert_eq!(state.memory_page, 1);
    assert!(state.memory_next_page.is_none());
    assert!(state.memory_selected.is_none());
    assert!(
        state
            .memory_items
            .as_deref()
            .is_some_and(|items| items.is_empty())
    );
    assert!(actions.try_recv().is_err());
}

#[test]
fn session_pages_turn_by_the_next_page_the_store_offers() {
    let (mut state, mut actions) = wired();
    state.memory_by_session = true;
    state.memory_total = 0;
    state.memory_query = TextEdit::new("cli:task-A");
    state.memory_next_page = Some(2);
    state.memory_page_by(1);
    assert_eq!(state.memory_page, 2);
    let action = actions.try_recv().expect("the next session page is read");
    assert!(matches!(
        action,
        Action::LoadMemory {
            conversation_id: Some(id),
            page: 2,
            ..
        } if id == "cli:task-A"
    ));
    state.memory_busy = false;
    state.memory_next_page = None;
    state.memory_page_by(1);
    assert_eq!(state.memory_page, 2);
    assert!(actions.try_recv().is_err());
    state.memory_page_by(-1);
    assert_eq!(state.memory_page, 1);
    let action = actions
        .try_recv()
        .expect("the previous session page is read");
    assert!(matches!(action, Action::LoadMemory { page: 1, .. }));
}

#[test]
fn everme_reads_wait_for_a_ready_topic_or_profile() {
    let (mut state, mut actions) = wired();
    state.memory_items = None;
    state.memory_stats = Some(MemoryStats {
        ok: false,
        backend: Some("everme".into()),
        episodes: 0,
        profiles: 0,
        agent_cases: 0,
        agent_skills: 0,
        note: None,
        available_backends: vec!["everos".into(), "everme".into()],
        local_running: true,
        local_startable: true,
        cloud_key_set: false,
        everme_status: Some("ready".into()),
    });
    state.open_memory();
    assert!(actions.try_recv().is_err());
    assert!(
        state
            .memory_items
            .as_deref()
            .is_some_and(|items| items.is_empty())
    );
    assert!(!state.memory_busy);

    state.set_memory_kind("profile");
    let action = actions.try_recv().expect("a profile needs no query");
    assert!(matches!(
        action,
        Action::LoadMemory { kind, query, .. } if kind == "profile" && query.is_empty()
    ));

    state.memory_busy = false;
    state.set_memory_kind("episode");
    assert!(actions.try_recv().is_err());
    state.memory_query = TextEdit::new("coffee");
    state.search_memory();
    let action = actions.try_recv().expect("a topic query reads");
    assert!(matches!(action, Action::LoadMemory { query, .. } if query == "coffee"));

    let (mut state, mut actions) = wired();
    state.memory_stats = Some(MemoryStats {
        ok: false,
        backend: Some("everme".into()),
        episodes: 0,
        profiles: 0,
        agent_cases: 0,
        agent_skills: 0,
        note: None,
        available_backends: vec!["everos".into(), "everme".into()],
        local_running: true,
        local_startable: true,
        cloud_key_set: false,
        everme_status: Some("unavailable".into()),
    });
    state.memory_query = TextEdit::new("coffee");
    state.recheck_memory();
    assert!(
        actions
            .try_recv()
            .is_ok_and(|action| matches!(action, Action::LoadMemoryStats))
    );
    assert!(
        actions.try_recv().is_err(),
        "an unconnected EverMe is not read"
    );
}

#[test]
fn a_stats_read_from_another_backend_clears_the_old_results() {
    let (mut state, _actions) = wired();
    let mut stats = MemoryStats {
        ok: true,
        backend: Some("everos".into()),
        episodes: 1,
        profiles: 0,
        agent_cases: 0,
        agent_skills: 0,
        note: None,
        available_backends: vec!["everos".into(), "everos-cloud".into()],
        local_running: true,
        local_startable: true,
        cloud_key_set: true,
        everme_status: None,
    };
    state.memory_stats = Some(stats.clone());
    state.memory_query = TextEdit::new("coffee");
    state.memory_by_session = true;
    state.memory_page = 2;
    state.memory_next_page = Some(3);
    state.apply(Update::MemoryStats(stats.clone()), &mut Tx::default());
    assert_eq!(state.memory_query.text, "coffee");
    assert!(state.memory_by_session);
    stats.backend = Some("everos-cloud".into());
    state.apply(Update::MemoryStats(stats), &mut Tx::default());
    assert!(state.memory_query.text.is_empty());
    assert!(!state.memory_by_session);
    assert_eq!(state.memory_page, 1);
    assert!(state.memory_next_page.is_none());
    assert!(state.memory_items.is_none());
}

#[test]
fn a_list_answer_records_the_next_page_and_ends_the_switch_wait() {
    let mut state = State::default();
    state.memory_switching = true;
    state.memory_switch_busy = true;
    state.memory_busy = true;
    state.apply(
        Update::MemoryList {
            items: Vec::new(),
            total: 0,
            next_page: Some(4),
            note: None,
        },
        &mut Tx::default(),
    );
    assert_eq!(state.memory_next_page, Some(4));
    assert!(!state.memory_switching);
    assert!(!state.memory_switch_busy);
    assert!(!state.memory_busy);
}
