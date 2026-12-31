//! Update handling that keeps action results and workspace copy in step with
//! the shared catalogue.

use super::*;

/// What a refused upgrade says: the sentence the catalogue carries for the
/// reason the server gave, or the server's own words when it gave none.
fn upgrade_refusal_text(reason: Option<&str>, detail: String) -> String {
    let key = match reason {
        Some("unsupervised") => "gui.upg.why.unsupervised",
        Some("not_serving") => "gui.upg.why.not_serving",
        Some("editable") => "gui.upg.why.editable",
        _ => return detail,
    };
    crate::i18n::shared(key).unwrap_or(detail)
}
/// A token count as the web client prints it: one decimal of thousands.
pub fn fmt_tokens(tokens: u64) -> String {
    if tokens >= 1000 {
        format!("{:.1}k", tokens as f64 / 1000.0)
    } else {
        tokens.to_string()
    }
}

impl State {
    pub(super) fn apply_copy(&mut self, update: Update, _tx: &mut Tx) {
        match update {
            Update::Archived { session } => {
                let title = self.session_title(&session);
                self.forget_session(&session);
                self.sessions.retain(|entry| entry.id != session);
                self.rail_menu = None;
                let notice = crate::i18n::shared_fill("gui.sess.archived", &[("title", &title)]);
                self.notify_with_action(&notice, NoticeAction::RestoreArchived(session));
            }
            Update::Branched {
                child,
                title,
                messages,
            } => match child {
                Some(child) => {
                    let name = title.unwrap_or_else(|| {
                        crate::i18n::shared("gui.sess.branch_title")
                            .unwrap_or_else(|| "Branched session".into())
                    });
                    let preview = crate::i18n::shared("gui.sess.branched")
                        .unwrap_or_else(|| "Branched from the current session".into());
                    let row = Session {
                        id: child.clone(),
                        title: name,
                        preview,
                        running: false,
                        pinned: false,
                        source: String::new(),
                        updated_at: self.clock_s,
                        message_count: messages,
                        workdir: self
                            .selected
                            .as_ref()
                            .and_then(|session| session.workdir.clone()),
                        imported: None,
                    };
                    if !self.sessions.iter().any(|session| session.id == child) {
                        self.sessions.insert(0, row.clone());
                    }
                    let notice = crate::i18n::shared_fill(
                        "gui.sess.branched_n",
                        &[("n", &messages.to_string())],
                    );
                    self.notify(&notice);
                    self.open(Action::Open(row));
                    self.dispatch(Action::Refresh);
                }
                None => {
                    let notice =
                        crate::i18n::shared("gui.sess.branch_empty").unwrap_or_else(|| {
                            "This session has no content yet, so it cannot be branched".into()
                        });
                    self.notify(&notice);
                }
            },
            Update::Deleted {
                session,
                deleted,
                still_on_disk,
            } => {
                let title = self.session_title(&session);
                let removed = !still_on_disk;
                if deleted.as_deref() != Some(session.as_str()) && !removed {
                    let kept = crate::i18n::shared("gui.sess.delete_kept")
                        .unwrap_or_else(|| "The session file is still on disk".into());
                    let notice = crate::i18n::shared_fill(
                        "gui.sess.delete_failed",
                        &[("title", &title), ("err", &kept)],
                    );
                    self.notify(&notice);
                    return;
                }
                let deleting_owner = self.draft_owner.as_deref() == Some(session.as_str());
                self.forget_session(&session);
                self.drop_draft_text(&session);
                self.attachment_trays.remove(&session);
                if deleting_owner {
                    self.composer = TextEdit::new("");
                    self.attachments.clear();
                    self.draft_owner = None;
                }
                self.queues.remove(&session);
                self.sessions.retain(|entry| entry.id != session);
                self.hits.retain(|hit| hit.session_id != session);
                if self
                    .selected
                    .as_ref()
                    .is_some_and(|entry| entry.id == session)
                {
                    self.selected = None;
                    self.confirm = None;
                    self.entries.clear();
                    self.reset_transcript();
                    self.approvals
                        .retain(|_, request| request.conversation_id.is_some());
                    self.task_rows.clear();
                    self.reset_dag();
                    self.task_epoch += 1;
                    self.live = None;
                    self.running = false;
                    self.turn = None;
                    self.revision += 1;
                }
                let notice = if deleted.as_deref() == Some(session.as_str()) {
                    crate::i18n::shared_fill("gui.sess.deleted_x", &[("title", &title)])
                } else {
                    crate::i18n::shared_fill("gui.sess.delete_absent", &[("title", &title)])
                };
                self.notify(&notice);
            }
            Update::Cleared { session } => {
                let cleared =
                    crate::i18n::shared("gui.sess.cleared").unwrap_or_else(|| "Cleared".into());
                if let Some(entry) = self.sessions.iter_mut().find(|entry| entry.id == session) {
                    entry.preview = cleared.clone();
                }
                if self
                    .selected
                    .as_ref()
                    .is_some_and(|entry| entry.id == session)
                {
                    self.entries.clear();
                    self.reset_transcript();
                    self.approvals.clear();
                    self.live = None;
                    self.revision += 1;
                    self.composer_status = Some(cleared);
                }
                self.slash_busy = false;
            }
            Update::Compressed {
                session,
                removed,
                before_tokens,
                after_tokens,
                noop,
                ..
            } => {
                if self
                    .selected
                    .as_ref()
                    .is_some_and(|entry| entry.id == session)
                {
                    let message = if noop || removed == 0 {
                        crate::i18n::shared("gui.compress.noop")
                            .unwrap_or_else(|| "Nothing to compact yet".into())
                    } else {
                        let before = fmt_tokens(before_tokens);
                        let after = fmt_tokens(after_tokens);
                        crate::i18n::shared_fill(
                            "gui.compress.done",
                            &[
                                ("n", &removed.to_string()),
                                ("before", &before),
                                ("after", &after),
                            ],
                        )
                    };
                    self.composer_status = Some(message);
                }
                self.slash_busy = false;
            }
            Update::Cron(jobs) => {
                if let Some(selected) = &self.cron_selected
                    && !jobs.iter().any(|job| &job.id == selected)
                {
                    self.cron_selected = None;
                }
                self.cron = Some(jobs);
                self.cron_busy = false;
                self.cron_running = false;
            }
            Update::CronSaved(saved) => {
                self.cron_busy = false;
                self.cron_running = false;
                self.cron_error = None;
                self.cron_status = None;
                self.cron_selected = Some(saved.job.id.clone());
                self.set_cron_edit(&saved.job);
                match saved.outcome.as_str() {
                    "created" => {
                        let name = saved.job.name.clone();
                        let notice =
                            crate::i18n::shared_fill("gui.job.saved_x", &[("name", &name)]);
                        self.notify_with_action(
                            &notice,
                            NoticeAction::RunCron(saved.job.id.clone()),
                        );
                    }
                    "updated" => {
                        let notice =
                            crate::i18n::shared("gui.cron.saved").unwrap_or_else(|| "Saved".into());
                        self.notify(&notice);
                    }
                    _ => {
                        let notice = crate::i18n::shared("gui.cron.existing_kept")
                            .unwrap_or_else(|| {
                                "No new job created - an existing one already carries this message; its schedule was kept".into()
                            });
                        self.notify(&notice);
                    }
                }
            }
            Update::ModelLoadFailed | Update::ModelsFailed => {
                self.model_busy = false;
                self.model_failed = matches!(update, Update::ModelLoadFailed);
                self.models_failed = matches!(update, Update::ModelsFailed);
                let notice = crate::i18n::shared("gui.model.provider_catalogue_failed")
                    .unwrap_or_else(|| {
                        "Could not load the model list. Click the model to retry.".into()
                    });
                self.notify(&notice);
            }
            Update::UpgradeInfo { message, to } => {
                self.save_upgrade_mark(Some(&to));
                self.upgrade_status = None;
                if let Some(card) = self.upgrade_card.as_mut() {
                    card.text = message;
                    card.progress = None;
                }
                if self.upgrade_started_at.is_none() {
                    self.upgrade_started_at = Some(self.clock_s);
                }
            }
            Update::UpgradeProgress {
                text,
                progress,
                moved,
            } => {
                if let Some(card) = self.upgrade_card.as_mut()
                    && card.failure.is_none()
                {
                    card.text = text;
                    card.progress = progress.map(|value| value.clamp(0.0, 1.0));
                }
                if moved {
                    self.upgrade_started_at = Some(self.clock_s);
                }
            }
            Update::UpgradeStopped { text, detail } => {
                self.upgrade_busy = false;
                self.upgrade_started_at = None;
                self.upgrade_status = None;
                self.clear_upgrade_mark();
                let mut card = self.upgrade_card.take().unwrap_or_default();
                card.text = text;
                card.progress = None;
                card.failure = Some(UpgradeFailure {
                    detail,
                    command: Some(DEFAULT_UPGRADE_COMMAND.into()),
                });
                self.upgrade_card = Some(card);
            }
            Update::UpgradeDone => {
                self.upgrade_busy = false;
                self.upgrade_started_at = None;
                self.upgrade_status = None;
                self.clear_upgrade_mark();
                self.upgrade_card = None;
                #[cfg(target_arch = "wasm32")]
                if let Some(window) = web_sys::window() {
                    let _ = window.location().reload();
                }
            }
            Update::UpgradeFailed {
                reason,
                detail,
                command,
            } => {
                self.upgrade_busy = false;
                self.upgrade_started_at = None;
                self.upgrade_status = None;
                self.clear_upgrade_mark();
                let detail = upgrade_refusal_text(reason.as_deref(), detail);
                let mut card = self.upgrade_card.take().unwrap_or_default();
                card.text = crate::i18n::shared("gui.upg.failed")
                    .unwrap_or_else(|| "The upgrade did not finish".into());
                card.progress = None;
                card.failure = Some(UpgradeFailure { detail, command });
                self.upgrade_card = Some(card);
            }
            Update::AttachmentFailed { name, message } => {
                self.attachments
                    .retain(|attachment| !(attachment.uploading && attachment.name == name));
                let title = crate::i18n::shared_fill("gui.att.fail", &[("name", &name)]);
                self.attach_status = Some(crate::i18n::fill(
                    "{a}: {b}",
                    &[("a", &title), ("b", &message)],
                ));
            }
            Update::TemplatesNotice(message) => {
                self.templates_status = Some(message);
                self.templates_busy = false;
                self.template_pages_busy = false;
            }
            Update::WorkspaceFile { request, reply } => {
                if request != self.workspace_read_id {
                    return;
                }
                self.workspace_busy = false;
                if let Some(reply) = reply
                    && let Some(path) = self.workspace_read_path.take()
                {
                    self.workspace_read_error = None;
                    self.show_workspace_text(path, reply.content, reply.truncated);
                }
            }
            Update::WorkspaceImage { path, image } => {
                let drawn = image.is_some();
                self.workspace_image = Some(path);
                self.workspace_picture = image;
                self.workspace_busy = false;
                self.workspace_status = if drawn {
                    None
                } else {
                    Some(
                        crate::i18n::shared("gui.ws.img_broken")
                            .unwrap_or_else(|| "This picture could not be drawn here.".into()),
                    )
                };
            }
            Update::RenameFailed(detail) => {
                let notice =
                    crate::i18n::shared_fill("gui.sess.rename_failed", &[("detail", &detail)]);
                self.notify(&notice);
            }
            Update::PinFailed {
                session,
                pinned,
                detail,
            } => {
                if self
                    .pin_pending
                    .as_ref()
                    .is_some_and(|(id, _)| id == &session)
                {
                    self.pin_pending = None;
                }
                self.set_session_pinned(&session, !pinned);
                let notice =
                    crate::i18n::shared_fill("gui.sess.pin_failed", &[("detail", &detail)]);
                self.notify(&notice);
            }
            Update::ArchiveFailed(detail) => {
                let notice =
                    crate::i18n::shared_fill("gui.sess.archive_failed", &[("detail", &detail)]);
                self.notify(&notice);
            }
            Update::RestoreFailed(detail) => {
                let notice =
                    crate::i18n::shared_fill("gui.sess.restore_failed", &[("detail", &detail)]);
                self.notify(&notice);
            }
            Update::DeleteFailed { session, detail } => {
                let title = self.session_title(&session);
                let notice = crate::i18n::shared_fill(
                    "gui.sess.delete_failed",
                    &[("title", &title), ("err", &detail)],
                );
                self.notify(&notice);
            }
            Update::BranchFailed(detail) => {
                let notice =
                    crate::i18n::shared_fill("gui.op.branch_failed", &[("detail", &detail)]);
                self.notify(&notice);
            }
            Update::ClearFailed { session, detail } => {
                self.slash_busy = false;
                let current = self
                    .selected
                    .as_ref()
                    .is_some_and(|entry| entry.id == session);
                if current {
                    let head = crate::i18n::shared("gui.clear_title")
                        .unwrap_or_else(|| "Clear session".into());
                    self.composer_status = Some(crate::i18n::fill(
                        "{a}: {b}",
                        &[("a", &head), ("b", &detail)],
                    ));
                } else {
                    let title = self.session_title(&session);
                    let notice = crate::i18n::shared_fill(
                        "gui.sess.clear_failed",
                        &[("title", &title), ("detail", &detail)],
                    );
                    self.notify(&notice);
                }
            }
            Update::CompressFailed { session, detail } => {
                self.slash_busy = false;
                let current = self
                    .selected
                    .as_ref()
                    .is_some_and(|entry| entry.id == session);
                if current {
                    self.composer_status = Some(crate::i18n::shared_fill(
                        "gui.compress.fail",
                        &[("err", &detail)],
                    ));
                } else {
                    let title = self.session_title(&session);
                    let notice = crate::i18n::shared_fill(
                        "gui.sess.compress_failed",
                        &[("title", &title), ("detail", &detail)],
                    );
                    self.notify(&notice);
                }
            }
            Update::Restored { id: _ } => {
                self.dispatch(Action::Refresh);
            }
            Update::ActionError { key, detail } => {
                if key == "gui.op.lang_failed" {
                    self.general_busy = false;
                } else {
                    self.cron_busy = false;
                    self.cron_running = false;
                }
                let notice = crate::i18n::shared_fill(key, &[("detail", &detail)]);
                self.notify(&notice);
            }
            Update::OperationFailed(detail) => {
                self.archive_busy = false;
                self.archive_status = None;
                self.ext_busy = false;
                self.ext_packages_busy = false;
                self.skill_detail_busy = false;
                self.skill_uninstall_busy = false;
                self.hub_install_busy = false;
                self.hub_remove_busy = false;
                self.project_busy = false;
                let notice = crate::i18n::shared_fill("gui.plug.op_failed", &[("err", &detail)]);
                self.notify(&notice);
            }
            Update::OpenFailed(detail) => {
                self.opening = false;
                let notice = crate::i18n::shared_fill("gui.op.open_failed", &[("detail", &detail)]);
                self.notify(&notice);
            }
            Update::ModelSwitchFailed(detail) => {
                self.model_busy = false;
                let notice =
                    crate::i18n::shared_fill("gui.op.switch_failed", &[("detail", &detail)]);
                self.notify(&notice);
            }
            Update::SendFailed { session, detail } => {
                self.sending = false;
                let current = self
                    .selected
                    .as_ref()
                    .is_some_and(|entry| entry.id == session);
                let title =
                    crate::i18n::shared("gui.err.send").unwrap_or_else(|| "Send failed".into());
                let detail = if detail == "not connected" {
                    crate::i18n::shared("gui.err.disconnected").unwrap_or_else(|| {
                        "The connection dropped; it will retry once reconnected.".into()
                    })
                } else {
                    detail
                };
                if current {
                    self.note_transcript(&title, &detail);
                }
            }
            Update::InjectFailed {
                session,
                text,
                move_on,
                detail,
            } => {
                self.sending = false;
                self.queues
                    .entry(session)
                    .or_default()
                    .push(QueuedMessage { text, move_on });
                let offline = detail == "not connected";
                let title = if offline {
                    crate::i18n::shared("gui.err.queued_offline").unwrap_or_else(|| {
                        "The connection dropped; the message is queued and will be sent".into()
                    })
                } else {
                    crate::i18n::shared("gui.err.queued")
                        .unwrap_or_else(|| "Kept in the queue; it will be sent".into())
                };
                let detail = if offline { String::new() } else { detail };
                self.note_transcript(&title, &detail);
            }
            Update::PluginToast(message) => {
                self.ext_busy = false;
                self.ext_packages_busy = false;
                self.skill_detail_busy = false;
                self.skill_uninstall_busy = false;
                self.hub_install_busy = false;
                self.hub_remove_busy = false;
                self.project_busy = false;
                self.notify(&message);
            }
            Update::Toast(message) => self.notify(&message),
            Update::CronToggled { id, enabled } => {
                self.cron_busy = false;
                let name = self.cron_job_name(&id);
                let key = if enabled {
                    "gui.cron.resumed_x"
                } else {
                    "gui.cron.paused_x"
                };
                let notice = crate::i18n::shared_fill(key, &[("name", &name)]);
                self.notify(&notice);
            }
            Update::CronTriggered { id } => {
                self.cron_busy = false;
                self.cron_running = false;
                let name = self.cron_job_name(&id);
                let notice = crate::i18n::shared_fill("gui.cron.triggered_x", &[("name", &name)]);
                self.notify(&notice);
            }
            Update::CronDeleted { id } => {
                self.cron_busy = false;
                self.cron_running = false;
                let name = self.cron_job_name(&id);
                self.cron_selected = None;
                self.cron_edit = None;
                self.cron_status = None;
                let notice = crate::i18n::shared_fill("gui.cron.deleted_x", &[("name", &name)]);
                self.notify(&notice);
            }
            Update::UpgradeBusy => {
                self.upgrade_busy = false;
                self.upgrade_started_at = None;
                self.clear_upgrade_mark();
                self.upgrade_card = None;
                let body =
                    crate::i18n::shared("gui.upg.why.busy").unwrap_or_else(|| {
                        "Raven is still working on a turn, a sub-agent or a question waiting for an answer, possibly in an IM channel. Upgrading restarts Raven and would cut that off, so let it finish first.".into()
                    });
                self.ask_upgrade_notice(body);
            }
            Update::TemplateFailed {
                name,
                attachment_name,
                message,
            } => {
                self.attachments.retain(|attachment| {
                    !(attachment.uploading && attachment.name == attachment_name)
                });
                let label = self
                    .templates
                    .as_ref()
                    .and_then(|rows| rows.iter().find(|template| template.name == name))
                    .map(|template| {
                        if template.label.trim().is_empty() {
                            template.name.clone()
                        } else {
                            template.label.clone()
                        }
                    })
                    .unwrap_or(name);
                let fail = crate::i18n::shared_fill("gui.tpl.fail", &[("name", &label)]);
                self.composer_status = Some(crate::i18n::fill(
                    "{a}: {b}",
                    &[("a", &fail), ("b", &message)],
                ));
            }
            Update::WorkspaceFileFailed { request, message } => {
                if request != self.workspace_read_id {
                    return;
                }
                self.workspace_busy = false;
                self.workspace_read_error = Some(message);
            }
            _ => {}
        }
    }
    /// Say what an action did, and offer the way back from it.
    pub fn notify_with_action(&mut self, text: &str, action: NoticeAction) {
        self.push_notice(text, Some(action));
    }
    pub(crate) fn push_notice(&mut self, text: &str, action: Option<NoticeAction>) {
        self.notice_id += 1;
        self.notices.push(ActionNotice {
            id: self.notice_id,
            text: text.to_owned(),
            at: self.clock_s,
            action,
        });
        if self.notices.len() > 4 {
            self.notices.remove(0);
        }
    }
    /// The name a session is known by in a message about it: its title, or
    /// its key when it carries no title.
    pub(crate) fn session_title(&self, id: &str) -> String {
        self.sessions
            .iter()
            .find(|session| session.id == id)
            .or_else(|| self.selected.as_ref().filter(|session| session.id == id))
            .map(|session| {
                if session.title.trim().is_empty() {
                    id.to_owned()
                } else {
                    session.title.clone()
                }
            })
            .unwrap_or_else(|| id.to_owned())
    }
    pub(crate) fn cron_job_name(&self, id: &str) -> String {
        self.cron
            .as_ref()
            .and_then(|jobs| jobs.iter().find(|job| job.id == id))
            .map(|job| job.name.clone())
            .filter(|name| !name.trim().is_empty())
            .unwrap_or_else(|| id.to_owned())
    }
    /// A quiet note in the transcript: something the page itself has to say
    /// in the conversation it belongs to.
    pub fn note_transcript(&mut self, title: &str, detail: &str) {
        self.revision += 1;
        self.entries.push(Entry {
            id: self.revision,
            role: Role::Notice,
            text: title.to_owned(),
            tool: None,
            delivery: None,
            artifact: None,
            runtime: None,
            notice: Some(Notice {
                kind: "local".into(),
                detail: detail.to_owned(),
            }),
            fold: None,
            when: None,
            think_live: false,
            think_started: 0.0,
            think_ms: None,
            mid_turn: false,
        });
    }
    /// Take an archived conversation back out of the archive, from the
    /// notice the archive said.
    pub fn unarchive_session(&mut self, id: &str) {
        self.dispatch(Action::UnarchiveSession { id: id.to_owned() });
    }
    /// Put a link on the reader's clipboard and say it is there.
    pub fn copy_url(&mut self, url: &str, tx: &mut Tx) {
        tx.copy_then(
            url.to_owned(),
            |s: &mut State, res: Result<(), rune::CopyError>, _tx: &mut Tx| {
                if res.is_ok() {
                    let text = crate::i18n::shared("gui.ws.copied_url")
                        .unwrap_or_else(|| "Link copied".into());
                    s.notify(&text);
                }
            },
        );
    }
    /// Hand a file to the host's default application again, forgetting the
    /// one the reader had picked for its kind.
    pub fn open_file_default(&mut self, path: String) {
        self.open_with_menu = false;
        self.forget_app(&path);
        self.dispatch(Action::OpenFile { path, app: None });
    }
    pub(crate) fn forget_app(&mut self, path: &str) {
        let extension = path_extension(path);
        if extension.is_empty() {
            return;
        }
        if self.open_with_choice.remove(&extension).is_some() {
            self.save_open_with_pref();
        }
    }
    /// Run one schedule now, the way the notice a save raises offers.
    pub fn run_cron_id(&mut self, id: &str) {
        if self.cron_busy {
            return;
        }
        self.cron_status = None;
        self.cron_running = true;
        self.cron_busy = self.dispatch(Action::RunCron { id: id.to_owned() });
        if !self.cron_busy {
            self.cron_running = false;
        }
    }
}
