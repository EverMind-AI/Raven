//! Modal for selecting session turns, downloading a package and reviewing a bug report.

use super::*;

fn export_fault_text(fault: &crate::app::ExportFault, flow: &str) -> String {
    use crate::app::ExportFault;
    match fault {
        ExportFault::Load(error) => shared_fill(
            "gui.export.load_failed",
            "Could not load the turns: {error}",
            &[("error", error)],
        ),
        ExportFault::Changed => shared_word(
            "gui.export.selection_changed",
            "Some turns changed. Check the selection and try again.",
        ),
        ExportFault::Limit => shared_word(
            "gui.export.limit",
            "Too many exports are running. Try again shortly.",
        ),
        ExportFault::ReportLimit => shared_word(
            "gui.export.report_limit",
            "Too many bug reports are in progress. Finish or cancel one first.",
        ),
        ExportFault::Disabled => shared_word(
            "gui.export.disabled",
            "The trajectory view is switched off on this gateway.",
        ),
        ExportFault::Unavailable => shared_word(
            "gui.export.unavailable",
            "No bug report receiver is configured on this gateway.",
        ),
        ExportFault::Gone => shared_word(
            "gui.export.gone",
            "The export is no longer on the gateway. Export again.",
        ),
        ExportFault::ReportGone => shared_word(
            "gui.export.report_gone",
            "The bug report is no longer on the gateway. Start again.",
        ),
        ExportFault::Conflict => shared_word(
            "gui.export.conflict",
            "Linked values must share one decision.",
        ),
        ExportFault::NotAcknowledged => shared_word(
            "gui.export.not_acknowledged",
            "Acknowledge every confirmed secret first.",
        ),
        ExportFault::Undecided => {
            shared_word("gui.export.undecided", "Some values have no decision yet.")
        }
        ExportFault::Risk => shared_word(
            "gui.export.risk_needed",
            "Accept the risk before uploading.",
        ),
        ExportFault::Error(error) => {
            if flow == "report" {
                shared_fill(
                    "gui.export.report_failed",
                    "The bug report failed: {error}",
                    &[("error", error)],
                )
            } else {
                shared_fill(
                    "gui.export.failed",
                    "The export failed: {error}",
                    &[("error", error)],
                )
            }
        }
    }
}

fn export_step_name(id: &str) -> String {
    match id {
        "turns" => shared_word("gui.export.step_turns", "Turns"),
        "export" => shared_word("gui.export.step_export", "Export"),
        "problem" => shared_word("gui.export.step_problem", "Problem"),
        "decide" => shared_word("gui.export.step_decide", "Decisions"),
        "upload" => shared_word("gui.export.step_upload", "Upload"),
        _ => id.to_owned(),
    }
}

/// `YYYY-MM-DD HH:MM` on the reader's clock; the raw value when it does not
/// parse.
fn export_stamp(iso: &str) -> String {
    let zoned = iso.ends_with('Z') || iso.get(10..).is_some_and(|time| time.contains(['+', '-']));
    let when = if zoned {
        clock::parse_ms(iso).and_then(|ms| clock::from_epoch(ms as f64 / 1000.0))
    } else {
        clock::parse(iso)
    };
    match when {
        Some(when) => format!(
            "{:04}-{:02}-{:02} {:02}:{:02}",
            when.year, when.month, when.day, when.hour, when.minute
        ),
        None => iso.to_owned(),
    }
}

fn export_stopped_key(code: &str) -> Option<&'static str> {
    match code {
        "iteration_cap" => Some("gui.export.stopped.iteration_cap"),
        "wall_clock" => Some("gui.export.stopped.wall_clock"),
        "stalled_tool" => Some("gui.export.stopped.stalled_tool"),
        "report_now" => Some("gui.export.stopped.report_now"),
        "action_blocked" => Some("gui.export.stopped.action_blocked"),
        _ => None,
    }
}

fn export_ended_text(turn: &TrajectoryTurn) -> Option<String> {
    if let Some(code) = &turn.failure {
        return Some(shared_fill(
            "gui.export.turn_failed",
            "Failed: {code}",
            &[("code", code)],
        ));
    }
    let stopped = turn.stopped_by.as_deref()?;
    Some(match export_stopped_key(stopped) {
        Some(key) => shared_word(key, stopped),
        None => stopped.to_owned(),
    })
}

fn export_why_text(code: &str) -> String {
    match code {
        "in_progress" => shared_word(
            "gui.export.why_in_progress",
            "Still running; it cannot be exported yet",
        ),
        "not_in_session" => {
            shared_word("gui.export.why_not_in_session", "No longer in this session")
        }
        other => other.to_owned(),
    }
}

fn export_size(bytes: u64) -> String {
    const UNITS: [&str; 4] = ["B", "KB", "MB", "GB"];
    let mut value = bytes as f64;
    let mut unit = 0usize;
    while value >= 1024.0 && unit < UNITS.len() - 1 {
        value /= 1024.0;
        unit += 1;
    }
    if unit == 0 {
        format!("{} {}", value.round() as u64, UNITS[unit])
    } else if value < 10.0 {
        format!("{value:.1} {}", UNITS[unit])
    } else {
        format!("{value:.0} {}", UNITS[unit])
    }
}

fn export_check_box(checked: bool, mixed: bool, disabled: bool) -> El {
    let on = checked || mixed;
    let fill = if disabled {
        color(PANEL)
    } else if on {
        color(GOLD)
    } else {
        color(BASE)
    };
    let edge = if on { GOLD } else { RULE };
    let mut mark = el()
        .size(18.0, 18.0)
        .radius(5.0)
        .center()
        .fill(fill)
        .border_sides([1.5; 4], color(edge));
    if checked {
        mark = mark.child(glyph(&icons::CHECK, 11.0, BASE));
    } else if mixed {
        mark = mark.child(label("-", 13.0, 700.0, BASE));
    }
    mark
}

