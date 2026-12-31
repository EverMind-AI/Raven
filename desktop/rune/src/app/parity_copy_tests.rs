//! Shared attachment and machine error messages.

use super::*;

#[test]
fn attachment_pending_and_failed_use_the_shared_copy() {
    let (sender, _actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.connection = Connection::Online;
    state.selected = Some(Session::new("s1".into(), "One"));
    state.composer = TextEdit::new("hello");
    state.attachments.push(ComposerAttachment {
        name: "a.md".into(),
        path: String::new(),
        uploading: true,
        size: None,
    });
    state.send();
    let pending = crate::i18n::shared("gui.att.pending").expect("shared pending copy");
    let note = state.entries.last().expect("pending upload notice");
    assert!(matches!(note.role, Role::Notice));
    assert_eq!(note.text, pending);
    assert_eq!(
        note.notice.as_ref().expect("pending upload detail").detail,
        crate::i18n::shared_fill("gui.att.pending_body", &[("n", "1")])
    );

    state.apply(
        Update::AttachmentFailed {
            name: "a.md".into(),
            message: "boom".into(),
        },
        &mut Tx::default(),
    );
    assert!(state.attachments.is_empty());
    let failed = crate::i18n::shared_fill("gui.att.fail", &[("name", "a.md")]);
    let status = state
        .attach_status
        .as_deref()
        .expect("attachment failure copy");
    assert!(status.contains(&failed), "{status}");
    assert!(status.contains("boom"), "{status}");
}

#[test]
fn machine_removal_refusals_use_the_shared_copy() {
    let mut state = State::default();
    state.machine_busy = Some("lab-box".into());
    state.apply(
        Update::MachineRemoved(Box::new(MachineRemoved {
            removed: false,
            detail: "running on machine lab-box".into(),
            agents: Vec::new(),
        })),
        &mut Tx::default(),
    );
    let running = crate::i18n::shared_fill(
        "gui.machine.remove_running",
        &[("said", "running on machine lab-box")],
    );
    assert_eq!(state.machine_failed.get("lab-box"), Some(&running));

    state.machine_busy = Some("lab-box".into());
    state.apply(
        Update::MachineRemoved(Box::new(MachineRemoved {
            removed: false,
            detail: "registry is busy".into(),
            agents: Vec::new(),
        })),
        &mut Tx::default(),
    );
    let bad = crate::i18n::shared_fill(
        "gui.machine.remove_bad_said",
        &[("said", "registry is busy")],
    );
    assert_eq!(state.machine_failed.get("lab-box"), Some(&bad));
}

#[test]
fn open_model_and_plugin_failures_clear_their_busy_flags_and_use_shared_copy() {
    let mut state = State::default();
    state.opening = true;
    state.apply(Update::OpenFailed("gone".into()), &mut Tx::default());
    assert!(!state.opening);
    let said = crate::i18n::shared_fill("gui.op.open_failed", &[("detail", "gone")]);
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some(said.as_str())
    );

    state.model_busy = true;
    state.apply(
        Update::ModelSwitchFailed("refused".into()),
        &mut Tx::default(),
    );
    assert!(!state.model_busy);
    let said = crate::i18n::shared_fill("gui.op.switch_failed", &[("detail", "refused")]);
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some(said.as_str())
    );

    state.ext_busy = true;
    state.ext_packages_busy = true;
    state.apply(Update::OperationFailed("denied".into()), &mut Tx::default());
    assert!(!state.ext_busy);
    assert!(!state.ext_packages_busy);
    let said = crate::i18n::shared_fill("gui.plug.op_failed", &[("err", "denied")]);
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some(said.as_str())
    );

    state.ext_busy = true;
    state.apply(
        Update::PluginToast("Saved. It applies from the next turn.".into()),
        &mut Tx::default(),
    );
    assert!(!state.ext_busy);
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        Some("Saved. It applies from the next turn.")
    );
}

