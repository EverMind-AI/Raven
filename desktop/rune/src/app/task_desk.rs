//! Session task selection, board reads and per-pane graph state.

use super::*;

#[derive(Default)]
pub struct TaskDesk {
    pub delegations: Delegations,
    pub groups: BTreeSet<String>,
    pub loose: bool,
    pub done: bool,
    pub loaded: bool,
    pub(super) reading: bool,
    pub(super) answer: Option<(String, String)>,
    pub(super) threads: BTreeMap<String, Vec<TaskRow>>,
    pub stopping: BTreeSet<String>,
    pub focus: Option<(String, String)>,
    pub panes: BTreeMap<u64, TaskPane>,
    retry_at: f64,
    retry: Option<(f64, TaskLookup)>,
}

#[derive(Default)]
pub struct TaskPane {
    pub zoom: ZoomPan,
    pub snapshot: Option<TaskRow>,
    pub order: Option<bool>,
    pub record: Option<NodeRecord>,
    pub loading: bool,
    pub failed: bool,
    pub expanded: bool,
    pub files_closing: bool,
    pub file_strip_width: f32,
    pub file_chip_height: f32,
    pub away: bool,
    pub tools: BTreeSet<String>,
    pub(super) version: u64,
    pub(super) status: String,
    next_read: f64,
}

impl TaskDesk {
    pub(super) fn clear_panes(&mut self) {
        self.panes.clear();
        self.groups.clear();
        self.loose = false;
        self.done = false;
        self.retry_at = 0.0;
        self.retry = None;
    }
}

impl State {
    pub fn thread_rows(&self, session: &str) -> &[TaskRow] {
        if self.update_belongs_here(session) {
            &self.task_rows
        } else {
            self.task_desk
                .threads
                .get(session)
                .map_or(&[], Vec::as_slice)
        }
    }

    pub(super) fn open_board_conversation(&mut self, session: &str) {
        let entry = self
            .sessions
            .iter()
            .find(|s| s.id == session)
            .cloned()
            .unwrap_or_else(|| {
                let title = self
                    .boards
                    .as_ref()
                    .and_then(|b| b.cards.iter().find(|c| c.session_key == session))
                    .map(|c| c.session_title.as_str())
                    .unwrap_or(session);
                Session::new(session.into(), title)
            });
        self.open(Action::Open(entry));
    }

    pub(super) fn refresh_open_threads(&mut self) {
        if self.commands.is_none() {
            return;
        }
        let sessions = self
            .boards
            .iter()
            .flat_map(|b| &b.cards)
            .filter(|c| {
                self.board_cards_open
                    .contains(&Self::board_card_key(&c.session_key, &c.group_id))
            })
            .map(|c| c.session_key.clone())
            .collect::<BTreeSet<_>>();
        self.task_desk.threads.retain(|id, _| sessions.contains(id));
        for session in sessions {
            self.read_board(&session);
        }
    }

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
        if !self.desk_panes.is_empty() {
            self.show_desk_panes();
        }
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
        if !self.task_desk.loaded && !self.task_desk.reading && self.commands.is_some() {
            self.task_desk.reading = self.dispatch(Action::LoadTasks {
                epoch: self.task_epoch,
            });
        }
        if !self.task_boards.contains_key(&session) {
            self.read_board(&session);
        }
    }

    pub fn poll_task_desk(&mut self, seconds: f64) -> bool {
        if let Some((at, _)) = &self.task_desk.retry
            && seconds >= *at
            && let Some((_, req)) = self.task_desk.retry.take()
            && self.update_belongs_here(&req.session)
        {
            self.lookup_task(&req.kind, &req.id, true, req.attempt + 1);
        }
        let retrying = self.task_desk.retry.is_some();
        if !self.desk_open {
            return retrying;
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
        self.refresh_picked_nodes(true);
        retrying
            || retry
            || ((list || !self.task_desk.panes.is_empty()) && self.desk_running_tasks() > 0)
    }

    pub fn open_task(&mut self, kind: &str, id: &str) {
        self.task_desk.retry = None;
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
            self.lookup_task(kind, id, true, 0);
            return;
        };
        self.open_task_row(task);
    }

    pub fn open_task_node(&mut self, kind: &str, task: &str, node: &str) {
        self.open_task(kind, task);
        if let Some(pane) = self
            .desk_panes
            .iter()
            .find(|p| p.kind == DeskPaneKind::Task && p.path == format!("{kind}:{task}"))
            && self.desk_task_nodes.get(&pane.id).is_none_or(|n| n != node)
        {
            self.desk_pick_task_node(pane.id, Some(node));
        }
    }
    pub fn open_task_row(&mut self, task: TaskRow) {
        let single = if let [only] = task.nodes.as_slice() {
            Some(only.node_id.clone())
        } else {
            None
        };
        let path = format!("{}:{}", task.kind, task.id);
        if let Some(id) = self
            .desk_panes
            .iter()
            .find(|p| p.kind == DeskPaneKind::Task && p.path == path)
            .map(|p| p.id)
        {
            self.show_desk_panes();
            self.desk_active = Some(id);
            if let Some(pane) = self.task_desk.panes.get_mut(&id) {
                pane.snapshot = Some(task);
            }
            if let Some(node) = single {
                self.desk_pick_task_node(id, Some(&node));
            }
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
                    zoom: ZoomPan::new().with_notch_zoom_step(1.15),
                    snapshot: Some(task),
                    ..Default::default()
                },
            );
            self.ensure_roster();
            if let Some(node) = single {
                self.desk_pick_task_node(id, Some(&node));
            }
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

