//! Retain in-flight conversations while another session owns the window.

use super::*;

impl State {
    pub(super) fn show_session(
        &mut self,
        session: Session,
        messages: Option<Vec<StoredMessage>>,
        knowledge: Vec<String>,
        tx: &mut Tx,
    ) {
        let parked = self.background.parked.remove(&session.id);
        if messages.is_none() && parked.is_none() {
            // The backlog overflowed between the click and the worker's reply.
            self.opening = self.dispatch(Action::Open(session));
            return;
        }
        self.background.badges.remove(&session.id);
        let cached = if messages.is_none() { parked } else { None };
        let previous = self.selected.as_ref().map(|entry| entry.id.clone());
        let changed = previous.as_deref() != Some(session.id.as_str());
        if changed {
            self.park_session();
            self.session_pages.clear();
            self.workspace_root = None;
            self.workspace_path.clear();
            self.workspace_entries = None;
            self.workspace_change = None;
            self.workspace_status = None;
            self.clear_workspace_file();
            self.desk_seen_deliverables.clear();
            self.desk_unseen_deliverables.clear();
            self.last_ask = None;
            self.turn_index = 0;
            self.context_used = 0;
            self.context_max = 0;
            self.context_parts = None;
            self.context_menu_open = false;
            self.reset_transcript();
            self.trajectory_export_job = None;
            self.trajectory_export_status = None;
            self.trajectory_export_notice = None;
            self.trajectory_export_busy = false;
            self.desk_changes.clear();
            self.desk_seen_changes.clear();
            self.desk_unseen_changes.clear();
            self.desk_panes.clear();
            self.desk_solo = None;
            self.desk_deliverables = None;
            self.desk_busy = false;
            self.desk_status = None;
            self.composer_status = None;
            self.composer_confirm_clear = false;
            self.slash_busy = false;
            self.attachments.clear();
            self.seen_deliverables.clear();
            self.queue_edit_index = None;
            self.model_picker_open = false;
            self.model_search = TextEdit::new("");
            self.tier_mode = None;
            self.tier_options.clear();
            self.effort = None;
            self.effort_default = None;
            self.effort_options.clear();
            self.attach_open = false;
            self.attach_input = TextEdit::new("");
            self.attach_status = None;
            self.history_index = None;
            self.history_draft.clear();
            self.templates_open = false;
            self.template_selected = None;
            self.template_pages = None;
            self.template_pages_busy = false;
            self.templates_status = None;
            self.confirm = None;
            self.ask_busy = false;
            self.ask_error = None;
            let draft = self
                .drafts
                .remove(&session.id)
                .unwrap_or_else(|| TextEdit::new(""));
            if let Some(key) = previous {
                self.drafts
                    .insert(key, std::mem::replace(&mut self.composer, draft));
            } else {
                self.composer = draft;
            }
        }
        self.knowledge_pick = knowledge;
        self.reset_requests();
        self.entries.clear();
        self.selected = None;
        self.finish_turn();
        self.turn_start = None;
        self.reset_session_events(&session.id);
        self.running = session.running;
        self.revision += 1;
        if changed {
            self.confirm = self.background.confirms.remove(&session.id);
        }
        self.background.subscription_lost = false;
        self.selected = Some(session);
        self.update_session_row();
        self.refile_questions();
        self.task_epoch += 1;
        if changed {
            self.task_rows.clear();
            self.reset_dag();
            if self.dag_open {
                self.load_dag_runs();
            }
            if self.subagent_roster.is_none() {
                self.roster_requested = false;
            }
        }
        let epoch = self.task_epoch;
        let _ = self.dispatch(Action::LoadTasks { epoch });
        self.model_busy = self.dispatch(Action::LoadModels);
        self.session_options_busy = self.dispatch(Action::LoadSessionOptions);
        self.permission_busy = self.dispatch(Action::LoadPermission);
        let _ = self.dispatch(Action::LoadArtifacts { seed: true });
        if let Some(saved) = cached {
            self.resume_session(saved);
        } else {
            self.restore_messages(messages.unwrap_or_default());
        }
        self.drain_queue();
        if !self.reveal_jump(tx) && !self.reveal_turn(tx) {
            tx.scroll_to_bottom_instant("conversation");
        }
        if changed {
            tx.focus("composer", false);
        }
    }
}

