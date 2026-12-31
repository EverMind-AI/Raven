//! Structured diff rows shared by the transcript tool cards and the workspace
//! change views, built the way the web client's hunk helpers build them.

/// One row of a diff: a context, added or removed line, a hunk header, or a
/// run of folded lines the reader can open in place.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Row {
    Context {
        text: String,
        old: Option<u32>,
        new: Option<u32>,
    },
    Added {
        text: String,
        new: Option<u32>,
    },
    Removed {
        text: String,
        old: Option<u32>,
    },
    Header {
        text: String,
    },
    Gap {
        lines: Vec<String>,
    },
}

impl Row {
    pub fn is_line(&self) -> bool {
        !matches!(self, Row::Header { .. })
    }
}

/// One hunk of a change: its rows, the counts it holds, and whether its lines
/// carry numbers on either side of the change.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Hunk {
    pub rows: Vec<Row>,
    pub added: u64,
    pub deleted: u64,
    pub numbered: bool,
}

/// The folded context of an edit: a file's opening and closing lines beyond
/// the three kept around the change collapse into gap rows.
pub fn from_edit(old_text: &str, new_text: &str) -> Hunk {
    let removed: Vec<&str> = old_text.split('\n').collect();
    let added: Vec<&str> = new_text.split('\n').collect();
    let mut head = 0;
    while head < removed.len() && head < added.len() && removed[head] == added[head] {
        head += 1;
    }
    let mut tail = 0;
    while tail < removed.len() - head
        && tail < added.len() - head
        && removed[removed.len() - 1 - tail] == added[added.len() - 1 - tail]
    {
        tail += 1;
    }
    let mut rows: Vec<Row> = Vec::new();
    let lead = &removed[..head];
    if lead.len() > CONTEXT_KEEP {
        rows.push(gap(lead[..lead.len() - CONTEXT_KEEP].to_vec()));
    }
    for line in &lead[lead.len().saturating_sub(CONTEXT_KEEP)..] {
        rows.push(context(line));
    }
    let middle_removed = &removed[head..removed.len() - tail];
    let middle_added = &added[head..added.len() - tail];
    for line in middle_removed {
        rows.push(Row::Removed {
            text: (*line).to_owned(),
            old: None,
        });
    }
    for line in middle_added {
        rows.push(Row::Added {
            text: (*line).to_owned(),
            new: None,
        });
    }
    let rest = &removed[removed.len() - tail..];
    for line in rest.iter().take(CONTEXT_KEEP) {
        rows.push(context(line));
    }
    if rest.len() > CONTEXT_KEEP {
        rows.push(gap(rest[CONTEXT_KEEP..].to_vec()));
    }
    Hunk {
        rows,
        added: middle_added.len() as u64,
        deleted: middle_removed.len() as u64,
        numbered: false,
    }
}

/// A whole file written: its first forty lines, and the rest folded.
pub fn from_write(content: &str) -> Hunk {
    let mut all: Vec<&str> = content.split('\n').collect();
    if all.len() > 1 && all.last() == Some(&"") {
        all.pop();
    }
    let rows = all
        .iter()
        .enumerate()
        .take(WRITE_CAP)
        .map(|(index, line)| Row::Added {
            text: (*line).to_owned(),
            new: Some(index as u32 + 1),
        })
        .collect();
    Hunk {
        rows: with_tail_gap(rows, &all),
        added: all.len() as u64,
        deleted: 0,
        numbered: true,
    }
}

/// A whole file removed: every line it held, deleted and numbered on the old
/// side, with the same cap as a whole file written.
pub fn from_delete(content: &str) -> Hunk {
    let mut all: Vec<&str> = content.split('\n').collect();
    if all.len() > 1 && all.last() == Some(&"") {
        all.pop();
    }
    if all.len() == 1 && all[0].is_empty() {
        all.pop();
    }
    let rows = all
        .iter()
        .enumerate()
        .take(WRITE_CAP)
        .map(|(index, line)| Row::Removed {
            text: (*line).to_owned(),
            old: Some(index as u32 + 1),
        })
        .collect();
    Hunk {
        rows: with_tail_gap(rows, &all),
        added: 0,
        deleted: all.len() as u64,
        numbered: true,
    }
}