#[derive(Clone)]
pub struct TaskLookup {
    pub session: String,
    pub kind: String,
    pub id: String,
    pub epoch: u64,
    pub open: bool,
    pub attempt: u8,
}

// Pane ids start at one. The palette can request a patch without an open task pane.
const PALETTE: u64 = 0;

pub struct TaskChange<'a> {
    pub key: String,
    pub file: &'a crate::protocol::TaskFile,
    row: &'a TaskRow,
    node: &'a TaskNode,
}

impl State {
    pub fn task_changes(&self) -> impl Iterator<Item = TaskChange<'_>> {
        self.task_rows.iter().flat_map(|row| {
            row.nodes.iter().flat_map(move |node| {
                node.files
                    .iter()
                    .filter(|file| !file.path.is_empty() && has_task_diff(&file.path))
                    .map(move |file| TaskChange {
                        key: format!(
                            "task:{}:{}:{}:{}",
                            row.kind, row.id, node.node_id, file.path
                        ),
                        file,
                        row,
                        node,
                    })
            })
        })
    }

    pub fn open_task_change(&mut self, key: &str) {
        let Some(session) = self.selected.as_ref() else {
            return;
        };
        let Some(change) = self.task_changes().find(|change| change.key == key) else {
            return;
        };
        let req = NodeRead {
            session: session.id.clone(),
            pane: PALETTE,
            kind: change.row.kind.clone(),
            task: change.row.id.clone(),
            node: change.node.node_id.clone(),
            version: 0,
            file: Some(change.file.clone()),
        };
        self.read_task_change(req);
    }
}

#[derive(Clone)]
pub struct NodeRead {
    pub session: String,
    pub pane: u64,
    pub kind: String,
    pub task: String,
    pub node: String,
    pub version: u64,
    pub file: Option<crate::protocol::TaskFile>,
}

#[derive(Default)]
pub struct NodeRecord {
    pub prompt: Option<String>,
    pub messages: Vec<SubagentMessage>,
    pub truncated: bool,
}

impl NodeRecord {
    pub fn dispatch(&self) -> Option<&str> {
        self.prompt.as_deref().or_else(|| {
            self.messages
                .first()
                .filter(|m| m.role == "user")
                .map(|m| m.text.as_str())
        })
    }

    pub fn from_dag(n: DagNodeDetail) -> Self {
        Self {
            prompt: n.prompt,
            messages: n.messages,
            truncated: n.output_truncated,
        }
    }

