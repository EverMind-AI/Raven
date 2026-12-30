//! Trajectory selection, detail tabs and incremental updates for the list and waterfall.

use super::{
    Action, Connection, State, TrajectoryChangesReply, TrajectoryDetail, Tx, insert_sorted,
};

mod waterfall;
pub use waterfall::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub enum TrajectoryView {
    #[default]
    List,
    Waterfall,
}

/// The tabs a detail offers: the overview, then every block the pane does not
/// read for itself.
pub fn trajectory_visible_tabs(detail: &TrajectoryDetail) -> Vec<String> {
    let mut tabs = vec!["overview".to_owned()];
    for block in &detail.blocks {
        if matches!(block.id.as_str(), "outline" | "files" | "file") {
            continue;
        }
        tabs.push(block.id.clone());
    }
    tabs
}

impl State {
    /// Ask the trajectory what changed since the last read. The page follows
    /// the conversation it is about, the way a reader expects.
    pub fn poll_trajectory(&mut self, seconds: f64) -> bool {
        // A poll nobody asked for must not raise an error bar of its own.
        if !self.trajectory_open || self.commands.is_none() {
            return false;
        }
        let Some(session) = self.trajectory_session.clone() else {
            return false;
        };
        if self.trajectory_entries.is_none() || self.trajectory_epoch.is_empty() {
            return false;
        }
        // The feed continues from a whole snapshot; a walk with pages still
        // to read is not one yet.
        if !self.trajectory_complete || self.trajectory_next_cursor.is_some() {
            return false;
        }
        if self.trajectory_live_busy || self.trajectory_busy {
            return true;
        }
        if seconds < self.trajectory_poll_at {
            return true;
        }
        self.trajectory_poll_at = seconds + 2.0;
        self.trajectory_live_busy = true;
        self.dispatch(Action::LoadTrajectoryChanges {
            session_key: session,
            epoch: self.trajectory_epoch.clone(),
            after_revision: self.trajectory_revision,
        });
        true
    }

    pub fn trajectory_tab(&self) -> &str {
        self.trajectory_detail
            .as_ref()
            .and_then(|d| self.trajectory_tabs.get(&d.entry_id))
            .map(String::as_str)
            .unwrap_or("overview")
    }

    pub fn trajectory_pinned_tab(&self) -> Option<&str> {
        self.trajectory_pins
            .get(self.trajectory_session.as_ref()?)
            .map(String::as_str)
    }

    pub fn set_trajectory_view(&mut self, view: TrajectoryView, tx: &mut Tx) {
        self.trajectory_view = view;
        self.reveal_trajectory_selection(tx);
    }

    pub fn set_trajectory_tab(&mut self, tab: &str, tx: &mut Tx) {
        let Some(detail) = &self.trajectory_detail else {
            return;
        };
        if !trajectory_visible_tabs(detail)
            .iter()
            .any(|item| item == tab)
        {
            return;
        }
        self.trajectory_tabs
            .insert(detail.entry_id.clone(), tab.to_owned());
        self.show_trajectory_tab(tx);
    }

    pub(super) fn show_trajectory_tab(&mut self, tx: &mut Tx) {
        tx.scroll_into_view_in(
            "trajectory-tabs",
            format!("trajectory-tab-{}", self.trajectory_tab()),
        );
        tx.scroll_to_instant("trajectory-blocks", 0.0, 0.0);
        self.read_trajectory_tab();
    }

    pub(super) fn read_trajectory_tab(&mut self) {
        let tab = self.trajectory_tab();
        if tab != "overview"
            && !self.trajectory_blocks.contains_key(tab)
            && self.trajectory_detail.as_ref().is_some_and(|detail| {
                detail
                    .blocks
                    .iter()
                    .any(|block| block.id == tab && block.availability == "available")
            })
        {
            self.open_trajectory_block(&tab.to_owned());
        }
    }

    pub fn toggle_trajectory_pin(&mut self) {
        let Some(session) = self.trajectory_session.clone() else {
            return;
        };
        if self.trajectory_detail.is_none() {
            return;
        }
        let tab = self.trajectory_tab().to_owned();
        if self.trajectory_pinned_tab() == Some(&tab) {
            self.trajectory_pins.remove(&session);
        } else {
            self.trajectory_pins.insert(session, tab);
        }
    }

