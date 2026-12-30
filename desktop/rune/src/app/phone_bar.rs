//! Fold the phone navigation while reading a page and restore it on the way up.

use rune::{ScrollPos, ScrollSource, Tx, WakeKey};

const HOLD: f64 = 0.320;
const THRESHOLD: f32 = 8.0;
const TOP_ZONE: f32 = 48.0;

#[derive(Default)]
pub(crate) struct PhoneBar {
    pub visible: bool,
    pub folded: bool,
    pub viewport: Option<&'static str>,
    top: f32,
    travel: f32,
    hold_until: f64,
    pending: Option<bool>,
}

impl PhoneBar {
    pub fn reset(&mut self) {
        *self = Self {
            visible: self.visible,
            ..Self::default()
        };
    }

    pub fn expand(&mut self, now: f64) {
        self.change(false, now);
    }

    fn change(&mut self, folded: bool, now: f64) {
        self.folded = folded;
        self.pending = None;
        self.travel = 0.0;
        self.hold_until = now + HOLD;
    }

    pub fn poll(&mut self, now: f64) -> bool {
        if now >= self.hold_until
            && let Some(next) = self.pending
        {
            self.change(next, now);
            return true;
        }
        false
    }

    pub fn scroll(&mut self, key: &'static str, pos: ScrollPos, tx: &mut Tx) {
        if !self.visible {
            return;
        }
        let focused = tx.focus_visible() && tx.focus_within("phone-tabs");
        let pending = self.pending;
        let folded = self.folded;
        self.observe(key, pos, tx.clock(), focused);
        if folded != self.folded && crate::view::motion_allowed() {
            tx.animated();
        }
        if self.pending.is_some() && pending != self.pending {
            tx.wake_at_key(WakeKey::new(40), self.hold_until);
        }
    }

    fn observe(&mut self, key: &'static str, pos: ScrollPos, now: f64, focused: bool) {
        let top = pos.offset[1].max(0.0);
        if self.viewport != Some(key) {
            self.reset();
            self.viewport = Some(key);
            self.top = top;
            return;
        }
        let delta = top - self.top;
        self.top = top;
        if delta == 0.0 {
            return;
        }
        if delta.abs() > pos.viewport[1]
            || !matches!(pos.source, ScrollSource::Direct | ScrollSource::Momentum)
        {
            self.travel = 0.0;
            if top == 0.0 {
                self.expand(now);
            }
            return;
        }
        self.travel = if delta > 0.0 {
            self.travel.max(0.0)
        } else {
            self.travel.min(0.0)
        } + delta;
        if self.travel.abs() < THRESHOLD && !(delta < 0.0 && top <= TOP_ZONE) {
            return;
        }
        self.travel = 0.0;
        let next = delta > 0.0;
        if next == self.folded || (next && focused) {
            self.pending = None;
        } else if now < self.hold_until {
            self.pending = Some(next);
        } else {
            self.change(next, now);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_direction_change_cancels_pending_motion_and_switching_pages_expands() {
        let mut bar = PhoneBar {
            visible: true,
            ..Default::default()
        };
        let mut pos = ScrollPos::default();
        pos.viewport[1] = 320.0;
        pos.offset[1] = 100.0;
        bar.observe("chat", pos, 0.0, false);
        pos.source = ScrollSource::Direct;
        pos.offset[1] += 7.0;
        bar.observe("chat", pos, 0.1, false);
        assert!(!bar.folded);
        pos.offset[1] += 1.0;
        bar.observe("chat", pos, 0.2, false);
        assert!(bar.folded);
        pos.offset[1] -= 10.0;
        bar.observe("chat", pos, 0.3, false);
        assert!(!bar.poll(0.4));
        pos.offset[1] += 9.0;
        bar.observe("chat", pos, 0.45, false);
        assert!(!bar.poll(0.6));
        assert!(bar.folded);
        bar.observe("tasks", pos, 0.7, false);
        assert!(!bar.folded);
        pos.source = ScrollSource::Programmatic;
        pos.offset[1] += 100.0;
        bar.observe("tasks", pos, 0.9, false);
        assert!(!bar.folded);
    }

    #[test]
    fn returning_to_the_top_zone_expands_after_the_hold() {
        let mut bar = PhoneBar {
            visible: true,
            ..Default::default()
        };
        let mut pos = ScrollPos::default();
        pos.viewport[1] = 320.0;
        bar.observe("chat", pos, 0.0, false);
        pos.source = ScrollSource::Momentum;
        pos.offset[1] = 49.0;
        bar.observe("chat", pos, 0.1, false);
        assert!(bar.folded);
        pos.offset[1] = TOP_ZONE;
        bar.observe("chat", pos, 0.15, false);
        assert!(!bar.poll(0.4));
        assert!(bar.poll(0.43));
        assert!(!bar.folded);
    }
}
