//! The trajectory view: the page's shell, the floating details card, its
//! overview and block tabs, the files and message lists, and the shared
//! renderers the overview previews use.

use std::sync::Arc;

use super::*;
use crate::app::trajectory as model;
use crate::app::trajectory::words;
use crate::app::{TRAJECTORY_CHILD_CHUNK, TRAJECTORY_JSON_OPEN_DEPTH};
use crate::protocol::TrajectoryDetail;

const TAG_TEXT: f32 = 11.0;
const PANE_TEXT: f32 = 12.5;
const TRAJ_GLASS: Tone = Tone::rgba(0xffffff, 0.85, 0x222222, 0.58);
const TRAJ_EDGE: Tone = Tone::rgba(0xffffff, 0.72, 0xffffff, 0.07);

fn tw(key: &str, fallback: &str) -> String {
    shared_word(key, fallback)
}

fn tf(key: &str, fallback: &str, args: &[(&str, &str)]) -> String {
    shared_fill(key, fallback, args)
}

fn word_or_code(key: Option<&str>, code: &str) -> String {
    key.and_then(|key| crate::i18n::shared(key))
        .unwrap_or_else(|| code.to_owned())
}

// -- palette -------------------------------------------------------------

fn kind_tag_tones(kind: &str) -> (Tone, Tone) {
    match words::kind_slug(kind) {
        "user-input" => (
            Tone::pair(0xe3efdc, 0x243a1c),
            Tone::pair(0x2f6a1f, 0x9fd48a),
        ),
        "turn-end" => (
            Tone::pair(0xcfe4c4, 0x2d4a22),
            Tone::pair(0x245317, 0xb6e3a3),
        ),
        "llm-input" => (
            Tone::pair(0xdde8f7, 0x22314a),
            Tone::pair(0x2c5aa0, 0x9dbdf0),
        ),
        "llm-output" => (
            Tone::pair(0xc6d8f2, 0x2a3f63),
            Tone::pair(0x1f4480, 0xb7d0f7),
        ),
        "llm-thinking" => (
            Tone::pair(0xf3e8c8, 0x46391a),
            Tone::pair(0x8a6a12, 0xe8cf6a),
        ),
        "tool-input" => (
            Tone::pair(0xebe0f5, 0x37284d),
            Tone::pair(0x6a3fa0, 0xc9aef2),
        ),
        "tool-output" => (
            Tone::pair(0xdccbee, 0x45336a),
            Tone::pair(0x512a84, 0xd9c5f7),
        ),
        _ => (
            Tone::pair(0xececec, 0x343434),
            Tone::pair(0x5c5c5c, 0xb0b0b0),
        ),
    }
}

fn kind_tag(kind: &str) -> El {
    let (bg, fg) = kind_tag_tones(kind);
    let said = words::kind_label(kind);
    row()
        .h(18.0)
        .px(8.0)
        .center()
        .radius(9.0)
        .fill(color(bg))
        .child(
            label(said.as_str(), TAG_TEXT, 400.0, fg)
                .font(TextStyle::new(TAG_TEXT, 400.0).lh(16.0)),
        )
}

fn status_tone(status: &str) -> Tone {
    match status {
        "error" => super::theme::CLAY,
        "running" => super::theme::AMBER,
        "cancelled" | "unknown" => MUTED,
        _ => TEXT,
    }
}

// -- shared renderers ----------------------------------------------------

pub(super) fn trajectory_block_copy_text(renderer: &str, data: &Value) -> String {
    let pretty = |value: &Value| serde_json::to_string_pretty(value).unwrap_or_default();
    match renderer {
        "text" => match data {
            Value::String(text) => text.clone(),
            _ => data
                .get("text")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_owned(),
        },
        "json" => pretty(data.get("value").unwrap_or(data)),
        "key_values" | "messages" | "items" | "references" => {
            pretty(data.get("items").unwrap_or(&Value::Array(Vec::new())))
        }
        _ => pretty(data),
    }
}

fn text_view(body: &str) -> El {
    if body.is_empty() {
        return label(
            tw("gui.trajectory.details.empty_string", "(empty string)").as_str(),
            12.5,
            400.0,
            FAINT,
        )
        .font(TextStyle::new(12.5, 400.0).italic().lh(18.75));
    }
    text(body)
        .font(TextStyle::new(12.0, 400.0).mono().lh(18.6))
        .color(color(TEXT))
        .wrap_anywhere()
        .selectable(true)
        .w_full()
}

fn placeholder_text(value: &Value) -> Option<String> {
    let map = value.as_object()?;
    if map.get("$oversize") == Some(&Value::Bool(true)) {
        let bytes = map
            .get("bytes")
            .and_then(Value::as_u64)
            .map(|n| n.to_string())
            .unwrap_or_else(|| "?".into());
        return Some(tf(
            "gui.trajectory.details.oversize",
            "Too large to show ({bytes} bytes)",
            &[("bytes", &bytes)],
        ));
    }
    if map.get("$depth_truncated") == Some(&Value::Bool(true)) {
        return Some(tw(
            "gui.trajectory.details.depth_truncated",
            "Deeper levels not shown",
        ));
    }
    None
}

fn scalar_view(value: &Value) -> El {
    let none_label = |said: &str| {
        label(said, 12.5, 400.0, FAINT).font(TextStyle::new(12.5, 400.0).italic().lh(18.75))
    };
    match value {
        Value::String(text) if text.is_empty() => {
            none_label(tw("gui.trajectory.details.empty_string", "(empty string)").as_str())
        }
        Value::String(text) => label(text.as_str(), 12.5, 400.0, TEXT)
            .font(TextStyle::new(12.5, 400.0).lh(18.75))
            .wrap_anywhere(),
        Value::Null => none_label("null"),
        Value::Bool(flag) => mono_label(if *flag { "true" } else { "false" }, 12.5, 400.0, SKY)
            .font(TextStyle::new(12.5, 400.0).mono().lh(18.75)),
        Value::Number(number) => mono_label(number.to_string().as_str(), 12.5, 400.0, SKY)
            .font(TextStyle::new(12.5, 400.0).mono().lh(18.75)),
        other => label(json_value(other).as_str(), 12.5, 400.0, TEXT).wrap_anywhere(),
    }
}

fn trajectory_json_value(
    state: &State,
    path: String,
    name: Option<&str>,
    value: &Value,
    depth: usize,
) -> El {
    if let Some(said) = placeholder_text(value) {
        return row()
            .w_full()
            .pl(depth as f32 * 16.0)
            .gap(6.0)
            .child(match name {
                Some(name) => mono_label(
                    crate::i18n::fill("{name}:", &[("name", name)]).as_str(),
                    11.5,
                    450.0,
                    MUTED,
                ),
                None => el(),
            })
            .child(label(said.as_str(), 11.5, 450.0, FAINT).wrap_anywhere());
    }
    let container: Option<(Vec<(String, String, &Value)>, String)> = match value {
        Value::Object(map) => {
            let entries: Vec<(String, String, &Value)> = map
                .iter()
                .filter(|(key, _)| key.as_str() != "$more_keys")
                .enumerate()
                .map(|(index, (key, child))| (index.to_string(), key.clone(), child))
                .collect();
            let count = entries.len();
            Some((entries, format!("{{{count}}}")))
        }
        Value::Array(items) => {
            let entries: Vec<(String, String, &Value)> = items
                .iter()
                .enumerate()
                .map(|(index, child)| (index.to_string(), index.to_string(), child))
                .collect();
            let count = entries.len();
            Some((entries, format!("[{count}]")))
        }
        _ => None,
    };
    let Some((children, shape)) = container else {
        return row()
            .w_full()
            .pl(depth as f32 * 16.0)
            .gap(6.0)
            .child(match name {
                Some(name) => mono_label(
                    crate::i18n::fill("{name}:", &[("name", name)]).as_str(),
                    11.5,
                    450.0,
                    MUTED,
                ),
                None => el(),
            })
            .child(scalar_view(value));
    };
    let count = children.len();
    let shown = state
        .trajectory_json_shown
        .get(&path)
        .copied()
        .unwrap_or(TRAJECTORY_CHILD_CHUNK)
        .min(count);
    let open = state
        .trajectory_json_folds
        .get(&path)
        .copied()
        .unwrap_or(depth < TRAJECTORY_JSON_OPEN_DEPTH);
    let caret = if open { "\u{25be}" } else { "\u{25b8}" };
    let header_text = match name {
        Some(name) => format!("{caret} {name}: {shape}"),
        None => format!("{caret} {shape}"),
    };
    let toggle_path = path.clone();
    let mut fold_header = row()
        .key(format!("trajectory-json-fold-{path}"))
        .role("button")
        .label(header_text.as_str())
        .focusable(true)
        .w_full()
        .pl(depth as f32 * 16.0)
        .gap(2.0)
        .radius(3.0)
        .hover_fill(color(WASH))
        .on_press(move |s: &mut State| s.set_trajectory_json_fold(&toggle_path, !open));
    if let Some(name) = name {
        fold_header = fold_header
            .child(label(caret, 11.0, 450.0, FAINT))
            .child(mono_label(name, 11.5, 450.0, MUTED))
            .child(mono_label(shape.as_str(), 11.5, 450.0, FAINT));
    } else {
        fold_header = fold_header
            .child(label(caret, 11.0, 450.0, FAINT))
            .child(mono_label(shape.as_str(), 11.5, 450.0, FAINT));
    }
    let mut outer = col().w_full().gap(1.0).child(fold_header);
    if open {
        let mut kids = col().w_full().gap(1.0);
        for (child_key, display_name, child) in children.iter().take(shown) {
            let child_path = format!("{path}/{child_key}");
            kids = kids.child(trajectory_json_value(
                state,
                child_path,
                Some(display_name.as_str()),
                child,
                depth + 1,
            ));
        }
        if let Some(map) = value.as_object()
            && let Some(more) = map
                .get("$more_keys")
                .and_then(Value::as_u64)
                .filter(|n| *n > 0)
        {
            let said = tf(
                "gui.trajectory.details.more_keys",
                "{n} more keys",
                &[("n", &more.to_string())],
            );
            kids =
                kids.child(label(said.as_str(), 11.0, 450.0, FAINT).pl((depth + 1) as f32 * 16.0));
        }
        if count > shown {
            let rest = count - shown;
            let n = TRAJECTORY_CHILD_CHUNK.min(rest);
            let title = tf(
                "gui.trajectory.details.more_children",
                "Show {n} more of {rest}",
                &[("n", &n.to_string()), ("rest", &rest.to_string())],
            );
            let more_path = path.clone();
            kids = kids.child(
                caption_button(
                    &format!("trajectory-json-more-{path}"),
                    title.as_str(),
                    true,
                    move |s: &mut State| {
                        s.show_more_trajectory_json(&more_path, shown + TRAJECTORY_CHILD_CHUNK)
                    },
                )
                .pl((depth + 1) as f32 * 16.0),
            );
        }
        outer = outer.child(kids);
    }
    outer
}

fn json_view(state: &State, path: &str, key: &str, value: &Value, depth: usize) -> El {
    col()
        .key(key)
        .w_full()
        .gap(1.0)
        .child(trajectory_json_value(
            state,
            path.to_owned(),
            None,
            value,
            depth,
        ))
}

fn kv_string(rows: &[Value], key: &str) -> Option<String> {
    rows.iter()
        .filter_map(Value::as_object)
        .find(|map| map.get("key").and_then(Value::as_str) == Some(key))
        .and_then(|map| map.get("value"))
        .and_then(Value::as_str)
        .map(str::to_owned)
}

fn entry_by_id<'a>(state: &'a State, id: &str) -> Option<&'a TrajectoryEntry> {
    state
        .trajectory_entries
        .as_ref()?
        .iter()
        .find(|entry| entry.entry_id == id)
}

fn entry_by_span<'a>(state: &'a State, trace: &str, span: &str) -> Option<&'a TrajectoryEntry> {
    if trace.is_empty() || span.is_empty() {
        return None;
    }
    state
        .trajectory_entries
        .as_ref()?
        .iter()
        .find(|entry| entry.trace_id == trace && entry.span_id == span)
}

fn relation_link(key: String, target: Option<&TrajectoryEntry>, text: String) -> El {
    match target {
        Some(entry) => {
            let id = entry.entry_id.clone();
            let revision = entry.revision;
            row()
                .key(key)
                .role("button")
                .label(text.as_str())
                .focusable(true)
                .h(20.0)
                .px(4.0)
                .center()
                .radius(4.0)
                .hover_fill(color(WASH))
                .child(
                    label(text.as_str(), 11.5, 450.0, LINK)
                        .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
                        .wrap_anywhere(),
                )
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    s.pick_trajectory_entry(&id, revision, tx)
                })
        }
        None => label(text.as_str(), 11.5, 450.0, MUTED)
            .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
            .wrap_anywhere(),
    }
}

