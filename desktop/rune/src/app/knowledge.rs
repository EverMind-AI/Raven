//! Document-scoped chunk navigation, selection and edits for the knowledge page.

use super::*;

pub const PAGE_SIZE: usize = 50;

#[derive(Clone, Copy, PartialEq)]
pub enum BaseTab {
    All,
    Recent,
    Starred,
}

#[derive(Clone, PartialEq)]
pub enum Menu {
    Base(String),
    Switch,
    Document(String),
    Folder(String),
    Add,
    Filter,
    Chunk(usize),
    Models,
}

#[derive(Default)]
pub struct KnowledgeUi {
    pub search: TextEdit,
    pub grid: bool,
    pub menu: Option<Menu>,
    pub settings_id: Option<String>,
    pub edit_name: bool,
    pub smart: bool,
    pub preview: DocumentPreview,
}

#[derive(Default)]
pub struct DocumentPreview {
    pub pages: BTreeMap<u32, Option<Pixels>>,
    pub crops: BTreeMap<String, Option<Pixels>>,
    pub hover: Option<String>,
    pub text: Option<String>,
    pub page_width: f32,
}

pub fn page_height(page: &KnowledgePageRow, width: f32) -> f32 {
    (width * (page.height / page.width) as f32).max(1.)
}

pub enum BaseMark {
    Pin(bool),
    Star(bool),
}

pub enum ChunkOp {
    Read {
        page: usize,
        available: Option<bool>,
        query: String,
    },
    Switch {
        ids: Vec<String>,
        enabled: bool,
    },
    Delete(Vec<String>),
    Create(String),
    Edit {
        chunk_id: String,
        text: String,
    },
}

#[derive(Default)]
pub struct ChunkPanel {
    pub(super) epoch: u64,
    pub(crate) writing: bool,
    pub page: usize,
    pub available: Option<bool>,
    pub search: TextEdit,
    pub query: String,
    pending_search: Option<(String, f64)>,
    pub selected: BTreeSet<String>,
    pub confirm_batch: bool,
    pub clipped: bool,
    pub error: Option<String>,
    pub target: Option<usize>,
}

impl State {
    pub fn visible_bases(&self) -> Vec<&KnowledgeBase> {
        let term = self.kb.search.text.trim().to_lowercase();
        let mut rows: Vec<_> = self
            .knowledge_bases
            .iter()
            .flatten()
            .filter(|base| {
                term.is_empty()
                    || base.name.to_lowercase().contains(&term)
                    || base.description.to_lowercase().contains(&term)
            })
            .filter(|base| self.knowledge_tab != BaseTab::Starred || base.starred)
            .collect();
        rows.sort_by(|a, b| {
            b.pinned
                .cmp(&a.pinned)
                .then_with(|| match self.knowledge_tab {
                    BaseTab::Recent => b.created_at.cmp(&a.created_at),
                    _ => a.name.to_lowercase().cmp(&b.name.to_lowercase()),
                })
        });
        rows
    }

    pub fn close_kb_menu(&mut self) {
        self.kb.menu = None;
        self.knowledge_doc_delete = None;
        self.knowledge_base_delete = None;
        self.knowledge_chunk_delete = None;
    }

    pub fn knowledge_escape(&mut self) -> bool {
        if self.kb.menu.is_some() {
            self.close_kb_menu();
        } else if self.knowledge_settings_open {
            self.close_knowledge_settings();
        } else if self.knowledge_base_create_open {
            self.close_knowledge_create();
        } else if self.knowledge_move_doc.is_some() {
            self.close_knowledge_move();
        } else if self.knowledge_add_kind.is_some() {
            self.close_knowledge_add();
        } else if self.knowledge_folder_naming {
            self.cancel_knowledge_folder_naming();
        } else if self.knowledge_chunk_editing.is_some() {
            self.cancel_knowledge_chunk_edit();
        } else if self.knowledge_chunk_drafting {
            self.cancel_knowledge_chunk_draft();
        } else if self.knowledge_chunk_document.is_some() {
            self.close_knowledge_chunks();
        } else {
            return false;
        }
        true
    }

