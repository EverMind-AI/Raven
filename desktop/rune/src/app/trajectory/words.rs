//! The trajectory page's vocabulary tables: block titles, kind and tool
//! labels, availability, reason, integrity, note, status, evidence, basis,
//! timing and usage keys, and the readings the overview makes of a preview.

use serde_json::Value;

use crate::protocol::{TrajectoryBlockDescriptor, TrajectoryDetail, TrajectoryEntry};

const BLOCK_TITLES: &[(&str, &str)] = &[
    ("content", "gui.trajectory.block.content"),
    ("media", "gui.trajectory.block.media"),
    ("origin", "gui.trajectory.block.origin"),
    ("capabilities", "gui.trajectory.block.capabilities"),
    ("end", "gui.trajectory.block.end"),
    ("turn", "gui.trajectory.block.turn"),
    ("messages", "gui.trajectory.block.messages"),
    ("system", "gui.trajectory.block.system"),
    ("prompt", "gui.trajectory.block.prompt"),
    ("model", "gui.trajectory.block.model"),
    ("tools", "gui.trajectory.block.tools"),
    ("request", "gui.trajectory.block.request"),
    ("thinking", "gui.trajectory.block.thinking"),
    ("reasoning", "gui.trajectory.block.reasoning"),
    ("thinkingBlocks", "gui.trajectory.block.thinkingBlocks"),
    ("toolCalls", "gui.trajectory.block.toolCalls"),
    ("finish", "gui.trajectory.block.finish"),
    ("usage", "gui.trajectory.block.usage"),
    ("response", "gui.trajectory.block.response"),
    ("tool", "gui.trajectory.block.tool"),
    ("params", "gui.trajectory.block.params"),
    ("schema", "gui.trajectory.block.schema"),
    ("result", "gui.trajectory.block.result"),
    ("skill", "gui.trajectory.block.skill"),
    ("skills", "gui.trajectory.block.skills"),
    ("stats", "gui.trajectory.block.stats"),
    ("query", "gui.trajectory.block.query"),
    ("decision", "gui.trajectory.block.decision"),
    ("task", "gui.trajectory.block.task"),
    ("candidates", "gui.trajectory.block.candidates"),
    ("agent", "gui.trajectory.block.agent"),
    ("settings", "gui.trajectory.block.settings"),
    ("hits", "gui.trajectory.block.hits"),
    ("injected", "gui.trajectory.block.injected"),
    ("used", "gui.trajectory.block.used"),
    ("position", "gui.trajectory.block.position"),
    ("operation", "gui.trajectory.block.operation"),
    ("qa", "gui.trajectory.block.qa"),
    ("summary", "gui.trajectory.block.summary"),
    ("plugin", "gui.trajectory.block.plugin"),
    ("contribution", "gui.trajectory.block.contribution"),
    ("transcript", "gui.trajectory.block.transcript"),
    ("frames", "gui.trajectory.block.frames"),
    ("replay", "gui.trajectory.block.replay"),
    ("attributes", "gui.trajectory.block.attributes"),
    ("error", "gui.trajectory.block.error"),
    ("timing", "gui.trajectory.block.timing"),
    ("relations", "gui.trajectory.block.relations"),
    ("integrity", "gui.trajectory.block.integrity"),
    ("raw", "gui.trajectory.block.raw"),
    ("outline", "gui.trajectory.block.outline"),
];

pub const INTERNAL_BLOCKS: &[&str] = &["outline", "files", "file"];

pub const USAGE_LABELS: &[(&str, &str)] = &[
    ("total", "gui.trajectory.usage.total"),
    ("input", "gui.trajectory.usage.input"),
    ("cache_read", "gui.trajectory.usage.cache_read"),
    ("cache_write", "gui.trajectory.usage.cache_write"),
    ("output", "gui.trajectory.usage.output"),
    ("reasoning", "gui.trajectory.usage.reasoning"),
    ("cost", "gui.trajectory.usage.cost"),
    ("unknown", "gui.trajectory.usage.unknown"),
    ("not_recorded", "gui.trajectory.usage.not_recorded"),
];

