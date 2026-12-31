//! Diff rendering shared by the transcript tool cards, the workspace change
//! view and the desk's change panes.

use super::*;
use crate::diff::{Hunk, Row};

/// What a line of a diff is: the file's own text, a line the change
/// added, a line it removed, or the header that opens a run of lines.
#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) enum DiffKind {
    Context,
    Added,
    Removed,
    Header,
}

/// One line of a diff: what it is, the text it holds, and the line numbers
/// it carries on either side of the change.
pub(super) struct DiffLine {
    pub(super) kind: DiffKind,
    pub(super) text: String,
    pub(super) old_no: Option<u32>,
    pub(super) new_no: Option<u32>,
}

/// The lines of a unified diff, read the way a diff reads: what each line
/// is, and the number it holds on the side of the change it belongs to.
pub(super) fn diff_rows(diff: &str) -> Vec<DiffLine> {
    let source: Vec<&str> = diff.lines().collect();
    // The `---`/`+++` pair in front of a hunk names the file, not two
    // changed lines: a removed line reading `-- note` is written `--- note`,
    // and matching on the prefix alone dropped it, row and count both.
    let mut header = vec![false; source.len()];
    for index in 0..source.len() {
        let names_file = source[index].starts_with("--- ")
            && source
                .get(index + 1)
                .is_some_and(|line| line.starts_with("+++ "))
            && source
                .get(index + 2)
                .is_none_or(|line| line.starts_with("@@"));
        if names_file {
            header[index] = true;
            header[index + 1] = true;
        }
    }
    let mut rows: Vec<DiffLine> = Vec::new();
    let mut old_no: Option<u32> = None;
    let mut new_no: Option<u32> = None;
    for (index, raw) in source.iter().enumerate() {
        if header[index] {
            continue;
        }
        let line = *raw;
        if line.starts_with("@@") {
            if let Some((old, new)) = hunk_header(line) {
                old_no = Some(old);
                new_no = Some(new);
            }
            rows.push(DiffLine {
                kind: DiffKind::Header,
                text: line.to_owned(),
                old_no: None,
                new_no: None,
            });
            continue;
        }
        if let Some(body) = line.strip_prefix('+') {
            let number = new_no;
            new_no = new_no.map(|no| no + 1);
            rows.push(DiffLine {
                kind: DiffKind::Added,
                text: body.to_owned(),
                old_no: None,
                new_no: number,
            });
            continue;
        }
        if let Some(body) = line.strip_prefix('-') {
            let number = old_no;
            old_no = old_no.map(|no| no + 1);
            rows.push(DiffLine {
                kind: DiffKind::Removed,
                text: body.to_owned(),
                old_no: number,
                new_no: None,
            });
            continue;
        }
        let old = old_no;
        let new = new_no;
        old_no = old_no.map(|no| no + 1);
        new_no = new_no.map(|no| no + 1);
        rows.push(DiffLine {
            kind: DiffKind::Context,
            text: line.strip_prefix(' ').unwrap_or(line).to_owned(),
            old_no: old,
            new_no: new,
        });
    }
    rows
}

/// The line numbers a hunk header opens at: the old side and the new side.
fn hunk_header(line: &str) -> Option<(u32, u32)> {
    let rest = line.strip_prefix("@@ ")?;
    let mut fields = rest.split_whitespace();
    let old = fields.next()?.strip_prefix('-')?;
    let new = fields.next()?.strip_prefix('+')?;
    Some((hunk_start(old)?, hunk_start(new)?))
}

/// The number a hunk header starts at, before the count of lines it holds.
fn hunk_start(field: &str) -> Option<u32> {
    field.split(',').next()?.parse().ok()
}

/// The lines of a unified diff, drawn the way a diff reads: each line
/// numbered on the side of the change it belongs to, and signed with what
/// the change did to it.
pub(super) fn diff_body(diff: &str, limit: usize) -> El {
    let rows = diff_rows(diff);
    let mut body = col().key("diff-rows").w_full().gap(0.0);
    for line in rows.iter().take(limit) {
        let (ink, sign) = match line.kind {
            DiffKind::Header => (GOLD, ""),
            DiffKind::Added => (GREEN, "+"),
            DiffKind::Removed => (ERROR, "-"),
            DiffKind::Context => (TEXT, ""),
        };
        let gutter = match line.new_no.or(line.old_no) {
            Some(no) => format!("{no:>4}"),
            None => "    ".to_owned(),
        };
        body = body.child(
            row()
                .w_full()
                .gap(6.0)
                .child(
                    text(gutter.as_str())
                        .font(TextStyle::new(10.5, 450.0).mono().lh(16.0))
                        .color(color(MUTED))
                        .w(26.0),
                )
                .child(
                    text(sign)
                        .font(TextStyle::new(11.5, 500.0).mono().lh(16.0))
                        .color(color(ink))
                        .w(10.0),
                )
                .child(
                    text(line.text.as_str())
                        .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
                        .color(color(ink))
                        .grow(1.0)
                        .min_w(0.0)
                        .wrap_anywhere()
                        .selectable(true),
                ),
        );
    }
    if rows.len() > limit {
        body = body.child(label("[diff truncated]", 11.0, 450.0, MUTED));
    }
    body
}

