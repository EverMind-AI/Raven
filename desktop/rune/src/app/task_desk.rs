//! Session task selection, board reads and per-pane graph state.

use super::*;

#[derive(Default)]
pub struct TaskDesk {
    pub groups: BTreeSet<String>,
    pub loose: bool,
    pub done: bool,
    pub loaded: bool,
    pub focus: Option<(String, String)>,
    pub panes: BTreeMap<u64, TaskPane>,
    retry_at: f64,
}

#[derive(Default)]
pub struct TaskPane {
    pub zoom: ZoomPan,
    pub snapshot: Option<TaskRow>,
    pub order: Option<bool>,
}

impl TaskDesk {
    pub(super) fn clear_panes(&mut self) {
        self.panes.clear();
        self.groups.clear();
        self.loose = false;
        self.done = false;
        self.retry_at = 0.0;
    }
}

impl State {
    pub fn current_board(&self) -> Option<&TaskBoardReply> {
        self.task_boards.get(&self.selected.as_ref()?.id)
    }

    pub fn pane_task(&self, pane: &DeskPane) -> Option<&TaskRow> {
        let (kind, id) = pane.path.split_once(':')?;
        self.task_rows
            .iter()
            .find(|row| row.kind == kind && row.id == id)
            .or_else(|| self.task_desk.panes.get(&pane.id)?.snapshot.as_ref())
    }

    pub fn open_tasks_tab(&mut self) {
        self.desk_open = true;
        self.desk_solo = None;
        self.desk_palette_open = true;
        self.show_desk_tab("tasks");
    }

    pub(super) fn focus_task_group(&mut self, session: &str, group: &str) {
        if self.update_belongs_here(session) {
            self.task_desk.groups.insert(group.into());
            if self
                .board_group(session, group)
                .is_some_and(|g| g.status == "completed")
            {
                self.task_desk.done = true;
            }
            self.open_tasks_tab();
        } else {
            self.task_desk.focus = Some((session.into(), group.into()));
        }
    }

    pub(super) fn read_desk_tasks(&mut self) {
        let Some(session) = self.selected.as_ref().map(|s| s.id.clone()) else {
            return;
        };
        if !self.task_desk.loaded {
            self.dispatch(Action::LoadTasks {
                epoch: self.task_epoch,
            });
        }
        if !self.task_boards.contains_key(&session) {
            self.read_board(&session);
        }
    }

    pub fn poll_task_desk(&mut self, seconds: f64) -> bool {
        if !self.desk_open {
            return false;
        }
        let list = self.desk_showing("tasks");
        let retry = list
            && self.connection == Connection::Online
            && self.selected.is_some()
            && (!self.task_desk.loaded || self.current_board().is_none());
        if retry && seconds >= self.task_desk.retry_at {
            self.task_desk.retry_at = seconds + 2.;
            self.read_desk_tasks();
        }
        retry || ((list || !self.task_desk.panes.is_empty()) && self.desk_running_tasks() > 0)
    }

    pub fn open_task(&mut self, kind: &str, id: &str) {
        let Some(task) = self
            .task_rows
            .iter()
            .find(|row| {
                row.kind == kind
                    && (row.id == id
                        || (kind == "spawn" && row.nodes.iter().any(|n| n.node_id == id)))
            })
            .cloned()
        else {
            self.open_tasks_tab();
            return;
        };
        self.open_task_row(task);
    }

    pub fn open_task_row(&mut self, task: TaskRow) {
        let path = format!("{}:{}", task.kind, task.id);
        if let Some(id) = self
            .desk_panes
            .iter()
            .find(|p| p.kind == DeskPaneKind::Task && p.path == path)
            .map(|p| p.id)
        {
            self.show_desk_panes();
            self.desk_active = Some(id);
            self.remember_session_view(true);
            return;
        }
        let id = self.desk_next_id;
        let title = task
            .task_summary
            .clone()
            .filter(|t| !t.is_empty())
            .unwrap_or_else(|| task.id.clone());
        let pane = DeskPane {
            id,
            kind: DeskPaneKind::Task,
            title,
            path,
            body: String::new(),
            agent: String::new(),
            handle: String::new(),
            loading: false,
            added: 0,
            deleted: 0,
            x: 0.,
            y: 0.,
            w: 624.,
            h: 330.,
        };
        if self.desk_panes.len() < 4 {
            self.show_desk_panes();
        }
        if self.desk_push(pane) != 0 {
            self.desk_next_id += 1;
            self.task_desk.panes.insert(
                id,
                TaskPane {
                    snapshot: Some(task),
                    ..Default::default()
                },
            );
            self.ensure_roster();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn panes_keep_kind_selection_and_live_rows_separate() {
        let mut s = State::default();
        for kind in ["dag", "spawn", "dag"] {
            s.open_task_row(TaskRow {
                kind: kind.into(),
                id: "same".into(),
                status: "running".into(),
                ..Default::default()
            });
        }
        assert_eq!(s.desk_panes.len(), 2);
        assert_eq!(s.desk_active, Some(1));
        s.desk_pick_task_node(1, Some("n"));
        s.task_rows.push(TaskRow {
            kind: "dag".into(),
            id: "same".into(),
            status: "failed".into(),
            ..Default::default()
        });
        assert_eq!(s.pane_task(&s.desk_panes[0]).unwrap().status, "failed");
        assert_eq!(s.pane_task(&s.desk_panes[1]).unwrap().status, "running");
        s.desk_close_pane(1);
        assert!(!s.task_desk.panes.contains_key(&1));
        assert!(s.desk_task_nodes.is_empty());
    }
}
