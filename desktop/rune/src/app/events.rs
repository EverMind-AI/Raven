//! Reconcile live Gateway updates with the active transcript and cached task boards.

use super::*;
use crate::protocol::{BoardUpdate, DelegatedRun};

#[derive(Default)]
pub(super) struct Episode {
    pub(super) start: usize,
    pub(super) transient: Option<String>,
    injected: BTreeMap<String, u64>,
    legacy_delivery: bool,
}

#[derive(Default)]
pub(super) struct Realtime {
    pub(super) episode: Episode,
    board_updating: bool,
    board_reads: BTreeSet<String>,
    boards_dirty: bool,
    tools_dirty: bool,
}

impl Delivery {
    pub(super) fn from_run(run: DelegatedRun, stored: Option<&str>) -> Self {
        let body = delivered_body(
            stored.or(run.content.as_deref()).unwrap_or_default(),
            run.output.as_deref(),
        );
        Self {
            kind: run.kind,
            label: run.label,
            agent: run.agent,
            status: run.status,
            truncated: run.output_truncated.unwrap_or(false),
            run_id: run.run_id,
            node_id: run.node_id,
            body,
        }
    }
}

impl State {
    fn owns_session(&self, key: &str) -> bool {
        self.selected
            .as_ref()
            .is_some_and(|session| session.id == key)
    }

    pub(super) fn reset_realtime(&mut self) {
        self.realtime = Realtime::default();
        self.task_board_busy = false;
        self.boards_busy = false;
        self.ext_busy = false;
    }

    pub(super) fn reset_episode(&mut self) {
        self.realtime.episode.start = self.entries.len();
        self.realtime.episode.transient = None;
    }

    pub(super) fn reset_session_events(&mut self, session: &str) {
        self.realtime.episode.injected.clear();
        self.realtime.episode.legacy_delivery = false;
        self.realtime.board_updating = false;
        if self.task_boards.contains_key(session) {
            self.read_board(session);
        }
    }

    pub(super) fn receive_injection(&mut self, turn_id: String, content: String) {
        if content.is_empty() || self.realtime.episode.injected.contains_key(&turn_id) {
            return;
        }
        self.live = None;
        self.add_mid_turn(content);
        self.realtime
            .episode
            .injected
            .insert(turn_id, self.revision);
    }

    pub(super) fn promote_injection(&mut self, turn_id: &str) {
        // A queued injection can become its own turn if its parent finishes first.
        if let Some(id) = self.realtime.episode.injected.remove(turn_id)
            && let Some(at) = self
                .entries
                .iter()
                .rposition(|row| row.id == id && row.mid_turn)
        {
            self.entries.remove(at);
            self.revision += 1;
        }
        self.realtime.episode.legacy_delivery = false;
    }

    pub(super) fn legacy_delivery(&mut self, run: DelegatedRun) {
        self.receive_delivery(run, true);
        self.realtime.episode.legacy_delivery = true;
    }

    pub(super) fn start_runtime_turn(&mut self, turn_id: String, run: Option<DelegatedRun>) {
        if self.turn.as_ref() == Some(&turn_id) {
            return;
        }
        let replay = (self.running && self.turn.is_none()) || self.realtime.episode.legacy_delivery;
        self.realtime.episode.legacy_delivery = false;
        self.begin_turn(turn_id);
        if let Some(run) = run {
            self.receive_delivery(run, replay);
        }
    }

    fn receive_delivery(&mut self, run: DelegatedRun, replay: bool) {
        let delivery = Delivery::from_run(run, None);
        // A new subscription replays the opening even when resume already
        // included this delivery in its stored transcript.
        if replay
            && let Some(previous) = self
                .entries
                .iter()
                .rev()
                .find(|entry| entry.opens_turn())
                .and_then(|entry| entry.delivery.as_ref())
            && previous.kind == delivery.kind
            && previous.run_id == delivery.run_id
            && previous.node_id == delivery.node_id
            && previous.label == delivery.label
            && previous.body == delivery.body
        {
            return;
        }
        self.live = None;
        self.add_delivery(delivery);
    }

