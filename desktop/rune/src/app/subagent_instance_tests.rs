//! Subagent instance conversations and controls.

use super::*;

fn agent_row_for(name: &str) -> ExtAgentRow {
    ExtAgentRow {
        probe_missing: None,
        routes: Vec::new(),
        name: name.into(),
        preset: Some(name.into()),
        kind: "acp".into(),
        description: "An agent reached over ACP.".into(),
        enabled: true,
        configured: true,
        builtin: false,
        vendored: false,
        own: false,
        machine: None,
        probe_status: "ready".into(),
        probe_detail: String::new(),
        group: "installed".into(),
        has_api_key: false,
        stateful: false,
        test_running: false,
        building: false,
        effort_choices: Vec::new(),
        effort: None,
        needs_auth: false,
        last_test_ok: None,
        last_test_detail: None,
        last_test_at_ms: None,
        last_test_remedy: None,
        upgrade_to: None,
        installation: None,
        model: None,
        model_choices: Vec::new(),
        model_source: String::new(),
    }
}

fn instance_for(agent: &str, handle: &str) -> InstanceRow {
    InstanceRow {
        agent: agent.into(),
        handle: handle.into(),
        kind: "cli".into(),
        status: "ok".into(),
        title: Some("Check the release notes".into()),
        run_title: None,
        resumable: true,
        updated_at_ms: Some(1_767_000_000_000),
        created_at_ms: Some(1_766_000_000_000),
        run_id: None,
        node_id: None,
        turn_started_at_ms: None,
    }
}

#[test]
fn opening_the_subagents_page_reads_the_instances_of_the_session() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.selected = Some(Session::new("demo:one".into(), "One"));
    state.open_subagents();
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::LoadSubagentInstances)
    ));
    assert!(matches!(actions.try_recv(), Ok(Action::LoadExtRoster)));
    state.open_subagents();
    while let Ok(action) = actions.try_recv() {
        assert!(
            !matches!(action, Action::LoadSubagentInstances),
            "the instances are read again"
        );
    }
}

#[test]
fn polling_the_instances_page_keeps_the_calls_read_separate_and_single_flight() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.selected = Some(Session::new("demo:one".into(), "One"));
    state.open_subagents();
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::LoadSubagentInstances)
    ));
    assert!(matches!(actions.try_recv(), Ok(Action::LoadExtRoster)));
    assert!(matches!(actions.try_recv(),Ok(Action::LoadDelegations(key)) if key=="demo:one"));
    assert!(state.poll_subagent_instance(0.0));
    assert!(actions.try_recv().is_err());
    state.subagent_instances_busy = false;
    assert!(state.poll_subagent_instance(2.0));
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::LoadSubagentInstances)
    ));
    assert!(actions.try_recv().is_err());
}

#[test]
fn an_instance_already_read_is_not_read_again() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.selected = Some(Session::new("demo:one".into(), "One"));
    state.subagent_instances = Some(vec![instance_for("hermes", "hermes-1")]);
    state.open_subagents();
    while let Ok(action) = actions.try_recv() {
        assert!(
            !matches!(action, Action::LoadSubagentInstances),
            "the instances are read again"
        );
    }
}

#[test]
fn opening_an_instance_reads_its_conversation() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.open_subagent_instance("hermes", "hermes-1");
    assert_eq!(
        state.subagent_instance_selected,
        Some(("hermes".into(), "hermes-1".into()))
    );
    match actions.try_recv() {
        Ok(Action::LoadSubagentInstanceTurns { agent, handle }) => {
            assert_eq!(agent, "hermes");
            assert_eq!(handle, "hermes-1");
        }
        _ => panic!("expected the conversation to be read"),
    }
}

#[test]
fn forgetting_an_instance_waits_for_the_second_word() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.ask_forget_subagent_instance("hermes", "hermes-1");
    assert_eq!(
        state.subagent_instance_forget,
        Some(("hermes".into(), "hermes-1".into()))
    );
    assert!(actions.try_recv().is_err());
    state.confirm_forget_subagent_instance();
    match actions.try_recv() {
        Ok(Action::ForgetSubagentInstance { agent, handle }) => {
            assert_eq!(agent, "hermes");
            assert_eq!(handle, "hermes-1");
        }
        _ => panic!("expected the instance to be forgotten"),
    }
}

