//! What a model can do, as the picker names it: capability words and the
//! context window its provider published, following the web client's tags.

use super::*;
use crate::protocol::ModelLabel;

pub(super) const MODEL_TAG_ORDER: [(&str, &'static Icon, &str, &str); 13] = [
    (
        "reasoning",
        &icons::TAG_REASONING,
        "gui.model.cap.reasoning",
        "Reasoning",
    ),
    (
        "function-call",
        &icons::TAG_FUNCTION_CALL,
        "gui.model.cap.function_call",
        "Tool calls",
    ),
    (
        "structured-output",
        &icons::TAG_STRUCTURED_OUTPUT,
        "gui.model.cap.structured_output",
        "Structured output",
    ),
    (
        "image-recognition",
        &icons::TAG_IMAGE_RECOGNITION,
        "gui.model.cap.image_in",
        "Reads images",
    ),
    (
        "audio-recognition",
        &icons::TAG_AUDIO_RECOGNITION,
        "gui.model.cap.audio_in",
        "Reads audio",
    ),
    (
        "video-recognition",
        &icons::TAG_VIDEO_RECOGNITION,
        "gui.model.cap.video_in",
        "Reads video",
    ),
    (
        "file-input",
        &icons::TAG_FILE_INPUT,
        "gui.model.cap.file_in",
        "Takes files",
    ),
    (
        "image-generation",
        &icons::TAG_IMAGE_GENERATION,
        "gui.model.cap.image_out",
        "Makes images",
    ),
    (
        "audio-generation",
        &icons::TAG_AUDIO_GENERATION,
        "gui.model.cap.audio_out",
        "Makes audio",
    ),
    (
        "video-generation",
        &icons::TAG_VIDEO_GENERATION,
        "gui.model.cap.video_out",
        "Makes video",
    ),
    (
        "embedding",
        &icons::TAG_EMBEDDING,
        "gui.model.cap.embedding",
        "Embeddings",
    ),
    (
        "rerank",
        &icons::TAG_RERANK,
        "gui.model.cap.rerank",
        "Reranking",
    ),
    (
        "computer-use",
        &icons::TAG_COMPUTER_USE,
        "gui.model.cap.computer_use",
        "Computer use",
    ),
];

pub(super) fn context_label(tokens: u64) -> String {
    if tokens >= 1_000_000 {
        let millions = tokens as f64 / 1_000_000.0;
        if millions >= 10.0 || millions.fract() == 0.0 {
            format!("{}M", millions.round() as u64)
        } else {
            format!("{millions:.1}M")
        }
    } else if tokens >= 1000 {
        format!("{}K", (tokens as f64 / 1000.0).round() as u64)
    } else {
        tokens.to_string()
    }
}

pub(super) fn modality_sentence(input: &[String], output: &[String]) -> String {
    let name = |value: &str| {
        crate::i18n::shared(&format!("gui.model.modality.{value}"))
            .unwrap_or_else(|| value.to_owned())
    };
    let mut parts = Vec::new();
    if !input.is_empty() {
        let list = input
            .iter()
            .map(|value| name(value))
            .collect::<Vec<_>>()
            .join(", ");
        parts.push(shared_fill(
            "gui.model.reads",
            "Reads {list}",
            &[("list", &list)],
        ));
    }
    if !output.is_empty() {
        let list = output
            .iter()
            .map(|value| name(value))
            .collect::<Vec<_>>()
            .join(", ");
        parts.push(shared_fill(
            "gui.model.writes",
            "Writes {list}",
            &[("list", &list)],
        ));
    }
    parts.join(" \u{b7} ")
}

pub(super) fn model_facts(facts: Option<&ModelLabel>) -> Option<String> {
    let facts = facts?;
    let mut parts: Vec<String> = Vec::new();
    let caps: Vec<String> = MODEL_TAG_ORDER
        .iter()
        .filter(|(id, _, _, _)| facts.capabilities.iter().any(|cap| cap == id))
        .map(|(_, _, key, fallback)| shared_word(key, fallback))
        .collect();
    if !caps.is_empty() {
        parts.push(caps.join(", "));
    }
    let modalities = modality_sentence(&facts.input_modalities, &facts.output_modalities);
    if !modalities.is_empty() {
        parts.push(modalities);
    }
    if let Some(tokens) = facts.context_window.filter(|tokens| *tokens > 0) {
        parts.push(shared_fill(
            "gui.model.context_window",
            "{tokens} tokens of context",
            &[("tokens", &tokens.to_string())],
        ));
    }
    (!parts.is_empty()).then(|| parts.join(" \u{b7} "))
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
        assert_eq!(context_label(facts.context_window.unwrap()), "128K");
        assert!(tagged.contains("Reasoning"));
        assert!(tagged.contains("text"));
        assert!(tagged.contains("128000 tokens of context"));
        assert!(model_facts(None).is_none());
    }
}
