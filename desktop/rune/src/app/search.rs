//! Session search, result navigation and keyboard handling for the search dialog.

use super::*;

impl State {
    pub fn open_find(&mut self, opener: Option<String>) {
        if !self.find_open {
            self.find_opener = opener;
        }
        self.find_open = true;
        self.find_active = 0;
        self.find_focus = true;
        self.rail_more_open = false;
    }

    pub fn close_find(&mut self) {
        self.find_open = false;
        self.find_active = 0;
        self.find_focus = false;
        self.find_search_due = None;
        self.clear_search();
        if let Some(opener) = self.find_opener.take() {
            self.find_restore = Some(opener);
        }
    }

    pub fn toggle_find(&mut self, tx: &mut Tx) {
        if self.find_open {
            self.close_find();
        } else {
            self.open_find(Some("rail-search".to_owned()));
            tx.wake_after(std::time::Duration::from_millis(16));
        }
    }

    pub fn toggle_rail_more(&mut self) {
        if self.import_upload_name.is_some() {
            return;
        }
        self.rail_more_open = !self.rail_more_open;
    }

    pub fn close_rail_more(&mut self) {
        self.rail_more_open = false;
    }

    pub fn search_sessions(&mut self) {
        let query = self.search.text.trim().to_owned();
        if query.is_empty() {
            self.clear_search();
            return;
        }
        if self.connection == Connection::Demo {
            self.demo_search(&query);
            return;
        }
        if self.can_switch() {
            self.searching = true;
            if !self.dispatch(Action::Search { query }) {
                self.searching = false;
            }
        }
    }

    pub fn search_item_count(&self) -> usize {
        self.search_matches()
            .iter()
            .map(|entry| 1 + entry.hits.len())
            .sum()
    }

    pub fn search_key(&mut self, event: &KeyEvent, tx: &mut Tx) -> bool {
        if self.search.is_composing() {
            return false;
        }
        match &event.key {
            rune::Key::Escape => {
                self.close_find();
                true
            }
            rune::Key::Down => {
                self.step_search(1);
                self.scroll_to_search_result(tx);
                true
            }
            rune::Key::Up => {
                self.step_search(-1);
                self.scroll_to_search_result(tx);
                true
            }
            rune::Key::Enter => {
                if !self.search_term_is_current() {
                    self.find_search_due = None;
                    self.search_sessions();
                } else {
                    self.activate_search(tx);
                }
                true
            }
            rune::Key::Text(_) | rune::Key::Backspace | rune::Key::Delete => {
                self.find_active = 0;
                self.find_search_due = Some(self.clock_s + 0.25);
                tx.wake_after(std::time::Duration::from_millis(300));
                false
            }
            _ => false,
        }
    }

    fn scroll_to_search_result(&self, tx: &mut Tx) {
        let Some(result) = self.search_result(self.find_active) else {
            return;
        };
        let key = match result {
            SearchResultItem::Session(session) => format!("search-session-{}", session.id),
            SearchResultItem::Hit(hit) => format!(
                "hit-{}-{}",
                hit.session_id,
                hit.message_index.unwrap_or_default()
            ),
        };
        tx.scroll_into_view(key);
    }

    fn step_search(&mut self, delta: isize) {
        let count = self.search_item_count();
        if count == 0 {
            self.find_active = 0;
            return;
        }
        let current = self.find_active.min(count - 1) as isize;
        self.find_active = ((current + delta).rem_euclid(count as isize)) as usize;
    }

    pub fn search_result(&self, index: usize) -> Option<SearchResultItem> {
        let mut at = 0;
        for entry in self.search_matches() {
            if at == index {
                return Some(SearchResultItem::Session(entry.session.clone()));
            }
            at += 1;
            for hit in entry.hits {
                if at == index {
                    return Some(SearchResultItem::Hit(hit.clone()));
                }
                at += 1;
            }
        }
        None
    }

    fn activate_search(&mut self, tx: &mut Tx) {
        let count = self.search_item_count();
        if count == 0 {
            return;
        }
        let index = self.find_active.min(count - 1);
        match self.search_result(index) {
            Some(SearchResultItem::Session(session)) => self.choose_search_session(&session),
            Some(SearchResultItem::Hit(hit)) => {
                self.close_find();
                self.open_hit(&hit, tx);
            }
            None => {}
        }
    }

    pub fn choose_search_session(&mut self, entry: &Session) {
        self.close_find();
        self.close_navigation();
        self.open(Action::Open(entry.clone()));
    }

    pub fn clear_find(&mut self) {
        self.clear_search();
        self.find_active = 0;
        self.find_focus = true;
    }

    pub fn poll_find(&mut self, seconds: f64, tx: &mut Tx) -> bool {
        let mut active = false;
        if let Some(opener) = self.find_restore.take() {
            if !self.find_open {
                tx.focus(opener, false);
            }
            active = true;
        }
        if self.find_focus {
            if self.find_open {
                tx.focus("sfind", true);
            }
            self.find_focus = false;
            active = true;
        }
        if !self.find_open {
            self.find_search_due = None;
            return active;
        }
        if let Some(due) = self.find_search_due {
            if seconds >= due {
                active = true;
                self.find_search_due = None;
                let query = self.search.text.trim().to_owned();
                if query.is_empty() {
                    self.clear_search_results();
                } else if !self.search_term_is_current() {
                    self.search_sessions();
                }
            } else {
                tx.wake_after(std::time::Duration::from_secs_f64(
                    (due - seconds).max(0.016),
                ));
            }
        }
        active |= self.searching;
        active
    }

    fn clear_search_results(&mut self) {
        self.hits.clear();
        self.searched_term.clear();
        self.searching = false;
        self.search_truncated = false;
    }

    /// The demo answers a search with the one hit its transcript holds, so a
    /// reader can see what a match opens.
    fn demo_search(&mut self, query: &str) {
        let said = "Review the release checks and flag anything that could block the build.";
        self.hits = if said.to_lowercase().contains(&query.to_lowercase()) {
            vec![SearchHit {
                session_id: "demo:checks".into(),
                text: said.into(),
                message_index: Some(0),
                role: Some("user".into()),
            }]
        } else {
            Vec::new()
        };
        self.searched_term = query.to_owned();
        self.searching = false;
        self.search_truncated = false;
    }

    pub fn clear_search(&mut self) {
        self.search = TextEdit::new("");
        self.clear_search_results();
    }

    /// Whether the messages on hand answer the term in the field. A term
    /// that has not been searched yet has no answer.
    pub fn search_term_is_current(&self) -> bool {
        self.searched_term == self.search.text.trim()
    }

    /// The conversations a term found: those whose name or last words carry
    /// it, and those with a message that carries it. The web client's search
    /// draws the same two kinds of match.
    pub fn search_matches(&self) -> Vec<SearchMatch<'_>> {
        let term = self.search.text.trim().to_lowercase();
        let current = self.search_term_is_current();
        let mut found = Vec::new();
        for entry in &self.sessions {
            let hits: Vec<&SearchHit> = if current {
                self.hits
                    .iter()
                    .filter(|hit| hit.session_id == entry.id)
                    .collect()
            } else {
                Vec::new()
            };
            let named = !term.is_empty()
                && (entry.label().to_lowercase().contains(&term)
                    || entry.preview.to_lowercase().contains(&term));
            if !named && hits.is_empty() {
                continue;
            }
            found.push(SearchMatch {
                session: entry,
                hits,
                local: named,
            });
        }
        found
    }
}