fn export_step_strip(state: &State, pages: &[&'static str], narrow: bool) -> El {
    let at = pages
        .iter()
        .position(|page| *page == state.export_step)
        .unwrap_or(0);
    let mut strip = row().role("list").center_y().gap(8.0).grow(1.0).min_w(0.0);
    for (index, id) in pages.iter().enumerate() {
        let skipped = state.export_skipped.iter().any(|page| page == id);
        let status = if skipped {
            "skipped"
        } else if index < at {
            "done"
        } else if index == at {
            "current"
        } else {
            "upcoming"
        };
        let active = status == "current";
        let done = status == "done";
        let (fill, ink, edge) = if active {
            (AMBER_DP, GOLD, FOCUS_WARM)
        } else if done {
            (BASE, GREEN, GREEN)
        } else {
            (BASE, FAINT, RULE)
        };
        let mut dot = el()
            .size(18.0, 18.0)
            .radius(9.0)
            .center()
            .fill(color(fill))
            .border_sides([1.5; 4], color(edge));
        if done {
            dot = dot.child(glyph(&icons::CHECK, 10.0, GREEN));
        } else if skipped {
            dot = dot.child(label("-", 11.0, 700.0, FAINT));
        } else {
            dot = dot.child(label((index + 1).to_string(), 10.0, 700.0, ink));
        }
        if index > 0 {
            strip = strip.child(
                el().grow(1.0)
                    .min_w(if narrow { 12.0 } else { 24.0 })
                    .h(2.0)
                    .fill(color(if index <= at { GREEN } else { RULE })),
            );
        }
        let mut item = row()
            .key(format!("export-step-{id}"))
            .role("listitem")
            .label(export_step_name(id))
            .center_y()
            .gap(7.0)
            .child(dot);
        if active || !narrow {
            item = item.child(label(
                export_step_name(id),
                13.0,
                if active { 600.0 } else { 450.0 },
                if active || done { TEXT } else { FAINT },
            ));
        }
        strip = strip.child(item);
    }
    strip
}

fn export_turn_row(state: &State, turn: &TrajectoryTurn, refused: bool, narrow: bool) -> El {
    let selected = !refused && state.export_selected.contains(&turn.trace_id);
    let why = state
        .export_invalid
        .get(&turn.trace_id)
        .map(|code| export_why_text(code));
    let ended = (!refused).then(|| export_ended_text(turn)).flatten();
    let num = shared_fill(
        "gui.export.turn_number",
        "Turn {n}",
        &[("n", &turn.number.to_string())],
    );
    let stamp = export_stamp(&turn.start);
    let disabled = turn.in_progress || refused;
    let ink = if disabled { FAINT } else { TEXT };
    let mut summary = row()
        .center_y()
        .gap(9.0)
        .child(export_check_box(selected, false, disabled));
    let mut spoken = Vec::new();
    if !refused || turn.number != 0 {
        summary = summary.child(label(&num, 12.5, 600.0, ink));
        spoken.push(num);
    }
    if !stamp.is_empty() {
        summary = summary.child(mono_label(&stamp, 12.0, 450.0, MUTED));
        spoken.push(stamp);
    }
    spoken.push(turn.input_preview.clone());
    let preview = label(&turn.input_preview, 12.5, 450.0, ink)
        .min_w(0.0)
        .truncate();
    if !narrow {
        summary = summary.child(preview.grow(1.0));
    } else {
        summary = summary.w_full();
    }
    let mut tags = row().center_y().gap(6.0);
    if turn.in_progress && !refused {
        let name = shared_word("gui.export.in_progress", "In progress");
        tags = tags.child(export_tag(name.clone(), MUTED));
        spoken.push(name);
    }
    if let Some(name) = ended {
        tags = tags.child(export_tag(name.clone(), ERROR));
        spoken.push(name);
    }
    if let Some(reason) = &why {
        tags = tags.child(label(reason, 12.0, 500.0, ERROR).wrap_anywhere());
        spoken.push(reason.clone());
    }
    let mut line = if narrow {
        let mut line = col().gap(2.0).child(summary);
        if turn.in_progress || why.is_some() || turn.stopped_by.is_some() || turn.failure.is_some()
        {
            line = line.child(tags.pl(23.0));
        }
        line.child(
            label(&turn.input_preview, 12.5, 450.0, ink)
                .w_full()
                .pl(23.0)
                .truncate(),
        )
    } else {
        summary.child(tags)
    };
    let kind = if refused { "refused" } else { "turn" };
    line = line
        .key(format!("export-{kind}-{}", turn.trace_id))
        .role("checkbox")
        .checked(selected)
        .disabled(disabled)
        .focusable(!disabled)
        .label(spoken.join(", "))
        .w_full()
        .px(10.0)
        .py(8.0)
        .radius(CARD_R)
        .fill(if why.is_some() {
            color(WASH)
        } else {
            Color::TRANSPARENT
        });
    if !disabled {
        let trace = turn.trace_id.clone();
        line = line
            .hover_fill(color(WASH))
            .on_press(move |s: &mut State| s.export_toggle_turn(&trace));
    }
    line
}

fn export_tag(title: String, ink: Tone) -> El {
    row()
        .radius(9.0)
        .px(7.0)
        .py(1.0)
        .fill(color(PANEL))
        .child(label(title.as_str(), 11.5, 500.0, ink))
}

fn export_turns_step(state: &State, narrow: bool) -> El {
    let Some(turns) = &state.export_turns else {
        let load_failed = matches!(state.export_fault, Some(crate::app::ExportFault::Load(_)));
        if load_failed {
            return col().w_full().center().py(28.0).child(button(
                "export-retry-turns",
                &shared_word("gui.export.retry", "Try again"),
                false,
                !state.export_busy,
                State::export_refresh_turns,
            ));
        }
        return col().w_full().center().py(28.0).child(label(
            shared_word("gui.export.loading", "Loading the turns...").as_str(),
            13.0,
            500.0,
            FAINT,
        ));
    };
    let there: Vec<&str> = turns.iter().map(|turn| turn.trace_id.as_str()).collect();
    let gone: Vec<&TrajectoryTurn> = state
        .export_refused
        .iter()
        .filter(|turn| !there.iter().any(|id| *id == turn.trace_id))
        .collect();
    if turns.is_empty() && gone.is_empty() {
        return col().w_full().center().py(28.0).child(label(
            shared_word(
                "gui.export.no_turns",
                "This session has no turns to export yet.",
            )
            .as_str(),
            13.0,
            500.0,
            FAINT,
        ));
    }
    let mut body = col().w_full().gap(10.0);
    if !turns.is_empty() {
        body = body.child(label(
            shared_word(
                "gui.export.turns_hint",
                "Choose the turns to include. A turn brings the sub-agents it started with it.",
            )
            .as_str(),
            13.0,
            450.0,
            MUTED,
        ));
        let all_state = state.export_all_state();
        let count = shared_fill(
            "gui.export.selected_count",
            "{n} selected",
            &[("n", &state.export_selected.len().to_string())],
        );
        let mut head = row()
            .key("export-select-all")
            .role("checkbox")
            .checked(all_state == "all")
            .focusable(!state.export_busy)
            .disabled(state.export_busy)
            .label(shared_word("gui.export.select_all", "Select all"))
            .w_full()
            .center_y()
            .gap(9.0)
            .px(10.0)
            .py(8.0)
            .child(export_check_box(
                all_state == "all",
                all_state == "some",
                false,
            ))
            .child(label(
                shared_word("gui.export.select_all", "Select all").as_str(),
                13.0,
                600.0,
                TEXT,
            ))
            .child(el().grow(1.0))
            .child(label(count.as_str(), 12.5, 400.0, MUTED).key("export-selected-count"));
        if !state.export_busy {
            head = head.on_press(State::export_toggle_all);
        }
        body = body.child(head);
    } else {
        body = body.child(label(
            shared_word(
                "gui.export.no_turns",
                "This session has no turns to export yet.",
            )
            .as_str(),
            13.0,
            500.0,
            FAINT,
        ));
    }
    let mut list = col().w_full().gap(2.0);
    for turn in turns {
        list = list.child(export_turn_row(state, turn, false, narrow));
    }
    body = body.child(list);
    if !gone.is_empty() {
        body = body.child(label(
            shared_word(
                "gui.export.refused_turns",
                "These turns can no longer be exported:",
            )
            .as_str(),
            13.0,
            450.0,
            MUTED,
        ));
        let mut refused = col().w_full().gap(2.0);
        for turn in gone {
            refused = refused.child(export_turn_row(state, turn, true, narrow));
        }
        body = body.child(refused);
    }
    body
}

fn export_package_step(state: &State) -> El {
    let done = state
        .export_job_status
        .as_ref()
        .is_some_and(|status| status.state == "done");
    let locked = state.export_working() || done;
    let mut name = text_input(
        &state.export_file_name,
        TextStyle::new(14.0, 450.0).lh(19.6),
    )
    .key("export-file-name")
    .label(shared_word("gui.export.file_name", "File name"))
    .w_full()
    .min_h(38.0)
    .px(10.0)
    .py(8.0)
    .color(color(TEXT))
    .on_edit(|s: &mut State| &mut s.export_file_name)
    .on_submit(|s: &mut State, _| s.export_start());
    if locked {
        name = name.disabled(true);
    }
    let mut body = col()
        .w_full()
        .gap(14.0)
        .child(
            col()
                .w_full()
                .gap(6.0)
                .child(label(
                    shared_word("gui.export.file_name", "File name").as_str(),
                    13.0,
                    450.0,
                    MUTED,
                ))
                .child(
                    col()
                        .w_full()
                        .radius(CARD_R)
                        .fill(color(if locked { PANEL } else { BASE }))
                        .border_sides([1.0; 4], color(RULE))
                        .child(name),
                ),
        )
        .child(
            col()
                .key("export-warning").role("note")
                .w_full()
                .padding(10.0)
                .px(12.0)
                .radius(CARD_R)
                .fill(color(WASH))
                .border_sides([1.0; 4], color(AMBER_DP))
                .child(label(
                    shared_word(
                        "gui.export.unredacted",
                        "The package is not redacted and may contain keys, tokens or other secrets. Keep it private.",
                    )
                    .as_str(),
                    13.0,
                    600.0,
                    ERROR,
                )
                .wrap_anywhere()),
        )
        .child(label(
            shared_fill(
                "gui.export.selected_count",
                "{n} selected",
                &[("n", &state.export_selected.len().to_string())],
            )
            .as_str(),
            12.5,
            400.0,
            MUTED,
        ));
    if state.export_starting {
        body = body.child(export_state_line(
            shared_word("gui.export.starting", "Starting the export...").as_str(),
            MUTED,
            true,
        ));
    } else if let Some(job) = &state.export_job {
        let status = state.export_job_status.as_ref();
        let state_name = status.map(|status| status.state.as_str()).unwrap_or("");
        if state_name == "failed" {
            body = body.child(export_state_line(
                shared_fill(
                    "gui.export.failed",
                    "The export failed: {error}",
                    &[(
                        "error",
                        status
                            .and_then(|status| status.error.as_deref())
                            .unwrap_or(""),
                    )],
                )
                .as_str(),
                ERROR,
                false,
            ));
        } else if state_name == "cancelled" {
            body = body.child(export_state_line(
                shared_word("gui.export.cancelled", "The export was cancelled.").as_str(),
                MUTED,
                false,
            ));
        } else if state_name != "done" {
            let phase = status
                .map(|status| status.phase.as_str())
                .unwrap_or("collecting");
            let text = if phase == "writing" {
                shared_word("gui.export.phase_writing", "Writing the package...")
            } else {
                shared_word("gui.export.phase_collecting", "Collecting the trace...")
            };
            let mut progress = col()
                .w_full()
                .gap(8.0)
                .child(export_state_line(&text, MUTED, true));
            if let Some(lost) = &state.export_job_lost {
                let lost_text = shared_fill(
                    "gui.export.lost",
                    "Could not get the progress ({error}); trying again.",
                    &[("error", lost)],
                );
                progress = progress.child(
                    row()
                        .key("export-lost")
                        .role("status")
                        .w_full()
                        .center_y()
                        .gap(10.0)
                        .child(
                            label(lost_text.as_str(), 13.0, 450.0, ERROR)
                                .grow(1.0)
                                .wrap_anywhere(),
                        )
                        .child(button(
                            "export-retry-status",
                            &shared_word("gui.export.retry_status", "Check now"),
                            false,
                            !state.export_busy,
                            State::export_requery,
                        )),
                );
            }
            body = body.child(progress);
        }
        let ready =
            status.is_some_and(|status| status.state == "done" && status.download_url.is_some());
        if ready && let Some(status) = status {
            let counts = status.counts.clone().unwrap_or_default();
            let done_text = shared_fill(
                "gui.export.done",
                "Exported {size}: {spans} spans, {artifacts} artifacts, {messages} messages.",
                &[
                    ("size", &export_size(status.size_bytes.unwrap_or(0))),
                    ("spans", &counts.spans.to_string()),
                    ("artifacts", &counts.artifacts.to_string()),
                    ("messages", &counts.messages.to_string()),
                ],
            );
            let link = status.download_url.clone().unwrap_or_default();
            let file_name = status.file_name.clone();
            body = body.child(
                col()
                    .key(format!("export-done-{}", job))
                    .w_full()
                    .gap(6.0)
                    .child(label(done_text.as_str(), 13.0, 500.0, GREEN).wrap_anywhere())
                    .child(row().w_full().child(button(
                        "export-download",
                        &shared_word("gui.export.download_again", "Download again"),
                        false,
                        true,
                        move |s: &mut State| s.request_download(&link, &file_name),
                    ))),
            );
        }
    }
    body
}

fn export_wait(rows: usize) -> El {
    let mut wait = col()
        .key("export-wait")
        .role("status")
        .label(shared_word("gui.settings.loading", "Loading"))
        .w_full()
        .gap(10.0);
    for index in 0..rows {
        let width = 0.46 + ((index * 23) % 38) as f32 / 100.0;
        wait = wait.child(
            col()
                .w_full()
                .gap(6.0)
                .padding(10.0)
                .radius(8.0)
                .fill(color(WASH))
                .child(el().w_frac(width).h(11.0).radius(4.0).fill(color(RAISED)))
                .child(el().w_full().h(54.0).radius(6.0).fill(color(RAISED))),
        );
    }
    wait
}

fn export_state_line(text: &str, ink: Tone, spin: bool) -> El {
    let mut line = row().center_y().gap(6.0);
    if spin {
        line = line.child(spinner(11.0, GOLD));
    }
    line.child(label(text, 13.0, 450.0, ink).wrap_anywhere())
}

fn export_probe_notice(state: &State) -> Option<El> {
    if state.export_flow != "report" || state.export_report.is_some() {
        return None;
    }
    if let Some(detail) = &state.export_probe_failed {
        let text = match detail {
            Some(error) => shared_fill(
                "gui.export.probe_failed",
                "The bug report service could not be checked: {error}",
                &[("error", error)],
            ),
            None => shared_word(
                "gui.export.probe_late",
                "The bug report service did not answer the check in time.",
            ),
        };
        return Some(export_probe_card(state, text));
    }
    if state.export_probe_done
        && let Some(probe) = &state.export_probe
        && !probe.reachable
    {
        let text = shared_fill(
            "gui.export.probe_down",
            "The bug report service at {target} cannot be reached: {reason}",
            &[("target", &probe.target), ("reason", &probe.reason)],
        );
        return Some(export_probe_card(state, text));
    }
    if state.export_probe_waiting {
        return Some(
            col()
                .key("export-probe-checking")
                .role("status")
                .w_full()
                .padding(10.0)
                .px(12.0)
                .gap(6.0)
                .radius(CARD_R)
                .fill(color(WASH))
                .border_sides([1.0; 4], color(AMBER_DP))
                .child(label(
                    shared_word(
                        "gui.export.probe_checking",
                        "Checking the bug report service...",
                    )
                    .as_str(),
                    13.0,
                    500.0,
                    MUTED,
                )),
        );
    }
    None
}

fn export_probe_card(state: &State, text: String) -> El {
    col()
        .key("export-probe-notice")
        .role("status")
        .w_full()
        .padding(10.0)
        .px(12.0)
        .gap(6.0)
        .radius(CARD_R)
        .fill(color(WASH))
        .border_sides([1.0; 4], color(AMBER_DP))
        .child(label(text.as_str(), 13.0, 500.0, TEXT).wrap_anywhere())
        .child(
            label(
                shared_word(
                    "gui.export.probe_note",
                    "You can still go on: if the upload fails, the package stays on this machine and can be sent again later.",
                )
                .as_str(),
                12.5,
                450.0,
                MUTED,
            )
            .wrap_anywhere(),
        )
        .child(button(
            "export-probe-recheck",
            &shared_word("gui.export.probe_recheck", "Check again"),
            false,
            !state.export_probe_busy,
            State::report_recheck_probe,
        ))
}

fn export_problem_step(state: &State) -> El {
    let locked = state.export_working();
    let style = TextStyle::new(14.0, 450.0).lh(21.0);
    let mut description = text_input(&state.export_description, style.clone())
        .key("export-description")
        .label(shared_word(
            "gui.export.description",
            "What went wrong (required)",
        ))
        .w_full()
        .min_h(88.0)
        .px(10.0)
        .py(8.0)
        .color(color(TEXT))
        .return_inserts_newline(true)
        .on_edit(|s: &mut State| &mut s.export_description);
    let mut expected = text_input(&state.export_expected, style.clone())
        .key("export-expected")
        .label(shared_word("gui.export.expected", "Expected behaviour"))
        .w_full()
        .min_h(64.0)
        .px(10.0)
        .py(8.0)
        .color(color(TEXT))
        .return_inserts_newline(true)
        .on_edit(|s: &mut State| &mut s.export_expected);
    let mut actual = text_input(&state.export_actual, style.clone())
        .key("export-actual")
        .label(shared_word("gui.export.actual", "Actual behaviour"))
        .w_full()
        .min_h(64.0)
        .px(10.0)
        .py(8.0)
        .color(color(TEXT))
        .return_inserts_newline(true)
        .on_edit(|s: &mut State| &mut s.export_actual);
    let mut steps = text_input(&state.export_steps, style.clone())
        .key("export-steps")
        .label(shared_word("gui.export.steps", "Steps to reproduce"))
        .w_full()
        .min_h(64.0)
        .px(10.0)
        .py(8.0)
        .color(color(TEXT))
        .return_inserts_newline(true)
        .on_edit(|s: &mut State| &mut s.export_steps);
    let mut reporter = text_input(&state.export_reporter, style)
        .key("export-reporter")
        .label(shared_word("gui.export.reporter", "Reporter"))
        .w_full()
        .min_h(38.0)
        .px(10.0)
        .py(8.0)
        .color(color(TEXT))
        .on_edit(|s: &mut State| &mut s.export_reporter)
        .on_submit(|s: &mut State, _| s.report_start());
    if locked {
        description = description.disabled(true);
        expected = expected.disabled(true);
        actual = actual.disabled(true);
        steps = steps.disabled(true);
        reporter = reporter.disabled(true);
    }
    let field = |label_text: String, input: El, hint: Option<&str>| -> El {
        let mut col = col()
            .w_full()
            .gap(6.0)
            .child(label(label_text.as_str(), 13.0, 450.0, MUTED))
            .child(
                col()
                    .w_full()
                    .radius(CARD_R)
                    .fill(color(if locked { PANEL } else { BASE }))
                    .border_sides([1.0; 4], color(RULE))
                    .child(input),
            );
        if let Some(hint) = hint {
            col = col.child(label(hint, 12.5, 450.0, MUTED).wrap_anywhere());
        }
        col
    };
    let mut body = col()
        .w_full()
        .gap(14.0)
        .child(field(
            shared_word("gui.export.description", "What went wrong (required)"),
            description,
            Some(
                shared_word(
                    "gui.export.description_hint",
                    "The selected turns, their sub-agents and this description are collected and redacted before anything is sent.",
                )
                .as_str(),
            ),
        ));
    let severity_label = shared_word("gui.export.severity", "Severity");
    let severities = [
        ("low", "gui.export.severity_low", "Low"),
        ("medium", "gui.export.severity_medium", "Medium"),
        ("high", "gui.export.severity_high", "High"),
        ("critical", "gui.export.severity_critical", "Critical"),
    ];
    let current_severity = severities
        .iter()
        .find(|(value, _, _)| *value == state.export_severity)
        .map(|(_, key, fallback)| shared_word(key, fallback))
        .unwrap_or_default();
    let severity_open = state.export_severity_open && !locked;
    let trigger = row()
        .key("export-severity")
        .role("combobox")
        .label(severity_label.clone())
        .has_popup(HasPopup::Listbox)
        .expanded(severity_open)
        .focusable(!locked)
        .disabled(locked)
        .w_full()
        .min_h(38.0)
        .px(10.0)
        .py(8.0)
        .center_y()
        .gap(8.0)
        .radius(CARD_R)
        .fill(color(if locked { PANEL } else { BASE }))
        .border_sides([1.0; 4], color(RULE))
        .child(
            label(
                current_severity.as_str(),
                14.0,
                450.0,
                if locked { MUTED } else { TEXT },
            )
            .grow(1.0)
            .min_w(0.0)
            .truncate(),
        )
        .child(glyph(&icons::CHEVRON_DOWN, 11.0, MUTED));
    let trigger = if locked {
        trigger
    } else {
        trigger.on_press(State::toggle_export_severity)
    };
    let mut severity = col()
        .key("export-severity-field")
        .w_full()
        .gap(6.0)
        .child(label(severity_label.as_str(), 13.0, 450.0, MUTED))
        .child(trigger);
    if severity_open {
        let mut list = col()
            .key("export-severity-list")
            .role("listbox")
            .label(severity_label)
            .w_full()
            .padding(4.0)
            .gap(1.0)
            .radius(CARD_R)
            .fill(color(PAPER))
            .border_sides([1.0; 4], color(RULE))
            .box_shadow(popover_shadow(light_mode()));
        for (value, key, fallback) in severities {
            let title = shared_word(key, fallback);
            let chosen = state.export_severity == value;
            list = list.child(
                row()
                    .key(format!("export-sev-{value}"))
                    .role("option")
                    .label(title.clone())
                    .checked(chosen)
                    .focusable(true)
                    .w_full()
                    .center_y()
                    .gap(8.0)
                    .px(8.0)
                    .py(7.0)
                    .radius(6.0)
                    .fill(if chosen {
                        color(SELECTED)
                    } else {
                        Color::TRANSPARENT
                    })
                    .hover_fill(color(WASH))
                    .child(
                        plain(
                            title,
                            13.0,
                            if chosen { 600.0 } else { 450.0 },
                            if chosen { TEXT } else { MUTED },
                        )
                        .grow(1.0),
                    )
                    .on_press(move |s: &mut State| s.set_export_severity(value)),
            );
        }
        severity = severity.child(list);
    }
    body = body
        .child(severity)
        .child(field(
            shared_word("gui.export.expected", "Expected behaviour"),
            expected,
            None,
        ))
        .child(field(
            shared_word("gui.export.actual", "Actual behaviour"),
            actual,
            None,
        ))
        .child(field(
            shared_word("gui.export.steps", "Steps to reproduce"),
            steps,
            None,
        ))
        .child(field(
            shared_word("gui.export.reporter", "Reporter"),
            reporter,
            None,
        ));
    let phase = state
        .export_report
        .as_ref()
        .map(|report| report.phase.as_str());
    if state.export_report_starting || phase == Some("collecting") {
        body = body.child(export_state_line(
            shared_word(
                "gui.export.collecting",
                "Collecting and redacting the snapshot...",
            )
            .as_str(),
            MUTED,
            true,
        ));
    }
    if let Some(lost) = &state.export_report_lost {
        let lost_text = shared_fill(
            "gui.export.lost",
            "Could not get the progress ({error}); trying again.",
            &[("error", lost)],
        );
        body = body.child(
            row()
                .key("report-lost")
                .role("status")
                .w_full()
                .center_y()
                .gap(10.0)
                .child(
                    label(lost_text.as_str(), 13.0, 450.0, ERROR)
                        .grow(1.0)
                        .wrap_anywhere(),
                )
                .child(button(
                    "report-retry-status",
                    &shared_word("gui.export.retry_status", "Check now"),
                    false,
                    !state.export_busy,
                    State::export_requery,
                )),
        );
    }
    if phase == Some("failed") || phase == Some("cancelled") {
        let text = if phase == Some("cancelled") {
            shared_word(
                "gui.export.report_cancelled",
                "This bug report was cancelled.",
            )
        } else {
            shared_fill(
                "gui.export.report_failed",
                "The bug report failed: {error}",
                &[(
                    "error",
                    state
                        .export_report
                        .as_ref()
                        .and_then(|report| report.error.as_ref())
                        .map(|error| error.message.as_str())
                        .unwrap_or(""),
                )],
            )
        };
        body = body.child(label(text.as_str(), 13.0, 500.0, ERROR).wrap_anywhere());
    }
    body
}

fn export_context_segments(text: &str, spans: &[Vec<i64>]) -> (String, Vec<rune::Span>) {
    let chars: Vec<char> = text.chars().collect();
    let mut ranges: Vec<(usize, usize)> = spans
        .iter()
        .filter(|span| span.len() >= 2)
        .map(|span| {
            let from = span[0].max(0).min(chars.len() as i64) as usize;
            let to = span[1].max(0).min(chars.len() as i64) as usize;
            (from, to)
        })
        .filter(|(from, to)| from < to)
        .collect();
    ranges.sort_by_key(|range| range.0);
    let mut merged: Vec<(usize, usize)> = Vec::new();
    for (from, to) in ranges {
        if let Some(last) = merged.last_mut()
            && from <= last.1
        {
            last.1 = last.1.max(to);
            continue;
        }
        merged.push((from, to));
    }
    let mut out = String::new();
    let mut marks = Vec::new();
    let mut at = 0usize;
    for (from, to) in merged {
        if from > at {
            for ch in &chars[at..from] {
                out.push(*ch);
            }
        }
        let start_byte = out.len();
        for ch in &chars[from..to] {
            out.push(*ch);
        }
        if out.len() > start_byte {
            marks.push((start_byte, out.len()));
        }
        at = to;
    }
    if at < chars.len() || out.is_empty() {
        for ch in &chars[at..] {
            out.push(*ch);
        }
    }
    let spans = marks
        .into_iter()
        .map(|(start, end)| rune::Span::new(start, end).color(color(GOLD)))
        .collect();
    (out, spans)
}

fn export_report_item_detail(state: &State, item: &BugReportItem) -> El {
    let facts = if item.kind == "confirmed" {
        dotted(
            &item.category,
            &shared_word("gui.export.confirmed", "Confirmed secret, already replaced"),
        )
    } else {
        let choice = state
            .export_choices
            .get(&item.id)
            .map(String::as_str)
            .unwrap_or("kept");
        let mut parts = vec![
            item.category.clone(),
            shared_fill(
                "gui.export.count",
                "{n}x",
                &[("n", &item.count.to_string())],
            ),
            if choice == "redacted" {
                shared_word("gui.export.redacted", "redacted")
            } else {
                shared_word("gui.export.kept", "kept")
            },
        ];
        if !item.linked.is_empty() {
            parts.push(shared_fill(
                "gui.export.linked",
                "linked to {n}",
                &[("n", &item.linked.len().to_string())],
            ));
        }
        parts.join(" \u{b7} ")
    };
    let mut head = row()
        .key("report-item-head")
        .w_full()
        .center_y()
        .justify_between()
        .gap(10.0)
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(3.0)
                .child(
                    text(item.value.as_str())
                        .font(TextStyle::new(14.0, 600.0).mono().lh(20.0))
                        .color(color(if item.kind == "confirmed" {
                            ERROR
                        } else {
                            TEXT
                        }))
                        .wrap_anywhere(),
                )
                .child(label(facts.as_str(), 12.0, 450.0, MUTED).wrap_anywhere()),
        );
    if item.kind == "confirmed" {
        let acknowledged = state.export_acknowledged.iter().any(|id| id == &item.id);
        let id = item.id.clone();
        head = head.child(
            row()
                .key(format!("report-ack-{}", item.id))
                .role("checkbox")
                .checked(acknowledged)
                .focusable(true)
                .label(shared_word("gui.export.acknowledge", "I understand"))
                .center_y()
                .gap(6.0)
                .child(export_check_box(acknowledged, false, false))
                .child(label(
                    shared_word("gui.export.acknowledge", "I understand").as_str(),
                    13.0,
                    450.0,
                    TEXT,
                ))
                .on_press(move |s: &mut State| s.report_acknowledge(&id, !acknowledged)),
        );
    }
    let mut ctxs = col().w_full().gap(12.0);
    if let Some(error) = state.export_context_errors.get(&item.id) {
        let id = item.id.clone();
        ctxs = ctxs.child(
            row()
                .key("report-context-error")
                .role("status")
                .w_full()
                .center_y()
                .gap(10.0)
                .child(
                    label(error.as_str(), 13.0, 450.0, ERROR)
                        .grow(1.0)
                        .wrap_anywhere(),
                )
                .child(button(
                    "report-context-retry",
                    &shared_word("gui.export.retry", "Try again"),
                    false,
                    true,
                    move |s: &mut State| s.report_retry_context(&id),
                )),
        );
    } else if let Some(context) = state.export_contexts.get(&item.id) {
        for group in &context.groups {
            let label_text = dotted(
                &group.label,
                &shared_fill(
                    "gui.export.occurrences",
                    "{n} place(s)",
                    &[("n", &group.count.to_string())],
                ),
            );
            let (body_text, spans) = export_context_segments(&group.text, &group.spans);
            ctxs = ctxs.child(
                col()
                    .key(format!("report-context-{}-{}", item.id, group.label))
                    .w_full()
                    .gap(4.0)
                    .child(label(label_text.as_str(), 12.0, 450.0, MUTED).wrap_anywhere())
                    .child(
                        text(body_text.as_str())
                            .font(TextStyle::new(12.0, 450.0).mono().lh(18.0))
                            .color(color(TEXT))
                            .spans(spans)
                            .wrap_anywhere()
                            .selectable(true),
                    ),
            );
        }
        if context.total_groups as usize > context.groups.len() {
            let more = shared_fill(
                "gui.export.contexts_more",
                "{total} contexts in all; the first {shown} are shown.",
                &[
                    ("total", &context.total_groups.to_string()),
                    ("shown", &context.groups.len().to_string()),
                ],
            );
            ctxs = ctxs.child(label(more.as_str(), 13.0, 450.0, MUTED).wrap_anywhere());
        }
    } else {
        ctxs = ctxs.child(export_wait(3));
    }
    col().w_full().gap(12.0).child(head).child(ctxs)
}

