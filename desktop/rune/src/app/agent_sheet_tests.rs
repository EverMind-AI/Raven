//! Agent Hub drawers, installation and configuration.

use super::*;

pub(super) fn agent_row_for(name: &str) -> ExtAgentRow {
    ExtAgentRow {
        probe_missing: None,
        routes: Vec::new(),
        name: name.into(),
        preset: Some(name.into()),
        kind: "cli".into(),
        description: "What it does.".into(),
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

#[test]
fn an_agent_sheet_opens_with_the_rows_own_words() {
    let mut state = State::default();
    state.extagents_rows = Some(vec![agent_row_for("codex")]);
    state.open_agent("codex");
    let form = state.agent_form.as_ref().expect("the sheet is open");
    assert_eq!(form.description.text, "What it does.");
    assert!(form.api_key.text.is_empty());
    assert_eq!(state.agent_selected.as_deref(), Some("codex"));
}

#[test]
fn a_save_carries_only_what_the_reader_changed() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.extagents_rows = Some(vec![agent_row_for("codex")]);
    state.open_agent("codex");
    state.save_agent();
    assert!(actions.try_recv().is_err());
    state
        .agent_form
        .as_mut()
        .expect("the sheet is open")
        .description
        .text = "Writes tests.".into();
    state.save_agent();
    match actions.try_recv() {
        Ok(Action::SaveAgent {
            connect: false,
            name,
            description,
            api_key,
        }) => {
            assert_eq!(name, "codex");
            assert_eq!(description.as_deref(), Some("Writes tests."));
            assert!(api_key.is_empty());
        }
        _ => panic!("expected a SaveAgent action"),
    }
}

#[test]
fn a_key_travels_once_and_the_field_is_emptied() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.extagents_rows = Some(vec![agent_row_for("codex")]);
    state.open_agent("codex");
    state
        .agent_form
        .as_mut()
        .expect("the sheet is open")
        .api_key
        .text = "sk-secret".into();
    state.save_agent();
    match actions.try_recv() {
        Ok(Action::SaveAgent {
            connect: false,
            name: _,
            description,
            api_key,
        }) => {
            assert!(description.is_none());
            assert_eq!(api_key, "sk-secret");
        }
        _ => panic!("expected a SaveAgent action"),
    }
    let form = state.agent_form.as_ref().expect("the sheet is open");
    assert!(form.api_key.text.is_empty());
}

#[test]
fn a_saved_description_becomes_the_one_the_next_save_leaves_alone() {
    let mut state = State::default();
    state.extagents_rows = Some(vec![agent_row_for("codex")]);
    state.open_agent("codex");
    state
        .agent_form
        .as_mut()
        .expect("the sheet is open")
        .description
        .text = "Writes tests.".into();
    state.apply(
        Update::AgentSaved {
            name: "codex".into(),
            description: Some("Writes tests.".into()),
            ok: true,
            detail: String::new(),
            remedy: None,
        },
        &mut Tx::default(),
    );
    let form = state.agent_form.as_ref().expect("the sheet is open");
    assert_eq!(form.saved_description, "Writes tests.");
}

#[test]
fn a_preset_is_taken_with_what_the_reader_typed() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    let mut agent = agent_row_for("gemini_cli");
    agent.configured = false;
    state.extagents_rows = Some(vec![agent]);
    state.open_agent("gemini_cli");
    state
        .agent_form
        .as_mut()
        .expect("the sheet is open")
        .api_key
        .text = "sk-x".into();
    state.connect_agent();
    match actions.try_recv() {
        Ok(Action::ConnectAgent {
            name,
            preset,
            model: None,
            description,
            api_key,
            machine,
            remote_cwd,
        }) => {
            assert_eq!(name, "gemini_cli");
            assert_eq!(preset, "gemini_cli");
            assert_eq!(description, "");
            assert_eq!(api_key, "sk-x");
            assert!(machine.is_empty());
            assert!(remote_cwd.is_empty());
        }
        _ => panic!("expected a ConnectAgent action"),
    }
    let form = state.agent_form.as_ref().expect("the sheet is open");
    assert!(form.api_key.text.is_empty());
}

#[test]
fn a_preset_taken_on_a_machine_carries_where_it_runs() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    let mut agent = agent_row_for("gemini_cli");
    agent.configured = false;
    state.extagents_rows = Some(vec![agent]);
    state.open_agent("gemini_cli");
    state.set_agent_machine("lab-box");
    state
        .agent_form
        .as_mut()
        .expect("the sheet is open")
        .cwd
        .text = "/data/alice/projects".into();
    state.connect_agent();
    match actions.try_recv() {
        Ok(Action::ConnectAgent {
            name: _,
            preset: _,
            model: None,
            description: _,
            api_key: _,
            machine,
            remote_cwd,
        }) => {
            assert_eq!(machine, "lab-box");
            assert_eq!(remote_cwd, "/data/alice/projects");
        }
        _ => panic!("expected a ConnectAgent action"),
    }
}