    pub fn toggle_trajectory_agent(&mut self, key: &str) {
        let folded_by_default = self.trajectory_waterfall.agents.len() > 1;
        let open = self
            .trajectory_agent_folds
            .get(key)
            .copied()
            .unwrap_or(!folded_by_default);
        self.trajectory_agent_folds.insert(key.to_owned(), !open);
        self.refresh_trajectory_waterfall_rows();
    }

    pub fn toggle_trajectory_turn(&mut self, key: &str) {
        if !self.trajectory_open_turns.remove(key) {
            self.trajectory_open_turns.insert(key.to_owned());
        }
        self.refresh_trajectory_waterfall_rows();
    }

    fn refresh_trajectory_waterfall_rows(&mut self) {
        self.trajectory_waterfall_rows = waterfall::display_rows(
            &self.trajectory_waterfall,
            &self.trajectory_agent_folds,
            &self.trajectory_open_turns,
        );
        self.trajectory_waterfall_version = self.trajectory_waterfall_version.wrapping_add(1);
    }

    pub(crate) fn refresh_trajectory_waterfall_from_entries(&mut self) {
        self.trajectory_waterfall_index =
            waterfall::WaterfallIndex::new(crate::clock::now_ms() as i64);
        self.trajectory_waterfall_index
            .add(self.trajectory_entries.as_deref().unwrap_or_default());
        self.update_trajectory_waterfall();
    }

    pub(super) fn update_trajectory_waterfall(&mut self) {
        self.trajectory_waterfall = self.trajectory_waterfall_index.waterfall();
        self.trajectory_waterfall_axis = waterfall::build_axis(&self.trajectory_waterfall);
        self.trajectory_figures = waterfall::summarize(
            &self.trajectory_waterfall,
            self.trajectory_entries.as_deref().unwrap_or_default(),
        );
        // A dispatch may arrive after the worker. Keep an exposed selection
        // visible if the new identity moves it, but respect explicit folds.
        if self.trajectory_view == TrajectoryView::Waterfall
            && let Some(id) = self.trajectory_selected.clone()
        {
            let key = format!("trajectory-wf-row-{id}");
            if self
                .trajectory_waterfall_rows
                .iter()
                .any(|row| row.key() == key)
            {
                self.expand_trajectory_owner(&id);
            }
        }
        self.refresh_trajectory_waterfall_rows();
    }

    fn reveal_trajectory_selection(&mut self, tx: &mut Tx) {
        let Some(id) = self.trajectory_selected.clone() else {
            return;
        };
        if self.trajectory_view == TrajectoryView::List {
            tx.scroll_into_view_in("trajectory-entries", format!("trajectory-{id}"));
            return;
        }
        if self.expand_trajectory_owner(&id) {
            self.refresh_trajectory_waterfall_rows();
        }
        tx.scroll_into_view_in("trajectory-waterfall", format!("trajectory-wf-row-{id}"));
    }

    fn expand_trajectory_owner(&mut self, id: &str) -> bool {
        let Some((agent, turn)) = waterfall::locate_entry(&self.trajectory_waterfall, id) else {
            return false;
        };
        let agent = &self.trajectory_waterfall.agents[agent];
        let mut changed = self.trajectory_agent_folds.insert(agent.key.clone(), true) != Some(true);
        if let Some(index) = turn {
            changed |= self
                .trajectory_open_turns
                .insert(waterfall::turn_key(agent, &agent.turns[index]));
        }
        changed
    }

    pub(super) fn land_trajectory_tab(&mut self, detail: &TrajectoryDetail) {
        let visible = trajectory_visible_tabs(detail);
        let tab = if self.trajectory_tab_arrival.take().as_deref() == Some(&detail.entry_id) {
            self.trajectory_pinned_tab()
                .filter(|tab| visible.iter().any(|item| item == tab))
        } else {
            None
        };
        let tab = tab
            .or_else(|| {
                self.trajectory_tabs
                    .get(&detail.entry_id)
                    .map(String::as_str)
            })
            .filter(|tab| visible.iter().any(|item| item == tab))
            .unwrap_or("overview")
            .to_owned();
        self.trajectory_tabs.insert(detail.entry_id.clone(), tab);
    }