fn export_decide_step(state: &State, narrow: bool) -> El {
    let Some(report) = &state.export_report else {
        return export_wait(3);
    };
    let items = report.items.as_deref().unwrap_or(&[]);
    let mut body = col().w_full().gap(10.0).grow(1.0).min_h(0.0);
    if let Some(history) = &report.history {
        let auto = history.auto_kept + history.auto_redacted;
        let mut lines = col().w_full().gap(2.0);
        if history.state == "on" && auto > 0 {
            let text = shared_fill(
                "gui.export.history_auto",
                "The redaction history decided {n} value(s) on its own ({kept} kept, {redacted} redacted).",
                &[
                    ("n", &auto.to_string()),
                    ("kept", &history.auto_kept.to_string()),
                    ("redacted", &history.auto_redacted.to_string()),
                ],
            );
            lines = lines.child(label(text.as_str(), 13.0, 450.0, MUTED).wrap_anywhere());
        }
        if history.state == "off" {
            lines = lines.child(label(
                shared_word(
                    "gui.export.history_off",
                    "The redaction history is off; these decisions will not be remembered.",
                )
                .as_str(),
                13.0,
                450.0,
                MUTED,
            ));
        }
        if let Some(warning) = &history.warning {
            lines = lines.child(label(warning.as_str(), 13.0, 500.0, ERROR).wrap_anywhere());
        }
        body = body.child(lines);
    }
    if let Some(lost) = &state.export_report_lost {
        let lost_text = shared_fill(
            "gui.export.lost",
            "Could not get the progress ({error}); trying again.",
            &[("error", lost)],
        );
        body = body.child(
            row()
                .key("report-lost")
                .role("status")
                .w_full()
                .center_y()
                .gap(10.0)
                .child(
                    label(lost_text.as_str(), 13.0, 450.0, ERROR)
                        .grow(1.0)
                        .wrap_anywhere(),
                )
                .child(button(
                    "report-retry-status",
                    &shared_word("gui.export.retry_status", "Check now"),
                    false,
                    !state.export_busy,
                    State::export_requery,
                )),
        );
    }
    let locked = state.export_acting;
    let focused = state
        .export_focus
        .as_deref()
        .and_then(|id| items.iter().find(|item| item.id == id));
    let single = focused.is_some_and(|item| item.kind == "suspected");
    let tools = row()
        .w_full()
        .gap(8.0)
        .center_y()
        .child(button(
            "report-keep-all",
            &shared_word("gui.export.keep_all", "Keep all"),
            false,
            !locked,
            |s: &mut State| s.report_choose("kept", false),
        ))
        .child(button(
            "report-redact-all",
            &shared_word("gui.export.redact_all", "Redact all"),
            false,
            !locked,
            |s: &mut State| s.report_choose("redacted", false),
        ))
        .child(el().grow(1.0))
        .child(button(
            "report-keep-focus",
            &shared_word("gui.export.keep", "Keep"),
            false,
            !locked && single,
            |s: &mut State| s.report_choose("kept", true),
        ))
        .child(button(
            "report-redact-focus",
            &shared_word("gui.export.redact", "Redact"),
            false,
            !locked && single,
            |s: &mut State| s.report_choose("redacted", true),
        ));
    body = body.child(tools);
    if items.is_empty() {
        return body.child(label(
            shared_word(
                "gui.export.pick_item",
                "Pick a value to see where it was found.",
            )
            .as_str(),
            13.0,
            500.0,
            MUTED,
        ));
    }
    let pages = state.report_list_pages().max(1);
    let page = state.export_list_page.min(pages - 1);
    let start = page * crate::app::EXPORT_LIST_PAGE;
    let end = (start + crate::app::EXPORT_LIST_PAGE).min(items.len());
    let mut left = (if narrow {
        col().w_full().h(225.0)
    } else {
        col().w(340.0).h_full()
    })
    .min_h(0.0)
    .gap(8.0);
    let mut list = col()
        .key("report-item-list")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .gap(2.0)
        .scroll(ScrollSpec::default());
    for item in &items[start..end] {
        let selected = state.export_focus.as_deref() == Some(item.id.as_str());
        let choice = if item.kind == "confirmed" {
            "redacted"
        } else {
            state
                .export_choices
                .get(&item.id)
                .map(String::as_str)
                .unwrap_or("kept")
        };
        let redacted = choice == "redacted";
        let marked = state.export_marked.iter().any(|id| id == &item.id);
        let mut value = text(item.value.as_str())
            .font(TextStyle::new(12.5, 450.0).mono().lh(18.0))
            .color(color(if item.kind == "confirmed" {
                ERROR
            } else if redacted {
                MUTED
            } else {
                TEXT
            }))
            .wrap_anywhere()
            .grow(1.0)
            .min_w(0.0);
        if redacted && item.kind != "confirmed" {
            value = value.strike(0, item.value.len(), Some(color(MUTED)));
        }
        let id = item.id.clone();
        let row_el = row()
            .key(format!("report-item-{}", item.id))
            .role("button")
            .label(item.value.clone())
            .w_full()
            .center_y()
            .gap(8.0)
            .px(8.0)
            .py(6.0)
            .radius(CARD_R)
            .fill(color(if selected { SELECTED } else { BASE }))
            .border_sides(
                [1.0; 4],
                color(if marked {
                    ERROR
                } else if selected {
                    GOLD
                } else {
                    RULE
                }),
            )
            .hover_fill(color(WASH))
            .child(value)
            .on_press(move |s: &mut State| s.report_focus(&id));
        list = list.child(row_el);
    }
    left = left.child(list);
    if pages > 1 {
        let page_of = shared_fill(
            "gui.export.page_of",
            "Page {page} of {pages}",
            &[
                ("page", &(page + 1).to_string()),
                ("pages", &pages.to_string()),
            ],
        );
        left = left.child(
            row()
                .key("report-pager")
                .w_full()
                .center_y()
                .justify_between()
                .gap(8.0)
                .child(button(
                    "report-page-prev",
                    &shared_word("gui.export.prev", "Previous"),
                    false,
                    page > 0,
                    State::export_list_page_prev,
                ))
                .child(label(page_of.as_str(), 12.0, 450.0, MUTED))
                .child(button(
                    "report-page-next",
                    &shared_word("gui.export.next_page", "Next page"),
                    false,
                    page + 1 < pages,
                    State::export_list_page_next,
                )),
        );
    }
    let detail = if let Some(item) = focused {
        export_report_item_detail(state, item)
    } else {
        col().w_full().child(label(
            shared_word(
                "gui.export.pick_item",
                "Pick a value to see where it was found.",
            )
            .as_str(),
            13.0,
            500.0,
            MUTED,
        ))
    };
    body.child(
        (if narrow { col() } else { row() })
            .w_full()
            .grow(1.0)
            .min_h(if narrow { 520.0 } else { 320.0 })
            .gap(12.0)
            .child(left)
            .child(
                col()
                    .key("report-item-detail")
                    .grow(1.0)
                    .min_w(0.0)
                    .min_h(0.0)
                    .scroll(ScrollSpec::default())
                    .child(detail),
            ),
    )
}