    pub fn restore_knowledge_defaults(&mut self) {
        self.knowledge_set_top_k = TextEdit::new("6");
        self.kb.smart = true;
        self.knowledge_set_separator = TextEdit::new("\\n\\n");
        self.knowledge_set_chunk_size = TextEdit::new("2048");
        self.knowledge_set_chunk_overlap = TextEdit::new("0");
        self.knowledge_set_table = TextEdit::new("64");
        self.knowledge_set_image = TextEdit::new("64");
        self.error = None;
    }

    pub fn knowledge_numbers(
        &self,
    ) -> (
        Option<u64>,
        Option<u64>,
        Option<u64>,
        Option<u64>,
        Option<u64>,
    ) {
        (
            knowledge_setting_count(&self.knowledge_set_top_k.text, 1, 50),
            knowledge_setting_count(&self.knowledge_set_chunk_size.text, 64, 8192),
            knowledge_setting_count(&self.knowledge_set_chunk_overlap.text, 0, 8192),
            knowledge_setting_count(&self.knowledge_set_table.text, 0, 2048),
            knowledge_setting_count(&self.knowledge_set_image.text, 0, 2048),
        )
    }

    pub fn mark_base(&mut self, base_id: &str, mark: BaseMark) {
        if self.connection == Connection::Demo {
            if let Some(row) = self
                .knowledge_bases
                .iter_mut()
                .flatten()
                .find(|b| b.id == base_id)
            {
                match mark {
                    BaseMark::Pin(on) => row.pinned = on,
                    BaseMark::Star(on) => row.starred = on,
                }
            }
        } else if !self.knowledge_busy {
            self.knowledge_busy = self.dispatch(Action::MarkKnowledgeBase {
                base_id: base_id.into(),
                mark,
            });
        }
    }

    pub fn knowledge_file_url(&self, document_id: &str) -> String {
        self.resolve_download_url(&format!(
            "/knowledge/file?document={}",
            percent_encode(document_id)
        ))
    }

    pub fn load_chunk_crop(&mut self, chunk_id: &str) {
        if self.commands.is_none() || self.kb.preview.crops.contains_key(chunk_id) {
            return;
        }
        self.kb.preview.crops.insert(chunk_id.into(), None);
        let Some(id) = &self.knowledge_chunk_document else {
            return;
        };
        let url = self.resolve_download_url(&format!(
            "/knowledge/crop?document={}&chunk={}",
            percent_encode(id),
            percent_encode(chunk_id)
        ));
        self.dispatch(Action::LoadChunkCrop {
            chunk_id: chunk_id.to_owned(),
            epoch: self.chunk_panel.epoch,
            url,
        });
    }

    pub fn page_visible(&mut self, page: u32, visible: bool) {
        if self.commands.is_none() {
            return;
        }
        if !visible {
            self.kb.preview.pages.remove(&page);
            return;
        }
        if self.kb.preview.pages.contains_key(&page) {
            return;
        }
        let Some(document_id) = self.knowledge_chunk_document.clone() else {
            return;
        };
        let url = self.knowledge_page_url(&document_id, page);
        self.kb.preview.pages.insert(page, None);
        self.dispatch(Action::LoadKnowledgePageImage {
            document_id,
            page,
            url,
        });
    }

    pub fn load_knowledge_original(&mut self, document_id: &str) {
        let Some(doc) = self
            .knowledge_docs
            .iter()
            .flatten()
            .find(|doc| doc.id == document_id)
        else {
            return;
        };
        let ext = doc
            .source
            .rsplit_once('.')
            .map(|(_, e)| e.to_lowercase())
            .unwrap_or_default();
        let url = self.knowledge_file_url(document_id);
        let document_id = document_id.to_owned();
        let action = match ext.as_str() {
            "png" | "jpg" | "jpeg" | "webp" => Action::LoadKnowledgePageImage {
                document_id,
                page: 0,
                url,
            },
            "md" | "markdown" | "mdx" | "txt" | "csv" | "tsv" | "json" | "xml" | "yaml" | "yml"
            | "log" | "rst" | "html" | "htm" | "svg" => {
                Action::LoadKnowledgeText { document_id, url }
            }
            _ => return,
        };
        self.knowledge_page_busy = self.dispatch(action);
    }