/// A unified diff as the runtime sent it: numbered rows, no gaps.
pub fn from_unified(text: &str) -> Hunk {
    let source: Vec<&str> = text.split('\n').collect();
    let mut header = vec![false; source.len()];
    for index in 0..source.len() {
        let names_file = source[index].starts_with("--- ")
            && source[index + 1..]
                .first()
                .is_some_and(|line| line.starts_with("+++ "))
            && source
                .get(index + 2)
                .is_none_or(|line| line.starts_with("@@"));
        if names_file {
            header[index] = true;
            header[index + 1] = true;
        }
    }
    let mut rows: Vec<Row> = Vec::new();
    let mut old_no: Option<u32> = None;
    let mut new_no: Option<u32> = None;
    let mut added = 0;
    let mut deleted = 0;
    let mut numbered = false;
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
            rows.push(Row::Header {
                text: line.to_owned(),
            });
            continue;
        }
        if let Some(body) = line.strip_prefix('+') {
            numbered = true;
            let number = new_no;
            new_no = new_no.map(|no| no + 1);
            added += 1;
            rows.push(Row::Added {
                text: body.to_owned(),
                new: number,
            });
            continue;
        }
        if let Some(body) = line.strip_prefix('-') {
            numbered = true;
            let number = old_no;
            old_no = old_no.map(|no| no + 1);
            deleted += 1;
            rows.push(Row::Removed {
                text: body.to_owned(),
                old: number,
            });
            continue;
        }
        numbered = true;
        let old = old_no;
        let new = new_no;
        old_no = old_no.map(|no| no + 1);
        new_no = new_no.map(|no| no + 1);
        rows.push(Row::Context {
            text: line.strip_prefix(' ').unwrap_or(line).to_owned(),
            old,
            new,
        });
    }
    Hunk {
        rows,
        added,
        deleted,
        numbered,
    }
}

/// A hunk's rows back into unified-diff lines, the way the desk's diff pane
/// draws a change: a hunk row is kept verbatim, a gap row is dropped, and a
/// run without its own header gets one synthesised from the rows it kept.
pub fn to_unified(path: &str, hunks: &[Hunk]) -> String {
    let mut out = vec![format!("diff --git a/{path} b/{path}")];
    for hunk in hunks {
        out.extend(unified_hunk(&hunk.rows));
    }
    out.join("\n")
}

fn unified_hunk(rows: &[Row]) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut run: Vec<&Row> = Vec::new();
    let mut header: Option<String> = None;
    let flush = |out: &mut Vec<String>, run: &mut Vec<&Row>, header: &mut Option<String>| {
        if header.is_none() && run.is_empty() {
            return;
        }
        out.push(header.take().unwrap_or_else(|| synthetic_header(run)));
        for row in run.iter() {
            out.push(body_line(row));
        }
        run.clear();
    };
    for row in rows {
        match row {
            Row::Gap { .. } => {}
            Row::Header { text } => {
                flush(&mut out, &mut run, &mut header);
                header = Some(text.clone());
            }
            other => run.push(other),
        }
    }
    flush(&mut out, &mut run, &mut header);
    out
}

fn body_line(row: &Row) -> String {
    match row {
        Row::Added { text, .. } => format!("+{text}"),
        Row::Removed { text, .. } => format!("-{text}"),
        _ => format!(
            " {}",
            match row {
                Row::Context { text, .. } => text.as_str(),
                _ => "",
            }
        ),
    }
}

fn synthetic_header(run: &[&Row]) -> String {
    let old_count = run
        .iter()
        .filter(|row| matches!(row, Row::Context { .. } | Row::Removed { .. }))
        .count();
    let new_count = run
        .iter()
        .filter(|row| matches!(row, Row::Context { .. } | Row::Added { .. }))
        .count();
    let first_old = run.iter().find_map(|row| match row {
        Row::Context { old, .. } | Row::Removed { old, .. } => *old,
        _ => None,
    });
    let first_new = run.iter().find_map(|row| match row {
        Row::Context { new, .. } | Row::Added { new, .. } => *new,
        _ => None,
    });
    let old_start = first_old.unwrap_or(if old_count > 0 { 1 } else { 0 });
    let new_start = first_new.unwrap_or(if new_count > 0 { 1 } else { 0 });
    format!("@@ -{old_start},{old_count} +{new_start},{new_count} @@")
}