    fn patch(&self, file: &crate::protocol::TaskFile) -> String {
        let mut body: Option<String> = None;
        let mut diff = String::new();
        let mut append = |old: &str, new: &str| {
            for (prefix, text) in [('-', old), ('+', new)] {
                for line in text.lines() {
                    diff.push(prefix);
                    diff.push_str(line);
                    diff.push('\n');
                }
            }
        };
        for call in self
            .messages
            .iter()
            .filter(|m| m.role == "assistant")
            .flat_map(|m| &m.tool_calls)
        {
            let name = call.name.to_ascii_lowercase();
            if !name.contains("write") && !name.contains("edit") {
                continue;
            }
            let args = parse_arguments(&call.arguments);
            let Some(path) = args.get("path").and_then(Value::as_str) else {
                continue;
            };
            if path != file.path
                && !path.ends_with(&format!("/{}", file.path))
                && !file.path.ends_with(&format!("/{path}"))
            {
                continue;
            }
            if name.contains("edit")
                && let (Some(old), Some(new)) = (
                    args.get("old_text").and_then(Value::as_str),
                    args.get("new_text").and_then(Value::as_str),
                )
            {
                append(old, new);
                let all = args.get("replace_all").and_then(Value::as_bool) == Some(true);
                body = body
                    .filter(|b| {
                        !old.is_empty() && b.contains(old) && (all || b.matches(old).count() == 1)
                    })
                    .map(|b| {
                        if all {
                            b.replace(old, new)
                        } else {
                            b.replacen(old, new, 1)
                        }
                    });
            } else if let Some(text) = args.get("content").and_then(Value::as_str) {
                append("", text);
                body = Some(text.to_owned());
            }
        }
        if file.op == "delete"
            && let Some(body) = body
        {
            append(&body, "");
        }
        diff
    }
}

pub fn has_task_diff(path: &str) -> bool {
    !is_image_path(path)
        && !matches!(
            path.rsplit('.')
                .next()
                .unwrap_or("")
                .to_ascii_lowercase()
                .as_str(),
            "pdf"
                | "ppt"
                | "pptx"
                | "doc"
                | "docx"
                | "xls"
                | "xlsx"
                | "odp"
                | "odt"
                | "ods"
                | "rtf"
                | "7z"
                | "a"
                | "aac"
                | "ai"
                | "avi"
                | "bin"
                | "bz2"
                | "ckpt"
                | "class"
                | "db"
                | "dll"
                | "dmg"
                | "dylib"
                | "eot"
                | "exe"
                | "flac"
                | "gguf"
                | "gz"
                | "heic"
                | "iso"
                | "jar"
                | "key"
                | "m4a"
                | "mkv"
                | "mov"
                | "mp3"
                | "mp4"
                | "npy"
                | "npz"
                | "numbers"
                | "o"
                | "ogg"
                | "onnx"
                | "otf"
                | "pages"
                | "parquet"
                | "pkl"
                | "psd"
                | "pt"
                | "pth"
                | "pyc"
                | "rar"
                | "safetensors"
                | "so"
                | "sqlite"
                | "tar"
                | "tgz"
                | "tif"
                | "tiff"
                | "ttf"
                | "wasm"
                | "wav"
                | "webm"
                | "woff"
                | "woff2"
                | "xz"
                | "zip"
                | "zst"
        )
}

impl State {
    fn lookup_task(&mut self, kind: &str, id: &str, open: bool, attempt: u8) {
        if !id.is_empty()
            && let Some(session) = self.selected.as_ref().map(|s| s.id.clone())
        {
            let request = TaskLookup {
                session,
                kind: kind.into(),
                id: id.into(),
                epoch: self.task_epoch,
                open,
                attempt,
            };
            if self.commands.is_some() && self.dispatch(Action::LookupTask(request)) {
                return;
            }
        }
        if open {
            self.open_tasks_tab();
        }
    }

    pub(super) fn receive_task(&mut self, req: TaskLookup, row: Option<TaskRow>, failed: bool) {
        if !self.update_belongs_here(&req.session) {
            return;
        }
        if let Some(row) = row.filter(|r| r.kind == req.kind && r.id == req.id) {
            if let Some(live) = self
                .task_rows
                .iter_mut()
                .find(|t| t.kind == req.kind && t.id == req.id)
            {
                if self.task_epoch == req.epoch {
                    *live = row.clone();
                }
            } else if self.task_epoch == req.epoch {
                self.task_rows.insert(0, row.clone());
            }
            if req.open {
                self.open_task_row(row);
            }
            self.refresh_picked_nodes(false);
        } else if req.open {
            if let Some(row) = self
                .task_rows
                .iter()
                .find(|row| row.kind == req.kind && row.id == req.id)
                .cloned()
            {
                self.open_task_row(row);
            } else if !failed && req.kind == "spawn" && req.attempt < 4 {
                self.task_desk.retry = Some((self.clock_s + 0.7, req));
            } else {
                self.open_tasks_tab();
            }
        }
    }

    pub(super) fn reconcile_task(&mut self, kind: &str, id: &str) {
        if self.commands.is_some() {
            self.lookup_task(kind, id, false, 0);
        }
        self.refresh_picked_nodes(false);
    }