    pub fn aim_knowledge_chunk(&mut self, index: usize, tx: &mut Tx) {
        self.chunk_panel.target = Some(index);
        self.scroll_to_knowledge_target(tx);
    }

    pub fn scroll_to_knowledge_target(&mut self, tx: &mut Tx) {
        let Some(chunk) = self
            .knowledge_chunks
            .iter()
            .flatten()
            .find(|c| Some(c.chunk_index) == self.chunk_panel.target)
        else {
            return;
        };
        let region = chunk.regions.first();
        let Some(number) = region.map(|r| r.page_number).or(chunk.page_number) else {
            return;
        };
        let Some(at) = self.knowledge_pages.iter().position(|p| p.number == number) else {
            return;
        };
        self.knowledge_page_at = at;
        let width = self.kb.preview.page_width;
        if width <= 0. {
            return;
        }
        let offset = self.knowledge_pages[..at]
            .iter()
            .map(|p| page_height(p, width) + 12.)
            .sum::<f32>();
        let top = region.map_or(0., |r| {
            (r.top / self.knowledge_pages[at].width) as f32 * width
        });
        tx.scroll_to_y("knowledge-pages", (offset + top - 24.).max(0.));
    }

    pub fn open_knowledge_chunks(&mut self, id: &str) {
        self.open_chunks_at(id, None);
    }

    pub(crate) fn open_chunks_at(&mut self, id: &str, target: Option<usize>) {
        self.close_knowledge_chunks();
        self.knowledge_chunk_document = Some(id.to_owned());
        self.chunk_panel.target = target;
        self.knowledge_pages_open = true;
        self.chunk_panel.page = target.unwrap_or(0) / PAGE_SIZE + 1;
        self.load_chunk_page();
        self.load_knowledge_pages(id);
    }

    pub fn close_knowledge_chunks(&mut self) {
        self.close_kb_menu();
        self.knowledge_chunk_document = None;
        self.kb.preview.hover = None;
        self.chunk_panel = ChunkPanel {
            clipped: true,
            epoch: self.chunk_panel.epoch + 1,
            page: 1,
            ..Default::default()
        };
        self.knowledge_chunks_busy = false;
        self.knowledge_chunk_delete = None;
        self.cancel_knowledge_chunk_draft();
        self.cancel_knowledge_chunk_edit();
        self.knowledge_page_at = 0;
        self.knowledge_page_busy = false;
        self.knowledge_page_wanted = None;
        self.knowledge_pages_open = false;
        if self.connection != Connection::Demo {
            self.knowledge_chunks = None;
            self.knowledge_chunk_total = 0;
            self.knowledge_pages.clear();
            self.kb.preview = DocumentPreview::default();
            self.knowledge_page_image = None;
        }
    }

    fn request_chunks(&mut self, op: ChunkOp) {
        let Some(document_id) = self.knowledge_chunk_document.clone() else {
            return;
        };
        let writing = !matches!(op, ChunkOp::Read { .. });
        if self.chunk_panel.writing || (writing && self.knowledge_chunks_busy) {
            return;
        }
        self.chunk_panel.epoch += 1;
        self.chunk_panel.error = None;
        self.knowledge_chunk_delete = None;
        self.chunk_panel.confirm_batch = false;
        if self.commands.is_none() {
            return;
        }
        self.knowledge_chunks_busy = self.dispatch(Action::KnowledgeChunks {
            document_id,
            epoch: self.chunk_panel.epoch,
            op,
        });
        self.chunk_panel.writing = writing && self.knowledge_chunks_busy;
    }

    pub fn load_chunk_page(&mut self) {
        if self.chunk_panel.writing {
            return;
        }
        self.chunk_panel.selected.clear();
        self.cancel_knowledge_chunk_draft();
        self.cancel_knowledge_chunk_edit();
        if self.connection != Connection::Demo {
            self.knowledge_chunks = None;
        }
        self.request_chunks(ChunkOp::Read {
            page: self.chunk_panel.page,
            available: self.chunk_panel.available,
            query: self.chunk_panel.query.clone(),
        });
    }