pub const RELATION_LINKS: &[(&str, &str)] = &[
    ("sibling_entries", "entry"),
    ("turn_span_id", "span"),
    ("parent_span_id", "span"),
    ("trace.dispatched_by_span_id", "dispatched"),
];

pub const AVAILABILITY: &[(&str, &str)] = &[
    ("empty", "gui.trajectory.avail.empty"),
    ("not_recorded", "gui.trajectory.avail.not_recorded"),
    ("missing", "gui.trajectory.avail.missing"),
    ("truncated", "gui.trajectory.avail.truncated"),
    ("unreadable", "gui.trajectory.avail.unreadable"),
    ("unsupported", "gui.trajectory.avail.unsupported"),
];

pub const REASONS: &[(&str, &str)] = &[
    ("not_loaded", "gui.trajectory.reason.not_loaded"),
    ("schema_unproven", "gui.trajectory.reason.schema_unproven"),
    ("preview_dropped", "gui.trajectory.reason.preview_dropped"),
    ("not_recorded", "gui.trajectory.reason.not_recorded"),
    ("artifact_missing", "gui.trajectory.reason.artifact_missing"),
    (
        "artifact_unreadable",
        "gui.trajectory.reason.artifact_unreadable",
    ),
    (
        "artifact_outside_store",
        "gui.trajectory.reason.artifact_outside_store",
    ),
    (
        "artifact_truncated",
        "gui.trajectory.reason.artifact_truncated",
    ),
    (
        "reasoning_withheld",
        "gui.trajectory.reason.reasoning_withheld",
    ),
];

pub const INTEGRITY: &[(&str, &str)] = &[
    (
        "artifact_outside_store",
        "gui.trajectory.integrity.artifact_outside_store",
    ),
    (
        "artifact_missing",
        "gui.trajectory.integrity.artifact_missing",
    ),
    (
        "artifact_unreadable",
        "gui.trajectory.integrity.artifact_unreadable",
    ),
    (
        "artifact_truncated",
        "gui.trajectory.integrity.artifact_truncated",
    ),
    ("blob_missing", "gui.trajectory.integrity.blob_missing"),
    ("blob_truncated", "gui.trajectory.integrity.blob_truncated"),
];

pub const NOTES: &[(&str, &str)] = &[
    ("outer_only", "gui.trajectory.note.outer_only"),
    (
        "in_progress_snapshot",
        "gui.trajectory.note.in_progress_snapshot",
    ),
    ("data_incomplete", "gui.trajectory.note.data_incomplete"),
];

pub const STATUSES: &[(&str, &str)] = &[
    ("running", "gui.trajectory.status.running"),
    ("ok", "gui.trajectory.status.ok"),
    ("error", "gui.trajectory.status.error"),
    ("cancelled", "gui.trajectory.status.cancelled"),
    ("unknown", "gui.trajectory.status.unknown"),
];

pub const EVIDENCE: &[(&str, &str)] = &[
    ("span_error", "gui.trajectory.evidence.span_error"),
    ("tool_error", "gui.trajectory.evidence.tool_error"),
    (
        "tool_result_error",
        "gui.trajectory.evidence.tool_result_error",
    ),
    (
        "result_error_key",
        "gui.trajectory.evidence.result_error_key",
    ),
    (
        "result_error_flag",
        "gui.trajectory.evidence.result_error_flag",
    ),
    (
        "result_error_status",
        "gui.trajectory.evidence.result_error_status",
    ),
    ("outer_only", "gui.trajectory.evidence.outer_only"),
];

pub const BASES: &[(&str, &str)] = &[
    ("zero", "gui.trajectory.basis.zero"),
    ("span_full", "gui.trajectory.basis.span_full"),
    ("shared", "gui.trajectory.basis.shared"),
    ("not_recorded", "gui.trajectory.basis.not_recorded"),
    ("unknown", "gui.trajectory.basis.unknown"),
];

