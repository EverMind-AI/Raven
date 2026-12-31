//! Trajectory selection, detail tabs and incremental updates for the list and waterfall.

use std::collections::{BTreeMap, BTreeSet};

use serde_json::Value;

use super::{
    Action, Connection, State, TrajectoryChangesReply, TrajectoryDetail, Tx, insert_sorted,
};
use crate::persist::Slot;

const TRAJECTORY_PIN_SLOT: Slot = Slot::new("trajectory.pin", 1, None);

mod waterfall;
pub mod words;
pub use waterfall::*;
pub use words::*;

pub const CARD_GAP: f32 = 10.0;
pub const CARD_DEFAULT_WIDTH: f32 = 480.0;
pub const CARD_MIN_WIDTH: f32 = 320.0;
pub const CARD_NARROW_BELOW: f32 = 800.0;
pub const CARD_MIN_HEIGHT: f32 = 240.0;
pub const CARD_RESIZE_STEP: f32 = 16.0;
pub const CARD_SNAP_DISTANCE: f32 = 34.0;
pub const CARD_DRAG_THRESHOLD: f32 = 4.0;
pub const WF_STATS_H: f32 = 96.0;
pub const WF_ACT_H: f32 = 92.0;
pub const WF_RULER_H: f32 = 56.0;
pub const WF_CARD_TOP: f32 = WF_STATS_H + WF_ACT_H + WF_RULER_H + CARD_GAP;