    pub(super) fn start_episode(&mut self) {
        self.live = None;
        self.realtime.episode.injected.clear();
        let start = self.realtime.episode.start.min(self.entries.len());
        let rows = &mut self.entries[start..];
        // Injected messages become input only at the next model call.
        if rows.iter().any(|row| row.mid_turn) {
            rows.sort_by_key(|row| row.mid_turn);
            self.revision += 1;
        }
        self.realtime.episode.start = self.entries.len();
    }

    pub(crate) fn transient_status(&self) -> Option<&str> {
        self.realtime.episode.transient.as_deref()
    }

    pub(super) fn receive_notice(&mut self, kind: String, mut detail: String, transient: bool) {
        if transient {
            self.realtime.episode.transient =
                Some(crate::i18n::shared(&format!("gui.notice.{kind}")).unwrap_or(kind));
            return;
        }
        self.realtime.episode.transient = None;
        if kind == "silent_turn" {
            if !detail.is_empty()
                && let Some(index) = self.live
                && index >= self.realtime.episode.start
                && let Some(row) = self.entries.get_mut(index)
                && row.role == Role::Raven
                && row.text.ends_with(&detail)
            {
                row.text.truncate(row.text.len() - detail.len());
                if row.text.is_empty() {
                    self.entries.remove(index);
                }
            }
            detail.clear();
        }
        self.live = None;
        self.add_notice(Notice { kind, detail });
    }

    pub(super) fn set_event_title(&mut self, session_id: &str, title: String) {
        self.session_naming.remove(session_id);
        if let Some(session) = &mut self.selected
            && session.id == session_id
            && !title.trim().is_empty()
        {
            session.title = title;
            self.update_session_row();
        }
    }

    pub(super) fn naming_ended(&mut self, session_id: String, reason: &str) {
        let fallback = self
            .session_naming
            .remove(&session_id)
            .map(|wait| wait.fallback);
        let Some(session) = self.selected.as_ref().filter(|s| s.id == session_id) else {
            return;
        };
        if reason == "renamed" {
            self.dispatch(Action::ReadSessionTitle {
                session: session_id,
            });
        } else if State::session_title_unnamed(&session.title) {
            let title = fallback.unwrap_or_else(|| session.preview.clone());
            self.set_event_title(&session_id, title);
        }
    }

    pub(super) fn mcp_changed(&mut self, mut server: McpServer) {
        self.ext_auth_urls.remove(&server.name);
        if let Some(row) = self.ext_mcp.iter_mut().find(|row| row.name == server.name) {
            server.auth = row.auth.take();
            server.credentialed = row.credentialed;
            *row = server;
        } else {
            self.ext_mcp.push(server);
        }
        self.realtime.tools_dirty = self.skills_open;
    }

    pub(crate) fn poll_realtime(&mut self) -> bool {
        if self.realtime.tools_dirty && !self.ext_busy {
            self.realtime.tools_dirty = false;
            if self.skills_open {
                self.load_ext();
            }
        }
        if self.realtime.boards_dirty && !self.boards_busy {
            self.realtime.boards_dirty = false;
            self.load_boards();
        }
        self.realtime.tools_dirty || self.realtime.boards_dirty
    }

    pub(crate) fn board_is_updating(&self) -> bool {
        self.realtime.board_updating
    }

    pub(super) fn board_updating(&mut self, session: &str, updating: bool) {
        if self.owns_session(session) {
            self.realtime.board_updating = updating;
            if let Some(board) = self.task_boards.get_mut(session) {
                board.updating = updating;
            }
        }
    }

    pub(super) fn read_board(&mut self, session: &str) {
        if self.commands.is_some()
            && !self.realtime.board_reads.contains(session)
            && self.dispatch(Action::LoadTaskBoard {
                session_key: session.into(),
            })
        {
            self.realtime.board_reads.insert(session.into());
            self.task_board_busy = true;
        }
    }

    pub(super) fn board_read_pending(&self) -> bool {
        !self.realtime.board_reads.is_empty()
    }

    pub(super) fn finish_board_read(&mut self, session: &str) {
        self.realtime.board_reads.remove(session);
        self.task_board_busy = self.board_read_pending();
    }

    pub(super) fn accept_board(&mut self, session: String, board: TaskBoardReply) {
        if let Some(old) = self.task_boards.get(&session)
            && old.board_epoch == board.board_epoch
            && let (Some(previous), Some(incoming)) = (old.change_seq, board.change_seq)
            && incoming < previous
        {
            return;
        }
        self.board_updating(&session, board.updating);
        self.task_boards.insert(session, board);
    }