pub const TIMING_LABELS: &[(&str, &str)] = &[
    ("event_time", "gui.trajectory.timing.event_time"),
    ("operation_start", "gui.trajectory.timing.operation_start"),
    ("operation_end", "gui.trajectory.timing.operation_end"),
    ("duration_ms", "gui.trajectory.timing.duration"),
    ("charged_ms", "gui.trajectory.timing.charged"),
    ("duration_owner", "gui.trajectory.timing.owner"),
];

const KNOWN_KINDS: &[(&str, &str)] = &[
    ("user.input", "gui.trajectory.kind.user_input"),
    ("turn.end", "gui.trajectory.kind.turn_end"),
    ("llm.input", "gui.trajectory.kind.llm_input"),
    ("llm.thinking", "gui.trajectory.kind.llm_thinking"),
    ("llm.output", "gui.trajectory.kind.llm_output"),
    ("tool.input", "gui.trajectory.kind.tool_input"),
    ("tool.output", "gui.trajectory.kind.tool_output"),
];

const NAMED_KINDS: &[(&str, &str)] = &[
    ("skill.read", "gui.trajectory.kind.skill_read"),
    ("skill.inject", "gui.trajectory.kind.skill_inject"),
    (
        "skill.rewrite.input",
        "gui.trajectory.kind.skill_rewrite_input",
    ),
    (
        "skill.rewrite.output",
        "gui.trajectory.kind.skill_rewrite_output",
    ),
    ("skill.gate.input", "gui.trajectory.kind.skill_gate_input"),
    ("skill.gate.output", "gui.trajectory.kind.skill_gate_output"),
    (
        "context.curate.input",
        "gui.trajectory.kind.context_curate_input",
    ),
    (
        "context.curate.output",
        "gui.trajectory.kind.context_curate_output",
    ),
    ("memory.recall", "gui.trajectory.kind.memory_recall"),
    ("memory.store", "gui.trajectory.kind.memory_store"),
    (
        "memory.feedback.summary",
        "gui.trajectory.kind.memory_feedback",
    ),
    (
        "memory.enqueue.summary",
        "gui.trajectory.kind.memory_enqueue",
    ),
    (
        "memory.extract.summary",
        "gui.trajectory.kind.memory_extract",
    ),
    (
        "memory.profile_refresh.summary",
        "gui.trajectory.kind.memory_profile_refresh",
    ),
    (
        "memory.consolidate.summary",
        "gui.trajectory.kind.memory_consolidate",
    ),
    ("subagent.run", "gui.trajectory.kind.subagent_run"),
    ("span.error", "gui.trajectory.kind.span_error"),
    ("span.malformed", "gui.trajectory.kind.span_malformed"),
    ("span.unreadable", "gui.trajectory.kind.span_unreadable"),
    ("plugin.load.summary", "gui.trajectory.kind.plugin_load"),
];

const TOOL_KINDS: &[(&str, &str)] = &[
    ("read", "gui.trajectory.tool.read"),
    ("edit", "gui.trajectory.tool.edit"),
    ("delete", "gui.trajectory.tool.delete"),
    ("move", "gui.trajectory.tool.move"),
    ("search", "gui.trajectory.tool.search"),
    ("execute", "gui.trajectory.tool.execute"),
    ("think", "gui.trajectory.tool.think"),
    ("fetch", "gui.trajectory.tool.fetch"),
    ("switch_mode", "gui.trajectory.tool.switch_mode"),
    ("other", "gui.trajectory.tool.other"),
];

fn lookup(table: &'static [(&'static str, &'static str)], code: &str) -> Option<&'static str> {
    table
        .iter()
        .find(|(key, _)| *key == code)
        .map(|(_, value)| *value)
}

pub fn block_title_key(id: &str) -> Option<&'static str> {
    lookup(BLOCK_TITLES, id)
}

pub fn usage_label_key(row: &str) -> Option<&'static str> {
    lookup(USAGE_LABELS, row)
}

pub fn relation_link_kind(key: &str) -> Option<&'static str> {
    lookup(RELATION_LINKS, key)
}