#[test]
fn a_working_directory_without_a_machine_is_not_sent() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    let mut agent = agent_row_for("gemini_cli");
    agent.configured = false;
    state.extagents_rows = Some(vec![agent]);
    state.open_agent("gemini_cli");
    state
        .agent_form
        .as_mut()
        .expect("the sheet is open")
        .cwd
        .text = "/data/alice/projects".into();
    state.connect_agent();
    match actions.try_recv() {
        Ok(Action::ConnectAgent { remote_cwd, .. }) => assert!(remote_cwd.is_empty()),
        _ => panic!("expected a ConnectAgent action"),
    }
}

#[test]
fn a_problem_is_handed_to_raven_in_the_chat() {
    let mut state = State::default();
    state.composer = TextEdit::new("what I had typed");
    state.extagents_open = true;
    state.hand_to_raven("codex", "the key was refused.");
    assert!(!state.extagents_open);
    let typed = &state.composer.text;
    assert!(typed.starts_with("what I had typed"));
    assert!(typed.contains("codex"));
    assert!(typed.contains("the key was refused."));
}

#[test]
fn a_model_pick_is_written_with_the_value_the_menu_names() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.set_agent_model("mira_agent", Some("claude-sonnet".into()));
    match actions.try_recv() {
        Ok(Action::SetAgentModel {
            name,
            model,
            provider: None,
        }) => {
            assert_eq!(name, "mira_agent");
            assert_eq!(model.as_deref(), Some("claude-sonnet"));
        }
        _ => panic!("expected a SetAgentModel action"),
    }
}

#[test]
fn a_model_can_be_given_back_to_the_agent() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.set_agent_model("mira_agent", None);
    match actions.try_recv() {
        Ok(Action::SetAgentModel {
            name,
            model,
            provider: None,
        }) => {
            assert_eq!(name, "mira_agent");
            assert!(model.is_none());
        }
        _ => panic!("expected a SetAgentModel action"),
    }
}

#[test]
fn a_switch_says_which_way_it_turns() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.toggle_agent("codex", false);
    match actions.try_recv() {
        Ok(Action::ToggleAgent { name, enabled }) => {
            assert_eq!(name, "codex");
            assert!(!enabled);
        }
        _ => panic!("expected a ToggleAgent action"),
    }
}

#[test]
fn a_test_names_the_source_the_server_knows_the_row_by() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    let mut agent = agent_row_for("gemini_cli");
    agent.configured = false;
    state.test_agent("gemini_cli", agent_source(&agent));
    match actions.try_recv() {
        Ok(Action::TestAgent { name, source, .. }) => {
            assert_eq!(name, "gemini_cli");
            assert_eq!(source, "preset");
        }
        _ => panic!("expected a TestAgent action"),
    }
}

#[test]
fn refreshing_an_agent_menu_preserves_the_sheet_and_old_choices_on_failure() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    let mut row = agent_row_for("acp");
    row.kind = "acp".into();
    row.model_source = "agent".into();
    state.extagents_rows = Some(vec![row]);
    state.open_agent("acp");
    state.agent_form.as_mut().unwrap().description = TextEdit::new("Unsaved");
    state.refresh_agent_models(true);
    state.refresh_agent_models(true);
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::RefreshAgentModels {
            source: "config",
            force: true,
            ..
        })
    ));
    assert!(actions.try_recv().is_err());
    let menu = |data| Update::AgentModels {
        name: "acp".into(),
        source: "config",
        result: Ok(serde_json::from_value(data).unwrap()),
    };
    state.apply(
        menu(json!({"ok":true,"models":[{"value":"first"}]})),
        &mut Tx::default(),
    );
    state.toggle_agent_model_list();
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::RefreshAgentModels { force: false, .. })
    ));
    state.apply(
        menu(json!({"ok":false,"detail":"offline"})),
        &mut Tx::default(),
    );
    assert!(state.agent_menu_pending.is_empty());
    assert_eq!(state.agent_menu_error["acp"], "offline");
    assert_eq!(
        state.extagents_rows.as_ref().unwrap()[0].model_choices[0].value,
        "first"
    );
    assert!(state.agent_model_open);
    assert_eq!(
        state.agent_form.as_ref().unwrap().description.text,
        "Unsaved"
    );
}

#[test]
fn a_test_stop_targets_only_its_own_in_flight_request() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.test_agent("first", "config");
    let Action::TestAgent { mut cancel, .. } = actions.try_recv().unwrap() else {
        panic!()
    };
    state.cancel_agent_test("other");
    assert!(cancel.try_recv().is_err());
    state.cancel_agent_test("first");
    state.cancel_agent_test("first");
    assert_eq!(cancel.try_recv(), Ok(()));
    assert!(actions.try_recv().is_err());
    state.apply(
        Update::AgentTested {
            name: "first".into(),
            ok: false,
            detail: "cancelled".into(),
            cancelled: true,
        },
        &mut Tx::default(),
    );
    assert!(state.agent_busy.is_none());
    assert!(state.agent_test.is_none());
    assert!(state.agent_failed.is_empty());
}

