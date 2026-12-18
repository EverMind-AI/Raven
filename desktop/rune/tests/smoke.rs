//! Scripted GUI smoke test for the native client.
//!
//! The run drives the real view headlessly through Rune's synthetic input
//! script: it opens Settings, walks every section, then opens and closes each
//! full screen page, and it walks the three tabs of the skills page. Every
//! checkpoint writes the element tree, so the test checks what a user would
//! see at that point instead of only that the run finished.

use std::path::{Path, PathBuf};

use raven_rune::App;

/// The checkpoints the script is checked at, the keys each one must show,
/// and the keys it must not show. The times are the same ones the script
/// uses, so the trees line up with the taps that precede them.
const CHECKPOINTS: [(&str, &[&str], &[&str]); 21] = [
    (
        "0.22",
        &[
            "session-rail",
            "rail-groups",
            "session-demo:plan",
            "session-menu-panel-demo:plan",
            "session-menu-rename-demo:plan",
            "session-menu-pin-demo:plan",
            "session-menu-archive-demo:plan",
            "session-menu-delete-demo:plan",
        ],
        &[],
    ),
    (
        "0.42",
        &[
            "session-delete-demo:plan",
            "session-delete-cancel-demo:plan",
            "session-delete-confirm-demo:plan",
        ],
        &["session-menu-panel-demo:plan"],
    ),
    (
        "0.52",
        &["session-rail", "session-demo:plan"],
        &["session-delete-demo:plan", "session-menu-panel-demo:plan"],
    ),
    (
        "0.62",
        &[
            "raven-window",
            "session-rail",
            "rail-groups",
            "rail-group-pinned",
            "rail-group-pinned-fold",
            "rail-group-cron",
            "rail-group-recent",
            "rail-group-imported",
        ],
        &["session-demo:plan"],
    ),
    (
        "0.77",
        &[
            "conversation",
            "messages",
            "markdown-2",
            "ask-copy-1",
            "reply-copy-2",
            "reply-branch-2",
            "reply-copy-9",
            "delivery-toggle-3",
            "artifact-4",
            "artifact-download-4",
            "runtime-chip-5",
            "notice-6",
            "fold-11",
            "ask-clip-10",
            "ask-files-10",
            "date-10",
        ],
        &[],
    ),
    (
        "1.02",
        &["settings-shell", "settings-nav", "settings-nav-general"],
        &[],
    ),
    ("3.25", &["settings-about-page"], &[]),
    ("3.55", &["raven-window", "session-rail", "settings"], &[]),
    ("3.80", &["browser-page", "browser-close-page"], &[]),
    ("4.05", &["raven-window", "session-rail"], &[]),
    (
        "4.27",
        &["skills-page", "skills-tab-skills", "skills-list"],
        &[],
    ),
    ("4.47", &["skill-detail-page", "skill-detail-close"], &[]),
    ("4.67", &["skills-page", "skills-close"], &[]),
    (
        "4.87",
        &["skills-page", "skills-tab-tools", "tools-list"],
        &[],
    ),
    ("5.07", &["skills-page", "skills-tab-mcp", "mcp-list"], &[]),
    (
        "5.27",
        &["skills-page", "skills-tab-plugins", "plugins-list"],
        &[],
    ),
    ("6.42", &["tasks-page", "tasks-close"], &[]),
    ("8.02", &["dag-page", "dag-close"], &[]),
    ("9.87", &["raven-window", "session-rail", "settings"], &[]),
    ("10.12", &["desk-palette", "desk-panes"], &[]),
    ("10.37", &["raven-window", "session-rail"], &[]),
];

fn script_path() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("scripts/smoke.json")
}

fn tree_keys(tree: &serde_json::Value) -> Vec<String> {
    let mut keys = Vec::new();
    fn walk(node: &serde_json::Value, keys: &mut Vec<String>) {
        let Some(map) = node.as_object() else {
            return;
        };
        if let Some(key) = map.get("key").and_then(serde_json::Value::as_str) {
            keys.push(key.to_owned());
        }
        if let Some(children) = map.get("children").and_then(serde_json::Value::as_array) {
            for child in children {
                walk(child, keys);
            }
        }
    }
    if let Some(accessibility) = tree.get("accessibility") {
        walk(accessibility, &mut keys);
    }
    keys
}

#[test]
fn the_scripted_run_opens_and_closes_every_surface() {
    let dir = std::env::temp_dir().join(format!("raven-rune-smoke-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the smoke directory");
    let tree = dir.join("tree.json");
    let script = script_path();
    assert!(script.exists(), "the smoke script is missing: {script:?}");
    let times = CHECKPOINTS
        .iter()
        .map(|(time, _, _)| *time)
        .collect::<Vec<&str>>()
        .join(",");
    App::new(raven_rune::spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            times,
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted smoke run must finish");
    for (index, (time, expected, unexpected)) in CHECKPOINTS.iter().enumerate() {
        let path = dir.join(format!("tree.{index}.json"));
        let raw = std::fs::read_to_string(&path)
            .unwrap_or_else(|err| panic!("read the tree at {time}s: {err}"));
        let tree: serde_json::Value = serde_json::from_str(&raw).expect("the tree is valid JSON");
        let keys = tree_keys(&tree);
        for key in *expected {
            assert!(
                keys.iter().any(|found| found == key),
                "the tree at {time}s has no {key}: {keys:?}"
            );
        }
        for key in *unexpected {
            assert!(
                !keys.iter().any(|found| found == key),
                "the tree at {time}s still has {key}: {keys:?}"
            );
        }
    }
    std::fs::remove_dir_all(&dir).ok();
}