// Match the served page's backlog limit. A partial stream is not a transcript.
const BACKLOG_CAP: usize = 4000;

#[derive(Default)]
pub(super) struct Background {
    parked: BTreeMap<String, Parked>,
    badges: BTreeMap<String, Unread>,
    pub(super) confirms: BTreeMap<String, ConfirmRequest>,
    pub(super) replaying: bool,
    subscription_lost: bool,
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub(crate) enum Unread {
    Done,
    Failed,
}

struct Parked {
    entries: Vec<Entry>,
    live: Option<usize>,
    tools: BTreeMap<String, ToolCall>,
    messages: BTreeMap<usize, u64>,
    turn: Option<String>,
    latest_turn: Option<String>,
    turn_index: u64,
    turn_start: Option<usize>,
    started: Option<f64>,
    seed: u64,
    episode: events::Episode,
    knowledge: Vec<String>,
    last_ask: Option<String>,
    pages: Vec<PageRow>,
    changes: Vec<DeskChange>,
    seen_files: Vec<String>,
    unseen_files: Vec<String>,
    seen: Vec<String>,
    unseen: Vec<String>,
    deliverables: Vec<String>,
    tasks: Vec<TaskRow>,
    context: (u64, u64, Option<CtxParts>),
    events: Vec<TurnEvent>,
    silent: bool,
    running: bool,
}

impl State {
    pub(super) fn is_parked(&self, key: &str) -> bool {
        self.background.parked.contains_key(key)
    }

    pub(crate) fn unread(&self, key: &str) -> Option<Unread> {
        self.background.badges.get(key).copied()
    }

    fn park_session(&mut self) {
        use std::mem::take;
        let Some(session) = &self.selected else {
            return;
        };
        if let Some(request) = self.confirm.take() {
            self.background.confirms.insert(session.id.clone(), request);
        }
        if !self.running
            || self.connection != Connection::Online
            || self.background.subscription_lost
        {
            return;
        }
        let silent = self
            .entries
            .last()
            .and_then(|entry| entry.notice.as_ref())
            .is_some_and(|notice| notice.kind == "silent_turn");
        let parked = Parked {
            entries: take(&mut self.entries),
            live: self.live,
            tools: take(&mut self.tools),
            messages: take(&mut self.message_entries),
            latest_turn: self.turn.clone(),
            turn: self.turn.take(),
            turn_index: self.turn_index,
            turn_start: self.turn_start,
            started: self.turn_started,
            seed: self.turn_verb_seed,
            episode: take(&mut self.realtime.episode),
            knowledge: take(&mut self.knowledge_pick),
            last_ask: self.last_ask.take(),
            pages: take(&mut self.session_pages),
            changes: take(&mut self.desk_changes),
            seen_files: take(&mut self.desk_seen_deliverables),
            unseen_files: take(&mut self.desk_unseen_deliverables),
            seen: take(&mut self.desk_seen_changes),
            unseen: take(&mut self.desk_unseen_changes),
            deliverables: take(&mut self.seen_deliverables),
            tasks: take(&mut self.task_rows),
            context: (self.context_used, self.context_max, self.context_parts),
            events: Vec::new(),
            silent,
            running: true,
        };
        self.background.parked.insert(session.id.clone(), parked);
    }

