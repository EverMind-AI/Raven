//! English-to-Chinese UI strings for the Rune client, read from the shared catalogue.

use std::collections::HashMap;
use std::sync::OnceLock;
use std::sync::atomic::{AtomicBool, Ordering};

const CATALOGUE: &str = include_str!("../../../i18n/messages.json");
static CHINESE: AtomicBool = AtomicBool::new(false);
static TABLE: OnceLock<HashMap<String, String>> = OnceLock::new();

pub fn set_language(language: &str) {
    CHINESE.store(language == "zh", Ordering::Relaxed);
}

fn table() -> &'static HashMap<String, String> {
    TABLE.get_or_init(|| {
        let parsed: serde_json::Value =
            serde_json::from_str(CATALOGUE).unwrap_or(serde_json::Value::Null);
        parsed
            .get("rune")
            .and_then(serde_json::Value::as_object)
            .map(|entries| {
                entries
                    .iter()
                    .filter_map(|(english, chinese)| {
                        chinese
                            .as_str()
                            .map(|text| (english.clone(), text.to_owned()))
                    })
                    .collect()
            })
            .unwrap_or_default()
    })
}

pub fn localize(text: String) -> String {
    if !CHINESE.load(Ordering::Relaxed) {
        return text;
    }
    table().get(&text).cloned().unwrap_or(text)
}

pub fn tr(english: &'static str) -> String {
    if !CHINESE.load(Ordering::Relaxed) {
        return english.to_owned();
    }
    table()
        .get(english)
        .cloned()
        .unwrap_or_else(|| english.to_owned())
}
