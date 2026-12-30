//! Session rail actions: pins, row menus and renames.

use super::confirm::shared_word;
use super::*;

impl State {
    /// Record the pin the server answered with.
    pub fn set_session_pinned(&mut self, session: &str, pinned: bool) {
        if let Some(entry) = self.sessions.iter_mut().find(|entry| entry.id == session) {
            entry.pinned = pinned;
        }
        if let Some(selected) = self.selected.as_mut().filter(|entry| entry.id == session) {
            selected.pinned = pinned;
        }
    }

    /// Pin or unpin one conversation. The flag lives with the session, so it
    /// outlives the window and every client reading the same pool sees it.
    pub fn toggle_session_pin(&mut self, id: &str) {
        let Some(entry) = self.sessions.iter().find(|entry| entry.id == id) else {
            return;
        };
        let pinned = !entry.pinned;
        let demo = self.connection == Connection::Demo;
        self.set_session_pinned(id, pinned);
        let key = if pinned {
            "gui.pinned_ok"
        } else {
            "gui.unpinned_ok"
        };
        let fallback = if pinned { "Pinned" } else { "Unpinned" };
        self.notify(&shared_word(key, fallback));
        let dispatched = self.dispatch(Action::PinSession {
            session: id.to_owned(),
            pinned,
        });
        if dispatched {
            self.pin_pending = Some((id.to_owned(), pinned));
        } else if !demo {
            self.set_session_pinned(id, !pinned);
        }
    }

    /// Open or close a conversation's own menu in the rail.
    pub fn toggle_row_menu(&mut self, id: &str) {
        if self.rail_menu.as_deref() == Some(id) {
            self.rail_menu = None;
        } else {
            self.rail_menu = Some(id.to_owned());
        }
        self.rail_edit = None;
    }

    pub fn close_rail_menu(&mut self) {
        self.rail_menu = None;
    }

    /// Rename a conversation from its row's menu: an imported row edits in
    /// place, and a live one becomes the open conversation first.
    pub fn row_menu_rename(&mut self, id: &str, tx: &mut Tx) {
        let Some(entry) = self.sessions.iter().find(|entry| entry.id == id).cloned() else {
            return;
        };
        self.rail_menu = None;
        if entry.origin() == SessionOrigin::Imported {
            self.begin_row_rename(id);
            tx.focus(format!("session-rename-{id}"), true);
            return;
        }
        if self
            .selected
            .as_ref()
            .is_some_and(|current| current.id == id)
            && self.draft.is_none()
        {
            self.begin_rename();
            tx.focus("title-rename", true);
            return;
        }
        self.rename_after_open = Some(id.to_owned());
        self.open(Action::Open(entry));
        if self.connection == Connection::Demo
            && self
                .selected
                .as_ref()
                .is_some_and(|current| current.id == id)
        {
            self.rename_after_open = None;
            self.begin_rename();
            tx.focus("title-rename", true);
        }
    }

    /// Put a row into its own rename editor.
    pub fn begin_row_rename(&mut self, id: &str) {
        let Some(entry) = self.sessions.iter().find(|entry| entry.id == id) else {
            return;
        };
        self.rail_edit_text = TextEdit::new(entry.label());
        self.rail_edit = Some(id.to_owned());
        self.rail_menu = None;
    }

    pub fn commit_row_rename(&mut self) {
        let Some(id) = self.rail_edit.clone() else {
            return;
        };
        let title = self.rail_edit_text.text.trim().to_owned();
        self.rail_edit = None;
        if title.is_empty() {
            return;
        }
        self.dispatch(Action::Rename { session: id, title });
    }

    pub fn cancel_row_rename(&mut self) {
        self.rail_edit = None;
    }
}
