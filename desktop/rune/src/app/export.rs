//! Session export and bug report wizard actions.

use super::*;

impl State {
    pub fn open_export(&mut self) {
        self.open_export_flow("export");
    }

    /// Open or close the conversation's menu: the export and the report it
    /// offers, the way the web client's menu sits at the end of the header.
    pub fn toggle_export_menu(&mut self) {
        if self.selected.is_none() || self.reads_imported() {
            return;
        }
        self.export_menu_open = !self.export_menu_open;
    }

    /// Put the conversation's menu away.
    pub fn close_export_menu(&mut self) {
        self.export_menu_open = false;
    }

    /// This flow's pages in order: the picker drops out once the turns have
    /// been listed and there was one turn to give.
    pub fn export_pages(&self) -> Vec<&'static str> {
        let rest: Vec<&'static str> = if self.export_flow == "report" {
            vec!["problem", "decide", "upload"]
        } else {
            vec!["export"]
        };
        if self.export_skipped.iter().any(|page| page == "turns") {
            rest
        } else {
            let mut pages = vec!["turns"];
            pages.extend(rest);
            pages
        }
    }

    pub fn export_job_terminal(&self) -> bool {
        matches!(
            self.export_job_status
                .as_ref()
                .map(|status| status.state.as_str()),
            Some("done" | "failed" | "cancelled")
        )
    }

    pub fn export_report_over(&self) -> bool {
        matches!(
            self.export_report
                .as_ref()
                .map(|report| report.phase.as_str()),
            Some("uploaded" | "failed" | "cancelled")
        )
    }

    /// Something under way that closing the wizard would stop.
    pub fn export_working(&self) -> bool {
        if self.export_flow == "report" {
            self.export_report_starting
                || (self.export_report_id.is_some() && !self.export_report_over())
        } else {
            self.export_starting || (self.export_job.is_some() && !self.export_job_terminal())
        }
    }

    pub fn export_probe_failed_shown(&self) -> bool {
        self.export_probe_failed.is_some()
    }

    /// The receiver did not answer and the reader has not chosen to go on.
    pub fn export_probe_refused(&self) -> bool {
        if self.export_probe_accepted {
            return false;
        }
        self.export_probe_failed.is_some()
            || self
                .export_probe
                .as_ref()
                .is_some_and(|probe| self.export_probe_done && !probe.reachable)
    }

    pub fn export_pickable(&self) -> Vec<String> {
        self.export_turns
            .as_ref()
            .map(|turns| {
                turns
                    .iter()
                    .filter(|turn| !turn.in_progress)
                    .map(|turn| turn.trace_id.clone())
                    .collect()
            })
            .unwrap_or_default()
    }

    /// The select-all box: every pickable turn chosen, some, or none.
    pub fn export_all_state(&self) -> &'static str {
        let ids = self.export_pickable();
        let chosen = ids
            .iter()
            .filter(|id| self.export_selected.contains(id))
            .count();
        if chosen == 0 {
            "none"
        } else if chosen == ids.len() {
            "all"
        } else {
            "some"
        }
    }

    pub fn report_items(&self) -> &[BugReportItem] {
        self.export_report
            .as_ref()
            .and_then(|report| report.items.as_deref())
            .unwrap_or(&[])
    }

    /// Open the export page on the flow the reader chose: the conversation
    /// exported, or a problem with it reported.
    pub fn open_export_flow(&mut self, flow: &str) {
        if self.reads_imported() {
            return;
        }
        let Some(session) = self.selected.as_ref() else {
            return;
        };
        let session_id = session.id.clone();
        let title = session.label();
        self.export_open = true;
        self.rail_more_open = false;
        self.export_menu_open = false;
        self.export_flow = flow.to_owned();
        self.export_step = "turns".into();
        self.export_session = Some(session_id.clone());
        self.export_turns = None;
        self.export_listed = false;
        self.export_selected.clear();
        self.export_invalid.clear();
        self.export_refused.clear();
        self.export_skipped.clear();
        self.export_file_name = TextEdit::new(export_default_name(&title, crate::clock::now()));
        self.export_job = None;
        self.export_job_status = None;
        self.export_job_lost = None;
        self.export_starting = false;
        self.export_report_starting = false;
        self.export_next_poll = 0.0;
        self.export_downloaded_job = None;
        self.export_probe = None;
        self.export_probe_done = false;
        self.export_probe_busy = false;
        self.export_probe_waiting = false;
        self.export_probe_accepted = false;
        self.export_probe_failed = None;
        self.export_acting = false;
        let reporter = self
            .prefs
            .as_ref()
            .and_then(|prefs| prefs.get::<String>(PREFS_EXPORT_REPORTER))
            .unwrap_or_default();
        self.export_description = TextEdit::new("");
        self.export_expected = TextEdit::new("");
        self.export_actual = TextEdit::new("");
        self.export_steps = TextEdit::new("");
        self.export_reporter = TextEdit::new(reporter);
        self.export_severity = "medium".into();
        self.export_severity_open = false;
        self.export_marked.clear();
        self.export_report_id = None;
        self.export_report = None;
        self.export_report_lost = None;
        self.export_choices.clear();
        self.export_acknowledged.clear();
        self.export_focus = None;
        self.export_contexts.clear();
        self.export_context_errors.clear();
        self.export_context_loading.clear();
        self.export_list_page = 0;
        self.export_risk = false;
        self.export_status = None;
        self.export_fault = None;
        let busy = self.dispatch(Action::LoadExportTurns {
            session_key: session_id,
        });
        self.export_busy = busy;
        if flow == "report" {
            self.export_probe_busy = self.dispatch(Action::ProbeBugReport);
        }
    }

    pub fn close_export(&mut self) {
        if let Some(report_id) = self.export_report_id.clone() {
            let _ = self.dispatch(Action::CancelReport { report_id });
        }
        if let Some(job_id) = self.export_job.clone() {
            let state = self
                .export_job_status
                .as_ref()
                .map(|status| status.state.as_str());
            if !matches!(state, Some("done") | Some("failed") | Some("cancelled")) {
                let _ = self.dispatch(Action::CancelExport { job_id });
            }
        }
        self.export_open = false;
        self.export_menu_open = false;
        self.export_busy = false;
        self.export_status = None;
        self.export_fault = None;
        self.export_severity_open = false;
        self.export_starting = false;
        self.export_report_starting = false;
        self.export_probe_busy = false;
        self.export_probe_waiting = false;
        self.export_probe_accepted = false;
        self.export_probe_failed = None;
        self.export_acting = false;
        self.export_job_lost = None;
        self.export_report_lost = None;
        self.export_context_loading.clear();
        self.export_context_errors.clear();
        self.export_invalid.clear();
        self.export_refused.clear();
        self.export_skipped.clear();
        self.export_listed = false;
        self.export_list_page = 0;
    }

    /// The close button and Escape: with work under way the reader is asked
    /// first.
    pub fn dismiss_export(&mut self) {
        if !self.export_open {
            return;
        }
        if !self.export_working() {
            self.close_export();
            return;
        }
        let report = self.export_flow == "report";
        let title_key = if report {
            "gui.export.stop_report_title"
        } else {
            "gui.export.stop_title"
        };
        let body_key = if report {
            "gui.export.stop_report_body"
        } else {
            "gui.export.stop_body"
        };
        let label_key = if report {
            "gui.export.stop_report_label"
        } else {
            "gui.export.stop_label"
        };
        let title = crate::i18n::shared(title_key).unwrap_or_default();
        let body = crate::i18n::shared(body_key).unwrap_or_default();
        let label = crate::i18n::shared(label_key).unwrap_or_default();
        let flow = self.export_flow.clone();
        self.ask_app_confirm(title, body, label, AppConfirmAction::CloseExport { flow });
    }

    pub fn export_refresh_turns(&mut self) {
        if self.export_busy {
            return;
        }
        let Some(session_key) = self.export_session.clone() else {
            return;
        };
        self.export_fault = None;
        self.export_turns = None;
        self.export_busy = self.dispatch(Action::LoadExportTurns { session_key });
    }

    pub fn set_export_flow(&mut self, flow: &str) {
        if self.export_busy || self.export_flow == flow {
            return;
        }
        self.export_flow = flow.to_owned();
        self.export_status = None;
        if flow == "report" && !self.export_probe_done && !self.export_probe_busy {
            self.export_probe_busy = self.dispatch(Action::ProbeBugReport);
        }
    }

    pub fn export_toggle_turn(&mut self, trace_id: &str) {
        let pickable = self.export_turns.as_ref().is_some_and(|turns| {
            turns
                .iter()
                .any(|turn| turn.trace_id == trace_id && !turn.in_progress)
        });
        if !pickable {
            return;
        }
        if let Some(index) = self
            .export_selected
            .iter()
            .position(|entry| entry == trace_id)
        {
            self.export_selected.remove(index);
        } else {
            self.export_selected.push(trace_id.to_owned());
        }
    }

    pub fn export_toggle_all(&mut self) {
        let pickable = self.export_pickable();
        if self.export_all_state() == "all" {
            self.export_selected.clear();
        } else {
            self.export_selected = pickable;
        }
    }

    pub fn set_export_severity(&mut self, severity: &str) {
        self.export_severity = severity.to_owned();
        self.export_severity_open = false;
    }

    pub fn toggle_export_severity(&mut self) {
        if !self.export_working() {
            self.export_severity_open = !self.export_severity_open;
        }
    }

    pub fn export_next(&mut self) {
        if self.export_step != "turns" || self.export_selected.is_empty() {
            return;
        }
        let pages = self.export_pages();
        let at = pages.iter().position(|page| *page == self.export_step);
        if let Some(at) = at
            && at + 1 < pages.len()
        {
            self.export_step = pages[at + 1].to_owned();
            self.export_fault = None;
        }
    }

    pub fn export_back(&mut self) {
        if self.export_working() {
            return;
        }
        let pages = self.export_pages();
        let at = pages.iter().position(|page| *page == self.export_step);
        if let Some(at) = at
            && at > 0
        {
            self.export_step = pages[at - 1].to_owned();
            self.export_fault = None;
        }
    }

    pub fn export_start(&mut self) {
        if !self.export_open
            || self.export_flow != "export"
            || self.export_busy
            || self.export_working()
            || self.export_selected.is_empty()
            || self
                .export_job_status
                .as_ref()
                .is_some_and(|status| status.state == "done")
        {
            return;
        }
        let Some(session_key) = self.export_session.clone() else {
            return;
        };
        let file_name = self.export_file_name.text.to_owned();
        self.export_job = None;
        self.export_job_status = None;
        self.export_job_lost = None;
        self.export_next_poll = 0.0;
        self.export_downloaded_job = None;
        self.export_fault = None;
        self.export_status = None;
        self.export_starting = true;
        let sent = self.dispatch(Action::StartExport {
            session_key,
            trace_ids: self.export_selected.clone(),
            file_name,
        });
        self.export_busy = sent;
        if !sent {
            self.export_starting = false;
        }
    }

    pub fn export_requery(&mut self) {
        if self.export_busy {
            return;
        }
        if self.export_flow == "report" {
            if self.export_report_over() {
                return;
            }
            let Some(report_id) = self.export_report_id.clone() else {
                return;
            };
            self.export_busy = self.dispatch(Action::RefreshReport { report_id });
        } else {
            let Some(job_id) = self.export_job.clone() else {
                return;
            };
            self.export_busy = self.dispatch(Action::CheckExportStatus { job_id });
        }
    }

    pub fn export_check(&mut self) {
        self.export_requery();
    }

    pub fn export_cancel(&mut self) {
        if self.export_busy {
            return;
        }
        let Some(job_id) = self.export_job.clone() else {
            return;
        };
        self.export_busy = self.dispatch(Action::CancelExport { job_id });
    }

    /// Check the report receiver again: only before a report starts, and not
    /// while a check runs.
    pub fn report_recheck_probe(&mut self) {
        if !self.export_open
            || self.export_flow != "report"
            || self.export_report.is_some()
            || self.export_probe_busy
        {
            return;
        }
        self.export_probe_busy = self.dispatch(Action::ProbeBugReport);
    }

    pub fn report_probe(&mut self) {
        if self.export_probe_busy {
            return;
        }
        self.export_probe_busy = self.dispatch(Action::ProbeBugReport);
    }

    pub fn report_continue_anyway(&mut self) {
        if !self.export_open {
            return;
        }
        self.export_probe_accepted = true;
        self.export_probe_waiting = false;
        self.report_start();
    }

    pub fn report_start(&mut self) {
        if !self.export_open
            || self.export_flow != "report"
            || self.export_step != "problem"
            || self.export_busy
            || self.export_working()
        {
            return;
        }
        let Some(session_key) = self.export_session.clone() else {
            return;
        };
        let description = self.export_description.text.trim().to_owned();
        if description.is_empty() || self.export_selected.is_empty() {
            return;
        }
        if self.export_probe_busy || (!self.export_probe_done && !self.export_probe_accepted) {
            self.export_probe_waiting = true;
            return;
        }
        if self.export_probe_refused() && !self.export_probe_accepted {
            return;
        }
        let reporter = self.export_reporter.text.trim().to_owned();
        if let Some(prefs) = self.prefs.as_mut() {
            let _ = prefs.set(PREFS_EXPORT_REPORTER, reporter.as_str());
        }
        if let Some(report_id) = self.export_report_id.clone() {
            let _ = self.dispatch(Action::CancelReport { report_id });
        }
        self.export_report = None;
        self.export_report_lost = None;
        self.export_choices.clear();
        self.export_acknowledged.clear();
        self.export_marked.clear();
        self.export_focus = None;
        self.export_contexts.clear();
        self.export_context_errors.clear();
        self.export_context_loading.clear();
        self.export_list_page = 0;
        self.export_risk = false;
        self.export_acting = false;
        self.export_skipped.retain(|step| step == "turns");
        self.export_fault = None;
        self.export_status = None;
        self.export_report_id = None;
        self.export_report_starting = true;
        let sent = self.dispatch(Action::StartReport {
            session_key,
            trace_ids: self.export_selected.clone(),
            problem: BugReportProblem {
                description,
                expected: self.export_expected.text.trim().to_owned(),
                actual: self.export_actual.text.trim().to_owned(),
                severity: self.export_severity.clone(),
                steps: self.export_steps.text.trim().to_owned(),
                reporter,
            },
        });
        self.export_busy = sent;
        if !sent {
            self.export_report_starting = false;
        }
    }

    pub fn report_refresh(&mut self) {
        if self.export_busy {
            return;
        }
        let Some(report_id) = self.export_report_id.clone() else {
            return;
        };
        self.export_busy = self.dispatch(Action::RefreshReport { report_id });
    }

    pub fn report_focus(&mut self, item_id: &str) {
        self.export_focus = Some(item_id.to_owned());
        if self.export_contexts.contains_key(item_id)
            || self.export_context_errors.contains_key(item_id)
            || self.export_context_loading.iter().any(|id| id == item_id)
        {
            return;
        }
        if let Some(report_id) = self.export_report_id.clone() {
            self.export_context_loading.push(item_id.to_owned());
            let _ = self.dispatch(Action::LoadReportItem {
                report_id,
                item_id: item_id.to_owned(),
            });
        }
    }

    pub fn report_retry_context(&mut self, item_id: &str) {
        if !self.export_context_errors.contains_key(item_id) {
            return;
        }
        self.export_context_errors.remove(item_id);
        self.report_focus(item_id);
    }

    pub fn report_choose(&mut self, action: &str, focus_only: bool) {
        let items = self.report_items().to_vec();
        let suspected: Vec<String> = items
            .iter()
            .filter(|item| item.kind == "suspected")
            .map(|item| item.id.clone())
            .collect();
        let ids: Vec<String> = if focus_only {
            let Some(focus) = self.export_focus.clone() else {
                return;
            };
            if !suspected.iter().any(|id| id == &focus) {
                return;
            }
            linked_group(&items, &focus)
                .into_iter()
                .filter(|id| suspected.iter().any(|entry| entry == id))
                .collect()
        } else {
            suspected
        };
        for id in ids {
            self.export_choices.insert(id, action.to_owned());
        }
        self.export_marked.clear();
        self.export_fault = None;
    }

    pub fn report_set_choice(&mut self, item_id: &str, action: &str) {
        let items = self.report_items().to_vec();
        let group = linked_group(&items, item_id);
        for id in group {
            self.export_choices.insert(id, action.to_owned());
        }
        self.export_marked.clear();
        self.export_fault = None;
    }

    pub fn report_choice_all(&mut self, action: &str) {
        self.report_choose(action, false);
    }

    pub fn report_acknowledge(&mut self, item_id: &str, on: bool) {
        if let Some(index) = self
            .export_acknowledged
            .iter()
            .position(|entry| entry == item_id)
        {
            if !on {
                self.export_acknowledged.remove(index);
            }
        } else if on {
            self.export_acknowledged.push(item_id.to_owned());
        }
        self.export_marked.retain(|id| id != item_id);
    }

    pub fn report_acknowledged_all(&self) -> bool {
        self.report_items()
            .iter()
            .filter(|item| item.kind == "confirmed")
            .all(|item| {
                self.export_acknowledged
                    .iter()
                    .any(|entry| entry == &item.id)
            })
    }

    pub fn report_decide(&mut self) {
        if self.export_busy
            || self.export_acting
            || !self.report_acknowledged_all()
            || self
                .export_report
                .as_ref()
                .is_none_or(|report| report.phase != "deciding")
        {
            return;
        }
        let Some(report_id) = self.export_report_id.clone() else {
            return;
        };
        let items = self.report_items().to_vec();
        let decisions: Vec<BugReportDecision> = items
            .iter()
            .filter(|item| item.kind == "suspected")
            .map(|item| BugReportDecision {
                item_id: item.id.clone(),
                action: self
                    .export_choices
                    .get(&item.id)
                    .cloned()
                    .unwrap_or_else(|| "kept".into()),
            })
            .collect();
        let confirmed: Vec<String> = items
            .iter()
            .filter(|item| item.kind == "confirmed")
            .map(|item| item.id.clone())
            .collect();
        let acknowledged: Vec<String> = self
            .export_acknowledged
            .iter()
            .filter(|id| confirmed.iter().any(|entry| entry == *id))
            .cloned()
            .collect();
        self.export_fault = None;
        self.export_busy = self.dispatch(Action::DecideReport {
            report_id,
            decisions,
            acknowledged,
        });
        if self.export_busy {
            self.export_acting = true;
        }
    }

    pub fn report_toggle_risk(&mut self) {
        self.export_risk = !self.export_risk;
    }

    pub fn report_upload(&mut self) {
        if self.export_busy
            || self.export_acting
            || self
                .export_report
                .as_ref()
                .is_none_or(|report| report.phase != "ready")
        {
            return;
        }
        let review = self
            .export_report
            .as_ref()
            .and_then(|report| report.summary.as_ref())
            .is_some_and(|summary| summary.classification == "needs_review");
        if review && !self.export_risk {
            return;
        }
        let Some(report_id) = self.export_report_id.clone() else {
            return;
        };
        self.export_fault = None;
        self.export_busy = self.dispatch(Action::UploadReport {
            report_id,
            risk_accepted: self.export_risk,
        });
        if self.export_busy {
            self.export_acting = true;
        }
    }

    pub fn report_retry(&mut self) {
        if self.export_busy
            || self.export_acting
            || self
                .export_report
                .as_ref()
                .is_none_or(|report| report.phase != "upload_failed")
        {
            return;
        }
        let retryable = self
            .export_report
            .as_ref()
            .and_then(|report| report.error.as_ref())
            .is_some_and(|error| error.retryable);
        if !retryable {
            return;
        }
        let Some(report_id) = self.export_report_id.clone() else {
            return;
        };
        self.export_fault = None;
        self.export_busy = self.dispatch(Action::RetryUpload { report_id });
        if self.export_busy {
            self.export_acting = true;
        }
    }

    pub fn report_cancel(&mut self) {
        if self.export_busy {
            return;
        }
        let Some(report_id) = self.export_report_id.clone() else {
            return;
        };
        self.export_busy = self.dispatch(Action::CancelReport { report_id });
    }

    pub fn report_new(&mut self) {
        if self.export_busy {
            return;
        }
        self.export_report = None;
        self.export_report_id = None;
        self.export_report_lost = None;
        self.export_choices.clear();
        self.export_acknowledged.clear();
        self.export_focus = None;
        self.export_contexts.clear();
        self.export_context_errors.clear();
        self.export_context_loading.clear();
        self.export_list_page = 0;
        self.export_risk = false;
        self.export_fault = None;
        self.export_status = None;
        self.export_acting = false;
        self.export_probe_waiting = false;
        self.export_step = "problem".into();
    }

    pub fn export_list_page_prev(&mut self) {
        self.export_list_page = self.export_list_page.saturating_sub(1);
    }

    pub fn export_list_page_next(&mut self) {
        let pages = self.report_list_pages();
        if self.export_list_page + 1 < pages {
            self.export_list_page += 1;
        }
    }

    pub fn report_list_pages(&self) -> usize {
        (self.report_items().len() + EXPORT_LIST_PAGE - 1) / EXPORT_LIST_PAGE
    }

    pub fn export_list_page_first(&mut self) {
        let pages = self.report_list_pages().max(1);
        if self.export_list_page >= pages {
            self.export_list_page = pages - 1;
        }
    }
}