    pub fn chunk_pages(&self) -> usize {
        self.knowledge_chunk_total.div_ceil(PAGE_SIZE).max(1)
    }

    pub fn set_chunk_page(&mut self, page: usize) {
        let page = page.clamp(1, self.chunk_pages());
        if self.chunk_panel.writing
            || page == self.chunk_panel.page
            || !self.chunk_panel.query.is_empty()
        {
            return;
        }
        self.chunk_panel.page = page;
        self.chunk_panel.target = None;
        self.load_chunk_page();
    }

    pub fn filter_chunks(&mut self, available: Option<bool>) {
        if self.chunk_panel.writing {
            return;
        }
        self.chunk_panel.page = 1;
        self.chunk_panel.target = None;
        self.chunk_panel.available = available;
        self.load_chunk_page();
    }

    pub fn search_chunks(&mut self) {
        if self.chunk_panel.writing {
            return;
        }
        self.chunk_panel.pending_search = None;
        self.chunk_panel.page = 1;
        self.chunk_panel.target = None;
        self.chunk_panel.query = self.chunk_panel.search.text.trim().to_owned();
        self.load_chunk_page();
    }

    pub(crate) fn poll_chunk_search(&mut self, seconds: f64, tx: &mut Tx) -> bool {
        if !self.knowledge_open
            || self.knowledge_chunk_document.is_none()
            || self.chunk_panel.writing
        {
            return false;
        }
        let panel = &mut self.chunk_panel;
        let term = panel.search.text.trim();
        if term == panel.query {
            panel.pending_search = None;
            return false;
        }
        let due = match &panel.pending_search {
            Some((pending, due)) if pending == term => *due,
            _ => {
                let due = seconds + 0.3;
                panel.pending_search = Some((term.to_owned(), due));
                due
            }
        };
        if seconds < due {
            tx.wake_after_key(
                rune::WakeKey::new(39),
                std::time::Duration::from_secs_f64(due - seconds),
            );
            return false;
        }
        self.search_chunks();
        true
    }

    pub(super) fn receive_chunks(
        &mut self,
        id: &str,
        epoch: u64,
        mut chunks: Vec<KnowledgeChunk>,
        total: usize,
        tx: &mut Tx,
    ) {
        if self.chunk_panel.epoch != epoch || self.knowledge_chunk_document.as_deref() != Some(id) {
            return;
        }
        self.knowledge_chunks_busy = false;
        self.knowledge_chunk_total = total;
        if self.chunk_panel.query.is_empty() {
            if self.chunk_panel.page > self.chunk_pages() {
                self.set_chunk_page(self.chunk_pages());
                return;
            }
            chunks.sort_by_key(|row| row.chunk_index);
        }
        if let Some(index) = self.chunk_panel.target {
            tx.scroll_center_in_instant("knowledge-chunk-list", format!("knowledge-chunk-{index}"));
        } else if let Some(first) = chunks.first() {
            tx.scroll_into_view_in(
                "knowledge-chunk-list",
                format!("knowledge-chunk-{}", first.chunk_index),
            );
        }
        self.kb.preview.crops.clear();
        self.kb.preview.hover = None;
        self.knowledge_chunks = Some(chunks);
        self.scroll_to_knowledge_target(tx);
    }

    pub(super) fn chunks_changed(&mut self, id: &str, epoch: u64, count: Option<u64>) {
        if let Some(count) = count
            && let Some(doc) = self
                .knowledge_docs
                .iter_mut()
                .flatten()
                .find(|d| d.id == id)
        {
            if let Some(base) = self
                .knowledge_bases
                .iter_mut()
                .flatten()
                .find(|b| Some(&b.id) == self.knowledge_base.as_ref())
            {
                base.chunks = base.chunks.saturating_sub(doc.chunk_count) + count;
            }
            doc.chunk_count = count;
        }
        if epoch != self.chunk_panel.epoch || self.knowledge_chunk_document.as_deref() != Some(id) {
            return;
        }
        self.chunk_panel.writing = false;
        self.knowledge_chunks_busy = false;
        if let Some(count) = count
            && self.chunk_panel.query.is_empty()
            && self.chunk_panel.available.is_none()
        {
            self.chunk_panel.page = self
                .chunk_panel
                .page
                .min((count as usize).div_ceil(PAGE_SIZE).max(1));
        }
        self.load_chunk_page();
    }

