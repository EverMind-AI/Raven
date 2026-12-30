//! Knowledge base management and document operations.

use super::*;

fn base(id: &str, name: &str) -> KnowledgeBase {
    KnowledgeBase {
        smart_chunking: true,
        pinned: false,
        starred: false,
        created_at: String::new(),
        id: id.into(),
        name: name.into(),
        description: String::new(),
        documents: 0,
        chunks: 0,
        embedding_provider: String::new(),
        embedding_model: "bge-m3".into(),
        top_k: 6,
        separator: "\n\n".into(),
        chunk_size: 2048,
        chunk_overlap: 215,
        table_context_size: 64,
        image_context_size: 64,
    }
}

fn doc(id: &str) -> KnowledgeDocument {
    KnowledgeDocument {
        updated_at: "2026-12-17T10:30:00Z".into(),
        id: id.into(),
        source: "notes.md".into(),
        media_type: "text/markdown".into(),
        size: 12,
        status: "indexed".into(),
        chunk_count: 1,
        error: String::new(),
        warning: String::new(),
        folder_id: String::new(),
    }
}

fn wired() -> (State, tokio::sync::mpsc::UnboundedReceiver<Action>) {
    let mut state = State::default();
    let (sender, actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    (state, actions)
}

#[test]
fn creating_a_base_validates_the_name_and_dispatches() {
    let (mut state, mut actions) = wired();
    state.open_knowledge_create();
    state.knowledge_new_name.text = "   ".into();
    state.create_knowledge_base();
    assert_eq!(state.error.as_deref(), Some("Enter a name for the base."));
    assert!(actions.try_recv().is_err());
    assert!(!state.knowledge_busy);

    state.knowledge_new_name.text = "  Research  ".into();
    state.knowledge_new_desc.text = " notes ".into();
    state.toggle_knowledge_no_embed();
    state.create_knowledge_base();
    let Action::CreateKnowledgeBase {
        name,
        description,
        embedding,
    } = actions.try_recv().expect("the create is requested")
    else {
        panic!("expected a base create");
    };
    assert_eq!(name, "Research");
    assert_eq!(description, "notes");
    assert!(!embedding);
    assert!(state.knowledge_busy);
}

#[test]
fn a_created_base_joins_the_grid_and_closes_the_form() {
    let mut state = State::default();
    state.knowledge_bases = Some(vec![base("kb-a", "Alpha")]);
    state.knowledge_base_create_open = true;
    state.knowledge_new_name.text = "Beta".into();
    state.knowledge_new_no_embed = true;
    state.knowledge_busy = true;
    let made = base("kb-b", "Beta");
    state.apply(Update::KnowledgeCreated(made), &mut Tx::default());
    assert_eq!(state.knowledge_bases.as_ref().map(Vec::len), Some(2));
    assert!(state.knowledge_base.is_none());
    assert!(state.knowledge_docs.is_none());
    assert!(!state.knowledge_base_create_open);
    assert!(!state.knowledge_new_no_embed);
    assert!(state.knowledge_new_name.text.is_empty());
    assert!(!state.knowledge_busy);
}

#[test]
fn adding_a_note_requires_a_title_and_text_then_dispatches() {
    let (mut state, mut actions) = wired();
    state.knowledge_base = Some("kb-a".into());
    state.open_knowledge_add(KnowledgeAddKind::Note);
    state.knowledge_note_title.text = "Title".into();
    state.submit_knowledge_note();
    assert_eq!(
        state.error.as_deref(),
        Some("Enter a title and the note text.")
    );
    assert!(actions.try_recv().is_err());

    state.knowledge_folder = "folder".into();
    state.knowledge_note_text.text = " Body ".into();
    state.submit_knowledge_note();
    let Action::AddKnowledgeNote {
        folder_id,
        base_id,
        title,
        text,
    } = actions.try_recv().expect("the note is requested")
    else {
        panic!("expected a note add");
    };
    assert_eq!(base_id, "kb-a");
    assert_eq!(folder_id, "folder");
    assert_eq!(title, "Title");
    assert_eq!(text, "Body");
    assert!(state.knowledge_busy);
}

#[test]
fn adding_a_url_refuses_other_schemes_and_trims_the_rest() {
    let (mut state, mut actions) = wired();
    state.knowledge_base = Some("kb-a".into());
    state.open_knowledge_add(KnowledgeAddKind::Url);
    state.knowledge_url.text = "file:///etc/passwd".into();
    state.submit_knowledge_url();
    assert_eq!(state.error.as_deref(), Some("Enter an http or https URL."));
    assert!(actions.try_recv().is_err());

    state.knowledge_url.text = "https://".into();
    state.submit_knowledge_url();
    assert_eq!(state.error.as_deref(), Some("Enter an http or https URL."));
    assert!(actions.try_recv().is_err());

    state.knowledge_url.text = " https://example.com/page ".into();
    state.submit_knowledge_url();
    let Action::AddKnowledgeUrl { base_id, url, .. } =
        actions.try_recv().expect("the page is requested")
    else {
        panic!("expected a url add");
    };
    assert_eq!(base_id, "kb-a");
    assert_eq!(url, "https://example.com/page");
}

#[test]
fn knowledge_urls_need_an_http_scheme_and_host() {
    assert!(knowledge_url_allowed("https://example.com/page"));
    assert!(knowledge_url_allowed("HTTP://example.com"));
    assert!(knowledge_url_allowed("https://user@example.com:8443/x"));
    assert!(!knowledge_url_allowed("file:///etc/passwd"));
    assert!(!knowledge_url_allowed("https://"));
    assert!(!knowledge_url_allowed("https:///path"));
    assert!(!knowledge_url_allowed("http://exa mple.com"));
}

#[test]
fn deleting_a_base_prunes_the_selection_once_it_is_gone() {
    let mut state = State::default();
    state.knowledge_bases = Some(vec![base("kb-a", "Alpha"), base("kb-b", "Beta")]);
    state.knowledge_base = Some("kb-a".into());
    state.knowledge_docs = Some(vec![doc("doc-1")]);
    state.knowledge_base_delete = Some("kb-a".into());
    state.apply(
        Update::KnowledgeBases(vec![base("kb-b", "Beta")]),
        &mut Tx::default(),
    );
    assert!(state.knowledge_base.is_none());
    assert!(state.knowledge_docs.is_none());
    assert!(state.knowledge_base_delete.is_none());
    assert!(!state.knowledge_busy);
}

#[test]
fn deleting_a_document_needs_confirmation() {
    let (mut state, mut actions) = wired();
    state.knowledge_base = Some("kb-a".into());
    state.ask_delete_knowledge_doc("doc-1");
    assert_eq!(state.knowledge_doc_delete.as_deref(), Some("doc-1"));
    assert!(actions.try_recv().is_err());
    state.confirm_delete_knowledge_doc();
    assert!(state.knowledge_doc_delete.is_none());
    let Action::DeleteKnowledgeDoc {
        base_id,
        document_id,
    } = actions.try_recv().expect("the delete is requested")
    else {
        panic!("expected a document delete");
    };
    assert_eq!(base_id, "kb-a");
    assert_eq!(document_id, "doc-1");

    state.ask_delete_knowledge_doc("doc-1");
    state.cancel_delete_knowledge_doc();
    assert!(state.knowledge_doc_delete.is_none());
}

#[test]
fn reloading_documents_closes_the_add_form_and_delete_confirm() {
    let mut state = State::default();
    state.knowledge_add_kind = Some(KnowledgeAddKind::Note);
    state.knowledge_note_title.text = "Title".into();
    state.knowledge_note_text.text = "Body".into();
    state.knowledge_doc_delete = Some("doc-1".into());
    state.knowledge_busy = true;
    state.knowledge_base = Some("kb-a".into());
    state.apply(
        Update::KnowledgeDocs("kb-a".into(), vec![doc("doc-1")]),
        &mut Tx::default(),
    );
    assert_eq!(state.knowledge_docs.as_ref().map(Vec::len), Some(1));
    assert!(state.knowledge_add_kind.is_none());
    assert!(state.knowledge_doc_delete.is_none());
    assert!(state.knowledge_note_title.text.is_empty());
    assert!(state.knowledge_note_text.text.is_empty());
    assert!(!state.knowledge_busy);
}

#[test]
fn rebuilding_a_document_dispatches_against_the_selected_base() {
    let (mut state, mut actions) = wired();
    state.knowledge_base = Some("kb-a".into());
    state.reindex_knowledge_doc("doc-9");
    let Action::ReindexKnowledgeDoc {
        base_id,
        document_id,
    } = actions.try_recv().expect("the rebuild is requested")
    else {
        panic!("expected a document rebuild");
    };
    assert_eq!(base_id, "kb-a");
    assert_eq!(document_id, "doc-9");
}

#[test]
fn creating_a_folder_requires_a_name_and_dispatches() {
    let (mut state, mut actions) = wired();
    state.knowledge_base = Some("kb-a".into());
    state.start_knowledge_folder_naming();
    state.submit_knowledge_folder();
    assert_eq!(state.error.as_deref(), Some("Enter a folder name."));
    assert!(actions.try_recv().is_err());

    state.knowledge_folder_name.text = " Specs ".into();
    state.submit_knowledge_folder();
    let Action::CreateKnowledgeFolder { base_id, name } =
        actions.try_recv().expect("the folder is requested")
    else {
        panic!("expected a folder create");
    };
    assert_eq!(base_id, "kb-a");
    assert_eq!(name, "Specs");
    assert!(state.knowledge_busy);
}

#[test]
fn deleting_the_selected_folder_returns_to_root() {
    let mut state = State::default();
    state.knowledge_folder = "f1".into();
    state.knowledge_folders = Some(vec![KnowledgeFolder {
        id: "f1".into(),
        name: "Specs".into(),
        documents: 1,
    }]);
    state.knowledge_folder_naming = true;
    state.knowledge_folder_name.text = "Extra".into();
    state.knowledge_busy = true;
    state.knowledge_base = Some("kb-a".into());
    state.apply(
        Update::KnowledgeFolders("kb-a".into(), Vec::new()),
        &mut Tx::default(),
    );
    assert!(state.knowledge_folder.is_empty());
    assert_eq!(state.knowledge_folders.as_ref().map(Vec::len), Some(0));
    assert!(!state.knowledge_folder_naming);
    assert!(state.knowledge_folder_name.text.is_empty());
    assert!(!state.knowledge_busy);
}

#[test]
fn moving_a_document_dispatches_and_closes_the_sheet() {
    let (mut state, mut actions) = wired();
    state.knowledge_base = Some("kb-a".into());
    state.open_knowledge_move("doc-1");
    state.submit_knowledge_move("f1");
    assert!(state.knowledge_move_doc.is_none());
    let Action::MoveKnowledgeDocument {
        base_id,
        document_id,
        folder_id,
    } = actions.try_recv().expect("the move is requested")
    else {
        panic!("expected a document move");
    };
    assert_eq!(base_id, "kb-a");
    assert_eq!(document_id, "doc-1");
    assert_eq!(folder_id, "f1");
}

#[test]
fn moving_into_a_new_folder_needs_a_name() {
    let (mut state, mut actions) = wired();
    state.knowledge_base = Some("kb-a".into());
    state.open_knowledge_move("doc-1");
    state.start_knowledge_move_naming();
    state.submit_knowledge_move_folder();
    assert_eq!(state.error.as_deref(), Some("Enter a folder name."));
    assert_eq!(state.knowledge_move_doc.as_deref(), Some("doc-1"));
    assert!(actions.try_recv().is_err());

    state.knowledge_move_folder_name.text = "Archive".into();
    state.submit_knowledge_move_folder();
    assert!(state.knowledge_move_doc.is_none());
    let Action::CreateFolderAndMoveDoc {
        base_id,
        document_id,
        name,
    } = actions
        .try_recv()
        .expect("the folder create and move is requested")
    else {
        panic!("expected a folder create and move");
    };
    assert_eq!(base_id, "kb-a");
    assert_eq!(document_id, "doc-1");
    assert_eq!(name, "Archive");
}

#[test]
fn selecting_a_base_resets_the_folder_filter() {
    let (mut state, mut actions) = wired();
    state.knowledge_folder = "f1".into();
    state.knowledge_folders = Some(Vec::new());
    state.open_knowledge_move("doc-1");
    state.select_knowledge_base("kb-b");
    assert!(state.knowledge_folder.is_empty());
    assert!(state.knowledge_folders.is_none());
    assert!(state.knowledge_move_doc.is_none());
    let Action::LoadKnowledgeDocs { base_id } =
        actions.try_recv().expect("the documents are requested")
    else {
        panic!("expected a document load");
    };
    assert_eq!(base_id, "kb-b");
}

#[test]
fn opening_base_settings_seeds_the_fields_and_escapes_the_separator() {
    let mut state = State::default();
    let mut alpha = base("kb-a", "Alpha");
    alpha.description = "Notes".into();
    alpha.chunk_size = 1024;
    alpha.chunk_overlap = 128;
    alpha.table_context_size = 32;
    alpha.image_context_size = 48;
    alpha.separator = "\n\n".into();
    state.knowledge_bases = Some(vec![alpha]);
    state.knowledge_base = Some("kb-a".into());
    state.open_knowledge_settings();
    assert!(state.knowledge_settings_open);
    assert_eq!(state.knowledge_set_name.text, "Alpha");
    assert_eq!(state.knowledge_set_desc.text, "Notes");
    assert_eq!(state.knowledge_set_top_k.text, "6");
    assert_eq!(state.knowledge_set_chunk_size.text, "1024");
    assert_eq!(state.knowledge_set_chunk_overlap.text, "128");
    assert_eq!(state.knowledge_set_table.text, "32");
    assert_eq!(state.knowledge_set_image.text, "48");
    assert_eq!(state.knowledge_set_separator.text, "\\n\\n");
}

#[test]
fn saving_base_settings_validates_and_dispatches() {
    let (mut state, mut actions) = wired();
    state.knowledge_bases = Some(vec![base("kb-a", "Alpha")]);
    state.knowledge_base = Some("kb-a".into());
    state.open_knowledge_settings();
    assert!(matches!(actions.try_recv(), Ok(Action::LoadModels)));
    state.knowledge_set_top_k.text = "0".into();
    state.save_knowledge_settings();
    assert_eq!(
        state.error.as_deref(),
        Some("Enter whole numbers within the allowed range.")
    );
    assert!(actions.try_recv().is_err());

    state.knowledge_set_top_k.text = "10".into();
    state.knowledge_set_chunk_size.text = "512".into();
    state.knowledge_set_chunk_overlap.text = "512".into();
    state.save_knowledge_settings();
    assert_eq!(
        state.error.as_deref(),
        Some("Chunk overlap must be smaller than the chunk size.")
    );
    assert!(actions.try_recv().is_err());

    state.knowledge_set_name.text = " Renamed ".into();
    state.knowledge_set_desc.text = " New desc ".into();
    state.knowledge_set_chunk_size.text = "1024".into();
    state.knowledge_set_chunk_overlap.text = "100".into();
    state.knowledge_set_table.text = "32".into();
    state.knowledge_set_image.text = "48".into();
    state.knowledge_set_separator.text = "\\n---\\n".into();
    state.save_knowledge_settings();
    let Action::SaveKnowledgeSettings {
        embedding: None,
        smart_chunking: true,
        rename: true,
        base_id,
        name,
        description,
        top_k,
        chunk_size,
        chunk_overlap,
        table_context_size,
        image_context_size,
        separator,
    } = actions.try_recv().expect("the settings are requested")
    else {
        panic!("expected a settings save");
    };
    assert_eq!(base_id, "kb-a");
    assert_eq!(name, "Renamed");
    assert_eq!(description, "New desc");
    assert_eq!(top_k, 10);
    assert_eq!(chunk_size, 1024);
    assert_eq!(chunk_overlap, 100);
    assert_eq!(table_context_size, 32);
    assert_eq!(image_context_size, 48);
    assert_eq!(separator, "\n---\n");
    assert!(state.knowledge_busy);
}

#[test]
fn reloading_bases_closes_the_settings_form() {
    let mut state = State::default();
    state.knowledge_bases = Some(vec![base("kb-a", "Alpha")]);
    state.knowledge_base = Some("kb-a".into());
    state.open_knowledge_settings();
    state.apply(
        Update::KnowledgeBases(vec![base("kb-a", "Renamed")]),
        &mut Tx::default(),
    );
    assert!(!state.knowledge_settings_open);
    assert!(state.knowledge_set_name.text.is_empty());
    assert!(state.knowledge_set_top_k.text.is_empty());
}

#[test]
fn card_settings_do_not_navigate_or_reset_the_chosen_account() {
    let (mut s, mut rx) = wired();
    let mut b = base("a", "Alpha");
    b.smart_chunking = false;
    b.chunk_size = 512;
    b.embedding_provider = "old".into();
    s.knowledge_bases = Some(vec![b]);
    s.open_settings_for_base("a");
    assert!(matches!(rx.try_recv(), Ok(Action::LoadModels)));
    assert!(s.knowledge_base.is_none());
    assert!(!s.kb.smart);
    s.knowledge_embedding = Some(("second".into(), "bge-m3".into()));
    s.restore_knowledge_defaults();
    s.save_knowledge_settings();
    let Action::SaveKnowledgeSettings {
        smart_chunking: true,
        rename: false,
        top_k: 6,
        chunk_size: 2048,
        chunk_overlap: 0,
        table_context_size: 64,
        image_context_size: 64,
        separator,
        embedding: Some(pair),
        ..
    } = rx.try_recv().unwrap()
    else {
        panic!("expected restored settings")
    };
    assert_eq!(separator, "\n\n");
    assert_eq!(pair, ("second".into(), "bge-m3".into()));
}

#[test]
fn indexed_bases_never_request_or_change_models() {
    let (mut s, mut rx) = wired();
    let mut b = base("a", "Alpha");
    b.chunks = 1;
    b.smart_chunking = false;
    s.knowledge_bases = Some(vec![b]);
    s.open_settings_for_base("a");
    s.knowledge_embedding = Some(("other".into(), "embed".into()));
    s.save_knowledge_settings();
    assert!(matches!(
        rx.try_recv(),
        Ok(Action::SaveKnowledgeSettings {
            embedding: None,
            smart_chunking: false,
            ..
        })
    ));
}

#[test]
fn an_old_base_uses_the_same_defaults_as_restore() {
    let b: KnowledgeBase = serde_json::from_value(json!({"id":"old"})).unwrap();
    assert_eq!(
        (
            b.top_k,
            b.chunk_size,
            b.chunk_overlap,
            b.table_context_size,
            b.image_context_size
        ),
        (6, 2048, 0, 64, 64)
    );
    assert!(b.smart_chunking);
    assert_eq!(b.separator, "\n\n");
}

#[test]
fn search_combines_with_the_selected_collection_and_view_survives_navigation() {
    let mut s = State::default();
    let mut a = base("a", "Alpha");
    a.description = "Design decisions".into();
    a.starred = true;
    s.knowledge_bases = Some(vec![a, base("b", "Design")]);
    s.kb.search = TextEdit::new("  DESIGN ");
    assert_eq!(s.visible_bases().len(), 2);
    s.knowledge_tab = knowledge::BaseTab::Starred;
    assert_eq!(s.visible_bases()[0].id, "a");
    assert_eq!(s.visible_bases().len(), 1);
    s.kb.grid = true;
    s.select_knowledge_base("a");
    s.select_knowledge_base("b");
    assert!(s.kb.grid);
}

#[test]
fn a_late_crop_cannot_replace_a_different_documents_preview() {
    let (mut s, mut rx) = wired();
    s.open_knowledge_chunks("a b");
    s.load_chunk_crop("a&b");
    s.load_chunk_crop("a&b");
    let _ = rx.try_recv();
    let _ = rx.try_recv();
    let Action::LoadChunkCrop {
        chunk_id,
        epoch,
        url,
    } = rx.try_recv().unwrap()
    else {
        panic!("expected a crop")
    };
    assert!(url.ends_with("document=a%20b&chunk=a%26b"));
    assert!(rx.try_recv().is_err());
    s.open_knowledge_chunks("second");
    s.load_chunk_crop("a&b");
    s.apply(
        Update::ChunkCrop {
            chunk_id,
            epoch,
            image: Some(demo_page_picture()),
        },
        &mut Tx::default(),
    );
    assert!(s.kb.preview.crops["a&b"].is_none());
    s.apply(
        Update::KnowledgeText {
            document_id: "a b".into(),
            text: Some("old".into()),
        },
        &mut Tx::default(),
    );
    assert!(s.kb.preview.text.is_none());
}