    pub(super) fn refresh_picked_nodes(&mut self, beat: bool) {
        let due = self
            .desk_task_nodes
            .iter()
            .filter_map(|(&id, key)| {
                let pane = self.desk_panes.iter().find(|p| p.id == id)?;
                let task = self.pane_task(pane)?;
                let node = task.nodes.iter().find(|n| &n.node_id == key)?;
                let details = self.task_desk.panes.get(&id)?;
                let changed = details.status != node.status;
                (changed
                    || (beat
                        && !details.loading
                        && node.status == "running"
                        && self.clock_s >= details.next_read))
                    .then_some(id)
            })
            .collect::<Vec<_>>();
        for id in due {
            self.read_task_node(id);
        }
    }

    pub fn read_task_node(&mut self, id: u64) {
        let Some(key) = self.desk_task_nodes.get(&id).cloned() else {
            return;
        };
        let Some(task) = self
            .desk_panes
            .iter()
            .find(|p| p.id == id)
            .and_then(|p| self.pane_task(p))
        else {
            return;
        };
        let Some(node) = task.nodes.iter().find(|n| n.node_id == key) else {
            return;
        };
        let (kind, task, status) = (task.kind.clone(), task.id.clone(), node.status.clone());
        let Some(pane) = self.task_desk.panes.get_mut(&id) else {
            return;
        };
        pane.status = status.clone();
        pane.version += 1;
        pane.next_read = self.clock_s + 1.;
        if matches!(status.as_str(), "pending" | "not_executed" | "skipped") {
            pane.record = None;
            pane.loading = false;
            return;
        }
        let Some(session) = self.selected.as_ref().map(|s| s.id.clone()) else {
            return;
        };
        let req = NodeRead {
            session,
            pane: id,
            kind: kind.clone(),
            task: task.clone(),
            node: key,
            version: pane.version,
            file: None,
        };
        pane.loading = true;
        pane.failed = false;
        if self.connection == Connection::Demo {
            let record = self.demo_task_record(&req);
            self.receive_record(req, Some(record));
        } else if !self.dispatch(Action::ReadTaskNode(req.clone())) {
            self.receive_record(req, None);
        } else if status == "running" {
            self.lookup_task(&kind, &task, false, 0);
        }
    }

    pub fn task_file(&mut self, id: u64, node: &str, file: &crate::protocol::TaskFile) {
        if matches!(file.op.as_str(), "write" | "add") || !has_task_diff(&file.path) {
            self.desk_open_path(&file.path);
            return;
        }
        let Some(task) = self
            .desk_panes
            .iter()
            .find(|p| p.id == id)
            .and_then(|p| self.pane_task(p))
        else {
            return;
        };
        let Some(session) = self.selected.as_ref() else {
            return;
        };
        let req = NodeRead {
            session: session.id.clone(),
            pane: id,
            kind: task.kind.clone(),
            task: task.id.clone(),
            node: node.into(),
            version: 0,
            file: Some(file.clone()),
        };
        self.read_task_change(req);
    }

    fn read_task_change(&mut self, req: NodeRead) {
        if self.connection == Connection::Demo {
            let record = self.demo_task_record(&req);
            self.receive_record(req, Some(record));
        } else if !self.dispatch(Action::ReadTaskNode(req.clone())) {
            self.receive_record(req, None);
        }
    }

    pub(super) fn receive_record(&mut self, req: NodeRead, record: Option<NodeRecord>) {
        if !self.update_belongs_here(&req.session)
            || req.pane != PALETTE
                && !self
                    .desk_panes
                    .iter()
                    .any(|p| p.id == req.pane && p.path == format!("{}:{}", req.kind, req.task))
        {
            return;
        }
        if let Some(file) = req.file {
            let diff = record.map_or_else(String::new, |r| r.patch(&file));
            let owner = format!("{}:{}:{}", req.kind, req.task, req.node);
            let key = format!("task:{owner}:{}", file.path);
            if req.pane == PALETTE && !self.task_changes().any(|change| change.key == key) {
                return;
            }
            self.mark_change_seen(&key);
            self.open_change_pane(
                DeskChange {
                    path: file.path,
                    kind: file.op,
                    added: file.add.max(0) as u64,
                    deleted: file.del.max(0) as u64,
                    diff,
                    hunks: Vec::new(),
                    body: None,
                    listed: false,
                    turn: 0,
                },
                &owner,
            );
            return;
        }
        if self.desk_task_nodes.get(&req.pane) != Some(&req.node) {
            return;
        }
        if let Some(pane) = self.task_desk.panes.get_mut(&req.pane)
            && pane.version == req.version
        {
            pane.loading = false;
            pane.failed = record.is_none();
            if let Some(record) = record {
                pane.record = Some(record);
            }
        }
    }
}