    fn resume_session(&mut self, saved: Parked) {
        self.entries = saved.entries;
        self.live = saved.live;
        self.tools = saved.tools;
        self.message_entries = saved.messages;
        self.turn = saved.turn;
        self.turn_index = saved.turn_index;
        self.turn_start = saved.turn_start;
        self.turn_started = saved.started;
        self.turn_verb_seed = saved.seed;
        self.realtime.episode = saved.episode;
        self.knowledge_pick = saved.knowledge;
        self.last_ask = saved.last_ask;
        self.session_pages = saved.pages;
        self.desk_changes = saved.changes;
        self.desk_seen_deliverables = saved.seen_files;
        self.desk_unseen_deliverables = saved.unseen_files;
        self.desk_seen_changes = saved.seen;
        self.desk_unseen_changes = saved.unseen;
        self.seen_deliverables = saved.deliverables;
        self.task_rows = saved.tasks;
        (self.context_used, self.context_max, self.context_parts) = saved.context;
        self.running = true;
        // A completion can be followed by a delegated turn in the same
        // backlog. Only the final state may release a queued message.
        self.background.replaying = true;
        for event in saved.events {
            self.event(event);
        }
        self.background.replaying = false;
        self.update_session_row();
    }

    pub(super) fn evict_session(&mut self, id: &str) {
        self.background.parked.remove(id);
    }

    pub(super) fn forget_session(&mut self, id: &str) {
        self.evict_session(id);
        self.background.badges.remove(id);
        self.background.confirms.remove(id);
        self.approvals
            .retain(|_, a| a.conversation_id.as_deref() != Some(id));
        self.clarify_queue.retain(|q| q.conversation_id != id);
        self.credential_queue.retain(|q| q.conversation_id != id);
    }

    pub(super) fn receive_confirm(&mut self, request: ConfirmRequest) {
        if let Some(owner) = request.conversation_id.as_ref().filter(|id| !id.is_empty())
            && self.selected.as_ref().map(|s| &s.id) != Some(owner)
        {
            self.background.confirms.insert(owner.clone(), request);
        } else {
            self.ask_error = None;
            self.confirm = Some(request);
        }
    }

    pub(super) fn merge_sessions(&mut self, mut rows: Vec<Session>) {
        for old in &self.sessions {
            if let Some(parked) = self.background.parked.get(&old.id) {
                if let Some(row) = rows.iter_mut().find(|s| s.id == old.id) {
                    row.running = parked.running;
                } else {
                    rows.push(old.clone());
                }
            }
        }
        self.sessions = rows;
    }

