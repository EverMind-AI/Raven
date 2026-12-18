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

/// The catalogue's own word for a thing, whatever the reader's language
/// is: a language names itself the same way in every language.
pub fn constant(english: &'static str) -> String {
    table()
        .get(english)
        .cloned()
        .unwrap_or_else(|| english.to_owned())
}

/// A composed line: the catalogue holds the whole sentence with its
/// placeholders, so the words around a number read in the reader's language
/// too.
pub fn fill(template: &str, args: &[(&str, &str)]) -> String {
    let mut out = localize(template.to_owned());
    for (name, value) in args {
        out = out.replace(&format!("{{{name}}}"), value);
    }
    out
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

#[cfg(test)]
mod tests {
    #[test]
    fn a_composed_line_fills_its_placeholders() {
        let filled = super::fill("Turn {number}", &[("number", "3")]);
        assert!(!filled.contains("{number}"));
        assert!(filled.contains('3'));
    }

    #[test]
    fn a_language_names_itself_the_same_way_in_every_language() {
        assert_ne!(super::constant("Chinese"), "Chinese");
        assert_eq!(super::constant("English"), "English");
    }
}