#[cfg(test)]
mod record_tests {
    use super::*;

    #[test]
    fn palette_changes_are_scoped_to_the_task_node_and_session() {
        let mut state = State::default();
        state.selected = Some(Session::new("s1".into(), "One"));
        state.task_rows.push(TaskRow {
            kind: "dag".into(),
            id: "run".into(),
            nodes: ["a", "b"]
                .into_iter()
                .map(|id| TaskNode {
                    node_id: id.into(),
                    files: ["notes.md", "image.png"]
                        .into_iter()
                        .map(|path| crate::protocol::TaskFile {
                            op: "edit".into(),
                            path: path.into(),
                            ..Default::default()
                        })
                        .collect(),
                    ..Default::default()
                })
                .collect(),
            ..Default::default()
        });
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
        state.commands = Some(tx);
        assert_eq!(state.desk_tab_unseen("changes"), 2);
        state.open_task_change("task:dag:run:a:notes.md");
        let Action::ReadTaskNode(req) = rx.try_recv().unwrap() else {
            panic!()
        };
        assert_eq!(req.node, "a");
        let record = state.demo_task_record(&req);
        state.receive_record(req, Some(record));
        assert_eq!(state.desk_panes[0].handle, "dag:run:a");
        assert!(state.desk_panes[0].body.contains("+1.4"));
        assert_eq!(state.desk_tab_unseen("changes"), 1);
        state.open_task_change("task:dag:run:b:notes.md");
        let Action::ReadTaskNode(req) = rx.try_recv().unwrap() else {
            panic!()
        };
        state.mark_desk_tab_seen("changes");
        assert_eq!(state.desk_tab_unseen("changes"), 0);
        state.selected = Some(Session::new("s2".into(), "Two"));
        state.receive_record(req, None);
        assert_eq!(state.desk_panes.len(), 1);
    }

    #[test]
    fn stale_reads_cannot_replace_a_later_pick_and_unsent_nodes_do_not_read() {
        let mut state = State::default();
        state.selected = Some(Session::new("s1".into(), "One"));
        state.open_task_row(TaskRow {
            kind: "dag".into(),
            id: "r".into(),
            nodes: ["a", "b", "c"]
                .into_iter()
                .map(|name| TaskNode {
                    node_id: name.into(),
                    status: if name == "c" {
                        "not_executed"
                    } else {
                        "completed"
                    }
                    .into(),
                    ..Default::default()
                })
                .collect(),
            ..Default::default()
        });
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
        state.commands = Some(tx);
        state.desk_pick_task_node(1, Some("a"));
        let Action::ReadTaskNode(old) = rx.try_recv().unwrap() else {
            panic!()
        };
        state.desk_pick_task_node(1, Some("b"));
        let Action::ReadTaskNode(new) = rx.try_recv().unwrap() else {
            panic!()
        };
        state.receive_record(
            new,
            Some(NodeRecord {
                prompt: Some("new".into()),
                ..Default::default()
            }),
        );
        state.receive_record(
            old,
            Some(NodeRecord {
                prompt: Some("old".into()),
                ..Default::default()
            }),
        );
        assert_eq!(
            state.task_desk.panes[&1]
                .record
                .as_ref()
                .unwrap()
                .dispatch(),
            Some("new")
        );
        state.desk_pick_task_node(1, Some("c"));
        assert!(rx.try_recv().is_err());
        assert!(state.task_desk.panes[&1].record.is_none());
    }

    #[test]
    fn diff_follows_writes_edits_and_removal_only_on_segment_boundaries() {
        let mut r = NodeRecord::default();
        let tool = |name: &str, args: Value| crate::protocol::SubagentToolCall {
            name: name.into(),
            arguments: args.to_string(),
            ..Default::default()
        };
        r.messages.push(SubagentMessage {
            role: "assistant".into(),
            tool_calls: vec![
                tool(
                    "write_file",
                    json!({"path":"othermain.rs","content":"ignored"}),
                ),
                tool("write_file", json!({"path":"/p/main.rs","content":"a\nb"})),
                tool(
                    "edit_file",
                    json!({"path":"main.rs","old_text":"b","new_text":"c"}),
                ),
            ],
            ..Default::default()
        });
        assert_eq!(
            r.patch(&crate::protocol::TaskFile {
                path: "main.rs".into(),
                op: "delete".into(),
                ..Default::default()
            }),
            "+a\n+b\n-b\n+c\n-a\n-c\n"
        );
        assert!(!has_task_diff("s.PDF"));
    }
}

