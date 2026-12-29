//! Deterministic virtualization checks for the Rune benchmark scenes.
//!
//! These tests drive the real headless view and assert that the long
//! transcript, trajectory, block and waterfall surfaces mount only the rows
//! near the viewport. Timing and peak-RSS measurements are in
//! `scripts/bench_rune.py`; the bounds here are stable enough for CI gates.

use std::collections::{BTreeSet, HashSet};
use std::sync::atomic::{AtomicUsize, Ordering};

use raven_rune::App;

static COUNTER: AtomicUsize = AtomicUsize::new(0);

fn work_dir(name: &str) -> std::path::PathBuf {
    let index = COUNTER.fetch_add(1, Ordering::Relaxed);
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-bench-{}-{name}-{index}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the benchmark directory");
    dir
}

fn keys_in(tree: &serde_json::Value) -> Vec<String> {
    tree.get("elements")
        .and_then(serde_json::Value::as_array)
        .map(|elements| {
            elements
                .iter()
                .filter_map(|element| element.get("key").and_then(serde_json::Value::as_str))
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default()
}

fn element_count(tree: &serde_json::Value) -> usize {
    tree.get("elements")
        .and_then(serde_json::Value::as_array)
        .map(Vec::len)
        .unwrap_or_default()
}

fn run_scene(
    scene: &str,
    script: Option<&[serde_json::Value]>,
    tree_at: &[&str],
) -> Vec<serde_json::Value> {
    let dir = work_dir(scene);
    let tree = dir.join("tree.json");
    let mut args = vec![
        "--scene".to_owned(),
        scene.to_owned(),
        "--tree".to_owned(),
        tree.to_string_lossy().into_owned(),
        "--at".to_owned(),
        "0.10".to_owned(),
    ];
    if let Some(events) = script {
        let path = dir.join("script.json");
        std::fs::write(&path, serde_json::json!({"events": events}).to_string())
            .expect("write the benchmark script");
        args.push("--script".to_owned());
        args.push(path.to_string_lossy().into_owned());
    }
    if !tree_at.is_empty() {
        args.push("--tree-at".to_owned());
        args.push(tree_at.join(","));
    }
    App::new(raven_rune::headless_spec())
        .args(args)
        .try_run()
        .expect("the benchmark scene must run");
    let mut trees = Vec::new();
    if tree_at.is_empty() {
        let raw = std::fs::read_to_string(&tree).expect("read the element tree");
        trees.push(serde_json::from_str(&raw).expect("the element tree is valid JSON"));
    } else {
        for index in 0..tree_at.len() {
            let path = dir.join(format!("tree.{index}.json"));
            let raw = std::fs::read_to_string(&path)
                .unwrap_or_else(|err| panic!("read checkpoint {index}: {err}"));
            trees.push(serde_json::from_str(&raw).expect("the element tree is valid JSON"));
        }
    }
    std::fs::remove_dir_all(&dir).ok();
    trees
}

fn mounted_transcript_rows(tree: &serde_json::Value) -> BTreeSet<u64> {
    keys_in(tree)
        .iter()
        .filter_map(|key| {
            let suffix = [
                "ask-copy-",
                "reply-copy-",
                "reply-branch-",
                "markdown-",
                "date-",
            ]
            .iter()
            .find_map(|prefix| key.strip_prefix(prefix))?;
            suffix.parse::<u64>().ok()
        })
        .collect()
}

fn count_prefix(keys: &[String], prefix: &str) -> usize {
    keys.iter().filter(|key| key.starts_with(prefix)).count()
}

fn numeric_suffix(key: &str, prefix: &str) -> Option<u64> {
    key.strip_prefix(prefix)?.parse::<u64>().ok()
}

#[test]
fn a_large_transcript_mounts_only_rows_near_the_viewport() {
    let trees = run_scene("bench-transcript-2400", None, &[]);
    let rows = mounted_transcript_rows(&trees[0]);
    let elements = element_count(&trees[0]);
    let keys = keys_in(&trees[0]);
    assert!(
        !rows.is_empty() && rows.len() <= 40,
        "the 2400-entry transcript mounted {} rows: {rows:?}",
        rows.len()
    );
    assert!(rows.len() < 2400, "the transcript mounted every entry");
    assert!(
        elements <= 8000,
        "the 2400-entry transcript has {elements} elements"
    );
    let marks = count_prefix(&keys, "turn-nav-mark-");
    assert!(
        marks > 0 && marks <= 1200,
        "the turn navigator should carry at most one mark per turn, got {marks}"
    );

    let small = run_scene("bench-transcript-600", None, &[]);
    let small_rows = mounted_transcript_rows(&small[0]).len();
    assert!(
        small_rows > 0 && small_rows <= 40,
        "the 600-entry transcript mounted {small_rows} rows"
    );
    assert!(
        rows.len() <= small_rows + 8,
        "mounted rows grew from {small_rows} to {} with four times the entries",
        rows.len()
    );
}

#[test]
fn a_long_transcript_scrolls_without_mounting_the_whole_list() {
    let events: Vec<serde_json::Value> = (0..5)
        .map(|step| {
            serde_json::json!({
                "t": 0.30 + 0.40 * step as f64,
                "type": "wheel",
                "key": "conversation",
                "dy": 3200,
            })
        })
        .collect();
    let times = ["0.25", "0.65", "1.05", "1.45", "1.85", "2.25"];
    let trees = run_scene("bench-transcript-2400", Some(&events), &times);
    let mut windows = HashSet::new();
    for tree in &trees {
        let rows = mounted_transcript_rows(tree);
        let elements = element_count(tree);
        assert!(
            !rows.is_empty() && rows.len() <= 40,
            "a scroll checkpoint mounted {} rows: {rows:?}",
            rows.len()
        );
        assert!(
            elements <= 8000,
            "a scroll checkpoint has {elements} elements"
        );
        windows.insert((
            *rows.iter().next().unwrap(),
            *rows.iter().next_back().unwrap(),
        ));
    }
    assert!(
        windows.len() >= 3,
        "scrolling did not change the mounted rows: {windows:?}"
    );
}

#[test]
fn a_long_trajectory_mounts_bounded_entries_blocks_and_tabs() {
    let trees = run_scene("bench-trajectory-1200", None, &[]);
    let tree = &trees[0];
    let keys = keys_in(tree);
    let entries = keys
        .iter()
        .filter(|key| numeric_suffix(key, "trajectory-entry-").is_some())
        .count();
    let blocks = count_prefix(&keys, "trajectory-block-open-");
    let tabs = count_prefix(&keys, "trajectory-tab-");
    let elements = element_count(tree);
    assert!(
        entries > 0 && entries <= 40,
        "the 1200-entry trajectory mounted {entries} entries"
    );
    assert!(
        blocks > 0 && blocks <= 24,
        "the 240-block trajectory mounted {blocks} blocks"
    );
    assert!(
        tabs > 0 && tabs <= 24,
        "the 241-tab trajectory mounted {tabs} tabs"
    );
    assert!(
        elements <= 8000,
        "the trajectory scene has {elements} elements"
    );
}

#[test]
fn a_long_trajectory_scrolls_without_mounting_the_whole_list() {
    let events: Vec<serde_json::Value> = (0..5)
        .map(|step| {
            serde_json::json!({
                "t": 0.30 + 0.30 * step as f64,
                "type": "wheel",
                "x": 180,
                "y": 420,
                "dy": -2400,
            })
        })
        .collect();
    let times = ["0.25", "0.55", "0.85", "1.15", "1.45", "1.75"];
    let trees = run_scene("bench-trajectory-1200", Some(&events), &times);
    let mut windows = HashSet::new();
    for tree in &trees {
        let keys = keys_in(tree);
        let ids: BTreeSet<u64> = keys
            .iter()
            .filter_map(|key| numeric_suffix(key, "trajectory-entry-"))
            .collect();
        assert!(
            !ids.is_empty() && ids.len() <= 40,
            "a scroll checkpoint mounted {} entries: {ids:?}",
            ids.len()
        );
        assert!(
            element_count(tree) <= 8000,
            "a scroll checkpoint has {} elements",
            element_count(tree)
        );
        windows.insert((
            *ids.iter().next().unwrap(),
            *ids.iter().next_back().unwrap(),
        ));
    }
    assert!(
        windows.len() >= 3,
        "scrolling did not change the mounted entries: {windows:?}"
    );
}

#[test]
fn a_large_block_draws_one_chunk_and_offers_the_rest() {
    let trees = run_scene("bench-block-400", None, &[]);
    let tree = &trees[0];
    let keys = keys_in(tree);
    let messages = keys
        .iter()
        .filter(|key| numeric_suffix(key, "trajectory-msg-").is_some())
        .count();
    assert_eq!(
        messages, 200,
        "the 400-message block should draw its first 200-message chunk"
    );
    assert!(
        keys.iter()
            .any(|key| key == "trajectory-list-more-messages"),
        "the block should offer the remaining 200 messages"
    );
    assert!(
        element_count(tree) <= 12000,
        "the large block has {} elements",
        element_count(tree)
    );
}

#[test]
fn a_long_waterfall_mounts_only_the_rows_on_screen() {
    let trees = run_scene("bench-waterfall-1200", None, &[]);
    let tree = &trees[0];
    let keys = keys_in(tree);
    let rows = keys
        .iter()
        .filter(|key| {
            key.starts_with("trajectory-wf-agent-")
                || key.starts_with("trajectory-wf-turn-")
                || key.starts_with("trajectory-wf-row-")
        })
        .count();
    assert!(
        rows > 0 && rows <= 40,
        "the 1200-turn waterfall mounted {rows} rows"
    );
    assert!(
        element_count(tree) <= 8000,
        "the 1200-turn waterfall has {} elements",
        element_count(tree)
    );
}