fn export_upload_step(state: &State) -> El {
    let Some(report) = &state.export_report else {
        return export_state_line(
            shared_word("gui.export.finishing", "Freezing the report...").as_str(),
            MUTED,
            true,
        );
    };
    let phase = report.phase.as_str();
    let summary = report.summary.as_ref();
    let mut body = col().w_full().gap(12.0);
    if phase == "finishing" || summary.is_none() {
        body = body.child(export_state_line(
            shared_word("gui.export.finishing", "Freezing the report...").as_str(),
            MUTED,
            true,
        ));
    } else if let Some(summary) = summary {
        let id = report.bug_report_id.clone().unwrap_or_default();
        let mut grid = col().w_full().gap(6.0);
        grid = grid.child(
            row()
                .w_full()
                .gap(16.0)
                .child(col().w(120.0).child(label(
                    shared_word("gui.export.summary_id", "Report").as_str(),
                    13.0,
                    450.0,
                    MUTED,
                )))
                .child(
                    text(id.as_str())
                        .font(TextStyle::new(13.0, 450.0).mono().lh(19.0))
                        .color(color(TEXT))
                        .grow(1.0)
                        .wrap_anywhere(),
                ),
        );
        if let Some(size) = summary.size_bytes
            && size > 0
        {
            grid = grid.child(
                row()
                    .w_full()
                    .gap(16.0)
                    .child(col().w(120.0).child(label(
                        shared_word("gui.export.summary_size", "Package size").as_str(),
                        13.0,
                        450.0,
                        MUTED,
                    )))
                    .child(label(export_size(size).as_str(), 13.0, 450.0, TEXT)),
            );
        }
        let counts = shared_fill(
            "gui.export.summary_counts",
            "{auto} replaced automatically, {kept} kept, {redacted} redacted, {acknowledged} acknowledged",
            &[
                ("auto", &summary.auto_replaced.to_string()),
                ("kept", &summary.kept.to_string()),
                ("redacted", &summary.redacted.to_string()),
                ("acknowledged", &summary.acknowledged.to_string()),
            ],
        );
        grid = grid.child(
            row()
                .w_full()
                .gap(16.0)
                .child(col().w(120.0).child(label(
                    shared_word("gui.export.summary_redaction", "Redaction").as_str(),
                    13.0,
                    450.0,
                    MUTED,
                )))
                .child(
                    label(counts.as_str(), 13.0, 450.0, TEXT)
                        .grow(1.0)
                        .wrap_anywhere(),
                ),
        );
        body = body.child(grid);
    }
    if let Some(summary) = summary
        && !summary.warnings.is_empty()
    {
        let mut warnings = col().w_full().gap(2.0);
        for warning in &summary.warnings {
            warnings = warnings.child(label(warning.as_str(), 13.0, 450.0, ERROR).wrap_anywhere());
        }
        body = body.child(warnings);
    }
    if phase == "ready" && summary.is_some_and(|summary| summary.classification == "needs_review") {
        let risk = shared_word(
            "gui.export.risk",
            "I have reviewed what is kept and accept sending it.",
        );
        body = body.child(
            row()
                .key("report-risk")
                .role("checkbox")
                .checked(state.export_risk)
                .focusable(!state.export_busy)
                .disabled(state.export_busy)
                .label(risk.as_str())
                .w_full()
                .gap(8.0)
                .padding(10.0)
                .px(12.0)
                .radius(CARD_R)
                .fill(color(WASH))
                .border_sides([1.0; 4], color(AMBER_DP))
                .child(export_check_box(
                    state.export_risk,
                    false,
                    state.export_busy,
                ))
                .child(
                    label(risk.as_str(), 13.0, 450.0, TEXT)
                        .grow(1.0)
                        .wrap_anywhere(),
                )
                .on_press(State::report_toggle_risk),
        );
    }
    if phase == "uploading" {
        body = body.child(export_state_line(
            shared_word("gui.export.uploading", "Uploading...").as_str(),
            MUTED,
            true,
        ));
    }
    if phase == "uploaded"
        && let Some(receipt) = &report.receipt
    {
        let uploaded = shared_fill(
            "gui.export.uploaded",
            "Report sent. Receipt {receipt}.",
            &[("receipt", &receipt.receipt_id)],
        );
        let mut done = col()
            .w_full()
            .gap(6.0)
            .child(label(uploaded.as_str(), 13.0, 500.0, GREEN).wrap_anywhere());
        if receipt.duplicate {
            done = done.child(label(
                shared_word(
                    "gui.export.duplicate",
                    "The receiver already had this report.",
                )
                .as_str(),
                13.0,
                450.0,
                MUTED,
            ));
        }
        body = body.child(done);
    }
    if phase == "upload_failed"
        && let Some(error) = &report.error
    {
        let failed = shared_fill(
            "gui.export.upload_failed",
            "The upload failed: {error}",
            &[("error", &error.message)],
        );
        body = body.child(label(failed.as_str(), 13.0, 500.0, ERROR).wrap_anywhere());
    }
    if let Some(dir) = &report.record_dir
        && phase != "uploaded"
    {
        let kept = shared_fill(
            "gui.export.kept_local",
            "The report is kept at {dir}. Send it later with: raven trajectory upload-bug-report {id}",
            &[
                ("dir", dir),
                ("id", &report.bug_report_id.clone().unwrap_or_default()),
            ],
        );
        body = body.child(label(kept.as_str(), 13.0, 450.0, MUTED).wrap_anywhere());
    }
    if let Some(lost) = &state.export_report_lost {
        let lost_text = shared_fill(
            "gui.export.lost",
            "Could not get the progress ({error}); trying again.",
            &[("error", lost)],
        );
        body = body.child(
            row()
                .key("report-lost")
                .role("status")
                .w_full()
                .center_y()
                .gap(10.0)
                .child(
                    label(lost_text.as_str(), 13.0, 450.0, ERROR)
                        .grow(1.0)
                        .wrap_anywhere(),
                )
                .child(button(
                    "report-retry-status",
                    &shared_word("gui.export.retry_status", "Check now"),
                    false,
                    !state.export_busy,
                    State::export_requery,
                )),
        );
    }
    body
}