#[test]
fn approval_lapse_send_failure_and_inject_fallback_say_the_shared_copy() {
    let mut state = State::default();
    state.apply(
        Update::ApprovalClosed {
            id: "a1".into(),
            reason: "timeout".into(),
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        crate::i18n::shared("gui.confirm.lapsed").as_deref()
    );

    let mut state = State::default();
    state.selected = Some(Session::new("s1".into(), "One"));
    state.connection = Connection::Online;
    state.sending = true;
    state.apply(
        Update::SendFailed {
            session: "s1".into(),
            detail: "not connected".into(),
        },
        &mut Tx::default(),
    );
    assert!(!state.sending);
    let note = state.entries.last().expect("the send failure note");
    assert_eq!(
        note.text,
        crate::i18n::shared("gui.err.send").expect("shared send title")
    );
    assert_eq!(
        note.notice.as_ref().expect("note detail").detail,
        crate::i18n::shared("gui.err.disconnected").expect("shared disconnected detail")
    );

    state.sending = true;
    state.apply(
        Update::InjectFailed {
            session: "s1".into(),
            text: "still here".into(),
            move_on: Some("g1".into()),
            detail: "busy".into(),
        },
        &mut Tx::default(),
    );
    assert!(!state.sending);
    assert_eq!(state.queued_for(Some("s1"))[0].text, "still here");
    assert_eq!(
        state.queued_for(Some("s1"))[0].move_on.as_deref(),
        Some("g1")
    );
    let note = state.entries.last().expect("the queue note");
    assert_eq!(
        note.text,
        crate::i18n::shared("gui.err.queued").expect("shared queued title")
    );
}

#[test]
fn a_missing_subagent_surface_and_model_catalogue_say_their_shared_words() {
    let mut state = State::default();
    state.apply(
        Update::SubagentInstances {
            instances: Vec::new(),
            pending_handoff: 0,
            absent: true,
        },
        &mut Tx::default(),
    );
    assert!(state.subagent_instances_absent);

    state.model_busy = true;
    state.apply(Update::ModelsFailed, &mut Tx::default());
    assert!(state.models_failed);
    assert!(state.catalogue_failed());
    assert!(!state.model_busy);
    assert_eq!(
        state.notices.last().map(|notice| notice.text.as_str()),
        crate::i18n::shared("gui.model.provider_catalogue_failed").as_deref()
    );
}

#[test]
fn a_delivery_group_toggles_past_its_cap() {
    let mut state = State::default();
    let before = state.revision;
    state.toggle_artifacts(7);
    assert!(state.artifacts_open.contains(&7));
    assert!(state.revision > before);
    state.toggle_artifacts(7);
    assert!(!state.artifacts_open.contains(&7));
}

#[test]
fn a_failed_node_install_says_so_in_the_shared_sentence() {
    let mut state = State::default();
    state.machine_busy = Some("lab-box".into());
    state.apply(
        Update::MachineInstallStarted(Box::new(MachineInstallStarted {
            started: false,
            detail: "packages step failed".into(),
        })),
        &mut Tx::default(),
    );
    let said = crate::i18n::shared_fill(
        "gui.machine.install_bad_said",
        &[("said", "packages step failed")],
    );
    assert_eq!(state.machine_failed.get("lab-box"), Some(&said));

    state.machine_failed.clear();
    state.apply(
        Update::Machines(vec![MachineRow {
            id: "lab-box".into(),
            name: "Lab box".into(),
            transport: "ssh".into(),
            state: "idle".into(),
            detail: String::new(),
            agents: 0,
            node_version: None,
            node_current: false,
            auth: None,
            install: Some(crate::protocol::MachineInstall {
                running: false,
                ok: Some(false),
                detail: "node install failed".into(),
            }),
            paths: Vec::new(),
            problems: Vec::new(),
            agents_here: Vec::new(),
            agents_off_here: Vec::new(),
        }]),
        &mut Tx::default(),
    );
    let said = crate::i18n::shared_fill(
        "gui.machine.install_bad_said",
        &[("said", "node install failed")],
    );
    assert_eq!(state.machine_failed.get("lab-box"), Some(&said));
}