    fn clear_trajectory_detail(&mut self) {
        self.trajectory_detail = None;
        self.trajectory_detail_busy = false;
        self.trajectory_block_busy = false;
        self.trajectory_detail_version = self.trajectory_detail_version.wrapping_add(1);
        self.trajectory_blocks.clear();
        self.trajectory_block_meta.clear();
        self.trajectory_block_cursors.clear();
        self.trajectory_json_folds.clear();
        self.trajectory_json_shown.clear();
        self.trajectory_copied = None;
        self.trajectory_copied_at = None;
        self.trajectory_status = None;
    }

    fn clear_trajectory_selection(&mut self) {
        self.trajectory_selected = None;
        self.trajectory_tab_arrival = None;
        self.clear_trajectory_detail();
    }

    pub fn open_trajectory(&mut self) {
        self.nav_drawer_open = false;
        self.rail_more_open = false;
        self.import_export_open = false;
        self.trajectory_open = true;
        self.browser_open = false;
        self.settings_open = false;
        self.skills_open = false;
        self.workspace_open = false;
        self.tasks_open = false;
        self.dag_open = false;
        self.memory_open = false;
        self.knowledge_open = false;
        self.subagents_open = false;
        self.extagents_open = false;
        let session = self.selected.as_ref().map(|session| session.id.clone());
        if session.is_none() || self.trajectory_session != session {
            self.trajectory_session = session;
            self.trajectory_state = None;
            self.trajectory_entries = None;
            self.trajectory_index_state = None;
            self.trajectory_next_cursor = None;
            self.trajectory_complete = false;
            self.trajectory_busy = false;
            self.trajectory_more_busy = false;
            self.trajectory_live_busy = false;
            self.trajectory_epoch.clear();
            self.trajectory_revision = 0;
            self.trajectory_walk_restarts = 0;
            self.trajectory_fault = None;
            self.clear_trajectory_selection();
            self.trajectory_tabs.clear();
            self.trajectory_agent_folds.clear();
            self.trajectory_open_turns.clear();
            self.refresh_trajectory_waterfall_from_entries();
        } else if let Some(detail) = self.trajectory_detail.as_ref()
            && let Some(pin) = self.trajectory_pinned_tab()
            && trajectory_visible_tabs(detail)
                .iter()
                .any(|item| item == pin)
        {
            self.trajectory_tabs
                .insert(detail.entry_id.clone(), pin.to_owned());
            self.read_trajectory_tab();
        }
        if self.trajectory_session.is_none() {
            self.trajectory_status = Some("Open a session to see its trajectory.".into());
            return;
        }
        if self.trajectory_entries.is_none() && !self.trajectory_busy {
            self.trajectory_busy = self.dispatch(Action::LoadTrajectory);
        }
    }

    pub fn close_trajectory(&mut self) {
        self.trajectory_open = false;
        self.trajectory_busy = false;
        self.trajectory_more_busy = false;
        self.trajectory_detail_busy = false;
    }

    pub fn refresh_trajectory(&mut self) {
        if self.trajectory_busy || self.trajectory_more_busy {
            return;
        }
        self.trajectory_fault = None;
        self.trajectory_walk_restarts = 0;
        self.trajectory_busy = self.dispatch(Action::LoadTrajectory);
    }

    /// Read the next page of the entry list from the snapshot cursor. A
    /// cursor whose snapshot is gone starts the walk over in the handler.
    pub fn load_more_trajectory(&mut self) {
        if self.trajectory_more_busy || self.trajectory_busy || self.commands.is_none() {
            return;
        }
        let Some(cursor) = self.trajectory_next_cursor.clone() else {
            return;
        };
        let Some(session) = self.trajectory_session.clone() else {
            return;
        };
        self.trajectory_more_busy = self.dispatch(Action::LoadTrajectoryPage {
            session_key: session,
            cursor,
        });
    }

    /// Fold or open one JSON subtree of a block body.
    pub fn set_trajectory_json_fold(&mut self, path: &str, open: bool) {
        self.trajectory_json_folds.insert(path.to_owned(), open);
    }

    /// Draw the next chunk of children of one JSON node or list block.
    pub fn show_more_trajectory_json(&mut self, path: &str, shown: usize) {
        self.trajectory_json_shown.insert(path.to_owned(), shown);
    }

