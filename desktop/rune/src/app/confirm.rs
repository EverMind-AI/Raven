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

/// What the yes button reads as: a loss, going ahead, or a single notice.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ConfirmTone {
    Danger,
    Primary,
    Notice,
}

/// What a global confirmation's answer runs.
#[derive(Clone, Debug, PartialEq)]
pub enum AppConfirmAction {
    DeleteSession(String),
    DeleteArchive(String),
    DeleteCron(String),
    Upgrade,
    Notice,
    CloseExport { flow: String },
    ImportAgain,
    ImportOpenExisting,
    ImportForget,
    MigrateAgent(AgentUpgrade),
    RemoveAgent(String),
}

/// The shared confirmation sheet: a question, its body, the yes label and an
/// optional second way ahead.
#[derive(Clone, Debug)]
pub struct AppConfirm {
    pub title: String,
    pub body: String,
    pub label: String,
    pub tone: ConfirmTone,
    pub action: AppConfirmAction,
    pub alt: Option<(String, AppConfirmAction)>,
    pub cancel: Option<AppConfirmAction>,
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
        self.ask_app_confirm_full(title, body, label, action, ConfirmTone::Danger, None, None);
    }

    #[allow(clippy::too_many_arguments)]
    pub fn ask_app_confirm_full(
        &mut self,
        title: String,
        body: String,
        label: String,
        action: AppConfirmAction,
        tone: ConfirmTone,
        alt: Option<(String, AppConfirmAction)>,
        cancel: Option<AppConfirmAction>,
    ) {
        self.app_confirm = Some(AppConfirm {
            title,
            body,
            label,
            tone,
            action,
            alt,
            cancel,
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
        self.ask_app_confirm_full(
            title,
            body,
            label,
            AppConfirmAction::Upgrade,
            ConfirmTone::Primary,
            None,
            None,
        );
    }

    pub fn explain_page_behind(&mut self) {
        let title = shared_word("gui.update.behind_title", "Rebuild the page");
        let body = shared_word(
            "gui.update.behind_body",
            "ui-web/src, i18n/messages.json or ui-shared changed after dist/index.html was built, so this page is older than the code it runs on. In the repository root run make build-ui, then reload this page.",
        );
        let label = shared_word("gui.close", "Close");
        self.ask_app_confirm_full(
            title,
            body,
            label,
            AppConfirmAction::Notice,
            ConfirmTone::Notice,
            None,
            None,
        );
    }

    pub fn ask_upgrade_notice(&mut self, body: String) {
        let title = shared_word("gui.upg.title", "Upgrade Raven?");
        let label = shared_word("gui.upg.close", "Close");
        self.ask_app_confirm_full(
            title,
            body,
            label,
            AppConfirmAction::Notice,
            ConfirmTone::Notice,
            None,
            None,
        );
    }

    pub fn answer_app_confirm(&mut self, ok: bool) {
        let Some(dialog) = self.app_confirm.take() else {
            return;
        };
        self.app_confirm_focus = false;
        if ok {
            self.run_app_confirm(dialog.action);
        } else if let Some(cancel) = dialog.cancel {
            self.run_app_confirm(cancel);
        }
    }

    pub fn answer_app_confirm_alt(&mut self) {
        let Some(dialog) = self.app_confirm.take() else {
            return;
        };
        self.app_confirm_focus = false;
        if let Some((_, action)) = dialog.alt {
            self.run_app_confirm(action);
        }
    }

    fn run_app_confirm(&mut self, action: AppConfirmAction) {
        match action {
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
            AppConfirmAction::CloseExport { flow } => {
                if self.export_open && self.export_flow == flow {
                    self.close_export();
                }
            }
            AppConfirmAction::ImportAgain => self.import_package_again(),
            AppConfirmAction::ImportOpenExisting => self.open_existing_import(),
            AppConfirmAction::ImportForget => self.dismiss_duplicate(),
            AppConfirmAction::MigrateAgent(upgrade) => {
                let name = upgrade.name.clone();
                self.write_agent_with_retry(
                    &name,
                    Action::MigrateAgent(upgrade.clone()),
                    "Testing.",
                    AgentRetry::Migrate(upgrade),
                );
            }
            AppConfirmAction::RemoveAgent(name) => {
                self.remove_agent_now(&name);
            }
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