pub const TRAJECTORY_MESSAGES_PAGE: usize = 20;
pub const TRAJECTORY_PAGE_WINDOW: usize = 10;
pub const TRAJECTORY_FILES_DIRECTORY_MAX_BYTES: usize = 1024 * 1024;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum RulerDragMode {
    New { at: f64, picking: bool },
    Edge { lo_edge: bool, fixed: f64 },
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct RulerDrag {
    pub mode: RulerDragMode,
    pub width: f32,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum StripDragMode {
    New { at: f64, width: f32 },
    Pan { at: f64, from: f64, to: f64 },
    Edge { lo_edge: bool, fixed: f64 },
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct StripDrag {
    pub mode: StripDragMode,
    pub room: f64,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct OutlineItem {
    pub index: usize,
    pub role: String,
    pub bytes: Option<u64>,
    pub chars: Option<u64>,
    pub preview: String,
    pub partial: bool,
    pub missing: bool,
    pub cursor: String,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct OutlineRecord {
    pub entry_id: String,
    pub revision: u64,
    pub epoch: String,
    pub items: Vec<OutlineItem>,
    pub total: Option<u64>,
    pub next_cursor: Option<String>,
    pub loading: bool,
    pub done: bool,
    pub fault: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct MessagePage {
    pub offset: usize,
    pub items: Vec<Value>,
    pub at: u64,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct MessagesRecord {
    pub entry_id: String,
    pub revision: u64,
    pub epoch: String,
    pub pages: Vec<MessagePage>,
    pub evicted: Vec<(usize, usize)>,
    pub next_at: u64,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct FileEntry {
    pub index: usize,
    pub key: String,
    pub path: String,
    pub size: Option<u64>,
    pub cursor: String,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct FilesRecord {
    pub entry_id: String,
    pub revision: u64,
    pub epoch: String,
    pub items: Vec<FileEntry>,
    pub total: Option<u64>,
    pub next_cursor: Option<String>,
    pub loading: bool,
    pub done: bool,
    pub capped: bool,
    pub fault: Option<String>,
    pub closed: BTreeSet<usize>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TrajectoryResource {
    Outline,
    Files,
    File(usize),
    MessagePage(usize),
}

impl TrajectoryResource {
    pub fn block_id(self) -> &'static str {
        match self {
            Self::Outline => "outline",
            Self::Files => "files",
            Self::File(_) => "file",
            Self::MessagePage(_) => "messages",
        }
    }

    pub fn mark(self) -> String {
        match self {
            Self::Outline => "outline".into(),
            Self::Files => "files".into(),
            Self::File(index) => format!("file:{index}"),
            Self::MessagePage(offset) => format!("msg:{offset}"),
        }
    }
}

/// The tabs a detail offers: the overview, then every block the pane does not
/// read for itself.
pub fn trajectory_visible_tabs(detail: &TrajectoryDetail) -> Vec<String> {
    let mut tabs = vec!["overview".to_owned()];
    for block in &detail.blocks {
        if INTERNAL_BLOCKS.contains(&block.id.as_str()) {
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
        if !self.trajectory_open || self.commands.is_none() {
            return false;
        }
        let Some(session) = self.trajectory_session.clone() else {
            return false;
        };
        if self.trajectory_entries.is_none() || self.trajectory_epoch.is_empty() {
            return false;
        }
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

    /// Step a running replay by the wall-clock time since the last frame.
    pub fn poll_trajectory_replay(&mut self, seconds: f64, tx: &mut Tx) -> bool {
        if !self.trajectory_open {
            if self.trajectory_replay.is_some() {
                self.stop_trajectory_replay();
                return true;
            }
            return false;
        }
        let Some(replay) = self.trajectory_replay.clone() else {
            return false;
        };
        let elapsed = ((seconds - self.trajectory_replay_last).max(0.0)) * 1000.0;
        self.trajectory_replay_last = seconds;
        let now = crate::clock::now_ms() as i64;
        let entries = self.trajectory_entries.clone().unwrap_or_default();
        let axis = build_axis(&entries, now);
        match advance_replay(&replay, &axis, elapsed, &entries, now) {
            Some(next) => self.trajectory_replay = Some(next),
            None => self.trajectory_replay = None,
        }
        self.update_trajectory_waterfall();
        if self.trajectory_replay.is_some() {
            tx.wake_after_key(rune::WakeKey::new(3), std::time::Duration::from_millis(33));
        }
        true
    }

    pub fn stop_trajectory_replay(&mut self) {
        if self.trajectory_replay.take().is_some() {
            self.update_trajectory_waterfall();
        }
    }

    pub fn toggle_trajectory_replay(&mut self) -> bool {
        if self.trajectory_replay.take().is_some() {
            self.update_trajectory_waterfall();
            return false;
        }
        let now = crate::clock::now_ms() as i64;
        let entries = self.trajectory_entries.clone().unwrap_or_default();
        let axis = build_axis(&entries, now);
        let Some(replay) = start_replay(&axis, &entries, now, now) else {
            return false;
        };
        self.trajectory_zoom = None;
        self.trajectory_picked = None;
        self.trajectory_details_open = false;
        self.trajectory_replay_last = self.clock_s;
        self.trajectory_replay = Some(replay);
        self.update_trajectory_waterfall();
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

    fn trajectory_tab_scroll_key(&self) -> Option<(String, String)> {
        let detail = self.trajectory_detail.as_ref()?;
        Some((detail.entry_id.clone(), self.trajectory_tab().to_owned()))
    }

    fn trajectory_tab_body_ready(&self, tab: &str) -> bool {
        match tab {
            "overview" => true,
            "messages" => self
                .trajectory_outline
                .as_ref()
                .is_some_and(|outline| !outline.items.is_empty() || outline.done),
            _ => self.trajectory_blocks.contains_key(tab),
        }
    }

    fn remember_trajectory_pane_scroll(&mut self) {
        let Some(key) = self.trajectory_tab_scroll_key() else {
            return;
        };
        self.trajectory_tab_scrolls
            .insert(key, self.trajectory_pane_offset.max(0.0));
    }

    pub fn record_trajectory_pane_scroll(&mut self, pos: rune::ScrollPos) {
        let Some(key) = self.trajectory_tab_scroll_key() else {
            return;
        };
        let y = pos.offset[1].max(0.0);
        self.trajectory_pane_offset = y;
        let user = matches!(
            pos.source,
            rune::ScrollSource::Direct
                | rune::ScrollSource::Momentum
                | rune::ScrollSource::EdgeReturn
        );
        if !user {
            return;
        }
        if self
            .trajectory_scroll_pending
            .as_ref()
            .is_some_and(|(entry, tab, _)| *entry == key.0 && *tab == key.1)
        {
            self.trajectory_scroll_pending = None;
        }
        self.trajectory_tab_scrolls.insert(key, y);
    }

    fn restore_trajectory_scroll(&mut self, tx: &mut Tx) {
        let Some((entry, tab)) = self.trajectory_tab_scroll_key() else {
            return;
        };
        let y = self
            .trajectory_tab_scrolls
            .get(&(entry.clone(), tab.clone()))
            .copied()
            .unwrap_or(0.0);
        if y <= 0.0 {
            self.trajectory_scroll_pending = None;
            tx.scroll_to_instant("trajectory-blocks", 0.0, 0.0);
            return;
        }
        tx.scroll_to_instant("trajectory-blocks", 0.0, y);
        self.trajectory_scroll_pending =
            (!self.trajectory_tab_body_ready(&tab)).then_some((entry, tab, y));
    }

    pub(crate) fn restore_trajectory_scroll_on_mount(&mut self, tx: &mut Tx) {
        if self.trajectory_scroll_pending.is_some() {
            return;
        }
        let Some((entry, tab)) = self.trajectory_tab_scroll_key() else {
            return;
        };
        let Some(y) = self
            .trajectory_tab_scrolls
            .get(&(entry.clone(), tab.clone()))
            .copied()
        else {
            return;
        };
        if y <= 0.0 {
            return;
        }
        tx.scroll_to_instant("trajectory-blocks", 0.0, y);
        if !self.trajectory_tab_body_ready(&tab) {
            self.trajectory_scroll_pending = Some((entry, tab, y));
        }
    }

    pub(super) fn restore_trajectory_scroll_when_ready(&mut self, tx: &mut Tx) {
        let Some((entry, tab, y)) = self.trajectory_scroll_pending.clone() else {
            return;
        };
        if self.trajectory_tab_scroll_key() != Some((entry, tab.clone())) {
            return;
        }
        if !self.trajectory_tab_body_ready(&tab) {
            return;
        }
        tx.scroll_to_instant("trajectory-blocks", 0.0, y);
        self.trajectory_scroll_pending = None;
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
        let entry_id = detail.entry_id.clone();
        if self.trajectory_tab() == tab {
            return;
        }
        self.remember_trajectory_pane_scroll();
        self.trajectory_detail_unstable = false;
        self.trajectory_tabs.insert(entry_id, tab.to_owned());
        self.show_trajectory_tab(tx);
    }

    pub(super) fn show_trajectory_tab(&mut self, tx: &mut Tx) {
        tx.scroll_into_view_in(
            "trajectory-tabs",
            format!("trajectory-tab-{}", self.trajectory_tab()),
        );
        self.restore_trajectory_scroll(tx);
        self.read_trajectory_tab();
    }

    pub(super) fn read_trajectory_tab(&mut self) {
        let tab = self.trajectory_tab().to_owned();
        if tab == "overview" {
            return;
        }
        if tab == "messages" {
            self.start_trajectory_outline();
            return;
        }
        let has_block = self
            .trajectory_detail
            .as_ref()
            .is_some_and(|detail| detail.blocks.iter().any(|block| block.id == tab));
        if !has_block {
            return;
        }
        if tab == "raw"
            && self
                .trajectory_detail
                .as_ref()
                .is_some_and(|detail| detail.blocks.iter().any(|block| block.id == "files"))
        {
            self.start_trajectory_files();
        }
        if !self.trajectory_blocks.contains_key(&tab)
            && !self.trajectory_block_loading.contains(&tab)
        {
            let available = self.trajectory_detail.as_ref().is_some_and(|detail| {
                detail
                    .blocks
                    .iter()
                    .any(|block| block.id == tab && block.availability == "available")
            });
            if available {
                self.open_trajectory_block(&tab);
            }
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
            TRAJECTORY_PIN_SLOT.forget(&session);
        } else {
            self.trajectory_pins.insert(session.clone(), tab.clone());
            TRAJECTORY_PIN_SLOT.write(&session, &tab);
        }
    }

    pub(super) fn forget_trajectory_pin(&mut self, session: &str) {
        self.trajectory_pins.remove(session);
        TRAJECTORY_PIN_SLOT.forget(session);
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

    pub fn toggle_trajectory_fold(&mut self, side: FoldSide) {
        let key = side.key().to_owned();
        if !self.trajectory_fold_open.remove(&key) {
            self.trajectory_fold_open.insert(key);
        }
        self.refresh_trajectory_waterfall_rows();
    }

    pub fn fold_all_trajectory(&mut self) {
        self.trajectory_agent_folds = self
            .trajectory_waterfall
            .agents
            .iter()
            .map(|agent| (agent.key.clone(), false))
            .collect();
        self.trajectory_open_turns.clear();
        self.trajectory_fold_open.clear();
        self.refresh_trajectory_waterfall_rows();
    }

    fn refresh_trajectory_waterfall_rows(&mut self) {
        let now = crate::clock::now_ms() as i64;
        self.rebuild_trajectory_rows(now);
    }

    fn rebuild_trajectory_rows(&mut self, _now: i64) {
        let view = self.trajectory_viewport();
        let window_from = self.trajectory_waterfall_axis.unproject(view.from);
        let window_to = self.trajectory_waterfall_axis.unproject(view.to);
        let outside = outside_agents(&self.trajectory_waterfall, window_from, window_to);
        let rows = display_rows(
            &self.trajectory_waterfall,
            &self.trajectory_agent_folds,
            &self.trajectory_open_turns,
            &outside,
            &self.trajectory_fold_open,
        );
        let rows = match self.trajectory_picked {
            Some((a, b)) => filter_rows_by_pick(rows, &self.trajectory_waterfall, (a, b)),
            None => rows,
        };
        self.trajectory_waterfall_rows = rows;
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
        let now = crate::clock::now_ms() as i64;
        let whole = self.trajectory_waterfall_index.waterfall();
        let entries = self.trajectory_entries.clone().unwrap_or_default();
        self.trajectory_waterfall_axis = build_axis(&entries, now);
        self.trajectory_whole_waterfall = whole.clone();
        if let Some(replay) = self.trajectory_replay.clone() {
            let shown = entries_at(&entries, replay.at, now);
            let tree = build_waterfall(&shown, replay.at);
            self.trajectory_whole_figures = Some(summarize(&whole, &entries, now));
            self.trajectory_figures = summarize(&tree, &shown, replay.at);
            self.trajectory_shown_entries = shown;
            self.trajectory_waterfall = tree;
        } else {
            self.trajectory_whole_figures = None;
            self.trajectory_figures = summarize(&whole, &entries, now);
            self.trajectory_shown_entries = entries;
            self.trajectory_waterfall = whole;
        }
        if let Some(id) = self.trajectory_selected.clone() {
            let key = format!("trajectory-wf-row-{id}");
            if self
                .trajectory_waterfall_rows
                .iter()
                .any(|row| row.key() == key)
                && self.expand_trajectory_owner(&id)
            {}
        }
        self.rebuild_trajectory_rows(now);
    }

    fn reveal_trajectory_selection(&mut self, tx: &mut Tx) {
        let Some(id) = self.trajectory_selected.clone() else {
            return;
        };
        let mut changed = false;
        if let Some((a, b)) = self.trajectory_picked {
            let (start, end) = (a.min(b), a.max(b));
            if let Some((row_start, row_end)) = entry_row_interval(&self.trajectory_waterfall, &id)
                && !(row_end >= start && row_start <= end)
            {
                self.trajectory_picked = None;
                changed = true;
            }
        }
        if self.expand_trajectory_owner(&id) {
            changed = true;
        }
        if changed {
            self.refresh_trajectory_waterfall_rows();
        }
        tx.scroll_into_view_in("trajectory-waterfall", format!("trajectory-wf-row-{id}"));
    }

    fn expand_trajectory_owner(&mut self, id: &str) -> bool {
        let Some((agent_index, turn)) = locate_entry(&self.trajectory_waterfall, id) else {
            return false;
        };
        let (key, turn_key_value, scoped) = {
            let agent = &self.trajectory_waterfall.agents[agent_index];
            (
                agent.key.clone(),
                turn.map(|at| turn_key(agent, &agent.turns[at])),
                agent.scope.is_some(),
            )
        };
        let folded_by_default = self.trajectory_waterfall.agents.len() > 1;
        let open = self
            .trajectory_agent_folds
            .get(&key)
            .copied()
            .unwrap_or(!folded_by_default);
        let mut changed = false;
        if !open {
            self.trajectory_agent_folds.insert(key, true);
            changed = true;
        }
        if let Some(turn_key_value) = turn_key_value
            && self.trajectory_open_turns.insert(turn_key_value)
        {
            changed = true;
        }
        if scoped {
            let view = self.trajectory_viewport();
            let from = self.trajectory_waterfall_axis.unproject(view.from);
            let to = self.trajectory_waterfall_axis.unproject(view.to);
            let outside = outside_agents(&self.trajectory_waterfall, from, to);
            if let Some(side) = outside.get(&agent_index)
                && self.trajectory_fold_open.insert(side.key().to_owned())
            {
                changed = true;
            }
        }
        changed
    }

    pub(super) fn land_trajectory_tab(&mut self, detail: &TrajectoryDetail) {
        let visible = trajectory_visible_tabs(detail);
        let arrival = self.trajectory_tab_arrival.take().as_deref() == Some(&detail.entry_id);
        let preferred = self
            .trajectory_preferred
            .remove(&detail.entry_id)
            .unwrap_or_default();
        let tab = if arrival {
            self.trajectory_pinned_tab()
                .filter(|tab| visible.iter().any(|item| item == tab))
                .or_else(|| {
                    preferred
                        .iter()
                        .find(|tab| visible.iter().any(|item| item == *tab))
                        .map(String::as_str)
                })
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

    fn clear_trajectory_resources(&mut self) {
        self.trajectory_outline = None;
        self.trajectory_messages = None;
        self.trajectory_messages_visible = (0, 0);
        self.trajectory_files = None;
        self.trajectory_file_bodies.clear();
        self.trajectory_file_faults.clear();
        self.trajectory_file_loading.clear();
        self.trajectory_file_released.clear();
        self.trajectory_message_choices.clear();
        self.trajectory_message_all_open = false;
    }

    fn clear_trajectory_detail(&mut self) {
        self.trajectory_detail = None;
        self.trajectory_detail_busy = false;
        self.trajectory_descriptor_busy = false;
        self.trajectory_descriptor_fault = None;
        self.trajectory_block_busy = false;
        self.trajectory_block_loading.clear();
        self.trajectory_block_faults.clear();
        self.trajectory_detail_version = self.trajectory_detail_version.wrapping_add(1);
        self.trajectory_blocks.clear();
        self.trajectory_block_meta.clear();
        self.trajectory_block_cursors.clear();
        self.trajectory_block_pages.clear();
        self.trajectory_block_let_go.clear();
        self.trajectory_waiting_epoch = None;
        self.trajectory_json_folds.clear();
        self.trajectory_json_shown.clear();
        self.trajectory_copied = None;
        self.trajectory_copied_at = None;
        self.trajectory_status = None;
        self.trajectory_detail_unstable = false;
        self.clear_trajectory_resources();
    }

    fn clear_trajectory_selection(&mut self) {
        self.trajectory_selected = None;
        self.trajectory_tab_arrival = None;
        self.clear_trajectory_detail();
    }

    pub fn open_trajectory(&mut self) {
        self.nav_drawer_open = false;
        self.rail_more_open = false;
        self.trajectory_open = true;
        self.browser_open = false;
        self.settings_open = false;
        self.skills_open = false;
        self.workspace_open = false;
        self.tasks_open = false;
        self.memory_open = false;
        self.knowledge_open = false;
        self.subagents_open = false;
        self.extagents_open = false;
        let session = self.selected.as_ref().map(|session| session.id.clone());
        if let Some(id) = &session
            && !self.trajectory_pins.contains_key(id)
            && let Some(tab) = TRAJECTORY_PIN_SLOT.read::<String>(id)
        {
            self.trajectory_pins.insert(id.clone(), tab);
        }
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
            self.trajectory_zoom = None;
            self.trajectory_picked = None;
            self.trajectory_replay = None;
            self.trajectory_fold_open.clear();
            self.trajectory_details_open = false;
            self.trajectory_card_width = None;
            self.trajectory_card_height = None;
            self.trajectory_card_place = None;
            self.clear_trajectory_selection();
            self.trajectory_tabs.clear();
            self.trajectory_tab_scrolls.clear();
            self.trajectory_pane_offset = 0.0;
            self.trajectory_scroll_pending = None;
            self.trajectory_agent_folds.clear();
            self.trajectory_open_turns.clear();
            self.trajectory_preferred.clear();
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
        self.trajectory_replay = None;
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
        self.select_trajectory_internal(entry_id, revision, tx, true);
    }

    fn select_trajectory_internal(
        &mut self,
        entry_id: &str,
        revision: u64,
        tx: &mut Tx,
        open_details: bool,
    ) {
        if let Some(entries) = &self.trajectory_entries
            && !entries.iter().any(|entry| entry.entry_id == entry_id)
        {
            return;
        }
        if self.trajectory_replay.is_some() {
            self.stop_trajectory_replay();
        }
        let switching = self.trajectory_selected.as_deref() != Some(entry_id);
        if switching {
            self.remember_trajectory_pane_scroll();
            self.trajectory_tab_arrival = Some(entry_id.to_owned());
            self.trajectory_selected = Some(entry_id.to_owned());
            if self
                .trajectory_detail
                .as_ref()
                .is_some_and(|detail| detail.entry_id != entry_id)
            {
                self.clear_trajectory_detail();
            }
        }
        if open_details {
            self.trajectory_details_open = true;
        }
        self.reveal_trajectory_selection(tx);
        self.read_trajectory_detail(entry_id, revision, tx);
    }

    pub fn select_trajectory_across(&mut self, entry_id: &str, revision: u64, tx: &mut Tx) {
        if self.trajectory_replay.is_some() {
            self.stop_trajectory_replay();
        }
        let switching = self.trajectory_selected.as_deref() != Some(entry_id);
        if switching {
            self.remember_trajectory_pane_scroll();
            self.trajectory_selected = Some(entry_id.to_owned());
            if self
                .trajectory_detail
                .as_ref()
                .is_some_and(|detail| detail.entry_id != entry_id)
            {
                self.clear_trajectory_detail();
            }
            if self.trajectory_details_open {
                self.trajectory_tab_arrival = Some(entry_id.to_owned());
            }
        }
        self.reveal_trajectory_selection(tx);
        if self.trajectory_details_open {
            self.read_trajectory_detail(entry_id, revision, tx);
        }
    }

    pub fn open_trajectory_details(&mut self) {
        let Some(id) = self.trajectory_selected.clone() else {
            return;
        };
        if self.trajectory_replay.is_some() {
            self.stop_trajectory_replay();
        }
        self.trajectory_details_open = true;
        let Some(entry) = self
            .trajectory_entries
            .as_deref()
            .and_then(|entries| entries.iter().find(|entry| entry.entry_id == id))
            .cloned()
        else {
            return;
        };
        let revision = entry.revision;
        let mut tx = Tx::default();
        self.read_trajectory_detail(&id, revision, &mut tx);
    }

    pub fn close_trajectory_details(&mut self, tx: &mut Tx) {
        self.trajectory_details_open = false;
        if self.trajectory_open {
            tx.focus("trajectory-waterfall", false);
        }
    }

    pub fn pick_trajectory_entry(&mut self, entry_id: &str, revision: u64, tx: &mut Tx) {
        self.select_trajectory(entry_id, revision, tx);
        self.trajectory_tab_scroll = 0.0;
    }

    /// Go to the scope a row leads to: its external-agent entry when it has
    /// one, else the scope's first entry.
    pub fn enter_trajectory_scope(&mut self, scope: &str, tx: &mut Tx) -> bool {
        let Some(entries) = self.trajectory_entries.as_deref() else {
            return false;
        };
        let mut first: Option<(String, u64, bool)> = None;
        for entry in entries {
            if entry.subagent_scope.as_deref() != Some(scope) {
                continue;
            }
            let external = entry.span_name == "subagent.external";
            if external {
                first = Some((entry.entry_id.clone(), entry.revision, true));
                break;
            }
            if first.is_none() {
                first = Some((entry.entry_id.clone(), entry.revision, false));
            }
        }
        let Some((id, revision, external)) = first else {
            return false;
        };
        if external {
            self.trajectory_preferred.insert(
                id.clone(),
                vec!["transcript".to_owned(), "frames".to_owned()],
            );
        }
        self.select_trajectory(&id, revision, tx);
        true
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
        self.trajectory_descriptor_busy = true;
        self.trajectory_detail_busy = true;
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

    pub fn retry_trajectory_descriptor(&mut self) {
        self.trajectory_detail_unstable = false;
        self.trajectory_descriptor_fault = None;
        self.trajectory_waiting_epoch = None;
        let Some(id) = self
            .trajectory_detail
            .as_ref()
            .map(|detail| detail.entry_id.clone())
            .or_else(|| self.trajectory_selected.clone())
        else {
            return;
        };
        let Some(revision) = self
            .trajectory_entries
            .as_deref()
            .and_then(|entries| entries.iter().find(|entry| entry.entry_id == id))
            .map(|entry| entry.revision)
        else {
            return;
        };
        if let Some(detail) = self.trajectory_detail.as_mut()
            && detail.entry_id == id
        {
            detail.revision_changed = true;
        }
        self.clear_trajectory_detail_for_retry();
        self.read_trajectory_detail(&id, revision, &mut Tx::default());
    }

    fn clear_trajectory_detail_for_retry(&mut self) {
        self.trajectory_detail = None;
        self.trajectory_blocks.clear();
        self.trajectory_block_meta.clear();
        self.trajectory_block_cursors.clear();
        self.trajectory_block_pages.clear();
        self.trajectory_block_let_go.clear();
        self.trajectory_waiting_epoch = None;
        self.trajectory_json_folds.clear();
        self.trajectory_json_shown.clear();
        self.trajectory_detail_version = self.trajectory_detail_version.wrapping_add(1);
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
            .find(|entry| entry.entry_id == id)
            .cloned();
        if let Some(entry) = entry {
            let revision = entry.revision;
            if self.trajectory_detail.is_none() && !self.trajectory_detail_busy {
                self.reveal_trajectory_selection(tx);
            }
            if self.trajectory_details_open
                && (self.trajectory_detail.is_none()
                    || self
                        .trajectory_detail
                        .as_ref()
                        .is_some_and(|detail| detail.entry_revision != revision))
            {
                self.read_trajectory_detail(&id, revision, tx);
            }
        } else if self.trajectory_next_cursor.is_none() {
            self.clear_trajectory_selection();
            self.trajectory_details_open = false;
        } else {
            self.clear_trajectory_detail();
        }
    }

    /// Read one block of the trajectory entry in full. The descriptor holds
    /// a preview of it; the body is read on a press.
    pub fn open_trajectory_block(&mut self, block_id: &str) {
        if self.trajectory_block_loading.contains(block_id) {
            return;
        }
        let Some(detail) = self.trajectory_detail.as_ref() else {
            return;
        };
        let Some(session) = self.trajectory_session.clone() else {
            return;
        };
        if self.connection == Connection::Demo {
            return;
        }
        if detail.epoch.trim().is_empty() {
            self.trajectory_status =
                Some("This gateway does not say which version of the entry this is.".into());
            return;
        }
        self.trajectory_block_loading.insert(block_id.to_owned());
        self.trajectory_block_busy = true;
        self.trajectory_block_faults.remove(block_id);
        let request = self.trajectory_detail_version;
        self.dispatch(Action::LoadTrajectoryBlock {
            request,
            session_key: session,
            entry_id: detail.entry_id.clone(),
            entry_revision: detail.entry_revision,
            epoch: detail.epoch.clone(),
            block_id: block_id.to_owned(),
            cursor: None,
        });
    }

    /// Read the next page of a block whose list outgrew one answer: the
    /// items are joined onto the pages already on screen.
    pub fn load_more_trajectory_block(&mut self, block_id: &str) {
        let mark = format!("more:{block_id}");
        if self.trajectory_block_loading.contains(&mark) || self.commands.is_none() {
            return;
        }
        if self.connection == Connection::Demo {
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
        self.trajectory_block_loading.insert(mark.clone());
        self.trajectory_block_busy = true;
        self.trajectory_block_faults.remove(&mark);
        let request = self.trajectory_detail_version;
        self.dispatch(Action::LoadTrajectoryBlock {
            request,
            session_key: session,
            entry_id: detail.entry_id.clone(),
            entry_revision: detail.entry_revision,
            epoch: detail.epoch.clone(),
            block_id: block_id.to_owned(),
            cursor: Some(cursor),
        });
    }

    pub fn reload_trajectory_block(&mut self, block_id: &str) {
        self.trajectory_blocks.remove(block_id);
        self.trajectory_block_meta.remove(block_id);
        self.trajectory_block_cursors.remove(block_id);
        self.trajectory_block_faults.remove(block_id);
        self.trajectory_block_faults
            .remove(&format!("more:{block_id}"));
        self.trajectory_block_loading.remove(block_id);
        self.trajectory_block_loading
            .remove(&format!("more:{block_id}"));
        self.open_trajectory_block(block_id);
    }

    // -- tracks, windows, picks and the activity strip --

    pub fn trajectory_viewport(&self) -> Viewport {
        let length = self.trajectory_waterfall_axis.length;
        let whole = Viewport {
            from: 0.0,
            to: length,
        };
        let Some((start, end)) = self.trajectory_zoom else {
            return whole;
        };
        let from = self.trajectory_waterfall_axis.project(start);
        let to = self.trajectory_waterfall_axis.project(end);
        if to > from {
            clamp_viewport(Viewport { from, to }, length)
        } else {
            whole
        }
    }

    pub fn trajectory_window(&self) -> (i64, i64) {
        let view = self.trajectory_viewport();
        (
            self.trajectory_waterfall_axis.unproject(view.from),
            self.trajectory_waterfall_axis.unproject(view.to),
        )
    }

    pub fn trajectory_zoomed(&self) -> bool {
        if self.trajectory_zoom.is_none() {
            return false;
        }
        let view = self.trajectory_viewport();
        view.from > 0.0 || view.to < self.trajectory_waterfall_axis.length
    }

    pub fn set_trajectory_window(&mut self, start: i64, end: i64) {
        let whole_start = self.trajectory_waterfall_axis.start;
        let whole_end = self
            .trajectory_waterfall_axis
            .unproject(self.trajectory_waterfall_axis.length);
        if !(end > start) || (start <= whole_start && end >= whole_end) {
            self.trajectory_zoom = None;
        } else {
            self.trajectory_zoom = Some((start, end));
        }
        self.trajectory_picked = None;
        self.rebuild_trajectory_rows(crate::clock::now_ms() as i64);
    }

    pub fn choose_trajectory_preset(&mut self, length: Option<i64>) {
        match length {
            None => self.trajectory_zoom = None,
            Some(length) => {
                let view = self.trajectory_viewport();
                self.trajectory_zoom = preset_window(&self.trajectory_waterfall_axis, view, length);
            }
        }
        self.trajectory_picked = None;
        self.rebuild_trajectory_rows(crate::clock::now_ms() as i64);
    }

    pub fn trajectory_active_preset(&self) -> Option<&'static str> {
        if !self.trajectory_zoomed() {
            return Some("fit");
        }
        let (from, to) = self.trajectory_window();
        let length = to - from;
        [
            ("3h", 3 * 3_600_000i64),
            ("1h", 3_600_000),
            ("15m", 15 * 60_000),
        ]
        .into_iter()
        .find(|(_, preset)| (length - preset).abs() <= (*preset as f64 * 0.01) as i64)
        .map(|(name, _)| name)
    }

    pub fn zoom_trajectory_wheel(&mut self, factor: f64, anchor: f64) {
        let view = self.trajectory_viewport();
        let next = zoom_viewport(view, factor, anchor, self.trajectory_waterfall_axis.length);
        let start = self.trajectory_waterfall_axis.unproject(next.from);
        let end = self.trajectory_waterfall_axis.unproject(next.to);
        self.set_trajectory_window(start, end);
    }

    pub fn pan_trajectory_wheel(&mut self, shift: f64) {
        let view = self.trajectory_viewport();
        let next = clamp_viewport(
            Viewport {
                from: view.from + shift,
                to: view.to + shift,
            },
            self.trajectory_waterfall_axis.length,
        );
        let start = self.trajectory_waterfall_axis.unproject(next.from);
        let end = self.trajectory_waterfall_axis.unproject(next.to);
        self.set_trajectory_window(start, end);
    }

    pub fn reset_trajectory_zoom(&mut self) {
        if self.trajectory_zoom.is_none() && self.trajectory_picked.is_none() {
            return;
        }
        self.trajectory_zoom = None;
        self.trajectory_picked = None;
        self.rebuild_trajectory_rows(crate::clock::now_ms() as i64);
    }

    fn pick_fractions(&self) -> Option<(f64, f64)> {
        let (a, b) = self.trajectory_picked?;
        let view = self.trajectory_viewport();
        let span = view.to - view.from;
        if !(span > 0.0) {
            return None;
        }
        let forward = |time: i64| (self.trajectory_waterfall_axis.project(time) - view.from) / span;
        Some((forward(a), forward(b)))
    }

    fn pick_from_fractions(&self, from: f64, to: f64) -> Option<(i64, i64)> {
        let view = self.trajectory_viewport();
        let span = view.to - view.from;
        if !(span > 0.0) {
            return None;
        }
        let unproject = |fraction: f64| {
            self.trajectory_waterfall_axis
                .unproject(view.from + span * fraction)
        };
        Some((unproject(from), unproject(to)))
    }

    pub fn set_trajectory_pick(&mut self, pick: Option<(i64, i64)>) {
        if let Some((a, b)) = pick {
            let range = (a.min(b), a.max(b));
            self.trajectory_picked = Some(range);
        } else {
            self.trajectory_picked = None;
        }
        self.rebuild_trajectory_rows(crate::clock::now_ms() as i64);
    }

    pub fn ruler_drag_down(&mut self, fraction: f64, width: f32) {
        let mode = if let Some((from, to)) = self.pick_fractions() {
            let lo = from.min(to);
            let hi = from.max(to);
            let px = |edge: f64| ((fraction - edge).abs() * width as f64) <= 7.0;
            if px(lo) {
                RulerDragMode::Edge {
                    lo_edge: true,
                    fixed: hi,
                }
            } else if px(hi) {
                RulerDragMode::Edge {
                    lo_edge: false,
                    fixed: lo,
                }
            } else {
                RulerDragMode::New {
                    at: fraction,
                    picking: false,
                }
            }
        } else {
            RulerDragMode::New {
                at: fraction,
                picking: false,
            }
        };
        self.trajectory_ruler_drag = Some(RulerDrag { mode, width });
    }

    pub fn ruler_drag_move(&mut self, fraction: f64) {
        let Some(mut drag) = self.trajectory_ruler_drag else {
            return;
        };
        match &mut drag.mode {
            RulerDragMode::Edge { lo_edge, fixed } => {
                let fixed = *fixed;
                let pick = if *lo_edge {
                    self.pick_from_fractions(fraction, fixed)
                } else {
                    self.pick_from_fractions(fixed, fraction)
                };
                if let Some(pick) = pick {
                    self.set_trajectory_pick(Some(pick));
                }
            }
            RulerDragMode::New { at, picking } => {
                let at = *at;
                if !*picking && ((fraction - at).abs() * drag.width as f64) < 4.0 {
                    return;
                }
                *picking = true;
                if let Some(pick) = self.pick_from_fractions(at, fraction) {
                    self.set_trajectory_pick(Some(pick));
                }
            }
        }
        self.trajectory_ruler_drag = Some(drag);
    }

    pub fn ruler_drag_up(&mut self, fraction: f64) {
        let Some(drag) = self.trajectory_ruler_drag.take() else {
            return;
        };
        match drag.mode {
            RulerDragMode::Edge { lo_edge, fixed } => {
                let pick = if lo_edge {
                    self.pick_from_fractions(fraction, fixed)
                } else {
                    self.pick_from_fractions(fixed, fraction)
                };
                if let Some(pick) = pick {
                    self.set_trajectory_pick(Some(pick));
                }
            }
            RulerDragMode::New { at, picking } => {
                let moved = (fraction - at).abs() * drag.width as f64 >= 4.0;
                if moved {
                    if let Some(pick) = self.pick_from_fractions(at, fraction) {
                        self.set_trajectory_pick(Some(pick));
                    }
                } else if !picking || self.trajectory_picked.is_some() {
                    self.set_trajectory_pick(None);
                }
            }
        }
    }

    pub fn ruler_drag_cancel(&mut self) {
        self.trajectory_ruler_drag = None;
        self.set_trajectory_pick(None);
    }

    fn strip_axis_for(&self, room: f64) -> TimeAxis {
        strip_axis(&self.trajectory_waterfall_axis, room)
    }

    fn strip_window_fractions(&self, room: f64) -> (f64, f64) {
        let axis = self.strip_axis_for(room);
        if axis.length <= 0.0 {
            return (0.0, 1.0);
        }
        let (start, end) = self.trajectory_window();
        let lo = (axis.project(start) / axis.length).clamp(0.0, 1.0);
        let hi = (axis.project(end) / axis.length).clamp(0.0, 1.0);
        (lo.min(hi), lo.max(hi))
    }

    fn strip_take(&mut self, room: f64, from: f64, to: f64) {
        let axis = self.strip_axis_for(room);
        let full = axis.length;
        let start = axis.unproject(from.max(0.0) * full);
        let end = axis.unproject(to.min(1.0) * full);
        self.set_trajectory_window(start, end);
    }

    pub fn strip_drag_down(&mut self, fraction: f64, room: f64) {
        let fraction = fraction.clamp(0.0, 1.0);
        let zoomed = self.trajectory_zoomed();
        let (lo, hi) = self.strip_window_fractions(room);
        let mode = if zoomed {
            let px = |edge: f64| ((fraction - edge).abs() * room) <= 7.0;
            if px(lo) {
                StripDragMode::Edge {
                    lo_edge: true,
                    fixed: hi,
                }
            } else if px(hi) {
                StripDragMode::Edge {
                    lo_edge: false,
                    fixed: lo,
                }
            } else if fraction >= lo && fraction <= hi {
                StripDragMode::Pan {
                    at: fraction,
                    from: lo,
                    to: hi,
                }
            } else {
                StripDragMode::New {
                    at: fraction,
                    width: room as f32,
                }
            }
        } else {
            StripDragMode::New {
                at: fraction,
                width: room as f32,
            }
        };
        self.trajectory_strip_drag = Some(StripDrag { mode, room });
    }

    pub fn strip_drag_move(&mut self, fraction: f64, room: f64) {
        let fraction = fraction.clamp(0.0, 1.0);
        let Some(drag) = self.trajectory_strip_drag else {
            return;
        };
        match drag.mode {
            StripDragMode::Pan { at, from, to } => {
                let shift = (fraction - at).clamp(-from, 1.0 - to);
                self.strip_take(room, from + shift, to + shift);
            }
            StripDragMode::Edge { lo_edge, fixed } => {
                if lo_edge {
                    self.strip_take(room, fraction.min(fixed), fraction.max(fixed));
                } else {
                    self.strip_take(room, fraction.min(fixed), fraction.max(fixed));
                }
            }
            StripDragMode::New { at, width } => {
                if (fraction - at).abs() * width as f64 >= 3.0 {
                    self.strip_take(room, fraction.min(at), fraction.max(at));
                }
            }
        }
    }

    pub fn strip_drag_up(&mut self, fraction: f64, room: f64) {
        let fraction = fraction.clamp(0.0, 1.0);
        let Some(drag) = self.trajectory_strip_drag.take() else {
            return;
        };
        match drag.mode {
            StripDragMode::Pan { at, from, to } => {
                let shift = (fraction - at).clamp(-from, 1.0 - to);
                self.strip_take(room, from + shift, to + shift);
            }
            StripDragMode::Edge { fixed, .. } => {
                self.strip_take(room, fraction.min(fixed), fraction.max(fixed));
            }
            StripDragMode::New { at, width } => {
                if (fraction - at).abs() * width as f64 >= 3.0 {
                    self.strip_take(room, fraction.min(at), fraction.max(at));
                } else if self.trajectory_zoomed() {
                    let (lo, hi) = self.strip_window_fractions(room);
                    let half = (hi - lo) / 2.0;
                    let middle = fraction.clamp(half, (1.0 - half).max(half));
                    self.strip_take(room, middle - half, middle + half);
                }
            }
        }
    }

    pub fn strip_drag_cancel(&mut self) {
        self.trajectory_strip_drag = None;
    }

    // -- details card --

    pub fn trajectory_card_width(&self, area_width: f32) -> f32 {
        let ceiling = if area_width > 0.0 {
            (area_width / 2.0).floor()
        } else {
            f32::INFINITY
        };
        (self.trajectory_card_width.unwrap_or(CARD_DEFAULT_WIDTH))
            .clamp(CARD_MIN_WIDTH, ceiling.max(CARD_MIN_WIDTH))
    }

    pub fn trajectory_card_narrow(area_width: f32) -> bool {
        area_width > 0.0 && area_width < CARD_NARROW_BELOW
    }

    pub fn trajectory_card_height(&self, area_height: f32) -> Option<f32> {
        let height = self.trajectory_card_height?;
        let ceiling = if area_height > 0.0 {
            (area_height - 2.0 * CARD_GAP).max(CARD_MIN_HEIGHT)
        } else {
            f32::INFINITY
        };
        Some(height.clamp(CARD_MIN_HEIGHT, ceiling))
    }

    pub fn trajectory_card_place(
        &self,
        area_width: f32,
        area_height: f32,
        width: f32,
        height: f32,
    ) -> Option<(f32, f32)> {
        let place = self.trajectory_card_place?;
        Some(hold_card_place(
            place,
            width,
            height,
            area_width,
            area_height,
        ))
    }

    pub fn set_trajectory_card_place(&mut self, place: Option<(f32, f32)>) {
        self.trajectory_card_place = place;
    }

    pub fn set_trajectory_card_size(&mut self, width: f32, height: Option<f32>) {
        self.trajectory_card_width = Some(width.round());
        self.trajectory_card_height = height.map(|height| height.round());
        self.trajectory_card_place = self
            .trajectory_card_place
            .map(|(x, y)| (x.round(), y.round()));
    }

    pub fn drop_trajectory_card(
        &mut self,
        at: (f32, f32),
        height: f32,
        home_top: f32,
        area_width: f32,
        area_height: f32,
    ) {
        let kept = self.trajectory_card_height.unwrap_or(height.round());
        let width = self.trajectory_card_width(area_width);
        let held = hold_card_place(
            at,
            width,
            self.trajectory_card_height
                .map(|h| {
                    h.clamp(
                        CARD_MIN_HEIGHT,
                        (area_height - 2.0 * CARD_GAP).max(CARD_MIN_HEIGHT),
                    )
                })
                .unwrap_or(kept),
            area_width,
            area_height,
        );
        let home_x = area_width - CARD_GAP - width;
        if area_width > 0.0
            && (held.0 - home_x).abs() <= CARD_SNAP_DISTANCE
            && (held.1 - home_top).abs() <= CARD_SNAP_DISTANCE
        {
            let room = area_height - home_top - CARD_GAP;
            self.trajectory_card_place = None;
            self.trajectory_card_height = if kept < room - 1.0 { Some(kept) } else { None };
            return;
        }
        self.trajectory_card_place = Some(held);
        self.trajectory_card_height = Some(kept);
    }

    pub fn resize_trajectory_card_to(&mut self, width: f32, height: Option<f32>) {
        self.trajectory_card_width = Some(width.round());
        self.trajectory_card_height = height.map(|height| height.round());
    }

    // -- detail resources: outline, message pages, files --

    fn current_identity(&self) -> Option<(String, u64, String)> {
        let detail = self.trajectory_detail.as_ref()?;
        if detail.epoch.trim().is_empty() {
            return None;
        }
        Some((
            detail.entry_id.clone(),
            detail.entry_revision,
            detail.epoch.clone(),
        ))
    }

    fn dispatch_resource(&mut self, resource: TrajectoryResource, cursor: Option<String>) -> bool {
        let Some(detail) = self.trajectory_detail.as_ref() else {
            return false;
        };
        let Some(session) = self.trajectory_session.clone() else {
            return false;
        };
        if self.connection == Connection::Demo {
            return false;
        }
        if detail.epoch.trim().is_empty() {
            return false;
        }
        let request = self.trajectory_detail_version;
        self.dispatch(Action::LoadTrajectoryResource {
            request,
            session_key: session,
            entry_id: detail.entry_id.clone(),
            entry_revision: detail.entry_revision,
            epoch: detail.epoch.clone(),
            resource,
            cursor,
        })
    }

    pub fn start_trajectory_outline(&mut self) {
        let Some((entry_id, revision, epoch)) = self.current_identity() else {
            return;
        };
        if let Some(record) = &self.trajectory_outline {
            let same =
                record.entry_id == entry_id && record.revision == revision && record.epoch == epoch;
            if same && (record.done || record.loading || record.fault.is_some()) {
                return;
            }
        }
        if self.connection == Connection::Demo {
            return;
        }
        let cursor = self.trajectory_outline.as_ref().and_then(|record| {
            (record.entry_id == entry_id && record.revision == revision && record.epoch == epoch)
                .then(|| record.next_cursor.clone())
                .flatten()
        });
        let record = self
            .trajectory_outline
            .get_or_insert_with(|| OutlineRecord {
                entry_id: entry_id.clone(),
                revision,
                epoch: epoch.clone(),
                ..Default::default()
            });
        if record.entry_id != entry_id || record.revision != revision || record.epoch != epoch {
            *record = OutlineRecord {
                entry_id: entry_id.clone(),
                revision,
                epoch: epoch.clone(),
                ..Default::default()
            };
        }
        record.loading = true;
        record.fault = None;
        self.dispatch_resource(TrajectoryResource::Outline, cursor);
    }

    pub fn retry_trajectory_outline(&mut self) {
        if let Some(record) = self.trajectory_outline.as_mut() {
            record.fault = None;
            record.loading = false;
        }
        self.start_trajectory_outline();
    }

    pub fn start_trajectory_files(&mut self) {
        let Some((entry_id, revision, epoch)) = self.current_identity() else {
            return;
        };
        if let Some(record) = &self.trajectory_files {
            let same =
                record.entry_id == entry_id && record.revision == revision && record.epoch == epoch;
            if same && (record.done || record.loading || record.capped || record.fault.is_some()) {
                return;
            }
        }
        if self.connection == Connection::Demo {
            return;
        }
        let cursor = self.trajectory_files.as_ref().and_then(|record| {
            (record.entry_id == entry_id && record.revision == revision && record.epoch == epoch)
                .then(|| record.next_cursor.clone())
                .flatten()
        });
        let record = self.trajectory_files.get_or_insert_with(|| FilesRecord {
            entry_id: entry_id.clone(),
            revision,
            epoch: epoch.clone(),
            ..Default::default()
        });
        if record.entry_id != entry_id || record.revision != revision || record.epoch != epoch {
            *record = FilesRecord {
                entry_id: entry_id.clone(),
                revision,
                epoch: epoch.clone(),
                ..Default::default()
            };
        }
        record.loading = true;
        record.fault = None;
        self.dispatch_resource(TrajectoryResource::Files, cursor);
    }

    pub fn retry_trajectory_files(&mut self) {
        if let Some(record) = self.trajectory_files.as_mut() {
            record.fault = None;
            record.loading = false;
        }
        self.start_trajectory_files();
    }

    pub fn trajectory_file_open(&self, index: usize) -> bool {
        self.trajectory_files
            .as_ref()
            .map(|record| !record.closed.contains(&index))
            .unwrap_or(true)
    }

    pub fn toggle_trajectory_file(&mut self, index: usize) {
        let Some(record) = self.trajectory_files.as_mut() else {
            return;
        };
        let opening = if !record.closed.remove(&index) {
            record.closed.insert(index);
            false
        } else {
            true
        };
        if !opening {
            return;
        }
        if self.trajectory_file_bodies.contains_key(&index)
            || self.trajectory_file_loading.contains(&index)
            || self.trajectory_file_faults.contains_key(&index)
            || self.trajectory_file_released.contains(&index)
        {
            return;
        }
        let Some(cursor) = self
            .trajectory_files
            .as_ref()
            .and_then(|record| record.items.iter().find(|file| file.index == index))
            .map(|file| file.cursor.clone())
        else {
            return;
        };
        if self.connection == Connection::Demo {
            return;
        }
        self.trajectory_file_loading.insert(index);
        self.dispatch_resource(TrajectoryResource::File(index), Some(cursor));
    }

    pub fn reload_trajectory_file(&mut self, index: usize) {
        self.trajectory_file_faults.remove(&index);
        self.trajectory_file_released.remove(&index);
        let Some(cursor) = self
            .trajectory_files
            .as_ref()
            .and_then(|record| record.items.iter().find(|file| file.index == index))
            .map(|file| file.cursor.clone())
        else {
            return;
        };
        if self.connection == Connection::Demo {
            return;
        }
        self.trajectory_file_loading.insert(index);
        self.dispatch_resource(TrajectoryResource::File(index), Some(cursor));
    }

    pub fn trajectory_message_delta(&self) -> (Option<&str>, Option<usize>) {
        let meta = self
            .trajectory_selected
            .as_deref()
            .and_then(|id| {
                self.trajectory_entries
                    .as_deref()?
                    .iter()
                    .find(|entry| entry.entry_id == id)
            })
            .map(|entry| &entry.meta);
        let Some(meta) = meta else {
            return (None, None);
        };
        let state = meta
            .get("delta")
            .and_then(Value::as_str)
            .filter(|state| matches!(*state, "first" | "continued" | "independent" | "unknown"));
        let new_from = meta
            .get("new_from")
            .and_then(Value::as_u64)
            .map(|value| value as usize);
        (state, new_from)
    }

    pub fn trajectory_message_open_by_default(&self, index: usize) -> bool {
        let (state, new_from) = self.trajectory_message_delta();
        match state {
            Some("continued") => new_from.is_some_and(|from| index >= from),
            Some("first" | "independent" | "unknown") => true,
            _ => false,
        }
    }

    pub fn trajectory_message_open(&self, index: usize) -> bool {
        if let Some(chosen) = self.trajectory_message_choices.get(&index) {
            return *chosen;
        }
        self.trajectory_message_all_open || self.trajectory_message_open_by_default(index)
    }

    fn page_holding(&self, index: usize) -> bool {
        self.trajectory_messages.as_ref().is_some_and(|record| {
            record
                .pages
                .iter()
                .any(|page| index >= page.offset && index < page.offset + page.items.len())
        })
    }

    pub fn trajectory_message(&self, index: usize) -> Option<&Value> {
        let record = self.trajectory_messages.as_ref()?;
        let page = record
            .pages
            .iter()
            .find(|page| index >= page.offset && index < page.offset + page.items.len())?;
        page.items.get(index - page.offset)
    }

    pub fn trajectory_message_evicted(&self, index: usize) -> bool {
        self.trajectory_messages.as_ref().is_some_and(|record| {
            record
                .evicted
                .iter()
                .any(|(from, to)| index >= *from && index < *to)
        }) && !self.page_holding(index)
    }

    pub fn trajectory_message_drawn_open(&self, index: usize) -> bool {
        self.trajectory_message_open(index) && !self.trajectory_message_evicted(index)
    }

    fn ensure_trajectory_message_page(&mut self, index: usize) {
        if self.page_holding(index) {
            return;
        }
        let Some(outline) = self.trajectory_outline.as_ref() else {
            return;
        };
        let Some(item) = outline
            .items
            .iter()
            .find(|item| item.index == index)
            .cloned()
        else {
            return;
        };
        let start = index - (index % TRAJECTORY_MESSAGES_PAGE);
        let head = outline
            .items
            .iter()
            .find(|item| item.index == start)
            .cloned();
        let (cursor, offset) = match head {
            Some(head) if !self.page_holding(head.index) => (head.cursor, head.index),
            _ => (item.cursor, item.index),
        };
        let mark = TrajectoryResource::MessagePage(offset).mark();
        if self.trajectory_block_loading.contains(&mark)
            || self.trajectory_block_faults.contains_key(&mark)
        {
            return;
        }
        if self.trajectory_messages.as_ref().is_some_and(|record| {
            record
                .pages
                .iter()
                .any(|page| page.offset == offset && page.items.is_empty())
        }) {
            return;
        }
        if self.connection == Connection::Demo {
            return;
        }
        self.trajectory_block_loading.insert(mark);
        self.dispatch_resource(TrajectoryResource::MessagePage(offset), Some(cursor));
    }

    pub fn toggle_trajectory_message(&mut self, index: usize) {
        let open = self.trajectory_message_open(index);
        self.trajectory_message_choices.insert(index, !open);
        if !open {
            self.ensure_trajectory_message_page(index);
        }
    }

    pub fn close_trajectory_message(&mut self, index: usize) {
        self.trajectory_message_choices.insert(index, false);
    }

    pub fn expand_all_trajectory_messages(&mut self) {
        self.trajectory_message_all_open = true;
        self.trajectory_message_choices.clear();
        let (from, to) = self.trajectory_messages_visible;
        for index in from..to {
            self.ensure_trajectory_message_page(index);
        }
    }

    pub fn collapse_old_trajectory_messages(&mut self) {
        self.trajectory_message_all_open = false;
        self.trajectory_message_choices.clear();
    }

    pub fn visible_trajectory_messages(&mut self, range: std::ops::Range<usize>) -> bool {
        self.trajectory_messages_visible = (range.start, range.end);
        let mut wanted = Vec::new();
        for index in range {
            if self.trajectory_message_drawn_open(index) && !self.page_holding(index) {
                wanted.push(index);
            }
        }
        let before = self.trajectory_block_loading.len();
        for index in wanted {
            self.ensure_trajectory_message_page(index);
        }
        self.trajectory_block_loading.len() != before
    }

    pub fn retry_trajectory_messages(&mut self) {
        self.trajectory_block_faults
            .retain(|key, _| !key.starts_with("msg:"));
        let (from, to) = self.trajectory_messages_visible;
        let mut wanted = Vec::new();
        for index in from..to {
            if self.trajectory_message_drawn_open(index) && !self.page_holding(index) {
                wanted.push(index);
            }
        }
        for index in wanted {
            self.ensure_trajectory_message_page(index);
        }
    }

    // -- resource updates from the worker --

    pub(super) fn apply_trajectory_resource(
        &mut self,
        request: u64,
        resource: TrajectoryResource,
        entry_id: String,
        entry_revision: u64,
        epoch: String,
        renderer: String,
        availability: String,
        reason: Option<String>,
        data: Option<Value>,
        next_cursor: Option<String>,
        total_items: Option<u64>,
        integrity: Vec<String>,
        truncated: bool,
    ) {
        if request != self.trajectory_detail_version {
            return;
        }
        let Some((current_entry, current_revision, current_epoch)) = self.current_identity() else {
            return;
        };
        if entry_id != current_entry || entry_revision != current_revision || epoch != current_epoch
        {
            return;
        }
        match resource {
            TrajectoryResource::Outline => {
                let next = {
                    let Some(record) = self.trajectory_outline.as_mut() else {
                        return;
                    };
                    let fresh = data
                        .as_ref()
                        .and_then(|value| value.get("items"))
                        .and_then(Value::as_array)
                        .map(|items| {
                            items
                                .iter()
                                .filter_map(|item| {
                                    let map = item.as_object()?;
                                    let index = map.get("index").and_then(Value::as_u64)? as usize;
                                    Some(OutlineItem {
                                        index,
                                        role: map
                                            .get("role")
                                            .and_then(Value::as_str)
                                            .unwrap_or_default()
                                            .to_owned(),
                                        bytes: map.get("bytes").and_then(Value::as_u64),
                                        chars: map.get("chars").and_then(Value::as_u64),
                                        preview: map
                                            .get("preview")
                                            .and_then(Value::as_str)
                                            .unwrap_or_default()
                                            .to_owned(),
                                        partial: map
                                            .get("partial")
                                            .and_then(Value::as_bool)
                                            .unwrap_or(false),
                                        missing: map
                                            .get("missing")
                                            .and_then(Value::as_bool)
                                            .unwrap_or(false),
                                        cursor: map
                                            .get("cursor")
                                            .and_then(Value::as_str)
                                            .unwrap_or_default()
                                            .to_owned(),
                                    })
                                })
                                .collect::<Vec<_>>()
                        })
                        .unwrap_or_default();
                    let mut by_index: BTreeMap<usize, OutlineItem> = record
                        .items
                        .drain(..)
                        .map(|item| (item.index, item))
                        .collect();
                    for item in fresh {
                        by_index.insert(item.index, item);
                    }
                    record.items = by_index.into_values().collect();
                    if total_items.is_some() {
                        record.total = total_items;
                    }
                    record.next_cursor = next_cursor.clone();
                    record.done = next_cursor.is_none();
                    record.loading = false;
                    record.fault = None;
                    next_cursor
                };
                self.trajectory_detail_version_note();
                if let Some(cursor) = next
                    && self.trajectory_tab() == "messages"
                {
                    if let Some(record) = self.trajectory_outline.as_mut() {
                        record.next_cursor = Some(cursor.clone());
                        record.loading = true;
                    }
                    self.dispatch_resource(TrajectoryResource::Outline, Some(cursor));
                }
                let _ = (renderer, availability, reason, integrity, truncated);
            }
            TrajectoryResource::Files => {
                let (next, capped) = {
                    let Some(record) = self.trajectory_files.as_mut() else {
                        return;
                    };
                    let fresh: Vec<FileEntry> = data
                        .as_ref()
                        .and_then(|value| value.get("items"))
                        .and_then(Value::as_array)
                        .map(|items| {
                            items
                                .iter()
                                .filter_map(|item| {
                                    let map = item.as_object()?;
                                    let index = map.get("index").and_then(Value::as_u64)? as usize;
                                    let cursor =
                                        map.get("cursor").and_then(Value::as_str)?.to_owned();
                                    Some(FileEntry {
                                        index,
                                        key: map
                                            .get("key")
                                            .and_then(Value::as_str)
                                            .unwrap_or_default()
                                            .to_owned(),
                                        path: map
                                            .get("path")
                                            .and_then(Value::as_str)
                                            .unwrap_or_default()
                                            .to_owned(),
                                        size: map.get("size").and_then(Value::as_u64),
                                        cursor,
                                    })
                                })
                                .collect()
                        })
                        .unwrap_or_default();
                    let mut by_index: BTreeMap<usize, FileEntry> = record
                        .items
                        .drain(..)
                        .map(|item| (item.index, item))
                        .collect();
                    for item in fresh {
                        by_index.insert(item.index, item);
                    }
                    record.items = by_index.into_values().collect();
                    if total_items.is_some() {
                        record.total = total_items;
                    }
                    record.next_cursor = next_cursor.clone();
                    record.done = next_cursor.is_none();
                    let bytes: usize = record
                        .items
                        .iter()
                        .map(|item| item.key.len() + item.path.len() + item.cursor.len() + 32)
                        .sum();
                    record.capped =
                        next_cursor.is_some() && bytes >= TRAJECTORY_FILES_DIRECTORY_MAX_BYTES;
                    record.loading = false;
                    record.fault = None;
                    (record.next_cursor.clone(), record.capped)
                };
                self.trajectory_detail_version_note();
                if let Some(cursor) = next
                    && !capped
                    && self.trajectory_tab() == "raw"
                {
                    if let Some(record) = self.trajectory_files.as_mut() {
                        record.loading = true;
                    }
                    self.dispatch_resource(TrajectoryResource::Files, Some(cursor));
                }
                let _ = (renderer, availability, reason, integrity, truncated);
            }
            TrajectoryResource::File(index) => {
                self.trajectory_file_loading.remove(&index);
                let mark = resource.mark();
                self.trajectory_block_loading.remove(&mark);
                let item = data
                    .as_ref()
                    .and_then(|value| value.get("items"))
                    .and_then(Value::as_array)
                    .and_then(|items| items.first())
                    .cloned();
                if let Some(item) = item {
                    self.trajectory_file_bodies.insert(index, item);
                    self.trajectory_file_released.remove(&index);
                    self.trajectory_file_faults.remove(&index);
                }
                self.trajectory_detail_version_note();
                let _ = (renderer, integrity, truncated);
            }
            TrajectoryResource::MessagePage(offset) => {
                let mark = resource.mark();
                self.trajectory_block_loading.remove(&mark);
                self.trajectory_block_faults.remove(&mark);
                let items = data
                    .as_ref()
                    .and_then(|value| value.get("items"))
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default();
                let page_offset = data
                    .as_ref()
                    .and_then(|value| value.get("offset"))
                    .and_then(Value::as_u64)
                    .map(|n| n as usize)
                    .unwrap_or(offset);
                if self.trajectory_messages.is_none() {
                    self.trajectory_messages = Some(MessagesRecord {
                        entry_id: current_entry.clone(),
                        revision: current_revision,
                        epoch: current_epoch.clone(),
                        ..Default::default()
                    });
                }
                if let Some(record) = self.trajectory_messages.as_mut() {
                    if record.entry_id != current_entry
                        || record.revision != current_revision
                        || record.epoch != current_epoch
                    {
                        *record = MessagesRecord {
                            entry_id: current_entry,
                            revision: current_revision,
                            epoch: current_epoch,
                            ..Default::default()
                        };
                    }
                    record.next_at += 1;
                    let at = record.next_at;
                    record.pages.retain(|page| page.offset != page_offset);
                    record.pages.push(MessagePage {
                        offset: page_offset,
                        items: items.clone(),
                        at,
                    });
                    while record.pages.len() > TRAJECTORY_PAGE_WINDOW {
                        let oldest_index = record
                            .pages
                            .iter()
                            .enumerate()
                            .min_by_key(|(_, page)| page.at)
                            .map(|(index, _)| index)
                            .unwrap_or(0);
                        let victim = record.pages.remove(oldest_index);
                        let range = (victim.offset, victim.offset + victim.items.len());
                        record.evicted.push(range);
                    }
                    let page_end = page_offset + items.len();
                    record
                        .evicted
                        .retain(|(from, to)| *from >= page_end || *to <= page_offset);
                }
                self.trajectory_detail_version_note();
                let _ = (
                    renderer,
                    availability,
                    reason,
                    total_items,
                    integrity,
                    truncated,
                    next_cursor,
                );
            }
        }
    }

    fn trajectory_detail_version_note(&mut self) {
        self.trajectory_pane_version = self.trajectory_pane_version.wrapping_add(1);
    }

    pub(super) fn apply_trajectory_resource_failure(
        &mut self,
        request: u64,
        resource: TrajectoryResource,
        reason: String,
    ) {
        if request != self.trajectory_detail_version {
            return;
        }
        let mark = resource.mark();
        self.trajectory_block_loading.remove(&mark);
        match resource {
            TrajectoryResource::Outline => {
                if let Some(record) = self.trajectory_outline.as_mut() {
                    record.loading = false;
                    record.fault = Some(reason);
                }
            }
            TrajectoryResource::Files => {
                if let Some(record) = self.trajectory_files.as_mut() {
                    record.loading = false;
                    record.fault = Some(reason);
                }
            }
            TrajectoryResource::File(index) => {
                self.trajectory_file_loading.remove(&index);
                self.trajectory_block_loading.remove(&mark);
                self.trajectory_file_faults.insert(index, reason);
            }
            TrajectoryResource::MessagePage(_) => {
                self.trajectory_block_loading.remove(&mark);
                self.trajectory_block_faults.insert(mark, reason);
            }
        }
        self.trajectory_pane_version = self.trajectory_pane_version.wrapping_add(1);
    }

    pub(super) fn apply_trajectory_changes(&mut self, batch: TrajectoryChangesReply, tx: &mut Tx) {
        self.trajectory_live_busy = false;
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
                let was_open = self.trajectory_details_open;
                self.clear_trajectory_selection();
                if let Some(target) = &gone.replaced_by
                    && let Some(entry) = self
                        .trajectory_entries
                        .iter()
                        .flatten()
                        .find(|e| &e.entry_id == target)
                        .cloned()
                {
                    self.select_trajectory_internal(target, entry.revision, tx, was_open);
                } else {
                    self.trajectory_details_open = false;
                }
            } else if let Some(entry) = batch.upserts.iter().find(|entry| entry.entry_id == id) {
                if self.trajectory_details_open
                    || self
                        .trajectory_detail
                        .as_ref()
                        .is_some_and(|detail| detail.entry_revision != entry.revision)
                {
                    self.read_trajectory_detail(&id, entry.revision, tx);
                }
            }
        }
    }
}

pub fn hold_card_place(
    at: (f32, f32),
    width: f32,
    height: f32,
    area_width: f32,
    area_height: f32,
) -> (f32, f32) {
    let along = |value: f32, size: f32, area: f32| -> f32 {
        if area > 0.0 {
            value
                .clamp(CARD_GAP, (area - size - CARD_GAP).max(CARD_GAP))
                .round()
        } else {
            value
        }
    };
    (
        along(at.0, width, area_width),
        along(at.1, height, area_height),
    )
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
    fn each_entry_and_tab_keeps_its_own_scroll() {
        let mut state = State::default();
        let mut tx = Tx::default();
        state.trajectory_session = Some("s1".into());
        let (sender, _actions) = tokio::sync::mpsc::unbounded_channel();
        state.commands = Some(sender);
        state.select_trajectory("a", 1, &mut tx);
        land(&mut state, "a", 1, &["raw"]);
        let mut pos = rune::ScrollPos::default();
        pos.offset[1] = 120.0;
        pos.source = rune::ScrollSource::Direct;
        state.record_trajectory_pane_scroll(pos);
        assert_eq!(
            state
                .trajectory_tab_scrolls
                .get(&("a".into(), "overview".into())),
            Some(&120.0)
        );
        pos.offset[1] = 10.0;
        pos.source = rune::ScrollSource::Programmatic;
        state.record_trajectory_pane_scroll(pos);
        assert_eq!(
            state
                .trajectory_tab_scrolls
                .get(&("a".into(), "overview".into())),
            Some(&120.0)
        );
        state.set_trajectory_tab("raw", &mut tx);
        assert_eq!(
            state
                .trajectory_tab_scrolls
                .get(&("a".into(), "overview".into())),
            Some(&10.0)
        );
        assert!(
            !state
                .trajectory_tab_scrolls
                .contains_key(&("a".into(), "raw".into()))
        );
        pos.offset[1] = 44.0;
        pos.source = rune::ScrollSource::Direct;
        state.record_trajectory_pane_scroll(pos);
        state.trajectory_pane_offset = 0.0;
        state.set_trajectory_tab("raw", &mut tx);
        assert_eq!(
            state
                .trajectory_tab_scrolls
                .get(&("a".into(), "raw".into())),
            Some(&44.0)
        );
        state.set_trajectory_tab("overview", &mut tx);
        state.trajectory_pane_offset = 27.0;
        state.select_trajectory("b", 2, &mut tx);
        assert_eq!(
            state
                .trajectory_tab_scrolls
                .get(&("a".into(), "overview".into())),
            Some(&27.0)
        );
        land(&mut state, "b", 2, &["raw"]);
        pos.offset[1] = 80.0;
        pos.source = rune::ScrollSource::Direct;
        state.record_trajectory_pane_scroll(pos);
        assert_eq!(
            state
                .trajectory_tab_scrolls
                .get(&("b".into(), "overview".into())),
            Some(&80.0)
        );
        state.select_trajectory("a", 1, &mut tx);
        land(&mut state, "a", 1, &["raw"]);
        assert_eq!(
            state
                .trajectory_tab_scrolls
                .get(&("a".into(), "overview".into())),
            Some(&27.0)
        );
        state.selected = Some(Session::new("s2".into(), "Other".into()));
        state.open_trajectory();
        assert!(state.trajectory_tab_scrolls.is_empty());
    }

    #[test]
    fn a_scroll_restore_waits_for_the_block_body() {
        let mut state = State::default();
        let mut tx = Tx::default();
        state.trajectory_session = Some("s1".into());
        let (sender, _actions) = tokio::sync::mpsc::unbounded_channel();
        state.commands = Some(sender);
        state.select_trajectory("a", 1, &mut tx);
        land(&mut state, "a", 1, &["raw"]);
        state
            .trajectory_tab_scrolls
            .insert(("a".into(), "raw".into()), 60.0);
        state.set_trajectory_tab("raw", &mut tx);
        assert_eq!(
            state.trajectory_scroll_pending,
            Some(("a".into(), "raw".into(), 60.0))
        );
        state.apply(
            Update::TrajectoryBlock {
                request: state.trajectory_detail_version,
                block_id: "raw".into(),
                renderer: "text".into(),
                availability: "available".into(),
                integrity: Vec::new(),
                truncated: false,
                total_items: None,
                reason: None,
                data: Some(json!({"text": "raw body"})),
                next_cursor: None,
                append: false,
            },
            &mut tx,
        );
        assert!(state.trajectory_blocks.contains_key("raw"));
        assert!(state.trajectory_scroll_pending.is_none());
    }

    #[test]
    fn a_pinned_tab_is_kept_for_the_tab_and_not_a_new_window() {
        crate::persist::reset_session_storage();
        let mut state = State::default();
        state.demo();
        state.open_trajectory();
        state.set_trajectory_tab("model", &mut Tx::default());
        state.toggle_trajectory_pin();
        assert_eq!(state.trajectory_pinned_tab(), Some("model"));

        let mut reopened = State::default();
        reopened.demo();
        reopened.open_trajectory();
        assert_eq!(reopened.trajectory_pinned_tab(), Some("model"));

        crate::persist::reset_session_storage();
        let mut fresh = State::default();
        fresh.demo();
        fresh.open_trajectory();
        assert_eq!(fresh.trajectory_pinned_tab(), None);
        crate::persist::reset_session_storage();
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
            if let Action::LoadTrajectoryResource {
                entry_id, resource, ..
            } = action
                && resource == TrajectoryResource::Outline
            {
                reads.push((entry_id, "outline".to_owned()));
            }
        }
        assert_eq!(
            reads,
            vec![
                ("a".into(), "outline".into()),
                ("c".into(), "outline".into())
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
        state.set_trajectory_tab("model", &mut Tx::default());
        state.toggle_trajectory_pin();
        state.set_trajectory_tab("overview", &mut Tx::default());
        state.close_trajectory();
        state.open_trajectory();
        assert_eq!(state.trajectory_tab(), "model");
        state.selected = Some(Session::new("s2".into(), "Other".into()));
        state.open_trajectory();
        assert_eq!(state.trajectory_pinned_tab(), None);
        assert!(state.trajectory_tab_arrival.is_none() && state.trajectory_selected.is_none());
        assert!(state.trajectory_tabs.is_empty() && state.trajectory_waterfall_rows.is_empty());
        state.selected = Some(Session::new("demo:checks".into(), "First".into()));
        state.open_trajectory();
        assert_eq!(state.trajectory_pinned_tab(), Some("model"));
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
        state.toggle_trajectory_agent("main");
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

#[cfg(test)]
mod parity_tests {
    use super::*;
    use crate::app::{Action, Connection, State, Update};
    use crate::protocol::{TrajectoryBlockDescriptor, TrajectoryDetail, TrajectoryEntry};
    use serde_json::json;

    fn entry(id: &str, revision: u64, extra: impl FnOnce(&mut TrajectoryEntry)) -> TrajectoryEntry {
        let mut entry = TrajectoryEntry {
            entry_id: id.into(),
            revision,
            kind: "llm.output".into(),
            span_name: format!("span.{id}"),
            slot: "llm.output".into(),
            trace_id: "t".into(),
            span_id: format!("s-{id}"),
            turn_span_id: Some("T1".into()),
            operation_status: "ok".into(),
            operation_start: Some("2026-12-17T06:00:00Z".into()),
            operation_end: Some("2026-12-17T06:00:02Z".into()),
            event_time: "2026-12-17T06:00:00Z".into(),
            ..Default::default()
        };
        extra(&mut entry);
        entry
    }

    fn detail(
        entry_id: &str,
        revision: u64,
        blocks: Vec<TrajectoryBlockDescriptor>,
    ) -> TrajectoryDetail {
        TrajectoryDetail {
            entry_id: entry_id.into(),
            entry_revision: revision,
            epoch: "ep".into(),
            kind: "llm.output".into(),
            span_name: "llm.call".into(),
            blocks,
            ..Default::default()
        }
    }

    #[test]
    fn details_close_keeps_the_selection_and_a_click_reopens() {
        let mut state = State::default();
        state.demo();
        let mut tx = Tx::default();
        assert!(state.trajectory_details_open);
        assert_eq!(state.trajectory_selected.as_deref(), Some("entry-1"));
        state.close_trajectory_details(&mut tx);
        assert!(!state.trajectory_details_open);
        assert_eq!(state.trajectory_selected.as_deref(), Some("entry-1"));
        state.open_trajectory_details();
        assert!(state.trajectory_details_open);
        state.close_trajectory_details(&mut tx);
        state.select_trajectory("entry-4", 1, &mut tx);
        assert!(state.trajectory_details_open);
        assert_eq!(
            state
                .trajectory_detail
                .as_ref()
                .map(|detail| detail.entry_id.as_str()),
            Some("entry-4")
        );
    }

    #[test]
    fn a_scope_jump_lands_on_its_external_entry_and_prefers_its_blocks() {
        let mut state = State::default();
        state.demo();
        state.trajectory_entries = Some(vec![
            entry("a", 1, |_| {}),
            entry("ext", 2, |e| {
                e.subagent_scope = Some("runX".into());
                e.span_name = "subagent.external".into();
            }),
        ]);
        state.refresh_trajectory_waterfall_from_entries();
        state.connection = Connection::Online;
        let (sender, _actions) = tokio::sync::mpsc::unbounded_channel();
        state.commands = Some(sender);
        let mut tx = Tx::default();
        assert!(state.enter_trajectory_scope("runX", &mut tx));
        assert_eq!(state.trajectory_selected.as_deref(), Some("ext"));
        assert_eq!(
            state.trajectory_preferred.get("ext"),
            Some(&vec!["transcript".to_owned(), "frames".to_owned()])
        );
        state.trajectory_tab_arrival = Some("ext".into());
        state.land_trajectory_tab(&detail(
            "ext",
            2,
            vec![
                TrajectoryBlockDescriptor {
                    id: "transcript".into(),
                    renderer: "text".into(),
                    availability: "available".into(),
                    ..Default::default()
                },
                TrajectoryBlockDescriptor {
                    id: "raw".into(),
                    renderer: "json".into(),
                    availability: "available".into(),
                    ..Default::default()
                },
            ],
        ));
        state.trajectory_detail = Some(detail("ext", 2, Vec::new()));
        assert_eq!(state.trajectory_tab(), "transcript");
    }

    #[test]
    fn the_ruler_pick_filters_rows_and_its_edges_and_clicks_work() {
        let mut state = State::default();
        state.demo();
        for agent in &state.trajectory_waterfall.agents {
            state.trajectory_agent_folds.insert(agent.key.clone(), true);
        }
        if let Some(agent) = state.trajectory_waterfall.agents.first()
            && let Some(turn) = agent.turns.first()
        {
            state.trajectory_open_turns.insert(turn_key(agent, turn));
        }
        state.refresh_trajectory_waterfall_from_entries();
        let axis_len = state.trajectory_waterfall_axis.length;
        let before = state.trajectory_waterfall_rows.len();
        state.ruler_drag_down(0.2, 600.0);
        state.ruler_drag_move(0.35);
        state.ruler_drag_up(0.35);
        let picked = state.trajectory_picked.expect("a picked stretch");
        assert!(picked.0 <= picked.1);
        assert!(state.trajectory_waterfall_rows.len() < before);
        let lo = state
            .pick_fractions()
            .expect("fractions")
            .0
            .min(state.pick_fractions().unwrap().1);
        state.ruler_drag_down(lo, 600.0);
        state.ruler_drag_move(lo - 0.1);
        state.ruler_drag_up(lo - 0.1);
        let moved = state.trajectory_picked.expect("still picked");
        assert!(moved.0 < picked.0);
        let _ = axis_len;
        state.ruler_drag_down(0.95, 600.0);
        state.ruler_drag_up(0.95);
        assert!(state.trajectory_picked.is_none());
        assert_eq!(state.trajectory_waterfall_rows.len(), before);
    }

    #[test]
    fn the_activity_strip_takes_a_window_and_pans_it() {
        let mut state = State::default();
        state.demo();
        state.strip_drag_down(0.3, 600.0);
        state.strip_drag_move(0.55, 600.0);
        state.strip_drag_up(0.55, 600.0);
        assert!(state.trajectory_zoomed());
        let (from, to) = state.trajectory_window();
        let width = to - from;
        assert!(width > 0);
        state.strip_drag_down(0.425, 600.0);
        state.strip_drag_move(0.45, 600.0);
        state.strip_drag_up(0.45, 600.0);
        let (moved_from, moved_to) = state.trajectory_window();
        assert_eq!(moved_to - moved_from, width);
        assert!(moved_from >= from);
        state.choose_trajectory_preset(None);
        assert!(!state.trajectory_zoomed());
        assert!(state.trajectory_picked.is_none());
    }

    #[test]
    fn zooming_and_panning_clamp_and_reset() {
        let mut state = State::default();
        state.demo();
        state.zoom_trajectory_wheel(3.0, 0.5);
        assert!(state.trajectory_zoomed());
        let (from, to) = state.trajectory_window();
        assert!(to - from < 12_000);
        state.pan_trajectory_wheel(1e9);
        let (panned_from, panned_to) = state.trajectory_window();
        assert!(panned_from >= from);
        assert_eq!(panned_to - panned_from, to - from);
        state.reset_trajectory_zoom();
        assert!(!state.trajectory_zoomed());
    }

    #[test]
    fn the_card_is_clamped_narrow_snaps_home_and_resizes() {
        let mut state = State::default();
        assert_eq!(state.trajectory_card_width(1000.0), 480.0);
        assert_eq!(state.trajectory_card_width(700.0), 350.0);
        assert_eq!(state.trajectory_card_width(500.0), 320.0);
        assert!(State::trajectory_card_narrow(799.0));
        assert!(!State::trajectory_card_narrow(800.0));
        state.set_trajectory_card_size(600.0, Some(300.0));
        assert_eq!(state.trajectory_card_width(1000.0), 500.0);
        assert_eq!(state.trajectory_card_height(800.0), Some(300.0));
        let home_x = 1000.0 - CARD_GAP - state.trajectory_card_width(1000.0);
        state.drop_trajectory_card(
            (home_x + 10.0, WF_CARD_TOP + 10.0),
            300.0,
            WF_CARD_TOP,
            1000.0,
            800.0,
        );
        assert!(state.trajectory_card_place.is_none());
        state.drop_trajectory_card((100.0, 120.0), 300.0, WF_CARD_TOP, 1000.0, 800.0);
        assert_eq!(state.trajectory_card_place, Some((100.0, 120.0)));
        let clamped = state
            .trajectory_card_place(1000.0, 800.0, 500.0, 300.0)
            .expect("place");
        assert!(clamped.0 >= CARD_GAP && clamped.1 >= CARD_GAP);
    }

    #[test]
    fn opening_the_details_during_a_replay_stops_it() {
        let mut state = State::default();
        state.demo();
        state.trajectory_details_open = false;
        state.trajectory_open = true;
        assert!(state.toggle_trajectory_replay());
        assert!(state.trajectory_replay.is_some());
        let mut tx = Tx::default();
        let first = state.clock_s;
        assert!(state.poll_trajectory_replay(first + 0.05, &mut tx));
        assert!(state.trajectory_replay.is_some());
        state.open_trajectory_details();
        assert!(state.trajectory_replay.is_none());
    }

    #[test]
    fn the_message_outline_walks_pages_and_folds_open_by_delta() {
        let mut state = State::default();
        let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
        state.commands = Some(sender);
        state.connection = Connection::Online;
        state.trajectory_session = Some("s".into());
        let mut selected = entry("e1", 1, |e| {
            e.meta.insert("delta".into(), json!("first"));
        });
        selected.meta.insert("tool".into(), json!("read"));
        state.trajectory_entries = Some(vec![selected]);
        state.trajectory_selected = Some("e1".into());
        state.trajectory_epoch = "ep".into();
        state.trajectory_detail = Some(detail(
            "e1",
            1,
            vec![
                TrajectoryBlockDescriptor {
                    id: "messages".into(),
                    renderer: "messages".into(),
                    availability: "available".into(),
                    ..Default::default()
                },
                TrajectoryBlockDescriptor {
                    id: "outline".into(),
                    renderer: "items".into(),
                    availability: "available".into(),
                    ..Default::default()
                },
            ],
        ));
        state.trajectory_tabs.insert("e1".into(), "messages".into());
        state.start_trajectory_outline();
        let request = match actions.try_recv() {
            Ok(Action::LoadTrajectoryResource {
                request,
                resource: TrajectoryResource::Outline,
                ..
            }) => request,
            other => panic!("expected an outline read: {:?}", other.is_ok()),
        };
        assert!(state.trajectory_outline.as_ref().unwrap().loading);
        state.apply_trajectory_resource(
            request,
            TrajectoryResource::Outline,
            "e1".into(),
            1,
            "ep".into(),
            "items".into(),
            "available".into(),
            None,
            Some(json!({"items": [
                {"index": 0, "role": "user", "preview": "Hello", "cursor": "c0"},
                {"index": 1, "role": "assistant", "preview": "Hi", "cursor": "c1", "chars": 2}
            ]})),
            None,
            Some(2),
            Vec::new(),
            false,
        );
        let outline = state.trajectory_outline.as_ref().unwrap();
        assert_eq!(outline.items.len(), 2);
        assert!(outline.done && !outline.loading);
        assert!(state.trajectory_message_open(0));
        state.toggle_trajectory_message(0);
        assert!(!state.trajectory_message_open(0));
        state.expand_all_trajectory_messages();
        assert!(state.trajectory_message_open(0));
        state.collapse_old_trajectory_messages();
        assert!(!state.trajectory_message_all_open);
        state.toggle_trajectory_message(0);
        let request = match actions.try_recv() {
            Ok(Action::LoadTrajectoryResource {
                request,
                resource: TrajectoryResource::MessagePage(0),
                ..
            }) => request,
            _ => state.trajectory_detail_version,
        };
        state.apply_trajectory_resource(
            request,
            TrajectoryResource::MessagePage(0),
            "e1".into(),
            1,
            "ep".into(),
            "messages".into(),
            "available".into(),
            None,
            Some(json!({"offset": 0, "items": [{"role": "user", "content": "Hello"}]})),
            None,
            None,
            Vec::new(),
            false,
        );
        assert_eq!(
            state
                .trajectory_message(0)
                .and_then(|item| item.get("role"))
                .and_then(Value::as_str),
            Some("user")
        );
    }

    #[test]
    fn the_files_directory_merges_pages_and_reads_one_file_on_demand() {
        let mut state = State::default();
        let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
        state.commands = Some(sender);
        state.connection = Connection::Online;
        state.trajectory_session = Some("s".into());
        state.trajectory_entries = Some(vec![entry("e1", 1, |_| {})]);
        state.trajectory_selected = Some("e1".into());
        state.trajectory_epoch = "ep".into();
        state.trajectory_detail = Some(detail(
            "e1",
            1,
            vec![
                TrajectoryBlockDescriptor {
                    id: "raw".into(),
                    renderer: "json".into(),
                    availability: "available".into(),
                    ..Default::default()
                },
                TrajectoryBlockDescriptor {
                    id: "files".into(),
                    renderer: "items".into(),
                    availability: "available".into(),
                    ..Default::default()
                },
            ],
        ));
        state.trajectory_tabs.insert("e1".into(), "raw".into());
        state.start_trajectory_files();
        let request = match actions.try_recv() {
            Ok(Action::LoadTrajectoryResource {
                request,
                resource: TrajectoryResource::Files,
                ..
            }) => request,
            other => panic!("expected a files read: {:?}", other.is_ok()),
        };
        state.apply_trajectory_resource(
            request,
            TrajectoryResource::Files,
            "e1".into(),
            1,
            "ep".into(),
            "items".into(),
            "available".into(),
            None,
            Some(json!({"items": [
                {"index": 0, "key": "a.artifact_path", "path": "/tmp/a.json", "size": 820, "cursor": "f0"}
            ]})),
            None,
            Some(1),
            Vec::new(),
            false,
        );
        assert_eq!(state.trajectory_files.as_ref().unwrap().items.len(), 1);
        assert!(state.trajectory_file_open(0));
        state.toggle_trajectory_file(0);
        assert!(!state.trajectory_file_open(0));
        state.toggle_trajectory_file(0);
        let mut next_file_read = || match actions.try_recv() {
            Ok(Action::LoadTrajectoryResource {
                request,
                resource: TrajectoryResource::File(0),
                ..
            }) => request,
            other => panic!("expected a file read: {:?}", other.is_ok()),
        };
        let request = next_file_read();
        state.apply_trajectory_resource(
            request,
            TrajectoryResource::File(0),
            "e1".into(),
            1,
            "ep".into(),
            "json".into(),
            "missing".into(),
            Some("artifact_missing".into()),
            Some(json!({"items": []})),
            None,
            None,
            Vec::new(),
            false,
        );
        assert!(!state.trajectory_file_loading.contains(&0));
        assert!(
            !state
                .trajectory_block_loading
                .contains(&TrajectoryResource::File(0).mark())
        );
        assert!(!state.trajectory_file_bodies.contains_key(&0));
        assert!(!state.trajectory_file_faults.contains_key(&0));

        state.reload_trajectory_file(0);
        let request = next_file_read();
        state.apply_trajectory_resource_failure(
            request,
            TrajectoryResource::File(0),
            "disk".into(),
        );
        assert_eq!(state.trajectory_file_faults[&0], "disk");
        state.reload_trajectory_file(0);
        assert!(!state.trajectory_file_faults.contains_key(&0));
        assert!(state.trajectory_file_loading.contains(&0));
        let request = next_file_read();
        state.apply_trajectory_resource(
            request,
            TrajectoryResource::File(0),
            "e1".into(),
            1,
            "ep".into(),
            "json".into(),
            "available".into(),
            None,
            Some(json!({"items": [{"kind": "json", "value": {"a": 1}}]})),
            None,
            None,
            Vec::new(),
            false,
        );
        assert!(state.trajectory_file_bodies.contains_key(&0));
        state.apply_trajectory_resource_failure(
            request,
            TrajectoryResource::File(1),
            "gone".into(),
        );
        assert_eq!(
            state.trajectory_file_faults.get(&1).map(String::as_str),
            Some("gone")
        );
    }

    #[test]
    fn a_block_page_window_lets_the_earliest_items_go() {
        let mut state = State::default();
        state.trajectory_detail = Some(detail(
            "e1",
            1,
            vec![TrajectoryBlockDescriptor {
                id: "block-1".into(),
                renderer: "items".into(),
                availability: "available".into(),
                ..Default::default()
            }],
        ));
        state.trajectory_detail_version = 3;
        let mut entry = detail("e1", 1, Vec::new());
        entry.blocks = state.trajectory_detail.as_ref().unwrap().blocks.clone();
        state.trajectory_detail = Some(entry);
        for page in 0..12u64 {
            state.apply(
                Update::TrajectoryBlock {
                    request: 3,
                    block_id: "block-1".into(),
                    renderer: "items".into(),
                    availability: "available".into(),
                    integrity: Vec::new(),
                    truncated: false,
                    total_items: Some(24),
                    reason: None,
                    data: Some(json!({"items": [{"page": page}], "offset": page})),
                    next_cursor: Some(format!("c{}", page + 1)),
                    append: page > 0,
                },
                &mut Tx::default(),
            );
        }
        let items = state
            .trajectory_blocks
            .get("block-1")
            .and_then(|data| data.get("items"))
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        assert!(items.len() < 12);
        assert!(
            state
                .trajectory_block_let_go
                .get("block-1")
                .copied()
                .unwrap_or(0)
                > 0
        );
    }
}