    pub fn select_trajectory(&mut self, entry_id: &str, revision: u64, tx: &mut Tx) {
        let switching = self.trajectory_selected.as_deref() != Some(entry_id);
        if switching {
            self.trajectory_tab_arrival = Some(entry_id.to_owned());
            self.trajectory_selected = Some(entry_id.to_owned());
        }
        self.reveal_trajectory_selection(tx);
        self.read_trajectory_detail(entry_id, revision, tx);
    }

    fn read_trajectory_detail(&mut self, entry_id: &str, revision: u64, tx: &mut Tx) {
        if self.trajectory_detail.as_ref().is_some_and(|d| {
            d.entry_id == entry_id
                && d.entry_revision == revision
                && d.epoch == self.trajectory_epoch
        }) {
            return;
        }
        self.clear_trajectory_detail();
        let Some(session_key) = self.trajectory_session.clone() else {
            return;
        };
        let request = self.trajectory_detail_version;
        if self.connection == Connection::Demo {
            self.demo_trajectory_detail(entry_id, request, tx);
        } else {
            self.trajectory_detail_busy = self.dispatch(Action::LoadTrajectoryDetail {
                session_key,
                request,
                entry_id: entry_id.to_owned(),
                revision,
            });
        }
    }

    pub(super) fn reconcile_trajectory_selection(&mut self, tx: &mut Tx) {
        let Some(id) = self.trajectory_selected.clone() else {
            return;
        };
        let entry = self
            .trajectory_entries
            .as_deref()
            .unwrap_or_default()
            .iter()
            .find(|entry| entry.entry_id == id);
        if let Some(entry) = entry {
            let revision = entry.revision;
            if self.trajectory_detail.is_none() && !self.trajectory_detail_busy {
                self.reveal_trajectory_selection(tx);
            }
            self.read_trajectory_detail(&id, revision, tx);
        } else if self.trajectory_next_cursor.is_none() {
            self.clear_trajectory_selection();
        } else {
            self.clear_trajectory_detail();
        }
    }

    /// Read one block of the trajectory entry in full. The descriptor holds
    /// a preview of it; the body is read on a press.
    pub fn open_trajectory_block(&mut self, block_id: &str) {
        if self.trajectory_block_busy {
            return;
        }
        let Some(detail) = self.trajectory_detail.as_ref() else {
            return;
        };
        let Some(session) = self.trajectory_session.clone() else {
            return;
        };
        if detail.epoch.trim().is_empty() {
            self.trajectory_status =
                Some("This gateway does not say which version of the entry this is.".into());
            return;
        }
        self.trajectory_block_busy = self.commands.is_some();
        if self.trajectory_block_busy {
            self.dispatch(Action::LoadTrajectoryBlock {
                request: self.trajectory_detail_version,
                session_key: session,
                entry_id: detail.entry_id.clone(),
                entry_revision: detail.entry_revision,
                epoch: detail.epoch.clone(),
                block_id: block_id.to_owned(),
                cursor: None,
            });
        }
    }

    /// Read the next page of a block whose list outgrew one answer: the
    /// items are joined onto the pages already on screen.
    pub fn load_more_trajectory_block(&mut self, block_id: &str) {
        if self.trajectory_block_busy || self.commands.is_none() {
            return;
        }
        let Some(cursor) = self.trajectory_block_cursors.get(block_id).cloned() else {
            return;
        };
        let Some(detail) = self.trajectory_detail.as_ref() else {
            return;
        };
        let Some(session) = self.trajectory_session.clone() else {
            return;
        };
        self.trajectory_block_busy = self.dispatch(Action::LoadTrajectoryBlock {
            request: self.trajectory_detail_version,
            session_key: session,
            entry_id: detail.entry_id.clone(),
            entry_revision: detail.entry_revision,
            epoch: detail.epoch.clone(),
            block_id: block_id.to_owned(),
            cursor: Some(cursor),
        });
    }