fn kv_value(state: &State, block_id: &str, index: usize, item: &Value, items: &[Value]) -> El {
    let Some(map) = item.as_object() else {
        return json_view(
            state,
            &format!("{block_id}:kv:{index}"),
            &format!("trajectory-kv-{index}"),
            item,
            0,
        );
    };
    let key = map.get("key").and_then(Value::as_str).unwrap_or_default();
    if key == "$omitted" {
        let n = map.get("value").and_then(Value::as_u64).unwrap_or(0);
        let said = tf(
            "gui.trajectory.details.omitted_n",
            "{n} more not shown",
            &[("n", &n.to_string())],
        );
        return label(said.as_str(), 11.0, 450.0, FAINT);
    }
    let value = map.get("value").unwrap_or(&Value::Null);
    if block_id == "relations" {
        let how = words::relation_link_kind(key);
        if how == Some("entry")
            && let Value::Array(entries) = value
        {
            let mut links = col().w_full().gap(2.0).grow(1.0);
            for (at, item) in entries.iter().enumerate() {
                let cell = match item.as_str() {
                    Some(id) => relation_link(
                        format!("trajectory-rel-{index}-{at}"),
                        entry_by_id(state, id),
                        id.to_owned(),
                    ),
                    None => scalar_view(item),
                };
                links = links.child(cell);
            }
            return links;
        }
        if (how == Some("span") || how == Some("dispatched"))
            && let Some(span) = value.as_str()
        {
            let trace = if how == Some("span") {
                kv_string(items, "trace_id").unwrap_or_default()
            } else {
                kv_string(items, "trace.dispatched_in_trace_id").unwrap_or_default()
            };
            let target = entry_by_span(state, &trace, span);
            return relation_link(format!("trajectory-rel-{index}"), target, span.to_owned());
        }
    }
    if let Some(said) = placeholder_text(value) {
        return row().w_full().gap(6.0).child(
            label(said.as_str(), 11.5, 400.0, FAINT)
                .font(TextStyle::new(11.5, 400.0).italic().lh(17.25))
                .wrap_anywhere(),
        );
    }
    if block_id == "timing"
        && matches!(key, "duration_ms" | "charged_ms")
        && let Some(number) = value.as_i64()
    {
        let said = format!("{number} ms ({})", model::format_duration(number));
        return mono_label(said.as_str(), 11.5, 450.0, SKY);
    }
    if block_id == "timing"
        && key == "timing_basis"
        && let Some(basis) = value.as_str()
    {
        let note = words::basis_key(basis)
            .and_then(|key| crate::i18n::shared(key))
            .unwrap_or_default();
        return row()
            .w_full()
            .min_w(0.0)
            .gap(8.0)
            .items_start()
            .child(
                label(basis, 12.5, 400.0, TEXT)
                    .font(TextStyle::new(12.5, 400.0).lh(18.75))
                    .wrap_anywhere(),
            )
            .child(
                label(note.as_str(), 12.5, 400.0, MUTED)
                    .font(TextStyle::new(12.5, 400.0).lh(18.75))
                    .grow(1.0)
                    .min_w(0.0)
                    .wrap_anywhere(),
            );
    }
    match value {
        Value::Array(_) | Value::Object(_) => json_view(
            state,
            &format!("{block_id}:kv:{index}"),
            &format!("trajectory-kv-{index}-value"),
            value,
            0,
        )
        .grow(1.0),
        _ => scalar_view(value),
    }
}

fn source_label(source: &str) -> Option<&'static str> {
    match source {
        "derived" => Some("gui.trajectory.details.source_derived"),
        "attribute" => Some("gui.trajectory.details.source_attribute"),
        "artifact" => Some("gui.trajectory.details.source_artifact"),
        _ => None,
    }
}

fn key_values_view(state: &State, block_id: &str, items: &[Value]) -> El {
    let rows: Vec<&Value> = items.iter().filter(|item| item.is_object()).collect();
    if rows.is_empty() {
        return label(
            tw("gui.trajectory.details.empty_list", "(empty list)").as_str(),
            12.5,
            400.0,
            FAINT,
        )
        .font(TextStyle::new(12.5, 400.0).italic().lh(18.75));
    }
    let mut list = col().w_full().gap(5.0);
    for (index, item) in rows.iter().enumerate() {
        let map = item.as_object().expect("row is an object");
        if map.get("key").and_then(Value::as_str) == Some("$omitted") {
            let n = map.get("value").and_then(Value::as_u64).unwrap_or(0);
            let said = tf(
                "gui.trajectory.details.omitted_n",
                "{n} more not shown",
                &[("n", &n.to_string())],
            );
            list = list.child(label(said.as_str(), 11.0, 450.0, FAINT));
            continue;
        }
        let key = map.get("key").and_then(Value::as_str).unwrap_or_default();
        let display_key = if block_id == "timing" {
            words::timing_label_key(key)
                .and_then(|key| crate::i18n::shared(key))
                .unwrap_or_else(|| key.to_owned())
        } else {
            key.to_owned()
        };
        let value = map.get("value").unwrap_or(&Value::Null);
        let relation = block_id == "relations";
        let cell = if relation {
            // The value of a relation is rendered with the relation table so
            // the raw items are still at hand.
            kv_row_value(state, block_id, index, item, items)
        } else {
            kv_value(state, block_id, index, item, items)
        };
        let mut value_col = row()
            .w_full()
            .min_w(0.0)
            .gap(8.0)
            .items_start()
            .child(cell.grow(1.0).min_w(0.0));
        if let Some(source) = map.get("source").and_then(Value::as_str)
            && let Some(key) = source_label(source)
        {
            let said = crate::i18n::shared(key).unwrap_or_else(|| source.to_owned());
            value_col = value_col.child(
                label(said.as_str(), 10.5, 400.0, FAINT)
                    .font(TextStyle::new(10.5, 400.0).lh(15.75)),
            );
        }
        let _ = value;
        list = list.child(
            row()
                .key(format!("trajectory-kv-{index}"))
                .w_full()
                .min_w(0.0)
                .items_start()
                .gap(12.0)
                .child(
                    label(display_key.as_str(), 12.5, 400.0, MUTED)
                        .font(TextStyle::new(12.5, 400.0).lh(18.75))
                        .w_frac(0.4)
                        .min_w(96.0)
                        .max_w(320.0)
                        .shrink_by(0.0)
                        .truncate(),
                )
                .child(value_col.grow(1.0)),
        );
    }
    list
}

fn kv_row_value(state: &State, block_id: &str, index: usize, item: &Value, items: &[Value]) -> El {
    kv_value(state, block_id, index, item, items)
}

fn kv_number(items: &[Value], key: &str) -> Option<f64> {
    items
        .iter()
        .filter_map(Value::as_object)
        .find(|map| map.get("key").and_then(Value::as_str) == Some(key))
        .and_then(|map| map.get("value"))
        .and_then(Value::as_f64)
}

fn number_text(value: f64) -> String {
    if value.fract() == 0.0 {
        format!("{}", value as i64)
    } else {
        format!("{value}")
    }
}

fn usage_view(items: &[Value]) -> El {
    let fresh = kv_number(items, "input_tokens");
    let read = kv_number(items, "cache_read_tokens");
    let write = kv_number(items, "cache_write_tokens");
    let total = kv_number(items, "total_tokens");
    let input = fresh.map(|fresh| fresh + read.unwrap_or(0.0) + write.unwrap_or(0.0));
    let output = kv_number(items, "output_tokens");
    let reasoning = kv_number(items, "reasoning_tokens");
    let cost = kv_number(items, "cost_total");
    let label_of = |row: &str| {
        words::usage_label_key(row)
            .and_then(|key| crate::i18n::shared(key))
            .unwrap_or_else(|| row.to_owned())
    };
    let unknown = label_of("unknown");
    let not_recorded = label_of("not_recorded");
    let count = |n: Option<f64>| n.map(number_text).unwrap_or_else(|| not_recorded.clone());
    let output_text = match output {
        None => unknown.clone(),
        Some(output) => match reasoning {
            Some(reasoning) if reasoning != 0.0 => format!(
                "{} ({} {})",
                number_text(output),
                label_of("reasoning"),
                number_text(reasoning)
            ),
            _ => number_text(output),
        },
    };
    let lines = [
        (
            "total",
            total.map(number_text).unwrap_or_else(|| unknown.clone()),
        ),
        (
            "input",
            input.map(number_text).unwrap_or_else(|| unknown.clone()),
        ),
        ("cache_read", count(read)),
        ("cache_write", count(write)),
        ("output", output_text),
        (
            "cost",
            cost.map(|cost| format!("${cost}"))
                .unwrap_or_else(|| "\u{2014}".into()),
        ),
    ];
    let mut list = col().key("trajectory-usage").w_full().gap(5.0);
    for (row_key, text) in lines {
        list = list.child(
            row()
                .key(format!("trajectory-usage-{row_key}"))
                .w_full()
                .items_start()
                .gap(12.0)
                .child(
                    label(label_of(row_key).as_str(), 12.5, 400.0, MUTED)
                        .font(TextStyle::new(12.5, 400.0).lh(18.75))
                        .w_frac(0.4)
                        .min_w(96.0)
                        .max_w(320.0)
                        .shrink_by(0.0)
                        .wrap_anywhere(),
                )
                .child(
                    mono_label(text.as_str(), 12.5, 400.0, SKY)
                        .font(TextStyle::new(12.5, 400.0).mono().lh(18.75)),
                ),
        );
    }
    list
}

fn skill_use_view(state: &State, items: &[Value]) -> El {
    let rows: Vec<&Value> = items.iter().filter(|item| item.is_object()).collect();
    if rows.is_empty() {
        return label(
            tw("gui.trajectory.details.empty_list", "(empty list)").as_str(),
            12.5,
            400.0,
            FAINT,
        )
        .font(TextStyle::new(12.5, 400.0).italic().lh(18.75));
    }
    let used_word = tw("gui.trajectory.details.skill_used", "Used");
    let unused_word = tw("gui.trajectory.details.skill_unused", "Not used");
    let mut list = col().key("trajectory-skill-use").w_full().gap(4.0);
    for (index, item) in rows.iter().enumerate() {
        let map = item.as_object().expect("row is an object");
        let used = map.get("used").and_then(Value::as_bool) == Some(true);
        let name = map
            .get("name")
            .and_then(Value::as_str)
            .filter(|name| !name.is_empty());
        let id = map.get("id").map(json_value).unwrap_or_default();
        let title = name.map(str::to_owned).unwrap_or(id);
        list = list.child(
            row()
                .key(format!("trajectory-skill-{index}"))
                .w_full()
                .center_y()
                .gap(10.0)
                .padding(6.0)
                .radius(6.0)
                .border_sides([1.0; 4], color(LINE_SOFT))
                .child(
                    label(title.as_str(), 12.0, 500.0, if used { TEXT } else { MUTED })
                        .grow(1.0)
                        .truncate(),
                )
                .child(label(
                    if used {
                        used_word.as_str()
                    } else {
                        unused_word.as_str()
                    },
                    11.0,
                    450.0,
                    if used { MOSS } else { MUTED },
                )),
        );
    }
    let _ = state;
    list
}

fn message_item(state: &State, item: &Value, index: usize, base: &str) -> El {
    let key = format!("{base}-{index}");
    if let Some(placeholder) = placeholder_text(item) {
        return col()
            .key(key.as_str())
            .w_full()
            .py(8.0)
            .px(10.0)
            .gap(4.0)
            .radius(8.0)
            .border_sides([1.0; 4], color(LINE_SOFT))
            .child(
                label(placeholder.as_str(), 11.5, 400.0, FAINT)
                    .font(TextStyle::new(11.5, 400.0).italic().lh(17.25)),
            );
    }
    let Some(map) = item.as_object() else {
        return row()
            .key(key.as_str())
            .w_full()
            .py(8.0)
            .px(10.0)
            .radius(8.0)
            .border_sides([1.0; 4], color(LINE_SOFT))
            .child(scalar_view(item));
    };
    let meta: Vec<String> = ["role", "name", "tool_call_id", "id"]
        .iter()
        .filter_map(|key| {
            map.get(*key)
                .and_then(Value::as_str)
                .map(|value| format!("{key}: {value}"))
        })
        .collect();
    let mut entry = col()
        .key(key.as_str())
        .w_full()
        .min_w(0.0)
        .py(8.0)
        .px(10.0)
        .gap(4.0)
        .radius(8.0)
        .border_sides([1.0; 4], color(LINE_SOFT));
    if !meta.is_empty() {
        entry = entry.child(
            label(meta.join(" \u{b7} ").as_str(), 11.0, 400.0, MUTED)
                .font(TextStyle::new(11.0, 400.0).mono().lh(16.5))
                .wrap_anywhere(),
        );
    }
    match map.get("content") {
        Some(Value::String(text)) => {
            entry = entry.child(text_view(text));
        }
        Some(content) => {
            entry = entry.child(json_view(
                state,
                &format!("{base}:{index}:content"),
                &format!("{base}-{index}-content"),
                content,
                0,
            ));
        }
        None => {}
    }
    let rest: Map<String, Value> = map
        .iter()
        .filter(|(key, _)| {
            !matches!(
                key.as_str(),
                "role" | "name" | "tool_call_id" | "id" | "content"
            )
        })
        .map(|(key, value)| (key.clone(), value.clone()))
        .collect();
    if !rest.is_empty() {
        entry = entry.child(json_view(
            state,
            &format!("{base}:{index}:rest"),
            &format!("{base}-{index}-rest"),
            &Value::Object(rest),
            0,
        ));
    }
    entry
}