pub fn availability_key(code: &str) -> Option<&'static str> {
    lookup(AVAILABILITY, code)
}

pub fn reason_key(code: &str) -> Option<&'static str> {
    lookup(REASONS, code)
}

pub fn unavailable_label(reason: Option<&str>, availability: &str) -> String {
    reason
        .and_then(reason_key)
        .or_else(|| availability_key(availability))
        .and_then(crate::i18n::shared)
        .unwrap_or_else(|| reason.unwrap_or(availability).to_owned())
}

pub fn integrity_key(code: &str) -> Option<&'static str> {
    lookup(INTEGRITY, code)
}

pub fn note_key(code: &str) -> Option<&'static str> {
    lookup(NOTES, code)
}

pub fn status_key(status: &str) -> Option<&'static str> {
    lookup(STATUSES, status)
}

pub fn evidence_key(code: &str) -> Option<&'static str> {
    lookup(EVIDENCE, code)
}

pub fn basis_key(code: &str) -> Option<&'static str> {
    lookup(BASES, code)
}

pub fn timing_label_key(key: &str) -> Option<&'static str> {
    lookup(TIMING_LABELS, key)
}

pub fn tool_key(name: &str) -> Option<&'static str> {
    lookup(TOOL_KINDS, name)
}

pub fn kind_key(kind: &str) -> Option<&'static str> {
    if let Some(key) = lookup(KNOWN_KINDS, kind).or_else(|| lookup(NAMED_KINDS, kind)) {
        return Some(key);
    }
    if kind.starts_with("personalize.") && kind.ends_with(".input") {
        return Some("gui.trajectory.kind.personalize_input");
    }
    if kind.starts_with("personalize.") && kind.ends_with(".output") {
        return Some("gui.trajectory.kind.personalize_output");
    }
    if kind.starts_with("subagent.external") {
        return Some("gui.trajectory.kind.subagent_external");
    }
    kind.ends_with(".summary")
        .then_some("gui.trajectory.kind.summary")
}

pub fn is_known_kind(kind: &str) -> bool {
    lookup(KNOWN_KINDS, kind).is_some()
}

pub fn kind_slug(kind: &str) -> &'static str {
    if !is_known_kind(kind) {
        return "other";
    }
    match kind {
        "user.input" => "user-input",
        "turn.end" => "turn-end",
        "llm.input" => "llm-input",
        "llm.thinking" => "llm-thinking",
        "llm.output" => "llm-output",
        "tool.input" => "tool-input",
        "tool.output" => "tool-output",
        _ => "other",
    }
}

/// What the overview shows of a block preview and whether there is more
/// behind it.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct PreviewSummary {
    pub clipped: bool,
    pub total: Option<u64>,
    pub shown: Option<usize>,
}

pub fn preview_summary(block: &TrajectoryBlockDescriptor) -> PreviewSummary {
    let total = block.total_items;
    if block.reason.as_deref() == Some("preview_dropped") {
        return PreviewSummary {
            clipped: true,
            total,
            shown: None,
        };
    }
    let preview = block.preview.as_ref();
    match block.renderer.as_str() {
        "text" => PreviewSummary {
            clipped: preview
                .and_then(Value::as_str)
                .is_some_and(|text| text.ends_with('\u{2026}')),
            total: None,
            shown: None,
        },
        "json" => match preview {
            Some(Value::Array(items)) => PreviewSummary {
                clipped: total.is_some_and(|total| total > items.len() as u64),
                total,
                shown: Some(items.len()),
            },
            Some(Value::Object(map)) => {
                let more = map.get("$more_keys").and_then(Value::as_u64);
                PreviewSummary {
                    clipped: more.is_some_and(|more| more > 0),
                    total: None,
                    shown: None,
                }
            }
            _ => PreviewSummary {
                clipped: false,
                total: None,
                shown: None,
            },
        },
        "messages" | "items" | "references" | "key_values" => {
            let shown = preview.and_then(Value::as_array).map_or(0, Vec::len);
            PreviewSummary {
                clipped: total.is_some_and(|total| total > shown as u64),
                total,
                shown: Some(shown),
            }
        }
        _ => PreviewSummary {
            clipped: false,
            total,
            shown: None,
        },
    }
}