#[test]
fn the_instance_list_is_read_again_while_the_page_is_open() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.subagents_open = true;
    assert!(state.poll_subagent_instance(10.0));
    match actions.try_recv() {
        Ok(Action::LoadSubagentInstances) => {}
        _ => panic!("expected the instances to be read again"),
    }
}

#[test]
fn a_closed_page_reads_no_instances() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.subagents_open = false;
    assert!(!state.poll_subagent_instance(10.0));
    assert!(actions.try_recv().is_err());
}

#[test]
fn a_fresh_instance_is_started_for_one_agent() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.selected = Some(Session::new("demo:one".into(), "One"));
    state.create_subagent_instance("mira_agent");
    match actions.try_recv() {
        Ok(Action::CreateSubagentInstance { session, agent }) => {
            assert_eq!(session, "demo:one");
            assert_eq!(agent, "mira_agent");
        }
        _ => panic!("expected the instance to be started"),
    }
    assert_eq!(
        state.subagent_instance_starting.as_deref(),
        Some("mira_agent")
    );
}

#[test]
fn a_new_instance_joins_the_list() {
    let mut state = State::default();
    state.subagent_instances = Some(Vec::new());
    state.apply(
        Update::SubagentInstanceCreated(Box::new(InstanceRow {
            agent: "mira_agent".into(),
            handle: "mira-1".into(),
            kind: "acp".into(),
            status: "ok".into(),
            title: None,
            run_title: None,
            resumable: true,
            updated_at_ms: None,
            created_at_ms: None,
            run_id: None,
            node_id: None,
            turn_started_at_ms: None,
        })),
        &mut Tx::default(),
    );
    let rows = state
        .subagent_instances
        .as_ref()
        .expect("the list is still there");
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].handle, "mira-1");
    assert_eq!(
        state.subagent_instance_selected,
        Some(("mira_agent".into(), "mira-1".into()))
    );
    assert!(state.subagent_instance_starting.is_none());
}

#[test]
fn only_an_agent_that_keeps_a_conversation_is_offered() {
    let mut agent = agent_row_for("mira_agent");
    agent.stateful = true;
    assert!(super::agent_addressable(&agent));
    agent.enabled = false;
    assert!(!super::agent_addressable(&agent));
    agent.enabled = true;
    agent.stateful = false;
    assert!(!super::agent_addressable(&agent));
}

#[test]
fn opening_an_instance_reads_its_mode_and_its_model() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.open_subagent_instance("hermes", "hermes-1");
    let mut seen = Vec::new();
    while let Ok(action) = actions.try_recv() {
        match action {
            Action::LoadSubagentInstanceTurns { .. } => seen.push("turns"),
            Action::LoadSubagentInstanceMode { .. } => seen.push("mode"),
            Action::LoadSubagentInstanceModel { .. } => seen.push("model"),
            _ => {}
        }
    }
    assert_eq!(seen, vec!["turns", "mode", "model"]);
}

#[test]
fn a_mode_is_set_on_one_instance() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.set_subagent_instance_mode("hermes", "hermes-1", Some("fast".into()));
    match actions.try_recv() {
        Ok(Action::SetSubagentInstanceMode {
            agent,
            handle,
            mode,
        }) => {
            assert_eq!(agent, "hermes");
            assert_eq!(handle, "hermes-1");
            assert_eq!(mode.as_deref(), Some("fast"));
        }
        _ => panic!("expected the mode to be set"),
    }
}

#[test]
fn giving_the_mode_back_clears_it() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.set_subagent_instance_mode("hermes", "hermes-1", None);
    match actions.try_recv() {
        Ok(Action::SetSubagentInstanceMode { mode, .. }) => assert!(mode.is_none()),
        _ => panic!("expected the mode to be cleared"),
    }
}