fn item_head(item: &Value) -> Option<&str> {
    let map = item.as_object()?;
    ["name", "title", "id", "key"]
        .iter()
        .find_map(|key| map.get(*key).and_then(Value::as_str))
}

fn item_view(state: &State, item: &Value, index: usize, base: &str) -> El {
    let key = format!("{base}-{index}");
    if let Some(placeholder) = placeholder_text(item) {
        return col()
            .key(key.as_str())
            .w_full()
            .padding(6.0)
            .radius(6.0)
            .border_sides([1.0; 4], color(LINE_SOFT))
            .child(label(placeholder.as_str(), 11.5, 450.0, FAINT));
    }
    if !item.is_object() && !item.is_array() {
        return row()
            .key(key.as_str())
            .w_full()
            .padding(6.0)
            .radius(6.0)
            .border_sides([1.0; 4], color(LINE_SOFT))
            .child(scalar_view(item));
    }
    let mut entry = col()
        .key(key.as_str())
        .w_full()
        .padding(6.0)
        .gap(2.0)
        .radius(6.0)
        .border_sides([1.0; 4], color(LINE_SOFT));
    if let Some(head) = item_head(item) {
        entry = entry.child(label(head, 12.0, 500.0, TEXT).wrap_anywhere());
    }
    entry.child(json_view(
        state,
        &format!("{base}:item:{index}"),
        &format!("{base}-{index}-json"),
        item,
        0,
    ))
}

fn reference_view(item: &Value, index: usize, base: &str) -> El {
    let key = format!("{base}-{index}");
    let Some(map) = item.as_object() else {
        return row()
            .key(key.as_str())
            .w_full()
            .padding(6.0)
            .radius(6.0)
            .border_sides([1.0; 4], color(LINE_SOFT))
            .child(scalar_view(item));
    };
    let key_text = map.get("key").and_then(Value::as_str).unwrap_or_default();
    let reference = match map.get("ref") {
        Some(Value::String(text)) => text.clone(),
        Some(Value::Number(number)) => number.to_string(),
        _ => String::new(),
    };
    let kind = map.get("kind").and_then(Value::as_str).unwrap_or_default();
    row()
        .key(key.as_str())
        .w_full()
        .min_w(0.0)
        .padding(6.0)
        .gap(8.0)
        .radius(6.0)
        .border_sides([1.0; 4], color(LINE_SOFT))
        .child(mono_label(key_text, 11.5, 450.0, MUTED).w(100.0).truncate())
        .child(
            label(reference.as_str(), 11.5, 450.0, TEXT)
                .font(TextStyle::new(11.5, 450.0).mono().lh(16.0))
                .grow(1.0)
                .min_w(0.0)
                .wrap_anywhere(),
        )
        .child(label(kind, 11.0, 450.0, FAINT))
}

fn list_view(state: &State, renderer: &str, items: &[Value], offset: usize, key_base: &str) -> El {
    if items.is_empty() {
        return label(
            tw("gui.trajectory.details.empty_list", "(empty list)").as_str(),
            12.5,
            400.0,
            FAINT,
        )
        .font(TextStyle::new(12.5, 400.0).italic().lh(18.75));
    }
    let mut list = col().w_full().gap(6.0);
    for (index, item) in items.iter().enumerate() {
        let at = offset + index;
        list = list.child(match renderer {
            "messages" => message_item(state, item, at, key_base),
            "references" => reference_view(item, at, key_base),
            _ => item_view(state, item, at, key_base),
        });
    }
    list
}

fn preview_view(state: &State, block: &TrajectoryBlockDescriptor, key_base: &str) -> Option<El> {
    let preview = block.preview.as_ref()?;
    if block.id == "outline" {
        return None;
    }
    match block.renderer.as_str() {
        "text" => {
            let text = match preview {
                Value::String(text) => text.clone(),
                other => serde_json::to_string(other).unwrap_or_default(),
            };
            Some(col().w_full().child(text_view(text.as_str())))
        }
        "json" => Some(json_view(
            state,
            &format!("{key_base}-preview"),
            &format!("{key_base}-preview"),
            preview,
            0,
        )),
        "key_values" => {
            let items = preview.as_array().cloned().unwrap_or_default();
            Some(key_values_view(state, &block.id, &items))
        }
        "messages" | "items" | "references" => {
            let items = preview.as_array().cloned().unwrap_or_default();
            Some(list_view(
                state,
                &block.renderer,
                &items,
                0,
                &format!("trajectory-{key_base}-preview"),
            ))
        }
        _ => None,
    }
}

// -- overview ------------------------------------------------------------

fn info_row(key: &str, label_text: &str, value: El) -> El {
    row()
        .key(key)
        .w_full()
        .min_w(0.0)
        .items_start()
        .gap(10.0)
        .child(
            label(label_text, 12.5, 400.0, MUTED)
                .font(TextStyle::new(12.5, 400.0).lh(18.75))
                .w(72.0),
        )
        .child(
            row()
                .grow(1.0)
                .min_w(0.0)
                .flex_wrap()
                .center_y()
                .gaps(6.0, 10.0)
                .child(value),
        )
}

fn overview_view(state: &State, detail: &TrajectoryDetail) -> El {
    let mut body = col()
        .key("trajectory-overview")
        .w_full()
        .min_w(0.0)
        .gap(20.0);
    let type_label = tw("gui.trajectory.details.type_label", "Type");
    let kind_text = words::kind_label(&detail.kind);
    let mut type_value = row().center_y().gap(8.0);
    if !detail.kind.is_empty() {
        type_value = type_value.child(kind_tag(&detail.kind));
    }
    if !detail.span_name.is_empty() && detail.kind != kind_text {
        type_value = type_value.child(
            label(&detail.span_name, 11.5, 400.0, MUTED)
                .font(TextStyle::new(11.5, 400.0).lh(17.25)),
        );
    }
    let status_label = tw("gui.trajectory.details.status_label", "Status");
    let status_text = word_or_code(
        words::status_key(&detail.operation_status),
        &detail.operation_status,
    );
    let evidence: Vec<String> = detail
        .status_evidence
        .iter()
        .map(|code| word_or_code(words::evidence_key(code), code))
        .collect();
    let mut status_value = row().center_y().gap(8.0).child(
        label(
            status_text.as_str(),
            12.5,
            400.0,
            status_tone(&detail.operation_status),
        )
        .font(TextStyle::new(12.5, 400.0).lh(18.75)),
    );
    if !evidence.is_empty() {
        status_value = status_value.child(
            label(evidence.join(", ").as_str(), 11.5, 400.0, MUTED)
                .font(TextStyle::new(11.5, 400.0).lh(17.25))
                .wrap_anywhere(),
        );
    }
    let sections: Vec<&TrajectoryBlockDescriptor> = detail
        .blocks
        .iter()
        .filter(|block| !words::INTERNAL_BLOCKS.contains(&block.id.as_str()))
        .collect();
    let has_timing = sections.iter().any(|block| block.id == "timing");
    let event_time = if has_timing {
        None
    } else {
        entry_by_id(state, &detail.entry_id).map(|entry| entry.event_time.clone())
    };
    let mut info = col().key("trajectory-info").w_full().gap(6.0);
    info = info
        .child(info_row(
            "trajectory-info-type",
            type_label.as_str(),
            type_value,
        ))
        .child(info_row(
            "trajectory-info-status",
            status_label.as_str(),
            status_value,
        ));
    if let Some(event_time) = event_time {
        info = info.child(info_row(
            "trajectory-info-time",
            tw("gui.trajectory.timing.event_time", "Event time").as_str(),
            mono_label(event_time.as_str(), 11.5, 400.0, TEXT)
                .font(TextStyle::new(11.5, 400.0).mono().lh(17.25)),
        ));
    }
    body = body.child(info);
    if !detail.notes.is_empty() {
        let notes: Vec<String> = detail
            .notes
            .iter()
            .map(|code| word_or_code(words::note_key(code), code))
            .collect();
        let mut list = col().key("trajectory-notes").w_full().gap(0.0);
        for note in notes {
            list = list.child(
                row()
                    .w_full()
                    .pl(6.0)
                    .gap(6.0)
                    .items_start()
                    .child(
                        label("\u{2022}", 11.5, 400.0, MUTED)
                            .font(TextStyle::new(11.5, 400.0).lh(18.4)),
                    )
                    .child(
                        label(note.as_str(), 11.5, 400.0, MUTED)
                            .font(TextStyle::new(11.5, 400.0).lh(18.4))
                            .grow(1.0)
                            .min_w(0.0)
                            .wrap_anywhere(),
                    ),
            );
        }
        body = body.child(list);
    }
    for block in sections {
        let title = block_title_text(&block.id);
        let block_id = block.id.clone();
        let section_key = format!("trajectory-sec-{}", block.id);
        let mut heading = row()
            .key(format!("trajectory-h-row-{}", block.id))
            .w_full()
            .items_baseline()
            .gap(10.0)
            .mb(8.0);
        heading = heading.child(
            row()
                .key(format!("trajectory-h-{}", block.id))
                .role("button")
                .label(title.as_str())
                .focusable(true)
                .focus_ring(2.0, -1.0, color(FOCUS_WARM))
                .radius(4.0)
                .child(
                    label(title.as_str(), 16.0, 600.0, TEXT)
                        .font(TextStyle::new(16.0, 600.0).lh(24.0)),
                )
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    s.set_trajectory_tab(&block_id, tx)
                }),
        );
        if let Some(op) = &block.related_operation {
            heading = heading.child(
                label(
                    tf(
                        "gui.trajectory.details.from_operation",
                        "From the owning call: {op}",
                        &[("op", op)],
                    )
                    .as_str(),
                    11.0,
                    400.0,
                    FAINT,
                )
                .font(TextStyle::new(11.0, 400.0).lh(16.5)),
            );
        }
        let mut section = col()
            .key(section_key)
            .w_full()
            .min_w(0.0)
            .gap(0.0)
            .child(heading);
        if block.availability != "available" {
            let reason = block
                .reason
                .as_deref()
                .and_then(words::reason_key)
                .or_else(|| words::availability_key(&block.availability))
                .and_then(|key| crate::i18n::shared(key))
                .unwrap_or_else(|| {
                    block
                        .reason
                        .clone()
                        .unwrap_or_else(|| block.availability.clone())
                });
            section = section.child(
                label(reason.as_str(), 11.5, 400.0, MUTED)
                    .font(TextStyle::new(11.5, 400.0).lh(17.25))
                    .wrap_anywhere(),
            );
        } else if let Some(preview) = preview_view(state, block, &format!("sec-{}", block.id)) {
            section = section.child(
                col()
                    .key(format!("trajectory-sec-body-{}", block.id))
                    .w_full()
                    .min_w(0.0)
                    .child(preview),
            );
        }
        let summary = words::preview_summary(block);
        if summary.clipped {
            let text = match summary.total {
                Some(total) => tf(
                    "gui.trajectory.details.see_all_n",
                    "See all ({n})",
                    &[("n", &total.to_string())],
                ),
                None => tw("gui.trajectory.details.see_all", "See all"),
            };
            let open_id = block.id.clone();
            section = section.child(
                row()
                    .key(format!("trajectory-see-all-{}", block.id))
                    .role("button")
                    .label(text.as_str())
                    .focusable(true)
                    .radius(4.0)
                    .mt(6.0)
                    .child(
                        label(text.as_str(), 12.0, 400.0, LINK)
                            .font(TextStyle::new(12.0, 400.0).lh(18.0)),
                    )
                    .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                        s.set_trajectory_tab(&open_id, tx)
                    }),
            );
        }
        body = body.child(section);
    }
    body
}

fn block_title_text(id: &str) -> String {
    match words::block_title_key(id) {
        Some(key) => crate::i18n::shared(key).unwrap_or_else(|| id.to_owned()),
        None => id.to_owned(),
    }
}

// -- block view ----------------------------------------------------------

fn note_key_label(key: &str, fallback: &str) -> El {
    label(fallback, 11.5, 450.0, MUTED).wrap_anywhere().key(key)
}