    pub fn selectable_chunks(&self) -> impl Iterator<Item = &str> {
        self.knowledge_chunks
            .iter()
            .flatten()
            .map(|c| c.chunk_id.as_str())
            .filter(|id| !id.is_empty())
    }

    pub fn select_chunk(&mut self, id: &str) {
        if self.knowledge_chunks_busy || !self.selectable_chunks().any(|v| v == id) {
            return;
        }
        self.cancel_delete_knowledge_chunk();
        if !self.chunk_panel.selected.remove(id) {
            self.chunk_panel.selected.insert(id.to_owned());
        }
    }

    pub fn select_chunk_page(&mut self) {
        if self.knowledge_chunks_busy {
            return;
        }
        self.cancel_delete_knowledge_chunk();
        let ids = self.selectable_chunks().map(str::to_owned).collect();
        if self.chunk_panel.selected == ids {
            self.chunk_panel.selected.clear();
        } else {
            self.chunk_panel.selected = ids;
        }
    }

    pub fn switch_selected_chunks(&mut self, enabled: bool) {
        if !self.chunk_panel.selected.is_empty() {
            self.request_chunks(ChunkOp::Switch {
                ids: self.chunk_panel.selected.iter().cloned().collect(),
                enabled,
            });
        }
    }

    pub fn set_knowledge_chunk_enabled(
        &mut self,
        document_id: &str,
        chunk_id: &str,
        enabled: bool,
    ) {
        if !chunk_id.is_empty() && self.knowledge_chunk_document.as_deref() == Some(document_id) {
            self.request_chunks(ChunkOp::Switch {
                ids: vec![chunk_id.into()],
                enabled,
            });
        }
    }

    pub fn ask_delete_knowledge_chunk(&mut self, chunk_id: &str) {
        if chunk_id.is_empty() {
            return;
        }
        self.chunk_panel.confirm_batch = false;
        self.knowledge_chunk_delete = Some(chunk_id.to_owned());
    }

    pub fn ask_delete_selected_chunks(&mut self) {
        self.knowledge_chunk_delete = None;
        self.chunk_panel.confirm_batch = !self.chunk_panel.selected.is_empty();
    }

    pub fn cancel_delete_knowledge_chunk(&mut self) {
        self.knowledge_chunk_delete = None;
        self.chunk_panel.confirm_batch = false;
    }

    pub fn confirm_delete_knowledge_chunk(&mut self) {
        let ids = if self.chunk_panel.confirm_batch {
            self.chunk_panel.selected.iter().cloned().collect()
        } else {
            self.knowledge_chunk_delete
                .iter()
                .cloned()
                .collect::<Vec<_>>()
        };
        if !ids.is_empty() {
            self.request_chunks(ChunkOp::Delete(ids));
        }
    }

    pub fn draft_knowledge_chunk(&mut self) {
        self.cancel_delete_knowledge_chunk();
        self.knowledge_chunk_drafting = true;
        self.knowledge_chunk_editing = None;
        self.knowledge_chunk_input = TextEdit::new("");
    }

    pub fn cancel_knowledge_chunk_draft(&mut self) {
        self.knowledge_chunk_drafting = false;
        self.knowledge_chunk_input = TextEdit::new("");
    }

    pub fn save_knowledge_chunk_draft(&mut self) {
        let text = self.knowledge_chunk_input.text.trim();
        if !text.is_empty() && self.knowledge_chunk_drafting {
            self.request_chunks(ChunkOp::Create(text.to_owned()));
        }
    }

