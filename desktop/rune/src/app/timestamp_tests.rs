//! Tests for timestamp behavior.

use super::*;

fn stamped(role: &str, text: &str, timestamp: Option<&str>) -> StoredMessage {
    StoredMessage {
        role: role.to_owned(),
        text: Some(text.to_owned()),
        reasoning_content: None,
        tool_calls: None,
        tool_call_id: None,
        name: None,
        diff: None,
        file_removed: None,
        file_written: None,
        delegated: None,
        dag_run_id: None,
        spawn_task_id: None,
        origin: None,
        notice: None,
        timestamp: timestamp.map(str::to_owned),
    }
}

#[test]
fn the_headings_of_a_document_are_read_in_order() {
    let src = format!(
        "# Release notes\n\nSome prose.\n\n## Install\n\n\
         - The checks run on every push.\n\n{}\n# not a heading\n{}\n\n### Verify\n",
        FENCE, FENCE
    );
    let headings = markdown_headings(&src);
    assert_eq!(headings.len(), 3);
    assert_eq!(headings[0].text, "Release notes");
    assert_eq!(headings[0].level, 1);
    assert_eq!(headings[1].text, "Install");
    assert_eq!(headings[1].level, 2);
    assert_eq!(headings[2].text, "Verify");
    assert_eq!(headings[2].level, 3);
    assert!(
        src[headings[1].offset..].starts_with("## Install"),
        "the heading knows where it stands: {}",
        headings[1].offset
    );
}

#[test]
fn a_path_in_an_answer_names_the_file_it_points_at() {
    let mut state = State::default();
    state.workspace_root = Some("/work".into());
    state.record_change("/work/raven/main.rs", "write", 2, 1, None);
    let paths = PathIndex::of(&state);
    // A path under the workspace root names the file it points at.
    assert_eq!(
        paths.target("/work/raven/notes.md").as_deref(),
        Some("/work/raven/notes.md")
    );
    // A line number does not change which file it is.
    assert_eq!(
        paths.target("/work/raven/notes.md:12").as_deref(),
        Some("/work/raven/notes.md")
    );
    // The short name of a file the session changed names that file.
    assert_eq!(
        paths.target("raven/main.rs").as_deref(),
        Some("/work/raven/main.rs")
    );
    // A name that is not a file stays plain text: a chip that opens
    // onto nothing is worse than no chip.
    assert_eq!(paths.target("the checks"), None);
    assert_eq!(paths.target("not-a-file.rs"), None);
    assert_eq!(paths.target(""), None);
    // A link that carries a line number names a page, not a file.
    assert_eq!(paths.file("/work/raven/notes.md:12"), None);
    assert_eq!(
        paths.file("/work/raven/notes.md").as_deref(),
        Some("/work/raven/notes.md")
    );
    assert_eq!(paths.file("https://raven.evermind.ai/docs/checks:12"), None);
}

#[test]
fn a_link_that_hands_over_a_file_names_it() {
    // A path that ends in an extension names a file.
    assert_eq!(
        link_target("/work/raven/notes.md"),
        Some(LinkTarget {
            path: "/work/raven/notes.md".into(),
            dir: false
        })
    );
    // A path without one names a folder, and a trailing slash says so
    // outright.
    assert_eq!(
        link_target("/work/raven/"),
        Some(LinkTarget {
            path: "/work/raven".into(),
            dir: true
        })
    );
    // The home folder and a relative path are paths too.
    assert_eq!(
        link_target("~/notes/notes.md").map(|target| target.path),
        Some("~/notes/notes.md".into())
    );
    assert_eq!(
        link_target("notes/notes.md").map(|target| target.path),
        Some("notes/notes.md".into())
    );
    // A file:// link is the same path without the scheme.
    assert_eq!(
        link_target("file:///work/raven/notes.md").map(|target| target.path),
        Some("/work/raven/notes.md".into())
    );
    // A page on the web is not a path, and neither is a bare name.
    assert_eq!(link_target("https://raven.evermind.ai/docs/checks"), None);
    assert_eq!(link_target("mailto:someone@example.com"), None);
    assert_eq!(link_target("notes.md"), None);
    assert_eq!(link_target(""), None);
}

