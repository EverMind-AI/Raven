//! Desk pane focus and its Escape retreat.

use super::*;

impl State {
    pub fn desk_set_active(&mut self, id: u64) {
        if !self.desk_panes.iter().any(|pane| pane.id == id) {
            return;
        }
        if self.desk_active != Some(id) {
            self.desk_active = Some(id);
            self.remember_session_view(true);
        }
    }

    pub fn desk_pick_task_node(&mut self, pane_id: u64, node_id: Option<&str>) {
        self.desk_set_active(pane_id);
        if let Some(pane) = self.task_desk.panes.get_mut(&pane_id) {
            pane.record = None;
            pane.loading = false;
            pane.failed = false;
            pane.away = false;
            pane.tools.clear();
            pane.version += 1;
        }
        match node_id {
            Some(node) => {
                self.desk_task_nodes.insert(pane_id, node.to_owned());
                self.read_task_node(pane_id);
            }
            None => {
                self.desk_task_nodes.remove(&pane_id);
            }
        }
    }

    pub(super) fn desk_escape_open(&self) -> bool {
        self.desk_palette_open || !self.desk_panes.is_empty()
    }

    pub(super) fn desk_escape_pane(&self) -> Option<(u64, DeskPaneKind)> {
        self.desk_active
            .and_then(|id| self.desk_panes.iter().find(|pane| pane.id == id))
            .or_else(|| self.desk_panes.last())
            .map(|pane| (pane.id, pane.kind))
    }

    pub(super) fn desk_escape_close(&mut self) {
        if let Some(solo) = self.desk_solo {
            self.desk_toggle_solo(solo);
            return;
        }
        if let Some((id, kind)) = self.desk_escape_pane() {
            if kind == DeskPaneKind::Task && self.desk_task_nodes.contains_key(&id) {
                self.desk_pick_task_node(id, None);
                return;
            }
            self.desk_close_pane(id);
            return;
        }
        self.toggle_desk();
    }
}