    pub(super) fn session_event(&mut self, session: String, event: TurnEvent) {
        let active = self.selected.as_ref().filter(|s| s.id == session);
        if matches!(
            event,
            TurnEvent::Error {
                code: Some(-32016),
                ..
            }
        ) {
            // The Gateway closed the subscription, not the turn. Never resume
            // a partial transcript or override a switch already in flight.
            if let Some(active) = active {
                self.background.subscription_lost = true;
                if !self.opening {
                    self.opening = self.dispatch(Action::Open(active.clone()));
                }
            } else {
                self.evict_session(&session);
            }
            return;
        }
        if active.is_some() {
            self.event(event);
            return;
        }
        match &event {
            TurnEvent::User {
                target: Some(_), ..
            }
            | TurnEvent::Started {
                target: Some(_), ..
            }
            | TurnEvent::Injected {
                target: Some(_), ..
            }
            | TurnEvent::Token {
                target: Some(_), ..
            }
            | TurnEvent::Notice {
                target: Some(_), ..
            }
            | TurnEvent::Complete {
                target: Some(_), ..
            }
            | TurnEvent::Error {
                target: Some(_), ..
            } => return,
            // Cron is fanned out on every subscription, including the active one.
            TurnEvent::CronDelivered { .. } | TurnEvent::CronMissed { .. } => return,
            TurnEvent::Named { session_id, title } if session_id == &session => {
                if let Some(row) = self.sessions.iter_mut().find(|s| s.id == session) {
                    row.title.clone_from(title);
                }
            }
            _ => {}
        }
        let parked = self.background.parked.get_mut(&session);
        let mut running = None;
        if let Some(active) = parked.as_ref().and_then(|p| p.latest_turn.as_deref()) {
            let ended = match &event {
                TurnEvent::Complete { turn_id, .. } => Some(turn_id.as_str()),
                TurnEvent::Error { turn_id, .. } => turn_id.as_deref(),
                _ => None,
            };
            if ended.is_some_and(|id| !id.is_empty() && id != active) {
                return;
            }
        }
        match &event {
            TurnEvent::User { .. } | TurnEvent::Started { .. } => running = Some(true),
            TurnEvent::Complete { .. } | TurnEvent::Error { .. } => {
                running = Some(false);
                let silent = matches!(event, TurnEvent::Complete { .. })
                    && parked.as_ref().is_some_and(|s| s.silent);
                if !silent {
                    let badge = match &event {
                        TurnEvent::Error {
                            message, reason, ..
                        } if message != "turn_cancelled"
                            && reason.as_deref() != Some("cancelled_by_client") =>
                        {
                            Unread::Failed
                        }
                        _ => Unread::Done,
                    };
                    self.background.badges.insert(session.clone(), badge);
                }
                self.background.confirms.remove(&session);
            }
            _ => {}
        }
        if let Some(running) = running
            && let Some(row) = self.sessions.iter_mut().find(|s| s.id == session)
        {
            row.running = running;
        }
        let Some(parked) = parked else { return };
        if parked.events.len() >= BACKLOG_CAP {
            self.background.parked.remove(&session);
            return;
        }
        if let Some(running) = running {
            parked.running = running;
            parked.silent = false;
            if let TurnEvent::User { turn_id, .. } | TurnEvent::Started { turn_id, .. } = &event {
                parked.latest_turn = Some(turn_id.clone());
            }
        } else if let TurnEvent::Notice {
            kind,
            transient: false,
            ..
        } = &event
        {
            parked.silent = kind == "silent_turn";
        }
        parked.events.push(event);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::sync::mpsc;

    fn session(id: &str) -> Session {
        Session::new(id.into(), id)
    }

    fn open(state: &mut State, id: &str) {
        state.apply(
            Update::Opened {
                session: session(id),
                messages: vec![],
                knowledge: vec![],
            },
            &mut Tx::default(),
        );
    }

    fn emit(state: &mut State, id: &str, kind: &str, payload: Value) {
        let event = serde_json::from_value(json!({"type":kind,"payload":payload})).unwrap();
        state.apply(
            Update::SessionEvent {
                session: id.into(),
                event,
            },
            &mut Tx::default(),
        );
    }

    fn setup() -> (State, mpsc::UnboundedReceiver<Action>) {
        let (sender, rx) = mpsc::unbounded_channel();
        let mut state = State::default();
        state.commands = Some(sender);
        state.connection = Connection::Online;
        open(&mut state, "a");
        emit(
            &mut state,
            "a",
            "message.start",
            json!({"turn_id":"t1","content":"ask"}),
        );
        emit(&mut state, "a", "token.delta", json!({"text":"first"}));
        (state, rx)
    }

    #[test]
    fn a_parked_stream_returns_to_its_own_text_clock_tools_and_draft() {
        let (mut s, mut rx) = setup();
        s.turn_started = Some(3.5);
        s.knowledge_pick = vec!["notes".into()];
        s.record_page(
            "web_search",
            &serde_json::from_value(json!({"query":"only A"})).unwrap(),
        );
        s.composer = TextEdit::new("draft A");
        open(&mut s, "b");
        assert!(s.is_parked("a"));
        assert!(s.session_pages.is_empty());
        assert!(s.sessions.iter().find(|x| x.id == "a").unwrap().running);
        s.composer = TextEdit::new("draft B");
        emit(
            &mut s,
            "b",
            "message.start",
            json!({"turn_id":"t2","content":"B"}),
        );
        emit(&mut s, "a", "token.delta", json!({"text":" part"}));
        emit(&mut s, "b", "token.delta", json!({"text":"only B"}));
        emit(
            &mut s,
            "a",
            "tool.start",
            json!({"name":"read_file","tool_call_id":"read"}),
        );
        assert!(s.tools.is_empty());
        assert_eq!(s.entries.last().unwrap().text, "only B");
        s.open(Action::Open(session("a")));
        assert!(
            std::iter::from_fn(|| rx.try_recv().ok())
                .any(|a| matches!(a,Action::ResumeCached(x) if x.id=="a"))
        );
        s.apply(Update::Resumed(session("a")), &mut Tx::default());
        assert_eq!(s.entries.last().unwrap().text, "first part");
        assert!(s.tools.contains_key("read"));
        assert_eq!(s.turn.as_deref(), Some("t1"));
        assert_eq!(s.turn_started, Some(3.5));
        assert_eq!(s.knowledge_pick, ["notes"]);
        assert_eq!(s.session_pages[0].url, "only A");
        assert_eq!(s.composer.text, "draft A");
        emit(&mut s, "b", "token.delta", json!({"text":"!"}));
        s.apply(Update::Resumed(session("b")), &mut Tx::default());
        assert_eq!(s.composer.text, "draft B");
        assert_eq!(s.entries.last().unwrap().text, "only B!");
        assert!(s.tools.is_empty());
    }

    #[test]
    fn background_completion_updates_the_rail_and_drains_only_after_all_replayed_turns() {
        let (mut s, mut rx) = setup();
        s.composer = TextEdit::new("next");
        s.queue_message();
        open(&mut s, "b");
        emit(&mut s, "a", "message.complete", json!({"turn_id":"t1"}));
        assert_eq!(s.unread("a"), Some(Unread::Done));
        let mut stale = session("a");
        stale.running = true;
        s.apply(Update::Sessions(vec![stale]), &mut Tx::default());
        assert!(!s.sessions.iter().find(|row| row.id == "a").unwrap().running);
        emit(&mut s, "a", "turn.started", json!({"turn_id":"t3"}));
        emit(
            &mut s,
            "a",
            "token.delta",
            json!({"text":"delegated response"}),
        );
        s.apply(Update::Resumed(session("a")), &mut Tx::default());
        assert!(s.running && !s.sending);
        assert_eq!(s.turn.as_deref(), Some("t3"));
        assert_eq!(s.unread("a"), None);
        assert_eq!(s.queued_for(Some("a")).len(), 1);
        emit(&mut s, "a", "message.complete", json!({"turn_id":"t3"}));
        let sent: Vec<_> = std::iter::from_fn(|| rx.try_recv().ok())
            .filter_map(|a| match a {
                Action::Send { session, text, .. } => Some((session, text)),
                _ => None,
            })
            .collect();
        assert_eq!(sent, vec![("a".to_owned(), "next".to_owned())]);
    }

    #[test]
    fn silent_and_direct_turns_do_not_mark_a_background_reply() {
        let (mut s, _rx) = setup();
        open(&mut s, "b");
        emit(
            &mut s,
            "a",
            "message.complete",
            json!({"turn_id":"instance","target":{"agent":"worker"}}),
        );
        assert!(s.sessions.iter().find(|x| x.id == "a").unwrap().running);
        emit(
            &mut s,
            "a",
            "notice",
            json!({"kind":"silent_turn","detail":"first"}),
        );
        emit(&mut s, "a", "message.complete", json!({"turn_id":"t1"}));
        assert_eq!(s.unread("a"), None);
        assert!(!s.sessions.iter().find(|x| x.id == "a").unwrap().running);
        s.apply(Update::Resumed(session("a")), &mut Tx::default());
        assert!(!s.running);
        assert!(s.entries.last().unwrap().notice.is_some());
    }

    #[test]
    fn an_error_stays_with_its_conversation_and_confirmations_follow_their_owner() {
        let (mut s, _rx) = setup();
        open(&mut s, "b");
        s.apply(
            Update::Confirm(Box::new(
                serde_json::from_value(json!({
                    "request_id":"r1","conversation_id":"a","prompt":"Continue?"
                }))
                .unwrap(),
            )),
            &mut Tx::default(),
        );
        assert!(s.confirm.is_none() && s.waiting_in("a"));
        s.apply(Update::Resumed(session("a")), &mut Tx::default());
        assert_eq!(s.confirm.as_ref().unwrap().request_id, "r1");
        open(&mut s, "b");
        emit(
            &mut s,
            "a",
            "error",
            json!({"turn_id":"t1","code":-1,"message":"failed"}),
        );
        assert!(s.error.is_none() && !s.waiting_in("a"));
        assert_eq!(s.unread("a"), Some(Unread::Failed));
        s.apply(Update::Resumed(session("a")), &mut Tx::default());
        assert!(s.error.is_some() && !s.running && s.confirm.is_none());
    }

    #[test]
    fn a_stale_completion_cannot_end_a_new_turn_and_cancellation_is_not_a_failure() {
        let (mut s, _rx) = setup();
        open(&mut s, "b");
        emit(&mut s, "a", "turn.started", json!({"turn_id":"t2"}));
        emit(&mut s, "a", "message.complete", json!({"turn_id":"t1"}));
        assert!(s.sessions.iter().find(|row| row.id == "a").unwrap().running);
        assert_eq!(s.unread("a"), None);
        emit(
            &mut s,
            "a",
            "error",
            json!({"turn_id":"t2","message":"turn_cancelled","reason":"cancelled_by_client"}),
        );
        assert_eq!(s.unread("a"), Some(Unread::Done));
    }

    #[test]
    fn a_closed_subscription_reloads_only_if_still_in_front() {
        let overflow = json!({"code":-32016,"message":"subscription_capacity_exceeded"});
        let (mut s, mut rx) = setup();
        while rx.try_recv().is_ok() {}
        emit(&mut s, "a", "error", overflow.clone());
        assert!(matches!(rx.try_recv(), Ok(Action::Open(session)) if session.id == "a"));
        let (mut s, mut rx) = setup();
        s.open(Action::Open(session("b")));
        emit(&mut s, "a", "error", overflow.clone());
        let opens: Vec<_> = std::iter::from_fn(|| rx.try_recv().ok())
            .filter_map(|a| match a {
                Action::Open(s) => Some(s.id),
                _ => None,
            })
            .collect();
        assert_eq!(opens, ["b"]);
        open(&mut s, "b");
        assert!(!s.is_parked("a"));
        let (mut s, _rx) = setup();
        open(&mut s, "b");
        emit(&mut s, "a", "error", overflow);
        assert!(!s.is_parked("a"));
        assert_eq!(s.unread("a"), None);
    }

    #[test]
    fn overflow_reconnect_and_deletion_cannot_reuse_a_partial_transcript() {
        let (mut s, mut rx) = setup();
        open(&mut s, "b");
        for _ in 0..=BACKLOG_CAP {
            s.session_event(
                "a".into(),
                TurnEvent::Token {
                    text: "x".into(),
                    target: None,
                },
            );
        }
        assert!(!s.is_parked("a"));
        s.apply(Update::Resumed(session("a")), &mut Tx::default());
        assert_eq!(s.selected.as_ref().unwrap().id, "b");
        assert!(
            std::iter::from_fn(|| rx.try_recv().ok())
                .any(|a| matches!(a,Action::Open(x) if x.id=="a"))
        );
        for update in [
            Update::Connecting,
            Update::Archived {
                session: "a".into(),
            },
            Update::Deleted {
                session: "a".into(),
                still_on_disk: false,
            },
        ] {
            let (mut s, _rx) = setup();
            open(&mut s, "b");
            assert!(s.is_parked("a"));
            s.apply(update, &mut Tx::default());
            assert!(!s.is_parked("a"));
        }
    }
}