fn block_partial(state: &State, block: &TrajectoryBlockDescriptor) -> bool {
    let meta = state.trajectory_block_meta.get(&block.id);
    let availability = meta
        .map(|meta| meta.availability.as_str())
        .filter(|availability| !availability.is_empty())
        .unwrap_or(block.availability.as_str());
    if state
        .trajectory_block_let_go
        .get(&block.id)
        .copied()
        .unwrap_or(0)
        > 0
        || availability == "truncated"
    {
        return true;
    }
    if meta.is_some_and(|meta| meta.truncated) {
        return true;
    }
    if state.trajectory_block_cursors.contains_key(&block.id) {
        return true;
    }
    if let Some(total) = meta.and_then(|meta| meta.total_items).or(block.total_items)
        && let Some(data) = state.trajectory_blocks.get(&block.id)
    {
        let held = data
            .get("items")
            .and_then(Value::as_array)
            .map_or(0, Vec::len) as u64;
        if held < total {
            return true;
        }
    }
    false
}

fn block_toolbar(state: &State, block: &TrajectoryBlockDescriptor) -> Option<El> {
    let meta = state.trajectory_block_meta.get(&block.id);
    let availability = meta
        .map(|meta| meta.availability.as_str())
        .filter(|availability| !availability.is_empty())
        .unwrap_or(block.availability.as_str());
    let reason = meta
        .and_then(|meta| meta.reason.as_deref())
        .or(block.reason.as_deref());
    let mut notes = Vec::new();
    if availability != "available" {
        let said = reason
            .and_then(words::reason_key)
            .or_else(|| words::availability_key(availability))
            .and_then(|key| crate::i18n::shared(key))
            .unwrap_or_else(|| reason.or(Some(availability)).unwrap_or("").to_owned());
        notes.push(note_key_label("trajectory-note-avail", &said));
    }
    let partial = block_partial(state, block);
    if partial {
        notes.push(
            label(
                tw("gui.trajectory.details.partial", "Only part is shown").as_str(),
                11.5,
                450.0,
                GOLD,
            )
            .key("trajectory-note-partial"),
        );
    }
    if let Some(meta) = meta {
        for (at, code) in meta.integrity.iter().enumerate() {
            let said = word_or_code(words::integrity_key(code), code);
            notes.push(note_key_label(
                &format!("trajectory-note-integrity-{at}"),
                &said,
            ));
        }
    }
    if let Some(let_go) = state
        .trajectory_block_let_go
        .get(&block.id)
        .copied()
        .filter(|n| *n > 0)
    {
        let said = tf(
            "gui.trajectory.details.earlier_unloaded",
            "{n} earlier items were unloaded to save memory",
            &[("n", &let_go.to_string())],
        );
        let reload = tw(
            "gui.trajectory.details.reload_from_start",
            "Read again from the start",
        );
        let id = block.id.clone();
        notes.push(
            row()
                .key("trajectory-note-let-go")
                .gap(8.0)
                .flex_wrap()
                .child(label(said.as_str(), 11.5, 450.0, MUTED))
                .child(
                    row()
                        .key("trajectory-reload-from-start")
                        .role("button")
                        .label(reload.as_str())
                        .focusable(true)
                        .on_press(move |s: &mut State| s.reload_trajectory_block(&id))
                        .child(label(reload.as_str(), PANE_TEXT, 450.0, LINK)),
                ),
        );
    }
    if let Some(op) = &block.related_operation {
        notes.push(note_key_label(
            "trajectory-note-from",
            &tf(
                "gui.trajectory.details.from_operation",
                "From the owning call: {op}",
                &[("op", op)],
            ),
        ));
    }
    if block.id == "frames" {
        notes.push(note_key_label(
            "trajectory-note-frames",
            &tw(
                "gui.trajectory.details.frames_body_unavailable",
                "Frame bodies are not available in this version; references only",
            ),
        ));
    }
    let renderer = meta
        .map(|meta| meta.renderer.as_str())
        .filter(|renderer| !renderer.is_empty())
        .unwrap_or(block.renderer.as_str());
    let can_copy = renderer != "messages" && state.trajectory_blocks.contains_key(&block.id);
    let mut toolbar = row()
        .key("trajectory-toolbar")
        .w_full()
        .min_w(0.0)
        .items_start()
        .justify_between()
        .gap(12.0);
    let mut notes_col = col().grow(1.0).min_w(0.0).gap(3.0);
    for note in notes {
        notes_col = notes_col.child(note);
    }
    toolbar = toolbar.child(notes_col);
    if can_copy {
        let copied = state.trajectory_copied.as_deref() == Some(block.id.as_str());
        let title = if copied {
            if partial {
                tw(
                    "gui.trajectory.details.copied_partial",
                    "Copied the loaded part",
                )
            } else {
                tw("gui.trajectory.details.copied", "Copied")
            }
        } else {
            tw("gui.trajectory.details.copy", "Copy")
        };
        let id = block.id.clone();
        let renderer_owned = renderer.to_owned();
        let partial_for_copy = partial;
        toolbar = toolbar.child(
            row()
                .key(format!("trajectory-copy-{}", block.id))
                .role("button")
                .label(title.as_str())
                .help(title.clone())
                .focusable(true)
                .h(24.0)
                .px(10.0)
                .center()
                .radius(6.0)
                .fill(color(PAPER))
                .border_sides([1.0; 4], color(RULE))
                .hover_fill(color(WASH))
                .child(label(title.as_str(), 11.5, 500.0, MUTED))
                .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                    let Some(data) = s.trajectory_blocks.get(&id) else {
                        return;
                    };
                    let text = trajectory_block_copy_text(&renderer_owned, data);
                    let id = id.clone();
                    let partial_for_copy = partial_for_copy;
                    tx.copy_then(
                        text,
                        move |s: &mut State,
                              res: Result<(), rune::CopyError>,
                              tx: &mut rune::Tx| {
                            if res.is_ok() {
                                s.trajectory_copied = Some(id.clone());
                                s.trajectory_copied_at = Some(s.clock_s);
                                let _ = partial_for_copy;
                                tx.wake_after_key(
                                    rune::WakeKey::new(1),
                                    std::time::Duration::from_millis(2100),
                                );
                            }
                        },
                    );
                }),
        );
    }
    Some(toolbar)
}

fn skeleton_lines(key: &str) -> El {
    col()
        .key(key)
        .w_full()
        .gap(8.0)
        .padding(4.0)
        .child(el().w_full().h(10.0).radius(5.0).fill(color(RAISED)))
        .child(el().w_full().h(10.0).radius(5.0).fill(color(RAISED)))
        .child(el().w(120.0).h(10.0).radius(5.0).fill(color(RAISED)))
}

fn block_body_view(
    state: &State,
    _detail: &TrajectoryDetail,
    block: &TrajectoryBlockDescriptor,
    meta_renderer: Option<&str>,
) -> El {
    let renderer = meta_renderer
        .filter(|renderer| !renderer.is_empty())
        .unwrap_or(block.renderer.as_str());
    if renderer == "messages" {
        return messages_view(state);
    }
    let Some(data) = state.trajectory_blocks.get(&block.id) else {
        let loading = state.trajectory_block_loading.contains(&block.id)
            || state
                .trajectory_block_loading
                .contains(&format!("more:{}", block.id));
        if loading {
            return skeleton_lines("trajectory-block-skeleton");
        }
        return col();
    };
    let body = match renderer {
        "text" => {
            let text = match data {
                Value::String(text) => text.clone(),
                _ => data
                    .get("text")
                    .and_then(Value::as_str)
                    .unwrap_or_default()
                    .to_owned(),
            };
            text_view(text.as_str())
        }
        "json" => json_view(
            state,
            &block.id,
            "trajectory-json",
            data.get("value").unwrap_or(data),
            0,
        ),
        "key_values" => {
            let items = data
                .get("items")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            if block.id == "usage" {
                usage_view(&items)
            } else {
                key_values_view(state, &block.id, &items)
            }
        }
        "items" | "references" => {
            let items = data
                .get("items")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            let offset = data.get("offset").and_then(Value::as_u64).unwrap_or(0) as usize;
            if matches!(block.id.as_str(), "injected" | "used") {
                skill_use_view(state, &items)
            } else {
                let base = if renderer == "references" {
                    "trajectory-ref"
                } else {
                    "trajectory-item"
                };
                list_view(state, renderer, &items, offset, base)
            }
        }
        _ => json_view(
            state,
            &block.id,
            "trajectory-json",
            data.get("value").unwrap_or(data),
            0,
        ),
    };
    col()
        .key(format!("trajectory-block-body-{}", block.id))
        .w_full()
        .min_w(0.0)
        .child(body)
}

fn block_view(state: &State, detail: &TrajectoryDetail, block: &TrajectoryBlockDescriptor) -> El {
    let meta = state.trajectory_block_meta.get(&block.id);
    let renderer = meta
        .map(|meta| meta.renderer.as_str())
        .filter(|renderer| !renderer.is_empty())
        .unwrap_or(block.renderer.as_str());
    let mut view = col()
        .key(format!("trajectory-block-{}", block.id))
        .w_full()
        .min_w(0.0)
        .gap(10.0);
    if let Some(toolbar) = block_toolbar(state, block) {
        view = view.child(toolbar);
    }
    let is_messages = renderer == "messages";
    let fault = state
        .trajectory_block_faults
        .get(&format!("block:{}", block.id));
    if let Some(fault) = fault
        && !is_messages
    {
        let said = tf(
            "gui.trajectory.details.failed",
            "Could not load: {detail}",
            &[("detail", fault)],
        );
        let id = block.id.clone();
        view = view.child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(label(said.as_str(), PEN, 450.0, super::theme::CLAY).grow(1.0))
                .child(
                    row()
                        .key(format!("trajectory-block-retry-{}", block.id))
                        .role("button")
                        .label(tw("gui.trajectory.details.retry", "Retry").as_str())
                        .focusable(true)
                        .child(label(
                            tw("gui.trajectory.details.retry", "Retry").as_str(),
                            PANE_TEXT,
                            450.0,
                            LINK,
                        ))
                        .on_press(move |s: &mut State| s.reload_trajectory_block(&id)),
                ),
        );
    }
    view = view.child(block_body_view(state, detail, block, Some(renderer)));
    if block.id == "raw"
        && detail
            .blocks
            .iter()
            .any(|candidate| candidate.id == "files")
    {
        view = view.child(files_view(state));
    }
    if !is_messages && let Some(cursor) = state.trajectory_block_cursors.get(&block.id) {
        let _ = cursor;
        let more_key = format!("more:{}", block.id);
        let loading = state.trajectory_block_loading.contains(&more_key);
        let more_fault = state.trajectory_block_faults.get(&more_key).cloned();
        let mut more = row().key("trajectory-more").w_full().center_y().gap(10.0);
        if let Some(fault) = more_fault {
            more = more.child(label(
                tf(
                    "gui.trajectory.details.failed",
                    "Could not load: {detail}",
                    &[("detail", &fault)],
                )
                .as_str(),
                11.5,
                450.0,
                super::theme::CLAY,
            ));
        }
        let title = if loading {
            tw("gui.trajectory.details.loading", "Loading")
        } else {
            tw("gui.trajectory.details.load_more", "Load more")
        };
        let id = block.id.clone();
        more = more.child(
            row()
                .key(format!("trajectory-block-more-{}", block.id))
                .role("button")
                .label(title.as_str())
                .focusable(!loading)
                .disabled(loading)
                .h(22.0)
                .px(6.0)
                .center()
                .radius(4.0)
                .hover_fill(color(WASH))
                .child(label(title.as_str(), PANE_TEXT, 450.0, LINK))
                .on_press(move |s: &mut State| s.load_more_trajectory_block(&id)),
        );
        view = view.child(more);
    }
    view
}

const PEN: f32 = 12.0;

// -- files ---------------------------------------------------------------

fn format_size(bytes: u64) -> String {
    if bytes < 1024 {
        format!("{bytes} B")
    } else if bytes < 1024 * 1024 {
        format!("{:.1} KiB", bytes as f64 / 1024.0)
    } else {
        format!("{:.1} MiB", bytes as f64 / (1024.0 * 1024.0))
    }
}

fn file_cut_note(item: &Value) -> Option<String> {
    let map = item.as_object()?;
    let size = map.get("size").and_then(Value::as_u64);
    let size_text = size.map(format_size);
    match map.get("truncated").and_then(Value::as_str) {
        Some("file_limit") => Some(match size_text {
            Some(size) => tf(
                "gui.trajectory.details.file_cut_file",
                "Shown up to the 512 KiB read limit; the file is {size}",
                &[("size", &size)],
            ),
            None => tw(
                "gui.trajectory.details.file_cut_file_nosize",
                "Shown up to the 512 KiB read limit",
            ),
        }),
        Some("response_limit") => {
            let shown = format_size(map.get("shown_bytes").and_then(Value::as_u64).unwrap_or(0));
            Some(match size_text {
                Some(size) => tf(
                    "gui.trajectory.details.file_cut_response",
                    "Cut to fit one response; {shown} of {size} shown",
                    &[("shown", &shown), ("size", &size)],
                ),
                None => tf(
                    "gui.trajectory.details.file_cut_response_nosize",
                    "Cut to fit one response; {shown} shown",
                    &[("shown", &shown)],
                ),
            })
        }
        _ => None,
    }
}

