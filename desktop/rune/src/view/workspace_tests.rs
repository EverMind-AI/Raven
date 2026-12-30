//! Tests for workspace behavior.

use super::{
    JSON_NODE_BUDGET, JsonKey, JsonLeafKind, JsonNode, JsonNodeValue, csv_rows, is_code,
    is_markdown, is_spreadsheet, json_node_open, json_tree, looks_binary,
};

#[test]
fn a_markdown_file_is_read_as_prose() {
    assert!(is_markdown("/work/raven/notes.md"));
    assert!(is_markdown("/work/raven/notes.markdown"));
    assert!(is_markdown("notes.mdx"));
    assert!(!is_markdown("/work/raven/notes.txt"));
    assert!(!is_markdown("/work/raven/README"));
    assert!(!is_markdown("/work/v1.2/notes"));
}

#[test]
fn a_code_file_is_read_as_its_lines() {
    assert!(is_code("/work/raven/main.rs"));
    assert!(is_code("/work/raven/checks.sh"));
    assert!(!is_code("/work/raven/notes.md"));
    assert!(!is_code("/work/raven/README"));
}

fn field_names(node: &JsonNode) -> Vec<String> {
    let JsonNodeValue::Container { entries, .. } = &node.value else {
        panic!("expected a container");
    };
    entries
        .iter()
        .map(|entry| match &entry.key {
            Some(JsonKey::Field(name)) => name.clone(),
            Some(JsonKey::Index(index)) => format!("[{index}]"),
            None => "root".into(),
        })
        .collect()
}

fn leaf(node: &JsonNode) -> (String, JsonLeafKind) {
    let JsonNodeValue::Leaf { text, kind } = &node.value else {
        panic!("expected a leaf");
    };
    (text.clone(), *kind)
}

#[test]
fn a_json_file_is_read_as_its_tree() {
    let tree = json_tree("{\"name\": \"notes.md\", \"tags\": [\"unit\"], \"ready\": true}")
        .expect("the file parses");
    assert_eq!(field_names(&tree), vec!["name", "ready", "tags"]);
    let JsonNodeValue::Container { entries, .. } = &tree.value else {
        panic!("the root is a container");
    };
    assert_eq!(
        leaf(&entries[0]),
        ("\"notes.md\"".to_string(), JsonLeafKind::Str)
    );
    assert_eq!(leaf(&entries[1]), ("true".to_string(), JsonLeafKind::Bool));
    let tags = &entries[2];
    assert_eq!(field_names(tags), vec!["[0]"]);
    let JsonNodeValue::Container {
        array,
        entries: items,
        capped,
    } = &tags.value
    else {
        panic!("tags is an array");
    };
    assert!(array);
    assert!(!capped);
    assert_eq!(leaf(&items[0]), ("\"unit\"".to_string(), JsonLeafKind::Str));
    assert!(json_tree("not a json file").is_none());
}

#[test]
fn the_first_two_levels_open_and_a_reader_can_flip_any_node() {
    assert!(json_node_open(0, false));
    assert!(json_node_open(1, false));
    assert!(!json_node_open(2, false));
    assert!(!json_node_open(0, true));
    assert!(!json_node_open(1, true));
    assert!(json_node_open(2, true));
}

#[test]
fn a_machine_dumped_json_stops_at_the_node_budget() {
    let values: Vec<String> = (0..JSON_NODE_BUDGET + 100)
        .map(|index| index.to_string())
        .collect();
    let content = format!("[{}]", values.join(","));
    let tree = json_tree(&content).expect("the file parses");
    let JsonNodeValue::Container {
        entries, capped, ..
    } = &tree.value
    else {
        panic!("the root is an array");
    };
    assert_eq!(entries.len(), JSON_NODE_BUDGET - 1);
    assert!(capped);
    let oversized = format!("[{}]", "1".repeat(2 * 1024 * 1024 + 1));
    assert!(json_tree(&oversized).is_none());
}

#[test]
fn a_spreadsheet_is_read_as_its_rows() {
    assert!(is_spreadsheet("/work/raven/release.csv"));
    assert!(is_spreadsheet("/work/raven/release.tsv"));
    assert!(!is_spreadsheet("/work/raven/notes.md"));
    let rows = csv_rows("/work/raven/release.csv", "name,size\nnotes.md,1284\n");
    assert_eq!(
        rows,
        vec![
            vec!["name".to_string(), "size".to_string()],
            vec!["notes.md".to_string(), "1284".to_string()],
        ]
    );
    let rows = csv_rows("/work/raven/release.tsv", "name\tsize\nnotes.md\t1284\n");
    assert_eq!(rows[1], vec!["notes.md".to_string(), "1284".to_string()]);
}

#[test]
fn a_file_that_is_not_text_says_so() {
    assert!(looks_binary("a\0b"));
    assert!(looks_binary("\u{fffd}\u{fffd}ab"));
    assert!(!looks_binary("plain text"));
}
