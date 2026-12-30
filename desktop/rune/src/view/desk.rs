//! Desk pane bounds, drop targets and interactive split dividers.

use super::*;

#[derive(Clone, Copy)]
pub(super) struct Grid {
    origin: [f32; 2],
    size: [f32; 2],
    half_gap: f32,
    splits: [f32; 3],
    count: usize,
    columns: bool,
}

pub(super) fn width(state: &State, layout: Layout) -> f32 {
    if !state.desk_open || state.desk_panes.is_empty() || state.desk_solo.is_some() {
        return 0.0;
    }
    let split = layout.main_width(state);
    if layout.width <= 840.0 {
        return split;
    }
    let available = if layout.width <= 1040.0 {
        split
    } else {
        (split - 430.0).max(320.0)
    };
    let single = match state.desk_panes[0].kind {
        DeskPaneKind::File | DeskPaneKind::Change => (split * 0.5).round().max(320.0),
        _ => 440.0,
    };
    let count = state.desk_panes.len();
    let desired = if count >= 3 || (count == 2 && state.desk_duo_cols) {
        2.0 * single + 14.0
    } else {
        single
    };
    desired.min(available).min(split)
}

pub(super) fn reserve(state: &State, layout: Layout) -> f32 {
    if layout.width > 1040.0 {
        width(state, layout)
    } else {
        0.0
    }
}

impl Grid {
    fn slot(self, index: usize) -> [f32; 4] {
        let [w, h] = self.size;
        let [col, left, right] = self.splits;
        let split_x = self.count >= 3 || self.count == 2 && self.columns;
        let right_side = split_x && index >= if self.count == 2 { 1 } else { 2 };
        let split_y = if right_side {
            self.count == 4
        } else {
            self.count >= 3 || self.count == 2 && !self.columns
        };
        let row = if right_side { right } else { left };
        let span = |len: f32, cut: f32, split: bool, second: bool| {
            if !split {
                return (0.0, len);
            }
            let middle = len * cut;
            if second {
                (middle + self.half_gap, len - middle - self.half_gap)
            } else {
                (0.0, middle - self.half_gap)
            }
        };
        let (x, width) = span(w, col, split_x, right_side);
        let (y, height) = span(h, row, split_y, index % 2 == 1);
        [x, y, width, height]
    }

    fn proposal(self, from: usize, [x, y]: [f32; 2]) -> Option<(usize, bool)> {
        if self.count == 2 {
            let pos = if self.columns {
                y / self.size[1]
            } else {
                x / self.size[0]
            };
            if pos <= 0.3 || pos >= 0.7 {
                return Some((usize::from(pos >= 0.7), !self.columns));
            }
        }
        (0..self.count)
            .find(|&index| {
                let [l, t, w, h] = self.slot(index);
                from != index && x >= l && x < l + w && y >= t && y < t + h
            })
            .map(|index| (index, self.columns))
    }

    pub(super) fn draggable(self) -> bool {
        self.count > 1
    }

    pub(super) fn drag(self, s: &mut State, id: u64, d: &mut rune::Drag, tx: &mut rune::Tx) {
        let Some(from) = s.desk_panes.iter().position(|pane| pane.id == id) else {
            return;
        };
        if self.count != s.desk_panes.len() || s.desk_solo.is_some() {
            s.desk_pane_drag = None;
            return;
        }
        if self.count > 4 {
            if d.phase == rune::Phase::Down {
                let pane = &s.desk_panes[from];
                d.set_data_rect([pane.x, pane.y, pane.w, pane.h]);
            } else {
                s.desk_move_pane(id, d.data_rect(), d.dx, d.dy);
                if d.phase == rune::Phase::Up {
                    s.desk_finish_drag();
                }
            }
            return;
        }
        if d.phase == rune::Phase::Down || d.cancelled() || d.escaped() {
            s.desk_pane_drag = None;
            return;
        }
        if s.desk_pane_drag.is_none() && d.dx.hypot(d.dy) < 4.0 {
            return;
        }
        let point = [
            d.window_point()[0] - self.origin[0],
            d.window_point()[1] - self.origin[1],
        ];
        let proposal = self.proposal(from, point);
        if d.phase == rune::Phase::Up {
            s.desk_pane_drag = None;
            if let Some((target, cols)) = proposal {
                s.desk_panes.swap(from, target);
                s.desk_duo_cols = cols;
                s.desk_finish_drag();
            }
        } else {
            s.desk_pane_drag = Some(crate::app::DeskPaneDrag {
                id,
                delta: [d.dx, d.dy],
                proposal,
            });
        }
        if motion_allowed() {
            tx.animated();
            tx.motion_curve(settle());
        } else {
            tx.instant();
        }
    }

    fn divider(self, axis: usize) -> El {
        let [w, h] = self.size;
        let col = w * self.splits[0];
        let line = self.splits[axis] * h;
        let [x, y, width, height] = match axis {
            0 => [col - 4.0, 0.0, 8.0, h],
            1 => [0.0, line - 4.0, if self.count == 2 { w } else { col }, 8.0],
            _ => [col, line - 4.0, w - col, 8.0],
        };
        let horizontal = axis != 0;
        el().key(format!("desk-divider-{axis}"))
            .absolute(x, y)
            .size(width, height)
            .hit()
            .center()
            .cursor(if horizontal {
                rune::Cursor::ResizeRow
            } else {
                rune::Cursor::ResizeE
            })
            .hover_group()
            .child(
                el().size(
                    if horizontal { 38.0 } else { 2.0 },
                    if horizontal { 2.0 } else { 38.0 },
                )
                .radius(1.0)
                .fill(color(FAINT).alpha(0.35))
                .group_opacity(0.0, 1.0),
            )
            .on_drag(move |s: &mut State, d: &mut rune::Drag, tx| {
                if d.phase == rune::Phase::Down {
                    d.data = s.desk_splits[axis];
                    return;
                }
                let i = usize::from(horizontal);
                let fraction = (d.window_point()[i] - self.origin[i]) / self.size[i];
                s.desk_splits[axis] = if d.cancelled() || d.escaped() {
                    d.data
                } else {
                    fraction.clamp(0.28, 0.72)
                };
                tx.instant();
                if d.phase == rune::Phase::Up {
                    s.desk_finish_drag();
                }
            })
    }
}