#[derive(Default)]
pub struct Delegations {
    pub(super) live: BTreeMap<String, String>,
    rows: Option<Vec<crate::protocol::Delegation>>,
    absent: bool,
    reading: bool,
    next: f64,
}

pub struct DelegationTarget {
    pub kind: &'static str,
    id: Option<String>,
    task_id: Option<String>,
    call: Option<String>,
}

impl DelegationTarget {
    pub(super) fn new(
        name: &str,
        args: &Map<String, Value>,
        run: Option<String>,
        task_id: Option<String>,
        call: Option<String>,
    ) -> Option<Self> {
        let get = |key: &str| {
            args.get(key)?
                .as_str()
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
        };
        let (kind, id) = match name {
            "spawn" => ("spawn", get("node_id").or_else(|| get("call_id"))),
            "run_subagent_dag" | "dag_status" | "resolve_dag_node" => {
                ("dag", run.or_else(|| get("run_id")))
            }
            _ => return None,
        };
        Some(Self {
            kind,
            id,
            task_id,
            call,
        })
    }
}

impl Delegations {
    pub(super) fn reset_connection(&mut self) {
        self.reading = false;
        self.absent = false;
        self.next = 0.;
    }
    pub(super) fn receive(
        &mut self,
        items: Option<Vec<crate::protocol::Delegation>>,
        absent: bool,
    ) {
        self.absent = absent;
        self.reading = false;
        if items.is_some() {
            self.rows = items;
        }
    }
    pub fn resolve(
        &self,
        target: &DelegationTarget,
    ) -> (String, Option<&crate::protocol::Delegation>) {
        let live = target.call.as_ref().and_then(|id| self.live.get(id));
        let id = live.or(target.id.as_ref()).cloned().unwrap_or_default();
        if target.kind == "dag" {
            return (id, None);
        }
        let rows = self
            .rows
            .iter()
            .flatten()
            .filter(|r| (r.kind == "spawn" || r.kind.is_empty()) && !r.id.is_empty());
        let row = rows.clone().find(|r| r.id == id).or_else(|| {
            if live.is_some() {
                return None;
            }
            let suffix = format!("-{}", target.task_id.as_ref().filter(|s| !s.is_empty())?);
            rows.into_iter().find(|r| r.id.ends_with(&suffix))
        });
        (row.map_or(id, |r| r.id.clone()), row)
    }
}

impl State {
    pub fn read_delegations(&mut self, refresh: bool) {
        let Some(session) = self.selected.as_ref().map(|s| s.id.clone()) else {
            return;
        };
        let calls = &self.task_desk.delegations;
        if self.reads_imported()
            || calls.absent
            || calls.reading
            || (!refresh && calls.rows.is_some())
            || (refresh && self.clock_s < calls.next)
        {
            return;
        }
        if self.dispatch(Action::LoadDelegations(session)) {
            self.task_desk.delegations.reading = true;
            self.task_desk.delegations.next = self.clock_s + 2.5;
        }
    }
}

#[cfg(test)]
mod delegation_tests {
    use super::*;

    #[test]
    fn restored_spawn_matches_exact_node_then_legacy_suffix_but_never_a_dag() {
        let mut calls = Delegations::default();
        let target = DelegationTarget::new(
            "spawn",
            &parse_arguments(r#"{"node_id":"review"}"#),
            None,
            Some("old".into()),
            Some("tool".into()),
        )
        .unwrap();
        let items=serde_json::from_value(json!([{"id":"run/review-old","kind":"dag"},{"id":"stamp-old"},{"id":"review","kind":"spawn"}])).unwrap();
        calls.receive(Some(items), false);
        assert_eq!(calls.resolve(&target).0, "review");
        calls.rows.as_mut().unwrap().pop();
        calls.receive(None, false);
        assert_eq!(calls.resolve(&target).0, "stamp-old");
        calls.live.insert("tool".into(), "active".into());
        assert_eq!(calls.resolve(&target).0, "active");
    }
}