    pub(super) fn board_updated(&mut self, update: BoardUpdate) {
        match update {
            BoardUpdate::Snapshot {
                session_key,
                board,
                lineage,
            } if self.owns_session(&session_key) => {
                self.task_boards.insert(
                    session_key,
                    TaskBoardReply {
                        board,
                        lineage,
                        updating: self.realtime.board_updating,
                        ..Default::default()
                    },
                );
            }
            BoardUpdate::Delta(delta) if self.owns_session(&delta.session_key) => {
                if !self.accept_board_delta(delta) {
                    return;
                }
            }
            _ => return,
        }
        self.realtime.boards_dirty = true;
    }

    pub(super) fn accept_board_delta(&mut self, delta: TaskBoardDelta) -> bool {
        let key = &delta.session_key;
        let Some(board) = self.task_boards.get_mut(key) else {
            self.read_board(key);
            return true;
        };
        // A write response and its notification can describe the same change.
        if board.board_epoch == delta.board_epoch
            && board.change_seq.is_some_and(|seq| delta.change_seq <= seq)
        {
            return false;
        }
        if board.board_epoch != delta.board_epoch
            || board.change_seq.and_then(|seq| seq.checked_add(1)) != Some(delta.change_seq)
            || (delta.upserted_groups.is_empty()
                && delta.removed_groups.is_empty()
                && delta.unassigned.is_none()
                && delta.lineage.is_none())
        {
            self.read_board(key);
            return true;
        }
        let groups = &mut board.board.groups;
        for group in delta.upserted_groups {
            if let Some(row) = groups.iter_mut().find(|row| row.id == group.id) {
                *row = group;
            } else {
                groups.push(group);
            }
        }
        groups.retain(|row| !delta.removed_groups.contains(&row.id));
        if let Some(unassigned) = delta.unassigned {
            board.board.unassigned = unassigned;
        }
        if let Some(lineage) = delta.lineage {
            board.lineage = lineage;
        }
        board.change_seq = Some(delta.change_seq);
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::Push;
    use tokio::sync::mpsc;

    fn connected() -> (State, mpsc::UnboundedReceiver<Action>) {
        let mut state = State::default();
        let (tx, rx) = mpsc::unbounded_channel();
        state.commands = Some(tx);
        state.selected = Some(Session::new("s1".into(), ""));
        (state, rx)
    }

    fn emit(state: &mut State, kind: &str, payload: Value) {
        let wire = json!({"jsonrpc":"2.0","method":"event","params":{
            "subscription_id":"sub","event":{"type":kind,"payload":payload}
        }});
        let Push::Event { event, .. } = serde_json::from_value(wire).unwrap() else {
            panic!("unread event {kind}")
        };
        assert!(
            !matches!(event, TurnEvent::Other(_)),
            "missing event {kind}"
        );
        state.apply(Update::Event(event), &mut Tx::default());
    }

    #[test]
    fn delegated_turns_render_once_across_open_and_replay() {
        let (mut state, _rx) = connected();
        let run = json!({"kind":"dag","label":"Checks","run_id":"r1","node_id":"n1",
            "agent":"review","status":"ok","output":"the result","content":"internal wrap","output_truncated":true});
        let boundary = json!({"turn_id":"one","delegated":run});
        emit(&mut state, "turn.started", boundary.clone());
        emit(&mut state, "turn.started", boundary.clone());
        assert_eq!(state.entries.len(), 1);
        let delivery = state.entries[0].delivery.as_ref().unwrap();
        assert_eq!(delivery.body, "the result");
        assert_eq!(delivery.node_id.as_deref(), Some("n1"));
        assert!(delivery.truncated && state.running);
        let mut session = Session::new("s1".into(), "Test");
        session.running = true;
        state.apply(
            Update::Opened {
                session,
                messages: vec![
                    serde_json::from_value(json!({
                        "role":"user","text":"internal wrap","delegated":run
                    }))
                    .unwrap(),
                ],
                knowledge: vec![],
            },
            &mut Tx::default(),
        );
        emit(&mut state, "turn.started", boundary);
        emit(&mut state, "token.delta", json!({"text":"response"}));
        assert_eq!(state.entries.len(), 2);
        assert!(state.entries[0].delivery.is_some());
        assert_eq!(state.entries[1].text, "response");
    }

    #[test]
    fn a_legacy_delivery_and_its_runtime_boundary_share_one_card() {
        let (mut state, _rx) = connected();
        let delivery = json!({"kind":"spawn","label":"Review","content":"result","status":"ok"});
        emit(&mut state, "subagent.delivered", delivery.clone());
        emit(
            &mut state,
            "turn.started",
            json!({"turn_id":"a","delegated":delivery}),
        );
        assert_eq!(state.entries.len(), 1);
        assert!(state.running);
    }

    #[test]
    fn an_undrained_injection_starts_its_own_turn_only_once() {
        let (mut state, _rx) = connected();
        let message = json!({"turn_id":"next","content":"queued"});
        emit(&mut state, "message.injected", message.clone());
        emit(&mut state, "message.injected", message.clone());
        emit(
            &mut state,
            "token.delta",
            json!({"text":"end of first turn"}),
        );
        emit(&mut state, "message.start", message);
        assert_eq!(state.entries.len(), 2);
        assert_eq!(state.entries[0].text, "end of first turn");
        assert!(state.entries[1].opens_turn());
    }

    #[test]
    fn episode_places_injected_input_between_calls_and_clears_the_retry_on_output() {
        let (mut state, _rx) = connected();
        emit(
            &mut state,
            "message.start",
            json!({"turn_id":"a","content":"hello"}),
        );
        emit(&mut state, "episode.start", json!({"index":0}));
        emit(
            &mut state,
            "message.injected",
            json!({"turn_id":"b","content":"also this"}),
        );
        emit(&mut state, "token.delta", json!({"text":"first"}));
        emit(
            &mut state,
            "notice",
            json!({"kind":"llm_retry","transient":true,"detail":"internal"}),
        );
        emit(&mut state, "episode.start", json!({"index":1}));
        assert!(state.transient_status().is_some());
        emit(&mut state, "token.delta", json!({"text":"second"}));
        assert!(state.transient_status().is_none());
        assert_eq!(
            state
                .entries
                .iter()
                .map(|e| e.text.as_str())
                .collect::<Vec<_>>(),
            ["hello", "first", "also this", "second"]
        );
        assert!(state.entries[2].mid_turn);
    }

    #[test]
    fn silent_turn_retracts_only_a_matching_suffix_and_never_shows_the_marker() {
        let (mut state, _rx) = connected();
        emit(&mut state, "turn.started", json!({"turn_id":"a"}));
        emit(&mut state, "token.delta", json!({"text":"keep hidden"}));
        emit(
            &mut state,
            "notice",
            json!({"kind":"silent_turn","detail":" hidden"}),
        );
        assert_eq!(state.entries[0].text, "keep");
        assert_eq!(state.entries[1].notice.as_ref().unwrap().detail, "");
        emit(&mut state, "token.delta", json!({"text":"next"}));
        emit(
            &mut state,
            "notice",
            json!({"kind":"silent_turn","detail":"other"}),
        );
        assert_eq!(state.entries[2].text, "next");
        emit(
            &mut state,
            "notice",
            json!({"kind":"action_blocked","detail":"no permission"}),
        );
        assert_eq!(
            state
                .entries
                .last()
                .unwrap()
                .notice
                .as_ref()
                .unwrap()
                .detail,
            "no permission"
        );
    }

    #[test]
    fn direct_targets_and_unknown_frames_do_not_change_the_main_transcript() {
        let (mut state, _rx) = connected();
        let target = json!({"agent":"helper","handle":"one"});
        emit(
            &mut state,
            "turn.started",
            json!({"turn_id":"direct","target":target}),
        );
        emit(
            &mut state,
            "notice",
            json!({"kind":"llm_retry","transient":true,"target":target}),
        );
        emit(
            &mut state,
            "notice",
            json!({"kind":"silent_turn","target":target}),
        );
        assert!(!state.running && state.transient_status().is_none() && state.entries.is_empty());
        let unknown: TurnEvent =
            serde_json::from_value(json!({"type":"future","payload":{"new":true}})).unwrap();
        assert!(matches!(unknown, TurnEvent::Other(_)));
        assert!(matches!(
            serde_json::from_value::<Push>(json!({"method":"future","params":{"new":true}})),
            Ok(Push::Other(_))
        ));
    }

    #[test]
    fn a_failed_naming_keeps_the_preview_but_a_rename_reads_the_stored_name() {
        let (mut state, mut rx) = connected();
        emit(
            &mut state,
            "message.start",
            json!({"turn_id":"one","content":"First line\nSecond"}),
        );
        emit(
            &mut state,
            "session.naming_ended",
            json!({"session_id":"s1","reason":"timeout"}),
        );
        assert_eq!(state.selected.as_ref().unwrap().title, "First line");
        emit(
            &mut state,
            "session.titled",
            json!({"session_id":"s1","title":"Personal"}),
        );
        emit(
            &mut state,
            "session.naming_ended",
            json!({"session_id":"s1","reason":"no_title"}),
        );
        emit(
            &mut state,
            "session.naming_ended",
            json!({"session_id":"other","reason":"renamed"}),
        );
        assert!(rx.try_recv().is_err());
        assert_eq!(state.sessions[0].title, "Personal");
        emit(
            &mut state,
            "session.naming_ended",
            json!({"session_id":"s1","reason":"renamed"}),
        );
        assert!(matches!(rx.try_recv(),Ok(Action::ReadSessionTitle{session}) if session=="s1"));
    }

    #[test]
    fn a_new_session_shows_naming_until_the_title_lands_or_times_out() {
        let (mut state, _rx) = connected();
        state.selected = Some(crate::protocol::Session::new("s1".into(), ""));
        state.sessions = vec![crate::protocol::Session::new("s1".into(), "")];
        state.apply(
            Update::Sent {
                text: "First line\nSecond".into(),
                turn: "one".into(),
                injected: false,
                media: Vec::new(),
            },
            &mut Tx::default(),
        );
        assert!(state.session_is_naming("s1"));
        emit(
            &mut state,
            "session.titled",
            json!({"session_id":"s1","title":"Personal"}),
        );
        assert!(!state.session_is_naming("s1"));
        assert_eq!(state.selected.as_ref().unwrap().title, "Personal");

        state.selected = Some(crate::protocol::Session::new("s2".into(), ""));
        state.apply(
            Update::Sent {
                text: "Second start\nMore".into(),
                turn: "two".into(),
                injected: false,
                media: Vec::new(),
            },
            &mut Tx::default(),
        );
        assert!(state.session_is_naming("s2"));
        state.poll_clock(13.0);
        assert!(!state.session_is_naming("s2"));
        assert_eq!(state.selected.as_ref().unwrap().title, "Second start");
    }

    #[test]
    fn cron_notifications_use_the_name_and_count_without_printing_job_content() {
        let (mut state, mut rx) = connected();
        emit(
            &mut state,
            "cron.delivered",
            json!({"name":"digest","text":"hidden","job_id":"job","fired_at":"today"}),
        );
        emit(&mut state, "cron.missed", json!({"count":3,"items":[]}));
        assert_eq!(state.notices.len(), 2);
        assert!(
            state.notices[0].text.contains("digest") && !state.notices[0].text.contains("hidden")
        );
        assert!(state.notices[1].text.contains('3'));
        assert!(matches!(rx.try_recv(), Ok(Action::Refresh)));
    }

    #[test]
    fn board_notifications_ignore_foreign_and_duplicate_changes_and_reload_on_a_gap() {
        let (mut state, mut rx) = connected();
        let delta = |seq, epoch| {
            json!({"session_key":"s1","change_seq":seq,"board_epoch":epoch,
            "removed_groups":["before"],"upserted_groups":[{"id":"after","title":"Changed"}]})
        };
        emit(
            &mut state,
            "tasks.board_updating",
            json!({"session_key":"other","updating":true}),
        );
        emit(
            &mut state,
            "tasks.board_updated",
            json!({"session_key":"other","board":{"groups":[]}}),
        );
        assert!(!state.board_is_updating() && state.task_boards.is_empty());
        state.accept_board(
            "s1".into(),
            serde_json::from_value(json!({
                "change_seq":4,"board_epoch":"one","board":{"groups":[{"id":"before"}]}
            }))
            .unwrap(),
        );
        emit(
            &mut state,
            "tasks.board_updating",
            json!({"session_key":"s1","updating":true}),
        );
        emit(&mut state, "tasks.board_updated", delta(5, "one"));
        assert!(state.board_is_updating());
        assert!(state.board_group("s1", "before").is_none());
        assert_eq!(state.board_group("s1", "after").unwrap().title, "Changed");
        state.poll_realtime();
        assert!(matches!(rx.try_recv(), Ok(Action::LoadBoards { .. })));
        let mut duplicate = delta(5, "one");
        duplicate["upserted_groups"][0]["title"] = json!("stale");
        emit(&mut state, "tasks.board_updated", duplicate);
        assert_eq!(state.board_group("s1", "after").unwrap().title, "Changed");
        assert!(!state.poll_realtime());
        emit(&mut state, "tasks.board_updated", delta(7, "one"));
        emit(&mut state, "tasks.board_updated", delta(8, "one"));
        assert!(
            matches!(rx.try_recv(),Ok(Action::LoadTaskBoard{session_key}) if session_key=="s1")
        );
        assert!(rx.try_recv().is_err());
        assert_eq!(state.task_boards["s1"].change_seq, Some(5));
        state.finish_board_read("s1");
        emit(&mut state, "tasks.board_updated", delta(1, "two"));
        assert!(matches!(rx.try_recv(), Ok(Action::LoadTaskBoard { .. })));
        emit(
            &mut state,
            "tasks.board_updating",
            json!({"session_key":"s1","updating":false}),
        );
        assert!(!state.board_is_updating());
    }

    #[test]
    fn legacy_snapshots_replace_groups_without_ending_a_live_update() {
        let (mut state, _rx) = connected();
        emit(
            &mut state,
            "tasks.board_updating",
            json!({"session_key":"s1","updating":true}),
        );
        emit(
            &mut state,
            "tasks.board_updated",
            json!({"session_key":"s1","board":{"groups":[{"id":"g1"}]},"lineage":{}}),
        );
        assert!(state.board_group("s1", "g1").is_some());
        assert!(state.task_boards["s1"].updating);
    }

    #[test]
    fn mcp_status_clears_stale_authorization_and_coalesces_inventory_refreshes() {
        let (mut state, mut rx) = connected();
        state.skills_open = true;
        state.ext_busy = true;
        state.ext_auth_urls.insert("local".into(), "old".into());
        for url in [Some("auth"), None] {
            let frame = json!({"method":"mcp.status","params":{"name":"local","connected":url.is_none(),"auth_url":url}});
            let Push::McpStatus(server) = serde_json::from_value(frame).unwrap() else {
                panic!()
            };
            state.apply(Update::McpStatus(server), &mut Tx::default());
        }
        assert_eq!(state.ext_mcp.len(), 1);
        assert!(state.ext_mcp[0].connected && state.ext_mcp[0].auth_url.is_none());
        assert!(state.ext_auth_urls.is_empty() && state.poll_realtime());
        state.ext_busy = false;
        state.poll_realtime();
        state.poll_realtime();
        assert!(matches!(rx.try_recv(), Ok(Action::LoadExt)));
        assert!(rx.try_recv().is_err());
    }
    #[test]
    fn a_board_delta_that_only_moves_unassigned_and_lineage_is_applied_in_place() {
        let (mut state, mut rx) = connected();
        state.accept_board(
            "s1".into(),
            serde_json::from_value(json!({
                "change_seq": 4,
                "board_epoch": "one",
                "lineage": {},
                "board": {"groups": [], "unassigned": []}
            }))
            .unwrap(),
        );
        emit(
            &mut state,
            "tasks.board_updated",
            json!({
                "session_key": "s1",
                "change_seq": 5,
                "board_epoch": "one",
                "upserted_groups": [],
                "removed_groups": [],
                "unassigned": [{"handle": "h1", "summary": "Read", "turn_at": "2026-12-30T10:00:00Z"}],
                "lineage": {"run-2": "run-1"}
            }),
        );
        let board = &state.task_boards["s1"];
        assert_eq!(board.change_seq, Some(5));
        assert_eq!(board.board.unassigned[0].handle, "h1");
        assert_eq!(
            board.lineage.get("run-2").map(String::as_str),
            Some("run-1")
        );
        state.poll_realtime();
        assert!(!matches!(rx.try_recv(), Ok(Action::LoadTaskBoard { .. })));
    }
}
