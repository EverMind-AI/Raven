//! Scripted GUI smoke test for the native client.
//!
//! The run drives the real view headlessly through Rune's synthetic input
//! script: it opens Settings, walks every section, then opens and closes each
//! full screen page, and it walks the four tabs of the skills page. Every
//! checkpoint writes the element tree, so the test checks what a user would
//! see at that point instead of only that the run finished.

use std::path::{Path, PathBuf};

use raven_rune::App;

/// The checkpoints the script is checked at, the keys each one must show,
/// and the keys it must not show. The times are the same ones the script
/// uses, so the trees line up with the taps that precede them.
const CHECKPOINTS: [(&str, &[&str], &[&str]); 52] = [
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
            "confirm-sheet",
            "confirm-sheet-title",
            "confirm-sheet-body",
            "confirm-sheet-cancel",
            "confirm-sheet-ok",
        ],
        &["session-menu-panel-demo:plan"],
    ),
    (
        "0.52",
        &[
            "session-rail",
            "session-demo:plan",
            "notice-6",
            "fold-11",
            "reply-copy-9",
            "reply-branch-9",
        ],
        &["confirm-sheet", "session-menu-panel-demo:plan"],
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
        "0.75",
        &[
            "conversation",
            "messages",
            "ask-clip-10",
            "ask-files-10",
            "date-10",
            "ask-copy-10",
            "turn-nav",
            "turn-nav-list",
            "turn-nav-mark-1",
            "turn-nav-mark-3",
            "turn-nav-mark-5",
            "turn-nav-mark-10",
            "turn-nav-mark-21",
        ],
        &["turn-nav-tip"],
    ),
    (
        "0.83",
        &[
            "conversation",
            "messages",
            "ask-copy-1",
            "markdown-2",
            "reply-copy-2",
            "reply-branch-2",
            "delivery-toggle-3",
            "artifact-4",
            "artifact-download-4",
            "runtime-chip-5",
        ],
        &[],
    ),
    (
        "0.87",
        &[
            "conversation",
            "messages",
            "turn-nav",
            "turn-nav-list",
            "turn-nav-mark-10",
            "turn-nav-tip",
        ],
        &[],
    ),
    (
        "1.02",
        &["settings-shell", "settings-nav", "settings-nav-general"],
        &[],
    ),
    (
        "1.52",
        &["settings-usage-page", "usage-1", "usage-custom"],
        &[],
    ),
    (
        "2.55",
        &[
            "settings-general-page",
            "language-zh",
            "language-en",
            "theme-system",
            "theme-light",
            "theme-dark",
        ],
        &["connections-page", "settings-import-export-page"],
    ),
    (
        "2.77",
        &[
            "settings-archive-page",
            "archive-list",
            "archive-auto-row",
            "archive-auto-switch",
        ],
        &[],
    ),
    (
        "3.25",
        &[
            "settings-about-page",
            "about-reveal-config",
            "about-reveal-workspace",
            "about-open-repo",
        ],
        &[],
    ),
    ("3.55", &["raven-window", "session-rail", "settings"], &[]),
    ("3.80", &["browser-page", "browser-pages", "ws-close"], &[]),
    ("4.05", &["raven-window", "session-rail"], &["browser-page"]),
    (
        "4.27",
        &[
            "skills-page",
            "skills-tab-skills",
            "skills-list",
            "skills-view-tabs",
            "skills-view-all",
            "skills-view-hub",
            "skill-toolbar",
            "skill-filters",
            "skill-filter-all",
            "skill-filter-builtin",
            "skill-filter-global",
            "skill-filter-project",
            "skill-search",
            "skill-add",
            "skill-section-builtin",
            "skill-card-note-taking",
            "skill-open-note-taking",
            "skill-switch-note-taking",
            "skill-section-global",
            "skill-card-pdf-review",
            "skill-open-pdf-review",
            "skill-switch-pdf-review",
            "skill-section-project",
            "skill-project-empty",
        ],
        &[],
    ),
    (
        "4.47",
        &[
            "skill-detail-page",
            "skill-detail-close",
            "skill-detail-name",
            "skill-detail-tags",
            "skill-detail-switch",
            "skill-detail-done",
        ],
        &[],
    ),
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
    (
        "5.56",
        &[
            "skills-page",
            "skills-list",
            "skill-filter-global",
            "skill-section-global",
            "skill-card-pdf-review",
        ],
        &[
            "skill-card-note-taking",
            "skill-section-builtin",
            "skill-section-project",
        ],
    ),
    (
        "5.92",
        &[
            "workspace-page",
            "ws-close",
            "workspace-tabs",
            "workspace-tab-changes",
            "workspace-tab-files",
            "workspace-files",
            "workspace-preview",
            "workspace-copy",
            "workspace-reveal",
            "workspace-open",
        ],
        &[],
    ),
    (
        "6.20",
        &["raven-window", "session-rail"],
        &["workspace-page"],
    ),
    (
        "6.55",
        &[
            "tasks-page",
            "tasks-close",
            "task-cards",
            "task-open-demo:checks-g1",
            "task-thread-demo:checks-g1",
            "task-question-g1-0",
            "task-question-ignore-g1-0",
            "tasks-toolbar",
            "task-session-select",
        ],
        &["tasks-view-groups", "tasks-view-tasks"],
    ),
    ("7.00", &["memory-page", "memory-close"], &["tasks-page"]),
    (
        "7.61",
        &[
            "knowledge-page",
            "knowledge-new-base",
            "knowledge-close",
            "knowledge-grid",
            "knowledge-card-demo",
            "knowledge-star-demo",
            "knowledge-base-more-demo",
            "kb-tab_all",
            "kb-tab_recent",
            "kb-tab_starred",
            "knowledge-library-search",
        ],
        &[],
    ),
    ("8.08", &["task-fork-3", "desk-pane-3-close"], &["dag-page"]),
    (
        "8.68",
        &["subagents-page", "ws-close"],
        &["subagents-tabs", "subagents-tab-calls"],
    ),
    (
        "8.94",
        &["raven-window", "session-rail"],
        &["subagents-page"],
    ),
    (
        "9.12",
        &[
            "extagents-page",
            "extagents-close",
            "hub-head",
            "extagents-tabs",
            "extagents-tab-agents",
            "extagents-tab-machines",
            "extagents-grid",
            "agent-filter-all",
            "agent-claude_code",
            "agent-codex",
        ],
        &[],
    ),
    (
        "9.37",
        &["raven-window", "session-rail"],
        &["extagents-page"],
    ),
    (
        "9.62",
        &[
            "trajectory-page",
            "trajectory-island",
            "trajectory-wf",
            "trajectory-wf-stats",
            "trajectory-wf-agent-main",
            "trajectory-wf-agent-agent:coder-1",
            "trajectory-details",
            "trajectory-overview",
            "trajectory-info-type",
        ],
        &[],
    ),
    (
        "9.87",
        &["raven-window", "session-rail", "settings"],
        &["trajectory-page"],
    ),
    ("10.12", &["desk-palette", "desk-panes"], &[]),
    (
        "10.37",
        &["raven-window", "session-rail"],
        &["desk-palette"],
    ),
    (
        "10.85",
        &[
            "settings-cron-page",
            "cron-list",
            "cron-search",
            "cron-new",
            "cron-digest",
            "cron-standup",
        ],
        &["cron-form"],
    ),
    (
        "11.05",
        &[
            "settings-cron-page",
            "cron-form",
            "cron-name",
            "cron-message",
            "cron-at",
            "cron-freq-hour-1",
            "cron-freq-hour-6",
            "cron-freq-day",
            "cron-freq-week",
            "cron-freq-month",
            "cron-freq-once",
            "cron-freq-cron",
            "cron-save",
            "cron-cancel",
            "cron-run",
            "cron-session",
            "cron-toggle",
            "cron-delete",
            "cron-history-0",
            "cron-history-1",
        ],
        &["cron-create", "cron-dow-0", "cron-dom", "cron-expr"],
    ),
    (
        "11.35",
        &[
            "cron-form",
            "cron-at",
            "cron-dow-0",
            "cron-dow-3",
            "cron-dow-6",
        ],
        &["cron-dom", "cron-expr", "cron-at-local"],
    ),
    (
        "11.65",
        &["cron-form", "cron-at", "cron-dom"],
        &["cron-dow-0", "cron-expr"],
    ),
    (
        "11.85",
        &["cron-form", "cron-expr", "cron-expr-echo"],
        &["cron-at", "cron-dom", "cron-dow-0"],
    ),
    (
        "12.05",
        &[
            "cron-form",
            "cron-name",
            "cron-message",
            "cron-at",
            "cron-create",
        ],
        &[
            "cron-save",
            "cron-run",
            "cron-session",
            "cron-delete",
            "cron-history-0",
            "cron-expr",
            "cron-dow-0",
        ],
    ),
    (
        "13.00",
        &[
            "extagents-page",
            "hub-veil",
            "agent-detail",
            "agent-sheet-close",
            "agent-note",
            "agent-note-title",
            "agent-note-lead",
            "agent-note-raw",
            "agent-note-actions",
            "agent-hand-raven",
            "agent-description",
            "agent-field-description",
            "agent-description-hint",
            "agent-connect",
        ],
        &[
            "agent-api-key",
            "agent-field-key",
            "agent-model-list",
            "machines-module",
        ],
    ),
    (
        "13.55",
        &["extagents-grid", "agent-filter-missing", "agent-gemini_cli"],
        &[
            "agent-claude_code",
            "agent-codex",
            "agent-gpt_agent",
            "agent-mira_agent",
            "agent-detail",
        ],
    ),
    (
        "13.80",
        &[
            "agent-detail",
            "agent-sheet-close",
            "agent-stat",
            "agent-recheck",
            "agent-field-where",
            "agent-where-chips",
            "agent-where-local",
            "agent-where-lab-box",
            "agent-where-gpu-box",
            "agent-about",
        ],
        &[
            "agent-install-block",
            "agent-model-toggle",
            "agent-api-key",
            "agent-field-key",
        ],
    ),
    (
        "14.55",
        &[
            "agent-detail",
            "agent-sheet-close",
            "agent-stat",
            "agent-field-description",
            "agent-description",
            "agent-description-hint",
            "agent-field-model",
            "agent-model-toggle",
            "agent-model-refresh",
            "agent-model-clear",
            "agent-disconnect",
            "agent-test",
            "agent-sheet-group",
        ],
        &[
            "agent-model-list",
            "agent-install",
            "agent-recheck",
            "agent-field-where",
        ],
    ),
    (
        "14.90",
        &[
            "agent-detail",
            "agent-field-model",
            "agent-model-picker",
            "agent-model-list",
            "agent-model-provider-OpenAI",
            "agent-model-provider-Anthropic",
            "agent-model-gpt-5",
            "agent-model-clear",
        ],
        &["agent-install", "agent-model-claude-sonnet"],
    ),
    (
        "15.20",
        &["agent-detail", "agent-field-model", "agent-model-toggle"],
        &["agent-model-list"],
    ),
    (
        "15.72",
        &[
            "extagents-page",
            "hub-head",
            "extagents-tab-machines",
            "machines-module",
            "machines-toolbar",
            "machines-register",
            "machines-grid",
            "machine-lab-box",
            "machine-gpu-box",
            "machine-register-card",
        ],
        &["machine-detail", "machine-form", "agent-detail"],
    ),
    (
        "15.98",
        &[
            "machine-detail",
            "machine-sheet-close",
            "machine-detail-id",
            "machine-detail-transport",
            "machine-detail-auth",
            "machine-detail-node",
            "machine-detail-agents",
            "machine-detail-paths",
            "machine-detail-problems",
            "machine-detail-probe",
            "machine-detail-doctor",
            "machine-detail-remove",
            "machine-connect-open",
            "machine-next-note",
        ],
        &["machine-form", "machine-connect"],
    ),
    (
        "16.25",
        &[
            "machines-grid",
            "machine-lab-box",
            "machine-gpu-box",
            "machines-register",
        ],
        &["machine-detail", "machine-form"],
    ),
    (
        "16.55",
        &[
            "machine-form",
            "machine-form-close",
            "machine-form-name",
            "machine-form-id",
            "machine-form-host",
            "machine-form-port",
            "machine-form-user",
            "machine-form-auth",
            "machine-form-auth-key",
            "machine-form-auth-password",
            "machine-form-key",
            "machine-form-paths",
            "machine-form-submit",
            "machine-local-keys",
            "machine-key-~/.ssh/id_ed25519",
            "machine-key-~/.ssh/id_rsa",
        ],
        &["machine-detail"],
    ),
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

fn tree_value(tree: &serde_json::Value, key: &str) -> Option<String> {
    fn walk(node: &serde_json::Value, key: &str) -> Option<String> {
        let Some(map) = node.as_object() else {
            return None;
        };
        if map.get("key").and_then(serde_json::Value::as_str) == Some(key) {
            return map
                .get("value")
                .and_then(serde_json::Value::as_str)
                .map(|value| value.to_owned());
        }
        if let Some(children) = map.get("children").and_then(serde_json::Value::as_array) {
            for child in children {
                if let Some(found) = walk(child, key) {
                    return Some(found);
                }
            }
        }
        None
    }
    walk(tree.get("accessibility")?, key)
}

/// The accessible name an element carries: what a reader of the window
/// hears for it.
fn tree_name(tree: &serde_json::Value, key: &str) -> Option<String> {
    fn walk(node: &serde_json::Value, key: &str) -> Option<String> {
        let Some(map) = node.as_object() else {
            return None;
        };
        if map.get("key").and_then(serde_json::Value::as_str) == Some(key) {
            return map
                .get("name")
                .and_then(serde_json::Value::as_str)
                .map(|name| name.to_owned());
        }
        if let Some(children) = map.get("children").and_then(serde_json::Value::as_array) {
            for child in children {
                if let Some(found) = walk(child, key) {
                    return Some(found);
                }
            }
        }
        None
    }
    walk(tree.get("accessibility")?, key)
}

/// Every name in the tree, so a test can say what the reader does not
/// see as well as what they do.
fn tree_names(tree: &serde_json::Value) -> Vec<String> {
    fn walk(node: &serde_json::Value, names: &mut Vec<String>) {
        let Some(map) = node.as_object() else {
            return;
        };
        if let Some(name) = map.get("name").and_then(serde_json::Value::as_str) {
            names.push(name.to_owned());
        }
        if let Some(children) = map.get("children").and_then(serde_json::Value::as_array) {
            for child in children {
                walk(child, names);
            }
        }
    }
    let mut names = Vec::new();
    if let Some(accessibility) = tree.get("accessibility") {
        walk(accessibility, &mut names);
    }
    names
}

/// Whether any element of the tree carries a name with this text in it.
fn tree_has_name(tree: &serde_json::Value, needle: &str) -> bool {
    fn walk(node: &serde_json::Value, needle: &str) -> bool {
        let Some(map) = node.as_object() else {
            return false;
        };
        if map
            .get("name")
            .and_then(serde_json::Value::as_str)
            .is_some_and(|name| name.contains(needle))
        {
            return true;
        }
        if let Some(children) = map.get("children").and_then(serde_json::Value::as_array) {
            return children.iter().any(|child| walk(child, needle));
        }
        false
    }
    walk(
        tree.get("accessibility")
            .unwrap_or(&serde_json::Value::Null),
        needle,
    )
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
    App::new(raven_rune::headless_spec())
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
        assert_eq!(
            tree["warnings"],
            serde_json::json!([]),
            "the tree at {time}s has layout warnings"
        );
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
        if *time == "0.42" {
            let panel = element_rect(&tree, "confirm-sheet").unwrap();
            for key in ["confirm-sheet-cancel", "confirm-sheet-ok"] {
                let button = element_rect(&tree, key).unwrap();
                assert!(
                    button[0] >= panel[0] && button[0] + button[2] <= panel[0] + panel[2],
                    "{key} extends beyond the confirmation sheet: {button:?} in {panel:?}"
                );
            }
            assert!(tree_has_name(&tree, "Delete session"));
            assert!(tree_has_name(
                &tree,
                "\"Plan the next release\" will be deleted from disk. There is no undo."
            ));
        }
        if *time == "0.75" {
            let reading =
                element_rect(&tree, "turn-nav-bar-21").expect("the last turn's mark is laid out");
            let resting =
                element_rect(&tree, "turn-nav-bar-1").expect("the first turn's mark is laid out");
            assert!(
                (reading[2] - 16.0).abs() < 0.5,
                "the turn being read wears the wide mark, got {}",
                reading[2]
            );
            assert!(
                (resting[2] - 8.0).abs() < 0.5,
                "a resting mark stays short, got {}",
                resting[2]
            );
            let accessibility = tree
                .get("accessibility")
                .expect("the tree carries accessibility nodes");
            let current = a11y_node(accessibility, "turn-nav-mark-21")
                .expect("the turn being read has a mark node");
            assert_eq!(
                current.get("current").and_then(serde_json::Value::as_str),
                Some("true"),
                "the turn being read is marked current"
            );
            let first = a11y_node(accessibility, "turn-nav-mark-1")
                .expect("the first turn has a mark node");
            assert!(
                first.get("current").is_none(),
                "a turn not being read is not marked current"
            );
        }
        if *time == "0.83" {
            // The reader is at the top of the transcript now, so the turn
            // being read is the first one. The mark itself is measured
            // through the current turn, not its width: the pointer is over
            // the last mark, and a hovered mark grows while it is hovered.
            let accessibility = tree
                .get("accessibility")
                .expect("the tree carries accessibility nodes");
            let first = a11y_node(accessibility, "turn-nav-mark-1")
                .expect("the first turn has a mark node");
            assert_eq!(
                first.get("current").and_then(serde_json::Value::as_str),
                Some("true"),
                "the first turn is the one being read at the top of the transcript"
            );
            let last = a11y_node(accessibility, "turn-nav-mark-21")
                .expect("the last turn has a mark node");
            assert!(
                last.get("current").is_none(),
                "the last turn is not the one being read at the top of the transcript"
            );
        }
    }
    std::fs::remove_dir_all(&dir).ok();
}

fn a11y_node<'a>(node: &'a serde_json::Value, key: &str) -> Option<&'a serde_json::Value> {
    let map = node.as_object()?;
    if map.get("key").and_then(serde_json::Value::as_str) == Some(key) {
        return Some(node);
    }
    if let Some(children) = map.get("children").and_then(serde_json::Value::as_array) {
        for child in children {
            if let Some(found) = a11y_node(child, key) {
                return Some(found);
            }
        }
    }
    None
}

fn a11y_bounds(tree: &serde_json::Value, key: &str) -> Option<[f64; 4]> {
    let accessibility = tree.get("accessibility")?;
    let node = a11y_node(accessibility, key)?;
    let bounds = node.get("bounds")?.as_array()?;
    if bounds.len() != 4 {
        return None;
    }
    Some([
        bounds[0].as_f64()?,
        bounds[1].as_f64()?,
        bounds[2].as_f64()?,
        bounds[3].as_f64()?,
    ])
}

fn element_help(tree: &serde_json::Value, key: &str) -> Option<String> {
    let elements = tree.get("elements")?.as_array()?;
    let element = elements
        .iter()
        .find(|element| element.get("key").and_then(serde_json::Value::as_str) == Some(key))?;
    element
        .get("help")
        .and_then(serde_json::Value::as_str)
        .map(str::to_owned)
}

fn element_rect(tree: &serde_json::Value, key: &str) -> Option<[f64; 4]> {
    let elements = tree.get("elements")?.as_array()?;
    let element = elements
        .iter()
        .find(|element| element.get("key").and_then(serde_json::Value::as_str) == Some(key))?;
    let rect = element.get("rect")?.as_array()?;
    if rect.len() != 4 {
        return None;
    }
    Some([
        rect[0].as_f64()?,
        rect[1].as_f64()?,
        rect[2].as_f64()?,
        rect[3].as_f64()?,
    ])
}

#[test]
fn a_turn_nav_mark_brings_its_question_to_the_top() {
    let dir = std::env::temp_dir().join(format!("raven-rune-nav-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the nav directory");
    let tree = dir.join("tree.json");
    let script = dir.join("nav.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "turn-nav-mark-1"}]}"#,
    )
    .expect("write the nav script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.40".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted nav run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the nav tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the nav tree is valid JSON");
    let header = element_rect(&tree, "chat-header").expect("the header is laid out");
    let question = element_rect(&tree, "1").expect("the first question is mounted");
    let offset = question[1] - header[1] - header[3];
    assert!(
        (offset - 16.0).abs() <= 6.0,
        "the mark lands the question near the top of the transcript: offset {offset}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_project_folder_browser_opens_from_the_skills_page() {
    let dir = std::env::temp_dir().join(format!("raven-rune-browse-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the browser directory");
    let tree = dir.join("tree.json");
    let script = dir.join("browse.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "skills"}, {"t": 0.35, "type": "wheel", "key": "skills-list", "dy": -500}, {"t": 0.55, "type": "tap", "key": "skill-project-choose"}]}"#,
    )
    .expect("write the browser script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.95".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted browser run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the browser tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the browser tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "skills-page",
        "skill-project-empty",
        "skill-project-choose",
        "skill-project-browser",
        "skill-project-browser-nav",
        "skill-project-home",
        "skill-project-up",
        "skill-project-path",
        "skill-project-back",
        "skill-project-use",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the browser tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn an_mcp_server_opens_its_detail_page() {
    let dir = std::env::temp_dir().join(format!("raven-rune-mcp-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the mcp directory");
    let tree = dir.join("tree.json");
    let script = dir.join("mcp.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "skills"}, {"t": 0.35, "type": "tap", "key": "skills-tab-mcp"}, {"t": 0.60, "type": "tap", "key": "mcp-open-docs"}]}"#,
    )
    .expect("write the mcp script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.95".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted mcp run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the mcp tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the mcp tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "mcp-detail-page",
        "mcp-detail-name",
        "mcp-detail-tags",
        "mcp-detail-status",
        "mcp-detail-switch",
        "mcp-detail-close",
        "mcp-detail-error",
        "mcp-detail-retry",
        "mcp-detail-auth-row",
        "mcp-detail-reauth",
        "mcp-detail-revoke",
        "mcp-detail-done",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the mcp detail tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_tools_tab_groups_tools_and_opens_a_web_tool() {
    let dir = std::env::temp_dir().join(format!("raven-rune-tools-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the tools directory");
    let tree = dir.join("tree.json");
    let script = dir.join("tools.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "skills"}, {"t": 0.35, "type": "tap", "key": "skills-tab-tools"}, {"t": 0.60, "type": "tap", "key": "tool-open-web_search"}, {"t": 0.90, "type": "tap", "key": "tool-web-vendor"}]}"#,
    )
    .expect("write the tools script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.50,1.15".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted tools run must finish");
    let list_raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the tools tree");
    let list_tree: serde_json::Value =
        serde_json::from_str(&list_raw).expect("the tools tree is valid JSON");
    let list_keys = tree_keys(&list_tree);
    for key in [
        "skills-page",
        "skills-tab-tools",
        "tools-list",
        "tool-featured",
        "tool-card-web_search",
        "tool-open-web_search",
        "tool-switch-web_search",
        "tool-card-image_generate",
        "tool-matrix",
        "tool-groups",
        "tool-group-all",
        "tool-search",
        "tool-row-read_file",
        "tool-toggle-read_file",
    ] {
        assert!(
            list_keys.iter().any(|found| found == key),
            "the tools tree has no {key}: {list_keys:?}"
        );
    }
    let detail_raw =
        std::fs::read_to_string(dir.join("tree.1.json")).expect("read the tool detail tree");
    let detail_tree: serde_json::Value =
        serde_json::from_str(&detail_raw).expect("the tool detail tree is valid JSON");
    let detail_keys = tree_keys(&detail_tree);
    for key in [
        "tool-detail-page",
        "tool-detail-name",
        "tool-detail-tags",
        "tool-detail-status",
        "tool-detail-switch",
        "tool-detail-close",
        "tool-detail-body",
        "tool-web-fields",
        "tool-vendor-list",
        "tool-vendor-serper",
        "tool-vendor-tavily",
        "tool-web-key-input",
        "tool-web-key-save",
        "tool-web-key-help",
        "tool-detail-done",
    ] {
        assert!(
            detail_keys.iter().any(|found| found == key),
            "the tool detail tree has no {key}: {detail_keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_mcp_toolbar_and_plugin_detail_are_there() {
    let dir = std::env::temp_dir().join(format!("raven-rune-plugins-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the plugins directory");
    let tree = dir.join("tree.json");
    let script = dir.join("plugins.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "skills"}, {"t": 0.35, "type": "tap", "key": "skills-tab-mcp"}, {"t": 0.65, "type": "tap", "key": "skills-tab-plugins"}, {"t": 1.15, "type": "tap", "key": "plugin-open-acme-pack"}]}"#,
    )
    .expect("write the plugins script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.55,0.85,1.45".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted plugins run must finish");
    let mcp_raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the mcp tree");
    let mcp_tree: serde_json::Value =
        serde_json::from_str(&mcp_raw).expect("the mcp tree is valid JSON");
    let mcp_keys = tree_keys(&mcp_tree);
    for key in [
        "skills-page",
        "skills-tab-mcp",
        "mcp-list",
        "mcp-toolbar",
        "mcp-add",
        "mcp-open-docs",
    ] {
        assert!(
            mcp_keys.iter().any(|found| found == key),
            "the mcp tab tree has no {key}: {mcp_keys:?}"
        );
    }
    let plugins_raw =
        std::fs::read_to_string(dir.join("tree.1.json")).expect("read the plugins tree");
    let plugins_tree: serde_json::Value =
        serde_json::from_str(&plugins_raw).expect("the plugins tree is valid JSON");
    let plugins_keys = tree_keys(&plugins_tree);
    for key in [
        "plugins-list",
        "plugins-toolbar",
        "plugin-acme-pack",
        "plugin-open-acme-pack",
        "plugin-mcp-acme-pack",
        "plugin-copy-import-acme-pack",
    ] {
        assert!(
            plugins_keys.iter().any(|found| found == key),
            "the plugins tree has no {key}: {plugins_keys:?}"
        );
    }
    let detail_raw =
        std::fs::read_to_string(dir.join("tree.2.json")).expect("read the plugin detail tree");
    let detail_tree: serde_json::Value =
        serde_json::from_str(&detail_raw).expect("the plugin detail tree is valid JSON");
    let detail_keys = tree_keys(&detail_tree);
    for key in [
        "plugin-detail-page",
        "plugin-detail-name",
        "plugin-detail-tags",
        "plugin-detail-close",
        "plugin-detail-body",
        "plugin-detail-note-0",
        "plugin-detail-switch-row",
        "plugin-detail-switch",
        "plugin-detail-facts",
        "plugin-detail-cli",
        "plugin-detail-copy",
        "plugin-detail-done",
    ] {
        assert!(
            detail_keys.iter().any(|found| found == key),
            "the plugin detail tree has no {key}: {detail_keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_knowledge_base_settings_form_opens_from_the_detail_page() {
    let dir = std::env::temp_dir().join(format!("raven-rune-knowledge-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the knowledge directory");
    let tree = dir.join("tree.json");
    let script = dir.join("knowledge.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "rail-more"}, {"t": 0.32, "type": "tap", "key": "knowledge"}, {"t": 0.55, "type":"tap","key":"knowledge-card-demo"}, {"t": 0.96, "type": "tap", "key": "knowledge-base-settings"}]}"#,
    )
    .expect("write the knowledge script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.75,1.45".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted knowledge run must finish");
    let page_raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the page tree");
    let page_tree: serde_json::Value = serde_json::from_str(&page_raw).expect("valid page tree");
    let page_keys = tree_keys(&page_tree);
    for key in [
        "knowledge-page",
        "knowledge-switch",
        "knowledge-base-settings",
        "knowledge-folders",
        "knowledge-folder-root",
        "knowledge-folder-f1",
        "knowledge-doc-doc-1",
        "knowledge-doc-more-doc-1",
    ] {
        assert!(
            page_keys.iter().any(|found| found == key),
            "the knowledge page tree has no {key}: {page_keys:?}"
        );
    }
    let form_raw = std::fs::read_to_string(dir.join("tree.1.json")).expect("read the form tree");
    let form_tree: serde_json::Value = serde_json::from_str(&form_raw).expect("valid form tree");
    let form_keys = tree_keys(&form_tree);
    for key in [
        "knowledge-settings-form",
        "knowledge-edit-name",
        "knowledge-set-smart",
        "knowledge-restore",
        "knowledge-set-top-k",
        "knowledge-set-chunk-size",
        "knowledge-set-chunk-overlap",
        "knowledge-set-table",
        "knowledge-set-image",
        "knowledge-set-separator",
        "knowledge-settings-save",
        "knowledge-settings-cancel",
    ] {
        assert!(
            form_keys.iter().any(|found| found == key),
            "the knowledge settings tree has no {key}: {form_keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_cron_page_edits_a_schedule_and_shows_its_runs() {
    let dir = std::env::temp_dir().join(format!("raven-rune-cron-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the cron directory");
    let tree = dir.join("tree.json");
    let script = dir.join("cron.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "settings"}, {"t": 0.35, "type": "tap", "key": "settings-nav-cron"}, {"t": 0.60, "type": "tap", "key": "cron-digest"}, {"t": 0.85, "type": "tap", "key": "cron-freq-week"}]}"#,
    )
    .expect("write the cron script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.05".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted cron run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the cron tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the cron tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "settings-cron-page",
        "cron-list",
        "cron-search",
        "cron-new",
        "cron-form",
        "cron-name",
        "cron-message",
        "cron-at",
        "cron-dow-0",
        "cron-dow-6",
        "cron-save",
        "cron-cancel",
        "cron-run",
        "cron-session",
        "cron-delete",
        "cron-history-0",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the cron tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_cron_row_carries_its_own_switch_and_failure_line() {
    let dir = std::env::temp_dir().join(format!("raven-rune-cron-rows-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the cron rows directory");
    let tree = dir.join("tree.json");
    let script = dir.join("cron-rows.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "settings"}, {"t": 0.35, "type": "tap", "key": "settings-nav-cron"}]}"#,
    )
    .expect("write the cron rows script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted cron rows run must finish");
    let raw = std::fs::read_to_string(&tree).expect("read the cron rows tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the cron rows tree is valid JSON");
    let keys = tree_keys(&tree);
    let rows = element_rect(&tree, "cron-rows").expect("the schedule list is laid out");
    let digest = element_rect(&tree, "cron-digest").expect("the digest has a row");
    assert!(
        digest[3] > 0.0 && digest[1] >= rows[1] && digest[1] + digest[3] <= rows[1] + rows[3],
        "the first schedule must be visible in the list: {digest:?} in {rows:?}"
    );
    for key in ["cron-switch-digest", "cron-switch-standup"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the cron row has no {key}: {keys:?}"
        );
    }
    let states = |key: &str| -> Vec<String> {
        tree.get("accessibility")
            .and_then(|accessibility| a11y_node(accessibility, key))
            .and_then(|node| node.get("states"))
            .and_then(serde_json::Value::as_array)
            .map(|states| {
                states
                    .iter()
                    .filter_map(serde_json::Value::as_str)
                    .map(str::to_owned)
                    .collect()
            })
            .unwrap_or_default()
    };
    assert!(
        states("cron-switch-digest")
            .iter()
            .any(|state| state == "checked"),
        "the enabled schedule's switch is on: {:?}",
        states("cron-switch-digest")
    );
    assert!(
        !states("cron-switch-standup")
            .iter()
            .any(|state| state == "checked"),
        "the paused schedule's switch is off: {:?}",
        states("cron-switch-standup")
    );
    assert!(
        tree_has_name(&tree, "Failed \u{b7}"),
        "the failing schedule says it failed and when: {:?}",
        tree_names(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_subagents_page_lists_the_instances_of_the_session() {
    let dir = std::env::temp_dir().join(format!("raven-rune-instances-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the instances directory");
    let tree = dir.join("tree.json");
    let script = dir.join("instances.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "ws-tab-agents"}, {"t": 0.45, "type": "tap", "key": "instance-back"}, {"t": 0.90, "type": "tap", "key": "instance-new-toggle"}, {"t": 1.35, "type": "tap", "key": "instance-forget-hermes-hermes-1"}]}"#,
    )
    .expect("write the instances script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.35,0.80,1.20,1.70".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted instances run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .expect("read the instances tree");
        serde_json::from_str(&raw).expect("the instances tree is valid JSON")
    };
    let detail_tree = read(0);
    let detail_keys = tree_keys(&detail_tree);
    for key in [
        "subagents-page",
        "instance-detail",
        "instance-header",
        "instance-back",
        "instance-open-desk",
        "instance-turn-0",
        "instance-turn-1",
        "instance-composer",
        "instance-input",
        "instance-send",
        "instance-handoff",
    ] {
        assert!(
            detail_keys.iter().any(|found| found == key),
            "the instance detail has no {key}: {detail_keys:?}"
        );
    }
    for key in ["subagents-tabs", "subagents-tab-calls"] {
        assert!(
            !detail_keys.iter().any(|found| found == key),
            "the subagents page still has {key}: {detail_keys:?}"
        );
    }
    for key in [
        "instance-field-mode",
        "instance-field-model",
        "instance-mode-toggle",
        "instance-model-toggle",
    ] {
        assert!(
            !detail_keys.iter().any(|found| found == key),
            "the instance detail still has {key}: {detail_keys:?}"
        );
    }
    let list_tree = read(1);
    let list_keys = tree_keys(&list_tree);
    for key in [
        "subagent-instances",
        "instance-hermes-hermes-1",
        "instance-researcher-researcher-1",
        "instance-forget-hermes-hermes-1",
        "instance-clock-researcher-researcher-1",
        "instance-new-toggle",
    ] {
        assert!(
            list_keys.iter().any(|found| found == key),
            "the instances list has no {key}: {list_keys:?}"
        );
    }
    assert!(
        !list_keys.iter().any(|found| found == "instance-detail"),
        "the list is its own view: {list_keys:?}"
    );
    let new_tree = read(2);
    let new_keys = tree_keys(&new_tree);
    for key in [
        "instance-new",
        "instance-new-list",
        "instance-new-mira_agent",
        "instance-new-close",
    ] {
        assert!(
            new_keys.iter().any(|found| found == key),
            "the new instance tree has no {key}: {new_keys:?}"
        );
    }
    let gone_tree = read(3);
    let gone_keys = tree_keys(&gone_tree);
    assert!(
        !gone_keys
            .iter()
            .any(|found| found == "instance-hermes-hermes-1"),
        "the forgotten row is gone: {gone_keys:?}"
    );
    assert!(
        gone_keys
            .iter()
            .any(|found| found == "instance-researcher-researcher-1"),
        "the other row stays: {gone_keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_saved_key_of_a_provider_can_be_shown() {
    let dir = std::env::temp_dir().join(format!("raven-rune-provider-key-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the provider key directory");
    let tree = dir.join("tree.json");
    let script = dir.join("provider-key.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "settings"}, {"t": 0.60, "type": "tap", "key": "settings-nav-providers"}]}"#,
    )
    .expect("write the provider key script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted provider key run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the provider key tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the provider key tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "settings-providers-page",
        "provider-acme",
        "provider-key-show",
        "provider-key",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the provider key tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_file_can_be_sent_to_an_instance() {
    let dir = std::env::temp_dir().join(format!("raven-rune-instance-file-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the instance file directory");
    let tree = dir.join("tree.json");
    let script = dir.join("instance-file.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "ws-tab-agents"}, {"t": 1.20, "type": "tap", "key": "instance-attach"}]}"#,
    )
    .expect("write the instance file script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted instance file run must finish");
    let raw =
        std::fs::read_to_string(dir.join("tree.0.json")).expect("read the instance file tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the instance file tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "instance-composer",
        "instance-attach",
        "instance-attach-tray",
        "instance-attach-path",
        "instance-attach-add",
        "instance-attach-cancel",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the instance file tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn an_instance_can_be_watched_in_the_desk() {
    let dir = std::env::temp_dir().join(format!("raven-rune-desk-instance-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the desk instance directory");
    let tree = dir.join("tree.json");
    let script = dir.join("desk-instance.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "ws-tab-agents"}, {"t": 0.60, "type": "tap", "key": "instance-open-desk"}, {"t": 1.10, "type": "tap", "key": "instance-mode-toggle-hermes-hermes-1"}, {"t": 1.60, "type": "tap", "key": "instance-model-toggle-hermes-hermes-1"}]}"#,
    )
    .expect("write the desk instance script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.00,1.50,2.00".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted desk instance run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .expect("read the desk tree");
        serde_json::from_str(&raw).expect("the desk tree is valid JSON")
    };
    let tree = read(0);
    let keys = tree_keys(&tree);
    for key in ["desk-panes", "instance-turn-0", "instance-turn-1"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the desk tree has no {key}: {keys:?}"
        );
    }
    for prefix in [
        "instance-mode-toggle-hermes-hermes-1",
        "instance-model-toggle-hermes-hermes-1",
    ] {
        assert!(
            keys.iter().any(|found| found == prefix),
            "the desk tree has no {prefix}: {keys:?}"
        );
    }
    let width = tree["viewport"][0].as_f64().unwrap();
    let height = tree["viewport"][1].as_f64().unwrap();
    for key in keys.iter().filter(|key| {
        key.as_str() == "desk-panes"
            || key.starts_with("instance-mode-toggle-")
            || key.starts_with("instance-model-toggle-")
            || key.starts_with("desk-instance-send-")
    }) {
        let [x, y, w, h] = element_rect(&tree, key).unwrap();
        assert!(
            w > 0.0 && h > 0.0 && x >= 0.0 && y >= 0.0 && x + w <= width && y + h <= height,
            "{key} must fit in the window: {x},{y} {w}x{h} in {width}x{height}"
        );
    }
    let mode_keys = tree_keys(&read(1));
    for key in [
        "instance-mode-list",
        "instance-mode-fast",
        "instance-mode-careful",
    ] {
        assert!(
            mode_keys.iter().any(|found| found == key),
            "the mode menu has no {key}: {mode_keys:?}"
        );
    }
    let model_keys = tree_keys(&read(2));
    for key in [
        "instance-model-list",
        "instance-model-anthropic/claude-sonnet",
    ] {
        assert!(
            model_keys.iter().any(|found| found == key),
            "the model menu has no {key}: {model_keys:?}"
        );
    }
    // The pane's own keys carry its number, which the demo's own panes may
    // have taken before it.
    for prefix in [
        "desk-pane-",
        "desk-instance-composer-",
        "desk-instance-input-",
        "desk-instance-send-",
    ] {
        assert!(
            keys.iter().any(|found| found.starts_with(prefix)),
            "the desk tree has no {prefix}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_returning_conversation_restores_its_desk_and_selected_graph_run() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-session-restore-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the session restore directory");
    let tree = dir.join("tree.json");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "session-restore".to_owned(),
            "--at".to_owned(),
            "0.30".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the session restore run must finish");
    let restored: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(&tree).expect("read the restored desk tree"))
            .expect("the restored desk tree is valid JSON");
    let keys = tree_keys(&restored);
    for key in ["desk-palette", "desk-panes"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the restored desk tree has no {key}: {keys:?}"
        );
    }
    for name in ["release.csv", "release.json"] {
        assert!(
            tree_has_name(&restored, name),
            "the restored desk does not show {name}: {:?}",
            tree_names(&restored)
        );
    }
    let panes = keys
        .iter()
        .filter(|key| {
            key.strip_prefix("desk-pane-")
                .is_some_and(|rest| !rest.is_empty() && rest.chars().all(|ch| ch.is_ascii_digit()))
        })
        .count();
    assert!(
        panes >= 2,
        "the restored desk should hold two panes: {keys:?}"
    );
    let dag_tree = dir.join("dag.json");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "session-restore-dag".to_owned(),
            "--at".to_owned(),
            "0.30".to_owned(),
            "--tree".to_owned(),
            dag_tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the restored graph run must finish");
    let dag: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(&dag_tree).expect("read the restored graph tree"),
    )
    .expect("the restored graph tree is valid JSON");
    assert_eq!(dag["warnings"], serde_json::json!([]));
    let keys = tree_keys(&dag);
    assert!(
        keys.iter().any(|k| k.starts_with("task-record-")),
        "{keys:?}"
    );
    assert!(
        tree_names(&dag)
            .iter()
            .any(|n| n.contains("The older run read the notes."))
    );
    assert!(!keys.iter().any(|k| k == "dag-page"));
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_connections_page_filters_and_sorts_its_entrances() {
    let dir = std::env::temp_dir().join(format!("raven-rune-channels-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the channels directory");
    let tree = dir.join("tree.json");
    let script = dir.join("channels.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "agents"}, {"t": 0.45, "type": "tap", "key": "extagents-tab-channels"}, {"t": 1.20, "type": "tap", "key": "channel-tab-off"}, {"t": 1.95, "type": "tap", "key": "channel-tab-on"}]}"#,
    )
    .expect("write the channels script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.95,1.60,2.35".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted channels run must finish");
    let all_raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the all tree");
    let all_tree: serde_json::Value =
        serde_json::from_str(&all_raw).expect("the all tree is valid JSON");
    let all_keys = tree_keys(&all_tree);
    for key in [
        "extagents-page",
        "hub-head",
        "extagents-tab-channels",
        "channel-tabs",
        "channel-tab-all",
        "channel-tab-on",
        "channel-tab-off",
        "channels-grid",
        "channel-card-slack",
        "channel-card-weixin",
        "channel-card-feishu",
        "channel-card-qq",
        "channel-card-telegram",
        "channel-card-email",
        "channel-connect-weixin",
    ] {
        assert!(
            all_keys.iter().any(|found| found == key),
            "the connections tree has no {key}: {all_keys:?}"
        );
    }
    let off_raw = std::fs::read_to_string(dir.join("tree.1.json")).expect("read the off tree");
    let off_tree: serde_json::Value =
        serde_json::from_str(&off_raw).expect("the off tree is valid JSON");
    let off_keys = tree_keys(&off_tree);
    assert!(
        off_keys.iter().any(|found| found == "channel-card-weixin"),
        "the entrances still to get in are listed: {off_keys:?}"
    );
    assert!(
        !off_keys.iter().any(|found| found == "channel-card-slack"),
        "the entrance that receives is left out: {off_keys:?}"
    );
    let on_raw = std::fs::read_to_string(dir.join("tree.2.json")).expect("read the on tree");
    let on_tree: serde_json::Value =
        serde_json::from_str(&on_raw).expect("the on tree is valid JSON");
    let on_keys = tree_keys(&on_tree);
    assert!(
        on_keys.iter().any(|found| found == "channel-card-slack"),
        "the entrance that receives is listed: {on_keys:?}"
    );
    assert!(
        !on_keys.iter().any(|found| found == "channel-card-weixin"),
        "the entrances still to get in are left out: {on_keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_configure_form_points_at_the_console_where_the_keys_are_made() {
    let dir = std::env::temp_dir().join(format!("raven-rune-guide-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the guide directory");
    let tree = dir.join("tree.json");
    let script = dir.join("guide.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "agents"}, {"t": 0.45, "type": "tap", "key": "extagents-tab-channels"}, {"t": 1.05, "type": "tap", "key": "channel-card-telegram"}]}"#,
    )
    .expect("write the guide script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.70".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted guide run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the guide tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the guide tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "channel-sheet",
        "channel-sheet-close",
        "channel-guide",
        "channel-field-bot_token",
        "channel-save",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the guide tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_mail_form_splits_receiving_from_sending() {
    let dir = std::env::temp_dir().join(format!("raven-rune-mail-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the mail directory");
    let tree = dir.join("tree.json");
    let script = dir.join("mail.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "agents"}, {"t": 0.45, "type": "tap", "key": "extagents-tab-channels"}, {"t": 1.05, "type": "tap", "key": "channel-card-email"}, {"t": 1.35, "type": "tap", "key": "channel-advanced"}]}"#,
    )
    .expect("write the mail script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.70".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted mail run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the mail tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the mail tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "channel-sheet",
        "channel-advanced",
        "channel-group-imap",
        "channel-field-imap_host",
        "channel-field-smtp_host",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the mail tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_knowledge_page_shows_the_pieces_of_a_document() {
    let dir = std::env::temp_dir().join(format!("raven-rune-chunks-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the chunks directory");
    let tree = dir.join("tree.json");
    let script = dir.join("chunks.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "rail-more"}, {"t": 0.30, "type": "tap", "key": "knowledge"}, {"t":0.50,"type":"tap","key":"knowledge-card-demo"}, {"t": 0.80, "type": "tap", "key": "knowledge-doc-doc-1"}]}"#,
    )
    .expect("write the chunks script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.35".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted chunks run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the chunks tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the chunks tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "knowledge-chunks",
        "knowledge-chunks-close",
        "chunk-query",
        "chunk-filter",
        "knowledge-original",
        "kb-chunk_clip",
        "chunk-select-all",
        "knowledge-chunk-pick-0",
        "knowledge-chunk-0",
        "knowledge-chunk-1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the chunks tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_piece_can_be_written_by_hand_and_corrected() {
    let dir = std::env::temp_dir().join(format!("raven-rune-chunk-write-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the chunk write directory");
    let tree = dir.join("tree.json");
    let script = dir.join("chunk-write.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "rail-more"}, {"t": 0.30, "type": "tap", "key": "knowledge"}, {"t":0.50,"type":"tap","key":"knowledge-card-demo"}, {"t": 0.80, "type": "tap", "key": "knowledge-doc-doc-1"}, {"t": 1.30, "type": "tap", "key": "knowledge-chunk-write"}, {"t": 1.85, "type": "tap", "key": "knowledge-chunk-more-0"}, {"t": 2.12, "type": "tap", "key": "knowledge-chunk-edit-0"}]}"#,
    )
    .expect("write the chunk write script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.70,2.40".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted chunk write run must finish");
    let draft_raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the draft tree");
    let draft_tree: serde_json::Value =
        serde_json::from_str(&draft_raw).expect("the draft tree is valid JSON");
    let draft_keys = tree_keys(&draft_tree);
    for key in [
        "knowledge-chunk-write",
        "knowledge-chunk-draft-row",
        "knowledge-chunk-draft-input",
        "knowledge-chunk-draft-save",
        "knowledge-chunk-draft-cancel",
    ] {
        assert!(
            draft_keys.iter().any(|found| found == key),
            "the draft tree has no {key}: {draft_keys:?}"
        );
    }
    let edit_raw = std::fs::read_to_string(dir.join("tree.1.json")).expect("read the edit tree");
    let edit_tree: serde_json::Value =
        serde_json::from_str(&edit_raw).expect("the edit tree is valid JSON");
    let edit_keys = tree_keys(&edit_tree);
    for key in [
        "knowledge-chunk-edit-0-row",
        "knowledge-chunk-edit-0-input",
        "knowledge-chunk-edit-0-save",
        "knowledge-chunk-edit-0-cancel",
    ] {
        assert!(
            edit_keys.iter().any(|found| found == key),
            "the edit tree has no {key}: {edit_keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn removing_a_piece_of_a_document_asks_first() {
    let dir = std::env::temp_dir().join(format!("raven-rune-chunk-del-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the chunk directory");
    let tree = dir.join("tree.json");
    let script = dir.join("chunk.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "rail-more"}, {"t": 0.30, "type": "tap", "key": "knowledge"}, {"t":0.50,"type":"tap","key":"knowledge-card-demo"}, {"t": 0.80, "type": "tap", "key": "knowledge-doc-doc-1"}, {"t": 1.2,"type":"tap","key":"knowledge-chunk-more-0"}, {"t": 1.55, "type": "tap", "key": "knowledge-chunk-delete-0"}]}"#,
    )
    .expect("write the chunk script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.02,2.10".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted chunk run must finish");
    let initial: serde_json::Value =
        serde_json::from_slice(&std::fs::read(dir.join("tree.0.json")).unwrap()).unwrap();
    assert!(
        tree_keys(&initial)
            .iter()
            .any(|k| k == "knowledge-chunk-toggle-0")
    );
    let raw = std::fs::read_to_string(dir.join("tree.1.json")).expect("read the chunk tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the chunk tree is valid JSON");
    assert_eq!(
        tree_name(&tree, "knowledge-chunk-delete-0").as_deref(),
        Some("Delete, really")
    );
    let keys = tree_keys(&tree);
    for key in [
        "knowledge-popup",
        "knowledge-chunk-edit-0",
        "knowledge-chunk-delete-0",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the chunk tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_sign_in_panel_walks_through_the_three_steps() {
    let dir = std::env::temp_dir().join(format!("raven-rune-qr-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the sign-in directory");
    let tree = dir.join("tree.json");
    let script = dir.join("qr.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "agents"}, {"t": 0.45, "type": "tap", "key": "extagents-tab-channels"}, {"t": 1.05, "type": "tap", "key": "channel-card-weixin"}]}"#,
    )
    .expect("write the sign-in script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted sign-in run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the sign-in tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the sign-in tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "channel-sheet",
        "channel-sheet-close",
        "channel-qr-panel",
        "channel-qr-code",
        "channel-qr-step-1",
        "channel-qr-step-2",
        "channel-qr-step-3",
        "channel-qr-disconnect-weixin",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the sign-in tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn an_instance_can_be_told_what_to_do() {
    let dir = std::env::temp_dir().join(format!("raven-rune-instance-chat-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the instance chat directory");
    let tree = dir.join("tree.json");
    let script = dir.join("chat.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "ws-tab-agents"}, {"t": 0.95, "focus_key": "instance-input"}, {"t": 1.15, "type": "type", "text": "Any blockers?"}, {"t": 1.80, "type": "tap", "key": "instance-send"}]}"#,
    )
    .expect("write the instance chat script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "2.30".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted instance chat run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the chat tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the chat tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in ["instance-composer", "instance-input", "instance-send"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the instance chat tree has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_value(&tree, "instance-input").as_deref(),
        Some("Any blockers?"),
        "the reader's words stay in the box"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_trajectory_block_can_be_read_in_full() {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-trajectory-block-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the trajectory block directory");
    let tree = dir.join("tree.json");
    let script = dir.join("trajectory-block.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "traj-view-btn"}, {"t": 0.70, "type": "tap", "key": "trajectory-tab-content"}]}"#,
    )
    .expect("write the trajectory block script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.30".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted trajectory block run must finish");
    let raw =
        std::fs::read_to_string(dir.join("tree.0.json")).expect("read the trajectory block tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the trajectory block tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "trajectory-page",
        "trajectory-wf",
        "trajectory-details",
        "trajectory-tab-content",
        "trajectory-block-content",
        "trajectory-block-body-content",
        "trajectory-copy-content",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the trajectory block tree has no {key}: {keys:?}"
        );
    }
    assert!(
        tree_has_name(&tree, "The release notes read well"),
        "the content block does not show its text: {:?}",
        tree_names(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_trajectory_block_is_drawn_by_its_renderer() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-trajectory-body-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the trajectory body directory");
    let tree = dir.join("tree.json");
    let script = dir.join("trajectory-body.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.30, "type": "tap", "key": "traj-view-btn"},
            {"t": 0.65, "type": "tap", "key": "trajectory-tab-model"},
            {"t": 1.10, "type": "tap", "key": "trajectory-tab-usage"},
            {"t": 1.55, "type": "tap", "key": "trajectory-tab-timing"},
            {"t": 1.85, "type": "tap", "key": "trajectory-tab-next"},
            {"t": 2.10, "type": "tap", "key": "trajectory-tab-relations"},
            {"t": 2.40, "type": "tap", "key": "trajectory-tab-next"},
            {"t": 2.70, "type": "tap", "key": "trajectory-tab-raw"},
            {"t": 3.10, "type": "tap", "key": "trajectory-tab-messages"}
        ]}"#,
    )
    .expect("write the trajectory body script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.55,1.00,1.45,1.80,2.25,3.00,3.50".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted trajectory body run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the trajectory body tree is valid JSON")
    };
    let overview = read(0);
    let keys = tree_keys(&overview);
    for key in [
        "trajectory-overview",
        "trajectory-info-type",
        "trajectory-info-status",
        "trajectory-notes",
        "trajectory-sec-content",
        "trajectory-sec-model",
        "trajectory-sec-usage",
        "trajectory-sec-timing",
        "trajectory-sec-response",
        "trajectory-see-all-content",
        "trajectory-see-all-usage",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the overview has no {key}: {keys:?}"
        );
    }
    for said in [
        "Type",
        "Status",
        "Succeeded",
        "Outer call only",
        "The record is still being written; this is a snapshot",
        "Not recorded",
        "raven-chat",
    ] {
        assert!(
            tree_has_name(&overview, said),
            "the overview does not show {said:?}: {:?}",
            tree_names(&overview)
        );
    }

    let model = read(1);
    let keys = tree_keys(&model);
    for key in [
        "trajectory-block-model",
        "trajectory-block-body-model",
        "trajectory-kv-0",
        "trajectory-kv-1",
        "trajectory-kv-2",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the model block has no {key}: {keys:?}"
        );
    }
    for said in ["raven-chat", "Derived", "release", "count:"] {
        assert!(
            tree_has_name(&model, said),
            "the model block does not show {said:?}: {:?}",
            tree_names(&model)
        );
    }

    let usage = read(2);
    let keys = tree_keys(&usage);
    for key in [
        "trajectory-usage",
        "trajectory-usage-total",
        "trajectory-usage-input",
        "trajectory-usage-cache_read",
        "trajectory-usage-output",
        "trajectory-usage-cost",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the usage block has no {key}: {keys:?}"
        );
    }
    for said in [
        "Total tokens",
        "Cache hits",
        "450 (Reasoning 50)",
        "$0.0021",
    ] {
        assert!(
            tree_has_name(&usage, said),
            "the usage block does not show {said:?}: {:?}",
            tree_names(&usage)
        );
    }

    let timing = read(3);
    for said in [
        "Event time",
        "Call started",
        "12000 ms (12s)",
        "This entry carries the whole call's duration",
    ] {
        assert!(
            tree_has_name(&timing, said),
            "the timing block does not show {said:?}: {:?}",
            tree_names(&timing)
        );
    }

    let relations = read(4);
    let keys = tree_keys(&relations);
    for key in [
        "trajectory-block-body-relations",
        "trajectory-kv-1",
        "trajectory-rel-1-0",
        "trajectory-rel-2",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the relations block has no {key}: {keys:?}"
        );
    }
    for said in ["entry-2", "missing-entry", "span-2"] {
        assert!(
            tree_has_name(&relations, said),
            "the relations block does not show {said:?}: {:?}",
            tree_names(&relations)
        );
    }

    let raw = read(5);
    let keys = tree_keys(&raw);
    for key in [
        "trajectory-block-raw",
        "trajectory-block-body-raw",
        "trajectory-json-fold-raw",
        "trajectory-files",
        "trajectory-file-toggle-0",
        "trajectory-file-toggle-1",
        "trajectory-file-body-0",
        "trajectory-file-body-1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the raw block has no {key}: {keys:?}"
        );
    }
    for said in [
        "entry-1",
        "llm.call",
        "llm.output",
        "Release 1.4",
        "14.2 KiB",
    ] {
        assert!(
            tree_has_name(&raw, said),
            "the raw block does not show {said:?}: {:?}",
            tree_names(&raw)
        );
    }

    let messages = read(6);
    let keys = tree_keys(&messages);
    for key in [
        "trajectory-msgs-view",
        "trajectory-msg-controls",
        "trajectory-msg-expand-all",
        "trajectory-msg-collapse-old",
        "trajectory-msg-open-0",
        "trajectory-msg-close-0",
        "trajectory-msg-0",
        "trajectory-msg-1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the messages view has no {key}: {keys:?}"
        );
    }
    for said in [
        "role: user",
        "role: assistant \u{b7} name: raven",
        "Read the release notes.",
        "The notes name version 1.4; the checklist is clear.",
    ] {
        assert!(
            tree_has_name(&messages, said),
            "the messages view does not show {said:?}: {:?}",
            tree_names(&messages)
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_task_group_can_be_opened_and_its_question_set_aside() {
    let dir = std::env::temp_dir().join(format!("raven-rune-task-board-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the task board directory");
    let tree = dir.join("tree.json");
    let script = dir.join("task-board.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "tasks"}, {"t": 0.70, "type": "tap", "key": "task-open-demo:checks-g1"}, {"t": 1.30, "type": "tap", "key": "task-question-ignore-g1-0"}]}"#,
    )
    .expect("write the task board script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted task board run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the task board tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the task board tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "task-cards",
        "task-thread-demo:checks-g1",
        "task-question-g1-0",
        "task-question-g1-1",
        "task-question-ignore-g1-0",
        "task-answer-demo:checks-g1",
        "task-toggle-demo:checks-g1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the task board tree has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_name(&tree, "task-answer-demo:checks-g1").as_deref(),
        Some("Answer")
    );
    assert_eq!(
        tree_name(&tree, "task-question-ignore-g1-0").as_deref(),
        Some("Ignore question 1")
    );
    assert_eq!(
        tree_name(&tree, "task-question-ignore-g1-1").as_deref(),
        Some("Ignore question 2")
    );
    assert_eq!(
        tree_name(&tree, "task-toggle-demo:checks-g1").as_deref(),
        Some("Mark completed")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_task_board_counts_its_cards_and_folds_completed() {
    let dir = std::env::temp_dir().join(format!("raven-rune-board-counts-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the board counts directory");
    let tree = dir.join("tree.json");
    let script = dir.join("board-counts.json");
    std::fs::write(
        &script,
        concat!(
            r#"{"events": ["#,
            r#"{"t": 0.30, "type": "tap", "key": "tasks"},"#,
            r#"{"t": 0.80, "type": "tap", "key": "tasks-view-list"},"#,
            r#"{"t": 1.30, "type": "tap", "key": "tasks-show-completed"},"#,
            r#"{"t": 1.80, "type": "tap", "key": "tasks-completed-fold"},"#,
            r#"{"t": 2.30, "type": "tap", "key": "filter-completed"},"#,
            r#"{"t": 2.80, "type": "tap", "key": "tasks-show-completed"}"#,
            r#"]}"#,
        ),
    )
    .expect("write the board counts script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.20,1.70,2.20,2.70,3.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted board counts run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let states = |tree: &serde_json::Value, key: &str| -> Vec<String> {
        tree.get("accessibility")
            .and_then(|accessibility| a11y_node(accessibility, key))
            .and_then(|node| node.get("states"))
            .and_then(serde_json::Value::as_array)
            .map(|states| {
                states
                    .iter()
                    .filter_map(serde_json::Value::as_str)
                    .map(str::to_owned)
                    .collect()
            })
            .unwrap_or_default()
    };
    let board = read(0);
    let keys = tree_keys(&board);
    for key in [
        "tasks-page",
        "tasks-close",
        "task-cards",
        "task-board",
        "task-col-needs_you",
        "task-col-running",
        "task-col-idle",
        "task-col-empty-idle",
        "task-col-head-needs_you",
        "task-open-demo:checks-g1",
        "task-open-demo:checks-g2",
        "tasks-show-completed",
        "tasks-view-board",
        "tasks-view-list",
        "task-session-select",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the board has no {key}: {keys:?}"
        );
    }
    for absent in [
        "task-col-completed",
        "task-open-demo:checks-g3",
        "filter-all",
    ] {
        assert!(
            !keys.iter().any(|found| found == absent),
            "the board should not show {absent}: {keys:?}"
        );
    }
    for said in [
        "Needs you 1",
        "Running 1",
        "Idle 0",
        "Nothing here",
        "Show completed 1",
        "Needs you \u{b7} 2m",
        "Running \u{b7} 1m ",
        "events 2 \u{b7} subagents 1",
    ] {
        assert!(
            tree_has_name(&board, said),
            "the board does not say {said:?}: {:?}",
            tree_names(&board)
        );
    }
    assert_eq!(
        tree_name(&board, "task-open-demo:checks-g1").as_deref(),
        Some("Cut the release, Needs you, Review the release checks")
    );
    assert!(
        !states(&board, "tasks-show-completed")
            .iter()
            .any(|state| state == "checked"),
        "the completed switch starts off"
    );
    let list = read(1);
    let keys = tree_keys(&list);
    for key in [
        "task-filters",
        "filter-all",
        "filter-needs",
        "filter-running",
        "filter-idle",
        "task-sec-needs_you",
        "task-sec-running",
        "task-board-row-demo:checks-g1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the list has no {key}: {keys:?}"
        );
    }
    for absent in [
        "filter-completed",
        "task-board",
        "task-sec-idle",
        "tasks-completed-fold",
    ] {
        assert!(
            !keys.iter().any(|found| found == absent),
            "the list should not show {absent}: {keys:?}"
        );
    }
    for said in ["All 2", "Needs you 1", "Running 1", "Idle 0"] {
        assert!(
            tree_has_name(&list, said),
            "the list chip does not say {said:?}: {:?}",
            tree_names(&list)
        );
    }
    assert!(
        states(&list, "filter-all")
            .iter()
            .any(|state| state == "checked"),
        "All is the chip picked by default: {:?}",
        states(&list, "filter-all")
    );
    let shown = read(2);
    let keys = tree_keys(&shown);
    for key in [
        "filter-completed",
        "tasks-completed-fold",
        "task-sec-needs_you",
        "task-sec-running",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the list with completed on has no {key}: {keys:?}"
        );
    }
    for said in ["All 2", "Completed 1", "Show completed 1"] {
        assert!(
            tree_has_name(&shown, said),
            "the completed switch does not say {said:?}: {:?}",
            tree_names(&shown)
        );
    }
    assert!(
        states(&shown, "tasks-show-completed")
            .iter()
            .any(|state| state == "checked"),
        "the completed switch is on: {:?}",
        states(&shown, "tasks-show-completed")
    );
    assert!(
        !keys.iter().any(|found| found == "task-open-demo:checks-g3"),
        "the completed row waits behind its fold: {keys:?}"
    );
    let unfolded = read(3);
    assert!(
        tree_keys(&unfolded)
            .iter()
            .any(|found| found == "task-open-demo:checks-g3"),
        "the fold shows the completed row: {:?}",
        tree_keys(&unfolded)
    );
    assert_eq!(
        tree_name(&unfolded, "task-open-demo:checks-g3").as_deref(),
        Some("Ship the bundle, Completed, Review the release checks")
    );
    let completed = read(4);
    let keys = tree_keys(&completed);
    assert!(
        keys.iter().any(|found| found == "task-open-demo:checks-g3")
            && !keys.iter().any(|found| found == "task-open-demo:checks-g1")
            && !keys.iter().any(|found| found == "task-open-demo:checks-g2"),
        "the completed chip shows only the completed row: {keys:?}"
    );
    assert!(
        !keys.iter().any(|found| found == "tasks-completed-fold"),
        "a picked chip leaves no completed fold behind: {keys:?}"
    );
    let off = read(5);
    let keys = tree_keys(&off);
    assert!(
        keys.iter().any(|found| found == "task-open-demo:checks-g1")
            && keys.iter().any(|found| found == "task-open-demo:checks-g2")
            && !keys.iter().any(|found| found == "task-open-demo:checks-g3")
            && !keys.iter().any(|found| found == "filter-completed")
            && !keys.iter().any(|found| found == "tasks-completed-fold"),
        "the switch off drops completed and falls back to All: {keys:?}"
    );
    assert!(
        states(&off, "filter-all")
            .iter()
            .any(|state| state == "checked"),
        "All is picked again when the completed chip goes: {:?}",
        states(&off, "filter-all")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_task_board_narrows_to_one_conversation() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-board-sessions-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the board sessions directory");
    let tree = dir.join("tree.json");
    let script = dir.join("board-sessions.json");
    std::fs::write(
        &script,
        concat!(
            r#"{"events": ["#,
            r#"{"t": 0.30, "type": "tap", "key": "tasks"},"#,
            r#"{"t": 0.70, "type": "tap", "key": "task-session-select"},"#,
            r#"{"t": 1.10, "type": "tap", "key": "task-session-demo:notes"},"#,
            r#"{"t": 1.50, "type": "tap", "key": "task-session-select"},"#,
            r#"{"t": 1.90, "type": "tap", "key": "task-session-all"}"#,
            r#"]}"#,
        ),
    )
    .expect("write the board sessions script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "tasks-sessions".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.95,1.40,2.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted board sessions run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let open_menu = read(0);
    let keys = tree_keys(&open_menu);
    for key in [
        "task-session-select",
        "task-session-menu",
        "task-session-all",
        "task-session-demo:checks",
        "task-session-demo:notes",
        "task-open-demo:checks-g1",
        "task-open-demo:notes-g1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the board has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_name(&open_menu, "task-session-all").as_deref(),
        Some("All sessions")
    );
    assert_eq!(
        tree_name(&open_menu, "task-session-demo:notes").as_deref(),
        Some("Sort the project notes")
    );
    assert_eq!(
        tree_value(&open_menu, "task-session-select").as_deref(),
        Some("All sessions")
    );
    assert_eq!(
        tree_name(&open_menu, "task-session-select").as_deref(),
        Some("Session")
    );
    let narrowed = read(1);
    let keys = tree_keys(&narrowed);
    assert!(
        keys.iter().any(|found| found == "task-open-demo:notes-g1")
            && !keys.iter().any(|found| found == "task-open-demo:checks-g1"),
        "one conversation shows only its own cards: {keys:?}"
    );
    assert_eq!(
        tree_value(&narrowed, "task-session-select").as_deref(),
        Some("Sort the project notes")
    );
    let back = read(2);
    let keys = tree_keys(&back);
    assert!(
        keys.iter().any(|found| found == "task-open-demo:notes-g1")
            && keys.iter().any(|found| found == "task-open-demo:checks-g1"),
        "all sessions brings every conversation back: {keys:?}"
    );
    assert_eq!(
        tree_value(&back, "task-session-select").as_deref(),
        Some("All sessions")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn answering_a_task_group_drafts_the_reply_in_the_composer() {
    let dir = std::env::temp_dir().join(format!("raven-rune-task-answer-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the task answer directory");
    let tree = dir.join("tree.json");
    let script = dir.join("task-answer.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "tasks"}, {"t": 0.60, "type": "tap", "key": "task-open-demo:checks-g1"}, {"t": 1.10, "type": "tap", "key": "task-answer-demo:checks-g1"}]}"#,
    )
    .expect("write the task answer script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.70".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted task answer run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the task answer tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the task answer tree is valid JSON");
    let keys = tree_keys(&tree);
    assert!(
        !keys.iter().any(|found| found == "tasks-page"),
        "Answer returns to the conversation: {keys:?}"
    );
    for key in ["conversation", "composer", "move-on-bar", "move-on-clear"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the answer tree has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_value(&tree, "composer").as_deref(),
        Some(
            "Show me the session test results.\n\nOn \"Cut the release\":\n1. Which fix should I apply?\nAnswer: \n2. Which day should it go out?\nAnswer: "
        )
    );
    assert!(
        tree_has_name(&tree, "Cut the release"),
        "the held group is named over the composer: {:?}",
        tree_names(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_needs_you_group_without_questions_can_be_ignored() {
    let dir = std::env::temp_dir().join(format!("raven-rune-task-ignore-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the task ignore directory");
    let tree = dir.join("tree.json");
    let script = dir.join("task-ignore.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "tasks"}, {"t": 0.60, "type": "tap", "key": "task-open-demo:checks-g1"}]}"#,
    )
    .expect("write the task ignore script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "tasks-no-questions".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.30".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted task ignore run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the task ignore tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the task ignore tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "task-thread-demo:checks-g1",
        "task-group-ignore-demo:checks-g1",
        "task-answer-demo:checks-g1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the quiet group has no {key}: {keys:?}"
        );
    }
    for absent in ["task-question-g1-0", "task-question-ignore-g1-0"] {
        assert!(
            !keys.iter().any(|found| found == absent),
            "a group that asks nothing shows no {absent}: {keys:?}"
        );
    }
    assert_eq!(
        tree_name(&tree, "task-group-ignore-demo:checks-g1").as_deref(),
        Some("Ignore")
    );
    assert_eq!(
        tree_name(&tree, "task-answer-demo:checks-g1").as_deref(),
        Some("Answer")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_task_group_names_the_message_that_moves_it_on() {
    let dir = std::env::temp_dir().join(format!("raven-rune-move-on-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the move-on directory");
    let tree = dir.join("tree.json");
    let script = dir.join("move-on.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "tasks"}, {"t": 0.70, "type": "tap", "key": "task-move-on-demo:checks-g1"}]}"#,
    )
    .expect("write the move-on script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted move-on run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the move-on tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the move-on tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in ["move-on-bar", "move-on-clear"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the move-on tree has no {key}: {keys:?}"
        );
    }
    let names = tree_names(&tree);
    for name in ["Move on", "Cut the release", "g1"] {
        assert!(
            names.iter().any(|found| found == name),
            "the move-on tree has no {name}: {names:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_settings_list_is_narrowed_by_what_the_reader_types() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-settings-search-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the settings search directory");
    let tree = dir.join("tree.json");
    let script = dir.join("settings-search.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "settings"}, {"t": 0.50, "type": "focus_key", "focus_key": "settings-search"}, {"t": 0.70, "type": "type", "text": "schedul"}, {"t": 1.40, "type": "type", "text": "zzz"}]}"#,
    )
    .expect("write the settings search script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.20,1.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted settings search run must finish");
    let narrowed: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the narrowed settings tree"),
    )
    .expect("the narrowed settings tree is valid JSON");
    let keys = tree_keys(&narrowed);
    assert!(
        keys.iter().any(|found| found == "settings-nav-cron"),
        "the narrowed settings tree has no cron row: {keys:?}"
    );
    assert!(
        !keys.iter().any(|found| found == "settings-nav-general"),
        "the narrowed settings tree still lists every section: {keys:?}"
    );
    let empty: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the empty settings tree"),
    )
    .expect("the empty settings tree is valid JSON");
    let keys = tree_keys(&empty);
    assert!(
        keys.iter().any(|found| found == "settings-nav-empty"),
        "the empty settings tree has no note: {keys:?}"
    );
    assert!(
        tree_has_name(&empty, "No matching sections"),
        "the empty settings note does not say so: {:?}",
        tree_names(&empty)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_session_rail_folds_away_and_comes_back() {
    let dir = std::env::temp_dir().join(format!("raven-rune-rail-fold-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the rail fold directory");
    let tree = dir.join("tree.json");
    let script = dir.join("rail-fold.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "rail-collapse"}, {"t": 0.60, "type": "tap", "key": "rail-expand"}]}"#,
    )
    .expect("write the rail fold script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.40,1.00".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted rail fold run must finish");
    let folded: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the folded rail tree"),
    )
    .expect("the folded rail tree is valid JSON");
    let keys = tree_keys(&folded);
    assert!(
        !keys.iter().any(|found| found == "session-rail"),
        "the folded rail is still on screen: {keys:?}"
    );
    assert!(
        keys.iter().any(|found| found == "rail-expand"),
        "the folded rail cannot be brought back: {keys:?}"
    );
    let opened: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the opened rail tree"),
    )
    .expect("the opened rail tree is valid JSON");
    let keys = tree_keys(&opened);
    assert!(
        keys.iter().any(|found| found == "session-rail"),
        "the rail did not come back: {keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_rail_is_wider_or_narrower_with_the_readers_drag() {
    let dir = std::env::temp_dir().join(format!("raven-rune-rail-width-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the rail width directory");
    let tree = dir.join("tree.json");
    let script = dir.join("rail-width.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "drag", "key": "rail-grip", "dx": 60, "dy": 0}, {"t": 0.90, "type": "drag", "key": "rail-grip", "dx": -300, "dy": 0}]}"#,
    )
    .expect("write the rail width script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80,1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted rail width run must finish");
    let widened: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the widened rail tree"),
    )
    .expect("the widened rail tree is valid JSON");
    let rect = element_rect(&widened, "session-rail").expect("the rail has a box");
    assert!(rect[2] > 264.0, "the rail did not widen: {rect:?}");
    let narrowed: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the narrowed rail tree"),
    )
    .expect("the narrowed rail tree is valid JSON");
    let rect = element_rect(&narrowed, "session-rail").expect("the rail has a box");
    assert!(
        (rect[2] - 190.0).abs() < 1.0,
        "the rail did not stop at its narrowest: {rect:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_pages_of_a_document_can_be_read() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-knowledge-pages-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the knowledge pages directory");
    let tree = dir.join("tree.json");
    let script = dir.join("knowledge-pages.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "rail-more"}, {"t": 0.30, "type": "tap", "key": "knowledge"}, {"t":0.50,"type":"tap","key":"knowledge-card-demo"}, {"t": 0.80, "type": "tap", "key": "knowledge-doc-doc-1"}, {"t": 1.30, "type": "tap", "key": "knowledge-chunk-1"}]}"#,
    )
    .expect("write the knowledge pages script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "2.40".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted knowledge pages run must finish");
    let raw =
        std::fs::read_to_string(dir.join("tree.0.json")).expect("read the knowledge pages tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the knowledge pages tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "knowledge-chunks",
        "knowledge-pages",
        "knowledge-sheet-1",
        "knowledge-sheet-2",
        "knowledge-crop-0",
        "knowledge-chunk-page-0",
        "knowledge-chunk-page-1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the knowledge pages tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_work_of_a_conversation_can_be_seen_and_stopped() {
    run_scene_script(
        "demo",
        r#"[
        {"t":0.1,"type":"tap","key":"desk-toggle"},
        {"t":0.5,"type":"tap","key":"desk-tab-tasks"},
        {"t":0.9,"type":"tap","key":"desk-tasks-loose"},
        {"t":1.4,"type":"tap","key":"task-open-call-1"}
    ]"#,
        "0.8,1.2,1.9",
        &[
            &["desk-tasks-loose", "desk-task-demo:checks-g1"],
            &[
                "task-rows",
                "task-group-running",
                "task-group-settled",
                "task-open-call-1",
            ],
            &["task-fork-3", "task-stop-3", "task-meta-3", "task-record-3"],
        ],
        &[
            &["task-rows"],
            &["tasks-view-groups", "tasks-view-tasks"],
            &["tasks-page", "dag-page"],
        ],
    );
}

#[test]
fn a_document_shows_its_headings_and_a_press_goes_to_one() {
    let dir = std::env::temp_dir().join(format!("raven-rune-outline-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the outline directory");
    let tree = dir.join("tree.json");
    let script = dir.join("outline.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.40, "type": "tap", "key": "workspace-tab-files"}, {"t": 0.90, "type": "tap", "key": "fs-/work/raven/notes.md"}, {"t": 1.60, "type": "tap", "key": "outline-2"}]}"#,
    )
    .expect("write the outline script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.40,2.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted outline run must finish");
    let shown: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the shown tree"),
    )
    .expect("the shown tree is valid JSON");
    let shown_keys = tree_keys(&shown);
    for key in ["document-outline", "outline-0", "outline-1", "outline-2"] {
        assert!(
            shown_keys.iter().any(|found| found == key),
            "the document shows its headings: {shown_keys:?}"
        );
    }
    let before = a11y_bounds(&shown, "md-h2").expect("the last heading is drawn");
    let read: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the read tree"),
    )
    .expect("the read tree is valid JSON");
    let after = a11y_bounds(&read, "md-h2").expect("the last heading is drawn");
    assert!(
        after[1] < before[1],
        "the heading the outline names is read: {} and {}",
        before[1],
        after[1]
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_search_hit_opens_the_conversation_at_the_message_it_matched() {
    let dir = std::env::temp_dir().join(format!("raven-rune-search-jump-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the search jump directory");
    let tree = dir.join("tree.json");
    let script = dir.join("search-jump.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.20, "type": "tap", "key": "rail-search"}, {"t": 0.60, "type": "type", "text": "release"}, {"t": 1.00, "type": "key", "name": "Enter"}, {"t": 1.60, "type": "tap", "key": "hit-demo:checks-0"}]}"#,
    )
    .expect("write the search jump script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.10,1.40,2.40".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted search jump run must finish");
    let reading: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the reading tree"),
    )
    .expect("the reading tree is valid JSON");
    let accessibility = reading
        .get("accessibility")
        .expect("the tree carries accessibility nodes");
    let last = a11y_node(accessibility, "turn-nav-mark-21").expect("the last turn's mark is there");
    assert_eq!(
        last.get("current").and_then(serde_json::Value::as_str),
        Some("true"),
        "the reader is at the end of the conversation before the hit is opened"
    );
    let found: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the found tree"),
    )
    .expect("the found tree is valid JSON");
    let found_keys = tree_keys(&found);
    assert!(
        found_keys.iter().any(|key| key == "hit-demo:checks-0"),
        "the search lists the message it matched: {found_keys:?}"
    );
    let opened: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.2.json")).expect("read the opened tree"),
    )
    .expect("the opened tree is valid JSON");
    let accessibility = opened
        .get("accessibility")
        .expect("the tree carries accessibility nodes");
    let first =
        a11y_node(accessibility, "turn-nav-mark-1").expect("the first turn's mark is there");
    assert_eq!(
        first.get("current").and_then(serde_json::Value::as_str),
        Some("true"),
        "the hit opened the conversation at the message it matched"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_search_counts_what_it_found() {
    let dir = std::env::temp_dir().join(format!("raven-rune-search-count-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the search count directory");
    let tree = dir.join("tree.json");
    let script = dir.join("search-count.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.20, "type": "tap", "key": "rail-search"}, {"t": 0.60, "type": "type", "text": "release"}, {"t": 1.00, "type": "key", "name": "Enter"}]}"#,
    )
    .expect("write the search count script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--at".to_owned(),
            "1.40".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted search count run must finish");
    let found: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.json")).expect("read the found tree"),
    )
    .expect("the found tree is valid JSON");
    let found_keys = tree_keys(&found);
    assert!(
        found_keys.iter().any(|key| key == "search-count"),
        "the search says what it found: {found_keys:?}"
    );
    assert!(
        tree_has_name(&found, "3 conversations, 1 messages"),
        "the count names the conversations and the messages: {:?}",
        tree_names(&found)
    );
    assert!(
        found_keys
            .iter()
            .any(|key| key == "search-session-demo:plan"),
        "a conversation that matched by its name is in the results: {found_keys:?}"
    );
    assert!(
        found_keys.iter().any(|key| key == "hit-demo:checks-0"),
        "the message that matched is in the results: {found_keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn an_imported_conversation_cannot_be_changed() {
    let dir = std::env::temp_dir().join(format!("raven-rune-imported-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the imported session directory");
    let tree = dir.join("tree.json");
    let script = dir.join("imported.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.20, "type": "wheel", "key": "session-list", "dy": -300}, {"t": 0.60, "type": "tap", "key": "session-imported:notes"}]}"#,
    )
    .expect("write the imported session script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--at".to_owned(),
            "1.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted imported session run must finish");
    let found: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.json")).expect("read the found tree"),
    )
    .expect("the found tree is valid JSON");
    let accessibility = found
        .get("accessibility")
        .expect("the tree carries accessibility nodes");
    let title = a11y_node(accessibility, "session-title").expect("the conversation is named");
    let actions = title
        .get("actions")
        .and_then(serde_json::Value::as_array)
        .map(|actions| {
            actions
                .iter()
                .filter_map(|action| action.as_str())
                .collect::<Vec<_>>()
        })
        .unwrap_or_default();
    assert!(
        !actions.iter().any(|action| *action == "click"),
        "the name of an imported conversation cannot be renamed: {title:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn every_code_block_carries_its_own_copy_button() {
    let dir = std::env::temp_dir().join(format!("raven-rune-code-copy-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the code copy directory");
    let tree = dir.join("tree.json");
    let script = dir.join("code-copy.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "wheel", "dy": 700, "x": 600, "y": 300}]}"#,
    )
    .expect("write the code copy script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--at".to_owned(),
            "0.70".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted code copy run must finish");
    let found = std::fs::read_to_string(dir.join("tree.json")).expect("read the found tree");
    let found: serde_json::Value =
        serde_json::from_str(&found).expect("the found tree is valid JSON");
    assert_eq!(
        tree_name(&found, "code-copy-9-0").as_deref(),
        Some("Copy"),
        "the code block carries a copy button: {:?}",
        tree_keys(&found)
    );
    assert!(
        tree_has_name(&found, "< SH >"),
        "the code block names its language: {:?}",
        tree_keys(&found)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_composer_shows_the_picture_it_carries() {
    let dir = std::env::temp_dir().join(format!("raven-rune-attach-thumb-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the attach thumbnail directory");
    let tree = dir.join("tree.json");
    let script = dir.join("attach-thumb.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "attach-picture-0"}, {"t": 0.90, "type": "tap", "key": "image-preview-close"}]}"#,
    )
    .expect("write the attach thumbnail script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.40".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted attach thumbnail run must finish");
    let opened: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the opened tree"),
    )
    .expect("the opened tree is valid JSON");
    let opened_keys = tree_keys(&opened);
    for key in ["image-preview", "lightbox-image"] {
        assert!(
            opened_keys.iter().any(|found| found == key),
            "the picture of the composer is open on its own: {opened_keys:?}"
        );
    }
    let closed: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the closed tree"),
    )
    .expect("the closed tree is valid JSON");
    let closed_keys = tree_keys(&closed);
    assert!(
        closed_keys.iter().any(|found| found == "attach-picture-0"),
        "the composer shows the picture it carries: {closed_keys:?}"
    );
    assert!(
        !closed_keys.iter().any(|found| found == "lightbox-image"),
        "the picture is put away: {closed_keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn attachment_remove_buttons_reveal_on_hover_and_focus() {
    let dir = std::env::temp_dir().join(format!("raven-rune-attach-reveal-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the attach reveal directory");
    let tree = dir.join("tree.json");
    let script = dir.join("attach-reveal.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.20, "type": "move", "key": "attach-picture-0"},
            {"t": 0.60, "type": "move", "key": "session-demo:plan"},
            {"t": 0.90, "type": "focus_key", "focus_key": "attach-remove-1"},
            {"t": 1.20, "type": "focus_key", "focus_key": "attach-remove-0"},
            {"t": 1.60, "type": "key", "name": "Enter"},
            {"t": 2.00, "type": "move", "key": "attach-file-0"},
            {"t": 2.40, "type": "tap", "key": "attach-remove-0"}
        ]}"#,
    )
    .expect("write the attach reveal script");
    let spec = raven_rune::headless_spec();
    let mut state = (spec.init)();
    state.demo();
    state.attachments.push(raven_rune::app::ComposerAttachment {
        name: "notes.md".into(),
        path: "/work/raven/notes.md".into(),
        uploading: false,
        size: Some(42),
    });
    spec.with_state(state)
        .args([
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.10,0.45,0.80,1.10,1.40,1.80,2.25,2.65".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted attach reveal run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the attach reveal tree is valid JSON")
    };
    let hidden = |tree: &serde_json::Value, key: &str| {
        element_opacity(tree, key).is_some_and(|opacity| opacity < 0.01)
    };
    let shown = |tree: &serde_json::Value, key: &str| {
        element_opacity(tree, key).is_some_and(|opacity| opacity > 0.99)
    };

    let initial = read(0);
    assert!(hidden(&initial, "attach-remove-0"));
    assert!(hidden(&initial, "attach-remove-1"));
    assert!(shown(&initial, "attach-file-icon-1"));
    assert!(tree_name(&initial, "attach-remove-0").is_some());

    let hovered_image = read(1);
    assert!(shown(&hovered_image, "attach-remove-0"));
    assert!(hidden(&hovered_image, "attach-remove-1"));

    let left_image = read(2);
    assert!(hidden(&left_image, "attach-remove-0"));

    let focused_file = read(3);
    assert!(shown(&focused_file, "attach-remove-1"));
    assert!(hidden(&focused_file, "attach-file-icon-1"));
    assert!(a11y_focused(&focused_file, "attach-remove-1"));
    assert!(hidden(&focused_file, "attach-remove-0"));

    let focused_image = read(4);
    assert!(shown(&focused_image, "attach-remove-0"));
    assert!(a11y_focused(&focused_image, "attach-remove-0"));
    assert!(hidden(&focused_image, "attach-remove-1"));
    assert!(shown(&focused_image, "attach-file-icon-1"));

    let removed_image = read(5);
    assert!(
        !tree_keys(&removed_image)
            .iter()
            .any(|key| key == "attach-picture-0"),
        "the keyboard removed the picture"
    );
    assert!(
        tree_keys(&removed_image)
            .iter()
            .any(|key| key == "attach-file-0"),
        "the remaining file moved into the first slot"
    );

    let hovered_file = read(6);
    assert!(shown(&hovered_file, "attach-remove-0"));
    assert!(hidden(&hovered_file, "attach-file-icon-0"));

    let removed_file = read(7);
    assert!(
        !tree_keys(&removed_file)
            .iter()
            .any(|key| key == "attach-file-0" || key == "attach-remove-0"),
        "the click removed the file: {:?}",
        tree_keys(&removed_file)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_task_opens_into_the_board_of_its_steps() {
    run_scene_script(
        "demo",
        r#"[
        {"t":0.1,"type":"tap","key":"desk-toggle"},
        {"t":0.5,"type":"tap","key":"desk-tab-tasks"},
        {"t":0.9,"type":"tap","key":"desk-task-demo:checks-g1"},
        {"t":1.4,"type":"tap","key":"task-link-s1-dag-run-1"},
        {"t":2.0,"type":"tap","key":"desk-pane-3-close"}
    ]"#,
        "1.2,1.8,2.5",
        &[
            &["task-link-s1-dag-run-1", "task-step-g1-s1"],
            &[
                "task-fork-3",
                "task-canvas-3",
                "task-step-3-read-notes",
                "task-step-3-plan",
                "task-step-3-build",
                "task-step-3-check",
            ],
            &["desk-panes"],
        ],
        &[&["task-open-run-1"], &["dag-page"], &["task-fork-3"]],
    );
}

#[test]
fn a_preset_can_be_chosen_on_a_machine() {
    let dir = std::env::temp_dir().join(format!("raven-rune-presets-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the presets directory");
    let tree = dir.join("tree.json");
    let script = dir.join("presets.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "agents"}, {"t": 0.60, "type": "tap", "key": "extagents-tab-machines"}, {"t": 0.95, "type": "tap", "key": "machine-lab-box"}, {"t": 1.30, "type": "tap", "key": "machine-connect-open"}]}"#,
    )
    .expect("write the presets script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted presets run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the presets tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the presets tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "machine-connect",
        "machine-connect-close",
        "machine-connect-options",
        "machine-connect-option-claude_code",
        "machine-connect-option-codex",
        "machine-connect-option-gemini_cli",
        "machine-connect-do",
        "machine-connect-cwd",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the presets tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_key_on_this_computer_can_be_picked_for_the_machine() {
    let dir = std::env::temp_dir().join(format!("raven-rune-machine-keys-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the machine keys directory");
    let tree = dir.join("tree.json");
    let script = dir.join("machine-keys.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "agents"}, {"t": 0.60, "type": "tap", "key": "extagents-tab-machines"}, {"t": 0.95, "type": "tap", "key": "machines-register"}, {"t": 1.40, "type": "wheel", "dy": -300, "x": 530, "y": 420}, {"t": 1.65, "type": "tap", "key": "machine-key-~/.ssh/id_rsa"}]}"#,
    )
    .expect("write the machine keys script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.15,1.95".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted machine keys run must finish");
    let opened =
        std::fs::read_to_string(dir.join("tree.0.json")).expect("read the opened form tree");
    let opened: serde_json::Value =
        serde_json::from_str(&opened).expect("the opened form tree is valid JSON");
    let keys = tree_keys(&opened);
    for key in [
        "machine-form",
        "machine-form-key",
        "machine-local-keys",
        "machine-key-~/.ssh/id_ed25519",
        "machine-key-~/.ssh/id_rsa",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the machine keys tree has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_value(&opened, "machine-form-key").as_deref(),
        Some("~/.ssh/id_ed25519"),
        "the key field starts on the key this computer has"
    );
    let chosen = std::fs::read_to_string(dir.join("tree.1.json")).expect("read the chosen tree");
    let chosen: serde_json::Value =
        serde_json::from_str(&chosen).expect("the chosen tree is valid JSON");
    assert_eq!(
        tree_value(&chosen, "machine-form-key").as_deref(),
        Some("~/.ssh/id_rsa"),
        "the key the reader picked is in the field"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_models_a_provider_serves_can_be_picked_at_once() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-provider-models-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the provider models directory");
    let tree = dir.join("tree.json");
    let script = dir.join("provider-models.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "settings"},
            {"t": 0.60, "type": "tap", "key": "settings-nav-providers"},
            {"t": 1.00, "type": "tap", "key": "provider-add-model"},
            {"t": 1.40, "type": "tap", "key": "provider-sheet-row-acme-chat-2"}
        ]}"#,
    )
    .expect("write the provider models script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.25,1.85".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted provider models run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read provider models tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the provider models tree is valid JSON")
    };
    let sheet = read(0);
    let keys = tree_keys(&sheet);
    for key in [
        "settings-providers-page",
        "provider-add-model",
        "provider-sheet",
        "provider-sheet-search",
        "provider-sheet-row-acme-chat-2",
        "model-tags-acme-chat-2-reasoning",
        "provider-sheet-all",
        "provider-sheet-add",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the provider models tree has no {key}: {keys:?}"
        );
    }
    assert!(
        element_rect(&sheet, "model-tags-acme-chat-2-window").is_some(),
        "the model row carries the context window badge"
    );
    assert!(
        !keys
            .iter()
            .any(|found| found == "provider-sheet-row-acme-chat-1"),
        "a model already on the provider is not offered again: {keys:?}"
    );
    let picked = read(1);
    let accessibility = picked
        .get("accessibility")
        .expect("the picked sheet tree carries accessibility nodes");
    let row = a11y_node(accessibility, "provider-sheet-row-acme-chat-2")
        .expect("the picked row is present");
    let states: Vec<String> = row
        .get("states")
        .and_then(serde_json::Value::as_array)
        .map(|states| {
            states
                .iter()
                .filter_map(serde_json::Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default();
    assert!(
        states.iter().any(|state| state == "checked"),
        "the clicked row is ticked: {states:?}"
    );
    assert!(
        tree_has_name(&picked, "Add (1)"),
        "the footer counts the ticked model: {:?}",
        tree_names(&picked)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_provider_catalogue_preselects_filters_and_opens_advanced() {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-provider-catalogue-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the provider catalogue directory");
    let tree = dir.join("tree.json");
    let script = dir.join("provider-catalogue.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "settings"},
            {"t": 0.50, "type": "tap", "key": "settings-nav-providers"},
            {"t": 1.10, "type": "tap", "key": "provider-filter-toggle"},
            {"t": 1.50, "type": "tap", "key": "provider-filter-gateway"},
            {"t": 2.00, "type": "tap", "key": "provider-filter-toggle"},
            {"t": 2.30, "type": "tap", "key": "provider-filter-all"},
            {"t": 2.60, "type": "focus_key", "focus_key": "provider-search"},
            {"t": 2.80, "type": "type", "text": "zzz"},
            {"t": 3.20, "type": "tap", "key": "provider-advanced-toggle"},
            {"t": 3.60, "type": "tap", "key": "provider-header-add"}
        ]}"#,
    )
    .expect("write the provider catalogue script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.90,1.35,1.80,2.55,3.10,3.55,3.95".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted provider catalogue run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read provider catalogue tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the provider catalogue tree is valid JSON")
    };
    let base = read(0);
    let keys = tree_keys(&base);
    for key in [
        "settings-providers-page",
        "provider-search",
        "provider-filter-toggle",
        "provider-list",
        "provider-acme",
        "provider-default-acme",
        "provider-dot-acme",
        "provider-detail-acme",
        "provider-state",
        "provider-probe-check",
        "provider-key",
        "provider-key-show",
        "provider-key-link",
        "provider-save",
        "provider-add-model",
        "provider-advanced-toggle",
        "provider-foot",
        "provider-disconnect",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the provider page has no {key}: {keys:?}"
        );
    }
    assert!(
        tree_has_name(&base, "Check connection"),
        "the probe link says check connection: {:?}",
        tree_names(&base)
    );
    assert!(
        !keys.iter().any(|found| found == "provider-none"),
        "the current provider is selected without a prompt: {keys:?}"
    );
    assert!(
        !keys.iter().any(|found| found == "provider-site-link"),
        "the key link is the one way out of the page: {keys:?}"
    );
    let menu = read(1);
    let keys = tree_keys(&menu);
    for key in [
        "provider-filter-menu",
        "provider-filter-all",
        "provider-filter-on",
        "provider-filter-direct",
        "provider-filter-gateway",
        "provider-filter-oauth",
        "provider-filter-local",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the filter menu has no {key}: {keys:?}"
        );
    }
    let empty = read(2);
    let keys = tree_keys(&empty);
    assert!(
        keys.iter().any(|found| found == "provider-list-empty"),
        "the gateway filter leaves no match: {keys:?}"
    );
    assert!(
        !keys.iter().any(|found| found == "provider-acme"),
        "the direct vendor is filtered out: {keys:?}"
    );
    let restored = read(3);
    let keys = tree_keys(&restored);
    assert!(keys.iter().any(|found| found == "provider-acme"));
    let searched = read(4);
    let keys = tree_keys(&searched);
    assert!(keys.iter().any(|found| found == "provider-list-empty"));
    assert!(!keys.iter().any(|found| found == "provider-acme"));
    let advanced = read(5);
    let keys = tree_keys(&advanced);
    for key in [
        "provider-base",
        "provider-header-add",
        "provider-overlay-add",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the advanced fold has no {key}: {keys:?}"
        );
    }
    let form = read(6);
    let keys = tree_keys(&form);
    for key in [
        "provider-header-form",
        "provider-header-name",
        "provider-header-value",
        "provider-header-save",
        "provider-header-cancel",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the header form has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_model_settings_roles_open_the_shared_picker() {
    let dir = std::env::temp_dir().join(format!("raven-rune-roles-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the roles directory");
    let tree = dir.join("tree.json");
    let script = dir.join("roles.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "settings"},
            {"t": 0.50, "type": "tap", "key": "settings-nav-models"},
            {"t": 0.90, "type": "tap", "key": "chat-params-toggle"},
            {"t": 1.30, "type": "tap", "key": "role-pill-title"},
            {"t": 1.80, "type": "focus_key", "focus_key": "role-search"},
            {"t": 2.00, "type": "type", "text": "our-finetune"},
            {"t": 3.10, "type": "key", "name": "Escape"}
        ]}"#,
    )
    .expect("write the roles script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80,1.20,1.70,2.80,3.50".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted roles run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read roles tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the roles tree is valid JSON")
    };
    let roles = read(0);
    let keys = tree_keys(&roles);
    for key in [
        "settings-roles-page",
        "settings-roles",
        "role-row-chat",
        "role-row-title",
        "role-row-memllm",
        "role-row-embedding",
        "role-row-rerank",
        "role-row-multimodal",
        "role-row-image",
        "role-row-speech",
        "role-row-video",
        "role-optional-embedding",
        "chat-params-toggle",
        "role-pill-chat",
        "role-pill-title",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the roles page has no {key}: {keys:?}"
        );
    }
    let params = read(1);
    let keys = tree_keys(&params);
    for key in [
        "chat-params",
        "chat-effort-default",
        "chat-effort-minimal",
        "chat-effort-low",
        "chat-effort-medium",
        "chat-effort-high",
        "chat-iters-dec",
        "chat-iters-inc",
        "chat-iters-value",
        "chat-context-value",
        "chat-context-auto",
        "chat-context-pin",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the chat parameters drawer has no {key}: {keys:?}"
        );
    }
    let picker = read(2);
    let keys = tree_keys(&picker);
    for key in [
        "role-picker",
        "role-search",
        "model-slot",
        "role-model-title-acme-acme-chat-1",
        "model-tags-acme-acme-chat-1-reasoning",
        "model-tags-acme-acme-chat-1-function-call",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the role picker has no {key}: {keys:?}"
        );
    }
    assert!(
        element_rect(&picker, "model-tags-acme-acme-chat-1-window").is_some(),
        "the picker row carries the context window badge"
    );
    assert!(
        tree_has_name(&picker, "Search or type a model ID..."),
        "the picker searches or types a model id: {:?}",
        tree_names(&picker)
    );
    let typed = read(3);
    assert!(
        tree_keys(&typed)
            .iter()
            .any(|found| found == "role-typed-title-our-finetune"),
        "the typed row is offered for the role: {:?}",
        tree_keys(&typed)
    );
    assert!(
        tree_has_name(&typed, "Use our-finetune") && tree_has_name(&typed, "Add to Acme"),
        "the typed row names the id and provider: {:?}",
        tree_names(&typed)
    );
    let closed = read(4);
    let keys = tree_keys(&closed);
    assert!(
        !keys.iter().any(|found| found == "role-picker"),
        "Escape closes the picker: {keys:?}"
    );
    assert!(
        keys.iter().any(|found| found == "settings-shell"),
        "Escape closes the picker, not the settings dialog: {keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_usage_settings_page_draws_its_cards() {
    let dir = std::env::temp_dir().join(format!("raven-rune-usage-page-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the usage page directory");
    let tree = dir.join("tree.json");
    let script = dir.join("usage-page.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "settings"},
            {"t": 0.50, "type": "tap", "key": "settings-nav-usage"}
        ]}"#,
    )
    .expect("write the usage page script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted usage page run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the usage tree");
    let page: serde_json::Value = serde_json::from_str(&raw).expect("the usage tree is valid JSON");
    let keys = tree_keys(&page);
    for key in [
        "settings-usage-page",
        "usage-range-card",
        "usage-1",
        "usage-7",
        "usage-30",
        "usage-90",
        "usage-custom",
        "usage-tiles",
        "usage-bars-card",
        "usage-bar-2026-12-30",
        "usage-models-card",
        "usage-models-table",
        "usage-tools-card",
        "usage-tools-table",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the usage page has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "usage-empty-card"),
        "a populated usage range draws the cards: {keys:?}"
    );
    assert!(
        tree_has_name(&page, "Estimated cost")
            && tree_has_name(&page, "By model")
            && tree_has_name(&page, "By tool"),
        "the usage cards are named: {:?}",
        tree_names(&page)
    );
    assert!(
        tree_has_name(&page, "No price"),
        "an unpriced model row says so: {:?}",
        tree_names(&page)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_typed_model_row_cycles_its_kind_with_glyphs() {
    let dir = std::env::temp_dir().join(format!("raven-rune-typed-kind-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the typed kind directory");
    let tree = dir.join("tree.json");
    let script = dir.join("typed-kind.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "settings"},
            {"t": 0.50, "type": "tap", "key": "settings-nav-providers"},
            {"t": 0.90, "type": "tap", "key": "provider-add-model"},
            {"t": 1.30, "type": "focus_key", "focus_key": "provider-sheet-search"},
            {"t": 1.50, "type": "type", "text": "zzz-new-model"},
            {"t": 2.00, "type": "tap", "key": "provider-sheet-typed-kind"},
            {"t": 2.40, "type": "tap", "key": "provider-sheet-typed-kind"}
        ]}"#,
    )
    .expect("write the typed kind script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.85,2.25,2.65".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted typed kind run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read typed kind tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the typed kind tree is valid JSON")
    };
    let auto = read(0);
    let keys = tree_keys(&auto);
    assert!(
        keys.iter().any(|found| found == "provider-sheet-add-typed")
            && keys
                .iter()
                .any(|found| found == "provider-sheet-typed-kind"),
        "the typed row is offered: {keys:?}"
    );
    assert!(
        tree_has_name(&auto, "Auto") && !tree_has_name(&auto, "Text"),
        "the chip starts on Auto without a glyph: {:?}",
        tree_names(&auto)
    );
    let text = read(1);
    assert!(
        tree_has_name(&text, "Text")
            && element_rect(&text, "provider-sheet-typed-kind-glyph").is_some(),
        "the first press states Text with its glyph: {:?}",
        tree_names(&text)
    );
    let image = read(2);
    assert!(
        tree_has_name(&image, "Image"),
        "the next press follows the React kind order: {:?}",
        tree_names(&image)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_role_clear_button_waits_for_hover_or_focus() {
    let dir = std::env::temp_dir().join(format!("raven-rune-role-clear-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the role clear directory");
    let tree = dir.join("tree.json");
    let script = dir.join("role-clear.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "settings"},
            {"t": 0.50, "type": "tap", "key": "settings-nav-models"},
            {"t": 0.90, "type": "focus_key", "focus_key": "role-pill-title"}
        ]}"#,
    )
    .expect("write the role clear script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80,1.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted role clear run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read role clear tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the role clear tree is valid JSON")
    };
    let idle = tree_keys(&read(0));
    assert!(
        !idle.iter().any(|key| key == "role-clear-title"),
        "the clear button waits off-screen until the pill answers: {idle:?}"
    );
    let focused_tree = read(1);
    let focused = tree_keys(&focused_tree);
    for key in ["role-pill-title", "role-clear-title"] {
        assert!(
            focused.iter().any(|found| found == key),
            "focusing the pill shows its clear button: {focused:?}"
        );
    }
    let wrap = element_rect(&focused_tree, "role-pill-wrap-title").expect("the pill box");
    let clear = element_rect(&focused_tree, "role-clear-title").expect("the clear box");
    assert!(
        (clear[0] + clear[2] - (wrap[0] + wrap[2])).abs() <= 2.0,
        "the clear button sits on the pill's right edge: {clear:?} against {wrap:?}"
    );
    assert!(
        (clear[1] - wrap[1]).abs() <= 2.0 && (clear[3] - wrap[3]).abs() <= 2.0,
        "the clear button covers the pill's right slot: {clear:?} against {wrap:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_node_of_a_graph_can_be_read_in_full() {
    let frames = run_scene_script(
        "demo",
        r#"[
        {"t":0.1,"type":"tap","key":"delivery-open-21"},
        {"t":0.6,"type":"tap","key":"desk-pane-3-solo"},
        {"t":1.1,"type":"tap","key":"task-step-3-read-notes"},
        {"t":1.7,"type":"tap","key":"task-order-3"},
        {"t":2.3,"type":"tap","key":"task-back-3"},
        {"t":2.9,"type":"tap","key":"task-file-3-0"}
    ]"#,
        "1.5,2.1,2.7,3.4",
        &[
            &[
                "task-context-3",
                "task-order-3",
                "task-record-3",
                "task-message-3-0",
                "task-canvas-3",
            ],
            &["task-spec-3", "task-copy-3", "task-instruction-3"],
            &["task-canvas-3", "task-file-3-0"],
            &["desk-pane-4", "desk-pane-4-change-copy"],
        ],
        &[
            &["dag-page"],
            &["task-record-3"],
            &["task-tabs-3"],
            &["dag-page"],
        ],
    );
    assert!(tree_has_name(&frames[0], "planner x2"));
}

#[test]
fn the_graph_of_a_run_shows_its_nodes_in_the_layers_they_belong_to() {
    let dir = std::env::temp_dir().join(format!("raven-rune-dag-graph-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the dag graph directory");
    let tree = dir.join("tree.json");
    let script = dir.join("dag-graph.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "delivery-open-21"}]}"#,
    )
    .expect("write the dag graph script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted dag graph run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the dag graph tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the dag graph tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "task-fork-graph",
        "task-step-3-read-notes",
        "task-step-3-plan",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the dag graph tree has no {key}: {keys:?}"
        );
    }
    let accessibility = tree
        .get("accessibility")
        .expect("the tree carries accessibility nodes");
    let first = a11y_node(accessibility, "task-step-3-read-notes")
        .expect("the first node of the graph is on the canvas");
    let second = a11y_node(accessibility, "task-step-3-plan")
        .expect("the second node of the graph is on the canvas");
    assert_eq!(
        first.get("role").and_then(serde_json::Value::as_str),
        Some("button"),
        "a node of the graph can be pressed"
    );
    let first_bounds = first
        .get("bounds")
        .and_then(serde_json::Value::as_array)
        .expect("the first node has bounds");
    let second_bounds = second
        .get("bounds")
        .and_then(serde_json::Value::as_array)
        .expect("the second node has bounds");
    let first_bottom = first_bounds[1]
        .as_f64()
        .expect("the first node has a top edge")
        + first_bounds[3]
            .as_f64()
            .expect("the first node has a height");
    let second_top = second_bounds[1]
        .as_f64()
        .expect("the second node has a top edge");
    assert!(
        second_top >= first_bottom,
        "a node that waits for another sits below it, got {second_top} and {first_bottom}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_picture_opens_on_its_own_and_a_press_puts_it_away() {
    let dir = std::env::temp_dir().join(format!("raven-rune-lightbox-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the lightbox directory");
    let tree = dir.join("tree.json");
    let script = dir.join("lightbox.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.20, "type": "tap", "key": "tool-call-detail-17"}, {"t": 0.60, "type": "tap", "key": "tool-call-image-17-shot.png"}, {"t": 1.20, "type": "tap", "key": "image-preview-close"}]}"#,
    )
    .expect("write the lightbox script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.00,1.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted lightbox run must finish");
    let opened: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the opened tree"),
    )
    .expect("the opened tree is valid JSON");
    let keys = tree_keys(&opened);
    for key in ["image-preview", "lightbox-image", "image-preview-close"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the opened picture tree has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_name(&opened, "lightbox-image").as_deref(),
        Some("shot.png"),
        "the opened picture carries the name the card gave it"
    );
    let closed: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the closed tree"),
    )
    .expect("the closed tree is valid JSON");
    let keys = tree_keys(&closed);
    assert!(
        !keys.iter().any(|found| found == "image-preview"),
        "the picture is put away: {keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_graph_of_a_run_can_be_zoomed_into() {
    let dir = std::env::temp_dir().join(format!("raven-rune-dag-zoom-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the dag zoom directory");
    let tree = dir.join("tree.json");
    let script = dir.join("dag-zoom.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.20, "type": "tap", "key": "delivery-open-21"}, {"t": 0.60, "focus_key": "task-canvas-3"}, {"t": 0.80, "type": "key", "name": "+"}, {"t": 1.00, "type": "key", "name": "+"}]}"#,
    )
    .expect("write the dag zoom script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.40,1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted dag zoom run must finish");
    let fitted: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the fitted tree"),
    )
    .expect("the fitted tree is valid JSON");
    let zoomed: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the zoomed tree"),
    )
    .expect("the zoomed tree is valid JSON");
    let before = a11y_bounds(&fitted, "task-step-3-read-notes")
        .expect("the node of the graph is on the canvas");
    let after = a11y_bounds(&zoomed, "task-step-3-read-notes")
        .expect("the node of the graph is on the canvas");
    assert!(
        after[2] > before[2],
        "the node grows when the graph is zoomed into, got {} and {}",
        before[2],
        after[2]
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_picture_the_reader_sent_stands_above_the_question() {
    let dir = std::env::temp_dir().join(format!("raven-rune-ask-photo-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the ask photo directory");
    let tree = dir.join("tree.json");
    let script = dir.join("ask-photo.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.20, "type": "tap", "key": "session-demo:plan"}, {"t": 0.60, "type": "wheel", "dy": 700, "x": 400, "y": 80}, {"t": 1.00, "type": "tap", "key": "ask-photo-12-build-failure.png"}]}"#,
    )
    .expect("write the ask photo script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted ask photo run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the ask photo tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the ask photo tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in ["image-preview", "lightbox-image"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the ask photo tree has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_name(&tree, "lightbox-image").as_deref(),
        Some("build-failure.png"),
        "the picture that opened carries the name the reader gave it"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_credential_card_waits_in_the_conversation_that_asked_for_it() {
    let dir = std::env::temp_dir().join(format!("raven-rune-credential-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the credential directory");
    let tree = dir.join("tree.json");
    let script = dir.join("credential.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "session-demo:plan"}]}"#,
    )
    .expect("write the credential script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.05,0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted credential run must finish");
    let before_raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the first tree");
    let before: serde_json::Value =
        serde_json::from_str(&before_raw).expect("the first tree is valid JSON");
    let before_keys = tree_keys(&before);
    assert!(
        !before_keys.iter().any(|found| found == "credential-card"),
        "the card of another conversation stands in the reader's way: {before_keys:?}"
    );
    let after_raw = std::fs::read_to_string(dir.join("tree.1.json")).expect("read the second tree");
    let after: serde_json::Value =
        serde_json::from_str(&after_raw).expect("the second tree is valid JSON");
    let after_keys = tree_keys(&after);
    for key in ["credential-card", "credential-save", "credential-skip"] {
        assert!(
            after_keys.iter().any(|found| found == key),
            "the credential tree has no {key}: {after_keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_conversation_waiting_on_the_reader_says_so_and_keeps_its_card() {
    let dir = std::env::temp_dir().join(format!("raven-rune-waiting-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the waiting directory");
    let tree = dir.join("tree.json");
    let script = dir.join("waiting.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "session-demo:plan"}]}"#,
    )
    .expect("write the waiting script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.05,0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted waiting run must finish");
    let before_raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the first tree");
    let before: serde_json::Value =
        serde_json::from_str(&before_raw).expect("the first tree is valid JSON");
    let before_keys = tree_keys(&before);
    assert!(
        before_keys
            .iter()
            .any(|found| found == "session-waiting-demo:plan"),
        "the rail does not say the conversation is waiting: {before_keys:?}"
    );
    assert!(
        !before_keys.iter().any(|found| found == "approval-ap-1"),
        "the approval of another conversation stands in the reader's way: {before_keys:?}"
    );
    let after_raw = std::fs::read_to_string(dir.join("tree.1.json")).expect("read the second tree");
    let after: serde_json::Value =
        serde_json::from_str(&after_raw).expect("the second tree is valid JSON");
    let after_keys = tree_keys(&after);
    for key in ["approval-ap-1", "deny", "allow-always", "allow"] {
        assert!(
            after_keys.iter().any(|found| found == key),
            "the waiting tree has no {key}: {after_keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_new_conversation_can_be_started_in_a_folder_the_host_opens() {
    let dir = std::env::temp_dir().join(format!("raven-rune-workdir-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the workdir directory");
    let tree = dir.join("tree.json");
    let script = dir.join("workdir.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "new-session"}]}"#,
    )
    .expect("write the workdir script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted workdir run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the workdir tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the workdir tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "new-session-menu",
        "new-session-default",
        "new-session-pick",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the folder menu has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn import_session_from_more_keeps_the_conversation_in_view() {
    let tree = flow_scene(
        "demo",
        serde_json::json!([
            {"t":0.10,"type":"tap","key":"rail-more"},
            {"t":0.60,"type":"tap","key":"import-session"}
        ]),
    );
    let keys = tree_keys(&tree);
    assert!(keys.iter().any(|k| k == "raven-window"));
    assert!(
        !keys
            .iter()
            .any(|k| k == "import-export-page" || k == "settings-page")
    );
}

#[test]
fn import_sync_rail_shows_progress_and_only_the_available_actions() {
    for (scene, name, control) in [
        (
            "import-running",
            "Syncing data 45% \u{b7} 3/6",
            "import-row-stop",
        ),
        ("import-paused", "Resume import", "import-row-main"),
        ("import-finished", "Retry what failed", "import-row-dismiss"),
    ] {
        let tree = flow_scene(scene, serde_json::json!([]));
        let keys = tree_keys(&tree);
        for key in ["import-row", "import-row-progress", control] {
            assert!(
                keys.iter().any(|k| k == key),
                "{scene}: {key} absent from {keys:?}"
            );
        }
        assert_eq!(
            tree_name(&tree, "import-row-main").as_deref(),
            Some(name),
            "{scene}"
        );
        assert_eq!(
            keys.iter().any(|k| k == "import-row-stop"),
            scene == "import-running"
        );
        assert_eq!(
            keys.iter().any(|k| k == "import-row-dismiss"),
            scene == "import-finished"
        );
    }
    let dismissed = flow_scene(
        "import-finished",
        serde_json::json!([{"t":0.30,"type":"tap","key":"import-row-dismiss"}]),
    );
    assert!(!tree_keys(&dismissed).iter().any(|k| k == "import-row"));
}

#[test]
fn import_duplicate_package_offers_both_choices() {
    let tree = flow_scene("import-duplicate", serde_json::json!([]));
    let keys = tree_keys(&tree);
    for key in [
        "confirm-sheet",
        "confirm-sheet-title",
        "confirm-sheet-body",
        "confirm-sheet-cancel",
        "confirm-sheet-alt",
        "confirm-sheet-ok",
    ] {
        assert!(keys.iter().any(|k| k == key), "{key}: {keys:?}");
    }
    assert_eq!(
        tree_name(&tree, "confirm-sheet-title").as_deref(),
        Some("Already imported")
    );
    assert_eq!(
        tree_name(&tree, "confirm-sheet-cancel").as_deref(),
        Some("Cancel")
    );
    assert_eq!(
        tree_name(&tree, "confirm-sheet-alt").as_deref(),
        Some("Import anyway")
    );
    assert_eq!(
        tree_name(&tree, "confirm-sheet-ok").as_deref(),
        Some("Open existing")
    );
}

#[test]
fn a_workspace_file_can_be_shown_on_the_host() {
    let dir = std::env::temp_dir().join(format!("raven-rune-reveal-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the reveal directory");
    let tree = dir.join("tree.json");
    let script = dir.join("reveal.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "workspace-tab-files"}]}"#,
    )
    .expect("write the reveal script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted reveal run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the reveal tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the reveal tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "workspace-files",
        "workspace-preview",
        "workspace-reveal",
        "workspace-open",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the workspace tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_workspace_path_can_be_copied() {
    let dir = std::env::temp_dir().join(format!("raven-rune-copy-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the copy directory");
    let tree = dir.join("tree.json");
    let script = dir.join("copy.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "workspace-tab-files"}]}"#,
    )
    .expect("write the copy script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted copy run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the copy tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the copy tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in ["workspace-preview", "workspace-copy", "workspace-reveal"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the workspace tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_markdown_file_is_read_as_prose_in_the_workspace() {
    let dir = std::env::temp_dir().join(format!("raven-rune-prose-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the prose directory");
    let tree = dir.join("tree.json");
    let script = dir.join("prose.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "workspace-tab-files"}]}"#,
    )
    .expect("write the prose script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted prose run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the prose tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the prose tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in ["workspace-preview", "file-markdown", "workspace-source"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the workspace tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_file_in_the_desk_reads_the_way_the_workspace_reads_it() {
    let dir = std::env::temp_dir().join(format!("raven-rune-desk-file-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the desk file directory");
    let tree = dir.join("tree.json");
    let script = dir.join("desk-file.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "desk-toggle"}]}"#,
    )
    .expect("write the desk file script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted desk file run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the desk file tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the desk file tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "desk-panes",
        "csv-table",
        "json-tree",
        "desk-pane-1-copy",
        "desk-pane-2-source",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the desk tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_title_of_the_conversation_can_be_renamed_where_it_is_shown() {
    let dir = std::env::temp_dir().join(format!("raven-rune-title-rename-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the title rename directory");
    let tree = dir.join("tree.json");
    let script = dir.join("title-rename.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "session-title"}, {"t": 0.40, "type": "focus_key", "focus_key": "title-rename"}, {"t": 0.60, "type": "type", "text": "Cut the release"}, {"t": 0.90, "type": "key", "name": "Enter"}]}"#,
    )
    .expect("write the title rename script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.30,1.30".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted title rename run must finish");
    let opened: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the opened title tree"),
    )
    .expect("the opened title tree is valid JSON");
    assert!(
        tree_keys(&opened).iter().any(|key| key == "title-rename"),
        "the title did not become a field: {:?}",
        tree_keys(&opened)
    );
    let renamed: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the renamed title tree"),
    )
    .expect("the renamed title tree is valid JSON");
    let name = tree_name(&renamed, "session-title").expect("the title has a name");
    assert!(
        name.starts_with("Cut the"),
        "the conversation was not renamed: {name}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_conversation_menu_offers_the_export_and_the_report() {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-conversation-menu-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the conversation menu directory");
    let tree = dir.join("tree.json");
    let script = dir.join("conversation-menu.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.20, "type": "tap", "key": "conversation-menu"}, {"t": 0.60, "type": "tap", "key": "conversation-menu-report"}]}"#,
    )
    .expect("write the conversation menu script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.50,1.00".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted conversation menu run must finish");
    let open: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the open menu tree"),
    )
    .expect("the open menu tree is valid JSON");
    let keys = tree_keys(&open);
    for key in ["conversation-menu-export", "conversation-menu-report"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the conversation menu has no {key}: {keys:?}"
        );
    }
    let chosen: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the chosen menu tree"),
    )
    .expect("the chosen menu tree is valid JSON");
    assert!(
        tree_keys(&chosen)
            .iter()
            .any(|found| found == "export-step-problem"),
        "the report did not open: {:?}",
        tree_keys(&chosen)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_composer_bar_leaves_the_model_room_to_be_read() {
    let dir = std::env::temp_dir().join(format!("raven-rune-composer-bar-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the composer bar directory");
    let tree = dir.join("tree.json");
    let script = dir.join("composer-bar.json");
    std::fs::write(&script, r#"{"events": []}"#).expect("write the composer bar script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted composer bar run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the composer bar tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the composer bar tree is valid JSON");
    let model = element_rect(&tree, "model-chip").expect("the model chip has a box");
    assert!(
        model[2] >= 60.0,
        "the model chip has no room for its name: {model:?}"
    );
    let plus = element_rect(&tree, "plus-toggle").expect("the add button has a box");
    let at = element_rect(&tree, "knowledge-toggle").expect("the at button has a box");
    assert!(
        plus[0] < at[0] && at[0] < model[0],
        "the actions do not sit left of the session segment: {plus:?} {at:?} {model:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_composer_is_taller_with_the_readers_drag() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-composer-height-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the composer height directory");
    let tree = dir.join("tree.json");
    let script = dir.join("composer-height.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "drag", "key": "composer-grip", "dx": 0, "dy": -80}]}"#,
    )
    .expect("write the composer height script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted composer height run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the composer tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the composer tree is valid JSON");
    let rect = element_rect(&tree, "composer").expect("the composer has a box");
    assert!(
        rect[3] > 51.0,
        "the composer did not grow with the drag: {rect:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_desk_button_says_what_the_desk_is_doing() {
    let dir = std::env::temp_dir().join(format!("raven-rune-desk-chip-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the desk chip directory");
    let tree = dir.join("tree.json");
    let script = dir.join("desk-chip.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "desk-toggle"}]}"#,
    )
    .expect("write the desk chip script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.05,0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted desk chip run must finish");
    let closed: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the closed desk tree"),
    )
    .expect("the closed desk tree is valid JSON");
    let name = tree_name(&closed, "desk-toggle").expect("the desk button has a name");
    assert!(
        name.contains("2 running"),
        "the desk button does not say what is running: {name}"
    );
    assert!(
        name.contains("Needs you"),
        "the desk button does not say what waits on the reader: {name}"
    );
    assert!(
        name.contains("2 new"),
        "the session and task edits are unread: {name}"
    );
    assert_eq!(
        tree_name(&closed, "desk-badge").as_deref(),
        Some("+2"),
        "the desk button must count both the session edit and the task edit"
    );
    let open: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the open desk tree"),
    )
    .expect("the open desk tree is valid JSON");
    let name = tree_name(&open, "desk-toggle").expect("the desk button has a name");
    assert!(
        name.starts_with("Collapse workspace"),
        "the open desk button does not say what it does: {name}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_code_file_in_the_workspace_is_read_as_its_lines() {
    let dir = std::env::temp_dir().join(format!("raven-rune-code-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the code directory");
    let tree = dir.join("tree.json");
    let script = dir.join("code.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "workspace-tab-files"}, {"t": 0.30, "type": "tap", "key": "fs-/work/raven/main.rs"}]}"#,
    )
    .expect("write the code script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted code run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the code tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the code tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in ["workspace-preview", "code-lines"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the code tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_workspace_preview_shows_one_localized_failure_for_each_file() {
    use raven_rune::app::{State, Update};
    use raven_rune::i18n::{set_language, shared};

    fn picture(state: &mut State) {
        state.demo();
        state.language = "zh".into();
        set_language(&state.language);
        let path = "/work/missing.png".to_owned();
        state.preview_page = Some(path.clone());
        state.workspace_image = Some(path.clone());
        state.apply(
            Update::WorkspaceImage {
                path,
                image: None,
                error: shared("gui.ws.file_gone"),
            },
            &mut rune::Tx::default(),
        );
    }

    fn document(state: &mut State) {
        state.demo();
        state.language = "zh".into();
        set_language(&state.language);
        let path = "/work/slides.pdf".to_owned();
        state.preview_page = Some(path.clone());
        state.workspace_page_path = Some(path.clone());
        state.apply(
            Update::WorkspacePage {
                path,
                page: 1,
                pages: None,
                image: None,
                error: shared("gui.ws.render_failed"),
                gone: false,
            },
            &mut rune::Tx::default(),
        );
    }

    for (scene, key) in [
        ("missing-picture", "gui.ws.file_gone"),
        ("failed-page", "gui.ws.render_failed"),
    ] {
        let mut spec = raven_rune::headless_spec();
        spec.scenes = &[("missing-picture", picture), ("failed-page", document)];
        let trees = scene_snapshots(spec, scene, serde_json::json!([]), "0.30");
        let expected = shared(key).unwrap();
        let generic = shared("gui.ws.img_broken").unwrap();
        set_language("en");
        assert!(!expected.is_ascii());
        assert_eq!(
            tree_names(&trees[0])
                .iter()
                .filter(|name| **name == expected)
                .count(),
            1
        );
        assert!(!tree_has_name(&trees[0], &generic));
        assert!(!tree_has_name(&trees[0], &shared(key).unwrap()));
    }
}

#[test]
fn a_picture_in_the_workspace_is_drawn() {
    let dir = std::env::temp_dir().join(format!("raven-rune-picture-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the picture directory");
    let tree = dir.join("tree.json");
    let script = dir.join("picture.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "workspace-tab-files"}, {"t": 0.30, "type": "tap", "key": "fs-/work/raven/diagram.png"}]}"#,
    )
    .expect("write the picture script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted picture run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the picture tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the picture tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in ["workspace-picture", "workspace-copy"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the picture tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_workspace_file_can_be_handed_to_an_application() {
    let dir = std::env::temp_dir().join(format!("raven-rune-apps-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the apps directory");
    let tree = dir.join("tree.json");
    let script = dir.join("apps.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "workspace-tab-files"}, {"t": 0.30, "type": "tap", "key": "workspace-open-with"}]}"#,
    )
    .expect("write the apps script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted apps run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the apps tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the apps tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in ["open-with-menu", "open-with-keynote", "open-with-textedit"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the apps tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_application_a_reader_picks_is_remembered_for_that_kind_of_file() {
    let dir = std::env::temp_dir().join(format!("raven-rune-remembered-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the remembered directory");
    let tree = dir.join("tree.json");
    let script = dir.join("remembered.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "workspace-tab-files"}, {"t": 0.30, "type": "tap", "key": "workspace-open-with"}, {"t": 0.50, "type": "tap", "key": "open-with-keynote"}]}"#,
    )
    .expect("write the remembered script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted remembered run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the remembered tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the remembered tree is valid JSON");
    assert_eq!(
        tree_name(&tree, "workspace-open").as_deref(),
        Some("Open in Keynote"),
        "the button opens in the application the reader picked: {:?}",
        tree_keys(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_browser_page_lists_the_pages_the_session_looked_at() {
    let dir = std::env::temp_dir().join(format!("raven-rune-pages-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the pages directory");
    let tree = dir.join("tree.json");
    let script = dir.join("pages.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "ws-tab-browser"}]}"#,
    )
    .expect("write the pages script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted pages run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the pages tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the pages tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "browser-pages",
        "browser-page-https://raven.evermind.ai/docs",
        "browser-page-release notes template",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the pages tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_file_the_client_cannot_draw_wears_its_own_card() {
    let dir = std::env::temp_dir().join(format!("raven-rune-undrawn-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the undrawn directory");
    let tree = dir.join("tree.json");
    let script = dir.join("undrawn.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "workspace-tab-files"}, {"t": 0.30, "type": "tap", "key": "fs-/work/raven/bundle.bin"}]}"#,
    )
    .expect("write the undrawn script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted undrawn run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the undrawn tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the undrawn tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in ["file-undrawn", "file-undrawn-open"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the undrawn tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_pdf_is_drawn_one_page_at_a_time() {
    let dir = std::env::temp_dir().join(format!("raven-rune-pdf-pages-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the pdf pages directory");
    let tree = dir.join("tree.json");
    let script = dir.join("pdf-pages.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "workspace-tab-files"}, {"t": 0.30, "type": "tap", "key": "fs-/work/raven/guide.pdf"}, {"t": 0.60, "type": "tap", "key": "workspace-page-next"}]}"#,
    )
    .expect("write the pdf pages script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.50,1.00".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted pdf pages run must finish");
    let first: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the first page tree"),
    )
    .expect("the first page tree is valid JSON");
    let keys = tree_keys(&first);
    for key in [
        "workspace-page",
        "workspace-page-image",
        "workspace-page-prev",
        "workspace-page-next",
        "workspace-page-caption",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the pdf tree has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_name(&first, "workspace-page-caption").as_deref(),
        Some("Page 1 of 3")
    );
    assert!(!keys.iter().any(|found| found == "file-undrawn"));
    let second: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the second page tree"),
    )
    .expect("the second page tree is valid JSON");
    assert_eq!(
        tree_name(&second, "workspace-page-caption").as_deref(),
        Some("Page 2 of 3")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_turn_folds_its_deliveries_past_three_and_unfolds_them() {
    let dir = std::env::temp_dir().join(format!("raven-rune-arts-fold-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the arts fold directory");
    let tree = dir.join("tree.json");
    let spec = raven_rune::headless_spec();
    let mut state = (spec.init)();
    state.demo();
    let files: Vec<raven_rune::protocol::Deliverable> = (0..4)
        .map(|index| raven_rune::protocol::Deliverable {
            path: format!("/tmp/out-{index}.md"),
            name: format!("out-{index}.md"),
            title: Some(format!("Output {index}")),
            description: None,
            size: 12,
            media_type: "text/markdown".into(),
            download_path: format!("/file?path=/tmp/out-{index}.md"),
            created_at: "2026-12-31T00:00:00Z".into(),
            missing: false,
        })
        .collect();
    let anchor = state.entries.last().map(|entry| entry.id).unwrap_or(0) + files.len() as u64;
    state.apply(
        raven_rune::app::Update::Artifacts { files, emit: true },
        &mut rune::Tx::default(),
    );
    let script = dir.join("arts.json");
    std::fs::write(
        &script,
        format!(r#"{{"events": [{{"t": 0.30, "type": "tap", "key": "arts-more-{anchor}"}}]}}"#),
    )
    .expect("write the arts fold script");
    spec.with_state(state)
        .args([
            "--size".to_owned(),
            "1060x730".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.10,0.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the arts fold run must finish");
    let folded: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the folded arts tree"),
    )
    .expect("the folded arts tree is valid JSON");
    let keys = tree_keys(&folded);
    assert!(keys.iter().any(|key| key == &format!("arts-{anchor}")));
    assert!(keys.iter().any(|key| key == &format!("artifact-{anchor}")));
    assert!(
        keys.iter()
            .any(|key| key == &format!("artifact-{anchor}-2"))
    );
    assert!(
        !keys
            .iter()
            .any(|key| key == &format!("artifact-{anchor}-3"))
    );
    assert!(tree_has_name(&folded, "Show 1 remaining"));
    let opened: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the opened arts tree"),
    )
    .expect("the opened arts tree is valid JSON");
    let keys = tree_keys(&opened);
    assert!(
        keys.iter()
            .any(|key| key == &format!("artifact-{anchor}-3"))
    );
    assert!(tree_has_name(&opened, "Show less"));
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_folded_diff_gap_opens_its_hidden_lines() {
    let dir = std::env::temp_dir().join(format!("raven-rune-diff-gap-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the diff gap directory");
    let tree = dir.join("tree.json");
    let script = dir.join("gap.json");
    let gap_key = "diff-gap-change:/tmp/long.txt:0:0";
    let events = format!(r#"{{"events": [{{"t": 0.30, "type": "tap", "key": "{gap_key}"}}]}}"#);
    std::fs::write(&script, events).expect("write the diff gap script");
    let spec = raven_rune::headless_spec();
    let mut state = (spec.init)();
    state.demo();
    let old = "1\n2\n3\n4\n5\nold\n";
    let new = "1\n2\n3\n4\n5\nnew\n";
    state.desk_changes.push(raven_rune::app::DeskChange {
        path: "/tmp/long.txt".into(),
        kind: "edit".into(),
        added: 1,
        deleted: 1,
        diff: String::new(),
        hunks: vec![raven_rune::diff::from_edit(old, new)],
        body: None,
        listed: false,
        turn: 0,
    });
    state.open_workspace();
    state.workspace_open_change("/tmp/long.txt");
    spec.with_state(state)
        .args([
            "--size".to_owned(),
            "1060x730".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.10,0.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the diff gap run must finish");
    let folded: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the folded tree"),
    )
    .expect("the folded tree is valid JSON");
    let keys = tree_keys(&folded);
    assert!(keys.iter().any(|key| key == gap_key), "{keys:?}");
    assert!(tree_has_name(&folded, "Show 2 more"), "{keys:?}");
    assert!(!keys.iter().any(|key| key.starts_with("diff-gap-line-")));
    let opened: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the opened tree"),
    )
    .expect("the opened tree is valid JSON");
    let keys = tree_keys(&opened);
    assert!(keys.iter().any(|key| key == gap_key), "{keys:?}");
    assert!(tree_has_name(&opened, "Hide 2 lines"), "{keys:?}");
    assert!(
        keys.iter()
            .any(|key| key == "diff-gap-line-change:/tmp/long.txt:0:0-0")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_workspace_starts_with_the_launcher_before_a_view_is_picked() {
    let dir = std::env::temp_dir().join(format!("raven-rune-ws-launch-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the workspace launch directory");
    let tree = dir.join("tree.json");
    let script = dir.join("launch.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.60, "type": "tap", "key": "workspace-launch-changes"}]}"#,
    )
    .expect("write the workspace launch script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.40,1.00".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted workspace launch run must finish");
    let launched: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the launch tree"),
    )
    .expect("the launch tree is valid JSON");
    let keys = tree_keys(&launched);
    for key in [
        "workspace-launch",
        "workspace-launch-changes",
        "workspace-launch-browser",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the launch tree has no {key}: {keys:?}"
        );
    }
    assert!(!keys.iter().any(|found| found == "workspace-files"));
    let picked: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the picked tree"),
    )
    .expect("the picked tree is valid JSON");
    let keys = tree_keys(&picked);
    assert!(keys.iter().any(|found| found == "workspace-changes"));
    assert!(!keys.iter().any(|found| found == "workspace-launch"));
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn an_html_file_switches_between_static_preview_and_source() {
    let dir = std::env::temp_dir().join(format!("raven-rune-html-page-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the html page directory");
    let tree = dir.join("tree.json");
    let script = dir.join("html-page.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "workspace-tab-files"}, {"t": 0.30, "type": "tap", "key": "fs-/work/raven/report.html"}, {"t": 0.70, "type": "tap", "key": "workspace-source"}, {"t": 1.20, "type": "tap", "key": "workspace-source"}, {"t": 1.60, "type": "tap", "key": "fs-/work/raven/notes.md"}]}"#,
    )
    .expect("write the html page script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.60,1.10,1.50,1.95".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted html page run must finish");
    let rendered: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the rendered html tree"),
    )
    .expect("the rendered html tree is valid JSON");
    let keys = tree_keys(&rendered);
    for key in [
        "workspace-html-page",
        "workspace-html-note",
        "workspace-html-open",
        "workspace-source",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the html tree has no {key}: {keys:?}"
        );
    }
    let body = tree_value(&rendered, "workspace-html-page").expect("readable HTML body");
    assert!(body.contains("Release report") && body.contains("The checks pass."));
    assert!(!body.contains("<h1>"));
    let source: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the html source tree"),
    )
    .expect("the html source tree is valid JSON");
    assert!(tree_keys(&source).iter().any(|found| found == "code-lines"));
    assert!(
        !tree_keys(&source)
            .iter()
            .any(|found| found == "workspace-html-note")
    );
    let restored: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(dir.join("tree.2.json")).unwrap()).unwrap();
    assert_eq!(tree_value(&restored, "workspace-html-page"), Some(body));
    let next: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(dir.join("tree.3.json")).unwrap()).unwrap();
    let keys = tree_keys(&next);
    assert!(keys.iter().any(|key| key == "file-markdown"));
    assert!(!keys.iter().any(|key| key.starts_with("workspace-html-")));
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_long_html_preview_scrolls_and_a_script_only_page_offers_source() {
    let dir = std::env::temp_dir().join(format!("raven-rune-html-scroll-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let script = dir.join("scroll.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.30, "type": "wheel", "key": "workspace-html-scroll", "dy": -4000},
            {"t": 0.60, "type": "wheel", "key": "workspace-files", "dy": -200},
            {"t": 0.90, "type": "tap", "key": "fs-/work/raven/report.html"},
            {"t": 1.40, "type": "tap", "key": "workspace-source"}
        ]}"#,
    )
    .unwrap();
    let spec = raven_rune::headless_spec();
    let mut state = (spec.init)();
    state.demo();
    state.open_workspace();
    let path = "/work/raven/report.html";
    state
        .demo_files
        .insert(path.into(), "<p>One paragraph.</p>".repeat(80));
    state.read_file(path.into());
    state
        .demo_files
        .insert(path.into(), "<script>only()</script>".into());
    spec.with_state(state)
        .args([
            "--size".to_owned(),
            "700x510".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.20,0.80,1.30,1.80".to_owned(),
            "--tree".to_owned(),
            dir.join("tree.json").to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the HTML preview must scroll");
    let read = |i: usize| -> serde_json::Value {
        serde_json::from_slice(&std::fs::read(dir.join(format!("tree.{i}.json"))).unwrap()).unwrap()
    };
    let start = read(0);
    let scrolled = read(1);
    let viewport = element_rect(&start, "workspace-html-scroll").unwrap();
    let before = element_rect(&start, "workspace-html-page").unwrap();
    let after = element_rect(&scrolled, "workspace-html-page").unwrap();
    assert!(viewport[3] >= 64.0 && before[3] > viewport[3]);
    assert!(after[1] < before[1], "before {before:?}, after {after:?}");
    assert!(after[1] + after[3] <= viewport[1] + viewport[3] + 1.0);
    assert_eq!(
        element_rect(&scrolled, "workspace-html-scroll"),
        Some(viewport)
    );
    let empty = tree_keys(&read(2));
    assert!(empty.iter().any(|key| key == "workspace-html-unavailable"));
    assert!(!empty.iter().any(|key| key == "workspace-html-page"));
    assert!(tree_keys(&read(3)).iter().any(|key| key == "code-lines"));
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_json_file_folds_its_tree_from_the_keyboard() {
    let dir = std::env::temp_dir().join(format!("raven-rune-json-folds-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the json folds directory");
    let tree = dir.join("tree.json");
    let script = dir.join("json-folds.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "workspace-tab-files"}, {"t": 0.45, "type": "wheel", "key": "workspace-files", "dy": -600}, {"t": 0.75, "type": "tap", "key": "fs-/work/raven/config.json"}, {"t": 1.15, "type": "focus_key", "focus_key": "json-node-root.0"}, {"t": 1.35, "type": "key", "name": "Enter"}, {"t": 1.65, "type": "key", "name": " "}, {"t": 1.85, "type": "key-up", "name": " "}]}"#,
    )
    .expect("write the json folds script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.05,1.55,1.95".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted json folds run must finish");
    let before: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the open json tree"),
    )
    .expect("the open json tree is valid JSON");
    let after_enter: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the folded json tree"),
    )
    .expect("the folded json tree is valid JSON");
    let after_space: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.2.json")).expect("read the reopened json tree"),
    )
    .expect("the reopened json tree is valid JSON");
    assert!(
        tree_keys(&before)
            .iter()
            .any(|key| key == "json-leaf-root.0.0")
    );
    assert!(
        !tree_keys(&after_enter)
            .iter()
            .any(|key| key == "json-leaf-root.0.0")
    );
    assert!(
        tree_keys(&after_space)
            .iter()
            .any(|key| key == "json-leaf-root.0.0")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_long_code_file_asks_before_showing_the_rest() {
    let dir = std::env::temp_dir().join(format!("raven-rune-code-more-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the code more directory");
    let tree = dir.join("tree.json");
    let script = dir.join("code-more.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.20, "type": "tap", "key": "workspace-tab-files"}, {"t": 0.45, "type": "wheel", "key": "workspace-files", "dy": -600}, {"t": 0.75, "type": "tap", "key": "fs-/work/raven/long.rs"}, {"t": 1.15, "type": "focus_key", "focus_key": "code-lines-more"}, {"t": 1.35, "type": "key", "name": "Enter"}]}"#,
    )
    .expect("write the code more script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.05,1.55".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted code more run must finish");
    let before: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the code tree"),
    )
    .expect("the code tree is valid JSON");
    assert_eq!(
        tree_name(&before, "code-lines-more").as_deref(),
        Some("Show 5 more")
    );
    let after: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the long code tree"),
    )
    .expect("the long code tree is valid JSON");
    assert!(!tree_keys(&after).iter().any(|key| key == "code-lines-more"));
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_change_in_the_desk_is_read_as_a_numbered_diff() {
    let dir = std::env::temp_dir().join(format!("raven-rune-diff-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the diff directory");
    let tree = dir.join("tree.json");
    let script = dir.join("diff.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "desk-toggle"}, {"t": 0.30, "type": "tap", "key": "desk-tab-changes"}, {"t": 0.55, "type": "tap", "key": "desk-change-/work/raven/main.rs"}]}"#,
    )
    .expect("write the diff script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted diff run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the diff tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the diff tree is valid JSON");
    let keys = tree_keys(&tree);
    assert!(keys.iter().any(|key| key == "diff-rows"));
    assert!(!keys.iter().any(|key| key == "desk-palette"));
    // The pane's own keys carry its number, which the demo's own panes may
    // have taken before it.
    assert!(
        keys.iter()
            .any(|found| found.starts_with("desk-pane-") && found.ends_with("-change-copy")),
        "the diff tree has no change pane header: {keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_workspace_lists_the_files_the_session_changed() {
    let dir = std::env::temp_dir().join(format!("raven-rune-ws-changes-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the workspace changes directory");
    let tree = dir.join("tree.json");
    let script = dir.join("changes.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.30, "type": "tap", "key": "workspace-tab-changes"}, {"t": 0.50, "type": "tap", "key": "workspace-change-/work/raven/main.rs"}]}"#,
    )
    .expect("write the workspace changes script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted workspace changes run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the changes tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the changes tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "workspace-changes",
        "workspace-changes-now",
        "workspace-change-/work/raven/main.rs",
        "workspace-diff",
        "diff-rows",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the changes tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_preview_scene_does_not_ask_for_a_worker_it_does_not_have() {
    let dir = std::env::temp_dir().join(format!("raven-rune-worker-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the worker directory");
    let tree = dir.join("tree.json");
    let script = dir.join("worker.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "desk-toggle"}]}"#,
    )
    .expect("write the worker script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.00".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted worker run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the worker tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the worker tree is valid JSON");
    assert!(
        !tree_has_name(&tree, "gateway worker"),
        "the preview scene tells the reader the worker is gone: {:?}",
        tree_keys(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_tool_call_can_be_copied() {
    let dir = std::env::temp_dir().join(format!("raven-rune-tool-copy-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the tool copy directory");
    let tree = dir.join("tree.json");
    let script = dir.join("tool-copy.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "wheel", "dy": 1000, "x": 600, "y": 300}, {"t": 0.50, "type": "tap", "key": "fold-11"}, {"t": 0.75, "type": "wheel", "dy": -240, "x": 600, "y": 300}, {"t": 1.10, "type": "tap", "key": "tool-call-detail-8"}, {"t": 1.50, "type": "tap", "key": "tool-call-copy-8"}]}"#,
    )
    .expect("write the tool copy script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.70".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted tool copy run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the tool copy tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the tool copy tree is valid JSON");
    let keys = tree_keys(&tree);
    assert!(
        keys.iter().any(|found| found == "tool-call-copy-8"),
        "the tool call card has no copy button: {keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_failed_tool_call_says_what_failed() {
    let dir = std::env::temp_dir().join(format!("raven-rune-tool-failed-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the tool failed directory");
    let tree = dir.join("tree.json");
    let script = dir.join("tool-failed.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "session-demo:plan"}]}"#,
    )
    .expect("write the tool failed script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.00".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted tool failed run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the tool failed tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the tool failed tree is valid JSON");
    assert!(
        tree_has_name(&tree, "error: the bundle key is not set"),
        "the failed tool call does not say what failed: {:?}",
        tree_keys(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_command_says_how_it_ended() {
    let dir = std::env::temp_dir().join(format!("raven-rune-exit-code-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the exit code directory");
    let tree = dir.join("tree.json");
    let script = dir.join("exit-code.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "wheel", "dy": 1000, "x": 600, "y": 300}, {"t": 0.50, "type": "tap", "key": "fold-11"}, {"t": 0.75, "type": "wheel", "dy": -240, "x": 600, "y": 300}, {"t": 1.20, "type": "tap", "key": "tool-call-detail-8"}]}"#,
    )
    .expect("write the exit code script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.00,1.70".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted exit code run must finish");
    let shut = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the shut tree");
    let shut: serde_json::Value = serde_json::from_str(&shut).expect("the shut tree is valid JSON");
    assert!(
        !tree_keys(&shut).iter().any(|key| key == "tool-call-exit-8")
            && !tree_has_name(&shut, "Exit 0")
            && !tree_has_name(&shut, "Exit code"),
        "the exit code shows before the reader asked for the detail: {:?}",
        tree_keys(&shut)
    );
    let open = std::fs::read_to_string(dir.join("tree.1.json")).expect("read the open tree");
    let open: serde_json::Value = serde_json::from_str(&open).expect("the open tree is valid JSON");
    assert!(tree_keys(&open).iter().any(|key| key == "tool-call-exit-8"));
    assert_eq!(
        tree_names(&open)
            .iter()
            .filter(|name| *name == "Exit 0")
            .count(),
        1,
        "the command does not say how it ended: {:?}",
        tree_keys(&open)
    );
    // The output a reader reads is the output without the code in it: the
    // chip says the code once.
    assert!(
        !tree_names(&open)
            .iter()
            .any(|name| name.contains("Exit ") && name.contains("Release notes for 1.4")),
        "the output repeats the exit code the chip already says: {:?}",
        tree_names(&open)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_tool_call_opens_the_file_it_names() {
    let dir = std::env::temp_dir().join(format!("raven-rune-tool-file-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the tool file directory");
    let tree = dir.join("tree.json");
    let script = dir.join("tool-file.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.60, "type": "tap", "key": "tool-call-detail-16"}, {"t": 0.85, "type": "wheel", "dy": 320, "x": 600, "y": 300}, {"t": 1.20, "type": "tap", "key": "tool-call-path-16"}]}"#,
    )
    .expect("write the tool file script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.50,1.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted tool file run must finish");
    let shut = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the shut tree");
    let shut: serde_json::Value = serde_json::from_str(&shut).expect("the shut tree is valid JSON");
    assert!(
        tree_has_name(&shut, "raven/main.rs"),
        "the tool call does not name the file it was about: {:?}",
        tree_keys(&shut)
    );
    assert!(
        !tree_keys(&shut)
            .iter()
            .any(|key| key.starts_with("desk-pane-")),
        "the file opens before the reader asks for it: {:?}",
        tree_keys(&shut)
    );
    let open = std::fs::read_to_string(dir.join("tree.1.json")).expect("read the open tree");
    let open: serde_json::Value = serde_json::from_str(&open).expect("the open tree is valid JSON");
    assert!(
        tree_keys(&open)
            .iter()
            .any(|key| key.starts_with("desk-pane-")),
        "the file does not open when its name is pressed: {:?}",
        tree_keys(&open)
    );
    assert!(
        tree_has_name(&open, "fn main() {"),
        "the desk does not show the file the call named: {:?}",
        tree_keys(&open)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_tool_call_shows_the_picture_it_made() {
    let dir = std::env::temp_dir().join(format!("raven-rune-tool-picture-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the tool picture directory");
    let tree = dir.join("tree.json");
    let script = dir.join("tool-picture.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.60, "type": "tap", "key": "tool-call-detail-17"}]}"#,
    )
    .expect("write the tool picture script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.30".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted tool picture run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the tool picture tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the tool picture tree is valid JSON");
    assert!(
        tree_has_name(&tree, "shot.png"),
        "the tool call does not show the picture it made: {:?}",
        tree_keys(&tree)
    );
    // The picture is the result: the words that describe it are not read
    // out as well.
    assert!(
        !tree_has_name(&tree, "paths"),
        "the tool call reads out the words that describe the picture: {:?}",
        tree_keys(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_tool_call_says_what_it_did() {
    let dir = std::env::temp_dir().join(format!("raven-rune-tool-verb-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the tool verb directory");
    let tree = dir.join("tree.json");
    let script = dir.join("tool-verb.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "wheel", "dy": 1000, "x": 600, "y": 300}, {"t": 0.50, "type": "tap", "key": "fold-11"}]}"#,
    )
    .expect("write the tool verb script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted tool verb run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the tool verb tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the tool verb tree is valid JSON");
    assert!(
        tree_has_name(&tree, "Ran command"),
        "the tool call does not say what it did: {:?}",
        tree_keys(&tree)
    );
    assert!(
        !tree_has_name(&tree, "exec"),
        "the tool call shows the name of the tool instead of what it did: {:?}",
        tree_keys(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_tool_call_names_the_server_it_came_from() {
    let dir = std::env::temp_dir().join(format!("raven-rune-mcp-name-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the mcp name directory");
    let tree = dir.join("tree.json");
    let script = dir.join("mcp-name.json");
    std::fs::write(&script, r#"{"events": []}"#).expect("write the mcp name script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted mcp name run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the mcp name tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the mcp name tree is valid JSON");
    assert!(
        tree_has_name(&tree, "[docs]"),
        "the tool call does not name the server it came from: {:?}",
        tree_keys(&tree)
    );
    assert!(
        tree_has_name(&tree, "search changelog"),
        "the tool call does not say what the tool was called: {:?}",
        tree_keys(&tree)
    );
    assert!(
        !tree_has_name(&tree, "mcp_docs_search_changelog"),
        "the tool call shows the name the wire carries: {:?}",
        tree_keys(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_tool_call_detail_opens_and_closes() {
    let dir = std::env::temp_dir().join(format!("raven-rune-tool-detail-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the tool detail directory");
    let tree = dir.join("tree.json");
    let script = dir.join("tool-detail.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "wheel", "dy": 1000, "x": 600, "y": 300}, {"t": 0.50, "type": "tap", "key": "fold-11"}, {"t": 0.75, "type": "wheel", "dy": -240, "x": 600, "y": 300}, {"t": 1.20, "type": "tap", "key": "tool-call-detail-8"}, {"t": 1.90, "type": "tap", "key": "tool-call-detail-8"}]}"#,
    )
    .expect("write the tool detail script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.00,1.70,2.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted tool detail run must finish");
    let shut = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the shut tree");
    let shut: serde_json::Value = serde_json::from_str(&shut).expect("the shut tree is valid JSON");
    assert!(
        !tree_has_name(&shut, "Release notes for 1.4"),
        "the tool call shows its detail before the reader asked: {:?}",
        tree_keys(&shut)
    );
    let open = std::fs::read_to_string(dir.join("tree.1.json")).expect("read the open tree");
    let open: serde_json::Value = serde_json::from_str(&open).expect("the open tree is valid JSON");
    assert!(
        tree_has_name(&open, "Release notes for 1.4"),
        "the tool call keeps its detail shut: {:?}",
        tree_keys(&open)
    );
    assert!(
        tree_keys(&open).iter().any(|key| key == "tool-call-copy-8"),
        "the open detail carries its own actions: {:?}",
        tree_keys(&open)
    );
    assert!(!control_checked(&shut, "tool-call-detail-8"));
    assert!(control_checked(&open, "tool-call-detail-8"));
    let closed: serde_json::Value = serde_json::from_slice(
        &std::fs::read(dir.join("tree.2.json")).expect("read the closed tree"),
    )
    .expect("the closed tree is valid JSON");
    assert!(!control_checked(&closed, "tool-call-detail-8"));
    assert!(
        !tree_keys(&closed)
            .iter()
            .any(|key| key == "tool-call-copy-8")
    );
    assert!(!tree_has_name(&closed, "Release notes for 1.4"));
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_change_can_show_the_file_it_names() {
    let dir = std::env::temp_dir().join(format!("raven-rune-show-file-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the show file directory");
    let tree = dir.join("tree.json");
    let script = dir.join("show-file.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.30, "type": "tap", "key": "workspace-tab-changes"}, {"t": 0.50, "type": "tap", "key": "workspace-change-/work/raven/main.rs"}, {"t": 1.30, "type": "tap", "key": "workspace-change-file"}]}"#,
    )
    .expect("write the show file script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted show file run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the show file tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the show file tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in ["workspace-preview", "code-lines"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the show file tree has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_file_named_in_the_output_opens_when_the_reader_presses_it() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-tool-file-chip-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the tool file chip directory");
    let tree = dir.join("tree.json");
    let script = dir.join("tool-file-chip.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.60, "type": "tap", "key": "tool-call-detail-16"}, {"t": 1.20, "type": "tap", "key": "tool-call-file-16-0"}]}"#,
    )
    .expect("write the tool file chip script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.00,1.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted tool file chip run must finish");
    let shut: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the shut tree"),
    )
    .expect("the shut tree is valid JSON");
    let accessibility = shut
        .get("accessibility")
        .expect("the tree carries accessibility nodes");
    let chip = a11y_node(accessibility, "tool-call-file-16-0")
        .expect("the file the output names is laid out");
    assert_eq!(
        chip.get("name").and_then(serde_json::Value::as_str),
        Some("/work/raven/notes.md"),
        "the chip names somewhere else: {chip:?}"
    );
    let open: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the open tree"),
    )
    .expect("the open tree is valid JSON");
    assert!(
        tree_keys(&open)
            .iter()
            .any(|key| key.starts_with("desk-pane-")),
        "the file does not open when the reader presses it: {:?}",
        tree_keys(&open)
    );
    assert!(
        tree_has_name(&open, "Release notes"),
        "the desk does not show the file the output named: {:?}",
        tree_names(&open)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_passage_a_search_found_opens_where_it_sits() {
    let dir = std::env::temp_dir().join(format!("raven-rune-citation-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the citation directory");
    let tree = dir.join("tree.json");
    let script = dir.join("citation.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.60, "type": "tap", "key": "tool-call-detail-19"}, {"t": 1.20, "type": "tap", "key": "tool-call-cite-19-0"}]}"#,
    )
    .expect("write the citation script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.00,2.00".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted citation run must finish");
    let shut: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the shut tree"),
    )
    .expect("the shut tree is valid JSON");
    assert!(
        tree_keys(&shut)
            .iter()
            .any(|key| key == "tool-call-cite-19-0"),
        "the search does not name the passage it found: {:?}",
        tree_keys(&shut)
    );
    assert!(
        tree_has_name(&shut, "knowledge search"),
        "the call does not say in words what it was: {:?}",
        tree_names(&shut)
    );
    let open: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the open tree"),
    )
    .expect("the open tree is valid JSON");
    for key in ["knowledge-chunks", "knowledge-chunk-0"] {
        assert!(
            tree_keys(&open).iter().any(|found| found == key),
            "the passage does not open where it sits, no {key}: {:?}",
            tree_keys(&open)
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_call_that_read_a_page_names_the_page_it_read() {
    let dir = std::env::temp_dir().join(format!("raven-rune-tool-link-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the tool link directory");
    let tree = dir.join("tree.json");
    let script = dir.join("tool-link.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.60, "type": "tap", "key": "tool-call-detail-18"}]}"#,
    )
    .expect("write the tool link script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.40".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted tool link run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the tool link tree");
    let open: serde_json::Value =
        serde_json::from_str(&raw).expect("the tool link tree is valid JSON");
    assert!(
        tree_keys(&open)
            .iter()
            .any(|key| key == "tool-call-link-18"),
        "the call that read a page does not name the page: {:?}",
        tree_keys(&open)
    );
    let accessibility = open
        .get("accessibility")
        .expect("the tree carries accessibility nodes");
    let chip = a11y_node(accessibility, "tool-call-link-18")
        .expect("the address the call read is laid out");
    assert_eq!(
        chip.get("name").and_then(serde_json::Value::as_str),
        Some("https://raven.evermind.ai/docs/checks"),
        "the address names somewhere else: {chip:?}"
    );
    assert!(
        chip.get("actions")
            .and_then(serde_json::Value::as_array)
            .is_some_and(|actions| actions
                .iter()
                .any(|action| action.as_str() == Some("click"))),
        "the address cannot be pressed: {chip:?}"
    );
    // The address the output names is openable too.
    let said = a11y_node(accessibility, "tool-call-url-18-0")
        .expect("the address the output names is laid out");
    assert_eq!(
        said.get("name").and_then(serde_json::Value::as_str),
        Some("https://raven.evermind.ai/docs/signing"),
        "the address in the output names somewhere else: {said:?}"
    );
    assert!(
        said.get("actions")
            .and_then(serde_json::Value::as_array)
            .is_some_and(|actions| actions
                .iter()
                .any(|action| action.as_str() == Some("click"))),
        "the address in the output cannot be pressed: {said:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_link_in_the_answer_opens_where_it_points() {
    let dir = std::env::temp_dir().join(format!("raven-rune-answer-link-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the answer link directory");
    let tree = dir.join("tree.json");
    let script = dir.join("answer-link.json");
    // The link sits in the first answer, and the transcript keeps only the
    // rows near the reader in view, so the run scrolls back to the top.
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "wheel", "dy": 4000, "x": 600, "y": 300}]}"#,
    )
    .expect("write the answer link script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the demo run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the answer link tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the answer link tree is valid JSON");
    let link = "https://raven.evermind.ai/docs/checks";
    let accessibility = tree
        .get("accessibility")
        .expect("the tree carries accessibility nodes");
    let node = a11y_node(accessibility, link).unwrap_or_else(|| {
        panic!(
            "the answer does not carry the link it wrote: {:?}",
            tree_keys(&tree)
        )
    });
    assert_eq!(
        node.get("url").and_then(serde_json::Value::as_str),
        Some(link),
        "the link points somewhere else: {node:?}"
    );
    assert!(
        node.get("actions")
            .and_then(serde_json::Value::as_array)
            .is_some_and(|actions| actions
                .iter()
                .any(|action| action.as_str() == Some("click"))),
        "the link in the answer cannot be pressed: {node:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_path_in_the_answer_opens_the_file_it_names() {
    let dir = std::env::temp_dir().join(format!("raven-rune-answer-path-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the answer path directory");
    let tree = dir.join("tree.json");
    let script = dir.join("answer-path.json");
    // The path sits in the first answer, and the transcript keeps only the
    // rows near the reader in view, so the run scrolls back to the top
    // before it presses the path.
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "wheel", "dy": 4000, "x": 600, "y": 300}, {"t": 0.70, "type": "tap", "key": "/work/raven/notes.md"}]}"#,
    )
    .expect("write the answer path script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the demo run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the answer path tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the answer path tree is valid JSON");
    // The workspace is open, and it is open on the file the path named.
    let keys = tree_keys(&tree);
    assert!(
        keys.iter().any(|key| key == "workspace-preview"),
        "the path did not open the file it names: {keys:?}"
    );
    assert!(
        keys.iter().any(|key| key == "file-markdown"),
        "the file the path names is not shown as a document: {keys:?}"
    );
    assert!(
        tree_has_name(&tree, "Release notes"),
        "the file the path names does not show its own words: {:?}",
        tree_names(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_link_in_the_answer_opens_the_file_it_hands_over() {
    let dir = std::env::temp_dir().join(format!("raven-rune-answer-file-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the answer file directory");
    let tree = dir.join("tree.json");
    let script = dir.join("answer-file.json");
    // The link sits in the first answer, and the transcript keeps only the
    // rows near the reader in view, so the run scrolls back to the top
    // before it presses the link.
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "wheel", "dy": 4000, "x": 600, "y": 300}, {"t": 0.40, "type": "wheel", "dy": -60, "x": 600, "y": 300}, {"t": 0.80, "type": "tap", "key": "/work/raven/release.csv"}]}"#,
    )
    .expect("write the answer file script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.30".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the demo run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the answer file tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the answer file tree is valid JSON");
    // The workspace is open on the file the link handed over.
    let keys = tree_keys(&tree);
    assert!(
        keys.iter().any(|key| key == "csv-table"),
        "the link did not open the file it hands over: {keys:?}"
    );
    assert!(
        tree_has_name(&tree, "checks.sh"),
        "the file the link hands over does not show its own words: {:?}",
        tree_names(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_link_in_the_answer_says_where_it_leads() {
    let dir = std::env::temp_dir().join(format!("raven-rune-answer-help-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the answer help directory");
    let tree = dir.join("tree.json");
    let script = dir.join("answer-help.json");
    // The link sits in the first answer, and the transcript keeps only the
    // rows near the reader in view, so the run scrolls back to the top.
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "wheel", "dy": 4000, "x": 600, "y": 300}]}"#,
    )
    .expect("write the answer help script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the demo run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the answer help tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the answer help tree is valid JSON");
    // The link says where it leads, because its own words do not.
    let link = "https://raven.evermind.ai/docs/checks";
    assert_eq!(
        element_help(&tree, link).as_deref(),
        Some(link),
        "the link does not say where it leads"
    );
    // A path in the reader's own files says nothing: the chip already names
    // the thing it opens.
    assert_eq!(
        element_help(&tree, "/work/raven/notes.md"),
        None,
        "the path chip says more than it needs to"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_document_collects_its_notes_at_the_end() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-document-notes-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the document notes directory");
    let tree = dir.join("tree.json");
    let script = dir.join("document-notes.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.40, "type": "tap", "key": "workspace-tab-files"}, {"t": 0.90, "type": "tap", "key": "fs-/work/raven/notes.md"}]}"#,
    )
    .expect("write the document notes script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the demo run must finish");
    let raw =
        std::fs::read_to_string(dir.join("tree.0.json")).expect("read the document notes tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the document notes tree is valid JSON");
    // The notes are collected at the end of the document.
    let keys = tree_keys(&tree);
    assert!(
        keys.iter().any(|key| key == "footnotes"),
        "the document does not collect its notes: {keys:?}"
    );
    assert!(
        keys.iter().any(|key| key == "footnote-1"),
        "the note the reference names is not there: {keys:?}"
    );
    assert!(
        tree_has_name(&tree, "Footnotes"),
        "the notes are not under a heading: {:?}",
        tree_names(&tree)
    );
    // The reference in the text is a link to the note.
    let accessibility = tree
        .get("accessibility")
        .expect("the tree carries accessibility nodes");
    let reference = a11y_node(accessibility, "#fn-1").unwrap_or_else(|| {
        panic!(
            "the document does not carry the reference it wrote: {:?}",
            tree_keys(&tree)
        )
    });
    assert_eq!(
        reference.get("name").and_then(serde_json::Value::as_str),
        Some("[1]")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_link_in_a_document_points_at_a_heading_of_that_document() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-document-anchor-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the document anchor directory");
    let tree = dir.join("tree.json");
    let script = dir.join("document-anchor.json");
    std::fs::write(
        &script,
        r##"{"events": [{"t": 0.10, "type": "tap", "key": "ws-toggle"}, {"t": 0.40, "type": "tap", "key": "workspace-tab-files"}, {"t": 0.90, "type": "tap", "key": "fs-/work/raven/notes.md"}, {"t": 1.15, "type": "wheel", "dy": -145, "x": 924, "y": 632}, {"t": 1.60, "type": "tap", "key": "#install"}]}"##,
    )
    .expect("write the document anchor script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.40,2.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the demo run must finish");
    let before: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the anchor tree"),
    )
    .expect("the anchor tree is valid JSON");
    let after: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the anchor tree"),
    )
    .expect("the anchor tree is valid JSON");
    // The document carries the link it wrote.
    let accessibility = before
        .get("accessibility")
        .expect("the tree carries accessibility nodes");
    assert!(
        a11y_node(accessibility, "#install").is_some(),
        "the document does not carry the link it wrote: {:?}",
        tree_keys(&before)
    );
    // The press took the reader to the heading the link names.
    let from = a11y_bounds(&before, "md-h1").expect("the heading is on the page");
    let to = a11y_bounds(&after, "md-h1").expect("the heading is on the page");
    assert!(
        to[1] < from[1],
        "the link did not take the reader to the heading: {from:?} -> {to:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_question_says_how_it_ended() {
    let dir = std::env::temp_dir().join(format!("raven-rune-question-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the question directory");
    let tree = dir.join("tree.json");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--at".to_owned(),
            "1.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the demo run must finish");
    let raw = std::fs::read_to_string(&tree).expect("read the question tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the question tree is valid JSON");
    assert!(
        tree_has_name(&tree, "Some questions unanswered"),
        "the question does not say how it ended: {:?}",
        tree_names(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_question_reads_in_its_detail() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-question-detail-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the question detail directory");
    let tree = dir.join("tree.json");
    let script = dir.join("question-detail.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.60, "type": "tap", "key": "tool-call-detail-20"}]}"#,
    )
    .expect("write the question detail script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.40".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted question run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the question tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the question tree is valid JSON");
    let names = tree_names(&tree);
    let at = |needle: &str| names.iter().position(|name| name == needle);
    let question = names
        .iter()
        .rposition(|name| name == "Which order should the checks run in?");
    let heading = at("Question");
    let output = at("Output");
    let answer = at("Answered: the source checks first.");
    assert!(
        heading.is_some() && question.is_some() && output.is_some() && answer.is_some(),
        "the detail does not say what was asked and what came back: {:?}",
        names
    );
    assert!(
        heading < question && question < output && output < answer,
        "the detail does not put the answer under its own heading: {:?}",
        names
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_task_graph_says_how_it_went() {
    let dir = std::env::temp_dir().join(format!("raven-rune-graph-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the graph directory");
    let tree = dir.join("tree.json");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--at".to_owned(),
            "1.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the demo run must finish");
    let raw = std::fs::read_to_string(&tree).expect("read the graph tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the graph tree is valid JSON");
    assert!(
        tree_has_name(&tree, "Partly done"),
        "the graph does not say how it went: {:?}",
        tree_names(&tree)
    );
    assert!(
        tree_has_name(&tree, "1/3 done"),
        "the graph does not count its nodes: {:?}",
        tree_names(&tree)
    );
    assert!(
        tree_has_name(&tree, "2 failed"),
        "the graph does not say how many nodes failed: {:?}",
        tree_names(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_card_of_a_result_opens_the_run_it_came_from() {
    let dir = std::env::temp_dir().join(format!("raven-rune-delivery-run-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the delivery run directory");
    let tree = dir.join("tree.json");
    let script = dir.join("delivery-run.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.60, "type": "tap", "key": "delivery-open-21"}]}"#,
    )
    .expect("write the delivery run script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.40".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted delivery run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the delivery run tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the delivery run tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in ["desk-panes", "task-fork-3"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the run the result came from does not open: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_graph_receipt_reads_as_a_table() {
    let dir = std::env::temp_dir().join(format!("raven-rune-receipt-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the receipt directory");
    let tree = dir.join("tree.json");
    let script = dir.join("receipt.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.60, "type": "tap", "key": "delivery-toggle-21"}]}"#,
    )
    .expect("write the receipt script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.40".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted receipt run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the receipt tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the receipt tree is valid JSON");
    let names = tree_names(&tree);
    for wanted in ["source-checks", "completed", "session-tests", "failed"] {
        assert!(
            names.iter().any(|name| name == wanted),
            "the receipt does not name {wanted}: {:?}",
            names
        );
    }
    assert!(
        names
            .iter()
            .any(|name| name == "the session tests timed out"),
        "the receipt does not say why the node failed: {:?}",
        names
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_way_back_to_the_newest_message_is_offered_and_takes_the_reader_there() {
    let dir = std::env::temp_dir().join(format!("raven-rune-jump-latest-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the jump to latest directory");
    let tree = dir.join("tree.json");
    let script = dir.join("jump-latest.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.40, "type": "wheel", "key": "conversation", "dy": 600}, {"t": 0.90, "type": "tap", "key": "jump-to-latest"}]}"#,
    )
    .expect("write the jump to latest script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted jump to latest run must finish");
    let away: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the away tree"),
    )
    .expect("the away tree is valid JSON");
    let pill = element_rect(&away, "jump-to-latest").expect("the pill has a box");
    let composer = element_rect(&away, "composer-panel").expect("the composer has a box");
    assert!(
        pill[1] + pill[3] <= composer[1],
        "the pill does not float above the composer: {pill:?} against {composer:?}"
    );
    let messages = element_rect(&away, "messages").expect("the transcript has a box");
    let back: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the back tree"),
    )
    .expect("the back tree is valid JSON");
    assert!(
        !tree_keys(&back).iter().any(|key| key == "jump-to-latest"),
        "the pill stayed after the reader was taken to the newest message"
    );
    let home = element_rect(&back, "messages").expect("the transcript has a box");
    assert!(
        home[1] < messages[1],
        "the reader was not taken to the newest message: {home:?} against {messages:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_memory_fault_stands_over_the_conversation() {
    let dir = std::env::temp_dir().join(format!("raven-rune-memory-fault-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the memory fault directory");
    let tree = dir.join("tree.json");
    let script = dir.join("memory-fault.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.20, "type": "wheel", "key": "session-demo:plan", "dy": -180}, {"t": 1.00, "type": "tap", "key": "session-demo:docs"}]}"#,
    )
    .expect("write the memory fault script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--at".to_owned(),
            "1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted memory fault run must finish");
    let raw = std::fs::read_to_string(&tree).expect("read the memory fault tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the memory fault tree is valid JSON");
    let keys = tree_keys(&tree);
    assert!(
        keys.iter().any(|key| key == "memory-banner"),
        "the fault did not stand over the conversation: {keys:?}"
    );
    let banner = element_rect(&tree, "memory-banner").expect("the banner has a box");
    let composer = element_rect(&tree, "composer-panel").expect("the composer has a box");
    assert!(
        banner[1] + banner[3] <= composer[1],
        "the banner does not float above the composer: {banner:?} against {composer:?}"
    );
    assert!(
        tree_has_name(&tree, "Long-term memory is not being written"),
        "the banner does not say what went wrong: {:?}",
        tree_names(&tree)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_memory_page_offers_its_sources() {
    let dir = std::env::temp_dir().join(format!("raven-rune-memory-switch-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the memory switch directory");
    let tree = dir.join("tree.json");
    let script = dir.join("memory-switch.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "memory"}]}"#,
    )
    .expect("write the memory switch script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted memory switch run must finish");
    let raw = std::fs::read_to_string(&tree).expect("read the memory switch tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the memory switch tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "memory-page",
        "memory-backends",
        "memory-backend-everos",
        "memory-backend-everos-cloud",
        "memory-backend-everme",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the memory page has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_name(&tree, "memory-backend-everos").as_deref(),
        Some("Local EverOS")
    );
    assert_eq!(
        tree_name(&tree, "memory-backend-everos-cloud").as_deref(),
        Some("EverOS Cloud")
    );
    let accessibility = tree
        .get("accessibility")
        .expect("the tree carries accessibility nodes");
    let states = |key: &str| -> Vec<String> {
        a11y_node(accessibility, key)
            .and_then(|node| node.get("states"))
            .and_then(serde_json::Value::as_array)
            .map(|states| {
                states
                    .iter()
                    .filter_map(serde_json::Value::as_str)
                    .map(str::to_owned)
                    .collect()
            })
            .unwrap_or_default()
    };
    assert!(
        states("memory-backend-everos")
            .iter()
            .any(|state| state == "checked"),
        "the backend in use is marked: {:?}",
        states("memory-backend-everos")
    );
    assert!(
        !states("memory-backend-everos-cloud")
            .iter()
            .any(|state| state == "checked")
    );
    assert!(
        states("memory-backend-everme")
            .iter()
            .any(|state| state == "disabled"),
        "an uninstalled backend is not selectable: {:?}",
        states("memory-backend-everme")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_local_memory_start_says_it_is_down() {
    let dir = std::env::temp_dir().join(format!("raven-rune-memory-local-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the memory local directory");
    let tree = dir.join("tree.json");
    let script = dir.join("memory-local.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "memory"}, {"t": 0.90, "type": "tap", "key": "memory-local-start"}]}"#,
    )
    .expect("write the memory local script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.50".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted memory local run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the memory local tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the memory local tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in ["memory-page", "memory-local-panel", "memory-local-start"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the local start panel has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_name(&tree, "memory-local-start").as_deref(),
        Some("Start EverOS")
    );
    assert!(
        tree_has_name(&tree, "Local EverOS is not running"),
        "the panel says the local store is down: {:?}",
        tree_names(&tree)
    );
    assert!(
        !keys.iter().any(|found| found == "memory-side"),
        "the start panel takes the place of the list: {keys:?}"
    );
    let after = std::fs::read_to_string(dir.join("tree.1.json")).expect("read the tapped tree");
    let after: serde_json::Value =
        serde_json::from_str(&after).expect("the tapped tree is valid JSON");
    assert_eq!(
        tree_name(&after, "memory-local-start").as_deref(),
        Some("Start EverOS")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_cloud_memory_store_asks_for_a_key() {
    let dir = std::env::temp_dir().join(format!("raven-rune-memory-cloud-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the memory cloud directory");
    let tree = dir.join("tree.json");
    let script = dir.join("memory-cloud.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "memory"}]}"#,
    )
    .expect("write the memory cloud script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "memory-cloud".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted memory cloud run must finish");
    let raw = std::fs::read_to_string(&tree).expect("read the memory cloud tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the memory cloud tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "memory-page",
        "memory-cloud-panel",
        "memory-cloud-key",
        "memory-cloud-save",
        "memory-cloud-get",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the cloud key panel has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_name(&tree, "memory-cloud-save").as_deref(),
        Some("Save")
    );
    assert!(
        tree_has_name(&tree, "Connect EverOS Cloud"),
        "the panel asks for a key: {:?}",
        tree_names(&tree)
    );
    assert!(
        !keys.iter().any(|found| found == "memory-side"),
        "the key panel takes the place of the list: {keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_memory_page_says_when_its_store_cannot_be_read() {
    let dir = std::env::temp_dir().join(format!("raven-rune-memory-panes-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the memory panes directory");
    let script = dir.join("memory-panes.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "memory"}]}"#,
    )
    .expect("write the memory panes script");
    let read = |name: &str| -> serde_json::Value {
        let tree = dir.join(format!("{name}.json"));
        App::new(raven_rune::headless_spec())
            .args([
                "--scene".to_owned(),
                name.to_owned(),
                "--script".to_owned(),
                script.to_string_lossy().into_owned(),
                "--at".to_owned(),
                "0.90".to_owned(),
                "--tree".to_owned(),
                tree.to_string_lossy().into_owned(),
            ])
            .try_run()
            .unwrap_or_else(|err| panic!("the scripted {name} run must finish: {err}"));
        let raw = std::fs::read_to_string(&tree)
            .unwrap_or_else(|err| panic!("read the {name} tree: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let everme = read("memory-everme");
    let keys = tree_keys(&everme);
    for key in [
        "memory-page",
        "memory-everme-panel",
        "memory-everme-recheck",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the everme panel has no {key}: {keys:?}"
        );
    }
    assert!(
        tree_has_name(&everme, "Can't reach EverMe"),
        "the everme panel names why it cannot read: {:?}",
        tree_names(&everme)
    );
    assert_eq!(
        tree_name(&everme, "memory-everme-recheck").as_deref(),
        Some("Check again")
    );
    let noted = read("memory-note");
    let keys = tree_keys(&noted);
    for key in ["memory-page", "memory-note-panel"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the note panel has no {key}: {keys:?}"
        );
    }
    assert!(
        tree_has_name(&noted, "Long-term memory is not connected"),
        "the note panel says the store is not connected: {:?}",
        tree_names(&noted)
    );
    assert!(
        tree_has_name(&noted, "The memory plugin is not installed."),
        "the note panel shows the gateway's note: {:?}",
        tree_names(&noted)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_memory_page_says_when_the_store_could_not_be_read() {
    let dir = std::env::temp_dir().join(format!("raven-rune-memory-error-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the memory error directory");
    let tree = dir.join("tree.json");
    let script = dir.join("memory-error.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "memory"}, {"t": 1.00, "type": "tap", "key": "memory-error-retry"}]}"#,
    )
    .expect("write the memory error script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "memory-error".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted memory error run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let failed = read(0);
    let keys = tree_keys(&failed);
    for key in ["memory-page", "memory-error-panel", "memory-error-retry"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the memory error panel has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_name(&failed, "memory-error-retry").as_deref(),
        Some("Retry")
    );
    for said in [
        "Can't reach the memory service",
        "The memory service did not answer.",
        "Retry once it is back up.",
    ] {
        assert!(
            tree_has_name(&failed, said),
            "the error panel does not say {said:?}: {:?}",
            tree_names(&failed)
        );
    }
    assert!(
        !keys.iter().any(|found| found == "memory-side"),
        "the error panel takes the place of the list: {keys:?}"
    );
    let retried = read(1);
    let keys = tree_keys(&retried);
    assert!(
        !keys.iter().any(|found| found == "memory-error-panel")
            && keys.iter().any(|found| found == "memory-side"),
        "a retry reads the store again: {keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_memory_detail_shows_its_scores_and_sections() {
    let dir = std::env::temp_dir().join(format!("raven-rune-memory-detail-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the memory detail directory");
    let tree = dir.join("tree.json");
    let script = dir.join("memory-detail.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "memory"}, {"t": 1.00, "type": "tap", "key": "memory-ac-1"}]}"#,
    )
    .expect("write the memory detail script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "memory-store".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted memory detail run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let episode = read(0);
    let keys = tree_keys(&episode);
    for key in ["memory-page", "memory-ep-1", "memory-ac-1", "memory-scores"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the memory page has no {key}: {keys:?}"
        );
    }
    for said in [
        "Shipped the release checks",
        "CONFIDENCE",
        "85%",
        "High",
        "MATURITY",
        "42%",
        "Low",
        "QUALITY",
        "60%",
        "Medium",
        "DETAIL",
        "Session \u{b7} demo:checks",
        "Dec 27 09:30",
        "What happened in your sessions",
    ] {
        assert!(
            tree_has_name(&episode, said),
            "the episode detail does not show {said:?}: {:?}",
            tree_names(&episode)
        );
    }
    let case = read(1);
    for said in [
        "Cut the release",
        "APPROACH",
        "KEY INSIGHT",
        "Bump the version, then run the checks.",
        "The notes ship with the tag.",
        "90%",
    ] {
        assert!(
            tree_has_name(&case, said),
            "the agent case detail does not show {said:?}: {:?}",
            tree_names(&case)
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_memory_list_turns_its_pages() {
    let dir = std::env::temp_dir().join(format!("raven-rune-memory-pages-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the memory pages directory");
    let tree = dir.join("tree.json");
    let script = dir.join("memory-pages.json");
    std::fs::write(
        &script,
        concat!(
            r#"{"events": ["#,
            r#"{"t": 0.30, "type": "tap", "key": "memory"},"#,
            r#"{"t": 0.90, "type": "tap", "key": "memory-next"},"#,
            r#"{"t": 1.50, "type": "tap", "key": "memory-prev"}"#,
            r#"]}"#,
        ),
    )
    .expect("write the memory pages script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "memory-store".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.30,1.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted memory pages run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let states = |tree: &serde_json::Value, key: &str| -> Vec<String> {
        tree.get("accessibility")
            .and_then(|accessibility| a11y_node(accessibility, key))
            .and_then(|node| node.get("states"))
            .and_then(serde_json::Value::as_array)
            .map(|states| {
                states
                    .iter()
                    .filter_map(serde_json::Value::as_str)
                    .map(str::to_owned)
                    .collect()
            })
            .unwrap_or_default()
    };
    let first = read(0);
    let keys = tree_keys(&first);
    for key in ["memory-count", "memory-pager", "memory-prev", "memory-next"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the memory list has no {key}: {keys:?}"
        );
    }
    for said in ["45 total", "Page 1 of 3"] {
        assert!(
            tree_has_name(&first, said),
            "the first page does not say {said:?}: {:?}",
            tree_names(&first)
        );
    }
    assert!(
        states(&first, "memory-prev")
            .iter()
            .any(|state| state == "disabled"),
        "the first page has no page before it: {:?}",
        states(&first, "memory-prev")
    );
    assert!(
        !states(&first, "memory-next")
            .iter()
            .any(|state| state == "disabled")
    );
    let second = read(1);
    assert!(tree_has_name(&second, "Page 2 of 3"));
    assert!(
        !states(&second, "memory-prev")
            .iter()
            .any(|state| state == "disabled")
    );
    let back = read(2);
    assert!(tree_has_name(&back, "Page 1 of 3"));
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn everme_memories_can_be_found_by_session() {
    let dir = std::env::temp_dir().join(format!("raven-rune-memory-lookup-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the memory lookup directory");
    let tree = dir.join("tree.json");
    let script = dir.join("memory-lookup.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "memory"}, {"t": 0.90, "type": "tap", "key": "memory-lookup-session"}]}"#,
    )
    .expect("write the memory lookup script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "memory-everme-ready".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.50".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted memory lookup run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let topic = read(0);
    let keys = tree_keys(&topic);
    for key in [
        "memory-lookup",
        "memory-lookup-search",
        "memory-lookup-session",
        "memory-search",
        "memory-ev-1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the lookup row has no {key}: {keys:?}"
        );
    }
    assert_eq!(
        tree_name(&topic, "memory-lookup-session").as_deref(),
        Some("By session")
    );
    assert_eq!(
        tree_name(&topic, "memory-search").as_deref(),
        Some("Search this memory semantically...")
    );
    let session = read(1);
    assert_eq!(
        tree_name(&session, "memory-search").as_deref(),
        Some("Raven session ID")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn everme_lookup_hints_say_what_to_enter() {
    let dir = std::env::temp_dir().join(format!("raven-rune-everme-hints-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the everme hints directory");
    let script = dir.join("everme-hints.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "memory"}]}"#,
    )
    .expect("write the everme hints script");
    let read = |scene: &str| -> serde_json::Value {
        let tree = dir.join(format!("{scene}.json"));
        App::new(raven_rune::headless_spec())
            .args([
                "--scene".to_owned(),
                scene.to_owned(),
                "--script".to_owned(),
                script.to_string_lossy().into_owned(),
                "--at".to_owned(),
                "0.70".to_owned(),
                "--tree".to_owned(),
                tree.to_string_lossy().into_owned(),
            ])
            .try_run()
            .unwrap_or_else(|err| panic!("the scripted {scene} run must finish: {err}"));
        let raw = std::fs::read_to_string(&tree)
            .unwrap_or_else(|err| panic!("read the {scene} tree: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let topic = read("memory-everme-empty");
    assert!(
        tree_has_name(&topic, "Enter a topic to search EverMe."),
        "the empty everme lookup says what to enter: {:?}",
        tree_names(&topic)
    );
    let session = read("memory-everme-session");
    assert!(
        tree_has_name(
            &session,
            "Enter the Raven session ID used to save the conversation."
        ),
        "the by-session lookup says what to enter: {:?}",
        tree_names(&session)
    );
    std::fs::remove_dir_all(&dir).ok();
}

fn memory_states(tree: &serde_json::Value, key: &str) -> Vec<String> {
    tree.get("accessibility")
        .and_then(|accessibility| a11y_node(accessibility, key))
        .and_then(|node| node.get("states"))
        .and_then(serde_json::Value::as_array)
        .map(|states| {
            states
                .iter()
                .filter_map(serde_json::Value::as_str)
                .map(str::to_owned)
                .collect()
        })
        .unwrap_or_default()
}

fn read_memory_scene(dir: &std::path::Path, scene: &str) -> serde_json::Value {
    let tree = dir.join(format!("{scene}.json"));
    let script = dir.join("open-memory.json");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            scene.to_owned(),
            "--size".to_owned(),
            "1280x900".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .unwrap_or_else(|err| panic!("the scripted {scene} run must finish: {err}"));
    let raw =
        std::fs::read_to_string(&tree).unwrap_or_else(|err| panic!("read the {scene} tree: {err}"));
    serde_json::from_str(&raw).expect("the tree is valid JSON")
}

fn write_open_memory_script(dir: &std::path::Path) {
    std::fs::write(
        dir.join("open-memory.json"),
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "memory"}]}"#,
    )
    .expect("write the memory script");
}

#[test]
fn the_memory_hero_names_its_store_and_switches_kind() {
    let dir = std::env::temp_dir().join(format!("raven-rune-memory-hero-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the memory hero directory");
    write_open_memory_script(&dir);
    let tree = read_memory_scene(&dir, "memory-store");
    let keys = tree_keys(&tree);
    for key in [
        "memory-hero",
        "memory-hero-title",
        "memory-kind-episode",
        "memory-kind-profile",
        "memory-kind-agent_case",
        "memory-kind-agent_skill",
        "memory-side",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the memory hero has no {key}: {keys:?}"
        );
    }
    for said in [
        "[ Kept by Local EverOS ]",
        "What Raven remembers",
        "Every session leaves a trace: episodes, a profile of you, and the cases and skills learned from them.",
        "Episodes",
        "Profile",
        "Cases",
        "Skills",
    ] {
        assert!(
            tree_has_name(&tree, said),
            "the memory hero does not say {said:?}: {:?}",
            tree_names(&tree)
        );
    }
    let names = tree_names(&tree);
    for count in ["18", "2", "4", "1"] {
        assert!(
            names.iter().any(|name| name == count),
            "the hero counts its store ({count} missing): {names:?}"
        );
    }
    assert!(
        memory_states(&tree, "memory-kind-episode")
            .iter()
            .any(|state| state == "checked"),
        "the picked kind is marked: {:?}",
        memory_states(&tree, "memory-kind-episode")
    );
    assert!(
        !memory_states(&tree, "memory-kind-profile")
            .iter()
            .any(|state| state == "checked")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_memory_figure_animates_and_holds_still_under_reduced_motion() {
    fn figure_rects(tree: &serde_json::Value) -> Vec<[f64; 4]> {
        tree.get("elements")
            .and_then(serde_json::Value::as_array)
            .map(|elements| {
                elements
                    .iter()
                    .filter(|element| {
                        element
                            .get("path")
                            .and_then(serde_json::Value::as_str)
                            .is_some_and(|path| path.contains("/memory-figure/"))
                    })
                    .filter_map(|element| {
                        let rect = element.get("rect")?.as_array()?;
                        Some([
                            rect.first()?.as_f64()?,
                            rect.get(1)?.as_f64()?,
                            rect.get(2)?.as_f64()?,
                            rect.get(3)?.as_f64()?,
                        ])
                    })
                    .collect()
            })
            .unwrap_or_default()
    }
    fn read_pair(
        dir: &std::path::Path,
        label: &str,
        reduced: bool,
        size: &str,
    ) -> (serde_json::Value, serde_json::Value) {
        let script = dir.join("open-memory.json");
        let tree = dir.join(format!("{label}.json"));
        let mut args = vec![
            "--scene".to_owned(),
            "memory-store".to_owned(),
            "--size".to_owned(),
            size.to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.60,0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ];
        if reduced {
            args.push("--prefer".to_owned());
            args.push("reduce-motion".to_owned());
        }
        App::new(raven_rune::headless_spec())
            .args(args)
            .try_run()
            .unwrap_or_else(|err| panic!("the {label} memory run must finish: {err}"));
        let read = |index: usize| -> serde_json::Value {
            let raw = std::fs::read_to_string(dir.join(format!("{label}.{index}.json")))
                .unwrap_or_else(|err| panic!("read {label}.{index}: {err}"));
            serde_json::from_str(&raw).expect("the memory figure tree is valid JSON")
        };
        (read(0), read(1))
    }

    let dir = std::env::temp_dir().join(format!(
        "raven-rune-memory-figure-anim-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the memory figure directory");
    for size in ["1060x730", "390x844"] {
        if size == "390x844" {
            std::fs::write(
                dir.join("open-memory.json"),
                r#"{"events": [{"t": 0.30, "type": "tap", "key": "phone-tab-memory"}]}"#,
            )
            .expect("write the phone memory script");
        } else {
            write_open_memory_script(&dir);
        }

        let (moving_early, moving_late) = read_pair(&dir, "moving", false, size);
        let early = figure_rects(&moving_early);
        let late = figure_rects(&moving_late);
        if size == "390x844" {
            assert!(
                early.is_empty() && late.is_empty(),
                "a narrow page hides the figure"
            );
            continue;
        }
        assert_eq!(early.len(), 140);
        assert_eq!(late.len(), 140);
        assert_ne!(early, late, "the figure should animate between two times");

        let (still_early, still_late) = read_pair(&dir, "still", true, size);
        assert_eq!(still_early["reduced_motion"], serde_json::Value::Bool(true));
        assert_eq!(still_late["reduced_motion"], serde_json::Value::Bool(true));
        let still = figure_rects(&still_early);
        assert_eq!(still.len(), 140);
        assert_eq!(still, figure_rects(&still_late));
        let [x, y, w, h] = element_rect(&still_early, "memory-figure").unwrap();
        for [left, top, width, height] in still {
            assert!(
                (x..=x + w).contains(&(left + width * 0.5)),
                "{size}: glyph outside figure width"
            );
            assert!(
                (y..=y + h).contains(&(top + height * 0.5)),
                "{size}: glyph outside figure height"
            );
        }
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_everme_hero_marks_the_connection_and_hides_its_counts() {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-memory-everme-hero-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the everme hero directory");
    write_open_memory_script(&dir);
    let tree = read_memory_scene(&dir, "memory-everme-ready");
    let keys = tree_keys(&tree);
    for key in [
        "memory-hero",
        "memory-kind-episode",
        "memory-lookup",
        "memory-ev-1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the everme hero has no {key}: {keys:?}"
        );
    }
    assert!(
        tree_has_name(&tree, "Connected to EverMe"),
        "the everme banner says it is connected: {:?}",
        tree_names(&tree)
    );
    assert!(
        tree_has_name(
            &tree,
            "Search your memories, read your profile, or look up episodes and cases by session."
        ),
        "the everme banner tells what the page reads: {:?}",
        tree_names(&tree)
    );
    assert!(
        !tree_has_name(&tree, "[ Kept by"),
        "an everme banner does not name a second store: {:?}",
        tree_names(&tree)
    );
    let names = tree_names(&tree);
    for count in ["18", "2", "4", "1"] {
        assert!(
            !names.iter().any(|name| name == count),
            "an everme banner hides its counts ({count} shown): {names:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_memory_profile_takes_the_whole_pane() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-memory-profile-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the memory profile directory");
    write_open_memory_script(&dir);
    let tree = read_memory_scene(&dir, "memory-profile");
    let keys = tree_keys(&tree);
    for key in ["memory-page", "memory-profile", "memory-profile-pane"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the profile pane has no {key}: {keys:?}"
        );
    }
    for absent in ["memory-side", "memory-list", "memory-search"] {
        assert!(
            !keys.iter().any(|found| found == absent),
            "the profile has no list column ({absent}): {keys:?}"
        );
    }
    for said in ["Ada", "NAME", "TOPICS", "coffee"] {
        assert!(
            tree_has_name(&tree, said),
            "the profile does not show {said:?}: {:?}",
            tree_names(&tree)
        );
    }
    assert!(
        memory_states(&tree, "memory-kind-profile")
            .iter()
            .any(|state| state == "checked"),
        "the profile kind is marked: {:?}",
        memory_states(&tree, "memory-kind-profile")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_memory_switch_in_flight_draws_its_wait() {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-memory-switching-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the memory switching directory");
    write_open_memory_script(&dir);
    let tree = read_memory_scene(&dir, "memory-switching");
    let keys = tree_keys(&tree);
    for key in [
        "memory-page",
        "memory-hero",
        "memory-switching",
        "memory-side",
        "memory-list-wait",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the switching page has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "memory-cloud-panel"),
        "the wait stands over the cloud key panel: {keys:?}"
    );
    assert!(
        tree_has_name(&tree, "Switching..."),
        "the pane says it is switching: {:?}",
        tree_names(&tree)
    );
    assert!(
        tree_has_name(&tree, "[ Kept by EverOS Cloud ]"),
        "the hero follows the picked backend: {:?}",
        tree_names(&tree)
    );
    assert!(
        memory_states(&tree, "memory-kind-episode")
            .iter()
            .any(|state| state == "disabled"),
        "the kind switch waits during a switch: {:?}",
        memory_states(&tree, "memory-kind-episode")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn everme_session_pages_follow_the_next_page() {
    let dir = std::env::temp_dir().join(format!("raven-rune-memory-next-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the memory next directory");
    write_open_memory_script(&dir);
    let page = read_memory_scene(&dir, "memory-everme-session-page");
    let keys = tree_keys(&page);
    for key in ["memory-pager", "memory-prev", "memory-next", "memory-ev-1"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the session pager has no {key}: {keys:?}"
        );
    }
    assert!(
        tree_has_name(&page, "Page 1"),
        "the session pager counts its page: {:?}",
        tree_names(&page)
    );
    assert!(
        memory_states(&page, "memory-prev")
            .iter()
            .any(|state| state == "disabled"),
        "the first session page has no page before it: {:?}",
        memory_states(&page, "memory-prev")
    );
    assert!(
        !memory_states(&page, "memory-next")
            .iter()
            .any(|state| state == "disabled"),
        "a next page is offered: {:?}",
        memory_states(&page, "memory-next")
    );
    let first = read_memory_scene(&dir, "memory-everme-session");
    assert!(
        !tree_keys(&first)
            .iter()
            .any(|found| found == "memory-pager"),
        "a first session page with no next page draws no pager: {:?}",
        tree_keys(&first)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn pressing_a_task_step_opens_the_turn_it_belongs_to() {
    let dir = std::env::temp_dir().join(format!("raven-rune-step-turn-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the step turn directory");
    let tree = dir.join("tree.json");
    let script = dir.join("step-turn.json");
    std::fs::write(
        &script,
        concat!(
            r#"{"events": ["#,
            r#"{"t": 0.30, "type": "tap", "key": "tasks"},"#,
            r#"{"t": 0.70, "type": "tap", "key": "task-open-demo:checks-g1"},"#,
            r#"{"t": 1.20, "type": "tap", "key": "task-step-g1-s1"}"#,
            r#"]}"#,
        ),
    )
    .expect("write the step turn script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.60,1.10,1.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted step turn run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let tasks = read(0);
    assert!(
        tree_keys(&tasks).iter().any(|key| key == "tasks-page"),
        "the tasks page opens first: {:?}",
        tree_keys(&tasks)
    );
    let thread = read(1);
    assert!(
        tree_keys(&thread)
            .iter()
            .any(|key| key == "task-step-g1-s1"),
        "the card's thread shows its step: {:?}",
        tree_keys(&thread)
    );
    let opened = read(2);
    let keys = tree_keys(&opened);
    assert!(
        !keys.iter().any(|key| key == "tasks-page") && keys.iter().any(|key| key == "conversation"),
        "the step opens the conversation: {keys:?}"
    );
    let header = element_rect(&opened, "chat-header").expect("the header is laid out");
    let reply = element_rect(&opened, "2").expect("the reply the step's turn ended on is mounted");
    let offset = reply[1] - header[1] - header[3];
    assert!(
        (offset - 16.0).abs() <= 6.0,
        "the step lands the reply near the top of the transcript: offset {offset}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_window_shortcut_keys_work_wherever_focus_is() {
    let dir = std::env::temp_dir().join(format!("raven-rune-shortcuts-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the shortcuts directory");
    let tree = dir.join("tree.json");
    let script = dir.join("shortcuts.json");
    std::fs::write(
        &script,
        concat!(
            r#"{"events": ["#,
            r#"{"t": 0.30, "type": "key", "name": "n", "cmd": true},"#,
            r#"{"t": 0.90, "type": "tap", "key": "new-session"},"#,
            r#"{"t": 1.50, "type": "key", "name": "k", "cmd": true},"#,
            r#"{"t": 2.10, "type": "key", "name": ",", "cmd": true},"#,
            r#"{"t": 2.70, "type": "key", "name": ",", "cmd": true},"#,
            r#"{"t": 3.30, "type": "key", "name": "\\", "cmd": true},"#,
            r#"{"t": 3.90, "type": "key", "name": "\\", "cmd": true}"#,
            r#"]}"#,
        ),
    )
    .expect("write the shortcuts script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.30,1.90,2.50,3.10,3.70,4.30".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted shortcuts run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let states = |tree: &serde_json::Value, key: &str| -> Vec<String> {
        tree.get("accessibility")
            .and_then(|accessibility| a11y_node(accessibility, key))
            .and_then(|node| node.get("states"))
            .and_then(serde_json::Value::as_array)
            .map(|states| {
                states
                    .iter()
                    .filter_map(serde_json::Value::as_str)
                    .map(str::to_owned)
                    .collect()
            })
            .unwrap_or_default()
    };
    let draft = read(0);
    assert!(
        tree_keys(&draft)
            .iter()
            .any(|key| key == "new-session-menu"),
        "the new conversation chord offers a new conversation: {:?}",
        tree_keys(&draft)
    );
    let dismissed = read(1);
    assert!(
        !tree_keys(&dismissed)
            .iter()
            .any(|key| key == "new-session-menu"),
        "the new conversation button puts its menu away: {:?}",
        tree_keys(&dismissed)
    );
    let found = read(2);
    assert!(
        states(&found, "sfind")
            .iter()
            .any(|state| state == "focused"),
        "the search field has the focus: {:?}",
        tree_keys(&found)
    );
    let settings_open = read(3);
    assert!(
        tree_keys(&settings_open)
            .iter()
            .any(|key| key == "settings-shell"),
        "the settings shortcut opens the settings: {:?}",
        tree_keys(&settings_open)
    );
    let settings_closed = read(4);
    assert!(
        tree_keys(&settings_closed)
            .iter()
            .any(|key| key == "raven-window")
            && !tree_keys(&settings_closed)
                .iter()
                .any(|key| key == "settings-shell"),
        "the settings shortcut closes the settings again: {:?}",
        tree_keys(&settings_closed)
    );
    let folded = read(5);
    assert!(
        tree_keys(&folded).iter().any(|key| key == "rail-expand")
            && !tree_keys(&folded).iter().any(|key| key == "session-rail"),
        "the rail chord folds the rail away: {:?}",
        tree_keys(&folded)
    );
    let unfolded = read(6);
    assert!(
        tree_keys(&unfolded).iter().any(|key| key == "session-rail")
            && !tree_keys(&unfolded).iter().any(|key| key == "rail-expand"),
        "the rail chord brings the rail back: {:?}",
        tree_keys(&unfolded)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_rail_s_notice_offers_the_newer_release() {
    let dir = std::env::temp_dir().join(format!("raven-rune-update-note-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the update notice directory");
    let tree = dir.join("tree.json");
    let script = dir.join("update-note.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "settings"}, {"t": 0.60, "type": "tap", "key": "settings-nav-about"}, {"t": 0.90, "type": "tap", "key": "about-check-update"}, {"t": 1.40, "type": "tap", "key": "settings-close"}, {"t": 2.00, "type": "tap", "key": "update-note"}]}"#,
    )
    .expect("write the update note script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.10,1.80,2.40".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted update notice run must finish");
    let found: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the found tree"),
    )
    .expect("the found tree is valid JSON");
    assert!(
        tree_keys(&found).iter().any(|key| key == "about-upgrade"),
        "the newer release was not found: {:?}",
        tree_keys(&found)
    );
    let stood: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the stood tree"),
    )
    .expect("the stood tree is valid JSON");
    assert!(
        tree_keys(&stood).iter().any(|key| key == "update-note"),
        "the rail did not say that a newer release is out: {:?}",
        tree_keys(&stood)
    );
    assert!(
        tree_has_name(&stood, "New version v1.5"),
        "the rail did not name the newer release: {:?}",
        tree_names(&stood)
    );
    let taken: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.2.json")).expect("read the taken tree"),
    )
    .expect("the taken tree is valid JSON");
    let keys = tree_keys(&taken);
    for key in ["confirm-sheet", "confirm-sheet-cancel", "confirm-sheet-ok"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the notice did not ask to upgrade: {keys:?}"
        );
    }
    assert!(
        tree_has_name(&taken, "Upgrade Raven?") && tree_has_name(&taken, "Upgrade"),
        "the upgrade question does not name what it asks: {:?}",
        tree_names(&taken)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_way_back_up_to_the_question_above_is_offered() {
    let dir = std::env::temp_dir().join(format!("raven-rune-jump-up-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the way back up directory");
    let tree = dir.join("tree.json");
    let script = dir.join("jump-up.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "wheel", "key": "conversation", "dy": 600}, {"t": 0.90, "type": "tap", "key": "jump-to-previous"}]}"#,
    )
    .expect("write the way back up script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted way back up run must finish");
    let before: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the before tree"),
    )
    .expect("the before tree is valid JSON");
    assert!(
        tree_keys(&before)
            .iter()
            .any(|key| key == "jump-to-previous"),
        "the way back up was not offered: {:?}",
        tree_keys(&before)
    );
    let pill = element_rect(&before, "jump-to-previous").expect("the pill has a box");
    let header = element_rect(&before, "chat-header").expect("the header has a box");
    assert!(
        pill[1] >= header[1] + header[3],
        "the pill does not hang under the header: {pill:?} against {header:?}"
    );
    let messages = element_rect(&before, "messages").expect("the transcript has a box");
    let after: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the after tree"),
    )
    .expect("the after tree is valid JSON");
    let before_reply = element_rect(&before, "5").expect("the question has a box");
    let after_reply = element_rect(&after, "5").expect("the question is still mounted");
    let _ = messages;
    assert!(
        after_reply[1] > before_reply[1],
        "the reader was not taken up to the question above: {after_reply:?} against {before_reply:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_upgrade_stands_a_card_over_the_window() {
    let dir = std::env::temp_dir().join(format!("raven-rune-upgrade-card-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the upgrade card directory");
    let tree = dir.join("tree.json");
    let script = dir.join("upgrade-card.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "settings"}, {"t": 0.60, "type": "tap", "key": "settings-nav-about"}, {"t": 0.90, "type": "tap", "key": "about-check-update"}, {"t": 1.30, "type": "tap", "key": "about-upgrade"}, {"t": 1.70, "type": "tap", "key": "confirm-sheet-ok"}, {"t": 2.30, "type": "tap", "key": "upgrade-close"}]}"#,
    )
    .expect("write the upgrade card script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "2.10,2.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted upgrade card run must finish");
    let stood: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the stood tree"),
    )
    .expect("the stood tree is valid JSON");
    let keys = tree_keys(&stood);
    for key in [
        "upgrade-shade",
        "upgrade-card",
        "upgrade-cmd",
        "upgrade-copy",
        "upgrade-close",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the upgrade card is not over the window: {keys:?}"
        );
    }
    assert!(
        tree_has_name(&stood, "raven upgrade"),
        "the card did not offer the command to run by hand: {:?}",
        tree_names(&stood)
    );
    let closed: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the closed tree"),
    )
    .expect("the closed tree is valid JSON");
    assert!(
        !tree_keys(&closed).iter().any(|key| key == "upgrade-shade"),
        "the card stayed after the reader put it down"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_failure_stands_over_the_window_when_the_gateway_is_gone() {
    let dir = std::env::temp_dir().join(format!("raven-rune-failure-bar-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the failure bar directory");
    let tree = dir.join("tree.json");
    let script = dir.join("failure-bar.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "agents"}, {"t": 0.70, "type": "tap", "key": "extagents-tab-channels"}]}"#,
    )
    .expect("write the failure bar script");
    App::new(raven_rune::headless_spec())
        .args([
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.20,1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted failure bar run must finish");
    let before: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the before tree"),
    )
    .expect("the before tree is valid JSON");
    let keys = tree_keys(&before);
    assert!(
        !keys.iter().any(|key| key == "failure-bar"),
        "the failure stands over a window that has asked for nothing: {keys:?}"
    );
    let after: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the after tree"),
    )
    .expect("the after tree is valid JSON");
    let keys = tree_keys(&after);
    assert!(
        keys.iter().any(|key| key == "failure-bar"),
        "the failure does not stand over the window: {keys:?}"
    );
    assert!(
        tree_has_name(
            &after,
            "The gateway worker is unavailable. Relaunch Raven Rune."
        ),
        "the bar does not say what went wrong: {:?}",
        tree_names(&after)
    );
    let bar = element_rect(&after, "failure-bar").expect("the bar has a box");
    let window = element_rect(&after, "kit-root").expect("the window has a box");
    assert_eq!(
        bar[0], window[0],
        "the bar does not start at the window's edge: {bar:?}"
    );
    assert_eq!(
        bar[2], window[2],
        "the bar does not cross the window: {bar:?}"
    );
    assert!(
        bar[1] < 4.0 && bar[3] > 20.0,
        "the bar does not sit across the top of the window: {bar:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_question_says_what_it_would_pick_and_can_be_skipped() {
    let dir = std::env::temp_dir().join(format!("raven-rune-clarify-card-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the clarify card directory");
    let tree = dir.join("tree.json");
    let script = dir.join("clarify.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.20, "type": "wheel", "key": "session-list", "dy": -300}, {"t": 0.60, "type": "tap", "key": "session-demo:notes"}]}"#,
    )
    .expect("write the clarify card script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted clarify card run must finish");
    let stood: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the clarify tree"),
    )
    .expect("the clarify tree is valid JSON");
    let keys = tree_keys(&stood);
    for key in [
        "clarify-card",
        "clarify-choice-0",
        "clarify-recommended-0",
        "clarify-skip",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the question card has no {key}: {keys:?}"
        );
    }
    assert!(
        tree_has_name(&stood, "Recommended"),
        "the card does not say which choice it would pick: {:?}",
        tree_names(&stood)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_rail_says_what_waits_on_the_reader() {
    let dir = std::env::temp_dir().join(format!("raven-rune-rail-badge-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the rail badge directory");
    let tree = dir.join("tree.json");
    let script = dir.join("rail-badge.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "conversation"}]}"#,
    )
    .expect("write the rail badge script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted rail badge run must finish");
    let stood: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the rail badge tree"),
    )
    .expect("the rail badge tree is valid JSON");
    let keys = tree_keys(&stood);
    assert!(
        keys.iter().any(|key| key == "rail-badge"),
        "the rail does not say what waits on the reader: {keys:?}"
    );
    assert!(
        tree_has_name(&stood, "1 need you"),
        "the badge does not say how many wait: {:?}",
        tree_names(&stood)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_gate_says_what_it_is_judging() {
    let dir = std::env::temp_dir().join(format!("raven-rune-gate-evidence-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the gate directory");
    let tree = dir.join("tree.json");
    let script = dir.join("gate.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "session-demo:plan"}]}"#,
    )
    .expect("write the gate script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted gate run must finish");
    let stood: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the gate tree"),
    )
    .expect("the gate tree is valid JSON");
    let keys = tree_keys(&stood);
    assert!(
        keys.iter().any(|key| key == "gate-evidence"),
        "the gate does not lay the evidence out: {keys:?}"
    );
    assert!(
        tree_has_name(&stood, "git commit -m"),
        "the gate does not say the command: {:?}",
        tree_names(&stood)
    );
    assert!(
        !tree_has_name(&stood, "\"command\""),
        "the gate still prints the account the engine sent: {:?}",
        tree_names(&stood)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_trajectory_page_offers_the_next_page_and_says_what_the_index_said() {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-trajectory-paged-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the paged trajectory directory");
    let tree = dir.join("tree.json");
    let script = dir.join("trajectory-paged.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.30, "type": "tap", "key": "traj-view-btn"},
            {"t": 0.75, "type": "tap", "key": "trajectory-tab-content"},
            {"t": 1.20, "type": "tap", "key": "trajectory-tab-model"}
        ]}"#,
    )
    .expect("write the paged trajectory script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "trajectory-paged".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.65,1.10,1.65".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted paged trajectory run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the paged trajectory tree is valid JSON")
    };
    let top = read(0);
    let keys = tree_keys(&top);
    for key in [
        "trajectory-page",
        "trajectory-status",
        "trajectory-status-scan",
        "trajectory-status-head",
        "trajectory-status-fault",
        "trajectory-status-recording",
        "trajectory-wf-stats",
        "trajectory-details",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the paged trajectory page has no {key}: {keys:?}"
        );
    }
    for said in [
        "Scanning 2.0 / 8.0 MiB",
        "3 earliest entries not shown",
        "Live update failed: The index worker stopped.",
        "Tracing is off; the list will not grow",
    ] {
        assert!(
            tree_has_name(&top, said),
            "the paged trajectory page does not say {said:?}: {:?}",
            tree_names(&top)
        );
    }
    let content = read(1);
    let keys = tree_keys(&content);
    for key in [
        "trajectory-tab-content",
        "trajectory-block-content",
        "trajectory-toolbar",
        "trajectory-note-partial",
        "trajectory-note-integrity-0",
        "trajectory-copy-content",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the content block has no {key}: {keys:?}"
        );
    }
    for said in ["Only part is shown", "A recorded file is missing"] {
        assert!(
            tree_has_name(&content, said),
            "the content block does not say {said:?}: {:?}",
            tree_names(&content)
        );
    }
    let model = read(2);
    assert!(
        tree_has_name(&model, "From the owning call: llm.call"),
        "the model block does not name its owning call: {:?}",
        tree_names(&model)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_trajectory_that_cannot_be_read_offers_a_retry() {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-trajectory-fault-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the faulted trajectory directory");
    let tree = dir.join("tree.json");
    let script = dir.join("trajectory-fault.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "traj-view-btn"}]}"#,
    )
    .expect("write the faulted trajectory script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "trajectory-fault".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted faulted trajectory run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the faulted tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the faulted trajectory tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "trajectory-page",
        "trajectory-crash",
        "trajectory-crash-retry",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the faulted trajectory page has no {key}: {keys:?}"
        );
    }
    assert!(
        tree_has_name(
            &tree,
            "The trace could not be drawn: The index could not be read."
        ),
        "the crash fallback does not name the failure: {:?}",
        tree_names(&tree)
    );
    assert_eq!(
        tree_name(&tree, "trajectory-crash-retry").as_deref(),
        Some("Try again")
    );
    std::fs::remove_dir_all(&dir).ok();
}

fn scene_directory(scene: &str) -> PathBuf {
    use std::sync::atomic::{AtomicUsize, Ordering};

    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let sequence = NEXT.fetch_add(1, Ordering::Relaxed);
    std::env::temp_dir().join(format!(
        "raven-rune-{scene}-{}-{sequence}",
        std::process::id()
    ))
}

fn scene_snapshots(
    spec: raven_rune::AppSpec<raven_rune::app::State>,
    scene: &str,
    events: serde_json::Value,
    times: &str,
) -> Vec<serde_json::Value> {
    let dir = scene_directory(scene);
    std::fs::create_dir_all(&dir).unwrap();
    let script = dir.join("events.json");
    std::fs::write(&script, serde_json::json!({"events": events}).to_string()).unwrap();
    App::new(spec)
        .args([
            "--scene".to_owned(),
            scene.to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            times.to_owned(),
            "--tree".to_owned(),
            dir.join("tree.json").to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("drive the scene");
    let trees = times
        .split(',')
        .enumerate()
        .map(|(i, _)| {
            let data = std::fs::read_to_string(dir.join(format!("tree.{i}.json"))).unwrap();
            serde_json::from_str(&data).unwrap()
        })
        .collect();
    std::fs::remove_dir_all(&dir).ok();
    trees
}

fn control_checked(tree: &serde_json::Value, key: &str) -> bool {
    let node = a11y_node(&tree["accessibility"], key)
        .unwrap_or_else(|| panic!("missing {key} in {:?}", tree_keys(tree)));
    let expected = if node["role"] == "tab" || key.starts_with("trajectory-tab-") {
        "selected"
    } else {
        "checked"
    };
    node["states"]
        .as_array()
        .is_some_and(|states| states.iter().any(|s| s == expected))
}

fn a11y_focused(tree: &serde_json::Value, key: &str) -> bool {
    tree.get("accessibility")
        .and_then(|accessibility| a11y_node(accessibility, key))
        .and_then(|node| node.get("states"))
        .and_then(serde_json::Value::as_array)
        .is_some_and(|states| {
            states
                .iter()
                .filter_map(serde_json::Value::as_str)
                .any(|state| state == "focused")
        })
}

#[test]
fn the_trajectory_waterfall_keeps_the_selected_entry_and_pinned_tab_in_sync() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "trajectory-waterfall",
        serde_json::json!([
            {"t": 0.30, "type": "tap", "key": "trajectory-tab-model"},
            {"t": 0.75, "type": "tap", "key": "trajectory-pin"},
            {"t": 1.05, "type": "tap", "key": "trajectory-wf-turn-agent:coder-1:runA/A1"},
            {"t": 1.45, "type": "tap", "key": "trajectory-wf-row-entry-4"},
            {"t": 1.90, "type": "tap", "key": "trajectory-wf-turn-agent:writer:runB/B1"},
            {"t": 2.30, "type": "tap", "key": "trajectory-wf-row-entry-6"},
            {"t": 2.80, "type": "tap", "key": "trajectory-pin"}
        ]),
        "0.65,0.95,1.40,1.85,2.25,2.70,3.15",
    );
    let start = tree_keys(&trees[0]);
    for key in [
        "trajectory-wf-stats",
        "trajectory-act",
        "trajectory-ruler",
        "trajectory-wf-agent-main",
        "trajectory-wf-agent-agent:coder-1",
        "trajectory-wf-agent-agent:writer",
        "trajectory-wf-row-entry-1",
        "trajectory-first-error",
        "trajectory-details",
    ] {
        assert!(start.iter().any(|k| k == key), "missing {key} in {start:?}");
    }
    assert!(control_checked(&trees[0], "trajectory-tab-model"));
    assert!(control_checked(&trees[0], "trajectory-wf-row-entry-1"));
    assert_eq!(
        tree_name(&trees[0], "trajectory-pin").as_deref(),
        Some("Pin this tab")
    );
    assert_eq!(
        tree_name(&trees[1], "trajectory-pin").as_deref(),
        Some("Unpin this tab")
    );
    assert!(control_checked(&trees[2], "trajectory-tab-model"));
    assert!(
        tree_keys(&trees[2])
            .iter()
            .any(|key| key == "trajectory-wf-row-entry-4"),
        "the worker turn did not open: {:?}",
        tree_keys(&trees[2])
    );
    assert!(control_checked(&trees[3], "trajectory-wf-row-entry-4"));
    assert!(control_checked(&trees[3], "trajectory-tab-model"));
    assert_eq!(
        tree_name(&trees[3], "trajectory-pin").as_deref(),
        Some("Unpin this tab")
    );
    assert!(control_checked(&trees[5], "trajectory-wf-row-entry-6"));
    assert!(control_checked(&trees[5], "trajectory-tab-model"));
    assert_eq!(
        tree_name(&trees[6], "trajectory-pin").as_deref(),
        Some("Pin this tab")
    );
}

#[test]
fn a_live_trajectory_update_repositions_the_selected_row_without_reapplying_the_pin() {
    use raven_rune::app::Update;
    use raven_rune::protocol::TrajectoryChangesReply;

    let mut spec = raven_rune::headless_spec();
    spec.poll = Some(|state, _, tx| {
        if state.trajectory_revision != 0
            || state.trajectory_pinned_tab() != Some("model")
            || state.trajectory_tab() != "overview"
        {
            return false;
        }
        let mut moved = state.trajectory_entries.as_ref().unwrap()[0].clone();
        moved.revision = 9;
        moved.subagent_scope = Some("runB".into());
        moved.turn_span_id = Some("B1".into());
        moved.span_name = "revised.call".into();
        state.apply(
            Update::TrajectoryChanges(TrajectoryChangesReply {
                epoch: state.trajectory_epoch.clone(),
                to_revision: 9,
                upserts: vec![moved],
                ..Default::default()
            }),
            tx,
        );
        true
    });
    let trees = scene_snapshots(
        spec,
        "trajectory-waterfall",
        serde_json::json!([
            {"t": 0.25, "type": "tap", "key": "trajectory-tab-model"},
            {"t": 0.60, "type": "tap", "key": "trajectory-pin"},
            {"t": 1.10, "type": "tap", "key": "trajectory-tab-overview"}
        ]),
        "0.90,1.80",
    );
    assert!(control_checked(&trees[0], "trajectory-tab-model"));
    assert!(control_checked(&trees[1], "trajectory-tab-overview"));
    assert!(control_checked(&trees[1], "trajectory-wf-row-entry-1"));
    assert!(
        tree_has_name(&trees[1], "revised.call"),
        "the overview does not show the revised span: {:?}",
        tree_names(&trees[1])
    );
}

#[test]
fn the_long_trajectory_waterfall_mounts_a_window_and_reveals_the_selection() {
    let mut events = Vec::new();
    for i in 0..8 {
        events.push(
            serde_json::json!({"t": 0.6 + i as f64 * 0.15, "type": "wheel",
            "x": 120, "y": 480, "dy": -2000}),
        );
    }
    events.extend([
        serde_json::json!({"t": 2.50, "type": "tap", "key": "trajectory-wf-turn-main:T299"}),
        serde_json::json!({"t": 3.10, "type": "tap", "key": "trajectory-wf-row-entry-299"}),
    ]);
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "trajectory-waterfall-long",
        events.into(),
        "0.40,2.30,3.55",
    );
    let first = tree_keys(&trees[0]);
    let last = tree_keys(&trees[1]);
    assert!(first.iter().any(|k| k == "trajectory-wf-turn-main:T1"));
    assert!(!first.iter().any(|k| k == "trajectory-wf-turn-main:T300"));
    assert!(last.iter().any(|k| k == "trajectory-wf-turn-main:T300"));
    assert!(!last.iter().any(|k| k == "trajectory-wf-turn-main:T1"));
    assert!(control_checked(&trees[2], "trajectory-wf-row-entry-299"));
}

#[test]
fn a_long_trajectory_mounts_only_the_rows_on_screen() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-trajectory-long-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the long trajectory directory");
    let tree = dir.join("tree.json");
    let script = dir.join("trajectory-long.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.30, "type": "tap", "key": "traj-view-btn"}, {"t": 0.80, "type": "wheel", "x": 120, "y": 480, "dy": -2000}, {"t": 0.95, "type": "wheel", "x": 120, "y": 480, "dy": -2000}, {"t": 1.10, "type": "wheel", "x": 120, "y": 480, "dy": -2000}, {"t": 1.25, "type": "wheel", "x": 120, "y": 480, "dy": -2000}, {"t": 1.40, "type": "wheel", "x": 120, "y": 480, "dy": -2000}, {"t": 1.55, "type": "wheel", "x": 120, "y": 480, "dy": -2000}, {"t": 1.70, "type": "wheel", "x": 120, "y": 480, "dy": -2000}, {"t": 1.85, "type": "wheel", "x": 120, "y": 480, "dy": -2000}]}"#,
    )
    .expect("write the long trajectory script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "trajectory-long".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,2.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted long trajectory run must finish");
    let top: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the long trajectory top"),
    )
    .expect("the long trajectory top is valid JSON");
    let keys = tree_keys(&top);
    assert!(
        keys.iter().any(|key| key == "trajectory-wf-turn-main:T1"),
        "the first row is not on screen: {keys:?}"
    );
    assert!(
        !keys.iter().any(|key| key == "trajectory-wf-turn-main:T300"),
        "the last row was built while off screen: {keys:?}"
    );
    assert!(
        keys.iter().any(|key| key == "trajectory-tab-block-1"),
        "the first tab is not on screen: {keys:?}"
    );
    assert!(
        !keys.iter().any(|key| key == "trajectory-tab-block-60"),
        "the last tab was built while off screen: {keys:?}"
    );
    let bottom: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the long trajectory bottom"),
    )
    .expect("the long trajectory bottom is valid JSON");
    let keys = tree_keys(&bottom);
    assert!(
        keys.iter().any(|key| key == "trajectory-wf-turn-main:T300"),
        "the last row did not mount after the scroll: {keys:?}"
    );
    assert!(
        !keys.iter().any(|key| key == "trajectory-wf-turn-main:T1"),
        "the first row stayed mounted after scrolling away: {keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_trajectory_relation_block_links_to_a_row_the_list_holds() {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-trajectory-relations-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the relations trajectory directory");
    let tree = dir.join("tree.json");
    let script = dir.join("trajectory-relations.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.30, "type": "tap", "key": "traj-view-btn"},
            {"t": 0.55, "type": "tap", "key": "trajectory-tab-next"},
            {"t": 0.80, "type": "tap", "key": "trajectory-tab-relations"},
            {"t": 1.55, "type": "tap", "key": "trajectory-rel-1-0"}
        ]}"#,
    )
    .expect("write the relations trajectory script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "trajectory-relations".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.20,2.30".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted relations trajectory run must finish");
    let opened: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the relations tree"),
    )
    .expect("the relations trajectory tree is valid JSON");
    let keys = tree_keys(&opened);
    for key in [
        "trajectory-block-body-relations",
        "trajectory-kv-1",
        "trajectory-rel-1-0",
        "trajectory-rel-2",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the relations trajectory page has no {key}: {keys:?}"
        );
    }
    for said in ["entry-2", "missing-entry", "span-2"] {
        assert!(
            tree_has_name(&opened, said),
            "the relations block does not show {said:?}: {:?}",
            tree_names(&opened)
        );
    }
    let linked: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the linked tree"),
    )
    .expect("the linked trajectory tree is valid JSON");
    assert!(
        tree_has_name(&linked, "Fix the flaky retry"),
        "the relation link did not land on the target row: {:?}",
        tree_names(&linked)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_json_tree_folds_when_its_node_is_pressed() {
    let dir =
        std::env::temp_dir().join(format!("raven-rune-trajectory-fold-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the fold trajectory directory");
    let tree = dir.join("tree.json");
    let script = dir.join("trajectory-fold.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.30, "type": "tap", "key": "traj-view-btn"},
            {"t": 0.55, "type": "tap", "key": "trajectory-tab-next"},
            {"t": 0.80, "type": "tap", "key": "trajectory-tab-raw"},
            {"t": 1.50, "type": "tap", "key": "trajectory-json-fold-raw"}
        ]}"#,
    )
    .expect("write the fold trajectory script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.20,2.30".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted fold trajectory run must finish");
    let open: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the open tree"),
    )
    .expect("the open fold tree is valid JSON");
    assert!(
        tree_keys(&open)
            .iter()
            .any(|key| key == "trajectory-json-fold-raw"),
        "the json tree has no fold control: {:?}",
        tree_keys(&open)
    );
    assert!(
        tree_has_name(&open, "span:") && tree_has_name(&open, "llm.call"),
        "the open tree does not show its children: {:?}",
        tree_names(&open)
    );
    let folded: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read the folded tree"),
    )
    .expect("the folded fold tree is valid JSON");
    assert!(
        tree_keys(&folded)
            .iter()
            .any(|key| key == "trajectory-json-fold-raw"),
        "the folded node disappeared: {:?}",
        tree_keys(&folded)
    );
    assert!(
        !tree_has_name(&folded, "span:"),
        "the folded node still shows its children: {:?}",
        tree_names(&folded)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_trajectory_details_card_closes_and_reopens_on_a_row() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "trajectory-waterfall",
        serde_json::json!([
            {"t": 0.40, "type": "tap", "key": "trajectory-details-close"},
            {"t": 0.90, "type": "tap", "key": "trajectory-wf-row-entry-1"}
        ]),
        "0.70,1.35",
    );
    assert!(
        !tree_keys(&trees[0])
            .iter()
            .any(|key| key == "trajectory-details"),
        "the details card stayed up after closing: {:?}",
        tree_keys(&trees[0])
    );
    assert!(control_checked(&trees[0], "trajectory-wf-row-entry-1"));
    assert!(
        tree_keys(&trees[1])
            .iter()
            .any(|key| key == "trajectory-details"),
        "the details card did not reopen on the row: {:?}",
        tree_keys(&trees[1])
    );
    assert!(control_checked(&trees[1], "trajectory-wf-row-entry-1"));
}

#[test]
fn trajectory_escape_closes_details_only_when_it_holds_the_focus() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "trajectory-waterfall",
        serde_json::json!([
            {"t": 0.20, "type": "focus_key", "focus_key": "trajectory-close"},
            {"t": 0.45, "type": "key", "name": "Escape"},
            {"t": 0.70, "type": "focus_key", "focus_key": "trajectory-waterfall"},
            {"t": 0.95, "type": "key", "name": "Escape"},
            {"t": 1.20, "type": "focus_key", "focus_key": "trajectory-tab-overview"},
            {"t": 1.45, "type": "key", "name": "Escape"}
        ]),
        "0.60,1.10,1.60",
    );
    for index in [0, 1] {
        let keys = tree_keys(&trees[index]);
        assert!(
            keys.iter().any(|key| key == "trajectory-details"),
            "escape outside the details pane closed it at snapshot {index}: {keys:?}"
        );
        assert!(
            keys.iter().any(|key| key == "trajectory-wf"),
            "escape outside the details pane closed the trajectory view at snapshot {index}: {keys:?}"
        );
    }
    let closed = tree_keys(&trees[2]);
    assert!(
        !closed.iter().any(|key| key == "trajectory-details"),
        "escape inside the details pane left it open: {closed:?}"
    );
    assert!(
        closed.iter().any(|key| key == "trajectory-wf"),
        "escape inside the details pane closed the trajectory view: {closed:?}"
    );
    assert!(
        a11y_focused(&trees[2], "trajectory-waterfall"),
        "closing the details pane did not return focus to the waterfall"
    );
}

#[test]
fn a_trajectory_replay_starts_and_stops_from_the_header() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "trajectory",
        serde_json::json!([
            {"t": 0.50, "type": "tap", "key": "trajectory-wf-replay"},
            {"t": 1.30, "type": "tap", "key": "trajectory-wf-replay"}
        ]),
        "1.10,1.80",
    );
    assert!(
        tree_has_name(&trees[0], "Stop"),
        "the replay button does not offer to stop: {:?}",
        tree_names(&trees[0])
    );
    assert!(
        !tree_keys(&trees[0])
            .iter()
            .any(|key| key == "trajectory-details"),
        "the details card stayed open during the replay"
    );
    assert!(
        tree_has_name(&trees[1], "Replay"),
        "the replay button did not return to Replay: {:?}",
        tree_names(&trees[1])
    );
}

#[test]
fn the_messages_tab_folds_one_row_and_expands_all() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "trajectory",
        serde_json::json!([
            {"t": 0.20, "type": "tap", "key": "trajectory-tab-next"},
            {"t": 0.35, "type": "tap", "key": "trajectory-tab-next"},
            {"t": 0.55, "type": "tap", "key": "trajectory-tab-messages"},
            {"t": 1.05, "type": "tap", "key": "trajectory-msg-close-1"},
            {"t": 1.60, "type": "tap", "key": "trajectory-msg-fold-1"},
            {"t": 2.15, "type": "tap", "key": "trajectory-msg-expand-all"}
        ]),
        "0.85,1.35,1.95,2.55",
    );
    assert!(
        tree_keys(&trees[0])
            .iter()
            .any(|key| key == "trajectory-msg-open-1"),
        "the messages view did not open its rows: {:?}",
        tree_keys(&trees[0])
    );
    assert!(
        tree_keys(&trees[1])
            .iter()
            .any(|key| key == "trajectory-msg-fold-1"),
        "the folded row is not in the list: {:?}",
        tree_keys(&trees[1])
    );
    assert!(
        !tree_keys(&trees[1])
            .iter()
            .any(|key| key == "trajectory-msg-open-1"),
        "the folded row is still open: {:?}",
        tree_keys(&trees[1])
    );
    assert!(
        tree_keys(&trees[2])
            .iter()
            .any(|key| key == "trajectory-msg-open-1"),
        "the row did not open from its folded line: {:?}",
        tree_keys(&trees[2])
    );
    assert!(
        tree_keys(&trees[3])
            .iter()
            .any(|key| key == "trajectory-msg-open-1"),
        "expand all did not keep the row open: {:?}",
        tree_keys(&trees[3])
    );
}

#[test]
fn a_file_under_the_raw_record_folds_its_body() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "trajectory",
        serde_json::json!([
            {"t": 0.20, "type": "tap", "key": "trajectory-tab-next"},
            {"t": 0.45, "type": "tap", "key": "trajectory-tab-raw"},
            {"t": 0.95, "type": "tap", "key": "trajectory-file-toggle-0"},
            {"t": 1.50, "type": "tap", "key": "trajectory-file-toggle-0"}
        ]),
        "0.80,1.30,1.90",
    );
    assert!(
        tree_keys(&trees[0])
            .iter()
            .any(|key| key == "trajectory-file-body-0"),
        "the file body is not drawn: {:?}",
        tree_keys(&trees[0])
    );
    assert!(
        tree_has_name(&trees[0], "Release 1.4"),
        "the file body does not show its text: {:?}",
        tree_names(&trees[0])
    );
    assert!(
        !tree_keys(&trees[1])
            .iter()
            .any(|key| key == "trajectory-file-body-0"),
        "the folded file still shows its body: {:?}",
        tree_keys(&trees[1])
    );
    assert!(
        tree_keys(&trees[2])
            .iter()
            .any(|key| key == "trajectory-file-body-0"),
        "the file did not reopen: {:?}",
        tree_keys(&trees[2])
    );
}

#[test]
fn the_onboarding_wizard_walks_from_a_chosen_model_to_web_search() {
    let dir = std::env::temp_dir().join(format!("raven-rune-onboard-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the onboard directory");
    let tree = dir.join("tree.json");
    let script = dir.join("onboard.json");
    std::fs::write(
        &script,
        concat!(
            r#"{"events": ["#,
            r#"{"t": 0.20, "type": "tap", "key": "onboard-next"},"#,
            r#"{"t": 0.80, "type": "tap", "key": "onboard-back"},"#,
            r#"{"t": 1.40, "type": "tap", "key": "onboard-lang-button"},"#,
            r#"{"t": 1.90, "type": "tap", "key": "onboard-lang-zh"},"#,
            r#"{"t": 2.40, "type": "tap", "key": "onboard-next"},"#,
            r#"{"t": 2.80, "type": "tap", "key": "onboard-finish"}"#,
            r#"]}"#,
        ),
    )
    .expect("write the onboard script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "onboard".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.50,1.10,1.70,2.20,3.10,3.45".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted onboard run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let search = read(0);
    let keys = tree_keys(&search);
    for key in [
        "onboard-page",
        "onboard-back",
        "onboard-finish",
        "onboard-search-vendor",
        "onboard-fetch-vendor",
        "onboard-fetch-key",
        "onboard-search-clear",
        "onboard-search-key",
        "onboard-search-save",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the search step has no {key}: {keys:?}"
        );
    }
    assert!(
        tree_has_name(&search, "Update"),
        "the search step does not say the key is saved: {:?}",
        tree_names(&search)
    );
    assert!(
        tree_has_name(&search, "Start chatting"),
        "the search step does not offer to finish: {:?}",
        tree_names(&search)
    );
    let model = read(1);
    let warnings = model["warnings"].to_string();
    assert!(!warnings.contains("chat-params-toggle"), "{warnings}");
    assert!(!warnings.contains("role-connect-"), "{warnings}");
    let keys = tree_keys(&model);
    for key in ["onboard-page", "provider-acme", "onboard-next"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the model step has no {key}: {keys:?}"
        );
    }
    assert!(
        keys.iter().any(|key| key == "onboard-step-0-current"),
        "the model step does not say it can continue: {:?}",
        tree_names(&model)
    );
    assert!(!keys.iter().any(|found| found == "onboard-back"));
    let menu = read(2);
    let keys = tree_keys(&menu);
    for key in ["onboard-lang-en", "onboard-lang-zh"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the language menu has no {key}: {keys:?}"
        );
    }
    let closed_menu = read(3);
    assert!(
        !tree_keys(&closed_menu)
            .iter()
            .any(|found| found == "onboard-lang-zh"),
        "picking a language puts the menu away"
    );
    assert!(
        tree_keys(&closed_menu)
            .iter()
            .any(|found| found == "onboard-page")
    );
    let fading = read(4);
    let keys = tree_keys(&fading);
    assert!(
        keys.iter().any(|found| found == "onboard-page"),
        "the wizard stays mounted while its close fades: {keys:?}"
    );
    let opacity = element_opacity(&fading, "onboard-page").expect("the onboarding page opacity");
    assert!(
        (0.2..0.8).contains(&opacity),
        "the closing wizard fades at half-way: {opacity}"
    );
    let closed = read(5);
    let keys = tree_keys(&closed);
    assert!(
        keys.iter().any(|found| found == "raven-window")
            && !keys.iter().any(|found| found == "onboard-page"),
        "closing the wizard returns to the window: {keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_browser_scene_shows_its_page_and_controls() {
    let dir = std::env::temp_dir().join(format!("raven-rune-browser-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the browser directory");
    let tree = dir.join("tree.json");
    let script = dir.join("browser.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.90, "type": "tap", "key": "ws-close"}]}"#,
    )
    .expect("write the browser script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "browser".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.60,1.30".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted browser run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let open = read(0);
    let keys = tree_keys(&open);
    for key in ["browser-favicon-0", "browser-favicon-1"] {
        let [_, _, w, h] = element_rect(&open, key).expect("the shared favicon is drawn");
        assert_eq!([w, h], [13.0, 13.0]);
        assert!(!keys.iter().any(|k| k == key));
    }
    for key in [
        "browser-page",
        "browser-body",
        "browser-tabs",
        "browser-stage",
        "browser-bar",
        "browser-url",
        "browser-url-box",
        "browser-back",
        "browser-forward",
        "browser-reload",
        "browser-new-tab",
        "browser-pop-out",
        "browser-close-surface",
        "browser-tab-0-activate",
        "browser-tab-1-activate",
        "browser-tab-0-close",
        "browser-tab-1-close",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the browser page has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|key| {
            key == "browser-pages" || key.starts_with("browser-ref-") || key == "browser-open-url"
        }),
        "the live browser page keeps only the web client's controls: {keys:?}"
    );
    assert_eq!(
        tree_value(&open, "browser-url").as_deref(),
        Some("https://raven.evermind.ai/docs/checks")
    );
    for said in [
        "Release checks - Raven",
        "Raven docs",
        "Back",
        "Forward",
        "Reload",
        "Open in a real window",
        "Close the browser",
    ] {
        assert!(
            tree_has_name(&open, said),
            "the browser page does not show {said:?}: {:?}",
            tree_names(&open)
        );
    }
    let closed = read(1);
    let keys = tree_keys(&closed);
    assert!(
        keys.iter().any(|found| found == "raven-window")
            && !keys.iter().any(|found| found == "browser-page"),
        "closing the browser page returns to the window: {keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_running_dag_scene_offers_interrupt_and_labels_its_nodes() {
    let frames = run_scene_script(
        "dag",
        "[]",
        "0.8",
        &[&[
            "task-stop-3",
            "task-canvas-3",
            "task-step-3-read_notes",
            "task-step-3-compare",
            "task-step-3-summarize",
        ]],
        &[&["dag-page", "dag-runs"]],
    );
    assert_eq!(frames[0]["warnings"], serde_json::json!([]));
    let mut bottom = 0.;
    for key in [
        "task-step-3-read_notes",
        "task-step-3-compare",
        "task-step-3-summarize",
    ] {
        let [_, y, _, h] = a11y_bounds(&frames[0], key).unwrap();
        assert!(y >= bottom && h > 0.);
        bottom = y + h;
    }
}

#[test]
fn dag_details_scroll_under_a_fixed_header_in_the_smallest_window() {
    let dir = std::env::temp_dir().join(format!("raven-rune-dag-scroll-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let script = dir.join("scroll.json");
    std::fs::write(
        &script,
        r#"{"events": [
        {"t": 0.30, "type": "tap", "key": "task-step-3-read_notes"},
        {"t": 0.90, "type": "wheel", "key": "task-record-3", "dy": -4000},
        {"t": 1.50, "type": "tap", "key": "task-back-3"}
    ]}"#,
    )
    .unwrap();
    let spec = raven_rune::headless_spec();
    let mut state = (spec.init)();
    let (_, scene) = spec.scenes.iter().find(|(name, _)| *name == "dag").unwrap();
    scene(&mut state);
    state.dag_node.as_mut().unwrap().output = Some("Long output line.\n".repeat(60));
    state.dag_snapshot.as_mut().unwrap().task_summary = Some("Long run title ".repeat(40));
    spec.with_state(state)
        .args([
            "--size".to_owned(),
            "700x510".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.20,0.80,1.40,1.90".to_owned(),
            "--tree".to_owned(),
            dir.join("tree.json").to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the small DAG window must render");
    let read = |i: usize| -> serde_json::Value {
        serde_json::from_slice(&std::fs::read(dir.join(format!("tree.{i}.json"))).unwrap()).unwrap()
    };
    let (start, opened, scrolled, closed) = (read(0), read(1), read(2), read(3));
    assert!(element_rect(&start, "task-canvas-3").is_some());
    assert!(element_rect(&opened, "task-canvas-3").is_none());
    let header = element_rect(&opened, "task-back-3").unwrap();
    assert_eq!(Some(header), element_rect(&scrolled, "task-back-3"));
    assert!(
        element_rect(&scrolled, "task-message-3-0").unwrap()[1]
            < element_rect(&opened, "task-message-3-0").unwrap()[1]
    );
    assert!(element_rect(&closed, "task-record-3").is_none());
    assert!(element_rect(&closed, "task-canvas-3").is_some());
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn desk_palette_glides_back_only_when_released_near_its_anchor() {
    let frames = scene_snapshots(
        raven_rune::headless_spec(),
        "desk",
        serde_json::json!([
            {"t":0.20, "type":"drag", "x":672, "y":72, "dx":-30, "dy":-8, "dur":0.25},
            {"t":0.95, "type":"drag", "x":672, "y":72, "dx":-48, "dy":-8, "dur":0.25}
        ]),
        "0.10,0.44,0.50,0.56,0.80,1.60",
    );
    let x = |i: usize| element_rect(&frames[i], "desk-palette").unwrap()[0];
    assert!(x(1) < x(2) && x(2) < x(3) && x(3) < x(0));
    assert!((x(4) - x(0)).abs() < 0.1);
    assert!((x(5) - x(0) + 48.0).abs() < 0.1);
}

#[test]
fn desk_drag_changes_orientation_and_resizes_the_new_columns() {
    let frames = scene_snapshots(
        raven_rune::headless_spec(),
        "desk",
        serde_json::json!([
            {"t":0.20, "type":"drag", "key":"desk-pane-1-drag", "dx":-250, "dy":0},
            {"t":0.85, "type":"drag", "key":"desk-divider-0", "dx":40, "dy":0}
        ]),
        "0.10,0.70,1.30",
    );
    let pane = |i: usize, key: &str| element_rect(&frames[i], key).unwrap();
    let first = "desk-pane-1";
    let second = "desk-pane-2";
    assert!(pane(0, first)[1] < pane(0, second)[1]);
    assert!(pane(1, first)[0] < pane(1, second)[0]);
    assert!(pane(2, first)[2] > pane(1, first)[2] + 30.0);
    assert!((pane(2, second)[0] - pane(2, first)[0] - pane(2, first)[2] - 6.0).abs() < 1.1);
}

#[test]
fn the_desk_scene_lists_deliverables_and_opens_a_change() {
    let dir = std::env::temp_dir().join(format!("raven-rune-desk-scene-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the desk scene directory");
    let tree = dir.join("tree.json");
    let script = dir.join("desk.json");
    std::fs::write(
        &script,
        concat!(
            r#"{"events": ["#,
            r#"{"t": 0.60, "type": "tap", "key": "desk-tab-tasks"},"#,
            r#"{"t": 1.10, "type": "tap", "key": "desk-tab-changes"},"#,
            r#"{"t": 1.60, "type": "tap", "key": "desk-change-/work/raven/main.rs"}"#,
            r#"]}"#,
        ),
    )
    .expect("write the desk script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "desk".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.35,0.95,1.45,2.05".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted desk run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the tree is valid JSON")
    };
    let open = read(0);
    let keys = tree_keys(&open);
    for key in [
        "desk-palette",
        "desk-panes",
        "desk-tab-deliverables",
        "desk-tab-tasks",
        "desk-tab-changes",
        "desk-list",
        "desk-deliverable-/tmp/demo/release-notes.md",
        "desk-pane-1",
        "desk-pane-2",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the open desk has no {key}: {keys:?}"
        );
    }
    let [left, _, width, _] = element_rect(&open, "desk-palette").unwrap();
    for key in [
        "desk-tab-deliverables",
        "desk-tab-tasks",
        "desk-tab-changes",
    ] {
        let [x, _, w, _] = element_rect(&open, key).unwrap();
        assert!(
            x >= left && x + w <= left + width,
            "{key} extends beyond the palette"
        );
    }
    for said in ["Deliverables", "Tasks", "Diff"] {
        assert!(
            tree_has_name(&open, said),
            "the desk names its {said} tab: {:?}",
            tree_names(&open)
        );
    }
    assert!(
        tree_names(&open)
            .iter()
            .filter(|name| matches!(name.as_str(), "1" | "2"))
            .count()
            >= 2,
        "the desk marks the unseen change on its tab: {:?}",
        tree_names(&open)
    );
    assert!(
        tree_has_name(&open, "Release notes"),
        "the desk lists its deliverable: {:?}",
        tree_names(&open)
    );
    let tasks = read(1);
    let keys = tree_keys(&tasks);
    assert!(tree_has_name(&tasks, "DAG 2/4"));
    for key in [
        "desk-task-demo:checks-g1",
        "desk-tasks-loose",
        "desk-task-board",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the desk's tasks tab has no {key}: {keys:?}"
        );
    }
    let changes = read(2);
    assert!(tree_has_name(&changes, "Task changes"));
    assert!(
        tree_keys(&changes)
            .iter()
            .any(|key| key == "desk-change-task:dag:run-1:read-notes:notes.md")
    );
    assert!(
        tree_keys(&changes)
            .iter()
            .any(|found| found == "desk-change-/work/raven/main.rs"),
        "the desk's changes tab lists the change: {:?}",
        tree_keys(&changes)
    );
    let change = read(3);
    let keys = tree_keys(&change);
    assert!(!keys.iter().any(|key| key == "desk-palette"));
    assert!(
        !keys
            .iter()
            .any(|key| key == "desk-change-/work/raven/main.rs")
    );
    assert!(
        tree_name(&change, "desk-toggle")
            .unwrap()
            .starts_with("Workspace")
    );
    for key in ["desk-pane-3", "desk-pane-3-change-file", "diff-rows"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the change pane has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn trajectory_files_translate_unavailable_items_and_only_retry_real_failures() {
    fn files(state: &mut raven_rune::app::State) {
        state.demo();
        state.language = "zh".into();
        state.open_trajectory();
        state.trajectory_tabs.insert("entry-1".into(), "raw".into());
        state.trajectory_file_bodies.remove(&0);
        state.trajectory_file_faults.insert(0, "EIO".into());
        state.trajectory_file_bodies.insert(
            1,
            serde_json::json!({
                "kind": "none", "reason": "artifact_missing", "availability": "missing"
            }),
        );
    }

    let mut spec = raven_rune::headless_spec();
    spec.scenes = &[("trajectory-files-zh", files)];
    let trees = scene_snapshots(
        spec,
        "trajectory-files-zh",
        serde_json::json!([
            {"t": 0.25, "type": "wheel", "key": "trajectory-blocks", "dy": -250},
            {"t": 0.80, "type": "tap", "key": "trajectory-file-retry-0"}
        ]),
        "0.65,1.05",
    );
    let fault =
        raven_rune::i18n::shared_fill("gui.trajectory.details.failed", &[("detail", "EIO")]);
    let retry = raven_rune::i18n::shared("gui.trajectory.details.retry").unwrap();
    let missing = raven_rune::i18n::shared("gui.trajectory.reason.artifact_missing").unwrap();
    raven_rune::i18n::set_language("en");
    for text in [fault, retry, missing] {
        assert!(
            !text.is_ascii() && tree_has_name(&trees[0], &text),
            "{text:?}"
        );
    }
    assert!(!tree_has_name(&trees[0], "artifact_missing"));
    assert!(
        !tree_keys(&trees[0])
            .iter()
            .any(|k| k == "trajectory-file-retry-1")
    );
    assert!(
        !tree_keys(&trees[1])
            .iter()
            .any(|k| k == "trajectory-file-retry-0")
    );
    assert!(!tree_has_name(&trees[1], "EIO"));
}

#[test]
fn the_trajectory_scene_draws_every_renderer_and_a_loaded_page() {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-trajectory-scene-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the trajectory scene directory");
    let tree = dir.join("tree.json");
    let script = dir.join("trajectory.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.30, "type": "tap", "key": "trajectory-tab-candidates"},
            {"t": 0.75, "type": "tap", "key": "trajectory-tab-hits"},
            {"t": 1.05, "type": "tap", "key": "trajectory-tab-next"},
            {"t": 1.40, "type": "tap", "key": "trajectory-tab-model"},
            {"t": 1.80, "type": "tap", "key": "trajectory-tab-usage"},
            {"t": 2.20, "type": "tap", "key": "trajectory-tab-timing"},
            {"t": 2.60, "type": "tap", "key": "trajectory-tab-relations"},
            {"t": 3.00, "type": "tap", "key": "trajectory-tab-raw"},
            {"t": 3.25, "type": "tap", "key": "trajectory-tab-next"},
            {"t": 3.50, "type": "tap", "key": "trajectory-tab-messages"}
        ]}"#,
    )
    .expect("write the trajectory script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "trajectory".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.55,1.00,1.55,1.95,2.35,2.75,3.15,3.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the trajectory scene run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .expect("read the trajectory scene tree");
        serde_json::from_str(&raw).expect("the trajectory tree is valid JSON")
    };
    let items = read(0);
    let keys = tree_keys(&items);
    for key in [
        "trajectory-page",
        "trajectory-wf",
        "trajectory-details",
        "trajectory-tab-candidates",
        "trajectory-block-body-candidates",
        "trajectory-item-0",
        "trajectory-item-1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the items view has no {key}: {keys:?}"
        );
    }
    for said in ["release checks", "session tests"] {
        assert!(
            tree_has_name(&items, said),
            "the items view does not show {said:?}: {:?}",
            tree_names(&items)
        );
    }
    let refs = read(1);
    let keys = tree_keys(&refs);
    for key in [
        "trajectory-block-body-hits",
        "trajectory-ref-0",
        "trajectory-ref-1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the references view has no {key}: {keys:?}"
        );
    }
    for said in ["notes", "/work/raven/notes.md", "page"] {
        assert!(
            tree_has_name(&refs, said),
            "the references view does not show {said:?}: {:?}",
            tree_names(&refs)
        );
    }
    let accessibility = refs
        .get("accessibility")
        .expect("the tree carries accessibility nodes");
    assert!(a11y_node(accessibility, "trajectory-ref-0").is_some());
    assert!(a11y_node(accessibility, "trajectory-ref-1").is_some());
    for (index, said) in [
        (2, "Derived"),
        (3, "450 (Reasoning 50)"),
        (4, "12000 ms (12s)"),
        (5, "missing-entry"),
        (6, "Release 1.4"),
        (7, "role: user"),
    ] {
        let tree = read(index);
        assert!(
            tree_has_name(&tree, said),
            "the trajectory scene at step {index} does not show {said:?}: {:?}",
            tree_names(&tree)
        );
    }
    let messages = read(7);
    let keys = tree_keys(&messages);
    for key in [
        "trajectory-msgs-view",
        "trajectory-msg-open-0",
        "trajectory-msg-0",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the messages view has no {key}: {keys:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_phone_keeps_the_conversation_and_navigation_inside_the_window() {
    let dir = std::env::temp_dir().join(format!("raven-rune-phone-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the phone directory");
    let tree = dir.join("tree.json");
    let script = dir.join("phone.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "phone-tab-memory"},
            {"t": 0.70, "type": "tap", "key": "phone-tab-chat"},
            {"t": 1.30, "type": "tap", "key": "phone-nav-open"},
            {"t": 1.90, "type": "tap", "key": "session-demo:docs"},
            {"t": 2.50, "type": "tap", "key": "phone-tab-tasks"},
            {"t": 3.10, "type": "tap", "key": "phone-tab-chat"},
            {"t": 3.80, "type": "tap", "key": "phone-nav-open"}
        ]}"#,
    )
    .expect("write the phone script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--size".to_owned(),
            "390x844".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.55,1.15,1.75,2.35,2.95,3.55,4.25".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted phone run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .expect("read the phone tree");
        serde_json::from_str(&raw).expect("the phone tree is valid JSON")
    };
    let memory = read(0);
    let keys = tree_keys(&memory);
    for key in [
        "memory-page",
        "phone-tabs",
        "phone-tab-chat",
        "phone-tab-memory",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the memory page has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "session-rail"),
        "the rail still stands beside the phone page: {keys:?}"
    );
    let accessibility = memory
        .get("accessibility")
        .expect("the memory tree carries accessibility nodes");
    let current = a11y_node(accessibility, "phone-tab-memory").expect("the memory tab is named");
    assert_eq!(
        current.get("current").and_then(serde_json::Value::as_str),
        Some("page"),
        "the memory tab is marked current"
    );

    let chat = read(1);
    let keys = tree_keys(&chat);
    for key in [
        "raven-window",
        "conversation",
        "send",
        "phone-tabs",
        "phone-tab-chat",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the conversation has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "memory-page"),
        "the memory page stayed after the chat tab: {keys:?}"
    );
    assert!(
        !keys.iter().any(|found| found == "session-rail"),
        "the rail stands beside the phone conversation: {keys:?}"
    );
    assert_eq!(
        tree_name(&chat, "session-title").as_deref(),
        Some("Review the release checks"),
        "the chat tab lost the open conversation"
    );
    let send = element_rect(&chat, "send").expect("the send button is laid out");
    assert!(
        send[0] >= 0.0 && send[0] + send[2] <= 390.0,
        "the send button leaves the phone width: {send:?}"
    );
    let conversation = element_rect(&chat, "conversation").expect("the transcript is laid out");
    assert!(
        conversation[2] >= 340.0,
        "the transcript is squeezed on the phone: {conversation:?}"
    );
    let tabs = element_rect(&chat, "phone-tabs").expect("the tab bar is laid out");
    assert!(
        send[1] + send[3] <= tabs[1] + 0.5,
        "the send button stands under the tab bar: send {send:?}, tabs {tabs:?}"
    );

    let drawer = read(2);
    let keys = tree_keys(&drawer);
    for key in [
        "phone-nav-drawer",
        "session-rail",
        "phone-nav-close",
        "session-demo:docs",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the drawer has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "phone-tabs"),
        "the tab bar stays behind the drawer: {keys:?}"
    );
    let scrim = element_rect(&drawer, "phone-nav-scrim").expect("the scrim is laid out");
    assert!(
        scrim[2] >= 390.0 && scrim[3] >= 844.0,
        "the scrim does not cover the window: {scrim:?}"
    );
    let rail = element_rect(&drawer, "session-rail").expect("the drawer rail is laid out");
    assert!(
        rail[0].abs() < 0.5 && rail[2] <= 390.0 * 0.86 + 0.5,
        "the drawer covers the phone: {rail:?}"
    );

    let switched = read(3);
    let keys = tree_keys(&switched);
    assert!(!keys.iter().any(|key| key == "session-title"));
    for key in [
        "raven-window",
        "conversation",
        "send",
        "phone-tabs",
        "title-fresh",
        "welcome-flock",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the switched conversation has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "phone-nav-drawer"),
        "the drawer stayed after a session was chosen: {keys:?}"
    );

    let tasks = read(4);
    let keys = tree_keys(&tasks);
    for key in ["tasks-page", "phone-tabs", "phone-tab-tasks"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the tasks page has no {key}: {keys:?}"
        );
    }
    let tabs = element_rect(&tasks, "phone-tabs").expect("the tab bar stands over a page");
    assert!(
        tabs[0] >= 0.0 && tabs[0] + tabs[2] <= 390.0,
        "the tab bar leaves the phone width: {tabs:?}"
    );

    let back = read(5);
    let keys = tree_keys(&back);
    assert!(!keys.iter().any(|key| key == "session-title"));
    for key in [
        "raven-window",
        "conversation",
        "send",
        "phone-tabs",
        "title-fresh",
        "welcome-flock",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the conversation after the pages has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "tasks-page"),
        "the tasks page stayed after the chat tab: {keys:?}"
    );
    let reopened = read(6);
    let current = a11y_node(&reopened["accessibility"], "session-demo:docs")
        .expect("the chosen conversation is in the drawer");
    assert_eq!(current["name"], "Outline the setup guide");
    assert_eq!(
        current["current"], "true",
        "the tasks round trip lost the selected conversation"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_phone_memory_page_fits_its_rows_and_detail() {
    let dir = std::env::temp_dir().join(format!("raven-rune-memory-phone-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the phone memory directory");
    let tree = dir.join("tree.json");
    let script = dir.join("memory-phone.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "phone-tab-memory"},
            {"t": 0.70, "type": "tap", "key": "memory-back"},
            {"t": 1.30, "type": "tap", "key": "memory-ac-1"}
        ]}"#,
    )
    .expect("write the phone memory script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "memory-store".to_owned(),
            "--size".to_owned(),
            "390x844".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.55,1.15,1.75".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted phone memory run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the phone memory tree is valid JSON")
    };
    let inside = |outer: [f64; 4], inner: [f64; 4]| {
        inner[0] >= outer[0] - 0.5
            && inner[1] >= outer[1] - 0.5
            && inner[0] + inner[2] <= outer[0] + outer[2] + 0.5
            && inner[1] + inner[3] <= outer[1] + outer[3] + 0.5
    };
    let detail = read(0);
    let keys = tree_keys(&detail);
    for key in [
        "memory-page",
        "memory-hero",
        "memory-detail-pane",
        "memory-detail",
        "memory-back",
        "memory-close",
        "phone-tabs",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the phone memory detail has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "memory-side"),
        "the phone detail stands in place of the list: {keys:?}"
    );
    let page = element_rect(&detail, "memory-page").expect("the memory page is laid out");
    let window = [0.0, 0.0, 390.0, 844.0];
    assert!(
        inside(window, page),
        "the memory page leaves the phone: {page:?}"
    );
    let close = element_rect(&detail, "memory-close").expect("the close button is laid out");
    assert!(
        inside(window, close),
        "the close button leaves the phone: {close:?}"
    );
    let hero = element_rect(&detail, "memory-hero").expect("the hero is laid out");
    assert!(inside(page, hero), "the hero leaves the page: {hero:?}");
    let back = element_rect(&detail, "memory-back").expect("the back button is laid out");
    let detail_pane =
        element_rect(&detail, "memory-detail-pane").expect("the detail pane is laid out");
    assert!(
        inside(window, back),
        "the back button leaves the phone: {back:?}"
    );
    assert!(
        inside(page, detail_pane),
        "the detail pane leaves the page: {detail_pane:?}"
    );
    assert!(
        tree_has_name(&detail, "Shipped the release checks"),
        "the phone detail shows its memory: {:?}",
        tree_names(&detail)
    );

    let list = read(1);
    let keys = tree_keys(&list);
    for key in [
        "memory-page",
        "memory-hero",
        "memory-side",
        "memory-list",
        "memory-search",
        "memory-ep-1",
        "memory-ac-1",
        "memory-close",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the phone memory list has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "memory-detail-pane"),
        "the phone list hides the detail: {keys:?}"
    );
    let page = element_rect(&list, "memory-page").expect("the list page is laid out");
    let hero = element_rect(&list, "memory-hero").expect("the list hero is laid out");
    let side = element_rect(&list, "memory-side").expect("the list column is laid out");
    let search = element_rect(&list, "memory-search").expect("the search field is laid out");
    assert!(
        inside(window, page),
        "the list page leaves the phone: {page:?}"
    );
    assert!(
        inside(page, hero),
        "the list hero leaves the page: {hero:?}"
    );
    assert!(
        inside(page, side),
        "the list column leaves the page: {side:?}"
    );
    assert!(side[2] >= 330.0, "the list column is squeezed: {side:?}");
    assert!(
        inside(side, search),
        "the search leaves the list: {search:?}"
    );
    let tabs = element_rect(&list, "phone-tabs").expect("the tab bar is laid out");
    assert!(
        page[1] + page[3] <= tabs[1] + 0.5,
        "the memory page stands under the tab bar: page {page:?}, tabs {tabs:?}"
    );

    let opened = read(2);
    let keys = tree_keys(&opened);
    for key in ["memory-detail-pane", "memory-back", "memory-detail"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the selected phone memory has no {key}: {keys:?}"
        );
    }
    assert!(
        tree_has_name(&opened, "Cut the release"),
        "the phone detail opens the picked memory: {:?}",
        tree_names(&opened)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_landscape_memory_page_fits_the_window() {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-memory-landscape-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the landscape memory directory");
    let tree = dir.join("tree.json");
    let script = dir.join("memory-landscape.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "wheel", "key": "session-rail", "dy": -900},
            {"t": 0.50, "type": "tap", "key": "memory"}
        ]}"#,
    )
    .expect("write the memory landscape script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "memory-store".to_owned(),
            "--size".to_owned(),
            "844x390".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted landscape memory run must finish");
    let raw = std::fs::read_to_string(&tree).expect("read the landscape memory tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the landscape memory tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "memory-page",
        "memory-hero",
        "memory-side",
        "memory-detail",
        "memory-search",
        "memory-close",
        "memory-ep-1",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the landscape memory page has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "phone-tabs"),
        "the tab bar stands in the landscape memory page: {keys:?}"
    );
    let inside = |outer: [f64; 4], inner: [f64; 4]| {
        inner[0] >= outer[0] - 0.5
            && inner[1] >= outer[1] - 0.5
            && inner[0] + inner[2] <= outer[0] + outer[2] + 0.5
            && inner[1] + inner[3] <= outer[1] + outer[3] + 0.5
    };
    let window = [0.0, 0.0, 844.0, 390.0];
    let page = element_rect(&tree, "memory-page").expect("the memory page is laid out");
    assert!(
        inside(window, page),
        "the memory page leaves the window: {page:?}"
    );
    let close = element_rect(&tree, "memory-close").expect("the close button is laid out");
    assert!(
        inside(window, close),
        "the close button leaves the window: {close:?}"
    );
    let hero = element_rect(&tree, "memory-hero").expect("the hero is laid out");
    assert!(inside(page, hero), "the hero leaves the page: {hero:?}");
    assert!(
        hero[3] <= 132.5,
        "the short window keeps a small hero: {hero:?}"
    );
    let side = element_rect(&tree, "memory-side").expect("the list column is laid out");
    let detail = element_rect(&tree, "memory-detail").expect("the detail is laid out");
    let search = element_rect(&tree, "memory-search").expect("the search field is laid out");
    let pane = element_rect(&tree, "memory-pane").expect("the two-pane frame is laid out");
    let main = element_rect(&tree, "memory-main").expect("the reading pane is laid out");
    assert!(
        inside(page, side),
        "the list column leaves the page: {side:?}"
    );
    assert!(
        side[3] <= 390.0 * 0.38 + 0.5,
        "the stacked list is taller than 38vh: {side:?}"
    );
    assert!(
        side[2] >= pane[2] - 2.5,
        "the stacked list spans the frame: side {side:?}, pane {pane:?}"
    );
    assert!(
        pane[3] >= 279.5,
        "the two-pane frame keeps its 280px floor: {pane:?}"
    );
    assert!(
        inside(pane, main),
        "the reading pane leaves the frame: main {main:?}, pane {pane:?}"
    );
    assert!(
        side[1] + side[3] <= main[1] + 0.5,
        "the list stands above the reading pane: side {side:?}, main {main:?}"
    );
    assert!(
        detail[0] >= main[0] + 15.5,
        "the stacked reading pane keeps its 16px inset: {detail:?}"
    );
    assert!(
        detail[1] >= main[1] + 13.5,
        "the stacked reading pane keeps its 14px inset: {detail:?}"
    );
    assert!(
        inside(side, search),
        "the search leaves the list: {search:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_phone_landscape_fits_the_shell_and_the_composer() {
    let dir = std::env::temp_dir().join(format!("raven-rune-landscape-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the landscape directory");
    let tree = dir.join("tree.json");
    let script = dir.join("scroll.json");
    std::fs::write(
        &script,
        r#"{"events":[{"t":0.30,"type":"wheel","key":"session-rail","dy":-900}]}"#,
    )
    .expect("write the landscape scroll script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--size".to_owned(),
            "844x390".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.20,0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the landscape run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the landscape tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the landscape tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "raven-window",
        "session-rail",
        "conversation",
        "composer",
        "send",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the landscape window has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "phone-tabs"),
        "the tab bar stands in the landscape desktop shell: {keys:?}"
    );
    let list = element_rect(&tree, "session-list").expect("the rail has a session list");
    assert!(
        list[3] >= 38.0 && list[1] + 38.0 <= 390.0,
        "no room for a session: {list:?}"
    );
    let bottom: serde_json::Value =
        serde_json::from_slice(&std::fs::read(dir.join("tree.1.json")).unwrap()).unwrap();
    let settings = element_rect(&bottom, "settings").expect("the rail has a settings button");
    assert!(
        settings[1] >= 0.0 && settings[1] + settings[3] <= 390.0,
        "the last navigation button is unreachable: {settings:?}"
    );
    let send = element_rect(&tree, "send").expect("the send button is laid out");
    assert!(
        send[0] >= 0.0 && send[0] + send[2] <= 844.0 && send[1] + send[3] <= 390.0,
        "the send button leaves the landscape window: {send:?}"
    );
    let conversation = element_rect(&tree, "conversation").expect("the transcript is laid out");
    assert!(
        conversation[2] >= 400.0,
        "the transcript is squeezed in the landscape window: {conversation:?}"
    );
    for key in [
        "plus-toggle",
        "knowledge-toggle",
        "permission-chip",
        "model-chip",
        "send",
    ] {
        let control = element_rect(&tree, key)
            .unwrap_or_else(|| panic!("the landscape composer has no {key}"));
        assert!(
            control[0] >= 0.0 && control[0] + control[2] <= 844.0,
            "the landscape composer's {key} leaves the window: {control:?}"
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_desktop_keeps_its_rail_and_has_no_phone_tab_bar() {
    let dir = std::env::temp_dir().join(format!("raven-rune-desktop-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the desktop directory");
    let tree = dir.join("tree.json");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--size".to_owned(),
            "1060x730".to_owned(),
            "--at".to_owned(),
            "0.20".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the desktop run must finish");
    let raw = std::fs::read_to_string(&tree).expect("read the desktop tree");
    let tree: serde_json::Value =
        serde_json::from_str(&raw).expect("the desktop tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "raven-window",
        "session-rail",
        "rail-grip",
        "composer",
        "send",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the desktop window has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "phone-tabs"),
        "the phone tab bar stands on the desktop: {keys:?}"
    );
    let rail = element_rect(&tree, "session-rail").expect("the rail is laid out");
    assert!(
        (rail[2] - 264.0).abs() < 0.5,
        "the desktop rail lost its width: {rail:?}"
    );
    let send = element_rect(&tree, "send").expect("the send button is laid out");
    assert!(
        send[0] >= 0.0 && send[0] + send[2] <= 1060.0 && send[1] + send[3] <= 730.0,
        "the desktop send button leaves the window: {send:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_new_conversation_opens_as_a_draft_before_anything_is_created() {
    let dir = std::env::temp_dir().join(format!("raven-rune-draft-start-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the draft start directory");
    let tree = dir.join("tree.json");
    let script = dir.join("draft-start.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "new-session"}, {"t": 0.35, "type": "tap", "key": "new-session-default"}]}"#,
    )
    .expect("write the draft start script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted draft start run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the draft tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the draft tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "composer",
        "model-chip",
        "permission-chip",
        "welcome-flock",
        "welcome-greeting",
        "welcome-member-0",
        "welcome-member-2",
        "welcome-member-4",
        "quick-tasks",
        "quick-gui.brand.compare",
        "quick-gui.brand.prototype",
        "quick-gui.brand.design_page",
        "quick-gui.brand.check",
        "session-demo:checks",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the draft screen has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "session-title"),
        "the fresh header hides its title: {keys:?}"
    );
    assert!(
        !keys.iter().any(|found| found == "workdir-tag"),
        "the fresh header hides its folder tag: {keys:?}"
    );
    assert!(
        !keys.iter().any(|found| found == "new-session-menu"),
        "picking a folder puts the menu away: {keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_fresh_screen_welcomes_and_quick_tasks_append_to_the_draft() {
    let dir = std::env::temp_dir().join(format!("raven-rune-welcome-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the welcome directory");
    let script = dir.join("welcome.json");
    let tree = dir.join("tree.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "new-session"},
            {"t": 0.35, "type": "tap", "key": "new-session-default"},
            {"t": 0.60, "type": "tap", "key": "welcome-member-1"},
            {"t": 1.00, "type": "tap", "key": "quick-gui.brand.compare"}
        ]}"#,
    )
    .expect("write the welcome script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.85,1.35".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted welcome run must finish");
    let first: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read first tree"),
    )
    .expect("first tree is JSON");
    assert!(
        tree_has_name(&first, "Raven-Code") && !tree_has_name(&first, "Hi, I'm Raven-Code"),
        "the chosen member leads the greeting: {:?}",
        tree_names(&first)
    );
    assert!(
        tree_has_name(
            &first,
            "Raven can ask Raven-Code to write, debug and test software."
        ),
        "the greeting describes the chosen member"
    );
    let second: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.1.json")).expect("read second tree"),
    )
    .expect("second tree is JSON");
    assert_eq!(
        tree_value(&second, "composer").as_deref(),
        Some(
            "Compare how three AI assistants handle teamwork. List the strengths and weaknesses of each."
        ),
        "the quick task appends its prompt to the draft"
    );
    let keys = tree_keys(&second);
    assert!(
        keys.iter().any(|found| found == "welcome-flock"),
        "the welcome screen stays up while nothing is sent: {keys:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_live_row_sits_above_the_composer_card() {
    let dir = std::env::temp_dir().join(format!("raven-rune-live-row-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the live row directory");
    let tree = dir.join("tree.json");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "live-row".to_owned(),
            "--tree-at".to_owned(),
            "0.40".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the live row scene must finish");
    let tree: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the live tree"),
    )
    .expect("live tree is JSON");
    let keys = tree_keys(&tree);
    for key in [
        "live-meter",
        "subagent-orbs",
        "composer-area",
        "composer-panel",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the running turn has no {key}: {keys:?}"
        );
    }
    let label = tree_name(&tree, "live-meter").unwrap_or_default();
    assert!(
        label.starts_with("Working \u{b7} "),
        "the live row names the turn and its clock: {label:?}"
    );
    let live = element_rect(&tree, "live-meter").expect("the live row is laid out");
    let feather = element_rect(&tree, "live-feather").expect("the live row has a feather");
    assert!(feather[0] >= live[0] && feather[0] + feather[2] <= live[0] + live[2]);
    for index in 0..3 {
        let piece =
            element_rect(&tree, &format!("live-feather-{index}")).expect("a feather particle");
        for axis in 0..2 {
            assert!(
                piece[axis] >= feather[axis]
                    && piece[axis] + piece[axis + 2] <= feather[axis] + feather[axis + 2],
                "the feather particle {piece:?} escaped its slot {feather:?}"
            );
        }
    }
    let composer = tree["elements"]
        .as_array()
        .unwrap()
        .iter()
        .find(|e| e["key"] == "composer-panel")
        .unwrap();
    assert_eq!(composer["backdropBlur"], 50.0);
    assert_eq!(composer["radius"], 20.0);
    let card = element_rect(&tree, "composer-panel").expect("the composer card is laid out");
    assert!(
        (live[1] + live[3] - card[1]).abs() <= 15.0,
        "the live row rests 14px above the card: live {live:?}, card {card:?}"
    );
    assert!(
        live[2] <= 1112.5 && (live[2] - card[2]).abs() < 1.0,
        "the live row shares the 1112px composer column: {live:?}"
    );
    assert!(
        ((live[0] + live[2] / 2.0) - (card[0] + card[2] / 2.0)).abs() < 1.0,
        "the live row is centred over the composer card: live {live:?}, card {card:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn phone_settings_stack_the_navigation_above_the_content() {
    let dir = scene_directory("phone-settings");
    std::fs::create_dir_all(&dir).unwrap();
    let script = dir.join("events.json");
    let tree = dir.join("tree.json");
    std::fs::write(
        &script,
        r#"{"events":[
        {"t":0.1,"type":"tap","key":"phone-nav-open"},
        {"t":0.6,"type":"tap","key":"settings"}
    ]}"#,
    )
    .unwrap();
    App::new(raven_rune::headless_spec())
        .args(
            [
                "--scene",
                "demo",
                "--size",
                "390x844",
                "--script",
                script.to_str().unwrap(),
                "--at",
                "1.10",
                "--tree",
                tree.to_str().unwrap(),
            ]
            .map(String::from),
        )
        .try_run()
        .unwrap();
    let tree: serde_json::Value = serde_json::from_slice(&std::fs::read(tree).unwrap()).unwrap();
    let shell = element_rect(&tree, "settings-shell").unwrap();
    let nav = element_rect(&tree, "settings-nav").unwrap();
    let body = element_rect(&tree, "settings-body").unwrap();
    assert!((shell[2] - 390.0 * 0.96).abs() < 1.0);
    assert!(nav[1] + nav[3] <= body[1] + 1.0 && nav[3] <= 288.0);
    assert!(body[2] > 350.0 && body[3] > 300.0);
    assert!(!tree["warnings"].to_string().contains("settings-shell"));
    std::fs::remove_dir_all(dir).ok();
}

#[test]
fn general_settings_offer_avatar_style_and_reduce_motion() {
    let dir = std::env::temp_dir().join(format!("raven-rune-general-look-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the general directory");
    let script = dir.join("general.json");
    let tree = dir.join("tree.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "settings"},
            {"t": 0.50, "type": "tap", "key": "avatar-flat"},
            {"t": 0.80, "type": "tap", "key": "motion-toggle"}
        ]}"#,
    )
    .expect("write the general script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "1.10".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted general run must finish");
    let tree: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(dir.join("tree.0.json")).expect("read the general tree"),
    )
    .expect("general tree is JSON");
    let keys = tree_keys(&tree);
    for key in [
        "general-avatar",
        "avatar-material",
        "avatar-flat",
        "general-motion",
        "motion-toggle",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "general settings have no {key}: {keys:?}"
        );
    }
    let checked = |key: &str| {
        tree.get("accessibility")
            .and_then(|accessibility| a11y_node(accessibility, key))
            .and_then(|node| node.get("states"))
            .and_then(serde_json::Value::as_array)
            .is_some_and(|states| {
                states
                    .iter()
                    .filter_map(serde_json::Value::as_str)
                    .any(|state| state == "checked")
            })
    };
    assert!(checked("avatar-flat"), "Flat is selected after the tap");
    assert!(
        checked("motion-toggle"),
        "Reduce motion is switched on after the tap"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_draft_scene_stages_picks_before_the_first_send() {
    let dir = std::env::temp_dir().join(format!("raven-rune-draft-scene-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the draft scene directory");
    let tree = dir.join("tree.json");
    let script = dir.join("draft-scene.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "knowledge-toggle"},
            {"t": 0.30, "type": "tap", "key": "at-folder-row"},
            {"t": 0.50, "type": "tap", "key": "knowledge-menu-back"},
            {"t": 0.70, "type": "tap", "key": "knowledge-bases-row"},
            {"t": 0.90, "type": "tap", "key": "knowledge-menu-back"},
            {"t": 1.10, "type": "tap", "key": "knowledge-toggle"},
            {"t": 1.30, "type": "tap", "key": "model-chip"},
            {"t": 1.60, "type": "tap", "key": "model-acme-acme-chat-2"},
            {"t": 1.80, "type": "tap", "key": "permission-chip"},
            {"t": 2.10, "type": "tap", "key": "permission-tier-full"},
            {"t": 2.30, "type": "tap", "key": "knowledge-toggle"},
            {"t": 2.50, "type": "tap", "key": "knowledge-bases-row"},
            {"t": 2.70, "type": "tap", "key": "knowledge-base-demo"},
            {"t": 2.90, "type": "tap", "key": "knowledge-toggle"},
            {"t": 3.10, "type": "tap", "key": "model-chip"},
            {"t": 3.40, "type": "tap", "key": "tier-high"},
            {"t": 3.60, "type": "tap", "key": "effort-low"}
        ]}"#,
    )
    .expect("write the draft scene script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "draft".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.25,0.45,1.75,2.25,2.85,3.85".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted draft scene run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .expect("read a draft scene tree");
        serde_json::from_str(&raw).expect("the draft scene tree is valid JSON")
    };
    let initial = read(0);
    let initial_keys = tree_keys(&initial);
    for key in [
        "composer",
        "model-chip",
        "permission-chip",
        "welcome-flock",
        "quick-tasks",
        "knowledge-menu",
        "at-folder-row",
        "knowledge-bases-row",
    ] {
        assert!(
            initial_keys.iter().any(|found| found == key),
            "the draft scene has no {key}: {initial_keys:?}"
        );
    }
    assert!(
        !initial_keys.iter().any(|found| found == "session-title"),
        "the fresh header hides its title: {initial_keys:?}"
    );
    assert!(
        !initial_keys.iter().any(|found| found == "workdir-tag"),
        "the fresh header hides its folder tag: {initial_keys:?}"
    );
    assert_eq!(
        tree_name(&initial, "at-folder-row").as_deref(),
        Some("Folder"),
        "the at menu names the folder row"
    );
    let folder = read(1);
    let folder_keys = tree_keys(&folder);
    for key in ["at-folder-default", "at-folder-open", "knowledge-menu-back"] {
        assert!(
            folder_keys.iter().any(|found| found == key),
            "the folder panel has no {key}: {folder_keys:?}"
        );
    }
    let matched = read(2);
    assert_eq!(
        tree_name(&matched, "model-chip").as_deref(),
        Some("acme-chat-2"),
        "the staged model moves the chip"
    );
    assert!(
        !tree_keys(&matched)
            .iter()
            .any(|found| found == "model-picker"),
        "picking a model closes the picker"
    );
    let permitted = read(3);
    assert!(
        tree_name(&permitted, "permission-chip")
            .as_deref()
            .is_some_and(|name| name.contains("Full access")),
        "the staged permission moves the chip: {:?}",
        tree_name(&permitted, "permission-chip")
    );
    let knowledge = read(4);
    let accessibility = knowledge
        .get("accessibility")
        .expect("the tree carries accessibility nodes");
    let base = a11y_node(accessibility, "knowledge-base-demo")
        .expect("the knowledge menu shows the staged base");
    let states: Vec<_> = base
        .get("states")
        .and_then(serde_json::Value::as_array)
        .map(|states| {
            states
                .iter()
                .filter_map(serde_json::Value::as_str)
                .collect()
        })
        .unwrap_or_default();
    assert!(
        states.iter().any(|state| *state == "checked"),
        "the staged base is ticked: {states:?}"
    );
    let staged = read(5);
    let staged_keys = tree_keys(&staged);
    for key in ["model-picker", "tier-high", "effort-low"] {
        assert!(
            staged_keys.iter().any(|found| found == key),
            "the staged model menu has no {key}: {staged_keys:?}"
        );
    }
    let node = |key| a11y_node(&staged["accessibility"], key).unwrap();
    for (group, heading, help, choice) in [
        ("tier-options", "Mode", "tier-help", "tier-high"),
        (
            "effort-options",
            "Reasoning effort",
            "effort-help",
            "effort-low",
        ),
    ] {
        assert_eq!(node(group)["role"], "radio-group");
        assert_eq!(node(group)["name"], heading);
        assert_eq!(
            a11y_node(node(group), choice).unwrap()["role"],
            "radio-button"
        );
        assert!(control_checked(&staged, choice));
        assert_eq!(node(help)["role"], "image");
        assert!(node(help)["name"].as_str().unwrap().len() > 32);
    }
    assert!(!control_checked(&staged, "effort-default"));
    let rect = |key| element_rect(&staged, key).unwrap();
    let picker = rect("model-picker");
    let anchor = rect("model-chip");
    assert!((picker[2] - 340.0).abs() < 0.5);
    assert!((picker[0] + picker[2] - anchor[0] - anchor[2]).abs() < 0.5);
    assert!((anchor[1] - picker[1] - picker[3] - 6.0).abs() < 0.5);
    let group = rect("effort-options");
    assert!((group[2] - 314.0).abs() < 0.5);
    assert!((group[3] - 24.5).abs() < 0.5);
    let first = rect("effort-default");
    let last = rect("effort-high");
    assert!(group[1] >= rect("effort-help")[1] + 16.0);
    assert!((first[0] - group[0] - 2.0).abs() < 0.5);
    assert!((group[0] + group[2] - last[0] - last[2] - 2.0).abs() < 0.5);
    for key in ["effort-low", "effort-high"] {
        assert!((first[2] - rect(key)[2]).abs() < 0.5);
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn effort_choices_wrap_between_words_inside_the_composer_picker() {
    let mut spec = raven_rune::headless_spec();
    spec.scenes = &[("long-effort", |state| {
        state.demo();
        state.effort_options = ["minimal", "low", "medium", "high", "xhigh", "max"]
            .map(String::from)
            .into();
    })];
    let frames = scene_snapshots(
        spec,
        "long-effort",
        serde_json::json!([{"t":0.12,"type":"tap","key":"model-chip"}]),
        "0.10,0.70",
    );
    let rect = |key| element_rect(&frames[1], key).unwrap();
    assert!(a11y_focused(&frames[1], "model-search"));
    assert_eq!(
        element_rect(&frames[0], "model-chip").unwrap(),
        rect("model-chip")
    );
    let group = rect("effort-options");
    assert!(rect("effort-max")[1] > rect("effort-default")[1]);
    for key in [
        "default", "minimal", "low", "medium", "high", "xhigh", "max",
    ] {
        let choice = element_rect(&frames[1], &format!("effort-{key}")).unwrap();
        assert!(choice[0] >= group[0] && choice[0] + choice[2] <= group[0] + group[2]);
        assert!((choice[3] - 20.5).abs() < 0.5);
    }
}

#[test]
fn the_theme_cards_show_the_choice_that_was_made() {
    let dir = std::env::temp_dir().join(format!("raven-rune-theme-cards-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the theme cards directory");
    let tree = dir.join("tree.json");
    let script = dir.join("theme-cards.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "settings"},
            {"t": 0.45, "type": "tap", "key": "theme-dark"},
            {"t": 0.85, "type": "tap", "key": "theme-light"},
            {"t": 1.25, "type": "tap", "key": "theme-system"}
        ]}"#,
    )
    .expect("write the theme cards script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.10,1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted theme cards run must finish");
    let checked = |index: usize, key: &str| -> bool {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .expect("read a theme cards tree");
        let tree: serde_json::Value =
            serde_json::from_str(&raw).expect("the theme cards tree is valid JSON");
        let accessibility = tree
            .get("accessibility")
            .expect("the tree carries accessibility nodes");
        a11y_node(accessibility, key)
            .and_then(|node| node.get("states"))
            .and_then(serde_json::Value::as_array)
            .is_some_and(|states| states.iter().any(|state| state.as_str() == Some("checked")))
    };
    assert!(checked(0, "theme-dark"), "the dark card is selected");
    assert!(!checked(0, "theme-light"), "the light card is not selected");
    assert!(checked(1, "theme-light"), "the light card is selected");
    assert!(checked(2, "theme-system"), "the system card is selected");
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_shortcut_view_and_a_preview_window_are_pages_of_their_own() {
    let dir = std::env::temp_dir().join(format!("raven-rune-web-route-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the web route directory");
    let read = |scene: &str| -> serde_json::Value {
        let tree = dir.join(format!("{scene}.json"));
        App::new(raven_rune::headless_spec())
            .args([
                "--scene".to_owned(),
                scene.to_owned(),
                "--at".to_owned(),
                "0.50".to_owned(),
                "--tree".to_owned(),
                tree.to_string_lossy().into_owned(),
            ])
            .try_run()
            .unwrap_or_else(|err| panic!("the {scene} scene must finish: {err}"));
        let raw =
            std::fs::read_to_string(&tree).unwrap_or_else(|err| panic!("read {scene}: {err}"));
        serde_json::from_str(&raw).expect("the scene tree is valid JSON")
    };
    let connections = read("web-connections");
    let keys = tree_keys(&connections);
    for key in ["extagents-page", "extagents-tabs", "extagents-grid"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the connections shortcut has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "conversation"),
        "the shortcut view is not the conversation: {keys:?}"
    );
    let preview = read("preview-window");
    let keys = tree_keys(&preview);
    for key in [
        "preview-window",
        "workspace-preview",
        "file-markdown-doc",
        "workspace-copy",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the preview window has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys
            .iter()
            .any(|found| found == "session-rail" || found == "conversation"),
        "the preview window draws no conversation chrome: {keys:?}"
    );
    assert!(
        tree_has_name(&preview, "Release notes"),
        "the preview window draws its file: {:?}",
        tree_names(&preview)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_agent_model_picker_filters_across_providers_and_closes_before_the_sheet() {
    let frames = run_scene_script(
        "demo",
        r#"[
            {"t": 0.25, "type": "tap", "key": "agents"},
            {"t": 0.65, "type": "tap", "key": "agent-mira_agent"},
            {"t": 1.05, "type": "tap", "key": "agent-model-toggle"},
            {"t": 1.50, "type": "type", "text": "sonnet"},
            {"t": 1.90, "type": "type", "text": "xyz"},
            {"t": 2.10, "type": "key", "name": "a", "cmd": true},
            {"t": 2.15, "type": "key", "name": "Backspace"},
            {"t": 2.55, "type": "key", "name": "Escape"},
            {"t": 3.00, "type": "key", "name": "Escape"}
        ]"#,
        "1.40,1.85,2.02,2.40,2.90,3.40",
        &[
            &["agent-model-picker-search", "agent-model-gpt-5"],
            &[
                "agent-model-provider-Anthropic",
                "agent-model-claude-sonnet",
            ],
            &["agent-model-provider-OpenAI", "agent-model-empty"],
            &["agent-model-provider-OpenAI", "agent-model-claude-sonnet"],
            &["agent-detail", "agent-model-toggle"],
            &["agents-module"],
        ],
        &[
            &["agent-model-claude-sonnet"],
            &["agent-model-provider-OpenAI", "agent-model-gpt-5"],
            &["agent-model-claude-sonnet", "agent-model-gpt-5"],
            &["agent-model-gpt-5"],
            &["agent-model-picker"],
            &["agent-detail"],
        ],
    );
    assert!(a11y_focused(&frames[4], "agent-model-toggle"));
}

#[test]
fn the_agent_hub_folds_a_preset_family_and_shows_test_remedies() {
    let dir = std::env::temp_dir().join(format!("raven-rune-agent-hub-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the agent hub directory");
    let tree = dir.join("tree.json");
    let script = dir.join("agent-hub.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.45, "type": "tap", "key": "agent-qwen_code"}, {"t": 0.95, "type": "tap", "key": "agent-sheet-close"}, {"t": 1.15, "type": "tap", "key": "agent-family-mirasim-avail"}, {"t": 1.60, "type": "tap", "key": "agent-family-close"}, {"t": 1.80, "type": "tap", "key": "agent-mirasim_claude"}]}"#,
    )
    .expect("write the agent hub script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "agent-hub".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.35,0.80,1.45,2.10".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the agent hub scene run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .expect("read the agent hub tree");
        serde_json::from_str(&raw).expect("the agent hub tree is valid JSON")
    };
    let list = read(0);
    let keys = tree_keys(&list);
    for key in [
        "extagents-page",
        "hub-head",
        "extagents-grid",
        "agent-family-mirasim-avail",
        "agent-mirasim_claude",
        "agent-mirasim_grok",
        "agent-qwen_code",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the agent hub scene has no {key}: {keys:?}"
        );
    }
    for key in [
        "agent-mirasim_codex",
        "agent-mirasim_kimi",
        "agent-family-mirasim-missing",
    ] {
        assert!(
            !keys.iter().any(|found| found == key),
            "the agent hub scene should fold away {key}: {keys:?}"
        );
    }
    assert_eq!(
        keys.iter()
            .filter(|found| found.as_str() == "agent-mirasim_claude")
            .count(),
        1,
        "a connected family member appears once: {keys:?}"
    );
    for said in ["Test failed", "Model unavailable"] {
        assert!(
            tree_has_name(&list, said),
            "the failed card does not show {said:?}: {:?}",
            tree_names(&list)
        );
    }

    let sheet = read(1);
    let sheet_keys = tree_keys(&sheet);
    for key in [
        "agent-detail",
        "agent-sheet-close",
        "agent-note",
        "agent-note-title",
        "agent-note-lead",
        "agent-note-cmd",
        "agent-note-then",
        "agent-note-copy",
        "agent-note-then-copy",
        "agent-note-raw",
        "agent-note-actions",
        "agent-test",
        "agent-hand-raven",
    ] {
        assert!(
            sheet_keys.iter().any(|found| found == key),
            "the failed agent sheet has no {key}: {sheet_keys:?}"
        );
    }
    for said in ["2h ago", "not available", "qwen", "/auth", "Test again"] {
        assert!(
            tree_has_name(&sheet, said),
            "the failed test remedy does not show {said:?}: {:?}",
            tree_names(&sheet)
        );
    }

    let family = read(2);
    let keys = tree_keys(&family);
    for key in [
        "agent-family-detail",
        "agent-family-member-mirasim_codex",
        "agent-family-member-mirasim_kimi",
        "agent-family-member-mirasim_grok",
        "agent-family-connect-mirasim_codex",
        "agent-family-connect-mirasim_kimi",
        "agent-family-connect-mirasim_grok",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the family picker has no {key}: {keys:?}"
        );
    }
    for key in [
        "agent-family-member-mirasim_claude",
        "agent-mirasim_codex",
        "agent-mirasim_kimi",
    ] {
        assert!(
            !keys.iter().any(|found| found == key),
            "the family picker repeats or unfolds {key}: {keys:?}"
        );
    }
    for said in ["Choose an agent to run through Mira"] {
        assert!(
            tree_has_name(&family, said),
            "the family picker does not show {said:?}: {:?}",
            tree_names(&family)
        );
    }

    let passed = read(3);
    let keys = tree_keys(&passed);
    for key in ["agent-detail", "agent-stat", "agent-test"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the connected member sheet has no {key}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|found| found == "agent-family-detail"),
        "the family picker closes on a member: {keys:?}"
    );
    for said in ["Last test passed", "5m ago"] {
        assert!(
            tree_has_name(&passed, said),
            "the connected member does not show {said:?}: {:?}",
            tree_names(&passed)
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn clarify_batch_keeps_picks_text_and_skips_across_navigation() {
    let dir = std::env::temp_dir().join(format!("raven-rune-clarify-batch-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let tree = dir.join("tree.json");
    let script = dir.join("steps.json");
    std::fs::write(
        &script,
        r#"{"events":[
        {"t":0.30, "type":"tap", "key":"clarify-choice-0"},
        {"t":0.70, "type":"tap", "key":"clarify-choice-1"},
        {"t":1.00, "type":"tap", "key":"clarify-answer"},
        {"t":1.20, "type":"type", "text":"BSD"},
        {"t":1.60, "type":"tap", "key":"clarify-back"},
        {"t":2.00, "type":"tap", "key":"clarify-choice-1"},
        {"t":2.40, "type":"tap", "key":"clarify-skip"},
        {"t":2.80, "type":"tap", "key":"clarify-answer"},
        {"t":3.00, "type":"type", "text":"Ship"},
        {"t":3.40, "type":"tap", "key":"clarify-step-0"},
        {"t":3.80, "type":"tap", "key":"clarify-step-2"}
    ]}"#,
    )
    .unwrap();
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "clarify-batch".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.10,1.85,2.25,2.65,3.65,4.10".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .unwrap();
    let read = |index: usize| -> serde_json::Value {
        serde_json::from_slice(&std::fs::read(dir.join(format!("tree.{index}.json"))).unwrap())
            .unwrap()
    };
    let checked = |tree: &serde_json::Value, key: &str| {
        a11y_node(&tree["accessibility"], key).unwrap()["states"]
            .as_array()
            .unwrap()
            .iter()
            .any(|s| s == "checked")
    };
    assert_eq!(
        tree_name(&read(0), "clarify-submit").as_deref(),
        Some("Next")
    );
    assert!(checked(&read(1), "clarify-choice-0"));
    let targets = read(2);
    assert!(checked(&targets, "clarify-choice-1"));
    assert_eq!(
        tree_value(&targets, "clarify-answer").as_deref(),
        Some("BSD")
    );
    let notes = read(3);
    assert_eq!(
        tree_name(&notes, "clarify-submit").as_deref(),
        Some("Submit")
    );
    assert!(
        tree_name(&notes, "clarify-step-1")
            .unwrap()
            .contains("Skipped")
    );
    assert!(checked(&read(4), "clarify-choice-1"));
    assert_eq!(
        tree_value(&read(5), "clarify-answer").as_deref(),
        Some("Ship")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_phone_bar_folds_on_scroll_and_expands_on_tap_or_reverse_scroll() {
    let dir = std::env::temp_dir().join(format!("raven-rune-tab-scroll-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let tree = dir.join("tree.json");
    let script = dir.join("scroll.json");
    std::fs::write(
        &script,
        r#"{"events":[
        {"t":0.10,"type":"wheel","key":"conversation","dy":550},
        {"t":0.65,"type":"wheel","key":"conversation","dy":-180},
        {"t":1.25,"type":"tap","key":"phone-tab-chat"},
        {"t":1.85,"type":"wheel","key":"conversation","dy":-120},
        {"t":2.45,"type":"wheel","key":"conversation","dy":180}
    ]}"#,
    )
    .unwrap();
    App::new(raven_rune::headless_spec())
        .args(
            [
                "--scene",
                "demo",
                "--size",
                "390x844",
                "--script",
                script.to_str().unwrap(),
                "--tree-at",
                "0.50,1.15,1.75,2.35,2.95",
                "--tree",
                tree.to_str().unwrap(),
            ]
            .map(String::from),
        )
        .try_run()
        .unwrap();
    for (index, folded) in [false, true, false, true, false].into_iter().enumerate() {
        let path = dir.join(format!("tree.{index}.json"));
        let tree: serde_json::Value =
            serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
        let tab = element_rect(&tree, "phone-tabs").unwrap();
        let expected = if folded {
            [121.0, 792.0, 148.0, 40.0]
        } else {
            [12.0, 776.0, 366.0, 56.0]
        };
        for (actual, want) in tab.into_iter().zip(expected) {
            assert!((actual - want).abs() < 1.0, "frame {index} has bar {tab:?}");
        }
        assert!(element_rect(&tree, "phone-tab-chat").is_some());
        assert_eq!(element_rect(&tree, "phone-tab-memory").is_none(), folded);
        let indicator = element_rect(&tree, "phone-tab-indicator");
        assert_eq!(indicator.is_none(), folded);
        if let Some(rect) = indicator {
            let chat = element_rect(&tree, "phone-tab-chat").unwrap();
            for (actual, expected) in rect.into_iter().zip(chat) {
                assert!(
                    (actual - expected).abs() < 1.0,
                    "indicator {rect:?} chat {chat:?}"
                );
            }
        }
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_wide_chat_shares_a_column_and_repaints_its_messages_in_light_mode() {
    let dir = std::env::temp_dir().join(format!("raven-rune-theme-column-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let script = dir.join("theme.json");
    let tree = dir.join("tree.json");
    std::fs::write(
        &script,
        r#"{"events":[
        {"t":0.10,"type":"tap","key":"settings"},
        {"t":0.50,"type":"tap","key":"theme-dark"},
        {"t":0.90,"type":"tap","key":"settings-close"},
        {"t":1.35,"type":"tap","key":"turn-nav-mark-1"},
        {"t":1.90,"type":"tap","key":"settings"},
        {"t":2.30,"type":"tap","key":"theme-light"},
        {"t":2.70,"type":"tap","key":"settings-close"},
        {"t":3.15,"type":"tap","key":"turn-nav-mark-1"}
    ]}"#,
    )
    .unwrap();
    App::new(raven_rune::headless_spec())
        .args(
            [
                "--scene",
                "demo",
                "--size",
                "1660x960",
                "--script",
                script.to_str().unwrap(),
                "--tree-at",
                "1.80,3.65",
                "--tree",
                tree.to_str().unwrap(),
            ]
            .map(String::from),
        )
        .try_run()
        .unwrap();
    for (index, edge, active, bubble, composer) in [
        (0, "#f0b94dff", "#ffebc814", "#343434ff", "#202020d9"),
        (1, "#cf7e00ff", "#fffffdf2", "#333333ff", "#ffffffcc"),
    ] {
        let path = dir.join(format!("tree.{index}.json"));
        let tree: serde_json::Value =
            serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
        let elements = tree["elements"].as_array().unwrap();
        let element = |key: &str| {
            elements
                .iter()
                .find(|e| e["key"] == key)
                .unwrap_or_else(|| panic!("missing {key} in frame {index}"))
        };
        let header = element_rect(&tree, "chat-header").unwrap();
        let messages = element_rect(&tree, "messages").unwrap();
        let panel = element_rect(&tree, "composer-panel").unwrap();
        let first = element_rect(&tree, "bubble-1").unwrap();
        assert_eq!(header[0], 264.0);
        assert_eq!(header[3], 38.0);
        assert_eq!(messages[2], 1184.0);
        assert_eq!(panel[2], 1112.0);
        assert_eq!(panel[0], messages[0] + 36.0);
        assert!(first[2] <= panel[2] * 0.7 + 0.1);
        assert!((first[0] + first[2] - panel[0] - panel[2]).abs() < 0.1);
        assert_eq!(element("new-session")["fill"], "#00000000");
        assert_eq!(element("session-demo:checks")["fill"], active);
        assert_eq!(element("session-demo:checks")["borderColor"], edge);
        assert_eq!(element("bubble-1")["fill"], bubble);
        assert_eq!(element("bubble-5")["backdropBlur"], 14.0);
        assert_eq!(element("composer-panel")["fill"], composer);
        assert_eq!(element("composer-panel")["radius"], 20.0);
        assert_eq!(element("composer-panel")["backdropBlur"], 50.0);
        assert!(elements.iter().any(|e| e["text"] == "Pinned"
            && e["textStyle"]["weight"] == 400.0
            && e["textStyle"]["size"] == 12.0));
        assert!(elements.iter().any(|e| {
            e["path"]
                .as_str()
                .is_some_and(|p| p.contains("/session-title/"))
                && e["textStyle"]["size"] == 16.0
                && e["textStyle"]["weight"] == 500.0
        }));
        assert!(elements.iter().any(|e| {
            e["path"]
                .as_str()
                .is_some_and(|path| path.contains("/markdown-2/"))
                && e["textStyle"]["size"] == 15.0
                && e["textStyle"]["lineHeight"] == 27.0
        }));
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_shell_keeps_the_react_navigation_and_settings_shape() {
    let dir = std::env::temp_dir().join(format!("raven-rune-shell-shape-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the shell shape directory");
    let tree = dir.join("tree.json");
    let script = dir.join("shell-shape.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.10, "type": "tap", "key": "settings"},
            {"t": 0.40, "type": "tap", "key": "settings-close"},
            {"t": 0.70, "type": "tap", "key": "rail-more"},
            {"t": 1.00, "type": "tap", "key": "rail-more"},
            {"t": 1.30, "type": "tap", "key": "rail-search"},
            {"t": 1.65, "type": "key", "name": "Escape"},
            {"t": 1.95, "type": "tap", "key": "ws-toggle"},
            {"t": 2.45, "type": "tap", "key": "workspace-tab-files"}
        ]}"#,
    )
    .expect("write the shell shape script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.05,0.35,0.85,1.55,2.30,2.85".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the shell shape run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read the shell shape tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the shell shape tree is valid JSON")
    };
    let rail = read(0);
    let keys = tree_keys(&rail);
    for key in [
        "session-rail",
        "rail-wordmark",
        "rail-search",
        "rail-collapse",
        "new-session",
        "agents",
        "skills",
        "memory",
        "tasks",
        "rail-more",
        "settings",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the rail has no {key}: {keys:?}"
        );
    }
    for key in [
        "browser",
        "trajectory",
        "dag",
        "workspace",
        "subagents",
        "knowledge",
        "rename-session",
        "delete-session",
    ] {
        assert!(
            !keys.iter().any(|found| found == key),
            "the rail still carries the old {key}: {keys:?}"
        );
    }
    let accessibility = rail
        .get("accessibility")
        .expect("the rail tree carries accessibility nodes");
    let current = a11y_node(accessibility, "session-demo:checks")
        .expect("the open conversation is in the rail");
    assert_eq!(
        current.get("current").and_then(serde_json::Value::as_str),
        Some("true"),
        "the open conversation is marked current"
    );
    assert!(
        element_help(&rail, "rail-search")
            .unwrap_or_default()
            .contains("Search sessions"),
        "the search button has no tooltip"
    );
    assert!(
        element_help(&rail, "settings")
            .unwrap_or_default()
            .contains("Settings"),
        "the foot row has no settings tooltip"
    );

    let settings = read(1);
    let elements = settings["elements"].as_array().unwrap();
    for title in [
        "PREFERENCES AND USAGE",
        "MODELS AND CAPABILITIES",
        "MAINTENANCE AND INFO",
    ] {
        assert!(elements.iter().any(|e| e["text"] == title
            && e["textStyle"]["weight"] == 600.0
            && e["textStyle"]["size"] == 10.5
            && e["textStyle"]["tracking"] == 1.47));
    }
    let keys = tree_keys(&settings);
    for key in [
        "settings-shell",
        "settings-header",
        "settings-nav",
        "settings-nav-list",
        "settings-nav-general",
        "settings-nav-usage",
        "settings-nav-providers",
        "settings-nav-models",
        "settings-nav-cron",
        "settings-nav-archive",
        "settings-nav-about",
        "general-avatar",
        "avatar-material",
        "avatar-flat",
        "general-motion",
        "motion-toggle",
        "language-seg",
        "language-zh",
        "language-en",
        "theme-system",
        "theme-light",
        "theme-dark",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the settings dialog has no {key}: {keys:?}"
        );
    }
    for key in [
        "settings-nav-connections",
        "settings-nav-import-export",
        "general-onboard",
    ] {
        assert!(
            !keys.iter().any(|found| found == key),
            "the settings dialog still carries {key}: {keys:?}"
        );
    }
    let shell = element_rect(&settings, "settings-shell").expect("the settings modal has a box");
    let nav = element_rect(&settings, "settings-nav").expect("the settings nav has a box");
    assert!(
        (nav[2] - 236.0).abs() < 1.0,
        "the settings nav is not 236 wide: {nav:?}"
    );
    assert!(
        (shell[2] - 975.2).abs() < 1.0 && (shell[3] - 657.0).abs() < 1.0,
        "the settings modal is not sized to the window: {shell:?}"
    );
    let accessibility = settings
        .get("accessibility")
        .expect("the settings tree carries accessibility nodes");
    let current = a11y_node(accessibility, "settings-nav-general")
        .expect("the general section is in the settings nav");
    assert_eq!(
        current.get("current").and_then(serde_json::Value::as_str),
        Some("true"),
        "the open settings section is marked current"
    );

    let more = read(2);
    let keys = tree_keys(&more);
    for key in ["rail-more-panel", "knowledge", "import-session"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the More group has no {key}: {keys:?}"
        );
    }

    let find = read(3);
    let keys = tree_keys(&find);
    for key in ["find-card", "sfind", "find-field"] {
        assert!(
            keys.iter().any(|found| found == key),
            "the search dialog has no {key}: {keys:?}"
        );
    }
    let card = element_rect(&find, "find-card").expect("the search card has a box");
    assert!(
        (card[2] - 640.0).abs() < 1.0,
        "the search card is not 640 wide: {card:?}"
    );
    let accessibility = find
        .get("accessibility")
        .expect("the search tree carries accessibility nodes");
    let field = a11y_node(accessibility, "sfind").expect("the search field is accessible");
    assert!(
        field
            .get("role")
            .and_then(serde_json::Value::as_str)
            .is_some_and(|role| role.contains("combo")),
        "the search field is not a combobox: {field:?}"
    );

    let launch = tree_keys(&read(4));
    for key in [
        "workspace-launch",
        "workspace-launch-changes",
        "workspace-launch-browser",
    ] {
        assert!(
            launch.iter().any(|found| found == key),
            "the launcher has no {key}: {launch:?}"
        );
    }
    let ws = read(5);
    let keys = tree_keys(&ws);
    assert!(!keys.iter().any(|key| key == "workspace-launch"));
    for key in [
        "ws-pane",
        "workspace-tabs",
        "workspace-tab-changes",
        "workspace-tab-files",
        "ws-tab-browser",
        "ws-tab-agents",
        "ws-close",
        "workspace-page",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the workspace pane has no {key}: {keys:?}"
        );
    }
    let pane = element_rect(&ws, "ws-pane").expect("the workspace pane has a box");
    assert!(
        (pane[2] - 366.0).abs() < 1.0,
        "the workspace pane is not clamped to 366 wide at 1060: {pane:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn knowledge_library_controls_do_not_enter_a_card_and_deletion_asks_twice() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "knowledge",
        serde_json::json!([
            {"t":0.20,"type":"tap","key":"knowledge-star-demo"},
            {"t":0.54,"type":"tap","key":"kb-tab_starred"},
            {"t":0.88,"type":"tap","key":"knowledge-base-more-demo"},
            {"t":1.25,"type":"tap","key":"knowledge-base-pin"},
            {"t":1.60,"type":"tap","key":"knowledge-base-more-demo"},
            {"t":2.00,"type":"tap","key":"knowledge-base-delete"},
            {"t":2.40,"type":"key","name":"Escape"},
            {"t":2.79,"type":"tap","key":"knowledge-new-base"},
            {"t":3.20,"type":"tap","key":"knowledge-new-noembed"}
        ]),
        "0.10,0.70,1.05,1.82,2.20,2.60,3.50",
    );
    let initial = tree_keys(&trees[0]);
    for key in [
        "knowledge-card-empty",
        "knowledge-card-demo",
        "knowledge-card-research",
    ] {
        assert!(initial.iter().any(|s| s == key), "{initial:?}");
    }
    assert!(a11y_bounds(&trees[0], "knowledge-card-demo").unwrap()[2] >= 260.);
    assert!(control_checked(&trees[0], "kb-tab_all"));
    assert!(control_checked(&trees[1], "kb-tab_starred"));
    let starred = tree_keys(&trees[1]);
    assert!(starred.iter().any(|k| k == "knowledge-card-demo"));
    assert!(!starred.iter().any(|k| k == "knowledge-card-empty"));
    assert_eq!(
        tree_name(&trees[1], "knowledge-star-demo").as_deref(),
        Some("Remove star")
    );
    assert_eq!(
        tree_name(&trees[2], "knowledge-base-pin").as_deref(),
        Some("Pin to top")
    );
    assert_eq!(
        tree_name(&trees[3], "knowledge-base-pin").as_deref(),
        Some("Unpin")
    );
    assert_eq!(
        tree_name(&trees[4], "knowledge-base-delete").as_deref(),
        Some("Delete, really")
    );
    assert!(!tree_keys(&trees[5]).iter().any(|k| k == "knowledge-popup"));
    assert!(
        tree_keys(&trees[6])
            .iter()
            .any(|k| k == "knowledge-create-form")
    );
    assert!(control_checked(&trees[6], "knowledge-new-noembed"));
}

#[test]
fn knowledge_document_views_folders_and_menus_are_reachable() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "knowledge",
        serde_json::json!([
            {"t":0.2,"type":"tap","key":"knowledge-card-demo"},
            {"t":0.6,"type":"tap","key":"knowledge-view_grid"},
            {"t":1.0,"type":"tap","key":"knowledge-doc-more-doc-1"},
            {"t":1.4,"type":"tap","key":"knowledge-doc-move-doc-1"},
            {"t":1.8,"type":"tap","key":"knowledge-move-new"},
            {"t":2.2,"type":"tap","key":"knowledge-move-cancel"},
            {"t":2.6,"type":"tap","key":"knowledge-view_list"},
            {"t":3.0,"type":"tap","key":"knowledge-add"},
            {"t":3.4,"type":"tap","key":"knowledge-add-note"}
        ]),
        "0.4,0.8,1.2,2.0,2.8,3.2,3.6",
    );
    for (tree, keys) in trees.iter().zip([
        &[
            "knowledge-documents",
            "knowledge-search",
            "knowledge-folder-f1",
        ][..],
        &["knowledge-document-grid", "knowledge-doc-doc-1"],
        &[
            "knowledge-download",
            "knowledge-doc-move-doc-1",
            "knowledge-doc-reindex-doc-1",
            "knowledge-doc-delete-doc-1",
        ],
        &["knowledge-move-sheet", "knowledge-move-folder-name"],
        &["knowledge-documents", "knowledge-view_list"],
        &[
            "knowledge-add-file",
            "knowledge-add-folder",
            "knowledge-add-note",
            "knowledge-add-url",
        ],
        &["knowledge-note-title", "knowledge-note-text"],
    ]) {
        let present = tree_keys(tree);
        for key in keys {
            assert!(
                present.iter().any(|k| k == key),
                "missing {key} in {present:?}"
            );
        }
    }
}

#[test]
fn knowledge_cards_and_document_columns_match_the_css_frame() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "knowledge",
        serde_json::json!([
            {"t": 0.20, "type": "tap", "key": "knowledge-card-empty"},
            {"t": 0.60, "type": "tap", "key": "knowledge-folders-toggle"}
        ]),
        "0.10,0.40,1.20",
    );
    let library = &trees[0];
    let pinned = element_rect(library, "knowledge-card-empty").expect("pinned card");
    let plain = element_rect(library, "knowledge-card-demo").expect("plain card");
    let third = element_rect(library, "knowledge-card-research").expect("third card");
    for card in [pinned, plain, third] {
        assert!(
            (card[2] - 328.0).abs() < 0.5,
            "card is not a 1fr grid track: {card:?}"
        );
        assert!(
            (card[3] - 114.0).abs() < 0.5,
            "card height misses the border-box padding: {card:?}"
        );
    }
    assert!((plain[0] - (pinned[0] + 340.0)).abs() < 0.5, "{plain:?}");
    assert!((third[0] - (plain[0] + 340.0)).abs() < 0.5, "{third:?}");
    let tab = element_rect(library, "kb-tab_all").expect("first tab");
    assert!(
        (tab[3] - 29.5).abs() < 0.5,
        "tab height is not 13px/5px: {tab:?}"
    );

    let docs = &trees[1];
    let row = element_rect(docs, "knowledge-doc-doc-1").expect("document row");
    assert!(
        (row[0] - 231.0).abs() < 0.5 && (row[2] - 802.0).abs() < 0.5,
        "{row:?}"
    );
    assert!((row[1] - 140.5).abs() < 0.5, "{row:?}");
    assert!((row[3] - 48.0).abs() < 0.5, "{row:?}");
    let root = element_rect(docs, "knowledge-root").expect("where root");
    assert!((root[3] - 24.75).abs() < 0.5, "{root:?}");

    let folded = &trees[2];
    let toggle = element_rect(folded, "knowledge-folders-toggle").expect("fold toggle");
    assert!(
        (toggle[2] - 24.0).abs() < 0.5 && (toggle[3] - 24.0).abs() < 0.5,
        "{toggle:?}"
    );
    let list = element_rect(folded, "knowledge-documents").expect("documents list");
    assert!(
        (list[0] - 66.0).abs() < 0.5,
        "folded list misses margin-right 2: {list:?}"
    );
    assert!((list[2] - 968.0).abs() < 0.5, "{list:?}");
}

#[test]
fn knowledge_model_options_keep_duplicate_ids_in_separate_groups() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "knowledge",
        serde_json::json!([
            {"t":0.15,"type":"tap","key":"knowledge-base-more-empty"},
            {"t":0.50,"type":"tap","key":"knowledge-base-settings"},
            {"t":0.95,"type":"tap","key":"knowledge-model-picker"},
            {"t":1.40,"type":"tap","key":"knowledge-model-remote-embed"},
            {"t":1.85,"type":"tap","key":"knowledge-edit-name"}
        ]),
        "0.75,1.2,2.15",
    );
    assert!(
        tree_keys(&trees[0])
            .iter()
            .any(|s| s == "knowledge-set-smart")
    );
    let smart = a11y_node(&trees[0]["accessibility"], "knowledge-set-smart").unwrap();
    assert_eq!(smart["role"], "switch");
    assert!(
        smart["states"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v == "disabled")
    );
    assert!(!control_checked(&trees[0], "knowledge-set-smart"));
    let opts = tree_keys(&trees[1]);
    for key in [
        "knowledge-model-off",
        "knowledge-model-local-embed",
        "knowledge-model-remote-embed",
    ] {
        assert!(opts.iter().any(|s| s == key), "{opts:?}");
    }
    assert!(!opts.iter().any(|s| s == "knowledge-model-local-chat"));
    assert!(tree_has_name(&trees[2], "Remote vector"));
    assert!(
        tree_keys(&trees[2])
            .iter()
            .any(|s| s == "knowledge-set-name")
    );
}

#[test]
fn knowledge_chunk_filters_and_batch_selection_do_not_close_the_reader() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "knowledge-document",
        serde_json::json!([
            {"t":0.2,"type":"tap","key":"chunk-filter"},
            {"t":0.6,"type":"tap","key":"kb-chunk_any"},
            {"t":1.0,"type":"tap","key":"knowledge-chunk-pick-0"},
            {"t":1.4,"type":"tap","key":"chunk-delete-selected"},
            {"t":1.8,"type":"tap","key":"knowledge-chunk-pick-0"},
            {"t":2.2,"type":"key","name":"Escape"}
        ]),
        "0.4,1.2,1.6,2.0,2.45",
    );
    let options = tree_keys(&trees[0]);
    for key in ["kb-chunk_on", "kb-chunk_off_only", "kb-chunk_any"] {
        assert!(options.iter().any(|s| s == key));
    }
    assert!(control_checked(&trees[1], "knowledge-chunk-pick-0"));
    assert_eq!(
        tree_name(&trees[2], "chunk-delete-selected").as_deref(),
        Some("Delete, really")
    );
    assert!(
        tree_keys(&trees[3])
            .iter()
            .any(|s| s == "knowledge-chunk-write")
    );
    assert!(
        tree_keys(&trees[4])
            .iter()
            .any(|s| s == "knowledge-documents")
    );
}

#[test]
fn knowledge_recent_and_text_search_preserve_pin_order() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "knowledge",
        serde_json::json!([
            {"t":0.15,"type":"tap","key":"kb-tab_recent"},
            {"t":0.55,"type":"tap","key":"knowledge-library-search"},
            {"t":0.85,"type":"type","text":"DESIGN"}
        ]),
        "0.35,1.20",
    );
    let keys = tree_keys(&trees[0]);
    let cards: Vec<_> = keys
        .iter()
        .filter(|key| key.starts_with("knowledge-card-"))
        .map(String::as_str)
        .collect();
    assert_eq!(
        cards,
        [
            "knowledge-card-empty",
            "knowledge-card-research",
            "knowledge-card-demo"
        ]
    );
    let filtered = tree_keys(&trees[1]);
    assert!(filtered.iter().any(|s| s == "knowledge-card-research"));
    assert!(
        !filtered
            .iter()
            .any(|s| s == "knowledge-card-demo" || s == "knowledge-card-empty")
    );
}

#[test]
fn knowledge_restores_the_fields_without_moving_the_model() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "knowledge",
        serde_json::json!([
            {"t":0.15,"type":"tap","key":"knowledge-base-more-empty"},
            {"t":0.5,"type":"tap","key":"knowledge-base-settings"},
            {"t":0.85,"type":"wheel","key":"knowledge-sheet","dy":-680},
            {"t":1.75,"type":"tap","key":"knowledge-restore"}
        ]),
        "0.7,2.1",
    );
    assert_eq!(
        tree_value(&trees[0], "knowledge-set-chunk-size").as_deref(),
        Some("512")
    );
    assert_eq!(
        tree_value(&trees[1], "knowledge-set-chunk-size").as_deref(),
        Some("2048")
    );
    assert_eq!(
        tree_value(&trees[1], "knowledge-set-chunk-overlap").as_deref(),
        Some("0")
    );
    assert!(control_checked(&trees[1], "knowledge-set-smart"));
    assert!(
        tree_keys(&trees[1])
            .iter()
            .any(|s| s == "knowledge-model-picker")
    );
}

fn run_scene_script(
    scene: &str,
    events: &str,
    tree_at: &str,
    trees: &[&[&str]],
    absent: &[&[&str]],
) -> Vec<serde_json::Value> {
    let dir = scene_directory(scene);
    std::fs::create_dir_all(&dir).expect("create the smoke directory");
    let tree = dir.join("tree.json");
    let script = dir.join("script.json");
    std::fs::write(&script, format!(r#"{{"events": {events}}}"#)).expect("write the script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            scene.to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            tree_at.to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted run must finish");
    let mut result = Vec::new();
    for (index, ((expected, unexpected), time)) in trees
        .iter()
        .zip(absent.iter())
        .zip(tree_at.split(','))
        .enumerate()
    {
        let path = dir.join(format!("tree.{index}.json"));
        let raw = std::fs::read_to_string(&path)
            .unwrap_or_else(|error| panic!("read the tree at {time}s: {error}"));
        let tree: serde_json::Value = serde_json::from_str(&raw).expect("valid tree JSON");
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
        result.push(tree);
    }
    std::fs::remove_dir_all(&dir).ok();
    result
}

#[test]
fn window_enter_and_space_release_drive_the_composer_controls() {
    let trees = scene_snapshots(
        raven_rune::headless_spec(),
        "demo",
        serde_json::json!([
            {"t": 0.20, "type": "focus_key", "focus_key": "plus-toggle"},
            {"t": 0.45, "type": "key", "name": "Enter"},
            {"t": 0.70, "type": "key", "name": "Escape"},
            {"t": 0.90, "type": "focus_key", "focus_key": "knowledge-toggle"},
            {"t": 1.10, "type": "key", "name": " "},
            {"t": 1.30, "type": "key-up", "name": " "}
        ]),
        "0.60,1.25,1.60",
    );
    assert!(
        tree_keys(&trees[0]).iter().any(|key| key == "plus-menu"),
        "enter on the focused button did not open its menu: {:?}",
        tree_keys(&trees[0])
    );
    assert!(
        !tree_keys(&trees[1])
            .iter()
            .any(|key| key == "knowledge-menu"),
        "space activated the focused button before release: {:?}",
        tree_keys(&trees[1])
    );
    assert!(
        tree_keys(&trees[2])
            .iter()
            .any(|key| key == "knowledge-menu"),
        "space release did not activate the focused button: {:?}",
        tree_keys(&trees[2])
    );
}

#[test]
fn the_hub_shelf_opens_install_detail_and_all_views() {
    let events = r#"[
        {"t": 0.10, "type": "tap", "key": "hub-install-sh-pdf-review"},
        {"t": 0.35, "type": "tap", "key": "hub-install-cancel"},
        {"t": 0.55, "type": "tap", "key": "hub-open-sh-code-review"},
        {"t": 0.80, "type": "tap", "key": "hub-detail-install"},
        {"t": 1.05, "type": "tap", "key": "hub-install-submit"},
        {"t": 1.35, "type": "tap", "key": "skills-view-all"}
    ]"#;
    let expected: [&[&str]; 6] = [
        &[
            "hub-install-dialog",
            "hub-install-choices",
            "hub-install-scope-global",
            "hub-install-scope-project",
            "hub-install-conflict",
            "hub-overwrite",
            "hub-install-project-picker",
            "hub-enable",
            "hub-install-submit",
            "hub-install-cancel",
            "hub-install-close",
        ],
        &[
            "hub-card-sh-pdf-review",
            "hub-open-sh-pdf-review",
            "hub-refresh",
            "hub-categories",
            "hub-cat-AI-ML",
            "hub-cat-AUTH",
            "hub-cat-COMMS",
            "hub-cat-DATA",
            "hub-cat-DEV",
            "hub-cat-DEVOPS-INFRA",
            "hub-cat-DOC-PROC",
            "hub-cat-FRONTEND-UI",
            "hub-cat-META",
            "hub-cat-MULTIMEDIA",
            "hub-cat-OTHER",
            "hub-cat-PRODUCTIVITY",
            "hub-cat-SECURITY",
            "hub-cat-TESTING",
            "hub-cat-WORKFLOW",
            "hub-cat-WRITING",
            "hub-sort",
            "hub-open-site",
            "hub-stats",
            "hub-stat-searched",
            "hub-stat-used",
            "hub-more",
            "skills-view-all",
            "skills-view-hub",
        ],
        &[
            "hub-detail-dialog",
            "hub-detail-close",
            "hub-detail-source",
            "hub-detail-body",
            "hub-fact-score",
            "hub-fact-installs",
            "hub-fact-stars",
            "hub-fact-tokens",
            "hub-fact-local",
            "hub-sub-utility",
            "hub-sub-robustness",
            "hub-sub-safety",
            "hub-detail-md",
            "hub-detail-install",
            "hub-detail-close-button",
        ],
        &[
            "hub-install-dialog",
            "hub-install-choices",
            "hub-install-scope-global",
            "hub-install-scope-project",
            "hub-install-project-picker",
            "hub-enable",
            "hub-install-submit",
            "hub-install-cancel",
        ],
        &[
            "hub-card-sh-code-review",
            "hub-open-sh-code-review",
            "hub-remove-sh-code-review",
            "skills-status",
        ],
        &[
            "skills-all-pane",
            "skill-toolbar",
            "skill-section-builtin",
            "skill-section-global",
            "skill-filter-all",
        ],
    ];
    let absent: [&[&str]; 6] = [
        &[],
        &["hub-install-dialog"],
        &[],
        &["hub-install-conflict", "hub-overwrite"],
        &["hub-install-dialog", "hub-install-sh-code-review"],
        &["hub-shelf", "hub-install-dialog"],
    ];
    let trees = run_scene_script(
        "skills-hub",
        events,
        "0.30,0.48,0.75,1.00,1.28,1.60",
        &expected,
        &absent,
    );
    assert!(
        tree_has_name(&trees[0], "~/.raven/workspace/skills/pdf-review"),
        "the global path previews the sanitised directory: {:?}",
        tree_names(&trees[0])
    );
    assert!(
        tree_has_name(&trees[0], "Global already has a skill with this name"),
        "the conflict callout names the scope: {:?}",
        tree_names(&trees[0])
    );
    assert!(
        tree_has_name(&trees[4], "Installed to Global"),
        "the install reports where it landed: {:?}",
        tree_names(&trees[4])
    );
}

#[test]
fn the_hub_shelf_sorts_filters_and_resets() {
    let expected: [&[&str]; 4] = [
        &[
            "hub-sort-menu",
            "hub-sort-rank",
            "hub-sort-score",
            "hub-sort-installs",
        ],
        &["hub-state-empty", "hub-reset"],
        &["hub-card-sh-code-review", "hub-open-sh-code-review"],
        &[
            "hub-detail-dialog",
            "hub-detail-close",
            "hub-detail-body",
            "hub-fact-score",
            "hub-detail-install",
        ],
    ];
    let absent: [&[&str]; 4] = [
        &[],
        &["hub-card-sh-code-review"],
        &["hub-state-empty"],
        &["hub-detail-source"],
    ];
    let trees = run_scene_script(
        "skills-hub",
        r#"[
        {"t": 0.10, "type": "tap", "key": "hub-sort"},
        {"t": 0.35, "type": "tap", "key": "hub-sort-score"},
        {"t": 0.50, "type": "tap", "key": "hub-cat-SECURITY"},
        {"t": 0.85, "type": "tap", "key": "hub-reset"},
        {"t": 1.20, "type": "wheel", "key": "skills-list", "dy": -600},
        {"t": 1.40, "type": "tap", "key": "hub-open-sh-doc-writer"},
        {"t": 1.75, "type": "tap", "key": "hub-detail-close"}
    ]"#,
        "0.28,0.72,1.08,1.68",
        &expected,
        &absent,
    );
    let tree = trees.last().expect("the detail tree is written");
    assert!(
        tree_has_name(tree, "caller"),
        "the unsafe source is shown as plain text: {:?}",
        tree_names(tree)
    );
}

#[test]
fn a_skill_card_switch_does_not_open_its_detail() {
    run_scene_script(
        "demo",
        r#"[
            {"t": 0.10, "type": "tap", "key": "skills"},
            {"t": 0.40, "type": "tap", "key": "skill-switch-note-taking"}
        ]"#,
        "0.65",
        &[&["skill-card-note-taking", "skill-switch-note-taking"]],
        &[&["skill-detail-page", "skill-detail-veil"]],
    );
}

#[test]
fn skills_tabs_switch_with_the_keyboard() {
    let trees = run_scene_script(
        "demo",
        r#"[
            {"t": 0.10, "type": "tap", "key": "skills"},
            {"t": 0.30, "type": "focus_key", "focus_key": "skills-tab-skills"},
            {"t": 0.45, "type": "key", "name": "Right"},
            {"t": 0.70, "type": "key", "name": "End"}
        ]"#,
        "0.25,0.65,0.95",
        &[
            &["skills-tabs", "skills-tab-skills", "skills-list"],
            &["tool-featured", "tool-matrix", "skills-tab-tools"],
            &["plugins-list", "plugin-acme-pack", "skills-tab-plugins"],
        ],
        &[&[], &["skills-list"], &["tool-featured"]],
    );
    assert_eq!(trees.len(), 3);
}

#[test]
fn the_install_dialog_closes_its_picker_before_itself_on_escape() {
    run_scene_script(
        "skills-hub",
        r#"[
            {"t": 0.10, "type": "tap", "key": "hub-install-sh-pdf-review"},
            {"t": 0.35, "type": "tap", "key": "hub-install-project-picker"},
            {"t": 0.55, "type": "key", "name": "Escape"},
            {"t": 0.85, "type": "key", "name": "Escape"}
        ]"#,
        "0.50,0.75,1.10",
        &[
            &["hub-install-dialog", "skill-project-pop"],
            &["hub-install-dialog", "hub-install-submit"],
            &["skills-page", "hub-shelf"],
        ],
        &[&[], &["skill-project-pop"], &["hub-install-dialog"]],
    );
}

#[test]
fn the_project_picker_chooses_a_folder_and_shows_its_skills() {
    run_scene_script(
        "demo",
        r#"[
            {"t": 0.10, "type": "tap", "key": "skills"},
            {"t": 0.35, "type": "wheel", "key": "skills-list", "dy": -500},
            {"t": 0.55, "type": "tap", "key": "skill-project-choose"},
            {"t": 0.80, "type": "wheel", "key": "skills-list", "dy": -400},
            {"t": 1.05, "type": "tap", "key": "skill-project-use"}
        ]"#,
        "1.45",
        &[&[
            "skills-page",
            "skill-project-bar",
            "skill-project-switch",
            "skill-project-change",
            "skill-section-project",
            "skill-card-project-proj-lint",
            "skill-open-project-proj-lint",
            "skill-switch-project-proj-lint",
        ]],
        &[&["skill-project-empty"]],
    );
}

#[test]
fn uninstalling_a_hub_card_confirms_the_scopes_it_holds() {
    let both = run_scene_script(
        "skills-hub-project",
        r#"[
            {"t": 0.10, "type": "tap", "key": "hub-remove-sh-sql-style"},
            {"t": 0.55, "type": "tap", "key": "hub-remove-cancel"}
        ]"#,
        "0.38,0.80",
        &[
            &[
                "hub-remove-confirm",
                "hub-remove-cancel",
                "hub-remove-confirm-button",
            ],
            &["hub-card-sh-sql-style", "hub-remove-sh-sql-style"],
        ],
        &[&[], &["hub-remove-confirm"]],
    );
    assert!(
        tree_has_name(&both[0], "Removes both the Global and the Project copy"),
        "both copies are named in the confirmation: {:?}",
        tree_names(&both[0])
    );
    let one = run_scene_script(
        "skills-hub",
        r#"[
            {"t": 0.10, "type": "tap", "key": "hub-remove-sh-sql-style"},
            {"t": 0.55, "type": "tap", "key": "hub-remove-cancel"}
        ]"#,
        "0.38,0.80",
        &[
            &[
                "hub-remove-confirm",
                "hub-remove-cancel",
                "hub-remove-confirm-button",
            ],
            &["hub-card-sh-sql-style", "hub-remove-sh-sql-style"],
        ],
        &[&[], &["hub-remove-confirm"]],
    );
    assert_eq!(one[1]["warnings"], serde_json::json!([]));
    assert!(
        tree_keys(&one[1])
            .iter()
            .any(|key| key == "hub-install-other-sh-sql-style")
    );
    assert!(
        tree_has_name(&one[0], "Removes the Global copy"),
        "one copy is named in the confirmation: {:?}",
        tree_names(&one[0])
    );
    assert!(
        !tree_has_name(&one[0], "Removes both"),
        "a single copy is not called both: {:?}",
        tree_names(&one[0])
    );
}

#[test]
fn row_switches_do_not_open_their_detail() {
    run_scene_script(
        "demo",
        r#"[
            {"t": 0.10, "type": "tap", "key": "skills"},
            {"t": 0.30, "type": "tap", "key": "skills-tab-tools"},
            {"t": 0.45, "type": "tap", "key": "tool-switch-web_search"},
            {"t": 0.70, "type": "tap", "key": "skills-tab-mcp"},
            {"t": 0.85, "type": "tap", "key": "mcp-toggle-docs"},
            {"t": 1.10, "type": "tap", "key": "skills-tab-plugins"},
            {"t": 1.25, "type": "tap", "key": "plugin-mcp-acme-pack"}
        ]"#,
        "0.62,1.02,1.58",
        &[
            &["tool-card-web_search", "tool-switch-web_search"],
            &["mcp-card-docs", "mcp-toggle-docs"],
            &["plugin-acme-pack", "plugin-mcp-acme-pack"],
        ],
        &[
            &["tool-detail-page", "tool-detail-veil"],
            &["mcp-detail-page", "mcp-detail-veil"],
            &["plugin-detail-page", "plugin-detail-veil"],
        ],
    );
}

#[test]
fn the_agent_hub_draws_short_catalogue_lines_and_corner_controls() {
    let dir = std::env::temp_dir().join(format!("raven-rune-agent-cards-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the agent cards directory");
    let tree = dir.join("tree.json");
    let script = dir.join("cards.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.10, "type": "tap", "key": "agents"}]}"#,
    )
    .expect("write the cards script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted cards run must finish");
    let raw = std::fs::read_to_string(dir.join("tree.0.json")).expect("read the cards tree");
    let tree: serde_json::Value = serde_json::from_str(&raw).expect("the cards tree is valid JSON");
    let keys = tree_keys(&tree);
    for key in [
        "hub-head",
        "extagents-tab-agents",
        "extagents-tab-channels",
        "extagents-tab-machines",
        "extagents-tabs",
        "agent-filter-all",
        "agent-filter-on",
        "agent-filter-avail",
        "agent-filter-missing",
        "extagents-grid",
        "agent-card-retry-claude_code",
        "agent-card-connect-codex",
        "agent-card-install-gemini_cli",
        "agent-card-connect-gpt_agent",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the agent cards have no {key}: {keys:?}"
        );
    }
    for said in [
        "Anthropic's coding agent",
        "OpenAI's coding agent",
        "Not installed",
    ] {
        assert!(
            tree_has_name(&tree, said),
            "the cards do not show {said:?}: {:?}",
            tree_names(&tree)
        );
    }
    for long in [
        "Claude Code on the command line.",
        "OpenAI Codex, switched off for now.",
    ] {
        assert!(
            !tree_has_name(&tree, long),
            "a card shows its long description {long:?}: {:?}",
            tree_names(&tree)
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_agent_hub_offers_an_install_for_an_absent_agent() {
    let dir = std::env::temp_dir().join(format!("raven-rune-agent-install-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the agent install directory");
    let tree = dir.join("tree.json");
    let script = dir.join("install.json");
    std::fs::write(
        &script,
        r#"{"events": [{"t": 0.45, "type": "tap", "key": "agent-codex"}]}"#,
    )
    .expect("write the install script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "agent-hub".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.35,0.90".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted install run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .expect("read the install tree");
        serde_json::from_str(&raw).expect("the install tree is valid JSON")
    };
    let list = read(0);
    let keys = tree_keys(&list);
    for key in [
        "agent-codex",
        "agent-card-install-codex",
        "agent-family-mirasim-avail",
        "agent-qwen_code",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the install list has no {key}: {keys:?}"
        );
    }
    for said in ["OpenAI's coding agent", "Not installed"] {
        assert!(
            tree_has_name(&list, said),
            "the absent agent card does not show {said:?}: {:?}",
            tree_names(&list)
        );
    }
    let sheet = read(1);
    let keys = tree_keys(&sheet);
    for key in [
        "agent-detail",
        "agent-sheet-close",
        "agent-stat",
        "agent-install",
        "agent-install-block",
        "agent-install-cmd",
        "agent-install-copy",
        "agent-install-site",
        "agent-about",
    ] {
        assert!(
            keys.iter().any(|found| found == key),
            "the install sheet has no {key}: {keys:?}"
        );
    }
    for said in [
        "Not installed",
        "npm install -g @openai/codex",
        "openai.com/codex",
        "Install",
    ] {
        assert!(
            tree_has_name(&sheet, said),
            "the install sheet does not show {said:?}: {:?}",
            tree_names(&sheet)
        );
    }
    std::fs::remove_dir_all(&dir).ok();
}

fn flow_scene(scene: &str, events: serde_json::Value) -> serde_json::Value {
    let dir = scene_directory(scene);
    std::fs::create_dir_all(&dir).unwrap();
    let script = dir.join("actions.json");
    let tree = dir.join("tree.json");
    std::fs::write(&script, serde_json::json!({"events":events}).to_string()).unwrap();
    App::new(raven_rune::headless_spec())
        .args(
            [
                "--scene",
                scene,
                "--script",
                script.to_str().unwrap(),
                "--at",
                "1.50",
                "--tree",
                tree.to_str().unwrap(),
            ]
            .map(str::to_owned),
        )
        .try_run()
        .unwrap();
    let result = serde_json::from_slice(&std::fs::read(tree).unwrap()).unwrap();
    std::fs::remove_dir_all(dir).ok();
    result
}

#[test]
fn export_flow_selects_only_settled_turns_and_warns_before_download() {
    let turns = flow_scene("export", serde_json::json!([]));
    let keys = tree_keys(&turns);
    for key in [
        "export-select-all",
        "export-turn-first",
        "export-turn-live",
        "export-turn-failed",
        "export-selected-count",
    ] {
        assert!(keys.iter().any(|k| k == key), "{key}: {keys:?}");
    }
    let package = flow_scene(
        "export",
        serde_json::json!([
            {"t":0.20,"type":"tap","key":"export-turn-live"},
            {"t":0.40,"type":"tap","key":"export-turn-first"},
            {"t":0.65,"type":"tap","key":"export-next"}
        ]),
    );
    let keys = tree_keys(&package);
    for key in ["export-file-name", "export-warning", "export-back"] {
        assert!(keys.iter().any(|k| k == key), "{key}: {keys:?}");
    }
}

#[test]
fn onboard_full_flow_skips_the_connector_and_requires_embedding_for_sync() {
    let tree = flow_scene(
        "onboard-full",
        serde_json::json!([
            {"t":0.15,"type":"tap","key":"onboard-next"},
            {"t":0.45,"type":"tap","key":"onboard-next"},
            {"t":0.75,"type":"tap","key":"onboard-skip"},
            {"t":1.05,"type":"tap","key":"onboard-sync-local"}
        ]),
    );
    let keys = tree_keys(&tree);
    for key in [
        "onboard-step-2-skipped",
        "onboard-step-3-current",
        "onboard-sync-local",
        "onboard-skip",
        "onboard-finish",
    ] {
        assert!(keys.iter().any(|k| k == key), "{key}: {keys:?}");
    }
    assert!(!tree_has_name(&tree, "Optional"));
    assert!(tree_has_name(&tree, "Start sync"));
    assert!(tree_has_name(&tree, "Coming soon"));
}

#[test]
fn a_stale_agent_card_asks_directly_in_the_confirm_sheet() {
    let dir = std::env::temp_dir().join(format!("raven-rune-agent-stale-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the stale agent directory");
    let tree = dir.join("tree.json");
    let script = dir.join("stale.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.20, "type": "tap", "key": "agent-card-connect-codex"},
            {"t": 0.80, "type": "tap", "key": "confirm-sheet-cancel"}
        ]}"#,
    )
    .expect("write the stale agent script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "agent-stale".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.15,0.55,1.15".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the stale agent script must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the stale agent tree is valid JSON")
    };
    let before = tree_keys(&read(0));
    assert!(before.iter().any(|key| key == "agent-codex"));
    assert!(!before.iter().any(|key| key == "confirm-sheet"));
    let asked = read(1);
    let keys = tree_keys(&asked);
    for key in [
        "confirm-sheet",
        "confirm-sheet-title",
        "confirm-sheet-body",
        "confirm-sheet-ok",
    ] {
        assert!(keys.iter().any(|found| found == key), "{key}: {keys:?}");
    }
    assert!(
        !keys.iter().any(|key| key == "agent-detail"),
        "a stale card asks without opening the sheet first: {keys:?}"
    );
    assert_eq!(
        tree_name(&asked, "confirm-sheet-title").as_deref(),
        Some("Switch transport")
    );
    assert!(
        tree_name(&asked, "confirm-sheet-body").is_some_and(|body| body.contains("codex")
            && body.contains("ACP")
            || body.contains("acp")),
        "the migration question names the agent and the new transport: {:?}",
        tree_name(&asked, "confirm-sheet-body")
    );
    let cancelled = tree_keys(&read(2));
    assert!(cancelled.iter().any(|key| key == "agent-codex"));
    assert!(!cancelled.iter().any(|key| key == "confirm-sheet"));
    assert!(!cancelled.iter().any(|key| key == "agent-detail"));
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_agent_sheet_removes_an_agent_through_the_confirm_sheet() {
    let dir = std::env::temp_dir().join(format!("raven-rune-agent-remove-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the agent remove directory");
    let tree = dir.join("tree.json");
    let script = dir.join("remove.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.15, "type": "tap", "key": "agent-mirasim_claude"},
            {"t": 0.55, "type": "tap", "key": "agent-remove"}
        ]}"#,
    )
    .expect("write the agent remove script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "agent-hub".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.45,0.95".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the agent remove script must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the agent remove tree is valid JSON")
    };
    let sheet = read(0);
    let keys = tree_keys(&sheet);
    assert!(keys.iter().any(|key| key == "agent-detail"));
    assert!(keys.iter().any(|key| key == "agent-remove"));
    let asked = read(1);
    let keys = tree_keys(&asked);
    for key in [
        "confirm-sheet",
        "confirm-sheet-title",
        "confirm-sheet-body",
        "confirm-sheet-ok",
    ] {
        assert!(keys.iter().any(|found| found == key), "{key}: {keys:?}");
    }
    assert_eq!(
        tree_name(&asked, "confirm-sheet-title").as_deref(),
        Some("Remove")
    );
    assert_eq!(
        tree_name(&asked, "confirm-sheet-body").as_deref(),
        Some("Take this agent off the roster?")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_report_problem_severity_opens_as_a_select_with_four_options() {
    let dir = std::env::temp_dir().join(format!("raven-rune-export-select-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the export select directory");
    let tree = dir.join("tree.json");
    let script = dir.join("select.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.20, "type": "tap", "key": "export-severity"},
            {"t": 0.60, "type": "tap", "key": "export-sev-high"}
        ]}"#,
    )
    .expect("write the export select script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "export-report".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.45,0.95".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the export select script must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the export select tree is valid JSON")
    };
    let open = read(0);
    let keys = tree_keys(&open);
    for key in [
        "export-severity",
        "export-severity-list",
        "export-sev-low",
        "export-sev-medium",
        "export-sev-high",
        "export-sev-critical",
        "export-description",
        "export-reporter",
    ] {
        assert!(keys.iter().any(|found| found == key), "{key}: {keys:?}");
    }
    let chosen = read(1);
    let keys = tree_keys(&chosen);
    assert!(!keys.iter().any(|key| key == "export-severity-list"));
    assert!(!keys.iter().any(|key| key == "export-sev-high"));
    assert!(
        tree_names(&chosen).iter().any(|name| name == "High"),
        "the select shows the chosen severity: {:?}",
        tree_names(&chosen)
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_onboarding_provider_form_keeps_validation_errors_inline_and_shows_azure_fields() {
    let dir = std::env::temp_dir().join(format!("raven-rune-onboard-azure-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the onboard azure directory");
    let tree = dir.join("tree.json");
    let script = dir.join("azure.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.15, "type": "tap", "key": "onboard-connect"}
        ]}"#,
    )
    .expect("write the onboard azure script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "onboard-azure".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.10,0.45".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the onboard azure script must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the onboard azure tree is valid JSON")
    };
    let form = read(0);
    let keys = tree_keys(&form);
    for key in [
        "onboard-provider-deployment",
        "onboard-provider-api-version",
        "onboard-connect",
        "onboard-provider-menu",
    ] {
        assert!(keys.iter().any(|found| found == key), "{key}: {keys:?}");
    }
    let asked = read(1);
    let keys = tree_keys(&asked);
    assert!(
        keys.iter().any(|found| found == "onboard-provider-error"),
        "the provider refusal is inline: {keys:?}"
    );
    assert!(
        !keys.iter().any(|found| found == "onboard-error"),
        "the provider refusal is not in the footer: {keys:?}"
    );
    assert_eq!(
        tree_name(&asked, "onboard-provider-error").as_deref(),
        Some("Enter the API key first")
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn closing_a_running_export_asks_in_the_global_confirm_sheet() {
    let dir = std::env::temp_dir().join(format!("raven-rune-export-close-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the export close directory");
    let tree = dir.join("tree.json");
    let script = dir.join("close.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.20, "type": "tap", "key": "export-close"},
            {"t": 0.70, "type": "tap", "key": "confirm-sheet-cancel"}
        ]}"#,
    )
    .expect("write the export close script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "export-working".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.15,0.55,1.05".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the export close script must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the export close tree is valid JSON")
    };
    let page = read(0);
    let keys = tree_keys(&page);
    assert!(keys.iter().any(|key| key == "export-page"));
    assert!(!keys.iter().any(|key| key == "export-close-confirm"));
    assert!(!keys.iter().any(|key| key == "confirm-sheet"));
    let asked = read(1);
    let keys = tree_keys(&asked);
    for key in [
        "confirm-sheet",
        "confirm-sheet-title",
        "confirm-sheet-body",
        "confirm-sheet-cancel",
        "confirm-sheet-ok",
    ] {
        assert!(keys.iter().any(|found| found == key), "{key}: {keys:?}");
    }
    assert_eq!(
        tree_name(&asked, "confirm-sheet-title").as_deref(),
        Some("Stop the export?")
    );
    assert_eq!(
        tree_name(&asked, "confirm-sheet-body").as_deref(),
        Some("The package being written will be discarded.")
    );
    assert_eq!(
        tree_name(&asked, "confirm-sheet-ok").as_deref(),
        Some("Stop")
    );
    let cancelled = read(2);
    let keys = tree_keys(&cancelled);
    assert!(keys.iter().any(|key| key == "export-page"));
    assert!(!keys.iter().any(|key| key == "confirm-sheet"));
    std::fs::remove_dir_all(&dir).ok();
}

fn element_path_opacity(tree: &serde_json::Value, suffix: &str) -> Option<f64> {
    let elements = tree.get("elements")?.as_array()?;
    let element = elements.iter().find(|element| {
        element
            .get("path")
            .and_then(serde_json::Value::as_str)
            .is_some_and(|path| path.ends_with(suffix))
    })?;
    element.get("opacity").and_then(serde_json::Value::as_f64)
}

fn element_opacity(tree: &serde_json::Value, key: &str) -> Option<f64> {
    let elements = tree.get("elements")?.as_array()?;
    let element = elements
        .iter()
        .find(|element| element.get("key").and_then(serde_json::Value::as_str) == Some(key))?;
    element.get("opacity").and_then(serde_json::Value::as_f64)
}

#[test]
fn keyboard_focus_reveals_and_hides_the_message_actions() {
    let dir = std::env::temp_dir().join(format!("raven-rune-focus-actions-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the focus actions directory");
    let tree = dir.join("tree.json");
    let script = dir.join("focus-actions.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.30, "focus_key": "reply-copy-9"},
            {"t": 0.80, "focus_key": "session-demo:plan"},
            {"t": 1.30, "focus_key": "ask-copy-10"},
            {"t": 1.80, "focus_key": "model-chip"},
            {"t": 2.30, "focus_key": "session-menu-demo:plan"}
        ]}"#,
    )
    .expect("write the focus actions script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.20,1.70,2.20,2.70".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted focus actions run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the focus actions tree is valid JSON")
    };
    let focused_reply = read(0);
    assert_eq!(
        element_path_opacity(&focused_reply, "/messages/9/#1"),
        Some(1.0),
        "keyboard focus on the answer copy reveals its footer"
    );
    assert_eq!(
        element_opacity(&focused_reply, "reply-branch-9"),
        Some(1.0),
        "the sibling branch button is revealed with the copy button"
    );
    assert_eq!(
        element_path_opacity(&focused_reply, "/messages/10/#3"),
        Some(0.0),
        "the unanswered message footer stays hidden"
    );
    let left = read(1);
    assert_eq!(
        element_path_opacity(&left, "/messages/9/#1"),
        Some(0.0),
        "leaving the answer hides its footer again"
    );
    let focused_ask = read(2);
    assert_eq!(
        element_path_opacity(&focused_ask, "/messages/10/#3"),
        Some(1.0),
        "keyboard focus on the question copy reveals its footer"
    );
    assert_eq!(
        element_path_opacity(&focused_ask, "/messages/9/#1"),
        Some(0.0),
        "the other message footer stays hidden"
    );
    let left_ask = read(3);
    assert_eq!(
        element_path_opacity(&left_ask, "/messages/10/#3"),
        Some(0.0),
        "leaving the question hides its footer again"
    );
    let focused_row = read(4);
    assert_eq!(
        element_opacity(&focused_row, "session-menu-demo:plan"),
        Some(1.0),
        "keyboard focus on a session row reveals its menu button"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn keyboard_focus_reveals_an_inactive_browser_tab_close() {
    let dir = std::env::temp_dir().join(format!("raven-rune-focus-tab-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the focus tab directory");
    let tree = dir.join("tree.json");
    let script = dir.join("focus-tab.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.30, "focus_key": "browser-tab-1-close"},
            {"t": 0.90, "focus_key": "browser-url"}
        ]}"#,
    )
    .expect("write the focus tab script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "browser".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.30".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted focus tab run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the focus tab tree is valid JSON")
    };
    let focused = read(0);
    assert_eq!(
        element_opacity(&focused, "browser-tab-1-close"),
        Some(1.0),
        "keyboard focus reveals the close button of an inactive tab"
    );
    let left = read(1);
    assert_eq!(
        element_opacity(&left, "browser-tab-1-close"),
        Some(0.0),
        "leaving the tab hides its close button again"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_trajectory_tab_remembers_where_it_was_scrolled() {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-tab-scroll-memory-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the tab scroll memory directory");
    let tree = dir.join("tree.json");
    let script = dir.join("tab-scroll-memory.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.30, "type": "wheel", "key": "trajectory-blocks", "dy": -1500},
            {"t": 0.80, "type": "tap", "key": "trajectory-tab-overview"},
            {"t": 1.30, "type": "tap", "key": "trajectory-tab-messages"}
        ]}"#,
    )
    .expect("write the tab scroll memory script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "bench-block-400".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.70,1.15,1.80".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted tab scroll memory run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the tab scroll memory tree is valid JSON")
    };
    let rows = |tree: &serde_json::Value| -> Vec<String> {
        tree_keys(tree)
            .into_iter()
            .filter(|key| key.starts_with("trajectory-msg-row-"))
            .collect()
    };
    let selected = |tree: &serde_json::Value, key: &str| -> bool {
        tree.get("accessibility")
            .and_then(|accessibility| a11y_node(accessibility, key))
            .and_then(|node| node.get("states"))
            .and_then(serde_json::Value::as_array)
            .is_some_and(|states| {
                states
                    .iter()
                    .filter_map(serde_json::Value::as_str)
                    .any(|state| state == "selected")
            })
    };
    let scrolled = read(0);
    assert!(selected(&scrolled, "trajectory-tab-messages"));
    let first_seen = rows(&scrolled);
    assert!(
        !first_seen.iter().any(|key| key == "trajectory-msg-row-0"),
        "the list scrolled away from the top: {first_seen:?}"
    );
    let overview = read(1);
    assert!(selected(&overview, "trajectory-tab-overview"));
    let returned = read(2);
    assert!(selected(&returned, "trajectory-tab-messages"));
    let second_seen = rows(&returned);
    assert!(
        !second_seen.iter().any(|key| key == "trajectory-msg-row-0"),
        "switching back restores the scroll instead of returning to the top: {second_seen:?}"
    );
    assert!(
        first_seen.iter().any(|key| second_seen.contains(key)),
        "the restored list shows the rows it was scrolled to: {first_seen:?} vs {second_seen:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_double_tap_on_a_trajectory_row_resets_the_zoom() {
    let dir = std::env::temp_dir().join(format!(
        "raven-rune-waterfall-double-tap-{}",
        std::process::id()
    ));
    std::fs::create_dir_all(&dir).expect("create the waterfall double tap directory");
    let tree = dir.join("tree.json");
    let script = dir.join("waterfall-double-tap.json");
    std::fs::write(
        &script,
        r#"{"events": [
            {"t": 0.30, "type": "wheel", "key": "trajectory-waterfall", "dy": -20, "cmd": true},
            {"t": 0.50, "type": "wheel", "key": "trajectory-waterfall", "dy": -20, "cmd": true},
            {"t": 0.90, "type": "tap", "key": "trajectory-wf-turn-main:T1"},
            {"t": 1.20, "type": "tap", "key": "trajectory-wf-turn-main:T1"}
        ]}"#,
    )
    .expect("write the waterfall double tap script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "trajectory-waterfall-long".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.80,1.60".to_owned(),
            "--tree".to_owned(),
            tree.to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the scripted waterfall double tap run must finish");
    let read = |index: usize| -> serde_json::Value {
        let raw = std::fs::read_to_string(dir.join(format!("tree.{index}.json")))
            .unwrap_or_else(|err| panic!("read tree {index}: {err}"));
        serde_json::from_str(&raw).expect("the waterfall double tap tree is valid JSON")
    };
    let zoomed = read(0);
    assert!(
        !control_checked(&zoomed, "trajectory-wf-zoom-fit"),
        "the wheel zoomed the waterfall"
    );
    let reset = read(1);
    assert!(
        control_checked(&reset, "trajectory-wf-zoom-fit"),
        "a double tap on a turn row returns the waterfall to the whole run"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn the_workspace_grip_drags_the_column_inside_its_bounds() {
    let dir = std::env::temp_dir().join(format!("raven-rune-ws-grip-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create the workspace grip directory");
    let script = dir.join("grip.json");
    std::fs::write(
        &script,
        r#"{"events":[{"t":0.20,"type":"tap","key":"ws-toggle"},{"t":0.70,"type":"drag","key":"ws-grip","dx":-80,"dy":0,"dur":0.2}]}"#,
    )
    .expect("write the workspace grip script");
    App::new(raven_rune::headless_spec())
        .args([
            "--scene".to_owned(),
            "demo".to_owned(),
            "--size".to_owned(),
            "1400x900".to_owned(),
            "--script".to_owned(),
            script.to_string_lossy().into_owned(),
            "--tree-at".to_owned(),
            "0.50,1.30".to_owned(),
            "--tree".to_owned(),
            dir.join("tree.json").to_string_lossy().into_owned(),
        ])
        .try_run()
        .expect("the workspace grip run must finish");
    let before: serde_json::Value =
        serde_json::from_slice(&std::fs::read(dir.join("tree.0.json")).unwrap()).unwrap();
    let after: serde_json::Value =
        serde_json::from_slice(&std::fs::read(dir.join("tree.1.json")).unwrap()).unwrap();
    let initial = element_rect(&before, "ws-pane").expect("the workspace pane has a box");
    assert!(
        (initial[2] - 420.0).abs() < 1.0,
        "the workspace pane does not open at 420: {initial:?}"
    );
    assert!(
        tree_keys(&before).iter().any(|key| key == "ws-grip"),
        "the workspace seam has no grip"
    );
    let wider = element_rect(&after, "ws-pane").expect("the workspace pane still has a box");
    assert!(
        (wider[2] - 500.0).abs() < 1.5,
        "dragging the grip left does not widen the pane to 500: {wider:?}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[test]
fn a_task_orb_opens_its_running_step_and_back_keeps_the_graph() {
    run_scene_script(
        "demo",
        r#"[
        {"t":0.1,"type":"tap","key":"subagent-orb-run-1:build"},
        {"t":0.7,"type":"tap","key":"task-back-3"},
        {"t":1.3,"type":"tap","key":"desk-pane-3-solo"},
        {"t":1.9,"type":"tap","key":"task-step-3-check"},
        {"t":2.5,"type":"tap","key":"task-context-3"}
    ]"#,
        "0.5,1.1,2.3,2.9",
        &[
            &["task-record-3", "task-stop-3", "task-back-3"],
            &[
                "task-canvas-3",
                "task-zoom-fit-3",
                "task-zoom-in-3",
                "task-zoom-out-3",
            ],
            &["task-canvas-3", "task-spec-3", "task-instruction-3"],
            &["task-canvas-3", "task-record-3"],
        ],
        &[
            &["tasks-page", "dag-page", "task-file-3-0", "task-canvas-3"],
            &["task-tabs-3"],
            &["task-record-3", "task-stop-3"],
            &["task-spec-3", "task-message-3-0", "task-retry-3"],
        ],
    );
}

fn task_files_scene(state: &mut raven_rune::app::State) {
    use raven_rune::protocol::TaskFile;
    state.demo();
    let task = state
        .task_rows
        .iter_mut()
        .find(|task| task.id == "run-1")
        .unwrap();
    let files = &mut task.nodes[0].files;
    for (name, size) in [
        ("guide.md", Some(1536)),
        ("empty.txt", Some(0)),
        ("README", None),
    ] {
        files.push(TaskFile {
            path: name.into(),
            op: "write".into(),
            size,
            ..Default::default()
        });
    }
    files.extend((1..=40).map(|i| TaskFile {
        path: format!("src/check-{i:02}.rs"),
        op: "edit".into(),
        add: i + 2,
        del: i,
        ..Default::default()
    }));
    state.open_task("dag", "run-1");
    state.desk_solo = state.desk_active;
}

#[test]
fn task_files_fold_inside_two_rows_and_close_outside_six() {
    let mut spec = raven_rune::headless_spec();
    spec.scenes = &[("task-files", task_files_scene)];
    let frames = scene_snapshots(
        spec,
        "task-files",
        serde_json::json!([
            {"t":0.40,"type":"tap","key":"task-more-3"},
            {"t":0.92,"type":"focus_key","focus_key":"task-less-3"},
            {"t":1.00,"type":"key","name":"Enter"}
        ]),
        "0.36,0.55,0.85,1.05,1.50",
    );
    let strip = |i: usize| element_rect(&frames[i], "task-files-strip-3").unwrap();
    let chip = element_rect(&frames[0], "task-file-3-0").unwrap();
    assert!((chip[3] - 29.2).abs() < 0.1);
    assert!((strip(0)[3] - (2.0 * chip[3] + 5.0)).abs() < 0.1);
    assert!((strip(2)[3] - (6.0 * chip[3] + 25.0)).abs() < 0.1);
    for i in [1, 3] {
        assert!(strip(0)[3] < strip(i)[3] && strip(i)[3] < strip(2)[3]);
    }
    let more = element_rect(&frames[0], "task-more-3").unwrap();
    assert!(more[1] + more[3] <= strip(0)[1] + strip(0)[3] + 0.1);
    let less = element_rect(&frames[2], "task-less-3").unwrap();
    assert!((less[1] - strip(2)[1] - strip(2)[3] - 6.0).abs() < 0.1);
    assert!(element_rect(&frames[2], "task-more-3").is_none());
    assert!(element_rect(&frames[4], "task-less-3").is_none());
    assert!(a11y_focused(&frames[4], "task-more-3"));
    let node = |i: usize, key| a11y_node(&frames[i]["accessibility"], key).unwrap();
    let shown = (0..44)
        .take_while(|i| element_rect(&frames[0], &format!("task-file-3-{i}")).is_some())
        .count();
    assert_eq!(
        node(0, "task-more-3")["name"],
        format!("Show {} more files", 44 - shown)
    );
    assert_eq!(
        node(0, "task-more-3")["states"],
        serde_json::json!(["collapsed"])
    );
    assert_eq!(
        node(2, "task-less-3")["states"],
        serde_json::json!(["expanded"])
    );
    assert!(a11y_node(&frames[3]["accessibility"], "task-file-3-0").is_none());
    assert_eq!(node(0, "task-file-3-0")["name"], "guide.md 1.5 KB");
    assert_eq!(node(0, "task-file-3-1")["name"], "empty.txt");
    assert_eq!(node(0, "task-file-3-2")["name"], "README");
    assert_eq!(node(0, "task-file-3-3")["name"], "notes.md +1 \u{2212}1");
    assert_eq!(node(2, "task-less-3")["name"], "Show less \u{b7} 44 files");
}

#[test]
fn reduced_motion_folds_task_files_immediately_after_scrolling() {
    let mut spec = raven_rune::headless_spec();
    spec.scenes = &[("task-files-reduced", |state| {
        task_files_scene(state);
        state.reduce_motion = true;
    })];
    let frames = scene_snapshots(
        spec,
        "task-files-reduced",
        serde_json::json!([
            {"t":0.15,"type":"focus_key","focus_key":"task-more-3"},
            {"t":0.25,"type":"key","name":"Enter"},
            {"t":0.40,"type":"wheel","key":"task-files-strip-3","dy":-1000},
            {"t":0.85,"type":"focus_key","focus_key":"task-less-3"},
            {"t":0.95,"type":"key","name":"Enter"}
        ]),
        "0.30,0.80,1.00",
    );
    let first = |i: usize| element_rect(&frames[i], "task-file-3-0").unwrap()[1];
    let less = |i: usize| element_rect(&frames[i], "task-less-3").unwrap()[1];
    assert!(first(1) < first(0));
    assert_eq!(less(1), less(0));
    assert_eq!(first(2), first(0));
    assert!(element_rect(&frames[2], "task-less-3").is_none());
    assert!(a11y_focused(&frames[2], "task-more-3"));
}
