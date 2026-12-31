//! Tests for diff behavior.

use super::diff_view::{DiffKind, diff_rows};

#[test]
fn a_diff_numbers_its_lines_on_both_sides() {
    let rows = diff_rows("--- notes.md\n+++ notes.md\n@@ -3,2 +3,2 @@\n keep\n-old\n+new\n");
    assert_eq!(rows.len(), 4);
    assert_eq!(rows[0].kind, DiffKind::Header);
    assert_eq!(rows[0].text, "@@ -3,2 +3,2 @@");
    assert_eq!(rows[1].kind, DiffKind::Context);
    assert_eq!(rows[1].text, "keep");
    assert_eq!(rows[1].old_no, Some(3));
    assert_eq!(rows[1].new_no, Some(3));
    assert_eq!(rows[2].kind, DiffKind::Removed);
    assert_eq!(rows[2].text, "old");
    assert_eq!(rows[2].old_no, Some(4));
    assert_eq!(rows[2].new_no, None);
    assert_eq!(rows[3].kind, DiffKind::Added);
    assert_eq!(rows[3].text, "new");
    assert_eq!(rows[3].old_no, None);
    assert_eq!(rows[3].new_no, Some(4));
}

#[test]
fn the_file_header_is_not_a_change() {
    let rows = diff_rows("--- notes.md\n+++ notes.md\n@@ -1,1 +1,1 @@\n-old\n+new\n");
    assert_eq!(rows.len(), 3);
    assert_eq!(rows[0].kind, DiffKind::Header);
    assert_eq!(rows[1].kind, DiffKind::Removed);
    assert_eq!(rows[2].kind, DiffKind::Added);
}

#[test]
fn a_removed_line_that_reads_like_a_header_is_still_a_change() {
    let rows = diff_rows("@@ -1,3 +1,3 @@\n--- note\n+++ note\n keep\n");
    assert_eq!(rows.len(), 4);
    assert_eq!(rows[1].kind, DiffKind::Removed);
    assert_eq!(rows[1].text, "-- note");
    assert_eq!(rows[2].kind, DiffKind::Added);
    assert_eq!(rows[2].text, "++ note");
}