fn files_view(state: &State) -> El {
    let mut view = col().key("trajectory-files").w_full().gap(14.0).mt(18.0);
    let Some(dir) = state.trajectory_files.as_ref() else {
        return view.child(skeleton_lines("trajectory-files-skeleton"));
    };
    if let Some(fault) = &dir.fault {
        let said = tf(
            "gui.trajectory.details.failed",
            "Could not load: {detail}",
            &[("detail", fault)],
        );
        view = view.child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .mb(8.0)
                .child(
                    label(said.as_str(), 12.0, 400.0, super::theme::CLAY)
                        .font(TextStyle::new(12.0, 400.0).lh(18.0))
                        .grow(1.0),
                )
                .child(
                    row()
                        .key("trajectory-files-retry")
                        .role("button")
                        .label(tw("gui.trajectory.details.retry", "Retry").as_str())
                        .focusable(true)
                        .child(
                            label(
                                tw("gui.trajectory.details.retry", "Retry").as_str(),
                                12.0,
                                400.0,
                                LINK,
                            )
                            .font(TextStyle::new(12.0, 400.0).lh(18.0)),
                        )
                        .on_press(State::retry_trajectory_files),
                ),
        );
    }
    if dir.capped {
        let total = dir
            .total
            .map(|total| total.to_string())
            .unwrap_or_else(|| "?".into());
        let said = tf(
            "gui.trajectory.details.files_listed_part",
            "Too many files to list: the first {n} of {total} are shown",
            &[("n", &dir.items.len().to_string()), ("total", &total)],
        );
        view = view.child(
            label(said.as_str(), 11.5, 400.0, MUTED)
                .font(TextStyle::new(11.5, 400.0).lh(17.25))
                .wrap_anywhere(),
        );
    }
    for file in &dir.items {
        let open = state.trajectory_file_open(file.index);
        let index = file.index;
        let key_text = file.key.clone();
        let mut section = col()
            .key(format!("trajectory-file-{}", file.index))
            .w_full()
            .min_w(0.0)
            .gap(0.0);
        section = section.child(
            row().w_full().min_w(0.0).child(
                row()
                    .key(format!("trajectory-file-toggle-{}", file.index))
                    .role("button")
                    .label(key_text.as_str())
                    .expanded(open)
                    .focusable(true)
                    .radius(4.0)
                    .hover_fill(color(WASH))
                    .child(
                        label(key_text.as_str(), 14.0, 600.0, TEXT)
                            .font(TextStyle::new(14.0, 600.0).lh(21.0))
                            .wrap_anywhere(),
                    )
                    .on_press(move |s: &mut State| s.toggle_trajectory_file(index)),
            ),
        );
        let mut path = file.path.clone();
        if let Some(size) = file.size {
            path = dotted(&path, &format_size(size));
        }
        section = section.child(
            label(path.as_str(), 11.0, 400.0, MUTED)
                .font(TextStyle::new(11.0, 400.0).mono().lh(16.5))
                .mt(2.0)
                .mb(6.0)
                .wrap_anywhere(),
        );
        if open {
            let mut body = col()
                .key(format!("trajectory-file-body-{}", file.index))
                .w_full()
                .min_w(0.0)
                .gap(4.0);
            if let Some(fault) = state.trajectory_file_faults.get(&file.index) {
                let said = tf(
                    "gui.trajectory.details.failed",
                    "Could not load: {detail}",
                    &[("detail", fault)],
                );
                let retry_index = file.index;
                body = body.child(
                    row()
                        .w_full()
                        .gap(8.0)
                        .center_y()
                        .child(label(said.as_str(), PANE_TEXT, 450.0, super::theme::CLAY).grow(1.0))
                        .child(
                            row()
                                .key(format!("trajectory-file-retry-{}", file.index))
                                .role("button")
                                .label(tw("gui.trajectory.details.retry", "Retry").as_str())
                                .focusable(true)
                                .child(label(
                                    tw("gui.trajectory.details.retry", "Retry").as_str(),
                                    PANE_TEXT,
                                    450.0,
                                    LINK,
                                ))
                                .on_press(move |s: &mut State| {
                                    s.reload_trajectory_file(retry_index)
                                }),
                        ),
                );
            } else if state.trajectory_file_loading.contains(&file.index) {
                body = body.child(el().w_full().h(10.0).radius(5.0).fill(color(RAISED)));
            } else if state.trajectory_file_released.contains(&file.index)
                && !state.trajectory_file_bodies.contains_key(&file.index)
            {
                let retry_index = file.index;
                let said = tw(
                    "gui.trajectory.details.file_released",
                    "Released to stay within memory; click to read it again",
                );
                body = body.child(
                    row()
                        .key(format!("trajectory-file-released-{}", file.index))
                        .role("button")
                        .label(said.as_str())
                        .focusable(true)
                        .child(label(said.as_str(), PANE_TEXT, 450.0, LINK))
                        .on_press(move |s: &mut State| s.reload_trajectory_file(retry_index)),
                );
            } else if let Some(item) = state.trajectory_file_bodies.get(&file.index) {
                let kind = item.get("kind").and_then(Value::as_str).unwrap_or("");
                if kind == "none" {
                    let reason = item
                        .get("reason")
                        .and_then(Value::as_str)
                        .map(|reason| word_or_code(words::reason_key(reason), reason))
                        .unwrap_or_default();
                    body = body.child(label(reason.as_str(), 11.5, 450.0, MUTED).wrap_anywhere());
                } else {
                    if let Some(note) = file_cut_note(item) {
                        body = body.child(
                            label(note.as_str(), 11.5, 400.0, MUTED)
                                .font(TextStyle::new(11.5, 400.0).lh(17.25))
                                .mb(4.0)
                                .wrap_anywhere(),
                        );
                    }
                    if kind == "json" {
                        body = body.child(json_view(
                            state,
                            &format!("file-{}", file.index),
                            &format!("trajectory-file-json-{}", file.index),
                            item.get("value").unwrap_or(&Value::Null),
                            0,
                        ));
                    } else {
                        let text = item.get("text").and_then(Value::as_str).unwrap_or_default();
                        body = body.child(text_view(text));
                    }
                }
            } else {
                body = body.child(el().w_full().h(10.0).radius(5.0).fill(color(RAISED)));
            }
            section = section.child(body);
        }
        view = view.child(section);
    }
    if dir.items.is_empty() && dir.loading {
        view = view.child(el().w_full().h(10.0).radius(5.0).fill(color(RAISED)));
    }
    view
}

// -- messages ------------------------------------------------------------

const MSG_FOLD_H: f32 = 34.0;
const MSG_OPEN_EST: f32 = 102.0;

fn messages_view(state: &State) -> El {
    let mut view = col()
        .key("trajectory-msgs-view")
        .w_full()
        .min_w(0.0)
        .gap(8.0);
    let Some(outline) = state.trajectory_outline.as_ref() else {
        return view.child(skeleton_lines("trajectory-msgs-skeleton"));
    };
    let loading_outline = outline.loading || (!outline.done && outline.fault.is_none());
    let (delta_state, delta_from) = state.trajectory_message_delta();
    let total = outline.total.unwrap_or(0) as usize;
    let note = if delta_state == Some("unknown") {
        Some(tw(
            "gui.trajectory.details.delta_unknown",
            "Which messages are new is not decided yet",
        ))
    } else if delta_state == Some("continued")
        && delta_from.is_some_and(|from| outline.total.is_some() && from >= total)
    {
        Some(tw(
            "gui.trajectory.details.delta_same",
            "Same messages as the previous call",
        ))
    } else {
        None
    };
    let mut controls = row()
        .key("trajectory-msg-controls")
        .w_full()
        .flex_wrap()
        .items_baseline()
        .gaps(6.0, 14.0);
    controls = controls
        .child(
            row()
                .key("trajectory-msg-expand-all")
                .role("button")
                .label(tw("gui.trajectory.details.expand_all", "Expand all").as_str())
                .focusable(true)
                .on_press(State::expand_all_trajectory_messages)
                .child(
                    label(
                        tw("gui.trajectory.details.expand_all", "Expand all").as_str(),
                        12.0,
                        400.0,
                        LINK,
                    )
                    .font(TextStyle::new(12.0, 400.0).lh(18.0)),
                ),
        )
        .child(
            row()
                .key("trajectory-msg-collapse-old")
                .role("button")
                .label(
                    tw(
                        "gui.trajectory.details.collapse_old",
                        "Collapse older messages",
                    )
                    .as_str(),
                )
                .focusable(true)
                .on_press(State::collapse_old_trajectory_messages)
                .child(
                    label(
                        tw(
                            "gui.trajectory.details.collapse_old",
                            "Collapse older messages",
                        )
                        .as_str(),
                        12.0,
                        400.0,
                        LINK,
                    )
                    .font(TextStyle::new(12.0, 400.0).lh(18.0)),
                ),
        );
    if loading_outline {
        let total_text = outline
            .total
            .map(|total| total.to_string())
            .unwrap_or_else(|| "?".into());
        controls = controls.child(
            label(
                tf(
                    "gui.trajectory.details.outline_progress",
                    "Listed {n} of {total}",
                    &[
                        ("n", &outline.items.len().to_string()),
                        ("total", &total_text),
                    ],
                )
                .as_str(),
                11.5,
                400.0,
                MUTED,
            )
            .font(TextStyle::new(11.5, 400.0).lh(17.25))
            .key("trajectory-msg-progress"),
        );
    }
    if let Some(note) = note {
        controls = controls.child(
            label(note.as_str(), 11.5, 400.0, MUTED)
                .font(TextStyle::new(11.5, 400.0).lh(17.25))
                .key("trajectory-msg-note"),
        );
    }
    view = view.child(controls);
    if let Some(fault) = &outline.fault {
        let said = tf(
            "gui.trajectory.details.failed",
            "Could not load: {detail}",
            &[("detail", fault)],
        );
        view = view.child(
            row()
                .key("trajectory-outline-fault")
                .w_full()
                .gap(8.0)
                .center_y()
                .child(label(said.as_str(), PANE_TEXT, 450.0, super::theme::CLAY).grow(1.0))
                .child(
                    row()
                        .key("trajectory-outline-retry")
                        .role("button")
                        .label(tw("gui.trajectory.details.retry", "Retry").as_str())
                        .focusable(true)
                        .on_press(State::retry_trajectory_outline)
                        .child(label(
                            tw("gui.trajectory.details.retry", "Retry").as_str(),
                            PANE_TEXT,
                            450.0,
                            LINK,
                        )),
                ),
        );
    }
    if let Some((_, fault)) = state
        .trajectory_block_faults
        .iter()
        .find(|(key, _)| key.starts_with("msg:"))
    {
        let said = tf(
            "gui.trajectory.details.failed",
            "Could not load: {detail}",
            &[("detail", fault)],
        );
        view = view.child(
            row()
                .key("trajectory-msg-fault")
                .w_full()
                .gap(8.0)
                .center_y()
                .child(label(said.as_str(), PANE_TEXT, 450.0, super::theme::CLAY).grow(1.0))
                .child(
                    row()
                        .key("trajectory-msg-retry")
                        .role("button")
                        .label(tw("gui.trajectory.details.retry", "Retry").as_str())
                        .focusable(true)
                        .on_press(State::retry_trajectory_messages)
                        .child(label(
                            tw("gui.trajectory.details.retry", "Retry").as_str(),
                            PANE_TEXT,
                            450.0,
                            LINK,
                        )),
                ),
        );
    }
    if outline.items.is_empty() {
        if outline.done {
            view = view.child(
                label(
                    tw("gui.trajectory.details.empty_list", "(empty list)").as_str(),
                    11.5,
                    450.0,
                    FAINT,
                )
                .key("trajectory-v-none"),
            );
        } else {
            view = view.child(skeleton_lines("trajectory-msgs-skeleton"));
        }
        return view;
    }
    let count = outline.items.len();
    let loading_mark = state.trajectory_block_loading.len();
    let version = (
        state.trajectory_pane_version,
        state.trajectory_detail_version,
        state.trajectory_message_all_open,
        state.trajectory_message_choices.clone(),
        loading_mark,
        light_mode(),
    );
    let list = col()
        .key("trajectory-msgs")
        .w_full()
        .min_w(0.0)
        .gap(0.0)
        .growth(GrowthSpec::default())
        .on_visible_rows(|s: &mut State, range: std::ops::Range<usize>| {
            s.visible_trajectory_messages(range)
        })
        .virtual_rows(
            count,
            MSG_FOLD_H,
            |s: &State, i| {
                s.trajectory_outline
                    .as_ref()
                    .and_then(|outline| outline.items.get(i))
                    .map(|item| Cow::Owned(format!("trajectory-msg-row-{}", item.index)))
                    .unwrap_or_else(|| Cow::Owned(format!("trajectory-msg-row-{i}")))
            },
            |s: &State, i| messages_row(s, i),
        )
        .virtual_row_heights(|s: &State, i| {
            if s.trajectory_message_drawn_open(i) {
                MSG_OPEN_EST
            } else {
                MSG_FOLD_H
            }
        })
        .virtual_row_heights_version(&version)
        .virtual_rows_version(&version);
    view.child(list)
}

