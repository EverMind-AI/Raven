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
