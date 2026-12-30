//! Tests for draft behavior.

use super::*;

fn online() -> (State, tokio::sync::mpsc::UnboundedReceiver<Action>) {
    let mut state = State::default();
    state.connection = Connection::Online;
    let (sender, actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    (state, actions)
}

fn drain(actions: &mut tokio::sync::mpsc::UnboundedReceiver<Action>) -> Vec<Action> {
    std::iter::from_fn(|| actions.try_recv().ok()).collect()
}

fn staged_draft() -> (State, tokio::sync::mpsc::UnboundedReceiver<Action>) {
    let (mut state, mut actions) = online();
    state.start_draft(Some("/work/notes".into()));
    drain(&mut actions);
    state.model_busy = false;
    state.knowledge_bases = Some(Vec::new());
    state.toggle_knowledge_base("kb-a");
    state.choose_model("acme-chat-1", "acme");
    state.set_tier("high");
    state.set_effort(Some("low".into()));
    state.choose_permission("full");
    state.composer = TextEdit::new("hello");
    (state, actions)
}

#[test]
fn the_draft_holds_every_pick_until_the_first_message() {
    let (mut state, mut actions) = staged_draft();
    assert!(state.selected.is_none());
    let draft = state.draft.as_ref().expect("a draft is open");
    assert_eq!(draft.workdir.as_deref(), Some("/work/notes"));
    assert_eq!(draft.knowledge, ["kb-a"]);
    assert_eq!(
        draft
            .model
            .as_ref()
            .map(|(model, provider)| (model.as_str(), provider.as_str())),
        Some(("acme-chat-1", "acme"))
    );
    assert_eq!(draft.tier.as_deref(), Some("high"));
    assert_eq!(draft.effort.as_deref(), Some("low"));
    assert_eq!(draft.permission.as_deref(), Some("full"));
    assert_eq!(state.knowledge_pick, ["kb-a"]);
    assert_eq!(state.tier_mode.as_deref(), Some("high"));
    assert_eq!(state.effort.as_deref(), Some("low"));
    assert_eq!(state.permission, "full");
    let queued = drain(&mut actions);
    for action in &queued {
        assert!(
            !matches!(
                action,
                Action::New { .. }
                    | Action::SetKnowledge { .. }
                    | Action::ChoosePermission { .. }
                    | Action::SetTier { .. }
                    | Action::SetEffort { .. }
                    | Action::ChooseModel { .. }
            ),
            "a draft pick must not reach the gateway"
        );
    }
    state.send();
    assert!(state.sending);
    let sent: Vec<_> = drain(&mut actions)
        .into_iter()
        .filter(|action| matches!(action, Action::New { .. }))
        .collect();
    assert_eq!(sent.len(), 1, "one send asks for one conversation");
    match &sent[0] {
        Action::New {
            workdir,
            knowledge_bases,
            model,
            tier,
            effort,
            permission,
            text,
            media,
            move_on,
        } => {
            assert_eq!(workdir.as_deref(), Some("/work/notes"));
            assert_eq!(knowledge_bases, &vec!["kb-a".to_owned()]);
            assert_eq!(model, &Some(("acme-chat-1".to_owned(), "acme".to_owned())));
            assert_eq!(tier.as_deref(), Some("high"));
            assert_eq!(effort.as_deref(), Some("low"));
            assert_eq!(permission.as_deref(), Some("full"));
            assert_eq!(text, "hello");
            assert!(media.is_empty());
            assert!(move_on.is_none());
        }
        _ => panic!("the first send creates the staged conversation"),
    }
    assert_eq!(state.composer.text, "hello");
}

#[test]
fn a_failed_draft_send_keeps_the_draft_and_the_retry_dispatches_once() {
    let (mut state, mut actions) = staged_draft();
    state.send();
    drain(&mut actions);
    state.apply(
        Update::Failed("The gateway refused session.create (-32602).".into()),
        &mut Tx::default(),
    );
    assert!(state.draft.is_some());
    assert!(state.selected.is_none());
    assert!(!state.sending);
    assert_eq!(state.composer.text, "hello");
    let draft = state.draft.as_ref().expect("the draft survives");
    assert_eq!(draft.workdir.as_deref(), Some("/work/notes"));
    assert_eq!(draft.knowledge, ["kb-a"]);
    assert_eq!(draft.tier.as_deref(), Some("high"));
    assert_eq!(draft.effort.as_deref(), Some("low"));
    assert_eq!(draft.permission.as_deref(), Some("full"));
    state.retry_turn();
    assert!(state.sending);
    let sent: Vec<_> = drain(&mut actions)
        .into_iter()
        .filter(|action| matches!(action, Action::New { .. }))
        .collect();
    assert_eq!(sent.len(), 1, "a retry sends once");
    assert!(matches!(sent[0], Action::New { .. }));
    state.send();
    assert!(
        drain(&mut actions).is_empty(),
        "a second press during the retry does not send again"
    );
}

#[test]
fn the_promoted_draft_keeps_its_text_until_the_turn_is_accepted() {
    let (mut state, mut actions) = staged_draft();
    state.send();
    drain(&mut actions);
    state.apply(
        Update::Opened {
            session: Session::new("tui:new1".into(), ""),
            messages: Vec::new(),
            knowledge: vec!["kb-a".into()],
        },
        &mut Tx::default(),
    );
    assert!(state.draft.is_none());
    assert_eq!(
        state.selected.as_ref().map(|session| session.id.as_str()),
        Some("tui:new1")
    );
    assert_eq!(state.composer.text, "hello");
    assert_eq!(state.last_ask.as_deref(), Some("hello"));
    assert_eq!(state.knowledge_pick, ["kb-a"]);
    assert!(
        state.sending,
        "the first send is still in flight until its answer lands"
    );
    drain(&mut actions);
    state.apply(
        Update::Failed("The gateway refused turn.send.".into()),
        &mut Tx::default(),
    );
    assert!(!state.sending);
    assert!(state.draft.is_none());
    assert_eq!(state.composer.text, "hello");
    assert_eq!(state.last_ask.as_deref(), Some("hello"));
    drain(&mut actions);
    state.retry_turn();
    assert!(state.sending);
    let sent: Vec<_> = drain(&mut actions)
        .into_iter()
        .filter(|action| matches!(action, Action::Send { .. }))
        .collect();
    assert_eq!(sent.len(), 1, "a failed first turn is retried once");
    match &sent[0] {
        Action::Send { session, text, .. } => {
            assert_eq!(session, "tui:new1");
            assert_eq!(text, "hello");
        }
        _ => panic!("a retry after creation sends to the created session"),
    }
    state.retry_turn();
    assert!(
        drain(&mut actions).is_empty(),
        "a second retry while sending is ignored"
    );
}

#[test]
fn an_accepted_first_turn_clears_the_composer_and_starts_the_turn() {
    let (mut state, mut actions) = staged_draft();
    state.send();
    drain(&mut actions);
    state.apply(
        Update::Opened {
            session: Session::new("tui:new1".into(), ""),
            messages: Vec::new(),
            knowledge: vec!["kb-a".into()],
        },
        &mut Tx::default(),
    );
    drain(&mut actions);
    state.apply(
        Update::Sent {
            text: "hello".into(),
            turn: "turn-1".into(),
            injected: false,
            media: Vec::new(),
        },
        &mut Tx::default(),
    );
    assert_eq!(state.composer.text, "");
    assert!(!state.sending);
    assert!(state.running);
    assert_eq!(state.turn.as_deref(), Some("turn-1"));
}

#[test]
fn staged_picks_hold_when_late_reads_arrive() {
    let (mut state, _actions) = staged_draft();
    state.apply(
        Update::Models(ModelOptions {
            model: "default-model".into(),
            provider: "other".into(),
            providers: Vec::new(),
            oauth_completed_attempts: BTreeMap::new(),
        }),
        &mut Tx::default(),
    );
    state.apply(
        Update::Tier {
            mode: Some("medium".into()),
            options: Vec::new(),
        },
        &mut Tx::default(),
    );
    state.apply(
        Update::Effort {
            effort: None,
            default_effort: Some("medium".into()),
            options: Vec::new(),
        },
        &mut Tx::default(),
    );
    state.apply(
        Update::Permission {
            mode: "smart".into(),
        },
        &mut Tx::default(),
    );
    let models = state.models.as_ref().expect("models are loaded");
    assert_eq!(models.model, "acme-chat-1");
    assert_eq!(models.provider, "acme");
    assert_eq!(state.tier_mode.as_deref(), Some("high"));
    assert_eq!(state.effort.as_deref(), Some("low"));
    assert_eq!(state.permission, "full");
}
