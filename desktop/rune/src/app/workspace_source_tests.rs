//! Tests for workspace source behavior.

use super::*;

#[test]
fn a_file_can_be_read_as_its_own_words() {
    let mut state = State::default();
    assert!(!state.file_source);
    state.toggle_file_source();
    assert!(state.file_source);
    state.toggle_file_source();
    assert!(!state.file_source);
}

#[test]
fn another_file_starts_as_the_prose_it_is() {
    let mut state = State::default();
    state.toggle_file_source();
    state.show_workspace_text("/work/raven/notes.md".into(), "# Notes".into(), false);
    assert!(!state.file_source);
}

#[test]
fn only_a_local_gateway_is_this_desktop() {
    assert!(origin_is_local("http://127.0.0.1:18792"));
    assert!(origin_is_local("https://localhost:3000"));
    assert!(origin_is_local("http://[::1]:8765"));
    assert!(!origin_is_local("https://raven.example.com"));
    assert!(!origin_is_local("http://192.168.1.20:8765"));
    assert!(!origin_is_local(""));
}

#[test]
fn a_folder_link_is_offered_only_on_the_local_host() {
    assert!(link_visible("file:///work/raven/notes.md", false));
    assert!(!link_visible("file:///work/raven/docs/", false));
    assert!(link_visible("file:///work/raven/docs/", true));
}

#[test]
fn a_local_link_label_carries_the_file_name_when_they_differ() {
    let source = "Read [install steps](/work/raven/docs/setup.md), \
                  [setup.md](/work/raven/setup.md) or [](/work/raven/out/notes.md)";
    let edits = local_link_edits(source, true);
    assert_eq!(edits.len(), 2);
    assert_eq!(edits[0].replacement, "install steps \u{00b7} setup.md");
    assert_eq!(&source[edits[0].range.clone()], "install steps");
    assert_eq!(edits[1].replacement, "notes.md");
    assert_eq!(&source[edits[1].range.clone()], "");
}

#[test]
fn link_labels_inside_code_are_left_alone() {
    let source =
        "```\n[x](/work/raven/a.md)\n```\n`[y](/work/raven/b.md)`\n[x](/work/raven/a.md)\n";
    let edits = local_link_edits(source, true);
    assert_eq!(edits.len(), 1);
    assert_eq!(edits[0].replacement, "x \u{00b7} a.md");
    assert!(edits[0].range.start > source.find("`[y]").unwrap());
}

#[test]
fn a_folder_link_is_rewritten_only_where_it_is_offered() {
    let source = "[the folder](/work/raven/out/)";
    assert!(local_link_edits(source, false).is_empty());
    let edits = local_link_edits(source, true);
    assert_eq!(edits.len(), 1);
    assert_eq!(edits[0].replacement, "the folder \u{00b7} out");
}

#[test]
fn a_paged_document_and_an_html_page_are_named_by_their_suffix() {
    assert!(is_paged_document("/work/raven/guide.pdf"));
    assert!(is_paged_document("/work/raven/slides.PPTX"));
    assert!(is_paged_document("/work/raven/table.xlsx"));
    assert!(!is_paged_document("/work/raven/notes.md"));
    assert!(is_html_path("/work/raven/report.html"));
    assert!(is_html_path("/work/raven/index.htm"));
    assert!(!is_html_path("/work/raven/main.rs"));
}

#[test]
fn a_paged_document_asks_for_its_first_page() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.read_file("/work/raven/guide.pdf".into());
    assert_eq!(
        state.workspace_page_path.as_deref(),
        Some("/work/raven/guide.pdf")
    );
    assert!(state.workspace_page_busy);
    match actions.try_recv() {
        Ok(Action::ReadFilePage { path, page, .. }) => {
            assert_eq!(path, "/work/raven/guide.pdf");
            assert_eq!(page, 1);
        }
        _ => panic!("expected a ReadFilePage action"),
    }
    assert!(state.workspace_preview.is_none());
}

#[test]
fn the_page_the_gateway_answers_is_the_one_that_is_shown() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    state.workspace_page_path = Some("/work/raven/guide.pdf".into());
    state.workspace_page_busy = true;
    state.apply(
        Update::WorkspacePage {
            path: "/work/raven/guide.pdf".into(),
            page: 1,
            pages: Some(3),
            image: demo_picture(),
            error: None,
            gone: false,
        },
        &mut Tx::default(),
    );
    assert_eq!(state.workspace_page_count, Some(3));
    assert!(state.workspace_page_image.is_some());
    assert!(!state.workspace_page_busy);
    state.show_workspace_page(2);
    match actions.try_recv() {
        Ok(Action::ReadFilePage { page, .. }) => assert_eq!(page, 2),
        _ => panic!("expected the next page to be asked for"),
    }
    state.apply(
        Update::WorkspacePage {
            path: "/work/raven/guide.pdf".into(),
            page: 2,
            pages: None,
            image: None,
            error: None,
            gone: true,
        },
        &mut Tx::default(),
    );
    assert!(state.workspace_page_gone);
}

#[test]
fn a_stale_page_answer_is_ignored() {
    let mut state = State::default();
    state.workspace_page_path = Some("/work/raven/guide.pdf".into());
    state.apply(
        Update::WorkspacePage {
            path: "/work/raven/other.pdf".into(),
            page: 1,
            pages: Some(9),
            image: None,
            error: Some("gone".into()),
            gone: false,
        },
        &mut Tx::default(),
    );
    assert_eq!(state.workspace_page_count, None);
    assert!(state.workspace_page_error.is_none());
}

#[test]
fn a_folded_json_node_keeps_its_place_across_the_file() {
    let mut state = State::default();
    state.toggle_json_node("file\u{1f}root.0".into());
    assert!(state.workspace_json_flipped.contains("file\u{1f}root.0"));
    state.show_more_file_lines();
    assert_eq!(state.file_lines_limit, FILE_LINES_STEP * 2);
    state.show_workspace_text("/work/raven/release.json".into(), "{}".into(), false);
    assert!(state.workspace_json_flipped.is_empty());
    assert_eq!(state.file_lines_limit, FILE_LINES_STEP);
}

#[test]
fn a_folder_link_opens_only_where_the_host_is_local() {
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    let mut state = State::default();
    state.commands = Some(sender);
    let target = LinkTarget {
        path: "/work/raven/docs".into(),
        dir: true,
    };
    state.host_is_local = false;
    state.open_link_target(&target);
    assert!(actions.try_recv().is_err());
    state.host_is_local = true;
    state.open_link_target(&target);
    match actions.try_recv() {
        Ok(Action::RevealFile { path }) => assert_eq!(path, "/work/raven/docs"),
        _ => panic!("expected a RevealFile action"),
    }
}

#[test]
fn a_workspace_file_url_names_the_file_and_asks_for_scripts_when_it_may() {
    let mut state = State::default();
    state.origin = "http://127.0.0.1:18792".into();
    state.selected = Some(Session::new("demo:checks".into(), "Checks"));
    assert_eq!(
        state.workspace_file_url("/work/raven/report.html", true),
        "http://127.0.0.1:18792/file?path=%2Fwork%2Fraven%2Freport.html&session=demo%3Achecks&run=1"
    );
}
