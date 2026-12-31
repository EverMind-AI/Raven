//! View persistence, upgrade recovery and machine connection tests.

use super::*;

fn temp_prefs(name: &str) -> (std::path::PathBuf, rune::prefs::Prefs) {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-parity-prefs-{}-{name}",
        std::process::id()
    ));
    let _ = std::fs::remove_dir_all(&dir);
    let prefs = rune::prefs::Prefs::at(dir.join("prefs.json"));
    (dir, prefs)
}

#[test]
fn desk_palette_open_is_remembered_per_conversation_with_a_cap_and_legacy_boolean() {
    let (dir, prefs) = temp_prefs("desk-open");
    let mut state = State::default();
    state.adopt_prefs(prefs);
    state.selected = Some(Session::new("a".into(), "A"));
    state.toggle_desk();
    assert!(state.desk_palette_visible());
    let saved = rune::prefs::Prefs::at(dir.join("prefs.json"));
    let raw: String = saved
        .get(PREFS_DESK_OPEN)
        .expect("the desk open map is stored");
    let value: Value = serde_json::from_str(&raw).expect("desk open JSON");
    assert_eq!(value["a"]["open"], true);
    assert!(value["a"]["at"].as_u64().is_some_and(|at| at > 0));

    state.toggle_desk();
    assert!(!state.desk_palette_visible());
    let saved = rune::prefs::Prefs::at(dir.join("prefs.json"));
    let raw: String = saved.get(PREFS_DESK_OPEN).expect("the map is updated");
    let value: Value = serde_json::from_str(&raw).expect("desk open JSON");
    assert_eq!(value["a"]["open"], false);

    let mut reopened = State::default();
    reopened.adopt_prefs(rune::prefs::Prefs::at(dir.join("prefs.json")));
    assert_eq!(reopened.desk_palette_stated(Some("a")), Some(false));
    std::fs::remove_dir_all(&dir).ok();

    let (legacy_dir, mut legacy) = temp_prefs("desk-open-legacy");
    legacy.set(PREFS_DESK_OPEN, "true").expect("legacy boolean");
    let mut legacy_state = State::default();
    legacy_state.adopt_prefs(legacy);
    assert_eq!(legacy_state.desk_palette_stated(Some("a")), None);
    legacy_state.selected = Some(Session::new("a".into(), "A"));
    legacy_state.toggle_desk();
    let saved = rune::prefs::Prefs::at(legacy_dir.join("prefs.json"));
    let raw: String = saved.get(PREFS_DESK_OPEN).expect("the map is written");
    let value: Value = serde_json::from_str(&raw).expect("desk open JSON");
    assert_eq!(value["a"]["open"], true);
    std::fs::remove_dir_all(&legacy_dir).ok();

    let (cap_dir, cap_prefs) = temp_prefs("desk-open-cap");
    let mut capped = State::default();
    capped.adopt_prefs(cap_prefs);
    for index in 0..55 {
        capped.write_desk_palette(Some(&format!("s{index}")), true);
    }
    assert_eq!(capped.desk_open_rows.len(), DESK_OPEN_CAP);
    assert!(!capped.desk_open_rows.contains_key("s0"));
    assert!(capped.desk_open_rows.contains_key("s54"));
    assert_eq!(capped.desk_palette_stated(Some("s0")), None);
    assert_eq!(capped.desk_palette_stated(Some("s54")), Some(true));
    let saved = rune::prefs::Prefs::at(cap_dir.join("prefs.json"));
    let raw: String = saved.get(PREFS_DESK_OPEN).expect("capped map");
    let value: Value = serde_json::from_str(&raw).expect("desk open JSON");
    assert_eq!(
        value.as_object().map(serde_json::Map::len),
        Some(DESK_OPEN_CAP)
    );
    std::fs::remove_dir_all(&cap_dir).ok();
}