    pub(super) fn apply_trajectory_changes(&mut self, batch: TrajectoryChangesReply, tx: &mut Tx) {
        self.trajectory_live_busy = false;
        // The index was rebuilt under the reader, or another index
        // answered: the snapshot on screen is not this one, so it is
        // read over rather than patched.
        if batch.reset_required || batch.epoch != self.trajectory_epoch {
            self.clear_trajectory_detail();
            self.trajectory_epoch = String::new();
            self.trajectory_revision = 0;
            self.trajectory_next_cursor = None;
            self.trajectory_complete = false;
            self.trajectory_walk_restarts = 0;
            self.trajectory_busy = self.dispatch(Action::LoadTrajectory);
            return;
        }
        if batch.from_revision != self.trajectory_revision
            || batch.to_revision < batch.from_revision
        {
            return;
        }
        if batch.has_more {
            self.trajectory_poll_at = 0.0;
        }
        self.trajectory_phase = batch.index_state.phase.clone();
        self.trajectory_index_state = Some(batch.index_state);
        self.trajectory_revision = batch.to_revision;
        self.trajectory_fault = None;
        let changed = !batch.upserts.is_empty() || !batch.removed.is_empty();
        let ticking = self
            .trajectory_waterfall_index
            .set_now(crate::clock::now_ms() as i64);
        if changed {
            self.trajectory_entries_version = self.trajectory_entries_version.wrapping_add(1);
            let removed: Vec<_> = batch
                .removed
                .iter()
                .map(|gone| gone.entry_id.clone())
                .collect();
            if let Some(entries) = self.trajectory_entries.as_mut() {
                for entry in &batch.upserts {
                    insert_sorted(entries, entry.clone());
                }
                if !removed.is_empty() {
                    let gone: std::collections::BTreeSet<_> = removed.iter().collect();
                    entries.retain(|entry| !gone.contains(&entry.entry_id));
                }
            }
            for id in &removed {
                self.trajectory_tabs.remove(id);
            }
            self.trajectory_waterfall_index
                .apply_changes(&batch.upserts, &removed);
        }
        if changed || ticking {
            self.update_trajectory_waterfall();
        }
        if let Some(id) = self.trajectory_selected.clone() {
            if let Some(gone) = batch.removed.iter().find(|gone| gone.entry_id == id) {
                self.clear_trajectory_selection();
                if let Some(target) = &gone.replaced_by
                    && let Some(entry) = self
                        .trajectory_entries
                        .iter()
                        .flatten()
                        .find(|e| &e.entry_id == target)
                {
                    self.select_trajectory(target, entry.revision, tx);
                }
            } else if let Some(entry) = batch.upserts.iter().find(|entry| entry.entry_id == id) {
                self.read_trajectory_detail(&id, entry.revision, tx);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::app::Update;
    use crate::protocol::{Session, TrajectoryBlockDescriptor, TrajectoryEntry, TrajectoryRemoved};
    use serde_json::json;

    fn entry(id: &str, revision: u64, at: u64) -> TrajectoryEntry {
        TrajectoryEntry {
            entry_id: id.into(),
            revision,
            sort_key: vec![json!(at)],
            ..Default::default()
        }
    }

    fn descriptor(entry_id: &str, revision: u64, tabs: &[&str]) -> Box<TrajectoryDetail> {
        Box::new(TrajectoryDetail {
            entry_id: entry_id.into(),
            entry_revision: revision,
            epoch: "epoch-1".into(),
            blocks: tabs
                .iter()
                .map(|id| TrajectoryBlockDescriptor {
                    id: (*id).into(),
                    renderer: "text".into(),
                    availability: "available".into(),
                    ..Default::default()
                })
                .collect(),
            ..Default::default()
        })
    }

    fn land(state: &mut State, id: &str, revision: u64, tabs: &[&str]) {
        state.apply(
            Update::TrajectoryDetail {
                request: state.trajectory_detail_version,
                detail: descriptor(id, revision, tabs),
            },
            &mut Tx::default(),
        );
    }

    #[test]
    fn a_pin_applies_on_arrival_only_and_survives_a_missing_tab() {
        let mut state = State::default();
        let mut tx = Tx::default();
        state.trajectory_session = Some("s1".into());
        let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
        state.commands = Some(sender);
        state.select_trajectory("a", 1, &mut tx);
        land(
            &mut state,
            "a",
            1,
            &["outline", "file", "files", "messages", "raw"],
        );
        assert_eq!(
            trajectory_visible_tabs(state.trajectory_detail.as_ref().unwrap()),
            ["overview", "messages", "raw"]
        );
        state.set_trajectory_tab("messages", &mut tx);
        state.toggle_trajectory_pin();
        state.select_trajectory("b", 2, &mut tx);
        land(&mut state, "b", 2, &["raw"]);
        assert_eq!(state.trajectory_tab(), "overview");
        assert_eq!(state.trajectory_pinned_tab(), Some("messages"));
        state.select_trajectory("c", 3, &mut tx);
        land(&mut state, "c", 3, &["messages", "raw"]);
        assert_eq!(state.trajectory_tab(), "messages");
        let mut reads = Vec::new();
        while let Ok(action) = actions.try_recv() {
            if let Action::LoadTrajectoryBlock {
                entry_id, block_id, ..
            } = action
            {
                reads.push((entry_id, block_id));
            }
        }
        assert_eq!(
            reads,
            vec![
                ("a".into(), "messages".into()),
                ("c".into(), "messages".into())
            ]
        );
        state.set_trajectory_tab("raw", &mut tx);
        state.select_trajectory("c", 4, &mut tx);
        land(&mut state, "c", 4, &["messages", "raw"]);
        assert_eq!(state.trajectory_tab(), "raw");
        state.select_trajectory("a", 1, &mut tx);
        land(&mut state, "a", 1, &["messages"]);
        state.toggle_trajectory_pin();
        assert_eq!(state.trajectory_pinned_tab(), None);
        state.select_trajectory("c", 4, &mut tx);
        land(&mut state, "c", 4, &["messages", "raw"]);
        assert_eq!(state.trajectory_tab(), "raw");
    }

    #[test]
    fn a_session_switch_keeps_pins_separate_and_discards_the_old_selection() {
        let mut state = State::default();
        state.demo();
        state.open_trajectory();
        state.set_trajectory_tab("block-1", &mut Tx::default());
        state.toggle_trajectory_pin();
        state.set_trajectory_tab("overview", &mut Tx::default());
        state.close_trajectory();
        state.open_trajectory();
        assert_eq!(state.trajectory_tab(), "block-1");
        state.selected = Some(Session::new("s2".into(), "Other".into()));
        state.open_trajectory();
        assert_eq!(state.trajectory_pinned_tab(), None);
        assert!(state.trajectory_tab_arrival.is_none() && state.trajectory_selected.is_none());
        assert!(state.trajectory_tabs.is_empty() && state.trajectory_waterfall_rows.is_empty());
        state.selected = Some(Session::new("demo:checks".into(), "First".into()));
        state.open_trajectory();
        assert_eq!(state.trajectory_pinned_tab(), Some("block-1"));
    }

    #[test]
    fn a_late_detail_or_block_cannot_overwrite_a_newer_selection() {
        let mut state = State::default();
        let mut tx = Tx::default();
        state.trajectory_session = Some("s1".into());
        let (sender, _actions) = tokio::sync::mpsc::unbounded_channel();
        state.commands = Some(sender);
        state.select_trajectory("a", 1, &mut tx);
        let request = state.trajectory_detail_version;
        land(&mut state, "a", 1, &["raw"]);
        state.set_trajectory_tab("raw", &mut tx);
        state.select_trajectory("a", 2, &mut tx);
        state.apply(
            Update::TrajectoryDetail {
                request,
                detail: descriptor("a", 1, &["messages"]),
            },
            &mut tx,
        );
        state.apply(
            Update::TrajectoryDetailFailed {
                request,
                reason: "late".into(),
            },
            &mut tx,
        );
        assert!(state.trajectory_detail.is_none() && state.trajectory_detail_busy);
        land(&mut state, "a", 2, &["raw"]);
        state.apply(
            Update::TrajectoryBlock {
                request,
                block_id: "raw".into(),
                renderer: "text".into(),
                availability: "available".into(),
                integrity: vec![],
                truncated: false,
                total_items: None,
                reason: None,
                data: Some(json!("old")),
                next_cursor: None,
                append: false,
            },
            &mut tx,
        );
        assert!(state.trajectory_blocks.is_empty() && state.trajectory_block_busy);
        assert_eq!(state.trajectory_tab(), "raw");
        assert_eq!(state.trajectory_detail.unwrap().entry_revision, 2);
    }

    #[test]
    fn paging_and_live_updates_respect_a_fold_and_ignore_a_previous_session() {
        let mut state = State::default();
        let mut tx = Tx::default();
        state.demo();
        state.set_trajectory_view(TrajectoryView::Waterfall, &mut tx);
        state.toggle_trajectory_agent("main");
        state.apply(
            Update::TrajectoryEntries {
                session_key: "other".into(),
                entries: vec![],
                epoch: "other".into(),
                revision: 3,
                next_cursor: None,
                complete: true,
                index_state: Default::default(),
            },
            &mut tx,
        );
        assert_eq!(state.trajectory_epoch, "demo-epoch");
        let before = state.trajectory_entries.as_ref().unwrap().len();
        state.apply(
            Update::TrajectoryPage {
                entries: vec![entry("extra", 4, 21), entry("extra", 4, 21)],
                epoch: "demo-epoch".into(),
                revision: 4,
                next_cursor: None,
                complete: true,
                index_state: Default::default(),
            },
            &mut tx,
        );
        assert_eq!(state.trajectory_entries.as_ref().unwrap().len(), before + 1);
        assert_eq!(state.trajectory_agent_folds.get("main"), Some(&false));
        let mut revised = state.trajectory_entries.as_ref().unwrap()[0].clone();
        revised.revision = 5;
        state.apply(
            Update::TrajectoryChanges(TrajectoryChangesReply {
                epoch: "demo-epoch".into(),
                from_revision: 4,
                to_revision: 5,
                upserts: vec![revised],
                ..Default::default()
            }),
            &mut tx,
        );
        assert_eq!(state.trajectory_agent_folds.get("main"), Some(&false));
        assert_eq!(state.trajectory_detail.as_ref().unwrap().entry_revision, 5);
        assert_eq!(state.trajectory_waterfall.agents[0].loose.len(), 1);
    }

    #[test]
    fn changes_move_the_selected_span_then_follow_a_replacement_or_clear_it() {
        let mut state = State::default();
        let mut tx = Tx::default();
        state.trajectory_session = Some("s1".into());
        let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
        state.commands = Some(sender);
        state.apply(
            Update::TrajectoryEntries {
                session_key: "s1".into(),
                entries: vec![entry("a", 1, 1), entry("other", 1, 2)],
                epoch: "epoch-1".into(),
                revision: 1,
                next_cursor: None,
                complete: true,
                index_state: Default::default(),
            },
            &mut tx,
        );
        state.select_trajectory("a", 1, &mut tx);
        land(&mut state, "a", 1, &["raw"]);
        state.set_trajectory_view(TrajectoryView::Waterfall, &mut tx);
        assert!(matches!(
            actions.try_recv(),
            Ok(Action::LoadTrajectoryDetail { revision: 1, .. })
        ));
        let batch = |from, upserts, removed| {
            Update::TrajectoryChanges(TrajectoryChangesReply {
                epoch: "epoch-1".into(),
                from_revision: from,
                to_revision: from + 1,
                upserts,
                removed,
                ..Default::default()
            })
        };
        let moved = TrajectoryEntry {
            subagent_scope: Some("sub".into()),
            turn_span_id: Some("T2".into()),
            ..entry("a", 2, 0)
        };
        state.apply(batch(1, vec![moved], vec![]), &mut tx);
        assert!(matches!(
            actions.try_recv(),
            Ok(Action::LoadTrajectoryDetail { revision: 2, .. })
        ));
        assert!(
            state
                .trajectory_waterfall_rows
                .iter()
                .any(|r| r.key() == "trajectory-wf-row-a")
        );
        assert!(state.trajectory_open_turns.contains("scope:sub:sub/T2"));
        land(&mut state, "a", 2, &["raw"]);
        let version = state.trajectory_waterfall_version;
        state.apply(batch(1, vec![entry("old", 1, 0)], vec![]), &mut tx);
        assert_eq!(state.trajectory_waterfall_version, version);
        let removed = |id: &str, target: Option<&str>| TrajectoryRemoved {
            entry_id: id.into(),
            replaced_by: target.map(str::to_owned),
            ..Default::default()
        };
        state.apply(
            batch(2, vec![entry("b", 3, 3)], vec![removed("a", Some("b"))]),
            &mut tx,
        );
        assert_eq!(state.trajectory_selected.as_deref(), Some("b"));
        assert_eq!(state.trajectory_waterfall.agents.len(), 1);
        assert!(
            state
                .trajectory_waterfall_rows
                .iter()
                .any(|r| r.key() == "trajectory-wf-row-b")
        );
        state.apply(batch(3, vec![], vec![removed("b", None)]), &mut tx);
        assert!(state.trajectory_selected.is_none() && state.trajectory_detail.is_none());
        assert!(!state.trajectory_detail_busy && !state.trajectory_block_busy);
    }
}