/// One line of a structured diff: the signed, numbered face the workspace and
/// transcript views give a context, added or removed row.
fn diff_line_el(entry: &Row, numbered: bool) -> El {
    let (ink, sign, gutter_no, text_text) = match entry {
        Row::Header { text } => (GOLD, "", None, text.as_str()),
        Row::Added { text, new } => (GREEN, "+", *new, text.as_str()),
        Row::Removed { text, old } => (ERROR, "-", *old, text.as_str()),
        Row::Context { text, old, new } => (TEXT, "", new.or(*old), text.as_str()),
        Row::Gap { .. } => (MUTED, "", None, ""),
    };
    let gutter = if numbered {
        match gutter_no {
            Some(no) => format!("{no:>4}"),
            None => "    ".to_owned(),
        }
    } else {
        "    ".to_owned()
    };
    super::row()
        .w_full()
        .gap(6.0)
        .child(
            text(gutter.as_str())
                .font(TextStyle::new(10.5, 450.0).mono().lh(16.0))
                .color(color(MUTED))
                .w(26.0),
        )
        .child(
            text(sign)
                .font(TextStyle::new(11.5, 500.0).mono().lh(16.0))
                .color(color(ink))
                .w(10.0),
        )
        .child(
            text(text_text.to_owned())
                .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
                .color(color(ink))
                .grow(1.0)
                .min_w(0.0)
                .wrap_anywhere()
                .selectable(true),
        )
}

/// A structured hunk, drawn with the gap rows the web client folds long
/// context and whole-file writes into. An expandable gap toggles its hidden
/// lines in place; a transcript gap only counts them.
pub(super) fn structured_diff(
    state: &State,
    hunks: &[Hunk],
    diff: &str,
    limit: usize,
    key_prefix: &str,
    expandable: bool,
) -> El {
    let parsed: Vec<Hunk> = if hunks.iter().any(|hunk| !hunk.rows.is_empty()) {
        hunks.to_vec()
    } else if !diff.is_empty() {
        vec![crate::diff::from_unified(diff)]
    } else {
        Vec::new()
    };
    let mut body = col().key("diff-rows").w_full().gap(0.0);
    let mut seen = 0usize;
    'hunks: for (hunk_index, hunk) in parsed.iter().enumerate() {
        if hunk_index > 0 && seen < limit {
            body = body.child(
                el().key(format!("diff-hunk-sep-{hunk_index}"))
                    .w_full()
                    .h(1.0)
                    .fill(color(RULE)),
            );
        }
        for (row_index, entry) in hunk.rows.iter().enumerate() {
            if seen >= limit {
                break 'hunks;
            }
            match entry {
                Row::Gap { lines } => {
                    seen += 1;
                    let gap_key = format!("{key_prefix}:{hunk_index}:{row_index}");
                    if expandable {
                        let open = state.diff_gaps.contains(&gap_key);
                        let count = lines.len().to_string();
                        let word = if open {
                            crate::i18n::shared_fill("gui.ws.fold_lines", &[("n", &count)])
                        } else {
                            crate::i18n::shared_fill("gui.ws.expand_lines", &[("n", &count)])
                        };
                        let gap_label = format!("\u{b7}\u{b7}\u{b7} {word} \u{b7}\u{b7}\u{b7}");
                        let action_key = gap_key.clone();
                        body = body.child(
                            super::row()
                                .key(format!("diff-gap-{gap_key}"))
                                .role("button")
                                .label(gap_label.clone())
                                .focusable(true)
                                .press_on_return()
                                .w_full()
                                .h(22.0)
                                .px(6.0)
                                .center_y()
                                .radius(4.0)
                                .hover_fill(color(WASH))
                                .child(
                                    label(gap_label, 11.0, 500.0, MUTED)
                                        .grow(1.0)
                                        .wrap_anywhere(),
                                )
                                .on_press(move |s: &mut State| {
                                    s.toggle_diff_gap(action_key.clone());
                                }),
                        );
                        if open {
                            for (hidden_index, line) in lines.iter().enumerate() {
                                if seen >= limit {
                                    break 'hunks;
                                }
                                seen += 1;
                                body = body.child(
                                    diff_line_el(
                                        &Row::Context {
                                            text: line.clone(),
                                            old: None,
                                            new: None,
                                        },
                                        hunk.numbered,
                                    )
                                    .key(format!("diff-gap-line-{gap_key}-{hidden_index}")),
                                );
                            }
                        }
                    } else {
                        body = body.child(
                            label(format!("\u{22ef} {}", lines.len()), 11.0, 450.0, MUTED)
                                .key(format!("diff-gap-{gap_key}"))
                                .px(4.0),
                        );
                    }
                }
                _ => {
                    seen += 1;
                    body = body.child(
                        diff_line_el(entry, hunk.numbered)
                            .key(format!("diff-{key_prefix}-{hunk_index}-{row_index}")),
                    );
                }
            }
        }
    }
    body
}
