//! Retain in-flight conversations while another session owns the window.

use super::*;
use crate::persist::Slot;

const SESSION_VIEW_SLOT: Slot = Slot::new("session", 1, Some(20));

impl State {
    pub(super) fn show_session(
        &mut self,
        session: Session,
        messages: Option<Vec<StoredMessage>>,
        knowledge: Vec<String>,
        tx: &mut Tx,
    ) {
        let from_draft = self.draft.take().is_some();
        let pending_rename = self.rename_after_open.as_deref() == Some(session.id.as_str());
        if pending_rename {
            self.rename_after_open = None;
        }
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
        let transcript_dag = if changed {
            messages
                .as_ref()
                .and_then(|rows| rows.iter().filter_map(|row| row.dag_run_id.clone()).last())
        } else {
            None
        };
        if changed {
            if let Some(id) = previous.as_deref() {
                self.remember_session_view_for(id, true);
            }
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
            if !from_draft {
                self.last_ask = None;
            }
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
            self.reset_desk_layout();
            self.desk_deliverables = None;
            self.desk_busy = false;
            self.desk_status = None;
            self.composer_status = None;
            self.composer_confirm_clear = false;
            self.slash_busy = false;
            self.seen_deliverables.clear();
            self.queue_edit_index = None;
            self.model_picker_open = false;
            self.model_search = TextEdit::new("");
            self.knowledge_menu_open = false;
            self.knowledge_panel = KnowledgeMenuPanel::Root;
            self.permission_menu_open = false;
            self.plus_menu_open = false;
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
            if from_draft {
                self.claim_draft(&session.id);
            } else {
                let old_key = self
                    .draft_owner
                    .clone()
                    .or_else(|| previous.clone())
                    .unwrap_or_else(|| "new".into());
                if self.draft_owner.is_some() || previous.is_some() {
                    self.park_current_draft(&old_key);
                }
                self.load_draft_for(&session.id);
            }
        }
        self.knowledge_pick = knowledge;
        let was_sending = self.sending;
        self.reset_requests();
        if from_draft && was_sending {
            self.sending = true;
        }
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
        if pending_rename {
            self.begin_rename();
        }
        self.update_session_row();
        self.refile_questions();
        self.task_epoch += 1;
        if changed {
            self.task_rows.clear();
            self.reset_dag();
            self.task_desk.loaded = false;
            self.task_desk.stopping.clear();
            self.task_desk.delegations = Default::default();
            if self.subagent_roster.is_none() {
                self.roster_requested = false;
            }
        }
        let epoch = self.task_epoch;
        self.task_desk.reading = self.dispatch(Action::LoadTasks { epoch });
        if let Some(session) = self.selected.as_ref().map(|s| s.id.clone())
            && !self.reads_imported()
            && !self.task_boards.contains_key(&session)
        {
            self.read_board(&session);
        }
        self.model_busy = self.dispatch(Action::LoadModels);
        self.session_options_busy = self.dispatch(Action::LoadSessionOptions { model: None });
        self.permission_busy = self.dispatch(Action::LoadPermission);
        let _ = self.dispatch(Action::LoadArtifacts { seed: true });
        if let Some(saved) = cached {
            self.resume_session(saved);
        } else {
            self.restore_messages(messages.unwrap_or_default());
        }
        if changed {
            self.restore_session_view(transcript_dag);
            if let Some((session, group)) = self.task_desk.focus.take()
                && self.update_belongs_here(&session)
            {
                self.focus_task_group(&session, &group);
            }
            if let Some((session, group)) = self.task_desk.answer.take()
                && self.update_belongs_here(&session)
            {
                self.answer_task_group(&session, &group, tx);
            }
        }
        self.drain_queue();
        if !self.reveal_jump(tx) && !self.reveal_turn(tx) {
            tx.scroll_to_bottom_instant("conversation");
        }
        if changed {
            if pending_rename {
                tx.focus("title-rename", true);
            } else {
                tx.focus("composer", false);
            }
        }
    }
}

// Match the served page's backlog limit. A partial stream is not a transcript.
const BACKLOG_CAP: usize = 4000;

fn session_is_imported(session: &Session) -> bool {
    session.origin() == SessionOrigin::Imported || session.id.starts_with("imported:")
}

fn saved_pane_kind(kind: DeskPaneKind) -> Option<&'static str> {
    match kind {
        DeskPaneKind::File => Some("file"),
        DeskPaneKind::Task => Some("task"),
        DeskPaneKind::Agent => Some("agent"),
        DeskPaneKind::Instance => Some("instance"),
        DeskPaneKind::Change => None,
    }
}

fn finite_dimension(value: f32, fallback: f32) -> f32 {
    if value.is_finite() && value > 0.0 {
        value
    } else {
        fallback
    }
}

fn finite_position(value: f32) -> f32 {
    if value.is_finite() {
        value.max(0.0)
    } else {
        0.0
    }
}

impl State {
    pub(super) fn update_belongs_here(&self, session: &str) -> bool {
        match &self.selected {
            Some(entry) => entry.id == session,
            None => session.is_empty(),
        }
    }