#[test]
fn a_message_to_an_instance_carries_its_text() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.selected = Some(Session::new("demo:one".into(), "One"));
    state.subagent_instance_input.text = "Any blockers?".into();
    state.send_to_subagent_instance("hermes", "hermes-1");
    match actions.try_recv() {
        Ok(Action::SendToInstance {
            session,
            agent,
            handle,
            text,
            media,
        }) => {
            assert_eq!(session, "demo:one");
            assert_eq!(agent, "hermes");
            assert_eq!(handle, "hermes-1");
            assert_eq!(text, "Any blockers?");
            assert!(media.is_empty());
        }
        _ => panic!("expected the message to be sent"),
    }
}

#[test]
fn an_empty_message_is_not_sent() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.selected = Some(Session::new("demo:one".into(), "One"));
    state.subagent_instance_input.text = "   ".into();
    state.send_to_subagent_instance("hermes", "hermes-1");
    assert!(actions.try_recv().is_err());
    assert!(!state.subagent_instance_send_busy);
}

#[test]
fn a_sent_turn_watches_the_instance_and_empties_the_box() {
    let mut state = State::default();
    state.subagent_instance_input.text = "Any blockers?".into();
    state.apply(
        Update::InstanceTurnSent {
            agent: "hermes".into(),
            handle: "hermes-1".into(),
        },
        &mut Tx::default(),
    );
    assert!(state.subagent_instance_input.text.is_empty());
    assert_eq!(
        state.subagent_instance_running,
        Some(("hermes".into(), "hermes-1".into()))
    );
    assert!(!state.subagent_instance_send_busy);
}

#[test]
fn the_answer_ends_the_watch() {
    let mut state = State::default();
    state.subagent_instance_selected = Some(("hermes".into(), "hermes-1".into()));
    state.subagent_instance_running = Some(("hermes".into(), "hermes-1".into()));
    state.apply(
        Update::SubagentInstanceTurns {
            session: String::new(),
            agent: "hermes".into(),
            handle: "hermes-1".into(),
            turns: vec![DirectTurn {
                call_id: "log-0".into(),
                role: "user".into(),
                content: "Any blockers?".into(),
                at_ms: None,
                reasoning_content: None,
                tool_call_id: None,
                tool_calls: Vec::new(),
                live: false,
                steer: false,
                interrupted: false,
            }],
        },
        &mut Tx::default(),
    );
    assert!(state.subagent_instance_running.is_some());
    state.apply(
        Update::SubagentInstanceTurns {
            session: String::new(),
            agent: "hermes".into(),
            handle: "hermes-1".into(),
            turns: vec![
                DirectTurn {
                    call_id: "log-0".into(),
                    role: "user".into(),
                    content: "Any blockers?".into(),
                    at_ms: None,
                    reasoning_content: None,
                    tool_call_id: None,
                    tool_calls: Vec::new(),
                    live: false,
                    steer: false,
                    interrupted: false,
                },
                DirectTurn {
                    call_id: "log-1".into(),
                    role: "assistant".into(),
                    content: "One: the signing policy.".into(),
                    at_ms: None,
                    reasoning_content: None,
                    tool_call_id: None,
                    tool_calls: Vec::new(),
                    live: false,
                    steer: false,
                    interrupted: false,
                },
            ],
        },
        &mut Tx::default(),
    );
    assert!(state.subagent_instance_running.is_none());
}

#[test]
fn a_refusal_keeps_what_the_reader_typed() {
    let mut state = State::default();
    state.subagent_instance_input.text = "Any blockers?".into();
    state.subagent_instance_send_busy = true;
    state.apply(
        Update::InstanceTurnFailed("This instance is still answering.".into()),
        &mut Tx::default(),
    );
    assert_eq!(state.subagent_instance_input.text, "Any blockers?");
    assert!(!state.subagent_instance_send_busy);
}

#[test]
fn a_forgotten_instance_leaves_the_list() {
    let mut state = State::default();
    state.subagent_instances = Some(vec![
        instance_for("hermes", "hermes-1"),
        instance_for("researcher", "researcher-1"),
    ]);
    state.subagent_instance_selected = Some(("hermes".into(), "hermes-1".into()));
    state.apply(
        Update::SubagentInstanceForgotten {
            agent: "hermes".into(),
            handle: "hermes-1".into(),
            removed: true,
        },
        &mut Tx::default(),
    );
    let rows = state
        .subagent_instances
        .as_ref()
        .expect("the list is still there");
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].handle, "researcher-1");
    assert!(state.subagent_instance_selected.is_none());
}

