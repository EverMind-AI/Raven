//! Session-scoped view state stored the way the web client keeps it:
//! versioned, per-conversation slots under `raven.gui.view.*` in
//! `sessionStorage`, surviving a reload in the same tab and dropped when the
//! window or process starts fresh.

use std::collections::BTreeMap;

use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};
use serde_json::Value;

pub const VIEW_PREFIX: &str = "raven.gui.view.";

#[derive(Clone, Debug, Serialize, Deserialize)]
struct Entry {
    at: u64,
    d: Value,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct Boxed {
    v: u32,
    s: BTreeMap<String, Entry>,
}

pub struct Slot {
    name: &'static str,
    version: u32,
    cap: Option<usize>,
}

impl Slot {
    pub const fn new(name: &'static str, version: u32, cap: Option<usize>) -> Self {
        Self { name, version, cap }
    }

    fn storage_key(&self) -> String {
        format!("{VIEW_PREFIX}{}", self.name)
    }

    fn load(&self) -> Boxed {
        let empty = Boxed {
            v: self.version,
            s: BTreeMap::new(),
        };
        let Some(raw) = session_get(&self.storage_key()) else {
            return empty;
        };
        let Ok(boxed) = serde_json::from_str::<Boxed>(&raw) else {
            return empty;
        };
        if boxed.v != self.version {
            return empty;
        }
        boxed
    }

    fn put(&self, boxed: Boxed) {
        let key = self.storage_key();
        if boxed.s.is_empty() {
            let _ = session_remove(&key);
            return;
        }
        if let Ok(raw) = serde_json::to_string(&boxed) {
            let _ = session_set(&key, &raw);
        }
    }

    pub fn read<T: DeserializeOwned>(&self, key: &str) -> Option<T> {
        let boxed = self.load();
        let entry = boxed.s.get(key)?;
        serde_json::from_value(entry.d.clone()).ok()
    }

    pub fn write<T: Serialize + ?Sized>(&self, key: &str, value: &T) {
        let Ok(data) = serde_json::to_value(value) else {
            return;
        };
        let mut boxed = self.load();
        let floor = boxed.s.values().map(|entry| entry.at).max().unwrap_or(0);
        let at = crate::clock::now_ms().max(floor.saturating_add(1));
        boxed.s.insert(key.to_owned(), Entry { at, d: data });
        if let Some(cap) = self.cap
            && boxed.s.len() > cap
        {
            let mut ages: Vec<(String, u64)> = boxed
                .s
                .iter()
                .map(|(key, entry)| (key.clone(), entry.at))
                .collect();
            ages.sort_by(|left, right| left.1.cmp(&right.1).then_with(|| left.0.cmp(&right.0)));
            for (oldest, _) in ages.into_iter().take(boxed.s.len() - cap) {
                boxed.s.remove(&oldest);
            }
        }
        self.put(boxed);
    }

    pub fn forget(&self, key: &str) {
        let mut boxed = self.load();
        if boxed.s.remove(key).is_some() {
            self.put(boxed);
        }
    }

    #[allow(dead_code)]
    pub fn clear(&self) {
        let _ = session_remove(&self.storage_key());
    }
}

#[cfg(not(all(target_arch = "wasm32", target_os = "unknown")))]
pub(crate) fn enable_session_storage() {
    rune::prefs::web_storage::session_storage::enable_memory_store(true);
}

#[cfg(not(all(target_arch = "wasm32", target_os = "unknown")))]
fn session_get(key: &str) -> Option<String> {
    enable_session_storage();
    rune::prefs::web_storage::session_storage::get(key)
        .ok()
        .flatten()
}

#[cfg(not(all(target_arch = "wasm32", target_os = "unknown")))]
fn session_set(key: &str, value: &str) -> bool {
    enable_session_storage();
    rune::prefs::web_storage::session_storage::set(key, value).is_ok()
}

#[cfg(not(all(target_arch = "wasm32", target_os = "unknown")))]
fn session_remove(key: &str) -> bool {
    enable_session_storage();
    rune::prefs::web_storage::session_storage::remove(key).is_ok()
}

#[cfg(all(target_arch = "wasm32", target_os = "unknown"))]
fn session_get(key: &str) -> Option<String> {
    rune::prefs::web_storage::session_storage::get(key)
        .ok()
        .flatten()
}

#[cfg(all(target_arch = "wasm32", target_os = "unknown"))]
fn session_set(key: &str, value: &str) -> bool {
    rune::prefs::web_storage::session_storage::set(key, value).is_ok()
}

#[cfg(all(target_arch = "wasm32", target_os = "unknown"))]
fn session_remove(key: &str) -> bool {
    rune::prefs::web_storage::session_storage::remove(key).is_ok()
}

#[cfg(not(all(target_arch = "wasm32", target_os = "unknown")))]
pub(crate) fn clear_session_storage() {
    rune::prefs::web_storage::session_storage::clear_memory_store();
    enable_session_storage();
}

#[cfg(all(test, not(all(target_arch = "wasm32", target_os = "unknown"))))]
pub(crate) fn reset_session_storage() {
    clear_session_storage();
}

#[cfg(all(test, all(target_arch = "wasm32", target_os = "unknown")))]
pub(crate) fn reset_session_storage() {
    if let Ok(keys) = rune::prefs::web_storage::session_storage::keys() {
        for key in keys.into_iter().filter(|key| key.starts_with(VIEW_PREFIX)) {
            let _ = rune::prefs::web_storage::session_storage::remove(&key);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_slot_round_trips_by_key_with_a_versioned_box() {
        reset_session_storage();
        let slot = Slot::new("probe", 1, Some(20));
        assert_eq!(slot.read::<String>("s1"), None);
        slot.write("s1", "messages");
        assert_eq!(slot.read::<String>("s1").as_deref(), Some("messages"));
        let raw = session_get(&slot.storage_key()).expect("stored");
        let parsed: Value = serde_json::from_str(&raw).expect("JSON");
        assert_eq!(parsed["v"], 1);
        assert!(parsed["s"]["s1"]["at"].as_u64().is_some());
        assert_eq!(parsed["s"]["s1"]["d"], "messages");
        slot.forget("s1");
        assert_eq!(slot.read::<String>("s1"), None);
        assert!(session_get(&slot.storage_key()).is_none());
    }

    #[test]
    fn a_slot_drops_entries_past_its_cap_and_ignores_another_version() {
        reset_session_storage();
        let capped = Slot::new("cap", 1, Some(2));
        capped.write("a", &1);
        capped.write("b", &2);
        capped.write("c", &3);
        assert_eq!(capped.read::<i32>("a"), None);
        assert_eq!(capped.read::<i32>("b"), Some(2));
        assert_eq!(capped.read::<i32>("c"), Some(3));

        let versioned = Slot::new("versioned", 1, None);
        versioned.write("a", &1);
        let newer = Slot::new("versioned", 2, None);
        assert_eq!(newer.read::<i32>("a"), None);
        newer.write("b", &2);
        assert_eq!(newer.read::<i32>("a"), None);
        assert_eq!(newer.read::<i32>("b"), Some(2));
        reset_session_storage();
    }
}