    fn session_view(&self) -> SessionView {
        let mut panes = Vec::new();
        let mut solo = None;
        let mut active = None;
        for pane in &self.desk_panes {
            let Some(kind) = saved_pane_kind(pane.kind) else {
                continue;
            };
            if self.desk_solo == Some(pane.id) {
                solo = Some(panes.len());
            }
            if self.desk_active == Some(pane.id) {
                active = Some(panes.len());
            }
            panes.push(SavedDeskPane {
                kind: kind.to_owned(),
                title: pane.title.clone(),
                path: pane.path.clone(),
                agent: pane.agent.clone(),
                handle: pane.handle.clone(),
                body: String::new(),
                x: pane.x,
                y: pane.y,
                w: pane.w,
                h: pane.h,
            });
        }
        SessionView {
            desk_open: self.desk_open,
            desk_duo_cols: self.desk_duo_cols,
            desk_splits: self.desk_splits,
            desk_tab: self.desk_tab.clone(),
            desk_solo: solo,
            desk_active: active,
            desk_palette_x: self.desk_palette_x,
            desk_palette_y: self.desk_palette_y,
            desk_panes: panes,
            dag_selected: self.dag_selected.clone(),
        }
    }

    pub(super) fn remember_session_view_for(&mut self, id: &str, persist: bool) {
        let imported = id.starts_with("imported:")
            || self
                .selected
                .as_ref()
                .is_some_and(|entry| entry.id == id && entry.origin() == SessionOrigin::Imported)
            || self
                .sessions
                .iter()
                .any(|entry| entry.id == id && entry.origin() == SessionOrigin::Imported);
        if imported {
            return;
        }
        let view = self.session_view();
        if self.session_views.get(id) != Some(&view) {
            self.session_views.insert(id.to_owned(), view.clone());
        }
        self.desk_palette_snapshots
            .insert(id.to_owned(), self.desk_palette_open);
        if persist {
            SESSION_VIEW_SLOT.write(id, &view);
        }
    }

    pub(super) fn remember_session_view(&mut self, persist: bool) {
        let Some(id) = self.selected.as_ref().map(|entry| entry.id.clone()) else {
            return;
        };
        self.remember_session_view_for(&id, persist);
    }

    fn saved_session_view(&self, id: &str) -> Option<SessionView> {
        if let Some(view) = self.session_views.get(id) {
            return Some(view.clone());
        }
        SESSION_VIEW_SLOT.read(id)
    }

    pub(super) fn apply_desk_palette(&mut self, session: Option<&str>) {
        let panes = !self.desk_panes.is_empty();
        match self.desk_palette_stated(session) {
            Some(open) => {
                self.desk_palette_open = open;
                self.desk_open = open || panes;
            }
            None => {
                self.desk_palette_open = self.desk_open && !panes && self.desk_solo.is_none();
                self.desk_open = self.desk_palette_open || (self.desk_open && panes);
            }
        }
    }

    fn restore_desk_palette(&mut self, session: &str) {
        let panes = !self.desk_panes.is_empty();
        if let Some(open) = self.desk_palette_snapshots.get(session).copied() {
            self.desk_palette_open = open;
            self.desk_open = open || panes;
            return;
        }
        if panes {
            self.desk_palette_open = false;
            self.desk_open = true;
            return;
        }
        let open = self
            .desk_palette_stated(Some(session))
            .unwrap_or(self.desk_open && self.desk_solo.is_none());
        self.desk_palette_open = open;
        self.desk_open = open;
    }

    pub(super) fn restore_session_view(&mut self, transcript_dag: Option<String>) {
        let Some(session) = self.selected.clone() else {
            return;
        };
        if session_is_imported(&session) {
            return;
        }
        let saved = self.saved_session_view(&session.id);
        if let Some(view) = &saved {
            self.session_views
                .entry(session.id.clone())
                .or_insert_with(|| view.clone());
            self.restore_desk_layout(view);
        }
        self.restore_desk_palette(&session.id);
        if self.desk_open && self.desk_deliverables.is_none() && !self.desk_busy {
            self.refresh_desk();
        }
        let selected = saved
            .as_ref()
            .and_then(|view| view.dag_selected.clone())
            .or(transcript_dag);
        self.restore_dag_selection(selected);
    }

    fn restore_desk_layout(&mut self, view: &SessionView) {
        self.desk_open = view.desk_open;
        self.desk_duo_cols = view.desk_duo_cols;
        self.desk_pane_drag = None;
        self.desk_splits = view
            .desk_splits
            .map(|v| if (0.1..=0.9).contains(&v) { v } else { 0.5 });
        if matches!(view.desk_tab.as_str(), "deliverables" | "tasks" | "changes") {
            self.desk_tab = view.desk_tab.clone();
        }
        if view.desk_palette_x.is_finite() {
            self.desk_palette_x = view.desk_palette_x;
        }
        if view.desk_palette_y.is_finite() {
            self.desk_palette_y = view.desk_palette_y;
        }
        self.desk_panes.clear();
        self.desk_columns = 0;
        self.desk_instance_turns.clear();
        self.desk_instance_input.clear();
        self.desk_solo = None;
        self.desk_active = None;
        self.desk_task_nodes.clear();
        self.task_desk.clear_panes();
        let mut restored_ids = Vec::with_capacity(view.desk_panes.len());
        for saved in &view.desk_panes {
            restored_ids.push(self.restore_desk_pane(saved));
        }
        self.desk_solo = view
            .desk_solo
            .and_then(|index| restored_ids.get(index).copied().flatten());
        self.desk_active = view
            .desk_active
            .and_then(|index| restored_ids.get(index).copied().flatten());
        self.sync_desk_columns();
    }