#[test]
fn a_file_waits_in_the_tray_of_the_instance() {
    let mut state = State::default();
    state.toggle_instance_attach("hermes", "hermes-1");
    let entry = state
        .instance_attach
        .get_mut(&("hermes".to_owned(), "hermes-1".to_owned()))
        .expect("the tray is there");
    assert!(entry.open);
    entry.input.text = "/tmp/demo/spec.md".into();
    state.add_instance_attachment("hermes", "hermes-1");
    assert_eq!(
        state.instance_files("hermes", "hermes-1"),
        vec!["/tmp/demo/spec.md".to_owned()]
    );
    assert!(
        state
            .instance_attach
            .get(&("hermes".to_owned(), "hermes-1".to_owned()))
            .is_some_and(|entry| entry.input.text.is_empty())
    );
}

#[test]
fn the_same_file_does_not_wait_twice() {
    let mut state = State::default();
    state.toggle_instance_attach("hermes", "hermes-1");
    for _ in 0..2 {
        state
            .instance_attach
            .get_mut(&("hermes".to_owned(), "hermes-1".to_owned()))
            .expect("the tray is there")
            .input
            .text = "/tmp/demo/spec.md".into();
        state.add_instance_attachment("hermes", "hermes-1");
    }
    assert_eq!(state.instance_files("hermes", "hermes-1").len(), 1);
}

#[test]
fn a_removed_file_is_no_longer_sent() {
    let mut state = State::default();
    state.toggle_instance_attach("hermes", "hermes-1");
    state
        .instance_attach
        .get_mut(&("hermes".to_owned(), "hermes-1".to_owned()))
        .expect("the tray is there")
        .input
        .text = "/tmp/demo/spec.md".into();
    state.add_instance_attachment("hermes", "hermes-1");
    state.remove_instance_attachment("hermes", "hermes-1", 0);
    assert!(state.instance_files("hermes", "hermes-1").is_empty());
}

#[test]
fn a_message_to_an_instance_carries_its_files() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.selected = Some(Session::new("demo:one".into(), "One"));
    state.subagent_instance_input.text = "Look at this".into();
    state.toggle_instance_attach("hermes", "hermes-1");
    state
        .instance_attach
        .get_mut(&("hermes".to_owned(), "hermes-1".to_owned()))
        .expect("the tray is there")
        .input
        .text = "/tmp/demo/spec.md".into();
    state.add_instance_attachment("hermes", "hermes-1");
    state.send_to_subagent_instance("hermes", "hermes-1");
    match actions.try_recv() {
        Ok(Action::SendToInstance { media, .. }) => {
            assert_eq!(media, vec!["/tmp/demo/spec.md".to_owned()]);
        }
        _ => panic!("the message was not sent"),
    }
}

#[test]
fn a_sent_message_empties_the_tray() {
    let mut state = State::default();
    state.toggle_instance_attach("hermes", "hermes-1");
    state
        .instance_attach
        .get_mut(&("hermes".to_owned(), "hermes-1".to_owned()))
        .expect("the tray is there")
        .input
        .text = "/tmp/demo/spec.md".into();
    state.add_instance_attachment("hermes", "hermes-1");
    state.apply(
        Update::InstanceTurnSent {
            agent: "hermes".into(),
            handle: "hermes-1".into(),
        },
        &mut Tx::default(),
    );
    assert!(state.instance_files("hermes", "hermes-1").is_empty());
}

#[test]
fn one_instance_tray_holds_another_instances_files_apart() {
    let mut state = State::default();
    state.toggle_instance_attach("hermes", "hermes-1");
    state
        .instance_attach
        .get_mut(&("hermes".to_owned(), "hermes-1".to_owned()))
        .expect("the tray is there")
        .input
        .text = "/tmp/demo/one.md".into();
    state.add_instance_attachment("hermes", "hermes-1");
    assert!(
        state
            .instance_files("researcher", "researcher-1")
            .is_empty()
    );
}

