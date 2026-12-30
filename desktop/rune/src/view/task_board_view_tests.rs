//! Tests for task board view behavior.

use super::{
    TaskCounts, task_board_columns, task_card_label, task_category_word, task_counts,
    task_filter_at, task_offered_filters, task_visible_cards,
};
use crate::protocol::{TaskBoardCard, TaskBoards};

fn card(session: &str, group: &str, category: &str, updated_at: i64) -> TaskBoardCard {
    TaskBoardCard {
        session_key: session.into(),
        session_title: "Chat a".into(),
        group_id: group.into(),
        title: format!("Task {group}"),
        summary: String::new(),
        status: category.into(),
        category: category.into(),
        created_at: 0,
        updated_at,
        running_since_ms: None,
        events: 1,
        sub_agents: 0,
    }
}

#[test]
fn a_card_is_named_by_its_title_category_and_conversation() {
    crate::i18n::set_language("en");
    let one = card("web:a", "g1", "needs_you", 10);
    assert_eq!(task_category_word("needs_you"), "Needs you");
    assert_eq!(task_category_word("idle"), "Idle");
    assert_eq!(task_category_word("completed"), "Completed");
    assert_eq!(task_card_label(&one), "Task g1, Needs you, Chat a");
}

#[test]
fn the_board_leaves_completed_out_until_asked_and_sorts_newest_first() {
    let board = TaskBoards {
        cards: vec![
            card("web:a", "old", "idle", 1),
            card("web:a", "done", "completed", 9),
            card("web:b", "new", "running", 5),
            card("web:a", "ask", "needs_you", 3),
        ],
        completed_count: 1,
        needs_you_count: 1,
    };
    let shown = task_visible_cards(&board, None, false);
    let ids: Vec<&str> = shown.iter().map(|c| c.group_id.as_str()).collect();
    assert_eq!(ids, vec!["new", "ask", "old"]);
    let with_completed = task_visible_cards(&board, None, true);
    let ids: Vec<&str> = with_completed.iter().map(|c| c.group_id.as_str()).collect();
    assert_eq!(ids, vec!["done", "new", "ask", "old"]);
    let narrowed = task_visible_cards(&board, Some("web:b"), false);
    let ids: Vec<&str> = narrowed.iter().map(|c| c.group_id.as_str()).collect();
    assert_eq!(ids, vec!["new"]);
}

#[test]
fn the_columns_and_chips_follow_the_completed_switch() {
    assert_eq!(
        task_board_columns(false),
        vec!["needs_you", "running", "idle"]
    );
    assert_eq!(
        task_board_columns(true),
        vec!["needs_you", "running", "idle", "completed"]
    );
    assert_eq!(
        task_offered_filters(false),
        vec!["all", "needs_you", "running", "idle"]
    );
    assert_eq!(
        task_offered_filters(true),
        vec!["all", "needs_you", "running", "idle", "completed"]
    );
}

#[test]
fn a_completed_chip_falls_back_to_all_when_the_switch_takes_it_away() {
    assert_eq!(task_filter_at("completed", false), "all");
    assert_eq!(task_filter_at("completed", true), "completed");
    assert_eq!(task_filter_at("running", false), "running");
    assert_eq!(task_filter_at("all", false), "all");
}

#[test]
fn the_counts_cover_each_category_and_all_leaves_completed_out() {
    let board = TaskBoards {
        cards: vec![
            card("web:a", "ask", "needs_you", 1),
            card("web:a", "run", "running", 2),
            card("web:a", "rest", "idle", 3),
            card("web:a", "done", "completed", 4),
        ],
        completed_count: 1,
        needs_you_count: 1,
    };
    let shown = task_visible_cards(&board, None, false);
    let counts = task_counts(&shown);
    assert_eq!(
        counts,
        TaskCounts {
            needs_you: 1,
            running: 1,
            idle: 1,
            completed: 0,
        }
    );
    let all = task_visible_cards(&board, None, true);
    let counts = task_counts(&all);
    assert_eq!(counts.completed, 1);
    assert_eq!(counts.needs_you + counts.running + counts.idle, 3);
}