fn export_primary(state: &State) -> El {
    let busy = state.export_busy || state.export_working();
    match state.export_step.as_str() {
        "turns" => button(
            "export-next",
            &shared_word("gui.export.next", "Next"),
            true,
            state.export_listed && !state.export_selected.is_empty() && !state.export_busy,
            State::export_next,
        ),
        "export" => {
            let done = state
                .export_job_status
                .as_ref()
                .is_some_and(|status| status.state == "done");
            if done {
                button(
                    "export-finish-main",
                    &shared_word("gui.export.finish", "Done"),
                    true,
                    true,
                    State::dismiss_export,
                )
            } else if state.export_job.is_some() {
                button(
                    "export-retry-main",
                    &shared_word("gui.export.retry", "Try again"),
                    true,
                    !busy,
                    State::export_start,
                )
            } else {
                button(
                    "export-start-main",
                    &shared_word("gui.export.start", "Export"),
                    true,
                    !busy && !state.export_selected.is_empty(),
                    State::export_start,
                )
            }
        }
        "problem" => {
            if state.export_probe_waiting {
                button(
                    "report-start-main",
                    &shared_word(
                        "gui.export.probe_checking",
                        "Checking the bug report service...",
                    ),
                    true,
                    false,
                    |_s: &mut State| {},
                )
            } else {
                let blocked = busy
                    || state.export_description.text.trim().is_empty()
                    || state.export_selected.is_empty();
                if state.export_probe_refused() && !state.export_probe_accepted {
                    button(
                        "report-continue-main",
                        &shared_word("gui.export.probe_continue", "Continue anyway"),
                        true,
                        !blocked,
                        State::report_continue_anyway,
                    )
                } else {
                    let label = if state.export_report.is_some() && state.export_report_over() {
                        shared_word("gui.export.restart", "Start again")
                    } else {
                        shared_word("gui.export.next", "Next")
                    };
                    button(
                        "report-start-main",
                        &label,
                        true,
                        !blocked,
                        State::report_start,
                    )
                }
            }
        }
        "decide" => button(
            "report-decide-main",
            &if state.export_acting {
                shared_word("gui.export.applying", "Applying...")
            } else {
                shared_word("gui.export.next", "Next")
            },
            true,
            !state.export_acting
                && state
                    .export_report
                    .as_ref()
                    .is_some_and(|report| report.phase == "deciding")
                && state.report_acknowledged_all(),
            State::report_decide,
        ),
        _ => {
            let report = state.export_report.as_ref();
            let phase = report.map(|report| report.phase.as_str()).unwrap_or("");
            let retryable = report
                .and_then(|report| report.error.as_ref())
                .is_some_and(|error| error.retryable);
            let review = report
                .and_then(|report| report.summary.as_ref())
                .is_some_and(|summary| summary.classification == "needs_review");
            match phase {
                "uploaded" => button(
                    "report-finish-main",
                    &shared_word("gui.export.finish", "Done"),
                    true,
                    true,
                    State::dismiss_export,
                ),
                "upload_failed" if retryable => button(
                    "report-retry-main",
                    &shared_word("gui.export.retry", "Try again"),
                    true,
                    !state.export_acting && !state.export_busy,
                    State::report_retry,
                ),
                "ready" => button(
                    "report-upload-main",
                    &shared_word("gui.export.upload", "Upload"),
                    true,
                    !state.export_acting && !state.export_busy && (!review || state.export_risk),
                    State::report_upload,
                ),
                _ => button(
                    "report-upload-main",
                    &shared_word("gui.export.upload", "Upload"),
                    true,
                    false,
                    State::report_upload,
                ),
            }
        }
    }
}