/// The unified diff a stored tool call carries, when it is a string or list.
pub fn from_value(value: &serde_json::Value) -> Option<String> {
    match value {
        serde_json::Value::String(text) if !text.is_empty() => Some(text.clone()),
        serde_json::Value::Array(lines) if !lines.is_empty() => Some(
            lines
                .iter()
                .map(|line| line.as_str().unwrap_or_default())
                .collect::<Vec<_>>()
                .join("\n"),
        ),
        _ => None,
    }
}

const CONTEXT_KEEP: usize = 3;
const WRITE_CAP: usize = 40;

fn context(line: &str) -> Row {
    Row::Context {
        text: line.to_owned(),
        old: None,
        new: None,
    }
}

fn gap(lines: Vec<&str>) -> Row {
    Row::Gap {
        lines: lines.into_iter().map(str::to_owned).collect(),
    }
}

fn with_tail_gap(mut rows: Vec<Row>, all: &[&str]) -> Vec<Row> {
    if all.len() > WRITE_CAP {
        rows.push(gap(all[WRITE_CAP..].to_vec()));
    }
    rows
}

fn hunk_header(line: &str) -> Option<(u32, u32)> {
    let rest = line.strip_prefix("@@ ")?;
    let mut fields = rest.split_whitespace();
    let old = fields.next()?.strip_prefix('-')?;
    let new = fields.next()?.strip_prefix('+')?;
    Some((hunk_start(old)?, hunk_start(new)?))
}

fn hunk_start(field: &str) -> Option<u32> {
    field.split(',').next()?.parse().ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_edit_folds_long_context_around_the_change() {
        let old = "1\n2\n3\n4\n5\nold\n6\n7\n8\n9\n10\n";
        let new = "1\n2\n3\n4\n5\nnew\n6\n7\n8\n9\n10\n";
        let hunk = from_edit(old, new);
        assert_eq!(hunk.added, 1);
        assert_eq!(hunk.deleted, 1);
        assert!(!hunk.numbered);
        assert_eq!(
            hunk.rows[0],
            Row::Gap {
                lines: vec!["1".into(), "2".into()]
            }
        );
        assert!(matches!(hunk.rows[1], Row::Context { ref text, .. } if text == "3"));
        assert!(
            hunk.rows
                .iter()
                .any(|row| matches!(row, Row::Removed { text, .. } if text == "old"))
        );
        assert!(matches!(hunk.rows.last(), Some(Row::Gap { lines }) if lines.len() == 3));
    }

    #[test]
    fn a_long_write_keeps_forty_lines_and_folds_the_rest() {
        let content = (1..=45)
            .map(|n| n.to_string())
            .collect::<Vec<_>>()
            .join("\n");
        let hunk = from_write(&content);
        assert_eq!(hunk.added, 45);
        assert!(hunk.numbered);
        assert_eq!(hunk.rows.len(), 41);
        assert!(matches!(hunk.rows[40], Row::Gap { ref lines } if lines.len() == 5));
    }

    #[test]
    fn hunks_rebuild_a_patch_for_the_desk_pane() {
        let hunk = from_write("a\nb\n");
        let text = to_unified("x.txt", &[hunk]);
        assert!(text.starts_with("diff --git a/x.txt b/x.txt\n@@ -0,0 +1,2 @@\n+a\n+b"));
        let edit = from_edit("1\n2\n3\n4\n5\nold\n", "1\n2\n3\n4\n5\nnew\n");
        let text = to_unified("y.txt", &[edit]);
        assert!(text.contains("+new\n"));
        assert!(text.contains("-old\n"));
        assert!(!text.contains("@@ -1,2"));
    }

    #[test]
    fn a_unified_diff_numbers_both_sides_and_skips_file_headers() {
        let hunk = from_unified("--- a/x\n+++ b/x\n@@ -1,2 +1,3 @@\n one\n-old\n+new\n+more\n");
        assert_eq!(hunk.added, 2);
        assert_eq!(hunk.deleted, 1);
        assert!(hunk.numbered);
        assert!(matches!(hunk.rows[0], Row::Header { .. }));
        assert!(
            matches!(hunk.rows[1], Row::Context { ref text, old: Some(1), new: Some(1) } if text == "one")
        );
    }
}