#[test]
fn a_link_says_where_it_leads_when_its_label_does_not() {
    // A page on the web says its address.
    assert_eq!(
        link_help("https://raven.evermind.ai/docs/checks").as_deref(),
        Some("https://raven.evermind.ai/docs/checks")
    );
    assert_eq!(
        link_help("http://raven.evermind.ai").as_deref(),
        Some("http://raven.evermind.ai")
    );
    // A path in the reader's own files says nothing: the chip already
    // names the thing it opens.
    assert_eq!(link_help("/work/raven/notes.md"), None);
    assert_eq!(link_help("mailto:someone@example.com"), None);
}

#[test]
fn the_notes_of_a_document_are_read_in_the_order_it_meets_them() {
    let src = concat!(
        "one[^b] two[^a] again[^b]\n\n",
        "[^a]: the a note\n",
        "[^b]: the b note\n",
    );
    let (body, notes) = split_footnotes(src);
    // A definition is not a paragraph where it was written: it is the
    // note its reference names.
    assert!(!body.contains("[^a]:"));
    assert!(!body.contains("[^b]:"));
    // The references are numbered by the order the document meets them.
    assert!(body.contains("[[1]](#fn-1)"));
    assert!(body.contains("[[2]](#fn-2)"));
    assert_eq!(notes.len(), 2);
    assert_eq!(notes[0].number, 1);
    assert_eq!(notes[0].text, "the b note");
    assert_eq!(notes[1].number, 2);
    assert_eq!(notes[1].text, "the a note");
}

#[test]
fn a_reference_a_document_does_not_carry_stays_the_words_it_was() {
    let src = concat!(
        "see[^gone] and a `[^a]` in code\n\n",
        "```md\n",
        "[^a]: not a note\n",
        "```\n\n",
        "[^a]: the note\n",
    );
    let (body, notes) = split_footnotes(src);
    assert!(body.contains("see[^gone]"));
    assert!(body.contains("`[^a]`"));
    assert!(body.contains("[^a]: not a note"));
    assert!(notes.is_empty());
}

#[test]
fn a_heading_is_named_by_the_words_it_carries() {
    let src = "# The `code` heading\n\n## Install & Verify\n\n## !!!\n";
    let headings = markdown_headings(src);
    assert_eq!(headings.len(), 3);
    // The words a reader reads, without the markup nobody sees.
    assert_eq!(headings[0].text, "The code heading");
    assert_eq!(headings[1].text, "Install & Verify");
    // The address a link may name the heading by.
    assert_eq!(heading_slug(&headings[0].text), "the-code-heading");
    assert_eq!(heading_slug(&headings[1].text), "install-verify");
    assert_eq!(heading_slug(&headings[2].text), "section");
}

#[test]
fn a_stored_message_is_remembered_by_the_row_it_opened() {
    let mut state = State::default();
    state.restore_messages(vec![
        stamped("user", "Where is the bundle key?", None),
        stamped("assistant", "It is in the host config.", None),
    ]);
    let question = state
        .message_entries
        .get(&0)
        .copied()
        .expect("the question opened a row");
    let answer = state
        .message_entries
        .get(&1)
        .copied()
        .expect("the answer opened a row");
    assert_ne!(question, answer);
    assert_eq!(
        state
            .entries
            .iter()
            .find(|entry| entry.id == question)
            .map(|entry| entry.text.as_str()),
        Some("Where is the bundle key?")
    );
    assert_eq!(
        state
            .entries
            .iter()
            .find(|entry| entry.id == answer)
            .map(|entry| entry.text.as_str()),
        Some("It is in the host config.")
    );
}

#[test]
fn a_restored_answer_keeps_the_moment_it_was_written() {
    let mut state = State::default();
    state.restore_messages(vec![stamped(
        "assistant",
        "The release checks pass.",
        Some("2026-10-30T09:28:33.706973"),
    )]);
    let when = state.entries[0].when.expect("the moment is there");
    assert_eq!(when.year, 2026);
    assert_eq!(when.month, 10);
    assert_eq!(when.day, 30);
    assert_eq!(when.hour, 9);
    assert_eq!(when.minute, 28);
}

#[test]
fn a_restored_question_keeps_its_moment_too() {
    let mut state = State::default();
    state.restore_messages(vec![stamped(
        "user",
        "how did the release go?",
        Some("2026-10-30T09:20:00"),
    )]);
    let when = state.entries[0].when.expect("the moment is there");
    assert_eq!(when.hour, 9);
    assert_eq!(when.minute, 20);
}

#[test]
fn a_message_the_server_stamped_with_nothing_carries_no_moment() {
    let mut state = State::default();
    state.restore_messages(vec![stamped("assistant", "Done.", None)]);
    assert!(state.entries[0].when.is_none());
}
