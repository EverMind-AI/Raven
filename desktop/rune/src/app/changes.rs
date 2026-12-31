//! Workspace change recording, kept in step with the web client's record:
//! tool arguments open a row before the runtime's diff arrives, and the
//! completion replaces it or adds what a command left behind.

use super::*;

/// Apply one edit the way the edit tool applies it, or nothing when the
/// body cannot be followed: no occurrence, or several without replace_all.
fn apply_edit(body: &str, old_text: &str, new_text: &str, replace_all: bool) -> Option<String> {
    let count = if old_text.is_empty() {
        0
    } else {
        body.matches(old_text).count()
    };
    if count == 0 {
        return None;
    }
    if replace_all {
        return Some(body.replace(old_text, new_text));
    }
    if count == 1 {
        return Some(body.replacen(old_text, new_text, 1));
    }
    None
}

fn argument_path(arguments: &Map<String, Value>) -> Option<String> {
    let read = |key: &str| {
        arguments
            .get(key)
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|path| !path.is_empty())
            .map(str::to_owned)
    };
    read("path").or_else(|| read("file_path"))
}

impl State {
    fn same_change_path(a: &str, b: &str) -> bool {
        a == b
            || a.strip_suffix(b).is_some_and(|head| head.ends_with('/'))
            || b.strip_suffix(a).is_some_and(|head| head.ends_with('/'))
    }

    fn find_change(&self, path: &str) -> Option<usize> {
        self.desk_changes.iter().position(|change| {
            change.turn == self.turn_index && Self::same_change_path(&change.path, path)
        })
    }

    fn change_row(&mut self, path: &str, kind: &str) -> usize {
        if let Some(index) = self.find_change(path) {
            return index;
        }
        self.desk_changes.insert(
            0,
            DeskChange {
                path: path.to_owned(),
                kind: kind.to_owned(),
                added: 0,
                deleted: 0,
                diff: String::new(),
                hunks: Vec::new(),
                body: None,
                listed: false,
                turn: self.turn_index,
            },
        );
        0
    }

    fn adopt_listing(&mut self, path: &str) {
        if let Some(index) = self.desk_changes.iter().position(|change| {
            change.turn == self.turn_index
                && change.path != path
                && change.listed
                && change.kind != "delete"
                && Self::same_change_path(&change.path, path)
        }) {
            self.desk_changes[index].path = path.to_owned();
            self.desk_changes[index].listed = false;
        }
    }

    /// Open (or fold into) a change row from a tool's own arguments, before
    /// the completion arrives: an edit carries the two texts it swaps, and a
    /// whole write carries the content it wrote.
    pub(super) fn change_tool_start(&mut self, name: &str, arguments: &Map<String, Value>) {
        let Some(path) = argument_path(arguments) else {
            return;
        };
        match name {
            "edit_file" => {
                let Some(old_text) = arguments.get("old_text").and_then(Value::as_str) else {
                    return;
                };
                let Some(new_text) = arguments.get("new_text").and_then(Value::as_str) else {
                    return;
                };
                let replace_all = arguments
                    .get("replace_all")
                    .and_then(Value::as_bool)
                    .unwrap_or(false);
                self.adopt_listing(&path);
                let index = self.change_row(&path, "edit");
                let hunk = crate::diff::from_edit(old_text, new_text);
                let change = &mut self.desk_changes[index];
                change.added += hunk.added;
                change.deleted += hunk.deleted;
                change.hunks.push(hunk);
                let followed = change
                    .body
                    .as_deref()
                    .and_then(|body| apply_edit(body, old_text, new_text, replace_all));
                change.body = followed;
            }
            "write_file" => {
                let content = arguments
                    .get("content")
                    .and_then(Value::as_str)
                    .unwrap_or("");
                let append = arguments.get("mode").and_then(Value::as_str) == Some("append");
                self.adopt_listing(&path);
                let index = self.change_row(&path, "write");
                if self.desk_changes[index].kind == "edit" {
                    self.desk_changes[index].kind = "write".into();
                }
                let hunk = crate::diff::from_write(content);
                let change = &mut self.desk_changes[index];
                change.added += hunk.added;
                change.deleted += hunk.deleted;
                change.hunks.push(hunk);
                change.body = if append {
                    change.body.as_ref().map(|body| format!("{body}{content}"))
                } else {
                    Some(content.to_owned())
                };
            }
            _ => {}
        }
    }

