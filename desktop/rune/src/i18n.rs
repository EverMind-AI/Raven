//! English-to-Chinese UI strings for the Rune client, read from the shared catalogue.

use std::collections::HashMap;
use std::fmt;
use std::sync::OnceLock;
use std::sync::atomic::{AtomicBool, Ordering};

use serde::de::{IgnoredAny, MapAccess, Visitor};
use serde::{Deserialize, Deserializer};

const CATALOGUE: &str = include_str!("../../../i18n/messages.json");
static CHINESE: AtomicBool = AtomicBool::new(false);
static TABLE: OnceLock<HashMap<String, String>> = OnceLock::new();
static UI: OnceLock<Ui> = OnceLock::new();

/// A phrase the whole product shares, in both of the languages it speaks.
struct Shared {
    en: Option<String>,
    zh: Option<String>,
}

/// The shared `ui` section: keyed by message key for `shared()`, and by its
/// English text for Rune's own copy. A later entry for the same English wins,
/// matching the catalogue's own flattening in the parity checker.
struct Ui {
    by_key: HashMap<String, Shared>,
    by_english: HashMap<String, String>,
}

impl Default for Ui {
    fn default() -> Ui {
        Ui {
            by_key: HashMap::new(),
            by_english: HashMap::new(),
        }
    }
}

impl<'de> Deserialize<'de> for Ui {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct UiVisitor;

        impl<'de> Visitor<'de> for UiVisitor {
            type Value = Ui;

            fn expecting(&self, formatter: &mut fmt::Formatter) -> fmt::Result {
                formatter.write_str("the shared ui message table")
            }

            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Ui, A::Error> {
                let mut by_key = HashMap::new();
                let mut by_english = HashMap::new();
                while let Some((key, value)) = map.next_entry::<String, serde_json::Value>()? {
                    let text = |name: &str| {
                        value
                            .get(name)
                            .and_then(serde_json::Value::as_str)
                            .map(str::to_owned)
                    };
                    let en = text("en");
                    let zh = text("zh");
                    if let (Some(en), Some(zh)) = (&en, &zh) {
                        by_english.insert(en.clone(), zh.clone());
                    }
                    by_key.insert(key, Shared { en, zh });
                }
                Ok(Ui { by_key, by_english })
            }
        }

        deserializer.deserialize_map(UiVisitor)
    }
}

struct Root {
    ui: Ui,
}

impl<'de> Deserialize<'de> for Root {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct RootVisitor;

        impl<'de> Visitor<'de> for RootVisitor {
            type Value = Root;

            fn expecting(&self, formatter: &mut fmt::Formatter) -> fmt::Result {
                formatter.write_str("the shared message catalogue")
            }

            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Root, A::Error> {
                let mut ui = None;
                while let Some(key) = map.next_key::<String>()? {
                    if key == "ui" {
                        ui = Some(map.next_value::<Ui>()?);
                    } else {
                        let _: IgnoredAny = map.next_value()?;
                    }
                }
                Ok(Root {
                    ui: ui.unwrap_or_default(),
                })
            }
        }

        deserializer.deserialize_map(RootVisitor)
    }
}

fn ui() -> &'static Ui {
    UI.get_or_init(|| {
        serde_json::from_str::<Root>(CATALOGUE)
            .map(|root| root.ui)
            .unwrap_or_default()
    })
}

pub fn set_language(language: &str) {
    CHINESE.store(language == "zh", Ordering::Relaxed);
}