    fn restore_desk_pane(&mut self, saved: &SavedDeskPane) -> Option<u64> {
        let id = self.desk_next_id;
        let x = finite_position(saved.x);
        let y = finite_position(saved.y);
        let w = finite_dimension(saved.w, 624.0);
        let h = finite_dimension(saved.h, 330.0);
        match saved.kind.as_str() {
            "file" => {
                let path = saved.path.trim();
                if path.is_empty() {
                    return None;
                }
                let title = if saved.title.trim().is_empty() {
                    path.rsplit(['/', '\\'])
                        .next()
                        .filter(|name| !name.is_empty())
                        .unwrap_or(path)
                        .to_owned()
                } else {
                    saved.title.clone()
                };
                self.desk_next_id += 1;
                let body = self.demo_files.get(path).cloned();
                self.desk_panes.push(DeskPane {
                    id,
                    kind: DeskPaneKind::File,
                    title,
                    path: path.to_owned(),
                    body: body.clone().unwrap_or_default(),
                    agent: String::new(),
                    handle: String::new(),
                    loading: body.is_none(),
                    added: 0,
                    deleted: 0,
                    x,
                    y,
                    w,
                    h,
                });
                if body.is_none() {
                    let dispatched = self.dispatch(Action::LoadDeskFile {
                        pane_id: id,
                        path: path.to_owned(),
                    });
                    if !dispatched
                        && let Some(pane) = self.desk_panes.iter_mut().find(|pane| pane.id == id)
                    {
                        pane.loading = false;
                        pane.body = "The gateway worker is unavailable.".into();
                    }
                }
                Some(id)
            }
            "task" => {
                if !matches!(saved.path.split_once(':'), Some(("dag" | "spawn", id)) if !id.is_empty())
                {
                    self.task_desk.groups.insert(saved.path.clone());
                    self.desk_tab = "tasks".into();
                    self.desk_palette_open = true;
                    return None;
                }
                self.desk_next_id += 1;
                self.task_desk.panes.insert(id, TaskPane::default());
                self.desk_panes.push(DeskPane {
                    id,
                    kind: DeskPaneKind::Task,
                    title: saved.title.clone(),
                    path: saved.path.clone(),
                    body: String::new(),
                    agent: String::new(),
                    handle: String::new(),
                    loading: false,
                    added: 0,
                    deleted: 0,
                    x,
                    y,
                    w,
                    h,
                });
                Some(id)
            }
            "agent" => {
                let context_id = saved.path.trim();
                if context_id.is_empty() {
                    return None;
                }
                let title = if saved.title.trim().is_empty() {
                    context_id.to_owned()
                } else {
                    saved.title.clone()
                };
                self.desk_next_id += 1;
                self.desk_panes.push(DeskPane {
                    id,
                    kind: DeskPaneKind::Agent,
                    title,
                    path: context_id.to_owned(),
                    body: String::new(),
                    agent: String::new(),
                    handle: String::new(),
                    loading: true,
                    added: 0,
                    deleted: 0,
                    x,
                    y,
                    w,
                    h,
                });
                let dispatched = self.dispatch(Action::LoadDeskAgent {
                    pane_id: id,
                    id: context_id.to_owned(),
                });
                if !dispatched
                    && let Some(pane) = self.desk_panes.iter_mut().find(|pane| pane.id == id)
                {
                    pane.loading = false;
                    pane.body = "The gateway worker is unavailable.".into();
                }
                Some(id)
            }
            "instance" => {
                let agent = saved.agent.trim();
                let handle = saved.handle.trim();
                if agent.is_empty() || handle.is_empty() {
                    return None;
                }
                let title = if saved.title.trim().is_empty() {
                    handle.to_owned()
                } else {
                    saved.title.clone()
                };
                let reading = self.commands.is_some() && self.connection != Connection::Demo;
                self.desk_next_id += 1;
                self.desk_panes.push(DeskPane {
                    id,
                    kind: DeskPaneKind::Instance,
                    title,
                    path: handle.to_owned(),
                    body: String::new(),
                    agent: agent.to_owned(),
                    handle: handle.to_owned(),
                    loading: reading,
                    added: 0,
                    deleted: 0,
                    x,
                    y,
                    w,
                    h,
                });
                self.desk_instance_input.insert(id, TextEdit::new(""));
                if reading {
                    let dispatched = self.dispatch(Action::LoadSubagentInstanceTurns {
                        agent: agent.to_owned(),
                        handle: handle.to_owned(),
                    });
                    self.dispatch(Action::LoadSubagentInstanceMode {
                        agent: agent.to_owned(),
                        handle: handle.to_owned(),
                    });
                    self.dispatch(Action::LoadSubagentInstanceModel {
                        agent: agent.to_owned(),
                        handle: handle.to_owned(),
                    });
                    if !dispatched {
                        if let Some(pane) = self.desk_panes.iter_mut().find(|pane| pane.id == id) {
                            pane.loading = false;
                        }
                        self.desk_instance_turns.insert(id, Vec::new());
                    }
                } else {
                    self.desk_instance_turns.insert(id, Vec::new());
                }
                Some(id)
            }
            _ => None,
        }
    }

