//! Tests for trajectory block behavior.

use super::*;

fn state_with_entry() -> State {
    let mut state = State::default();
    state.connection = Connection::Online;
    state.selected = Some(Session::new("s1".into(), "Session one"));
    state.trajectory_session = Some("s1".into());
    state.trajectory_detail = Some(TrajectoryDetail {
        entry_id: "entry-1".into(),
        entry_revision: 3,
        epoch: "epoch-1".into(),
        kind: "model_call".into(),
        span_name: "model.turn".into(),
        slot: "main".into(),
        operation_status: "ok".into(),
        failure_entry: false,
        integrity: Vec::new(),
        notes: Vec::new(),
        blocks: vec![TrajectoryBlockDescriptor {
            id: "block-1".into(),
            renderer: "json".into(),
            availability: "available".into(),
            preview: None,
            total_items: None,
            reason: None,
            ..Default::default()
        }],
        truncated: false,
        ..Default::default()
    });
    state
}

#[test]
fn a_block_is_read_against_the_version_of_its_entry() {
    let mut state = state_with_entry();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.open_trajectory_block("block-1");
    assert!(state.trajectory_block_busy);
    match actions.try_recv() {
        Ok(Action::LoadTrajectoryBlock {
            request: _,
            session_key,
            entry_id,
            entry_revision,
            epoch,
            block_id,
            cursor,
        }) => {
            assert_eq!(session_key, "s1");
            assert_eq!(entry_id, "entry-1");
            assert_eq!(entry_revision, 3);
            assert_eq!(epoch, "epoch-1");
            assert_eq!(block_id, "block-1");
            assert!(cursor.is_none());
        }
        _ => panic!("the block read must name the entry it belongs to"),
    }
}

#[test]
fn an_entry_without_a_version_sends_no_request() {
    let mut state = state_with_entry();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    if let Some(detail) = state.trajectory_detail.as_mut() {
        detail.epoch = String::new();
    }
    state.open_trajectory_block("block-1");
    assert!(!state.trajectory_block_busy);
    assert!(actions.try_recv().is_err());
    assert_eq!(
        state.trajectory_status.as_deref(),
        Some("This gateway does not say which version of the entry this is.")
    );
}

#[test]
fn the_body_of_a_block_is_kept_as_it_arrives() {
    let mut state = state_with_entry();
    state.apply(
        Update::TrajectoryBlock {
            request: 0,
            block_id: "block-1".into(),
            renderer: "json".into(),
            availability: "available".into(),
            integrity: Vec::new(),
            truncated: false,
            total_items: None,
            reason: None,
            data: Some(json!({"model": "raven-chat", "tokens": 812})),
            next_cursor: None,
            append: false,
        },
        &mut Tx::default(),
    );
    let body = state
        .trajectory_blocks
        .get("block-1")
        .expect("the block body is kept");
    assert_eq!(body["model"], json!("raven-chat"));
    assert_eq!(body["tokens"], json!(812));
}

#[test]
fn a_block_with_nothing_in_it_says_so() {
    let mut state = state_with_entry();
    state.apply(
        Update::TrajectoryBlock {
            request: 0,
            block_id: "block-1".into(),
            renderer: "json".into(),
            availability: "available".into(),
            integrity: Vec::new(),
            truncated: false,
            total_items: None,
            reason: Some("The gateway kept only a preview of this block.".into()),
            data: None,
            next_cursor: None,
            append: false,
        },
        &mut Tx::default(),
    );
    assert!(!state.trajectory_blocks.contains_key("block-1"));
    assert_eq!(
        state.trajectory_status.as_deref(),
        Some("The gateway kept only a preview of this block.")
    );
}

#[test]
fn another_entry_takes_the_blocks_of_the_last_one_off_the_screen() {
    let mut state = state_with_entry();
    let (sender, _actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state.trajectory_blocks.insert("block-1".into(), json!({}));
    state.select_trajectory("entry-2", 1, &mut Tx::default());
    assert!(state.trajectory_blocks.is_empty());
    state.trajectory_copied = Some("block-1".into());
    state.trajectory_copied_at = Some(10.0);
    assert!(state.poll_clock(12.5));
    assert!(state.trajectory_copied.is_none());
}

#[test]
fn a_second_page_joins_the_first() {
    let mut state = state_with_entry();
    state.apply(
        Update::TrajectoryBlock {
            request: 0,
            block_id: "block-1".into(),
            renderer: "items".into(),
            availability: "available".into(),
            integrity: Vec::new(),
            truncated: false,
            total_items: None,
            reason: None,
            data: Some(json!({"items": ["a", "b"], "offset": 0})),
            next_cursor: Some("cursor-2".into()),
            append: false,
        },
        &mut Tx::default(),
    );
    assert_eq!(
        state
            .trajectory_block_cursors
            .get("block-1")
            .map(String::as_str),
        Some("cursor-2")
    );
    state.apply(
        Update::TrajectoryBlock {
            request: 0,
            block_id: "block-1".into(),
            renderer: "items".into(),
            availability: "available".into(),
            integrity: Vec::new(),
            truncated: false,
            total_items: None,
            reason: None,
            data: Some(json!({"items": ["c"], "offset": 2})),
            next_cursor: None,
            append: true,
        },
        &mut Tx::default(),
    );
    let body = state
        .trajectory_blocks
        .get("block-1")
        .expect("the block body is kept");
    assert_eq!(body["items"], json!(["a", "b", "c"]));
    assert_eq!(body["offset"], json!(0));
    assert!(!state.trajectory_block_cursors.contains_key("block-1"));
}

#[test]
fn load_more_asks_with_the_cursor_it_holds() {
    let mut state = state_with_entry();
    let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
    state.commands = Some(sender);
    state
        .trajectory_block_cursors
        .insert("block-1".into(), "cursor-2".into());
    state.load_more_trajectory_block("block-1");
    assert!(state.trajectory_block_busy);
    match actions.try_recv() {
        Ok(Action::LoadTrajectoryBlock {
            request: _,
            block_id,
            cursor,
            ..
        }) => {
            assert_eq!(block_id, "block-1");
            assert_eq!(cursor.as_deref(), Some("cursor-2"));
        }
        _ => panic!("the next page must name the block and its cursor"),
    }
}