#[test]
fn only_a_discovered_agent_needing_attention_offers_a_build_check() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    let mut row = agent_row_for("local");
    row.probe_status = "attention".into();
    assert!(!agent_can_build(&row));
    row.vendored = true;
    state.extagents_rows = Some(vec![row]);
    state.build_agent("local");
    assert!(matches!(actions.try_recv(), Ok(Action::BuildAgent { name }) if name == "local"));
    state.apply(
        Update::AgentBuildChecked {
            name: "local".into(),
            result: Ok(AgentBuild {
                building: false,
                detail: "missing wheel".into(),
            }),
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.extagents_rows.as_ref().unwrap()[0].probe_detail,
        "missing wheel"
    );
    assert!(!state.agent_install_watching);
    assert!(state.agent_busy.is_none());
}

#[test]
fn a_removal_is_asked_before_it_is_written() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.ask_remove_agent("codex");
    let dialog = state.app_confirm.as_ref().expect("the removal question");
    assert_eq!(dialog.title, "Remove");
    assert_eq!(dialog.body, "Take this agent off the roster?");
    assert_eq!(dialog.label, "Remove");
    assert!(matches!(
        &dialog.action,
        AppConfirmAction::RemoveAgent(name) if name == "codex"
    ));
    assert!(actions.try_recv().is_err());
    state.answer_app_confirm(false);
    assert!(state.app_confirm.is_none());
    assert!(actions.try_recv().is_err());
    state.ask_remove_agent("codex");
    state.answer_app_confirm(true);
    match actions.try_recv() {
        Ok(Action::RemoveAgent { name }) => assert_eq!(name, "codex"),
        _ => panic!("expected a RemoveAgent action"),
    }
    assert!(state.app_confirm.is_none());
}

#[test]
fn a_refusal_stays_on_the_agents_own_row() {
    let mut state = State::default();
    state.agent_busy = Some("codex".into());
    state.apply(
        Update::AgentSaved {
            name: "codex".into(),
            description: None,
            ok: false,
            detail: "the key was rejected.".into(),
            remedy: None,
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state
            .agent_failed
            .get("codex")
            .map(|failed| failed.detail.as_str()),
        Some("the key was rejected.")
    );
    assert!(state.agent_busy.is_none());
}

#[test]
fn the_three_questions_count_the_rows() {
    let mut state = State::default();
    let mut on = agent_row_for("codex");
    on.enabled = true;
    let mut avail = agent_row_for("gemini_cli");
    avail.configured = false;
    avail.enabled = false;
    avail.probe_status = "ready".into();
    let mut missing = agent_row_for("opencode");
    missing.configured = false;
    missing.enabled = false;
    missing.probe_status = "missing".into();
    state.extagents_rows = Some(vec![on, avail, missing]);
    assert_eq!(state.agent_filter_counts(), (3, 1, 1, 1));
    state.set_agent_filter(AgentFilter::Missing);
    let rows = state.agent_filtered_rows();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].name, "opencode");
    state.set_agent_filter(AgentFilter::On);
    let rows = state.agent_filtered_rows();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].name, "codex");
}

#[test]
fn a_preset_this_computer_can_install_is_offered_the_install() {
    let mut agent = agent_row_for("codex");
    agent.configured = false;
    agent.enabled = false;
    agent.probe_status = "missing".into();
    agent.installation = Some(AgentInstallation {
        availability: "auto".into(),
        reason: String::new(),
        method: Some("npx".into()),
        prepared: None,
        candidate_version: None,
        operation: None,
    });
    assert!(agent_can_install(&agent));
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.extagents_rows = Some(vec![agent]);
    state.install_agent("codex");
    match actions.try_recv() {
        Ok(Action::InstallAgent { preset }) => assert_eq!(preset, "codex"),
        _ => panic!("expected an InstallAgent action"),
    }
    assert!(state.agent_install_watching);
}

#[test]
fn an_agent_that_is_not_installable_is_not_offered_the_install() {
    let mut agent = agent_row_for("gemini_cli");
    agent.configured = false;
    agent.enabled = false;
    agent.installation = Some(AgentInstallation {
        availability: "excluded".into(),
        reason: "excluded".into(),
        method: None,
        prepared: None,
        candidate_version: None,
        operation: None,
    });
    assert!(!agent_can_install(&agent));
}

#[test]
fn the_list_is_read_again_while_an_install_runs() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.agent_install_watching = true;
    assert!(state.poll_agent_installs(10.0));
    match actions.try_recv() {
        Ok(Action::PollExtAgents) => {}
        _ => panic!("expected a PollExtAgents action"),
    }
    // The next read waits for the timer, so a poll does not pile up.
    assert!(!state.poll_agent_installs(10.5));
    assert!(state.poll_agent_installs(14.0));
}

#[test]
fn the_stage_of_a_row_follows_the_state_it_is_in() {
    let mut agent = agent_row_for("codex");
    assert_eq!(agent_stage(&agent), "live");
    agent.enabled = false;
    assert_eq!(agent_stage(&agent), "off");
    agent.configured = false;
    assert_eq!(agent_stage(&agent), "add");
    agent.builtin = true;
    assert_eq!(agent_stage(&agent), "builtin");
}