pub fn is_chinese() -> bool {
    CHINESE.load(Ordering::Relaxed)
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

fn translation(text: &str) -> Option<String> {
    table()
        .get(text)
        .cloned()
        .or_else(|| ui().by_english.get(text).cloned())
}

pub fn localize(text: String) -> String {
    if !CHINESE.load(Ordering::Relaxed) {
        return text;
    }
    translation(&text).unwrap_or(text)
}

/// The catalogue's own word for a thing, whatever the reader's language
/// is: a language names itself the same way in every language.
pub fn constant(english: &'static str) -> String {
    translation(english).unwrap_or_else(|| english.to_owned())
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

/// The shared catalogue's own words for what a tool did, under the keys
/// the web client and the terminal use: one vocabulary, read from one place.
pub fn shared(key: &str) -> Option<String> {
    shared_in(
        if CHINESE.load(Ordering::Relaxed) {
            "zh"
        } else {
            "en"
        },
        key,
    )
}

/// Every spelling of a shared phrase the catalogue carries, English first.
pub fn shared_values(key: &str) -> Vec<String> {
    let Some(entry) = ui().by_key.get(key) else {
        return Vec::new();
    };
    let mut values: Vec<String> = Vec::new();
    for text in [entry.en.as_ref(), entry.zh.as_ref()].into_iter().flatten() {
        if !values.contains(text) {
            values.push(text.clone());
        }
    }
    values
}

/// A shared phrase with its placeholders filled, in the reader's language.
pub fn shared_fill(key: &str, args: &[(&str, &str)]) -> String {
    let mut out = shared(key).unwrap_or_else(|| key.to_owned());
    for (name, value) in args {
        out = out.replace(&format!("{{{name}}}"), value);
    }
    out
}

fn shared_in(language: &str, key: &str) -> Option<String> {
    let entry = ui().by_key.get(key)?;
    if language == "zh" {
        entry.zh.clone().or_else(|| entry.en.clone())
    } else {
        entry.en.clone().or_else(|| entry.zh.clone())
    }
}

pub fn tr(english: &'static str) -> String {
    if !CHINESE.load(Ordering::Relaxed) {
        return english.to_owned();
    }
    translation(english).unwrap_or_else(|| english.to_owned())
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
    fn a_shared_phrase_is_read_in_the_readers_language() {
        assert_eq!(
            super::shared_in("en", "gui.act.v.exec").as_deref(),
            Some("Ran command")
        );
        let zh = super::shared_in("zh", "gui.act.v.exec").expect("the phrase is in the catalogue");
        assert!(zh.chars().any(|ch| ('\u{4e00}'..='\u{9fff}').contains(&ch)));
        assert!(super::shared_in("en", "gui.act.v.nothing_here").is_none());
    }

    #[test]
    fn a_ui_phrase_missing_from_rune_falls_back_to_the_shared_word() {
        let phrase = "Waiting for you";
        assert!(super::table().get(phrase).is_none());
        let shared = super::ui()
            .by_english
            .get(phrase)
            .cloned()
            .expect("the phrase is in the shared catalogue");
        assert_eq!(super::translation(phrase).as_deref(), Some(shared.as_str()));
        assert!(
            shared
                .chars()
                .any(|ch| ('\u{4e00}'..='\u{9fff}').contains(&ch)),
            "{phrase} has no Chinese: {shared}"
        );
    }

    #[test]
    fn every_rune_phrase_agrees_with_the_shared_word() {
        let ui = super::ui();
        for (english, chinese) in super::table() {
            if let Some(shared) = ui.by_english.get(english) {
                assert_eq!(
                    chinese, shared,
                    "{english} differs from the shared ui translation"
                );
            }
        }
    }

    #[test]
    fn the_zoom_words_are_in_the_catalogue() {
        for word in ["Zoom out", "Zoom in", "Fit to the window"] {
            let chinese = super::table()
                .get(word)
                .expect("the word is in the catalogue");
            assert!(
                chinese
                    .chars()
                    .any(|ch| ('\u{4e00}'..='\u{9fff}').contains(&ch)),
                "{word} has no Chinese: {chinese}"
            );
        }
    }

    #[test]
    fn the_new_words_are_in_the_catalogue() {
        for word in [
            "Task steps",
            "Steps: {number}",
            "Outline",
            "What Raven {accent}",
            "[ Kept by {source} ]",
            "Connected to EverMe",
            "Switching...",
            "Episodes",
            "Profile",
            "Cases",
            "Page {p}",
            "Every session leaves a trace: episodes, a profile of you, and the cases and skills learned from them.",
            "Search your memories, read your profile, or look up episodes and cases by session.",
            "Views",
            "Open navigation",
            "Close navigation",
        ] {
            let chinese = super::table()
                .get(word)
                .expect("the word is in the catalogue");
            assert!(
                chinese
                    .chars()
                    .any(|ch| ('\u{4e00}'..='\u{9fff}').contains(&ch)),
                "{word} has no Chinese: {chinese}"
            );
        }
    }

    #[test]
    fn the_task_board_words_are_in_the_catalogue() {
        let show = super::shared_in("en", "gui.tasks.page.show_completed")
            .expect("the switch is in the catalogue");
        assert_eq!(show, "Show completed {n}");
        let zh = super::shared_in("zh", "gui.tasks.page.show_completed").expect("zh");
        assert!(zh.contains("{n}"));
        assert!(zh.chars().any(|ch| ('\u{4e00}'..='\u{9fff}').contains(&ch)));
        for key in [
            "gui.tasks.page.view_board",
            "gui.tasks.page.view_list",
            "gui.tasks.page.card_label",
            "gui.tasks.page.error",
            "gui.tasks.board.answer",
            "gui.tasks.board.ignore",
        ] {
            assert!(
                super::shared_in("en", key).is_some(),
                "{key} has no English"
            );
            assert!(
                super::shared_in("zh", key).is_some(),
                "{key} has no Chinese"
            );
        }
    }

    #[test]
    fn the_task_board_status_words_are_in_the_catalogue() {
        for word in [
            "Loading task boards...",
            "No task boards loaded.",
            "Completing task group...",
            "Reopening task group...",
            "Task group completed.",
            "Task group reopened.",
        ] {
            let chinese = super::table()
                .get(word)
                .unwrap_or_else(|| panic!("{word} is in the catalogue"));
            assert!(
                chinese
                    .chars()
                    .any(|ch| ('\u{4e00}'..='\u{9fff}').contains(&ch)),
                "{word} has no Chinese: {chinese}"
            );
        }
    }

    #[test]
    fn a_shared_phrase_fills_its_placeholders() {
        let filled = super::shared_fill("gui.tasks.page.show_completed", &[("n", "3")]);
        assert_ne!(
            filled,
            super::shared_fill("gui.tasks.page.show_completed", &[])
        );
        assert!(filled.contains('3'));
        assert!(!filled.contains("{n}"));
    }

    #[test]
    fn a_language_names_itself_the_same_way_in_every_language() {
        assert_ne!(super::constant("Chinese"), "Chinese");
        assert_eq!(super::constant("English"), "English");
    }
}