pub(super) fn export_page(state: &State, layout: Layout) -> El {
    let narrow = layout.width <= 680.0;
    let stacked = narrow || state.export_flow == "report";
    let pages = state.export_pages();
    let at = pages
        .iter()
        .position(|page| *page == state.export_step)
        .unwrap_or(0);
    let title = if state.export_flow == "report" {
        shared_word("gui.export.title_report", "Report a problem")
    } else {
        shared_word("gui.export.title_export", "Export session")
    };
    let mut panel = col()
        .key("export-page")
        .role("dialog")
        .label(shared_word("gui.export.dialog", "Export session"))
        .w((layout.width * 0.94).min(960.0))
        .h((layout.visible_height() * 0.90).min(720.0))
        .radius(14.0)
        .border_sides([1.0; 4], color(RULE))
        .fill(color(PAGE));
    let mut header =
        row()
            .w_full()
            .center_y()
            .gap(14.0)
            .child(label(title.as_str(), 15.0, 600.0, TEXT));
    if pages.len() > 1 && !stacked {
        header = header.child(export_step_strip(state, &pages, narrow));
    } else {
        header = header.child(el().grow(1.0));
    }
    header = header.child(
        ghost_icon(
            "export-close",
            &icons::CLOSE,
            &shared_word("gui.export.close", "Close"),
            &shared_word("gui.export.close", "Close"),
            true,
            State::dismiss_export,
        )
        .focus_ring(2.0, -1.0, color(FOCUS_WARM)),
    );
    let mut top = col()
        .w_full()
        .pl(if narrow { 18.0 } else { 22.0 })
        .pr(16.0)
        .pt(14.0)
        .pb(12.0)
        .gap(10.0)
        .child(header);
    if stacked && pages.len() > 1 {
        top = top.child(
            row()
                .w_full()
                .child(export_step_strip(state, &pages, narrow)),
        );
    }
    panel = panel
        .child(top)
        .child(el().w_full().h(1.0).fill(color(RULE)));

    let mut main = col()
        .key("export-body")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .padding(16.0)
        .px(22.0)
        .gap(14.0)
        .scroll(ScrollSpec::default());
    if let Some(notice) = export_probe_notice(state) {
        main = main.child(notice);
    }
    main = match state.export_step.as_str() {
        "export" => main.child(export_package_step(state)),
        "problem" => main.child(export_problem_step(state)),
        "decide" => main.child(export_decide_step(state, narrow)),
        "upload" => main.child(export_upload_step(state)),
        _ => main.child(export_turns_step(state, narrow)),
    };
    panel = panel.child(main.scroll_bar_styled(overlay_bar()));

    let mut footer = row().w_full().center_y().gap(10.0).px(22.0).py(12.0);
    let done = state
        .export_job_status
        .as_ref()
        .is_some_and(|status| status.state == "done");
    let show_back = at > 0
        && !state.export_working()
        && !state.export_probe_waiting
        && !done
        && state.export_step != "decide"
        && state.export_step != "upload";
    if show_back {
        footer = footer.child(button(
            "export-back",
            &shared_word("gui.export.back", "Back"),
            false,
            !state.export_busy,
            State::export_back,
        ));
    }
    if state.export_step == "decide" {
        footer = footer.child(button(
            "export-cancel",
            &shared_word("gui.export.cancel", "Cancel"),
            false,
            true,
            State::dismiss_export,
        ));
    }
    footer = footer.child(el().grow(1.0));
    if let Some(fault) = &state.export_fault {
        footer = footer.child(
            label(
                export_fault_text(fault, &state.export_flow).as_str(),
                13.0,
                450.0,
                ERROR,
            )
            .key("export-error")
            .role("alert")
            .wrap_anywhere(),
        );
    }
    footer = footer.child(export_primary(state));
    panel = panel
        .child(el().w_full().h(1.0).fill(color(RULE)))
        .child(footer.fill(color(PANEL)));
    dialog_veil("export-veil", panel)
}