#[test]
fn a_draft_desk_answer_is_not_stored_until_it_becomes_a_conversation() {
    let (dir, prefs) = temp_prefs("desk-open-draft");
    let mut state = State::default();
    state.adopt_prefs(prefs);
    state.toggle_desk();
    assert_eq!(state.desk_palette_stated(None), Some(true));
    let saved = rune::prefs::Prefs::at(dir.join("prefs.json"));
    assert!(saved.get::<String>(PREFS_DESK_OPEN).is_none());
    state.adopt_desk_palette("a");
    assert_eq!(state.desk_palette_stated(Some("a")), Some(true));
    let saved = rune::prefs::Prefs::at(dir.join("prefs.json"));
    let raw: String = saved.get(PREFS_DESK_OPEN).expect("adopted map");
    let value: Value = serde_json::from_str(&raw).expect("desk open JSON");
    assert_eq!(value["a"]["open"], true);
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn old_session_view_preferences_are_ignored_without_dropping_other_prefs() {
    let (dir, mut prefs) = temp_prefs("legacy-session-view");
    prefs
        .set(
            PREFS_LOOK,
            r#"{"theme":"dark","codeFont":"jetbrains","motion":"off","avatar":"flat"}"#,
        )
        .expect("look");
    prefs
        .set(
            "raven.session.view.a",
            r#"{"desk_open":true,"desk_palette_open":true,"desk_palette_dismissed":false,"desk_tab":"tasks","desk_palette_x":0.0,"desk_palette_y":0.0,"desk_panes":[],"dag_selected":"run-old"}"#,
        )
        .expect("legacy view");
    let mut state = State::default();
    state.adopt_prefs(prefs);
    assert_eq!(state.theme, Theme::Dark);
    assert!(state.reduce_motion);
    assert!(state.avatar_style == AvatarStyle::Flat);
    assert!(state.desk_open_rows.is_empty());
    assert_eq!(state.desk_palette_stated(Some("a")), None);
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn an_upgrade_mark_restores_the_card_and_clears_on_its_outcomes() {
    let (dir, prefs) = temp_prefs("upgrade-mark");
    let mut state = State::default();
    state.adopt_prefs(prefs);
    state.save_upgrade_mark(Some("1.5"));
    let saved = rune::prefs::Prefs::at(dir.join("prefs.json"));
    let raw: String = saved.get(PREFS_UPGRADE_MARK).expect("mark saved");
    let value: Value = serde_json::from_str(&raw).expect("mark JSON");
    assert_eq!(value["to"], "1.5");
    assert!(value["t0"].as_u64().is_some_and(|t0| t0 > 0));

    let mut reopened = State::default();
    reopened.adopt_prefs(rune::prefs::Prefs::at(dir.join("prefs.json")));
    let card = reopened.upgrade_card.as_ref().expect("the card comes back");
    assert!(card.failure.is_none());
    assert_eq!(
        reopened.upgrade_mark_active().and_then(|mark| mark.to),
        Some("1.5".to_owned())
    );
    reopened.latest_version = Some("1.5".into());
    reopened.ask_upgrade();
    assert!(
        reopened.app_confirm.is_none(),
        "a running upgrade is not offered again"
    );
    assert!(reopened.upgrade_card.is_some());

    reopened.apply(Update::Connected, &mut Tx::default());
    assert!(reopened.upgrade_card.is_none());
    assert!(reopened.upgrade_mark_active().is_none());
    let saved = rune::prefs::Prefs::at(dir.join("prefs.json"));
    assert!(saved.get::<String>(PREFS_UPGRADE_MARK).is_none());
    std::fs::remove_dir_all(&dir).ok();

    let (flow_dir, flow_prefs) = temp_prefs("upgrade-flow");
    let mut flow = State::default();
    flow.adopt_prefs(flow_prefs);
    flow.upgrade_card = Some(UpgradeCard {
        text: "Upgrading Raven...".into(),
        progress: None,
        failure: None,
    });
    flow.apply(
        Update::UpgradeInfo {
            message: "Upgrade started.".into(),
            to: "2.0".into(),
        },
        &mut Tx::default(),
    );
    let saved = rune::prefs::Prefs::at(flow_dir.join("prefs.json"));
    let raw: String = saved.get(PREFS_UPGRADE_MARK).expect("mark saved on start");
    let value: Value = serde_json::from_str(&raw).expect("mark JSON");
    assert_eq!(value["to"], "2.0");
    flow.apply(
        Update::UpgradeFailed {
            reason: None,
            detail: "failed".into(),
            command: None,
        },
        &mut Tx::default(),
    );
    assert!(flow.upgrade_mark_active().is_none());
    let saved = rune::prefs::Prefs::at(flow_dir.join("prefs.json"));
    assert!(saved.get::<String>(PREFS_UPGRADE_MARK).is_none());
    std::fs::remove_dir_all(&flow_dir).ok();

    let (expired_dir, mut expired) = temp_prefs("upgrade-expired");
    let old = crate::clock::now_ms().saturating_sub(UPGRADE_MARK_CEILING_MS + 1_000);
    let expired_raw = json!({"to": "1.5", "t0": old}).to_string();
    expired
        .set(PREFS_UPGRADE_MARK, expired_raw.as_str())
        .expect("expired mark");
    let mut stale = State::default();
    stale.adopt_prefs(expired);
    assert!(stale.upgrade_card.is_none());
    assert!(stale.upgrade_mark_active().is_none());
    std::fs::remove_dir_all(&expired_dir).ok();
}

#[test]
fn machine_connect_tracks_its_countdown_cancel_and_stopped_states() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.clock_s = 10.0;
    state.open_machine_connect("lab-box");
    while actions.try_recv().is_ok() {}
    state.connect_preset_with_cwd("lab-box", "codex", "");
    let (machine, preset, generation, mut cancel) = match actions.try_recv() {
        Ok(Action::ConnectPresetOnMachine {
            machine,
            preset,
            generation,
            cancel,
            ..
        }) => (machine, preset, generation, cancel),
        _ => panic!("expected ConnectPresetOnMachine"),
    };
    assert_eq!(machine, "lab-box");
    assert_eq!(preset, "codex");
    assert!(state.machine_connect_busy());
    assert_eq!(state.machine_connect_elapsed(), 0);
    assert!(state.poll_clock(13.0));
    assert_eq!(state.machine_connect_elapsed(), 3);

    state.cancel_machine_connect();
    assert!(state.machine_connect_cancelling);
    assert!(cancel.try_recv().is_ok());
    assert!(state.machine_connect_cancelling);
    state.apply(
        Update::MachineConnectLate { generation },
        &mut Tx::default(),
    );
    assert!(state.machine_connect_late);
    assert!(!state.machine_connect_cancelling);
    state.apply(
        Update::MachineConnectStopped {
            generation,
            stopped: MachineConnectStopped::Missed,
        },
        &mut Tx::default(),
    );
    assert!(!state.machine_connect_busy());
    assert_eq!(
        state.machine_connect_stopped,
        Some(MachineConnectStopped::Missed)
    );
    assert!(state.preset_busy.is_none());
    assert!(state.machine_connect.is_some());
}

#[test]
fn machine_connect_reconnect_and_outcomes_update_the_form_and_toasts() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.open_machine_connect("lab-box");
    while actions.try_recv().is_ok() {}
    state.reconnect_preset_on_machine("lab-box", "codex@lab-box");
    let (name, generation) = match actions.try_recv() {
        Ok(Action::ReconnectPresetOnMachine {
            name, generation, ..
        }) => (name, generation),
        _ => panic!("expected ReconnectPresetOnMachine"),
    };
    assert_eq!(name, "codex@lab-box");
    state.apply(
        Update::PresetConnected {
            generation,
            kind: MachineConnectKind::Reconnect,
            name: "codex@lab-box".into(),
            ok: true,
            detail: String::new(),
            cancelled: false,
            late: false,
        },
        &mut Tx::default(),
    );
    assert!(state.machine_connect.is_none());
    assert_eq!(state.machine_selected.as_deref(), Some("lab-box"));
    assert!(
        state
            .notices
            .last()
            .is_some_and(|notice| { notice.text.contains("codex@lab-box") })
    );

    state.open_machine_connect("lab-box");
    while actions.try_recv().is_ok() {}
    state.connect_preset_with_cwd("lab-box", "codex", "");
    let generation = match actions.try_recv() {
        Ok(Action::ConnectPresetOnMachine { generation, .. }) => generation,
        _ => panic!("expected ConnectPresetOnMachine"),
    };
    state.apply(
        Update::PresetConnected {
            generation,
            kind: MachineConnectKind::Connect,
            name: "codex@lab-box".into(),
            ok: false,
            detail: "no answer".into(),
            cancelled: true,
            late: false,
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.machine_connect_stopped,
        Some(MachineConnectStopped::Cancelled)
    );
    assert!(state.machine_connect_failed.is_none());

    state.apply(
        Update::PresetConnected {
            generation,
            kind: MachineConnectKind::Connect,
            name: "codex@lab-box".into(),
            ok: false,
            detail: "refused".into(),
            cancelled: false,
            late: false,
        },
        &mut Tx::default(),
    );
    assert_eq!(state.machine_connect_failed.as_deref(), Some("refused"));
    assert!(state.machine_connect_stopped.is_none());

    state.close_machine_connect();
    state.apply(
        Update::PresetConnected {
            generation,
            kind: MachineConnectKind::Connect,
            name: "codex@lab-box".into(),
            ok: false,
            detail: "refused".into(),
            cancelled: false,
            late: false,
        },
        &mut Tx::default(),
    );
    assert!(
        state
            .notices
            .last()
            .is_some_and(|notice| { notice.text.contains("codex@lab-box") })
    );
}