    /// Replace the argument-guessed hunk of an edit or write with the tool's
    /// own diff once it returns, and mark a write onto a missing file a
    /// creation.
    pub(super) fn change_tool_done(
        &mut self,
        name: &str,
        path: &str,
        diff: Option<&str>,
        created: Option<bool>,
    ) {
        if !matches!(name, "edit_file" | "write_file") || path.is_empty() {
            return;
        }
        let Some(index) = self.find_change(path) else {
            return;
        };
        if let Some(diff) = diff.filter(|diff| !diff.is_empty()) {
            let hunk = crate::diff::from_unified(diff);
            let change = &mut self.desk_changes[index];
            if let Some(stale) = change.hunks.pop() {
                change.added = change.added.saturating_sub(stale.added);
                change.deleted = change.deleted.saturating_sub(stale.deleted);
            }
            change.added += hunk.added;
            change.deleted += hunk.deleted;
            change.hunks.push(hunk);
            if !change.diff.is_empty() {
                change.diff.push('\n');
            }
            change.diff.push_str(diff);
        }
        let created = created.unwrap_or_else(|| {
            diff.is_some_and(|diff| diff.lines().any(|line| line.starts_with("@@ -0,0 ")))
        });
        if name == "write_file" && created && self.desk_changes[index].kind == "write" {
            self.desk_changes[index].kind = "add".into();
        }
    }

    /// A file a command wrote, listed by the runtime when it returned: a row
    /// this turn already holds takes the measured change as one more hunk.
    pub(super) fn change_written(&mut self, item: &crate::protocol::FileWritten) {
        let path = item.path.as_str();
        if path.is_empty() {
            return;
        }
        let hunk = item
            .diff
            .as_deref()
            .filter(|diff| !diff.is_empty())
            .map(crate::diff::from_unified);
        let added = item.added.or_else(|| hunk.as_ref().map(|hunk| hunk.added));
        let deleted = item
            .removed
            .or_else(|| hunk.as_ref().map(|hunk| hunk.deleted));
        if let Some(index) = self.find_change(path) {
            let change = &mut self.desk_changes[index];
            if let Some(hunk) = hunk
                && !change.hunks.is_empty()
                && change.kind != "delete"
            {
                change.added += added.unwrap_or(0);
                change.deleted += deleted.unwrap_or(0);
                change.hunks.push(hunk);
            }
            return;
        }
        let kind = if item.created { "add" } else { "write" };
        let index = self.change_row(path, kind);
        let change = &mut self.desk_changes[index];
        change.listed = true;
        if let Some(hunk) = hunk {
            change.hunks.push(hunk);
        }
        if let Some(added) = added {
            change.added = added;
            change.deleted = deleted.unwrap_or(0);
        } else if item.created {
            change.added = 0;
        }
    }

    /// A file the runtime saw go: a creation from this same turn cancels out,
    /// and anything else becomes a deletion row built from the text it held
    /// when the runtime captured it, or from what the turn wrote there.
    pub(super) fn change_removed(&mut self, path: &str, before: Option<&str>) {
        if path.is_empty() {
            return;
        }
        if let Some(index) = self.find_change(path) {
            if self.desk_changes[index].kind == "add" {
                self.desk_changes.remove(index);
                return;
            }
            let text = before
                .map(str::to_owned)
                .or_else(|| self.desk_changes[index].body.clone());
            let hunk = text.map(|text| crate::diff::from_delete(&text));
            let change = &mut self.desk_changes[index];
            change.kind = "delete".into();
            change.added = 0;
            if let Some(hunk) = hunk.filter(|hunk| !hunk.rows.is_empty()) {
                change.deleted = hunk.deleted;
                change.hunks = vec![hunk];
            } else {
                change.hunks.clear();
                change.deleted = 0;
            }
            return;
        }
        let index = self.change_row(path, "delete");
        let hunk = before.map(crate::diff::from_delete);
        let change = &mut self.desk_changes[index];
        change.kind = "delete".into();
        change.added = 0;
        if let Some(hunk) = hunk.filter(|hunk| !hunk.rows.is_empty()) {
            change.deleted = hunk.deleted;
            change.hunks = vec![hunk];
        }
    }
}