/// The name under the details tag: the tool's from the row's own meta, else
/// a skill's, a model's, a plugin's or an agent's when the descriptor's
/// blocks carry it in their preview, the span name otherwise.
pub fn short_name(detail: &TrajectoryDetail, entry: Option<&TrajectoryEntry>) -> String {
    if let Some(tool) = entry
        .and_then(|entry| entry.meta.get("tool"))
        .and_then(Value::as_str)
        .filter(|tool| !tool.is_empty())
    {
        return tool.to_owned();
    }
    for (block_id, key) in [
        ("skill", "skill.name"),
        ("model", "model"),
        ("plugin", "plugin.name"),
        ("agent", "subagent.label"),
    ] {
        let Some(block) = detail.blocks.iter().find(|block| block.id == block_id) else {
            continue;
        };
        let Some(items) = block.preview.as_ref().and_then(Value::as_array) else {
            continue;
        };
        let item = items.iter().find(|item| {
            item.as_object()
                .and_then(|map| map.get("key"))
                .and_then(Value::as_str)
                == Some(key)
        });
        let value = item
            .and_then(|item| item.as_object())
            .and_then(|map| map.get("value"));
        match value {
            Some(Value::String(text)) => return text.clone(),
            Some(Value::Number(number)) => return number.to_string(),
            _ => {}
        }
    }
    detail.span_name.clone()
}

/// The kind's word: the catalogue's for a kind it names, the kind itself
/// otherwise.
pub fn kind_label(kind: &str) -> String {
    let Some(key) = kind_key(kind) else {
        return kind.to_owned();
    };
    crate::i18n::shared(key).unwrap_or_else(|| kind.to_owned())
}

