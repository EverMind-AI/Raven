//! The shared confirmation sheet and the deletes it answers.

use super::*;

pub(super) fn shared_word(key: &str, fallback: &str) -> String {
    crate::i18n::shared(key).unwrap_or_else(|| fallback.to_owned())
}

pub(super) fn shared_fill(key: &str, fallback: &str, args: &[(&str, &str)]) -> String {
    if crate::i18n::shared(key).is_none() {
        return fallback.to_owned();
    }
    crate::i18n::shared_fill(key, args)
}

/// What a global confirmation's yes answer runs.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum AppConfirmAction {
    DeleteSession(String),
    DeleteArchive(String),
    DeleteCron(String),
    Upgrade,
    Notice,
}

/// What the confirmation's button says about the consequence.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ConfirmTone {
    Danger,
    Primary,
    Notice,
}

/// The shared confirmation sheet: a question, its body and the yes label.
#[derive(Clone, Debug)]
pub struct AppConfirm {
    pub title: String,
    pub body: String,
    pub label: String,
    pub tone: ConfirmTone,
    pub action: AppConfirmAction,
}

impl State {
    /// Ask before a row's conversation is deleted, in the shared sheet.
    pub fn ask_row_delete(&mut self, id: &str) {
        let Some(entry) = self.sessions.iter().find(|entry| entry.id == id) else {
            return;
        };
        let title = shared_word("gui.sess.delete_title", "Delete session");
        let body = shared_fill(
            "gui.sess.delete_body",
            "\"{title}\" will be deleted from disk. There is no undo.",
            &[("title", &entry.label())],
        );
        let label = shared_word("gui.sess.delete", "Delete");
        self.rail_menu = None;
        self.ask_app_confirm(
            title,
            body,
            label,
            AppConfirmAction::DeleteSession(id.to_owned()),
        );
    }

    pub fn ask_app_confirm(
        &mut self,
        title: String,
        body: String,
        label: String,
        action: AppConfirmAction,
    ) {
        self.ask_app_confirm_tone(title, body, label, ConfirmTone::Danger, action);
    }

    pub fn ask_app_confirm_tone(
        &mut self,
        title: String,
        body: String,
        label: String,
        tone: ConfirmTone,
        action: AppConfirmAction,
    ) {
        self.app_confirm = Some(AppConfirm {
            title,
            body,
            label,
            tone,
            action,
        });
        self.app_confirm_focus = true;
    }

    pub fn ask_upgrade_confirm(&mut self) {
        let title = shared_word("gui.upg.title", "Upgrade Raven?");
        let from = format!(
            "v{}",
            self.version
                .as_ref()
                .map(|(raven, _, _)| raven.trim())
                .filter(|version| !version.is_empty())
                .unwrap_or("?")
        );
        let to = format!("v{}", self.upgrade_latest().unwrap_or("?"));
        let body = shared_fill(
            "gui.upg.body",
            "{from} to {to}. The Raven service restarts.",
            &[("from", &from), ("to", &to)],
        );
        let label = shared_word("gui.upg.go", "Upgrade");
        self.ask_app_confirm_tone(
            title,
            body,
            label,
            ConfirmTone::Primary,
            AppConfirmAction::Upgrade,
        );
    }

    pub fn ask_upgrade_notice(&mut self, body: String) {
        let title = shared_word("gui.upg.title", "Upgrade Raven?");
        let label = shared_word("gui.upg.close", "Close");
        self.ask_app_confirm_tone(
            title,
            body,
            label,
            ConfirmTone::Notice,
            AppConfirmAction::Notice,
        );
    }

    pub fn answer_app_confirm(&mut self, ok: bool) {
        let Some(dialog) = self.app_confirm.take() else {
            return;
        };
        self.app_confirm_focus = false;
        if !ok {
            return;
        }
        match dialog.action {
            AppConfirmAction::DeleteSession(id) => {
                self.dispatch(Action::Delete { session: id });
            }
            AppConfirmAction::DeleteArchive(id) => {
                if self.archive_busy {
                    return;
                }
                self.archive_status = Some("Deleting session...".into());
                self.archive_busy = self.dispatch(Action::DeleteArchived { id });
            }
            AppConfirmAction::DeleteCron(id) => {
                if self.cron_busy {
                    return;
                }
                self.cron_status = None;
                self.cron_busy = self.dispatch(Action::DeleteCron { id });
            }
            AppConfirmAction::Upgrade => self.confirm_upgrade_request(),
            AppConfirmAction::Notice => {}
        }
    }

    pub fn poll_confirm(&mut self, tx: &mut Tx) -> bool {
        if self.app_confirm_focus {
            self.app_confirm_focus = false;
            if let Some(dialog) = &self.app_confirm {
                let focus = if dialog.tone == ConfirmTone::Notice {
                    "confirm-sheet-ok"
                } else {
                    "confirm-sheet-cancel"
                };
                tx.focus(focus, true);
                return true;
            }
        }
        false
    }

    pub fn ask_delete_cron(&mut self) {
        if self.cron_busy {
            return;
        }
        let Some(job) = self.selected_cron() else {
            return;
        };
        let id = job.id.clone();
        let name = job.name.clone();
        let title = shared_word("gui.cron.delete_title", "Delete schedule");
        let body = shared_fill(
            "gui.cron.delete_body",
            "After deleting \"{name}\" it stops triggering. Sessions it already produced are kept.",
            &[("name", &name)],
        );
        let label = shared_word("gui.cron.delete", "Delete");
        self.ask_app_confirm(title, body, label, AppConfirmAction::DeleteCron(id));
    }

    pub fn ask_delete_archive(&mut self, id: &str) {
        let title = self
            .archive
            .as_ref()
            .and_then(|sessions| sessions.iter().find(|session| session.id == id))
            .map(|session| session.display_title().to_owned())
            .unwrap_or_else(|| id.to_owned());
        let heading = shared_fill(
            "gui.settings.archive.delete_title",
            "Delete {title}?",
            &[("title", &title)],
        );
        let body = shared_word(
            "gui.settings.archive.delete_body",
            "The transcript is removed from disk. This cannot be undone.",
        );
        let label = shared_word("gui.settings.archive.delete", "Delete");
        self.ask_app_confirm(
            heading,
            body,
            label,
            AppConfirmAction::DeleteArchive(id.to_owned()),
        );
    }
}