fn messages_row(state: &State, index: usize) -> El {
    let Some(outline) = state.trajectory_outline.as_ref() else {
        return el().key(format!("trajectory-msg-row-{index}"));
    };
    let Some(item) = outline.items.get(index) else {
        return el().key(format!("trajectory-msg-row-{index}"));
    };
    if !state.trajectory_message_drawn_open(index) {
        let preview = if item.missing {
            tw("gui.trajectory.details.msg_missing", "Message body missing")
        } else if item.partial {
            format!("{}\u{2026}", item.preview)
        } else {
            item.preview.clone()
        };
        let size = if let Some(chars) = item.chars {
            tf(
                "gui.trajectory.details.msg_chars",
                "{n} chars",
                &[("n", &chars.to_string())],
            )
        } else if let Some(bytes) = item.bytes {
            tf(
                "gui.trajectory.details.msg_bytes",
                "{n} bytes",
                &[("n", &bytes.to_string())],
            )
        } else {
            String::new()
        };
        let help = if item.partial {
            Some(tw(
                "gui.trajectory.details.msg_partial",
                "Read from the first 8 KiB of the message",
            ))
        } else {
            None
        };
        let mut folded = row()
            .key(format!("trajectory-msg-fold-{}", index))
            .role("button")
            .label(preview.as_str())
            .focusable(true)
            .w_full()
            .min_w(0.0)
            .h(28.0)
            .py(4.0)
            .px(10.0)
            .border_layout()
            .gap(10.0)
            .items_baseline()
            .radius(6.0)
            .border_sides([1.0; 4], color(LINE_SOFT))
            .hover_fill(color(WASH))
            .child(
                mono_label(item.role.as_str(), 11.0, 400.0, MUTED)
                    .font(TextStyle::new(11.0, 400.0).mono().lh(16.5))
                    .w(72.0)
                    .truncate(),
            )
            .child(
                label(preview.as_str(), 12.0, 400.0, MUTED)
                    .font(TextStyle::new(12.0, 400.0).lh(18.0))
                    .grow(1.0)
                    .min_w(0.0)
                    .truncate(),
            )
            .child(
                mono_label(size.as_str(), 10.5, 400.0, FAINT)
                    .font(TextStyle::new(10.5, 400.0).mono().lh(15.75)),
            )
            .on_press(move |s: &mut State| s.toggle_trajectory_message(index));
        if let Some(help) = help {
            folded = folded.help(help);
        }
        return col()
            .key(format!("trajectory-msg-row-{index}"))
            .w_full()
            .pb(6.0)
            .child(folded);
    }
    let close_label = tw(
        "gui.trajectory.details.collapse_one",
        "Collapse this message",
    );
    let mut open = col()
        .key(format!("trajectory-msg-open-{index}"))
        .w_full()
        .min_w(0.0)
        .gap(0.0)
        .pb(6.0);
    open = open.child(
        row()
            .key(format!("trajectory-msg-close-{index}"))
            .role("button")
            .label(close_label.as_str())
            .focusable(true)
            .pin(None, Some(4.0), Some(4.0), None)
            .size(18.0, 18.0)
            .center()
            .radius(4.0)
            .hover_fill(color(WASH))
            .child(label("\u{2212}", 12.0, 400.0, FAINT).font(TextStyle::new(12.0, 400.0).lh(18.0)))
            .on_press(move |s: &mut State| s.close_trajectory_message(index)),
    );
    match state.trajectory_message(index).cloned() {
        Some(message) => {
            open = open.child(message_item(state, &message, index, "trajectory-msg"));
        }
        None => {
            open = open.child(
                el().w_full()
                    .h(10.0)
                    .radius(5.0)
                    .fill(color(RAISED))
                    .key(format!("trajectory-msg-skel-{index}")),
            );
        }
    }
    col()
        .key(format!("trajectory-msg-row-{index}"))
        .w_full()
        .min_w(0.0)
        .child(open)
}

// -- details card --------------------------------------------------------

fn kind_tag_and_name(
    _state: &State,
    detail: &TrajectoryDetail,
    entry: Option<&TrajectoryEntry>,
) -> El {
    let kind = if !detail.kind.is_empty() {
        detail.kind.clone()
    } else {
        entry.map(|entry| entry.kind.clone()).unwrap_or_default()
    };
    let name = if !detail.entry_id.is_empty() {
        model::words::short_name(detail, entry)
    } else {
        entry
            .map(|entry| entry.span_name.clone())
            .unwrap_or_default()
    };
    let mut content = row().grow(1.0).min_w(0.0).center_y().gap(8.0);
    if !kind.is_empty() {
        content = content.child(kind_tag(kind.as_str()));
    }
    content = content.child(
        label(name.as_str(), 12.5, 400.0, TEXT)
            .font(TextStyle::new(12.5, 400.0).lh(18.75))
            .grow(1.0)
            .min_w(0.0)
            .truncate(),
    );
    content
}

fn scope_jump_target(entry: &TrajectoryEntry) -> Option<String> {
    if let Some(scope) = &entry.opens_subagent_scope {
        return Some(scope.clone());
    }
    if entry.turn_start {
        return entry.dispatched_by_subagent_scope.clone();
    }
    None
}

fn scope_jump_button(state: &State, entry: &TrajectoryEntry) -> Option<El> {
    let target = scope_jump_target(entry)?;
    let entries = state.trajectory_entries.as_ref()?;
    let landing = entries
        .iter()
        .any(|candidate| candidate.subagent_scope.as_deref() == Some(target.as_str()));
    if !landing {
        return None;
    }
    let text = if entry.opens_subagent_scope.is_some() {
        tw("gui.trajectory.scope.open", "Open trajectory")
    } else {
        let door = entries
            .iter()
            .find(|candidate| candidate.opens_subagent_scope.as_deref() == Some(target.as_str()));
        let title = door
            .map(|door| model::scope_title(Some(door)))
            .unwrap_or_else(|| tw("gui.trajectory.scope.untitled", "Sub-agent"));
        tf(
            "gui.trajectory.scope.from",
            "From sub-agent: {title}",
            &[("title", &title)],
        )
    };
    let target_owned = target.clone();
    Some(
        row()
            .key("trajectory-scope-jump")
            .role("button")
            .label(text.as_str())
            .help(text.clone())
            .focusable(true)
            .h(26.0)
            .px(8.0)
            .center()
            .radius(7.0)
            .hover_fill(color(WASH))
            .child(
                label(text.as_str(), 12.0, 400.0, LINK)
                    .font(TextStyle::new(12.0, 400.0).lh(18.0))
                    .truncate(),
            )
            .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                s.enter_trajectory_scope(&target_owned, tx);
            }),
    )
}

fn tabs_key(state: &mut State, event: &rune::KeyEvent, tx: &mut rune::Tx) -> bool {
    let visible = state
        .trajectory_detail
        .as_ref()
        .map(model::trajectory_visible_tabs);
    let Some(visible) = visible else {
        return false;
    };
    let here = visible
        .iter()
        .position(|id| id == state.trajectory_tab())
        .unwrap_or(0);
    let next = match event.key {
        rune::Key::Left => here.checked_sub(1),
        rune::Key::Right => Some((here + 1).min(visible.len().saturating_sub(1))),
        rune::Key::Home => Some(0),
        rune::Key::End => Some(visible.len().saturating_sub(1)),
        _ => return false,
    };
    let Some(next) = next else {
        return false;
    };
    if let Some(id) = visible.get(next) {
        state.set_trajectory_tab(id, tx);
        return true;
    }
    false
}

fn tabs_strip(state: &State, detail: &TrajectoryDetail, card_width: f32) -> El {
    let tabs = Arc::new(model::trajectory_visible_tabs(detail));
    let current = state.trajectory_tab().to_owned();
    let pinned = state.trajectory_pinned_tab().map(str::to_owned);
    let frame = col().w_full().gap(0.0);
    let titles: Vec<String> = tabs
        .iter()
        .map(|id| {
            if id == "overview" {
                tw("gui.trajectory.details.overview", "Overview")
            } else {
                block_title_text(id)
            }
        })
        .collect();
    let available = (card_width - 32.0).max(80.0);
    let estimated: f32 = titles
        .iter()
        .map(|title| title.chars().count() as f32 * 7.2 + 24.0)
        .sum::<f32>()
        + tabs.len() as f32 * 2.0;
    let over = estimated > available;
    let at = tabs.iter().position(|id| *id == current).unwrap_or(0);
    let keys = tabs.clone();
    let values = tabs.clone();
    let titles_for_rows = Arc::new(titles);
    let rows_version = (
        state.trajectory_detail_version,
        state.trajectory_pane_version,
        detail.entry_id.clone(),
        detail.entry_revision,
        pinned.clone(),
        current.clone(),
        light_mode(),
    );
    let strip = row()
        .key("trajectory-tabs")
        .role("tablist")
        .label(tw("gui.trajectory.details.tabs", "Detail tabs").as_str())
        .grow(1.0)
        .min_w(0.0)
        .h(38.0)
        .pt(4.0)
        .pl(8.0)
        .pr(8.0)
        .border_layout()
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
        .scroll_x()
        .focusable(true)
        .on_key(tabs_key)
        .child(
            row()
                .key("trajectory-tab-items")
                .h_full()
                .center_y()
                .gap(2.0)
                .virtual_cols(
                    tabs.len(),
                    96.0,
                    move |_: &State, i| Cow::Owned(format!("trajectory-tab-{}", keys[i])),
                    move |s: &State, i| {
                        let id = values[i].clone();
                        let selected = s.trajectory_tab() == id;
                        let is_pinned = s.trajectory_pinned_tab() == Some(id.as_str());
                        let title = titles_for_rows[i].clone();
                        let muted = s.trajectory_detail.as_ref().is_some_and(|detail| {
                            detail
                                .blocks
                                .iter()
                                .any(|block| block.id == id && block.availability != "available")
                        });
                        let mut tab = row()
                            .key(format!("trajectory-tab-{id}"))
                            .role("tab")
                            .label(title.as_str())
                            .focusable(true)
                            .focus_ring(2.0, -2.0, color(FOCUS_WARM))
                            .on_key(tabs_key)
                            .checked(selected)
                            .px(10.0)
                            .pt(6.0)
                            .pb(7.0)
                            .h(33.0)
                            .border_layout()
                            .gap(5.0)
                            .center_y()
                            .radius(6.0)
                            .border_sides(
                                [0.0, 0.0, 2.0, 0.0],
                                if selected {
                                    color(super::theme::FOCUS_WARM)
                                } else {
                                    Color::TRANSPARENT
                                },
                            );
                        if !selected {
                            tab = tab.hover_fill(color(WASH));
                        }
                        let tab_text = label(
                            title.as_str(),
                            12.0,
                            400.0,
                            if selected { TEXT } else { MUTED },
                        )
                        .font(TextStyle::new(12.0, 400.0).lh(18.0));
                        let tab_text = if selected {
                            tab_text
                        } else {
                            tab_text.group_color(color(TEXT))
                        };
                        tab = tab.child(tab_text);
                        if !selected {
                            tab = tab.hover_group_pointer();
                        }
                        if muted {
                            tab = tab.child(el().size(5.0, 5.0).radius(2.5).fill(color(FAINT)));
                        }
                        if is_pinned {
                            let pinned_word = tw("gui.trajectory.details.pinned", "Pinned");
                            tab = tab
                                .child(glyph(&icons::PIN, 11.0, super::theme::AMBER))
                                .help(pinned_word);
                        }
                        tab.on_press(move |s: &mut State, tx: &mut rune::Tx| {
                            s.set_trajectory_tab(&id, tx);
                        })
                    },
                )
                .virtual_rows_version(rows_version),
        );
    if over {
        let earlier = tw("gui.trajectory.details.tabs_earlier", "Earlier tabs");
        let later = tw("gui.trajectory.details.tabs_later", "Later tabs");
        let step = ((card_width - 60.0) * 0.8).max(80.0);
        let left_disabled = state.trajectory_tab_scroll <= 0.5 || at == 0;
        let right_disabled = at + 1 >= tabs.len();
        let prev = row()
            .key("trajectory-tab-prev")
            .role("button")
            .label(earlier.as_str())
            .focusable(!left_disabled)
            .disabled(left_disabled)
            .size(22.0, 37.0)
            .center()
            .hover_fill(color(WASH))
            .child(
                label(
                    "\u{2039}",
                    16.0,
                    400.0,
                    if left_disabled { FAINT } else { MUTED },
                )
                .font(TextStyle::new(16.0, 400.0).lh(16.0)),
            )
            .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                s.trajectory_tab_scroll = (s.trajectory_tab_scroll - step).max(0.0);
                tx.scroll_to_instant_f64("trajectory-tabs", s.trajectory_tab_scroll as f64, 0.0);
            });
        let next = row()
            .key("trajectory-tab-next")
            .role("button")
            .label(later.as_str())
            .focusable(!right_disabled)
            .disabled(right_disabled)
            .size(22.0, 37.0)
            .center()
            .hover_fill(color(WASH))
            .child(
                label(
                    "\u{203a}",
                    16.0,
                    400.0,
                    if right_disabled { FAINT } else { MUTED },
                )
                .font(TextStyle::new(16.0, 400.0).lh(16.0)),
            )
            .on_press(move |s: &mut State, tx: &mut rune::Tx| {
                s.trajectory_tab_scroll += step;
                tx.scroll_to_instant_f64("trajectory-tabs", s.trajectory_tab_scroll as f64, 0.0);
            });
        // Inside the wrapper the strip's own border moves to the wrapper.
        let strip = strip
            .border_sides([0.0; 4], Color::TRANSPARENT)
            .h(37.0)
            .border_layout();
        let wrap = row()
            .key("trajectory-tabs-wrap")
            .w_full()
            .h(38.0)
            .border_layout()
            .center_y()
            .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT))
            .child(prev)
            .child(strip)
            .child(next);
        let _ = frame;
        return wrap;
    }
    strip
}