#[test]
fn a_message_typed_while_an_instance_answers_waits_in_its_queue() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.selected = Some(Session::new("demo:one".into(), "One"));
    state.subagent_instance_running = Some(("hermes".into(), "hermes-1".into()));
    state.subagent_instance_input.text = "  queued question  ".into();
    state.send_to_subagent_instance("hermes", "hermes-1");
    assert!(actions.try_recv().is_err());
    assert_eq!(state.instance_queued("hermes", "hermes-1").len(), 1);
    assert_eq!(
        state.instance_queued("hermes", "hermes-1")[0].text,
        "queued question"
    );
    assert!(state.subagent_instance_input.text.is_empty());

    state.remove_queued_instance("hermes", "hermes-1", 0);
    assert!(state.instance_queued("hermes", "hermes-1").is_empty());
}

#[test]
fn a_queued_message_runs_once_the_turn_finishes() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.selected = Some(Session::new("demo:one".into(), "One"));
    state.subagent_instance_running = Some(("hermes".into(), "hermes-1".into()));
    for text in ["first queued", "second queued"] {
        state.subagent_instance_input.text = text.into();
        state.send_to_subagent_instance("hermes", "hermes-1");
    }
    assert_eq!(state.instance_queued("hermes", "hermes-1").len(), 2);

    state.apply(
        Update::SubagentInstanceTurns {
            session: "demo:one".into(),
            agent: "hermes".into(),
            handle: "hermes-1".into(),
            turns: vec![DirectTurn {
                call_id: "log-1".into(),
                role: "assistant".into(),
                content: "Done.".into(),
                at_ms: None,
                reasoning_content: None,
                tool_call_id: None,
                tool_calls: Vec::new(),
                live: false,
                steer: false,
                interrupted: false,
            }],
        },
        &mut Tx::default(),
    );
    assert!(state.subagent_instance_running.is_none());
    match actions.try_recv() {
        Ok(Action::SendToInstance { text, .. }) => assert_eq!(text, "first queued"),
        _ => panic!("expected the first queued message to be sent"),
    }
    assert_eq!(state.instance_queued("hermes", "hermes-1").len(), 1);
    assert_eq!(
        state.instance_queued("hermes", "hermes-1")[0].text,
        "second queued"
    );
    assert!(state.subagent_instance_send_busy);
}

#[test]
fn an_attachment_only_message_is_sent() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.selected = Some(Session::new("demo:one".into(), "One"));
    state.toggle_instance_attach("hermes", "hermes-1");
    state
        .instance_attach
        .get_mut(&("hermes".to_owned(), "hermes-1".to_owned()))
        .expect("the tray is there")
        .input
        .text = "/tmp/demo/spec.md".into();
    state.add_instance_attachment("hermes", "hermes-1");
    state.send_to_subagent_instance("hermes", "hermes-1");
    match actions.try_recv() {
        Ok(Action::SendToInstance { text, media, .. }) => {
            assert!(text.is_empty());
            assert_eq!(media, vec!["/tmp/demo/spec.md".to_owned()]);
        }
        _ => panic!("expected the attachment-only message to be sent"),
    }
}

#[test]
fn a_failed_instance_start_is_addressed_to_its_agent() {
    let (sender, _actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.selected = Some(Session::new("demo:one".into(), "One"));
    state.create_subagent_instance("mira_agent");
    assert_eq!(
        state.subagent_instance_starting.as_deref(),
        Some("mira_agent")
    );
    state.apply(
        Update::SubagentInstanceCreateFailed {
            agent: "mira_agent".into(),
            why: "agent unavailable".into(),
        },
        &mut Tx::default(),
    );
    assert!(state.subagent_instance_starting.is_none());
    assert_eq!(
        state.subagent_instance_start_fail,
        Some(("mira_agent".into(), "agent unavailable".into()))
    );
    assert!(
        state
            .subagent_instance_status
            .as_deref()
            .is_some_and(|said| said.contains("agent unavailable"))
    );
    state.create_subagent_instance("mira_agent");
    assert!(state.subagent_instance_start_fail.is_none());
}