    pub fn select_dag(&mut self, run: &str) {
        self.restore_dag_selection(Some(run.into()));
        self.remember_session_view(true);
    }

    fn restore_dag_selection(&mut self, selected: Option<String>) {
        self.dag_selected = None;
        self.dag_snapshot = None;
        self.dag_node = None;
        self.dag_snapshot_busy = false;
        self.dag_node_busy = false;
        let Some(run_id) = selected.filter(|id| !id.trim().is_empty()) else {
            return;
        };
        self.dag_selected = Some(run_id.clone());
        self.dag_status = None;
        self.dag_snapshot_busy = true;
        if !self.dispatch(Action::LoadDag { run_id }) {
            self.dag_snapshot_busy = false;
        }
    }
}

#[derive(Default)]
pub(super) struct Background {
    parked: BTreeMap<String, Parked>,
    badges: BTreeMap<String, Unread>,
    pub(super) confirms: BTreeMap<String, ConfirmRequest>,
    pub(super) replaying: bool,
    pub(super) subscription_lost: bool,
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

    pub(super) fn park_session(&mut self) {
        use std::mem::take;
        let Some(session) = &self.selected else {
            return;
        };
        if let Some(form) = self.clarifications.get_mut(&session.id) {
            // The old field will no longer receive the IME's commit or cancellation.
            form.current_mut().text.cancel_composition();
        }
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
        self.session_views.remove(id);
        self.desk_palette_snapshots.remove(id);
        SESSION_VIEW_SLOT.forget(id);
        self.forget_trajectory_pin(id);
        self.approvals
            .retain(|_, a| a.conversation_id.as_deref() != Some(id));
        self.clarifications.remove(id);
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
                deleted: Some("a".into()),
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

    fn online() -> (State, mpsc::UnboundedReceiver<Action>) {
        let (sender, rx) = mpsc::unbounded_channel();
        let mut state = State::default();
        state.commands = Some(sender);
        state.connection = Connection::Online;
        (state, rx)
    }

    fn drain(rx: &mut mpsc::UnboundedReceiver<Action>) -> Vec<Action> {
        std::iter::from_fn(|| rx.try_recv().ok()).collect()
    }

    fn open_with(s: &mut State, id: &str, messages: Vec<crate::protocol::StoredMessage>) {
        s.apply(
            Update::Opened {
                session: session(id),
                messages,
                knowledge: vec![],
            },
            &mut Tx::default(),
        );
    }

    fn stored_dag(run: &str) -> crate::protocol::StoredMessage {
        serde_json::from_value(json!({
            "role": "tool",
            "text": "started",
            "dag_run_id": run
        }))
        .unwrap()
    }

    fn snapshot(run_id: &str, status: &str) -> Box<DagRunSnapshot> {
        Box::new(DagRunSnapshot {
            run_id: run_id.to_owned(),
            finalized: false,
            task_summary: Some("Check the release notes".into()),
            files: vec![DagSnapshotNode {
                node: "read".into(),
                subagent: "hermes".into(),
                depends_on: Vec::new(),
                status: status.to_owned(),
                node_summary: None,
                error: None,
                ..Default::default()
            }],
            summary: DagSummary {
                total: 1,
                completed: u64::from(status == "completed"),
                failed: 0,
                skipped: 0,
                cancelled: 0,
            },
        })
    }

    fn temp_prefs(name: &str) -> (std::path::PathBuf, rune::prefs::Prefs) {
        let dir = std::env::temp_dir().join(format!(
            "raven-rune-session-view-{}-{name}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        let prefs = rune::prefs::Prefs::at(dir.join("prefs.json"));
        (dir, prefs)
    }

    #[test]
    fn a_session_restores_its_duo_orientation_and_palette_independently() {
        let (mut s, _rx) = online();
        open(&mut s, "a");
        s.toggle_desk();
        s.desk_open_path("/tmp/a/one.md");
        s.desk_open_path("/tmp/a/two.md");
        let id = s.desk_panes[0].id;
        s.desk_splits = [0.4, 0.6, 0.7];
        s.desk_drop_pane(id, 0, true);
        assert!(s.desk_duo_cols);
        open(&mut s, "b");
        assert!(!s.desk_duo_cols);
        assert_eq!(s.desk_splits, [0.5; 3]);
        assert!(!s.desk_open);
        s.toggle_desk();
        open(&mut s, "a");
        assert!(s.desk_duo_cols);
        assert_eq!(s.desk_splits, [0.4, 0.6, 0.7]);
        assert!(s.desk_open);
        assert!(!s.desk_palette_visible());
        assert_eq!(s.desk_panes.len(), 2);
        s.desk_drop_pane(id, 0, false);
        assert!(s.desk_duo_cols);
        s.desk_drop_pane(s.desk_panes[0].id, 0, false);
        assert!(!s.desk_duo_cols);
        open(&mut s, "b");
        assert!(s.desk_palette_visible());
        assert!(s.desk_panes.is_empty());
    }

    #[test]
    fn a_switch_keeps_the_desk_layout_and_selected_run_per_conversation() {
        let (mut s, mut rx) = online();
        open(&mut s, "a");
        drain(&mut rx);
        s.desk_open_path("/tmp/a/one.md");
        s.desk_open_path("/tmp/a/two.md");
        let first = s.desk_panes[0].id;
        let (start_x, start_y) = (s.desk_panes[0].x, s.desk_panes[0].y);
        s.desk_move_pane(first, [start_x, start_y, 624.0, 330.0], 2.0, 4.0);
        s.desk_finish_drag();
        let layout: Vec<(String, f32, f32, f32, f32)> = s
            .desk_panes
            .iter()
            .map(|pane| (pane.path.clone(), pane.x, pane.y, pane.w, pane.h))
            .collect();
        s.desk_toggle_solo(first);
        s.show_desk_tab("changes");
        s.select_dag("run-old");
        let actions = drain(&mut rx);
        assert!(
            actions
                .iter()
                .any(|action| matches!(action, Action::LoadDag { run_id } if run_id == "run-old"))
        );

        open(&mut s, "b");
        drain(&mut rx);
        assert!(s.desk_panes.is_empty());
        assert!(s.dag_selected.is_none());

        s.dag_selected = Some("run-b".into());
        s.dag_busy = true;
        s.apply(
            Update::DagRuns {
                session: "a".into(),
                runs: vec![DagRunRow {
                    id: "run-old".into(),
                    kind: "dag".into(),
                    task_summary: None,
                    status: "completed".into(),
                }],
            },
            &mut Tx::default(),
        );
        s.apply(
            Update::DagStopped {
                session: "a".into(),
                run_id: "run-old".into(),
                found: true,
            },
            &mut Tx::default(),
        );
        s.apply(
            Update::DeskDeliverables {
                session: "a".into(),
                files: vec![],
            },
            &mut Tx::default(),
        );
        s.apply(
            Update::DeskFile {
                session: "a".into(),
                pane_id: first,
                content: "late".into(),
                truncated: false,
            },
            &mut Tx::default(),
        );
        assert!(s.dag_runs.is_none());
        assert!(s.dag_busy);
        assert!(s.dag_status.is_none());
        assert!(s.desk_deliverables.is_none());
        assert!(s.desk_panes.is_empty());
        s.dag_busy = false;
        s.dag_selected = None;

        open(&mut s, "a");
        let actions = drain(&mut rx);
        assert_eq!(s.dag_selected.as_deref(), Some("run-old"));
        assert!(s.dag_snapshot_busy);
        assert!(
            actions
                .iter()
                .any(|action| matches!(action, Action::LoadDag { run_id } if run_id == "run-old"))
        );
        let loaded: Vec<(u64, String)> = actions
            .iter()
            .filter_map(|action| match action {
                Action::LoadDeskFile { pane_id, path } => Some((*pane_id, path.clone())),
                _ => None,
            })
            .collect();
        assert_eq!(
            loaded
                .iter()
                .map(|(_, path)| path.as_str())
                .collect::<Vec<_>>(),
            ["/tmp/a/one.md", "/tmp/a/two.md"]
        );
        assert_eq!(s.desk_panes.len(), 2);
        assert_eq!(s.desk_tab, "changes");
        assert!(s.desk_open);
        let restored: Vec<(String, f32, f32, f32, f32)> = s
            .desk_panes
            .iter()
            .map(|pane| (pane.path.clone(), pane.x, pane.y, pane.w, pane.h))
            .collect();
        assert_eq!(restored, layout);
        assert_eq!(s.desk_solo, Some(s.desk_panes[0].id));

        s.apply(
            Update::DagSnapshot {
                session: "a".into(),
                snapshot: snapshot("run-old", "completed"),
            },
            &mut Tx::default(),
        );
        let ids: Vec<u64> = s.desk_panes.iter().map(|pane| pane.id).collect();
        s.apply(
            Update::DeskFile {
                session: "a".into(),
                pane_id: ids[0],
                content: "# one".into(),
                truncated: false,
            },
            &mut Tx::default(),
        );
        s.apply(
            Update::DeskFile {
                session: "a".into(),
                pane_id: ids[1],
                content: "# two".into(),
                truncated: false,
            },
            &mut Tx::default(),
        );
        assert!(!s.dag_snapshot_busy);
        assert_eq!(
            s.dag_snapshot
                .as_ref()
                .map(|snapshot| snapshot.files[0].status.as_str()),
            Some("completed")
        );
        assert_eq!(s.desk_panes[0].body, "# one");
        assert_eq!(s.desk_panes[1].body, "# two");
        assert!(!s.desk_panes[0].loading && !s.desk_panes[1].loading);
    }

    #[test]
    fn a_reloaded_page_restores_the_saved_layout_and_earlier_run() {
        crate::persist::reset_session_storage();
        let (dir, prefs) = temp_prefs("reload");
        let (mut s, mut rx) = online();
        s.adopt_prefs(prefs);
        open(&mut s, "a");
        drain(&mut rx);
        s.desk_open_path("/tmp/a/one.md");
        s.desk_open_path("/tmp/a/two.md");
        let moved = s.desk_panes[0].id;
        let start = [s.desk_panes[0].x, s.desk_panes[0].y];
        s.desk_move_pane(moved, [start[0], start[1], 624.0, 330.0], 1.0, 2.0);
        s.desk_finish_drag();
        let layout: Vec<(String, f32, f32, f32, f32)> = s
            .desk_panes
            .iter()
            .map(|pane| (pane.path.clone(), pane.x, pane.y, pane.w, pane.h))
            .collect();
        s.desk_toggle_solo(moved);
        s.select_dag("run-old");
        drain(&mut rx);

        let (mut reopened, mut rx) = online();
        reopened.adopt_prefs(rune::prefs::Prefs::at(dir.join("prefs.json")));
        open_with(&mut reopened, "a", vec![stored_dag("run-new")]);
        let actions = drain(&mut rx);
        assert_eq!(reopened.dag_selected.as_deref(), Some("run-old"));
        assert!(
            actions
                .iter()
                .any(|action| matches!(action, Action::LoadDag { run_id } if run_id == "run-old"))
        );
        let restored: Vec<(String, f32, f32, f32, f32)> = reopened
            .desk_panes
            .iter()
            .map(|pane| (pane.path.clone(), pane.x, pane.y, pane.w, pane.h))
            .collect();
        assert_eq!(restored, layout);
        assert_eq!(reopened.desk_solo, Some(reopened.desk_panes[0].id));
        assert_eq!(
            actions
                .iter()
                .filter(|action| matches!(action, Action::LoadDeskFile { .. }))
                .count(),
            2
        );

        crate::persist::reset_session_storage();
        let (mut restarted, mut rx) = online();
        restarted.adopt_prefs(rune::prefs::Prefs::at(dir.join("prefs.json")));
        open_with(&mut restarted, "a", vec![stored_dag("run-new")]);
        let actions = drain(&mut rx);
        assert!(restarted.desk_panes.is_empty());
        assert!(!restarted.desk_open);
        assert_eq!(restarted.dag_selected.as_deref(), Some("run-new"));
        assert!(
            actions
                .iter()
                .any(|action| matches!(action, Action::LoadDag { run_id } if run_id == "run-new"))
        );
        if let Ok(raw) = std::fs::read_to_string(dir.join("prefs.json")) {
            assert!(!raw.contains("raven.session.view."));
        }

        let (mut fresh, mut rx) = online();
        open_with(
            &mut fresh,
            "b",
            vec![stored_dag("run-1"), stored_dag("run-2")],
        );
        let actions = drain(&mut rx);
        assert_eq!(fresh.dag_selected.as_deref(), Some("run-2"));
        assert!(
            actions
                .iter()
                .any(|action| matches!(action, Action::LoadDag { run_id } if run_id == "run-2"))
        );
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn a_deleted_file_and_a_missing_agent_still_leave_the_other_panes() {
        let (mut s, mut rx) = online();
        open(&mut s, "a");
        drain(&mut rx);
        s.desk_open_path("/tmp/a/gone.md");
        s.desk_open_path("/tmp/a/keep.md");
        open(&mut s, "b");
        drain(&mut rx);
        open(&mut s, "a");
        let actions = drain(&mut rx);
        assert_eq!(s.desk_panes.len(), 2);
        let gone = s
            .desk_panes
            .iter()
            .find(|pane| pane.path == "/tmp/a/gone.md")
            .map(|pane| pane.id)
            .unwrap();
        let keep = s
            .desk_panes
            .iter()
            .find(|pane| pane.path == "/tmp/a/keep.md")
            .map(|pane| pane.id)
            .unwrap();
        assert!(actions.iter().any(|action| {
            matches!(action, Action::LoadDeskFile { pane_id, path } if *pane_id == gone && path == "/tmp/a/gone.md")
        }));
        s.apply(
            Update::DeskFileError {
                session: "a".into(),
                pane_id: gone,
                message: "That file is gone.".into(),
            },
            &mut Tx::default(),
        );
        s.apply(
            Update::DeskFile {
                session: "a".into(),
                pane_id: keep,
                content: "# kept".into(),
                truncated: false,
            },
            &mut Tx::default(),
        );
        let gone = s.desk_panes.iter().find(|pane| pane.id == gone).unwrap();
        assert_eq!(gone.body, "That file is gone.");
        assert!(!gone.loading);
        let keep = s.desk_panes.iter().find(|pane| pane.id == keep).unwrap();
        assert_eq!(keep.body, "# kept");
        assert!(!keep.loading);
    }

    #[test]
    fn an_unknown_pane_is_skipped_while_the_rest_of_the_layout_opens() {
        let (mut s, mut rx) = online();
        s.session_views.insert(
            "a".into(),
            SessionView {
                desk_open: true,
                desk_tab: "deliverables".into(),
                desk_solo: Some(0),
                desk_palette_x: 250.0,
                desk_palette_y: 74.0,
                desk_panes: vec![
                    SavedDeskPane {
                        kind: "unknown".into(),
                        title: "Unknown".into(),
                        path: "/tmp/a/unknown".into(),
                        ..Default::default()
                    },
                    SavedDeskPane {
                        kind: "agent".into(),
                        title: "Survey".into(),
                        path: "ctx-1".into(),
                        x: 1.0,
                        y: 2.0,
                        w: 300.0,
                        h: 200.0,
                        ..Default::default()
                    },
                    SavedDeskPane {
                        kind: "file".into(),
                        title: "notes".into(),
                        path: "/tmp/a/notes.md".into(),
                        ..Default::default()
                    },
                ],
                dag_selected: None,
                ..Default::default()
            },
        );
        open(&mut s, "a");
        let actions = drain(&mut rx);
        assert_eq!(s.desk_panes.len(), 2);
        assert!(s.desk_solo.is_none());
        assert_eq!(s.desk_panes[0].kind, DeskPaneKind::Agent);
        assert_eq!(s.desk_panes[0].path, "ctx-1");
        assert_eq!((s.desk_panes[0].x, s.desk_panes[0].y), (1.0, 2.0));
        assert_eq!(
            (
                s.desk_panes[0].w,
                s.desk_panes[0].h,
                s.desk_panes[0].loading
            ),
            (300.0, 200.0, true)
        );
        let agent = s.desk_panes[0].id;
        let file = s.desk_panes[1].id;
        assert!(actions.iter().any(|action| {
            matches!(action, Action::LoadDeskAgent { pane_id, id } if *pane_id == agent && id == "ctx-1")
        }));
        assert!(actions.iter().any(|action| {
            matches!(action, Action::LoadDeskFile { pane_id, path } if *pane_id == file && path == "/tmp/a/notes.md")
        }));
        s.apply(
            Update::DeskAgentFailed {
                session: "a".into(),
                pane_id: agent,
                message: "That subagent record is gone.".into(),
            },
            &mut Tx::default(),
        );
        s.apply(
            Update::DeskFile {
                session: "a".into(),
                pane_id: file,
                content: "# notes".into(),
                truncated: false,
            },
            &mut Tx::default(),
        );
        let agent = s.desk_panes.iter().find(|pane| pane.id == agent).unwrap();
        assert_eq!(agent.body, "That subagent record is gone.");
        assert!(!agent.loading);
        assert_eq!(s.desk_panes[1].body, "# notes");
    }

    #[test]
    fn a_restored_desk_comes_back_on_its_active_pane() {
        let (mut s, mut rx) = online();
        s.session_views.insert(
            "a".into(),
            SessionView {
                desk_open: true,
                desk_active: Some(1),
                desk_panes: vec![
                    SavedDeskPane {
                        kind: "file".into(),
                        path: "/tmp/a.md".into(),
                        ..Default::default()
                    },
                    SavedDeskPane {
                        kind: "file".into(),
                        path: "/tmp/b.md".into(),
                        ..Default::default()
                    },
                ],
                ..Default::default()
            },
        );
        open(&mut s, "a");
        let actions = drain(&mut rx);
        assert!(
            actions
                .iter()
                .filter(|action| matches!(action, Action::LoadDeskFile { .. }))
                .count()
                == 2
        );
        assert_eq!(s.desk_panes.len(), 2);
        assert_eq!(s.desk_active, Some(s.desk_panes[1].id));
        s.remember_session_view_for("a", false);
        assert_eq!(
            s.session_views.get("a").map(|view| view.desk_active),
            Some(Some(1))
        );
    }

    #[test]
    fn a_restored_agent_pane_reads_its_record_again() {
        let (mut s, mut rx) = online();
        s.session_views.insert(
            "a".into(),
            SessionView {
                desk_open: true,
                desk_panes: vec![SavedDeskPane {
                    kind: "agent".into(),
                    title: "Old title".into(),
                    path: "ctx-1".into(),
                    ..Default::default()
                }],
                ..Default::default()
            },
        );
        open(&mut s, "a");
        let actions = drain(&mut rx);
        let pane_id = s.desk_panes[0].id;
        assert!(actions.iter().any(|action| {
            matches!(action, Action::LoadDeskAgent { pane_id: id, id: target } if *id == pane_id && target == "ctx-1")
        }));
        let context: SubagentContext =
            serde_json::from_value(json!({"id":"ctx-1","label":"Fresh title","status":"done"}))
                .unwrap();
        s.apply(
            Update::DeskAgent {
                session: "a".into(),
                pane_id,
                context: Box::new(context),
            },
            &mut Tx::default(),
        );
        let pane = &s.desk_panes[0];
        assert_eq!(pane.title, "Fresh title");
        assert!(!pane.loading);
        let status = crate::i18n::shared("gui.ws.agent_ok").unwrap();
        assert!(pane.body.starts_with(&format!("{status} / raven\n")));
    }

    #[test]
    fn a_cleaned_run_clears_the_selection_without_stuck_loading() {
        let (mut s, mut rx) = online();
        s.session_views.insert(
            "a".into(),
            SessionView {
                dag_selected: Some("run-gone".into()),
                ..Default::default()
            },
        );
        open(&mut s, "a");
        let actions = drain(&mut rx);
        assert!(
            actions
                .iter()
                .any(|action| matches!(action, Action::LoadDag { run_id } if run_id == "run-gone"))
        );
        assert!(s.dag_snapshot_busy);
        s.apply(
            Update::DagSnapshotFailed {
                session: "a".into(),
                run_id: "run-gone".into(),
                message: "That run is no longer on disk.".into(),
            },
            &mut Tx::default(),
        );
        assert!(s.dag_selected.is_none());
        assert!(s.dag_snapshot.is_none());
        assert!(!s.dag_snapshot_busy);
        assert_eq!(
            s.dag_status.as_deref(),
            Some("That run is no longer on disk.")
        );
    }

    #[test]
    fn an_imported_conversation_restores_and_saves_nothing() {
        let (mut s, mut rx) = online();
        let view = SessionView {
            desk_open: true,
            desk_panes: vec![SavedDeskPane {
                kind: "file".into(),
                path: "/tmp/a/notes.md".into(),
                ..Default::default()
            }],
            dag_selected: Some("run-old".into()),
            ..Default::default()
        };
        s.session_views.insert("imported:pack".into(), view.clone());
        let mut imported = session("imported:pack");
        imported.source = "imported".into();
        s.apply(
            Update::Opened {
                session: imported,
                messages: vec![stored_dag("run-new")],
                knowledge: vec![],
            },
            &mut Tx::default(),
        );
        let actions = drain(&mut rx);
        assert!(s.desk_panes.is_empty());
        assert!(!s.desk_open);
        assert!(s.dag_selected.is_none());
        assert!(!actions.iter().any(|action| matches!(
            action,
            Action::LoadDag { .. } | Action::LoadDeskFile { .. } | Action::LoadDeskAgent { .. }
        )));
        s.remember_session_view(true);
        assert_eq!(s.session_views.get("imported:pack"), Some(&view));
    }

    #[test]
    fn a_cached_running_conversation_gets_its_desk_and_run_back() {
        let (mut s, mut rx) = online();
        open(&mut s, "a");
        emit(
            &mut s,
            "a",
            "message.start",
            json!({"turn_id":"t1","content":"ask"}),
        );
        emit(&mut s, "a", "token.delta", json!({"text":"cached"}));
        s.desk_open_path("/tmp/a/one.md");
        s.desk_open_path("/tmp/a/two.md");
        s.select_dag("run-old");
        drain(&mut rx);
        open(&mut s, "b");
        drain(&mut rx);
        assert!(s.is_parked("a"));
        s.open(Action::Open(session("a")));
        let actions = drain(&mut rx);
        assert!(
            actions
                .iter()
                .any(|action| matches!(action, Action::ResumeCached(entry) if entry.id == "a"))
        );
        s.apply(Update::Resumed(session("a")), &mut Tx::default());
        let actions = drain(&mut rx);
        assert_eq!(s.entries.last().unwrap().text, "cached");
        assert_eq!(s.desk_panes.len(), 2);
        assert_eq!(s.dag_selected.as_deref(), Some("run-old"));
        assert!(
            actions
                .iter()
                .any(|action| matches!(action, Action::LoadDag { run_id } if run_id == "run-old"))
        );
        assert_eq!(
            actions
                .iter()
                .filter(|action| matches!(action, Action::LoadDeskFile { .. }))
                .count(),
            2
        );
    }

    #[test]
    fn a_restored_instance_whose_history_fails_is_reported_in_its_pane() {
        let (mut s, mut rx) = online();
        s.session_views.insert(
            "a".into(),
            SessionView {
                desk_open: true,
                desk_panes: vec![SavedDeskPane {
                    kind: "instance".into(),
                    title: "Survey".into(),
                    path: "hermes-1".into(),
                    agent: "hermes".into(),
                    handle: "hermes-1".into(),
                    ..Default::default()
                }],
                ..Default::default()
            },
        );
        open(&mut s, "a");
        let actions = drain(&mut rx);
        let pane_id = s.desk_panes[0].id;
        assert!(s.desk_panes[0].loading);
        assert!(actions.iter().any(|action| matches!(
            action,
            Action::LoadSubagentInstanceTurns { agent, handle }
                if agent == "hermes" && handle == "hermes-1"
        )));
        s.apply(
            Update::SubagentInstanceTurnsFailed {
                session: "a".into(),
                agent: "hermes".into(),
                handle: "hermes-1".into(),
                message: "That instance is gone.".into(),
            },
            &mut Tx::default(),
        );
        let pane = s.desk_panes.iter().find(|pane| pane.id == pane_id).unwrap();
        assert_eq!(pane.body, "That instance is gone.");
        assert!(!pane.loading);
    }
}