/// A tool call's name for the page: an external agent's tool kind in the
/// page's language, any other name as it is.
pub fn tool_label(name: &str) -> String {
    let Some(key) = tool_key(name) else {
        return name.to_owned();
    };
    crate::i18n::shared(key).unwrap_or_else(|| name.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn unavailable_items_prefer_the_reason_then_the_availability() {
        assert_eq!(
            unavailable_label(Some("artifact_missing"), "missing"),
            crate::i18n::shared("gui.trajectory.reason.artifact_missing").unwrap()
        );
        assert_eq!(
            unavailable_label(Some("new_reason"), "missing"),
            crate::i18n::shared("gui.trajectory.avail.missing").unwrap()
        );
        assert_eq!(unavailable_label(None, ""), "");
        assert_eq!(unavailable_label(Some("new_reason"), ""), "new_reason");
    }

    #[test]
    fn every_block_id_has_a_catalogue_word() {
        for (_, key) in BLOCK_TITLES {
            assert!(
                crate::i18n::shared(key).is_some(),
                "missing catalogue key {key}"
            );
        }
        assert_eq!(
            block_title_key("content"),
            Some("gui.trajectory.block.content")
        );
        assert_eq!(block_title_key("unknown-block"), None);
    }

    #[test]
    fn kind_words_cover_the_seven_and_the_families() {
        assert_eq!(
            kind_key("tool.input"),
            Some("gui.trajectory.kind.tool_input")
        );
        assert_eq!(
            kind_key("skill.read"),
            Some("gui.trajectory.kind.skill_read")
        );
        assert_eq!(
            kind_key("personalize.profile.input"),
            Some("gui.trajectory.kind.personalize_input")
        );
        assert_eq!(
            kind_key("subagent.external.start"),
            Some("gui.trajectory.kind.subagent_external")
        );
        assert_eq!(
            kind_key("plugin.load.summary"),
            Some("gui.trajectory.kind.plugin_load")
        );
        assert_eq!(
            kind_key("memory.enqueue.summary"),
            Some("gui.trajectory.kind.memory_enqueue")
        );
        assert_eq!(
            kind_key("weird.thing.summary"),
            Some("gui.trajectory.kind.summary")
        );
        assert_eq!(kind_key("model_call"), None);
        assert_eq!(kind_slug("llm.output"), "llm-output");
        assert_eq!(kind_slug("skill.read"), "other");
        assert_eq!(kind_label("model_call"), "model_call");
    }

    #[test]
    fn tool_kinds_are_worded_and_other_names_pass_through() {
        crate::i18n::set_language("en");
        assert_eq!(tool_label("read"), "Read");
        assert_eq!(tool_label("switch_mode"), "Switch mode");
        assert_eq!(tool_label("bash"), "bash");
    }

    #[test]
    fn a_preview_says_whether_it_was_cut() {
        let mut block = TrajectoryBlockDescriptor {
            id: "content".into(),
            renderer: "text".into(),
            availability: "available".into(),
            preview: Some(json!("a long line\u{2026}")),
            ..Default::default()
        };
        assert!(preview_summary(&block).clipped);
        block.preview = Some(json!("whole"));
        assert!(!preview_summary(&block).clipped);
        block.renderer = "items".into();
        block.total_items = Some(5);
        block.preview = Some(json!([{"name": "a"}]));
        let summary = preview_summary(&block);
        assert!(summary.clipped && summary.total == Some(5) && summary.shown == Some(1));
        block.reason = Some("preview_dropped".into());
        assert!(preview_summary(&block).clipped);
    }

    #[test]
    fn the_short_name_prefers_the_tool_then_the_descriptor_previews() {
        let mut entry = TrajectoryEntry {
            entry_id: "a".into(),
            span_name: "span.name".into(),
            ..Default::default()
        };
        let mut detail = TrajectoryDetail {
            entry_id: "a".into(),
            span_name: "span.name".into(),
            ..Default::default()
        };
        assert_eq!(short_name(&detail, Some(&entry)), "span.name");
        detail.blocks.push(TrajectoryBlockDescriptor {
            id: "model".into(),
            renderer: "key_values".into(),
            preview: Some(json!([{"key": "model", "value": "raven-chat"}])),
            ..Default::default()
        });
        assert_eq!(short_name(&detail, Some(&entry)), "raven-chat");
        entry.meta.insert("tool".into(), json!("search"));
        assert_eq!(short_name(&detail, Some(&entry)), "search");
    }

    #[test]
    fn every_trajectory_word_is_wired_in_the_rune_client() {
        let catalogue: serde_json::Value =
            serde_json::from_str(include_str!("../../../../../i18n/messages.json"))
                .expect("the catalogue is JSON");
        let ui = catalogue
            .get("ui")
            .and_then(serde_json::Value::as_object)
            .expect("ui");
        let sources = [
            include_str!("words.rs"),
            include_str!("../../view/trajectory_view.rs"),
            include_str!("../../view/waterfall.rs"),
            include_str!("../../view.rs"),
        ]
        .concat();
        let mut count = 0;
        for (key, value) in ui {
            if !key.starts_with("gui.trajectory.") {
                continue;
            }
            count += 1;
            assert!(
                sources.contains(key.as_str()),
                "{key} is not wired in the Rune trajectory view"
            );
            assert!(
                value
                    .get("en")
                    .and_then(serde_json::Value::as_str)
                    .is_some_and(|text| !text.is_empty()),
                "{key} has no English text"
            );
            assert!(
                value
                    .get("zh")
                    .and_then(serde_json::Value::as_str)
                    .is_some_and(|text| !text.is_empty()),
                "{key} has no Chinese text"
            );
        }
        assert_eq!(count, 276, "the trajectory section changed size");
    }

    #[test]
    fn catalogue_words_are_ascii_keys() {
        for table in [
            AVAILABILITY,
            REASONS,
            INTEGRITY,
            NOTES,
            STATUSES,
            EVIDENCE,
            BASES,
            TIMING_LABELS,
            USAGE_LABELS,
            RELATION_LINKS,
        ] {
            for (_, key) in table {
                assert!(key.is_ascii(), "key must be ascii: {key}");
            }
        }
    }
}
