//! Open imported session packages and handle duplicate choices from the rail.

use super::*;

pub struct ImportedSession {
    pub session_key: String,
    pub title: String,
    pub duplicate: bool,
}

impl State {
    pub fn pick_imported_package(&mut self) {
        if self.import_upload_name.is_some() || self.import_duplicate.is_some() {
            return;
        }
        let Some(sender) = self.commands.clone() else {
            self.close_rail_more();
            if self.connection != Connection::Demo {
                self.notify("The gateway worker is unavailable.");
            }
            return;
        };
        crate::picker::pick(crate::picker::PickPurpose::Imported, sender);
    }

    pub fn dismiss_duplicate(&mut self) {
        self.import_duplicate = None;
        self.dispatch(Action::ForgetImported);
    }

    pub fn open_existing_import(&mut self) {
        if let Some(session) = self.import_duplicate.take() {
            self.dispatch(Action::ForgetImported);
            self.refresh_imported(session);
        }
    }

    pub fn import_package_again(&mut self) {
        if let Some(session) = self.import_duplicate.take()
            && self.dispatch(Action::ImportAgain)
        {
            self.import_upload_name = Some(session.title);
        }
    }

    pub(super) fn refresh_imported(&mut self, session: ImportedSession) {
        self.import_pending = Some(session);
        if !self.dispatch(Action::Refresh) {
            self.finish_import(false);
        }
    }

    pub(super) fn open_pending_import(&mut self) {
        let Some(pending) = &self.import_pending else {
            return;
        };
        if self.opening {
            self.finish_import(false);
            return;
        }
        if self.can_switch()
            && let Some(row) = self
                .sessions
                .iter()
                .find(|r| r.id == pending.session_key)
                .cloned()
        {
            self.show_conversation();
            self.open(Action::Open(row));
            if self.opening {
                return;
            }
        }
        self.finish_import(false);
    }

    pub(super) fn finish_import_if_opened(&mut self, session: &Session) {
        if self
            .import_pending
            .as_ref()
            .is_some_and(|p| p.session_key == session.id)
        {
            self.finish_import(true);
        }
    }

    pub(super) fn finish_import(&mut self, opened: bool) {
        let Some(session) = self.import_pending.take() else {
            return;
        };
        self.release_import();
        let key = match (session.duplicate, opened) {
            (true, true) => return,
            (true, false) => "gui.imported.open_failed",
            (false, true) => "gui.imported.done",
            (false, false) => "gui.imported.done_unopened",
        };
        self.notify(&crate::i18n::shared_fill(key, &[("title", &session.title)]));
    }

    pub(super) fn release_import(&mut self) {
        self.import_upload_name = None;
        self.close_rail_more();
        self.close_navigation();
    }
}