    pub fn edit_knowledge_chunk(&mut self, chunk_id: &str, text: &str) {
        if chunk_id.is_empty() {
            return;
        }
        self.cancel_delete_knowledge_chunk();
        self.knowledge_chunk_editing = Some(chunk_id.to_owned());
        self.knowledge_chunk_drafting = false;
        self.knowledge_chunk_input = TextEdit::new(text);
    }

    pub fn cancel_knowledge_chunk_edit(&mut self) {
        self.knowledge_chunk_editing = None;
        self.knowledge_chunk_input = TextEdit::new("");
    }

    pub fn save_knowledge_chunk_edit(&mut self) {
        let Some(chunk_id) = self.knowledge_chunk_editing.clone() else {
            return;
        };
        let text = self.knowledge_chunk_input.text.trim();
        if !text.is_empty() {
            self.request_chunks(ChunkOp::Edit {
                chunk_id,
                text: text.to_owned(),
            });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::sync::mpsc;

    fn open() -> (State, mpsc::UnboundedReceiver<Action>) {
        let (commands, mut rx) = mpsc::unbounded_channel();
        let mut state = State::default();
        state.commands = Some(commands);
        state.knowledge_open = true;
        state.open_knowledge_chunks("doc");
        rx.try_recv().unwrap();
        assert!(matches!(
            rx.try_recv(),
            Ok(Action::LoadKnowledgePages { .. })
        ));
        (state, rx)
    }

    fn piece(index: usize, id: &str) -> KnowledgeChunk {
        serde_json::from_value(json!({"chunk_id":id,"chunk_index":index,"text":"sample"})).unwrap()
    }

    fn page(state: &mut State, rows: Vec<KnowledgeChunk>, total: usize) {
        state.receive_chunks(
            "doc",
            state.chunk_panel.epoch,
            rows,
            total,
            &mut Tx::default(),
        );
    }

    #[test]
    fn only_current_read_can_clear_busy_or_change_the_order() {
        let (mut state, mut rx) = open();
        let first = state.chunk_panel.epoch;
        page(&mut state, vec![piece(8, "a"), piece(0, "b")], 61);
        assert_eq!(state.knowledge_chunks.as_ref().unwrap()[0].chunk_id, "b");
        state.set_chunk_page(2);
        assert!(matches!(
            rx.try_recv(),
            Ok(Action::KnowledgeChunks {
                op: ChunkOp::Read { page: 2, .. },
                ..
            })
        ));
        state.chunk_panel.search = TextEdit::new("  term ");
        assert!(!state.poll_chunk_search(1., &mut Tx::default()));
        assert!(!state.poll_chunk_search(1.2, &mut Tx::default()));
        assert!(state.poll_chunk_search(1.31, &mut Tx::default()));
        assert!(
            matches!(rx.try_recv(),Ok(Action::KnowledgeChunks{op:ChunkOp::Read{page:1,query,..},..}) if query=="term")
        );
        state.receive_chunks("doc", first, vec![], 0, &mut Tx::default());
        state.apply(
            Update::ChunkFailed {
                epoch: first,
                message: "obsolete".into(),
            },
            &mut Tx::default(),
        );
        assert!(state.knowledge_chunks_busy && state.chunk_panel.error.is_none());
        page(&mut state, vec![piece(8, "a"), piece(0, "b")], 2);
        assert_eq!(state.knowledge_chunks.as_ref().unwrap()[0].chunk_id, "a");
    }

    #[test]
    fn deletion_is_confirmed_for_the_current_page_and_returns_to_a_valid_page() {
        let (mut state, mut rx) = open();
        page(&mut state, vec![piece(0, "one")], 53);
        state.select_chunk("one");
        state.set_chunk_page(2);
        rx.try_recv().unwrap();
        assert!(state.chunk_panel.selected.is_empty());
        page(
            &mut state,
            vec![piece(50, "a"), piece(51, "b"), piece(52, "")],
            53,
        );
        state.select_chunk_page();
        assert_eq!(state.chunk_panel.selected.len(), 2);
        state.ask_delete_selected_chunks();
        state.select_chunk("a");
        state.confirm_delete_knowledge_chunk();
        assert!(rx.try_recv().is_err());
        state.select_chunk_page();
        state.ask_delete_selected_chunks();
        state.confirm_delete_knowledge_chunk();
        let Action::KnowledgeChunks {
            op: ChunkOp::Delete(ids),
            epoch,
            ..
        } = rx.try_recv().unwrap()
        else {
            panic!()
        };
        assert_eq!(ids, ["a", "b"]);
        state.chunks_changed("doc", epoch, Some(50));
        assert!(matches!(
            rx.try_recv(),
            Ok(Action::KnowledgeChunks {
                op: ChunkOp::Read { page: 1, .. },
                ..
            })
        ));
    }

    #[test]
    fn filtered_removal_recovers_after_an_empty_page_and_rejected_edits_keep_text() {
        let (mut state, mut rx) = open();
        state.filter_chunks(Some(false));
        rx.try_recv().unwrap();
        page(&mut state, vec![], 51);
        state.set_chunk_page(2);
        rx.try_recv().unwrap();
        page(&mut state, vec![piece(68, "last")], 51);
        state.select_chunk_page();
        state.switch_selected_chunks(true);
        let Action::KnowledgeChunks {
            epoch,
            op: ChunkOp::Switch { enabled: true, ids },
            ..
        } = rx.try_recv().unwrap()
        else {
            panic!()
        };
        assert_eq!(ids, ["last"]);
        state.chunks_changed("doc", epoch, None);
        rx.try_recv().unwrap();
        page(&mut state, vec![], 50);
        assert!(matches!(
            rx.try_recv(),
            Ok(Action::KnowledgeChunks {
                op: ChunkOp::Read {
                    page: 1,
                    available: Some(false),
                    ..
                },
                ..
            })
        ));
        page(&mut state, vec![piece(0, "first")], 50);
        state.edit_knowledge_chunk("first", "revised");
        state.save_knowledge_chunk_edit();
        state.apply(
            Update::ChunkFailed {
                epoch: state.chunk_panel.epoch,
                message: "offline".into(),
            },
            &mut Tx::default(),
        );
        assert!(!state.knowledge_chunks_busy && !state.chunk_panel.writing);
        assert_eq!(state.knowledge_chunk_input.text, "revised");
        assert_eq!(state.knowledge_chunk_editing.as_deref(), Some("first"));
    }

    #[test]
    fn citations_open_the_right_page_and_a_different_base_discards_the_panel() {
        let (mut state, mut rx) = open();
        state.open_chunks_at("doc", Some(60));
        assert!(matches!(
            rx.try_recv(),
            Ok(Action::KnowledgeChunks {
                op: ChunkOp::Read { page: 2, .. },
                ..
            })
        ));
        page(&mut state, vec![piece(60, "last")], 61);
        state.select_chunk_page();
        state.ask_delete_selected_chunks();
        state.select_knowledge_base("other");
        state.apply(
            Update::KnowledgeDocs("old".into(), vec![]),
            &mut Tx::default(),
        );
        assert!(state.knowledge_docs.is_none());
        assert!(state.knowledge_chunk_document.is_none());
        assert!(state.chunk_panel.selected.is_empty() && !state.chunk_panel.confirm_batch);
    }

    #[test]
    fn pinned_bases_lead_each_collection() {
        let mut state = State::default();
        state.knowledge_bases = Some(
            serde_json::from_value(json!([
                {"id":"a","name":"Alpha","created_at":"2020","starred":true},
                {"id":"b","name":"Beta","created_at":"2021"},
                {"id":"c","name":"Cedar","pinned":true,"starred":true}
            ]))
            .unwrap(),
        );
        for (tab, ids) in [
            (BaseTab::All, "cab"),
            (BaseTab::Recent, "cba"),
            (BaseTab::Starred, "ca"),
        ] {
            state.knowledge_tab = tab;
            assert_eq!(
                state
                    .visible_bases()
                    .iter()
                    .map(|row| row.id.as_str())
                    .collect::<String>(),
                ids
            );
        }
    }
}
