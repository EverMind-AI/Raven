//! Persisted view preferences for the Rune client: the per-conversation desk
//! palette answer and the upgrade marker, stored in the app preferences.

use super::*;

/// One conversation's answer to whether its desk palette was open.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct DeskOpenRow {
    #[serde(default)]
    pub at: u64,
    #[serde(default)]
    pub open: bool,
}

/// The marker an upgrade writes before it restarts the server.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct UpgradeMark {
    #[serde(default)]
    pub to: Option<String>,
    #[serde(default)]
    pub t0: u64,
}

pub(super) fn parse_desk_open(raw: &str) -> BTreeMap<String, DeskOpenRow> {
    let Ok(Value::Object(entries)) = serde_json::from_str::<Value>(raw) else {
        return BTreeMap::new();
    };
    let mut rows = BTreeMap::new();
    for (id, value) in entries {
        let Some(entry) = value.as_object() else {
            continue;
        };
        let open = entry.get("open").and_then(Value::as_bool).unwrap_or(false);
        let at = entry.get("at").and_then(Value::as_u64).unwrap_or(0);
        rows.insert(id, DeskOpenRow { at, open });
    }
    cap_desk_open_rows(&mut rows);
    rows
}

pub(super) fn cap_desk_open_rows(rows: &mut BTreeMap<String, DeskOpenRow>) {
    if rows.len() <= DESK_OPEN_CAP {
        return;
    }
    let mut ages: Vec<(String, u64)> = rows.iter().map(|(id, row)| (id.clone(), row.at)).collect();
    ages.sort_by(|left, right| left.1.cmp(&right.1).then_with(|| left.0.cmp(&right.0)));
    for (oldest, _) in ages.into_iter().take(rows.len() - DESK_OPEN_CAP) {
        rows.remove(&oldest);
    }
}

pub(super) fn parse_upgrade_mark(raw: &str) -> Option<UpgradeMark> {
    let mark: UpgradeMark = serde_json::from_str(raw).ok()?;
    if mark.t0 == 0 {
        return None;
    }
    let now = crate::clock::now_ms();
    (now.saturating_sub(mark.t0) <= UPGRADE_MARK_CEILING_MS).then_some(mark)
}

impl State {
    pub fn desk_palette_stated(&self, session: Option<&str>) -> Option<bool> {
        let Some(id) = session.filter(|id| !id.is_empty()) else {
            return self.desk_open_draft;
        };
        if let Some((_, open)) = self.desk_open_said.iter().rev().find(|(key, _)| key == id) {
            return Some(*open);
        }
        self.desk_open_rows.get(id).map(|row| row.open)
    }

    pub(super) fn write_desk_palette(&mut self, session: Option<&str>, open: bool) {
        let Some(id) = session.filter(|id| !id.is_empty()) else {
            self.desk_open_draft = Some(open);
            return;
        };
        self.desk_open_said.retain(|(key, _)| key != id);
        self.desk_open_said.push((id.to_owned(), open));
        if self.desk_open_said.len() > DESK_OPEN_CAP {
            let overflow = self.desk_open_said.len() - DESK_OPEN_CAP;
            self.desk_open_said.drain(0..overflow);
        }
        let floor = self
            .desk_open_rows
            .values()
            .map(|row| row.at)
            .max()
            .unwrap_or(0);
        let at = crate::clock::now_ms().max(floor.saturating_add(1));
        self.desk_open_rows
            .insert(id.to_owned(), DeskOpenRow { at, open });
        cap_desk_open_rows(&mut self.desk_open_rows);
        if let Ok(raw) = serde_json::to_string(&self.desk_open_rows) {
            self.save_pref(PREFS_DESK_OPEN, &raw);
        }
    }

    pub(super) fn adopt_desk_palette(&mut self, session: &str) {
        let Some(draft) = self.desk_open_draft.take() else {
            return;
        };
        if session.is_empty()
            || self.desk_open_said.iter().any(|(key, _)| key == session)
            || self.desk_open_rows.contains_key(session)
        {
            return;
        }
        self.write_desk_palette(Some(session), draft);
    }

    pub(super) fn save_upgrade_mark(&mut self, to: Option<&str>) {
        let mark = UpgradeMark {
            to: to
                .map(str::trim)
                .filter(|value| !value.is_empty())
                .map(str::to_owned),
            t0: crate::clock::now_ms(),
        };
        let raw = serde_json::to_string(&mark).unwrap_or_default();
        self.upgrade_mark = Some(mark);
        self.save_pref(PREFS_UPGRADE_MARK, &raw);
    }

    pub(super) fn clear_upgrade_mark(&mut self) {
        self.upgrade_mark = None;
        self.remove_pref(PREFS_UPGRADE_MARK);
    }

    pub fn upgrade_mark_active(&self) -> Option<UpgradeMark> {
        let mark = self.upgrade_mark.as_ref()?;
        if mark.t0 == 0 {
            return None;
        }
        let now = crate::clock::now_ms();
        (now.saturating_sub(mark.t0) <= UPGRADE_MARK_CEILING_MS).then(|| mark.clone())
    }
}
