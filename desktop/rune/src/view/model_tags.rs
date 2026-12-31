//! What a model can do, as the picker names it: capability words and the
//! context window its provider published, following the web client's tags.

use super::*;
use crate::protocol::ModelLabel;

/// One capability the tag row draws, in the order the web client draws them:
/// the registry id, the shared catalogue key, and the English fallback.
const CAPABILITIES: [(&str, &str, &str); 13] = [
    ("reasoning", "gui.model.cap.reasoning", "Reasoning"),
    ("function-call", "gui.model.cap.function_call", "Tool calls"),
    (
        "structured-output",
        "gui.model.cap.structured_output",
        "Structured output",
    ),
    (
        "image-recognition",
        "gui.model.cap.image_in",
        "Reads images",
    ),
    ("audio-recognition", "gui.model.cap.audio_in", "Reads audio"),
    ("video-recognition", "gui.model.cap.video_in", "Reads video"),
    ("file-input", "gui.model.cap.file_in", "Takes files"),
    (
        "image-generation",
        "gui.model.cap.image_out",
        "Makes images",
    ),
    ("audio-generation", "gui.model.cap.audio_out", "Makes audio"),
    ("video-generation", "gui.model.cap.video_out", "Makes video"),
    ("embedding", "gui.model.cap.embedding", "Embeddings"),
    ("rerank", "gui.model.cap.rerank", "Reranking"),
    ("computer-use", "gui.model.cap.computer_use", "Computer use"),
];

pub(super) struct ModelFacts {
    pub help: String,
    pub window: String,
}

/// `128000` reads as `128K` and `1000000` as `1M`, the compact window label
/// the web client shows beside a model.
fn context_label(tokens: u64) -> String {
    if tokens >= 1_000_000 {
        let millions = tokens as f64 / 1_000_000.0;
        if millions >= 10.0 || millions.fract() == 0.0 {
            format!("{}M", millions.round() as u64)
        } else {
            format!("{millions:.1}M")
        }
    } else if tokens >= 1_000 {
        format!("{}K", (tokens as f64 / 1000.0).round() as u64)
    } else {
        tokens.to_string()
    }
}

fn modality_name(id: &str) -> String {
    let key = format!("gui.model.modality.{id}");
    crate::i18n::shared(&key).unwrap_or_else(|| id.to_owned())
}

pub(super) fn model_facts(facts: Option<&ModelLabel>) -> Option<ModelFacts> {
    let facts = facts?;
    let mut parts: Vec<String> = Vec::new();
    let caps: Vec<String> = CAPABILITIES
        .iter()
        .filter(|(id, _, _)| facts.capabilities.iter().any(|cap| cap == id))
        .map(|(_, key, fallback)| shared_word(key, fallback))
        .collect();
    if !caps.is_empty() {
        parts.push(caps.join(", "));
    }
    if !facts.input_modalities.is_empty() {
        let list = facts
            .input_modalities
            .iter()
            .map(|id| modality_name(id))
            .collect::<Vec<_>>()
            .join(", ");
        parts.push(shared_fill(
            "gui.model.reads",
            "Reads {list}",
            &[("list", &list)],
        ));
    }
    if !facts.output_modalities.is_empty() {
        let list = facts
            .output_modalities
            .iter()
            .map(|id| modality_name(id))
            .collect::<Vec<_>>()
            .join(", ");
        parts.push(shared_fill(
            "gui.model.writes",
            "Writes {list}",
            &[("list", &list)],
        ));
    }
    let window = facts
        .context_window
        .filter(|window| *window > 0)
        .map(context_label)
        .unwrap_or_default();
    if let Some(tokens) = facts.context_window.filter(|tokens| *tokens > 0) {
        parts.push(shared_fill(
            "gui.model.context_window",
            "{tokens} tokens of context",
            &[("tokens", &tokens.to_string())],
        ));
    }
    if parts.is_empty() && window.is_empty() {
        return None;
    }
    Some(ModelFacts {
        help: parts.join(" \u{b7} "),
        window,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_window_reads_compact_and_facts_join_a_sentence() {
        assert_eq!(context_label(128_000), "128K");
        assert_eq!(context_label(1_000_000), "1M");
        assert_eq!(context_label(512), "512");
        let facts = ModelLabel {
            capabilities: vec!["reasoning".into(), "image-recognition".into()],
            input_modalities: vec!["text".into(), "image".into()],
            output_modalities: vec!["text".into()],
            context_window: Some(128_000),
            ..Default::default()
        };
        let tagged = model_facts(Some(&facts)).expect("the facts render");
        assert!(tagged.window == "128K");
        assert!(tagged.help.contains("Reasoning"));
        assert!(tagged.help.contains("text"));
        assert!(tagged.help.contains("128000 tokens of context"));
        assert!(model_facts(None).is_none());
    }
}