fn details_pane(state: &State, detail: Option<&TrajectoryDetail>) -> El {
    let mut pane = col()
        .key("trajectory-blocks")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .scroll(ScrollSpec::default())
        .on_mount(|s: &mut State, tx: &mut rune::Tx| {
            s.restore_trajectory_scroll_on_mount(tx);
        })
        .on_scroll_offset_state(|s: &mut State, pos, tx: &mut rune::Tx| {
            tx.live_only();
            s.record_trajectory_pane_scroll(pos);
        })
        .px(14.0)
        .pt(12.0)
        .pb(20.0)
        .gap(10.0);
    if let Some(detail) = detail {
        if state.trajectory_detail_unstable {
            let said = tw(
                "gui.trajectory.details.unstable",
                "The entry keeps changing; try again in a moment",
            );
            let retry = tw("gui.trajectory.details.retry", "Retry");
            pane = pane.child(
                row()
                    .key("trajectory-unstable")
                    .w_full()
                    .gap(8.0)
                    .center_y()
                    .child(label(said.as_str(), PANE_TEXT, 450.0, MUTED).grow(1.0))
                    .child(
                        row()
                            .key("trajectory-unstable-retry")
                            .role("button")
                            .label(retry.as_str())
                            .focusable(true)
                            .on_press(State::retry_trajectory_descriptor)
                            .child(label(retry.as_str(), PANE_TEXT, 450.0, LINK)),
                    ),
            );
        }
        let tab = state.trajectory_tab();
        if tab == "overview" {
            pane = pane.child(overview_view(state, detail));
        } else if let Some(block) = detail.blocks.iter().find(|block| block.id == tab) {
            pane = pane.child(block_view(state, detail, block));
        } else {
            pane = pane.child(overview_view(state, detail));
        }
        if let Some(status) = &state.trajectory_status {
            pane = pane.child(label(status.as_str(), 11.5, 450.0, MUTED).wrap_anywhere());
        }
        return pane;
    }
    if let Some(fault) = &state.trajectory_descriptor_fault {
        let said = tf(
            "gui.trajectory.details.failed",
            "Could not load: {detail}",
            &[("detail", fault)],
        );
        let retry = tw("gui.trajectory.details.retry", "Retry");
        return pane.child(
            row()
                .key("trajectory-descriptor-fault")
                .w_full()
                .gap(8.0)
                .center_y()
                .child(label(said.as_str(), PANE_TEXT, 450.0, super::theme::CLAY).grow(1.0))
                .child(
                    row()
                        .key("trajectory-descriptor-retry")
                        .role("button")
                        .label(retry.as_str())
                        .focusable(true)
                        .on_press(State::retry_trajectory_descriptor)
                        .child(label(retry.as_str(), PANE_TEXT, 450.0, LINK)),
                ),
        );
    }
    if state.trajectory_waiting_epoch.is_some() {
        return pane.child(
            label(
                tw(
                    "gui.trajectory.details.waiting_list",
                    "Waiting for the list to catch up",
                )
                .as_str(),
                PANE_TEXT,
                450.0,
                MUTED,
            )
            .key("trajectory-waiting-list")
            .role("status")
            .wrap_anywhere(),
        );
    }
    if state.trajectory_detail_busy || state.trajectory_descriptor_busy {
        return pane.child(skeleton_lines("trajectory-skel"));
    }
    pane.child(skeleton_lines("trajectory-skel"))
}

pub(super) fn entrance(node: El, dy: f32, scale: f32, duration: f32) -> El {
    if !motion_allowed() {
        return node.transition(Transition::none());
    }
    let ease = Easing::cubic(0.22, 1.0, 0.36, 1.0);
    let enter = Transition::scale_anchor(scale, rune::Vec2::new(0.5, 0.0))
        .combined(Transition::offset(0.0, dy));
    node.transition(Transition::asymmetric(enter, Transition::none()))
        .transition_motion(Curve::tween(duration, ease), Anim::INSTANT)
        .transition_opacity_motion(Curve::tween(duration, ease), Anim::INSTANT)
        .enter_in_instant()
}

fn details_card(state: &State, area_width: f32, area_height: f32) -> Option<El> {
    if !state.trajectory_details_open {
        return None;
    }
    let entry_id = state.trajectory_selected.as_deref()?;
    let narrow = State::trajectory_card_narrow(area_width);
    let width = if narrow {
        (area_width - 20.0).max(120.0)
    } else {
        state.trajectory_card_width(area_width)
    };
    let stored_height = state.trajectory_card_height(area_height);
    let placed = state.trajectory_card_place(area_width, area_height, width, 240.0);
    let left = if narrow {
        10.0
    } else {
        placed
            .map(|(x, _)| x)
            .unwrap_or_else(|| (area_width - model::CARD_GAP - width).max(0.0))
    };
    let top = if narrow {
        10.0
    } else {
        placed.map(|(_, y)| y).unwrap_or(model::WF_CARD_TOP)
    };
    let height = if narrow {
        (area_height - 20.0).max(120.0)
    } else {
        stored_height.unwrap_or((area_height - top - model::CARD_GAP).max(120.0))
    };
    let detail = state.trajectory_detail.as_ref();
    let entry = entry_by_id(state, entry_id);
    let region_label = tw("gui.trajectory.details.region", "Entry details");
    let mut card = col()
        .key("trajectory-details")
        .role("region")
        .label(region_label.as_str())
        .focusable(true)
        .tab_index(-1)
        .absolute(left, top)
        .w(width)
        .h(height)
        .radius(14.0)
        .fill(color(PAPER))
        .border_sides([1.0; 4], color(RULE))
        .box_shadows_slice(&[
            shadow(
                16.0,
                42.0,
                0.0,
                Tone::rgba(0x000000, 0.16, 0x000000, 0.16).resolve(light_mode()),
            ),
            shadow(
                1.0,
                1.0,
                0.0,
                Tone::rgba(0x000000, 0.04, 0x000000, 0.04).resolve(light_mode()),
            ),
        ])
        .clip_rounded(14.0);
    if !narrow {
        let moved = state.trajectory_card_place.is_some();
        let corner_x = if moved { width - 18.0 } else { 0.0 };
        let width_state = state;
        let stored_w = width_state.trajectory_card_width.unwrap_or(width);
        let stored_h = state.trajectory_card_height;
        let area_w_c = area_width;
        let area_h_c = area_height;
        let resize_label = tw("gui.trajectory.details.resize", "Resize details");
        let resize_keys = tw(
            "gui.trajectory.details.resize_keys",
            "The arrow keys resize it.",
        );
        let size_text = match state.trajectory_card_height {
            Some(h) => tf(
                "gui.trajectory.details.size",
                "Width {width} px, height {height} px",
                &[
                    ("width", &width.round().to_string()),
                    ("height", &h.round().to_string()),
                ],
            ),
            None => tf(
                "gui.trajectory.details.size_full",
                "Width {width} px, full height",
                &[("width", &width.round().to_string())],
            ),
        };
        let help = format!("{size_text} {resize_keys}");
        let hatch_ink = color(FAINT).alpha(0.55);
        let hatch = if moved {
            rune::Shape::new()
                .line(
                    [5.0, 13.0],
                    [13.0, 5.0],
                    1.0,
                    rune::LineCap::Round,
                    hatch_ink,
                )
                .line(
                    [8.0, 13.0],
                    [13.0, 8.0],
                    1.0,
                    rune::LineCap::Round,
                    hatch_ink,
                )
        } else {
            rune::Shape::new()
                .line(
                    [5.0, 5.0],
                    [13.0, 13.0],
                    1.0,
                    rune::LineCap::Round,
                    hatch_ink,
                )
                .line(
                    [5.0, 8.0],
                    [10.0, 13.0],
                    1.0,
                    rune::LineCap::Round,
                    hatch_ink,
                )
        };
        let corner = el()
            .key("trajectory-corner")
            .role("button")
            .label(resize_label.as_str())
            .help(help)
            .focusable(true)
            .absolute(corner_x, height - 18.0)
            .size(18.0, 18.0)
            .shape(hatch)
            .cursor(if moved {
                rune::Cursor::ResizeNwse
            } else {
                rune::Cursor::ResizeNesw
            })
            .on_drag(move |s: &mut State, d: &mut rune::Drag, _| match d.phase {
                rune::Phase::Down => {
                    d.set_data_rect([stored_w, stored_h.unwrap_or(-1.0), 0.0, 0.0]);
                }
                rune::Phase::Move => {
                    let rect = d.data_rect();
                    let start_width = rect[0];
                    let start_height = if rect[1] < 0.0 { None } else { Some(rect[1]) };
                    let ceiling = if area_w_c > 0.0 {
                        (area_w_c / 2.0).floor().max(model::CARD_MIN_WIDTH)
                    } else {
                        f32::INFINITY
                    };
                    let next_width = if s.trajectory_card_place.is_some() {
                        start_width + d.dx
                    } else {
                        start_width - d.dx
                    }
                    .clamp(model::CARD_MIN_WIDTH, ceiling);
                    let max_height = (area_h_c - top - model::CARD_GAP).max(model::CARD_MIN_HEIGHT);
                    let next_height = if start_height.is_none() && d.dy == 0.0 {
                        None
                    } else {
                        Some(
                            (start_height.unwrap_or(height) + d.dy)
                                .clamp(model::CARD_MIN_HEIGHT, max_height),
                        )
                    };
                    s.resize_trajectory_card_to(next_width, next_height);
                }
                rune::Phase::Up => {}
            })
            .on_key(
                move |s: &mut State, event: &rune::KeyEvent, _tx: &mut rune::Tx| {
                    let moved = s.trajectory_card_place.is_some();
                    let wider = if moved {
                        rune::Key::Right
                    } else {
                        rune::Key::Left
                    };
                    let narrower = if moved {
                        rune::Key::Left
                    } else {
                        rune::Key::Right
                    };
                    let dw = if event.key == wider {
                        model::CARD_RESIZE_STEP
                    } else if event.key == narrower {
                        -model::CARD_RESIZE_STEP
                    } else {
                        0.0
                    };
                    let dh = if event.key == rune::Key::Down {
                        model::CARD_RESIZE_STEP
                    } else if event.key == rune::Key::Up {
                        -model::CARD_RESIZE_STEP
                    } else {
                        0.0
                    };
                    if dw == 0.0 && dh == 0.0 {
                        return false;
                    }
                    let width_now = s.trajectory_card_width(area_w_c);
                    let ceiling = if area_w_c > 0.0 {
                        (area_w_c / 2.0).floor().max(model::CARD_MIN_WIDTH)
                    } else {
                        f32::INFINITY
                    };
                    let max_height = (area_h_c - top - model::CARD_GAP).max(model::CARD_MIN_HEIGHT);
                    let height_now = s.trajectory_card_height(area_h_c);
                    let next_height = if height_now.is_none() && dh == 0.0 {
                        None
                    } else {
                        Some(
                            (height_now.unwrap_or(height) + dh)
                                .clamp(model::CARD_MIN_HEIGHT, max_height),
                        )
                    };
                    s.resize_trajectory_card_to(
                        (width_now + dw).clamp(model::CARD_MIN_WIDTH, ceiling.max(width_now + dw)),
                        next_height,
                    );
                    true
                },
            );
        card = card.child(corner);
    }
    // Head: drag surface (tag + name), then the jump, pin and close controls.
    let mut head = row()
        .key("trajectory-details-head")
        .w_full()
        .min_h(40.0)
        .pt(8.0)
        .pb(8.0)
        .pl(14.0)
        .pr(10.0)
        .gap(8.0)
        .center_y()
        .border_layout()
        .border_sides([0.0, 0.0, 1.0, 0.0], color(LINE_SOFT));
    if let Some(entry) = entry {
        let detail_clone = detail;
        let entry_clone = entry.clone();
        let area_w_c = area_width;
        let area_h_c = area_height;
        let home_x = area_width - model::CARD_GAP - width;
        let start_width = width;
        let start_height = state.trajectory_card_height(area_h_c);
        let mut surface = row().grow(1.0).min_w(0.0).center_y().gap(8.0);
        if let Some(detail) = detail_clone {
            surface = surface.child(kind_tag_and_name(state, detail, Some(&entry_clone)));
        } else {
            surface = surface.child(
                label(entry_clone.span_name.as_str(), 12.5, 500.0, TEXT)
                    .grow(1.0)
                    .min_w(0.0)
                    .truncate(),
            );
        }
        if !narrow {
            let surface = surface.on_drag(
                move |s: &mut State, d: &mut rune::Drag, tx: &mut rune::Tx| match d.phase {
                    rune::Phase::Down => {
                        tx.focus("trajectory-details", false);
                        let place = s
                            .trajectory_card_place
                            .unwrap_or((home_x, model::WF_CARD_TOP));
                        d.set_data_rect([place.0, place.1, 0.0, 0.0]);
                    }
                    rune::Phase::Move => {
                        if d.dx.abs() + d.dy.abs() < model::CARD_DRAG_THRESHOLD {
                            return;
                        }
                        let rect = d.data_rect();
                        let held = model::hold_card_place(
                            (rect[0] + d.dx, rect[1] + d.dy),
                            s.trajectory_card_width(area_w_c),
                            s.trajectory_card_height(area_h_c)
                                .unwrap_or((area_h_c - rect[1] - model::CARD_GAP).max(120.0)),
                            area_w_c,
                            area_h_c,
                        );
                        s.set_trajectory_card_place(Some(held));
                    }
                    rune::Phase::Up => {
                        if d.dx.abs() + d.dy.abs() < model::CARD_DRAG_THRESHOLD {
                            return;
                        }
                        let rect = d.data_rect();
                        let kept_height = s
                            .trajectory_card_height(area_h_c)
                            .unwrap_or((area_h_c - rect[1] - model::CARD_GAP).max(120.0));
                        s.drop_trajectory_card(
                            (rect[0] + d.dx, rect[1] + d.dy),
                            kept_height,
                            model::WF_CARD_TOP,
                            area_w_c,
                            area_h_c,
                        );
                        let _ = (start_width, start_height);
                    }
                },
            );
            head = head.child(surface);
        } else {
            head = head.child(surface);
        }
        if let Some(jump) = scope_jump_button(state, &entry_clone) {
            head = head.child(jump);
        }
    } else {
        let name = entry
            .map(|entry| entry.span_name.clone())
            .unwrap_or_default();
        head = head.child(label(name.as_str(), 12.5, 500.0, TEXT).grow(1.0).truncate());
    }
    if let Some(detail) = detail {
        let pin = state.trajectory_pinned_tab() == Some(state.trajectory_tab());
        let pin_word = if pin {
            tw("gui.trajectory.details.unpin", "Unpin this tab")
        } else {
            tw("gui.trajectory.details.pin", "Pin this tab")
        };
        let pin_ink = if pin { super::theme::AMBER } else { FAINT };
        head = head.child(
            row()
                .key("trajectory-pin")
                .role("button")
                .label(pin_word.as_str())
                .help(pin_word.clone())
                .checked(pin)
                .focusable(true)
                .size(26.0, 26.0)
                .center()
                .radius(7.0)
                .hover_fill(color(WASH))
                .child(glyph(&icons::PIN, 15.0, pin_ink))
                .on_press(State::toggle_trajectory_pin),
        );
        let _ = detail;
    }
    let close_label = if narrow {
        tw("gui.trajectory.details.back", "Back to list")
    } else {
        tw("gui.trajectory.details.close", "Close details")
    };
    let close = row()
        .key("trajectory-details-close")
        .role("button")
        .label(close_label.as_str())
        .help(close_label.clone())
        .focusable(true)
        .h(26.0)
        .min_w(26.0)
        .px(8.0)
        .center()
        .radius(7.0)
        .hover_fill(color(WASH))
        .on_press(|s: &mut State, tx: &mut rune::Tx| s.close_trajectory_details(tx));
    let close = if narrow {
        close.child(label(close_label.as_str(), 12.0, 450.0, MUTED))
    } else {
        close.child(glyph(&icons::CLOSE, 13.0, MUTED))
    };
    head = head.child(close);
    card = card.child(head);
    if let Some(detail) = detail {
        card = card.child(tabs_strip(state, detail, width));
    }
    let pane = details_pane(state, detail);
    card = card.child(if narrow { pane } else { pane.mb(18.0) });
    Some(card)
}

