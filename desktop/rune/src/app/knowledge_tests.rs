//! Knowledge base selection and state updates.

use super::*;

fn wired() -> (State, tokio::sync::mpsc::UnboundedReceiver<Action>) {
    let mut state = State::default();
    let (sender, actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    (state, actions)
}

#[test]
fn ticking_a_base_points_the_conversation_at_it() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.selected = Some(Session::new("tui:1".into(), "One"));
    state.toggle_knowledge_base("kb-a");
    assert_eq!(state.knowledge_pick, vec!["kb-a".to_owned()]);
    let action = actions.try_recv().expect("the pick is written through");
    let Action::SetKnowledge { session_id, bases } = action else {
        panic!("expected the knowledge to be set");
    };
    assert_eq!(session_id, "tui:1");
    assert_eq!(bases, vec!["kb-a".to_owned()]);

    state.toggle_knowledge_base("kb-a");
    assert!(state.knowledge_pick.is_empty());
}

#[test]
fn a_conversation_without_one_leaves_the_bases_alone() {
    let mut state = State::default();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.toggle_knowledge_base("kb-a");
    assert!(state.knowledge_pick.is_empty());
    assert!(actions.try_recv().is_err());
}

#[test]
fn the_knowledge_file_picker_needs_a_gateway() {
    let mut state = State::default();
    state.knowledge_base = Some("kb-1".into());
    state.pick_knowledge_document();
    assert!(!state.knowledge_add_file_busy);
    assert_eq!(
        state.knowledge_add_file_status.as_deref(),
        Some("The gateway worker is unavailable.")
    );
}

#[test]
fn a_document_added_to_a_base_says_so() {
    let mut state = State::default();
    state.knowledge_add_file_busy = true;
    state.apply(
        Update::KnowledgeDocumentAdded(KnowledgeDocument {
            updated_at: "2026-12-17T10:30:00Z".into(),
            id: "doc-2".into(),
            source: "handbook.pdf".into(),
            media_type: "application/pdf".into(),
            size: 2048,
            status: "indexed".into(),
            chunk_count: 3,
            error: String::new(),
            warning: String::new(),
            folder_id: String::new(),
        }),
        &mut Tx::default(),
    );
    assert!(!state.knowledge_add_file_busy);
    assert_eq!(
        state.knowledge_add_file_status.as_deref(),
        Some("handbook.pdf was added.")
    );
}

#[test]
fn the_pieces_of_a_document_open_and_close_again() {
    let mut state = State::default();
    state.open_knowledge_chunks("doc-1");
    assert_eq!(state.knowledge_chunk_document.as_deref(), Some("doc-1"));
    state.close_knowledge_chunks();
    assert!(state.knowledge_chunk_document.is_none());
    assert!(state.knowledge_chunks.is_none());
}

#[test]
fn the_pieces_that_arrive_land_on_the_document_that_asked() {
    let mut state = State::default();
    state.open_knowledge_chunks("doc-1");
    state.apply(
        Update::KnowledgeChunks {
            epoch: state.chunk_panel.epoch,
            document_id: "doc-2".into(),
            chunks: Vec::new(),
            total: 0,
        },
        &mut Tx::default(),
    );
    assert!(state.knowledge_chunks.is_none());
    state.apply(
        Update::KnowledgeChunks {
            epoch: state.chunk_panel.epoch,
            document_id: "doc-1".into(),
            chunks: vec![KnowledgeChunk {
                chunk_index: 0,
                total_chunks: 1,
                text: "a piece".into(),
                layout_type: "text".into(),
                page_number: None,
                page_end: None,
                heading_path: Vec::new(),
                chunk_id: "chunk-1".into(),
                enabled: true,
                manual: false,
                has_crop: false,
                regions: Vec::new(),
            }],
            total: 1,
        },
        &mut Tx::default(),
    );
    assert_eq!(state.knowledge_chunks.as_ref().map(Vec::len), Some(1));
    assert_eq!(state.knowledge_chunk_total, 1);
}

#[test]
fn a_piece_can_be_taken_out_of_the_search_and_put_back() {
    let mut state = State::default();
    state.open_knowledge_chunks("doc-1");
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.set_knowledge_chunk_enabled("doc-1", "chunk-1", false);
    let action = actions.try_recv().expect("the switch is written through");
    let Action::KnowledgeChunks {
        document_id,
        op: ChunkOp::Switch { ids, enabled },
        ..
    } = action
    else {
        panic!("expected the piece to be switched");
    };
    assert_eq!(document_id, "doc-1");
    assert_eq!(ids, ["chunk-1"]);
    assert!(!enabled);
}

#[test]
fn removing_a_piece_asks_twice() {
    let mut state = State::default();
    state.open_knowledge_chunks("doc-1");
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.ask_delete_knowledge_chunk("chunk-1");
    assert_eq!(state.knowledge_chunk_delete.as_deref(), Some("chunk-1"));
    state.cancel_delete_knowledge_chunk();
    assert!(state.knowledge_chunk_delete.is_none());
    assert!(actions.try_recv().is_err());
    state.ask_delete_knowledge_chunk("chunk-1");
    state.confirm_delete_knowledge_chunk();
    let action = actions.try_recv().expect("the removal is written through");
    let Action::KnowledgeChunks {
        document_id,
        op: ChunkOp::Delete(ids),
        ..
    } = action
    else {
        panic!("expected the piece to be removed");
    };
    assert_eq!(document_id, "doc-1");
    assert_eq!(ids, ["chunk-1"]);
    assert!(state.knowledge_chunk_delete.is_none());
}