pub(super) fn settle() -> Curve {
    Curve::tween(0.22, Easing::cubic(0.2, 0.8, 0.2, 1.0))
}

pub(super) fn panes(state: &State, layout: Layout) -> El {
    let solo = state.desk_solo.is_some();
    let gutter = if solo { 0.0 } else { 8.0 };
    let top = layout.safe_top + gutter;
    let right = layout.width - layout.safe_right - gutter;
    let left = if solo {
        layout.safe_left
    } else {
        layout.width - layout.safe_right - width(state, layout)
    };
    let w = (right - left).max(1.0);
    let bottom = if solo {
        layout.safe_bottom.max(layout.keyboard)
    } else {
        layout.bottom_inset() + 22.0
    };
    let h = (layout.height - bottom - top).max(1.0);
    let mut area = col().key("desk-panes").absolute(left, top).size(w, h);
    let active = state.desk_solo.or_else(|| {
        (layout.width <= 840.0)
            .then(|| state.desk_panes.last().map(|p| p.id))
            .flatten()
    });
    let count = if active.is_some() {
        1
    } else {
        state.desk_panes.len()
    };
    let grid = Grid {
        origin: [left, top],
        size: [w, h],
        half_gap: (if layout.width <= 1040.0 { 2.5_f32 } else { 3.0 }).min(w.min(h) * 0.09),
        splits: state.desk_splits,
        count,
        columns: state.desk_duo_cols,
    };
    for (index, pane) in state
        .desk_panes
        .iter()
        .filter(|pane| active.is_none_or(|only| only == pane.id))
        .enumerate()
    {
        let slot = if count <= 4 {
            grid.slot(index)
        } else {
            let (pw, ph) = (pane.w.min(w), pane.h.min(h));
            [pane.x.clamp(0.0, w - pw), pane.y.clamp(0.0, h - ph), pw, ph]
        };
        let mut card = desk_pane_view(state, pane, solo, slot, grid);
        if let Some(drag) = state.desk_pane_drag.filter(|d| d.id == pane.id) {
            card = card
                .offset(drag.delta[0], drag.delta[1])
                .offset_motion(Anim::INSTANT)
                .opacity(0.94)
                .paint_order(9)
                .box_shadow(shadow(18.0, 44.0, 0.0, Color::BLACK.alpha(0.26)))
                .box_shadow(shadow(2.0, 8.0, 0.0, Color::BLACK.alpha(0.12)));
        } else if motion_allowed() {
            card = card.frame_motion(settle()).offset_motion(settle());
        } else {
            card = card
                .frame_motion(Anim::INSTANT)
                .offset_motion(Anim::INSTANT);
        }
        area = area.child(card);
    }
    if let Some(drag) = state.desk_pane_drag {
        if let Some((target, columns)) = drag.proposal {
            let [x, y, w, h] = Grid { columns, ..grid }.slot(target);
            let mut marker = el()
                .key("desk-drop")
                .absolute(x, y)
                .size(w, h)
                .radius(12.0)
                .paint_order(3)
                .border_sides([1.5; 4], color(AMBER).alpha(0.6))
                .fill(color(AMBER).alpha(0.07))
                .a11y_hidden();
            if motion_allowed() {
                marker =
                    marker.frame_motion(Curve::tween(0.16, Easing::cubic(0.25, 0.8, 0.25, 1.0)));
            }
            area = area.child(marker);
        }
    } else if (2..=4).contains(&count) {
        if count >= 3 || grid.columns {
            area = area.child(grid.divider(0));
        }
        if count >= 3 || !grid.columns {
            area = area.child(grid.divider(1));
        }
        if count == 4 {
            area = area.child(grid.divider(2));
        }
    }
    area
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn desk_grid_uses_independent_splits_and_excludes_the_gutter() {
        let mut grid = Grid {
            origin: [0.0; 2],
            size: [800.0, 600.0],
            half_gap: 3.0,
            splits: [0.5, 0.4, 0.6],
            count: 4,
            columns: false,
        };
        assert_eq!(grid.slot(1), [0.0, 243.0, 397.0, 357.0]);
        assert_eq!(grid.slot(2), [403.0, 0.0, 397.0, 357.0]);
        assert_eq!(grid.proposal(0, [400.0, 400.0]), None);
        assert_eq!(grid.proposal(0, [600.0, 450.0]), Some((3, false)));
        grid.count = 3;
        assert_eq!(grid.slot(2), [403.0, 0.0, 397.0, 600.0]);
        grid.count = 2;
        assert_eq!(grid.proposal(1, [240.0, 450.0]), Some((0, true)));
        assert_eq!(grid.proposal(1, [560.0, 100.0]), Some((1, true)));
        assert_eq!(grid.proposal(0, [400.0, 450.0]), Some((1, false)));
        grid.columns = true;
        assert_eq!(grid.proposal(1, [200.0, 100.0]), Some((0, false)));
        assert_eq!(grid.proposal(0, [600.0, 550.0]), Some((1, false)));
    }
}