// -- page ----------------------------------------------------------------

fn trajectory_status_line(state: &State) -> Option<El> {
    let mut lines: Vec<El> = Vec::new();
    let has_entries = state
        .trajectory_entries
        .as_ref()
        .is_some_and(|entries| !entries.is_empty());
    if let Some(index) = &state.trajectory_index_state {
        if index.phase != "ready" && has_entries {
            let done = format!("{:.1}", index.scanned_bytes as f64 / (1024.0 * 1024.0));
            let total = format!("{:.1}", index.total_bytes as f64 / (1024.0 * 1024.0));
            let text = tf(
                "gui.trajectory.scanning",
                "Scanning {done} / {total} MiB",
                &[("done", &done), ("total", &total)],
            );
            lines.push(label(text.as_str(), 11.5, 450.0, MUTED).key("trajectory-status-scan"));
        }
        if index.head_truncated > 0 {
            let text = tf(
                "gui.trajectory.truncated",
                "{n} earliest entries not shown",
                &[("n", &index.head_truncated.to_string())],
            );
            lines.push(label(text.as_str(), 11.5, 450.0, MUTED).key("trajectory-status-head"));
        }
        if let Some(failure) = &index.failure {
            let text = tf(
                "gui.trajectory.failure",
                "Index failed: {detail}",
                &[("detail", failure)],
            );
            lines.push(
                label(text.as_str(), 11.5, 450.0, super::theme::CLAY)
                    .key("trajectory-status-index"),
            );
        }
    }
    if let Some(fault) = &state.trajectory_fault {
        let text = tf(
            "gui.trajectory.fault",
            "Live update failed: {detail}",
            &[("detail", fault)],
        );
        lines.push(
            label(text.as_str(), 11.5, 450.0, super::theme::CLAY).key("trajectory-status-fault"),
        );
    }
    if state.trajectory_state.is_some()
        && !state
            .trajectory_state
            .as_ref()
            .is_some_and(|trajectory| trajectory.recording_enabled)
    {
        lines.push(
            label(
                tw(
                    "gui.trajectory.not_recording",
                    "Tracing is off; the list will not grow",
                )
                .as_str(),
                11.5,
                450.0,
                MUTED,
            )
            .key("trajectory-status-recording"),
        );
    }
    if lines.is_empty() {
        return None;
    }
    let mut row = row()
        .key("trajectory-status")
        .role("status")
        .w_full()
        .flex_wrap()
        .gap(14.0);
    for line in lines {
        row = row.child(line);
    }
    Some(row)
}

fn crash_panel(fault: &str) -> El {
    let said = tf(
        "gui.trajectory.crash",
        "The trace could not be drawn: {detail}",
        &[("detail", fault)],
    );
    let retry = tw("gui.trajectory.crash_retry", "Try again");
    col()
        .key("trajectory-crash")
        .role("alert")
        .label(said.as_str())
        .w_full()
        .gap(8.0)
        .padding(12.0)
        .radius(10.0)
        .fill(color(super::theme::CARD_GLASS))
        .border_sides([1.0; 4], color(super::theme::CLAY))
        .child(label(said.as_str(), 12.5, 500.0, super::theme::CLAY).wrap_anywhere())
        .child(
            row()
                .key("trajectory-crash-retry")
                .role("button")
                .label(retry.as_str())
                .focusable(true)
                .h(26.0)
                .px(10.0)
                .center()
                .radius(7.0)
                .hover_fill(color(WASH))
                .child(label(retry.as_str(), PANE_TEXT, 500.0, TEXT))
                .on_press(State::refresh_trajectory),
        )
}

pub(super) fn trajectory_page(state: &State, cx: &mut Cx<State>, layout: Layout) -> El {
    let compact = layout.width <= SPLIT_COMPACT;
    let padding = 14.0;
    let page_width = (layout.width - 2.0 * padding).max(240.0);
    let title = tw("gui.trajectory.show", "Trajectory");
    let mut panel = col()
        .key("trajectory-page")
        .w_full()
        .h_full()
        .fill(color(PAGE));
    let header = row()
        .w_full()
        .min_h(38.0)
        .px(padding)
        .center_y()
        .justify_between()
        .child(label(title.as_str(), FS_PAGE, 600.0, TEXT))
        .child(
            row()
                .gap(8.0)
                .center_y()
                .child(view_switch(false, layout.width < PHONE))
                .child(button(
                    "trajectory-refresh",
                    "Refresh",
                    false,
                    !state.trajectory_busy,
                    State::refresh_trajectory,
                ))
                .child(icon_button(
                    "trajectory-close",
                    &icons::CLOSE,
                    "Close",
                    false,
                    true,
                    State::close_trajectory,
                )),
        );
    panel = panel.child(header);
    let mut island = col()
        .key("trajectory-island")
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .radius(16.0)
        .clip_rounded(16.0)
        .fill(color(TRAJ_GLASS))
        .border_sides([1.0; 4], color(TRAJ_EDGE))
        .backdrop_blur(rune::BackdropBlur::new(22.0).saturate(1.25))
        .box_shadow(rune::Shadow {
            inset: true,
            ..shadow(
                1.0,
                0.0,
                0.0,
                Color::WHITE.alpha(if light_mode() { 0.55 } else { 0.06 }),
            )
        })
        .box_shadow(shadow(
            24.0,
            60.0,
            -38.0,
            Tone::rgba(0x1f2328, 0.38, 0x000000, 1.0).resolve(light_mode()),
        ));
    if let Some(error) = &state.error {
        island = island.child(
            label(error, 13.0, 500.0, ERROR)
                .px(20.0)
                .pt(8.0)
                .wrap_anywhere(),
        );
    }
    if state.selected.is_none() {
        let empty =
            label("Open a session to see its trajectory.", 13.0, 500.0, MUTED).padding(20.0);
        panel = panel.child(
            col()
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .px(padding)
                .pb(padding)
                .pt(6.0)
                .child(island.child(empty)),
        );
        return panel;
    }
    if let Some(status) = trajectory_status_line(state) {
        island = island.child(status.px(20.0).pt(6.0).pb(4.0));
    }
    let Some(entries) = &state.trajectory_entries else {
        let inside = if let Some(fault) = &state.trajectory_fault {
            crash_panel(fault).padding(14.0)
        } else {
            label(
                if state.trajectory_busy {
                    "Loading trajectory..."
                } else {
                    "No trajectory loaded."
                },
                14.0,
                500.0,
                MUTED,
            )
            .padding(20.0)
        };
        panel = panel.child(
            col()
                .w_full()
                .grow(1.0)
                .min_h(0.0)
                .px(padding)
                .pb(padding)
                .pt(6.0)
                .child(island.child(inside)),
        );
        return panel;
    };
    let estimated_body = (layout.visible_height() - 38.0 - 6.0 - padding - 38.0).max(180.0);
    let measured = cx.layout_size("trajectory-body");
    let area_width = measured
        .map(|size| size[0])
        .filter(|width| *width > 0.0)
        .unwrap_or(page_width);
    let area_height = measured
        .map(|size| size[1])
        .filter(|height| *height > 0.0)
        .unwrap_or(estimated_body);
    let mut body = col().key("trajectory-body").w_full().grow(1.0).min_h(0.0);
    body = body.child(super::waterfall::waterfall(state, area_width, area_height));
    if let Some(card) = details_card(state, area_width, area_height) {
        body = body.child(card);
    }
    let _ = (entries, compact);
    island = island.child(body);
    let frame = col()
        .w_full()
        .grow(1.0)
        .min_h(0.0)
        .px(padding)
        .pb(padding)
        .pt(6.0)
        .child(island);
    panel.child(frame)
}