#[test]
fn the_demo_scene_holds_the_pieces_of_its_document() {
    let mut state = State::default();
    state.demo();
    let chunks = state
        .knowledge_chunks
        .as_ref()
        .expect("the demo scene holds the pieces of its document");
    assert_eq!(chunks.len(), 2);
    assert_eq!(chunks[0].chunk_index, 0);
    assert!(!chunks[0].text.is_empty());
}

#[test]
fn a_piece_written_by_hand_goes_into_the_index() {
    let (mut state, mut actions) = wired();
    state.open_knowledge_chunks("doc-1");
    let Action::KnowledgeChunks {
        document_id, epoch, ..
    } = actions.try_recv().unwrap()
    else {
        panic!("expected a chunk read")
    };
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::LoadKnowledgePages { .. })
    ));
    state.receive_chunks(&document_id, epoch, vec![], 0, &mut Tx::default());
    state.draft_knowledge_chunk();
    assert!(state.knowledge_chunk_drafting);
    state.knowledge_chunk_input.text = "  a paragraph nobody parsed  ".into();
    state.save_knowledge_chunk_draft();
    let Action::KnowledgeChunks {
        document_id,
        op: ChunkOp::Create(text),
        epoch,
    } = actions.try_recv().expect("the written piece is saved")
    else {
        panic!("expected the piece to be written");
    };
    assert_eq!(document_id, "doc-1");
    assert_eq!(text, "a paragraph nobody parsed");
    state.chunks_changed(&document_id, epoch, Some(1));
    assert!(!state.knowledge_chunk_drafting);
    assert!(state.knowledge_chunk_input.text.is_empty());
}

#[test]
fn a_piece_with_no_words_is_not_written() {
    let (mut state, mut actions) = wired();
    state.open_knowledge_chunks("doc-1");
    let _ = actions.try_recv();
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::LoadKnowledgePages { .. })
    ));
    state.draft_knowledge_chunk();
    state.knowledge_chunk_input.text = "   ".into();
    state.save_knowledge_chunk_draft();
    assert!(actions.try_recv().is_err());
    assert!(state.knowledge_chunk_drafting);
}

#[test]
fn a_corrected_piece_carries_its_new_words() {
    let (mut state, mut actions) = wired();
    state.open_knowledge_chunks("doc-1");
    let Action::KnowledgeChunks {
        document_id, epoch, ..
    } = actions.try_recv().unwrap()
    else {
        panic!("expected a chunk read")
    };
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::LoadKnowledgePages { .. })
    ));
    state.receive_chunks(&document_id, epoch, vec![], 0, &mut Tx::default());
    state.edit_knowledge_chunk("chunk-1", "said one way");
    assert_eq!(state.knowledge_chunk_editing.as_deref(), Some("chunk-1"));
    assert_eq!(state.knowledge_chunk_input.text, "said one way");
    state.knowledge_chunk_input.text = "said another way".into();
    state.save_knowledge_chunk_edit();
    let Action::KnowledgeChunks {
        document_id,
        op: ChunkOp::Edit { chunk_id, text },
        epoch,
    } = actions.try_recv().expect("the correction is saved")
    else {
        panic!("expected the piece to be corrected");
    };
    assert_eq!(document_id, "doc-1");
    assert_eq!(chunk_id, "chunk-1");
    assert_eq!(text, "said another way");
    state.chunks_changed(&document_id, epoch, None);
    assert!(state.knowledge_chunk_editing.is_none());
}

#[test]
fn a_dropped_correction_keeps_the_piece_as_it_was() {
    let (mut state, mut actions) = wired();
    state.open_knowledge_chunks("doc-1");
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::KnowledgeChunks { .. })
    ));
    assert!(matches!(
        actions.try_recv(),
        Ok(Action::LoadKnowledgePages { .. })
    ));
    state.edit_knowledge_chunk("chunk-1", "said one way");
    state.cancel_knowledge_chunk_edit();
    assert!(state.knowledge_chunk_editing.is_none());
    assert!(state.knowledge_chunk_input.text.is_empty());
    assert!(actions.try_recv().is_err());
}

#[test]
fn writing_and_correcting_are_one_box_at_a_time() {
    let (mut state, _actions) = wired();
    state.open_knowledge_chunks("doc-1");
    state.edit_knowledge_chunk("chunk-1", "said one way");
    state.draft_knowledge_chunk();
    assert!(state.knowledge_chunk_drafting);
    assert!(state.knowledge_chunk_editing.is_none());
    state.edit_knowledge_chunk("chunk-2", "said another way");
    assert!(!state.knowledge_chunk_drafting);
    assert_eq!(state.knowledge_chunk_editing.as_deref(), Some("chunk-2"));
}
